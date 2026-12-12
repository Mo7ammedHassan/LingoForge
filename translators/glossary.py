# -*- coding: utf-8 -*-
"""قاموس مصطلحات الألعاب والقاموس المخصص (Gaming Glossary & Custom Dictionary)."""

from dataclasses import dataclass
import json
import os
import re
import sys
from typing import Dict, List, Optional, Tuple

from arabic.protector import MaskedLine
from core.backup import BackupManager, atomic_write_text
from core.fonts import get_translator_root, get_user_data_dir
from formats.json_handler import clean_jsonc


def get_default_glossary_path() -> str:
    """إرجاع مسار قاموس الألعاب الافتراضي المدمج (يدعم PyInstaller `_MEIPASS`)."""
    return os.path.join(
        get_translator_root(), "assets", "glossary", "default_gaming_glossary.json"
    )


def get_global_user_glossary_path() -> str:
    """إرجاع مسار قاموس المستخدم العام القابل للكتابة (`%APPDATA%\\LingoForge` عند التجميد)."""
    if getattr(sys, "frozen", False):
        return os.path.join(get_user_data_dir(), "user_glossary.json")
    return os.path.join(get_translator_root(), "assets", "glossary", "user_glossary.json")


PROJECT_ROOT = get_translator_root()
DEFAULT_GLOSSARY_PATH = get_default_glossary_path()
GLOBAL_USER_GLOSSARY_PATH = get_global_user_glossary_path()
GAME_GLOSSARY_FILENAME = "glossary.json"

EXACT_UI_DECOR_CHARS = " \t.,:;!?…[]()«»\"'•·▪▫▸◂►◄▶◀★☆→←↑↓><—–-~*+|"

_TOKEN_RE = re.compile(r"\[\[\[(\d+)\]\]\]")
_TOKEN_SPLIT_RE = re.compile(r"(\[\[\[\d+\]\]\])")
_LEAD_TOKEN_RE = re.compile(r"^(\s*)(\[\[\[(\d+)\]\]\])(\s*)")
_TRAIL_TOKEN_RE = re.compile(r"(\s*)(\[\[\[(\d+)\]\]\])(\s*)$")
_FUNGUS_OPEN_TAG_RE = re.compile(r"^\{([A-Za-z][A-Za-z0-9_]*)\}$")

_KEYBOARD_NAMED_KEYS: Tuple[str, ...] = (
    "Left Control",
    "Right Control",
    "Left Windows",
    "Right Windows",
    "Left Command",
    "Right Command",
    "Left Option",
    "Right Option",
    "Print Screen",
    "Scroll Lock",
    "Left Shift",
    "Right Shift",
    "Left Super",
    "Right Super",
    "Left Ctrl",
    "Right Ctrl",
    "Left Alt",
    "Right Alt",
    "Left Win",
    "Right Win",
    "Left Cmd",
    "Right Cmd",
    "Left Meta",
    "Right Meta",
    "LeftShift",
    "RightShift",
    "LeftCtrl",
    "RightCtrl",
    "LeftControl",
    "RightControl",
    "LeftAlt",
    "RightAlt",
    "LeftWindows",
    "RightWindows",
    "LeftCommand",
    "RightCommand",
    "Caps Lock",
    "CapsLock",
    "Num Lock",
    "NumLock",
    "ScrollLock",
    "PrintScreen",
    "Backspace",
    "Back Space",
    "Spacebar",
    "Space Bar",
    "Page Down",
    "PageDown",
    "Page Up",
    "PageUp",
    "Pause Break",
    "Numpad Enter",
    "Keypad Enter",
    "Num Enter",
    "Kp Enter",
    "Arrow Right",
    "Arrow Left",
    "Arrow Down",
    "Arrow Up",
    "Right Arrow",
    "Left Arrow",
    "Down Arrow",
    "Up Arrow",
    "RightArrow",
    "LeftArrow",
    "DownArrow",
    "UpArrow",
    "Alt Graph",
    "Alt Gr",
    "AltGr",
    "L-Shift",
    "R-Shift",
    "L Shift",
    "R Shift",
    "LShift",
    "RShift",
    "L-Ctrl",
    "R-Ctrl",
    "L Ctrl",
    "R Ctrl",
    "LCtrl",
    "RCtrl",
    "L-Alt",
    "R-Alt",
    "L Alt",
    "R Alt",
    "LAlt",
    "RAlt",
    "Control",
    "Windows",
    "Command",
    "Escape",
    "Return",
    "Delete",
    "Insert",
    "PrtScn",
    "PrntScr",
    "PrtScr",
    "PrtSc",
    "SysRq",
    "PgDown",
    "PgUp",
    "PgDn",
    "Shift",
    "Enter",
    "Space",
    "Super",
    "Ctrl",
    "Home",
    "Alt",
    "Tab",
    "Esc",
    "End",
    "Del",
    "Ins",
    "Win",
    "Cmd",
    "Meta",
    "Fn",
    *(f"Numpad {i}" for i in range(10)),
    *(f"NumPad{i}" for i in range(10)),
    *(f"Keypad {i}" for i in range(10)),
    *(f"Num {i}" for i in range(10)),
    *(f"Kp {i}" for i in range(10)),
    *(f"F{i}" for i in range(15, 0, -1)),
)
_KEYBOARD_NAMED_KEY_SET = frozenset(k.lower() for k in _KEYBOARD_NAMED_KEYS)
_NAMED_KEY_ALT = "|".join(re.escape(k) for k in sorted(_KEYBOARD_NAMED_KEYS, key=len, reverse=True))
_COMBO_PART_RE = rf"(?:(?i:{_NAMED_KEY_ALT})|[A-Za-z0-9])"
_KEYBOARD_COMBO_RE = re.compile(
    rf"(?<![A-Za-z0-9_/])({_COMBO_PART_RE}(?:\s*[+/]\s*{_COMBO_PART_RE})+)(?![A-Za-z0-9_/])"
)

_AMBIGUOUS_CONTEXT_KEYS: Tuple[str, ...] = (
    "Escape",
    "Return",
    "Delete",
    "Insert",
    "Control",
    "Shift",
    "Enter",
    "Space",
    "Home",
    "Tab",
    "Alt",
    "End",
    "Del",
    "Ins",
)
_AMBIG_KEY_ALT = "|".join(_AMBIGUOUS_CONTEXT_KEYS)
_CONTEXT_KEY_TOKEN_RE = rf"(?:(?i:{_AMBIG_KEY_ALT})|[A-Z])"
_CONTEXT_CHAIN_ITEM_RE = rf"(?:\x01|(?P<next>(?i:{_AMBIG_KEY_ALT})|[A-Z]))"
_CONTEXT_ACTION_RE = re.compile(
    rf"(?i:\b(?:press|hold(?:\s+down)?|tap|hit|release|push)\s+(?P<the>the\s+)?)"
    rf"(?:['\"(]\s*)?(?P<key>\x01|{_CONTEXT_KEY_TOKEN_RE})(?:\s*['\")])?"
    rf"(?P<chain>(?:\s*(?:,|/|or|and|\+)\s*(?:['\"(]\s*)?(?:\x01|{_CONTEXT_KEY_TOKEN_RE})(?:\s*['\")])?)*)",
)
_CONTEXT_THE_KEY_RE = re.compile(
    rf"(?i:\bthe\s+)(?P<key>{_CONTEXT_KEY_TOKEN_RE})(?i:\s+keys?\b)"
)
_CONTEXT_KEY_WORD_RE = re.compile(
    rf"(?i:\bkeys?\s+)(?P<key>{_CONTEXT_KEY_TOKEN_RE})(?![A-Za-z0-9_'])"
)
_CONTEXT_PARENS_KEY_RE = re.compile(
    r"\(\s*(?P<key>(?:Shift|Enter|Space|Tab|Esc|Escape|Ctrl|Alt|Backspace|"
    r"SHIFT|ENTER|SPACE|TAB|ESC|ESCAPE|CTRL|ALT|BACKSPACE))\s*\)"
)
_AMBIGUOUS_COMBO_LOWER_WORDS = frozenset(
    {"win", "end", "home", "return", "space", "enter", "shift", "alt", "tab"}
)
_CONTEXT_PLUS_KEY_RE = re.compile(
    rf"\x01\s*\+\s*(?P<key>{_CONTEXT_KEY_TOKEN_RE})(?![A-Za-z0-9_'])"
)
_KEYBIND_LABEL_NAMED_KEYS: Tuple[str, ...] = (
    "Shift",
    "Space",
    "Tab",
    "Alt",
    "Enter",
    "Escape",
    "Del",
    "Ins",
)
_KEYBIND_TRAIL_NAMED_KEYS = frozenset({"shift", "tab", "alt", "del", "ins"})
_KEYBIND_LABEL_KEY_RE = rf"(?:(?i:{'|'.join(_KEYBIND_LABEL_NAMED_KEYS)})|[A-Z])"
_CONTEXT_KEYBIND_LEAD_RE = re.compile(
    rf"^\s*(?:(?P<open>[\[(])\s*)?(?P<key>{_KEYBIND_LABEL_KEY_RE})(?:\s*(?P<close>[\])]))?"
    rf"(?P<sep>\s+[-–—]\s+|\s*[:=→]\s+|(?<=[\])])\s*[-–—]\s*)(?P<rest>.+?)\s*$"
)
_CONTEXT_KEYBIND_TRAIL_RE = re.compile(
    rf"^(?P<head>.+?)(?P<sep>\s+[-–—]\s+|\s*[:=→]\s+)"
    rf"(?:(?P<open>[\[(])\s*)?(?P<key>{_KEYBIND_LABEL_KEY_RE})(?:\s*(?P<close>[\])]))?\s*$"
)
_KEYBIND_SEP_FAST_RE = re.compile(r"(?:\s[-–—]\s|\]\s*[-–—]|[:=→])")
_CHAIN_STEP_RE = re.compile(
    rf"\s*(?:,|/|or|and|\+)\s*(?:['\"(]\s*)?{_CONTEXT_CHAIN_ITEM_RE}(?:\s*['\")])?"
)
_KEYBOARD_CTX_FAST_RE = re.compile(
    r"(?:press|hold|tap|hit|release|push|key|\(|\+|\s[-–—]\s|\]\s*[-–—]|[:=→])",
    re.IGNORECASE,
)
_KEYBOARD_ACTION_FAST_RE = re.compile(
    r"(?:press|hold|tap|hit|release|push)", re.IGNORECASE
)
_SAFE_SINGLE_LETTER_FOLLOWERS = frozenset(
    {
        "to",
        "or",
        "and",
        "for",
        "key",
        "keys",
        "now",
        "again",
        "repeatedly",
        "once",
        "twice",
        "when",
        "while",
        "if",
        "then",
        "until",
    }
)


def get_game_glossary_path(game_dir: str) -> str:
    """إرجاع مسار قاموس اللعبة المخصص: <game_dir>/.arabic_translator/glossary.json."""
    return os.path.join(BackupManager.get_state_dir(game_dir), GAME_GLOSSARY_FILENAME)


def ensure_game_glossary_template(game_dir: str) -> Tuple[str, bool]:
    """إنشاء قالب قاموس اللعبة المخصص بأمان إن لم يكن موجوداً (دون استبدال الموجود)."""
    glossary_path = get_game_glossary_path(game_dir)
    if os.path.isfile(glossary_path):
        return glossary_path, False

    template = {
        "version": 1,
        "notes": (
            "قاموس خاص بهذه اللعبة له الأولوية القصوى فوق كل القواميس الأخرى. "
            "أضف عبارات القوائم والأزرار في exact_ui، وأضف أسماء الشخصيات والأماكن "
            "أو المصطلحات داخل الجمل في inline_terms (استخدم null لإبقاء الاسم الإنجليزي كما هو)."
        ),
        "_examples": {
            "exact_ui": {
                "Resume": "استئناف",
                "Press Start": "اضغط ابدأ",
            },
            "inline_terms": {
                "Atma": "أتما",
                "Raya": None,
                "Magic Book": {
                    "translation": "كتاب السحر",
                    "case_sensitive": False,
                },
            },
        },
        "exact_ui": {},
        "inline_terms": {},
    }
    atomic_write_text(
        glossary_path,
        json.dumps(template, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        tmp_suffix=".tmp",
    )
    return glossary_path, True


def _normalize_exact_key(text: str) -> str:
    return " ".join(text.strip().split()).lower()


def _is_richtext_tag_placeholder(token: str) -> bool:
    """تحديد ما إذا كان الرمز المعزول وسم تنسيق غلافياً لا متغيراً نصياً/رقمياً."""
    if not token:
        return False
    if token.startswith("<") and token.endswith(">"):
        return True
    if token.startswith("[") and token.endswith("]"):
        return True
    if token.startswith("{/") and token.endswith("}"):
        return True
    if token.startswith("{") and token.endswith("}") and "=" in token:
        return True
    if token in (r"\{", r"\}"):
        return True
    if re.match(r"^\\(?:c|C)\[#[0-9A-Fa-f]{3,8}\]$", token):
        return True
    return False


def _load_glossary_json(path: str) -> Dict[str, object]:
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = f.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = json.loads(clean_jsonc(raw))
    if not isinstance(data, dict):
        raise ValueError("يجب أن يكون ملف القاموس كائن JSON جذرياً (object).")
    return data


_WORD_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def _is_ascii_word_char(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z") or ("0" <= ch <= "9") or ch == "_"


@dataclass
class InlineTermRule:
    """قاعدة مصطلح مضمّن داخل الجمل (ترجمة ثابتة أو إبقاء كما هو)."""

    term: str
    replacement: Optional[str] = None
    case_sensitive: bool = False


class GamingGlossary:
    """قاموس مصطلحات الألعاب بطبقتي التجاوز الكامل (exact_ui) والمصطلحات المضمنة (inline_terms)."""

    def __init__(
        self,
        exact_ui: Optional[Dict[str, str]] = None,
        inline_terms: Optional[Dict[str, object]] = None,
        loaded_sources: Optional[List[str]] = None,
        protect_keyboard_context: bool = False,
    ) -> None:
        self._exact_ui: Dict[str, str] = {}
        self._inline_rules: Dict[Tuple[str, bool], InlineTermRule] = {}
        self._inline_pattern: Optional[re.Pattern] = None
        self._non_wb_pattern: Optional[re.Pattern] = None
        self._wb_by_first_word: Dict[str, List[Tuple[InlineTermRule, str, int]]] = {}
        self._has_inline_rules: bool = False
        self._inline_cs: Dict[str, InlineTermRule] = {}
        self._inline_ci: Dict[str, InlineTermRule] = {}
        self._protect_keyboard_context: bool = bool(protect_keyboard_context)
        self.loaded_sources: List[str] = list(loaded_sources or [])

        if exact_ui is not None or inline_terms is not None:
            self.merge_dict(
                {
                    "exact_ui": exact_ui or {},
                    "inline_terms": inline_terms or {},
                }
            )

    @property
    def is_empty(self) -> bool:
        return (
            not self._exact_ui
            and not self._inline_rules
            and not self._protect_keyboard_context
        )

    @property
    def exact_ui_count(self) -> int:
        return len(self._exact_ui)

    @property
    def inline_terms_count(self) -> int:
        return len(self._inline_rules)

    def merge_dict(self, data: Dict[str, object]) -> None:
        """دمج قاموس فوق القاموس الحالي بحيث يغلب الأعلى أولوية."""
        if not isinstance(data, dict):
            return

        if "protect_keyboard_context" in data:
            self._protect_keyboard_context = bool(data.get("protect_keyboard_context"))

        exact_section = data.get("exact_ui")
        if isinstance(exact_section, dict):
            for raw_k, raw_v in exact_section.items():
                norm_k = _normalize_exact_key(str(raw_k))
                if not norm_k:
                    continue
                if raw_v is None or (isinstance(raw_v, str) and not raw_v.strip()):
                    self._exact_ui.pop(norm_k, None)
                elif isinstance(raw_v, str):
                    self._exact_ui[norm_k] = raw_v.strip()

        inline_section = data.get("inline_terms")
        if isinstance(inline_section, dict):
            for raw_k, raw_v in inline_section.items():
                term = str(raw_k).strip()
                if not term:
                    continue
                norm_lower = term.lower()
                if raw_v is None:
                    self._inline_rules[(norm_lower, False)] = InlineTermRule(
                        term=term, replacement=None, case_sensitive=False
                    )
                elif isinstance(raw_v, str):
                    val = raw_v.strip()
                    if not val:
                        self._inline_rules.pop((norm_lower, False), None)
                        self._inline_rules.pop((term, True), None)
                    elif val.lower() == norm_lower:
                        self._inline_rules[(norm_lower, False)] = InlineTermRule(
                            term=term, replacement=None, case_sensitive=False
                        )
                    else:
                        self._inline_rules[(norm_lower, False)] = InlineTermRule(
                            term=term, replacement=val, case_sensitive=False
                        )
                elif isinstance(raw_v, dict):
                    cs = bool(raw_v.get("case_sensitive", False))
                    rule_key = (term if cs else norm_lower, cs)
                    if raw_v.get("keep_as_is") is True or raw_v.get("translation") is None:
                        replacement: Optional[str] = None
                    else:
                        tr = str(raw_v.get("translation", "")).strip()
                        if not tr:
                            self._inline_rules.pop(rule_key, None)
                            continue
                        same_as_src = (tr == term) if cs else (tr.lower() == norm_lower)
                        replacement = None if same_as_src else tr
                    self._inline_rules[rule_key] = InlineTermRule(
                        term=term, replacement=replacement, case_sensitive=cs
                    )

        self._compile_inline_pattern()

    def _compile_inline_pattern(self) -> None:
        self._inline_cs = {}
        self._inline_ci = {}
        self._wb_by_first_word = {}
        self._non_wb_pattern = None
        self._inline_pattern = None
        self._has_inline_rules = bool(self._inline_rules)
        if not self._inline_rules:
            return

        rules = sorted(
            self._inline_rules.values(),
            key=lambda r: (-len(r.term), not r.case_sensitive, r.term.lower(), r.term),
        )
        non_wb_parts: List[str] = []
        for rule in rules:
            if rule.case_sensitive:
                self._inline_cs[rule.term] = rule
            else:
                self._inline_ci[rule.term.lower()] = rule

            m_first = _WORD_TOKEN_RE.match(rule.term)
            if (
                m_first is not None
                and _is_ascii_word_char(rule.term[0])
                and _is_ascii_word_char(rule.term[-1])
            ):
                fw_key = m_first.group(0).lower()
                cmp_key = rule.term if rule.case_sensitive else rule.term.lower()
                self._wb_by_first_word.setdefault(fw_key, []).append(
                    (rule, cmp_key, len(rule.term))
                )
            else:
                left_b = r"(?<![A-Za-z0-9_])" if _is_ascii_word_char(rule.term[0]) else ""
                right_b = r"(?![A-Za-z0-9_])" if _is_ascii_word_char(rule.term[-1]) else ""
                escaped = re.escape(rule.term)
                core = escaped if rule.case_sensitive else f"(?i:{escaped})"
                non_wb_parts.append(f"{left_b}{core}{right_b}")

        if non_wb_parts:
            self._non_wb_pattern = re.compile("|".join(non_wb_parts))
            self._inline_pattern = self._non_wb_pattern

    @classmethod
    def load(
        cls,
        game_dir: Optional[str] = None,
        custom_glossary_path: Optional[str] = None,
        use_default: bool = True,
        use_global: bool = True,
        use_game_glossary: bool = True,
        default_glossary_path: Optional[str] = None,
        global_glossary_path: Optional[str] = None,
        warnings: Optional[List[str]] = None,
    ) -> "GamingGlossary":
        """تحميل ودمج القواميس وفق التسلسل: قاموس اللعبة > المخصص > العام > الافتراضي."""
        glossary = cls()
        def_path = default_glossary_path or get_default_glossary_path()
        glb_path = global_glossary_path or get_global_user_glossary_path()

        layers: List[Tuple[str, Optional[str], bool]] = [
            ("الافتراضي المدمج", def_path if use_default else None, False),
            ("المستخدم العام", glb_path if use_global else None, False),
            (
                "المخصص",
                custom_glossary_path.strip() if isinstance(custom_glossary_path, str) and custom_glossary_path.strip() else None,
                True,
            ),
            (
                "الخاص باللعبة",
                get_game_glossary_path(game_dir) if (use_game_glossary and game_dir) else None,
                False,
            ),
        ]

        for label, path, warn_if_missing in layers:
            if not path:
                continue
            abs_path = os.path.abspath(path)
            if not os.path.isfile(abs_path):
                if warn_if_missing and warnings is not None:
                    warnings.append(f"تعذر العثور على ملف القاموس {label}: '{path}'.")
                continue
            try:
                data = _load_glossary_json(abs_path)
            except Exception as exc:
                if warnings is not None:
                    warnings.append(f"تعذر قراءة ملف القاموس {label} '{abs_path}': {exc}")
                continue
            glossary.merge_dict(data)
            glossary.loaded_sources.append(abs_path)

        return glossary

    def match_exact_ui(self, text: str) -> Optional[str]:
        """مطابقة exact_ui غير حساسة لحالة الأحرف مع حفظ المسافات وعلامات الترقيم الطرفية."""
        if not self._exact_ui or not text or "\n" in text or "\r" in text:
            return None

        m = re.match(r"^(\s*)(.*?)(\s*)$", text)
        if not m:
            return None
        lead_ws, body, trail_ws = m.group(1), m.group(2), m.group(3)
        if not body:
            return None

        norm_full = _normalize_exact_key(body)
        if norm_full in self._exact_ui:
            return f"{lead_ws}{self._exact_ui[norm_full]}{trail_ws}"

        if "[[[" in body or "]]]" in body:
            return None

        prefix_len = 0
        body_len = len(body)
        while prefix_len < body_len and body[prefix_len] in EXACT_UI_DECOR_CHARS:
            prefix_len += 1

        suffix_start = body_len
        while suffix_start > prefix_len and body[suffix_start - 1] in EXACT_UI_DECOR_CHARS:
            suffix_start -= 1

        prefix = body[:prefix_len]
        core = body[prefix_len:suffix_start]
        suffix = body[suffix_start:]
        if not core:
            return None

        norm_core = _normalize_exact_key(core)
        translated = self._exact_ui.get(norm_core)
        if translated is not None:
            return f"{lead_ws}{prefix}{translated}{suffix}{trail_ws}"
        return None

    def match_exact_ui_masked(self, masked_line: MaskedLine) -> Optional[str]:
        """مطابقة exact_ui على السطر المعزول بعد تجريد وسوم التنسيق الغلافية فقط."""
        if not self._exact_ui or not masked_line.masked:
            return None

        middle = masked_line.masked
        placeholders = masked_line.placeholders
        lead_parts: List[str] = []
        trail_parts: List[str] = []

        while middle:
            lm = _LEAD_TOKEN_RE.match(middle)
            rm = _TRAIL_TOKEN_RE.search(middle)

            # دعم وسوم Fungus الغلافية الزوجية مثل {b}...{/b} أو {item}...{/item}
            if lm and rm and lm.end() <= rm.start():
                li = int(lm.group(3))
                ri = int(rm.group(3))
                if 0 <= li < len(placeholders) and 0 <= ri < len(placeholders):
                    ltok = placeholders[li]
                    rtok = placeholders[ri]
                    om = _FUNGUS_OPEN_TAG_RE.match(ltok)
                    if om and rtok == f"{{/{om.group(1)}}}":
                        lead_parts.append(lm.group(1) + lm.group(2) + lm.group(4))
                        trail_parts.append(rm.group(1) + rm.group(2) + rm.group(4))
                        middle = middle[lm.end() : rm.start()]
                        continue

            progressed = False
            if lm:
                li = int(lm.group(3))
                if 0 <= li < len(placeholders) and _is_richtext_tag_placeholder(placeholders[li]):
                    lead_parts.append(lm.group(1) + lm.group(2) + lm.group(4))
                    middle = middle[lm.end() :]
                    progressed = True

            rm = _TRAIL_TOKEN_RE.search(middle)
            if rm:
                ri = int(rm.group(3))
                if 0 <= ri < len(placeholders) and _is_richtext_tag_placeholder(placeholders[ri]):
                    trail_parts.append(rm.group(1) + rm.group(2) + rm.group(4))
                    middle = middle[: rm.start()]
                    progressed = True

            if not progressed:
                break

        if not middle or "[[[" in middle or "]]]" in middle:
            return None

        matched = self.match_exact_ui(middle)
        if matched is None:
            return None

        lead_str = "".join(lead_parts)
        trail_str = "".join(reversed(trail_parts))
        return f"{lead_str}{matched}{trail_str}"

    def _resolve_inline_or_raw(self, raw_text: str) -> str:
        rule = self._inline_cs.get(raw_text) or self._inline_ci.get(raw_text.lower())
        if rule is None or rule.replacement is None:
            return raw_text
        return rule.replacement

    def _is_valid_keyboard_combo(self, combo_text: str) -> bool:
        parts = [p.strip() for p in re.split(r"[+/]", combo_text)]
        if len(parts) < 2:
            return False
        for p in parts:
            rule = self._inline_cs.get(p) or self._inline_ci.get(p.lower())
            if rule is not None and rule.replacement is not None:
                return False
        has_named = False
        for p in parts:
            low = p.lower()
            if low in _KEYBOARD_NAMED_KEY_SET:
                if low in _AMBIGUOUS_COMBO_LOWER_WORDS and not p[0].isupper():
                    continue
                has_named = True
                break
        if has_named:
            return True
        return len(parts) == 4 and {p.upper() for p in parts} == {"W", "A", "S", "D"}

    @staticmethod
    def _replace_spans_in_segment(
        seg: str,
        spans: List[Tuple[int, int, str]],
        new_placeholders: List[str],
    ) -> Tuple[str, bool]:
        if not spans:
            return seg, False
        out: List[str] = []
        cursor = 0
        changed = False
        for start, end, val in sorted(spans, key=lambda item: (item[0], item[1])):
            if start < cursor:
                continue
            adj_start, adj_end, adj_val = start, end, val
            if (
                adj_start > cursor
                and adj_end < len(seg)
                and seg[adj_start - 1] == "["
                and seg[adj_end] == "]"
            ):
                adj_start -= 1
                adj_end += 1
                adj_val = f"[{adj_val}]"
            out.append(seg[cursor:adj_start])
            tok_idx = len(new_placeholders)
            new_placeholders.append(adj_val)
            out.append(f"[[[{tok_idx}]]]")
            cursor = adj_end
            changed = True
        out.append(seg[cursor:])
        return "".join(out), changed

    @staticmethod
    def _is_safe_context_key(
        virtual_text: str, start: int, end: int, has_the: bool = False
    ) -> bool:
        token = virtual_text[start:end]
        if len(token) > 1:
            return True
        if not ("A" <= token <= "Z"):
            return False
        tail_pos = end
        if tail_pos < len(virtual_text) and virtual_text[tail_pos] in "'\")":
            tail_pos += 1
        if tail_pos < len(virtual_text) and re.match(r"[A-Za-z0-9_']", virtual_text[tail_pos]):
            return False
        if token in ("A", "I"):
            after = virtual_text[tail_pos:]
            m_word = re.match(r"^\s+([A-Za-z]+)", after)
            if m_word:
                nxt = m_word.group(1).lower()
                if nxt == "button" and has_the:
                    return True
                return nxt in _SAFE_SINGLE_LETTER_FOLLOWERS
        return True

    @staticmethod
    def _has_balanced_keybind_brackets(
        open_ch: Optional[str], close_ch: Optional[str]
    ) -> Optional[bool]:
        if open_ch is None and close_ch is None:
            return False
        if (open_ch == "[" and close_ch == "]") or (open_ch == "(" and close_ch == ")"):
            return True
        return None

    @classmethod
    def _is_valid_keybind_lead_match(cls, m: re.Match) -> bool:
        has_brackets = cls._has_balanced_keybind_brackets(m.group("open"), m.group("close"))
        if has_brackets is None:
            return False
        rest = m.group("rest").strip()
        if not re.search(r"[A-Za-z]{2,}", rest):
            return False
        key = m.group("key")
        sep_char = m.group("sep").strip()
        if len(key) == 1 and not has_brackets and sep_char in ("-", "–", "—"):
            if key == "I":
                if (
                    re.match(r"^I(?:\s|'|$)", rest)
                    or not re.match(r"^[A-Z][a-z]", rest)
                    or rest.endswith(("!", "?", "..."))
                ):
                    return False
            elif key == "A":
                if not re.match(r"^[A-Z][a-z]", rest) or rest.endswith(("!", "?", "...")):
                    return False
            elif rest[0] == key.lower() or (
                rest[0].lower() == key.lower() and rest.endswith(("!", "?", "..."))
            ):
                return False
        return True

    @classmethod
    def _is_valid_keybind_trail_match(cls, m: re.Match) -> bool:
        has_brackets = cls._has_balanced_keybind_brackets(m.group("open"), m.group("close"))
        if has_brackets is None:
            return False
        head = m.group("head").strip()
        if not re.search(r"[A-Za-z]{2,}", head):
            return False
        key = m.group("key")
        if len(key) > 1 and not has_brackets and key.lower() not in _KEYBIND_TRAIL_NAMED_KEYS:
            return False
        return True

    def _collect_keyboard_context_spans(
        self,
        segments: List[str],
        placeholders: List[str],
    ) -> Dict[int, List[Tuple[int, int, str]]]:
        """اكتشاف أزرار وحروف لوحة المفاتيح السياقية عبر وسوم التنسيق دون تلويث الكلمات العادية."""
        vchars: List[str] = []
        coords: List[Optional[Tuple[int, int]]] = []
        for idx, seg in enumerate(segments):
            if idx % 2 == 1:
                tok_idx = int(seg[3:-3])
                if 0 <= tok_idx < len(placeholders):
                    pval = placeholders[tok_idx]
                    if _is_richtext_tag_placeholder(pval):
                        continue
                    if pval.lower() in _KEYBOARD_NAMED_KEY_SET or (
                        len(pval) == 1 and "A" <= pval <= "Z"
                    ):
                        vchars.append("\x01")
                        coords.append(None)
                        continue
                vchars.append("\x00")
                coords.append(None)
            else:
                for c_pos, ch in enumerate(seg):
                    vchars.append(ch)
                    coords.append((idx, c_pos))

        virtual_text = "".join(vchars)
        if not virtual_text or _KEYBOARD_CTX_FAST_RE.search(virtual_text) is None:
            return {}

        raw_spans: List[Tuple[int, int, bool]] = []
        if _KEYBOARD_ACTION_FAST_RE.search(virtual_text) is not None:
            for m in _CONTEXT_ACTION_RE.finditer(virtual_text):
                has_the = bool(m.group("the"))
                ks, ke = m.span("key")
                raw_spans.append((ks, ke, has_the))
                chain = m.group("chain")
                if chain:
                    chain_base = m.start("chain")
                    for cm in _CHAIN_STEP_RE.finditer(chain):
                        if cm.group("next") is not None:
                            ns, ne = cm.span("next")
                            raw_spans.append((chain_base + ns, chain_base + ne, False))

        v_lower = virtual_text.lower()
        ctx_patterns = []
        if "key" in v_lower:
            ctx_patterns.extend((_CONTEXT_THE_KEY_RE, _CONTEXT_KEY_WORD_RE))
        if "(" in virtual_text and ")" in virtual_text:
            ctx_patterns.append(_CONTEXT_PARENS_KEY_RE)
        if "\x01" in virtual_text and "+" in virtual_text:
            ctx_patterns.append(_CONTEXT_PLUS_KEY_RE)

        for pat in ctx_patterns:
            has_the = pat is _CONTEXT_THE_KEY_RE
            for m in pat.finditer(virtual_text):
                ks, ke = m.span("key")
                raw_spans.append((ks, ke, has_the))

        if _KEYBIND_SEP_FAST_RE.search(virtual_text) is not None:
            m_lead = _CONTEXT_KEYBIND_LEAD_RE.match(virtual_text)
            if m_lead is not None and self._is_valid_keybind_lead_match(m_lead):
                raw_spans.append((m_lead.start("key"), m_lead.end("key"), False))
            m_trail = _CONTEXT_KEYBIND_TRAIL_RE.match(virtual_text)
            if m_trail is not None and self._is_valid_keybind_trail_match(m_trail):
                raw_spans.append((m_trail.start("key"), m_trail.end("key"), False))

        by_seg: Dict[int, List[Tuple[int, int, str]]] = {}
        seen_coords = set()
        for ks, ke, has_the in sorted(raw_spans, key=lambda item: (item[0], item[1])):
            if ks >= ke or virtual_text[ks:ke] in ("\x00", "\x01"):
                continue
            if not self._is_safe_context_key(virtual_text, ks, ke, has_the=has_the):
                continue
            span_coords = coords[ks:ke]
            if any(c is None for c in span_coords):
                continue
            seg_idx = span_coords[0][0]
            if any(c[0] != seg_idx for c in span_coords):
                continue
            c_start = span_coords[0][1]
            c_end = span_coords[-1][1] + 1
            if c_end - c_start != ke - ks:
                continue
            if (seg_idx, c_start, c_end) in seen_coords:
                continue
            seen_coords.add((seg_idx, c_start, c_end))
            raw_key = segments[seg_idx][c_start:c_end]
            by_seg.setdefault(seg_idx, []).append(
                (c_start, c_end, self._resolve_inline_or_raw(raw_key))
            )
        return by_seg

    def _find_inline_spans(self, sub: str) -> List[Tuple[int, int, str]]:
        wb_spans: List[Tuple[int, int, str]] = []
        if self._wb_by_first_word:
            sub_len = len(sub)
            skip_until = 0
            for m in _WORD_TOKEN_RE.finditer(sub):
                pos = m.start()
                if pos < skip_until:
                    continue
                bucket = self._wb_by_first_word.get(m.group(0).lower())
                if not bucket:
                    continue
                for rule, cmp_key, tlen in bucket:
                    end_pos = pos + tlen
                    if end_pos > sub_len:
                        continue
                    if end_pos < sub_len and _is_ascii_word_char(sub[end_pos]):
                        continue
                    raw_match = sub[pos:end_pos]
                    if rule.case_sensitive:
                        if raw_match != cmp_key:
                            continue
                    elif raw_match.lower() != cmp_key:
                        continue
                    restored = raw_match if rule.replacement is None else rule.replacement
                    wb_spans.append((pos, end_pos, restored))
                    skip_until = end_pos
                    break

        if self._non_wb_pattern is None:
            return wb_spans

        non_wb_spans: List[Tuple[int, int, str]] = []
        for m in self._non_wb_pattern.finditer(sub):
            raw_match = m.group(0)
            rule = self._inline_cs.get(raw_match) or self._inline_ci.get(raw_match.lower())
            if rule is None:
                continue
            restored = raw_match if rule.replacement is None else rule.replacement
            non_wb_spans.append((m.start(), m.end(), restored))

        if not wb_spans:
            return non_wb_spans

        merged: List[Tuple[int, int, str]] = []
        cursor = 0
        for s, e, val in sorted(wb_spans + non_wb_spans, key=lambda x: (x[0], -(x[1] - x[0]))):
            if s < cursor:
                continue
            merged.append((s, e, val))
            cursor = e
        return merged

    def apply_inline_terms(self, masked_line: MaskedLine) -> Tuple[MaskedLine, bool]:
        """حماية واستبدال مصطلحات inline_terms ومفاتيح لوحة المفاتيح السياقية دون المساس بالوسوم."""
        if (
            not self._has_inline_rules and not self._protect_keyboard_context
        ) or not masked_line.masked:
            return masked_line, False

        segments = _TOKEN_SPLIT_RE.split(masked_line.masked)
        new_placeholders = list(masked_line.placeholders)
        matched_any = False

        # المرحلة 1: حماية اختصارات المفاتيح المركبة (+), ثم مطابقة مصطلحات inline_terms الصريحة
        for idx, seg in enumerate(segments):
            if idx % 2 == 1 or not seg:
                continue
            cur_seg = seg
            if self._protect_keyboard_context and ("+" in cur_seg or "/" in cur_seg):
                combo_spans = [
                    (m.start(1), m.end(1), m.group(1))
                    for m in _KEYBOARD_COMBO_RE.finditer(cur_seg)
                    if self._is_valid_keyboard_combo(m.group(1))
                ]
                if combo_spans:
                    cur_seg, changed = self._replace_spans_in_segment(
                        cur_seg, combo_spans, new_placeholders
                    )
                    if changed:
                        matched_any = True

            if self._has_inline_rules:
                sub_parts = _TOKEN_SPLIT_RE.split(cur_seg)
                rebuilt: List[str] = []
                for s_idx, sub in enumerate(sub_parts):
                    if s_idx % 2 == 1 or not sub:
                        rebuilt.append(sub)
                        continue
                    inline_spans = self._find_inline_spans(sub)
                    if inline_spans:
                        sub_out, changed = self._replace_spans_in_segment(
                            sub, inline_spans, new_placeholders
                        )
                        if changed:
                            matched_any = True
                        rebuilt.append(sub_out)
                    else:
                        rebuilt.append(sub)
                cur_seg = "".join(rebuilt)
            segments[idx] = cur_seg

        # المرحلة 2: حماية أزرار وحروف لوحة المفاتيح السياقية (مثل Press E / Hold Shift / Press <color>Enter</color>)
        joined_segments = "".join(segments)
        if self._protect_keyboard_context and _KEYBOARD_CTX_FAST_RE.search(joined_segments) is not None:
            segments = _TOKEN_SPLIT_RE.split(joined_segments)
            ctx_by_seg = self._collect_keyboard_context_spans(segments, new_placeholders)
            for seg_idx, spans in ctx_by_seg.items():
                out_seg, changed = self._replace_spans_in_segment(
                    segments[seg_idx], spans, new_placeholders
                )
                if changed:
                    segments[seg_idx] = out_seg
                    matched_any = True
            if matched_any:
                joined_segments = "".join(segments)

        if not matched_any:
            return masked_line, False

        return (
            MaskedLine(
                lead_ws=masked_line.lead_ws,
                masked=joined_segments,
                trail_ws=masked_line.trail_ws,
                placeholders=new_placeholders,
            ),
            True,
        )
