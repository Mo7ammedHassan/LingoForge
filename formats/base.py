# -*- coding: utf-8 -*-
"""الواجهة المجردة الموحدة لمحللات صيغ ملفات الترجمة."""

from abc import ABC, abstractmethod
import codecs
from dataclasses import dataclass
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from core.backup import _make_unique_tmp_path, _replace_with_retry


PathTuple = Tuple[Union[str, int], ...]
_PHYSICAL_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)?")


def split_physical_lines(text: str) -> List[str]:
    """تقسيم النص إلى أسطر فيزيائية فقط (\\r\\n / \\n / \\r) دون الانقسام على U+2028/U+2029/\\x85."""
    if not text:
        return []
    lines = [m.group(0) for m in _PHYSICAL_LINE_RE.finditer(text) if m.group(0)]
    return lines


def detect_bytes_encoding_and_bom(
    raw: bytes, is_truncated: bool = False
) -> Tuple[str, bool]:
    """كشف ترميز البايتات مع التمييز الصريح بين UTF-32 و UTF-16-LE/BE و UTF-8 BOM و CP1252."""
    if raw.startswith(codecs.BOM_UTF32_LE):
        return "utf-32-le", True
    if raw.startswith(codecs.BOM_UTF32_BE):
        return "utf-32-be", True
    if raw.startswith(codecs.BOM_UTF16_LE):
        return "utf-16-le", True
    if raw.startswith(codecs.BOM_UTF16_BE):
        return "utf-16-be", True
    if raw.startswith(codecs.BOM_UTF8):
        return "utf-8-sig", True

    sample = raw[:2048]
    if b"\x00" in sample and len(sample) >= 4:
        even_nulls = sum(1 for i in range(0, len(sample), 2) if sample[i] == 0)
        odd_nulls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
        half = max(1, len(sample) // 2)
        if odd_nulls / half > 0.35 and even_nulls / half < 0.1:
            return "utf-16-le", False
        if even_nulls / half > 0.35 and odd_nulls / half < 0.1:
            return "utf-16-be", False

    try:
        raw.decode("utf-8")
        return "utf-8", False
    except UnicodeDecodeError as exc:
        if (
            is_truncated
            and exc.reason == "unexpected end of data"
            and exc.end == len(raw)
            and 1 <= (len(raw) - exc.start) <= 3
        ):
            return "utf-8", False
        return "cp1252", False


def detect_bytes_encoding(raw: bytes, is_truncated: bool = False) -> str:
    """كشف ترميز البايتات (UTF-32 / UTF-16-LE/BE / UTF-8-SIG / UTF-8 / CP1252)."""
    return detect_bytes_encoding_and_bom(raw, is_truncated=is_truncated)[0]


def decode_bytes_with_encoding_meta(raw: bytes) -> Tuple[str, str, bool]:
    """فك ترميز بايتات ملف نصي مع الكشف الدقيق عن الترميز ووجود BOM وإرجاع (النص، الترميز، has_bom)."""
    enc, has_bom = detect_bytes_encoding_and_bom(raw)
    text = raw.decode(enc, errors="replace")
    if has_bom and text.startswith("\ufeff"):
        text = text[1:]
    return text, enc, has_bom


def read_text_file_with_encoding_meta(file_path: str) -> Tuple[str, str, bool]:
    """قراءة ملف نصي مع الكشف الدقيق عن الترميز ووجود BOM وإرجاع (النص، الترميز، has_bom)."""
    with open(file_path, "rb") as f:
        raw = f.read()
    return decode_bytes_with_encoding_meta(raw)


def read_text_file_with_encoding(file_path: str) -> Tuple[str, str]:
    """قراءة ملف نصي مع الكشف التلقائي عن الترميز وإرجاع (النص, الترميز المكتشف)."""
    text, enc, _ = read_text_file_with_encoding_meta(file_path)
    return text, enc


def resolve_output_encoding(detected_encoding: str) -> str:
    """الحفاظ على UTF-8-SIG و UTF-16-LE/BE و UTF-32 عند الحفظ، وتحويل CP1252/Latin-1 إلى UTF-8."""
    norm = (detected_encoding or "utf-8").strip().lower().replace("_", "-")
    if norm in ("utf-8-sig", "utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be"):
        return norm
    if norm in ("utf-8", "ascii"):
        return "utf-8"
    return "utf-8"


def encode_text_with_encoding(text: str, output_encoding: str, has_bom: bool = False) -> bytes:
    """ترميز النص إلى بايتات مع الحفاظ الدقيق على ترتيب البايتات (Endianness) و BOM."""
    enc = resolve_output_encoding(output_encoding)
    if enc == "utf-8-sig" or (enc == "utf-8" and has_bom):
        return codecs.BOM_UTF8 + text.encode("utf-8")
    if enc == "utf-16-le":
        body = text.encode("utf-16-le")
        return (codecs.BOM_UTF16_LE + body) if has_bom else body
    if enc == "utf-16-be":
        body = text.encode("utf-16-be")
        return (codecs.BOM_UTF16_BE + body) if has_bom else body
    if enc == "utf-32-le":
        body = text.encode("utf-32-le")
        return (codecs.BOM_UTF32_LE + body) if has_bom else body
    if enc == "utf-32-be":
        body = text.encode("utf-32-be")
        return (codecs.BOM_UTF32_BE + body) if has_bom else body
    return text.encode(enc)


def write_bytes_atomic_and_verify(
    file_path: str,
    data: bytes,
    verify_fn: Optional[Callable[[str], None]] = None,
    tmp_suffix: str = ".tmp",
) -> None:
    """كتابة بايتات ذرياً في ملف مؤقت فريد مع التحقق والتنظيف وإزالة سمة القراءة فقط."""
    abs_dst = os.path.abspath(file_path)
    parent = os.path.dirname(abs_dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = _make_unique_tmp_path(abs_dst, tmp_suffix)
    try:
        with open(tmp_path, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if verify_fn is not None:
            verify_fn(tmp_path)
        _replace_with_retry(tmp_path, abs_dst)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def write_text_atomic_and_verify(
    file_path: str,
    text: str,
    encoding: str = "utf-8",
    has_bom: bool = False,
    verify_fn: Optional[Callable[[str], None]] = None,
    tmp_suffix: str = ".tmp",
) -> None:
    """كتابة نص ذرياً بالترميز والـ BOM الصحيحين مع التحقق قبل الاستبدال."""
    raw_bytes = encode_text_with_encoding(text, encoding, has_bom=has_bom)
    write_bytes_atomic_and_verify(
        file_path, raw_bytes, verify_fn=verify_fn, tmp_suffix=tmp_suffix
    )


@dataclass
class ParsedDocument:
    """يمثل ملف ترجمة مقروءاً مع بياناته الخام وقائمة نصوصه القابلة للتعديل."""

    format_name: str
    raw_data: Any
    entries: List[Tuple[PathTuple, str, str]]
    game_dir: Optional[str] = None
    encoding: str = "utf-8"
    has_bom: bool = False


class FormatHandler(ABC):
    """واجهة موحدة لقراءة وحفظ أي صيغة ملف ترجمة بشكل ذري وآمن."""

    format_names: Tuple[str, ...] = ()

    @abstractmethod
    def load(self, file_path: str) -> ParsedDocument:
        """قراءة الملف وإرجاع ParsedDocument يحتوي البيانات الأصلية وقائمة النصوص."""

    @abstractmethod
    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        """تطبيق الترجمات وحفظ الملف ذرياً مع التحقق من سلامة الصيغة."""
