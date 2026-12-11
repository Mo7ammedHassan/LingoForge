# -*- coding: utf-8 -*-
"""محلل ومستخرج حاويات Unreal Engine IoStore (.utoc / .ucas) لإصدارات UE4.26–UE5.6+."""

from contextlib import ExitStack
from dataclasses import dataclass, field
import os
import struct
from typing import Dict, Iterator, List, Optional, Sequence, Tuple
import zlib

from engines.unreal.aes_finder import (
    _KeyTester,
    _collect_candidate_pe_files,
    _find_game_root_for_pak,
    aes256_ecb_decrypt,
    aes256_ecb_encrypt,
    cache_pak_aes_key,
    collect_user_key_file_candidates,
    find_aes_key_in_pe_with_tester,
    get_cached_container_aes_key,
    get_registered_game_aes_key,
    register_game_aes_key,
)
from engines.unreal.pak_parser import (
    UTOC_MAGIC,
    _align16,
    _decompress_chunk,
    _normalize_internal_path,
)
from formats.locres_handler import read_fstring, write_fstring


_NONE_INDEX = 0xFFFFFFFF


class _LazyCompressionBlocks(Sequence):
    """عرض كسول لكتل ضغط IoStore يتجنب إنشاء مئات الآلاف من كائنات dataclass عند الفحص."""

    def __init__(self, raw_bytes: bytes = b"", count: int = 0, entry_size: int = 12) -> None:
        self._raw = raw_bytes
        self._entry_size = max(12, int(entry_size))
        max_avail = len(raw_bytes) // self._entry_size if self._entry_size > 0 else 0
        self._count = min(max(0, int(count)), max_avail)

    def __len__(self) -> int:
        return self._count

    def _unpack_one(self, idx: int) -> "IoStoreCompressionBlock":
        b_off = idx * self._entry_size
        raw = self._raw
        blk_off = int.from_bytes(raw[b_off : b_off + 5], "little")
        c_sz = int.from_bytes(raw[b_off + 5 : b_off + 8], "little")
        u_sz = int.from_bytes(raw[b_off + 8 : b_off + 11], "little")
        m_idx = raw[b_off + 11]
        return IoStoreCompressionBlock(
            offset=blk_off,
            compressed_size=c_sz,
            uncompressed_size=u_sz,
            compression_method_index=m_idx,
        )

    def __getitem__(self, item):  # type: ignore[override]
        if isinstance(item, slice):
            indices = range(*item.indices(self._count))
            return [self._unpack_one(i) for i in indices]
        idx = int(item)
        if idx < 0:
            idx += self._count
        if not (0 <= idx < self._count):
            raise IndexError(idx)
        return self._unpack_one(idx)

    def __repr__(self) -> str:
        return f"_LazyCompressionBlocks(count={self._count})"


@dataclass
class IoStoreCompressionBlock:
    """وصف كتلة ضغط واحدة داخل حاوية .ucas."""

    offset: int
    compressed_size: int
    uncompressed_size: int
    compression_method_index: int


@dataclass
class IoStoreEntry:
    """مدخل ملف واحد مُفهرس داخل حاوية IoStore (.utoc/.ucas)."""

    path: str
    toc_entry_index: int
    offset: int
    uncompressed_size: int


@dataclass
class IoStoreContainer:
    """تمثيل كامل لترويسة وفهرس حاوية IoStore (.utoc + .ucas)."""

    utoc_path: str
    ucas_paths: List[str]
    version: int
    mount_point: str
    toc_entry_count: int
    compression_block_size: int
    partition_count: int
    partition_size: int
    container_flags: int
    compressed: bool
    encrypted: bool
    signed: bool
    indexed: bool
    compression_methods: List[str] = field(default_factory=list)
    compression_blocks: List[IoStoreCompressionBlock] = field(default_factory=list)
    entries: List[IoStoreEntry] = field(default_factory=list)
    aes_key: Optional[bytes] = None
    index_decrypted: bool = False
    ucas_present: bool = False


def _resolve_ucas_partition_paths(utoc_path: str, partition_count: int) -> List[str]:
    """تحديد مسارات ملفات .ucas (الرئيسي والتقسيمات الإضافية إن وُجدت)."""
    stem = os.path.splitext(utoc_path)[0]
    count = max(1, int(partition_count or 1))
    paths = [f"{stem}.ucas"]
    for idx in range(1, count):
        paths.append(f"{stem}_{idx}.ucas")
    return paths


def _collect_candidate_aes_keys(
    utoc_path: str,
    explicit_key: Optional[bytes] = None,
    auto_resolve_key: bool = True,
) -> List[bytes]:
    """جمع مفاتيح AES-256 المرشحة من المفتاح الصريح أو الكاش الموحد أو ملفات المفاتيح."""
    keys: List[bytes] = []
    seen = set()

    def _add(k: Optional[bytes]) -> None:
        if k is not None and len(k) == 32 and k not in seen:
            seen.add(k)
            keys.append(k)

    _add(explicit_key)
    _add(get_cached_container_aes_key(utoc_path))
    _add(get_registered_game_aes_key(_find_game_root_for_pak(utoc_path)))
    if not auto_resolve_key:
        return keys

    for cand in collect_user_key_file_candidates(utoc_path):
        _add(cand)
    return keys


def _parse_directory_index(
    dir_bytes: bytes,
) -> Optional[Tuple[str, List[Tuple[str, int]]]]:
    """تحليل هيكل FIoDirectoryIndexResource واستخراج (MountPoint, [(rel_path, user_data), ...])."""
    if not dir_bytes or len(dir_bytes) < 16:
        return None
    n = len(dir_bytes)
    pos = 0
    try:
        mount_point, pos = read_fstring(dir_bytes, pos)
    except Exception:
        return None
    if any(ord(ch) < 0x20 for ch in mount_point):
        return None
    if pos + 4 > n:
        return None

    dir_count = struct.unpack_from("<I", dir_bytes, pos)[0]
    pos += 4
    if dir_count > 1_000_000 or pos + dir_count * 16 > n:
        return None
    dirs: List[Tuple[int, int, int, int]] = []
    for _ in range(dir_count):
        dirs.append(struct.unpack_from("<4I", dir_bytes, pos))
        pos += 16

    if pos + 4 > n:
        return None
    file_count = struct.unpack_from("<I", dir_bytes, pos)[0]
    pos += 4
    if file_count > 2_000_000 or pos + file_count * 12 > n:
        return None
    files: List[Tuple[int, int, int]] = []
    for _ in range(file_count):
        files.append(struct.unpack_from("<3I", dir_bytes, pos))
        pos += 12

    if pos + 4 > n:
        return None
    str_count = struct.unpack_from("<I", dir_bytes, pos)[0]
    pos += 4
    if str_count > 3_000_000:
        return None
    strings: List[str] = []
    for _ in range(str_count):
        if pos + 4 > n:
            return None
        try:
            s, pos = read_fstring(dir_bytes, pos)
        except Exception:
            return None
        strings.append(s)

    rel_entries: List[Tuple[str, int]] = []
    if dir_count == 0:
        return mount_point, rel_entries

    visited_dirs = set()
    visited_files = set()
    stack: List[Tuple[int, str]] = [(0, "")]
    while stack:
        di, prefix = stack.pop()
        if di >= dir_count or di in visited_dirs:
            continue
        visited_dirs.add(di)
        name_idx, first_child, next_sib, first_file = dirs[di]

        if name_idx != _NONE_INDEX:
            if name_idx >= str_count:
                return None
            seg = strings[name_idx]
            cur_dir = f"{prefix}/{seg}" if prefix else seg
        else:
            cur_dir = prefix

        if next_sib != _NONE_INDEX:
            stack.append((next_sib, prefix))

        fi = first_file
        while fi != _NONE_INDEX:
            if fi >= file_count or fi in visited_files:
                break
            visited_files.add(fi)
            fname_idx, next_file, user_data = files[fi]
            if fname_idx >= str_count:
                return None
            fname = strings[fname_idx]
            rel_path = f"{cur_dir}/{fname}" if cur_dir else fname
            rel_entries.append((rel_path, user_data))
            fi = next_file

        if first_child != _NONE_INDEX:
            stack.append((first_child, cur_dir))

    return mount_point, rel_entries


def parse_iostore_container(
    utoc_path: str,
    aes_key: Optional[bytes] = None,
    auto_resolve_key: bool = True,
    exe_path: Optional[str] = None,
) -> Optional[IoStoreContainer]:
    """تحليل كامل لحاوية IoStore (.utoc) وفك تشفير فهرسها عند توفر مفتاح AES أو استخراجه من EXE."""
    if not os.path.isfile(utoc_path):
        return None
    try:
        with open(utoc_path, "rb") as f:
            data = f.read()
    except OSError:
        return None

    if len(data) < 144 or data[:16] != UTOC_MAGIC:
        return None

    version = data[16]
    (
        toc_header_size,
        toc_entry_count,
        compressed_block_count,
        compressed_block_entry_size,
        comp_name_count,
        comp_name_len,
        compression_block_size,
        directory_index_size,
        partition_count,
    ) = struct.unpack_from("<9I", data, 20)

    container_flags = data[80]
    compressed = bool(container_flags & 0x01)
    encrypted = bool(container_flags & 0x02)
    signed = bool(container_flags & 0x04)
    indexed = bool(container_flags & 0x08)

    perfect_hash_seeds_count = struct.unpack_from("<I", data, 84)[0]
    partition_size = struct.unpack_from("<Q", data, 88)[0]
    chunks_without_hash_count = struct.unpack_from("<I", data, 96)[0]

    hdr_size = toc_header_size if 96 <= toc_header_size <= 256 else 144
    block_entry_sz = compressed_block_entry_size if 8 <= compressed_block_entry_size <= 32 else 12
    comp_blk_sz = compression_block_size if compression_block_size > 0 else 65536

    pos = hdr_size
    pos += toc_entry_count * 12  # ChunkIds
    offset_lengths_off = pos
    pos += toc_entry_count * 10  # ChunkOffsetLengths (5B BE offset + 5B BE length)
    if pos > len(data):
        return None

    if version >= 5:
        pos += (perfect_hash_seeds_count + chunks_without_hash_count) * 4
    elif version == 4:
        pos += perfect_hash_seeds_count * 4

    comp_blocks_off = pos
    pos += compressed_block_count * block_entry_sz
    comp_methods_off = pos
    pos += comp_name_count * comp_name_len
    if pos > len(data):
        return None

    compression_methods: List[str] = []
    if comp_name_count > 0 and comp_name_len > 0:
        for idx in range(comp_name_count):
            raw_name = data[
                comp_methods_off + idx * comp_name_len : comp_methods_off + (idx + 1) * comp_name_len
            ]
            cname = raw_name.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
            compression_methods.append(cname)

    compression_blocks: Sequence[IoStoreCompressionBlock]
    if compressed_block_count > 0 and block_entry_sz >= 12:
        blocks_end = comp_blocks_off + compressed_block_count * block_entry_sz
        compression_blocks = _LazyCompressionBlocks(
            data[comp_blocks_off:blocks_end],
            compressed_block_count,
            block_entry_sz,
        )
    else:
        compression_blocks = ()

    if signed and pos + 4 <= len(data):
        sig_sz = struct.unpack_from("<i", data, pos)[0]
        sig_total = 4 + sig_sz * 2 + compressed_block_count * 20
        if 0 <= sig_sz <= 65536 and pos + sig_total <= len(data):
            pos += sig_total

    ucas_paths = _resolve_ucas_partition_paths(utoc_path, partition_count)
    ucas_present = bool(ucas_paths and os.path.isfile(ucas_paths[0]))

    mount_point = ""
    entries: List[IoStoreEntry] = []
    resolved_key: Optional[bytes] = None
    index_decrypted = not encrypted

    if indexed and directory_index_size > 0 and pos + directory_index_size <= len(data):
        raw_dir = data[pos : pos + directory_index_size]
        parsed_dir: Optional[Tuple[str, List[Tuple[str, int]]]] = None
        if encrypted:
            index_decrypted = False
            cand_keys = _collect_candidate_aes_keys(
                utoc_path,
                explicit_key=aes_key,
                auto_resolve_key=auto_resolve_key,
            )
            if len(raw_dir) % 16 == 0:
                for cand in cand_keys:
                    dec_dir = aes256_ecb_decrypt(raw_dir, cand)
                    parsed_dir = _parse_directory_index(dec_dir)
                    if parsed_dir is not None:
                        resolved_key = cand
                        index_decrypted = True
                        cache_pak_aes_key(utoc_path, cand)
                        break

                if not index_decrypted and auto_resolve_key and (
                    exe_path or os.path.isdir(_find_game_root_for_pak(utoc_path))
                ):
                    dir_holder: List[Optional[Tuple[str, List[Tuple[str, int]]]]] = [None]

                    def _iostore_dir_pred(cand_key: bytes) -> bool:
                        dec = aes256_ecb_decrypt(raw_dir, cand_key)
                        parsed_cand = _parse_directory_index(dec)
                        if parsed_cand is not None:
                            dir_holder[0] = parsed_cand
                            return True
                        return False

                    tester = _KeyTester(None, predicate=_iostore_dir_pred, max_tests=100_000)
                    game_root = _find_game_root_for_pak(utoc_path)
                    for pe_path in _collect_candidate_pe_files(game_root, exe_path)[:2]:
                        pe_key = find_aes_key_in_pe_with_tester(pe_path, tester)
                        if pe_key is not None and dir_holder[0] is not None:
                            resolved_key = pe_key
                            parsed_dir = dir_holder[0]
                            index_decrypted = True
                            cache_pak_aes_key(utoc_path, pe_key)
                            break
        else:
            parsed_dir = _parse_directory_index(raw_dir)

        if parsed_dir is not None:
            mount_point, rel_entries = parsed_dir
            for rel_path, user_data in rel_entries:
                if user_data >= toc_entry_count:
                    continue
                ol_pos = offset_lengths_off + user_data * 10
                chunk_off = int.from_bytes(data[ol_pos : ol_pos + 5], "big")
                chunk_len = int.from_bytes(data[ol_pos + 5 : ol_pos + 10], "big")
                norm_path = _normalize_internal_path(mount_point, rel_path)
                if not norm_path:
                    continue
                entries.append(
                    IoStoreEntry(
                        path=norm_path,
                        toc_entry_index=user_data,
                        offset=chunk_off,
                        uncompressed_size=chunk_len,
                    )
                )

    if resolved_key is None and aes_key is not None and len(aes_key) == 32:
        # حتى لحاويات IoStore ذات فهرس غير مشفر ولكن كتل مشفرة
        resolved_key = bytes(aes_key)
        cache_pak_aes_key(utoc_path, resolved_key)
    elif resolved_key is None and encrypted and index_decrypted is False:
        register_game_aes_key(_find_game_root_for_pak(utoc_path), resolved_key)

    return IoStoreContainer(
        utoc_path=utoc_path,
        ucas_paths=ucas_paths,
        version=version,
        mount_point=mount_point,
        toc_entry_count=toc_entry_count,
        compression_block_size=comp_blk_sz,
        partition_count=max(1, int(partition_count or 1)),
        partition_size=partition_size,
        container_flags=container_flags,
        compressed=compressed,
        encrypted=encrypted,
        signed=signed,
        indexed=indexed,
        compression_methods=compression_methods,
        compression_blocks=compression_blocks,  # type: ignore[arg-type]
        entries=entries,
        aes_key=resolved_key if encrypted else None,
        index_decrypted=index_decrypted,
        ucas_present=ucas_present,
    )


def _resolve_partition_offset(container: IoStoreContainer, abs_offset: int) -> Tuple[int, int]:
    """تحويل الإزاحة العامة داخل .ucas إلى (رقم التقسيمة, الإزاحة داخل الملف)."""
    if (
        container.partition_count > 1
        and 0 < container.partition_size < (1 << 63)
    ):
        part_idx = abs_offset // container.partition_size
        in_part_off = abs_offset % container.partition_size
        return int(part_idx), int(in_part_off)
    return 0, int(abs_offset)


def _read_single_iostore_block(
    container: IoStoreContainer,
    blk_idx: int,
    handles: Sequence[Optional[object]],
) -> Optional[bytes]:
    """قراءة وفك تشفير وفك ضغط كتلة IoStore واحدة من ملف .ucas المناسب."""
    if not (0 <= blk_idx < len(container.compression_blocks)):
        return None
    blk = container.compression_blocks[blk_idx]
    part_idx, in_part_off = _resolve_partition_offset(container, blk.offset)
    if not (0 <= part_idx < len(handles)) or handles[part_idx] is None:
        return None
    fp = handles[part_idx]

    read_len = _align16(blk.compressed_size) if container.encrypted else blk.compressed_size
    if read_len <= 0:
        return b""
    fp.seek(in_part_off)  # type: ignore[attr-defined]
    raw = fp.read(read_len)  # type: ignore[attr-defined]
    if not raw or len(raw) < read_len:
        return None

    if container.encrypted:
        if container.aes_key is None or len(raw) % 16 != 0:
            return None
        raw = aes256_ecb_decrypt(raw, container.aes_key)[: blk.compressed_size]

    if blk.compression_method_index == 0:
        return raw[: blk.uncompressed_size]

    slot = blk.compression_method_index - 1
    if not (0 <= slot < len(container.compression_methods)):
        return None
    method_name = container.compression_methods[slot]
    if not method_name or method_name.lower() == "none":
        return raw[: blk.uncompressed_size]
    return _decompress_chunk(raw, method_name, blk.uncompressed_size, container.utoc_path)


def _open_ucas_handles(
    container: IoStoreContainer,
    stack: ExitStack,
) -> List[Optional[object]]:
    handles: List[Optional[object]] = []
    for p in container.ucas_paths:
        if os.path.isfile(p):
            try:
                handles.append(stack.enter_context(open(p, "rb")))
            except OSError:
                handles.append(None)
        else:
            handles.append(None)
    return handles


def read_iostore_entry_bytes(
    container: IoStoreContainer,
    entry: IoStoreEntry,
    max_bytes: Optional[int] = None,
    partition_handles: Optional[Sequence[Optional[object]]] = None,
) -> Optional[bytes]:
    """استخراج بايتات ملف من حاوية IoStore (.utoc/.ucas) مع دعم القراءة الجزئية السريعة."""
    if container.encrypted and (not container.index_decrypted or container.aes_key is None):
        return None
    if entry.uncompressed_size == 0:
        return b""
    want_len = entry.uncompressed_size
    if max_bytes is not None:
        want_len = min(want_len, max(0, int(max_bytes)))
    if want_len <= 0:
        return b""

    blk_sz = max(1, container.compression_block_size)
    first_block = entry.offset // blk_sz
    last_block = (entry.offset + want_len - 1) // blk_sz
    if last_block >= len(container.compression_blocks):
        return None

    with ExitStack() as stack:
        handles = (
            list(partition_handles)
            if partition_handles is not None
            else _open_ucas_handles(container, stack)
        )
        out = bytearray()
        offset_in_first = entry.offset % blk_sz
        remaining = want_len

        for blk_idx in range(first_block, last_block + 1):
            dec = _read_single_iostore_block(container, blk_idx, handles)
            if dec is None:
                return None
            start = offset_in_first if blk_idx == first_block else 0
            if start >= len(dec):
                return None
            take = min(remaining, len(dec) - start)
            out.extend(dec[start : start + take])
            remaining -= take
            if remaining <= 0:
                break

        if len(out) < want_len:
            return None
        return bytes(out[:want_len])


def iter_iostore_entry_chunks(
    container: IoStoreContainer,
    entry: IoStoreEntry,
    partition_handles: Optional[Sequence[Optional[object]]] = None,
    chunk_bytes: int = 16 * 1024 * 1024,
    overlap_bytes: int = 64 * 1024,
) -> Iterator[bytes]:
    """بث ملف ضخم داخل حاوية IoStore على شرائح متداخلة دون تحميله كاملاً في الذاكرة."""
    if container.encrypted and (not container.index_decrypted or container.aes_key is None):
        return
    if entry.uncompressed_size <= 0:
        return

    blk_sz = max(1, container.compression_block_size)
    first_block = entry.offset // blk_sz
    last_block = (entry.offset + entry.uncompressed_size - 1) // blk_sz
    if last_block >= len(container.compression_blocks):
        return

    chunk_sz = max(1024, int(chunk_bytes))
    ov_sz = max(0, min(int(overlap_bytes), chunk_sz // 2))

    with ExitStack() as stack:
        handles = (
            list(partition_handles)
            if partition_handles is not None
            else _open_ucas_handles(container, stack)
        )
        buf = bytearray()
        offset_in_first = entry.offset % blk_sz
        remaining = entry.uncompressed_size

        for blk_idx in range(first_block, last_block + 1):
            dec = _read_single_iostore_block(container, blk_idx, handles)
            if dec is None:
                return
            start = offset_in_first if blk_idx == first_block else 0
            if start >= len(dec):
                return
            take = min(remaining, len(dec) - start)
            buf.extend(dec[start : start + take])
            remaining -= take
            if len(buf) >= chunk_sz:
                yield bytes(buf)
                buf = bytearray(buf[-ov_sz:]) if (ov_sz > 0 and remaining > 0) else bytearray()
            if remaining <= 0:
                break
        if buf:
            yield bytes(buf)


def extract_iostore_entry_by_path(
    utoc_path: str,
    internal_path: str,
    aes_key: Optional[bytes] = None,
) -> Optional[Tuple[IoStoreContainer, IoStoreEntry, bytes]]:
    """قراءة واستخراج ملف محدد بالمسار الداخلي من حاوية .utoc/.ucas."""
    container = parse_iostore_container(utoc_path, aes_key=aes_key, auto_resolve_key=True)
    if container is None or not container.ucas_present:
        return None
    if container.encrypted and not container.index_decrypted:
        return None
    target_norm = internal_path.replace("\\", "/").lstrip("/").lower()
    for entry in container.entries:
        if entry.path.replace("\\", "/").lstrip("/").lower() == target_norm:
            data = read_iostore_entry_bytes(container, entry)
            if data is None:
                return None
            return container, entry, data
    return None


def _build_directory_index_blob(
    mount_point: str,
    file_entries: List[Tuple[str, int]],
) -> bytes:
    """بناء بنية FIoDirectoryIndexResource قياسية لمسارات الملفات داخل .utoc."""
    strings: List[str] = []
    str_to_idx: Dict[str, int] = {}

    def _intern(s: str) -> int:
        idx = str_to_idx.get(s)
        if idx is None:
            idx = len(strings)
            strings.append(s)
            str_to_idx[s] = idx
        return idx

    # كل مجلد ممثّل بقائمة أطفال وملفات
    dir_nodes: List[Dict[str, object]] = [
        {
            "name_idx": _NONE_INDEX,
            "children": {},
            "files": [],
        }
    ]

    for rel_path, user_data in file_entries:
        clean = rel_path.replace("\\", "/").strip("/")
        parts = [p for p in clean.split("/") if p]
        if not parts:
            continue
        cur_di = 0
        for dname in parts[:-1]:
            children = dir_nodes[cur_di]["children"]  # type: ignore[assignment]
            if dname not in children:
                new_di = len(dir_nodes)
                children[dname] = new_di
                dir_nodes.append(
                    {
                        "name_idx": _intern(dname),
                        "children": {},
                        "files": [],
                    }
                )
            cur_di = children[dname]
        dir_nodes[cur_di]["files"].append((_intern(parts[-1]), user_data))  # type: ignore[attr-defined]

    # تحويل الشجرة إلى قوائم خطية بروابط FirstChild / NextSibling / FirstFile / NextFile
    flat_dirs: List[List[int]] = [[node["name_idx"], _NONE_INDEX, _NONE_INDEX, _NONE_INDEX] for node in dir_nodes]  # type: ignore[list-item]
    flat_files: List[Tuple[int, int, int]] = []

    for di, node in enumerate(dir_nodes):
        child_ids = list(node["children"].values())  # type: ignore[attr-defined]
        if child_ids:
            flat_dirs[di][1] = child_ids[0]
            for pos_i in range(len(child_ids) - 1):
                flat_dirs[child_ids[pos_i]][2] = child_ids[pos_i + 1]

        node_files: List[Tuple[int, int]] = node["files"]  # type: ignore[assignment]
        if node_files:
            first_fi = len(flat_files)
            flat_dirs[di][3] = first_fi
            for f_i, (fname_idx, udata) in enumerate(node_files):
                next_fi = (first_fi + f_i + 1) if (f_i + 1 < len(node_files)) else _NONE_INDEX
                flat_files.append((fname_idx, next_fi, udata))

    out = [
        write_fstring(mount_point),
        struct.pack("<I", len(flat_dirs)),
    ]
    for drow in flat_dirs:
        out.append(struct.pack("<4I", drow[0], drow[1], drow[2], drow[3]))
    out.append(struct.pack("<I", len(flat_files)))
    for f_name_idx, f_next, f_udata in flat_files:
        out.append(struct.pack("<3I", f_name_idx, f_next, f_udata))
    out.append(struct.pack("<I", len(strings)))
    for s in strings:
        out.append(write_fstring(s))
    return b"".join(out)


def build_iostore_container_blobs(
    files: Dict[str, bytes],
    mount_point: str = "../../../",
    version: int = 8,
    compression_method: str = "None",
    compression_block_size: int = 65536,
    aes_key: Optional[bytes] = None,
) -> Tuple[bytes, bytes]:
    """بناء زوج حاويات .utoc و .ucas قياسي للاختبارات (مع دعم الضغط والتشفير)."""
    norm_mount = mount_point or "../../../"
    if not norm_mount.endswith("/"):
        norm_mount += "/"
    blk_sz = max(64, int(compression_block_size))
    meth_low = (compression_method or "None").strip().lower()
    use_zlib = meth_low == "zlib"
    comp_methods = ["Zlib"] if use_zlib else []
    compressed_flag = 0x01 if use_zlib else 0x00
    encrypted_flag = 0x02 if (aes_key is not None and len(aes_key) == 32) else 0x00
    flags = compressed_flag | encrypted_flag | 0x08  # Indexed

    logical_buf = bytearray()
    entry_ranges: List[Tuple[str, int, int]] = []
    for rel_path in sorted(files.keys()):
        payload = files[rel_path]
        clean_rel = rel_path.replace("\\", "/").lstrip("/")
        start_off = len(logical_buf)
        logical_buf.extend(payload)
        entry_ranges.append((clean_rel, start_off, len(payload)))

    ucas_buf = bytearray()
    comp_blocks: List[Tuple[int, int, int, int]] = []
    pos = 0
    total_logical = len(logical_buf)
    while pos < total_logical:
        raw_blk = bytes(logical_buf[pos : pos + blk_sz])
        u_sz = len(raw_blk)
        if use_zlib:
            comp_blob = zlib.compress(raw_blk)
            m_idx = 1
        else:
            comp_blob = raw_blk
            m_idx = 0
        c_sz = len(comp_blob)
        ucas_off = len(ucas_buf)
        if encrypted_flag and aes_key is not None:
            padded_len = _align16(c_sz)
            padded = comp_blob + b"\x00" * (padded_len - c_sz)
            ucas_buf.extend(aes256_ecb_encrypt(padded, aes_key))
        else:
            ucas_buf.extend(comp_blob)
        comp_blocks.append((ucas_off, c_sz, u_sz, m_idx))
        pos += u_sz

    entry_count = len(entry_ranges)
    dir_entries = [(rel_p, idx) for idx, (rel_p, _off, _sz) in enumerate(entry_ranges)]
    dir_bytes = _build_directory_index_blob(norm_mount, dir_entries)
    if encrypted_flag and aes_key is not None:
        rem = len(dir_bytes) % 16
        if rem:
            dir_bytes += b"\x00" * (16 - rem)
        dir_bytes = aes256_ecb_encrypt(dir_bytes, aes_key)

    comp_name_len = 32
    hdr = bytearray(144)
    hdr[0:16] = UTOC_MAGIC
    hdr[16] = version & 0xFF
    struct.pack_into(
        "<9I",
        hdr,
        20,
        144,
        entry_count,
        len(comp_blocks),
        12,
        len(comp_methods),
        comp_name_len,
        blk_sz,
        len(dir_bytes),
        1,
    )
    struct.pack_into("<Q", hdr, 56, 0x1122334455667788)
    hdr[80] = flags
    struct.pack_into("<I", hdr, 84, 0)  # PerfectHashSeedsCount
    struct.pack_into("<Q", hdr, 88, 0xFFFFFFFFFFFFFFFF)  # PartitionSize
    struct.pack_into("<I", hdr, 96, 0)  # ChunksWithoutPerfectHashCount

    body = bytearray()
    for idx in range(entry_count):
        body.extend(struct.pack("<QBBH", idx + 1, 0, 0, 1))  # 12B ChunkId
    for _rel_p, off, sz in entry_ranges:
        body.extend(off.to_bytes(5, "big"))
        body.extend(sz.to_bytes(5, "big"))
    for u_off, c_sz, u_sz, m_idx in comp_blocks:
        body.extend(u_off.to_bytes(5, "little"))
        body.extend(c_sz.to_bytes(3, "little"))
        body.extend(u_sz.to_bytes(3, "little"))
        body.append(m_idx & 0xFF)
    for m_name in comp_methods:
        body.extend(m_name.encode("ascii")[:comp_name_len].ljust(comp_name_len, b"\x00"))
    body.extend(dir_bytes)
    body.extend(b"\x00" * (entry_count * 33))  # ChunkMetas

    return bytes(hdr) + bytes(body), bytes(ucas_buf)
