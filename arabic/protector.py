# -*- coding: utf-8 -*-
"""عزل المتغيرات والوسوم قبل الترجمة مع الإصلاح الذاتي والتحقق الصارم بعدها."""

from dataclasses import dataclass
from functools import lru_cache
import re
from typing import List, Optional, Set, Tuple


BBCODE_PARAM_TAGS = (
    "b|i|u|s|code|center|left|right|fill|indent|url|img|font|"
    "table|cell|ul|ol|wave|pulse|tornado|shake|fade|rainbow|lb|rb|p|br|hr"
)

_ANGLE_TAG_RE = (
    r"</>|"
    r"</[A-Za-z_][A-Za-z0-9_.:-]*[ \t]*>|"
    r"<#[0-9A-Fa-f]{3,8}>|"
    r"<[0-9]+>|"
    r"<[A-Za-z_][A-Za-z0-9_.:-]*(?:=[^<>\n]*|[ \t]+[^<>\n]*[=\"'/#][^<>\n]*|[ \t]*)?/?>"
)

_PRINTF_VAR_RE = (
    r"%(?:(?:[0-9]+\$)?[-+0#]*[0-9]*(?:\.[0-9]+)?"
    r"(?:(?:hh|h|ll|l|z|j|t|L|I64|I32)[sdifuxXoOgGc]|[sdifuxXoOgGc%])|[0-9]+)"
)

_WEB_TLDS_LOWER = r"com|org|net|io|gg|tv|edu|gov|xyz|biz|dev|app|info|wiki|co\.uk|com\.br|co\.jp"
_WEB_TLDS_UPPER = r"COM|ORG|NET|IO|GG|TV|EDU|GOV|XYZ|BIZ|DEV|APP|INFO|WIKI|CO\.UK|COM\.BR|CO\.JP"
_WEB_TLDS = f"(?:{_WEB_TLDS_LOWER}|{_WEB_TLDS_UPPER})"

PLACEHOLDER_RE = re.compile(
    rf"\{{[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*(?::[^}}\n]+)?\}}\|(?:plural|gender|ordinal|hpp)\([^)\n]+\)|"
    rf"\{{[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*(?::[^}}\n]+)?\}}|"
    rf"\{{/[A-Za-z][A-Za-z0-9_]*\}}|"
    rf"\{{[A-Za-z][A-Za-z0-9_]*=[^{{}}\n]{{1,120}}\}}|{_ANGLE_TAG_RE}|"
    rf"\[(?:/[a-zA-Z][a-zA-Z0-9_]*|[a-zA-Z][a-zA-Z0-9_]*(?:=[^\]\n]+|\s+[a-zA-Z_][a-zA-Z0-9_]*=[^\]\n]+)|(?:{BBCODE_PARAM_TAGS}))\]|"
    rf"\[(?:[0-9A-Fa-f]{{6}}|[0-9A-Fa-f]{{8}}|-)\]|"
    rf"%\([A-Za-z_][A-Za-z0-9_]*\)[-+#0 ]*[0-9]*(?:\.[0-9]+)?[sdifuxXoOgGcr]|"
    rf"{_PRINTF_VAR_RE}|"
    rf"\\n[cr]?<[^>\n]+>|\\(?:c|C)\[#[0-9A-Fa-f]{{3,8}}\]|"
    rf"\\(?:[A-Za-z]+\[\d+\]|[\{{}}.|!<>^$Gg])|\t|\\n|\\t|"
    rf"https?://[^\s<>\"'()\[\]{{}}]*[^\s<>\"'()\[\]{{}}.,;:!?]|"
    rf"\bwww\.[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?:/[^\s<>\"'()\[\]{{}}]*[^\s<>\"'()\[\]{{}}.,;:!?])?|"
    rf"\b[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)+{_WEB_TLDS}\b|"
    rf"(?<![A-Za-z0-9_@./-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]{{0,61}}[A-Za-z0-9])?\.)+{_WEB_TLDS}(?:/[^\s<>\"'()\[\]{{}}]*[^\s<>\"'()\[\]{{}}.,;:!?])?(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"
)
ARABIC_DIGITS_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
DIRECTIONAL_MARKS_RE = re.compile(r"[\u200B-\u200F\u202A-\u202E\u2066-\u2069\u061C\uFEFF]")


def strip_directional_marks(text: str) -> str:
    """إزالة علامات الاتجاه الخفية التي قد يحقنها المترجم الآلي داخل النصوص أو الأقواس."""
    return DIRECTIONAL_MARKS_RE.sub("", text) if text else text


@dataclass
class MaskedLine:
    """تمثيل سطر بعد عزل المسافات الطرفية والمتغيرات البرمجية."""

    lead_ws: str
    masked: str
    trail_ws: str
    placeholders: List[str]


@lru_cache(maxsize=16)
def _compile_combined_placeholder_re(extra_pattern: str, extra_flags: int = 0) -> re.Pattern:
    """دمج تعبير نمطي إضافي خاص بمحرك مع التعبير العام في تمريرة مسح واحدة مع حفظ الرايات."""
    flag_chars = "".join(
        ch
        for flag, ch in (
            (re.IGNORECASE, "i"),
            (re.MULTILINE, "m"),
            (re.DOTALL, "s"),
            (re.VERBOSE, "x"),
        )
        if extra_flags & flag
    )
    scoped_extra = f"(?{flag_chars}:{extra_pattern})" if flag_chars else f"(?:{extra_pattern})"
    return re.compile(f"{scoped_extra}|{PLACEHOLDER_RE.pattern}")


def mask_line(line: str, extra_re: Optional[re.Pattern] = None) -> MaskedLine:
    """استخراج المسافات الطرفية واستبدال المتغيرات والوسوم برموز [[[i]]]."""
    m = re.match(r"^(\s*)(.*?)(\s*)$", line, re.DOTALL)
    lead_ws, core, trail_ws = m.group(1), m.group(2), m.group(3)
    placeholders: List[str] = []

    def _repl(match: re.Match) -> str:
        placeholders.append(match.group(0))
        return f"[[[{len(placeholders) - 1}]]]"

    pattern = (
        _compile_combined_placeholder_re(extra_re.pattern, extra_re.flags)
        if extra_re is not None
        else PLACEHOLDER_RE
    )
    masked = pattern.sub(_repl, core)
    return MaskedLine(lead_ws=lead_ws, masked=masked, trail_ws=trail_ws, placeholders=placeholders)


def _normalize_corrupted_tokens(
    text: str,
    expected_count: Optional[int] = None,
) -> Tuple[str, int]:
    """إصلاح الأرقام العربية أو الأقواس الصينية/المتباعدة داخل رموز الحماية دون المساس بـ [1] العادية."""
    repairs = 0
    cleaned = strip_directional_marks(text)

    token_pat = re.compile(
        r"([\[【](?:\s*[\[【])*)\s*([0-9\u0660-\u0669\u06F0-\u06F9]+)\s*((?:\]|\】)(?:\s*(?:\]|\】))*)"
    )

    strong_present: Set[int] = set()
    for m in token_pat.finditer(cleaned):
        left_raw, num_raw, right_raw = m.group(1), m.group(2), m.group(3)
        idx = int(num_raw.translate(ARABIC_DIGITS_MAP))
        if expected_count is not None and not (0 <= idx < expected_count):
            continue
        left_count = left_raw.count("[") + left_raw.count("【")
        right_count = right_raw.count("]") + right_raw.count("】")
        has_cjk = ("【" in left_raw) or ("】" in right_raw)
        if has_cjk or left_count >= 2 or right_count >= 2:
            strong_present.add(idx)

    claimed_single: Set[int] = set()

    def _fix_brackets(match: re.Match) -> str:
        nonlocal repairs
        raw = match.group(0)
        left_raw, num_raw, right_raw = match.group(1), match.group(2), match.group(3)
        normalized_digits = num_raw.translate(ARABIC_DIGITS_MAP)
        idx = int(normalized_digits)

        if expected_count is not None and not (0 <= idx < expected_count):
            return raw

        left_count = left_raw.count("[") + left_raw.count("【")
        right_count = right_raw.count("]") + right_raw.count("】")
        has_cjk_bracket = ("【" in left_raw) or ("】" in right_raw)

        # منع تحويل الأقواس المفردة العادية [1] إلا إذا كان الرمز المقصود مفقوداً تماماً، وبحد أقصى مرة واحدة لكل رقم
        if not has_cjk_bracket and left_count == 1 and right_count == 1:
            if expected_count is None or idx in strong_present or idx in claimed_single:
                return raw
            claimed_single.add(idx)

        canonical = f"[[[{idx}]]]"
        if raw != canonical:
            repairs += 1
        return canonical

    fixed = token_pat.sub(_fix_brackets, cleaned)
    return fixed, repairs


def unmask_line(
    translated_core: str,
    placeholders: List[str],
    lead_ws: str,
    trail_ws: str,
) -> Tuple[str, int]:
    """استعادة المتغيرات البرمجية وإصلاح أي تشويه من المترجم آلياً على مرحلتين لمنع تداخل الأقواس."""
    if not placeholders:
        cleaned = strip_directional_marks(translated_core)
        return f"{lead_ws}{cleaned}{trail_ws}", 0

    result, repairs = _normalize_corrupted_tokens(
        translated_core, expected_count=len(placeholders)
    )

    for idx, orig_val in enumerate(placeholders):
        sentinel = f"\uE002PH{idx}\uE003"
        exact_token = f"[[[{idx}]]]"
        if exact_token in result:
            result = result.replace(exact_token, sentinel, 1)
            continue

        # محاولة ثانية: أقواس بأي تباعد لم تلتقطها المرحلة الأولى
        loose_pat = re.compile(rf"(?:\[|\【)+\s*{idx}\s*(?:\]|\】)+")
        if loose_pat.search(result):
            result = loose_pat.sub(lambda _, s=sentinel: s, result, count=1)
            repairs += 1
            continue

        # خط دفاع أخير: إذا حذف المترجم الرمز بالكامل، نعيد إلحاق المتغير بأمان
        repairs += 1
        if orig_val.startswith(("</", "[/", "{/")):
            result = f"{result}{sentinel}"
        elif orig_val in ("\t", "\\n", "\\t"):
            result = f"{result}{sentinel}"
        else:
            result = f"{result} {sentinel}".strip()

    result = re.sub(
        r"\uE002PH(\d+)\uE003",
        lambda m: placeholders[int(m.group(1))] if int(m.group(1)) < len(placeholders) else m.group(0),
        result,
    )
    return f"{lead_ws}{result}{trail_ws}", repairs


def verify_placeholders(placeholders: List[str], final_text: str) -> List[str]:
    """التحقق من وجود كافة المتغيرات الأصلية بنفس التكرار في النص النهائي."""
    missing: List[str] = []
    remaining = final_text
    for val in placeholders:
        pos = remaining.find(val)
        if pos == -1:
            missing.append(val)
        else:
            remaining = remaining[:pos] + remaining[pos + len(val) :]
    return missing
