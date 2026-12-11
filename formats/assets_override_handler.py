# -*- coding: utf-8 -*-
"""معالج أصول Unity المعبأة (.assets) الذي يستخرج النصوص ويحفظ الترجمة في ArabicOverride.json دون المساس بملف .assets."""

from datetime import datetime, timezone
import json
import os
import re
from typing import Dict, List, Optional, Set

from core.backup import BackupManager, atomic_copy_file
from formats.base import FormatHandler, ParsedDocument, PathTuple
from formats.json_handler import write_json_atomic_and_verify


CAPTURED_TEXTS_FILENAME = "arabic_captured_texts.txt"
_PAGE_BREAK_RE = re.compile(r"<h?page>", re.IGNORECASE)
_BR_BREAK_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)


def _decode_legacy_captured_line(line: str) -> str:
    """فك تهريب الأسطر القديمة بأمان دون إفساد مسارات مثل C:\\new أو \\\\n."""
    out: List[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            nxt = line[i + 1]
            if nxt == "\\":
                out.append("\\")
                i += 2
                continue
            if nxt == "n":
                # إذا سبقها حرفان مثل C:\new فهذا مسار ويندوز وليس سطراً جديداً
                prev_ch = line[i - 1] if i > 0 else ""
                next_after = line[i + 2] if i + 2 < n else ""
                if prev_ch == ":" and next_after.isalpha():
                    out.append("\\n")
                else:
                    out.append("\n")
                i += 2
                continue
            if nxt == "r":
                prev_ch = line[i - 1] if i > 0 else ""
                next_after = line[i + 2] if i + 2 < n else ""
                if prev_ch == ":" and next_after.isalpha():
                    out.append("\\r")
                else:
                    out.append("\r")
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def load_captured_texts_file(captured_path: str) -> List[str]:
    """قراءة النصوص الملتقطة وقت التشغيل من arabic_captured_texts.txt مع إزالة التكرار."""
    if not os.path.isfile(captured_path):
        return []
    seen = set()
    items: List[str] = []
    with open(captured_path, "r", encoding="utf-8-sig", errors="replace") as f:
        for raw_line in f:
            line = raw_line.rstrip("\r\n")
            if not line.strip():
                continue
            restored: Optional[str] = None
            if line.startswith('"') and line.endswith('"') and len(line) >= 2:
                try:
                    parsed = json.loads(line)
                    if isinstance(parsed, str):
                        restored = parsed
                except Exception:
                    restored = None
            if restored is None:
                restored = _decode_legacy_captured_line(line)
            if restored not in seen:
                seen.add(restored)
                items.append(restored)
    return items


def _add_source_mapping(
    by_source: Dict[str, str],
    orig_val: str,
    translated: str,
    overwrite: bool = False,
    primary_sources: Optional[Set[str]] = None,
) -> None:
    def _set_derived(key: str, val: str) -> None:
        if not key:
            return
        if primary_sources and key in primary_sources:
            return
        if overwrite:
            by_source[key] = val
        else:
            by_source.setdefault(key, val)

    by_source[orig_val] = translated
    if "\r" in orig_val:
        norm_lf = orig_val.replace("\r\n", "\n").replace("\r", "\n")
        _set_derived(norm_lf, translated)
    stripped_src = orig_val.strip()
    if stripped_src and stripped_src != orig_val:
        _set_derived(stripped_src, translated)
    if orig_val.endswith("~") and not orig_val.startswith("~") and len(orig_val) >= 3:
        stripped_tilde = orig_val.rstrip("~")
        clean_trans = translated.strip("~")
        if len(stripped_tilde) >= 2 and clean_trans:
            _set_derived(stripped_tilde, clean_trans)
    if "\n" in orig_val:
        orig_lines = [ln.strip() for ln in orig_val.splitlines()]
        trans_lines = [ln.strip() for ln in translated.splitlines()]
        if len(orig_lines) == len(trans_lines) and len(orig_lines) > 1:
            for o_ln, t_ln in zip(orig_lines, trans_lines):
                if o_ln and t_ln:
                    _set_derived(o_ln, t_ln)
    for break_re in (_PAGE_BREAK_RE, _BR_BREAK_RE):
        if break_re.search(orig_val):
            orig_segs = break_re.split(orig_val)
            trans_segs = break_re.split(translated)
            if len(orig_segs) == len(trans_segs) and len(orig_segs) > 1:
                for o_raw, t_raw in zip(orig_segs, trans_segs):
                    o_seg = o_raw.strip()
                    t_seg = t_raw.strip()
                    if o_seg and t_seg:
                        _set_derived(o_seg, t_seg)
                        if o_raw != o_seg and o_raw and t_raw:
                            _set_derived(o_raw, t_raw)


def merge_translations_into_override(
    game_dir: str,
    new_by_source: Dict[str, str],
    new_by_key: Optional[Dict[str, str]] = None,
    source_label: str = CAPTURED_TEXTS_FILENAME,
    overwrite: bool = True,
    warnings: Optional[List[str]] = None,
) -> str:
    """دمج ترجمات جديدة داخل ArabicOverride.json مع حفظ المدخلات السابقة وتتبع BackupManager."""
    abs_game = os.path.abspath(game_dir)
    override_path = os.path.join(abs_game, UnityAssetsFormatHandler.OVERRIDE_FILENAME)

    existing_payload: Dict = {}
    existed = os.path.isfile(override_path)
    if existed:
        manifest = BackupManager.load_manifest(abs_game)
        rel_override = os.path.relpath(override_path, abs_game).lower()
        is_tracked_created = any(
            p.lower() == rel_override for p in manifest.get("created_files", [])
        )
        is_tracked_backup = any(
            k.lower() == rel_override for k in manifest.get("files", {}).keys()
        )
        if not is_tracked_created and not is_tracked_backup:
            BackupManager.backup_file(abs_game, override_path)
        try:
            with open(override_path, "r", encoding="utf-8-sig") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                existing_payload = loaded
            else:
                raise ValueError("ArabicOverride.json root is not a JSON object")
        except Exception as exc:
            ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
            corrupt_bak = f"{override_path}.corrupt.{ts_tag}.bak"
            try:
                atomic_copy_file(override_path, corrupt_bak, tmp_suffix=".corrupt.tmp")
            except OSError:
                corrupt_bak = ""
            if warnings is not None:
                warnings.append(
                    f"تعذر قراءة '{os.path.basename(override_path)}' السابق ({exc})؛ "
                    + (
                        f"تم حفظ نسخة احتياطية تالفة في '{os.path.basename(corrupt_bak)}'."
                        if corrupt_bak
                        else "تمت إعادة التهيئة."
                    )
                )
            existing_payload = {}

    by_key: Dict[str, str] = {}
    if isinstance(existing_payload.get("by_key"), dict):
        by_key.update({str(k): str(v) for k, v in existing_payload["by_key"].items()})
    if new_by_key:
        by_key.update(new_by_key)

    by_source: Dict[str, str] = {}
    if isinstance(existing_payload.get("by_source"), dict):
        by_source.update({str(k): str(v) for k, v in existing_payload["by_source"].items()})
    primary_sources = set(new_by_source.keys())
    for src_txt, trans_txt in new_by_source.items():
        _add_source_mapping(
            by_source,
            src_txt,
            trans_txt,
            overwrite=overwrite,
            primary_sources=primary_sources,
        )

    existing_sources: List[str] = []
    raw_prev_list = existing_payload.get("source_assets")
    if isinstance(raw_prev_list, list):
        for item in raw_prev_list:
            s_item = str(item)
            if s_item and s_item not in existing_sources:
                existing_sources.append(s_item)
    first_source = str(existing_payload.get("source_asset") or "")
    if first_source and first_source not in existing_sources:
        existing_sources.insert(0, first_source)
    if source_label and source_label not in existing_sources:
        existing_sources.append(source_label)

    payload = {
        "version": int(existing_payload.get("version") or 1),
        "source_asset": first_source or source_label,
        "source_assets": existing_sources,
        "by_key": by_key,
        "by_source": by_source,
    }
    if not existed:
        BackupManager.register_created_file(abs_game, override_path)
    write_json_atomic_and_verify(override_path, payload)
    return override_path


class UnityAssetsFormatHandler(FormatHandler):
    """محلل وكاتب صيغة unity_assets عبر توليد ملف اعتراض وقت التشغيل ArabicOverride.json."""

    format_names = ("unity_assets",)
    OVERRIDE_FILENAME = "ArabicOverride.json"

    @classmethod
    def resolve_game_dir_from_assets(cls, assets_path: str) -> str:
        """استنتاج مجلد اللعبة الجذري من مسار ملف .assets (تفضيل مجلد *_Data الجذري المجاور للمشغّل)."""
        abs_path = os.path.abspath(assets_path)
        parent = os.path.dirname(abs_path)
        probe = parent
        data_roots: List[str] = []
        while True:
            base = os.path.basename(probe)
            if base.lower().endswith("_data"):
                root = os.path.dirname(probe)
                if root:
                    data_roots.append(root)
            next_probe = os.path.dirname(probe)
            if not next_probe or next_probe == probe:
                break
            probe = next_probe

        for root in reversed(data_roots):
            try:
                entries = os.listdir(root)
            except OSError:
                entries = []
            if any(
                fn.lower().endswith(".exe") or fn.lower() == "unityplayer.dll"
                for fn in entries
            ):
                return root
        if data_roots:
            return data_roots[-1]
        return parent

    @classmethod
    def resolve_doc_game_dir(cls, doc: Optional[ParsedDocument], file_path: str) -> str:
        doc_dir = getattr(doc, "game_dir", None) if doc is not None else None
        if isinstance(doc_dir, str) and doc_dir.strip() and os.path.isdir(doc_dir.strip()):
            return os.path.abspath(doc_dir.strip())
        return cls.resolve_game_dir_from_assets(file_path)

    @staticmethod
    def _safe_source_label(file_path: str, game_dir: str) -> str:
        abs_file = os.path.abspath(file_path)
        abs_game = os.path.abspath(game_dir)
        try:
            return os.path.relpath(abs_file, abs_game)
        except ValueError:
            return abs_file

    @classmethod
    def get_override_path(cls, assets_path: str) -> str:
        """إرجاع المسار المستهدف لملف ArabicOverride.json في جذر اللعبة."""
        game_dir = cls.resolve_game_dir_from_assets(assets_path)
        return os.path.join(game_dir, cls.OVERRIDE_FILENAME)

    def load(self, file_path: str) -> ParsedDocument:
        from engines.unity.assets_extractor import extract_assets_localization_blocks

        blocks = extract_assets_localization_blocks(file_path)
        all_entries = []
        blocks_meta: List[Dict[str, object]] = []
        for blk in blocks:
            all_entries.extend(blk.entries)
            blocks_meta.append(
                {
                    "block_name": blk.block_name,
                    "block_kind": blk.block_kind,
                    "entry_count": len(blk.entries),
                }
            )

        return ParsedDocument(
            format_name="unity_assets",
            raw_data={
                "assets_path": os.path.abspath(file_path),
                "blocks": blocks_meta,
            },
            entries=all_entries,
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        """كتابة الترجمات إلى ArabicOverride.json ذرياً وتسجيله كملف مضاف بدون تعديل ملف .assets."""
        game_dir = self.resolve_doc_game_dir(doc, file_path)

        by_key: Dict[str, str] = {}
        by_source: Dict[str, str] = {}
        raw_pairs: List[tuple] = []

        for path_tuple, flat_key, orig_val in doc.entries:
            if path_tuple not in replacements:
                continue
            translated = replacements[path_tuple]
            block_name = str(path_tuple[0]) if path_tuple else ""

            by_key[flat_key] = translated
            if block_name and flat_key.startswith(block_name + "."):
                short_flat = flat_key[len(block_name) + 1 :]
                if short_flat:
                    by_key.setdefault(short_flat, translated)
                    if (
                        len(path_tuple) == 3
                        and isinstance(path_tuple[1], int)
                        and isinstance(path_tuple[2], int)
                        and "." in short_flat
                    ):
                        row_key = short_flat.rsplit(".", 1)[0]
                        if row_key:
                            by_key.setdefault(row_key, translated)

            if (
                len(path_tuple) >= 2
                and isinstance(path_tuple[-1], str)
                and path_tuple[-1] not in ("text", "attr")
            ):
                by_key.setdefault(path_tuple[-1], translated)

            raw_pairs.append((orig_val, translated))

        primary_sources = {orig for orig, _ in raw_pairs}
        for orig_val, translated in raw_pairs:
            _add_source_mapping(
                by_source,
                orig_val,
                translated,
                overwrite=True,
                primary_sources=primary_sources,
            )

        merge_translations_into_override(
            game_dir,
            new_by_source=by_source,
            new_by_key=by_key,
            source_label=self._safe_source_label(file_path, game_dir),
            overwrite=True,
        )


class UnityCodeStringsFormatHandler(FormatHandler):
    """محلل وكاتب صيغة unity_code لنصوص الواجهة المستخرجة من الكود إلى ArabicOverride.json دون تعديل DLL."""

    format_names = ("unity_code",)

    def load(self, file_path: str) -> ParsedDocument:
        from engines.unity.scanner import extract_code_ui_strings_from_file

        strings = extract_code_ui_strings_from_file(file_path)
        entries = [
            (("code", idx, f"code_{idx}"), f"code_{idx}", text)
            for idx, text in enumerate(strings)
        ]
        return ParsedDocument(
            format_name="unity_code",
            raw_data={"code_path": os.path.abspath(file_path)},
            entries=entries,
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        game_dir = UnityAssetsFormatHandler.resolve_doc_game_dir(doc, file_path)
        by_key: Dict[str, str] = {}
        by_source: Dict[str, str] = {}
        raw_pairs: List[tuple] = []
        for path_tuple, flat_key, orig_val in doc.entries:
            if path_tuple not in replacements:
                continue
            translated = replacements[path_tuple]
            by_key[flat_key] = translated
            raw_pairs.append((orig_val, translated))

        primary_sources = {orig for orig, _ in raw_pairs}
        for orig_val, translated in raw_pairs:
            _add_source_mapping(
                by_source,
                orig_val,
                translated,
                overwrite=True,
                primary_sources=primary_sources,
            )

        merge_translations_into_override(
            game_dir,
            new_by_source=by_source,
            new_by_key=by_key,
            source_label=UnityAssetsFormatHandler._safe_source_label(file_path, game_dir),
            overwrite=True,
        )
