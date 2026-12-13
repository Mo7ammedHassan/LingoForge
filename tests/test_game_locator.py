# -*- coding: utf-8 -*-
"""اختبارات الاكتشاف التلقائي لجذر اللعبة ومواقع ملفات اللغة عبر جميع المحركات."""

import json
import os
import struct
import sys
import tempfile
import tkinter as tk
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.game_locator import resolve_game_root
from core.models import PipelineReport
from core.pipeline import AutoTranslatorPipeline
from engines.godot.detector import GodotDetector
from engines.godot.pck_parser import build_godot_pck_blob
from engines.registry import detect_engine_adapter
from engines.unreal.pak_parser import build_unreal_pak_blob
from formats.locres_handler import build_locres_bytes
from translators.google_batch import GoogleBatchTranslator
from ui.gui import TranslatorGUI


def _make_pe64() -> bytes:
    buf = bytearray(256)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0x8664)
    return bytes(buf)


def _make_pe32() -> bytes:
    buf = bytearray(256)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0x014C)
    return bytes(buf)


def _write_bytes(path: str, payload: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(payload)


def _write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _build_unity_game(root: str, exe_name: str = "MyUnityGame.exe") -> str:
    data_name = os.path.splitext(exe_name)[0] + "_Data"
    managed = os.path.join(root, data_name, "Managed")
    loc_dir = os.path.join(root, data_name, "StreamingAssets", "Localization")
    _write_bytes(os.path.join(root, exe_name), _make_pe64())
    _write_bytes(os.path.join(managed, "Assembly-CSharp.dll"), b"MZ")
    _write_bytes(os.path.join(managed, "Unity.TextMeshPro.dll"), b"MZ")
    _write_text(
        os.path.join(loc_dir, "English.json"),
        json.dumps(
            {
                "Play": "New Game",
                "Options": "Options",
                "Audio": "Audio Settings",
                "Save": "Save Game",
                "Quit": "Quit",
            }
        ),
    )
    return os.path.abspath(root)


def _build_rpgmaker_game(root: str, mz: bool = False) -> str:
    _write_bytes(os.path.join(root, "Game.exe"), _make_pe64())
    if mz:
        _write_text(os.path.join(root, "js", "rmmz_core.js"), "// rmmz")
        data_dir = os.path.join(root, "data")
    else:
        _write_text(os.path.join(root, "www", "index.html"), "<html></html>")
        data_dir = os.path.join(root, "www", "data")
    _write_text(
        os.path.join(data_dir, "System.json"),
        json.dumps({"gameTitle": "Hero Quest", "terms": {"basic": ["Level", "LV"]}}),
    )
    return os.path.abspath(root)


def _build_godot4_game(root: str) -> str:
    po_bytes = b'msgid ""\nmsgstr ""\n\nmsgid "New Game"\nmsgstr "New Game"\n'
    pck_blob = build_godot_pck_blob(
        {"res://locale/en.po": po_bytes},
        pack_format_version=2,
        godot_version=(4, 2, 1),
    )
    _write_bytes(os.path.join(root, "SpaceGame.exe"), _make_pe64())
    _write_bytes(os.path.join(root, "SpaceGame.pck"), pck_blob)
    return os.path.abspath(root)


def _build_renpy_game(root: str) -> str:
    _write_bytes(os.path.join(root, "Novel.exe"), _make_pe64())
    _write_text(
        os.path.join(root, "renpy", "vc_version.py"),
        "version_tuple = (8, 2, 3, 24061702)\n",
    )
    os.makedirs(os.path.join(root, "renpy", "text"), exist_ok=True)
    os.makedirs(os.path.join(root, "lib", "py3-windows-x86_64"), exist_ok=True)
    _write_text(
        os.path.join(root, "game", "script.rpy"),
        'label start:\n    "Welcome to the visual novel!"\n',
    )
    _write_text(
        os.path.join(root, "game", "tl", "english", "script.rpy"),
        "# tl english\n",
    )
    return os.path.abspath(root)


def _build_unreal_game(root: str, proj_name: str = "QuestUE") -> str:
    _write_text(
        os.path.join(root, f"{proj_name}.uproject"),
        json.dumps({"FileVersion": 3, "EngineAssociation": "5.3"}),
    )
    os.makedirs(os.path.join(root, "Engine", "Binaries", "Win64"), exist_ok=True)
    _write_bytes(
        os.path.join(root, proj_name, "Binaries", "Win64", f"{proj_name}-Win64-Shipping.exe"),
        _make_pe64(),
    )
    locres_blob = build_locres_bytes([("Game", "StartBtn", "New Game")], version=3)
    pak_blob = build_unreal_pak_blob(
        {f"{proj_name}/Content/Localization/Game/en/Game.locres": locres_blob}
    )
    _write_bytes(
        os.path.join(root, proj_name, "Content", "Paks", f"{proj_name}-Windows.pak"),
        pak_blob,
    )
    return os.path.abspath(root)


class GameLocatorTests(unittest.TestCase):
    def test_nested_wrapper_discovery_for_all_five_engines_and_sibling_noise(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Unity inside 2-level repack wrapper with _CommonRedist and Soundtrack siblings
            u_wrap = os.path.join(tmp, "UnityWrapper")
            u_inner = _build_unity_game(os.path.join(u_wrap, "Build", "MyUnityGame"))
            os.makedirs(os.path.join(u_wrap, "_CommonRedist", "vcredist"), exist_ok=True)
            _write_bytes(os.path.join(u_wrap, "_CommonRedist", "vcredist", "vc_redist.exe"), _make_pe64())
            os.makedirs(os.path.join(u_wrap, "Soundtrack"), exist_ok=True)
            _, u_eng = detect_engine_adapter(u_wrap)
            self.assertTrue(u_eng.supported)
            self.assertEqual(u_eng.engine_name, "Unity")
            self.assertEqual(os.path.abspath(u_eng.game_dir), u_inner)
            self.assertEqual(u_eng.resolution_kind, "nested")
            self.assertEqual(os.path.abspath(u_eng.requested_dir), os.path.abspath(u_wrap))

            # 2. RPG Maker MV inside wrapper
            r_wrap = os.path.join(tmp, "RpgWrapper")
            r_inner = _build_rpgmaker_game(os.path.join(r_wrap, "RpgWrapper"))
            _, r_eng = detect_engine_adapter(r_wrap)
            self.assertTrue(r_eng.supported)
            self.assertEqual(r_eng.engine_name, "RPG Maker MV")
            self.assertEqual(os.path.abspath(r_eng.game_dir), r_inner)
            self.assertEqual(r_eng.resolution_kind, "nested")

            # 3. Godot 4 inside wrapper (while direct GodotDetector(wrapper) stays False)
            g_wrap = os.path.join(tmp, "GodotWrapper")
            g_inner = _build_godot4_game(os.path.join(g_wrap, "Game", "SpaceGame"))
            self.assertFalse(GodotDetector().detect(g_wrap).supported)
            _, g_eng = detect_engine_adapter(g_wrap)
            self.assertTrue(g_eng.supported)
            self.assertEqual(g_eng.engine_name, "Godot 4")
            self.assertEqual(os.path.abspath(g_eng.game_dir), g_inner)
            self.assertEqual(g_eng.resolution_kind, "nested")

            # 4. Ren'Py inside wrapper
            rn_wrap = os.path.join(tmp, "RenpyWrapper")
            rn_inner = _build_renpy_game(os.path.join(rn_wrap, "Release", "Novel"))
            _, rn_eng = detect_engine_adapter(rn_wrap)
            self.assertTrue(rn_eng.supported)
            self.assertEqual(rn_eng.engine_name, "Ren'Py")
            self.assertEqual(os.path.abspath(rn_eng.game_dir), rn_inner)
            self.assertEqual(rn_eng.resolution_kind, "nested")

            # 5. Unreal 5 inside wrapper
            ue_wrap = os.path.join(tmp, "UnrealWrapper")
            ue_inner = _build_unreal_game(os.path.join(ue_wrap, "QuestUE_Release"))
            _, ue_eng = detect_engine_adapter(ue_wrap)
            self.assertTrue(ue_eng.supported)
            self.assertEqual(ue_eng.engine_name, "Unreal Engine")
            self.assertEqual(os.path.abspath(ue_eng.game_dir), ue_inner)
            self.assertEqual(ue_eng.resolution_kind, "nested")

    def test_end_to_end_scan_translate_and_rollback_from_wrapper_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = os.path.join(tmp, "OuterFolder")
            inner = _build_unity_game(os.path.join(wrapper, "InnerGame"), exe_name="InnerGame.exe")
            os.makedirs(os.path.join(wrapper, "Bonus"), exist_ok=True)

            def fake_ep(batch_text, _ep, _sl, _tl):
                mapping = {
                    "New Game": "لعبة جديدة",
                    "Options": "خيارات",
                    "Audio Settings": "إعدادات الصوت",
                    "Save Game": "حفظ اللعبة",
                    "Quit": "خروج",
                }
                return "\n".join(mapping.get(line, line) for line in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            scan_rep = pipe.scan(wrapper)
            self.assertTrue(scan_rep.success)
            self.assertEqual(os.path.abspath(scan_rep.engine.game_dir), inner)
            self.assertEqual(scan_rep.engine.resolution_kind, "nested")
            self.assertIsNotNone(scan_rep.selected_file)
            self.assertEqual(scan_rep.warnings, [])

            tr_rep = pipe.translate(wrapper, skip_inject=True)
            self.assertTrue(tr_rep.success, tr_rep.errors)
            self.assertEqual(os.path.abspath(tr_rep.engine.game_dir), inner)
            self.assertFalse(os.path.exists(os.path.join(wrapper, ".arabic_translator")))
            self.assertTrue(os.path.isdir(os.path.join(inner, ".arabic_translator")))

            loc_json = os.path.join(inner, "InnerGame_Data", "StreamingAssets", "Localization", "English.json")
            self.assertTrue(os.path.isfile(loc_json + ".bak"))
            with open(loc_json, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertNotEqual(data["Play"], "New Game")

            restored, warns = AutoTranslatorPipeline.rollback(wrapper)
            self.assertEqual(warns, [])
            self.assertTrue(restored)
            with open(loc_json, "r", encoding="utf-8") as f:
                restored_data = json.load(f)
            self.assertEqual(restored_data["Play"], "New Game")

    def test_upward_resolution_from_subfolders_and_exe_file_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Unity subfolders & exe
            u_root = _build_unity_game(os.path.join(tmp, "UnityGame"))
            for sub in (
                os.path.join(u_root, "MyUnityGame_Data"),
                os.path.join(u_root, "MyUnityGame_Data", "StreamingAssets"),
                os.path.join(u_root, "MyUnityGame_Data", "StreamingAssets", "Localization"),
                os.path.join(u_root, "MyUnityGame.exe"),
            ):
                _, eng = detect_engine_adapter(sub)
                self.assertTrue(eng.supported, f"Failed upward resolve from {sub}")
                self.assertEqual(os.path.abspath(eng.game_dir), u_root)
                self.assertEqual(eng.resolution_kind, "parent")

            # RPG Maker www/data and Game.exe
            r_root = _build_rpgmaker_game(os.path.join(tmp, "RpgGame"))
            for sub in (
                os.path.join(r_root, "www", "data"),
                os.path.join(r_root, "Game.exe"),
            ):
                _, eng = detect_engine_adapter(sub)
                self.assertTrue(eng.supported, f"Failed upward resolve from {sub}")
                self.assertEqual(os.path.abspath(eng.game_dir), r_root)
                self.assertEqual(eng.resolution_kind, "parent")

            # Unreal Binaries/Win64, Content/Paks, and Shipping exe
            ue_root = _build_unreal_game(os.path.join(tmp, "UnrealGame"))
            for sub in (
                os.path.join(ue_root, "QuestUE", "Binaries", "Win64"),
                os.path.join(ue_root, "QuestUE", "Content", "Paks"),
                os.path.join(ue_root, "QuestUE", "Binaries", "Win64", "QuestUE-Win64-Shipping.exe"),
            ):
                _, eng = detect_engine_adapter(sub)
                self.assertTrue(eng.supported, f"Failed upward resolve from {sub}")
                self.assertEqual(os.path.abspath(eng.game_dir), ue_root)
                self.assertEqual(eng.resolution_kind, "parent")

            # Ren'Py game/tl/english
            rn_root = _build_renpy_game(os.path.join(tmp, "RenpyGame"))
            _, rn_eng = detect_engine_adapter(os.path.join(rn_root, "game", "tl", "english"))
            self.assertTrue(rn_eng.supported)
            self.assertEqual(os.path.abspath(rn_eng.game_dir), rn_root)
            self.assertEqual(rn_eng.resolution_kind, "parent")

    def test_unreal3_inside_wrapper_reports_unsupported_ue3(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wrap = os.path.join(tmp, "UE3Wrap")
            inner = os.path.join(wrap, "OldGame")
            _write_bytes(os.path.join(inner, "Binaries", "Win32", "OldGame.exe"), _make_pe32())
            _write_bytes(os.path.join(inner, "Binaries", "Redist", "UE3Redist.exe"), _make_pe32())
            _write_text(os.path.join(inner, "Engine", "Config", "BaseEngine.ini"), "[URL]\n")
            _write_bytes(os.path.join(inner, "Game", "CookedPC", "Game_LOC_INT.upk"), b"\xC1\x83\x2A\x9E")
            _write_text(os.path.join(inner, "Game", "Localization", "INT", "Game.int"), "[Menu]\nPlay=Play\n")

            _, eng = detect_engine_adapter(wrap)
            self.assertFalse(eng.supported)
            self.assertEqual(eng.engine_name, "Unreal Engine 3")
            self.assertEqual(eng.resolution_kind, "nested")
            self.assertEqual(os.path.abspath(eng.game_dir), os.path.abspath(inner))

    def test_ambiguous_multi_game_folder_refuses_safely_and_does_not_create_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            games_dir = os.path.join(tmp, "GamesCollection")
            g1 = _build_unity_game(os.path.join(games_dir, "AlphaUnity"))
            g2 = _build_rpgmaker_game(os.path.join(games_dir, "BetaRpg"))

            _, eng = detect_engine_adapter(games_dir)
            self.assertFalse(eng.supported)
            self.assertEqual(eng.engine_name, "Multiple")
            self.assertEqual(eng.resolution_kind, "ambiguous")
            found_dirs = {os.path.abspath(item["game_dir"]) for item in eng.discovered_game_dirs}
            self.assertEqual(found_dirs, {g1, g2})

            pipe = AutoTranslatorPipeline()
            rep = pipe.translate(games_dir)
            self.assertFalse(rep.success)
            self.assertEqual(rep.engine.resolution_kind, "ambiguous")
            self.assertFalse(os.path.exists(os.path.join(games_dir, ".arabic_translator")))
            self.assertFalse(os.path.exists(os.path.join(g1, ".arabic_translator")))
            self.assertFalse(os.path.exists(os.path.join(g2, ".arabic_translator")))

            restored, warns = AutoTranslatorPipeline.rollback(games_dir)
            self.assertEqual(restored, [])
            self.assertTrue(warns)

            # Two Unreal games under one collection folder must also be ambiguous
            ue_coll = os.path.join(tmp, "UnrealCollection")
            ue1 = _build_unreal_game(os.path.join(ue_coll, "UEOne"), proj_name="UEOne")
            ue2 = _build_unreal_game(os.path.join(ue_coll, "UETwo"), proj_name="UETwo")
            _, ue_eng = detect_engine_adapter(ue_coll)
            self.assertFalse(ue_eng.supported)
            self.assertEqual(ue_eng.resolution_kind, "ambiguous")
            self.assertEqual(
                {os.path.abspath(i["game_dir"]) for i in ue_eng.discovered_game_dirs},
                {ue1, ue2},
            )

    def test_primary_game_preferred_over_dedicated_server_sibling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wrap = os.path.join(tmp, "Bundle")
            primary = _build_unity_game(os.path.join(wrap, "MainGame"))
            _build_unity_game(os.path.join(wrap, "DedicatedServer"))

            _, eng = detect_engine_adapter(wrap)
            self.assertTrue(eng.supported)
            self.assertEqual(eng.resolution_kind, "nested")
            self.assertEqual(os.path.abspath(eng.game_dir), primary)

    def test_empty_subfolder_inside_game_does_not_walk_upward(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game_root = _build_unity_game(os.path.join(tmp, "GameRoot"))
            empty_sub = os.path.join(game_root, "EmptyRandomFolder")
            os.makedirs(empty_sub, exist_ok=True)

            _, eng = detect_engine_adapter(empty_sub)
            self.assertFalse(eng.supported)
            self.assertEqual(eng.engine_name, "Unknown")
            self.assertEqual(eng.resolution_kind, "not_found")

    def test_pipeline_report_roundtrip_preserves_locator_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wrap = os.path.join(tmp, "Wrap")
            inner = _build_unity_game(os.path.join(wrap, "RealGame"))
            rep = AutoTranslatorPipeline().scan(wrap)
            payload = rep.to_dict()
            restored = PipelineReport.from_dict(payload)
            self.assertEqual(os.path.abspath(restored.engine.game_dir), inner)
            self.assertEqual(os.path.abspath(restored.engine.requested_dir), os.path.abspath(wrap))
            self.assertEqual(restored.engine.resolution_kind, "nested")

    def test_gui_syncs_resolved_root_logs_language_path_and_picker_dialog(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                wrap = os.path.join(tmp, "GuiWrap")
                inner = _build_unity_game(os.path.join(wrap, "NestedUnity"))

                app = TranslatorGUI(root=root, initial_game_dir="", pipeline=AutoTranslatorPipeline())
                rep = app.run_scan(wrap)
                self.assertIsNotNone(rep)
                self.assertTrue(rep.success)
                self.assertEqual(os.path.abspath(app.game_dir_var.get()), inner)
                self.assertIn(inner, app.path_hint_var.get())
                log_text = app.log_text.get("1.0", tk.END)
                self.assertIn("المسار الكامل:", log_text)
                self.assertIn("English.json", log_text)

                # Test ambiguous picker dialog selection
                g2 = _build_rpgmaker_game(os.path.join(tmp, "SecondGame"))
                discovered = [
                    {
                        "game_dir": inner,
                        "relative_path": "NestedUnity",
                        "engine_name": "Unity",
                        "architecture": "x64",
                        "scripting_backend": "Mono",
                    },
                    {
                        "game_dir": g2,
                        "relative_path": "SecondGame",
                        "engine_name": "RPG Maker MV",
                        "architecture": "x64",
                        "scripting_backend": "MV",
                    },
                ]

                def _select_second() -> None:
                    dlg = app._last_game_picker_dialog
                    w = dlg._dialog_widgets
                    w["listbox"].selection_clear(0, tk.END)
                    w["listbox"].selection_set(1)
                    w["select_btn"].invoke()

                root.after(50, _select_second)
                chosen = app._show_game_picker_dialog(discovered)
                self.assertEqual(chosen, g2)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
