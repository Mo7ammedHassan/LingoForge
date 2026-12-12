# -*- coding: utf-8 -*-
"""محلل وكاتب ملفات CSV و TSV (بما فيها الجداول ثنائية العمود وجداول اللغات المتعددة مثل I2 Localization)."""

import copy
import csv
import io
import os
import re
import sys
from typing import Dict, List, Optional, Tuple

from formats.base import (
    FormatHandler,
    ParsedDocument,
    PathTuple,
    read_text_file_with_encoding,
    read_text_file_with_encoding_meta,
    resolve_output_encoding,
    write_text_atomic_and_verify,
)

try:
    csv.field_size_limit(min(sys.maxsize, 16 * 1024 * 1024))
except (OverflowError, ValueError):
    pass


# أسماء أعمدة اللغة الإنجليزية حسب أولوية الاختيار
EXPLICIT_ENGLISH_COLS = (
    "english",
    "english [en]",
    "en-us",
    "en_us",
    "en-gb",
    "en_gb",
    "en",
)
GENERIC_VALUE_COLS = (
    "source",
    "default",
    "translation",
    "text",
    "value",
)
ARABIC_COL_NAMES = {"arabic", "arabic [ar]", "ar", "ar-sa", "ar_sa"}
TECH_COL_NAMES = {
    "---",
    "rowname",
    "row_name",
    "key",
    "keys",
    "id",
    "term",
    "msgid",
    "type",
    "desc",
    "context",
    "category",
    "comment",
    "notes",
    "tag",
}
HEADER_HINT_TEXT_COLS = {
    "text",
    "dialogue",
    "dialog",
    "subtitle",
    "subtitles",
    "displayname",
    "display_name",
    "description",
    "title",
    "speaker",
    "prompt",
    "message",
    "caption",
    "body",
    "value",
    "english",
    "en",
    "source",
    "translation",
}
SIBLING_LANG_COLS = {
    "french",
    "german",
    "spanish",
    "russian",
    "italian",
    "portuguese",
    "japanese",
    "chinese",
    "korean",
    "polish",
    "turkish",
    "dutch",
    "arabic",
    "ukrainian",
    "czech",
    "hungarian",
    "swedish",
    "norwegian",
    "danish",
    "finnish",
    "greek",
    "thai",
    "vietnamese",
    "indonesian",
    "brazilian",
    "fr",
    "de",
    "es",
    "ru",
    "it",
    "pt",
    "ja",
    "zh",
    "ko",
    "pl",
    "tr",
    "nl",
    "ar",
}

HEADER_BRACKET_RE = re.compile(r"\s*[\[(][^)\]]*[\])]")


def _norm_col(name: str) -> str:
    return name.strip().lower()


def _strip_col_tag(name: str) -> str:
    return HEADER_BRACKET_RE.sub("", name).strip().lower()


def _detect_delimiter(raw_text: str, ext: str) -> str:
    """تحديد الفاصل المستخدم في CSV/TSV عبر مسح السجلات المنطقية مع حفظ حالة الاقتباس عبر الأسطر."""
    if ext == ".tsv":
        return "\t"

    head = raw_text[:32768]
    if not head.strip():
        return ","

    candidates = (",", ";", "\t")
    best_delim = ","
    best_score = -1

    for delim in candidates:
        counts: List[int] = []
        in_quotes = False
        cur_cnt = 0
        has_content = False
        i = 0
        n = len(head)
        while i < n and len(counts) < 12:
            ch = head[i]
            if ch == '"':
                has_content = True
                if in_quotes and i + 1 < n and head[i + 1] == '"':
                    i += 2
                    continue
                in_quotes = not in_quotes
            elif not in_quotes and ch == delim:
                has_content = True
                cur_cnt += 1
            elif not in_quotes and ch in ("\r", "\n"):
                if ch == "\r" and i + 1 < n and head[i + 1] == "\n":
                    i += 1
                if has_content:
                    counts.append(cur_cnt)
                    cur_cnt = 0
                    has_content = False
            elif ch not in (" ", "\t"):
                has_content = True
            i += 1
        is_truncated_head = len(raw_text) > len(head)
        if has_content and len(counts) < 12 and (
            (not in_quotes and not is_truncated_head) or not counts
        ):
            counts.append(cur_cnt)

        if not counts or max(counts) == 0:
            continue
        positive = [c for c in counts if c > 0]
        if len(positive) == len(counts) and len(set(counts)) == 1:
            score = 1000 + counts[0]
        else:
            score = sum(counts)
        if score > best_score:
            best_score = score
            best_delim = delim

    return best_delim


def _find_arabic_col_idx(normed: List[str], stripped: List[str]) -> Optional[int]:
    for idx, (n, s) in enumerate(zip(normed, stripped)):
        if n in ARABIC_COL_NAMES or s in ("arabic", "ar"):
            return idx
    return None


def _analyze_header(rows: List[List[str]]) -> Tuple[int, int, List[int], Optional[int]]:
    """تحليل صف الرأس وتحديد صف البداية وعمود المفتاح والأعمدة المستهدفة وعمود العربية."""
    if not rows:
        return 0, 0, [], None

    header = rows[0]
    normed = [_norm_col(c) for c in header]
    stripped = [_strip_col_tag(c) for c in header]

    arabic_col_idx = _find_arabic_col_idx(normed, stripped)

    has_tech_col = any(n in TECH_COL_NAMES for n in normed) or (
        len(normed) >= 2
        and normed[0] in ("name", "label")
        and any(n in HEADER_HINT_TEXT_COLS or s in HEADER_HINT_TEXT_COLS for n, s in zip(normed[1:], stripped[1:]))
    )
    has_sibling_col = any(
        n in SIBLING_LANG_COLS or s in SIBLING_LANG_COLS
        for n, s in zip(normed, stripped)
    )

    eng_col_idx: Optional[int] = None
    for target in EXPLICIT_ENGLISH_COLS:
        for idx, (n, s) in enumerate(zip(normed, stripped)):
            if n == target or s == target:
                eng_col_idx = idx
                break
        if eng_col_idx is not None:
            break

    if eng_col_idx is None:
        for target in GENERIC_VALUE_COLS:
            for idx, n in enumerate(normed):
                if n == target:
                    eng_col_idx = idx
                    break
            if eng_col_idx is not None:
                break

    key_col_idx = 0
    for idx, n in enumerate(normed):
        if n in ("---", "rowname", "row_name", "key", "keys", "id", "term", "msgid", "name"):
            key_col_idx = idx
            break

    # حالة 1: عمود لغة إنجليزية/قيمة صريح مع أعمدة لغات شقيقة أو أعمدة تقنية
    if eng_col_idx is not None and (has_tech_col or has_sibling_col):
        return 1, key_col_idx, [eng_col_idx], arabic_col_idx

    # حالة 2: صف رأس تقني واضح بدون عمود إنجليزية صريح (مثل Key, Col1, Col2)
    if has_tech_col and len(header) >= 2:
        target_cols = [
            idx
            for idx, (n, s) in enumerate(zip(normed, stripped))
            if idx != key_col_idx
            and n not in TECH_COL_NAMES
            and n not in SIBLING_LANG_COLS
            and s not in SIBLING_LANG_COLS
        ]
        if not target_cols:
            target_cols = [idx for idx in range(len(header)) if idx != key_col_idx]
        effective_arabic_col = arabic_col_idx if len(target_cols) == 1 else None
        return 1, key_col_idx, target_cols, effective_arabic_col

    # حالة 3: ملف بدون رأس لغات متعدد، العمود 0 هو المفتاح والبقية نصوص
    if len(header) == 1:
        return 0, -1, [0], None

    max_cols = max((len(r) for r in rows), default=len(header))
    return 0, 0, list(range(1, max_cols)), None


class CsvFormatHandler(FormatHandler):
    """محلل وكاتب صيغتي CSV و TSV مع دعم الجداول متعددة اللغات."""

    format_names = ("csv", "tsv")

    def load(self, file_path: str) -> ParsedDocument:
        ext = os.path.splitext(file_path)[1].lower()
        raw_text, detected_enc, has_bom = read_text_file_with_encoding_meta(file_path)
        return self.load_from_text(
            raw_text,
            ext=ext,
            encoding=detected_enc,
            has_bom=has_bom,
        )

    def load_from_text(
        self,
        raw_text: str,
        ext: str = ".csv",
        encoding: str = "utf-8",
        has_bom: bool = False,
    ) -> ParsedDocument:
        """تحليل محتوى CSV/TSV مباشرة من نص في الذاكرة دون ملفات مؤقتة."""
        ext = ext.lower()
        fmt = "tsv" if ext == ".tsv" else "csv"

        lineterminator = "\r\n" if "\r\n" in raw_text else "\n"
        delimiter = _detect_delimiter(raw_text, ext)
        reader = csv.reader(io.StringIO(raw_text, newline=""), delimiter=delimiter)
        rows: List[List[str]] = [row for row in reader]

        entries: List[Tuple[PathTuple, str, str]] = []
        if not rows:
            return ParsedDocument(
                format_name=fmt,
                raw_data={
                    "rows": rows,
                    "delimiter": delimiter,
                    "lineterminator": lineterminator,
                    "arabic_col_idx": None,
                    "target_cols": [],
                    "has_arabic_col": False,
                    "encoding": encoding,
                    "has_bom": has_bom,
                },
                entries=entries,
                encoding=encoding,
                has_bom=has_bom,
            )

        start_row, key_col_idx, target_cols, arabic_col_idx = _analyze_header(rows)
        header = rows[0] if start_row == 1 else []
        raw_ar_col = (
            _find_arabic_col_idx(
                [_norm_col(c) for c in header],
                [_strip_col_tag(c) for c in header],
            )
            if header
            else None
        )

        for row_idx in range(start_row, len(rows)):
            row = rows[row_idx]
            if not row:
                continue
            row_key = (
                row[key_col_idx].strip()
                if 0 <= key_col_idx < len(row) and row[key_col_idx].strip()
                else f"row_{row_idx}"
            )
            for col_idx in target_cols:
                if col_idx >= len(row):
                    continue
                val = row[col_idx]
                if not val:
                    continue
                col_label = (
                    header[col_idx].strip()
                    if col_idx < len(header) and header[col_idx].strip()
                    else f"col_{col_idx}"
                )
                flat_key = f"{row_key}.{col_label}"
                entries.append(((row_idx, col_idx), flat_key, val))

        return ParsedDocument(
            format_name=fmt,
            raw_data={
                "rows": rows,
                "delimiter": delimiter,
                "lineterminator": lineterminator,
                "arabic_col_idx": arabic_col_idx,
                "target_cols": target_cols,
                "has_arabic_col": raw_ar_col is not None and raw_ar_col not in target_cols,
                "encoding": encoding,
                "has_bom": has_bom,
            },
            entries=entries,
            encoding=encoding,
            has_bom=has_bom,
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        raw = doc.raw_data
        rows_copy: List[List[str]] = copy.deepcopy(raw["rows"])
        delimiter: str = raw["delimiter"]
        lineterminator: str = raw["lineterminator"]
        arabic_col_idx: Optional[int] = raw.get("arabic_col_idx")
        target_cols: List[int] = list(raw.get("target_cols") or [])
        if len(target_cols) > 1:
            arabic_col_idx = None
        out_enc = resolve_output_encoding(str(raw.get("encoding") or getattr(doc, "encoding", "utf-8")))
        has_bom = bool(raw.get("has_bom", getattr(doc, "has_bom", False)))

        for path_tuple, new_val in replacements.items():
            if len(path_tuple) != 2:
                continue
            row_idx, col_idx = int(path_tuple[0]), int(path_tuple[1])
            if not (0 <= row_idx < len(rows_copy)):
                continue
            row = rows_copy[row_idx]
            while len(row) <= col_idx:
                row.append("")
            row[col_idx] = new_val
            if arabic_col_idx is not None and arabic_col_idx != col_idx:
                while len(row) <= arabic_col_idx:
                    row.append("")
                row[arabic_col_idx] = new_val

        buf = io.StringIO(newline="")
        writer = csv.writer(buf, delimiter=delimiter, lineterminator=lineterminator)
        writer.writerows(rows_copy)
        serialized = buf.getvalue()

        def _verify(tmp_path: str) -> None:
            reloaded_text, _ = read_text_file_with_encoding(tmp_path)
            reloaded = list(csv.reader(io.StringIO(reloaded_text, newline=""), delimiter=delimiter))
            if len(reloaded) != len(rows_copy):
                raise ValueError(
                    f"فشل التحقق من سلامة CSV بعد الكتابة: عدد الصفوف ({len(reloaded)} != {len(rows_copy)})."
                )

        write_text_atomic_and_verify(
            file_path,
            serialized,
            encoding=out_enc,
            has_bom=has_bom,
            verify_fn=_verify,
        )
