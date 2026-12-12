# -*- coding: utf-8 -*-
"""محلل وكاتب ملفات GNU Gettext (.po) مع دعم الأسطر المتعددة وحفظ الترويسة والتعليقات."""

import os
import re
from typing import Dict, List, Optional, Tuple

from formats.base import (
    FormatHandler,
    ParsedDocument,
    PathTuple,
    read_text_file_with_encoding,
    read_text_file_with_encoding_meta,
    resolve_output_encoding,
    split_physical_lines,
    write_text_atomic_and_verify,
)


ARABIC_ANY_RE = re.compile(r"[\u0600-\u06FF\uFE70-\uFEFF]")
ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_PLURAL_MSGSTR_RE = re.compile(r"^msgstr\[(\d+)\]\s+(.*)$")


def _unescape_po_literal(quoted: str) -> str:
    """فك تهريب سلسلة محاطة بعلامتي تنصيص في صيغة PO دون تشويه UTF-8."""
    s = quoted.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    out: List[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt == "n":
                out.append("\n")
            elif nxt == "t":
                out.append("\t")
            elif nxt == "r":
                out.append("\r")
            elif nxt == '"':
                out.append('"')
            elif nxt == "\\":
                out.append("\\")
            else:
                out.append("\\" + nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _escape_po_segment(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\t", "\\t")
        .replace("\r", "")
    )


def _format_po_msgstr(text: str, eol: str, keyword: str = "msgstr") -> List[str]:
    """تنسيق قيمة msgstr بصيغة PO القياسية (سطر واحد أو عدة أسطر)."""
    if "\n" not in text:
        return [f'{keyword} "{_escape_po_segment(text)}"{eol}']

    parts = text.split("\n")
    out: List[str] = [f'{keyword} ""{eol}']
    for idx, part in enumerate(parts):
        is_last = idx == len(parts) - 1
        if is_last and part == "":
            continue
        escaped = _escape_po_segment(part)
        suffix = "\\n" if not is_last else ""
        out.append(f'"{escaped}{suffix}"{eol}')
    return out


def _parse_po_lines(raw_lines: List[str]) -> List[Dict]:
    """تحليل أسطر ملف PO إلى كتل تحتوي القيم وصيغ الجمع وأعلام fuzzy ومواقع msgstr."""
    blocks: List[Dict] = []
    cur: Optional[Dict] = None
    active_field: Optional[str] = None
    active_plural_idx: Optional[int] = None
    pending_flags: List[int] = []

    def _new_block() -> Dict:
        nonlocal pending_flags
        flags = list(pending_flags)
        pending_flags = []
        return {
            "msgctxt": None,
            "msgid": None,
            "msgid_plural": None,
            "msgstr": None,
            "msgstr_keyword": "msgstr",
            "msgstr_start": None,
            "msgstr_end": None,
            "msgstr_plurals": {},
            "flag_lines": flags,
        }

    def _flush() -> None:
        nonlocal cur, active_field, active_plural_idx, pending_flags
        if cur is not None and cur["msgid"] is not None:
            blocks.append(cur)
        cur = None
        active_field = None
        active_plural_idx = None
        pending_flags = []

    for idx, full_line in enumerate(raw_lines):
        stripped = full_line.strip()
        if not stripped:
            _flush()
            continue
        if stripped.startswith("#"):
            if cur is not None and cur["msgid"] is not None:
                _flush()
            if stripped.startswith("#,"):
                if cur is not None:
                    cur["flag_lines"].append(idx)
                else:
                    pending_flags.append(idx)
            continue

        if stripped.startswith("msgctxt "):
            if cur is not None and cur["msgid"] is not None:
                _flush()
            if cur is None:
                cur = _new_block()
            cur["msgctxt"] = _unescape_po_literal(stripped[len("msgctxt ") :])
            active_field = "msgctxt"
            active_plural_idx = None
        elif stripped.startswith("msgid "):
            if cur is not None and cur["msgid"] is not None:
                _flush()
            if cur is None:
                cur = _new_block()
            cur["msgid"] = _unescape_po_literal(stripped[len("msgid ") :])
            active_field = "msgid"
            active_plural_idx = None
        elif stripped.startswith("msgid_plural "):
            if cur is None:
                cur = _new_block()
            cur["msgid_plural"] = _unescape_po_literal(stripped[len("msgid_plural ") :])
            active_field = "msgid_plural"
            active_plural_idx = None
        elif stripped.startswith("msgstr "):
            if cur is None:
                cur = _new_block()
            rest = stripped[len("msgstr ") :]
            cur["msgstr_keyword"] = "msgstr"
            cur["msgstr"] = _unescape_po_literal(rest)
            cur["msgstr_start"] = idx
            cur["msgstr_end"] = idx + 1
            active_field = "msgstr"
            active_plural_idx = None
        else:
            pm = _PLURAL_MSGSTR_RE.match(stripped)
            if pm:
                if cur is None:
                    cur = _new_block()
                p_idx = int(pm.group(1))
                p_text = _unescape_po_literal(pm.group(2))
                kw = f"msgstr[{p_idx}]"
                cur["msgstr_plurals"][p_idx] = {
                    "keyword": kw,
                    "text": p_text,
                    "start": idx,
                    "end": idx + 1,
                }
                if p_idx == 0:
                    cur["msgstr_keyword"] = kw
                    cur["msgstr"] = p_text
                    cur["msgstr_start"] = idx
                    cur["msgstr_end"] = idx + 1
                active_field = "msgstr_plural"
                active_plural_idx = p_idx
            elif stripped.startswith('"') and cur is not None and active_field:
                piece = _unescape_po_literal(stripped)
                if active_field == "msgctxt":
                    cur["msgctxt"] = (cur["msgctxt"] or "") + piece
                elif active_field == "msgid":
                    cur["msgid"] = (cur["msgid"] or "") + piece
                elif active_field == "msgid_plural":
                    cur["msgid_plural"] = (cur["msgid_plural"] or "") + piece
                elif active_field == "msgstr":
                    cur["msgstr"] = (cur["msgstr"] or "") + piece
                    cur["msgstr_end"] = idx + 1
                elif active_field == "msgstr_plural" and active_plural_idx is not None:
                    slot = cur["msgstr_plurals"][active_plural_idx]
                    slot["text"] = (slot["text"] or "") + piece
                    slot["end"] = idx + 1
                    if active_plural_idx == 0:
                        cur["msgstr"] = slot["text"]
                        cur["msgstr_end"] = idx + 1

    _flush()
    return blocks


def _strip_fuzzy_from_flag_line(line: str) -> Optional[str]:
    """إزالة علامة fuzzy من سطر '#, ...' أو إرجاع None إذا كان fuzzy هي العلامة الوحيدة."""
    body = line.rstrip("\r\n")
    eol = line[len(body) :]
    stripped = body.strip()
    if not stripped.startswith("#,"):
        return line
    indent = body[: len(body) - len(body.lstrip(" \t"))]
    raw_flags = [f.strip() for f in stripped[2:].split(",") if f.strip()]
    kept = [f for f in raw_flags if f.lower() != "fuzzy"]
    if not kept:
        return None
    return f"{indent}#, {', '.join(kept)}{eol}"


class PoFormatHandler(FormatHandler):
    """محلل وكاتب ملفات الترجمة بصيغة GNU Gettext (.po / .pot)."""

    format_names = ("po", "pot")

    @staticmethod
    def _pick_source_val(
        msgid: str, msgstr: Optional[str], prefer_msgid: bool
    ) -> str:
        if prefer_msgid:
            return msgid
        if (
            msgstr
            and msgstr.strip()
            and not ARABIC_ANY_RE.search(msgstr)
            and ASCII_LETTER_RE.search(msgstr)
        ):
            return msgstr
        return msgid

    def load(self, file_path: str, prefer_msgid: bool = False) -> ParsedDocument:
        raw_text, detected_enc, has_bom = read_text_file_with_encoding_meta(file_path)
        return self.load_from_text(
            raw_text,
            prefer_msgid=prefer_msgid,
            encoding=detected_enc,
            has_bom=has_bom,
        )

    def load_from_text(
        self,
        raw_text: str,
        prefer_msgid: bool = False,
        encoding: str = "utf-8",
        has_bom: bool = False,
    ) -> ParsedDocument:
        """تحليل محتوى PO/POT مباشرة من نص في الذاكرة دون كتابة ملفات مؤقتة."""
        eol = "\r\n" if "\r\n" in raw_text else "\n"
        raw_lines = split_physical_lines(raw_text)
        blocks = _parse_po_lines(raw_lines)

        entries: List[Tuple[PathTuple, str, str]] = []
        for block_idx, blk in enumerate(blocks):
            msgid = blk.get("msgid")
            msgstr = blk.get("msgstr")
            msgctxt = blk.get("msgctxt")
            msgid_plural = blk.get("msgid_plural")
            plurals: Dict[int, Dict] = blk.get("msgstr_plurals") or {}
            # تخطي كتلة الترويسة الأولى (msgid "") أو الكتل التي لا تحتوي msgstr
            if msgid is None or msgid == "" or (blk.get("msgstr_start") is None and not plurals):
                continue

            flat_key = f"{msgctxt}.{msgid}" if msgctxt else msgid
            if msgid_plural is not None and plurals:
                for p_idx in sorted(plurals.keys()):
                    slot = plurals[p_idx]
                    fallback_src = msgid if p_idx == 0 else msgid_plural
                    source_val = self._pick_source_val(
                        fallback_src, slot.get("text"), prefer_msgid
                    )
                    entries.append(((block_idx, p_idx), f"{flat_key}[{p_idx}]", source_val))
            else:
                source_val = self._pick_source_val(msgid, msgstr, prefer_msgid)
                entries.append(((block_idx,), flat_key, source_val))

        return ParsedDocument(
            format_name="po",
            raw_data={
                "lines": raw_lines,
                "blocks": blocks,
                "eol": eol,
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
        orig_lines: List[str] = doc.raw_data["lines"]
        blocks: List[Dict] = doc.raw_data["blocks"]
        eol: str = doc.raw_data["eol"]
        out_enc = resolve_output_encoding(str(doc.raw_data.get("encoding") or getattr(doc, "encoding", "utf-8")))
        has_bom = bool(doc.raw_data.get("has_bom", getattr(doc, "has_bom", False)))

        edits: List[Tuple[int, int, List[str]]] = []
        modified_blocks: set = set()
        for path_tuple, new_val in replacements.items():
            if not path_tuple:
                continue
            block_idx = int(path_tuple[0])
            if not (0 <= block_idx < len(blocks)):
                continue
            blk = blocks[block_idx]
            if len(path_tuple) >= 2:
                p_idx = int(path_tuple[1])
                slot = (blk.get("msgstr_plurals") or {}).get(p_idx)
                if not slot:
                    continue
                start, end = slot["start"], slot["end"]
                kw = slot["keyword"]
            else:
                start = blk.get("msgstr_start")
                end = blk.get("msgstr_end")
                kw = blk.get("msgstr_keyword") or "msgstr"
            if start is None or end is None:
                continue
            formatted_lines = _format_po_msgstr(new_val, eol, keyword=kw)
            edits.append((start, end, formatted_lines))
            modified_blocks.add(block_idx)

        for block_idx in modified_blocks:
            blk = blocks[block_idx]
            for fl_idx in blk.get("flag_lines") or ():
                if 0 <= fl_idx < len(orig_lines):
                    updated_flag = _strip_fuzzy_from_flag_line(orig_lines[fl_idx])
                    if updated_flag is None:
                        edits.append((fl_idx, fl_idx + 1, []))
                    elif updated_flag != orig_lines[fl_idx]:
                        edits.append((fl_idx, fl_idx + 1, [updated_flag]))

        new_lines = list(orig_lines)
        for start, end, formatted_lines in sorted(edits, key=lambda x: x[0], reverse=True):
            new_lines[start:end] = formatted_lines

        serialized = "".join(new_lines)

        def _verify(tmp_path: str) -> None:
            reloaded_text, _ = read_text_file_with_encoding(tmp_path)
            reloaded_blocks = _parse_po_lines(split_physical_lines(reloaded_text))
            if len(reloaded_blocks) != len(blocks):
                raise ValueError(
                    f"فشل التحقق من سلامة PO بعد الكتابة: عدد الكتل ({len(reloaded_blocks)} != {len(blocks)})."
                )

        write_text_atomic_and_verify(
            file_path,
            serialized,
            encoding=out_enc,
            has_bom=has_bom,
            verify_fn=_verify,
        )
