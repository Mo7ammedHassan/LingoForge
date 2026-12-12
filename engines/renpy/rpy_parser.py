# -*- coding: utf-8 -*-
"""محلل سياقي خالص لسكربتات Ren'Py النصية (.rpy / .rpym) مع دعم الترجمات والشاشات."""

import re
import textwrap
from typing import List, Optional, Tuple

from engines.renpy.rpyc_parser import (
    RenPyTextEntry,
    extract_python_code_texts,
    extract_screen_invocation_texts,
    try_eval_python_string_literal,
)


_NON_SAY_LEADING_KEYWORDS = {
    "show",
    "hide",
    "scene",
    "play",
    "stop",
    "queue",
    "voice",
    "jump",
    "call",
    "return",
    "pass",
    "with",
    "pause",
    "window",
    "nvl",
    "camera",
    "define",
    "default",
    "transform",
    "image",
    "layeredimage",
    "screen",
    "style",
    "init",
    "python",
    "label",
    "menu",
    "if",
    "elif",
    "else",
    "while",
    "for",
    "try",
    "except",
    "finally",
    "import",
    "from",
    "class",
    "def",
    "translate",
    "add",
    "use",
    "key",
    "timer",
    "on",
    "action",
    "at",
    "as",
    "behind",
    "onlayer",
    "zorder",
    "tag",
    "modal",
    "predict",
    "variant",
    "has",
    "null",
    "solid",
    "transclude",
    "dismiss",
    "sustain",
    "renpy",
}

_SKIP_BLOCK_HEADERS_RE = re.compile(
    r"^(?:style|transform|image|layeredimage)\b"
)
_LABEL_RE = re.compile(r"^label\s+[A-Za-z_][A-Za-z0-9_.]*(?:\s*\([^)]*\))?\s*:")
_MENU_RE = re.compile(r"^menu(?:\s+[A-Za-z_][A-Za-z0-9_.]*)?(?:\s*\([^)]*\))?\s*:")
_SCREEN_RE = re.compile(r"^screen\s+[A-Za-z_][A-Za-z0-9_]*(?:\s*\([^)]*\))?\s*:")
_PYTHON_BLOCK_RE = re.compile(
    r"^(?:init(?:\s+-?\d+)?\s+)?python(?:\s+(?:early|hide|in\s+[A-Za-z_][A-Za-z0-9_.]*))*\s*:"
)
_TRANSLATE_STRINGS_RE = re.compile(r"^translate\s+([A-Za-z0-9_]+)\s+strings\s*:")
_TRANSLATE_PYTHON_RE = re.compile(r"^translate\s+([A-Za-z0-9_]+)\s+python\s*:")
_TRANSLATE_STYLE_RE = re.compile(r"^translate\s+([A-Za-z0-9_]+)\s+style\b")
_TRANSLATE_DIALOGUE_RE = re.compile(r"^translate\s+([A-Za-z0-9_]+)\s+([A-Za-z0-9_]+)\s*:")
_INIT_PYTHON_ONELINER_RE = re.compile(r"^init(?:\s+-?\d+)?\s+\$\s*(.+)$", re.DOTALL)
_DEFINE_DEFAULT_RE = re.compile(
    r"^(?:init(?:\s+-?\d+)?\s+)?(?:define|default)(?:\s+-?\d+)?\s+([A-Za-z_][A-Za-z0-9_.]*)\s*=\s*(.+)$",
    re.DOTALL,
)
_SCREEN_TEXT_STMT_RE = re.compile(
    r"^(?:text|textbutton|label|tooltip)\s+(.+)$",
    re.DOTALL,
)
_SCREEN_KW_STR_RE = re.compile(
    r"\b(?:tooltip|alt|label|caption|prompt|title)\s+"
)
_SCREEN_USE_KW_STR_RE = re.compile(
    r"\b(?:tooltip|alt|label|caption|prompt|title|message|text)\s*=\s*"
)


def unescape_renpy_string(raw: str) -> str:
    """فك تسلسلات الهروب القياسية داخل سلاسل Ren'Py النصية مع حفظ [[ و {{ و \\%."""
    if not raw or "\\" not in raw:
        return raw
    out: List[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "r":
                out.append("\r")
                i += 2
                continue
            if nxt == "t":
                out.append("\t")
                i += 2
                continue
            if nxt in ('"', "'", "\\"):
                out.append(nxt)
                i += 2
                continue
            if nxt == " ":
                out.append(" ")
                i += 2
                continue
            if nxt == "u" and i + 6 <= n:
                hex_part = raw[i + 2 : i + 6]
                try:
                    out.append(chr(int(hex_part, 16)))
                    i += 6
                    continue
                except ValueError:
                    pass
            if nxt == "U" and i + 10 <= n:
                hex_part = raw[i + 2 : i + 10]
                try:
                    out.append(chr(int(hex_part, 16)))
                    i += 10
                    continue
                except ValueError:
                    pass
            if nxt == "%":
                out.append("%%")
                i += 2
                continue
            if nxt == "[":
                out.append("[[")
                i += 2
                continue
            if nxt == "{":
                out.append("{{")
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def escape_renpy_string(text: str) -> str:
    """تهريب السلسلة النصية لتكتب بأمان داخل علامتي تنصيص مزدوجتين في .rpy."""
    return (
        (text or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def _strip_comment_outside_strings(line: str) -> str:
    """إزالة تعليقات # خارج السلاسل النصية مع الحفاظ على بقية الأسطر في العبارات متعددة الأسطر."""
    in_quote: Optional[str] = None
    escaped = False
    out: List[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if escaped:
            out.append(ch)
            escaped = False
            i += 1
            continue
        if in_quote is not None:
            out.append(ch)
            if ch == "\\":
                escaped = True
            elif line.startswith(in_quote, i):
                qlen = len(in_quote)
                if qlen > 1:
                    out.append(line[i + 1 : i + qlen])
                in_quote = None
                i += qlen
                continue
            i += 1
            continue
        if line.startswith('"""', i) or line.startswith("'''", i):
            in_quote = line[i : i + 3]
            out.append(in_quote)
            i += 3
            continue
        if ch in ('"', "'"):
            in_quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            # تخطي التعليق حتى نهاية السطر الفيزيائي فقط
            nl = line.find("\n", i)
            if nl == -1:
                break
            i = nl
            continue
        out.append(ch)
        i += 1
    return "".join(out).rstrip()


def _collapse_multiline_strings(text: str) -> List[Tuple[int, str]]:
    """دمج السلاسل ثلاثية التنصيص والأسطر الممتدة بالأقواس مع حفظ رقم السطر البادئ."""
    lines = text.splitlines()
    logical: List[Tuple[int, str]] = []
    i = 0
    n = len(lines)
    while i < n:
        start_line = i + 1
        cur = lines[i]
        stripped = cur.lstrip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue

        # فحص افتتاح سلسلة ثلاثية غير مغلقة على نفس السطر
        in_triple: Optional[str] = None
        in_single: Optional[str] = None
        escaped = False
        paren_depth = 0
        idx = 0
        buf = [cur]
        while True:
            segment = buf[-1]
            while idx < len(segment):
                ch = segment[idx]
                if escaped:
                    escaped = False
                    idx += 1
                    continue
                if in_triple is not None:
                    if ch == "\\":
                        escaped = True
                    elif segment.startswith(in_triple, idx):
                        idx += 3
                        in_triple = None
                        continue
                elif in_single is not None:
                    if ch == "\\":
                        escaped = True
                    elif ch == in_single:
                        in_single = None
                else:
                    if segment.startswith('"""', idx):
                        in_triple = '"""'
                        idx += 3
                        continue
                    if segment.startswith("'''", idx):
                        in_triple = "'''"
                        idx += 3
                        continue
                    if ch in ('"', "'"):
                        in_single = ch
                    elif ch in "([{":
                        paren_depth += 1
                    elif ch in ")]}":
                        paren_depth = max(0, paren_depth - 1)
                    elif ch == "#":
                        break
                idx += 1

            if (in_triple is not None or paren_depth > 0) and i + 1 < n:
                i += 1
                buf.append(lines[i])
                idx = 0
                escaped = False
                continue
            break

        joined = "\n".join(buf)
        logical.append((start_line, joined))
        i += 1
    return logical


def _read_string_literal_at(text: str, pos: int) -> Optional[Tuple[str, int]]:
    """قراءة سلسلة نصية كاملة (عادية أو ثلاثية، مع دعم بادئة u) تبدأ عند pos وإرجاع (النص المفكوك, الفهرس التالي)."""
    n = len(text)
    if pos >= n:
        return None
    if pos < n - 1 and text[pos] in ("u", "U") and text[pos + 1] in ('"', "'"):
        pos += 1
    if text.startswith('"""', pos):
        quote = '"""'
    elif text.startswith("'''", pos):
        quote = "'''"
    elif text[pos] in ('"', "'"):
        quote = text[pos]
    else:
        return None

    qlen = len(quote)
    i = pos + qlen
    escaped = False
    while i < n:
        ch = text[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\":
            escaped = True
            i += 1
            continue
        if text.startswith(quote, i):
            raw = text[pos + qlen : i]
            return unescape_renpy_string(raw), i + qlen
        i += 1
    return None


def _parse_say_statement(
    stmt: str,
) -> Optional[Tuple[Optional[str], bool, str, Optional[str]]]:
    """تحليل جملة حوار Ren'Py وإرجاع (المتحدث, هل المتحدث نص مقتبس, نص الحوار, id صريح)."""
    s = stmt.strip()
    if not s:
        return None

    # 1. حوار الراوي أو متحدث مقتبس: "..." أو "Speaker" "..."
    if s[0] in ('"', "'"):
        first = _read_string_literal_at(s, 0)
        if first is None:
            return None
        val1, pos = first
        rest = s[pos:].strip()
        if rest and rest[0] in ('"', "'"):
            second = _read_string_literal_at(rest, 0)
            if second is not None:
                val2, pos2 = second
                tail = rest[pos2:].strip()
                if not tail or tail.startswith(("with ", "id ", "nointeract", "multiple", "(")):
                    m_id = re.search(r"\bid\s+([A-Za-z0-9_]+)\b", tail)
                    return val1, True, val2, m_id.group(1) if m_id else None
        if not rest or rest.startswith(("with ", "id ", "nointeract", "multiple", "(")):
            m_id = re.search(r"\bid\s+([A-Za-z0-9_]+)\b", rest)
            return None, False, val1, m_id.group(1) if m_id else None
        return None

    # 2. حوار شخصية: speaker [attrs...] "..." [id ...]
    m_head = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*)\s+(.+)$", s, re.DOTALL)
    if not m_head:
        return None
    speaker, remainder = m_head.group(1), m_head.group(2).strip()
    if speaker in _NON_SAY_LEADING_KEYWORDS:
        return None

    # البحث عن أول سلسلة نصية خارج الأقواس في السطر (بعد السمات مثل e happy "Hi!")
    depth = 0
    idx = 0
    while idx < len(remainder):
        ch = remainder[idx]
        if ch in "([{":
            depth += 1
            idx += 1
            continue
        if ch in ")]}":
            depth = max(0, depth - 1)
            idx += 1
            continue
        if depth == 0 and ch in ('"', "'"):
            parsed = _read_string_literal_at(remainder, idx)
            if parsed is None:
                return None
            what, end_pos = parsed
            tail = remainder[end_pos:].strip()
            # استبعاد التعبيرات الرياضية أو النقطية مثل obj.method("x") + ...
            if not tail or tail.startswith(("with ", "id ", "nointeract", "multiple", "(")):
                m_id = re.search(r"\bid\s+([A-Za-z0-9_]+)\b", tail)
                return speaker, False, what, m_id.group(1) if m_id else None
            return None
        if depth == 0 and ch == "=":
            return None
        idx += 1
    return None


_SCREEN_PY_CALL_RE = re.compile(
    r"(?:renpy\.(?:notify|input|translate_string)|Notify|Confirm|Tooltip|_p|__|(?<![A-Za-z0-9_])_)\s*\("
)


def _extract_screen_line_python_calls(cleaned: str, source_file: str, line_no: int) -> List[RenPyTextEntry]:
    """استخراج استدعاءات بايثون مثل Notify(...) و _(...) من سطر شاشة Ren'Py."""
    found: List[RenPyTextEntry] = []
    pos = 0
    n = len(cleaned)
    while pos < n:
        m = _SCREEN_PY_CALL_RE.search(cleaned, pos)
        if not m:
            break
        start = m.start()
        depth = 0
        in_q: Optional[str] = None
        escaped = False
        idx = m.end() - 1
        end = -1
        while idx < n:
            ch = cleaned[idx]
            if escaped:
                escaped = False
                idx += 1
                continue
            if in_q is not None:
                if ch == "\\":
                    escaped = True
                elif cleaned.startswith(in_q, idx):
                    qlen = len(in_q)
                    in_q = None
                    idx += qlen
                    continue
            else:
                if cleaned.startswith('"""', idx) or cleaned.startswith("'''", idx):
                    in_q = cleaned[idx : idx + 3]
                    idx += 3
                    continue
                if ch in ('"', "'"):
                    in_q = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        end = idx + 1
                        break
            idx += 1
        if end > start:
            found.extend(extract_python_code_texts(cleaned[start:end], source_file, line_no))
            pos = end
        else:
            pos = m.end()
    return found


def extract_rpy_entries(source_text: str, source_file: str) -> List[RenPyTextEntry]:
    """استخراج نصوص الحوار والخيارات والشاشات وتعريفات الشخصيات من سكربت .rpy."""
    entries: List[RenPyTextEntry] = []
    logical_lines = _collapse_multiline_strings(source_text or "")

    # مكدس الكتل: (indent, block_type, meta)
    stack: List[Tuple[int, str, dict]] = [(-1, "root", {})]
    py_buf: List[str] = []
    py_start_line: int = 0
    py_lang: Optional[str] = None
    pending_tl_old: Optional[str] = None

    def _flush_python_block() -> None:
        nonlocal py_buf, py_start_line, py_lang
        if py_buf:
            if py_lang is None or py_lang.lower() in ("english", "en"):
                code = textwrap.dedent("\n".join(py_buf))
                entries.extend(
                    extract_python_code_texts(code, source_file, py_start_line, language=py_lang)
                )
        py_buf = []
        py_start_line = 0
        py_lang = None

    for line_no, raw_stmt in logical_lines:
        # حساب المسافة البادئة من السطر الأول
        first_raw_line = raw_stmt.splitlines()[0]
        indent = len(first_raw_line) - len(first_raw_line.lstrip(" \t"))
        cleaned = _strip_comment_outside_strings(raw_stmt).strip()
        if not cleaned:
            continue

        # إذا كنا داخل كتلة python وما زلنا على إزاحة أعمق نجمع الكود خاماً
        if stack[-1][1] == "python" and indent > stack[-1][0]:
            py_buf.append(raw_stmt)
            continue

        if stack[-1][1] == "python" and indent <= stack[-1][0]:
            _flush_python_block()
            stack.pop()

        while len(stack) > 1 and indent <= stack[-1][0]:
            popped = stack.pop()
            if popped[1] == "translate_strings":
                pending_tl_old = None

        cur_type = stack[-1][1]
        cur_meta = stack[-1][2]

        if cur_type == "skip":
            continue

        if cur_type == "translate_strings":
            lang = cur_meta.get("language")
            if cleaned.startswith("old "):
                lit = _read_string_literal_at(cleaned[4:].strip(), 0)
                pending_tl_old = lit[0] if lit is not None else None
            elif cleaned.startswith("new ") and pending_tl_old is not None:
                lit = _read_string_literal_at(cleaned[4:].strip(), 0)
                new_val = lit[0] if lit is not None else ""
                entries.append(
                    RenPyTextEntry(
                        kind="tl_string",
                        text=new_val or pending_tl_old,
                        old_key=pending_tl_old,
                        source_file=source_file,
                        line_no=line_no,
                        language=lang,
                    )
                )
                pending_tl_old = None
            continue

        # فحص افتتاح الكتل الجديدة
        m_ts = _TRANSLATE_STRINGS_RE.match(cleaned)
        if m_ts:
            stack.append((indent, "translate_strings", {"language": m_ts.group(1)}))
            pending_tl_old = None
            continue

        m_tp = _TRANSLATE_PYTHON_RE.match(cleaned)
        if m_tp:
            py_buf = []
            py_start_line = line_no
            py_lang = m_tp.group(1)
            stack.append((indent, "python", {"language": py_lang}))
            continue

        if _TRANSLATE_STYLE_RE.match(cleaned):
            stack.append((indent, "skip", {}))
            continue

        m_td = _TRANSLATE_DIALOGUE_RE.match(cleaned)
        if m_td:
            stack.append(
                (
                    indent,
                    "translate_dialogue",
                    {"language": m_td.group(1), "identifier": m_td.group(2)},
                )
            )
            continue

        if _PYTHON_BLOCK_RE.match(cleaned):
            py_buf = []
            py_start_line = line_no
            py_lang = None
            stack.append((indent, "python", {}))
            continue

        if _SKIP_BLOCK_HEADERS_RE.match(cleaned) and cleaned.endswith(":"):
            stack.append((indent, "skip", {}))
            continue

        if _LABEL_RE.match(cleaned):
            stack.append((indent, "label", {}))
            continue

        if _MENU_RE.match(cleaned):
            stack.append((indent, "menu", {}))
            continue

        if _SCREEN_RE.match(cleaned):
            stack.append((indent, "screen", {}))
            continue

        # تعليمات من سطر واحد: init $ / $ / define / default
        if cleaned.startswith("$"):
            entries.extend(extract_python_code_texts(cleaned[1:].strip(), source_file, line_no))
            continue

        m_init_dollar = _INIT_PYTHON_ONELINER_RE.match(cleaned)
        if m_init_dollar:
            entries.extend(extract_python_code_texts(m_init_dollar.group(1), source_file, line_no))
            continue

        m_def = _DEFINE_DEFAULT_RE.match(cleaned)
        if m_def:
            varname, expr_rhs = m_def.group(1), m_def.group(2).strip()
            lit = try_eval_python_string_literal(expr_rhs)
            if lit is not None and varname in ("config.name", "gui.about", "build.name", "config.window_title"):
                entries.append(
                    RenPyTextEntry(
                        kind="config_text",
                        text=lit,
                        source_file=source_file,
                        line_no=line_no,
                    )
                )
            else:
                code_for_ast = (
                    f"{varname} = {expr_rhs}"
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", varname)
                    else expr_rhs
                )
                entries.extend(extract_python_code_texts(code_for_ast, source_file, line_no))
            continue

        # داخل menu: خيارات أو عناوين أو انتقال لجسم خيار
        if cur_type == "menu":
            if cleaned[0] in ('"', "'"):
                lit = _read_string_literal_at(cleaned, 0)
                if lit is not None:
                    choice_text, pos = lit
                    rest = cleaned[pos:].strip()
                    if rest.endswith(":"):
                        entries.append(
                            RenPyTextEntry(
                                kind="menu_choice",
                                text=choice_text,
                                source_file=source_file,
                                line_no=line_no,
                            )
                        )
                        stack.append((indent, "label", {}))
                        continue
                    entries.append(
                        RenPyTextEntry(
                            kind="menu_caption",
                            text=choice_text,
                            source_file=source_file,
                            line_no=line_no,
                        )
                    )
                    continue

        # داخل screen: نصوص الواجهة + tooltip/alt + use args + دوال بايثون
        if cur_type == "screen":
            m_st = _SCREEN_TEXT_STMT_RE.match(cleaned)
            if m_st:
                rhs = m_st.group(1).strip()
                lit = _read_string_literal_at(rhs, 0)
                if lit is not None:
                    entries.append(
                        RenPyTextEntry(
                            kind="screen_text",
                            text=lit[0],
                            source_file=source_file,
                            line_no=line_no,
                        )
                    )
            for m_kw in _SCREEN_KW_STR_RE.finditer(cleaned):
                lit = _read_string_literal_at(cleaned, m_kw.end())
                if lit is not None:
                    entries.append(
                        RenPyTextEntry(
                            kind="screen_text",
                            text=lit[0],
                            source_file=source_file,
                            line_no=line_no,
                        )
                    )
            if re.match(r"^use\b", cleaned):
                for m_ukw in _SCREEN_USE_KW_STR_RE.finditer(cleaned):
                    lit = _read_string_literal_at(cleaned, m_ukw.end())
                    if lit is not None:
                        entries.append(
                            RenPyTextEntry(
                                kind="screen_text",
                                text=lit[0],
                                source_file=source_file,
                                line_no=line_no,
                            )
                        )
            if _SCREEN_PY_CALL_RE.search(cleaned):
                entries.extend(_extract_screen_line_python_calls(cleaned, source_file, line_no))
            continue

        # داخل label أو translate_dialogue أو جمل الحوار العامة
        if cur_type in ("label", "menu", "translate_dialogue", "root"):
            sc_inv_entries = extract_screen_invocation_texts(
                cleaned,
                source_file,
                line_no=line_no,
                language=cur_meta.get("language") if cur_type == "translate_dialogue" else None,
            )
            if sc_inv_entries:
                entries.extend(sc_inv_entries)
                continue
            parsed_say = _parse_say_statement(cleaned)
            if parsed_say is not None:
                speaker, is_quoted_speaker, what, explicit_id = parsed_say
                if cur_type == "translate_dialogue":
                    entries.append(
                        RenPyTextEntry(
                            kind="tl_dialogue",
                            text=what,
                            source_file=source_file,
                            line_no=line_no,
                            identifier=explicit_id or cur_meta.get("identifier"),
                            speaker=speaker,
                            language=cur_meta.get("language"),
                        )
                    )
                else:
                    entries.append(
                        RenPyTextEntry(
                            kind="say",
                            text=what,
                            source_file=source_file,
                            line_no=line_no,
                            identifier=explicit_id,
                            speaker=speaker,
                        )
                    )
                    if is_quoted_speaker and speaker:
                        entries.append(
                            RenPyTextEntry(
                                kind="character_name",
                                text=speaker,
                                source_file=source_file,
                                line_no=line_no,
                            )
                        )
                continue

            if any(tok in cleaned for tok in ("_(", "__(", "_p(", "Notify(", "Confirm(", "renpy.say")):
                entries.extend(extract_python_code_texts(cleaned.rstrip(":"), source_file, line_no))

    if stack[-1][1] == "python":
        _flush_python_block()

    return entries
