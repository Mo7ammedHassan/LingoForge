# -*- coding: utf-8 -*-
"""فك تشفير AES-256-ECB واستخراج مفتاح حزم Unreal Engine (.pak) تلقائياً من ملفات اللعبة التنفيذية."""

import base64
from collections import deque
from dataclasses import dataclass
import hashlib
import mmap
import os
import re
import struct
import threading
from typing import Callable, Dict, List, Optional, Tuple, Union

from formats.locres_handler import read_fstring


PAK_MAGIC = 0x5A6F12E1
PAK_MAGIC_BYTES = struct.pack("<I", PAK_MAGIC)

# ثوابت خوارزمية AES القياسية (FIPS-197) للاستخدام كبديل خالص عند غياب bcrypt.dll
_SBOX = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)

_INV_SBOX = tuple(_SBOX.index(i) for i in range(256))
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40)


def _xtime(a: int) -> int:
    return ((a << 1) ^ 0x1B) & 0xFF if (a & 0x80) else (a << 1)


def _gmul(a: int, b: int) -> int:
    res = 0
    for _ in range(8):
        if b & 1:
            res ^= a
        a = _xtime(a)
        b >>= 1
    return res


def _expand_aes256_key(key: bytes) -> List[bytes]:
    """توسيع مفتاح AES-256 إلى 15 مفتاح جولة (240 بايت)."""
    if len(key) != 32:
        raise ValueError("يجب أن يكون طول مفتاح AES-256 مساوياً 32 بايت.")
    w = [list(key[i * 4 : (i + 1) * 4]) for i in range(8)]
    for i in range(8, 60):
        temp = list(w[i - 1])
        if i % 8 == 0:
            temp = [_SBOX[temp[1]], _SBOX[temp[2]], _SBOX[temp[3]], _SBOX[temp[0]]]
            temp[0] ^= _RCON[(i // 8) - 1]
        elif i % 8 == 4:
            temp = [_SBOX[b] for b in temp]
        prev = w[i - 8]
        w.append([prev[j] ^ temp[j] for j in range(4)])
    round_keys: List[bytes] = []
    for r in range(15):
        base = r * 4
        round_keys.append(bytes(w[base] + w[base + 1] + w[base + 2] + w[base + 3]))
    return round_keys


def _pure_aes256_encrypt_block(block: bytes, round_keys: List[bytes]) -> bytes:
    s = bytearray(a ^ b for a, b in zip(block, round_keys[0]))
    for r in range(1, 15):
        # SubBytes
        for i in range(16):
            s[i] = _SBOX[s[i]]
        # ShiftRows (عمودياً)
        s[1], s[5], s[9], s[13] = s[5], s[9], s[13], s[1]
        s[2], s[6], s[10], s[14] = s[10], s[14], s[2], s[6]
        s[3], s[7], s[11], s[15] = s[15], s[3], s[7], s[11]
        # MixColumns
        if r < 14:
            for c in range(0, 16, 4):
                a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
                t = a0 ^ a1 ^ a2 ^ a3
                s[c] = a0 ^ t ^ _xtime(a0 ^ a1)
                s[c + 1] = a1 ^ t ^ _xtime(a1 ^ a2)
                s[c + 2] = a2 ^ t ^ _xtime(a2 ^ a3)
                s[c + 3] = a3 ^ t ^ _xtime(a3 ^ a0)
        rk = round_keys[r]
        for i in range(16):
            s[i] ^= rk[i]
    return bytes(s)


def _pure_aes256_decrypt_block(block: bytes, round_keys: List[bytes]) -> bytes:
    s = bytearray(a ^ b for a, b in zip(block, round_keys[14]))
    for r in range(13, -1, -1):
        # InvShiftRows
        s[1], s[5], s[9], s[13] = s[13], s[1], s[5], s[9]
        s[2], s[6], s[10], s[14] = s[10], s[14], s[2], s[6]
        s[3], s[7], s[11], s[15] = s[7], s[11], s[15], s[3]
        # InvSubBytes
        for i in range(16):
            s[i] = _INV_SBOX[s[i]]
        # AddRoundKey
        rk = round_keys[r]
        for i in range(16):
            s[i] ^= rk[i]
        # InvMixColumns
        if r > 0:
            for c in range(0, 16, 4):
                a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
                s[c] = _gmul(a0, 14) ^ _gmul(a1, 11) ^ _gmul(a2, 13) ^ _gmul(a3, 9)
                s[c + 1] = _gmul(a0, 9) ^ _gmul(a1, 14) ^ _gmul(a2, 11) ^ _gmul(a3, 13)
                s[c + 2] = _gmul(a0, 13) ^ _gmul(a1, 9) ^ _gmul(a2, 14) ^ _gmul(a3, 11)
                s[c + 3] = _gmul(a0, 11) ^ _gmul(a1, 13) ^ _gmul(a2, 9) ^ _gmul(a3, 14)
    return bytes(s)


def _pure_aes256_ecb_encrypt(data: bytes, key: bytes) -> bytes:
    if len(data) % 16 != 0:
        raise ValueError("يجب أن يكون طول بيانات AES-ECB مضاعفاً لـ 16 بايت.")
    if not data:
        return b""
    rks = _expand_aes256_key(key)
    return b"".join(_pure_aes256_encrypt_block(data[i : i + 16], rks) for i in range(0, len(data), 16))


def _pure_aes256_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    if len(data) % 16 != 0:
        raise ValueError("يجب أن يكون طول بيانات AES-ECB مضاعفاً لـ 16 بايت.")
    if not data:
        return b""
    rks = _expand_aes256_key(key)
    return b"".join(_pure_aes256_decrypt_block(data[i : i + 16], rks) for i in range(0, len(data), 16))


_BCRYPT_LOCK = threading.Lock()
_BCRYPT_INIT_DONE = False
_BCRYPT_API: Optional[dict] = None


def _get_bcrypt_api() -> Optional[dict]:
    """تهيئة مكتبة Windows CNG bcrypt.dll لوضع AES-256-ECB بشكل مخبّأ وآمن للخيوط."""
    global _BCRYPT_INIT_DONE, _BCRYPT_API
    if _BCRYPT_INIT_DONE:
        return _BCRYPT_API
    with _BCRYPT_LOCK:
        if _BCRYPT_INIT_DONE:
            return _BCRYPT_API
        _BCRYPT_INIT_DONE = True
        if os.name != "nt":
            _BCRYPT_API = None
            return None
        try:
            import ctypes
            from ctypes import wintypes

            bcrypt = ctypes.WinDLL("bcrypt.dll")
            bcrypt.BCryptOpenAlgorithmProvider.argtypes = [
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                wintypes.ULONG,
            ]
            bcrypt.BCryptOpenAlgorithmProvider.restype = ctypes.c_long

            bcrypt.BCryptSetProperty.argtypes = [
                ctypes.c_void_p,
                ctypes.c_wchar_p,
                ctypes.c_char_p,
                wintypes.ULONG,
                wintypes.ULONG,
            ]
            bcrypt.BCryptSetProperty.restype = ctypes.c_long

            bcrypt.BCryptGenerateSymmetricKey.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_void_p,
                wintypes.ULONG,
                ctypes.c_char_p,
                wintypes.ULONG,
                wintypes.ULONG,
            ]
            bcrypt.BCryptGenerateSymmetricKey.restype = ctypes.c_long

            bcrypt.BCryptDecrypt.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                wintypes.ULONG,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.ULONG,
                ctypes.c_void_p,
                wintypes.ULONG,
                ctypes.POINTER(wintypes.ULONG),
                wintypes.ULONG,
            ]
            bcrypt.BCryptDecrypt.restype = ctypes.c_long

            bcrypt.BCryptEncrypt.argtypes = [
                ctypes.c_void_p,
                ctypes.c_char_p,
                wintypes.ULONG,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.ULONG,
                ctypes.c_void_p,
                wintypes.ULONG,
                ctypes.POINTER(wintypes.ULONG),
                wintypes.ULONG,
            ]
            bcrypt.BCryptEncrypt.restype = ctypes.c_long

            bcrypt.BCryptDestroyKey.argtypes = [ctypes.c_void_p]
            bcrypt.BCryptDestroyKey.restype = ctypes.c_long

            bcrypt.BCryptCloseAlgorithmProvider.argtypes = [ctypes.c_void_p, wintypes.ULONG]
            bcrypt.BCryptCloseAlgorithmProvider.restype = ctypes.c_long

            h_alg = ctypes.c_void_p()
            st = bcrypt.BCryptOpenAlgorithmProvider(ctypes.byref(h_alg), "AES", None, 0)
            if st != 0:
                _BCRYPT_API = None
                return None

            ecb_mode = "ChainingModeECB".encode("utf-16-le") + b"\x00\x00"
            st = bcrypt.BCryptSetProperty(
                h_alg, "ChainingMode", ecb_mode, len(ecb_mode), 0
            )
            if st != 0:
                bcrypt.BCryptCloseAlgorithmProvider(h_alg, 0)
                _BCRYPT_API = None
                return None

            _BCRYPT_API = {
                "ctypes": ctypes,
                "wintypes": wintypes,
                "dll": bcrypt,
                "h_alg": h_alg,
            }
        except Exception:
            _BCRYPT_API = None
        return _BCRYPT_API


def _aes256_ecb_transform(data: bytes, key: bytes, encrypt: bool) -> bytes:
    """تنفيذ تشفير أو فك تشفير AES-256-ECB باستخدام bcrypt.dll أو البديل الخالص."""
    if len(key) != 32:
        raise ValueError("يجب أن يكون طول مفتاح AES-256 مساوياً 32 بايت.")
    if len(data) % 16 != 0:
        raise ValueError("يجب أن يكون طول بيانات AES-ECB مضاعفاً لـ 16 بايت.")
    if not data:
        return b""

    pure_fn = _pure_aes256_ecb_encrypt if encrypt else _pure_aes256_ecb_decrypt
    api = _get_bcrypt_api()
    if api is None:
        return pure_fn(data, key)

    ctypes = api["ctypes"]
    wintypes = api["wintypes"]
    bcrypt = api["dll"]
    h_alg = api["h_alg"]
    op_fn = bcrypt.BCryptEncrypt if encrypt else bcrypt.BCryptDecrypt

    h_key = ctypes.c_void_p()
    st = bcrypt.BCryptGenerateSymmetricKey(h_alg, ctypes.byref(h_key), None, 0, key, 32, 0)
    if st != 0:
        return pure_fn(data, key)
    try:
        out_chunks: List[bytes] = []
        chunk_limit = 16 * 1024 * 1024
        res_len = wintypes.ULONG(0)
        for off in range(0, len(data), chunk_limit):
            part = data[off : off + chunk_limit]
            out_buf = ctypes.create_string_buffer(len(part))
            st2 = op_fn(
                h_key, part, len(part), None, None, 0, out_buf, len(part), ctypes.byref(res_len), 0
            )
            if st2 != 0:
                return pure_fn(data, key)
            out_chunks.append(out_buf.raw[: res_len.value])
        return b"".join(out_chunks)
    finally:
        bcrypt.BCryptDestroyKey(h_key)


def aes256_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    """فك تشفير بيانات بطول مضاعف لـ 16 بايت بخوارزمية AES-256-ECB."""
    return _aes256_ecb_transform(data, key, encrypt=False)


def aes256_ecb_encrypt(data: bytes, key: bytes) -> bytes:
    """تشفير بيانات بطول مضاعف لـ 16 بايت بخوارزمية AES-256-ECB."""
    return _aes256_ecb_transform(data, key, encrypt=True)


def parse_aes_key_text(text: str) -> Optional[bytes]:
    """تحويل نص مفتاح AES (Hex من 64 خانة أو Base64 بطول 32 بايت) إلى bytes."""
    if not isinstance(text, str):
        return None
    cleaned = text.strip()
    if not cleaned:
        return None
    if cleaned.lower().startswith("0x"):
        cleaned = cleaned[2:].strip()
    compact = re.sub(r"[\s\-_]+", "", cleaned)
    if re.fullmatch(r"[0-9a-fA-F]{64}", compact):
        try:
            raw = bytes.fromhex(compact)
            return raw if len(raw) == 32 else None
        except ValueError:
            return None
    if re.fullmatch(r"[A-Za-z0-9+/=]{43,44}", cleaned):
        try:
            raw = base64.b64decode(cleaned, validate=True)
            return raw if len(raw) == 32 else None
        except Exception:
            return None
    return None


def locate_pak_footer(file_size: int, tail: bytes) -> Optional[Tuple[int, int]]:
    """تحديد موقع Magic في ذيل ملف .pak وإرجاع (الإزاحة_داخل_tail, رقم_الإصدار)."""
    candidate_offsets: List[int] = []
    for footer_len in (205, 204, 172, 44):
        pos = len(tail) - footer_len
        if 0 <= pos <= len(tail) - 44:
            candidate_offsets.append(pos)

    search_idx = len(tail) - 44
    while search_idx >= 0:
        found = tail.rfind(PAK_MAGIC_BYTES, 0, search_idx + 4)
        if found == -1:
            break
        if found not in candidate_offsets:
            candidate_offsets.append(found)
        search_idx = found - 1

    for pos in candidate_offsets:
        if pos + 44 > len(tail):
            continue
        magic, version, index_offset, index_size = struct.unpack_from("<IIqq", tail, pos)
        if magic != PAK_MAGIC:
            continue
        if not (1 <= version <= 15):
            continue
        if index_offset < 0 or index_size <= 0:
            continue
        if index_offset + index_size > file_size - 44:
            continue
        return pos, version
    return None


@dataclass
class _PakVerifyContext:
    """سياق فحص سريع للتحقق التشفيري من صحة مفتاح AES لحزمة .pak."""

    pak_path: str
    version: int
    index_offset: int
    index_size: int
    index_hash: bytes
    idx_first16: bytes
    idx_bytes: Optional[bytes] = None


def _build_pak_verify_context(pak_path: str) -> Optional[_PakVerifyContext]:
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
            _, _, index_offset, index_size = struct.unpack_from("<IIqq", tail, magic_pos)
            index_hash = tail[magic_pos + 24 : magic_pos + 44]
            if len(index_hash) != 20 or index_size < 16 or (index_size % 16) != 0:
                return None
            f.seek(index_offset)
            first16 = f.read(16)
            if len(first16) != 16:
                return None
        return _PakVerifyContext(
            pak_path=pak_path,
            version=version,
            index_offset=index_offset,
            index_size=index_size,
            index_hash=index_hash,
            idx_first16=first16,
        )
    except OSError:
        return None


def _passes_first16_prefilter(dec16: bytes) -> bool:
    """مرشح فوري على أول 16 بايت بعد فك التشفير لاستبعاد المفاتيح الخاطئة دون قراءة الفهرس."""
    if len(dec16) != 16:
        return False
    slen = struct.unpack_from("<i", dec16, 0)[0]
    if 1 <= slen <= 256:
        check_end = min(16, 4 + slen - 1)
        for b in dec16[4:check_end]:
            if not (0x20 <= b <= 0x7E):
                return False
        if 4 + slen <= 16 and dec16[4 + slen - 1] != 0:
            return False
        if 4 + slen + 4 <= 16:
            entry_count = struct.unpack_from("<i", dec16, 4 + slen)[0]
            if not (0 <= entry_count <= 5_000_000):
                return False
        return True

    if -128 <= slen <= -1:
        byte_len = (-slen) * 2
        check_end = min(16, 4 + byte_len - 2)
        if check_end > 4:
            try:
                txt = dec16[4:check_end].decode("utf-16-le")
            except UnicodeDecodeError:
                return False
            if any(ord(ch) < 0x20 for ch in txt):
                return False
        if 4 + byte_len <= 16 and dec16[4 + byte_len - 2 : 4 + byte_len] != b"\x00\x00":
            return False
        return True

    if slen == 0:
        entry_count = struct.unpack_from("<i", dec16, 4)[0]
        return 1 <= entry_count <= 2_000_000

    return False


def _verify_full_key(ctx: _PakVerifyContext, key: bytes) -> bool:
    """التحقق التشفيري الكامل من مفتاح AES بمطابقة SHA-1 لفهرس الحزمة."""
    try:
        if ctx.idx_bytes is None:
            with open(ctx.pak_path, "rb") as f:
                f.seek(ctx.index_offset)
                raw = f.read(ctx.index_size)
            if len(raw) != ctx.index_size:
                return False
            ctx.idx_bytes = raw

        dec_idx = aes256_ecb_decrypt(ctx.idx_bytes, key)
        if hashlib.sha1(dec_idx).digest() == ctx.index_hash:
            return True

        # تحقق احتياطي لحالات حشو الفهرس أو التحقق من FullDirectoryIndex في v10+
        mp, pos = read_fstring(dec_idx, 0)
        if len(mp) > 260 or pos + 4 > len(dec_idx):
            return False
        entry_count = struct.unpack_from("<i", dec_idx, pos)[0]
        pos += 4
        if not (0 <= entry_count <= 5_000_000):
            return False

        for pad in range(1, 16):
            if len(dec_idx) > pad and hashlib.sha1(dec_idx[:-pad]).digest() == ctx.index_hash:
                return True

        if ctx.version >= 10 and pos + 12 <= len(dec_idx):
            pos += 8  # PathHashSeed
            has_ph = struct.unpack_from("<i", dec_idx, pos)[0]
            pos += 4
            if has_ph:
                pos += 36
            if pos + 4 <= len(dec_idx):
                has_fd = struct.unpack_from("<i", dec_idx, pos)[0]
                pos += 4
                if has_fd and pos + 36 <= len(dec_idx):
                    fd_off, fd_sz = struct.unpack_from("<qq", dec_idx, pos)
                    fd_hash = dec_idx[pos + 16 : pos + 36]
                    if fd_off > 0 and fd_sz >= 16 and fd_sz % 16 == 0:
                        with open(ctx.pak_path, "rb") as f:
                            f.seek(fd_off)
                            fd_raw = f.read(fd_sz)
                        if len(fd_raw) == fd_sz:
                            fd_dec = aes256_ecb_decrypt(fd_raw, key)
                            if hashlib.sha1(fd_dec).digest() == fd_hash:
                                return True
    except Exception:
        return False
    return False


class _KeyTester:
    """مُختبِر سريع يحتفظ بمقبض AES مهيّأ لاختبار آلاف المفاتيح المرشحة بأقل حمل."""

    def __init__(
        self,
        ctx: Optional[_PakVerifyContext],
        predicate: Optional[Callable[[bytes], bool]] = None,
        max_tests: int = 200_000,
    ) -> None:
        self.ctx = ctx
        self._predicate = predicate
        self._max_tests = max_tests
        self._count = 0
        self._tested: set = set()
        self._api = _get_bcrypt_api() if ctx is not None else None

    def test(self, key: Union[bytes, bytearray, memoryview]) -> bool:
        if len(key) != 32:
            return False
        key_bytes = bytes(key) if not isinstance(key, bytes) else key
        if key_bytes in self._tested:
            return False
        if self._count >= self._max_tests:
            return False
        self._count += 1
        if len(self._tested) >= 50_000:
            self._tested.clear()
        self._tested.add(key_bytes)

        if self._predicate is not None:
            return bool(self._predicate(key_bytes))
        if self.ctx is None:
            return False

        if self._api is not None:
            ctypes = self._api["ctypes"]
            wintypes = self._api["wintypes"]
            bcrypt = self._api["dll"]
            h_alg = self._api["h_alg"]
            h_key = ctypes.c_void_p()
            if bcrypt.BCryptGenerateSymmetricKey(h_alg, ctypes.byref(h_key), None, 0, key_bytes, 32, 0) != 0:
                return False
            try:
                out16 = ctypes.create_string_buffer(16)
                res_len = wintypes.ULONG(0)
                st = bcrypt.BCryptDecrypt(
                    h_key,
                    self.ctx.idx_first16,
                    16,
                    None,
                    None,
                    0,
                    out16,
                    16,
                    ctypes.byref(res_len),
                    0,
                )
                if st != 0:
                    return False
                dec16 = out16.raw
            finally:
                bcrypt.BCryptDestroyKey(h_key)
        else:
            dec16 = _pure_aes256_ecb_decrypt(self.ctx.idx_first16, key_bytes)

        if not _passes_first16_prefilter(dec16):
            return False
        return _verify_full_key(self.ctx, key_bytes)


def verify_pak_aes_key(pak_path: str, key: bytes) -> bool:
    """التحقق من صحة مفتاح AES-256 (32 بايت) مقابل حزمة .pak مشفّرة."""
    if not isinstance(key, (bytes, bytearray)) or len(key) != 32:
        return False
    ctx = _build_pak_verify_context(pak_path)
    if ctx is None:
        return False
    return _KeyTester(ctx).test(bytes(key))


def _parse_pe_sections(pe_bytes: bytes) -> Optional[Tuple[int, Dict[str, Tuple[int, int, int, int]]]]:
    """استخراج نوع المعمارية وجدول مقاطع PE (.text / .rdata / .data)."""
    if len(pe_bytes) < 0x100 or bytes(pe_bytes[:2]) != b"MZ":
        return None
    e_lfanew = struct.unpack_from("<I", pe_bytes, 0x3C)[0]
    if e_lfanew + 24 > len(pe_bytes) or bytes(pe_bytes[e_lfanew : e_lfanew + 4]) != b"PE\x00\x00":
        return None
    machine, num_sec = struct.unpack_from("<HH", pe_bytes, e_lfanew + 4)
    opt_sz = struct.unpack_from("<H", pe_bytes, e_lfanew + 20)[0]
    sec_off = e_lfanew + 24 + opt_sz
    if sec_off + num_sec * 40 > len(pe_bytes):
        return None

    sections: Dict[str, Tuple[int, int, int, int]] = {}
    for i in range(num_sec):
        o = sec_off + i * 40
        name = bytes(pe_bytes[o : o + 8]).split(b"\x00", 1)[0].decode("ascii", errors="ignore")
        vsize, vaddr, rsize, rptr = struct.unpack_from("<IIII", pe_bytes, o + 8)
        if name not in sections:
            sections[name] = (vaddr, vsize, rptr, rsize)
    return machine, sections


def _rva_to_raw(rva: int, sections: Dict[str, Tuple[int, int, int, int]]) -> Optional[int]:
    for va, vs, rp, rs in sections.values():
        span = max(vs, rs)
        if va <= rva < va + span:
            off = rp + (rva - va)
            return off if off >= 0 else None
    return None


def _parse_c7_mov_imm32(buf: bytes, p: int) -> Optional[Tuple[Tuple[int, int], int, bytes, int]]:
    """تحليل تعليمة x86/x64: [REX] C7 [ModRM] [SIB] [disp] imm32 لكتابة 4 بايت بالذاكرة."""
    n = len(buf)
    rex_b = 0
    if p < n and buf[p] in (0x41, 0x43, 0x49, 0x4B):
        rex_b = 8
        p += 1
    elif p < n and buf[p] in (0x40, 0x42, 0x48, 0x4A):
        p += 1

    if p + 2 > n or buf[p] != 0xC7:
        return None
    p += 1
    modrm = buf[p]
    p += 1
    mod = (modrm >> 6) & 3
    reg_op = (modrm >> 3) & 7
    rm = modrm & 7
    if reg_op != 0 or mod == 3:
        return None

    sib = -1
    if rm == 4:
        if p >= n:
            return None
        sib = buf[p]
        p += 1

    if mod == 0:
        if rm == 5:
            if p + 4 > n:
                return None
            disp = struct.unpack_from("<i", buf, p)[0]
            p += 4
        else:
            disp = 0
    elif mod == 1:
        if p + 1 > n:
            return None
        disp = struct.unpack_from("<b", buf, p)[0]
        p += 1
    else:
        if p + 4 > n:
            return None
        disp = struct.unpack_from("<i", buf, p)[0]
        p += 4

    if p + 4 > n:
        return None
    imm = buf[p : p + 4]
    p += 4
    return (rex_b + rm, sib), disp, imm, p


def _scan_c7_clusters(text: Union[bytes, memoryview], tester: _KeyTester) -> Optional[bytes]:
    """الاستراتيجية 1: تجميع تعليمات كتابة 8 قيم imm32 متتالية عبر C7 في المكدس أو الكائن."""
    text_len = len(text)
    skip_until = -1
    for m in re.finditer(rb"\xc7", text):
        pos = m.start()
        if pos < skip_until:
            continue
        win_end = min(text_len, pos + 160)
        window = bytes(text[pos:win_end])
        if window.count(b"\xc7") < 8:
            continue

        starts = [pos]
        if pos >= 1 and (0x40 <= text[pos - 1] <= 0x4F):
            starts.append(pos - 1)
        for st in starts:
            w = bytes(text[st : min(text_len, st + 160)]) if st != pos else window
            p = 0
            by_base: Dict[Tuple[int, int], Dict[int, bytes]] = {}
            while p <= len(w) - 6:
                parsed = _parse_c7_mov_imm32(w, p)
                if parsed is not None:
                    base, disp, imm, np = parsed
                    by_base.setdefault(base, {})[disp] = imm
                    p = np
                else:
                    p += 1
            for dmap in by_base.values():
                if len(dmap) < 8:
                    continue
                disps = sorted(dmap.keys())
                for i in range(len(disps) - 7):
                    d0 = disps[i]
                    if all((d0 + 4 * j) in dmap for j in range(8)):
                        cand = b"".join(dmap[d0 + 4 * j] for j in range(8))
                        if tester.test(cand):
                            return cand
        skip_until = pos + 40
    return None


def _scan_movabs_clusters(text: Union[bytes, memoryview], tester: _KeyTester) -> Optional[bytes]:
    """الاستراتيجية 2: 4 تعليمات mov r64, imm64 متقاربة في x64 (48/49 B8..BF) بمسح خطي."""
    movabs_re = re.compile(rb"[\x48\x49][\xb8-\xbf]")
    text_len = len(text)
    recent: "deque[Tuple[int, int, bytes]]" = deque(maxlen=4)
    for m in movabs_re.finditer(text):
        end = m.end()
        if end + 8 > text_len:
            continue
        start = m.start()
        imm = bytes(text[end : end + 8])
        if recent and (start - recent[-1][1]) > 32:
            recent.clear()
        recent.append((start, end + 8, imm))
        if len(recent) == 4:
            cand = b"".join(item[2] for item in recent)
            if tester.test(cand):
                return cand
    return None


def _scan_mov_reg32_clusters(text: Union[bytes, memoryview], tester: _KeyTester) -> Optional[bytes]:
    """الاستراتيجية 3: 8 تعليمات mov r32, imm32 متقاربة متبوعة بتخزين للذاكرة بمسح خطي."""
    mov32_re = re.compile(rb"\x41?[\xb8-\xbf]")
    text_len = len(text)
    recent: "deque[Tuple[int, bytes]]" = deque(maxlen=16)
    for m in mov32_re.finditer(text):
        end = m.end()
        if end + 4 > text_len:
            continue
        start = m.start()
        if recent and (start - recent[-1][0]) > 24:
            recent.clear()
        imm = bytes(text[end : end + 4])
        recent.append((start, imm))
        if len(recent) >= 8:
            # نتحقق من أن التعليمات الثماني الأخيرة تقع ضمن نافذة متراصة <= 140 بايت
            items = list(recent)[-8:]
            if (items[-1][0] - items[0][0]) <= 140:
                cand = b"".join(item[1] for item in items)
                if tester.test(cand):
                    return cand
    return None


def _scan_rip_xmm_and_lea(
    pe_bytes: Union[bytes, memoryview],
    text: Union[bytes, memoryview],
    text_va: int,
    sections: Dict[str, Tuple[int, int, int, int]],
    tester: _KeyTester,
) -> Optional[bytes]:
    """الاستراتيجية 4: تحميل زوج XMM (16+16) أو AVX2 YMM (32) أو LEA + memcpy بطول 32 من .rdata/.data."""
    # AVX2 32-byte RIP-relative loads: vmovdqu/vmovdqa ymm, [rip+disp32]
    avx2_pats = (
        re.compile(rb"\xc5[\xfe\xfa\xfd\xf9\x7e\x7d\x7a\x79]\x6f[\x05\x0d\x15\x1d\x25\x2d\x35\x3d](.{4})", re.DOTALL),
        re.compile(rb"\xc4[\x61\xe1][\x7d\x7e\x79\x7a]\x6f[\x05\x0d\x15\x1d\x25\x2d\x35\x3d](.{4})", re.DOTALL),
    )
    for avx_re in avx2_pats:
        for m in avx_re.finditer(text):
            disp = struct.unpack_from("<i", m.group(1), 0)[0]
            rva = text_va + m.end() + disp
            raw = _rva_to_raw(rva, sections)
            if raw is not None and raw + 32 <= len(pe_bytes):
                cand = bytes(pe_bytes[raw : raw + 32])
                if tester.test(cand):
                    return cand

    # SSE/XMM 16+16 loads within 16 bytes (linear single-instruction matching)
    xmm_single = re.compile(
        rb"(?:\x0f[\x10\x28]|\x66\x0f\x6f|\xf3\x0f\x6f)[\x05\x0d\x15\x1d\x25\x2d\x35\x3d](.{4})",
        re.DOTALL,
    )
    prev_end: Optional[int] = None
    prev_rva: Optional[int] = None
    for m in xmm_single.finditer(text):
        disp = struct.unpack_from("<i", m.group(1), 0)[0]
        rva = text_va + m.end() + disp
        if prev_end is not None and prev_rva is not None and (m.start() - prev_end) <= 16:
            if abs(rva - prev_rva) == 16:
                raw_lo = _rva_to_raw(min(prev_rva, rva), sections)
                if raw_lo is not None and raw_lo + 32 <= len(pe_bytes):
                    k = bytes(pe_bytes[raw_lo : raw_lo + 32])
                    if tester.test(k):
                        return k
                    k_swap = k[16:] + k[:16]
                    if tester.test(k_swap):
                        return k_swap
        prev_end = m.end()
        prev_rva = rva

    lea_re = re.compile(rb"[\x48\x4c]\x8d[\x05\x0d\x15\x1d\x25\x2d\x35\x3d](.{4})", re.DOTALL)
    for size_pat in (rb"\x41\xb8\x20\x00\x00\x00", rb"\xba\x20\x00\x00\x00"):
        for m in re.finditer(size_pat, text):
            s = max(0, m.start() - 24)
            e = min(len(text), m.end() + 24)
            sub = bytes(text[s:e])
            for lm in lea_re.finditer(sub):
                disp = struct.unpack_from("<i", lm.group(1), 0)[0]
                rva = text_va + s + lm.end() + disp
                raw = _rva_to_raw(rva, sections)
                if raw is not None and raw + 32 <= len(pe_bytes):
                    cand = bytes(pe_bytes[raw : raw + 32])
                    if tester.test(cand):
                        return cand
    return None


def _scan_encoded_key_strings(blob: Union[bytes, memoryview], tester: _KeyTester) -> Optional[bytes]:
    """الاستراتيجية 5: مفاتيح Base64 (44 محرفاً) أو Hex (64 خانة) بصيغتي ASCII وUTF-16LE."""
    for m in re.finditer(rb"[A-Za-z0-9+/]{43}=", blob):
        try:
            cand = base64.b64decode(m.group(0))
            if len(cand) == 32 and tester.test(cand):
                return cand
        except Exception:
            pass

    for m in re.finditer(rb"(?:[A-Za-z0-9+/]\x00){43}=\x00", blob):
        try:
            cand = base64.b64decode(m.group(0).decode("utf-16-le"))
            if len(cand) == 32 and tester.test(cand):
                return cand
        except Exception:
            pass

    for m in re.finditer(rb"[0-9A-Fa-f]{64}", blob):
        try:
            cand = bytes.fromhex(m.group(0).decode("ascii"))
            if tester.test(cand):
                return cand
        except ValueError:
            pass

    for m in re.finditer(rb"(?:[0-9A-Fa-f]\x00){64}", blob):
        try:
            cand = bytes.fromhex(m.group(0).decode("utf-16-le"))
            if tester.test(cand):
                return cand
        except ValueError:
            pass
    return None


def _scan_static_data_arrays(
    pe_bytes: Union[bytes, memoryview],
    sections: Dict[str, Tuple[int, int, int, int]],
    tester: _KeyTester,
    max_checks: int = 25_000,
) -> Optional[bytes]:
    """الاستراتيجية 6 (احتياطية): فحص مصفوفات 32 بايت عالية العشوائية في .data و.rdata بحد أقصى آمن."""
    checks = 0
    for sname, step in ((".data", 4), (".rdata", 16)):
        if sname not in sections:
            continue
        _, _, rp, rs = sections[sname]
        sec_end = min(len(pe_bytes), rp + rs)
        for off in range(rp, max(rp, sec_end - 32 + 1), step):
            blk = bytes(pe_bytes[off : off + 32])
            if len(set(blk)) >= 23:
                checks += 1
                if tester.test(blk):
                    return blk
                if checks >= max_checks:
                    return None
    return None


def _scan_pe_buffer_for_key(
    pe_buf: Union[bytes, memoryview],
    tester: _KeyTester,
) -> Optional[bytes]:
    """تنفيذ جميع استراتيجيات البحث عن مفتاح AES-256 على بايتات/شريحة PE."""
    parsed = _parse_pe_sections(pe_buf)
    if parsed is None:
        return None
    machine, sections = parsed
    buf_len = len(pe_buf)

    text_info = sections.get(".text")
    if text_info is not None:
        text_va, _, text_rp, text_rs = text_info
        text_end = min(buf_len, text_rp + text_rs)
        text = pe_buf[text_rp:text_end] if isinstance(pe_buf, bytes) else memoryview(pe_buf)[text_rp:text_end]
        try:
            key = _scan_c7_clusters(text, tester)
            if key is not None:
                return key

            if machine == 0x8664:
                key = _scan_movabs_clusters(text, tester)
                if key is not None:
                    return key

            key = _scan_mov_reg32_clusters(text, tester)
            if key is not None:
                return key

            if machine == 0x8664:
                key = _scan_rip_xmm_and_lea(pe_buf, text, text_va, sections, tester)
                if key is not None:
                    return key
        finally:
            if isinstance(text, memoryview):
                text.release()

    for sname in (".rdata", ".data"):
        if sname in sections:
            _, _, rp, rs = sections[sname]
            sec_end = min(buf_len, rp + rs)
            sec = pe_buf[rp:sec_end] if isinstance(pe_buf, bytes) else memoryview(pe_buf)[rp:sec_end]
            try:
                key = _scan_encoded_key_strings(sec, tester)
                if key is not None:
                    return key
            finally:
                if isinstance(sec, memoryview):
                    sec.release()

    return _scan_static_data_arrays(pe_buf, sections, tester)


def find_aes_key_in_pe_with_tester(pe_path: str, tester: _KeyTester) -> Optional[bytes]:
    """مسح ملف PE التنفيذي عبر mmap (بدون نسخ 300MB في الذاكرة) باستخدام مختبِر مفاتيح."""
    if not os.path.isfile(pe_path):
        return None
    try:
        file_size = os.path.getsize(pe_path)
    except OSError:
        return None
    if file_size < 0x100:
        return None

    try:
        with open(pe_path, "rb") as f:
            if file_size >= 4096:
                try:
                    with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                        mv = memoryview(mm)
                        try:
                            return _scan_pe_buffer_for_key(mv, tester)
                        finally:
                            mv.release()
                except (OSError, ValueError, BufferError):
                    f.seek(0)
                    return _scan_pe_buffer_for_key(f.read(), tester)
            return _scan_pe_buffer_for_key(f.read(), tester)
    except OSError:
        return None


def find_pak_aes_key_in_pe(pe_path: str, ctx: _PakVerifyContext) -> Optional[bytes]:
    """البحث الشامل متعدد الاستراتيجيات عن مفتاح AES-256 لحزمة .pak داخل ملف PE تنفيذي."""
    return find_aes_key_in_pe_with_tester(pe_path, _KeyTester(ctx))


_KEY_CACHE_LOCK = threading.Lock()
_AES_KEY_CACHE: Dict[Tuple[str, int, int], Optional[bytes]] = {}
_GAME_AES_KEYS: Dict[str, bytes] = {}
_IGNORED_EXE_TOKENS = (
    "crashreport",
    "unrealcefsubprocess",
    "unins",
    "ueprereqsetup",
    "ue4prereqsetup",
    "prereqsetup",
)
_KEY_FILENAMES = (
    "unreal_aes_key.txt",
    "aes_key.txt",
    "aes.txt",
    "key.txt",
    "aes_key.key",
)


def _find_game_root_for_pak(pak_path: str) -> str:
    cur = os.path.dirname(os.path.abspath(pak_path))
    probe = cur
    ancestors: List[str] = []
    for _ in range(6):
        ancestors.append(probe)
        parent = os.path.dirname(probe)
        if not parent or parent == probe:
            break
        probe = parent

    for anc in ancestors:
        if os.path.isdir(os.path.join(anc, "Engine")) or os.path.isdir(
            os.path.join(anc, ".arabic_translator")
        ):
            return anc
        try:
            entries = os.listdir(anc)
        except OSError:
            continue
        if any(e.lower().endswith(".uproject") or "-shipping.exe" in e.lower() for e in entries):
            return anc
    for anc in ancestors:
        if os.path.basename(anc).lower() == "content":
            return os.path.dirname(anc) or anc
    return cur


def _collect_candidate_pe_files(game_root: str, exe_path: Optional[str]) -> List[str]:
    """جمع وترتيب الملفات التنفيذية المرشحة بحيث تُفحص ملفات Shipping الكبيرة أولاً."""
    seen: set = set()
    scored: List[Tuple[int, int, int, str]] = []

    def _add(path: str, base_prio: int) -> None:
        if not path or not os.path.isfile(path):
            return
        norm = os.path.normcase(os.path.abspath(path))
        if norm in seen:
            return
        seen.add(norm)
        low_name = os.path.basename(path).lower()
        if any(tok in low_name for tok in _IGNORED_EXE_TOKENS):
            return
        try:
            sz = os.path.getsize(path)
        except OSError:
            return
        if sz < 256:
            return
        size_prio = 0 if sz >= 5 * 1024 * 1024 else 1
        scored.append((base_prio, size_prio, -sz, path))

    if exe_path:
        _add(exe_path, 0)

    if os.path.isdir(game_root):
        for root, dirs, files in os.walk(game_root):
            rel = os.path.relpath(root, game_root)
            depth = 0 if rel == "." else rel.count(os.sep) + 1
            dirs[:] = [
                d for d in sorted(dirs)
                if d.lower() not in {".arabic_translator", ".git", "__pycache__", "saved", "intermediate", "content"}
                and depth < 5
            ]
            for fn in sorted(files):
                low = fn.lower()
                full = os.path.join(root, fn)
                if low.endswith(".exe"):
                    if "-shipping.exe" in low:
                        _add(full, 1)
                    else:
                        _add(full, 2)
                elif low.endswith(".dll") and "pakfile" in low:
                    _add(full, 3)

    scored.sort()
    return [item[3] for item in scored]


def collect_user_key_file_candidates(container_or_root_path: str) -> List[bytes]:
    """جمع مفاتيح AES-256 المرشحة من ملفات المفاتيح في مجلد الحزمة وجذر اللعبة و.arabic_translator."""
    abs_target = os.path.abspath(container_or_root_path)
    game_root = abs_target if os.path.isdir(abs_target) else _find_game_root_for_pak(abs_target)
    container_dir = abs_target if os.path.isdir(abs_target) else os.path.dirname(abs_target)

    probe_dirs: List[str] = []
    seen_dirs: set = set()
    for d in (container_dir, game_root, os.path.join(game_root, ".arabic_translator")):
        if not d or not os.path.isdir(d):
            continue
        norm_d = os.path.normcase(os.path.abspath(d))
        if norm_d not in seen_dirs:
            seen_dirs.add(norm_d)
            probe_dirs.append(d)

    keys: List[bytes] = []
    seen_keys: set = set()

    def _read_file_tokens(fpath: str) -> None:
        if not os.path.isfile(fpath):
            return
        try:
            with open(fpath, "r", encoding="utf-8-sig", errors="replace") as f:
                content = f.read(8192)
        except OSError:
            return
        for token in re.split(r"[\r\n,;]+", content):
            parsed = parse_aes_key_text(token)
            if parsed is not None and len(parsed) == 32 and parsed not in seen_keys:
                seen_keys.add(parsed)
                keys.append(parsed)

    for d in probe_dirs:
        for fname in _KEY_FILENAMES:
            _read_file_tokens(os.path.join(d, fname))
        try:
            for fname in sorted(os.listdir(d)):
                if fname.lower().endswith(".aes"):
                    _read_file_tokens(os.path.join(d, fname))
        except OSError:
            pass
    return keys


def _check_user_key_files(
    game_root: str,
    ctx: _PakVerifyContext,
    container_path: Optional[str] = None,
) -> Optional[bytes]:
    tester = _KeyTester(ctx)
    probe = container_path or game_root
    for cand in collect_user_key_file_candidates(probe):
        if tester.test(cand):
            return cand
    return None


def _pak_cache_key(pak_path: str) -> Tuple[str, int, int]:
    abs_pak = os.path.normcase(os.path.abspath(pak_path))
    try:
        st = os.stat(pak_path)
        return (abs_pak, st.st_size, st.st_mtime_ns)
    except OSError:
        return (abs_pak, 0, 0)


def register_game_aes_key(game_dir: str, key: Optional[bytes]) -> None:
    """تسجيل مفتاح AES-256 لمجلد لعبة لمشاركته بين .pak وIoStore ومستخرجات الأصول."""
    if not game_dir or key is None or len(key) != 32:
        return
    norm_root = os.path.normcase(os.path.abspath(game_dir))
    with _KEY_CACHE_LOCK:
        _GAME_AES_KEYS[norm_root] = bytes(key)


def get_registered_game_aes_key(game_dir: str) -> Optional[bytes]:
    """استرجاع مفتاح AES-256 المسجل لمجلد اللعبة إن وُجد."""
    if not game_dir:
        return None
    norm_root = os.path.normcase(os.path.abspath(game_dir))
    with _KEY_CACHE_LOCK:
        return _GAME_AES_KEYS.get(norm_root)


def get_cached_container_aes_key(container_path: str) -> Optional[bytes]:
    """استرجاع مفتاح AES-256 الموثق في الذاكرة لحاوية .pak أو .utoc."""
    if not container_path:
        return None
    ck = _pak_cache_key(container_path)
    with _KEY_CACHE_LOCK:
        return _AES_KEY_CACHE.get(ck)


def clear_aes_key_caches() -> None:
    """تنظيف ذاكرة التخزين المؤقت لمفاتيح AES (مفيد للاختبارات وتبديل الجلسات)."""
    with _KEY_CACHE_LOCK:
        _AES_KEY_CACHE.clear()
        _GAME_AES_KEYS.clear()


def cache_pak_aes_key(pak_path: str, key: Optional[bytes]) -> None:
    """تخزين مفتاح AES الموثق في الذاكرة مؤقتاً لسرعة الاستخراج اللاحق."""
    ck = _pak_cache_key(pak_path)
    with _KEY_CACHE_LOCK:
        _AES_KEY_CACHE[ck] = key
    if key is not None and len(key) == 32:
        register_game_aes_key(_find_game_root_for_pak(pak_path), key)


def resolve_pak_aes_key(
    pak_path: str,
    exe_path: Optional[str] = None,
    explicit_key: Optional[Union[str, bytes]] = None,
) -> Optional[bytes]:
    """الحصول على مفتاح AES-256 لحزمة .pak عبر المفتاح الصريح أو الذاكرة أو ملفات اللعبة التنفيذية."""
    ctx = _build_pak_verify_context(pak_path)
    if ctx is None:
        return None

    cache_key = _pak_cache_key(pak_path)
    game_root = _find_game_root_for_pak(pak_path)

    if explicit_key is not None:
        if isinstance(explicit_key, (bytes, bytearray)):
            raw_key: Optional[bytes] = bytes(explicit_key) if len(explicit_key) == 32 else None
        else:
            raw_key = parse_aes_key_text(str(explicit_key))
        if raw_key and _KeyTester(ctx).test(raw_key):
            cache_pak_aes_key(pak_path, raw_key)
            return raw_key

    with _KEY_CACHE_LOCK:
        has_cached = cache_key in _AES_KEY_CACHE
        cached_val = _AES_KEY_CACHE.get(cache_key)
    if cached_val is not None:
        return cached_val

    reg_key = get_registered_game_aes_key(game_root)
    if reg_key and _KeyTester(ctx).test(reg_key):
        cache_pak_aes_key(pak_path, reg_key)
        return reg_key

    # إعادة فحص ملفات المفاتيح دائماً حتى لو وُجد تخزين سلبي سابق (تجنباً لتسمم الكاش السلبي)
    found: Optional[bytes] = _check_user_key_files(game_root, ctx, container_path=pak_path)
    if found is not None:
        cache_pak_aes_key(pak_path, found)
        return found

    if has_cached:
        return None

    for pe_path in _collect_candidate_pe_files(game_root, exe_path)[:4]:
        found = find_pak_aes_key_in_pe(pe_path, ctx)
        if found is not None:
            break

    cache_pak_aes_key(pak_path, found)
    return found
