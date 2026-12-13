# -*- coding: utf-8 -*-
"""اختبارات الانحدار للدفعة 8: الأمان (Zip Slip، فك الضغط المحدود، ReDoS)، سلامة النسخ الاحتياطي، والاستقرار."""

import gzip
import http.client
import io
import json
import os
import pickle
import struct
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import zlib

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from arabic.protector import _normalize_corrupted_tokens, mask_line
from core.backup import BackupManager, GameProcessLock
from core.models import EngineInfo
from core.pipeline import AutoTranslatorPipeline
from engines.renpy.rpa_parser import (
    _MAX_RPA_INDEX_BYTES,
    _SafeRpaIndexUnpickler,
    parse_rpa_index,
)
from engines.renpy.rpyc_parser import _InertAstUnpickler, _SecurityUnpicklingError
from engines.unity.assets_extractor import lz4_decompress_block
from engines.unity.injector import UnityInjector
from engines.unreal.iostore_parser import UTOC_MAGIC, parse_iostore_container
from engines.unreal.pak_parser import (
    _MAX_PAK_DECOMPRESSED_CHUNK_BYTES,
    PakEntry,
    PakInfo,
    _decompress_chunk,
    _normalize_internal_path,
    _read_pak_entry_from_handle,
    _try_zstd_decompress,
    parse_utoc_header,
)
from formats.base import ParsedDocument
from formats.godot_pck_handler import GodotPckFormatHandler, _resolve_output_relpath
from formats.locres_handler import LocresFormatHandler, build_locres_bytes
from formats.unreal_pak_handler import (
    UnrealPakFormatHandler,
    UnrealUassetDataTableFormatHandler,
    _stage_locres_with_merge,
    load_staging_manifest,
    save_staging_manifest,
)
from formats.xml_handler import XmlFormatHandler
from translators.google_batch import GoogleBatchTranslator


class Batch8SecurityAndHardeningTests(unittest.TestCase):
    """اختبارات الدفعة 8: SEC-01, SEC-02, CORE-22 .. CORE-26."""

    def test_sec01_zip_slip_blocked_in_godot_pck_and_unreal_pak_handlers(self) -> None:
        # 1) Godot _resolve_output_relpath + GodotPckFormatHandler.save
        rel_trav = _resolve_output_relpath("res://../../../../Users/Public/evil.po", target_ext=".ar.po")
        self.assertNotIn("..", rel_trav)
        self.assertFalse(rel_trav.startswith("/"))

        rel_drv = _resolve_output_relpath("res://C:/Windows/Temp/evil.json")
        self.assertNotIn(":", rel_drv)
        self.assertNotIn("..", rel_drv)

        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            outside_target = os.path.join(tmp, "escaped_godot.gd")
            os.makedirs(game_dir, exist_ok=True)
            with open(os.path.join(game_dir, "project.godot"), "w", encoding="utf-8") as f:
                f.write("[application]\nconfig/name=\"Demo\"\n")
            pck_path = os.path.join(game_dir, "game.pck")
            with open(pck_path, "wb") as f:
                f.write(b"GDPC")

            from engines.godot.gdscript_parser import GdStringSpan

            doc = ParsedDocument(
                format_name="godot_pck",
                raw_data={
                    "inner_mode": "gd",
                    "pck_path": pck_path,
                    "res_path": "res://../../escaped_godot.gd",
                    "text": 'var title = "Play"\n',
                    "spans": [GdStringSpan(index=0, start=12, end=18, quote='"', value="Play", context_safe=True)],
                },
                entries=[((0,), "title", "Play")],
                game_dir=game_dir,
            )
            GodotPckFormatHandler().save(pck_path + "::res://../../escaped_godot.gd", doc, {(0,): "لعب"})
            self.assertFalse(os.path.exists(outside_target))
            self.assertTrue(
                os.path.isfile(os.path.join(game_dir, "arabic_l10n", "_pck_overrides", "escaped_godot.gd"))
            )

        # 2) Unreal _normalize_internal_path + unreal_pak_handler staging containment
        self.assertEqual(
            _normalize_internal_path("../../../", "C:/Game/Content/Localization/Game/en/Game.locres"),
            "Game/Content/Localization/Game/en/Game.locres",
        )
        self.assertNotIn(":", _normalize_internal_path("", "D:\\..\\..\\evil.locres"))

        with tempfile.TemporaryDirectory() as tmp:
            ugame = os.path.join(tmp, "ugame")
            os.makedirs(ugame, exist_ok=True)
            escaped_locres = os.path.join(tmp, "escaped_locres.locres")
            locres_blob = build_locres_bytes([("", "K", "Play")], version=2)
            from formats.locres_handler import parse_locres_bytes

            parsed_locres = parse_locres_bytes(locres_blob)
            _stage_locres_with_merge(
                game_dir=ugame,
                internal_path="C:/../../escaped_locres.locres",
                out_locres=parsed_locres,
                pak_version=8,
                source_pak=os.path.join(ugame, "base.pak"),
            )
            self.assertFalse(os.path.exists(escaped_locres))

            # UnrealPakFormatHandler.save with drive/traversal in raw["internal_path"]
            from formats.ini_handler import IniFormatHandler

            ini_doc = IniFormatHandler().load_from_text("Key=Hello\n")
            pak_doc = ParsedDocument(
                format_name="unreal_pak",
                raw_data={
                    "inner_mode": "ini",
                    "inner_ext": ".ini",
                    "inner_doc": ini_doc,
                    "pak_path": os.path.join(ugame, "base.pak"),
                    "internal_path": "C:\\..\\..\\escaped_pak.ini",
                    "mount_point": "../../../",
                    "pak_version": 8,
                },
                entries=ini_doc.entries,
                game_dir=ugame,
            )
            UnrealPakFormatHandler().save(
                os.path.join(ugame, "base.pak") + "::escaped_pak.ini",
                pak_doc,
                {k: "مرحبا" for k, _, _ in ini_doc.entries},
            )
            self.assertFalse(os.path.exists(os.path.join(tmp, "escaped_pak.ini")))
            self.assertTrue(
                os.path.isfile(
                    os.path.join(ugame, ".arabic_translator", "unreal_staging", "files", "escaped_pak.ini")
                )
            )

            # UnrealUassetDataTableFormatHandler.save loose traversal blocked inside game_dir
            fake_asset = MagicMock()
            fake_asset.uasset_path = "../../outside_dt.uasset"
            fake_asset.uexp_path = None
            fake_asset.is_split_uexp = False
            fake_asset.source_pak = None
            fake_asset.pak_version = 8
            fake_asset.uasset_bytes = b"ORIG"
            dt_doc = ParsedDocument(
                format_name="unreal_uasset_datatable",
                raw_data={
                    "game_dir": ugame,
                    "anchor_path": ugame,
                    "proj_name": "Game",
                    "assets": [fake_asset],
                },
                entries=[((0, 0), "DT.row.val", "Hello")],
                game_dir=ugame,
            )
            with patch(
                "formats.unreal_pak_handler.patch_datatable_uasset_pair",
                return_value=(b"PATCHED", None),
            ):
                UnrealUassetDataTableFormatHandler().save(ugame + "::UASSET_DATATABLE/Game", dt_doc, {(0, 0): "مرحبا"})
            self.assertFalse(os.path.exists(os.path.join(tmp, "outside_dt.uasset")))
            self.assertTrue(os.path.isfile(os.path.join(ugame, "outside_dt.uasset")))

            # Verify staging_manifest.json keys themselves contain no drive letters or traversal
            manifest_now = load_staging_manifest(ugame)
            manifest_keys = list(manifest_now.get("entries", {}).keys())
            self.assertEqual(sorted(manifest_keys), ["escaped_locres.locres", "escaped_pak.ini"])

            # UnrealUassetDataTableFormatHandler.save with source_pak set sanitizes manifest keys too
            pak_dt_asset = MagicMock()
            pak_dt_asset.uasset_path = "C:\\../../Game/Content/DT_Items.uasset"
            pak_dt_asset.uexp_path = "C:\\../../Game/Content/DT_Items.uexp"
            pak_dt_asset.is_split_uexp = True
            pak_dt_asset.source_pak = os.path.join(ugame, "base.pak")
            pak_dt_asset.pak_version = 8
            pak_dt_asset.uasset_bytes = b"ORIG"
            pak_dt_asset.uexp_bytes = b"UEXP"
            dt_pak_doc = ParsedDocument(
                format_name="unreal_uasset_datatable",
                raw_data={
                    "game_dir": ugame,
                    "anchor_path": ugame,
                    "proj_name": "Game",
                    "assets": [pak_dt_asset],
                },
                entries=[((0, 0), "DT.row.val", "Hello")],
                game_dir=ugame,
            )
            with patch(
                "formats.unreal_pak_handler.patch_datatable_uasset_pair",
                return_value=(b"PATCHED_UA", b"PATCHED_UE"),
            ):
                UnrealUassetDataTableFormatHandler().save(
                    ugame + "::UASSET_DATATABLE/Game", dt_pak_doc, {(0, 0): "مرحبا"}
                )
            manifest_after_dt = load_staging_manifest(ugame)["entries"]
            self.assertIn("Game/Content/DT_Items.uasset", manifest_after_dt)
            self.assertIn("Game/Content/DT_Items.uexp", manifest_after_dt)
            for mk in manifest_after_dt.keys():
                self.assertNotIn("..", mk)
                self.assertNotIn(":", mk)

    def test_sec02_bounded_decompression_and_allocations(self) -> None:
        # 1) Unreal zlib and gzip bombs rejected cleanly
        zbomb = zlib.compress(b"A" * (256 * 1024))
        self.assertIsNone(_decompress_chunk(zbomb, "zlib", expected_size=1024))
        gbomb = gzip.compress(b"B" * (256 * 1024))
        self.assertIsNone(_decompress_chunk(gbomb, "gzip", expected_size=1024))

        # Valid small zlib/gzip still work
        z_ok = zlib.compress(b"Hello Unreal")
        self.assertEqual(_decompress_chunk(z_ok, "zlib", expected_size=12), b"Hello Unreal")
        g_ok = gzip.compress(b"Hello Gzip")
        self.assertEqual(_decompress_chunk(g_ok, "gzip", expected_size=10), b"Hello Gzip")

        # Oversized expected_size rejected before ctypes/lz4 allocation
        huge = _MAX_PAK_DECOMPRESSED_CHUNK_BYTES + 1
        self.assertIsNone(_decompress_chunk(b"1234", "lz4", expected_size=huge))
        self.assertIsNone(_decompress_chunk(b"1234", "oodle", expected_size=huge))
        self.assertIsNone(_decompress_chunk(b"1234", "zstd", expected_size=huge))

        # 2) Unity lz4_decompress_block huge match_len capped to uncompressed_size
        # token=0x1F (1 literal, match_len base 19) + 'A' + offset=1 + extended match_len (255, 255, 0)
        lz4_src = bytes([0x1F, ord("A"), 0x01, 0x00, 255, 255, 0])
        self.assertEqual(lz4_decompress_block(lz4_src, uncompressed_size=32), b"A" * 32)

        # 3) Ren'Py RPA / RPYC unpickler rejects huge bytes/bytearray allocation
        huge_ba_pickle = b"cbuiltins\nbytearray\n(I1000000000\ntR."
        huge_b_pickle = b"cbuiltins\nbytes\n(I1000000000\ntR."
        with self.assertRaises(pickle.UnpicklingError):
            _SafeRpaIndexUnpickler(io.BytesIO(huge_ba_pickle)).load()
        with self.assertRaises(pickle.UnpicklingError):
            _SafeRpaIndexUnpickler(io.BytesIO(huge_b_pickle)).load()
        with self.assertRaises(_SecurityUnpicklingError):
            _InertAstUnpickler(io.BytesIO(huge_ba_pickle)).load()
        with self.assertRaises(_SecurityUnpicklingError):
            _InertAstUnpickler(io.BytesIO(huge_b_pickle)).load()

        # Legitimate bytes/bytearray inside RPA/RPYC still load
        small_ok = _SafeRpaIndexUnpickler(io.BytesIO(pickle.dumps({b"a.rpy": [(0, 1, b"x")]}, protocol=2))).load()
        self.assertIn(b"a.rpy", small_ok)

        # 4) parse_rpa_index stops if index exceeds _MAX_RPA_INDEX_BYTES (raw and zlib-bomb)
        with tempfile.TemporaryDirectory() as tmp:
            rpa_path = os.path.join(tmp, "huge.rpa")
            with open(rpa_path, "wb") as f:
                f.write(b"RPA-3.0 0000000000000020 00000000\n")
                f.seek(0x20)
                f.write(b"x" * 64)
            with patch("engines.renpy.rpa_parser._MAX_RPA_INDEX_BYTES", 32):
                self.assertIsNone(parse_rpa_index(rpa_path))

            rpa_bomb = os.path.join(tmp, "bomb.rpa")
            compressed_bomb = zlib.compress(b"A" * 4096)
            with open(rpa_bomb, "wb") as f:
                f.write(b"RPA-3.0 0000000000000020 00000000\n")
                f.seek(0x20)
                f.write(compressed_bomb)
            with patch("engines.renpy.rpa_parser._MAX_RPA_INDEX_BYTES", 512):
                self.assertIsNone(parse_rpa_index(rpa_bomb))

        # 5) _try_zstd_decompress caps oversized output from decompress() and ZstdDecompressor(max_length=...)
        fake_mod_plain = types.SimpleNamespace(decompress=lambda _chunk: b"Z" * 10000)
        with patch("engines.unreal.pak_parser._get_zstd_module", return_value=fake_mod_plain):
            self.assertIsNone(_try_zstd_decompress(b"zstd_chunk", expected_size=128))

        class _FakePyZstdDec:
            def decompress(self, _chunk, max_length=None):
                return b"Z" * (max_length if max_length is not None else 10000)

        fake_mod_dec = types.SimpleNamespace(ZstdDecompressor=_FakePyZstdDec)
        with patch("engines.unreal.pak_parser._get_zstd_module", return_value=fake_mod_dec):
            self.assertIsNone(_try_zstd_decompress(b"zstd_chunk", expected_size=128))

        # 6) _read_pak_entry_from_handle breaks when remaining <= 0 instead of decompressing trailing blocks
        pak_info = PakInfo(
            container_path="dummy.pak",
            version=8,
            index_offset=0,
            index_size=0,
            mount_point="../../../",
            compression_methods=["Zlib"],
        )
        b1 = zlib.compress(b"HELLO!")
        b2 = zlib.compress(b"SHOULD_NOT_READ")
        entry = PakEntry(
            path="a.bin",
            offset=0,
            compressed_size=len(b1) + len(b2),
            uncompressed_size=6,
            compression_method="Zlib",
            compression_blocks=[(100, 100 + len(b1)), (100 + len(b1), 100 + len(b1) + len(b2))],
            compression_block_size=6,
        )
        buf = bytearray(200)
        buf[100 : 100 + len(b1)] = b1
        buf[100 + len(b1) : 100 + len(b1) + len(b2)] = b2
        seen_expected = []

        def _spy_decomp(blob, method, expected, pak_path=""):
            seen_expected.append(expected)
            return zlib.decompress(blob)

        with patch(
            "engines.unreal.pak_parser._parse_local_pak_entry_header",
            return_value=(
                {
                    "compression_blocks": entry.compression_blocks,
                    "compression_block_size": 6,
                },
                100,
                "Zlib",
                False,
            ),
        ), patch("engines.unreal.pak_parser._decompress_chunk", side_effect=_spy_decomp):
            out = _read_pak_entry_from_handle(pak_info, entry, io.BytesIO(bytes(buf)))
        self.assertEqual(out, b"HELLO!")
        self.assertEqual(seen_expected, [6])

    def test_core22_protector_redos_linear_and_multiline_mask(self) -> None:
        t0 = time.perf_counter()
        out, _ = _normalize_corrupted_tokens("[" * 80 + "text", expected_count=1)
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 0.25)
        self.assertEqual(out, "[" * 80 + "text")

        # Existing corruption normalization behavior preserved
        fixed, reps = _normalize_corrupted_tokens("انظر [ [ ٠ ] ] و【1】", expected_count=2)
        self.assertEqual(fixed, "انظر [[[0]]] و[[[1]]]")
        self.assertGreaterEqual(reps, 2)

        # Multiline direct mask_line no longer raises AttributeError
        m = mask_line("  Hello\n{0}  ")
        self.assertEqual(m.lead_ws, "  ")
        self.assertEqual(m.trail_ws, "  ")
        self.assertEqual(m.placeholders, ["{0}"])

    def test_core23_backup_case_insensitive_locks_and_gui_close(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, "Config")
            os.makedirs(cfg_dir, exist_ok=True)
            ini_upper = os.path.join(cfg_dir, "DefaultEngine.ini")
            ini_lower = os.path.join(tmp, "config", "defaultengine.ini")
            with open(ini_upper, "w", encoding="utf-8") as f:
                f.write("[URL]\nGame=Orig\n")

            BackupManager.backup_file(tmp, ini_upper)
            # Even with different casing, must not be added to created_files
            BackupManager.register_created_file(tmp, ini_lower)
            BackupManager.track_target_before_write(tmp, ini_lower)

            manifest = BackupManager.load_manifest(tmp)
            self.assertEqual(manifest.get("created_files", []), [])

            with open(ini_upper, "w", encoding="utf-8") as f:
                f.write("[URL]\nGame=Modified\n")

            restored, _ = AutoTranslatorPipeline.rollback(tmp, clear_cache=True)
            self.assertTrue(os.path.isfile(ini_upper))
            with open(ini_upper, "r", encoding="utf-8") as f:
                self.assertIn("Orig", f.read())
            self.assertFalse(os.path.exists(BackupManager.get_state_dir(tmp)))
            self.assertTrue(any("DefaultEngine.ini".lower() in r.lower() for r in restored))

        # GameProcessLock blocks concurrent rollback and update_font
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = BackupManager.get_state_dir(tmp)
            os.makedirs(state_dir, exist_ok=True)
            with open(os.path.join(state_dir, GameProcessLock.LOCK_FILENAME), "w", encoding="utf-8") as f:
                json.dump({"pid": os.getpid()}, f)

            rb_res, rb_warns = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(rb_res, [])
            self.assertTrue(any("نشطة" in w for w in rb_warns))

            uf_rep = AutoTranslatorPipeline().update_font(tmp)
            self.assertFalse(uf_rep.success)
            self.assertTrue(any("نشطة" in e for e in uf_rep.errors))

        # GUI _on_window_close joins active background thread before root.destroy()
        import tkinter as tk
        from ui.gui import TranslatorGUI

        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tkinter display unavailable: {exc}")

        joined = threading.Event()
        release = threading.Event()

        def _bg() -> None:
            release.wait(timeout=2.0)
            joined.set()

        app = TranslatorGUI(root=root, initial_game_dir="", pipeline=AutoTranslatorPipeline())
        t = threading.Thread(target=_bg, daemon=True)
        app._active_bg_thread = t
        t.start()
        threading.Timer(0.05, release.set).start()
        app._on_window_close()
        self.assertTrue(joined.is_set())

        # Verify real start_scan_async and start_translate_async track & join _active_bg_thread
        class _StubPipe:
            def __init__(self, gate: threading.Event, done_flag: threading.Event) -> None:
                self._gate = gate
                self._done = done_flag
                self.shape_arabic = True

            def scan(self, game_dir: str, status_cb=None):
                self._gate.wait(timeout=2.0)
                self._done.set()
                return MagicMock()

            def translate(self, game_dir: str, **kwargs):
                self._gate.wait(timeout=2.0)
                self._done.set()
                return MagicMock(success=True)

        with tempfile.TemporaryDirectory() as tmp:
            for mode in ("scan", "translate"):
                gate = threading.Event()
                done_flag = threading.Event()
                stub_pipe = _StubPipe(gate, done_flag)
                try:
                    r2 = tk.Tk()
                    r2.withdraw()
                except tk.TclError as exc:
                    self.skipTest(f"Tkinter display unavailable: {exc}")
                gui2 = TranslatorGUI(root=r2, initial_game_dir=tmp, pipeline=stub_pipe)
                gui2.game_dir_var.set(tmp)
                if mode == "scan":
                    gui2.start_scan_async(game_dir=tmp)
                else:
                    gui2.start_translate_async()
                worker_ref = gui2._active_bg_thread
                self.assertIsNotNone(worker_ref)
                threading.Timer(0.05, gate.set).start()
                gui2._on_window_close()
                self.assertTrue(done_flag.is_set())
                self.assertIsNone(gui2._active_bg_thread)

    def test_core24_atomic_replace_retry_unity_locres_unreal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # UnityInjector._run_csc_compile retries transient PermissionError via _replace_with_retry
            cs_path = os.path.join(tmp, "Dummy.cs")
            with open(cs_path, "w", encoding="utf-8") as f:
                f.write("// dummy\n")
            out_dll = os.path.join(tmp, "Out.dll")
            inj = UnityInjector(template_cs_path=cs_path)

            def _fake_run(cmd, **kwargs):
                out_arg = next(a[5:] for a in cmd if a.startswith("/out:"))
                with open(out_arg, "wb") as df:
                    df.write(b"MZ_TEST")
                m = MagicMock()
                m.returncode = 0
                m.stdout = ""
                m.stderr = ""
                return m

            real_replace = os.replace
            attempts = {"n": 0}

            def _flaky_replace(src, dst):
                attempts["n"] += 1
                if attempts["n"] == 1:
                    raise PermissionError("transient AV lock")
                return real_replace(src, dst)

            with patch("engines.unity.injector.subprocess.run", side_effect=_fake_run), patch(
                "core.backup.os.replace", side_effect=_flaky_replace
            ), patch("core.backup.time.sleep"):
                ok, _ = inj._run_csc_compile("csc.exe", [], [], out_dll)
            self.assertTrue(ok)
            self.assertEqual(attempts["n"], 2)
            self.assertTrue(os.path.isfile(out_dll))

            # LocresFormatHandler.save and unreal_pak_handler manifest leave no .tmp files
            loc_path = os.path.join(tmp, "Game.locres")
            with open(loc_path, "wb") as f:
                f.write(build_locres_bytes([("", "K1", "Hello")], version=2))
            handler = LocresFormatHandler()
            doc = handler.load(loc_path)
            handler.save(loc_path, doc, {(0, 0): "مرحبا"})
            self.assertFalse(os.path.exists(loc_path + ".tmp"))

            save_staging_manifest(tmp, {"entries": {"a": {"staged_path": "x"}}})
            self.assertFalse(
                os.path.exists(
                    os.path.join(BackupManager.get_state_dir(tmp), "unreal_staging", "staging_manifest.json.tmp")
                )
            )

    def test_core25_google_batch_split_on_400_413_414_and_retry_after(self) -> None:
        for status_code in (400, 413, 414):
            seen_batches = []

            def _caller_split(batch_text: str, endpoint_name: str, src: str, dst: str, code=status_code) -> str:
                lines = batch_text.split("\n")
                seen_batches.append(lines)
                if len(lines) > 1:
                    raise urllib.error.HTTPError("https://example.test", code, f"HTTP {code}", {}, None)
                return f"AR:{lines[0]}"

            tr = GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=_caller_split)
            res, sent, cached = tr.translate_lines(["Line one", "Line two", "Line three"])
            self.assertEqual(res["Line one"], "AR:Line one")
            self.assertEqual(res["Line two"], "AR:Line two")
            self.assertEqual(res["Line three"], "AR:Line three")
            self.assertEqual(sent, 1)
            self.assertEqual(cached, 0)
            self.assertIn(["Line one", "Line two", "Line three"], seen_batches)

        # HTTP 429 Retry-After respected safely on HTTPMessage headers (numeric and HTTP-date strings)
        calls_429 = {"n": 0}
        sleeps = []

        def _caller_429(batch_text: str, endpoint_name: str, src: str, dst: str) -> str:
            calls_429["n"] += 1
            if calls_429["n"] == 1:
                hdrs = http.client.HTTPMessage()
                hdrs.add_header("Retry-After", "4.5")
                raise urllib.error.HTTPError("https://example.test", 429, "Too Many", hdrs, None)
            if calls_429["n"] == 2:
                hdrs2 = http.client.HTTPMessage()
                hdrs2.add_header("Retry-After", "Wed, 21 Oct 2015 07:28:00 GMT")
                raise urllib.error.HTTPError("https://example.test", 429, "Too Many", hdrs2, None)
            return "مرحبا"

        tr2 = GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=_caller_429)
        with patch("translators.google_batch.time.sleep", side_effect=lambda s: sleeps.append(s)):
            res2, _, _ = tr2.translate_lines(["Hello"])
        self.assertEqual(res2["Hello"], "مرحبا")
        self.assertTrue(any(s >= 4.5 for s in sleeps))

    def test_core26_xml_comment_before_doctype_ue_log_cleanup_and_iostore_header(self) -> None:
        # 1) XML comment before DOCTYPE preserved
        xml_text = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<!-- file header comment -->\n'
            '<!DOCTYPE strings>\n'
            '<strings><s id="1">Hello</s></strings>\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            xml_path = os.path.join(tmp, "strings.xml")
            with open(xml_path, "w", encoding="utf-8") as f:
                f.write(xml_text)
            xh = XmlFormatHandler()
            doc = xh.load(xml_path)
            self.assertEqual(doc.raw_data["doctype"], "<!DOCTYPE strings>")
            xh.save(xml_path, doc, {(0, "text"): "مرحبا"})
            with open(xml_path, "r", encoding="utf-8") as f:
                saved = f.read()
            self.assertIn("<!-- file header comment -->", saved)
            self.assertIn("<!DOCTYPE strings>", saved)
            self.assertLess(saved.index("<!-- file header comment -->"), saved.index("<!DOCTYPE strings>"))
            self.assertIn("مرحبا", saved)

        # 2) BackupManager.rollback cleans up arabic_ue_font.log at root and beside arabic_ue_font.ini
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = os.path.join(tmp, "Game", "Binaries", "Win64")
            os.makedirs(bin_dir, exist_ok=True)
            ini_p = os.path.join(bin_dir, "arabic_ue_font.ini")
            log_bin = os.path.join(bin_dir, "arabic_ue_font.log")
            log_root = os.path.join(tmp, "arabic_ue_font.log")
            with open(ini_p, "w", encoding="utf-8") as f:
                f.write("Enabled=1\n")
            BackupManager.register_created_file(tmp, ini_p)
            with open(log_bin, "w", encoding="utf-8") as f:
                f.write("log\n")
            with open(log_root, "w", encoding="utf-8") as f:
                f.write("log\n")

            BackupManager.rollback(tmp, clear_cache=True)
            self.assertFalse(os.path.exists(ini_p))
            self.assertFalse(os.path.exists(log_bin))
            self.assertFalse(os.path.exists(log_root))

        # 3) IoStore container accepts toc_header_size = 300 (>256, <=1024)
        with tempfile.TemporaryDirectory() as tmp:
            utoc_path = os.path.join(tmp, "pakchunk0-Windows.utoc")
            hdr_size = 300
            buf = bytearray(hdr_size)
            buf[0:16] = UTOC_MAGIC
            buf[16] = 5  # version
            struct.pack_into("<9I", buf, 20, hdr_size, 0, 0, 12, 0, 0, 65536, 0, 1)
            buf[80] = 0
            with open(utoc_path, "wb") as f:
                f.write(buf)
            cont = parse_iostore_container(utoc_path, auto_resolve_key=False)
            self.assertIsNotNone(cont)
            assert cont is not None
            self.assertEqual(cont.version, 5)
            utoc_hdr = parse_utoc_header(utoc_path)
            self.assertIsNotNone(utoc_hdr)
            assert utoc_hdr is not None
            self.assertTrue(utoc_hdr.header_complete)
            self.assertEqual(utoc_hdr.version, 5)


if __name__ == "__main__":
    unittest.main()
