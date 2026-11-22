# -*- coding: utf-8 -*-
"""ماسح ومصفّي ملفات اللغة لمحرك Godot (3.x / 4.x) للملفات الخارجية وحزم .pck."""

import os
import re
from typing import Dict, Iterable, List, Optional, Set, Tuple

from core.backup import calculate_arabic_ratio, is_file_likely_arabic
from core.models import CandidateFile, EngineInfo
from engines.godot.detector import find_godot_containers
from engines.godot.pck_parser import (
    PckEntry,
    PckInfo,
    extract_translation_resource_entries,
    normalize_res_path,
    parse_pck_header_and_entries,
    parse_project_binary,
    parse_project_godot_text,
    read_pck_entry_bytes,
)
from formats.base import ParsedDocument, detect_bytes_encoding
from formats.csv_handler import CsvFormatHandler
from formats.ini_handler import IniFormatHandler
from formats.json_handler import clean_jsonc, flatten_json_strings
from formats.po_handler import PoFormatHandler
from formats.registry import get_format_handler


ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF\uFE70-\uFEFF]")
ASCII_LETTER_RE = re.compile(r"[A-Za-z]")

GODOT_URI_RE = re.compile(r"^(?:res|user|uid)://", re.IGNORECASE)
NODE_PATH_RE = re.compile(
    r"^(?:/[A-Za-z0-9_/@-]+|\.\.?/[A-Za-z0-9_./@-]+|[%$][A-Za-z0-9_/@]+|NodePath\s*\(.*\))$",
    re.IGNORECASE,
)
INPUT_ACTION_RE = re.compile(r"^ui_[a-z0-9_]+$")
CALLBACK_OR_SIGNAL_RE = re.compile(r"^_(?:on_[A-Za-z0-9_]+|[a-z]+(?:_[a-z0-9]+)*)$")
ASSET_OR_SCENE_EXT_RE = re.compile(
    r"\.(?:tscn|scn|tres|res|gd|cs|gdshader|shader|import|translation|pck|"
    r"png|jpe?g|webp|svg|bmp|ogg|wav|mp3|ttf|otf|woff2?|glb|gltf|obj|fbx|cfg)$",
    re.IGNORECASE,
)
URL_RE = re.compile(r"^(?:https?://|file://|mailto:)", re.IGNORECASE)
HEX_COLOR_RE = re.compile(r"^#?[0-9a-fA-F]{6,8}$")
TECH_ID_NO_SPACE_RE = re.compile(
    r"^(?:[a-z]+_[a-z0-9_]+|[A-Z]+_[A-Z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*|[a-z0-9_]+(?:\.[a-z0-9_]+)+)$"
)
STRIP_TOKENS_RE = re.compile(
    r"\{[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*(?::[^}\n]+)?\}|<[^>]+>|\[/?[a-zA-Z][a-zA-Z0-9_]*(?:=[^\]\n]+|\s+[a-zA-Z_][a-zA-Z0-9_]*=[^\]\n]+)?\]|%(?:(?:[0-9]+\$)?[-+0#]*[0-9]*(?:\.[0-9]+)?[sdifuxXoOgGc%]|[0-9]+)|\\n|\\t"
)

IGNORED_KEY_SUFFIXES = (
    ".node_path",
    ".nodepath",
    ".path",
    ".resource_path",
    ".script",
    ".signal",
    ".method",
    ".theme",
    ".font",
    ".shader",
    ".texture",
    ".scene",
    ".uid",
    ".locale",
    ".action",
    ".input_action",
)

IGNORED_DISK_DIRS = {
    ".arabic_translator",
    "arabic_l10n",
    ".git",
    ".godot",
    ".import",
    "__pycache__",
    "addons",
}
IGNORED_DISK_FILES = {
    "override.cfg",
    "project.godot",
    "export_presets.cfg",
    "backup_manifest.json",
    "arabic_font_log.txt",
    "arabic_translator_log.txt",
    "arabic_captured_texts.txt",
    "arabicoverride.json",
}

TEXT_FILE_EXTS = {".po", ".pot", ".csv", ".tsv", ".json", ".ini", ".txt", ".yaml", ".yml", ".dtl", ".dialogue", ".dch"}
_UI_TABLE_EXTS = {".translation", ".po", ".csv", ".tsv", ".json", ".yaml", ".yml", ".ini", ".txt"}
_STANDARD_PACKED_EXTS = TEXT_FILE_EXTS | {".translation", ".tres"}
PACKED_EXTS = _STANDARD_PACKED_EXTS | {".gdc", ".gd", ".tscn", ".scn"}

_BACKUP_OR_TEMP_PATH_TOKENS = (
    "backup", "outdated", "unused", "deprecated", "old_", "_old", "test_", "_test",
)
_TEMP_SCENE_STEM_RE = re.compile(r"^temp(?:\d+[a-z]*)?$", re.IGNORECASE)

SIBLING_LANG_TOKENS = {
    "fr", "de", "es", "es_sv", "es_latam", "es_419", "ru", "it", "pt", "pt_br", "pt_pt",
    "ja", "jp", "zh", "zh_cn", "zh_tw", "zh_hans", "zh_hant", "hans", "hant", "ch", "ko",
    "pl", "po", "tr", "nl", "uk", "cs", "hu", "sv", "no", "nb", "nb_no", "nn", "da", "fi",
    "el", "th", "vi", "id", "ar", "ca", "eu", "gl", "ro", "bg", "hr", "sk", "sl", "sr",
    "he", "fa", "hi", "ms", "tl", "fil", "eo", "ta", "bn", "mr", "te", "kn", "ml", "gu",
    "pa", "si", "ne", "my", "km", "lo", "ka", "hy", "az", "uz", "kk", "ky", "tg", "tk",
    "mn", "am", "sw", "af", "sq", "bs", "mk", "be", "et", "lv", "lt", "is", "ga", "cy",
    "gd", "mt", "lb",
    "french", "german", "spanish", "russian", "italian", "portuguese", "norwegian", "bokmal",
    "japanese", "chinese", "korean", "polish", "turkish", "dutch", "arabic", "esperanto", "tamil",
}
ENGLISH_TOKENS = {"en", "en_us", "en-us", "en_gb", "en-gb", "eng", "english"}
LANG_DIR_KEYWORDS = ("translation", "locale", "localiz", "lang", "i18n", "dialog", "text")
LANG_NAME_KEYWORDS = ("english", "messages", "strings", "localization", "dialogue", "dialog", "ui", "locale")


def is_translatable_value(key: str, value: str) -> bool:
    """تحديد هل القيمة نص بشري قابل للترجمة في Godot أم رمز/مسار/عقدة تقنية."""
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not stripped:
        return False

    if ARABIC_CHAR_RE.search(stripped):
        return False
    if not ASCII_LETTER_RE.search(stripped):
        return False

    key_low = (key or "").lower()
    if key_low.endswith(IGNORED_KEY_SUFFIXES):
        return False

    if GODOT_URI_RE.match(stripped):
        return False
    if NODE_PATH_RE.match(stripped):
        return False
    if INPUT_ACTION_RE.match(stripped):
        return False
    if CALLBACK_OR_SIGNAL_RE.match(stripped):
        return False
    if URL_RE.match(stripped):
        return False
    if HEX_COLOR_RE.match(stripped):
        return False
    if ASSET_OR_SCENE_EXT_RE.search(stripped) and " " not in stripped:
        return False

    # التحقق من بقاء حروف بشرية فعلية بعد إزالة الوسوم والمتغيرات (BBCode و {var})
    without_tokens = STRIP_TOKENS_RE.sub("", stripped).strip()
    if not without_tokens or not ASCII_LETTER_RE.search(without_tokens):
        return False

    if " " not in stripped and TECH_ID_NO_SPACE_RE.match(stripped):
        return False

    return True


def _extract_stem_tokens(rel_path: str) -> List[str]:
    norm = rel_path.replace("\\", "/").lower()
    base = os.path.basename(norm)
    # إزالة امتدادين متتاليين مثل strings.en.translation أو messages.en.po
    parts = [p for p in re.split(r"[/._\-]+", base) if p]
    return parts


def _score_godot_candidate(
    rel_path: str,
    ext: str,
    total_entries: int,
    translatable_entries: int,
    hinted_res_paths: Set[str],
    res_path: Optional[str] = None,
) -> Tuple[int, List[str]]:
    """حساب درجة الثقة لملف ترجمة Godot مع ذكر الأسباب."""
    reasons: List[str] = []
    if translatable_entries <= 0:
        return 10, ["لا يحتوي على نصوص بشرية قابلة للترجمة"]

    base_scores = {
        ".po": 72,
        ".csv": 68,
        ".tsv": 65,
        ".translation": 66,
        ".dtl": 70,
        ".dialogue": 70,
        ".dch": 68,
        ".tres": 60,
        ".pot": 56,
        ".json": 48,
        ".yaml": 46,
        ".yml": 46,
        ".ini": 40,
        ".txt": 35,
    }
    score = base_scores.get(ext, 30)
    reasons.append(f"صيغة Godot ({ext}): {translatable_entries}/{total_entries} نص قابل للترجمة")

    low_rel = rel_path.replace("\\", "/").lower()
    if any(k in low_rel for k in LANG_DIR_KEYWORDS):
        score += 14
        reasons.append("يقع داخل مسار/مجلد ترجمة قياسي")

    tokens = _extract_stem_tokens(rel_path)
    # تجاهل الامتداد الأخير عند فحص الرموز اللغوية
    stem_tokens = tokens[:-1] if len(tokens) > 1 else tokens

    is_english = any(t in ENGLISH_TOKENS for t in stem_tokens)
    is_sibling = any(t in SIBLING_LANG_TOKENS for t in stem_tokens)

    if is_english:
        score += 15
        reasons.append("اسم الملف يشير إلى اللغة الإنجليزية المصدر")
    elif is_sibling:
        score -= 55
        reasons.append("اسم الملف يشير إلى لغة ثانية غير الإنجليزية (تم خفض الأولوية)")
    elif any(k in low_rel for k in LANG_NAME_KEYWORDS):
        score += 10
        reasons.append("اسم ملف ترجمة عام")

    if res_path and res_path.lower() in hinted_res_paths:
        score += 18
        reasons.append("مُسجل في إعدادات locale/translations داخل project.godot")

    if ".godot/imported/" in low_rel or ".import/" in low_rel:
        score -= 12

    if ext == ".pot" and not is_english:
        score -= 5

    score = max(0, min(100, score))
    if is_sibling and not is_english:
        score = min(score, 40)
    return score, reasons


def _parse_entries_from_bytes(
    ext: str,
    raw_bytes: bytes,
    prefer_msgid: bool = False,
) -> Optional[Tuple[List[Tuple[str, str]], bool]]:
    """تحليل بايتات ملف نصي أو مورد ترجمة في الذاكرة دون كتابة على القرص."""
    if ext in (".translation", ".tres"):
        parsed = extract_translation_resource_entries(raw_bytes)
        if not parsed:
            return None
        locale, pairs = parsed
        sample_text = "\n".join(v for _, v in pairs[:50])
        has_arabic = calculate_arabic_ratio(sample_text) > 0.05
        return pairs, has_arabic

    enc = detect_bytes_encoding(raw_bytes)
    text = raw_bytes.decode(enc, errors="replace")
    has_arabic = calculate_arabic_ratio(text[:200000]) > 0.05

    if ext in (".po", ".pot"):
        import tempfile

        handler = PoFormatHandler()
        with tempfile.NamedTemporaryFile("wb", suffix=ext, delete=False) as tf:
            tf.write(raw_bytes)
            tmp_path = tf.name
        try:
            doc = handler.load(tmp_path, prefer_msgid=prefer_msgid)
            return [(k, v) for _, k, v in doc.entries], has_arabic
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    if ext in (".csv", ".tsv"):
        import tempfile

        handler = CsvFormatHandler()
        with tempfile.NamedTemporaryFile("wb", suffix=ext, delete=False) as tf:
            tf.write(raw_bytes)
            tmp_path = tf.name
        try:
            doc = handler.load(tmp_path)
            return [(k, v) for _, k, v in doc.entries], has_arabic
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    if ext == ".json":
        import json

        try:
            data = json.loads(clean_jsonc(text))
            flat = flatten_json_strings(data)
            return [(k, v) for _, k, v in flat], has_arabic
        except Exception:
            return None

    if ext in (".dtl", ".dialogue"):
        from engines.godot.scene_parser import extract_dialogue_manager_entries, extract_dtl_entries

        records = (
            extract_dtl_entries(text) if ext == ".dtl" else extract_dialogue_manager_entries(text)
        )
        return [(key, core) for _, key, _, core, _ in records], has_arabic

    if ext == ".dch":
        from engines.godot.scene_parser import extract_dch_entries

        records = extract_dch_entries(text)
        return [(key, val) for _, key, _, _, val in records], has_arabic

    if ext in (".ini", ".txt", ".yaml", ".yml"):
        fmt_key = "yaml" if ext in (".yaml", ".yml") else "ini"
        handler = get_format_handler(fmt_key)
        if handler is None:
            return None
        import tempfile

        with tempfile.NamedTemporaryFile("wb", suffix=ext, delete=False) as tf:
            tf.write(raw_bytes)
            tmp_path = tf.name
        try:
            doc = handler.load(tmp_path)
            return [(k, v) for _, k, v in doc.entries], has_arabic
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass

    return None


def _is_backup_or_temp_res_path(res_path: str) -> bool:
    low = res_path.replace("\\", "/").lower()
    if any(tok in low for tok in _BACKUP_OR_TEMP_PATH_TOKENS):
        return True
    stem = os.path.splitext(os.path.basename(low))[0]
    return bool(_TEMP_SCENE_STEM_RE.fullmatch(stem))


def _is_addon_res_path(res_path: str) -> bool:
    low = res_path.replace("\\", "/").lower()
    return low.startswith("res://addons/") or "/addons/" in low


def _is_non_english_translation_path(rel_or_res: str) -> bool:
    tokens = _extract_stem_tokens(rel_or_res)
    stem_tokens = tokens[:-1] if len(tokens) > 1 else tokens
    is_english = any(t in ENGLISH_TOKENS for t in stem_tokens)
    is_sibling = any(t in SIBLING_LANG_TOKENS for t in stem_tokens)
    return is_sibling and not is_english


def collect_pck_covered_translation_strings(pck: PckInfo) -> Set[str]:
    """جمع مفاتيح ونصوص الترجمة الإنجليزية من حزمة .pck لمنع تكرارها أثناء مسح مشاهد .tscn."""
    covered: Set[str] = set()
    sibling_po_fallback: List[PckEntry] = []
    for entry in pck.entries:
        if entry.encrypted:
            continue
        ext = os.path.splitext(entry.res_path.lower())[1]
        if ext not in (".translation", ".po", ".csv", ".tsv"):
            continue
        if _is_non_english_translation_path(entry.res_path):
            if ext == ".po":
                sibling_po_fallback.append(entry)
            continue
        raw_bytes = read_pck_entry_bytes(pck, entry)
        if not raw_bytes:
            continue
        parsed = _parse_entries_from_bytes(ext, raw_bytes)
        if not parsed:
            continue
        pairs, _ = parsed
        for k, v in pairs:
            ks = str(k) if k is not None else ""
            vs = str(v) if v is not None else ""
            if ks.strip():
                covered.add(ks)
            if vs.strip():
                covered.add(vs)
    if not covered and sibling_po_fallback:
        for entry in sibling_po_fallback[:3]:
            raw_bytes = read_pck_entry_bytes(pck, entry)
            if not raw_bytes:
                continue
            parsed = _parse_entries_from_bytes(".po", raw_bytes, prefer_msgid=True)
            if not parsed:
                continue
            pairs, _ = parsed
            for k, v in pairs:
                ks = str(k) if k is not None else ""
                vs = str(v) if v is not None else ""
                if ks.strip():
                    covered.add(ks)
                if vs.strip():
                    covered.add(vs)
            if covered:
                break
    return covered


class GodotLanguageScanner:
    """يمسح ملفات الترجمة الخارجية وحزم .pck (المستقلة والمدمجة) لمحرك Godot."""

    def _collect_project_hints(
        self,
        game_dir: str,
        pcks: List[PckInfo],
    ) -> Tuple[Set[str], List[str]]:
        hinted_res: Set[str] = set()
        hints: List[str] = []

        def _record_project_meta(meta: Dict, source_label: str) -> None:
            if meta.get("name"):
                hints.append(f"{source_label}Project: {meta['name']}")
            for rp in meta.get("translations", []):
                norm = normalize_res_path(rp)
                hinted_res.add(norm.lower())
                hints.append(f"{source_label}locale/translations: {norm}")
            if meta.get("custom_theme"):
                hints.append(f"{source_label}Custom Theme: {meta['custom_theme']} (سيتم توفير تغطية عربية في override.cfg)")
            if str(meta.get("text_driver") or "").lower() == "fallback":
                hints.append(f"{source_label}تحذير: rendering/text_driver=Fallback (قد لا يدعم تشكيل العربية دون TextServer Advanced)")

        proj_path = os.path.join(game_dir, "project.godot")
        if os.path.isfile(proj_path):
            try:
                with open(proj_path, "r", encoding="utf-8-sig", errors="replace") as f:
                    _record_project_meta(parse_project_godot_text(f.read()), "")
            except OSError:
                pass

        for pck in pcks:
            kind = "Embedded PCK" if pck.is_embedded else "PCK"
            hints.append(
                f"{kind} v{pck.pack_format_version} (Godot {pck.godot_major}.{pck.godot_minor}.{pck.godot_patch}): "
                f"{len(pck.entries)} ملف"
            )
            if pck.dir_encrypted:
                hints.append(f"تحذير: فهرس الحزمة {os.path.basename(pck.container_path)} مشفّر (PACK_DIR_ENCRYPTED).")
                continue
            enc_count = sum(1 for e in pck.entries if e.encrypted)
            if enc_count:
                hints.append(f"تنبيه: {enc_count} ملف(ملفات) مشفّرة داخل {os.path.basename(pck.container_path)}.")
            font_paths_seen: Set[str] = set()
            for e in pck.entries:
                low_e = e.res_path.lower()
                if low_e.endswith((".ttf", ".otf")):
                    font_paths_seen.add(low_e)
                elif low_e.endswith((".ttf.import", ".otf.import")):
                    font_paths_seen.add(low_e[:-7])
            font_count = len(font_paths_seen)
            if font_count:
                hints.append(
                    f"الخطوط داخل الحزمة ({os.path.basename(pck.container_path)}): {font_count} ملف خط (.ttf/.otf) سيتم توفير بديل عربي لها في arabic_patch.pck."
                )
            for entry in pck.entries:
                low_res = entry.res_path.lower()
                if low_res == "res://project.godot":
                    raw = read_pck_entry_bytes(pck, entry)
                    _record_project_meta(parse_project_godot_text(raw.decode("utf-8-sig", errors="replace")), "PCK ")
                elif low_res == "res://project.binary":
                    raw = read_pck_entry_bytes(pck, entry)
                    _record_project_meta(parse_project_binary(raw), "PCK ")

        return hinted_res, hints

    def scan(self, engine: EngineInfo) -> Tuple[List[CandidateFile], List[str]]:
        from engines.godot.gdscript_parser import (
            extract_translatable_gd_entries,
            extract_translatable_gdc_entries,
        )
        from engines.godot.scene_parser import (
            collect_tscn_script_references,
            extract_scn_entries,
            extract_tscn_entries,
            resolve_remap_target_path,
        )

        candidates: List[CandidateFile] = []
        abs_dir = os.path.abspath(engine.game_dir)

        pck_files, exe_files, _ = find_godot_containers(abs_dir)
        pcks: List[PckInfo] = []
        for p in pck_files + exe_files:
            info = parse_pck_header_and_entries(p)
            if info is not None:
                pcks.append(info)

        hinted_res, hints = self._collect_project_hints(abs_dir, pcks)
        has_standard_l10n = False
        covered_translation_strings: Set[str] = set()

        # 1. مسح الملفات الخارجية على القرص
        external_res_seen: Set[str] = set()
        for root, dirs, files in os.walk(abs_dir):
            dirs[:] = [d for d in sorted(dirs) if d.lower() not in IGNORED_DISK_DIRS]
            for fname in sorted(files):
                low = fname.lower()
                if low in IGNORED_DISK_FILES:
                    continue
                ext = os.path.splitext(low)[1]
                if ext not in TEXT_FILE_EXTS:
                    continue
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, abs_dir).replace(os.sep, "/")
                res_path = normalize_res_path(rel_path)

                fmt = ext.lstrip(".")
                handler = get_format_handler(fmt)
                if handler is None:
                    continue
                try:
                    doc = handler.load(full_path)
                except Exception:
                    continue

                total_entries = len(doc.entries)
                trans_entries = sum(
                    1 for _, flat_key, val in doc.entries if is_translatable_value(flat_key, val)
                )
                score, reasons = _score_godot_candidate(
                    rel_path, ext, total_entries, trans_entries, hinted_res, res_path=res_path
                )
                contains_arabic = is_file_likely_arabic(full_path)
                if contains_arabic:
                    reasons.append("يحتوي على نصوص عربية مسبقاً")

                if score >= 45 and trans_entries > 0:
                    if ext in _UI_TABLE_EXTS:
                        has_standard_l10n = True
                    if ext in (".po", ".csv", ".tsv") and not _is_non_english_translation_path(rel_path):
                        for _, k, v in doc.entries:
                            if k:
                                covered_translation_strings.add(str(k).strip().lower())
                            if v:
                                covered_translation_strings.add(str(v).strip().lower())

                external_res_seen.add(res_path.lower())
                candidates.append(
                    CandidateFile(
                        path=full_path,
                        relative_path=rel_path,
                        format_name=fmt,
                        score=score,
                        reasons=reasons,
                        dll_matched=res_path.lower() in hinted_res,
                        contains_arabic=contains_arabic,
                        total_entries=total_entries,
                        translatable_entries=trans_entries,
                        skip_backup=False,
                    )
                )

        # 2. مسح الموارد المعبأة داخل .pck / .exe بدون تعديل الحزمة الأصلية
        for pck in pcks:
            pck_rel = os.path.relpath(pck.container_path, abs_dir).replace(os.sep, "/")
            packed_stems_with_source: Set[str] = set()
            for entry in pck.entries:
                ext = os.path.splitext(entry.res_path.lower())[1]
                if ext in (".po", ".csv", ".tsv", ".pot"):
                    packed_stems_with_source.add(entry.res_path.lower().rsplit(".", 1)[0])

            # المرحلة أ: ملفات الترجمة القياسية وحوارات Dialogic / Dialogue Manager
            pck_po_fallback_candidates: List[Tuple[CandidateFile, List[Tuple[str, str]]]] = []
            for entry in pck.entries:
                if entry.encrypted:
                    continue
                ext = os.path.splitext(entry.res_path.lower())[1]
                if ext not in _STANDARD_PACKED_EXTS:
                    continue
                low_res = entry.res_path.lower()
                if _is_addon_res_path(entry.res_path) and low_res not in hinted_res:
                    continue
                if ext == ".translation":
                    base_stem = low_res.rsplit(".", 1)[0]
                    if base_stem in packed_stems_with_source or (
                        (".godot/imported/" in low_res or ".import/" in low_res)
                        and any(os.path.basename(stem) in low_res for stem in packed_stems_with_source)
                    ):
                        continue
                if low_res in external_res_seen:
                    continue

                raw_bytes = read_pck_entry_bytes(pck, entry)
                if not raw_bytes:
                    continue
                is_sibling_po = ext == ".po" and _is_non_english_translation_path(entry.res_path)
                parsed = _parse_entries_from_bytes(ext, raw_bytes, prefer_msgid=is_sibling_po)
                if not parsed:
                    continue
                pairs, has_arabic = parsed
                if ext == ".translation" and not pairs:
                    hints.append(
                        f"تنبيه Godot: المورد '{entry.res_path}' داخل {pck_rel} يستخدم OptimizedTranslation مضغوط بـ SMAZ بدون ملف .po/.csv مصدري."
                    )
                    continue
                total_entries = len(pairs)
                trans_entries = sum(1 for k, v in pairs if is_translatable_value(k, v))

                rel_display = f"{pck_rel}::{entry.res_path}"
                score, reasons = _score_godot_candidate(
                    entry.res_path,
                    ext,
                    total_entries,
                    trans_entries,
                    hinted_res,
                    res_path=entry.res_path,
                )
                reasons.insert(0, f"مستخرج من حزمة Godot ({pck_rel})")
                if has_arabic:
                    reasons.append("يحتوي على نصوص عربية مسبقاً")

                if score >= 45 and trans_entries > 0:
                    if ext in _UI_TABLE_EXTS:
                        has_standard_l10n = True
                    if ext in (".translation", ".po", ".csv", ".tsv") and not _is_non_english_translation_path(entry.res_path):
                        for k, v in pairs:
                            if k and str(k).strip():
                                covered_translation_strings.add(str(k))
                            if v and str(v).strip():
                                covered_translation_strings.add(str(v))

                cand = CandidateFile(
                    path=f"{pck.container_path}::{entry.res_path}",
                    relative_path=rel_display,
                    format_name="godot_pck",
                    score=score,
                    reasons=reasons,
                    dll_matched=low_res in hinted_res,
                    contains_arabic=has_arabic,
                    total_entries=total_entries,
                    translatable_entries=trans_entries,
                    skip_backup=True,
                )
                candidates.append(cand)
                if is_sibling_po and trans_entries > 0:
                    pck_po_fallback_candidates.append((cand, pairs))

            if not has_standard_l10n and pck_po_fallback_candidates:
                pck_po_fallback_candidates.sort(
                    key=lambda item: (-item[0].translatable_entries, item[0].relative_path)
                )
                top_cand, top_pairs = pck_po_fallback_candidates[0]
                top_cand.score = 88
                top_cand.reasons.append(
                    "قالب Gettext (.po): استخدام المفاتيح الإنجليزية (msgid) لعدم وجود ملف en.po"
                )
                has_standard_l10n = True
                for k, v in top_pairs:
                    if k:
                        covered_translation_strings.add(str(k).strip().lower())
                    if v:
                        covered_translation_strings.add(str(v).strip().lower())

            # المرحلة ب: السكربتات (.gdc / .gd) ومشاهد (.tscn / .scn) مع رسم مرجعية المشاهد
            script_refs = collect_tscn_script_references(pck)
            pck_by_res_lower: Dict[str, PckEntry] = {
                e.res_path.lower(): e for e in pck.entries
            }
            remapped_scn_lows: Set[str] = set()
            for e in pck.entries:
                if e.encrypted or not e.res_path.lower().endswith(".tscn.remap"):
                    continue
                remap_raw = read_pck_entry_bytes(pck, e)
                if not remap_raw:
                    continue
                tgt = resolve_remap_target_path(remap_raw.decode("utf-8-sig", errors="replace"))
                if tgt:
                    remapped_scn_lows.add(normalize_res_path(tgt).lower())

            diff_scripts_found = 0
            active_scenes_found = 0
            binary_scenes_found = 0

            for entry in pck.entries:
                if entry.encrypted:
                    continue
                low_res = entry.res_path.lower()
                if low_res in external_res_seen or _is_addon_res_path(entry.res_path):
                    continue
                ext = os.path.splitext(low_res)[1]

                if ext in (".gdc", ".gd"):
                    if ext == ".gdc":
                        is_sibling, items, used_diff = extract_translatable_gdc_entries(
                            pck, entry, covered_strings=covered_translation_strings
                        )
                    else:
                        is_sibling, items, used_diff, _ = extract_translatable_gd_entries(
                            pck, entry, covered_strings=covered_translation_strings
                        )

                    if is_sibling or not items:
                        continue

                    refs = script_refs.get(low_res, [])
                    referenced_only_by_backup = bool(refs) and all(
                        _is_backup_or_temp_res_path(r) for r in refs
                    )
                    is_backup_script = referenced_only_by_backup or _is_backup_or_temp_res_path(entry.res_path)
                    trans_entries = len(items)

                    if not is_backup_script and not used_diff and has_standard_l10n and trans_entries < 3:
                        continue

                    rel_display = f"{pck_rel}::{entry.res_path}"
                    reasons = [f"مستخرج من حزمة Godot ({pck_rel})"]

                    if is_backup_script:
                        score = 15
                        reasons.append("سكربت مرتبط بمشهد احتياطي أو مهمل فقط (تم استبعاده)")
                    elif used_diff:
                        score = 74
                        if any(k in low_res for k in LANG_DIR_KEYWORDS):
                            score += 14
                        if any(not _is_backup_or_temp_res_path(r) for r in refs):
                            score += 6
                        score = min(100, score)
                        diff_scripts_found += 1
                        reasons.append(
                            f"سكربت حوارات متعدد اللغات ({ext}) مع حماية تفاضلية للأشقاء: {trans_entries} نص"
                        )
                    else:
                        score = 44 + min(18, trans_entries)
                        if any(k in low_res for k in ("dialog", "story", "ui", "menu", "text")):
                            score += 10
                        score = min(100, score)
                        reasons.append(
                            f"سكربت ({ext}) يحتوي على نصوص بشرية آمنة: {trans_entries} نص"
                        )

                    sample_txt = "\n".join(v for _, _, v in items[:50])
                    has_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")

                    candidates.append(
                        CandidateFile(
                            path=f"{pck.container_path}::{entry.res_path}",
                            relative_path=rel_display,
                            format_name="godot_pck",
                            score=score,
                            reasons=reasons,
                            dll_matched=low_res in hinted_res,
                            contains_arabic=has_arabic,
                            total_entries=trans_entries,
                            translatable_entries=trans_entries,
                            skip_backup=True,
                        )
                    )

                elif ext == ".tscn":
                    if _is_backup_or_temp_res_path(entry.res_path):
                        continue
                    raw_bytes = read_pck_entry_bytes(pck, entry)
                    if not raw_bytes:
                        continue
                    txt = raw_bytes.decode("utf-8-sig", errors="replace")
                    spans = extract_tscn_entries(txt, covered_strings=covered_translation_strings)
                    trans_entries = len(spans)
                    if trans_entries == 0:
                        continue
                    if has_standard_l10n and trans_entries < 2:
                        continue

                    score = 50 + min(22, trans_entries)
                    if any(k in low_res for k in ("rooms/", "scenes/", "ui/", "menu/", "dialog/")):
                        score += 6
                    score = min(100, score)
                    active_scenes_found += 1

                    rel_display = f"{pck_rel}::{entry.res_path}"
                    sample_txt = "\n".join(sp.value for sp in spans[:50])
                    has_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                    reasons = [
                        f"مستخرج من حزمة Godot ({pck_rel})",
                        f"مشهد واجهة/قصة (.tscn) غير مغطى بملفات الترجمة: {trans_entries} نص",
                    ]
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")

                    candidates.append(
                        CandidateFile(
                            path=f"{pck.container_path}::{entry.res_path}",
                            relative_path=rel_display,
                            format_name="godot_pck",
                            score=score,
                            reasons=reasons,
                            dll_matched=low_res in hinted_res,
                            contains_arabic=has_arabic,
                            total_entries=trans_entries,
                            translatable_entries=trans_entries,
                            skip_backup=True,
                        )
                    )

                elif low_res.endswith(".tscn.remap") or ext == ".scn":
                    if low_res.endswith(".tscn.remap"):
                        logical_res = entry.res_path[:-6]
                        if logical_res.lower() in external_res_seen or _is_backup_or_temp_res_path(logical_res):
                            continue
                        remap_bytes = read_pck_entry_bytes(pck, entry)
                        if not remap_bytes:
                            continue
                        tgt_res = resolve_remap_target_path(
                            remap_bytes.decode("utf-8-sig", errors="replace")
                        )
                        if not tgt_res:
                            continue
                        scn_entry = pck_by_res_lower.get(normalize_res_path(tgt_res).lower())
                        if scn_entry is None or scn_entry.encrypted:
                            continue
                        scn_bytes = read_pck_entry_bytes(pck, scn_entry)
                    else:
                        if (
                            ".godot/exported/" in low_res
                            or ".godot/imported/" in low_res
                            or low_res in remapped_scn_lows
                            or _is_backup_or_temp_res_path(entry.res_path)
                        ):
                            continue
                        scn_bytes = read_pck_entry_bytes(pck, entry)

                    if not scn_bytes:
                        continue
                    scn_items = extract_scn_entries(
                        scn_bytes, covered_strings=covered_translation_strings
                    )
                    trans_entries = len(scn_items)
                    if trans_entries == 0:
                        continue
                    if has_standard_l10n and trans_entries < 2:
                        continue

                    score = 50 + min(22, trans_entries)
                    if any(k in low_res for k in ("rooms/", "scenes/", "ui/", "menu/", "dialog/")):
                        score += 6
                    score = min(100, score)
                    binary_scenes_found += 1

                    rel_display = f"{pck_rel}::{entry.res_path}"
                    sample_txt = "\n".join(val for _, _, val in scn_items[:50])
                    has_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                    reasons = [
                        f"مستخرج من حزمة Godot ({pck_rel})",
                        f"مشهد واجهة/قصة ثنائي (.scn) غير مغطى بملفات الترجمة: {trans_entries} نص",
                    ]
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")

                    candidates.append(
                        CandidateFile(
                            path=f"{pck.container_path}::{entry.res_path}",
                            relative_path=rel_display,
                            format_name="godot_pck",
                            score=score,
                            reasons=reasons,
                            dll_matched=low_res in hinted_res,
                            contains_arabic=has_arabic,
                            total_entries=trans_entries,
                            translatable_entries=trans_entries,
                            skip_backup=True,
                        )
                    )

            if diff_scripts_found:
                hints.append(
                    f"الحوارات البرمجية ({pck_rel}): اكتُشف {diff_scripts_found} سكربت متعدد اللغات عبر التحليل التفاضلي."
                )
            if active_scenes_found:
                hints.append(
                    f"المشاهد النصية ({pck_rel}): اكتُشف {active_scenes_found} مشهد (.tscn) يحتوي نصوصاً غير مغطاة بملفات الترجمة."
                )
            if binary_scenes_found:
                hints.append(
                    f"المشاهد الثنائية ({pck_rel}): اكتُشف {binary_scenes_found} مشهد واجهة ثنائي (.scn) سيتم ترجمته تلقائياً عبر ملفات .ar.po دون تعديل الأصل."
                )

        candidates.sort(key=lambda c: (-c.score, -c.translatable_entries, c.relative_path))
        return candidates, hints
