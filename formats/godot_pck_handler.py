# -*- coding: utf-8 -*-
"""معالج موارد الترجمة والسكربتات والمشاهد المستخرجة من حزم Godot (.pck / .exe) دون المساس بالأصل."""

import copy
import os
import re
import tempfile
from typing import Dict, List, Optional, Tuple

from core.backup import BackupManager, atomic_write_bytes, atomic_write_text
from engines.godot.detector import resolve_godot_game_root
from engines.godot.pck_parser import (
    RSCC_MAGIC,
    RSRC_MAGIC,
    extract_pck_entry_by_path,
    extract_translation_resource_entries,
    normalize_res_path,
    parse_pck_header_and_entries,
    patch_godot_translation_rsrc_blob,
    read_pck_entry_bytes,
)
from formats.base import FormatHandler, ParsedDocument, PathTuple, detect_bytes_encoding
from formats.csv_handler import CsvFormatHandler
from formats.ini_handler import IniFormatHandler
from formats.json_handler import JsonFormatHandler
from formats.po_handler import PoFormatHandler
from formats.yaml_handler import YamlFormatHandler


ARABIC_DIR_NAME = "arabic_l10n"
PCK_OVERRIDES_DIR = "_pck_overrides"


def _split_virtual_pck_path(virtual_path: str) -> Tuple[str, str]:
    if "::" not in virtual_path:
        raise ValueError(f"مسار مورد Godot غير صالح (ينقصه ::): {virtual_path}")
    pck_path, res_path = virtual_path.split("::", 1)
    return os.path.abspath(pck_path), res_path


def _resolve_output_relpath(res_path: str, target_ext: Optional[str] = None) -> str:
    clean = res_path.replace("\\", "/")
    if clean.startswith("res://"):
        clean = clean[6:]
    clean = clean.lstrip("/")
    if not clean:
        clean = "strings"
    if target_ext:
        if clean.lower().endswith(".remap"):
            clean = clean[:-6]
        stem = os.path.splitext(clean)[0]
        # إزالة لاحقة .en أو .en_US عند التحويل إلى .ar.po / .ar.translation
        stem = re.sub(r"\.(?:en|en_us|en-us|english)$", "", stem, flags=re.IGNORECASE)
        if target_ext == ".ar.po":
            from engines.godot.scanner import SIBLING_LANG_TOKENS

            base_low = os.path.basename(stem).lower()
            if base_low in SIBLING_LANG_TOKENS:
                parent_dir = os.path.dirname(stem)
                return f"{parent_dir}/ar.po" if parent_dir else "ar.po"
        clean = f"{stem}{target_ext}"
    return clean


def _escape_po(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\t", "\\t")
        .replace("\r", "")
        .replace("\n", "\\n")
    )


def _set_po_language_ar(po_path: str) -> None:
    """ضمان وجود Language: ar في ترويسة ملف PO ليحمّله Godot تلقائياً عند لغة ar."""
    with open(po_path, "r", encoding="utf-8-sig", newline="") as f:
        content = f.read()

    eol = "\r\n" if "\r\n" in content else "\n"
    if re.search(r'"Language:\s*[^"\\]+\\n"', content):
        updated = re.sub(
            r'"Language:\s*[^"\\]+\\n"',
            '"Language: ar\\\\n"',
            content,
            count=1,
        )
    elif 'msgid ""' in content:
        updated = re.sub(
            r'(msgstr\s+""' + re.escape(eol) + r')',
            r'\1"Language: ar\\n"' + eol,
            content,
            count=1,
        )
    else:
        header = (
            f'msgid ""{eol}'
            f'msgstr ""{eol}'
            f'"Content-Type: text/plain; charset=UTF-8\\n"{eol}'
            f'"Language: ar\\n"{eol}{eol}'
        )
        updated = header + content

    atomic_write_text(po_path, updated, encoding="utf-8", newline="")


def _find_pck_entry(pck_path: str, res_path: str):
    pck_info = parse_pck_header_and_entries(pck_path)
    if pck_info is None:
        return None, None
    target = normalize_res_path(res_path)
    for entry in pck_info.entries:
        if entry.res_path == target or entry.res_path.lower() == target.lower():
            return pck_info, entry
    return pck_info, None


def _idx_replacements(replacements: Dict[PathTuple, str]) -> Dict[int, str]:
    out: Dict[int, str] = {}
    for path_tuple, new_val in replacements.items():
        if path_tuple and isinstance(path_tuple[0], int):
            out[path_tuple[0]] = new_val
    return out


class GodotDialogueFormatHandler(FormatHandler):
    """قارئ وكاتب ملفات حوار Dialogic (.dtl/.dch) و Dialogue Manager (.dialogue) على القرص."""

    format_names = ("dtl", "dialogue", "dch")

    def load(self, file_path: str) -> ParsedDocument:
        from engines.godot.scene_parser import (
            extract_dch_entries,
            extract_dialogue_manager_entries,
            extract_dtl_entries,
        )

        with open(file_path, "rb") as f:
            raw_bytes = f.read()
        enc = detect_bytes_encoding(raw_bytes)
        text = raw_bytes.decode(enc, errors="replace")
        ext = os.path.splitext(file_path.lower())[1]
        if ext == ".dtl":
            fmt = "dtl"
            records = extract_dtl_entries(text)
            entries: List[Tuple[PathTuple, str, str]] = [
                ((line_idx,), key, core) for line_idx, key, _, core, _ in records
            ]
        elif ext == ".dch":
            fmt = "dch"
            records = extract_dch_entries(text)
            entries = [((idx,), key, val) for idx, key, _, _, val in records]
        else:
            fmt = "dialogue"
            records = extract_dialogue_manager_entries(text)
            entries = [((line_idx,), key, core) for line_idx, key, _, core, _ in records]
        return ParsedDocument(
            format_name=fmt,
            raw_data={"ext": ext, "encoding": enc, "text": text, "records": records},
            entries=entries,
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        from engines.godot.scene_parser import (
            patch_dch_text,
            patch_dialogue_manager_text,
            patch_dtl_text,
        )

        raw = doc.raw_data
        idx_map = _idx_replacements(replacements)
        if raw.get("ext") == ".dtl" or doc.format_name == "dtl":
            patched = patch_dtl_text(raw["text"], raw["records"], idx_map)
        elif raw.get("ext") == ".dch" or doc.format_name == "dch":
            patched = patch_dch_text(raw["text"], raw["records"], idx_map)
        else:
            patched = patch_dialogue_manager_text(raw["text"], raw["records"], idx_map)
        atomic_write_text(
            file_path,
            patched,
            encoding=raw.get("encoding") or "utf-8",
            newline="",
        )


class GodotPckFormatHandler(FormatHandler):
    """يقرأ الموارد من داخل .pck/.exe ويكتب النسخة المعرّبة داخل arabic_l10n/ دون لمس الحزمة الأصلية."""

    format_names = ("godot_pck",)

    def load(self, file_path: str) -> ParsedDocument:
        pck_path, res_path = _split_virtual_pck_path(file_path)
        ext = os.path.splitext(res_path.lower())[1]

        if ext in (".gdc", ".gd", ".tscn", ".scn") or res_path.lower().endswith(".tscn.remap"):
            pck_info, entry = _find_pck_entry(pck_path, res_path)
            if pck_info is None or entry is None:
                raise FileNotFoundError(
                    f"تعذر العثور على المورد '{res_path}' داخل الحزمة: {pck_path}"
                )
            raw_bytes = read_pck_entry_bytes(pck_info, entry)

            if res_path.lower().endswith(".tscn.remap") or ext == ".scn":
                from engines.godot.scanner import collect_pck_covered_translation_strings
                from engines.godot.scene_parser import (
                    extract_scn_entries,
                    resolve_remap_target_path,
                )

                scn_bytes = raw_bytes
                if res_path.lower().endswith(".tscn.remap"):
                    enc = detect_bytes_encoding(raw_bytes)
                    tgt_res = resolve_remap_target_path(raw_bytes.decode(enc, errors="replace"))
                    if not tgt_res:
                        raise ValueError(f"تعذر تحليل مسار المشهد الثنائي من: {res_path}")
                    _, scn_entry = _find_pck_entry(pck_path, tgt_res)
                    if scn_entry is None:
                        raise FileNotFoundError(
                            f"تعذر العثور على المشهد الثنائي '{tgt_res}' داخل الحزمة: {pck_path}"
                        )
                    scn_bytes = read_pck_entry_bytes(pck_info, scn_entry)

                covered = collect_pck_covered_translation_strings(pck_info)
                scn_items = extract_scn_entries(scn_bytes, covered_strings=covered)
                entries = [
                    ((idx,), f"{node_path}.{prop_name}", val)
                    for idx, (node_path, prop_name, val) in enumerate(scn_items)
                ]
                return ParsedDocument(
                    format_name="godot_pck",
                    raw_data={
                        "inner_mode": "scn",
                        "pck_path": pck_path,
                        "res_path": res_path,
                    },
                    entries=entries,
                )

            if ext == ".gdc":
                from engines.godot.gdscript_parser import extract_translatable_gdc_entries
                from engines.godot.scanner import collect_pck_covered_translation_strings

                covered = collect_pck_covered_translation_strings(pck_info)
                _, items, _ = extract_translatable_gdc_entries(
                    pck_info, entry, covered_strings=covered
                )
                entries: List[Tuple[PathTuple, str, str]] = [
                    ((const_idx,), key, val) for const_idx, key, val in items
                ]
                return ParsedDocument(
                    format_name="godot_pck",
                    raw_data={
                        "inner_mode": "gdc",
                        "pck_path": pck_path,
                        "res_path": res_path,
                        "raw_bytes": raw_bytes,
                    },
                    entries=entries,
                )

            if ext == ".gd":
                from engines.godot.gdscript_parser import extract_translatable_gd_entries
                from engines.godot.scanner import collect_pck_covered_translation_strings

                enc = detect_bytes_encoding(raw_bytes)
                text = raw_bytes.decode(enc, errors="replace")
                covered = collect_pck_covered_translation_strings(pck_info)
                _, items, _, spans = extract_translatable_gd_entries(
                    pck_info, entry, raw_text=text, covered_strings=covered
                )
                entries = [((span_idx,), key, val) for span_idx, key, val in items]
                return ParsedDocument(
                    format_name="godot_pck",
                    raw_data={
                        "inner_mode": "gd",
                        "pck_path": pck_path,
                        "res_path": res_path,
                        "text": text,
                        "spans": spans,
                    },
                    entries=entries,
                )

            # .tscn
            from engines.godot.scanner import collect_pck_covered_translation_strings
            from engines.godot.scene_parser import extract_tscn_entries

            enc = detect_bytes_encoding(raw_bytes)
            text = raw_bytes.decode(enc, errors="replace")
            covered = collect_pck_covered_translation_strings(pck_info)
            spans = extract_tscn_entries(text, covered_strings=covered)
            entries = [
                ((sp.index,), f"{sp.node_path}.{sp.prop_name}", sp.value)
                for sp in spans
            ]
            return ParsedDocument(
                format_name="godot_pck",
                raw_data={
                    "inner_mode": "tscn",
                    "pck_path": pck_path,
                    "res_path": res_path,
                    "text": text,
                    "spans": spans,
                },
                entries=entries,
            )

        raw_bytes = extract_pck_entry_by_path(pck_path, res_path)
        if raw_bytes is None:
            raise FileNotFoundError(
                f"تعذر العثور على المورد '{res_path}' داخل الحزمة: {pck_path}"
            )

        if ext in (".translation", ".tres"):
            parsed = extract_translation_resource_entries(raw_bytes)
            if not parsed:
                raise ValueError(f"تعذر تحليل مورد الترجمة: {res_path}")
            locale, pairs = parsed
            entries = [((idx,), k, v) for idx, (k, v) in enumerate(pairs)]
            return ParsedDocument(
                format_name="godot_pck",
                raw_data={
                    "inner_mode": "translation",
                    "pck_path": pck_path,
                    "res_path": res_path,
                    "locale": locale,
                    "pairs": pairs,
                    "raw_bytes": raw_bytes,
                },
                entries=entries,
            )

        if ext in (".dtl", ".dialogue", ".dch"):
            from engines.godot.scene_parser import (
                extract_dch_entries,
                extract_dialogue_manager_entries,
                extract_dtl_entries,
            )

            enc = detect_bytes_encoding(raw_bytes)
            text = raw_bytes.decode(enc, errors="replace")
            if ext == ".dtl":
                mode = "dtl"
                records = extract_dtl_entries(text)
                entries = [((line_idx,), key, core) for line_idx, key, _, core, _ in records]
            elif ext == ".dch":
                mode = "dch"
                records = extract_dch_entries(text)
                entries = [((idx,), key, val) for idx, key, _, _, val in records]
            else:
                mode = "dialogue"
                records = extract_dialogue_manager_entries(text)
                entries = [((line_idx,), key, core) for line_idx, key, _, core, _ in records]
            return ParsedDocument(
                format_name="godot_pck",
                raw_data={
                    "inner_mode": mode,
                    "pck_path": pck_path,
                    "res_path": res_path,
                    "text": text,
                    "records": records,
                },
                entries=entries,
            )

        with tempfile.NamedTemporaryFile("wb", suffix=ext or ".txt", delete=False) as tf:
            tf.write(raw_bytes)
            tmp_src = tf.name

        try:
            if ext in (".po", ".pot"):
                from engines.godot.scanner import _is_non_english_translation_path

                inner_handler: FormatHandler = PoFormatHandler()
                mode = "po"
                prefer_msgid = ext == ".po" and _is_non_english_translation_path(res_path)
            elif ext in (".csv", ".tsv"):
                inner_handler = CsvFormatHandler()
                mode = "csv"
                prefer_msgid = False
            elif ext == ".json":
                inner_handler = JsonFormatHandler()
                mode = "json"
                prefer_msgid = False
            elif ext in (".ini", ".txt"):
                inner_handler = IniFormatHandler()
                mode = "ini"
                prefer_msgid = False
            elif ext in (".yaml", ".yml"):
                inner_handler = YamlFormatHandler()
                mode = "yaml"
                prefer_msgid = False
            else:
                raise ValueError(f"امتداد غير مدعوم داخل حزمة Godot: {ext}")

            inner_doc = (
                inner_handler.load(tmp_src, prefer_msgid=prefer_msgid)
                if mode == "po"
                else inner_handler.load(tmp_src)
            )
        finally:
            try:
                os.remove(tmp_src)
            except OSError:
                pass

        return ParsedDocument(
            format_name="godot_pck",
            raw_data={
                "inner_mode": mode,
                "inner_ext": ext,
                "inner_doc": inner_doc,
                "pck_path": pck_path,
                "res_path": res_path,
            },
            entries=inner_doc.entries,
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        raw = doc.raw_data
        pck_path = raw["pck_path"]
        res_path = raw["res_path"]
        inner_mode = raw["inner_mode"]
        game_dir = resolve_godot_game_root(pck_path, explicit_game_dir=doc.game_dir)
        l10n_dir = os.path.join(game_dir, ARABIC_DIR_NAME)
        overrides_dir = os.path.join(l10n_dir, PCK_OVERRIDES_DIR)

        if inner_mode == "po":
            out_rel = _resolve_output_relpath(res_path, target_ext=".ar.po")
            out_path = os.path.join(l10n_dir, out_rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            PoFormatHandler().save(out_path, raw["inner_doc"], replacements)
            _set_po_language_ar(out_path)
            BackupManager.register_created_file(game_dir, out_path)
            return

        if inner_mode == "csv":
            out_rel = _resolve_output_relpath(res_path)
            out_path = os.path.join(l10n_dir, out_rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)

            inner_doc: ParsedDocument = raw["inner_doc"]
            # إذا لم يوجد عمود ar في CSV Godot، نضيف عمود ar لتعريف Godot لغة العربية مباشرة
            if inner_doc.raw_data.get("arabic_col_idx") is None and inner_doc.raw_data.get("rows"):
                rows = copy.deepcopy(inner_doc.raw_data["rows"])
                if rows and any(c.strip().lower() in ("key", "keys", "id", "en", "english") for c in rows[0]):
                    ar_col = len(rows[0])
                    rows[0].append("ar")
                    for r in rows[1:]:
                        while len(r) <= ar_col:
                            r.append("")
                    inner_doc = ParsedDocument(
                        format_name=inner_doc.format_name,
                        raw_data={
                            **inner_doc.raw_data,
                            "rows": rows,
                            "arabic_col_idx": ar_col,
                        },
                        entries=inner_doc.entries,
                    )
            CsvFormatHandler().save(out_path, inner_doc, replacements)
            BackupManager.register_created_file(game_dir, out_path)
            return

        if inner_mode == "translation":
            out_rel = _resolve_output_relpath(res_path, target_ext=".ar.po")
            out_path = os.path.join(l10n_dir, out_rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)

            lines: List[str] = [
                'msgid ""',
                'msgstr ""',
                '"Content-Type: text/plain; charset=UTF-8\\n"',
                '"Language: ar\\n"',
                "",
            ]
            seen_msgids = set()
            for path_tuple, key, orig_val in doc.entries:
                translated = replacements.get(path_tuple)
                if not translated:
                    continue
                # إذا كان المفتاح مُجزّأً (OptimizedTranslation) نستخدم النص الأصلي كـ msgid
                msgid_val = orig_val if key.startswith("msg_") else key
                if msgid_val in seen_msgids:
                    continue
                seen_msgids.add(msgid_val)
                lines.append(f'msgid "{_escape_po(msgid_val)}"')
                lines.append(f'msgstr "{_escape_po(translated)}"')
                lines.append("")

            BackupManager.register_created_file(game_dir, out_path)
            atomic_write_text(out_path, "\n".join(lines), encoding="utf-8", newline="\n")

            raw_bytes = raw.get("raw_bytes") or b""
            if raw_bytes[:4] in (RSRC_MAGIC, RSCC_MAGIC):
                idx_map = _idx_replacements(replacements)
                ar_blob = patch_godot_translation_rsrc_blob(
                    raw_bytes, idx_map, target_locale="ar"
                )
                if ar_blob:
                    ar_trans_rel = _resolve_output_relpath(
                        res_path, target_ext=".ar.translation"
                    )
                    ar_trans_path = os.path.join(
                        l10n_dir, ar_trans_rel.replace("/", os.sep)
                    )
                    BackupManager.register_created_file(game_dir, ar_trans_path)
                    atomic_write_bytes(ar_trans_path, ar_blob)

                orig_locale = str(raw.get("locale") or "en")
                orig_blob = patch_godot_translation_rsrc_blob(
                    raw_bytes, idx_map, target_locale=orig_locale
                )
                if orig_blob:
                    orig_rel = _resolve_output_relpath(res_path)
                    ov_path = os.path.join(
                        overrides_dir, orig_rel.replace("/", os.sep)
                    )
                    BackupManager.register_created_file(game_dir, ov_path)
                    atomic_write_bytes(ov_path, orig_blob)
            return

        if inner_mode == "gdc":
            from engines.godot.gdscript_parser import patch_gdc_bytecode

            idx_map = _idx_replacements(replacements)
            patched_bytes = patch_gdc_bytecode(raw["raw_bytes"], idx_map)
            out_rel = _resolve_output_relpath(res_path)
            out_path = os.path.join(overrides_dir, out_rel.replace("/", os.sep))
            BackupManager.register_created_file(game_dir, out_path)
            atomic_write_bytes(out_path, patched_bytes)
            return

        if inner_mode == "gd":
            from engines.godot.gdscript_parser import patch_gd_script_text

            idx_map = _idx_replacements(replacements)
            patched_text = patch_gd_script_text(raw["text"], raw["spans"], idx_map)
            out_rel = _resolve_output_relpath(res_path)
            out_path = os.path.join(overrides_dir, out_rel.replace("/", os.sep))
            BackupManager.register_created_file(game_dir, out_path)
            atomic_write_text(out_path, patched_text, encoding="utf-8", newline="")
            return

        if inner_mode == "tscn":
            from engines.godot.scene_parser import patch_tscn_text

            idx_map = _idx_replacements(replacements)
            patched_text = patch_tscn_text(raw["text"], raw["spans"], idx_map)
            out_rel = _resolve_output_relpath(res_path)
            out_path = os.path.join(overrides_dir, out_rel.replace("/", os.sep))
            BackupManager.register_created_file(game_dir, out_path)
            atomic_write_text(out_path, patched_text, encoding="utf-8", newline="")
            return

        if inner_mode == "scn":
            out_rel = _resolve_output_relpath(res_path, target_ext=".ar.po")
            out_path = os.path.join(l10n_dir, out_rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)

            lines: List[str] = [
                'msgid ""',
                'msgstr ""',
                '"Content-Type: text/plain; charset=UTF-8\\n"',
                '"Language: ar\\n"',
                "",
            ]
            seen_msgids = set()
            for path_tuple, _key, orig_val in doc.entries:
                translated = replacements.get(path_tuple)
                if not translated or orig_val in seen_msgids:
                    continue
                seen_msgids.add(orig_val)
                lines.append(f'msgid "{_escape_po(orig_val)}"')
                lines.append(f'msgstr "{_escape_po(translated)}"')
                lines.append("")

            BackupManager.register_created_file(game_dir, out_path)
            atomic_write_text(out_path, "\n".join(lines), encoding="utf-8", newline="\n")
            return

        if inner_mode in ("dtl", "dialogue", "dch"):
            from engines.godot.scene_parser import (
                patch_dch_text,
                patch_dialogue_manager_text,
                patch_dtl_text,
            )

            idx_map = _idx_replacements(replacements)
            if inner_mode == "dtl":
                patched_text = patch_dtl_text(raw["text"], raw["records"], idx_map)
            elif inner_mode == "dch":
                patched_text = patch_dch_text(raw["text"], raw["records"], idx_map)
            else:
                patched_text = patch_dialogue_manager_text(raw["text"], raw["records"], idx_map)
            out_rel = _resolve_output_relpath(res_path)
            out_path = os.path.join(overrides_dir, out_rel.replace("/", os.sep))
            BackupManager.register_created_file(game_dir, out_path)
            atomic_write_text(out_path, patched_text, encoding="utf-8", newline="")
            return

        if inner_mode == "json":
            out_rel = _resolve_output_relpath(res_path)
            out_path = os.path.join(l10n_dir, out_rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            JsonFormatHandler().save(out_path, raw["inner_doc"], replacements)
            BackupManager.register_created_file(game_dir, out_path)
            return

        if inner_mode == "ini":
            out_rel = _resolve_output_relpath(res_path)
            out_path = os.path.join(l10n_dir, out_rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            IniFormatHandler().save(out_path, raw["inner_doc"], replacements)
            BackupManager.register_created_file(game_dir, out_path)
            return

        if inner_mode == "yaml":
            out_rel = _resolve_output_relpath(res_path)
            out_path = os.path.join(l10n_dir, out_rel.replace("/", os.sep))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            YamlFormatHandler().save(out_path, raw["inner_doc"], replacements)
            BackupManager.register_created_file(game_dir, out_path)
            return

        raise ValueError(f"وضع حفظ غير مدعوم في GodotPckFormatHandler: {inner_mode}")
