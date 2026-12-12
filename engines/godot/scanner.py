# -*- coding: utf-8 -*-
"""ماسح ومصفّي ملفات اللغة لمحرك Godot (3.x / 4.x) للملفات الخارجية وحزم .pck."""

from collections import OrderedDict
import concurrent.futures
import os
import re
import threading
from typing import Dict, Iterable, List, Optional, Set, Tuple

from core.backup import calculate_arabic_ratio, is_file_likely_arabic
from core.dotnet_pe import extract_dotnet_us_strings, parse_dotnet_pe_streams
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
    read_pck_entries_batch,
    read_pck_entry_bytes,
)
from formats.base import (
    ParsedDocument,
    decode_bytes_with_encoding_meta,
    detect_bytes_encoding,
)
from formats.csv_handler import CsvFormatHandler
from formats.ini_handler import IniFormatHandler
from formats.json_handler import clean_jsonc, flatten_json_strings
from formats.po_handler import PoFormatHandler
from formats.registry import get_format_handler
from formats.yaml_handler import YamlFormatHandler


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
    ".uuid",
    ".guid",
    ".class_type",
    ".ckpt_name",
    ".lora_name",
    ".vae_name",
    ".sampler_name",
    ".model_repo",
    ".accent_color",
)

_LOWER_IDENT_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
_STRUCTURED_TECH_LEAF_KEYS = frozenset({
    "type", "id", "uuid", "guid", "jump", "goto", "target", "next", "prev",
    "char", "character_id", "speaker_id", "expr", "expression", "emotion", "pose",
    "bg", "background", "sfx", "bgm", "music", "sound", "voice", "anim", "animation",
    "state", "mode", "flag", "var", "variable", "op", "operator", "cmd", "command",
    "language", "lang", "locale", "version", "class_type", "sampler_name", "scheduler",
    "ckpt_name", "lora_name", "vae_name", "model", "model_repo", "filename", "file",
    "dir", "directory", "folder", "ext", "event", "trigger", "condition", "cond",
    "color", "accent_color", "hex", "tag", "group", "layer", "bus",
    "attn_mode", "precision", "download_source", "output_mode",
    "icon", "avatar", "portrait", "sprite", "texture", "shader", "font", "theme",
    "script", "scene", "uid", "path", "url", "uri", "key",
})
_STRUCTURED_DISPLAY_LEAF_KEYS = frozenset({
    "text", "title", "subtitle", "caption", "description", "desc",
    "message", "msg", "dialogue", "dialog", "prompt", "hint", "tooltip",
    "heading", "summary", "display_name", "label_text", "button_text",
})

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
_TRANSLATION_SERVER_EXTS = {".translation", ".po", ".csv", ".tsv"}
_STRUCTURED_DATA_EXTS = {".json", ".yaml", ".yml", ".ini", ".txt"}
_UI_TABLE_EXTS = _TRANSLATION_SERVER_EXTS | _STRUCTURED_DATA_EXTS
_DIALOGUE_ADDON_EXTS = {".dtl", ".dch", ".dialogue"}
_STANDARD_PACKED_EXTS = TEXT_FILE_EXTS | {".translation", ".tres"}
PACKED_EXTS = _STANDARD_PACKED_EXTS | {".gdc", ".gd", ".tscn", ".scn", ".res"}

_BACKUP_OR_TEMP_PATH_TOKENS = (
    "backup", "outdated", "unused", "deprecated", "old_", "_old", "test_", "_test",
    "/tests/", "/test/",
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


def _extract_leaf_key(key: str) -> str:
    part = (key or "").replace("/", ".").rsplit(".", 1)[-1]
    if "[" in part:
        part = part.split("[", 1)[0]
    return part.strip().lower()


def is_translatable_structured_value(key: str, value: str) -> bool:
    """فلترة إضافية للملفات المهيكلة (.json/.yaml/.ini) لمنع ترجمة المعرّفات والأوامر والأكواد اللغوية."""
    if not is_translatable_value(key, value):
        return False
    leaf = _extract_leaf_key(key)
    if leaf in _STRUCTURED_TECH_LEAF_KEYS:
        return False
    stripped = value.strip()
    if _LOWER_IDENT_RE.fullmatch(stripped) and leaf not in _STRUCTURED_DISPLAY_LEAF_KEYS:
        return False
    return True


def _is_non_game_workflow_json(data: object) -> bool:
    """كشف ملفات سير عمل الأدوات (مثل ComfyUI API/Graph JSON) لاستبعادها من ترجمة اللعبة."""
    if not isinstance(data, dict) or not data:
        return False
    if "nodes" in data and "links" in data and isinstance(data.get("nodes"), list):
        return True
    workflow_nodes = 0
    for val in data.values():
        if isinstance(val, dict) and "class_type" in val and isinstance(val.get("inputs"), dict):
            workflow_nodes += 1
            if workflow_nodes >= 2:
                return True
    return False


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
    """تحليل بايتات ملف نصي أو مورد ترجمة في الذاكرة مباشرة دون كتابة ملفات مؤقتة."""
    if ext in (".translation", ".tres"):
        parsed = extract_translation_resource_entries(raw_bytes)
        if not parsed:
            return None
        _locale, pairs = parsed
        sample_text = "\n".join(v for _, v in pairs[:50])
        has_arabic = calculate_arabic_ratio(sample_text) > 0.05
        return pairs, has_arabic

    text, enc, has_bom = decode_bytes_with_encoding_meta(raw_bytes)
    has_arabic = calculate_arabic_ratio(text[:200000]) > 0.05

    if ext in (".po", ".pot"):
        doc = PoFormatHandler().load_from_text(
            text, prefer_msgid=prefer_msgid, encoding=enc, has_bom=has_bom
        )
        return [(k, v) for _, k, v in doc.entries], has_arabic

    if ext in (".csv", ".tsv"):
        doc = CsvFormatHandler().load_from_text(
            text, ext=ext, encoding=enc, has_bom=has_bom
        )
        return [(k, v) for _, k, v in doc.entries], has_arabic

    if ext == ".json":
        import json

        try:
            data = json.loads(clean_jsonc(text))
            if _is_non_game_workflow_json(data):
                return None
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

    if ext in (".yaml", ".yml"):
        doc = YamlFormatHandler().load_from_text(text, encoding=enc, has_bom=has_bom)
        return [(k, v) for _, k, v in doc.entries], has_arabic

    if ext in (".ini", ".txt"):
        doc = IniFormatHandler().load_from_text(
            text, ext=ext, encoding=enc, has_bom=has_bom
        )
        return [(k, v) for _, k, v in doc.entries], has_arabic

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


_UTILITY_ADDON_PREFIXES = (
    "res://addons/dialogic/editor/",
    "res://addons/dialogic/modules/",
    "res://addons/dialogic/example",
    "res://addons/dialogue_manager/example",
    "res://addons/dialogue_manager/views/",
    "res://addons/gut/",
    "res://addons/keychain/",
    "res://addons/godot_steam/",
    "res://addons/phantom_camera/",
    "res://addons/limboai/",
    "res://addons/beehave/",
    "res://addons/gloot/",
    "res://addons/gdunit",
    "res://addons/terrain",
    "res://addons/shader",
)
_UTILITY_ADDON_SUBSTRINGS = ("/tests/", "/test/", "/docs/", "/examples/", "/example/")


def _is_engine_utility_addon_path(res_path: str) -> bool:
    low = res_path.replace("\\", "/").lower()
    if not _is_addon_res_path(low):
        return False
    if low.startswith(_UTILITY_ADDON_PREFIXES):
        return True
    return any(sub in low for sub in _UTILITY_ADDON_SUBSTRINGS)


def _is_dialogue_content_addon_path(res_path: str) -> bool:
    if not _is_addon_res_path(res_path) or _is_engine_utility_addon_path(res_path):
        return False
    ext = os.path.splitext(res_path.lower())[1]
    return ext in _DIALOGUE_ADDON_EXTS


def _is_non_english_translation_path(rel_or_res: str) -> bool:
    tokens = _extract_stem_tokens(rel_or_res)
    stem_tokens = tokens[:-1] if len(tokens) > 1 else tokens
    is_english = any(t in ENGLISH_TOKENS for t in stem_tokens)
    is_sibling = any(t in SIBLING_LANG_TOKENS for t in stem_tokens)
    return is_sibling and not is_english


_COVERED_STRINGS_CACHE_LOCK = threading.Lock()
_COVERED_STRINGS_CACHE: "OrderedDict[Tuple[str, int, int], Set[str]]" = OrderedDict()
_COVERED_STRINGS_CACHE_MAX = 16


def invalidate_godot_scanner_caches() -> None:
    """مسح كاش نصوص الترجمة المغطاة في حزم Godot."""
    with _COVERED_STRINGS_CACHE_LOCK:
        _COVERED_STRINGS_CACHE.clear()


def collect_pck_covered_translation_strings(pck: PckInfo) -> Set[str]:
    """جمع مفاتيح ونصوص الترجمة الإنجليزية من حزمة .pck بكاش ومقبض ملف واحد."""
    cache_key: Optional[Tuple[str, int, int]] = None
    try:
        st = os.stat(pck.container_path)
        cache_key = (
            os.path.normcase(os.path.abspath(pck.container_path)),
            int(st.st_size),
            int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))),
        )
        with _COVERED_STRINGS_CACHE_LOCK:
            cached = _COVERED_STRINGS_CACHE.get(cache_key)
            if cached is not None:
                _COVERED_STRINGS_CACHE.move_to_end(cache_key)
                return set(cached)
    except OSError:
        cache_key = None

    covered: Set[str] = set()
    sibling_po_fallback: List[PckEntry] = []
    target_entries: List[PckEntry] = []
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
        target_entries.append(entry)

    try:
        with open(pck.container_path, "rb") as fp:
            for entry in target_entries:
                ext = os.path.splitext(entry.res_path.lower())[1]
                raw_bytes = read_pck_entry_bytes(pck, entry, fp=fp)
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
                    raw_bytes = read_pck_entry_bytes(pck, entry, fp=fp)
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
    except OSError:
        pass

    if cache_key is not None:
        with _COVERED_STRINGS_CACHE_LOCK:
            _COVERED_STRINGS_CACHE[cache_key] = set(covered)
            _COVERED_STRINGS_CACHE.move_to_end(cache_key)
            while len(_COVERED_STRINGS_CACHE) > _COVERED_STRINGS_CACHE_MAX:
                _COVERED_STRINGS_CACHE.popitem(last=False)
    return covered


_CSHARP_FRAMEWORK_DLL_PREFIXES = (
    "godotsharp",
    "system.",
    "system",
    "microsoft.",
    "mscorlib",
    "netstandard",
    "mono.",
    "newtonsoft.",
    "steamworks",
    "fmod",
    "nunit",
    "xunit",
    "accessibility",
    "windowsbase",
    "presentation",
    "api-ms-",
    "vcruntime",
    "msvcp",
    "ucrtbase",
    "d3d",
    "opengl",
    "vulkan",
    "lib",
    "crashhandler",
    "coreclr",
    "clrjit",
    "hostfxr",
    "hostpolicy",
)

_GODOT_CSHARP_UI_VOCAB = frozenset({
    "play", "start", "options", "settings", "quit", "exit", "save", "load",
    "continue", "resume", "back", "cancel", "confirm", "credits", "language",
    "audio", "graphics", "controls", "fullscreen", "windowed", "yes", "no",
    "ok", "retry", "restart", "pause", "apply", "reset", "defaults", "help",
    "about", "inventory", "quests", "map", "journal", "shop", "buy", "sell",
})

_CSHARP_NOISE_SUBSTRINGS = (
    "nullreferenceexception",
    "argumentexception",
    "invalidoperationexception",
    "notimplementedexception",
    "indexoutofrangeexception",
    "cannot ",
    "failed to ",
    "unable to ",
    "error:",
    "warning:",
    "exception",
    "stacktrace",
    "shader",
    "assembly-csharp",
    "publickeytoken=",
    "version=",
    "culture=",
    "select ",
    "insert ",
    "update ",
    "delete from ",
)
_CSHARP_LOG_PREFIX_RE = re.compile(r"^\[(?:error|warn|warning|debug|info|trace)\]", re.IGNORECASE)
_CSHARP_NAMESPACE_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*(?:\.[A-Z][A-Za-z0-9_]*)+$")
_CSHARP_CAMEL_OR_SNAKE_RE = re.compile(r"^(?:[a-z]+[A-Z][A-Za-z0-9]*|[a-z0-9]+_[a-z0-9_]+|[A-Z0-9]+_[A-Z0-9_]+)$")
_CSHARP_TECH_SUFFIX_RE = re.compile(
    r"(?:Exception|Error|Manager|Controller|Handler|Service|Component|Node|Scene|Resource|Factory|Helper|Utils|Provider)$"
)


def _is_framework_godot_dll_name(filename: str) -> bool:
    low = filename.lower()
    if not low.endswith(".dll"):
        return True
    stem = low[:-4]
    if stem in ("system", "mscorlib", "netstandard", "accessibility", "godotsharp", "godotsharpeditor"):
        return True
    return any(stem.startswith(pref) for pref in _CSHARP_FRAMEWORK_DLL_PREFIXES)


def _collect_godot_csharp_game_dlls(game_dir: str) -> List[str]:
    """البحث عن ملفات .dll المدارة الخاصة بلعبة Godot C# واستبعاد مكتبات الإطار والنظام."""
    abs_dir = os.path.abspath(game_dir)
    if not os.path.isdir(abs_dir):
        return []
    dlls: List[str] = []
    seen: Set[str] = set()
    base_depth = abs_dir.rstrip("\\/").count(os.sep)

    for root, dirs, files in os.walk(abs_dir):
        cur_depth = root.rstrip("\\/").count(os.sep) - base_depth
        if cur_depth == 0:
            dirs[:] = [
                d for d in sorted(dirs)
                if d.lower() not in (".arabic_translator", "arabic_l10n", ".git", "__pycache__", ".godot", ".import")
            ]
        elif cur_depth >= 2:
            dirs[:] = []
        else:
            dirs[:] = sorted(d for d in dirs if d.lower() not in (".git", "__pycache__"))

        for fname in sorted(files):
            if _is_framework_godot_dll_name(fname):
                continue
            full = os.path.join(root, fname)
            norm = os.path.normcase(os.path.abspath(full))
            if norm in seen:
                continue
            # فحص وجود مجرى #US للتأكد أنه تجميع .NET مُدار فعلي
            parsed = parse_dotnet_pe_streams(full)
            if parsed is not None and "#US" in parsed[2]:
                seen.add(norm)
                dlls.append(full)
    return dlls


def _is_clean_godot_csharp_string(s: str, covered_exact: Set[str], covered_low: Set[str]) -> bool:
    if not isinstance(s, str):
        return False
    stripped = s.strip()
    if not stripped or len(stripped) < 2 or len(stripped) > 600:
        return False
    if stripped in covered_exact or stripped.lower() in covered_low:
        return False
    if not is_translatable_value("", stripped):
        return False
    low = stripped.lower()
    if _CSHARP_LOG_PREFIX_RE.match(stripped):
        return False
    if any(tok in low for tok in _CSHARP_NOISE_SUBSTRINGS):
        return False
    if _CSHARP_NAMESPACE_RE.fullmatch(stripped):
        return False
    if " " not in stripped:
        if _CSHARP_CAMEL_OR_SNAKE_RE.fullmatch(stripped):
            return False
        if _CSHARP_TECH_SUFFIX_RE.search(stripped):
            return False
        if low in _GODOT_CSHARP_UI_VOCAB:
            return True
        if len(stripped) >= 3 and stripped[0].isupper() and any(ch.islower() for ch in stripped[1:]):
            return "/" not in stripped and "\\" not in stripped and "." not in stripped
        return False
    # جملة متعددة الكلمات: التحقق من وجود كلمتين أبجديتين على الأقل بعد إزالة المتغيرات
    masked = STRIP_TOKENS_RE.sub(" ", stripped)
    words = re.findall(r"[A-Za-z]{2,}|[AIai]", masked)
    return len(words) >= 2


def extract_godot_csharp_ui_strings(
    dll_path: str,
    covered_strings: Optional[Set[str]] = None,
) -> List[Tuple[str, str]]:
    """استخراج السلاسل البشرية النظيفة من مجرى #US داخل مكتبات Godot C# (.dll)."""
    raw_strings = extract_dotnet_us_strings(dll_path)
    if not raw_strings:
        return []
    covered_exact = {s for s in covered_strings if isinstance(s, str)} if covered_strings else set()
    covered_low = {s.strip().lower() for s in covered_exact}
    seen: Set[str] = set()
    out: List[Tuple[str, str]] = []
    for raw in raw_strings:
        if raw in seen:
            continue
        if not _is_clean_godot_csharp_string(raw, covered_exact, covered_low):
            continue
        seen.add(raw)
        out.append((f"cs_{len(out)}", raw))
    return out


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
            find_sibling_script_paths,
        )
        from engines.godot.scene_parser import (
            extract_binary_res_entries,
            extract_custom_tres_entries,
            extract_scn_entries,
            extract_tscn_entries,
            extract_tscn_script_references_from_text,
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
        detected_systems: Set[str] = set()

        # 1. مسح الملفات الخارجية على القرص (بما في ذلك موارد .tres المخصّصة)
        external_res_seen: Set[str] = set()
        for root, dirs, files in os.walk(abs_dir):
            dirs[:] = [d for d in sorted(dirs) if d.lower() not in IGNORED_DISK_DIRS]
            for fname in sorted(files):
                low = fname.lower()
                if low in IGNORED_DISK_FILES:
                    continue
                ext = os.path.splitext(low)[1]
                if ext not in TEXT_FILE_EXTS and ext != ".tres":
                    continue
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, abs_dir).replace(os.sep, "/")
                res_path = normalize_res_path(rel_path)

                if ext == ".tres":
                    try:
                        with open(full_path, "rb") as tf:
                            raw_tres = tf.read()
                    except OSError:
                        continue
                    parsed_tr = extract_translation_resource_entries(raw_tres)
                    if parsed_tr:
                        _loc, pairs = parsed_tr
                        total_entries = len(pairs)
                        trans_entries = sum(1 for k, v in pairs if is_translatable_value(k, v))
                        score, reasons = _score_godot_candidate(
                            rel_path, ext, total_entries, trans_entries, hinted_res, res_path=res_path
                        )
                        sample_txt = "\n".join(v for _, v in pairs[:50])
                        contains_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                        if contains_arabic:
                            reasons.append("يحتوي على نصوص عربية مسبقاً")
                        if score >= 45 and trans_entries > 0:
                            detected_systems.add("TranslationServer")
                            if not _is_non_english_translation_path(rel_path):
                                for k, v in pairs:
                                    if k and str(k).strip():
                                        covered_translation_strings.add(str(k))
                                    if v and str(v).strip():
                                        covered_translation_strings.add(str(v))
                        external_res_seen.add(res_path.lower())
                        candidates.append(
                            CandidateFile(
                                path=full_path,
                                relative_path=rel_path,
                                format_name="godot_tres",
                                score=score,
                                reasons=reasons,
                                dll_matched=res_path.lower() in hinted_res,
                                contains_arabic=contains_arabic,
                                total_entries=total_entries,
                                translatable_entries=trans_entries,
                                skip_backup=False,
                            )
                        )
                        continue

                    tres_text = decode_bytes_with_encoding_meta(raw_tres)[0]
                    custom_spans = extract_custom_tres_entries(
                        tres_text, covered_strings=covered_translation_strings
                    )
                    if not custom_spans:
                        external_res_seen.add(res_path.lower())
                        continue
                    trans_entries = len(custom_spans)
                    score = 52 + min(22, trans_entries)
                    if any(k in rel_path.lower() for k in ("data/", "dialog", "item", "quest", "story", "resource")):
                        score += 6
                    score = min(95, score)
                    sample_txt = "\n".join(sp.value for sp in custom_spans[:50])
                    contains_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                    reasons = [
                        f"مورد Godot مخصّص (.tres) يحتوي على {trans_entries} نص قابل للترجمة",
                    ]
                    if contains_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")
                    detected_systems.add("Custom Resources (.tres/.res)")
                    external_res_seen.add(res_path.lower())
                    candidates.append(
                        CandidateFile(
                            path=full_path,
                            relative_path=rel_path,
                            format_name="godot_tres",
                            score=score,
                            reasons=reasons,
                            dll_matched=res_path.lower() in hinted_res,
                            contains_arabic=contains_arabic,
                            total_entries=trans_entries,
                            translatable_entries=trans_entries,
                            skip_backup=False,
                        )
                    )
                    continue

                fmt = ext.lstrip(".")
                handler = get_format_handler(fmt)
                if handler is None:
                    continue
                try:
                    doc = handler.load(full_path)
                except Exception:
                    continue

                if fmt == "json" and _is_non_game_workflow_json(doc.raw_data):
                    external_res_seen.add(res_path.lower())
                    continue

                total_entries = len(doc.entries)
                val_filter = (
                    is_translatable_structured_value if ext in _STRUCTURED_DATA_EXTS else is_translatable_value
                )
                trans_entries = sum(
                    1 for _, flat_key, val in doc.entries if val_filter(flat_key, val)
                )
                score, reasons = _score_godot_candidate(
                    rel_path, ext, total_entries, trans_entries, hinted_res, res_path=res_path
                )
                contains_arabic = is_file_likely_arabic(full_path)
                if contains_arabic:
                    reasons.append("يحتوي على نصوص عربية مسبقاً")

                if score >= 45 and trans_entries > 0:
                    if ext in _TRANSLATION_SERVER_EXTS:
                        has_standard_l10n = True
                        detected_systems.add("TranslationServer")
                    elif ext in (".dtl", ".dch"):
                        detected_systems.add("Dialogic")
                    elif ext == ".dialogue":
                        detected_systems.add("Dialogue Manager")
                    if ext in (".po", ".csv", ".tsv") and not _is_non_english_translation_path(rel_path):
                        for _, k, v in doc.entries:
                            if k:
                                covered_translation_strings.add(str(k).strip().lower())
                                covered_translation_strings.add(str(k))
                            if v:
                                covered_translation_strings.add(str(v).strip().lower())
                                covered_translation_strings.add(str(v))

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
            all_res_paths = [e.res_path for e in pck.entries]
            pck_by_res_lower: Dict[str, PckEntry] = (
                dict(pck.entries_by_res_lower)
                if pck.entries_by_res_lower
                else {e.res_path.lower(): e for e in pck.entries}
            )
            packed_stems_with_source: Set[str] = set()
            for entry in pck.entries:
                ext = os.path.splitext(entry.res_path.lower())[1]
                if ext in (".po", ".csv", ".tsv", ".pot"):
                    packed_stems_with_source.add(entry.res_path.lower().rsplit(".", 1)[0])

            # المرحلة أ: ملفات الترجمة القياسية وحوارات Dialogic / Dialogue Manager (قراءة مجمّعة مرتّبة بالإزاحات)
            stage_a_entries: List[PckEntry] = []
            for entry in pck.entries:
                if entry.encrypted:
                    continue
                ext = os.path.splitext(entry.res_path.lower())[1]
                if ext not in _STANDARD_PACKED_EXTS:
                    continue
                low_res = entry.res_path.lower()
                if _is_addon_res_path(entry.res_path):
                    if low_res not in hinted_res and not _is_dialogue_content_addon_path(entry.res_path):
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
                if low_res not in hinted_res and _is_backup_or_temp_res_path(entry.res_path):
                    continue
                stage_a_entries.append(entry)

            stage_a_bytes = read_pck_entries_batch(pck, stage_a_entries)
            deferred_custom_tres: List[PckEntry] = []
            pck_po_fallback_candidates: List[Tuple[CandidateFile, List[Tuple[str, str]]]] = []

            for entry in stage_a_entries:
                ext = os.path.splitext(entry.res_path.lower())[1]
                low_res = entry.res_path.lower()
                raw_bytes = stage_a_bytes.get(entry.res_path)
                if not raw_bytes:
                    continue
                is_sibling_po = ext == ".po" and _is_non_english_translation_path(entry.res_path)
                parsed = _parse_entries_from_bytes(ext, raw_bytes, prefer_msgid=is_sibling_po)
                if not parsed:
                    if ext == ".tres" and not _is_addon_res_path(entry.res_path):
                        deferred_custom_tres.append(entry)
                    continue
                pairs, has_arabic = parsed
                if ext == ".translation" and not pairs:
                    hints.append(
                        f"تنبيه Godot: المورد '{entry.res_path}' داخل {pck_rel} يستخدم OptimizedTranslation مضغوط بـ SMAZ بدون ملف .po/.csv مصدري."
                    )
                    continue
                total_entries = len(pairs)
                val_filter = (
                    is_translatable_structured_value if ext in _STRUCTURED_DATA_EXTS else is_translatable_value
                )
                trans_entries = sum(1 for k, v in pairs if val_filter(k, v))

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
                    if ext in _TRANSLATION_SERVER_EXTS:
                        has_standard_l10n = True
                        detected_systems.add("TranslationServer")
                    elif ext in (".dtl", ".dch"):
                        detected_systems.add("Dialogic")
                    elif ext == ".dialogue":
                        detected_systems.add("Dialogue Manager")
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
                detected_systems.add("TranslationServer")
                for k, v in top_pairs:
                    if k:
                        covered_translation_strings.add(str(k).strip().lower())
                        covered_translation_strings.add(str(k))
                    if v:
                        covered_translation_strings.add(str(v).strip().lower())
                        covered_translation_strings.add(str(v))

            # المرحلة ب: التمرير الوحيد على .tscn + قراءة مجمعة وموازية للسكربتات والمشاهد والموارد المخصّصة
            tscn_all_entries = [
                e for e in pck.entries
                if not e.encrypted and e.res_path.lower().endswith(".tscn")
            ]
            tscn_bytes_map = read_pck_entries_batch(pck, tscn_all_entries)
            script_refs: Dict[str, List[str]] = {}
            tscn_text_cache: Dict[str, str] = {}
            for e in tscn_all_entries:
                raw_t = tscn_bytes_map.get(e.res_path)
                if not raw_t:
                    continue
                txt_t = raw_t.decode("utf-8-sig", errors="replace")
                tscn_text_cache[e.res_path] = txt_t
                if not _is_engine_utility_addon_path(e.res_path):
                    extract_tscn_script_references_from_text(e.res_path, txt_t, script_refs)

            # جمع ملفات .remap (للمشاهد .tscn.remap والموارد .tres.remap) في قراءة مجمعة واحدة
            remap_entries = [
                e for e in pck.entries
                if not e.encrypted
                and (
                    e.res_path.lower().endswith(".tscn.remap")
                    or e.res_path.lower().endswith(".tres.remap")
                )
            ]
            remap_bytes_map = read_pck_entries_batch(pck, remap_entries)
            remapped_scn_lows: Set[str] = set()
            remapped_res_lows: Set[str] = set()
            remap_targets: Dict[str, PckEntry] = {}
            for e in remap_entries:
                rb = remap_bytes_map.get(e.res_path)
                if not rb:
                    continue
                tgt = resolve_remap_target_path(rb.decode("utf-8-sig", errors="replace"))
                if not tgt:
                    continue
                norm_tgt_low = normalize_res_path(tgt).lower()
                if e.res_path.lower().endswith(".tscn.remap"):
                    remapped_scn_lows.add(norm_tgt_low)
                else:
                    remapped_res_lows.add(norm_tgt_low)
                tgt_entry = pck_by_res_lower.get(norm_tgt_low)
                if tgt_entry is not None and not tgt_entry.encrypted:
                    remap_targets[e.res_path] = tgt_entry

            # تجميع قائمة مهام المرحلة ب وتجهيز قراءتها دفعة واحدة
            deferred_tres_paths = {e.res_path.lower() for e in deferred_custom_tres}
            stage_b_tasks: List[Tuple[str, PckEntry, Optional[PckEntry]]] = []
            entries_to_read: List[PckEntry] = []
            seen_read_paths: Set[str] = set()

            def _queue_read(ent: Optional[PckEntry]) -> None:
                if ent is not None and not ent.encrypted and ent.res_path not in seen_read_paths:
                    seen_read_paths.add(ent.res_path)
                    entries_to_read.append(ent)

            for entry in pck.entries:
                if entry.encrypted:
                    continue
                low_res = entry.res_path.lower()
                if low_res in external_res_seen:
                    continue
                ext = os.path.splitext(low_res)[1]

                is_addon = _is_addon_res_path(entry.res_path)
                if is_addon:
                    if _is_engine_utility_addon_path(entry.res_path):
                        continue
                    if ext in (".gdc", ".gd"):
                        refs_chk = script_refs.get(low_res, [])
                        if not any(not _is_addon_res_path(r) for r in refs_chk):
                            continue
                    else:
                        continue

                if ext in (".gdc", ".gd"):
                    stage_b_tasks.append((ext, entry, None))
                    _queue_read(entry)
                    _, sib_paths = find_sibling_script_paths(all_res_paths, entry.res_path)
                    for sp in sib_paths[:4]:
                        _queue_read(pck_by_res_lower.get(sp.lower()))
                elif ext == ".tscn":
                    if _is_backup_or_temp_res_path(entry.res_path):
                        continue
                    if entry.res_path in tscn_text_cache:
                        stage_b_tasks.append((".tscn", entry, None))
                elif low_res.endswith(".tscn.remap") or ext == ".scn":
                    if low_res.endswith(".tscn.remap"):
                        logical_res = entry.res_path[:-6]
                        if logical_res.lower() in external_res_seen or _is_backup_or_temp_res_path(logical_res):
                            continue
                        tgt_ent = remap_targets.get(entry.res_path)
                        if tgt_ent is None:
                            continue
                        stage_b_tasks.append(("scn_remap", entry, tgt_ent))
                        _queue_read(tgt_ent)
                    else:
                        if (
                            ".godot/exported/" in low_res
                            or ".godot/imported/" in low_res
                            or low_res in remapped_scn_lows
                            or _is_backup_or_temp_res_path(entry.res_path)
                        ):
                            continue
                        stage_b_tasks.append((".scn", entry, None))
                        _queue_read(entry)
                elif low_res in deferred_tres_paths:
                    if _is_backup_or_temp_res_path(entry.res_path):
                        continue
                    stage_b_tasks.append(("custom_tres", entry, None))
                    _queue_read(entry)
                elif low_res.endswith(".tres.remap") or ext == ".res":
                    if low_res.endswith(".tres.remap"):
                        logical_res = entry.res_path[:-6]
                        if logical_res.lower() in external_res_seen or _is_backup_or_temp_res_path(logical_res):
                            continue
                        tgt_ent = remap_targets.get(entry.res_path)
                        if tgt_ent is None:
                            continue
                        stage_b_tasks.append(("res_remap", entry, tgt_ent))
                        _queue_read(tgt_ent)
                    else:
                        if (
                            ".godot/exported/" in low_res
                            or ".godot/imported/" in low_res
                            or low_res in remapped_res_lows
                            or _is_backup_or_temp_res_path(entry.res_path)
                        ):
                            continue
                        stage_b_tasks.append((".res", entry, None))
                        _queue_read(entry)

            stage_b_bytes_map = read_pck_entries_batch(pck, entries_to_read)
            # إضافة بايتات المرحلة أ للدوال التي تقرأ .tres
            for k_p, v_b in stage_a_bytes.items():
                if k_p not in stage_b_bytes_map:
                    stage_b_bytes_map[k_p] = v_b

            def _process_stage_b_item(
                task: Tuple[str, PckEntry, Optional[PckEntry]],
            ) -> Optional[Tuple[str, CandidateFile]]:
                kind, entry, tgt_ent = task
                low_res = entry.res_path.lower()

                if kind in (".gdc", ".gd"):
                    raw_b = stage_b_bytes_map.get(entry.res_path)
                    if not raw_b:
                        return None
                    if kind == ".gdc":
                        is_sibling, items, used_diff = extract_translatable_gdc_entries(
                            pck,
                            entry,
                            covered_strings=covered_translation_strings,
                            raw_bytes=raw_b,
                            all_res_paths=all_res_paths,
                            pre_read_map=stage_b_bytes_map,
                        )
                    else:
                        raw_txt = raw_b.decode("utf-8-sig", errors="replace")
                        is_sibling, items, used_diff, _ = extract_translatable_gd_entries(
                            pck,
                            entry,
                            raw_text=raw_txt,
                            all_res_paths=all_res_paths,
                            covered_strings=covered_translation_strings,
                            pre_read_map=stage_b_bytes_map,
                        )
                    if is_sibling or not items:
                        return None

                    refs = script_refs.get(low_res, [])
                    referenced_only_by_backup = bool(refs) and all(
                        _is_backup_or_temp_res_path(r) for r in refs
                    )
                    is_backup_script = referenced_only_by_backup or _is_backup_or_temp_res_path(entry.res_path)
                    trans_entries = len(items)
                    if not is_backup_script and not used_diff and has_standard_l10n and trans_entries < 3:
                        return None

                    rel_display = f"{pck_rel}::{entry.res_path}"
                    reasons = [f"مستخرج من حزمة Godot ({pck_rel})"]
                    tag = ""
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
                        tag = "diff_script"
                        reasons.append(
                            f"سكربت حوارات متعدد اللغات ({kind}) مع حماية تفاضلية للأشقاء: {trans_entries} نص"
                        )
                    else:
                        score = 44 + min(18, trans_entries)
                        if any(k in low_res for k in ("dialog", "story", "ui", "menu", "text")):
                            score += 10
                        score = min(100, score)
                        reasons.append(
                            f"سكربت ({kind}) يحتوي على نصوص بشرية آمنة: {trans_entries} نص"
                        )

                    sample_txt = "\n".join(v for _, _, v in items[:50])
                    has_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")
                    return (
                        tag,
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
                        ),
                    )

                if kind == ".tscn":
                    txt = tscn_text_cache.get(entry.res_path, "")
                    if not txt:
                        return None
                    spans = extract_tscn_entries(txt, covered_strings=covered_translation_strings)
                    trans_entries = len(spans)
                    if trans_entries == 0:
                        return None
                    if has_standard_l10n and trans_entries < 2:
                        return None
                    score = 50 + min(22, trans_entries)
                    if any(k in low_res for k in ("rooms/", "scenes/", "ui/", "menu/", "dialog/")):
                        score += 6
                    score = min(100, score)
                    rel_display = f"{pck_rel}::{entry.res_path}"
                    sample_txt = "\n".join(sp.value for sp in spans[:50])
                    has_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                    reasons = [
                        f"مستخرج من حزمة Godot ({pck_rel})",
                        f"مشهد واجهة/قصة (.tscn) غير مغطى بملفات الترجمة: {trans_entries} نص",
                    ]
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")
                    return (
                        "active_scene",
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
                        ),
                    )

                if kind in ("scn_remap", ".scn"):
                    src_ent = tgt_ent if tgt_ent is not None else entry
                    scn_bytes = stage_b_bytes_map.get(src_ent.res_path)
                    if not scn_bytes:
                        return None
                    scn_items = extract_scn_entries(
                        scn_bytes, covered_strings=covered_translation_strings
                    )
                    trans_entries = len(scn_items)
                    if trans_entries == 0:
                        return None
                    if has_standard_l10n and trans_entries < 2:
                        return None
                    score = 50 + min(22, trans_entries)
                    if any(k in low_res for k in ("rooms/", "scenes/", "ui/", "menu/", "dialog/")):
                        score += 6
                    score = min(100, score)
                    rel_display = f"{pck_rel}::{entry.res_path}"
                    sample_txt = "\n".join(val for _, _, val in scn_items[:50])
                    has_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                    reasons = [
                        f"مستخرج من حزمة Godot ({pck_rel})",
                        f"مشهد واجهة/قصة ثنائي (.scn) غير مغطى بملفات الترجمة: {trans_entries} نص",
                    ]
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")
                    return (
                        "binary_scene",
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
                        ),
                    )

                if kind == "custom_tres":
                    raw_b = stage_b_bytes_map.get(entry.res_path)
                    if not raw_b:
                        return None
                    tres_txt = decode_bytes_with_encoding_meta(raw_b)[0]
                    spans = extract_custom_tres_entries(
                        tres_txt, covered_strings=covered_translation_strings
                    )
                    trans_entries = len(spans)
                    if trans_entries == 0:
                        return None
                    score = 52 + min(22, trans_entries)
                    if any(k in low_res for k in ("data/", "dialog", "item", "quest", "story", "resource")):
                        score += 6
                    score = min(95, score)
                    rel_display = f"{pck_rel}::{entry.res_path}"
                    sample_txt = "\n".join(sp.value for sp in spans[:50])
                    has_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                    reasons = [
                        f"مستخرج من حزمة Godot ({pck_rel})",
                        f"مورد بيانات مخصّص (.tres) يحتوي على {trans_entries} نص قابل للترجمة",
                    ]
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")
                    return (
                        "custom_resource",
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
                        ),
                    )

                if kind in ("res_remap", ".res"):
                    src_ent = tgt_ent if tgt_ent is not None else entry
                    res_bytes = stage_b_bytes_map.get(src_ent.res_path)
                    if not res_bytes:
                        return None
                    res_items = extract_binary_res_entries(
                        res_bytes, covered_strings=covered_translation_strings
                    )
                    trans_entries = len(res_items)
                    if trans_entries == 0:
                        return None
                    score = 52 + min(22, trans_entries)
                    if any(k in low_res for k in ("data/", "dialog", "item", "quest", "story", "resource")):
                        score += 6
                    score = min(95, score)
                    rel_display = f"{pck_rel}::{entry.res_path}"
                    sample_txt = "\n".join(val for _, _, val in res_items[:50])
                    has_arabic = calculate_arabic_ratio(sample_txt) > 0.05
                    reasons = [
                        f"مستخرج من حزمة Godot ({pck_rel})",
                        f"مورد بيانات ثنائي (.res) غير مغطى بملفات الترجمة: {trans_entries} نص",
                    ]
                    if has_arabic:
                        reasons.append("يحتوي على نصوص عربية مسبقاً")
                    return (
                        "custom_resource",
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
                        ),
                    )

                return None

            stage_b_results: List[Tuple[str, CandidateFile]] = []
            if len(stage_b_tasks) >= 20:
                max_workers = min(4, os.cpu_count() or 2)
                with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
                    for item in pool.map(_process_stage_b_item, stage_b_tasks):
                        if item is not None:
                            stage_b_results.append(item)
            else:
                for task in stage_b_tasks:
                    item = _process_stage_b_item(task)
                    if item is not None:
                        stage_b_results.append(item)

            diff_scripts_found = 0
            active_scenes_found = 0
            binary_scenes_found = 0
            custom_resources_found = 0
            for tag, cand in stage_b_results:
                candidates.append(cand)
                if tag == "diff_script":
                    diff_scripts_found += 1
                elif tag == "active_scene":
                    active_scenes_found += 1
                elif tag == "binary_scene":
                    binary_scenes_found += 1
                elif tag == "custom_resource":
                    custom_resources_found += 1
                    detected_systems.add("Custom Resources (.tres/.res)")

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
            if custom_resources_found:
                hints.append(
                    f"الموارد المخصّصة ({pck_rel}): اكتُشف {custom_resources_found} ملف بيانات (.tres/.res) يحتوي نصوص واجهة أو قصة."
                )

        # 3. مسح مكتبات Godot C# (.dll #US) عند وجودها
        csharp_dlls = _collect_godot_csharp_game_dlls(abs_dir)
        csharp_found_total = 0
        for dll_path in csharp_dlls:
            cs_items = extract_godot_csharp_ui_strings(
                dll_path, covered_strings=covered_translation_strings
            )
            if not cs_items:
                continue
            if has_standard_l10n and len(cs_items) < 3:
                continue
            rel_dll = os.path.relpath(dll_path, abs_dir).replace(os.sep, "/")
            detected_systems.add("Godot C# (.NET Assemblies)")
            csharp_found_total += len(cs_items)
            score = min(90, 55 + min(25, len(cs_items)))
            candidates.append(
                CandidateFile(
                    path=dll_path,
                    relative_path=rel_dll,
                    format_name="godot_csharp",
                    score=score,
                    reasons=[
                        f"استخراج ذكي لنصوص واجهة Godot C# من مجرى #US ({os.path.basename(dll_path)}): {len(cs_items)} نص",
                    ],
                    dll_matched=True,
                    contains_arabic=False,
                    total_entries=len(cs_items),
                    translatable_entries=len(cs_items),
                    skip_backup=True,
                )
            )
        if csharp_found_total:
            hints.append(
                f"تجميعات Godot C#: تم استخراج {csharp_found_total} نص واجهة نظيف من مكتبات .NET (.dll)."
            )

        if detected_systems:
            engine.localization_systems = sorted(detected_systems)
            hints.append(f"أنظمة البيانات/التعريب المكتشفة: {', '.join(engine.localization_systems)}")

        candidates.sort(key=lambda c: (-c.score, -c.translatable_entries, c.relative_path))
        return candidates, hints
