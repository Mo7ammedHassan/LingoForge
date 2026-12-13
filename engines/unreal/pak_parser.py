# -*- coding: utf-8 -*-
"""محلل وباني حزم Unreal Engine (.pak) بلغة Python خالصة (v1–v11) بدون تعديل الأصل."""

from collections import OrderedDict
from dataclasses import dataclass, field
import gzip
import hashlib
import os
import re
import struct
import tempfile
import threading
from typing import BinaryIO, Dict, Iterator, List, Optional, Sequence, Tuple
import zlib

from core.fonts import get_translator_root
from engines.unreal.aes_finder import (
    PAK_MAGIC,
    PAK_MAGIC_BYTES,
    _find_game_root_for_pak,
    aes256_ecb_decrypt,
    cache_pak_aes_key,
    collect_user_key_file_candidates,
    get_cached_container_aes_key,
    get_registered_game_aes_key,
    locate_pak_footer,
    resolve_pak_aes_key,
)
from formats.locres_handler import read_fstring, write_fstring


UTOC_MAGIC = b"-==--==--==--==-"
UASSET_MAGIC = 0x9E2A83C1
UASSET_MAGIC_BYTES = struct.pack("<I", UASSET_MAGIC)


@dataclass
class PakEntry:
    """مدخل ملف واحد داخل حزمة .pak."""

    path: str
    offset: int
    compressed_size: int
    uncompressed_size: int
    compression_method: str
    encrypted: bool = False
    compression_block_size: int = 0
    compression_blocks: List[Tuple[int, int]] = field(default_factory=list)


@dataclass
class PakInfo:
    """ترويسة وفهرس حزمة Unreal .pak."""

    container_path: str
    version: int
    mount_point: str
    index_offset: int
    index_size: int
    encrypted_index: bool = False
    has_full_dir_index: bool = True
    raw_entry_count: int = 0
    compression_methods: List[str] = field(default_factory=list)
    entries: List[PakEntry] = field(default_factory=list)
    aes_key: Optional[bytes] = None
    index_decrypted: bool = False


_PATCH_PAK_SUFFIX_RE = re.compile(r"(?:_(\d+))?_p(\d*)$", re.IGNORECASE)
_CHUNK_PAK_NUM_RE = re.compile(r"pakchunk(\d+)", re.IGNORECASE)


def pak_patch_priority(container_path: str) -> Tuple[int, int, int, str]:
    """حساب أولوية حزمة التعديل بحيث تتغلب حزم *_P.pak والتصحيحات الأعلى رقماً على الحزم الأساسية."""
    stem = os.path.splitext(os.path.basename(container_path))[0].lower()
    m = _PATCH_PAK_SUFFIX_RE.search(stem)
    if m:
        is_patch = 1
        raw_num = m.group(2) or m.group(1)
        patch_num = int(raw_num) if raw_num is not None else -1
    else:
        is_patch = 0
        patch_num = -1
    cm = _CHUNK_PAK_NUM_RE.search(stem)
    chunk_num = int(cm.group(1)) if cm else 0
    return (is_patch, patch_num, chunk_num, stem)


def normalize_mod_pak_version(base_version: Optional[int]) -> int:
    """الحفاظ على إصدار حزمة ~mods متوافقاً مع ألعاب UE4 القديمة (Pak v3) وUE4.16+ (v4) وUE4.21+ (v8)."""
    if base_version is None:
        return 8
    ver = int(base_version)
    if ver <= 3:
        return 3
    if ver < 8:
        return 4
    return 8


_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:+")


def _normalize_internal_path(mount_point: str, dir_part: str, file_part: str = "") -> str:
    """توحيد المسار الداخلي للملف داخل الحزمة بصيغة موحدة (مثل Game/Content/...)."""
    parts: List[str] = []
    for raw in (mount_point, dir_part, file_part):
        _drv, no_drv = os.path.splitdrive(str(raw or ""))
        cleaned = _DRIVE_PREFIX_RE.sub("", no_drv.replace("\\", "/")).strip("/")
        while cleaned.startswith("../"):
            cleaned = cleaned[3:]
        if cleaned and cleaned not in (".", ".."):
            parts.append(cleaned)
    joined = "/".join(parts)
    # إزالة أية أجزاء ../ متبقية أو أحرف أقراص بعد الدمج
    norm_segs: List[str] = []
    for seg in joined.split("/"):
        if not seg or seg == ".":
            continue
        if seg == "..":
            if norm_segs:
                norm_segs.pop()
            continue
        if ":" in seg:
            continue
        norm_segs.append(seg)
    return "/".join(norm_segs)


def _resolve_compression_name(
    version: int,
    method_idx: int,
    compression_methods: List[str],
) -> str:
    if method_idx == 0:
        return "None"
    if version < 8:
        if method_idx & 0x4000:
            return "Oodle"
        base_flag = method_idx & 0x0F
        legacy_map = {
            1: "Zlib",
            2: "Gzip",
            4: "Oodle",
        }
        return legacy_map.get(base_flag, f"Method_{method_idx}")
    slot = method_idx - 1
    if 0 <= slot < len(compression_methods) and compression_methods[slot]:
        return compression_methods[slot]
    return f"Method_{method_idx}"


def _read_unencoded_pak_entry(
    data: bytes,
    pos: int,
    version: int,
    compression_methods: List[str],
    has_relative_blocks: bool = True,
) -> Tuple[dict, int]:
    """قراءة سجل FPakEntry غير مُرمّز من الفهرس أو من الترويسة المحلية قبل البيانات."""
    offset, comp_size, uncomp_size, method_idx = struct.unpack_from("<qqqI", data, pos)
    pos += 28
    if version <= 1:
        pos += 8  # Timestamp
    pos += 20  # SHA-1 Hash

    blocks: List[Tuple[int, int]] = []
    if version >= 3 and method_idx != 0:
        block_count = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        for _ in range(block_count):
            b_start, b_end = struct.unpack_from("<qq", data, pos)
            pos += 16
            blocks.append((b_start, b_end))

    flags = data[pos]
    pos += 1
    block_size = struct.unpack_from("<I", data, pos)[0]
    pos += 4

    encrypted = bool(flags & 0x01)
    comp_name = _resolve_compression_name(version, method_idx, compression_methods)
    return {
        "offset": offset,
        "compressed_size": comp_size,
        "uncompressed_size": uncomp_size,
        "compression_method": comp_name,
        "encrypted": encrypted,
        "compression_block_size": block_size,
        "compression_blocks": blocks,
        "relative_blocks": has_relative_blocks,
    }, pos


def _locate_pak_footer(file_size: int, tail: bytes) -> Optional[Tuple[int, int]]:
    """تحديد موقع Magic في ذيل ملف .pak وحساب الإزاحة داخل tail."""
    return locate_pak_footer(file_size, tail)


def read_pak_footer_layout(pak_path: str) -> Optional[Tuple[int, int]]:
    """قراءة (رقم_إصدار_pak, عدد_خانات_طرق_الضغط) من الترويسة الخلفية لدعم v8A (4 خانات) وv8B (5 خانات)."""
    if not os.path.isfile(pak_path):
        return None
    try:
        file_size = os.path.getsize(pak_path)
        if file_size < 44:
            return None
        with open(pak_path, "rb") as f:
            tail_len = min(512, file_size)
            f.seek(file_size - tail_len)
            tail = f.read(tail_len)
        located = locate_pak_footer(file_size, tail)
        if located is None:
            return None
        magic_pos, version = located
        magic_from_end = len(tail) - magic_pos
        comp_slots = 4 if (version == 8 and magic_from_end == 172) else 5
        return version, comp_slots
    except OSError:
        return None


def read_pak_footer_version(pak_path: str) -> Optional[int]:
    """قراءة رقم إصدار حزمة .pak من الترويسة الخلفية فقط دون تحليل الفهرس."""
    layout = read_pak_footer_layout(pak_path)
    return layout[0] if layout is not None else None


def parse_pak_header_and_entries(
    pak_path: str,
    aes_key: Optional[bytes] = None,
    auto_resolve_key: bool = True,
    exe_path: Optional[str] = None,
) -> Optional[PakInfo]:
    """قراءة ترويسة وفهرس حزمة .pak (الإصدارات 1 إلى 11) مع فك تشفير AES التلقائي عند الحاجة."""
    if not os.path.isfile(pak_path):
        return None
    try:
        file_size = os.path.getsize(pak_path)
    except OSError:
        return None
    if file_size < 44:
        return None

    try:
        with open(pak_path, "rb") as f:
            tail_len = min(512, file_size)
            f.seek(file_size - tail_len)
            tail = f.read(tail_len)
            located = locate_pak_footer(file_size, tail)
            if located is None:
                return None
            magic_pos, version = located
            _, _, index_offset, index_size = struct.unpack_from("<IIqq", tail, magic_pos)

            encrypted_index = False
            if version >= 4 and magic_pos >= 1:
                encrypted_index = tail[magic_pos - 1] != 0

            compression_methods: List[str] = []
            if version >= 8:
                methods_start = magic_pos + (45 if version == 9 else 44)
                slot_pos = methods_start
                while slot_pos + 32 <= len(tail):
                    slot_raw = tail[slot_pos : slot_pos + 32]
                    name = slot_raw.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
                    compression_methods.append(name)
                    slot_pos += 32

            resolved_key: Optional[bytes] = None
            if aes_key is not None and len(aes_key) == 32:
                resolved_key = bytes(aes_key)
                cache_pak_aes_key(pak_path, resolved_key)
            elif auto_resolve_key:
                resolved_key = (
                    get_cached_container_aes_key(pak_path)
                    or get_registered_game_aes_key(_find_game_root_for_pak(pak_path))
                )
                if resolved_key is None and encrypted_index:
                    resolved_key = resolve_pak_aes_key(pak_path, exe_path=exe_path)

            if encrypted_index and resolved_key is None:
                return PakInfo(
                    container_path=pak_path,
                    version=version,
                    mount_point="",
                    index_offset=index_offset,
                    index_size=index_size,
                    encrypted_index=True,
                    compression_methods=compression_methods,
                    entries=[],
                    aes_key=None,
                    index_decrypted=False,
                )

            f.seek(index_offset)
            idx_bytes = f.read(index_size)
            if len(idx_bytes) < index_size:
                return None

            index_decrypted = False
            if encrypted_index:
                if resolved_key is None or len(idx_bytes) % 16 != 0:
                    return PakInfo(
                        container_path=pak_path,
                        version=version,
                        mount_point="",
                        index_offset=index_offset,
                        index_size=index_size,
                        encrypted_index=True,
                        compression_methods=compression_methods,
                        entries=[],
                        aes_key=None,
                        index_decrypted=False,
                    )
                try:
                    idx_bytes = aes256_ecb_decrypt(idx_bytes, resolved_key)
                    mount_point, pos = read_fstring(idx_bytes, 0)
                    entry_count = struct.unpack_from("<i", idx_bytes, pos)[0]
                    pos += 4
                    if not (0 <= entry_count <= 5_000_000):
                        raise ValueError("Invalid decrypted entry count")
                    index_decrypted = True
                    cache_pak_aes_key(pak_path, resolved_key)
                except Exception:
                    return PakInfo(
                        container_path=pak_path,
                        version=version,
                        mount_point="",
                        index_offset=index_offset,
                        index_size=index_size,
                        encrypted_index=True,
                        compression_methods=compression_methods,
                        entries=[],
                        aes_key=None,
                        index_decrypted=False,
                    )
            else:
                mount_point, pos = read_fstring(idx_bytes, 0)
                entry_count = struct.unpack_from("<i", idx_bytes, pos)[0]
                pos += 4

            has_full_dir_index_flag = True
            entries: List[PakEntry] = []
            if version < 10:
                for _ in range(max(0, entry_count)):
                    rel_name, pos = read_fstring(idx_bytes, pos)
                    meta, pos = _read_unencoded_pak_entry(
                        idx_bytes, pos, version, compression_methods
                    )
                    full_internal = _normalize_internal_path(mount_point, rel_name)
                    entries.append(
                        PakEntry(
                            path=full_internal,
                            offset=meta["offset"],
                            compressed_size=meta["compressed_size"],
                            uncompressed_size=meta["uncompressed_size"],
                            compression_method=meta["compression_method"],
                            encrypted=meta["encrypted"],
                            compression_block_size=meta["compression_block_size"],
                            compression_blocks=meta["compression_blocks"],
                        )
                    )
            else:
                # الإصدارات v10/v11 (PathHashIndex + FullDirectoryIndex + EncodedPakEntries)
                pos += 8  # PathHashSeed
                has_path_hash_index = struct.unpack_from("<i", idx_bytes, pos)[0]
                pos += 4
                if has_path_hash_index:
                    pos += 8 + 8 + 20  # Offset + Size + SHA1

                has_full_dir_index = struct.unpack_from("<i", idx_bytes, pos)[0]
                has_full_dir_index_flag = bool(has_full_dir_index)
                pos += 4
                full_dir_offset = 0
                full_dir_size = 0
                if has_full_dir_index:
                    full_dir_offset, full_dir_size = struct.unpack_from("<qq", idx_bytes, pos)
                    pos += 16 + 20  # Offset + Size + SHA1

                encoded_size = struct.unpack_from("<i", idx_bytes, pos)[0]
                pos += 4
                encoded_bytes = idx_bytes[pos : pos + max(0, encoded_size)]
                pos += max(0, encoded_size)

                non_encoded_entries: List[dict] = []
                if pos + 4 <= len(idx_bytes):
                    non_enc_count = struct.unpack_from("<i", idx_bytes, pos)[0]
                    pos += 4
                    for _ in range(max(0, non_enc_count)):
                        meta, pos = _read_unencoded_pak_entry(
                            idx_bytes, pos, version, compression_methods
                        )
                        non_encoded_entries.append(meta)

                if has_full_dir_index and full_dir_offset > 0 and full_dir_size > 0:
                    f.seek(full_dir_offset)
                    dir_bytes = f.read(full_dir_size)
                    if encrypted_index:
                        if resolved_key is None or len(dir_bytes) % 16 != 0:
                            return PakInfo(
                                container_path=pak_path,
                                version=version,
                                mount_point="",
                                index_offset=index_offset,
                                index_size=index_size,
                                encrypted_index=True,
                                compression_methods=compression_methods,
                                entries=[],
                                aes_key=None,
                                index_decrypted=False,
                            )
                        dir_bytes = aes256_ecb_decrypt(dir_bytes, resolved_key)
                    dir_count = struct.unpack_from("<I", dir_bytes, 0)[0]
                    dpos = 4
                    for _ in range(dir_count):
                        dir_name, dpos = read_fstring(dir_bytes, dpos)
                        file_count = struct.unpack_from("<I", dir_bytes, dpos)[0]
                        dpos += 4
                        for _ in range(file_count):
                            file_name, dpos = read_fstring(dir_bytes, dpos)
                            entry_loc = struct.unpack_from("<i", dir_bytes, dpos)[0]
                            dpos += 4
                            full_internal = _normalize_internal_path(
                                mount_point, dir_name, file_name
                            )
                            if entry_loc >= 0:
                                meta = _decode_pak_entry_location(
                                    encoded_bytes,
                                    entry_loc,
                                    version,
                                    compression_methods,
                                )
                            else:
                                fallback_idx = -(entry_loc + 1)
                                if 0 <= fallback_idx < len(non_encoded_entries):
                                    meta = non_encoded_entries[fallback_idx]
                                else:
                                    continue
                            entries.append(
                                PakEntry(
                                    path=full_internal,
                                    offset=meta["offset"],
                                    compressed_size=meta["compressed_size"],
                                    uncompressed_size=meta["uncompressed_size"],
                                    compression_method=meta["compression_method"],
                                    encrypted=meta["encrypted"],
                                    compression_block_size=meta["compression_block_size"],
                                    compression_blocks=meta.get("compression_blocks", []),
                                )
                            )

            if resolved_key is None and auto_resolve_key and any(e.encrypted for e in entries):
                enc_samples = sorted(
                    (e for e in entries if e.encrypted and e.uncompressed_size >= 0),
                    key=lambda e: (1 if e.compression_method else 0, e.compressed_size),
                )
                probe_entry = enc_samples[0] if enc_samples else None
                for cand_k in collect_user_key_file_candidates(pak_path):
                    if probe_entry is not None:
                        probe_pak = PakInfo(
                            container_path=pak_path,
                            version=version,
                            mount_point=mount_point,
                            index_offset=index_offset,
                            index_size=index_size,
                            encrypted_index=encrypted_index,
                            has_full_dir_index=has_full_dir_index_flag,
                            raw_entry_count=max(0, entry_count),
                            compression_methods=compression_methods,
                            entries=entries,
                            aes_key=cand_k,
                            index_decrypted=index_decrypted,
                        )
                        if read_pak_entry_bytes(probe_pak, probe_entry, file_obj=f) is None:
                            continue
                    resolved_key = cand_k
                    cache_pak_aes_key(pak_path, resolved_key)
                    break

            return PakInfo(
                container_path=pak_path,
                version=version,
                mount_point=mount_point,
                index_offset=index_offset,
                index_size=index_size,
                encrypted_index=encrypted_index,
                has_full_dir_index=has_full_dir_index_flag,
                raw_entry_count=max(0, entry_count),
                compression_methods=compression_methods,
                entries=entries,
                aes_key=resolved_key,
                index_decrypted=index_decrypted,
            )
    except Exception:
        return None


def _decode_pak_entry_location(
    encoded: bytes,
    offset_in_encoded: int,
    version: int,
    compression_methods: List[str],
) -> dict:
    """فك ترميز سجل FPakEntry مضغوط البتات (v10/v11)."""
    flags = struct.unpack_from("<I", encoded, offset_in_encoded)[0]
    epos = offset_in_encoded + 4

    is_offset_32 = bool(flags & (1 << 31))
    is_uncomp_32 = bool(flags & (1 << 30))
    is_size_32 = bool(flags & (1 << 29))
    comp_method_idx = (flags >> 23) & 0x3F
    encrypted = bool(flags & (1 << 22))
    block_count = (flags >> 6) & 0xFFFF
    block_size_bits = flags & 0x3F
    if block_size_bits == 0x3F:
        block_size = struct.unpack_from("<I", encoded, epos)[0]
        epos += 4
    else:
        block_size = block_size_bits << 11

    if is_offset_32:
        data_offset = struct.unpack_from("<I", encoded, epos)[0]
        epos += 4
    else:
        data_offset = struct.unpack_from("<q", encoded, epos)[0]
        epos += 8

    if is_uncomp_32:
        uncomp_size = struct.unpack_from("<I", encoded, epos)[0]
        epos += 4
    else:
        uncomp_size = struct.unpack_from("<q", encoded, epos)[0]
        epos += 8

    if comp_method_idx != 0:
        if is_size_32:
            comp_size = struct.unpack_from("<I", encoded, epos)[0]
            epos += 4
        else:
            comp_size = struct.unpack_from("<q", encoded, epos)[0]
            epos += 8
    else:
        comp_size = uncomp_size

    if block_count == 1 and block_size == 0:
        block_size = uncomp_size

    return {
        "offset": data_offset,
        "compressed_size": comp_size,
        "uncompressed_size": uncomp_size,
        "compression_method": _resolve_compression_name(
            version, comp_method_idx, compression_methods
        ),
        "encrypted": encrypted,
        "compression_block_size": block_size,
        "compression_blocks": [],
    }


_OODLE_DLL_CACHE_LOCK = threading.Lock()
_OODLE_DLL_CACHE: Dict[str, Optional[object]] = {}
_OODLE_PATH_CACHE_LOCK = threading.Lock()
_OODLE_PATH_CACHE: "OrderedDict[Tuple[str, int], Optional[str]]" = OrderedDict()
_OODLE_PATH_CACHE_MAX = 64
_OOZ_MODULE_UNSET = object()
_OOZ_MODULE: object = _OOZ_MODULE_UNSET
_OODLE_VER_RE = re.compile(r"oo2core_(\d+)", re.IGNORECASE)
_TRUSTED_OFFICIAL_OODLE_SHA256 = frozenset({
    # Official RAD Game Tools Oodle 2.4 (oo2core_4_win64.dll, 883,712 bytes, UE4.10-4.13)
    "a4d369eb21d486b381b93617f5a5499b7db878e52e50b06eae63ee5893facb7a",
})
_ZSTD_DLL_CACHE_LOCK = threading.Lock()
_ZSTD_DLL_CACHE: Dict[str, Optional[object]] = {}
_ZSTD_MODULE_UNSET = object()
_ZSTD_MODULE: object = _ZSTD_MODULE_UNSET


def _get_ooz_module():
    """تحميل وحدة ooz (pyooz) بشكل كسول لفك ضغط Oodle دون الحاجة لـ oo2core_*.dll."""
    global _OOZ_MODULE
    if _OOZ_MODULE is _OOZ_MODULE_UNSET:
        try:
            import ooz  # type: ignore[import-not-found]

            _OOZ_MODULE = ooz if hasattr(ooz, "decompress") else None
        except Exception:
            _OOZ_MODULE = None
    return _OOZ_MODULE


def _try_pyooz_decompress(chunk: bytes, expected_size: int) -> Optional[bytes]:
    """فك ضغط كتلة Oodle عبر pyooz (Kraken / Mermaid / Selkie / Leviathan / Bitknit / LZNA)."""
    if expected_size <= 0 or not chunk:
        return None
    ooz_mod = _get_ooz_module()
    if ooz_mod is None:
        return None
    try:
        res = ooz_mod.decompress(chunk, expected_size)
        if isinstance(res, (bytes, bytearray)) and len(res) == expected_size:
            return bytes(res)
    except Exception:
        return None
    return None


def is_oodle_available(container_path: str = "") -> bool:
    """التحقق من توفر فك ضغط Oodle عبر oo2core_*.dll أو وحدة pyooz المدمجة."""
    if container_path and _find_oodle_dll(container_path) is not None:
        return True
    return _get_ooz_module() is not None


def _is_verified_official_oodle_dll(dll_path: str) -> bool:
    """التحقق من بصمة SHA-256 لمكتبة oo2core_*.dll الرسمية الموثوقة قبل تحميلها من مجلد لعبة."""
    try:
        if not os.path.isfile(dll_path):
            return False
        size = os.path.getsize(dll_path)
        if not (100_000 <= size <= 32_000_000):
            return False
        h = hashlib.sha256()
        with open(dll_path, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest().lower() in _TRUSTED_OFFICIAL_OODLE_SHA256
    except OSError:
        return False


def _find_oodle_dll(pak_path: str, allow_game_dir: Optional[bool] = None) -> Optional[str]:
    """البحث عن مكتبة oo2core_*_win64.dll في مجلدات الأداة الموثوقة أو النسخ الرسمية المعتمدة ببصمة SHA-256."""
    if allow_game_dir is None:
        allow_game = os.environ.get("LINGOFORGE_ALLOW_GAME_OODLE_DLL", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
    else:
        allow_game = bool(allow_game_dir)
    if pak_path:
        pak_dir = os.path.normcase(os.path.dirname(os.path.abspath(pak_path)))
        try:
            dir_mtime_ns = os.stat(pak_dir).st_mtime_ns
        except OSError:
            dir_mtime_ns = 0
    else:
        pak_dir = ""
        dir_mtime_ns = 0

    translator_root = get_translator_root()
    oodle_dir = os.path.join(translator_root, "assets", "oodle")
    tools_dir = os.path.join(translator_root, "tools")

    def _safe_dir_mtime(p: str) -> int:
        try:
            return os.stat(p).st_mtime_ns
        except OSError:
            return 0

    cache_key = (
        pak_dir,
        dir_mtime_ns,
        allow_game,
        _safe_dir_mtime(oodle_dir),
        _safe_dir_mtime(tools_dir),
    )
    with _OODLE_PATH_CACHE_LOCK:
        if cache_key in _OODLE_PATH_CACHE:
            _OODLE_PATH_CACHE.move_to_end(cache_key)
            return _OODLE_PATH_CACHE[cache_key]

    def _store_oodle_cache(res: Optional[str]) -> Optional[str]:
        with _OODLE_PATH_CACHE_LOCK:
            _OODLE_PATH_CACHE[cache_key] = res
            _OODLE_PATH_CACHE.move_to_end(cache_key)
            while len(_OODLE_PATH_CACHE) > _OODLE_PATH_CACHE_MAX:
                _OODLE_PATH_CACHE.popitem(last=False)
        return res

    is_64 = struct.calcsize("P") == 8
    arch_tok = "win64" if is_64 else "win32"
    arch_dir = "Win64" if is_64 else "Win32"

    seen_dirs: set = set()
    trusted_probe_dirs: List[str] = []
    game_probe_dirs: List[str] = []

    def _add_probe(p: str, target: List[str]) -> None:
        norm = os.path.normcase(os.path.abspath(p))
        if norm not in seen_dirs and os.path.isdir(p):
            seen_dirs.add(norm)
            target.append(p)

    _add_probe(oodle_dir, trusted_probe_dirs)
    _add_probe(tools_dir, trusted_probe_dirs)

    if pak_path:
        cur = os.path.dirname(os.path.abspath(pak_path))
        roots: List[str] = []
        for _ in range(5):
            roots.append(cur)
            parent = os.path.dirname(cur)
            if not parent or parent == cur:
                break
            cur = parent

        temp_norm = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
        for idx, root in reversed(list(enumerate(roots))):
            for rel_dir in (
                "",
                os.path.join("Engine", "Binaries", "ThirdParty", "Oodle", arch_dir),
                os.path.join("Engine", "Binaries", arch_dir),
            ):
                _add_probe(os.path.join(root, rel_dir) if rel_dir else root, game_probe_dirs)
            norm_root = os.path.normcase(os.path.abspath(root))
            is_drive_root = os.path.dirname(norm_root) == norm_root
            looks_like_game_root = os.path.isdir(os.path.join(root, "Engine")) or idx <= 3
            if looks_like_game_root and not is_drive_root and norm_root != temp_norm:
                try:
                    for sub in sorted(os.listdir(root)):
                        if sub.lower() in (".arabic_translator", ".git", "__pycache__", "saved", "intermediate"):
                            continue
                        sub_path = os.path.join(root, sub)
                        if os.path.isdir(sub_path):
                            _add_probe(os.path.join(sub_path, "Binaries", arch_dir), game_probe_dirs)
                except OSError:
                    pass

    def _oodle_ver_key(fname: str) -> Tuple[int, str]:
        m = _OODLE_VER_RE.search(fname)
        return (int(m.group(1)) if m else 0, fname.lower())

    def _iter_dir_candidates(dirs: Sequence[str]) -> Iterator[str]:
        for probe in dirs:
            try:
                matches = [
                    fname
                    for fname in os.listdir(probe)
                    if fname.lower().startswith("oo2core_")
                    and fname.lower().endswith(".dll")
                    and arch_tok in fname.lower()
                ]
                matches.sort(key=_oodle_ver_key, reverse=True)
                for fname in matches:
                    yield os.path.join(probe, fname)
            except OSError:
                continue

    for cand in _iter_dir_candidates(trusted_probe_dirs):
        return _store_oodle_cache(cand)

    for cand in _iter_dir_candidates(game_probe_dirs):
        if allow_game or _is_verified_official_oodle_dll(cand):
            return _store_oodle_cache(cand)

    return _store_oodle_cache(None)


_MAX_PAK_DECOMPRESSED_CHUNK_BYTES = 256 * 1024 * 1024


def _try_oodle_decompress(chunk: bytes, expected_size: int, pak_path: str = "") -> Optional[bytes]:
    """فك ضغط كتلة Oodle عبر oo2core_*.dll أولاً ثم التراجع إلى pyooz (ooz)."""
    if expected_size <= 0 or expected_size > _MAX_PAK_DECOMPRESSED_CHUNK_BYTES or not chunk:
        return None
    dll_path = _find_oodle_dll(pak_path) if pak_path else None
    if dll_path:
        try:
            import ctypes

            with _OODLE_DLL_CACHE_LOCK:
                fn = _OODLE_DLL_CACHE.get(dll_path)
                if dll_path not in _OODLE_DLL_CACHE:
                    lib = ctypes.WinDLL(dll_path)
                    fn = lib.OodleLZ_Decompress
                    fn.argtypes = [
                        ctypes.c_void_p, ctypes.c_ssize_t,
                        ctypes.c_void_p, ctypes.c_ssize_t,
                        ctypes.c_int, ctypes.c_int, ctypes.c_int,
                        ctypes.c_void_p, ctypes.c_ssize_t,
                        ctypes.c_void_p, ctypes.c_void_p,
                        ctypes.c_void_p, ctypes.c_ssize_t,
                        ctypes.c_int,
                    ]
                    fn.restype = ctypes.c_ssize_t
                    _OODLE_DLL_CACHE[dll_path] = fn
            if fn is not None:
                src_buf = ctypes.create_string_buffer(chunk)
                dst_buf = ctypes.create_string_buffer(expected_size)
                decoded_len = fn(
                    src_buf, len(chunk),
                    dst_buf, expected_size,
                    1, 0, 0,
                    None, 0,
                    None, None,
                    None, 0,
                    0,
                )
                if decoded_len == expected_size:
                    return dst_buf.raw
        except Exception:
            pass
    return _try_pyooz_decompress(chunk, expected_size)


def _get_zstd_module():
    """اكتشاف وحدة Zstandard المتوفرة إن وُجدت (Python 3.14 compression.zstd أو zstandard أو pyzstd)."""
    global _ZSTD_MODULE
    if _ZSTD_MODULE is _ZSTD_MODULE_UNSET:
        mod = None
        for mod_name in ("compression.zstd", "zstandard", "pyzstd"):
            try:
                mod = __import__(mod_name, fromlist=["decompress"])
                break
            except Exception:
                mod = None
        _ZSTD_MODULE = mod
    return _ZSTD_MODULE


def _try_zstd_decompress(chunk: bytes, expected_size: int, pak_path: str = "") -> Optional[bytes]:
    """فك ضغط كتلة Zstd عبر وحدة Python المتوفرة أو مكتبة libzstd.dll/zstd.dll إن وُجدت."""
    if expected_size <= 0 or expected_size > _MAX_PAK_DECOMPRESSED_CHUNK_BYTES or not chunk:
        return None
    max_cap = min(_MAX_PAK_DECOMPRESSED_CHUNK_BYTES, expected_size + 4096)
    zmod = _get_zstd_module()
    if zmod is not None:
        try:
            if hasattr(zmod, "ZstdDecompressor"):
                dec = zmod.ZstdDecompressor()
                try:
                    out = dec.decompress(chunk, max_output_size=max_cap)
                except TypeError:
                    try:
                        out = dec.decompress(chunk, max_length=max_cap + 1)
                    except TypeError:
                        out = dec.decompress(chunk)
                if len(out) > max_cap:
                    return None
                return bytes(out)
            if hasattr(zmod, "decompress"):
                try:
                    out = zmod.decompress(chunk, max_output_size=max_cap)
                except TypeError:
                    try:
                        out = zmod.decompress(chunk, max_length=max_cap + 1)
                    except TypeError:
                        out = zmod.decompress(chunk)
                if len(out) > max_cap:
                    return None
                return bytes(out)
        except Exception:
            pass

    # البحث عن zstd.dll / libzstd.dll في مجلدات الأداة الموثوقة فقط (دون تحميل أي DLL من مجلد اللعبة غير الموثوق)
    translator_root = get_translator_root()
    probe_dirs: List[str] = [
        os.path.join(translator_root, "assets", "zstd"),
        os.path.join(translator_root, "tools"),
        r"C:\Program Files\Git\mingw64\bin",
    ]
    for pd in probe_dirs:
        if not os.path.isdir(pd):
            continue
        for dll_name in ("libzstd.dll", "zstd.dll"):
            dll_path = os.path.join(pd, dll_name)
            if not os.path.isfile(dll_path):
                continue
            try:
                import ctypes

                with _ZSTD_DLL_CACHE_LOCK:
                    pair = _ZSTD_DLL_CACHE.get(dll_path)
                    if dll_path not in _ZSTD_DLL_CACHE:
                        lib = ctypes.CDLL(dll_path)
                        d_fn = lib.ZSTD_decompress
                        d_fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
                        d_fn.restype = ctypes.c_size_t
                        err_fn = lib.ZSTD_isError
                        err_fn.argtypes = [ctypes.c_size_t]
                        err_fn.restype = ctypes.c_uint
                        pair = (d_fn, err_fn)
                        _ZSTD_DLL_CACHE[dll_path] = pair
                if pair is not None:
                    d_fn, err_fn = pair  # type: ignore[misc]
                    src_buf = ctypes.create_string_buffer(chunk)
                    dst_buf = ctypes.create_string_buffer(expected_size)
                    res_sz = d_fn(dst_buf, expected_size, src_buf, len(chunk))
                    if not err_fn(res_sz):
                        return dst_buf.raw[:res_sz]
            except Exception:
                continue
    return None


def _decompress_zlib_bounded(
    chunk: bytes, wbits: int, max_bytes: int
) -> Optional[bytes]:
    """فك ضغط zlib/gzip على شرائح مع حد صارم للحجم الناتج لمنع قنابل فك الضغط."""
    if max_bytes <= 0:
        return None
    try:
        decomp = zlib.decompressobj(wbits)
        parts: List[bytes] = []
        total = 0
        step = 65536
        for pos in range(0, len(chunk), step):
            piece = decomp.decompress(chunk[pos : pos + step], max_bytes - total + 1)
            total += len(piece)
            if total > max_bytes:
                return None
            if piece:
                parts.append(piece)
        tail = decomp.flush(max_bytes - total + 1)
        total += len(tail)
        if total > max_bytes:
            return None
        if tail:
            parts.append(tail)
        return b"".join(parts)
    except zlib.error:
        return None


def _decompress_chunk(
    chunk: bytes,
    method: str,
    expected_size: int,
    pak_path: str = "",
) -> Optional[bytes]:
    """فك ضغط كتلة بيانات من .pak حسب الخوارزمية مع حماية سقف الذاكرة."""
    low = (method or "").strip().lower()
    if low in ("", "none"):
        return chunk
    if expected_size < 0 or expected_size > _MAX_PAK_DECOMPRESSED_CHUNK_BYTES:
        return None
    max_out = (
        min(int(expected_size) + 4096, _MAX_PAK_DECOMPRESSED_CHUNK_BYTES)
        if expected_size > 0
        else _MAX_PAK_DECOMPRESSED_CHUNK_BYTES
    )
    if low == "zlib":
        return _decompress_zlib_bounded(chunk, zlib.MAX_WBITS, max_out)
    if low == "gzip":
        return _decompress_zlib_bounded(chunk, 16 + zlib.MAX_WBITS, max_out)
    if low == "lz4":
        if expected_size <= 0:
            return None
        try:
            from engines.unity.assets_extractor import lz4_decompress_block

            return lz4_decompress_block(chunk, expected_size)
        except Exception:
            return None
    if low == "oodle":
        return _try_oodle_decompress(chunk, expected_size, pak_path)
    if low == "zstd":
        return _try_zstd_decompress(chunk, expected_size, pak_path)
    return None


def _align16(n: int) -> int:
    return ((n + 15) // 16) * 16


def _parse_local_pak_entry_header(
    pak: PakInfo, entry: PakEntry, f: BinaryIO
) -> Optional[Tuple[dict, int, str, bool]]:
    """قراءة الترويسة المحلية لمدخل داخل ملف .pak مفتوح."""
    f.seek(entry.offset)
    header_buf = f.read(128)
    fixed_len = 28 + (8 if pak.version <= 1 else 0) + 20
    if len(header_buf) < fixed_len + 5:
        return None
    method_idx = struct.unpack_from("<I", header_buf, 24)[0]
    if pak.version >= 3 and method_idx != 0:
        block_count = struct.unpack_from("<I", header_buf, fixed_len)[0]
        if block_count > 1_000_000:
            return None
        needed = fixed_len + 4 + block_count * 16 + 5
        if needed > len(header_buf):
            header_buf += f.read(needed - len(header_buf))
        if len(header_buf) < needed:
            return None

    local_meta, local_header_len = _read_unencoded_pak_entry(
        header_buf, 0, pak.version, pak.compression_methods
    )
    method = local_meta["compression_method"] or entry.compression_method
    is_encrypted = bool(local_meta["encrypted"] or entry.encrypted)
    if is_encrypted and not pak.aes_key:
        return None
    return local_meta, local_header_len, method, is_encrypted


def _read_pak_entry_from_handle(
    pak: PakInfo,
    entry: PakEntry,
    f: BinaryIO,
    max_bytes: Optional[int] = None,
) -> Optional[bytes]:
    parsed_hdr = _parse_local_pak_entry_header(pak, entry, f)
    if parsed_hdr is None:
        return None
    local_meta, local_header_len, method, is_encrypted = parsed_hdr

    target_size = (
        min(entry.uncompressed_size, int(max_bytes))
        if (max_bytes is not None and max_bytes > 0)
        else entry.uncompressed_size
    )
    low_method = method.strip().lower()
    if low_method in ("", "none"):
        f.seek(entry.offset + local_header_len)
        read_len = _align16(target_size) if is_encrypted else target_size
        raw = f.read(read_len)
        if is_encrypted:
            if len(raw) < read_len:
                return None
            raw = aes256_ecb_decrypt(raw, pak.aes_key)  # type: ignore[arg-type]
        return raw[:target_size]

    blocks = local_meta["compression_blocks"] or entry.compression_blocks
    if not blocks:
        f.seek(entry.offset + local_header_len)
        raw_len = entry.compressed_size
        read_len = _align16(raw_len) if is_encrypted else raw_len
        compressed_blob = f.read(read_len)
        if is_encrypted:
            if len(compressed_blob) < read_len:
                return None
            compressed_blob = aes256_ecb_decrypt(compressed_blob, pak.aes_key)[:raw_len]  # type: ignore[arg-type]
        res = _decompress_chunk(
            compressed_blob, method, entry.uncompressed_size, pak.container_path
        )
        return res[:target_size] if res is not None else None

    out_chunks: List[bytes] = []
    remaining = entry.uncompressed_size
    collected = 0
    block_cap = local_meta["compression_block_size"] or entry.compression_block_size or remaining
    for b_start, b_end in blocks:
        if remaining <= 0 or collected >= target_size:
            break
        abs_start = (entry.offset + b_start) if pak.version >= 5 else b_start
        abs_end = (entry.offset + b_end) if pak.version >= 5 else b_end
        raw_len = max(0, abs_end - abs_start)
        read_len = _align16(raw_len) if is_encrypted else raw_len
        f.seek(abs_start)
        raw_block = f.read(read_len)
        if is_encrypted:
            if len(raw_block) < read_len:
                return None
            raw_block = aes256_ecb_decrypt(raw_block, pak.aes_key)[:raw_len]  # type: ignore[arg-type]
        expected = min(block_cap, remaining) if block_cap > 0 else remaining
        dec = _decompress_chunk(raw_block, method, expected, pak.container_path)
        if dec is None:
            return None
        out_chunks.append(dec)
        collected += len(dec)
        remaining = max(0, remaining - len(dec))
    return b"".join(out_chunks)[:target_size]


def _iter_pak_entry_chunks_from_handle(
    pak: PakInfo,
    entry: PakEntry,
    f: BinaryIO,
    chunk_bytes: int,
    overlap_bytes: int,
) -> Iterator[bytes]:
    parsed_hdr = _parse_local_pak_entry_header(pak, entry, f)
    if parsed_hdr is None:
        return
    local_meta, local_header_len, method, is_encrypted = parsed_hdr

    chunk_sz = max(64, int(chunk_bytes))
    ov_sz = max(0, min(int(overlap_bytes), chunk_sz // 2))
    low_method = method.strip().lower()

    if low_method in ("", "none"):
        f.seek(entry.offset + local_header_len)
        remaining = max(0, int(entry.uncompressed_size))
        step = _align16(chunk_sz) if is_encrypted else chunk_sz
        tail = b""
        while remaining > 0:
            want_plain = min(step, remaining)
            read_len = _align16(want_plain) if is_encrypted else want_plain
            raw = f.read(read_len)
            if not raw or len(raw) < want_plain:
                return
            if is_encrypted:
                if len(raw) < read_len:
                    return
                raw = aes256_ecb_decrypt(raw, pak.aes_key)  # type: ignore[arg-type]
            plain = raw[:want_plain]
            remaining -= len(plain)
            window = (tail + plain) if tail else plain
            yield window
            if ov_sz > 0 and remaining > 0:
                tail = window[-ov_sz:]
        return

    blocks = local_meta["compression_blocks"] or entry.compression_blocks
    if not blocks:
        if entry.uncompressed_size > 256 * 1024 * 1024:
            return
        f.seek(entry.offset + local_header_len)
        raw_len = entry.compressed_size
        read_len = _align16(raw_len) if is_encrypted else raw_len
        compressed_blob = f.read(read_len)
        if is_encrypted:
            if len(compressed_blob) < read_len:
                return
            compressed_blob = aes256_ecb_decrypt(compressed_blob, pak.aes_key)[:raw_len]  # type: ignore[arg-type]
        dec = _decompress_chunk(
            compressed_blob, method, entry.uncompressed_size, pak.container_path
        )
        if dec is None:
            return
        if len(dec) <= chunk_sz:
            yield dec
            return
        stride = max(1, chunk_sz - ov_sz)
        pos = 0
        while pos < len(dec):
            end = min(len(dec), pos + chunk_sz)
            yield dec[pos:end]
            if end >= len(dec):
                break
            pos += stride
        return

    buf = bytearray()
    remaining = entry.uncompressed_size
    block_cap = local_meta["compression_block_size"] or entry.compression_block_size or remaining
    for b_start, b_end in blocks:
        abs_start = (entry.offset + b_start) if pak.version >= 5 else b_start
        abs_end = (entry.offset + b_end) if pak.version >= 5 else b_end
        raw_len = max(0, abs_end - abs_start)
        read_len = _align16(raw_len) if is_encrypted else raw_len
        f.seek(abs_start)
        raw_block = f.read(read_len)
        if is_encrypted:
            if len(raw_block) < read_len:
                return
            raw_block = aes256_ecb_decrypt(raw_block, pak.aes_key)[:raw_len]  # type: ignore[arg-type]
        expected = min(block_cap, remaining) if block_cap > 0 else remaining
        dec = _decompress_chunk(raw_block, method, expected, pak.container_path)
        if dec is None:
            return
        take = min(len(dec), remaining) if remaining >= 0 else len(dec)
        buf.extend(dec[:take])
        remaining = max(0, remaining - take)
        if len(buf) >= chunk_sz:
            yield bytes(buf)
            buf = bytearray(buf[-ov_sz:]) if (ov_sz > 0 and remaining > 0) else bytearray()
        if remaining <= 0:
            break
    if buf:
        yield bytes(buf)


def iter_pak_entry_chunks(
    pak: PakInfo,
    entry: PakEntry,
    file_obj: Optional[BinaryIO] = None,
    chunk_bytes: int = 16 * 1024 * 1024,
    overlap_bytes: int = 64 * 1024,
) -> Iterator[bytes]:
    """بث محتوى ملف ضخم داخل .pak على شرائح متداخلة لتفادي استهلاك الذاكرة."""
    if pak.encrypted_index and not pak.index_decrypted:
        return
    if entry.encrypted and not pak.aes_key:
        return
    try:
        if file_obj is not None:
            yield from _iter_pak_entry_chunks_from_handle(
                pak, entry, file_obj, chunk_bytes, overlap_bytes
            )
            return
        with open(pak.container_path, "rb") as f:
            yield from _iter_pak_entry_chunks_from_handle(
                pak, entry, f, chunk_bytes, overlap_bytes
            )
    except OSError:
        return


def read_pak_entry_bytes(
    pak: PakInfo,
    entry: PakEntry,
    file_obj: Optional[BinaryIO] = None,
    max_bytes: Optional[int] = None,
) -> Optional[bytes]:
    """استخراج بايتات ملف واحد (أو بدايته عبر max_bytes) من داخل حزمة .pak مع دعم فك التشفير الديناميكي."""
    if pak.encrypted_index and not pak.index_decrypted:
        return None
    if entry.encrypted and not pak.aes_key:
        return None
    try:
        if file_obj is not None:
            return _read_pak_entry_from_handle(pak, entry, file_obj, max_bytes=max_bytes)
        with open(pak.container_path, "rb") as f:
            return _read_pak_entry_from_handle(pak, entry, f, max_bytes=max_bytes)
    except OSError:
        return None


def extract_pak_entry_by_path(
    pak_path: str,
    internal_path: str,
    aes_key: Optional[bytes] = None,
) -> Optional[Tuple[PakInfo, PakEntry, bytes]]:
    """قراءة واستخراج مدخل محدد بالاسم من حزمة .pak."""
    pak = parse_pak_header_and_entries(pak_path, aes_key=aes_key, auto_resolve_key=True)
    if pak is None or (pak.encrypted_index and not pak.index_decrypted):
        return None
    target_norm = internal_path.replace("\\", "/").lstrip("/").lower()
    for entry in pak.entries:
        if entry.path.replace("\\", "/").lstrip("/").lower() == target_norm:
            data = read_pak_entry_bytes(pak, entry)
            if data is None:
                return None
            return pak, entry, data
    return None


def _pack_unencoded_pak_entry(
    offset: int,
    size: int,
    sha1_digest: bytes,
    version: int,
) -> bytes:
    """بناء سجل FPakEntry غير مضغوط متوافق مع v4–v8."""
    chunks = [struct.pack("<qqqI", offset, size, size, 0)]
    if version <= 1:
        chunks.append(struct.pack("<q", 0))
    chunks.append(sha1_digest)
    chunks.append(struct.pack("<BI", 0, 0))
    return b"".join(chunks)


def build_unreal_pak_blob(
    files: Dict[str, bytes],
    mount_point: str = "../../../",
    version: int = 8,
    compression_slots: int = 5,
) -> bytes:
    """بناء حزمة Unreal .pak غير مضغوطة (لـ ~mods/*_P.pak) متوافقة مع UE4 و UE5."""
    pak_ver = version if version in (3, 4, 5, 7, 8, 9) else 8
    chunks: List[bytes] = []
    cursor = 0
    index_records: List[Tuple[str, int, int, bytes]] = []

    norm_mount = mount_point or "../../../"
    if not norm_mount.endswith("/"):
        norm_mount += "/"

    for rel_path in sorted(files.keys()):
        payload = files[rel_path]
        clean_rel = rel_path.replace("\\", "/").lstrip("/")
        sha1 = hashlib.sha1(payload).digest()
        local_hdr = _pack_unencoded_pak_entry(0, len(payload), sha1, pak_ver)
        entry_offset = cursor
        chunks.append(local_hdr)
        chunks.append(payload)
        cursor += len(local_hdr) + len(payload)
        index_records.append((clean_rel, entry_offset, len(payload), sha1))

    index_offset = cursor
    idx_chunks: List[bytes] = [
        write_fstring(norm_mount),
        struct.pack("<I", len(index_records)),
    ]
    for rel_path, entry_offset, payload_len, sha1 in index_records:
        idx_chunks.append(write_fstring(rel_path))
        idx_chunks.append(_pack_unencoded_pak_entry(entry_offset, payload_len, sha1, pak_ver))

    index_bytes = b"".join(idx_chunks)
    index_hash = hashlib.sha1(index_bytes).digest()
    chunks.append(index_bytes)

    footer_chunks: List[bytes] = []
    if pak_ver >= 7:
        footer_chunks.append(b"\x00" * 16)  # EncryptionKeyGuid
    if pak_ver >= 4:
        footer_chunks.append(b"\x00")  # bEncryptedIndex = 0
    footer_chunks.append(
        struct.pack("<IIqq", PAK_MAGIC, pak_ver, index_offset, len(index_bytes))
    )
    footer_chunks.append(index_hash)
    if pak_ver == 9:
        footer_chunks.append(b"\x00")  # bFrozenIndex = 0 (UE 4.25 Pak v9)
    if pak_ver >= 8:
        slots = 4 if (pak_ver == 8 and compression_slots == 4) else 5
        footer_chunks.append(b"\x00" * (slots * 32))  # compression method slots

    chunks.extend(footer_chunks)
    return b"".join(chunks)


@dataclass
class UtocInfo:
    """معلومات ترويسة وفهرس حاوية IoStore (.utoc) في Unreal Engine 5 / UE4.26+."""

    container_path: str
    valid_magic: bool
    header_complete: bool
    version: int = 0
    toc_entry_count: int = 0
    compressed_block_count: int = 0
    directory_index_size: int = 0
    container_flags: int = 0
    encrypted: bool = False
    compressed: bool = False
    signed: bool = False
    indexed: bool = False
    compression_methods: List[str] = field(default_factory=list)
    detected_locres_paths: List[str] = field(default_factory=list)
    detected_string_tables: List[str] = field(default_factory=list)
    detected_font_assets: List[str] = field(default_factory=list)


_UTOC_TOKEN_RE = re.compile(rb"[A-Za-z0-9_./\\-]{4,240}")
_KNOWN_COMP_METHODS = ("Zlib", "Oodle", "LZ4", "Gzip", "Zstd")


def _scan_utoc_plaintext_hints(blob: bytes, info: UtocInfo) -> None:
    """مسح المقاطع النصية غير المشفرة في .utoc لاكتشاف طرق الضغط و.locres وStringTable والخطوط."""
    seen_locres = set()
    seen_st = set()
    seen_fonts = set()
    seen_comp = set(m.lower() for m in info.compression_methods)

    for m in _UTOC_TOKEN_RE.finditer(blob):
        tok = m.group(0).decode("ascii", errors="ignore").replace("\\", "/")
        low = tok.lower()
        for cname in _KNOWN_COMP_METHODS:
            if low == cname.lower() and low not in seen_comp:
                seen_comp.add(low)
                info.compression_methods.append(cname)
        if low.endswith(".locres") or "/localization/" in low:
            if low not in seen_locres:
                seen_locres.add(low)
                info.detected_locres_paths.append(tok)
        if "stringtable" in low or os.path.basename(low).startswith("st_"):
            if low not in seen_st:
                seen_st.add(low)
                info.detected_string_tables.append(tok)
        if any(fk in low for fk in ("ufont", "fontface", "noto", "arabic", "roboto", "droidsans", "ibmplex")) or low.endswith((".ttf", ".otf")):
            if low not in seen_fonts:
                seen_fonts.add(low)
                info.detected_font_assets.append(tok)


def parse_utoc_header(utoc_path: str) -> Optional[UtocInfo]:
    """تحليل ترويسة FIoStoreTocHeader لحاوية .utoc دون الحاجة لفك تشفير الحزم أو حد 4MB."""
    if not os.path.isfile(utoc_path):
        return None
    try:
        file_size = os.path.getsize(utoc_path)
        if file_size < 16:
            return None
        with open(utoc_path, "rb") as f:
            head = f.read(min(file_size, 1024))
            if head[:16] != UTOC_MAGIC:
                return None

            if len(head) < 144:
                return UtocInfo(
                    container_path=utoc_path,
                    valid_magic=True,
                    header_complete=False,
                )

            version = head[16]
            (
                toc_header_size,
                toc_entry_count,
                compressed_block_count,
                compressed_block_entry_size,
                comp_name_count,
                comp_name_len,
                _comp_block_size,
                dir_index_size,
                _partition_count,
            ) = struct.unpack_from("<9I", head, 20)
            container_flags = head[80]
            compressed = bool(container_flags & 0x01)
            encrypted = bool(container_flags & 0x02)
            signed = bool(container_flags & 0x04)
            indexed = bool(container_flags & 0x08)

            perfect_hash_seeds_count = struct.unpack_from("<I", head, 84)[0]
            chunks_without_hash_count = struct.unpack_from("<I", head, 96)[0]

            info = UtocInfo(
                container_path=utoc_path,
                valid_magic=True,
                header_complete=True,
                version=version,
                toc_entry_count=toc_entry_count,
                compressed_block_count=compressed_block_count,
                directory_index_size=dir_index_size,
                container_flags=container_flags,
                encrypted=encrypted,
                compressed=compressed,
                signed=signed,
                indexed=indexed,
            )

            hdr_size = toc_header_size if 96 <= toc_header_size <= 1024 else 144
            block_entry_sz = compressed_block_entry_size if 8 <= compressed_block_entry_size <= 32 else 12
            comp_offset = hdr_size + (toc_entry_count * 12) + (toc_entry_count * 10)
            if version >= 5:
                comp_offset += (perfect_hash_seeds_count + chunks_without_hash_count) * 4
            elif version == 4:
                comp_offset += perfect_hash_seeds_count * 4
            comp_offset += compressed_block_count * block_entry_sz

            comp_table_bytes = 0
            if 0 < comp_name_count <= 32 and 8 <= comp_name_len <= 64:
                comp_table_bytes = comp_name_count * comp_name_len
                if comp_offset + comp_table_bytes <= file_size:
                    f.seek(comp_offset)
                    comp_blob = f.read(comp_table_bytes)
                    if len(comp_blob) == comp_table_bytes:
                        for idx in range(comp_name_count):
                            raw_name = comp_blob[idx * comp_name_len : (idx + 1) * comp_name_len]
                            cname = raw_name.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
                            if cname and cname.isprintable():
                                info.compression_methods.append(cname)

            if not encrypted:
                dir_scan_off = comp_offset + comp_table_bytes
                if signed and dir_scan_off + 4 <= file_size:
                    f.seek(dir_scan_off)
                    sig_raw = f.read(4)
                    if len(sig_raw) == 4:
                        sig_sz = struct.unpack_from("<i", sig_raw, 0)[0]
                        if 0 <= sig_sz <= 65536:
                            sig_total = 4 + sig_sz * 2 + compressed_block_count * 20
                            if dir_scan_off + sig_total <= file_size:
                                dir_scan_off += sig_total

                if dir_scan_off < file_size:
                    want_hint_len = (
                        min(dir_index_size, 16 * 1024 * 1024)
                        if dir_index_size > 0
                        else min(file_size - dir_scan_off, 4 * 1024 * 1024)
                    )
                    f.seek(dir_scan_off)
                    hint_blob = f.read(want_hint_len)
                else:
                    f.seek(min(144, file_size))
                    hint_blob = f.read(min(file_size - min(144, file_size), 4 * 1024 * 1024))
                if hint_blob:
                    _scan_utoc_plaintext_hints(hint_blob, info)

            return info
    except OSError:
        return None


def build_utoc_blob(
    toc_entry_count: int = 2,
    compression_methods: Optional[List[str]] = None,
    directory_paths: Optional[List[str]] = None,
    version: int = 5,
    compressed: bool = True,
    encrypted: bool = False,
    signed: bool = False,
    indexed: bool = True,
) -> bytes:
    """بناء حاوية .utoc قياسية بترويسة FIoStoreTocHeader (144 بايت) لأغراض الاختبار."""
    methods = list(compression_methods or [])
    comp_name_len = 32
    compressed_block_count = max(1, toc_entry_count) if compressed else 0
    flags = (
        (0x01 if compressed else 0)
        | (0x02 if encrypted else 0)
        | (0x04 if signed else 0)
        | (0x08 if indexed or directory_paths else 0)
    )

    dir_bytes = b""
    if directory_paths:
        dir_chunks = [write_fstring("../../../"), struct.pack("<I", len(directory_paths))]
        for p in directory_paths:
            dir_chunks.append(write_fstring(p))
        dir_bytes = b"".join(dir_chunks)

    hdr = bytearray(144)
    hdr[0:16] = UTOC_MAGIC
    hdr[16] = version & 0xFF
    struct.pack_into(
        "<9I",
        hdr,
        20,
        144,  # TocHeaderSize
        toc_entry_count,
        compressed_block_count,
        12,   # TocCompressedBlockEntrySize
        len(methods),
        comp_name_len,
        65536,
        len(dir_bytes),
        1,    # PartitionCount
    )
    struct.pack_into("<Q", hdr, 56, 0x123456789ABCDEF0)  # ContainerId
    hdr[80] = flags

    body = bytearray()
    body.extend(b"\x00" * (toc_entry_count * 12))  # FIoChunkId
    body.extend(b"\x00" * (toc_entry_count * 10))  # FIoOffsetAndLength
    body.extend(b"\x00" * (compressed_block_count * 12))  # FIoStoreTocCompressedBlockEntry
    for m in methods:
        body.extend(m.encode("ascii", errors="ignore")[:comp_name_len].ljust(comp_name_len, b"\x00"))
    body.extend(dir_bytes)
    return bytes(hdr) + bytes(body)


@dataclass
class UAssetInspection:
    """نتيجة الفحص الثنائي لأصل Unreal (.uasset / .uexp)."""

    is_uasset: bool
    asset_kind: str = "Other"
    names: List[str] = field(default_factory=list)
    string_table_namespace: str = ""
    string_table_entries: List[Tuple[str, str]] = field(default_factory=list)
    font_references: List[str] = field(default_factory=list)


def _extract_length_prefixed_names(blob: bytes, limit: int = 512 * 1024) -> List[str]:
    """استخراج السلاسل النصية المسبوقة بطول int32 والمنتهية بـ NULL من أصل .uasset ثنائي."""
    data = blob[:limit]
    n = len(data)
    names: List[str] = []
    seen = set()
    i = 4
    while i + 5 <= n:
        slen = struct.unpack_from("<i", data, i)[0]
        if 2 <= slen <= 220 and i + 4 + slen <= n and data[i + 4 + slen - 1] == 0:
            raw = data[i + 4 : i + 4 + slen - 1]
            # التحقق من أن كل البايتات مقروءة ASCII دون رموز تحكم غريبة
            if all(0x20 <= b <= 0x7E for b in raw):
                s = raw.decode("ascii")
                if s not in seen:
                    seen.add(s)
                    names.append(s)
                i += 4 + slen
                continue
        i += 1
    return names


def _try_extract_fstring_table(blob: bytes) -> Tuple[str, List[Tuple[str, str]]]:
    """استخراج جدول FStringTable الثنائي (Namespace + Count + أزواج Key/Value) من .uexp أو .uasset."""
    n = len(blob)
    best_ns = ""
    best_entries: List[Tuple[str, str]] = []
    scan_limit = min(n, 256 * 1024)

    for off in range(0, max(0, scan_limit - 12)):
        try:
            ns, p1 = read_fstring(blob, off)
        except Exception:
            continue
        if not (1 <= len(ns) <= 128) or any(ord(ch) < 0x20 for ch in ns):
            continue
        if p1 + 4 > n:
            continue
        count = struct.unpack_from("<i", blob, p1)[0]
        if not (1 <= count <= 10000):
            continue
        pos = p1 + 4
        parsed: List[Tuple[str, str]] = []
        valid = True
        for _ in range(count):
            if pos + 8 > n:
                valid = False
                break
            try:
                key, pos = read_fstring(blob, pos)
                val, pos = read_fstring(blob, pos)
            except Exception:
                valid = False
                break
            if not key or len(key) > 256 or any(ord(ch) < 0x20 for ch in key):
                valid = False
                break
            if not val:
                valid = False
                break
            parsed.append((key, val))
        if valid and len(parsed) > len(best_entries):
            best_ns = ns
            best_entries = parsed
            # إذا استهلك الجدول معظم .uexp (أو وصل لذيل Magic)، نتوقف فوراً
            if pos >= n - 16:
                break

    return best_ns, best_entries


def inspect_uasset_bytes(
    uasset_bytes: bytes,
    uexp_bytes: Optional[bytes] = None,
) -> UAssetInspection:
    """فحص أصل .uasset (مع .uexp إن وُجد) لكشف UStringTable وUDataTable وUFontFace."""
    if len(uasset_bytes) < 24 or struct.unpack_from("<I", uasset_bytes, 0)[0] != UASSET_MAGIC:
        return UAssetInspection(is_uasset=False)

    names = _extract_length_prefixed_names(uasset_bytes)
    low_names = [nm.lower() for nm in names]
    combined_low = " ".join(low_names)

    asset_kind = "Other"
    if "stringtable" in low_names or "ustringtable" in low_names or "fstringtable" in combined_low:
        asset_kind = "StringTable"
    elif "datatable" in low_names or "udatatable" in low_names:
        asset_kind = "DataTable"
    elif any(k in low_names for k in ("font", "ufont", "fontface", "ufontface")) or any(
        nm.lower().endswith((".ttf", ".otf")) for nm in names
    ):
        asset_kind = "Font"

    st_ns = ""
    st_entries: List[Tuple[str, str]] = []
    if asset_kind == "StringTable":
        if uexp_bytes:
            st_ns, st_entries = _try_extract_fstring_table(uexp_bytes)
        if not st_entries:
            st_ns, st_entries = _try_extract_fstring_table(uasset_bytes)

    font_refs: List[str] = []
    if asset_kind == "Font":
        for nm in names:
            low_nm = nm.lower()
            if (
                low_nm.endswith((".ttf", ".otf"))
                or any(tok in low_nm for tok in ("noto", "arabic", "roboto", "droid", "tahoma", "arial", "ibmplex"))
            ):
                font_refs.append(nm)

    return UAssetInspection(
        is_uasset=True,
        asset_kind=asset_kind,
        names=names,
        string_table_namespace=st_ns,
        string_table_entries=st_entries,
        font_references=font_refs,
    )


def build_mock_ustringtable_uasset_uexp(
    namespace: str,
    entries: List[Tuple[str, str]],
) -> Tuple[bytes, bytes]:
    """بناء زوج .uasset/.uexp اختباري لأصل UStringTable بعلامة 0x9E2A83C1."""
    name_list = ["/Script/Engine", "StringTable", namespace, "None"]
    uasset_parts = [
        UASSET_MAGIC_BYTES,
        struct.pack("<iIII", -7, 0, 522, 0),
        struct.pack("<I", len(name_list)),
    ]
    for nm in name_list:
        uasset_parts.append(write_fstring(nm))
        uasset_parts.append(struct.pack("<HH", 0, 0))

    uexp_parts = [
        b"\x03\x00\x00\x00\x00\x00\x00\x00",  # None FName
        write_fstring(namespace),
        struct.pack("<i", len(entries)),
    ]
    for k, v in entries:
        uexp_parts.append(write_fstring(k))
        uexp_parts.append(write_fstring(v))
    uexp_parts.append(UASSET_MAGIC_BYTES)

    return b"".join(uasset_parts), b"".join(uexp_parts)
