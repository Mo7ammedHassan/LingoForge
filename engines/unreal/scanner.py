# -*- coding: utf-8 -*-
"""ماسح ومصفّي ملفات اللغة لمحرك Unreal Engine (.locres وملفات النصوص الخارجية والمضمّنة في .pak)."""

from contextlib import ExitStack
import os
import re
import tempfile
from typing import List, Optional, Set, Tuple

from core.backup import calculate_arabic_ratio
from core.models import CandidateFile, EngineInfo
from engines.unreal.detector import find_unreal_layout
from engines.unreal.exe_loctext_extractor import extract_unreal_exe_loctext
from engines.unreal.iostore_parser import (
    IoStoreContainer,
    _open_ucas_handles,
    parse_iostore_container,
    read_iostore_entry_bytes,
)
from engines.unreal.uasset_datatable import extract_unreal_datatable_strings
from engines.unreal.uasset_ftext_extractor import extract_unreal_uasset_ftexts
from engines.unreal.pak_parser import (
    PakInfo,
    inspect_uasset_bytes,
    pak_patch_priority,
    parse_pak_header_and_entries,
    parse_utoc_header,
    read_pak_entry_bytes,
)
from formats.base import detect_bytes_encoding
from formats.locres_handler import LocresData, parse_locmeta_bytes, parse_locres_bytes
from formats.registry import get_format_handler


ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF\uFE70-\uFEFF]")
ASCII_LETTER_RE = re.compile(r"[A-Za-z]")

UE_ASSET_URI_RE = re.compile(
    r"^(?:/Game/|/Engine/|/Script/|[A-Za-z0-9_]+'/Game/|[A-Za-z0-9_]+'/Engine/)",
    re.IGNORECASE,
)
UE_EXT_RE = re.compile(
    r"\.(?:uasset|umap|uexp|ubulk|pak|sig|utoc|ucas|locres|locmeta|"
    r"png|jpe?g|webp|tga|bmp|wav|mp3|ogg|ttf|otf|ini|cfg|dll|exe)$",
    re.IGNORECASE,
)
URL_RE = re.compile(r"^(?:https?://|file://|mailto:)", re.IGNORECASE)
HEX_COLOR_RE = re.compile(r"^#?[0-9a-fA-F]{6,8}$")
TECH_ID_NO_SPACE_RE = re.compile(
    r"^(?:[a-z]+_[a-z0-9_]+|[A-Z]+_[A-Z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*|[a-z0-9_]+(?:\.[a-z0-9_]+)+|BP_[A-Za-z0-9_]+|UI_[A-Za-z0-9_]+|E_[A-Za-z0-9_]+)$"
)
STRIP_TOKENS_RE = re.compile(
    r"\{[A-Za-z0-9_]+(?::[^}\n]+)?\}\|(?:plural|gender|ordinal|hpp)\([^)\n]+\)|"
    r"\{[A-Za-z0-9_]+(?::[^}\n]+)?\}|<[^>]+>|%(?:(?:[0-9]+\$)?[-+0#]*[0-9]*(?:\.[0-9]+)?[sdifuxXoOgGc%]|[0-9]+)|\\n|\\t"
)

IGNORED_KEY_SUFFIXES = (
    ".path",
    ".asset",
    ".asset_path",
    ".class",
    ".blueprint",
    ".sound",
    ".texture",
    ".material",
    ".mesh",
    ".animation",
    ".widget",
    ".tag",
    ".gameplay_tag",
)

ENGLISH_TOKENS = {"en", "en_us", "en-us", "en_gb", "en-gb", "eng", "english"}
SIBLING_LANG_TOKENS = {
    "fr", "fr_fr", "fr-fr", "fr-ca", "fr_ca",
    "de", "de_de", "de-de", "de-at", "de-ch",
    "es", "es_es", "es-es", "es-419", "es-mx", "es_mx",
    "ru", "ru_ru", "ru-ru",
    "it", "it-ch",
    "pt", "pt_br", "pt-br", "pt-pt", "pt_pt",
    "ja", "ja-jp", "jp",
    "zh", "zh_cn", "zh-cn", "zh-hans", "zh-hant", "zh_tw", "zh-tw", "zh-hk", "zh_hk", "zh-sg", "zh_sg",
    "ko", "ko-kr",
    "pl", "pl-pl", "tr", "tr-tr", "nl", "nl-be", "uk", "cs", "hu", "sv",
    "no", "nb", "nn", "da", "fi", "el", "th", "th-th", "vi", "vi-vn", "id", "id-id",
    "ms", "ms-my", "fil", "fil-ph", "tl", "hi", "hi-in",
    "bn", "ta", "te", "ur", "fa", "he", "iw",
    "ro", "bg", "hr", "sr", "sk", "sl", "lt", "lv", "et",
    "ca", "eu", "gl", "is", "af", "sw", "km", "lo", "my", "ka", "hy", "az", "kk", "uz", "mn",
    "be", "mk", "sq", "bs", "cy", "ga", "mt",
    "ar", "ar_sa", "ar-sa",
    "french", "german", "spanish", "russian", "italian", "portuguese",
    "japanese", "chinese", "korean", "polish", "turkish", "dutch", "arabic",
    "malay", "filipino", "hindi", "indonesian", "vietnamese", "thai",
}

BCP47_CULTURE_RE = re.compile(
    r"^(?P<lang>[a-z]{2,3})[-_](?:[a-z]{2}|[0-9]{3}|hans|hant|latn|cyrl|arab)(?:[-_](?:[a-z]{2}|[0-9]{3}))?$"
)
AMBIGUOUS_SHORT_WORDS = {
    "id", "it", "no", "hi", "is", "he", "my", "be", "or", "so", "in",
    "at", "as", "by", "do", "go", "if", "me", "of", "on", "to", "up", "us", "we",
}

TEXT_DATA_EXTS = {".csv", ".tsv", ".json", ".po", ".ini", ".txt", ".yaml", ".yml"}
PACKED_TEXT_PATH_HINTS = (
    "localization", "language", "locale", "dialog", "dialogue",
    "subtitle", "strings", "/text/", "/data/",
)
IGNORED_TEXT_BASENAMES = (
    "default", "base", "compat", "engine", "manifest", "assetregistry", "shader",
)
ARABIC_FONT_TOKENS = (
    "arabic", "noto", "ibmplexsansarabic",
    "cairo", "tajawal", "amiri", "tahoma", "arial", "naskh", "kufi",
)
UASSET_INSPECT_KEYWORDS = (
    "localization", "stringtable", "strings", "dialog", "dialogue",
    "subtitle", "text", "data", "font", "slate", "/ui/",
    "/st_", "/dt_", "/f_",
)


def _is_arabic_font_name(name: str) -> bool:
    low = name.lower()
    if "notosansarabic" in low or ("noto" in low and "arab" in low):
        return True
    if "notonaskharabic" in low or "notokufiarabic" in low:
        return True
    return any(tok in low for tok in ("arabic", "ibmplexsansarabic", "cairo", "tajawal", "amiri", "tahoma", "arial"))


def _is_candidate_uasset_for_inspection(internal_path: str) -> bool:
    low = internal_path.replace("\\", "/").lower()
    if not low.endswith(".uasset"):
        return False
    base = os.path.basename(low)
    return base.startswith(("st_", "dt_", "f_", "font")) or any(
        kw in low for kw in UASSET_INSPECT_KEYWORDS
    )


def is_translatable_value(key: str, value: str) -> bool:
    """تحديد هل القيمة نص بشري قابل للترجمة في Unreal Engine أم مسار أصل/معرّف تقني."""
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

    if UE_ASSET_URI_RE.match(stripped):
        return False
    if URL_RE.match(stripped):
        return False
    if HEX_COLOR_RE.match(stripped):
        return False
    if UE_EXT_RE.search(stripped) and " " not in stripped:
        return False

    without_tokens = STRIP_TOKENS_RE.sub("", stripped).strip()
    if not without_tokens or not ASCII_LETTER_RE.search(without_tokens):
        return False

    if " " not in stripped and TECH_ID_NO_SPACE_RE.match(stripped):
        return False

    return True


def _is_plugin_localization_path(rel_path: str) -> bool:
    """تحديد ما إذا كان المسار يقع داخل مجلد إضافات (Plugins) وليس النصوص الأساسية للمشروع."""
    internal = "/" + rel_path.split("::")[-1].replace("\\", "/").lstrip("/").lower()
    return "/plugins/" in internal


def _is_engine_internal_path(rel_path: str) -> bool:
    """تحديد ما إذا كان المسار تابعاً لمحرك Unreal نفسه أو إضافاته وليس لنصوص المشروع."""
    internal = rel_path.split("::")[-1].replace("\\", "/").lstrip("/").lower()
    norm = "/" + internal
    return (
        internal.startswith(("engine/content/", "engine/config/", "engine/plugins/"))
        or "/engine/content/localization/" in internal
        or "/engine/config/" in internal
        or "/engine/plugins/" in internal
        or any(
            tok in norm
            for tok in (
                "/plugins/onlinesubsystem",
                "/plugins/online/",
                "/plugins/onlineframework/",
                "/plugins/runtime/httpchunkinstaller/",
                "/plugins/eos",
            )
        )
    )


def _extract_path_tokens(rel_path: str) -> List[str]:
    norm = rel_path.split("::")[-1].replace("\\", "/").lower()
    segs = [s for s in norm.split("/") if s]
    tokens: List[str] = []
    for idx, seg in enumerate(segs):
        is_filename = idx == len(segs) - 1
        stem = seg.rsplit(".", 1)[0] if "." in seg else seg
        if not stem:
            continue
        tokens.append(stem)
        m_bcp = BCP47_CULTURE_RE.match(stem)
        if m_bcp:
            tokens.append(m_bcp.group("lang"))
        for part in re.split(r"[._-]+", stem):
            if not part or part == stem:
                continue
            if is_filename and part in AMBIGUOUS_SHORT_WORDS:
                continue
            tokens.append(part)
    return tokens


def _count_locres_entries(locres: LocresData) -> Tuple[int, int, bool]:
    total = 0
    translatable = 0
    samples: List[str] = []
    for ns in locres.namespaces:
        for entry in ns.entries:
            total += 1
            flat_key = f"{ns.name}.{entry.key}" if ns.name else entry.key
            if is_translatable_value(flat_key, entry.text):
                translatable += 1
            if entry.text and len(samples) < 80:
                samples.append(entry.text)
    has_arabic = calculate_arabic_ratio("\n".join(samples)) > 0.05 if samples else False
    return total, translatable, has_arabic


def _score_unreal_candidate(
    rel_path: str,
    ext: str,
    total_entries: int,
    translatable_entries: int,
    is_packed: bool = False,
    native_cultures: Optional[Set[str]] = None,
    sibling_cultures: Optional[Set[str]] = None,
) -> Tuple[int, List[str]]:
    reasons: List[str] = []
    if translatable_entries <= 0:
        return 10, [f"ملف {ext} لا يحتوي على نصوص بشرية قابلة للترجمة"]

    if ext == ".locres":
        score = 73 if is_packed else 75
        reasons.append(f"ملف .locres قياسي: {translatable_entries}/{total_entries} نص قابل للترجمة")
    else:
        base_map = {".po": 66, ".csv": 64, ".tsv": 62, ".json": 58, ".ini": 48, ".txt": 44}
        score = base_map.get(ext, 42) - (2 if is_packed else 0)
        reasons.append(f"ملف جداول/نصوص Unreal ({ext}): {translatable_entries}/{total_entries} نص قابل للترجمة")

    low_rel = rel_path.replace("\\", "/").lower()
    if "localization" in low_rel:
        score += 12
        reasons.append("يقع داخل مجلد Localization الرسمي للمحرك")
    elif any(k in low_rel for k in ("language", "locale", "dialog", "dialogue", "subtitle", "strings")):
        score += 8
        reasons.append("يقع داخل مسار نصوص/ترجمة صريح")

    tokens = _extract_path_tokens(rel_path)
    is_english = any(t in ENGLISH_TOKENS for t in tokens)
    is_sibling = any(
        t in SIBLING_LANG_TOKENS or (sibling_cultures and t in sibling_cultures)
        for t in tokens
    )
    is_native_match = bool(native_cultures and any(t in native_cultures for t in tokens))

    if is_english:
        score += 13
        reasons.append("مسار/اسم الملف يشير إلى اللغة الإنجليزية المصدر")
    elif is_native_match:
        score += 10
        reasons.append("يطابق الثقافة الأم (NativeCulture) المسجلة في .locmeta")
    elif is_sibling:
        score -= 55
        reasons.append("مسار/اسم الملف يشير إلى لغة ثانية غير الإنجليزية (تم خفض الأولوية)")

    if _is_engine_internal_path(rel_path):
        score -= 20
        reasons.append("ملف داخلي لمحرك Unreal/إضافاته (أولوية أقل من نصوص اللعبة)")

    score = max(0, min(100, score))
    return score, reasons


def _is_packed_text_candidate(internal_path: str) -> bool:
    low = internal_path.replace("\\", "/").lower()
    if "engine/config/localization/" in low:
        return False
    ext = os.path.splitext(low)[1]
    if ext not in TEXT_DATA_EXTS:
        return False
    base = os.path.basename(low)
    if base.startswith(IGNORED_TEXT_BASENAMES):
        return False
    return any(tok in low for tok in PACKED_TEXT_PATH_HINTS)


def _parse_packed_text_entries(ext: str, raw_bytes: bytes) -> Optional[Tuple[int, int, bool]]:
    fmt = "csv" if ext in (".csv", ".tsv") else ("ini" if ext in (".ini", ".txt") else ext.lstrip("."))
    handler = get_format_handler(fmt)
    if handler is None:
        return None
    with tempfile.NamedTemporaryFile("wb", suffix=ext, delete=False) as tf:
        tf.write(raw_bytes)
        tmp_path = tf.name
    try:
        doc = handler.load(tmp_path)
    except Exception:
        return None
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    total = len(doc.entries)
    trans = sum(1 for _, k, v in doc.entries if is_translatable_value(k, v))
    enc = detect_bytes_encoding(raw_bytes)
    sample_text = raw_bytes[:200000].decode(enc, errors="replace")
    has_arabic = calculate_arabic_ratio(sample_text) > 0.05
    return total, trans, has_arabic


def _register_locmeta_cultures(
    lm,
    native_cultures: Set[str],
    sibling_cultures: Set[str],
) -> None:
    """تسجيل الثقافة الأم والثقافات المترجمة الأخرى من ملف .locmeta."""
    nat_low = (lm.native_culture or "").strip().lower()
    if nat_low:
        native_cultures.add(nat_low)
    for c in lm.compiled_cultures or ():
        clow = (c or "").strip().lower()
        if not clow or clow == nat_low:
            continue
        if clow in ENGLISH_TOKENS or clow.startswith(("en-", "en_")):
            continue
        sibling_cultures.add(clow)


class UnrealLanguageScanner:
    """يمسح ملفات .locres وملفات النصوص/البيانات الخارجية والمضمّنة داخل .pak لمحرك Unreal Engine."""

    def scan(
        self,
        engine: EngineInfo,
        aes_key: Optional[bytes] = None,
    ) -> Tuple[List[CandidateFile], List[str]]:
        abs_dir = os.path.abspath(engine.game_dir)
        layout = find_unreal_layout(abs_dir)
        candidates: List[CandidateFile] = []
        hints: List[str] = []
        native_cultures: Set[str] = set()
        sibling_cultures: Set[str] = set()

        if layout.project_name:
            hints.append(f"Project: {layout.project_name} ({layout.ue_version_hint})")
        if layout.sig_files:
            hints.append(
                f"تحذير توقيع الحزم (.sig): تم اكتشاف {len(layout.sig_files)} ملف توقيع؛ "
                "قد ترفض اللعبة تحميل ~mods/z_ArabicL10n_P.pak بدون تعطيل التحقق من التوقيع."
            )
        utoc_font_assets: List[str] = []
        if layout.utoc_files or layout.ucas_files:
            hints.append(
                f"تم اكتشاف ملفات IoStore (.utoc/.ucas: {len(layout.utoc_files)}/{len(layout.ucas_files)})."
            )
            for utoc_path in layout.utoc_files[:8]:
                utoc_name = os.path.basename(utoc_path)
                uinfo = parse_utoc_header(utoc_path)
                if uinfo is None:
                    continue
                if not uinfo.header_complete:
                    hints.append(f"IoStore ({utoc_name}): ترويسة أولية صالحة بدون جسم كامل.")
                    continue
                flags_list: List[str] = []
                if uinfo.compressed:
                    flags_list.append("مضغوط")
                if uinfo.encrypted:
                    flags_list.append("مشفّر AES")
                if uinfo.signed:
                    flags_list.append("موقّع")
                if uinfo.indexed:
                    flags_list.append("مفهرس")
                flags_desc = "، ".join(flags_list) if flags_list else "غير مضغوط"
                comp_desc = f" | ضغط: {', '.join(uinfo.compression_methods)}" if uinfo.compression_methods else ""
                hints.append(
                    f"IoStore ({utoc_name} v{uinfo.version}): {uinfo.toc_entry_count} أصل [{flags_desc}]{comp_desc}"
                )
                if uinfo.detected_locres_paths:
                    hints.append(
                        f"IoStore ({utoc_name}) مؤشرات .locres: {', '.join(uinfo.detected_locres_paths[:5])}"
                    )
                if uinfo.detected_string_tables:
                    hints.append(
                        f"IoStore ({utoc_name}) مؤشرات StringTable: {', '.join(uinfo.detected_string_tables[:5])}"
                    )
                if uinfo.detected_font_assets:
                    utoc_font_assets.extend(uinfo.detected_font_assets)

        for lm_path in layout.locmeta_files:
            try:
                with open(lm_path, "rb") as f:
                    lm = parse_locmeta_bytes(f.read())
                _register_locmeta_cultures(lm, native_cultures, sibling_cultures)
                cultures_str = ", ".join(lm.compiled_cultures) if lm.compiled_cultures else lm.native_culture
                hints.append(
                    f".locmeta ({os.path.basename(lm_path)}): Native={lm.native_culture} | Cultures=[{cultures_str}]"
                )
            except Exception:
                pass

        external_rel_seen: Set[str] = set()

        # 1. مسح ملفات .locres الخارجية على القرص
        for locres_path in layout.locres_files:
            rel_path = os.path.relpath(locres_path, abs_dir).replace(os.sep, "/")
            try:
                with open(locres_path, "rb") as f:
                    raw_bytes = f.read()
                locres = parse_locres_bytes(raw_bytes)
            except Exception as exc:
                hints.append(f"تعذر تحليل ملف .locres '{rel_path}': {exc}")
                continue

            total, trans, has_arabic = _count_locres_entries(locres)
            score, reasons = _score_unreal_candidate(
                rel_path,
                ".locres",
                total,
                trans,
                is_packed=False,
                native_cultures=native_cultures,
                sibling_cultures=sibling_cultures,
            )
            if has_arabic:
                reasons.append("يحتوي على نصوص عربية مسبقاً")

            external_rel_seen.add(rel_path.lower())
            candidates.append(
                CandidateFile(
                    path=locres_path,
                    relative_path=rel_path,
                    format_name="locres",
                    score=score,
                    reasons=reasons,
                    dll_matched=("localization" in rel_path.lower()),
                    contains_arabic=has_arabic,
                    total_entries=total,
                    translatable_entries=trans,
                    skip_backup=False,
                )
            )

        # 2. مسح ملفات النصوص/الجداول الخارجية (CSV/JSON/PO/INI/TXT) في مجلدات اللغة والبيانات
        for txt_path in layout.text_data_files:
            rel_path = os.path.relpath(txt_path, abs_dir).replace(os.sep, "/")
            ext = os.path.splitext(txt_path.lower())[1]
            fmt = "csv" if ext in (".csv", ".tsv") else ("ini" if ext in (".ini", ".txt") else ext.lstrip("."))
            handler = get_format_handler(fmt)
            if handler is None:
                continue
            try:
                doc = handler.load(txt_path)
            except Exception:
                continue

            total = len(doc.entries)
            trans = sum(1 for _, k, v in doc.entries if is_translatable_value(k, v))
            if trans <= 0:
                continue
            try:
                with open(txt_path, "rb") as f:
                    sample_raw = f.read(200000)
                has_arabic = calculate_arabic_ratio(
                    sample_raw.decode(detect_bytes_encoding(sample_raw), errors="replace")
                ) > 0.05
            except OSError:
                has_arabic = False

            score, reasons = _score_unreal_candidate(
                rel_path,
                ext,
                total,
                trans,
                is_packed=False,
                native_cultures=native_cultures,
                sibling_cultures=sibling_cultures,
            )
            if has_arabic:
                reasons.append("يحتوي على نصوص عربية مسبقاً")

            external_rel_seen.add(rel_path.lower())
            candidates.append(
                CandidateFile(
                    path=txt_path,
                    relative_path=rel_path,
                    format_name=fmt,
                    score=score,
                    reasons=reasons,
                    dll_matched=("localization" in rel_path.lower()),
                    contains_arabic=has_arabic,
                    total_entries=total,
                    translatable_entries=trans,
                    skip_backup=False,
                )
            )

        # 3. مسح الملفات المضمّنة داخل حزم .pak دون تعديل الحزم الأصلية
        packed_loc_found = 0
        cooked_string_tables: List[str] = []
        cooked_data_tables: List[str] = []
        discovered_fonts: List[str] = list(utoc_font_assets)

        # جمع ملفات الخطوط الموجودة على القرص (خاصة Engine/Content/Slate/Fonts و Content/Slate/Fonts)
        for font_root in (
            os.path.join(abs_dir, "Engine", "Content", "Slate", "Fonts"),
            os.path.join(layout.content_dir, "Slate", "Fonts") if layout.content_dir else "",
            os.path.join(layout.content_dir, "Localization", "ArabicFonts") if layout.content_dir else "",
        ):
            if font_root and os.path.isdir(font_root):
                try:
                    for fname in sorted(os.listdir(font_root)):
                        if fname.lower().endswith((".ttf", ".otf", ".uasset")):
                            discovered_fonts.append(fname)
                except OSError:
                    pass

        parsed_pak_infos: List[PakInfo] = []
        sorted_pak_files = sorted(layout.pak_files, key=pak_patch_priority, reverse=True)
        for pak_path in sorted_pak_files:
            pak_rel = os.path.relpath(pak_path, abs_dir).replace(os.sep, "/")
            pak_info: Optional[PakInfo] = parse_pak_header_and_entries(
                pak_path,
                aes_key=aes_key,
                auto_resolve_key=True,
                exe_path=engine.exe_path,
            )
            if pak_info is None:
                hints.append(f"تعذر قراءة ترويسة الحزمة: {pak_rel}")
                continue
            if pak_info.encrypted_index and not pak_info.index_decrypted:
                hints.append(
                    f"تحذير: فهرس الحزمة {pak_rel} مشفّر بـ AES (تعذر استخراج المفتاح تلقائياً؛ يمكن تمرير --aes-key أو وضع aes_key.txt في مجلد اللعبة)."
                )
                continue
            parsed_pak_infos.append(pak_info)
            if pak_info.encrypted_index and pak_info.index_decrypted:
                hints.append(
                    f"تم فك تشفير فهرس الحزمة {pak_rel} تلقائياً (AES-256) وقراءة {len(pak_info.entries)} ملف."
                )
            if not pak_info.has_full_dir_index and pak_info.raw_entry_count > 0:
                hints.append(
                    f"تحذير: الحزمة {pak_rel} لا تحتوي FullDirectoryIndex ({pak_info.raw_entry_count} مدخل بأسماء مسارات محذوفة)."
                )

            hints.append(f"PAK v{pak_info.version} ({pak_rel}): {len(pak_info.entries)} ملف")
            pak_entries_by_low = {e.path.replace("\\", "/").lower(): e for e in pak_info.entries}

            try:
                pak_fp_ctx = open(pak_path, "rb")
            except OSError:
                pak_fp_ctx = None

            if pak_fp_ctx is None:
                continue

            with pak_fp_ctx as pak_fp:
                # المرور الأول: قراءة جميع ملفات .locmeta لتحديد الثقافة الأم والثقافات الأخرى قبل تقييم .locres
                for entry in pak_info.entries:
                    low_entry = entry.path.replace("\\", "/").lower()
                    if not low_entry.endswith(".locmeta"):
                        continue
                    if entry.encrypted and not pak_info.aes_key:
                        continue
                    lm_bytes = read_pak_entry_bytes(pak_info, entry, file_obj=pak_fp)
                    if lm_bytes:
                        try:
                            lm = parse_locmeta_bytes(lm_bytes)
                            _register_locmeta_cultures(lm, native_cultures, sibling_cultures)
                            cultures_str = ", ".join(lm.compiled_cultures) if lm.compiled_cultures else lm.native_culture
                            hints.append(
                                f"PAK .locmeta ({os.path.basename(entry.path)}): Native={lm.native_culture} | Cultures=[{cultures_str}]"
                            )
                        except Exception:
                            pass

                uasset_inspected = 0
                engine_oodle_failures = 0
                for entry in pak_info.entries:
                    low_entry = entry.path.replace("\\", "/").lower()
                    if low_entry.endswith(".locmeta"):
                        continue
                    if low_entry.endswith((".ttf", ".otf")):
                        discovered_fonts.append(entry.path)

                    can_read = (not entry.encrypted) or (pak_info.aes_key is not None)
                    if (
                        can_read
                        and uasset_inspected < 60
                        and _is_candidate_uasset_for_inspection(entry.path)
                    ):
                        uasset_inspected += 1
                        uasset_bytes = read_pak_entry_bytes(pak_info, entry, file_obj=pak_fp)
                        if uasset_bytes:
                            uexp_entry = pak_entries_by_low.get(low_entry[:-7] + ".uexp")
                            uexp_can_read = (
                                uexp_entry is not None
                                and ((not uexp_entry.encrypted) or (pak_info.aes_key is not None))
                            )
                            uexp_bytes = (
                                read_pak_entry_bytes(pak_info, uexp_entry, file_obj=pak_fp)  # type: ignore[arg-type]
                                if uexp_can_read
                                else None
                            )
                            insp = inspect_uasset_bytes(uasset_bytes, uexp_bytes)
                            if insp.is_uasset:
                                if insp.asset_kind == "StringTable":
                                    st_label = (
                                        f"{os.path.basename(entry.path)} ({len(insp.string_table_entries)} نص)"
                                        if insp.string_table_entries
                                        else os.path.basename(entry.path)
                                    )
                                    cooked_string_tables.append(st_label)
                                elif insp.asset_kind == "DataTable":
                                    cooked_data_tables.append(os.path.basename(entry.path))
                                elif insp.asset_kind == "Font":
                                    discovered_fonts.extend(insp.font_references or [os.path.basename(entry.path)])
                        continue

                    is_locres = low_entry.endswith(".locres")
                    is_packed_text = (not is_locres) and _is_packed_text_candidate(entry.path)
                    if not is_locres and not is_packed_text:
                        continue
                    if entry.encrypted and not pak_info.aes_key:
                        hints.append(f"تحذير: الملف '{entry.path}' داخل {pak_rel} مشفّر بـ AES.")
                        continue
                    if low_entry in external_rel_seen:
                        continue

                    raw_bytes = read_pak_entry_bytes(pak_info, entry, file_obj=pak_fp)
                    if raw_bytes is None:
                        if (
                            _is_engine_internal_path(entry.path)
                            and (entry.compression_method or "").strip().lower() == "oodle"
                        ):
                            engine_oodle_failures += 1
                        else:
                            hints.append(
                                f"تحذير: تعذر فك ضغط '{entry.path}' داخل {pak_rel} (طريقة الضغط: {entry.compression_method})."
                            )
                        continue

                    if is_locres:
                        try:
                            locres = parse_locres_bytes(raw_bytes)
                        except Exception as exc:
                            hints.append(f"تعذر تحليل '{entry.path}' داخل {pak_rel}: {exc}")
                            continue
                        total, trans, has_arabic = _count_locres_entries(locres)
                        ext = ".locres"
                    else:
                        ext = os.path.splitext(low_entry)[1]
                        parsed_txt = _parse_packed_text_entries(ext, raw_bytes)
                        if not parsed_txt:
                            continue
                        total, trans, has_arabic = parsed_txt
                        if trans <= 0:
                            continue

                    packed_loc_found += 1
                    score, reasons = _score_unreal_candidate(
                        entry.path,
                        ext,
                        total,
                        trans,
                        is_packed=True,
                        native_cultures=native_cultures,
                        sibling_cultures=sibling_cultures,
                    )
                    reasons.insert(0, f"مستخرج من حزمة Unreal ({pak_rel})")
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")

                    candidates.append(
                        CandidateFile(
                            path=f"{pak_path}::{entry.path}",
                            relative_path=f"{pak_rel}::{entry.path}",
                            format_name="unreal_pak",
                            score=score,
                            reasons=reasons,
                            dll_matched=("localization" in low_entry),
                            contains_arabic=has_arabic,
                            total_entries=total,
                            translatable_entries=trans,
                            skip_backup=True,
                        )
                    )

                if engine_oodle_failures > 0:
                    hints.append(
                        f"ملاحظة Oodle: تعذر فك ضغط {engine_oodle_failures} ملفات داخلية لمحرك Unreal "
                        f"داخل {pak_rel} لعدم توفر oo2core_*.dll (مدمج ساكناً في UE5 ولا يؤثر على نصوص اللعبة)."
                    )

        # 3b. مسح ملفات .locmeta و .locres والنصوص داخل حاويات IoStore (.utoc/.ucas)
        effective_aes_key = aes_key or next(
            (p.aes_key for p in parsed_pak_infos if p.aes_key),
            None,
        )
        parsed_iostore_containers: List[IoStoreContainer] = []
        iostore_unpacked_any = False
        iostore_blocked = False
        sorted_utoc_files = sorted(layout.utoc_files, key=pak_patch_priority, reverse=True)
        for utoc_path in sorted_utoc_files:
            utoc_rel = os.path.relpath(utoc_path, abs_dir).replace(os.sep, "/")
            cont = parse_iostore_container(
                utoc_path,
                aes_key=effective_aes_key,
                auto_resolve_key=True,
                exe_path=engine.exe_path,
            )
            if cont is None:
                continue
            if cont.encrypted and not cont.index_decrypted:
                hints.append(
                    f"تحذير: فهرس حاوية IoStore {utoc_rel} مشفّر بـ AES "
                    "(تعذر استخراج المفتاح تلقائياً؛ يمكن تمرير --aes-key أو وضع aes_key.txt في مجلد اللعبة)."
                )
                iostore_blocked = True
                continue
            if not cont.ucas_present:
                iostore_blocked = True
                continue

            parsed_iostore_containers.append(cont)
            if cont.entries:
                iostore_unpacked_any = True
            else:
                continue

            with ExitStack() as io_stack:
                io_handles = _open_ucas_handles(cont, io_stack)
                if not any(h is not None for h in io_handles):
                    iostore_blocked = True
                    continue

                for entry in cont.entries:
                    low_entry = entry.path.replace("\\", "/").lower()
                    if not low_entry.endswith(".locmeta"):
                        continue
                    lm_bytes = read_iostore_entry_bytes(cont, entry, partition_handles=io_handles)
                    if lm_bytes:
                        try:
                            lm = parse_locmeta_bytes(lm_bytes)
                            _register_locmeta_cultures(lm, native_cultures, sibling_cultures)
                            cultures_str = (
                                ", ".join(lm.compiled_cultures)
                                if lm.compiled_cultures
                                else lm.native_culture
                            )
                            hints.append(
                                f"IoStore .locmeta ({os.path.basename(entry.path)}): Native={lm.native_culture} | Cultures=[{cultures_str}]"
                            )
                        except Exception:
                            pass

                for entry in cont.entries:
                    low_entry = entry.path.replace("\\", "/").lower()
                    if low_entry.endswith(".locmeta"):
                        continue
                    if low_entry.endswith((".ttf", ".otf")):
                        discovered_fonts.append(entry.path)

                    is_locres = low_entry.endswith(".locres")
                    is_packed_text = (not is_locres) and _is_packed_text_candidate(entry.path)
                    if not is_locres and not is_packed_text:
                        continue
                    if low_entry in external_rel_seen:
                        continue

                    raw_bytes = read_iostore_entry_bytes(cont, entry, partition_handles=io_handles)
                    if raw_bytes is None:
                        if not _is_engine_internal_path(entry.path):
                            iostore_blocked = True
                        continue

                    if is_locres:
                        try:
                            locres = parse_locres_bytes(raw_bytes)
                        except Exception as exc:
                            hints.append(f"تعذر تحليل '{entry.path}' داخل {utoc_rel}: {exc}")
                            continue
                        total, trans, has_arabic = _count_locres_entries(locres)
                        ext = ".locres"
                    else:
                        ext = os.path.splitext(low_entry)[1]
                        parsed_txt = _parse_packed_text_entries(ext, raw_bytes)
                        if not parsed_txt:
                            continue
                        total, trans, has_arabic = parsed_txt
                        if trans <= 0:
                            continue

                    packed_loc_found += 1
                    score, reasons = _score_unreal_candidate(
                        entry.path,
                        ext,
                        total,
                        trans,
                        is_packed=True,
                        native_cultures=native_cultures,
                        sibling_cultures=sibling_cultures,
                    )
                    reasons.insert(0, f"مستخرج من حاوية IoStore ({utoc_rel})")
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")

                    candidates.append(
                        CandidateFile(
                            path=f"{utoc_path}::{entry.path}",
                            relative_path=f"{utoc_rel}::{entry.path}",
                            format_name="unreal_pak",
                            score=score,
                            reasons=reasons,
                            dll_matched=("localization" in low_entry),
                            contains_arabic=has_arabic,
                            total_entries=total,
                            translatable_entries=trans,
                            skip_backup=True,
                        )
                    )

        # 4. إذا لم يُعثر على .locres إنجليزي/رئيسي خاص باللعبة (بدرجة ثقة >= 45)، نستخرج نصوص FText وLOCTEXT
        has_project_locres_cand = any(
            (not _is_engine_internal_path(c.relative_path))
            and (not _is_plugin_localization_path(c.relative_path))
            and ".locres" in c.relative_path.lower()
            and c.translatable_entries > 0
            and c.score >= 45
            for c in candidates
        )
        ftext_scanned_assets = 0
        ftext_had_warnings = False
        if not has_project_locres_cand:
            ftext_res = extract_unreal_uasset_ftexts(
                abs_dir,
                pak_files=layout.pak_files,
                pak_infos=parsed_pak_infos if layout.pak_files else None,
                aes_key=effective_aes_key,
                exe_path=engine.exe_path,
                utoc_files=layout.utoc_files,
                iostore_containers=parsed_iostore_containers if layout.utoc_files else None,
            )
            ftext_scanned_assets = ftext_res.scanned_assets
            if ftext_res.warnings:
                ftext_had_warnings = True
                hints.extend(ftext_res.warnings)
            if ftext_res.entries:
                total_ft = len(ftext_res.entries)
                trans_ft = sum(
                    1
                    for e in ftext_res.entries
                    if is_translatable_value(
                        f"{e.namespace}.{e.key}" if e.namespace else e.key,
                        e.source,
                    )
                )
                sample_ft = "\n".join(e.source for e in ftext_res.entries[:80] if e.source)
                has_arabic_ft = calculate_arabic_ratio(sample_ft) > 0.05 if sample_ft else False
                if trans_ft > 0:
                    proj_label = layout.project_name or (
                        os.path.splitext(os.path.basename(layout.exe_path))[0]
                        if layout.exe_path
                        else "Game"
                    )
                    anchor = (
                        layout.pak_files[0]
                        if layout.pak_files
                        else (layout.utoc_files[0] if layout.utoc_files else abs_dir)
                    )
                    rel_anchor = (
                        os.path.relpath(anchor, abs_dir).replace(os.sep, "/")
                        if (layout.pak_files or layout.utoc_files)
                        else "Content"
                    )
                    hints.append(
                        f"تم استخراج {trans_ft}/{total_ft} نص FText من أصول اللعبة المطبوخة "
                        f"({ftext_res.matched_assets} أصل، وتخطي {ftext_res.skipped_enums} Enum)."
                    )
                    candidates.append(
                        CandidateFile(
                            path=f"{anchor}::UASSET_FTEXT/{proj_label}",
                            relative_path=f"{rel_anchor}::UASSET_FTEXT/{proj_label}",
                            format_name="unreal_uasset_ftext",
                            score=84,
                            reasons=[
                                f"استخراج مباشر لنصوص FText من أصول اللعبة المطبوخة ({trans_ft}/{total_ft} نص قابل للترجمة)",
                                f"تم العثور عليها داخل {ftext_res.matched_assets} أصل (مع استبعاد {ftext_res.skipped_enums} Enum)",
                                "تُبنى في Game.locres متوافق مع المحرك دون تعديل الأصول الأصلية",
                            ],
                            dll_matched=True,
                            contains_arabic=has_arabic_ft,
                            total_entries=total_ft,
                            translatable_entries=trans_ft,
                            skip_backup=True,
                        )
                    )

        if not has_project_locres_cand and layout.exe_path and os.path.isfile(layout.exe_path):
            exe_res = extract_unreal_exe_loctext(layout.exe_path, project_name=layout.project_name)
            if exe_res.entries:
                total = len(exe_res.entries)
                trans = sum(
                    1
                    for e in exe_res.entries
                    if is_translatable_value(f"{e.namespace}.{e.key}", e.source)
                )
                sample_txt = "\n".join(e.source for e in exe_res.entries[:80] if e.source)
                has_arabic = calculate_arabic_ratio(sample_txt) > 0.05 if sample_txt else False
                if trans > 0:
                    proj_label = layout.project_name or os.path.splitext(os.path.basename(layout.exe_path))[0]
                    exe_rel = os.path.relpath(layout.exe_path, abs_dir).replace(os.sep, "/")
                    ns_desc = ", ".join(exe_res.selected_namespaces[:5])
                    hints.append(
                        f"تم استخراج {trans}/{total} نص LOCTEXT/NSLOCTEXT من الملف التنفيذي "
                        f"({os.path.basename(layout.exe_path)}) — النطاقات: {ns_desc}."
                    )
                    candidates.append(
                        CandidateFile(
                            path=f"{layout.exe_path}::LOCTEXT/{proj_label}",
                            relative_path=f"{exe_rel}::LOCTEXT/{proj_label}",
                            format_name="unreal_exe_loctext",
                            score=82,
                            reasons=[
                                f"استخراج مباشر لنصوص C++ LOCTEXT/NSLOCTEXT من الملف التنفيذي ({trans}/{total} نص قابل للترجمة)",
                                f"النطاقات المكتشفة: {ns_desc}",
                                "متوافق أصلياً مع .locres دون تعديل ملف التشغيل التنفيذي",
                            ],
                            dll_matched=True,
                            contains_arabic=has_arabic,
                            total_entries=total,
                            translatable_entries=trans,
                            skip_backup=True,
                        )
                    )

        # 4b. استخراج نصوص StrProperty داخل جداول بيانات UDataTable (لا تمر عبر .locres)
        dt_res = extract_unreal_datatable_strings(
            abs_dir,
            pak_files=layout.pak_files,
            pak_infos=parsed_pak_infos if layout.pak_files else None,
            aes_key=effective_aes_key,
            exe_path=engine.exe_path,
            utoc_files=layout.utoc_files,
            iostore_containers=parsed_iostore_containers if layout.utoc_files else None,
        )
        if dt_res.warnings:
            hints.extend(dt_res.warnings)
        if dt_res.assets:
            dt_fields = [fld for asset in dt_res.assets for fld in asset.fields]
            total_dt = len(dt_fields)
            trans_dt = sum(
                1
                for fld in dt_fields
                if is_translatable_value(
                    f"{fld.row_name}.{fld.clean_field_name}",
                    fld.value,
                )
            )
            sample_dt = "\n".join(fld.value for fld in dt_fields[:80] if fld.value)
            has_arabic_dt = calculate_arabic_ratio(sample_dt) > 0.05 if sample_dt else False
            if trans_dt > 0:
                proj_label = layout.project_name or (
                    os.path.splitext(os.path.basename(layout.exe_path))[0]
                    if layout.exe_path
                    else "Game"
                )
                anchor = (
                    layout.pak_files[0]
                    if layout.pak_files
                    else (layout.utoc_files[0] if layout.utoc_files else abs_dir)
                )
                rel_anchor = (
                    os.path.relpath(anchor, abs_dir).replace(os.sep, "/")
                    if (layout.pak_files or layout.utoc_files)
                    else "Content"
                )
                dt_names_desc = ", ".join(
                    f"{os.path.basename(a.uasset_path)} ({sum(1 for f in a.fields if is_translatable_value(f'{f.row_name}.{f.clean_field_name}', f.value))})"
                    for a in dt_res.assets[:5]
                )
                hints.append(
                    f"تم استخراج {trans_dt}/{total_dt} نص StrProperty من جداول UDataTable "
                    f"({len(dt_res.assets)} جدول: {dt_names_desc})."
                )
                candidates.append(
                    CandidateFile(
                        path=f"{anchor}::UASSET_DATATABLE/{proj_label}",
                        relative_path=f"{rel_anchor}::UASSET_DATATABLE/{proj_label}",
                        format_name="unreal_uasset_datatable",
                        score=83,
                        reasons=[
                            f"استخراج مباشر لنصوص StrProperty من جداول UDataTable ({trans_dt}/{total_dt} نص قابل للترجمة)",
                            f"الجداول المكتشفة: {dt_names_desc}",
                            "تُعدّل في نسخة داخل ~mods/*.pak دون لمس ملفات اللعبة الأصلية",
                        ],
                        dll_matched=True,
                        contains_arabic=has_arabic_dt,
                        total_entries=total_dt,
                        translatable_entries=trans_dt,
                        skip_backup=True,
                    )
                )

        if cooked_string_tables or cooked_data_tables:
            parts: List[str] = []
            if cooked_string_tables:
                parts.append(f"UStringTable ({len(cooked_string_tables)}: {', '.join(cooked_string_tables[:4])})")
            if cooked_data_tables:
                parts.append(f"UDataTable ({len(cooked_data_tables)}: {', '.join(cooked_data_tables[:4])})")
            hints.append(
                "أصول مطبوخة (.uasset/.uexp) مكتشفة: " + " | ".join(parts)
            )

        if discovered_fonts:
            arabic_fonts = [fn for fn in discovered_fonts if _is_arabic_font_name(fn)]
            if arabic_fonts:
                hints.append(
                    f"تقرير الخط العربي (جاهز): تم رصد خط يدعم العربية مدمجاً ({os.path.basename(arabic_fonts[0])})."
                )
            else:
                sample_latin = ", ".join(os.path.basename(f) for f in discovered_fonts[:3])
                hints.append(
                    f"تقرير الخط العربي (تحذير مربعات محتمل): تم رصد خطوط لاتينية/مطبوخة فقط ({sample_latin}) "
                    "دون خط Slate عربي احتياطي؛ قد تظهر مربعات ما لم تتوفر أصول UFontFace عربية."
                )
        elif layout.pak_files or layout.utoc_files:
            hints.append(
                "تقرير الخط العربي (تحذير مربعات محتمل): لم يُرصد خط عربي احتياطي صريح في Slate/Fonts."
            )

        has_exe_loctext = any(c.format_name == "unreal_exe_loctext" for c in candidates)
        has_uasset_ftext = any(c.format_name == "unreal_uasset_ftext" for c in candidates)
        has_uasset_datatable = any(c.format_name == "unreal_uasset_datatable" for c in candidates)
        if (
            (layout.utoc_files or layout.ucas_files)
            and not layout.locres_files
            and packed_loc_found == 0
            and not has_exe_loctext
            and not has_uasset_ftext
            and not has_uasset_datatable
        ):
            if iostore_unpacked_any and ftext_scanned_assets > 0 and not iostore_blocked and not ftext_had_warnings:
                hints.append(
                    f"تم فك وفحص {ftext_scanned_assets} أصل داخل حاويات IoStore (.utoc/.ucas) "
                    "دون العثور على نصوص FText قابلة للترجمة؛ قد تكون النصوص مدمجة كصور أو غير قابلة للتعريب."
                )
            elif iostore_unpacked_any and ftext_had_warnings:
                hints.append(
                    "تنبيه IoStore: تم فك فهرس حاوية .utoc/.ucas لكن تعذّر فك ضغط بعض أصولها "
                    "(تحقق من توفر pyooz أو oo2core_*.dll لفك ضغط Oodle)."
                )
            else:
                hints.append(
                    "تنبيه IoStore: لم يُعثر على .locres داخل .pak؛ قد تكون ملفات اللغة مخزّنة داخل حاوية .utoc/.ucas وتتطلب استخراجها خارجياً."
                )

        def _candidate_sort_key(c: CandidateFile) -> Tuple[int, int, int, int, int, str]:
            container_part = c.relative_path.split("::")[0] if "::" in c.relative_path else ""
            if "::" not in c.relative_path:
                is_loose = 1
                pp = (0, 0, 0, "")
            else:
                is_loose = 0
                pp = pak_patch_priority(container_part)
            return (-c.score, -is_loose, -pp[0], -pp[1], -c.translatable_entries, c.relative_path)

        candidates.sort(key=_candidate_sort_key)
        return candidates, hints
