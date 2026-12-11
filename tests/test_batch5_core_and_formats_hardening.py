# -*- coding: utf-8 -*-
"""اختبارات انحدار الحزمة الخامسة (CORE-04 .. CORE-20) — المتانة والأمان والترميز والمعالجات."""

import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from arabic.protector import mask_line, unmask_line
from core.backup import (
    BackupManager,
    COMMIT_TMP_SUFFIX,
    GameProcessLock,
    TransactionJournal,
    _replace_with_retry,
    atomic_copy_file,
    is_file_likely_arabic,
)
from core.pipeline import AutoTranslatorPipeline, PipelineReport, _OVERLAY_FORMATS
from engines.base import CandidateFile, EngineInfo
from formats.assets_override_handler import (
    UnityAssetsFormatHandler,
    load_captured_texts_file,
    merge_translations_into_override,
)
from formats.base import (
    ParsedDocument,
    detect_bytes_encoding,
    detect_bytes_encoding_and_bom,
    read_text_file_with_encoding_meta,
    resolve_output_encoding,
    split_physical_lines,
)
from formats.csv_handler import CsvFormatHandler
from formats.ini_handler import IniFormatHandler
from formats.json_handler import JsonFormatHandler
from formats.po_handler import PoFormatHandler
from formats.xml_handler import XmlFormatHandler
from formats.yaml_handler import YamlFormatHandler
import main as cli_main
from translators.glossary import GamingGlossary
from translators.google_batch import GoogleBatchTranslator
from ui.gui import TranslatorGUI


class Batch5CoreHardeningTests(unittest.TestCase):
    """اختبارات CORE-04 .. CORE-10 و CORE-17 .. CORE-20 (النواة وواجهة المستخدم والبروتوكول)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # --- CORE-04: GUI thread safety, after_cancel, safe commit close ---
    def test_core04_gui_snapshot_after_cancel_and_commit_close(self) -> None:
        import tkinter as tk

        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tkinter display unavailable: {exc}")

        try:
            gui = TranslatorGUI(root=root, initial_game_dir="")
            gui.shape_var.set(False)
            gui.inject_var.set(False)
            gui.use_glossary_var.set(False)
            gui.clear_cache_var.set(True)
            cfg = gui._snapshot_pipeline_config()
            self.assertEqual(cfg["shape_arabic"], False)
            self.assertEqual(cfg["inject"], False)
            self.assertEqual(cfg["use_glossary"], False)
            self.assertEqual(cfg["clear_cache"], True)

            built = gui._build_pipeline_from_snapshot(cfg)
            self.assertFalse(built.shape_arabic)
            self.assertFalse(built.use_glossary)

            # إغلاق النافذة أثناء مرحلة الالتزام commit لا يقتل العامل قسراً بل ينتظر الإلغاء الآمن
            class _FakeCommitWorker:
                def __init__(self) -> None:
                    self.stdin = io.StringIO()
                    self.terminated = False
                    self.wait_calls = 0

                def poll(self):
                    return None

                def wait(self, timeout=None):
                    self.wait_calls += 1
                    raise subprocess.TimeoutExpired(cmd="worker", timeout=timeout or 1.0)

                def terminate(self):
                    self.terminated = True

            worker = _FakeCommitWorker()
            gui._active_worker_proc = worker
            gui._worker_stage = "commit"
            gui._on_window_close()
            self.assertTrue(gui._closing)
            self.assertIn("cancel", worker.stdin.getvalue())
            self.assertFalse(worker.terminated)
            self.assertIsNone(gui._poll_after_id)
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass

    # --- CORE-05: GameProcessLock concurrency, re-entrancy & stale PID recovery ---
    def test_core05_process_lock_blocks_live_pid_recovers_stale_and_reenters(self) -> None:
        game_dir = os.path.join(self.root, "game_lock")
        os.makedirs(game_dir, exist_ok=True)

        # إعادة الدخول داخل نفس الخيط مسموح، بينما يُمنع تداخل خيط ثانٍ في نفس العملية
        with GameProcessLock(game_dir) as lock1:
            self.assertTrue(os.path.isfile(lock1.lock_path))
            with GameProcessLock(game_dir) as lock2:
                self.assertEqual(lock1.lock_path, lock2.lock_path)
            thread_err: list = []

            def _other_thread() -> None:
                try:
                    with GameProcessLock(game_dir):
                        pass
                except Exception as exc:
                    thread_err.append(exc)

            t = threading.Thread(target=_other_thread)
            t.start()
            t.join(timeout=5.0)
            self.assertEqual(len(thread_err), 1)
            self.assertIsInstance(thread_err[0], RuntimeError)
            self.assertTrue(os.path.isfile(lock1.lock_path))
        self.assertFalse(
            os.path.isfile(os.path.join(BackupManager.get_state_dir(game_dir), GameProcessLock.LOCK_FILENAME))
        )

        # وجود قفل من عملية أخرى حيّة يمنع تشغيل جلسة متداخلة
        lock_path = os.path.join(BackupManager.get_state_dir(game_dir), GameProcessLock.LOCK_FILENAME)
        os.makedirs(os.path.dirname(lock_path), exist_ok=True)
        with open(lock_path, "w", encoding="utf-8") as f:
            json.dump({"pid": 999991}, f)

        with patch("core.backup._is_pid_alive", return_value=True):
            with self.assertRaises(RuntimeError):
                with GameProcessLock(game_dir):
                    pass

        # القفل اليتيم (PID غير حي) يُنظَّف تلقائياً
        with patch("core.backup._is_pid_alive", return_value=False):
            with GameProcessLock(game_dir):
                with open(lock_path, "r", encoding="utf-8") as f:
                    payload = json.load(f)
                self.assertEqual(payload["pid"], os.getpid())

    # --- CORE-06: scan-worker & translate-worker stdout protocol isolation ---
    def test_core06_worker_stdout_isolation_and_broken_pipe(self) -> None:
        fake_stdout = io.StringIO()
        fake_stderr = io.StringIO()

        class _NoisyReport:
            def to_dict(self):
                return {"success": True, "engine": {"engine_name": "test"}}

        class _NoisyPipeline:
            def __init__(self, *args, **kwargs):
                pass

            def scan(self, game_dir, status_cb=None):
                print("stray stdout debug message from adapter")
                if status_cb:
                    status_cb("scan", "ok")
                return _NoisyReport()

            def translate(self, game_dir, **kwargs):
                print("stray stdout debug message during translate")
                return _NoisyReport()

        with (
            patch.object(cli_main, "AutoTranslatorPipeline", _NoisyPipeline),
            patch.object(sys, "stdout", fake_stdout),
            patch.object(sys, "stderr", fake_stderr),
        ):
            rc = cli_main.main(["scan-worker", self.root])
            self.assertEqual(rc, 0)

        out_lines = [ln for ln in fake_stdout.getvalue().splitlines() if ln.strip()]
        self.assertGreaterEqual(len(out_lines), 2)
        for ln in out_lines:
            parsed = json.loads(ln)
            self.assertIn(parsed["type"], ("status", "done"))
        self.assertIn("stray stdout debug message from adapter", fake_stderr.getvalue())

        # BrokenPipeError أثناء الكتابة إلى stdout في scan-worker لا يكسر العامل بـ traceback
        class _BrokenOut:
            def write(self, _data):
                raise BrokenPipeError("broken pipe")

            def flush(self):
                raise BrokenPipeError("broken pipe")

        with (
            patch.object(cli_main, "AutoTranslatorPipeline", _NoisyPipeline),
            patch.object(sys, "stdout", _BrokenOut()),
            patch.object(sys, "stderr", io.StringIO()),
        ):
            rc_bp = cli_main.main(["scan-worker", self.root])
            self.assertEqual(rc_bp, 0)

    # --- CORE-07: Staging path traversal containment & unified overlay formats ---
    def test_core07_staging_containment_and_overlay_clean_source(self) -> None:
        game_dir = os.path.join(self.root, "game_stage")
        staging_dir = os.path.join(self.root, "staging")
        os.makedirs(game_dir, exist_ok=True)
        os.makedirs(staging_dir, exist_ok=True)

        outside_path = os.path.abspath(os.path.join(game_dir, "..", "..", "Windows", "System32", "evil.json"))
        cand = CandidateFile(
            path=outside_path,
            relative_path="..\\..\\Windows\\System32\\evil.json",
            format_name="json",
            score=90,
        )
        safe = AutoTranslatorPipeline._resolve_safe_staging_path(game_dir, staging_dir, cand)
        self.assertEqual(os.path.commonpath([os.path.abspath(staging_dir), safe]), os.path.abspath(staging_dir))

        # ملف عربي دون .bak يجب رفضه ما لم يكن صيغة overlay
        ar_file = os.path.join(game_dir, "ui.json")
        with open(ar_file, "w", encoding="utf-8") as f:
            json.dump({"play": "ابدأ اللعب الآن مرحباً بكم"}, f, ensure_ascii=False)
        pipe = AutoTranslatorPipeline()
        warnings = []
        src_ok, err = pipe._resolve_clean_source(
            CandidateFile(path=ar_file, relative_path="ui.json", format_name="json", score=80, contains_arabic=True),
            warnings,
        )
        self.assertIsNone(src_ok)
        self.assertIsNotNone(err)

        # صيغ _OVERLAY_FORMATS موحدة وتسمح بالمرور دون نسخة .bak
        self.assertIn("unity_assets", _OVERLAY_FORMATS)
        self.assertIn("unreal_pak", _OVERLAY_FORMATS)
        src_overlay, err_overlay = pipe._resolve_clean_source(
            CandidateFile(path=ar_file, relative_path="ui.assets", format_name="unity_assets", score=80, contains_arabic=True),
            warnings,
        )
        self.assertEqual(src_overlay, ar_file)
        self.assertIsNone(err_overlay)

    # --- CORE-08: ArabicOverride.json root game_dir, derived overwrite & corrupt backup ---
    def test_core08_override_game_dir_derived_overwrite_and_corrupt_backup(self) -> None:
        game_root = os.path.join(self.root, "MyUnityGame")
        nested_assets = os.path.join(game_root, "MyGame_Data", "Sub_Data", "resources.assets")
        os.makedirs(os.path.dirname(nested_assets), exist_ok=True)
        with open(os.path.join(game_root, "MyGame.exe"), "wb") as f:
            f.write(b"MZ")
        with open(nested_assets, "wb") as f:
            f.write(b"UNITY")

        resolved = UnityAssetsFormatHandler.resolve_game_dir_from_assets(nested_assets)
        self.assertEqual(os.path.abspath(resolved), os.path.abspath(game_root))

        custom_dir = os.path.join(self.root, "ExplicitGameRoot")
        os.makedirs(custom_dir, exist_ok=True)
        doc = ParsedDocument(format_name="unity_assets", raw_data={}, entries=[], game_dir=custom_dir)
        self.assertEqual(UnityAssetsFormatHandler.resolve_doc_game_dir(doc, nested_assets), os.path.abspath(custom_dir))

        # corrupt ArabicOverride.json gets backed up and recorded in warnings
        override_path = os.path.join(game_root, "ArabicOverride.json")
        with open(override_path, "w", encoding="utf-8") as f:
            f.write("{CORRUPT JSON!!!")
        warns = []
        merge_translations_into_override(
            game_root,
            {"Hello\nWorld": "مرحباً\nبالعالم", "World": "عالم أصلي"},
            source_label="first.assets",
            overwrite=True,
            warnings=warns,
        )
        self.assertTrue(any("ArabicOverride.json" in w for w in warns))
        bak_files = [fn for fn in os.listdir(game_root) if ".corrupt." in fn and fn.endswith(".bak")]
        self.assertEqual(len(bak_files), 1)
        with open(override_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        # primary_sources حماية للمفتاح "World" من الكتابة فوقه بالاشتقاق الثانوي لـ "Hello\nWorld"
        self.assertEqual(data["by_source"]["World"], "عالم أصلي")
        self.assertEqual(data["by_source"]["Hello"], "مرحباً")

        # تحديث ثانٍ بـ overwrite=True يحدّث الاشتقاق غير المحمي دون كسر primary_sources عبر derived alias
        merge_translations_into_override(
            game_root,
            {"Hello\nWorld": "أهلاً\nيا عالم", "KeepPrimary": "أصلي", " KeepPrimary ": "مشتق غير أولوي"},
            source_label="second.assets",
            overwrite=True,
        )
        with open(override_path, "r", encoding="utf-8") as f:
            data2 = json.load(f)
        self.assertEqual(data2["by_source"]["Hello"], "أهلاً")
        self.assertEqual(data2["by_source"]["KeepPrimary"], "أصلي")

    # --- CORE-09: Multi-language CSV is_file_likely_arabic & >200KB chunk sampling ---
    def test_core09_multilang_csv_and_large_file_sampling(self) -> None:
        csv_path = os.path.join(self.root, "multilang.csv")
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            f.write("Key,English,Arabic\n")
            for i in range(40):
                f.write(f"k{i},Press start to begin game {i},اضغط ابدأ لبدء اللعبة رقم {i}\n")
        self.assertFalse(is_file_likely_arabic(csv_path))

        # ملف نصي كبير (>220KB) أوله إنجليزي وآخره عربي كثيف يجب أن يُكتشف
        large_txt = os.path.join(self.root, "large.txt")
        english_pad = ("This is a long untranslated English RPG dialogue line.\n") * 5000  # ~275KB
        arabic_tail = ("مرحباً أيها البطل الشجاع في هذه المغامرة العظيمة داخل القلعة.\n") * 400
        with open(large_txt, "w", encoding="utf-8") as f:
            f.write(english_pad + arabic_tail)
        self.assertGreater(os.path.getsize(large_txt), 210_000)
        self.assertTrue(is_file_likely_arabic(large_txt, threshold=0.05))

        # ملف UTF-8 عربي (>200KB) يُقطع حرفه متعدد البايتات عند البايت 80000 لا ينقلب إلى cp1252
        raw_mid_split = ("A" + "م" * 120000).encode("utf-8")
        self.assertEqual(detect_bytes_encoding(raw_mid_split[:80000], is_truncated=True), "utf-8")
        self.assertEqual(detect_bytes_encoding(b"Caf\xe9", is_truncated=False), "cp1252")
        big_midchar_path = os.path.join(self.root, "large_midchar_arabic.txt")
        Path(big_midchar_path).write_bytes(raw_mid_split)
        self.assertTrue(is_file_likely_arabic(big_midchar_path, threshold=0.05))

    # --- CORE-10: Glossary case sensitivity & inline scalability ---
    def test_core10_glossary_case_sensitivity_and_performance(self) -> None:
        glossary = GamingGlossary(
            inline_terms={
                "Soul": {"translation": "روح (اسم علم)", "case_sensitive": True},
                "soul": {"translation": "نفس", "case_sensitive": False},
                "KeepExact": {"translation": "KeepExact", "case_sensitive": True},
            }
        )
        m1, hit1 = glossary.apply_inline_terms(mask_line("Collect Soul now"))
        self.assertTrue(hit1)
        out1, _ = unmask_line(m1.masked, m1.placeholders, m1.lead_ws, m1.trail_ws)
        self.assertIn("روح", out1)

        m2, hit2 = glossary.apply_inline_terms(mask_line("Save your soul today"))
        self.assertTrue(hit2)
        out2, _ = unmask_line(m2.masked, m2.placeholders, m2.lead_ws, m2.trail_ws)
        self.assertIn("نفس", out2)

        # قياس الأداء على 2000 مصطلح و 10000 سطر
        terms = {
            f"TermToken{i:04d}": {"translation": f"مصطلح{i}", "case_sensitive": False}
            for i in range(2000)
        }
        big_glossary = GamingGlossary(inline_terms=terms)
        masked_lines = [mask_line(f"Player picks up TermToken{i % 2000:04d} and walks away.") for i in range(10000)]
        t0 = time.perf_counter()
        results = [big_glossary.apply_inline_terms(ml) for ml in masked_lines]
        elapsed = time.perf_counter() - t0
        self.assertTrue(results[0][1])
        self.assertEqual(results[0][0].placeholders[-1], "مصطلح0")
        self.assertLess(elapsed, 2.5, f"Inline glossary took too long: {elapsed:.3f}s")

    # --- CORE-17: GoogleBatchTranslator oversized lines, clients5 multi-seg, payload[0] guard, Win retry ---
    def test_core17_google_batch_and_replace_retry(self) -> None:
        class _FakeHTTPResponse:
            def __init__(self, obj) -> None:
                self._raw = json.dumps(obj).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        gt_net = GoogleBatchTranslator(max_chars=120, inter_batch_delay=0.0)
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse([None])):
            with self.assertRaises(ValueError):
                gt_net._call_google_endpoint("hi", "gtx", "en", "ar")
        with patch("urllib.request.urlopen", return_value=_FakeHTTPResponse(["not-a-list"])):
            with self.assertRaises(ValueError):
                gt_net._call_google_endpoint("hi", "webapp", "en", "ar")

        # clients5 joins all segments instead of only payload[0][0]
        with patch(
            "urllib.request.urlopen",
            return_value=_FakeHTTPResponse([["الجزء الأول ", None], ["والجزء الثاني"]]),
        ):
            joined = gt_net._call_google_endpoint("hi", "clients5", "en", "ar")
            self.assertEqual(joined, "الجزء الأول والجزء الثاني")

        # تقسيم السطر الطويل > max_chars وتطهير \r و \n قبل الإرسال
        seen_calls = []

        def _fake_caller(batch_text, endpoint_name, source_lang, target_lang):
            seen_calls.append(batch_text)
            return "\n".join(f"AR:{ln}" for ln in batch_text.split("\n"))

        gt = GoogleBatchTranslator(max_chars=120, inter_batch_delay=0.0, endpoint_caller=_fake_caller)
        long_line = ". ".join([f"Sentence number {i} in a very long monologue" for i in range(12)])
        self.assertGreater(len(long_line), 120)
        result, batches_sent, cached_c = gt.translate_lines([long_line])
        self.assertEqual(batches_sent, 1)
        self.assertEqual(cached_c, 0)
        self.assertGreater(len(seen_calls), 1)
        self.assertTrue(result[long_line].startswith("AR:"))

        # السطر المحتوي على \r داخل batch لا يكسر المحاذاة لأن السطر يُطبع قبل الإرسال
        gt_cr = GoogleBatchTranslator(max_chars=5000, inter_batch_delay=0.0, endpoint_caller=_fake_caller)
        res_cr, _, _ = gt_cr.translate_lines(["Line\rOne", "Line Two"])
        self.assertEqual(res_cr["Line\rOne"], "AR:Line One")
        self.assertEqual(res_cr["Line Two"], "AR:Line Two")

        # _replace_with_retry يعيد المحاولة عند خطأ WinError/PermissionError مؤقت
        src_p = os.path.join(self.root, "retry_src.tmp")
        dst_p = os.path.join(self.root, "retry_dst.txt")
        with open(src_p, "w", encoding="utf-8") as f:
            f.write("ok")
        attempts = {"n": 0}
        real_replace = os.replace

        def _flaky_replace(s, d):
            attempts["n"] += 1
            if attempts["n"] < 3:
                err = PermissionError(13, "Sharing violation")
                err.winerror = 32
                raise err
            return real_replace(s, d)

        with patch("core.backup.os.replace", side_effect=_flaky_replace), patch("core.backup.time.sleep"):
            _replace_with_retry(src_p, dst_p)
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(Path(dst_p).read_text(encoding="utf-8"), "ok")

    # --- CORE-18: TransactionJournal skips os.walk when clean, removes readonly .tmp ---
    def test_core18_transaction_journal_tmp_cleanup_and_readonly(self) -> None:
        game_dir = os.path.join(self.root, "tx_game")
        os.makedirs(game_dir, exist_ok=True)
        TransactionJournal.save_session(game_dir, {"status": "paused", "engine": "json"})

        # بدون TMP_CLEANUP_MARKER لا يُنفذ os.walk إطلاقاً
        with patch("core.backup.os.walk", side_effect=AssertionError("os.walk should not run")):
            did_recover, _, _ = TransactionJournal.recover_if_interrupted_commit(game_dir)
        self.assertFalse(did_recover)

        # مع وجود ملفات .arabic_commit.tmp حتى لو كانت read-only وعلامة التنظيف، تُنظّف بأمان
        ro_tmp = os.path.join(game_dir, f"data.json.1234.abcd1234{COMMIT_TMP_SUFFIX}")
        with open(ro_tmp, "w", encoding="utf-8") as f:
            f.write("stale tmp")
        os.chmod(ro_tmp, stat.S_IREAD)
        TransactionJournal.mark_tmp_cleanup_needed(game_dir)
        did_recover2, _, _ = TransactionJournal.recover_if_interrupted_commit(game_dir)
        self.assertFalse(did_recover2)
        self.assertFalse(os.path.exists(ro_tmp))

        # atomic_copy_file من مصدر read-only ينظّف الملف المؤقت حتى لو فشل الاستبدال
        ro_src = os.path.join(self.root, "readonly_src.txt")
        ro_dst = os.path.join(self.root, "readonly_dst.txt")
        Path(ro_src).write_text("data", encoding="utf-8")
        os.chmod(ro_src, stat.S_IREAD)
        with patch("core.backup._replace_with_retry", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                atomic_copy_file(ro_src, ro_dst, tmp_suffix=".rotest.tmp")
        leftover_tmps = [fn for fn in os.listdir(self.root) if fn.endswith(".rotest.tmp")]
        self.assertEqual(leftover_tmps, [])
        os.chmod(ro_src, stat.S_IWRITE | stat.S_IREAD)

    # --- CORE-19 & CORE-20: captured texts cancel, Windows path C:\new, --clear-cache ---
    def test_core19_core20_captured_texts_cancel_windows_path_and_clear_cache(self) -> None:
        cap_file = os.path.join(self.root, "arabic_captured_texts.txt")
        with open(cap_file, "w", encoding="utf-8") as f:
            f.write("C:\\new\\folder\\save.dat\n")
            f.write('"Line 1\\nLine 2"\n')
            f.write("Plain\\\\backslash\\nkept\n")
        loaded = load_captured_texts_file(cap_file)
        self.assertEqual(loaded[0], "C:\\new\\folder\\save.dat")
        self.assertEqual(loaded[1], "Line 1\nLine 2")
        self.assertEqual(loaded[2], "Plain\\backslash\nkept")

        # علامة --clear-cache تصل إلى pipeline.translate و pipeline.translate_captured_texts عبر CLI
        observed_flags = []

        class _FlagCapturePipeline:
            def __init__(self, *args, **kwargs):
                pass

            def translate(self, game_dir, **kwargs):
                observed_flags.append(("translate", kwargs.get("clear_cache")))
                return PipelineReport(
                    engine=EngineInfo(engine_name="test", supported=True, game_dir=game_dir),
                    success=True,
                )

            def translate_captured_texts(self, game_dir, **kwargs):
                observed_flags.append(("translate-captured", kwargs.get("clear_cache")))
                return PipelineReport(
                    engine=EngineInfo(engine_name="test", supported=True, game_dir=game_dir),
                    success=True,
                )

        with patch.object(cli_main, "AutoTranslatorPipeline", _FlagCapturePipeline):
            self.assertEqual(cli_main.main(["translate", self.root, "--clear-cache"]), 0)
            self.assertEqual(cli_main.main(["translate-captured", self.root, "--clear-cache"]), 0)
        self.assertEqual(observed_flags, [("translate", True), ("translate-captured", True)])

        game_dir = os.path.join(self.root, "cap_game")
        os.makedirs(os.path.join(game_dir, "Game_Data", "Managed"), exist_ok=True)
        with open(os.path.join(game_dir, "Game.exe"), "wb") as f:
            f.write(b"MZ")
        with open(os.path.join(game_dir, "Game_Data", "UnityPlayer.dll"), "wb") as f:
            f.write(b"MZ")
        with open(os.path.join(game_dir, "Game_Data", "Managed", "Assembly-CSharp.dll"), "wb") as f:
            f.write(b"MZ")
        with open(os.path.join(game_dir, "arabic_captured_texts.txt"), "w", encoding="utf-8") as f:
            f.write("Start New Adventure\n")

        pipe = AutoTranslatorPipeline(shape_arabic=False)
        ev = threading.Event()
        ev.set()
        report = pipe.translate_captured_texts(game_dir, cancel_event=ev, clear_cache=True)
        self.assertTrue(report.interrupted, f"errors={report.errors}, warnings={report.warnings}")
        self.assertFalse(report.success)

    def test_rollback_clear_cache_cli_backup_and_gui_prompt(self) -> None:
        from translators.google_batch import GoogleBatchTranslator
        from ui.gui import TranslatorGUI
        import tkinter as tk
        import time

        # 1) CLI rollback --clear-cache يمرر clear_cache=True إلى pipeline.rollback
        observed_rb = []

        class _RollbackCapturePipeline:
            def __init__(self, *args, **kwargs):
                pass

            def rollback(self, game_dir, **kwargs):
                observed_rb.append((game_dir, kwargs.get("clear_cache")))
                return [], []

        with patch.object(cli_main, "AutoTranslatorPipeline", _RollbackCapturePipeline):
            self.assertEqual(cli_main.main(["rollback", self.root]), 0)
            self.assertEqual(cli_main.main(["rollback", self.root, "--clear-cache"]), 0)
        self.assertEqual(observed_rb, [(self.root, False), (self.root, True)])

        # 2) BackupManager.rollback يحفظ الكاش افتراضياً ويحذفه عند clear_cache=True
        g1 = os.path.join(self.root, "rb_cache_keep")
        g2 = os.path.join(self.root, "rb_cache_wipe")
        for gdir in (g1, g2):
            os.makedirs(gdir, exist_ok=True)
            state_dir = BackupManager.get_state_dir(gdir)
            os.makedirs(state_dir, exist_ok=True)
            cache_path = os.path.join(state_dir, "translation_cache.json")
            GoogleBatchTranslator._save_cache_atomic(cache_path, {"Hello": "مرحباً"})
            GoogleBatchTranslator._append_wal_batch(cache_path, [("World", "العالم")])

        BackupManager.rollback(g1, clear_cache=False)
        self.assertTrue(BackupManager.has_translation_cache(g1))

        restored_wipe, warns_wipe = BackupManager.rollback(g2, clear_cache=True)
        self.assertFalse(BackupManager.has_translation_cache(g2))
        self.assertFalse(os.path.exists(BackupManager.get_state_dir(g2)))
        self.assertIn("حذف (كاش الترجمة): translation_cache.json", restored_wipe)
        self.assertTrue(any("backup_manifest.json" in w for w in warns_wipe))

        # 3) في الواجهة الرسومية: الاكتفاء بزر حذف الكاش المستقل + زر داخل نافذة النسخ الاحتياطي وتنظيف .arabic_translator
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")
        root.withdraw()
        try:
            gdir = os.path.join(self.root, "gui_rb_cache_keep")
            os.makedirs(gdir, exist_ok=True)
            target_file = os.path.join(gdir, "strings.json")
            with open(target_file, "w", encoding="utf-8") as f:
                f.write('{"Play": "Play"}')
            BackupManager.backup_file(gdir, target_file)
            with open(target_file, "w", encoding="utf-8") as f:
                f.write('{"Play": "لعب"}')
            cache_path = os.path.join(BackupManager.get_state_dir(gdir), "translation_cache.json")
            GoogleBatchTranslator._save_cache_atomic(cache_path, {"Play": "لعب"})

            app = TranslatorGUI(root=root, initial_game_dir="", pipeline=AutoTranslatorPipeline())
            self.assertFalse(hasattr(app, "clear_cache_chk"))
            self.assertFalse(hasattr(app, "rollback_clear_cache_chk"))
            app.game_dir_var.set(gdir)
            with patch("ui.gui.messagebox.askyesno", return_value=True) as mock_ask:
                app.on_rollback_click()
                self.assertEqual(mock_ask.call_count, 1)

            deadline = time.monotonic() + 5.0
            while app._is_busy and time.monotonic() < deadline:
                root.update()
                time.sleep(0.02)
            root.update()

            self.assertTrue(BackupManager.has_translation_cache(gdir))
            with open(target_file, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"Play": "Play"}')

            # حذف الكاش بعد الاسترجاع ينظف مجلد .arabic_translator الفارغ بالكامل
            with patch("ui.gui.messagebox.askyesno", return_value=True):
                app.on_delete_cache_click()
            self.assertFalse(BackupManager.has_translation_cache(gdir))
            self.assertFalse(os.path.exists(BackupManager.get_state_dir(gdir)))

            # اختبار زر حذف الكاش المستقل على لعبة لم يُجرَ لها Rollback
            g_btn = os.path.join(self.root, "gui_delete_cache_btn")
            os.makedirs(g_btn, exist_ok=True)
            btn_file = os.path.join(g_btn, "strings.json")
            with open(btn_file, "w", encoding="utf-8") as f:
                f.write('{"Start": "ابدأ"}')
            btn_cache = os.path.join(BackupManager.get_state_dir(g_btn), "translation_cache.json")
            GoogleBatchTranslator._save_cache_atomic(btn_cache, {"Start": "ابدأ"})
            GoogleBatchTranslator._append_wal_batch(btn_cache, [("Quit", "خروج")])

            app.game_dir_var.set(g_btn)
            with patch("ui.gui.messagebox.askyesno", return_value=False):
                app.on_delete_cache_click()
            self.assertTrue(BackupManager.has_translation_cache(g_btn))

            with patch("ui.gui.messagebox.askyesno", return_value=True):
                app.on_delete_cache_click()
            self.assertFalse(BackupManager.has_translation_cache(g_btn))
            self.assertFalse(os.path.exists(BackupManager.get_state_dir(g_btn)))
            with open(btn_file, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"Start": "ابدأ"}')

            with patch("ui.gui.messagebox.showinfo") as mock_info:
                app.on_delete_cache_click()
                self.assertTrue(mock_info.called)

            # اختبار النافذة المنبثقة «تم اكتشاف نسخة احتياطية سابقة» (زر حذف الكاش فقط دون checkboxes)
            g_dlg = os.path.join(self.root, "gui_backup_dialog_cache")
            os.makedirs(g_dlg, exist_ok=True)
            dlg_file = os.path.join(g_dlg, "strings.json")
            with open(dlg_file, "w", encoding="utf-8") as f:
                f.write('{"Play": "Play"}')
            BackupManager.backup_file(g_dlg, dlg_file)
            with open(dlg_file, "w", encoding="utf-8") as f:
                f.write('{"Play": "لعب"}')
            dlg_cache = os.path.join(BackupManager.get_state_dir(g_dlg), "translation_cache.json")
            GoogleBatchTranslator._save_cache_atomic(dlg_cache, {"Play": "لعب"})

            app_dlg = TranslatorGUI(root=root, initial_game_dir="", pipeline=AutoTranslatorPipeline())

            def _drive_delete_cache_then_keep() -> None:
                dlg = app_dlg._last_backup_dialog
                w = dlg._dialog_widgets
                self.assertNotIn("cache_chk", w)
                w["delete_cache_btn"].invoke()
                self.assertFalse(BackupManager.has_translation_cache(g_dlg))
                # النسخة الاحتياطية لا تزال موجودة لذا مجلد .arabic_translator يجب أن يبقى
                self.assertTrue(os.path.isdir(BackupManager.get_state_dir(g_dlg)))
                self.assertEqual(str(w["delete_cache_btn"].cget("state")), "disabled")
                w["keep_btn"].invoke()

            root.after(50, _drive_delete_cache_then_keep)
            restored_dlg = app_dlg.prompt_backup_decision_if_present(g_dlg, async_rollback=False)
            self.assertFalse(restored_dlg)
            self.assertTrue(BackupManager.get_backup_summary(g_dlg)["has_backup"])
            self.assertFalse(BackupManager.has_translation_cache(g_dlg))

            # الاسترجاع بعد حذف الكاش يزيل .arabic_translator بالكامل
            def _drive_restore() -> None:
                app_dlg._last_backup_dialog._dialog_widgets["restore_btn"].invoke()

            root.after(50, _drive_restore)
            restored_dlg2 = app_dlg.prompt_backup_decision_if_present(g_dlg, async_rollback=False)
            self.assertTrue(restored_dlg2)
            self.assertFalse(BackupManager.get_backup_summary(g_dlg)["has_backup"])
            self.assertFalse(os.path.exists(BackupManager.get_state_dir(g_dlg)))
            with open(dlg_file, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"Play": "Play"}')
        finally:
            root.destroy()


class Batch5FormatHandlersHardeningTests(unittest.TestCase):
    """اختبارات CORE-11 .. CORE-16 (معالجات الصيغ والترميز والـ BOM والتحقق الذري)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = self._tmp.name

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # --- CORE-11: YAML multiline quoted, plain, - >- sequence folded & verification ---
    def test_core11_yaml_multiline_variants(self) -> None:
        yml_path = os.path.join(self.root, "story.yml")
        content = (
            'title: "Hello\n'
            '  World"\n'
            "note: 'Single\n"
            "  Quoted'\n"
            "plain_multi: First line\n"
            "  second line\n"
            "items:\n"
            "  - >-\n"
            "    Folded list item\n"
            "    continues here\n"
        )
        Path(yml_path).write_text(content, encoding="utf-8")
        handler = YamlFormatHandler()
        doc = handler.load(yml_path)
        texts = [t for _, _, t in doc.entries]
        self.assertTrue(any("Hello World" in t or "Hello\nWorld" in t for t in texts))
        self.assertTrue(any("Single" in t and "Quoted" in t for t in texts))
        self.assertTrue(any("First line second line" in t for t in texts))
        self.assertTrue(any("Folded list item continues here" in t for t in texts))

        repls = {path: f"ترجمة {idx}" for idx, (path, _, _) in enumerate(doc.entries)}
        handler.save(yml_path, doc, repls)
        reloaded = handler.load(yml_path)
        self.assertEqual([t for _, _, t in reloaded.entries], [f"ترجمة {idx}" for idx in range(len(doc.entries))])

    # --- CORE-12: CSV multiline delimiter, multi-target-cols & >128KB field ---
    def test_core12_csv_multiline_multilang_and_huge_field(self) -> None:
        handler = CsvFormatHandler()
        csv_path = os.path.join(self.root, "table.csv")
        huge_desc = "Long lore " + ("word " * 32000)  # > 160KB (> 128KB old limit)
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            f.write("Key,Title,Description,Arabic\n")
            f.write('k1,"Hello; world\nsecond; line",Quest summary,\n')
            f.write(f'k2,"{huge_desc}",Extra text,\n')

        doc = handler.load(csv_path)
        self.assertEqual(doc.raw_data["delimiter"], ",")
        self.assertEqual(doc.encoding, "utf-8-sig")
        self.assertTrue(doc.has_bom)
        self.assertEqual(doc.raw_data["target_cols"], [1, 2])
        self.assertIsNone(doc.raw_data["arabic_col_idx"])
        self.assertEqual(len(doc.entries), 4)

        p0 = doc.entries[0][0]
        p2 = doc.entries[2][0]
        handler.save(csv_path, doc, {p0: "مرحباً؛ بالعالم", p2: "نص طويل مترجم"})
        raw_saved = Path(csv_path).read_bytes()
        self.assertTrue(raw_saved.startswith(b"\xef\xbb\xbf"))
        doc2 = handler.load(csv_path)
        self.assertEqual(doc2.entries[0][2], "مرحباً؛ بالعالم")

        # حقل مقتبس >32KB يتجاوز نافذة الفحص لا يفسد كشف الفاصل بسجل ناقص
        trunc_csv_path = os.path.join(self.root, "trunc_head.csv")
        Path(trunc_csv_path).write_text(
            'Key,Title;Sub,Desc\nk1;a,"' + ("x" * 40000) + '",End\n',
            encoding="utf-8",
        )
        trunc_doc = handler.load(trunc_csv_path)
        self.assertEqual(trunc_doc.raw_data["delimiter"], ",")
        self.assertEqual(len(trunc_doc.raw_data["rows"][0]), 3)

    # --- CORE-13: XML tail, comments, PIs, DOCTYPE, CDATA & namespace isolation ---
    def test_core13_xml_tail_comments_doctype_cdata_and_namespace_isolation(self) -> None:
        handler = XmlFormatHandler()
        xml_path = os.path.join(self.root, "ui.xml")
        xml_text = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<!DOCTYPE root>\n'
            '<root xmlns:custom="http://example.com/custom">\n'
            '  <?my-pi info="keep"?>\n'
            '  <!-- Important comment -->\n'
            '  <!-- note with <![CDATA[kept]]> and xmlns:fake="http://fake.example" -->\n'
            '  <msg>Press <custom:key>Enter</custom:key> to continue</msg>\n'
            '  <raw><![CDATA[Raw <tag> CDATA text]]></raw>\n'
            '</root>\n'
        )
        Path(xml_path).write_text(xml_text, encoding="utf-8")

        before_map = dict(ET._namespace_map)
        doc = handler.load(xml_path)
        self.assertNotIn("http://fake.example", [uri for _, uri in doc.raw_data["namespaces"]])
        texts = [t for _, _, t in doc.entries]
        self.assertIn("Press ", texts)
        self.assertIn("Enter", texts)
        self.assertIn(" to continue", texts)
        self.assertIn("Raw <tag> CDATA text", texts)

        repls = {path: f"عربي:{txt}" for path, _, txt in doc.entries}
        handler.save(xml_path, doc, repls)
        # لم يتلوث جدول المساحات العالمي ET._namespace_map
        self.assertEqual(dict(ET._namespace_map), before_map)

        saved_xml = Path(xml_path).read_text(encoding="utf-8")
        self.assertIn("<!DOCTYPE root>", saved_xml)
        self.assertIn("<?my-pi", saved_xml)
        self.assertIn("<!-- Important comment -->", saved_xml)
        self.assertIn("<![CDATA[kept]]>", saved_xml)
        self.assertNotIn("\uE010CDATA", saved_xml)
        self.assertIn("عربي: to continue", saved_xml)
        self.assertIn("عربي:Raw <tag> CDATA text", saved_xml)

    # --- CORE-14: UTF-16-BE/LE, UTF-8-SIG, UTF-32-LE, CP1252 round-trip preservation ---
    def test_core14_encoding_and_bom_round_trip(self) -> None:
        samples = [
            ("utf-8-sig", b"\xef\xbb\xbf", True),
            ("utf-16-le", b"\xff\xfe", True),
            ("utf-16-be", b"\xfe\xff", True),
            ("utf-32-le", b"\xff\xfe\x00\x00", True),
            ("utf-32-be", b"\x00\x00\xfe\xff", True),
        ]
        for idx, (expected_enc, expected_bom, has_bom) in enumerate(samples):
            p = os.path.join(self.root, f"sample_{idx}.json")
            if expected_enc != "utf-8-sig":
                raw = expected_bom + '{"greeting": "Hello hero"}'.encode(expected_enc)
            else:
                raw = '{"greeting": "Hello hero"}'.encode("utf-8-sig")
            Path(p).write_bytes(raw)
            det_enc, det_bom = detect_bytes_encoding_and_bom(raw)
            self.assertEqual(det_enc, expected_enc)
            self.assertEqual(det_bom, has_bom)

            handler = JsonFormatHandler()
            doc = handler.load(p)
            handler.save(p, doc, {doc.entries[0][0]: "مرحباً بالبطل"})
            saved_bytes = Path(p).read_bytes()
            self.assertTrue(saved_bytes.startswith(expected_bom), f"{expected_enc} lost BOM")
            reloaded = handler.load(p)
            self.assertEqual(reloaded.entries[0][2], "مرحباً بالبطل")

        # UTF-32-LE XML حفظ وتحقق دون كسر Expat
        xml_u32 = os.path.join(self.root, "u32.xml")
        xml_body = '<?xml version="1.0" encoding="utf-32"?>\n<root><msg>Hello hero</msg></root>\n'
        Path(xml_u32).write_bytes(b"\xff\xfe\x00\x00" + xml_body.encode("utf-32-le"))
        xml_handler = XmlFormatHandler()
        xml_doc = xml_handler.load(xml_u32)
        xml_handler.save(xml_u32, xml_doc, {xml_doc.entries[0][0]: "أهلاً بالبطل"})
        self.assertTrue(Path(xml_u32).read_bytes().startswith(b"\xff\xfe\x00\x00"))
        self.assertEqual(xml_handler.load(xml_u32).entries[0][2], "أهلاً بالبطل")

        # CP1252 round-trip without silent UTF-8 rewrite
        cp_path = os.path.join(self.root, "cp1252.ini")
        Path(cp_path).write_bytes("[UI]\nName = Caf\xe9 Menu\n".encode("cp1252"))
        _cp_text, enc, has_bom = read_text_file_with_encoding_meta(cp_path)
        self.assertEqual(enc, "cp1252")
        self.assertFalse(has_bom)
        self.assertEqual(resolve_output_encoding("utf-8-sig"), "utf-8-sig")

    # --- CORE-15: PO plurals, fuzzy flag stripping & physical line splitting ---
    def test_core15_po_plurals_fuzzy_and_u2028(self) -> None:
        po_path = os.path.join(self.root, "game.po")
        po_text = (
            '#, fuzzy, c-format\n'
            'msgid "Press %s"\n'
            'msgstr "Old guess"\n'
            '\n'
            'msgid "%d apple\u2028kept"\n'
            'msgid_plural "%d apples"\n'
            'msgstr[0] ""\n'
            'msgstr[1] ""\n'
        )
        Path(po_path).write_text(po_text, encoding="utf-8")
        handler = PoFormatHandler()
        doc = handler.load(po_path)
        self.assertEqual(len(doc.entries), 3)
        repls = {
            doc.entries[0][0]: "اضغط %s",
            doc.entries[1][0]: "تفاحة واحدة",
            doc.entries[2][0]: "%d تفاحات",
        }
        handler.save(po_path, doc, repls)
        saved = Path(po_path).read_text(encoding="utf-8")
        self.assertIn("#, c-format", saved)
        self.assertNotIn("fuzzy", saved)
        self.assertIn('msgstr[0] "تفاحة واحدة"', saved)
        self.assertIn('msgstr[1] "%d تفاحات"', saved)

    # --- CORE-16: INI inline comment, trailing backslash & physical line splitting ---
    def test_core16_ini_inline_comment_trailing_backslash_and_u2028(self) -> None:
        ini_path = os.path.join(self.root, "settings.ini")
        ini_text = (
            "[Paths]\n"
            'Folder="Hello\u2028World" ; keep this comment\n'
            'Slash="KeepTrailingSlash\\\\"\n'
        )
        Path(ini_path).write_text(ini_text, encoding="utf-8")
        self.assertEqual(len(split_physical_lines("a\u2028b\r\nc")), 2)

        handler = IniFormatHandler()
        doc = handler.load(ini_path)
        self.assertEqual(len(doc.entries), 2)
        self.assertEqual(doc.entries[1][2], "KeepTrailingSlash\\")
        repls = {
            doc.entries[0][0]: "مجلد",
            doc.entries[1][0]: "عربي\\",
        }
        handler.save(ini_path, doc, repls)
        saved = Path(ini_path).read_text(encoding="utf-8")
        self.assertIn("; keep this comment", saved)
        doc2 = handler.load(ini_path)
        self.assertEqual(doc2.entries[0][2], "مجلد")
        self.assertEqual(doc2.entries[1][2], "عربي\\")


if __name__ == "__main__":
    unittest.main()
