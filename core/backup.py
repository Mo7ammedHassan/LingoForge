# -*- coding: utf-8 -*-
"""إدارة النسخ الاحتياطي الآمن والاسترجاع مع التحقق من بصمة SHA-256 ومنع إفساد الأصل."""

from datetime import datetime, timezone
import ctypes
import errno
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import threading
import time
import uuid
from typing import Dict, List, Optional, Tuple


ARABIC_CHARS_RE = re.compile(r"[\u0600-\u06FF\uFE70-\uFEFF]")
TEXT_EXTENSIONS = {".json", ".csv", ".tsv", ".xml", ".ini", ".po", ".pot", ".txt", ".bytes", ".yaml", ".yml", ".rpy"}
COMMIT_TMP_SUFFIX = ".arabic_commit.tmp"
RESTORE_TMP_SUFFIX = ".restore.tmp"

_PROCESS_LOCK_GUARD = threading.Lock()
_PROCESS_LOCK_REFCNTS: Dict[Tuple[str, int], Tuple[int, int]] = {}


def _win_long_path(path: str) -> str:
    """إضافة بادئة المسار الطويل \\\\?\\ على ويندوز عند الاقتراب من حد MAX_PATH دون كسر المسارات القصيرة."""
    if not path or sys.platform != "win32":
        return path
    s = str(path)
    if s.startswith("\\\\?\\") or s.startswith("\\\\.\\"):
        return s
    abs_p = os.path.abspath(s)
    if len(abs_p) < 240:
        return s
    if abs_p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_p[2:]
    return "\\\\?\\" + abs_p


def _win_long_walk_root(path: str) -> str:
    """ضمان بادئة \\\\?\\ عند المرور المتعمق في المجلدات (os.walk/rmtree) تحسباً لمجلدات فرعية تتجاوز MAX_PATH."""
    if not path or sys.platform != "win32":
        return path
    s = str(path)
    if s.startswith("\\\\?\\") or s.startswith("\\\\.\\"):
        return s
    abs_p = os.path.abspath(s)
    if abs_p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_p[2:]
    return "\\\\?\\" + abs_p


def _make_unique_tmp_path(abs_dst: str, tmp_suffix: str) -> str:
    """توليد مسار ملف مؤقت فريد (PID + UUID) مع الحفاظ على اللاحقة المتوقعة للتنظيف."""
    return f"{abs_dst}.{os.getpid()}.{uuid.uuid4().hex[:8]}{tmp_suffix}"


def _is_transient_windows_lock_error(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    winerr = getattr(exc, "winerror", None)
    if winerr in (5, 32, 33):
        return True
    return getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM)


def _replace_with_retry(src: str, dst: str, max_attempts: int = 5) -> None:
    """استبدال ذري مع إعادة محاولة قصيرة لأقفال ويندوز العابرة (Defender/OneDrive)."""
    src_lp = _win_long_path(src)
    dst_lp = _win_long_path(dst)
    last_exc: Optional[OSError] = None
    for attempt in range(max_attempts):
        try:
            _ensure_writable_if_exists(dst_lp)
            os.replace(src_lp, dst_lp)
            return
        except OSError as exc:
            if not _is_transient_windows_lock_error(exc) or attempt + 1 >= max_attempts:
                raise
            last_exc = exc
            time.sleep(0.05 * (2 ** attempt))
    if last_exc is not None:
        raise last_exc


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


def _get_win32_process_start_time(pid: int) -> Tuple[Optional[int], bool]:
    """قراءة وقت إنشاء العملية (64-bit FILETIME) على ويندوز لاكتشاف إعادة استخدام PID."""
    if sys.platform != "win32" or pid <= 0:
        return None, False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_times = kernel32.GetProcessTimes
        get_times.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
            ctypes.POINTER(_FILETIME),
        ]
        get_times.restype = ctypes.c_int

        creation = _FILETIME()
        exit_t = _FILETIME()
        kernel_t = _FILETIME()
        user_t = _FILETIME()

        if pid == os.getpid():
            get_curr = kernel32.GetCurrentProcess
            get_curr.restype = ctypes.c_void_p
            ok = get_times(
                get_curr(),
                ctypes.byref(creation),
                ctypes.byref(exit_t),
                ctypes.byref(kernel_t),
                ctypes.byref(user_t),
            )
            if ok:
                val = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
                return val, False
            return None, False

        open_proc = kernel32.OpenProcess
        open_proc.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        open_proc.restype = ctypes.c_void_p
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_int

        handle = open_proc(0x1000, 0, int(pid))
        if not handle:
            err = ctypes.get_last_error()
            return None, (err == 5)
        try:
            ok = get_times(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_t),
                ctypes.byref(kernel_t),
                ctypes.byref(user_t),
            )
            if not ok:
                return None, False
            val = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
            return val, False
        finally:
            close_handle(handle)
    except Exception:
        return None, False


def _get_win32_boot_unix_time() -> Optional[float]:
    """تقدير وقت إقلاع ويندوز الأخير بالثواني لاكتشاف الأقفال المتبقية قبل إعادة التشغيل."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=False)
        get_tick64 = kernel32.GetTickCount64
        get_tick64.restype = ctypes.c_uint64
        tick_ms = int(get_tick64())
        return time.time() - (tick_ms / 1000.0)
    except Exception:
        return None


def _is_lock_owner_alive(
    existing_pid: int,
    expected_start_time: Optional[int] = None,
    lock_created_at: Optional[str] = None,
) -> bool:
    """التحقق من بقاء صاحب القفل حياً مع رصد إعادة استخدام PID وإعادة تشغيل النظام."""
    if not _is_pid_alive(existing_pid):
        return False
    if sys.platform == "win32":
        if isinstance(expected_start_time, int):
            actual_start, _denied = _get_win32_process_start_time(existing_pid)
            if actual_start is not None:
                # فحص وقت إنشاء العملية أولاً لمنع سرقة القفل بسبب تغيّر ساعة النظام (NTP) ولرصد تكرار PID
                return actual_start == expected_start_time
        if isinstance(lock_created_at, str) and lock_created_at:
            try:
                created_ts = datetime.fromisoformat(
                    lock_created_at.replace("Z", "+00:00")
                ).timestamp()
                boot_ts = _get_win32_boot_unix_time()
                if boot_ts is not None and created_ts < (boot_ts - 5.0):
                    return False
            except Exception:
                pass
    return True


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            open_proc = kernel32.OpenProcess
            open_proc.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            open_proc.restype = ctypes.c_void_p
            get_exit_code = kernel32.GetExitCodeProcess
            get_exit_code.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            get_exit_code.restype = ctypes.c_int
            close_handle = kernel32.CloseHandle
            close_handle.argtypes = [ctypes.c_void_p]
            close_handle.restype = ctypes.c_int

            handle = open_proc(0x1000, 0, int(pid))
            if not handle:
                err = ctypes.get_last_error()
                return err == 5  # ERROR_ACCESS_DENIED => process exists
            try:
                exit_code = ctypes.c_ulong(0)
                ok = get_exit_code(handle, ctypes.byref(exit_code))
                if not ok:
                    return True
                return exit_code.value == 259  # STILL_ACTIVE
            finally:
                close_handle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


class GameProcessLock:
    """قفل متزامن لكل مجلد لعبة لمنع تشغيل عمليتي تعريب متداخلتين على نفس اللعبة."""

    LOCK_FILENAME = "process.lock"

    def __init__(self, game_dir: str) -> None:
        self.game_dir = os.path.abspath(game_dir)
        self._lock_key = (os.path.normcase(self.game_dir), os.getpid())
        self.lock_path = os.path.join(
            BackupManager.get_state_dir(self.game_dir), self.LOCK_FILENAME
        )
        self._acquired = False

    def __enter__(self) -> "GameProcessLock":
        tid = threading.get_ident()
        with _PROCESS_LOCK_GUARD:
            cur_entry = _PROCESS_LOCK_REFCNTS.get(self._lock_key)
            if cur_entry is not None:
                owner_tid, cur_cnt = cur_entry
                if owner_tid != tid:
                    raise RuntimeError(
                        f"توجد جلسة تعريب أخرى نشطة حالياً على نفس مجلد اللعبة (TID={owner_tid})."
                    )
                _PROCESS_LOCK_REFCNTS[self._lock_key] = (tid, cur_cnt + 1)
                self._acquired = True
                return self

            os.makedirs(_win_long_path(os.path.dirname(self.lock_path)), exist_ok=True)
            for _ in range(6):
                try:
                    fd = os.open(_win_long_path(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    try:
                        proc_start, _ = _get_win32_process_start_time(os.getpid())
                        lock_meta = {
                            "pid": os.getpid(),
                            "tid": tid,
                            "created_at": datetime.now(timezone.utc).isoformat(),
                        }
                        if proc_start is not None:
                            lock_meta["proc_start_time"] = proc_start
                        payload = json.dumps(lock_meta).encode("utf-8")
                        os.write(fd, payload)
                    finally:
                        os.close(fd)
                    _PROCESS_LOCK_REFCNTS[self._lock_key] = (tid, 1)
                    self._acquired = True
                    return self
                except FileExistsError:
                    existing_pid: Optional[int] = None
                    existing_start: Optional[int] = None
                    existing_created_at: Optional[str] = None
                    try:
                        with open(_win_long_path(self.lock_path), "r", encoding="utf-8") as f:
                            data = json.load(f)
                        if isinstance(data, dict) and isinstance(data.get("pid"), int):
                            existing_pid = int(data["pid"])
                            if isinstance(data.get("proc_start_time"), int):
                                existing_start = int(data["proc_start_time"])
                            if isinstance(data.get("created_at"), str):
                                existing_created_at = data["created_at"]
                    except Exception:
                        existing_pid = None

                    if existing_pid is not None and _is_lock_owner_alive(
                        existing_pid,
                        expected_start_time=existing_start,
                        lock_created_at=existing_created_at,
                    ):
                        raise RuntimeError(
                            f"توجد جلسة تعريب أخرى نشطة حالياً على نفس مجلد اللعبة (PID={existing_pid})."
                        )
                    if existing_pid is None:
                        try:
                            if (time.time() - os.path.getmtime(_win_long_path(self.lock_path))) < 1.0:
                                time.sleep(0.05)
                                continue
                        except OSError:
                            pass
                    try:
                        os.remove(_win_long_path(self.lock_path))
                    except OSError:
                        time.sleep(0.05)

            raise RuntimeError("تعذر الحصول على قفل الجلسة لمجلد اللعبة؛ حاول مجدداً بعد لحظة.")

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self._acquired:
            return
        tid = threading.get_ident()
        with _PROCESS_LOCK_GUARD:
            cur_entry = _PROCESS_LOCK_REFCNTS.get(self._lock_key)
            if cur_entry is not None:
                owner_tid, cur_cnt = cur_entry
                if owner_tid == tid and cur_cnt > 1:
                    _PROCESS_LOCK_REFCNTS[self._lock_key] = (tid, cur_cnt - 1)
                    self._acquired = False
                    return
                if owner_tid == tid:
                    _PROCESS_LOCK_REFCNTS.pop(self._lock_key, None)
            lock_lp = _win_long_path(self.lock_path)
            if os.path.isfile(lock_lp):
                try:
                    with open(lock_lp, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    owner = data.get("pid") if isinstance(data, dict) else None
                except Exception:
                    owner = os.getpid()
                if owner in (None, os.getpid()):
                    _remove_file_force(lock_lp)
                    lock_dir_lp = _win_long_path(os.path.dirname(self.lock_path))
                    try:
                        if os.path.isdir(lock_dir_lp) and not os.listdir(lock_dir_lp):
                            os.rmdir(lock_dir_lp)
                    except OSError:
                        pass
        self._acquired = False


def _ensure_writable_if_exists(path: str) -> None:
    """إزالة سمة القراءة فقط مؤقتاً قبل الاستبدال أو الحذف على ويندوز."""
    lp = _win_long_path(path)
    if os.path.exists(lp):
        try:
            os.chmod(lp, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass


def _remove_file_force(path: str) -> None:
    """حذف ملف بأمان مع إزالة سمة القراءة فقط إن وُجدت."""
    lp = _win_long_path(path)
    try:
        _ensure_writable_if_exists(lp)
        os.remove(lp)
    except OSError:
        pass


def atomic_write_bytes(file_path: str, data: bytes, tmp_suffix: str = ".tmp") -> None:
    """كتابة بايتات ذرياً مع flush و fsync قبل الاستبدال لضمان عدم التلف عند انقطاع الكهرباء."""
    abs_dst = os.path.abspath(file_path)
    parent = os.path.dirname(abs_dst)
    if parent:
        os.makedirs(_win_long_path(parent), exist_ok=True)
    tmp_path = _make_unique_tmp_path(abs_dst, tmp_suffix)
    tmp_lp = _win_long_path(tmp_path)
    try:
        with open(tmp_lp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp_path, abs_dst)
    except Exception:
        if os.path.exists(tmp_lp):
            _remove_file_force(tmp_lp)
        raise


def atomic_write_text(
    file_path: str,
    text: str,
    encoding: str = "utf-8",
    newline: Optional[str] = None,
    tmp_suffix: str = ".tmp",
) -> None:
    """كتابة نص ذرياً مع flush و fsync قبل الاستبدال."""
    abs_dst = os.path.abspath(file_path)
    parent = os.path.dirname(abs_dst)
    if parent:
        os.makedirs(_win_long_path(parent), exist_ok=True)
    tmp_path = _make_unique_tmp_path(abs_dst, tmp_suffix)
    tmp_lp = _win_long_path(tmp_path)
    try:
        with open(tmp_lp, "w", encoding=encoding, newline=newline) as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp_path, abs_dst)
    except Exception:
        if os.path.exists(tmp_lp):
            _remove_file_force(tmp_lp)
        raise


def atomic_copy_file(src_path: str, dst_path: str, tmp_suffix: str = ".tmp") -> None:
    """نسخ ملف ذرياً مع flush و fsync على الملف المؤقت قبل الاستبدال."""
    abs_src = os.path.abspath(src_path)
    abs_dst = os.path.abspath(dst_path)
    parent = os.path.dirname(abs_dst)
    if parent:
        os.makedirs(_win_long_path(parent), exist_ok=True)
    tmp_path = _make_unique_tmp_path(abs_dst, tmp_suffix)
    src_lp = _win_long_path(abs_src)
    tmp_lp = _win_long_path(tmp_path)
    try:
        with open(src_lp, "rb") as src_f, open(tmp_lp, "wb") as dst_f:
            while True:
                chunk = src_f.read(65536)
                if not chunk:
                    break
                dst_f.write(chunk)
            dst_f.flush()
            os.fsync(dst_f.fileno())
        try:
            shutil.copystat(src_lp, tmp_lp)
        except OSError:
            pass
        _replace_with_retry(tmp_path, abs_dst)
    except Exception:
        if os.path.exists(tmp_lp):
            _remove_file_force(tmp_lp)
        raise


def compute_sha256(file_path: str) -> str:
    """حساب بصمة SHA-256 للملف."""
    digest = hashlib.sha256()
    with open(_win_long_path(file_path), "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def calculate_arabic_ratio(text: str) -> float:
    """حساب نسبة الحروف العربية مقارنة بإجمالي الأحرف غير الفراغية."""
    if not text:
        return 0.0
    non_ws = re.sub(r"\s+", "", text)
    if not non_ws:
        return 0.0
    arabic_count = len(ARABIC_CHARS_RE.findall(non_ws))
    return arabic_count / len(non_ws)


def is_file_likely_arabic(file_path: str, threshold: float = 0.05) -> bool:
    """التحقق مما إذا كان الملف النصي (أو .locres / .bak) يحتوي نسبة حروف عربية تتجاوز العتبة."""
    file_lp = _win_long_path(file_path)
    check_name = file_path[:-4] if file_path.lower().endswith(".bak") else file_path
    ext = os.path.splitext(check_name)[1].lower()
    if ext == ".locres":
        try:
            from formats.locres_handler import parse_locres_bytes

            with open(file_lp, "rb") as f:
                locres = parse_locres_bytes(f.read())
            samples = [
                entry.text
                for ns in locres.namespaces
                for entry in ns.entries
                if entry.text
            ][:120]
            return calculate_arabic_ratio("\n".join(samples)) > threshold
        except Exception:
            return False

    if ext in (".csv", ".tsv"):
        try:
            from formats.csv_handler import CsvFormatHandler

            csv_doc = CsvFormatHandler().load(file_lp)
            raw_csv = csv_doc.raw_data if isinstance(csv_doc.raw_data, dict) else {}
            ar_col = raw_csv.get("arabic_col_idx")
            target_cols = raw_csv.get("target_cols") or []
            if (ar_col is not None and ar_col not in target_cols) or raw_csv.get("has_arabic_col"):
                source_samples = [val for _, _, val in csv_doc.entries[:200] if val]
                return calculate_arabic_ratio("\n".join(source_samples)) > threshold
        except Exception:
            pass

    if ext not in TEXT_EXTENSIONS:
        return False
    try:
        from formats.base import detect_bytes_encoding

        file_size = os.path.getsize(file_lp)
        with open(file_lp, "rb") as f:
            if file_size <= 200_000:
                raw = f.read(200_000)
                enc = detect_bytes_encoding(raw)
                sample = raw.decode(enc, errors="replace")
            else:
                head = f.read(80_000)
                enc = detect_bytes_encoding(head, is_truncated=True)
                mid_off = max(0, (file_size // 2) - 30_000) & ~3
                f.seek(mid_off)
                mid = f.read(60_000)
                end_off = max(0, file_size - 60_000) & ~3
                f.seek(end_off)
                tail = f.read(60_000)
                sample = "\n".join(
                    chunk.decode(enc, errors="replace") for chunk in (head, mid, tail)
                )
        return calculate_arabic_ratio(sample) > threshold
    except OSError:
        return False


class BackupManager:
    """مدير النسخ الاحتياطي والاسترجاع لمجلد اللعبة."""

    STATE_DIR_NAME = ".arabic_translator"
    MANIFEST_NAME = "backup_manifest.json"

    @classmethod
    def get_state_dir(cls, game_dir: str) -> str:
        return os.path.join(os.path.abspath(game_dir), cls.STATE_DIR_NAME)

    @classmethod
    def get_manifest_path(cls, game_dir: str) -> str:
        return os.path.join(cls.get_state_dir(game_dir), cls.MANIFEST_NAME)

    @classmethod
    def load_manifest(cls, game_dir: str) -> Dict:
        manifest_path = cls.get_manifest_path(game_dir)
        prev_path = manifest_path + ".prev"
        for candidate in (manifest_path, prev_path):
            cand_lp = _win_long_path(candidate)
            if not os.path.exists(cand_lp):
                continue
            try:
                with open(cand_lp, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    data.setdefault("files", {})
                    data.setdefault("created_files", [])
                    return data
            except Exception:
                continue
        return {
            "game_dir": os.path.abspath(game_dir),
            "files": {},
            "created_files": [],
        }

    @classmethod
    def save_manifest(cls, game_dir: str, manifest: Dict) -> None:
        state_dir = cls.get_state_dir(game_dir)
        os.makedirs(_win_long_path(state_dir), exist_ok=True)
        manifest_path = cls.get_manifest_path(game_dir)
        manifest_lp = _win_long_path(manifest_path)
        if os.path.isfile(manifest_lp):
            try:
                with open(manifest_lp, "r", encoding="utf-8") as f:
                    existing = json.load(f)
                if isinstance(existing, dict):
                    atomic_copy_file(manifest_path, manifest_path + ".prev", tmp_suffix=".prev.tmp")
            except Exception:
                pass
        atomic_write_text(
            manifest_path,
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
            tmp_suffix=".tmp",
        )

    @classmethod
    def make_manifest_key(cls, game_dir: str, target_path: str) -> Tuple[str, str]:
        """إرجاع (مفتاح السجل, المسار النسبي للنسخة الداخلية) مع دعم المسارات خارج مجلد اللعبة."""
        abs_game = os.path.abspath(game_dir)
        abs_target = os.path.abspath(target_path)
        try:
            rel = os.path.relpath(abs_target, abs_game)
            if rel != ".." and not rel.startswith(".." + os.sep) and not os.path.isabs(rel):
                return rel, rel
        except ValueError:
            pass
        digest = hashlib.sha1(os.path.normcase(abs_target).encode("utf-8")).hexdigest()[:12]
        internal_rel = os.path.join("_external", f"{digest}_{os.path.basename(abs_target)}")
        return abs_target, internal_rel

    @staticmethod
    def _manifest_has_file_key(files_map: Dict, rel_path: str) -> bool:
        target_norm = os.path.normcase(str(rel_path))
        return any(os.path.normcase(str(k)) == target_norm for k in files_map.keys())

    @classmethod
    def backup_file(cls, game_dir: str, target_path: str) -> Tuple[Optional[str], List[str]]:
        """إنشاء نسخة احتياطية آمنة مع منع الكتابة فوق ملف .bak أصلي بنسخة معرّبة."""
        warnings: List[str] = []
        abs_game = os.path.abspath(game_dir)
        abs_target = os.path.abspath(target_path)
        abs_target_lp = _win_long_path(abs_target)
        if not os.path.exists(abs_target_lp):
            raise FileNotFoundError(f"الملف غير موجود لأخذ نسخة احتياطية: {abs_target}")

        rel_path, internal_rel = cls.make_manifest_key(abs_game, abs_target)
        is_external = os.path.isabs(rel_path)
        bak_path = abs_target + ".bak"
        internal_backup_path = os.path.join(cls.get_state_dir(abs_game), "backups", internal_rel)
        os.makedirs(_win_long_path(os.path.dirname(internal_backup_path)), exist_ok=True)

        manifest = cls.load_manifest(abs_game)
        files_map = manifest.setdefault("files", {})
        already_tracked = cls._manifest_has_file_key(files_map, rel_path)
        target_is_arabic = is_file_likely_arabic(abs_target_lp)

        if target_is_arabic:
            warnings.append(
                f"تحذير: الملف '{rel_path}' يحتوي حروفاً عربية (>5%) وقد يكون معرّباً مسبقاً."
            )

        chosen_backup: Optional[str] = None
        bak_created_by_tool = False
        if is_external:
            if not already_tracked or not os.path.exists(_win_long_path(internal_backup_path)):
                atomic_copy_file(abs_target, internal_backup_path)
            chosen_backup = internal_backup_path
        elif os.path.exists(_win_long_path(bak_path)):
            # لا نكتب أبداً فوق ملف .bak موجود مسبقاً لحماية النسخة الإنجليزية الأصلية
            chosen_backup = bak_path
            if not os.path.exists(_win_long_path(internal_backup_path)) and not is_file_likely_arabic(_win_long_path(bak_path)):
                atomic_copy_file(bak_path, internal_backup_path)
        elif target_is_arabic:
            # نحفظ الحالة الحالية في أرشيف داخلي دون تلويث مسمى .bak
            pre_arabic_path = internal_backup_path + ".pre_arabic"
            if not os.path.exists(_win_long_path(pre_arabic_path)):
                atomic_copy_file(abs_target, pre_arabic_path)
            chosen_backup = pre_arabic_path
            warnings.append(
                f"تم حفظ لقطة '{rel_path}' كنسخة مؤقتة دون إنشاء .bak لاحتوائها على عربية مسبقاً."
            )
        else:
            atomic_copy_file(abs_target, bak_path)
            atomic_copy_file(abs_target, internal_backup_path)
            chosen_backup = bak_path
            bak_created_by_tool = True

        if not already_tracked:
            chosen_lp = _win_long_path(chosen_backup)
            source_for_hash = chosen_lp if os.path.exists(chosen_lp) else abs_target_lp
            internal_lp = _win_long_path(internal_backup_path)
            files_map[rel_path] = {
                "original_path": abs_target,
                "backup_path": chosen_backup,
                "internal_backup_path": internal_backup_path if os.path.exists(internal_lp) else chosen_backup,
                "internal_backup_rel": internal_rel,
                "bak_created_by_tool": bak_created_by_tool,
                "is_pre_arabic_backup": bool(chosen_backup and chosen_backup.endswith(".pre_arabic")),
                "sha256": compute_sha256(source_for_hash),
                "was_arabic_at_backup": target_is_arabic,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            cls.save_manifest(abs_game, manifest)

        return chosen_backup, warnings

    @classmethod
    def _resolve_entry_paths(
        cls, abs_game: str, rel_path: str, meta: Dict
    ) -> Tuple[str, List[str], Optional[str], List[str]]:
        """حل مسارات الأصل والنسخ الاحتياطية نسبياً لمجلد اللعبة الحالي لحماية النقل والنسخ."""
        is_external = os.path.isabs(rel_path)
        if not is_external:
            orig_path = os.path.normpath(os.path.join(abs_game, rel_path))
            bak_path = orig_path + ".bak"
            internal_rel = meta.get("internal_backup_rel") or rel_path
            internal_path = os.path.normpath(
                os.path.join(cls.get_state_dir(abs_game), "backups", internal_rel)
            )
            pre_arabic_path = internal_path + ".pre_arabic"
            is_pre_arabic = bool(
                meta.get("is_pre_arabic_backup")
                or str(meta.get("backup_path") or "").endswith(".pre_arabic")
            )
            if is_pre_arabic:
                candidates = [pre_arabic_path, internal_path, bak_path]
            else:
                candidates = [bak_path, internal_path]

            bak_flag = meta.get("bak_created_by_tool")
            if bak_flag is None:
                bak_flag = not bool(meta.get("was_arabic_at_backup", False))
            bak_to_clean = bak_path if bak_flag else None
            internals_to_clean = [internal_path, pre_arabic_path]
            return orig_path, candidates, bak_to_clean, internals_to_clean

        # الملفات الخارجية (مثل %LOCALAPPDATA%\...\Saved\Config\...)
        orig_path = meta.get("original_path") or rel_path
        internal_rel = meta.get("internal_backup_rel") or cls.make_manifest_key(abs_game, orig_path)[1]
        internal_path = os.path.normpath(
            os.path.join(cls.get_state_dir(abs_game), "backups", internal_rel)
        )
        candidates: List[str] = [internal_path]
        for legacy_key in ("internal_backup_path", "backup_path"):
            lp = meta.get(legacy_key)
            if lp and lp not in candidates:
                candidates.append(lp)
        return orig_path, candidates, None, [internal_path]

    @classmethod
    def register_created_file(cls, game_dir: str, created_path: str) -> None:
        """تسجيل ملف مضاف حديثاً (لم يكن موجوداً أصلاً) ليُحذف عند الاسترجاع الكامل."""
        abs_game = os.path.abspath(game_dir)
        abs_created = os.path.abspath(created_path)
        rel_path, _ = cls.make_manifest_key(abs_game, abs_created)

        manifest = cls.load_manifest(abs_game)
        files_map = manifest.setdefault("files", {})
        if cls._manifest_has_file_key(files_map, rel_path):
            return

        created_list = manifest.setdefault("created_files", [])
        rel_norm = os.path.normcase(rel_path)
        if not any(os.path.normcase(p) == rel_norm for p in created_list):
            created_list.append(rel_path)
            cls.save_manifest(abs_game, manifest)

    @classmethod
    def track_target_before_write(cls, game_dir: str, target_path: str) -> None:
        """نسخ الملف احتياطياً إذا كان أصلياً، أو تسجيله كملف مضاف دون إنشاء .bak لملف أضافته الأداة."""
        abs_game = os.path.abspath(game_dir)
        abs_target = os.path.abspath(target_path)
        rel_path, _ = cls.make_manifest_key(abs_game, abs_target)
        manifest = cls.load_manifest(abs_game)
        files_map = manifest.get("files", {})
        created_lower = {os.path.normcase(p) for p in manifest.get("created_files", [])}
        if os.path.exists(_win_long_path(abs_target)) and (
            cls._manifest_has_file_key(files_map, rel_path)
            or os.path.normcase(rel_path) not in created_lower
        ):
            cls.backup_file(abs_game, abs_target)
        else:
            cls.register_created_file(abs_game, abs_target)

    @classmethod
    def get_backup_summary(cls, game_dir: str) -> Dict[str, object]:
        """فحص وجود نسخة احتياطية فعّالة محفوظة لمجلد اللعبة حتى بعد إعادة تشغيل البرنامج."""
        abs_game = os.path.abspath(game_dir)
        manifest_path = cls.get_manifest_path(abs_game)
        if not os.path.isfile(_win_long_path(manifest_path)) and not os.path.isfile(_win_long_path(manifest_path + ".prev")):
            return {
                "has_backup": False,
                "replaced_count": 0,
                "created_count": 0,
                "files": [],
                "created_files": [],
            }
        try:
            manifest = cls.load_manifest(abs_game)
        except Exception:
            return {
                "has_backup": False,
                "replaced_count": 0,
                "created_count": 0,
                "files": [],
                "created_files": [],
            }

        active_files: List[str] = []
        for rel_path, meta in manifest.get("files", {}).items():
            _, candidates, _, _ = cls._resolve_entry_paths(abs_game, rel_path, meta)
            if any(p and os.path.exists(_win_long_path(p)) for p in candidates):
                active_files.append(rel_path)

        active_created: List[str] = []
        for rel_path in manifest.get("created_files", []):
            target = rel_path if os.path.isabs(rel_path) else os.path.join(abs_game, rel_path)
            if os.path.exists(_win_long_path(target)):
                active_created.append(rel_path)

        return {
            "has_backup": bool(active_files or active_created),
            "replaced_count": len(active_files),
            "created_count": len(active_created),
            "files": active_files,
            "created_files": active_created,
        }

    @classmethod
    def has_translation_cache(cls, game_dir: str) -> bool:
        """التحقق من وجود ملف كاش ترجمة محفوظ (أو ملحقاته) داخل مجلد حالة اللعبة."""
        state_dir = cls.get_state_dir(os.path.abspath(game_dir))
        cache_path = os.path.join(state_dir, "translation_cache.json")
        return any(
            os.path.isfile(_win_long_path(p))
            for p in (cache_path, cache_path + ".prev", cache_path + ".wal.jsonl")
        )

    @classmethod
    def _cleanup_empty_state_dir(cls, game_dir: str) -> None:
        """حذف سجل النسخ الفارغ ومجلد .arabic_translator إذا لم يتبق فيه بيانات."""
        abs_game = os.path.abspath(game_dir)
        state_dir = cls.get_state_dir(abs_game)
        state_dir_lp = _win_long_path(state_dir)
        if not os.path.isdir(state_dir_lp):
            return

        manifest = cls.load_manifest(abs_game)
        if not manifest.get("files") and not manifest.get("created_files"):
            manifest_path = cls.get_manifest_path(abs_game)
            for mpath in (manifest_path, manifest_path + ".prev", manifest_path + ".tmp"):
                mpath_lp = _win_long_path(mpath)
                if os.path.isfile(mpath_lp):
                    try:
                        _ensure_writable_if_exists(mpath_lp)
                        os.remove(mpath_lp)
                    except OSError:
                        pass

        backups_dir = os.path.join(state_dir, "backups")
        backups_lp = _win_long_path(backups_dir)
        if os.path.isdir(backups_lp):
            for root, _dirs, files in os.walk(_win_long_walk_root(backups_dir), topdown=False):
                if not files:
                    try:
                        if not os.listdir(root):
                            os.rmdir(root)
                    except OSError:
                        pass
            if os.path.isdir(backups_lp):
                try:
                    if not os.listdir(backups_lp):
                        os.rmdir(backups_lp)
                except OSError:
                    pass

        try:
            if not os.listdir(state_dir_lp):
                os.rmdir(state_dir_lp)
        except OSError:
            pass

    @classmethod
    def clear_translation_cache(cls, game_dir: str) -> bool:
        """حذف ملف كاش الترجمة وملفاته المساعدة من مجلد حالة اللعبة."""
        cache_path = os.path.join(
            cls.get_state_dir(os.path.abspath(game_dir)), "translation_cache.json"
        )
        removed_any = False
        for cpath in (
            cache_path,
            cache_path + ".prev",
            cache_path + ".tmp",
            cache_path + ".wal.jsonl",
        ):
            cpath_lp = _win_long_path(cpath)
            if os.path.isfile(cpath_lp):
                try:
                    _ensure_writable_if_exists(cpath_lp)
                    os.remove(cpath_lp)
                    removed_any = True
                except OSError:
                    pass
        cls._cleanup_empty_state_dir(game_dir)
        return removed_any

    @classmethod
    def rollback(cls, game_dir: str, clear_cache: bool = False) -> Tuple[List[str], List[str]]:
        """استرجاع جميع الملفات المعدّلة وحذف الملفات المضافة المسجلة في backup_manifest.json."""
        abs_game = os.path.abspath(game_dir)
        manifest = cls.load_manifest(abs_game)
        files_map = manifest.get("files", {})
        created_list = list(manifest.get("created_files", []))
        restored: List[str] = []
        warnings: List[str] = []
        had_cache = bool(clear_cache and cls.has_translation_cache(abs_game))

        if not files_map and not created_list:
            for st_name in ("unreal_staging", "renpy_staging"):
                staging_dir = os.path.join(cls.get_state_dir(abs_game), st_name)
                staging_lp = _win_long_walk_root(staging_dir)
                if os.path.isdir(staging_lp):
                    shutil.rmtree(staging_lp, ignore_errors=True)
            if clear_cache:
                TransactionJournal.clear_session(abs_game, clear_cache=True)
                if had_cache and not cls.has_translation_cache(abs_game):
                    restored.append("حذف (كاش الترجمة): translation_cache.json")
            cls._cleanup_empty_state_dir(abs_game)
            warnings.append("لا يوجد سجل نسخ احتياطي (backup_manifest.json) داخل مجلد اللعبة.")
            return restored, warnings

        remaining_files: Dict = {}
        for rel_path, meta in files_map.items():
            orig_path, candidates, bak_to_clean, internals_to_clean = cls._resolve_entry_paths(
                abs_game, rel_path, meta
            )
            src = next((p for p in candidates if p and os.path.exists(_win_long_path(p))), None)
            if not src:
                warnings.append(f"تعذر العثور على النسخة الاحتياطية للملف: {rel_path}")
                remaining_files[rel_path] = meta
                continue
            try:
                orig_parent = os.path.dirname(orig_path)
                if orig_parent:
                    os.makedirs(_win_long_path(orig_parent), exist_ok=True)
                atomic_copy_file(src, orig_path, tmp_suffix=RESTORE_TMP_SUFFIX)
            except OSError as exc:
                warnings.append(f"تعذر استعادة الملف '{rel_path}': {exc}")
                remaining_files[rel_path] = meta
                continue

            restored.append(rel_path)
            for clean_p in ([bak_to_clean] if bak_to_clean else []) + internals_to_clean:
                clean_lp = _win_long_path(clean_p) if clean_p else ""
                if clean_lp and os.path.isfile(clean_lp):
                    try:
                        _ensure_writable_if_exists(clean_lp)
                        os.remove(clean_lp)
                    except OSError:
                        pass

        remaining_created: List[str] = []
        for rel_path in created_list:
            target = rel_path if os.path.isabs(rel_path) else os.path.join(abs_game, rel_path)
            target_lp = _win_long_path(target)
            if os.path.exists(target_lp):
                try:
                    _ensure_writable_if_exists(target_lp)
                    os.remove(target_lp)
                    restored.append(f"حذف (مضاف): {rel_path}")
                    if rel_path.lower().endswith("arabic_ue_font.ini"):
                        _remove_file_force(os.path.join(os.path.dirname(target), "arabic_ue_font.log"))
                except OSError as exc:
                    warnings.append(f"تعذر حذف الملف المضاف '{rel_path}': {exc}")
                    remaining_created.append(rel_path)

        for log_name in (
            "arabic_font_log.txt",
            "arabic_translator_log.txt",
            "arabic_captured_texts.txt",
            "arabic_renpy_log.txt",
            "arabic_ue_font.log",
        ):
            log_path = _win_long_path(os.path.join(abs_game, log_name))
            if os.path.isfile(log_path):
                try:
                    os.remove(log_path)
                except OSError:
                    pass

        for root, dirs, files in os.walk(_win_long_walk_root(abs_game)):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
            for fname in files:
                if fname.endswith((COMMIT_TMP_SUFFIX, RESTORE_TMP_SUFFIX)):
                    _remove_file_force(os.path.join(root, fname))

        manifest["files"] = remaining_files
        manifest["created_files"] = remaining_created
        cls.save_manifest(abs_game, manifest)
        TransactionJournal.clear_session(abs_game, clear_cache=clear_cache)
        if had_cache:
            if not cls.has_translation_cache(abs_game):
                restored.append("حذف (كاش الترجمة): translation_cache.json")
            else:
                warnings.append("تعذر حذف بعض ملفات كاش الترجمة (translation_cache.json).")

        for st_name in ("unreal_staging", "renpy_staging"):
            staging_dir = os.path.join(cls.get_state_dir(abs_game), st_name)
            staging_lp = _win_long_walk_root(staging_dir)
            if os.path.isdir(staging_lp):
                shutil.rmtree(staging_lp, ignore_errors=True)

        cls._cleanup_empty_state_dir(abs_game)
        return restored, warnings


class TransactionJournal:
    """سجل الجلسات والالتزام المرحلي لحماية اللعبة من انقطاع الكهرباء وحفظ التقدم."""

    SESSION_FILE_NAME = "session_state.json"
    STAGING_DIR_NAME = "staging"
    TMP_CLEANUP_MARKER = "needs_tmp_cleanup"

    @classmethod
    def mark_tmp_cleanup_needed(cls, game_dir: str) -> None:
        marker_path = _win_long_path(
            os.path.join(BackupManager.get_state_dir(game_dir), cls.TMP_CLEANUP_MARKER)
        )
        os.makedirs(_win_long_path(os.path.dirname(marker_path)), exist_ok=True)
        try:
            with open(marker_path, "w", encoding="utf-8") as f:
                f.write("1\n")
        except OSError:
            pass

    @classmethod
    def clear_tmp_cleanup_marker(cls, game_dir: str) -> None:
        marker_path = _win_long_path(
            os.path.join(BackupManager.get_state_dir(game_dir), cls.TMP_CLEANUP_MARKER)
        )
        if os.path.isfile(marker_path):
            try:
                os.remove(marker_path)
            except OSError:
                pass

    @classmethod
    def get_session_path(cls, game_dir: str) -> str:
        return os.path.join(BackupManager.get_state_dir(game_dir), cls.SESSION_FILE_NAME)

    @classmethod
    def get_staging_dir(cls, game_dir: str) -> str:
        return os.path.join(BackupManager.get_state_dir(game_dir), cls.STAGING_DIR_NAME)

    @classmethod
    def load_session(cls, game_dir: str) -> Optional[Dict]:
        session_path = cls.get_session_path(game_dir)
        for candidate in (session_path, session_path + ".prev"):
            cand_lp = _win_long_path(candidate)
            if not os.path.isfile(cand_lp):
                continue
            try:
                with open(cand_lp, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except Exception:
                continue
        return None

    @classmethod
    def save_session(cls, game_dir: str, state: Dict, write_prev: bool = True) -> None:
        state_copy = dict(state)
        state_copy["updated_at"] = datetime.now(timezone.utc).isoformat()
        session_path = cls.get_session_path(game_dir)
        session_lp = _win_long_path(session_path)
        if write_prev and os.path.isfile(session_lp):
            try:
                if os.path.getsize(session_lp) > 2:
                    atomic_copy_file(session_path, session_path + ".prev", tmp_suffix=".prev.tmp")
            except Exception:
                pass
        atomic_write_text(
            session_path,
            json.dumps(state_copy, ensure_ascii=False, indent=2),
            encoding="utf-8",
            tmp_suffix=".tmp",
        )

    @classmethod
    def clear_session(cls, game_dir: str, clear_cache: bool = False) -> None:
        session_path = cls.get_session_path(game_dir)
        for path in (session_path, session_path + ".prev", session_path + ".tmp"):
            path_lp = _win_long_path(path)
            if os.path.isfile(path_lp):
                try:
                    os.remove(path_lp)
                except OSError:
                    pass
        cls.clear_tmp_cleanup_marker(game_dir)
        staging_dir = cls.get_staging_dir(game_dir)
        staging_lp = _win_long_walk_root(staging_dir)
        if os.path.isdir(staging_lp):
            shutil.rmtree(staging_lp, ignore_errors=True)
        if clear_cache:
            BackupManager.clear_translation_cache(game_dir)

    @classmethod
    def get_interrupted_session_summary(cls, game_dir: str) -> Dict[str, object]:
        abs_game = os.path.abspath(game_dir)
        session = cls.load_session(abs_game)
        cache_path = os.path.join(
            BackupManager.get_state_dir(abs_game), "translation_cache.json"
        )
        cached_count = 0
        if any(
            os.path.isfile(_win_long_path(p))
            for p in (cache_path, cache_path + ".prev", cache_path + ".wal.jsonl")
        ):
            try:
                from translators.google_batch import GoogleBatchTranslator

                cached_count = len(GoogleBatchTranslator._load_cache(cache_path))
            except Exception:
                cached_count = 0

        if not session:
            return {
                "has_interrupted": False,
                "status": "",
                "game_untouched": True,
                "needs_recovery": False,
                "total_unique_lines": 0,
                "cached_lines": cached_count,
                "completed_lines": 0,
                "percent": 0,
                "targets": [],
                "updated_at": "",
            }

        status = str(session.get("status") or "")
        has_interrupted = status in ("translating", "staging", "committing", "paused")
        needs_recovery = status == "committing"
        game_untouched = status in ("translating", "staging", "paused")
        total_unique = int(session.get("total_unique_lines") or 0)
        recorded_completed = int(session.get("completed_lines") or 0)
        if total_unique > 0:
            completed = max(recorded_completed, min(total_unique, cached_count))
            completed = min(completed, total_unique)
            percent = int(round((completed / total_unique) * 100))
        else:
            completed = max(recorded_completed, cached_count)
            percent = 100 if completed > 0 else 0

        return {
            "has_interrupted": has_interrupted,
            "status": status,
            "game_untouched": game_untouched,
            "needs_recovery": needs_recovery,
            "total_unique_lines": total_unique,
            "cached_lines": cached_count,
            "completed_lines": completed,
            "percent": percent,
            "targets": list(session.get("targets") or []),
            "updated_at": str(session.get("updated_at") or ""),
        }

    @classmethod
    def _cleanup_targeted_tmp_files(cls, abs_game: str, session: Optional[Dict]) -> None:
        """تنظيف الملفات المؤقتة في مجلدات الأهداف المسجلة دون مسح شجرة اللعبة كاملة."""
        dirs_to_check = set()
        if isinstance(session, dict):
            for t in session.get("targets") or ():
                if isinstance(t, dict) and t.get("relative_path"):
                    rel = str(t["relative_path"]).lstrip("\\/")
                    p = _win_long_path(os.path.dirname(os.path.join(abs_game, rel)))
                    if os.path.isdir(p):
                        dirs_to_check.add(p)
        manifest = BackupManager.load_manifest(abs_game)
        for rel_path, meta in (manifest.get("files") or {}).items():
            orig = meta.get("original_path") if isinstance(meta, dict) else None
            p = _win_long_path(os.path.dirname(orig or os.path.join(abs_game, rel_path)))
            if p and os.path.isdir(p):
                dirs_to_check.add(p)
        for d in dirs_to_check:
            try:
                for fname in os.listdir(d):
                    if fname.endswith((COMMIT_TMP_SUFFIX, RESTORE_TMP_SUFFIX)):
                        _remove_file_force(os.path.join(d, fname))
            except OSError:
                pass

    @classmethod
    def recover_if_interrupted_commit(cls, game_dir: str) -> Tuple[bool, List[str], List[str]]:
        abs_game = os.path.abspath(game_dir)
        state_dir = BackupManager.get_state_dir(abs_game)
        marker_path = _win_long_path(os.path.join(state_dir, cls.TMP_CLEANUP_MARKER))
        has_marker = os.path.isfile(marker_path)
        session = cls.load_session(abs_game)
        if not session and not has_marker:
            return False, [], []

        status = str(session.get("status") or "") if isinstance(session, dict) else ""
        if has_marker or status == "committing":
            for root, dirs, files in os.walk(_win_long_walk_root(abs_game)):
                dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
                for fname in files:
                    if fname.endswith((COMMIT_TMP_SUFFIX, RESTORE_TMP_SUFFIX)):
                        _remove_file_force(os.path.join(root, fname))
        elif session:
            cls._cleanup_targeted_tmp_files(abs_game, session)

        if not session:
            cls.clear_tmp_cleanup_marker(abs_game)
            return False, [], []

        if status == "committing":
            restored, warnings = BackupManager.rollback(abs_game)
            cls.clear_session(abs_game, clear_cache=False)
            return True, restored, warnings

        if status == "staging":
            staging_dir = cls.get_staging_dir(abs_game)
            staging_lp = _win_long_walk_root(staging_dir)
            if os.path.isdir(staging_lp):
                shutil.rmtree(staging_lp, ignore_errors=True)
            session["status"] = "paused"
            cls.save_session(abs_game, session)
            cls.clear_tmp_cleanup_marker(abs_game)
            return False, [], []

        cls.clear_tmp_cleanup_marker(abs_game)
        return False, [], []
