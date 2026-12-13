# -*- coding: utf-8 -*-
"""محلل وكاتب ملفات Unreal Engine Localization Resource (.locres) بمختلف إصداراتها."""

from dataclasses import dataclass, field
import os
import struct
from typing import Dict, List, Optional, Sequence, Tuple
import zlib

from core.backup import atomic_write_bytes
from formats.base import FormatHandler, ParsedDocument, PathTuple


LOCRES_MAGIC = b"\x0e\x14\x74\x75\x67\x4a\x03\xfc\x4a\x15\x90\x9d\xc3\x37\x7f\x1b"
LOCMETA_MAGIC = b"\x4f\xee\x4c\xa1\x68\x48\x55\x83\x6c\x4c\x46\xbd\x70\xda\x50\x7c"
_DOT_LOCRES_U16 = ".locres".encode("utf-16-le")
_DOT_LOCMETA_U16 = ".locmeta".encode("utf-16-le")
_EXE_CAPABILITY_CACHE: Dict[Tuple[str, int, int], Tuple[Optional[int], Optional[bool]]] = {}

VERSION_LEGACY = 0
VERSION_COMPACT = 1
VERSION_OPTIMIZED = 2
VERSION_OPTIMIZED_CITYHASH64 = 3


def detect_exe_locres_capabilities(
    exe_path: Optional[str],
) -> Tuple[Optional[int], Optional[bool]]:
    """فحص ملف التشغيل التنفيذي لمعرفة دعم .locres Compact v1+ و.locmeta (UE 4.14+ مقابل 4.0–4.13)."""
    if not exe_path or not os.path.isfile(exe_path):
        return None, None
    try:
        abs_exe = os.path.abspath(exe_path)
        st = os.stat(abs_exe)
        cache_key = (os.path.normcase(abs_exe), int(st.st_size), int(st.st_mtime_ns))
        cached = _EXE_CAPABILITY_CACHE.get(cache_key)
        if cached is not None:
            return cached

        chunk_sz = 4 * 1024 * 1024
        overlap = 64
        has_dot_locres = False
        has_locres_magic = False
        has_dot_locmeta = False
        has_locmeta_magic = False
        tail = b""

        with open(abs_exe, "rb") as f:
            while True:
                raw = f.read(chunk_sz)
                if not raw:
                    break
                buf = tail + raw
                if not has_dot_locres and _DOT_LOCRES_U16 in buf:
                    has_dot_locres = True
                if not has_locres_magic and LOCRES_MAGIC in buf:
                    has_locres_magic = True
                if not has_dot_locmeta and _DOT_LOCMETA_U16 in buf:
                    has_dot_locmeta = True
                if not has_locmeta_magic and LOCMETA_MAGIC in buf:
                    has_locmeta_magic = True
                if has_dot_locres and has_locres_magic and has_dot_locmeta and has_locmeta_magic:
                    break
                tail = raw[-overlap:] if len(raw) >= overlap else raw

        if has_dot_locres and not has_locres_magic:
            max_locres_ver: Optional[int] = VERSION_LEGACY
        else:
            max_locres_ver = None

        if has_locmeta_magic or has_dot_locmeta:
            supports_locmeta: Optional[bool] = True
        elif has_dot_locres and not has_locres_magic:
            supports_locmeta = False
        else:
            supports_locmeta = None

        result = (max_locres_ver, supports_locmeta)
        _EXE_CAPABILITY_CACHE[cache_key] = result
        return result
    except OSError:
        return None, None


@dataclass
class LocmetaData:
    """البيانات الوصفية المستخرجة من ملف Unreal .locmeta (الثقافة الأم واللغات المجمّعة)."""

    version: int
    native_culture: str
    native_locres: str
    compiled_cultures: List[str] = field(default_factory=list)


def parse_locmeta_bytes(data: bytes) -> LocmetaData:
    """تحليل بايتات ملف .locmeta لمعرفة اللغة الأم (NativeCulture) واللغات المتاحة."""
    if len(data) < 4:
        raise ValueError("ملف .locmeta قصير جداً أو تالف.")

    if len(data) >= 17 and data[:16] == LOCMETA_MAGIC:
        version = data[16]
        pos = 17
        native_culture, pos = read_fstring(data, pos)
        native_locres, pos = read_fstring(data, pos)
        compiled_cultures: List[str] = []
        if version >= 1 and pos + 4 <= len(data):
            cnt = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            for _ in range(min(cnt, 512)):
                if pos + 4 > len(data):
                    break
                c_val, pos = read_fstring(data, pos)
                if c_val:
                    compiled_cultures.append(c_val)
        return LocmetaData(
            version=version,
            native_culture=native_culture,
            native_locres=native_locres,
            compiled_cultures=compiled_cultures,
        )

    pos = 0
    native_culture, pos = read_fstring(data, pos)
    native_locres, pos = read_fstring(data, pos)
    return LocmetaData(
        version=0,
        native_culture=native_culture,
        native_locres=native_locres,
        compiled_cultures=[native_culture] if native_culture else [],
    )


def build_locmeta_bytes(
    native_culture: str,
    native_locres: str,
    compiled_cultures: Sequence[str],
    version: int = 1,
) -> bytes:
    """بناء بايتات ملف .locmeta قياسي متوافق مع UE4/UE5."""
    cultures = [c for c in compiled_cultures if c]
    if not cultures and native_culture:
        cultures = [native_culture]
    parts = [
        LOCMETA_MAGIC,
        struct.pack("<B", version),
        write_fstring(native_culture),
        write_fstring(native_locres),
    ]
    if version >= 1:
        parts.append(struct.pack("<I", len(cultures)))
        for c in cultures:
            parts.append(write_fstring(c))
    return b"".join(parts)


def read_fstring(data: bytes, offset: int) -> Tuple[str, int]:
    """قراءة سلسلة FString الثنائية (ASCII/UTF-8 أو UTF-16-LE) وإرجاع (النص, الإزاحة التالية)."""
    if offset + 4 > len(data):
        raise ValueError(f"تجاوز حدود البيانات أثناء قراءة طول FString عند {offset}")
    length = struct.unpack_from("<i", data, offset)[0]
    offset += 4
    if length == 0:
        return "", offset
    if length > 0:
        end = offset + length
        if end > len(data):
            raise ValueError(f"تجاوز حدود البيانات أثناء قراءة FString ANSI بطول {length}")
        raw = data[offset:end].rstrip(b"\x00")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("latin-1", errors="replace")
        return text, end

    char_count = -length
    byte_len = char_count * 2
    end = offset + byte_len
    if end > len(data):
        raise ValueError(f"تجاوز حدود البيانات أثناء قراءة FString UTF-16 بطول {char_count}")
    raw = data[offset:end]
    text = raw.decode("utf-16-le", errors="replace").rstrip("\x00")
    return text, end


def write_fstring(text: str) -> bytes:
    """كتابة سلسلة بصيغة FString الثنائية القياسية في Unreal Engine."""
    if not text:
        return struct.pack("<i", 0)
    if all(ord(ch) < 128 for ch in text):
        raw = text.encode("ascii") + b"\x00"
        return struct.pack("<i", len(raw)) + raw
    raw = text.encode("utf-16-le") + b"\x00\x00"
    return struct.pack("<i", -(len(raw) // 2)) + raw


@dataclass
class LocresKeyEntry:
    """مدخل نصي واحد داخل نطاق Namespace في ملف .locres."""

    key: str
    text: str
    source_hash: int = 0
    key_hash: int = 0
    string_index: int = 0


@dataclass
class LocresNamespace:
    """نطاق Namespace يضم مفاتيح الترجمة في ملف .locres."""

    name: str
    name_hash: int = 0
    entries: List[LocresKeyEntry] = field(default_factory=list)
    empty_as_null: bool = False


@dataclass
class LocresData:
    """التمثيل الكامل لملف .locres مع حفظ الإصدار والهاشات الأصلية."""

    version: int
    namespaces: List[LocresNamespace] = field(default_factory=list)


def unreal_str_crc32(text: str) -> int:
    """حساب بصمة FCrc::StrCrc32 المطابقة لمحرك Unreal Engine (4 بايت little-endian لكل محرف)."""
    if not text:
        return 0
    raw = b"".join(struct.pack("<I", ord(ch)) for ch in text)
    return zlib.crc32(raw) & 0xFFFFFFFF


def _str_crc32(text: str) -> int:
    return unreal_str_crc32(text)


_CITYHASH_K0 = 0xC3A5C85C97CB3127
_CITYHASH_K1 = 0xB492B66FBE98F273
_CITYHASH_K2 = 0x9AE16A3B2F90404F
_U64_MASK = 0xFFFFFFFFFFFFFFFF


def _u64(x: int) -> int:
    return x & _U64_MASK


def _rotr64(val: int, shift: int) -> int:
    val &= _U64_MASK
    if shift == 0:
        return val
    return ((val >> shift) | (val << (64 - shift))) & _U64_MASK


def _shift_mix(val: int) -> int:
    val &= _U64_MASK
    return (val ^ (val >> 47)) & _U64_MASK


def _fetch64(data: bytes, offset: int) -> int:
    return struct.unpack_from("<Q", data, offset)[0]


def _fetch32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def _hash_len_16(u: int, v: int, mul: int = 0x9DDFEA08EB382D69) -> int:
    a = ((u ^ v) * mul) & _U64_MASK
    a ^= (a >> 47) & _U64_MASK
    b = ((v ^ a) * mul) & _U64_MASK
    b ^= (b >> 47) & _U64_MASK
    b = (b * mul) & _U64_MASK
    return b


def _hash_len_0_to_16(data: bytes, offset: int, length: int) -> int:
    if length >= 8:
        mul = (_CITYHASH_K2 + length * 2) & _U64_MASK
        a = (_fetch64(data, offset) + _CITYHASH_K2) & _U64_MASK
        b = _fetch64(data, offset + length - 8)
        c = (_rotr64(b, 37) * mul + a) & _U64_MASK
        d = ((_rotr64(a, 25) + b) * mul) & _U64_MASK
        return _hash_len_16(c, d, mul)
    if length >= 4:
        mul = (_CITYHASH_K2 + length * 2) & _U64_MASK
        a = _fetch32(data, offset)
        return _hash_len_16((length + ((a << 3) & _U64_MASK)) & _U64_MASK, _fetch32(data, offset + length - 4), mul)
    if length > 0:
        a = data[offset]
        b = data[offset + (length >> 1)]
        c = data[offset + (length - 1)]
        y = (a + (b << 8)) & 0xFFFFFFFF
        z = (length + (c << 2)) & 0xFFFFFFFF
        return (_shift_mix((y * _CITYHASH_K2) ^ (z * _CITYHASH_K0)) * _CITYHASH_K2) & _U64_MASK
    return _CITYHASH_K2


def _hash_len_17_to_32(data: bytes, length: int) -> int:
    mul = (_CITYHASH_K2 + length * 2) & _U64_MASK
    a = (_fetch64(data, 0) * _CITYHASH_K1) & _U64_MASK
    b = _fetch64(data, 8)
    c = (_fetch64(data, length - 8) * mul) & _U64_MASK
    d = (_fetch64(data, length - 16) * _CITYHASH_K2) & _U64_MASK
    return _hash_len_16(
        (_rotr64(a + b, 43) + _rotr64(c, 30) + d) & _U64_MASK,
        (a + _rotr64((b + _CITYHASH_K2) & _U64_MASK, 18) + c) & _U64_MASK,
        mul,
    )


def _weak_hash_len_32_with_seeds(w: int, x: int, y: int, z: int, a: int, b: int) -> Tuple[int, int]:
    a = (a + w) & _U64_MASK
    b = _rotr64((b + a + z) & _U64_MASK, 21)
    c = a
    a = (a + x + y) & _U64_MASK
    b = (b + _rotr64(a, 44)) & _U64_MASK
    return (a + z) & _U64_MASK, (b + c) & _U64_MASK


def _weak_hash_len_32_bytes(data: bytes, offset: int, a: int, b: int) -> Tuple[int, int]:
    return _weak_hash_len_32_with_seeds(
        _fetch64(data, offset),
        _fetch64(data, offset + 8),
        _fetch64(data, offset + 16),
        _fetch64(data, offset + 24),
        a,
        b,
    )


def _hash_len_33_to_64(data: bytes, length: int) -> int:
    mul = (_CITYHASH_K2 + length * 2) & _U64_MASK
    a = (_fetch64(data, 0) * _CITYHASH_K2) & _U64_MASK
    b = _fetch64(data, 8)
    c = _fetch64(data, length - 24)
    d = _fetch64(data, length - 32)
    e = (_fetch64(data, 16) * _CITYHASH_K2) & _U64_MASK
    f = (_fetch64(data, 24) * 9) & _U64_MASK
    g = _fetch64(data, length - 8)
    h = (_fetch64(data, length - 16) * mul) & _U64_MASK
    u = (_rotr64(a + g, 43) + ((_rotr64(b, 30) + c) * 9)) & _U64_MASK
    v = (((a + g) ^ d) + f + 1) & _U64_MASK
    w = ((_rotr64((u + v) * mul, 32) if False else int.from_bytes(((u + v) * mul & _U64_MASK).to_bytes(8, "little"), "big")) + h) & _U64_MASK
    x = (_rotr64(e + f, 42) + c) & _U64_MASK
    y = ((int.from_bytes((((v + w) * mul) & _U64_MASK).to_bytes(8, "little"), "big") + g) * mul) & _U64_MASK
    z = (e + f + c) & _U64_MASK
    a = ((int.from_bytes((((x + z) * mul + y) & _U64_MASK).to_bytes(8, "little"), "big")) + b) & _U64_MASK
    b = (_shift_mix((((z + a) * mul + d + h) & _U64_MASK)) * mul) & _U64_MASK
    return (b + x) & _U64_MASK


def cityhash64(data: bytes) -> int:
    """تنفيذ قياسي نقي بلغة Python لخوارزمية Google CityHash64 (المعتمدة في UE4.24–UE5.6)."""
    length = len(data)
    if length <= 16:
        return _hash_len_0_to_16(data, 0, length)
    if length <= 32:
        return _hash_len_17_to_32(data, length)
    if length <= 64:
        return _hash_len_33_to_64(data, length)

    x = _fetch64(data, length - 40)
    y = (_fetch64(data, length - 16) + _fetch64(data, length - 56)) & _U64_MASK
    z = _hash_len_16(
        (_fetch64(data, length - 48) + length) & _U64_MASK,
        _fetch64(data, length - 24),
    )
    v = _weak_hash_len_32_bytes(data, length - 64, length, z)
    w = _weak_hash_len_32_bytes(data, length - 32, (y + _CITYHASH_K1) & _U64_MASK, x)
    x = ((x * _CITYHASH_K1) + _fetch64(data, 0)) & _U64_MASK

    pos = 0
    rem = (length - 1) & ~63
    while rem > 0:
        x = ((_rotr64(x + y + v[0] + _fetch64(data, pos + 8), 37)) * _CITYHASH_K1) & _U64_MASK
        y = ((_rotr64(y + v[1] + _fetch64(data, pos + 48), 42)) * _CITYHASH_K1) & _U64_MASK
        x ^= w[1]
        y = (y + v[0] + _fetch64(data, pos + 40)) & _U64_MASK
        z = ((_rotr64(z + w[0], 33)) * _CITYHASH_K1) & _U64_MASK
        v = _weak_hash_len_32_bytes(data, pos, (v[1] * _CITYHASH_K1) & _U64_MASK, (x + w[0]) & _U64_MASK)
        w = _weak_hash_len_32_bytes(data, pos + 32, (z + w[1]) & _U64_MASK, (y + _fetch64(data, pos + 16)) & _U64_MASK)
        z, x = x, z
        pos += 64
        rem -= 64

    return _hash_len_16(
        (_hash_len_16(v[0], w[0]) + (_shift_mix(y) * _CITYHASH_K1) + z) & _U64_MASK,
        (_hash_len_16(v[1], w[1]) + x) & _U64_MASK,
    )


def unreal_cityhash64_utf16_hash(text: str) -> int:
    """حساب بصمة TextKeyUtil::HashString / FTextKey في .locres v3 (CityHash64 على UTF-16LE + GetTypeHash)."""
    if not text:
        return 0
    h64 = cityhash64(text.encode("utf-16-le"))
    return ((h64 & 0xFFFFFFFF) + (((h64 >> 32) & 0xFFFFFFFF) * 23)) & 0xFFFFFFFF


def unreal_text_key_hash(text: str, version: int = VERSION_OPTIMIZED_CITYHASH64) -> int:
    """حساب بصمة المفتاح/النطاق المطابقة لإصدار .locres المحدد."""
    if not text:
        return 0
    if version >= VERSION_OPTIMIZED_CITYHASH64:
        return unreal_cityhash64_utf16_hash(text)
    if version == VERSION_OPTIMIZED:
        return unreal_str_crc32(text)
    return 0


def parse_locres_bytes(data: bytes) -> LocresData:
    """تحليل بايتات ملف .locres (Legacy v0 / Compact v1 / Optimized v2 / CityHash64 v3)."""
    if len(data) < 4:
        raise ValueError("ملف .locres قصير جداً أو تالف.")

    data_len = len(data)
    if data_len >= 25 and data[:16] == LOCRES_MAGIC:
        version = data[16]
        if version not in (VERSION_COMPACT, VERSION_OPTIMIZED, VERSION_OPTIMIZED_CITYHASH64):
            raise ValueError(f"إصدار .locres غير مدعوم: {version}")
        string_array_offset = struct.unpack_from("<q", data, 17)[0]
        localized_strings: List[str] = []
        if string_array_offset >= 0:
            if string_array_offset + 4 > data_len:
                raise ValueError("إزاحة جدول السلاسل في .locres خارج الحدود.")
            s_pos = string_array_offset
            str_count = struct.unpack_from("<I", data, s_pos)[0]
            s_pos += 4
            if str_count > data_len:
                raise ValueError(f"عدد السلاسل غير صالح في .locres: {str_count}")
            for _ in range(str_count):
                s_val, s_pos = read_fstring(data, s_pos)
                if version >= VERSION_OPTIMIZED:
                    if s_pos + 4 > data_len:
                        raise ValueError("تجاوز الحدود عند قراءة RefCount في .locres.")
                    s_pos += 4
                localized_strings.append(s_val)

        pos = 25
        if version >= VERSION_OPTIMIZED:
            if pos + 4 > data_len:
                raise ValueError("بيانات EntriesCount مفقودة في .locres.")
            pos += 4

        if pos + 4 > data_len:
            raise ValueError("بيانات NamespaceCount مفقودة في .locres.")
        ns_count = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if ns_count > data_len:
            raise ValueError(f"عدد النطاقات غير صالح في .locres: {ns_count}")

        namespaces: List[LocresNamespace] = []
        for _ in range(ns_count):
            ns_hash = 0
            if version >= VERSION_OPTIMIZED:
                if pos + 4 > data_len:
                    raise ValueError("تجاوز الحدود عند قراءة NameHash في .locres.")
                ns_hash = struct.unpack_from("<I", data, pos)[0]
                pos += 4
            if pos + 4 > data_len:
                raise ValueError("تجاوز الحدود عند قراءة طول اسم النطاق في .locres.")
            raw_ns_len = struct.unpack_from("<i", data, pos)[0]
            ns_name, pos = read_fstring(data, pos)
            empty_as_null = ns_name == "" and raw_ns_len == 1
            if pos + 4 > data_len:
                raise ValueError("تجاوز الحدود عند قراءة KeyCount في .locres.")
            key_count = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            if key_count > data_len:
                raise ValueError(f"عدد المفاتيح غير صالح في .locres: {key_count}")

            entries: List[LocresKeyEntry] = []
            for _ in range(key_count):
                key_hash = 0
                if version >= VERSION_OPTIMIZED:
                    if pos + 4 > data_len:
                        raise ValueError("تجاوز الحدود عند قراءة KeyHash في .locres.")
                    key_hash = struct.unpack_from("<I", data, pos)[0]
                    pos += 4
                key_name, pos = read_fstring(data, pos)
                if pos + 8 > data_len:
                    raise ValueError("تجاوز الحدود عند قراءة SourceHash/StringIndex في .locres.")
                source_hash, str_idx = struct.unpack_from("<Ii", data, pos)
                pos += 8
                text = localized_strings[str_idx] if 0 <= str_idx < len(localized_strings) else ""
                entries.append(
                    LocresKeyEntry(
                        key=key_name,
                        text=text,
                        source_hash=source_hash,
                        key_hash=key_hash,
                        string_index=str_idx,
                    )
                )
            namespaces.append(
                LocresNamespace(
                    name=ns_name,
                    name_hash=ns_hash,
                    entries=entries,
                    empty_as_null=empty_as_null,
                )
            )
        return LocresData(version=version, namespaces=namespaces)

    # صيغة Legacy (v0) بدون Magic GUID
    pos = 0
    if pos + 4 > data_len:
        raise ValueError("ملف .locres (Legacy) ناقص.")
    ns_count = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    if ns_count > data_len:
        raise ValueError(f"عدد النطاقات غير صالح في .locres (Legacy): {ns_count}")
    namespaces = []
    for _ in range(ns_count):
        if pos + 4 > data_len:
            raise ValueError("تجاوز الحدود عند قراءة النطاق في .locres (Legacy).")
        raw_ns_len = struct.unpack_from("<i", data, pos)[0]
        ns_name, pos = read_fstring(data, pos)
        empty_as_null = ns_name == "" and raw_ns_len == 1
        if pos + 4 > data_len:
            raise ValueError("تجاوز الحدود عند قراءة KeyCount في .locres (Legacy).")
        key_count = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        if key_count > data_len:
            raise ValueError(f"عدد المفاتيح غير صالح في .locres (Legacy): {key_count}")
        entries = []
        for _ in range(key_count):
            key_name, pos = read_fstring(data, pos)
            if pos + 4 > data_len:
                raise ValueError("تجاوز الحدود عند قراءة SourceHash في .locres (Legacy).")
            source_hash = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            text, pos = read_fstring(data, pos)
            entries.append(
                LocresKeyEntry(
                    key=key_name,
                    text=text,
                    source_hash=source_hash,
                    key_hash=0,
                    string_index=0,
                )
            )
        namespaces.append(
            LocresNamespace(
                name=ns_name,
                name_hash=0,
                entries=entries,
                empty_as_null=empty_as_null,
            )
        )
    return LocresData(version=VERSION_LEGACY, namespaces=namespaces)


def serialize_locres_bytes(
    locres: LocresData,
    replacements: Optional[Dict[PathTuple, str]] = None,
) -> bytes:
    """إعادة بناء بايتات ملف .locres مع تطبيق الترجمات وحفظ المفاتيح والهاشات الأصلية."""
    repl = replacements or {}
    version = locres.version

    if version == VERSION_LEGACY:
        chunks: List[bytes] = [struct.pack("<I", len(locres.namespaces))]
        for ns_idx, ns in enumerate(locres.namespaces):
            ns_bytes = (
                struct.pack("<i", 1) + b"\x00"
                if (ns.name == "" and ns.empty_as_null)
                else write_fstring(ns.name)
            )
            chunks.append(ns_bytes)
            chunks.append(struct.pack("<I", len(ns.entries)))
            for key_idx, entry in enumerate(ns.entries):
                final_text = repl.get((ns_idx, key_idx), entry.text)
                chunks.append(write_fstring(entry.key))
                chunks.append(struct.pack("<I", entry.source_hash))
                chunks.append(write_fstring(final_text))
        return b"".join(chunks)

    if version not in (VERSION_COMPACT, VERSION_OPTIMIZED, VERSION_OPTIMIZED_CITYHASH64):
        raise ValueError(f"إصدار .locres غير مدعوم للكتابة: {version}")

    # تجميع جدول السلاسل الفريدة وحساب RefCount بدقة دون التأثير على المفاتيح المشتركة
    string_to_idx: Dict[str, int] = {}
    unique_strings: List[str] = []
    ref_counts: List[int] = []
    resolved_indices: Dict[Tuple[int, int], int] = {}
    total_entries = 0

    for ns_idx, ns in enumerate(locres.namespaces):
        for key_idx, entry in enumerate(ns.entries):
            total_entries += 1
            if (ns_idx, key_idx) not in repl and entry.string_index < 0:
                resolved_indices[(ns_idx, key_idx)] = -1
                continue
            final_text = repl.get((ns_idx, key_idx), entry.text)
            idx = string_to_idx.get(final_text)
            if idx is None:
                idx = len(unique_strings)
                string_to_idx[final_text] = idx
                unique_strings.append(final_text)
                ref_counts.append(1)
            else:
                ref_counts[idx] += 1
            resolved_indices[(ns_idx, key_idx)] = idx

    body_chunks: List[bytes] = []
    if version >= VERSION_OPTIMIZED:
        body_chunks.append(struct.pack("<I", total_entries))
    body_chunks.append(struct.pack("<I", len(locres.namespaces)))

    for ns_idx, ns in enumerate(locres.namespaces):
        if version >= VERSION_OPTIMIZED:
            body_chunks.append(struct.pack("<I", ns.name_hash))
        ns_bytes = (
            struct.pack("<i", 1) + b"\x00"
            if (ns.name == "" and ns.empty_as_null)
            else write_fstring(ns.name)
        )
        body_chunks.append(ns_bytes)
        body_chunks.append(struct.pack("<I", len(ns.entries)))
        for key_idx, entry in enumerate(ns.entries):
            if version >= VERSION_OPTIMIZED:
                body_chunks.append(struct.pack("<I", entry.key_hash))
            body_chunks.append(write_fstring(entry.key))
            str_idx = resolved_indices[(ns_idx, key_idx)]
            body_chunks.append(struct.pack("<Ii", entry.source_hash, str_idx))

    body_bytes = b"".join(body_chunks)
    string_array_offset = 25 + len(body_bytes)

    str_chunks: List[bytes] = [struct.pack("<I", len(unique_strings))]
    for s_val, ref_cnt in zip(unique_strings, ref_counts):
        str_chunks.append(write_fstring(s_val))
        if version >= VERSION_OPTIMIZED:
            str_chunks.append(struct.pack("<i", ref_cnt))

    header = LOCRES_MAGIC + struct.pack("<Bq", version, string_array_offset)
    return header + body_bytes + b"".join(str_chunks)


def build_locres_bytes(
    items: Sequence[Tuple[str, str, str]],
    version: int = VERSION_OPTIMIZED,
    source_hashes: Optional[Sequence[int]] = None,
) -> bytes:
    """بناء بايتات ملف .locres صالح من قائمة (namespace, key, text) لأي إصدار."""
    ns_map: Dict[str, LocresNamespace] = {}
    ns_list: List[LocresNamespace] = []

    for idx, (ns_name, key_name, text) in enumerate(items):
        ns = ns_map.get(ns_name)
        if ns is None:
            ns = LocresNamespace(
                name=ns_name,
                name_hash=unreal_text_key_hash(ns_name, version),
            )
            ns_map[ns_name] = ns
            ns_list.append(ns)
        src_hash = (
            source_hashes[idx]
            if source_hashes is not None and idx < len(source_hashes)
            else unreal_str_crc32(text)
        )
        ns.entries.append(
            LocresKeyEntry(
                key=key_name,
                text=text,
                source_hash=src_hash,
                key_hash=unreal_text_key_hash(key_name, version),
            )
        )
    return serialize_locres_bytes(LocresData(version=version, namespaces=ns_list))


def convert_locres_bytes_version(data: bytes, target_version: int) -> bytes:
    """تحويل بايتات ملف .locres من إصدار إلى آخر (مثل التحويل إلى Legacy v0 لـ UE 4.0–4.13) مع التحقق."""
    lr = parse_locres_bytes(data)
    if lr.version == target_version:
        return data
    out_namespaces: List[LocresNamespace] = []
    for ns in lr.namespaces:
        out_entries = [
            LocresKeyEntry(
                key=ent.key,
                text=ent.text,
                source_hash=ent.source_hash,
                key_hash=unreal_text_key_hash(ent.key, target_version),
                string_index=0 if target_version == VERSION_LEGACY else ent.string_index,
            )
            for ent in ns.entries
        ]
        out_namespaces.append(
            LocresNamespace(
                name=ns.name,
                name_hash=unreal_text_key_hash(ns.name, target_version),
                entries=out_entries,
                empty_as_null=ns.empty_as_null,
            )
        )
    converted = serialize_locres_bytes(
        LocresData(version=target_version, namespaces=out_namespaces)
    )
    parse_locres_bytes(converted)
    return converted


def locres_to_entries(locres: LocresData) -> List[Tuple[PathTuple, str, str]]:
    """تحويل LocresData إلى قائمة عناصر ParsedDocument الموحدة."""
    entries: List[Tuple[PathTuple, str, str]] = []
    for ns_idx, ns in enumerate(locres.namespaces):
        for key_idx, entry in enumerate(ns.entries):
            flat_key = f"{ns.name}.{entry.key}" if ns.name else entry.key
            entries.append(((ns_idx, key_idx), flat_key, entry.text))
    return entries


class LocresFormatHandler(FormatHandler):
    """محلل وكاتب ملفات Unreal .locres الخارجية مع كتابة ذرية والتحقق الفوري."""

    format_names = ("locres",)

    def load(self, file_path: str) -> ParsedDocument:
        with open(file_path, "rb") as f:
            raw = f.read()
        locres = parse_locres_bytes(raw)
        return ParsedDocument(
            format_name="locres",
            raw_data=locres,
            entries=locres_to_entries(locres),
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        locres: LocresData = doc.raw_data
        updated_bytes = serialize_locres_bytes(locres, replacements)
        # التحقق الفوري من سلامة الملف الثنائي قبل الكتابة النهائية
        parse_locres_bytes(updated_bytes)

        atomic_write_bytes(file_path, updated_bytes)
