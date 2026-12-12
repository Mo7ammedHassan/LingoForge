# -*- coding: utf-8 -*-
"""ماسح مصادر النصوص في ألعاب Ren'Py (.rpa و .rpyc و .rpy و game/tl/english/)."""

from collections import OrderedDict
import concurrent.futures
import csv
from dataclasses import dataclass, field
import io
import json
import os
import re
import threading
from typing import Dict, List, Optional, Set, Tuple
import xml.etree.ElementTree as ET

from arabic.protector import ARABIC_DIGITS_MAP, PLACEHOLDER_RE, mask_line
from core.models import CandidateFile, EngineInfo
from engines.renpy.detector import resolve_renpy_game_root
from engines.renpy.rpa_parser import (
    list_rpa_data_members,
    list_rpa_font_members,
    list_rpa_script_members,
    parse_rpa_index,
    read_rpa_member,
    read_rpa_members_batch,
)
from engines.renpy.rpy_parser import extract_rpy_entries
from engines.renpy.rpyc_parser import (
    _PY_ASSIGN_TECH_SUFFIXES,
    _PY_TECH_DICT_KEYS,
    _PY_TEXT_DICT_KEYS,
    RenPyTextEntry,
    extract_rpyc_entries,
)
from formats.base import decode_bytes_with_encoding_meta, read_text_file_with_encoding
from formats.csv_handler import CsvFormatHandler, SIBLING_LANG_COLS
from formats.ini_handler import IniFormatHandler
from formats.json_handler import clean_jsonc, flatten_json_strings
from formats.yaml_handler import YamlFormatHandler


# تعبير نمطي خاص بوسوم ومتغيرات Ren'Py مع تجنب مطابقة [Press E] المحتوي على مسافات
RENPY_PLACEHOLDER_RE = re.compile(
    r"\[\[|\{\{|\}\}|%%|\\%|"
    r"\{#[^}\n]*\}|"
    r"\{\}|"
    r"\{/\}|"
    r"\{/[A-Za-z][A-Za-z0-9_]*\}|"
    r"\{[A-Za-z][A-Za-z0-9_]*(?:=[^{}\n]{1,250})?\}|"
    r"\{=[^{}\n]{1,250}\}|"
    r"\[[A-Za-z_][A-Za-z0-9_]*(?:(?:\.[A-Za-z_][A-Za-z0-9_]*|\[[^\]\n]+\]|\([^)\n]*\))*)(?:![a-zA-Z]+)?(?::[^\]\n]+)?\]|"
    r"%\([A-Za-z_][A-Za-z0-9_]*\)[-+#0 ]*[0-9]*(?:\.[0-9]+)?[sdifuxXoOgGcr]"
)

RENPY_COMMON_UI_STRINGS: Tuple[str, ...] = (
    "Start",
    "Start Game",
    "New Game",
    "Continue",
    "Load",
    "Load Game",
    "Save",
    "Save Game",
    "Preferences",
    "Settings",
    "Options",
    "History",
    "Skip",
    "Auto",
    "Q.Save",
    "Q. Save",
    "Q.Load",
    "Q. Load",
    "Quit",
    "Main Menu",
    "Return",
    "Back",
    "About",
    "Help",
    "Yes",
    "No",
    "OK",
    "Cancel",
    "Close",
    "Delete",
    "Next",
    "Previous",
    "Rollback",
    "Forward",
    "Display",
    "Window",
    "Fullscreen",
    "Rollback Side",
    "Disable",
    "Left",
    "Right",
    "Unseen Text",
    "After Choices",
    "Transitions",
    "Text Speed",
    "Auto-Forward Time",
    "Audio",
    "Music Volume",
    "Sound Volume",
    "Voice Volume",
    "Test",
    "Mute All",
    "Accessibility",
    "Self-Voicing",
    "Clipboard Voicing",
    "High Contrast Text",
    "Line Spacing",
    "Text Size",
    "Font",
    "Sync",
    "Empty Slot",
    "Auto Saves",
    "Quick Saves",
    "Page {}",
    "Automatic saves",
    "Quick saves",
    "Quick save complete.",
    "The dialogue history is empty.",
    "Keyboard",
    "Mouse",
    "Gamepad",
    "Skipping",
    "Auto-Forward",
    "Language",
    "Are you sure?",
    "Are you sure you want to quit?",
    "Are you sure you want to return to the main menu?\nThis will lose unsaved progress.",
    "Are you sure you want to overwrite your save?",
    "Are you sure you want to delete this save?",
    "Loading will lose unsaved progress.\nAre you sure you want to do this?",
)

_ASSET_EXT_RE = re.compile(
    r"\.(?:png|jpe?g|webp|gif|bmp|svg|ico|ogg|mp3|wav|flac|opus|webm|mp4|ogv|avi|ttf|otf|woff2?|rpy[mc]?|rpa|json|xml|csv|txt|shader|glsl)\b",
    re.IGNORECASE,
)
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{4}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
_PATH_LIKE_RE = re.compile(r"^(?:gui|images|audio|music|sfx|voice|fonts|tl|renpy|screens|cache)/", re.IGNORECASE)
_TECH_IDENT_RE = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)+$|^[a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z0-9_.]+$")
_ARABIC_RE = re.compile(r"[\u0600-\u06FF\uFE70-\uFEFF]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")

_OUR_GENERATED_FILES = {"zz_arabic_translator.rpy", "zz_arabic_translator.rpyc"}


def is_translatable_value(key: str, value: str) -> bool:
    """تحديد ما إذا كان النص في Ren'Py نصاً بشرياً قابلاً للترجمة وليس مساراً أو معرّفاً برمجياً."""
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not stripped:
        return False
    if _HEX_COLOR_RE.match(stripped):
        return False
    if _PATH_LIKE_RE.match(stripped):
        return False
    if "/" in stripped and _ASSET_EXT_RE.search(stripped):
        return False
    if re.fullmatch(r"[\w./\\-]+\.(?:png|jpe?g|webp|ogg|mp3|wav|webm|mp4|ttf|otf|rpy[mc]?|rpa)", stripped, re.IGNORECASE):
        return False
    if stripped.startswith(("http://", "https://", "mailto:")):
        return False

    # التحقق من أن النص ليس عربياً مسبقاً (>35%)
    non_ws = re.sub(r"\s+", "", stripped)
    if non_ws:
        ar_count = len(_ARABIC_RE.findall(non_ws))
        if ar_count / len(non_ws) > 0.35:
            return False

    single_line = " ".join(stripped.splitlines())
    masked = mask_line(single_line, extra_re=RENPY_PLACEHOLDER_RE).masked.strip()
    if not _ASCII_LETTER_RE.search(masked):
        return False

    # رفض المعرّفات البرمجية مثل player_hp_bar أو config.name
    if " " not in masked and _TECH_IDENT_RE.match(masked):
        return False

    # رفض علامات الألوان المفردة أو المعرّفات اللغوية القصيرة جداً مثل ar / en
    if len(masked) == 1 and masked.isalpha() and masked.lower() not in ("i", "a"):
        return False

    return True


@dataclass
class RenPySourceGroup:
    """مجموعة نصوص مجمّعة حسب المصدر (أرشيف .rpa / ملفات game/ حرة / tl/english / الواجهة الافتراضية)."""

    group_id: str
    display_path: str
    relative_path: str
    entries: List[RenPyTextEntry] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)
    score: int = 85


@dataclass
class RenPyCollectionResult:
    """نتيجة جمع كل مصادر السكربتات والخطوط داخل لعبة Ren'Py."""

    game_dir: str
    groups: List[RenPySourceGroup] = field(default_factory=list)
    detected_fonts: List[str] = field(default_factory=list)
    used_tl_english: bool = False
    hints: List[str] = field(default_factory=list)


def _logical_stem(rel_path: str) -> str:
    norm = rel_path.replace("\\", "/").lstrip("/").lower()
    for ext in (".rpymc", ".rpyc", ".rpym", ".rpy"):
        if norm.endswith(ext):
            return norm[: -len(ext)]
    return norm


def _tl_language_from_path(rel_path: str) -> Optional[str]:
    norm = rel_path.replace("\\", "/").lstrip("/")
    parts = norm.split("/")
    if len(parts) >= 3 and parts[0].lower() == "tl":
        return parts[1].lower()
    return None


def _is_ignored_renpy_path(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("/")
    low = norm.lower()
    base = os.path.basename(low)
    if base in _OUR_GENERATED_FILES:
        return True
    tl_lang = _tl_language_from_path(norm)
    if tl_lang == "arabic":
        return True
    return False


def _parse_script_blob(raw_bytes: bytes, rel_path: str) -> Tuple[List[RenPyTextEntry], bool]:
    low = rel_path.lower()
    if low.endswith((".rpyc", ".rpymc")):
        try:
            return extract_rpyc_entries(raw_bytes, rel_path), True
        except Exception:
            return [], False
    try:
        from formats.base import detect_bytes_encoding

        enc = detect_bytes_encoding(raw_bytes)
        text = raw_bytes.decode(enc, errors="replace")
        return extract_rpy_entries(text, rel_path), True
    except Exception:
        return [], False


def _parse_script_file(full_path: str, rel_path: str) -> Tuple[List[RenPyTextEntry], bool]:
    low = rel_path.lower()
    if low.endswith((".rpyc", ".rpymc")):
        try:
            with open(full_path, "rb") as f:
                return extract_rpyc_entries(f.read(), rel_path), True
        except Exception:
            return [], False
    try:
        text, _ = read_text_file_with_encoding(full_path)
        return extract_rpy_entries(text, rel_path), True
    except Exception:
        return [], False


def _prefer_rpyc_over_rpy(
    items: Dict[str, callable]
) -> List[Tuple[str, List[RenPyTextEntry]]]:
    """لكل مسار منطقي، نفضّل .rpyc إن نجح تحليله لحمل معرّفات AST، وإلا نعود إلى .rpy (مع دعم التوازي)."""
    by_stem: Dict[str, Dict[str, Tuple[str, callable]]] = {}
    for rel_path, loader in items.items():
        stem = _logical_stem(rel_path)
        bucket = by_stem.setdefault(stem, {})
        ext = os.path.splitext(rel_path)[1].lower()
        bucket[ext] = (rel_path, loader)

    def _resolve_stem(stem: str) -> Optional[Tuple[str, str, List[RenPyTextEntry]]]:
        variants = by_stem[stem]
        chosen_entries: List[RenPyTextEntry] = []
        chosen_path = ""
        for ext in (".rpyc", ".rpymc", ".rpy", ".rpym"):
            if ext not in variants:
                continue
            rel_path, loader = variants[ext]
            entries, ok = loader()
            if ok and entries:
                chosen_entries = entries
                chosen_path = rel_path
                break
            if ok and not chosen_path:
                chosen_entries = entries
                chosen_path = rel_path
        if chosen_path and chosen_entries:
            return stem, chosen_path, chosen_entries
        return None

    sorted_stems = sorted(by_stem)
    results_with_stem: List[Tuple[str, str, List[RenPyTextEntry]]] = []
    if len(sorted_stems) >= 16:
        max_workers = min(4, os.cpu_count() or 2)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            for item in pool.map(_resolve_stem, sorted_stems):
                if item is not None:
                    results_with_stem.append(item)
        results_with_stem.sort(key=lambda x: x[0])
    else:
        for stem in sorted_stems:
            item = _resolve_stem(stem)
            if item is not None:
                results_with_stem.append(item)
    return [(p, ents) for _, p, ents in results_with_stem]


_NON_EN_LATIN_CHAR_RE = re.compile(r"[¿¡ñÑáéíóúÁÉÍÓÚüÜàèêîôûÀÈÊÇçãõÃÕäöüßÄÖẞłŁąęśźżćń]")
_EN_LATIN_WORD_RE = re.compile(
    r"\b(?:the|and|you|that|this|with|for|are|was|not|have|but|what|your|from|they|would|about|start|load|save|options|help|quit|exit)\b",
    re.IGNORECASE,
)
_NON_EN_LATIN_WORD_RE = re.compile(
    r"\b(?:que|los|las|una|para|con|por|como|pero|está|estoy|tengo|comenzar|cargar|salir|ayuda|opciones|acerca|les|des|est|pour|avec|dans|vous|nous|pas|não|você|mais|uma|und|der|die|das|nicht|ich|ist|ein|eine|che|non|sono|per)\b",
    re.IGNORECASE,
)


def _latin_lang_profile(
    entries: List[RenPyTextEntry],
    limit: int = 500,
    memo: Optional[Dict[str, bool]] = None,
) -> Tuple[int, int, int]:
    total_words = 0
    en_hits = 0
    non_en_hits = 0
    checked = 0
    cache = memo if memo is not None else {}
    for ent in entries:
        txt = ent.text
        if not txt:
            continue
        ok = cache.get(txt)
        if ok is None:
            ok = is_translatable_value(ent.kind, txt)
            cache[txt] = ok
        if not ok:
            continue
        checked += 1
        words = re.findall(r"[A-Za-zÀ-ÿ]+", txt)
        total_words += len(words)
        en_hits += len(_EN_LATIN_WORD_RE.findall(txt))
        non_en_hits += len(_NON_EN_LATIN_CHAR_RE.findall(txt)) + len(_NON_EN_LATIN_WORD_RE.findall(txt))
        if checked >= limit:
            break
    return total_words, en_hits, non_en_hits


def _is_non_english_latin_base(
    base_entries: List[RenPyTextEntry],
    tl_en_entries: List[RenPyTextEntry],
    base_ascii: int,
    en_ascii: int,
    memo: Optional[Dict[str, bool]] = None,
) -> bool:
    if en_ascii < 15 or en_ascii < int(base_ascii * 0.15):
        return False
    b_words, b_en, b_non_en = _latin_lang_profile(base_entries, memo=memo)
    e_words, e_en, _ = _latin_lang_profile(tl_en_entries, memo=memo)
    if b_words < 20 or e_words < 20 or e_en < 10:
        return False
    b_en_rate = b_en / b_words
    e_en_rate = e_en / e_words
    b_non_en_rate = b_non_en / b_words
    return bool(
        e_en_rate > b_en_rate * 1.6
        and (b_non_en >= 10 or b_non_en_rate >= 0.03 or b_en_rate < 0.05)
    )


def _count_ascii_translatable(
    entries: List[RenPyTextEntry],
    memo: Optional[Dict[str, bool]] = None,
) -> Tuple[int, int]:
    total_nonempty = 0
    ascii_trans = 0
    cache = memo if memo is not None else {}
    for ent in entries:
        txt = ent.text
        if txt and txt.strip():
            total_nonempty += 1
            ok = cache.get(txt)
            if ok is None:
                ok = is_translatable_value(ent.kind, txt)
                cache[txt] = ok
            if ok:
                ascii_trans += 1
    return ascii_trans, total_nonempty


_COLLECTION_CACHE_LOCK = threading.Lock()
_COLLECTION_CACHE: "OrderedDict[Tuple[str, Tuple[Tuple[str, int, int], ...]], RenPyCollectionResult]" = OrderedDict()
_COLLECTION_CACHE_MAX = 8


def invalidate_renpy_collection_cache(game_dir: Optional[str] = None) -> None:
    """مسح كاش جمع مصادر Ren'Py كلياً أو للعبة محددة."""
    with _COLLECTION_CACHE_LOCK:
        if game_dir is None:
            _COLLECTION_CACHE.clear()
            return
        root_norm = os.path.normcase(os.path.abspath(resolve_renpy_game_root(game_dir)))
        for k in [k for k in _COLLECTION_CACHE if k[0] == root_norm]:
            _COLLECTION_CACHE.pop(k, None)


_DATA_FILE_EXTS = (".json", ".csv", ".tsv", ".yaml", ".yml", ".xml", ".ini")
_MAX_RENPY_DATA_FILE_BYTES = 10 * 1024 * 1024
_IGNORED_RENPY_DATA_FILES = frozenset({
    "package.json",
    "package-lock.json",
    "manifest.json",
    "settings.json",
    "config.json",
    "zz_arabic_data.json",
    "backup_manifest.json",
    "arabicoverride.json",
    "tsconfig.json",
    "renpy.json",
})
_SIBLING_LANG_FILE_TOKENS = frozenset({
    "fr", "de", "es", "es_latam", "es_419", "ru", "it", "pt", "pt_br", "pt_pt",
    "ja", "jp", "zh", "zh_cn", "zh_tw", "zh_hans", "zh_hant", "ko", "pl", "tr",
    "nl", "uk", "cs", "hu", "sv", "no", "da", "fi", "el", "th", "vi", "id", "ar",
    "french", "german", "spanish", "russian", "italian", "portuguese", "japanese",
    "chinese", "korean", "polish", "turkish", "dutch", "arabic",
})
_RENPY_UI_SINGLE_WORDS = frozenset({
    "play", "start", "options", "settings", "quit", "exit", "save", "load",
    "continue", "resume", "back", "cancel", "confirm", "credits", "language",
    "audio", "graphics", "controls", "yes", "no", "ok", "retry", "restart",
    "pause", "help", "about", "inventory", "quests", "map", "journal", "shop",
})
_RENPY_DATA_TECH_VAL_RE = re.compile(
    r"^(?:[a-z0-9]+_[a-z0-9_]+|[A-Z0-9]+_[A-Z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*|[a-z0-9_.-]+)$"
)


def _is_ignored_renpy_data_relpath(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("/")
    low = norm.lower()
    base = os.path.basename(low)
    if base in _IGNORED_RENPY_DATA_FILES:
        return True
    tl_lang = _tl_language_from_path(norm)
    if tl_lang and tl_lang not in ("english", "en"):
        return True
    stem = os.path.splitext(base)[0]
    tokens = [t for t in re.split(r"[._\-]+", stem) if t]
    if any(t in _SIBLING_LANG_FILE_TOKENS for t in tokens) and not any(
        t in ("en", "eng", "english", "en_us", "en_gb") for t in tokens
    ):
        return True
    return False


def _is_clean_renpy_data_entry(flat_key: str, val: str) -> bool:
    if not isinstance(val, str):
        return False
    stripped = val.strip()
    if not stripped or len(stripped) < 2:
        return False
    leaf = (flat_key or "").split(".")[-1].split("[")[0].strip().lower()
    if leaf in _PY_TECH_DICT_KEYS or leaf.endswith(_PY_ASSIGN_TECH_SUFFIXES):
        return False
    if not is_translatable_value(flat_key, val):
        return False
    if " " not in stripped:
        if _RENPY_DATA_TECH_VAL_RE.fullmatch(stripped):
            return False
        if leaf in _PY_TEXT_DICT_KEYS:
            return bool(re.search(r"[A-Z][a-z]", stripped)) or stripped.lower() in _RENPY_UI_SINGLE_WORDS
        if stripped.lower() in _RENPY_UI_SINGLE_WORDS:
            return True
        return bool(stripped[0].isupper() and any(c.islower() for c in stripped[1:]) and "/" not in stripped and "." not in stripped)
    return True


def _extract_renpy_data_file_entries(raw_bytes: bytes, rel_path: str) -> List[RenPyTextEntry]:
    """استخراج النصوص البشرية من ملفات البيانات المهيكلة داخل Ren'Py (JSON/CSV/YAML/XML/INI)."""
    if not raw_bytes or len(raw_bytes) > _MAX_RENPY_DATA_FILE_BYTES:
        return []
    if _is_ignored_renpy_data_relpath(rel_path):
        return []
    ext = os.path.splitext(rel_path.lower())[1]
    text, enc, has_bom = decode_bytes_with_encoding_meta(raw_bytes)
    pairs: List[Tuple[str, str]] = []

    try:
        if ext == ".json":
            data = json.loads(clean_jsonc(text))
            pairs = [(k, v) for _, k, v in flatten_json_strings(data)]
        elif ext in (".csv", ".tsv"):
            delim = "\t" if ext == ".tsv" else ","
            if ext == ".csv":
                first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
                if ";" in first_line and "," not in first_line:
                    delim = ";"
            rows = list(csv.reader(io.StringIO(text), delimiter=delim))
            if rows:
                skip_cols = _PY_TECH_DICT_KEYS | SIBLING_LANG_COLS | {
                    "key", "keys", "rowname", "row_name", "msgid", "term"
                }
                first_row = rows[0]
                looks_like_hdr = len(rows) >= 2 and all(
                    isinstance(c, str) and 0 < len(c.strip()) <= 40 for c in first_row if c.strip()
                )
                if looks_like_hdr:
                    headers = [c.strip() for c in first_row]
                    data_rows = rows[1:]
                else:
                    headers = []
                    data_rows = rows
                for row in data_rows:
                    for c_idx, cell in enumerate(row):
                        if not isinstance(cell, str) or not cell.strip():
                            continue
                        col_name = headers[c_idx] if c_idx < len(headers) else ""
                        if col_name and col_name.lower() in skip_cols:
                            continue
                        pairs.append((col_name or f"col_{c_idx}", cell))
        elif ext in (".yaml", ".yml"):
            doc = YamlFormatHandler().load_from_text(text, encoding=enc, has_bom=has_bom)
            pairs = [(k, v) for _, k, v in doc.entries]
        elif ext == ".ini":
            doc = IniFormatHandler().load_from_text(text, ext=".ini", encoding=enc, has_bom=has_bom)
            pairs = [(k, v) for _, k, v in doc.entries]
        elif ext == ".xml":
            root = ET.fromstring(text)
            for idx, el in enumerate(root.iter()):
                tag_name = el.tag.split("}")[-1] if "}" in el.tag else el.tag
                if el.text and el.text.strip():
                    pairs.append((tag_name or f"xml_{idx}", el.text.strip()))
                if el.tail and el.tail.strip():
                    pairs.append((tag_name or f"xml_tail_{idx}", el.tail.strip()))
    except Exception:
        return []

    out: List[RenPyTextEntry] = []
    for k, v in pairs:
        if _is_clean_renpy_data_entry(k, v):
            out.append(
                RenPyTextEntry(
                    kind="data_text",
                    text=v,
                    source_file=rel_path,
                )
            )
    return out


def _compute_renpy_game_fingerprint(
    game_sub: str,
) -> Tuple[Tuple[str, int, int], ...]:
    items: List[Tuple[str, int, int]] = []
    if not os.path.isdir(game_sub):
        return ()
    tracked_exts = (
        ".rpa", ".rpy", ".rpyc", ".rpym", ".rpymc",
        ".ttf", ".otf", ".ttc",
    ) + _DATA_FILE_EXTS
    for root, dirs, files in os.walk(game_sub):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__", "cache", "saves"))
        for fname in sorted(files):
            low = fname.lower()
            if not low.endswith(tracked_exts):
                continue
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, game_sub).replace("\\", "/")
            if _is_ignored_renpy_path(rel):
                continue
            if low.endswith(_DATA_FILE_EXTS) and _is_ignored_renpy_data_relpath(rel):
                continue
            try:
                st = os.stat(full)
                items.append((rel, int(st.st_size), int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))))
            except OSError:
                continue
    return tuple(items)


def collect_renpy_sources(game_dir: str, use_cache: bool = True) -> RenPyCollectionResult:
    """جمع وترتيب كافة مصادر النصوص والخطوط في لعبة Ren'Py بأولوية غير مُتلفة."""
    root_dir = resolve_renpy_game_root(game_dir)
    game_sub = os.path.join(root_dir, "game")
    if not os.path.isdir(game_sub):
        return RenPyCollectionResult(game_dir=root_dir)

    cache_key: Optional[Tuple[str, Tuple[Tuple[str, int, int], ...]]] = None
    if use_cache:
        fp = _compute_renpy_game_fingerprint(game_sub)
        cache_key = (os.path.normcase(os.path.abspath(root_dir)), fp)
        with _COLLECTION_CACHE_LOCK:
            cached = _COLLECTION_CACHE.get(cache_key)
            if cached is not None:
                _COLLECTION_CACHE.move_to_end(cache_key)
                return cached

    result = RenPyCollectionResult(game_dir=root_dir)

    loose_scripts: Dict[str, callable] = {}
    loose_data_files: Dict[str, str] = {}
    rpa_files: List[str] = []
    font_paths: Set[str] = set()

    for root, dirs, files in os.walk(game_sub):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "cache", "saves")]
        for fname in sorted(files):
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, game_sub).replace("\\", "/")
            if _is_ignored_renpy_path(rel):
                continue
            low = fname.lower()
            if low.endswith(".rpa"):
                rpa_files.append(full)
            elif low.endswith((".ttf", ".otf", ".ttc")):
                font_paths.add(rel)
            elif low.endswith((".rpy", ".rpyc", ".rpym", ".rpymc")):
                loose_scripts[rel] = lambda p=full, r=rel: _parse_script_file(p, r)
            elif low.endswith(_DATA_FILE_EXTS) and not _is_ignored_renpy_data_relpath(rel):
                loose_data_files[rel] = full

    loose_stems = {_logical_stem(p) for p in loose_scripts}
    loose_data_lows = {p.lower() for p in loose_data_files}

    # جمع سكربتات وخطوط أرشيفات .rpa مع منح الأولوية للملفات الحرة عند تطابق الاسم
    rpa_groups_raw: List[Tuple[str, str, List[RenPyTextEntry]]] = []
    rpa_data_entries: List[RenPyTextEntry] = []
    for rpa_path in sorted(rpa_files):
        archive = parse_rpa_index(rpa_path)
        if archive is None:
            continue
        for fmem in list_rpa_font_members(archive):
            if not _is_ignored_renpy_path(fmem):
                font_paths.add(fmem)

        rpa_by_stem: Dict[str, Dict[str, str]] = {}
        for mem in list_rpa_script_members(archive):
            if _is_ignored_renpy_path(mem):
                continue
            stem = _logical_stem(mem)
            if stem in loose_stems:
                continue
            ext = os.path.splitext(mem)[1].lower()
            rpa_by_stem.setdefault(stem, {})[ext] = mem

        primary_mems: List[str] = []
        fallback_mems: List[str] = []
        for stem, variants in sorted(rpa_by_stem.items()):
            if ".rpyc" in variants:
                primary_mems.append(variants[".rpyc"])
                for fb_ext in (".rpymc", ".rpy", ".rpym"):
                    if fb_ext in variants:
                        fallback_mems.append(variants[fb_ext])
            elif ".rpymc" in variants:
                primary_mems.append(variants[".rpymc"])
                for fb_ext in (".rpy", ".rpym"):
                    if fb_ext in variants:
                        fallback_mems.append(variants[fb_ext])
            else:
                for fb_ext in (".rpy", ".rpym"):
                    if fb_ext in variants:
                        primary_mems.append(variants[fb_ext])

        primary_blobs = read_rpa_members_batch(rpa_path, archive, primary_mems)
        rpa_items: Dict[str, callable] = {
            mem: (lambda b=blob, m=mem: _parse_script_blob(b, m))
            for mem, blob in primary_blobs.items()
        }

        parsed_primary = _prefer_rpyc_over_rpy(rpa_items)
        parsed_stems_ok = {_logical_stem(p) for p, ents in parsed_primary if ents}
        fallback_needed_mems = [
            mem for mem in fallback_mems if _logical_stem(mem) not in parsed_stems_ok
        ]

        merged: List[RenPyTextEntry] = []
        for _, ents in parsed_primary:
            merged.extend(ents)

        if fallback_needed_mems:
            fb_blobs = read_rpa_members_batch(rpa_path, archive, fallback_needed_mems)
            fb_items: Dict[str, callable] = {
                mem: (lambda b=blob, m=mem: _parse_script_blob(b, m))
                for mem, blob in fb_blobs.items()
            }
            for _, ents in _prefer_rpyc_over_rpy(fb_items):
                merged.extend(ents)

        if merged:
            rpa_groups_raw.append((rpa_path, os.path.basename(rpa_path), merged))

        rpa_data_mems = [
            dmem for dmem in list_rpa_data_members(archive)
            if not _is_ignored_renpy_path(dmem)
            and dmem.lower() not in loose_data_lows
            and not _is_ignored_renpy_data_relpath(dmem)
        ]
        if rpa_data_mems:
            data_blobs = read_rpa_members_batch(rpa_path, archive, rpa_data_mems)
            for dmem in rpa_data_mems:
                dblob = data_blobs.get(dmem)
                if dblob:
                    rpa_data_entries.extend(
                        _extract_renpy_data_file_entries(dblob, f"{os.path.basename(rpa_path)}::{dmem}")
                    )

    loose_parsed = _prefer_rpyc_over_rpy(loose_scripts)
    loose_merged: List[RenPyTextEntry] = []
    for _, ents in loose_parsed:
        loose_merged.extend(ents)

    loose_data_entries: List[RenPyTextEntry] = []
    for drel, dfull in sorted(loose_data_files.items()):
        try:
            with open(dfull, "rb") as df:
                dbytes = df.read(_MAX_RENPY_DATA_FILE_BYTES + 1)
            if len(dbytes) <= _MAX_RENPY_DATA_FILE_BYTES:
                loose_data_entries.extend(_extract_renpy_data_file_entries(dbytes, drel))
        except OSError:
            continue

    # فصل الإدخالات الأساسية عن tl/english وعن اللغات الشقيقة
    base_groups: List[Tuple[str, str, str, List[RenPyTextEntry], int, List[str]]] = []
    tl_english_entries: List[RenPyTextEntry] = []

    def _split_entries(
        all_ents: List[RenPyTextEntry],
    ) -> Tuple[List[RenPyTextEntry], List[RenPyTextEntry]]:
        base_part: List[RenPyTextEntry] = []
        en_part: List[RenPyTextEntry] = []
        for ent in all_ents:
            tl_dir_lang = _tl_language_from_path(ent.source_file)
            eff_lang = (ent.language or tl_dir_lang or "").strip().lower()
            if eff_lang in ("english", "en"):
                en_part.append(ent)
            elif eff_lang:
                # تجاهل اللغات الشقيقة (russian, spanish, japanese, ...)
                continue
            else:
                base_part.append(ent)
        return base_part, en_part

    for rpa_path, rpa_name, merged in rpa_groups_raw:
        base_e, en_e = _split_entries(merged)
        tl_english_entries.extend(en_e)
        if base_e:
            base_groups.append(
                (
                    f"rpa:{rpa_name}",
                    rpa_path,
                    f"game/{rpa_name}",
                    base_e,
                    90,
                    [
                        f"أرشيف Ren'Py ({rpa_name}): استخراج آمن لنصوص الحوار والواجهة بدون تعديل الأرشيف",
                    ],
                )
            )

    if loose_merged:
        base_e, en_e = _split_entries(loose_merged)
        tl_english_entries.extend(en_e)
        if base_e:
            base_groups.append(
                (
                    "loose",
                    game_sub,
                    "game/",
                    base_e,
                    85,
                    [
                        "ملفات سكربت Ren'Py الحرة (.rpy / .rpyc) داخل game/",
                    ],
                )
            )

    trans_memo: Dict[str, bool] = {}
    all_base_entries = [e for grp in base_groups for e in grp[3]]
    base_ascii, base_total = _count_ascii_translatable(all_base_entries, memo=trans_memo)
    en_ascii, _ = _count_ascii_translatable(tl_english_entries, memo=trans_memo)
    base_ratio = (base_ascii / base_total) if base_total else 0.0

    use_tl_en = bool(
        en_ascii > 0
        and (
            base_ascii == 0
            or base_ratio < 0.35
            or _is_non_english_latin_base(
                all_base_entries, tl_english_entries, base_ascii, en_ascii, memo=trans_memo
            )
        )
    )
    result.used_tl_english = use_tl_en

    selected_groups: List[RenPySourceGroup] = []
    if use_tl_en:
        covered_tl_texts = {
            e.text.strip() for e in tl_english_entries if e.text and e.text.strip()
        } | {
            e.old_key.strip() for e in tl_english_entries if e.old_key and e.old_key.strip()
        }
        merged_tl_en = list(tl_english_entries)
        for bent in all_base_entries:
            if (
                bent.kind in ("character_name", "config_text", "python_data", "python_template")
                and bent.text
                and bent.text.strip() not in covered_tl_texts
            ):
                covered_tl_texts.add(bent.text.strip())
                merged_tl_en.append(bent)
        selected_groups.append(
            RenPySourceGroup(
                group_id="tl_english",
                display_path=os.path.join(game_sub, "tl", "english"),
                relative_path="game/tl/english/",
                entries=merged_tl_en,
                reasons=[
                    "النصوص الأساسية غير إنجليزية؛ تم اختيار ترجمة game/tl/english/ تلقائياً مع حفظ المعرّفات الأصلية",
                ],
                score=92,
            )
        )
        result.hints.append(
            f"اكتشاف لغة أساسية غير إنجليزية ({base_ascii}/{base_total}) — اعتماد game/tl/english/ ({en_ascii} نص)"
        )
    else:
        for gid, dpath, rpath, ents, score, reasons in base_groups:
            selected_groups.append(
                RenPySourceGroup(
                    group_id=gid,
                    display_path=dpath,
                    relative_path=rpath,
                    entries=ents,
                    reasons=reasons,
                    score=score,
                )
            )

    # جمع النصوص الموجودة بالفعل لتجنب تكرار عبارات Ren'Py القياسية وملفات البيانات
    covered_texts: Set[str] = set()
    py_data_count = 0
    py_tmpl_count = 0
    for grp in selected_groups:
        for ent in grp.entries:
            if ent.kind == "python_data":
                py_data_count += 1
            elif ent.kind == "python_template":
                py_tmpl_count += 1
            if ent.text:
                covered_texts.add(ent.text.strip())
            if ent.old_key:
                covered_texts.add(ent.old_key.strip())

    # مجموعة ملفات البيانات المهيكلة (JSON / CSV / YAML / XML / INI) من game/ و .rpa
    all_data_raw = loose_data_entries + rpa_data_entries
    data_entries: List[RenPyTextEntry] = []
    for dent in all_data_raw:
        key_s = dent.text.strip()
        if not key_s or key_s in covered_texts:
            continue
        covered_texts.add(key_s)
        data_entries.append(dent)

    if data_entries:
        data_sources_cnt = len({e.source_file for e in data_entries})
        selected_groups.append(
            RenPySourceGroup(
                group_id="data_files",
                display_path=os.path.join(game_sub, "__renpy_data__"),
                relative_path="game/ (ملفات البيانات JSON/CSV/YAML/XML/INI)",
                entries=data_entries,
                reasons=[
                    f"اكتشاف عميق لملفات البيانات المهيكلة ({data_sources_cnt} ملف): {len(data_entries)} نص واجهة/قصة",
                ],
                score=80,
            )
        )
        result.hints.append(
            f"ملفات البيانات المهيكلة في Ren'Py: {len(data_entries)} نص من {data_sources_cnt} ملف (JSON/CSV/YAML/XML/INI)."
        )

    if py_data_count or py_tmpl_count:
        result.hints.append(
            f"تحليل بايثون العميق (AST): {py_data_count} نص من القواميس/القوائم/الوسائط و{py_tmpl_count} قالب ديناميكي (f-string/.format/%)."
        )

    common_entries: List[RenPyTextEntry] = []
    for ui_str in RENPY_COMMON_UI_STRINGS:
        if ui_str.strip() not in covered_texts:
            common_entries.append(
                RenPyTextEntry(
                    kind="tl_string",
                    text=ui_str,
                    old_key=ui_str,
                    source_file="renpy/common",
                )
            )
    if common_entries and selected_groups:
        selected_groups.append(
            RenPySourceGroup(
                group_id="renpy_common",
                display_path=os.path.join(game_sub, "__renpy_common__"),
                relative_path="renpy/common (القوائم والإعدادات القياسية)",
                entries=common_entries,
                reasons=[
                    "تغطية عبارات واجهة Ren'Py الافتراضية (الحفظ، الإعدادات، رسائل التأكيد)",
                ],
                score=60,
            )
        )

    result.groups = selected_groups
    result.detected_fonts = sorted(font_paths)
    if result.detected_fonts:
        result.hints.append(f"خطوط اللعبة المكتشفة ({len(result.detected_fonts)}): {', '.join(result.detected_fonts[:6])}")
    if use_cache and cache_key is not None:
        with _COLLECTION_CACHE_LOCK:
            _COLLECTION_CACHE[cache_key] = result
            _COLLECTION_CACHE.move_to_end(cache_key)
            while len(_COLLECTION_CACHE) > _COLLECTION_CACHE_MAX:
                _COLLECTION_CACHE.popitem(last=False)
    return result


class RenPyLanguageScanner:
    """فاحص مصادر النصوص لألعاب Ren'Py وإصدار مرشحي الترجمة الموحدين."""

    def scan(self, engine: EngineInfo) -> Tuple[List[CandidateFile], List[str]]:
        collection = collect_renpy_sources(engine.game_dir)
        candidates: List[CandidateFile] = []
        hints: List[str] = list(collection.hints)
        trans_memo: Dict[str, bool] = {}

        for grp in collection.groups:
            total = len(grp.entries)
            translatable = 0
            for ent in grp.entries:
                txt = ent.text
                ok = trans_memo.get(txt)
                if ok is None:
                    ok = is_translatable_value(ent.kind, txt)
                    trans_memo[txt] = ok
                if ok:
                    translatable += 1
            if translatable <= 0:
                continue
            reasons = list(grp.reasons) + [
                f"عناصر قابلة للترجمة: {translatable}/{total}"
            ]
            candidates.append(
                CandidateFile(
                    path=grp.display_path,
                    relative_path=grp.relative_path,
                    format_name="renpy_game",
                    score=grp.score,
                    reasons=reasons,
                    dll_matched=True,
                    contains_arabic=False,
                    total_entries=total,
                    translatable_entries=translatable,
                    skip_backup=True,
                )
            )

        candidates.sort(key=lambda c: (c.score, c.translatable_entries), reverse=True)
        return candidates, hints
