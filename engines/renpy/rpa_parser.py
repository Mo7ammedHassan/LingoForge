# -*- coding: utf-8 -*-
"""محلل آمن بلغة Python خالصة لأرشيفات Ren'Py RPA (v1.0 / v2.0 / v3.0 / v3.2 / v4.0) بدون تنفيذ أي كود."""

from dataclasses import dataclass, field
import io
import os
import pickle
from typing import BinaryIO, Dict, List, Optional, Sequence, Tuple
import zlib


_ALLOWED_RPA_PICKLE_GLOBALS = {
    ("_codecs", "encode"),
    ("codecs", "encode"),
    ("builtins", "bytes"),
    ("builtins", "bytearray"),
    ("__builtin__", "bytes"),
    ("__builtin__", "bytearray"),
    ("collections", "OrderedDict"),
}


@dataclass
class RpaEntry:
    """مقطع ملف داخل أرشيف RPA بعد فك تشويش الإزاحة والحجم."""

    path: str
    offset: int
    length: int
    prefix: bytes = b""


@dataclass
class RpaArchive:
    """بيانات وفهرس أرشيف RPA محلل على القرص."""

    path: str
    version: str
    index_offset: int
    key: int
    entries: Dict[str, List[RpaEntry]] = field(default_factory=dict)


_MAX_RPA_INDEX_BYTES = 64 * 1024 * 1024
_MAX_PICKLE_BYTES_ALLOC = 16 * 1024 * 1024


def _safe_bytes(*args):
    if len(args) == 1 and isinstance(args[0], int):
        if args[0] < 0 or args[0] > _MAX_PICKLE_BYTES_ALLOC:
            raise pickle.UnpicklingError(f"تخصيص bytes مرفوض داخل فهرس RPA: {args[0]}")
    return bytes(*args)


def _safe_bytearray(*args):
    if len(args) == 1 and isinstance(args[0], int):
        if args[0] < 0 or args[0] > _MAX_PICKLE_BYTES_ALLOC:
            raise pickle.UnpicklingError(f"تخصيص bytearray مرفوض داخل فهرس RPA: {args[0]}")
    return bytearray(*args)


class _SafeRpaIndexUnpickler(pickle.Unpickler):
    """مفكك pickle مقيّد لفهارس RPA يمنع استدعاء أي أصناف أو دوال غير آمنة."""

    def find_class(self, module: str, name: str):
        if (module, name) in (("_codecs", "encode"), ("codecs", "encode")):
            import codecs

            return codecs.encode
        if module in ("builtins", "__builtin__"):
            safe_builtins = {
                "bytes": _safe_bytes,
                "bytearray": _safe_bytearray,
                "tuple": tuple,
                "list": list,
                "dict": dict,
                "str": str,
                "unicode": str,
                "int": int,
                "long": int,
            }
            if name in safe_builtins:
                return safe_builtins[name]
        if (module, name) == ("collections", "OrderedDict"):
            from collections import OrderedDict

            return OrderedDict
        raise pickle.UnpicklingError(f"Global غير مسموح به داخل فهرس RPA: {module}.{name}")


def _decode_rpa_member_name(raw_name: object) -> str:
    if isinstance(raw_name, (bytes, bytearray)):
        return bytes(raw_name).decode("utf-8", errors="replace")
    if isinstance(raw_name, str):
        if any(0x80 <= ord(ch) <= 0xFF for ch in raw_name) and not any(ord(ch) > 0xFF for ch in raw_name):
            try:
                return raw_name.encode("latin1").decode("utf-8")
            except UnicodeDecodeError:
                pass
        return raw_name
    return ""


def _normalize_member_path(path: str) -> str:
    cleaned = str(path or "").replace("\\", "/").lstrip("/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _coerce_prefix_bytes(raw_prefix: object) -> bytes:
    if raw_prefix is None:
        return b""
    if isinstance(raw_prefix, (bytes, bytearray)):
        return bytes(raw_prefix)
    if isinstance(raw_prefix, str):
        return raw_prefix.encode("latin1", errors="replace")
    return b""


def _decompress_zlib_bounded(data: bytes, max_bytes: int = _MAX_RPA_INDEX_BYTES) -> bytes:
    decomp = zlib.decompressobj()
    chunks: List[bytes] = []
    total = 0
    chunk_size = 262144
    for pos in range(0, len(data), chunk_size):
        piece = decomp.decompress(data[pos : pos + chunk_size], max_bytes - total + 1)
        total += len(piece)
        if total > max_bytes:
            raise ValueError(f"تجاوز فك ضغط فهرس RPA الحد الأقصى المسموح ({max_bytes} بايت).")
        if piece:
            chunks.append(piece)
    tail = decomp.flush(max_bytes - total + 1)
    total += len(tail)
    if total > max_bytes:
        raise ValueError(f"تجاوز فك ضغط فهرس RPA الحد الأقصى المسموح ({max_bytes} بايت).")
    if tail:
        chunks.append(tail)
    return b"".join(chunks)


def parse_rpa_index(rpa_path: str) -> Optional[RpaArchive]:
    """قراءة ترويسة وفهرس أرشيف RPA (v1.0/.rpi / v2.0 / v3.0 / v3.2 / v4.0) بأمان تام."""
    magic = ""
    index_offset = 0
    key = 0
    compressed_index = b""
    try:
        with open(rpa_path, "rb") as f:
            header_line = f.readline(256)
            parts: List[str] = []
            if header_line.endswith(b"\n") or len(header_line) < 256:
                header_text = header_line.decode("ascii", errors="replace").strip()
                parts = header_text.split()

            cand_magic = parts[0] if parts else ""
            if cand_magic == "RPA-2.0" and len(parts) >= 2:
                magic = cand_magic
                index_offset = int(parts[1], 16)
                if index_offset < 0:
                    return None
                key = 0
                f.seek(index_offset)
                compressed_index = f.read(_MAX_RPA_INDEX_BYTES + 1)
            elif cand_magic == "RPA-3.0" and len(parts) >= 3:
                magic = cand_magic
                index_offset = int(parts[1], 16)
                if index_offset < 0:
                    return None
                key = 0
                for tok in parts[2:]:
                    key ^= int(tok, 16)
                f.seek(index_offset)
                compressed_index = f.read(_MAX_RPA_INDEX_BYTES + 1)
            elif cand_magic in ("RPA-3.2", "RPA-4.0") and len(parts) >= 3:
                magic = cand_magic
                index_offset = int(parts[1], 16)
                if index_offset < 0:
                    return None
                key = 0
                for tok in parts[2:]:
                    key ^= int(tok, 16)
                f.seek(index_offset)
                compressed_index = f.read(_MAX_RPA_INDEX_BYTES + 1)
            else:
                rpi_path = os.path.splitext(rpa_path)[0] + ".rpi"
                if not os.path.isfile(rpi_path):
                    return None
                magic = "RPA-1.0"
                index_offset = 0
                key = 0
                with open(rpi_path, "rb") as rpi_f:
                    compressed_index = rpi_f.read(_MAX_RPA_INDEX_BYTES + 1)
            if len(compressed_index) > _MAX_RPA_INDEX_BYTES:
                return None
    except (OSError, ValueError):
        return None

    try:
        raw_index = _decompress_zlib_bounded(compressed_index)
        raw_dict = _SafeRpaIndexUnpickler(
            io.BytesIO(raw_index), encoding="latin1"
        ).load()
    except Exception:
        return None

    if not isinstance(raw_dict, dict):
        return None

    entries: Dict[str, List[RpaEntry]] = {}
    for raw_name, raw_segments in raw_dict.items():
        decoded_name = _decode_rpa_member_name(raw_name)
        if not decoded_name or not isinstance(raw_segments, (list, tuple)):
            continue
        norm_name = _normalize_member_path(decoded_name)
        if not norm_name:
            continue
        segs: List[RpaEntry] = []
        for seg in raw_segments:
            if not isinstance(seg, (list, tuple)) or len(seg) < 2:
                continue
            real_offset = int(seg[0]) ^ key
            real_length = int(seg[1]) ^ key
            prefix_bytes = _coerce_prefix_bytes(seg[2]) if len(seg) >= 3 else b""
            segs.append(
                RpaEntry(
                    path=norm_name,
                    offset=real_offset,
                    length=real_length,
                    prefix=prefix_bytes,
                )
            )
        if segs:
            entries[norm_name] = segs

    return RpaArchive(
        path=rpa_path,
        version=magic,
        index_offset=index_offset,
        key=key,
        entries=entries,
    )


def read_rpa_member(
    rpa_path: str,
    archive: RpaArchive,
    member_path: str,
    fp: Optional[BinaryIO] = None,
) -> bytes:
    """استخراج بايتات ملف واحد من أرشيف RPA دون تعديل الملف الأصلي مع دعم مشاركة مقبض الملف."""
    norm_target = _normalize_member_path(member_path)
    segments = archive.entries.get(norm_target)
    if segments is None:
        low_target = norm_target.lower()
        for k, v in archive.entries.items():
            if k.lower() == low_target:
                segments = v
                break
    if not segments:
        raise KeyError(f"الملف غير موجود داخل أرشيف RPA: {member_path}")

    def _read_with_handle(handle: BinaryIO) -> bytes:
        chunks: List[bytes] = []
        for seg in segments:
            if seg.prefix:
                chunks.append(seg.prefix)
            read_len = max(0, seg.length - len(seg.prefix))
            if read_len > 0:
                handle.seek(seg.offset)
                chunks.append(handle.read(read_len))
        return b"".join(chunks)

    if fp is not None:
        return _read_with_handle(fp)
    with open(rpa_path, "rb") as f:
        return _read_with_handle(f)


def read_rpa_members_batch(
    rpa_path: str,
    archive: RpaArchive,
    member_paths: Sequence[str],
) -> Dict[str, bytes]:
    """قراءة دفعة ملفات من أرشيف RPA بمقبض ملف واحد مرتّب بالإزاحات تصاعدياً."""
    if not member_paths:
        return {}
    by_lower: Dict[str, List[RpaEntry]] = {
        k.lower(): v for k, v in archive.entries.items()
    }
    resolved: List[Tuple[int, str, List[RpaEntry]]] = []
    for mp in member_paths:
        norm = _normalize_member_path(mp)
        segs = archive.entries.get(norm) or by_lower.get(norm.lower())
        if not segs:
            continue
        min_off = min(s.offset for s in segs)
        resolved.append((min_off, mp, segs))

    resolved.sort(key=lambda item: item[0])
    out: Dict[str, bytes] = {}
    if not resolved:
        return out

    with open(rpa_path, "rb") as f:
        for _off, mp, segs in resolved:
            chunks: List[bytes] = []
            for seg in segs:
                if seg.prefix:
                    chunks.append(seg.prefix)
                read_len = max(0, seg.length - len(seg.prefix))
                if read_len > 0:
                    f.seek(seg.offset)
                    chunks.append(f.read(read_len))
            out[mp] = b"".join(chunks)
    return out


def list_rpa_script_members(archive: RpaArchive) -> List[str]:
    """إرجاع مسارات السكربتات (.rpyc / .rpymc / .rpy / .rpym) داخل أرشيف RPA."""
    exts = (".rpyc", ".rpymc", ".rpy", ".rpym")
    return sorted(
        path for path in archive.entries if path.lower().endswith(exts)
    )


def list_rpa_data_members(archive: RpaArchive) -> List[str]:
    """إرجاع مسارات ملفات البيانات المهيكلة (.json / .csv / .tsv / .yaml / .yml / .xml / .ini) داخل RPA."""
    exts = (".json", ".csv", ".tsv", ".yaml", ".yml", ".xml", ".ini")
    return sorted(
        path for path in archive.entries if path.lower().endswith(exts)
    )


def list_rpa_font_members(archive: RpaArchive) -> List[str]:
    """إرجاع مسارات الخطوط (.ttf / .otf / .ttc) داخل أرشيف RPA."""
    exts = (".ttf", ".otf", ".ttc")
    return sorted(
        path for path in archive.entries if path.lower().endswith(exts)
    )


def build_rpa_v3_bytes(
    files: Dict[str, bytes],
    key: int = 0xDEADBEEF,
    prefix_len: int = 0,
) -> bytes:
    """بناء بايتات أرشيف RPA-3.0 صالح لأغراض الاختبارات والتحقق."""
    header_placeholder = f"RPA-3.0 {0:016x} {key:08x}\n".encode("ascii")
    body = bytearray(header_placeholder)
    index: Dict[str, List[Tuple[int, int, bytes]]] = {}

    for raw_name, content in files.items():
        norm_name = _normalize_member_path(raw_name)
        prefix = content[:prefix_len] if prefix_len > 0 else b""
        disk_payload = content[len(prefix):]
        offset = len(body)
        total_len = len(content)
        body.extend(disk_payload)
        if prefix:
            index[norm_name] = [(offset ^ key, total_len ^ key, prefix)]
        else:
            index[norm_name] = [(offset ^ key, total_len ^ key)]  # type: ignore[list-item]

    index_offset = len(body)
    compressed_index = zlib.compress(pickle.dumps(index, protocol=2))
    body.extend(compressed_index)

    real_header = f"RPA-3.0 {index_offset:016x} {key:08x}\n".encode("ascii")
    body[: len(real_header)] = real_header
    return bytes(body)


def build_rpa_v2_bytes(files: Dict[str, bytes]) -> bytes:
    """بناء بايتات أرشيف RPA-2.0 صالح لأغراض الاختبارات والتحقق."""
    header_placeholder = f"RPA-2.0 {0:016x}\n".encode("ascii")
    body = bytearray(header_placeholder)
    index: Dict[str, List[Tuple[int, int]]] = {}

    for raw_name, content in files.items():
        norm_name = _normalize_member_path(raw_name)
        offset = len(body)
        body.extend(content)
        index[norm_name] = [(offset, len(content))]

    index_offset = len(body)
    body.extend(zlib.compress(pickle.dumps(index, protocol=2)))
    real_header = f"RPA-2.0 {index_offset:016x}\n".encode("ascii")
    body[: len(real_header)] = real_header
    return bytes(body)


def build_rpa_v1_bytes(files: Dict[str, bytes]) -> Tuple[bytes, bytes]:
    """بناء بايتات أرشيف RPA-1.0 (.rpa + .rpi) صالح لأغراض الاختبارات والتحقق."""
    body = bytearray()
    index: Dict[str, List[Tuple[int, int]]] = {}
    for raw_name, content in files.items():
        norm_name = _normalize_member_path(raw_name)
        offset = len(body)
        body.extend(content)
        index[norm_name] = [(offset, len(content))]
    rpi_bytes = zlib.compress(pickle.dumps(index, protocol=2))
    return bytes(body), rpi_bytes
