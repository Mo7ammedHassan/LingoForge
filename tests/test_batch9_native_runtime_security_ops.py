# -*- coding: utf-8 -*-
"""اختبارات الانحدار للدفعة 9: وكيل Unreal، حراس Unity IL2CPP/WndProc، التفاف RPG Maker، عزل DLL، وقفل/مسارات Windows."""

from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.backup import (  # noqa: E402
    BackupManager,
    GameProcessLock,
    TransactionJournal,
    _win_long_path,
    atomic_write_bytes,
    atomic_write_text,
    is_file_likely_arabic,
)
from core.models import EngineInfo  # noqa: E402
from engines.godot import gdscript_parser  # noqa: E402
from engines.unity.injector import UnityInjector, find_csc_compiler  # noqa: E402
from engines.unreal import pak_parser  # noqa: E402
from injectors.unreal_runtime import build_proxies  # noqa: E402


class Batch9NativeRuntimeSecurityOpsTests(unittest.TestCase):
    """اختبارات الدفعة 9: UNREAL-21, UNITY-12, RPGM-04, SEC-03, OPS-03."""

    def test_unreal21_downward_aslr_clamp_atomic_patch_and_rebuilt_proxies(self) -> None:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        cpp_path = os.path.join(root, "injectors", "unreal_runtime", "unreal_font_proxy.cpp")
        with open(cpp_path, "r", encoding="utf-8") as f:
            cpp_src = f.read()

        self.assertIn("ComputeDownwardRelayCandidate(", cpp_src)
        self.assertIn("PatchRel32AtomicSafe(", cpp_src)
        self.assertIn("InterlockedCompareExchange64(", cpp_src)
        self.assertIn("THREAD_PRIORITY_HIGHEST", cpp_src)

        # التحقق من إعادة بناء ملفات DLL الثلاثة x64 وكونها ملفات PE64 صالحة
        x64_dir = os.path.join(root, "injectors", "unreal_runtime", "x64")
        cpp_mtime = os.path.getmtime(cpp_path)
        for dll_name in ("version.dll", "winhttp.dll", "dwmapi.dll"):
            dll_p = os.path.join(x64_dir, dll_name)
            self.assertTrue(os.path.isfile(dll_p), f"Missing rebuilt proxy DLL: {dll_p}")
            self.assertGreaterEqual(os.path.getmtime(dll_p) + 1.0, cpp_mtime)
            with open(dll_p, "rb") as df:
                blob = df.read(512)
            self.assertEqual(blob[:2], b"MZ")
            pe_off = struct.unpack_from("<I", blob, 0x3C)[0]
            magic = struct.unpack_from("<H", blob, pe_off + 24)[0]
            self.assertEqual(magic, 0x20B)

        try:
            vcvars64 = build_proxies.find_vcvars64()
        except FileNotFoundError:
            self.skipTest("Visual Studio 2022 vcvars64.bat غير متوفر")

        # اختبار C++ فعلي لدالة ComputeDownwardRelayCandidate في سيناريو كتلة MEM_FREE بحجم 50GB أسفل exe_base
        harness = r'''
#include <stdio.h>
#define PROXY_UNIT_TEST
#include "unreal_font_proxy.cpp"

int main() {
    const uintptr_t gran = 0x10000ULL;
    const uintptr_t exe_base = 0x00007FF700000000ULL;
    // كتلة MEM_FREE تمتد من (exe_base - 50GB) إلى exe_base
    const uintptr_t reg_end = exe_base;
    const uintptr_t reg_start = exe_base - (50ULL * 1024ULL * 1024ULL * 1024ULL);
    const uintptr_t probe = exe_base - gran;

    uintptr_t cand = ComputeDownwardRelayCandidate(probe, reg_start, reg_end, gran);
    if (cand != probe) {
        fprintf(stderr, "FAIL 50GB clamp: got=0x%llx expected=0x%llx\n",
                (unsigned long long)cand, (unsigned long long)probe);
        return 1;
    }

    // التحقق من نطاق rel32 (+/- ~2GB)
    int64_t diff = (int64_t)cand - (int64_t)(exe_base + 0x1000ULL);
    if (diff < -0x7FFF0000LL || diff > 0x7FFF0000LL) {
        fprintf(stderr, "FAIL rel32 range: diff=%lld\n", (long long)diff);
        return 2;
    }

    // حالة probe أعلى من reg_end (يجب التثبيت عند نهاية الكتلة المحاذاة)
    uintptr_t reg_end2 = exe_base - 0x20000ULL;
    uintptr_t reg_start2 = reg_end2 - (4ULL * 1024ULL * 1024ULL * 1024ULL);
    uintptr_t cand2 = ComputeDownwardRelayCandidate(probe, reg_start2, reg_end2, gran);
    if (cand2 != (reg_end2 - gran)) {
        fprintf(stderr, "FAIL upper clamp: got=0x%llx expected=0x%llx\n",
                (unsigned long long)cand2, (unsigned long long)(reg_end2 - gran));
        return 3;
    }

    // كتلة صغيرة جداً (< 4KB) يجب أن تعيد 0 بأمان دون underflow
    if (ComputeDownwardRelayCandidate(0x20000ULL, 0x10000ULL, 0x10800ULL, gran) != 0) {
        fprintf(stderr, "FAIL tiny block\n");
        return 4;
    }

    // التحقق الفعلي من PatchRel32AtomicSafe لمواقع محاذاة 4-byte، ومحاذاة داخل 8-byte، وعابرة لحد 8-byte
    alignas(16) uint8_t text_buf[32] = {};
    for (int off = 0; off < 8; ++off) {
        int32_t expected_rel = 0x12345670 + off;
        PatchRel32AtomicSafe(text_buf + 4 + off, expected_rel);
        int32_t actual_rel = 0;
        CopyMem(&actual_rel, text_buf + 4 + off, 4);
        if (actual_rel != expected_rel) {
            fprintf(stderr, "FAIL atomic patch off=%d got=0x%x exp=0x%x\n", off, actual_rel, expected_rel);
            return 5;
        }
    }

    printf("ASLR_DOWNWARD_OK\n");
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            cpp_test = os.path.join(tmp, "aslr_test.cpp")
            obj_test = os.path.join(tmp, "aslr_test.obj")
            exe_test = os.path.join(tmp, "aslr_test.exe")
            bat_test = os.path.join(tmp, "run.bat")
            with open(cpp_test, "w", encoding="utf-8") as f:
                f.write(harness)
            inc_dir = os.path.dirname(cpp_path)
            with open(bat_test, "w", encoding="ascii") as f:
                f.write(
                    "\r\n".join(
                        [
                            "@echo off",
                            f'call "{vcvars64}" >nul || exit /b 1',
                            (
                                f'cl.exe /nologo /O2 /MT /W3 /std:c++17 /I"{inc_dir}" '
                                f'"{cpp_test}" /Fo:"{obj_test}" /Fe:"{exe_test}" kernel32.lib || exit /b 1'
                            ),
                        ]
                    )
                    + "\r\n"
                )
            bres = subprocess.run(["cmd.exe", "/c", bat_test], capture_output=True, text=True, check=False)
            self.assertEqual(bres.returncode, 0, bres.stdout + "\n" + bres.stderr)
            rres = subprocess.run([exe_test], capture_output=True, text=True, check=False)
            self.assertEqual(rres.returncode, 0, rres.stdout + "\n" + rres.stderr)
            self.assertIn("ASLR_DOWNWARD_OK", rres.stdout)

    def test_unity12_il2cpp_native_exception_guards_executable_check_and_conditional_wndproc_unhook(self) -> None:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        cs_path = os.path.join(root, "injectors", "unity_runtime", "ArabicRuntimeInjector.cs")
        with open(cs_path, "r", encoding="utf-8") as f:
            cs_src = f.read()

        # التحقق من وجود حراس UNITY-12 في القالب C#
        self.assertIn("GetWindowLongPtr64", cs_src)
        self.assertIn("GetWindowLong32", cs_src)
        self.assertIn("currentProc == _hookPtr", cs_src)
        self.assertIn("IsExecutableCodePointer(origPtr)", cs_src)
        self.assertIn("VirtualQuery(", cs_src)
        self.assertIn("private static void HookedStaticVoidMethod(IntPtr methodInfo)", cs_src)
        self.assertIn("private static void HookedStaticOneArgMethod(IntPtr arg0, IntPtr methodInfo)", cs_src)

        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا الجهاز")

        # ترجمة IL2CPP فعلياً عبر csc.exe للتأكد من خلو القالب من أي أخطاء ترجمة
        with tempfile.TemporaryDirectory() as tmp:
            eng_il2cpp = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="IL2CPP",
                has_tmp=True,
                has_ugui=True,
            )
            ok_il2cpp, msg_il2cpp = UnityInjector().compile_il2cpp_injector(
                eng_il2cpp, os.path.join(tmp, "ArabicIL2CPP.dll")
            )
            self.assertTrue(ok_il2cpp, msg_il2cpp)

    def test_unity_il2cpp_stripped_font_fontengine_fallback(self) -> None:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        cs_path = os.path.join(root, "injectors", "unity_runtime", "ArabicRuntimeInjector.cs")
        with open(cs_path, "r", encoding="utf-8") as f:
            cs_src = f.read()

        for sym in (
            "il2cpp_array_new",
            "il2cpp_field_get_type",
            "il2cpp_thread_detach",
            "il2cpp_thread_current",
            "DetachCurrentThread",
            "Internal_ApplicationQuit",
            "HookedApplicationQuit",
            "RestoreApplicationQuitHook",
            "BeginShutdown",
            "ProcessExit",
            "DescribeIl2CppException",
            "AddCharacterToLookupCache",
            "get_characterLookupTable",
            "EnsureNativeFallbackOnLoadedFontAssets",
            "CreateNativeTmpFontAssetViaFontEngine",
            "GetNativeMobileSdfShader",
            "GetOrCreateNativeListField",
            "AttachNativeFallbackToLoadedFontAssets",
            "HasNativeHorizontalPreferredFitter",
            "FitNativeSingleLineTmpText",
            '"UnityEngine.Font", "System.Int32", "System.Int32", null, "System.Int32", "System.Int32", null, "System.Boolean"',
            '"System.UInt32", "TMPro.TMP_FontAsset", "UnityEngine.TextCore.Glyph"',
        ):
            self.assertIn(sym, cs_src)

    def test_rpgm04_wordwrap_oversized_word_no_freeze_and_multicolumn_drawtextex(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js غير متوفر لتنفيذ اختبار RPG Maker الفعلي")

        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        js_path = os.path.join(root, "injectors", "rpgmaker_runtime", "AutoTranslator_ArabicText.js")

        test_script = r'''
const fs = require('fs');
const path = require('path');

global.window = global;
global.PluginManager = {
  parameters: () => ({ Enabled: 'true', WrapMode: 'word', RtlMessages: 'true' }),
  registerCommand: () => {}
};
global.Game_Interpreter = function() {};
global.Game_Interpreter.prototype.pluginCommand = function() {};
global.Window_Base = function() {};
global.Window_Base.prototype.processNormalCharacter = function(ts) { ts.index += 1; };
global.Window_Base.prototype.processCharacter = function(ts) {
  const ch = ts.text[ts.index];
  if (ch === '\n') { this.processNewLine(ts); return; }
  this.processNormalCharacter(ts);
};
global.Window_Base.prototype.processNewLine = function(ts) {
  ts.index += 1;
  ts.x = ts.left || 0;
  ts.y += ts.height || 36;
};
global.Window_Base.prototype.resetFontSettings = function() {};
global.Window_Base.prototype.convertEscapeCharacters = (t) => String(t);
global.Window_Base.prototype.calcTextHeight = () => 36;
global.Window_Base.prototype.drawTextEx = function() { return 0; };
global.Window_Base.prototype.processDrawIcon = function() {};
global.Window_Message = function() {};
global.Window_Message.prototype.newPage = function() {};

eval(fs.readFileSync(process.argv[1], 'utf8'));

function makeWin(opts) {
  const draws = [];
  let wrapChecks = 0;
  const w = Object.create(global.Window_Base.prototype);
  w.contentsWidth = () => opts.contentsWidth;
  w.newLineX = () => opts.newLineX || 0;
  w.textWidth = (s) => (s || '').length * 12;
  w.contents = {
    drawText(txt, x, y, maxW, h) {
      draws.push({ txt, x, y, maxW, h });
    }
  };
  if (opts.checkWordWrap) {
    w.checkWordWrap = (ts) => {
      wrapChecks += 1;
      if (wrapChecks > 200) throw new Error('INFINITE_WORDWRAP_LOOP');
      return opts.checkWordWrap(ts, wrapChecks);
    };
  }
  if (opts.maxCols) {
    w.maxCols = () => opts.maxCols;
    w.itemWidth = () => opts.itemWidth;
    w.spacing = () => opts.spacing || 0;
  }
  w._getDraws = () => draws;
  w._getWrapChecks = () => wrapChecks;
  return w;
}

// 1) كلمة عربية ضخمة تتجاوز عرض الصندوق مع checkWordWrap يعيد true دائماً -> لا تجمد!
const ArabicText = global.AutoTranslatorArabicText;
const w1 = makeWin({ contentsWidth: 100, checkWordWrap: () => true });
const ts1 = { text: 'كلمةطويلةجداًتتجاوزالعرض', index: 0, x: 0, y: 0, left: 0, height: 36 };
ArabicText.setupMessageLine(w1, ts1, 0);
let safety = 0;
while (ts1.index < ts1.text.length && safety++ < 50) {
  w1.processCharacter(ts1);
}
if (ts1.index !== ts1.text.length || w1._getDraws().length === 0) {
  throw new Error('Oversized Arabic word failed to advance cleanly');
}

// 2) كلمة متبوعة بكلمة ثانية تتطلب التفافاً: الكلمة الثانية تلتف فعلاً لأن hasLineContent=true
const w2 = makeWin({
  contentsWidth: 200,
  checkWordWrap: (ts) => ts.index >= 6
});
const ts2 = { text: 'مرحبا بالعالم', index: 0, x: 0, y: 0, left: 0, height: 36 };
ArabicText.setupMessageLine(w2, ts2, 0);
safety = 0;
while (ts2.index < ts2.text.length && safety++ < 50) {
  w2.processCharacter(ts2);
}
const draws2 = w2._getDraws();
if (draws2.length < 2 || draws2[1].y <= draws2[0].y) {
  throw new Error('Normal second word should still wrap: ' + JSON.stringify(draws2));
}

// 3) نافذة متعددة الأعمدة (2 أعمدة: [0..200] و [220..420]) في drawTextEx
const w3 = makeWin({ contentsWidth: 420, maxCols: 2, itemWidth: 200, spacing: 20 });
w3.drawTextEx('سيف قوي', 6, 0);
w3.drawTextEx('درع متين', 226, 0);
const draws3 = w3._getDraws();
const col0Draws = draws3.filter((d) => d.y === 0 && d.x < 220);
const col1Draws = draws3.filter((d) => d.x >= 220);
if (col0Draws.length === 0 || col1Draws.length === 0) {
  throw new Error('Missing draws in columns: ' + JSON.stringify(draws3));
}
for (const d of col0Draws) {
  if (d.x < 6 || d.x > 200) {
    throw new Error('Column 0 overlapped column 1 boundary: ' + JSON.stringify(d));
  }
}
for (const d of col1Draws) {
  if (d.x < 226 || d.x > 420) {
    throw new Error('Column 1 out of bounds: ' + JSON.stringify(d));
  }
}

// 4) مع RtlMessages=false لا يتسبب drawTextEx عند x > 0 في كسر سطر وهمي على كلمة واحدة كبيرة
ArabicText.rtlMessages = false;
const w4 = makeWin({ contentsWidth: 420, checkWordWrap: () => true });
w4.drawTextEx('OversizedToken', 226, 0);
const draws4 = w4._getDraws();
if (w4._getWrapChecks() !== 0) {
  throw new Error('LTR drawTextEx triggered false wordwrap check at line start');
}

// 5) استعادة rtlMessages=true والتحقق من \n داخل نافذة متعددة الأعمدة لا تخرج عن حدود العمود 0
ArabicText.rtlMessages = true;
const w5 = makeWin({ contentsWidth: 420, maxCols: 2, itemWidth: 200, spacing: 20 });
w5.drawTextEx('سطر اول\nسطر ثاني', 6, 0);
for (const d of w5._getDraws()) {
  if (d.x < 6 || d.x > 200) {
    throw new Error('Multi-line column 0 escaped bounds: ' + JSON.stringify(d));
  }
}

console.log('RPGM04_JS_OK');
'''
        res = subprocess.run(
            [node, "-e", test_script, js_path],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stdout + "\n" + res.stderr)
        self.assertIn("RPGM04_JS_OK", res.stdout)

    def test_sec03_untrusted_game_dir_dll_and_unqualified_zstd_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "UntrustedGame")
            bin_dir = os.path.join(game_dir, "Engine", "Binaries", "ThirdParty", "Oodle", "Win64")
            zstd_dir = os.path.join(game_dir, "Engine", "Binaries", "Win64")
            paks_dir = os.path.join(game_dir, "Game", "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(zstd_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            fake_pak = os.path.join(paks_dir, "pakchunk0-Windows.pak")
            with open(fake_pak, "wb") as f:
                f.write(b"PAK")
            with open(os.path.join(bin_dir, "oo2core_9_win64.dll"), "wb") as f:
                f.write(b"MZFAKE")
            with open(os.path.join(zstd_dir, "libzstd.dll"), "wb") as f:
                f.write(b"MZFAKE")

            with pak_parser._OODLE_PATH_CACHE_LOCK:
                pak_parser._OODLE_PATH_CACHE.clear()

            # بدون موافقة صريحة: لا يُقبل oo2core_*.dll من مجلد اللعبة غير الموثوق
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LINGOFORGE_ALLOW_GAME_OODLE_DLL", None)
                with patch("engines.unreal.pak_parser.get_translator_root", return_value=tmp):
                    self.assertIsNone(pak_parser._find_oodle_dll(fake_pak))

                    # عند التفعيل الصريح فقط (allow_game_dir=True أو متغير البيئة) يُكتشف
                    found = pak_parser._find_oodle_dll(fake_pak, allow_game_dir=True)
                    self.assertIsNotNone(found)
                    self.assertTrue(str(found).endswith("oo2core_9_win64.dll"))

            with patch.dict(os.environ, {"LINGOFORGE_ALLOW_GAME_OODLE_DLL": "1"}, clear=False):
                with patch("engines.unreal.pak_parser.get_translator_root", return_value=tmp):
                    found_env = pak_parser._find_oodle_dll(fake_pak)
                    self.assertIsNotNone(found_env)

            # حتى مع pak_path="" وتفعيل allow_game_dir=True يظل البحث في assets/oodle الموثوق يعمل
            trusted_oodle_dir = os.path.join(tmp, "assets", "oodle")
            os.makedirs(trusted_oodle_dir, exist_ok=True)
            trusted_dll = os.path.join(trusted_oodle_dir, "oo2core_9_win64.dll")
            with open(trusted_dll, "wb") as f:
                f.write(b"MZTRUSTED")
            with pak_parser._OODLE_PATH_CACHE_LOCK:
                pak_parser._OODLE_PATH_CACHE.clear()
            with patch("engines.unreal.pak_parser.get_translator_root", return_value=tmp):
                found_empty = pak_parser._find_oodle_dll("", allow_game_dir=True)
                self.assertEqual(os.path.normcase(str(found_empty)), os.path.normcase(trusted_dll))

            # _try_zstd_decompress لا يستدعي ctypes.CDLL على libzstd.dll داخل مجلد اللعبة مطلقاً
            with pak_parser._ZSTD_DLL_CACHE_LOCK:
                pak_parser._ZSTD_DLL_CACHE.clear()
            called_dlls = []

            def _record_unreal_zstd(p):
                called_dlls.append(str(p))
                raise OSError("skip real load")

            with patch("engines.unreal.pak_parser._get_zstd_module", return_value=None), patch(
                "engines.unreal.pak_parser.get_translator_root", return_value=tmp
            ), patch("ctypes.CDLL", side_effect=_record_unreal_zstd):
                res_z = pak_parser._try_zstd_decompress(b"\x28\xb5\x2f\xfd\x00\x00", 8, pak_path=fake_pak)
            with pak_parser._ZSTD_DLL_CACHE_LOCK:
                pak_parser._ZSTD_DLL_CACHE.clear()
            self.assertIsNone(res_z)
            self.assertFalse(any("UntrustedGame" in p for p in called_dlls), called_dlls)
            self.assertNotIn("libzstd.dll", called_dlls)
            self.assertNotIn("zstd.dll", called_dlls)

            # gdscript_parser لا يبحث أبداً عن "libzstd.dll" أو "zstd.dll" غير المؤهلة بمسار مطلق
            gdscript_parser._GDC_ZSTD_FUNCS = None
            seen_cdll_paths = []
            orig_import = __import__

            def _fake_import(name, globals=None, locals=None, fromlist=(), level=0):
                if name in ("compression.zstd", "zstandard", "pyzstd"):
                    raise ImportError(name)
                return orig_import(name, globals, locals, fromlist, level)

            def _record_cdll(p):
                seen_cdll_paths.append(p)
                raise OSError("not loaded")

            with patch("builtins.__import__", side_effect=_fake_import), patch(
                "engines.godot.gdscript_parser.get_translator_root", return_value=tmp
            ), patch("ctypes.CDLL", side_effect=_record_cdll):
                kind, _, _, _ = gdscript_parser._get_gdc_zstd_funcs()
            gdscript_parser._GDC_ZSTD_FUNCS = None
            self.assertEqual(kind, "none")
            self.assertNotIn("libzstd.dll", seen_cdll_paths)
            self.assertNotIn("zstd.dll", seen_cdll_paths)

    def test_ops03_process_lock_pid_reuse_pre_reboot_and_long_path_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "LockGame")
            state_dir = BackupManager.get_state_dir(game_dir)
            os.makedirs(state_dir, exist_ok=True)
            lock_path = os.path.join(state_dir, GameProcessLock.LOCK_FILENAME)

            # 1) قفل مملوك لعملية أخرى أُعيد استخدام PID لها (حتى لو طابق os.getpid() نفسه، proc_start_time لا يطابق)
            with open(lock_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "pid": os.getpid(),
                        "proc_start_time": 111111111,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    },
                    f,
                )
            with patch("core.backup._is_pid_alive", return_value=True), patch(
                "core.backup._get_win32_process_start_time", return_value=(222222222, False)
            ), patch("core.backup._get_win32_boot_unix_time", return_value=None):
                with GameProcessLock(game_dir):
                    self.assertTrue(os.path.isfile(lock_path))

            # 1b) قفل حي بنفس proc_start_time لا يُسرق أبداً حتى لو انحرفت ساعة النظام للأمام بعد إنشائه (NTP skew)
            os.makedirs(state_dir, exist_ok=True)
            skewed_old_ts = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
            with open(lock_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "pid": 777777,
                        "proc_start_time": 333333333,
                        "created_at": skewed_old_ts,
                    },
                    f,
                )
            with patch("core.backup._is_pid_alive", return_value=True), patch(
                "core.backup._get_win32_process_start_time", return_value=(333333333, False)
            ), patch("core.backup._get_win32_boot_unix_time", return_value=datetime.now(timezone.utc).timestamp() - 60.0):
                with self.assertRaises(RuntimeError):
                    with GameProcessLock(game_dir):
                        pass

            # 2) قفل أُنشئ قبل آخر إعادة تشغيل للنظام (created_at < boot_unix_time حتى مع ERROR_ACCESS_DENIED)
            os.makedirs(state_dir, exist_ok=True)
            old_ts = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
            now_boot = datetime.now(timezone.utc).timestamp() - 60.0
            with open(lock_path, "w", encoding="utf-8") as f:
                json.dump({"pid": 4, "created_at": old_ts}, f)
            with patch("core.backup._is_pid_alive", return_value=True), patch(
                "core.backup._get_win32_boot_unix_time", return_value=now_boot
            ):
                with GameProcessLock(game_dir):
                    self.assertTrue(os.path.isfile(lock_path))

            # 3) قفل حي فعلي بنفس وقت البدء يجب أن يستمر في الحجب
            os.makedirs(state_dir, exist_ok=True)
            live_ts = datetime.now(timezone.utc).isoformat()
            with open(lock_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "pid": 888888,
                        "proc_start_time": 333333333,
                        "created_at": live_ts,
                    },
                    f,
                )
            with patch("core.backup._is_pid_alive", return_value=True), patch(
                "core.backup._get_win32_process_start_time", return_value=(333333333, False)
            ), patch("core.backup._get_win32_boot_unix_time", return_value=now_boot - 1000.0):
                with self.assertRaises(RuntimeError):
                    with GameProcessLock(game_dir):
                        pass

            # 4) المسارات الطويلة جداً > 260 حرفاً على ويندوز تعمل مع GameProcessLock وtrack_target وsummary وis_file_likely_arabic وrollback
            if sys.platform == "win32":
                deep_rel = os.path.join("a" * 80, "b" * 80, "c" * 80, "deep_dialogue.txt")
                long_game = os.path.join(tmp, "g" * 100, "h" * 100)
                target_file = os.path.join(long_game, deep_rel)
                deep_state_dir = BackupManager.get_state_dir(long_game)
                self.assertGreater(len(os.path.abspath(target_file)), 260)
                self.assertTrue(_win_long_path(target_file).startswith("\\\\?\\"))

                atomic_write_text(target_file, "Original English Line\n")
                self.assertFalse(is_file_likely_arabic(target_file))
                with GameProcessLock(long_game) as lck:
                    self.assertTrue(_win_long_path(lck.lock_path).startswith("\\\\?\\"))
                    BackupManager.track_target_before_write(long_game, target_file)
                    summary = BackupManager.get_backup_summary(long_game)
                    self.assertTrue(summary["has_backup"])
                    atomic_write_bytes(target_file, "ترجمة عربية\n".encode("utf-8"))
                    TransactionJournal.save_session(long_game, {"status": "committing"})
                    self.assertIsNotNone(TransactionJournal.load_session(long_game))
                # التحقق من حذف lock وإمكانية إعادة الدخول (لا self-deadlock)
                with GameProcessLock(long_game):
                    pass

                restored, warnings = BackupManager.rollback(long_game, clear_cache=True)
                self.assertEqual(warnings, [])
                self.assertIn(deep_rel, restored)
                self.assertFalse(os.path.exists(_win_long_path(deep_state_dir)))
                with open(_win_long_path(target_file), "r", encoding="utf-8") as rf:
                    self.assertEqual(rf.read(), "Original English Line\n")


if __name__ == "__main__":
    unittest.main()
