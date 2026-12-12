# -*- coding: utf-8 -*-
"""اختبارات الانحدار للدفعة 7: التجميد (PyInstaller)، التحقق من الخطوط، Translator.bat، ونظافة المستودع."""

import io
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import main as cli_main
from core.fonts import (
    _is_usable_font_file,
    get_assets_fonts_dir,
    get_translator_root,
    get_user_data_dir,
    resolve_arabic_font_path,
    resolve_arabic_font_weights,
    validate_custom_font_arg,
)
from core.history import get_dev_games_history_path
from core.pipeline import AutoTranslatorPipeline
from engines.rpgmaker.plugin_patch import get_plugin_source_path
from engines.unity.injector import UnityInjector
from engines.unreal.runtime_font_proxy import _assets_fonts_dir, _runtime_x64_dir
from tests import test_helpers, test_translator_pipeline
from translators.glossary import (
    GamingGlossary,
    get_default_glossary_path,
    get_global_user_glossary_path,
)
from ui.theme import get_theme_config_path, save_theme_config


class Batch7OpsPackagingHardeningTests(unittest.TestCase):
    def test_ops01_frozen_meipass_and_appdata_user_data_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            meipass = os.path.join(tmp, "_MEI12345")
            appdata = os.path.join(tmp, "AppDataRoaming")
            exe_dir = os.path.join(tmp, "DistExeDir")
            exe_path = os.path.join(exe_dir, "LingoForge.exe")

            os.makedirs(os.path.join(meipass, "assets", "fonts"), exist_ok=True)
            os.makedirs(os.path.join(meipass, "assets", "glossary"), exist_ok=True)
            os.makedirs(os.path.join(meipass, "injectors", "unity_runtime"), exist_ok=True)
            os.makedirs(os.path.join(meipass, "injectors", "rpgmaker_runtime"), exist_ok=True)
            os.makedirs(os.path.join(meipass, "injectors", "unreal_runtime", "x64"), exist_ok=True)
            os.makedirs(exe_dir, exist_ok=True)

            with open(
                os.path.join(meipass, "assets", "glossary", "default_gaming_glossary.json"),
                "w",
                encoding="utf-8",
            ) as f:
                json.dump({"exact_ui": {"Play": "العب"}, "inline_terms": []}, f)

            user_dir_expected = os.path.join(appdata, "LingoForge")
            os.makedirs(user_dir_expected, exist_ok=True)
            with open(os.path.join(user_dir_expected, "user_glossary.json"), "w", encoding="utf-8") as f:
                json.dump({"exact_ui": {"CustomBtn": "زر مخصص"}, "inline_terms": []}, f)

            with (
                patch.object(sys, "frozen", True, create=True),
                patch.object(sys, "_MEIPASS", meipass, create=True),
                patch.object(sys, "executable", exe_path),
                patch.dict(os.environ, {"APPDATA": appdata}, clear=False),
            ):
                self.assertEqual(get_translator_root(), os.path.abspath(meipass))
                self.assertEqual(
                    get_assets_fonts_dir(),
                    os.path.join(os.path.abspath(meipass), "assets", "fonts"),
                )
                self.assertEqual(get_user_data_dir(), os.path.abspath(user_dir_expected))
                self.assertEqual(
                    get_default_glossary_path(),
                    os.path.join(os.path.abspath(meipass), "assets", "glossary", "default_gaming_glossary.json"),
                )
                self.assertEqual(
                    get_global_user_glossary_path(),
                    os.path.join(os.path.abspath(user_dir_expected), "user_glossary.json"),
                )
                self.assertEqual(
                    get_dev_games_history_path(),
                    os.path.join(os.path.abspath(user_dir_expected), "dev_games_history.json"),
                )
                self.assertEqual(
                    get_theme_config_path(),
                    os.path.join(os.path.abspath(user_dir_expected), "ui_theme.json"),
                )
                self.assertEqual(
                    UnityInjector().template_cs_path,
                    os.path.join(os.path.abspath(meipass), "injectors", "unity_runtime", "ArabicRuntimeInjector.cs"),
                )
                self.assertEqual(
                    get_plugin_source_path(),
                    os.path.join(os.path.abspath(meipass), "injectors", "rpgmaker_runtime", "AutoTranslator_ArabicText.js"),
                )
                self.assertEqual(
                    _runtime_x64_dir(),
                    os.path.join(os.path.abspath(meipass), "injectors", "unreal_runtime", "x64"),
                )
                self.assertEqual(
                    _assets_fonts_dir(),
                    os.path.join(os.path.abspath(meipass), "assets", "fonts"),
                )

                loaded = GamingGlossary.load()
                self.assertEqual(loaded.match_exact_ui("Play"), "العب")
                self.assertEqual(loaded.match_exact_ui("CustomBtn"), "زر مخصص")

                # حفظ السمة ينشئ المجلد المفقود في APPDATA عند غيابه
                fresh_appdata = os.path.join(tmp, "FreshAppData")
                with patch.dict(os.environ, {"APPDATA": fresh_appdata}, clear=False):
                    self.assertTrue(save_theme_config("midnight", {"bg": "#112233"}))
                    self.assertTrue(
                        os.path.isfile(os.path.join(fresh_appdata, "LingoForge", "ui_theme.json"))
                    )

                # عند غياب APPDATA يعود إلى مجلد sys.executable
                with patch.dict(os.environ, {"APPDATA": ""}, clear=False):
                    self.assertEqual(get_user_data_dir(), os.path.abspath(exe_dir))

    def test_ops01_font_magic_validation_otf_weights_and_cli_font_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1) رفض ملفات > 1KB بدون ترويسة TTF/OTF/WOFF/WOFF2
            garbage = os.path.join(tmp, "garbage.ttf")
            with open(garbage, "wb") as f:
                f.write(b"NOT_A_FONT_" * 200)
            self.assertFalse(_is_usable_font_file(garbage))

            # 2) قبول ترويسات TTF / OTF / WOFF2 الصالحة
            for idx, magic in enumerate((b"\x00\x01\x00\x00", b"OTTO", b"wOF2")):
                p = os.path.join(tmp, f"valid_{idx}.font")
                with open(p, "wb") as f:
                    f.write(magic + b"\x00" * 2048)
                self.assertTrue(_is_usable_font_file(p))

            # 3) اكتشاف أوزان .otf بجانب <Family>-Regular.otf و <Family>.otf
            reg_otf = os.path.join(tmp, "PixelArt-Regular.otf")
            bold_otf = os.path.join(tmp, "PixelArt-Bold.otf")
            light_otf = os.path.join(tmp, "PixelArt-Light.otf")
            for op in (reg_otf, bold_otf, light_otf):
                with open(op, "wb") as f:
                    f.write(b"OTTO" + b"\x00" * 2048)
            weights = resolve_arabic_font_weights(reg_otf, custom_font_path=reg_otf)
            self.assertEqual(weights["regular"], reg_otf)
            self.assertEqual(weights["bold"], bold_otf)
            self.assertEqual(weights["light"], light_otf)

            base_otf = os.path.join(tmp, "Retro.otf")
            base_bold = os.path.join(tmp, "Retro-Bold.otf")
            for op in (base_otf, base_bold):
                with open(op, "wb") as f:
                    f.write(b"OTTO" + b"\x00" * 2048)
            w_base = resolve_arabic_font_weights(base_otf, custom_font_path=base_otf)
            self.assertEqual(w_base["bold"], base_bold)

            # 4) strict=True يعيد None عند تمرير خط غير موجود بينما strict=False يحافظ على البديل
            missing_font = os.path.join(tmp, "does_not_exist.ttf")
            self.assertIsNone(resolve_arabic_font_path(missing_font, strict=True))
            self.assertIsNotNone(resolve_arabic_font_path(missing_font, strict=False))
            self.assertEqual(
                resolve_arabic_font_path(f"  {reg_otf}  ", strict=True),
                os.path.abspath(reg_otf),
            )
            bad_weights = resolve_arabic_font_weights(missing_font, custom_font_path=missing_font)
            self.assertIsNone(bad_weights["bold"])
            self.assertIsNone(bad_weights["light"])

            ok_m, err_m = validate_custom_font_arg(missing_font)
            self.assertFalse(ok_m)
            self.assertIn("غير موجود", err_m or "")

            ok_g, err_g = validate_custom_font_arg(garbage)
            self.assertFalse(ok_g)
            self.assertIn("غير صالح", err_g or "")

            # 5) CLI يرفض --font التالف أو المفقود برمز خروج 1 ورسالة خطأ واضحة
            err_buf = io.StringIO()
            with patch.object(sys, "stderr", err_buf):
                rc_uf = cli_main.main(["update-font", tmp, "--font", missing_font])
            self.assertEqual(rc_uf, 1)
            self.assertIn("غير موجود", err_buf.getvalue())

            err_buf2 = io.StringIO()
            with patch.object(sys, "stderr", err_buf2):
                rc_tr = cli_main.main(["translate", tmp, "--font", garbage])
            self.assertEqual(rc_tr, 1)
            self.assertIn("غير صالح", err_buf2.getvalue())

            # translate-worker يصدر خطأ JSON على stdout
            out_buf = io.StringIO()
            with patch.object(sys, "stdout", out_buf):
                rc_tw = cli_main.main(["translate-worker", tmp, "--font", missing_font])
            self.assertEqual(rc_tw, 1)
            payload = json.loads(out_buf.getvalue().strip())
            self.assertEqual(payload["type"], "error")
            self.assertIn("غير موجود", payload["message"])

            # Pipeline.update_font يرفض الخط المفقود بدلاً من الكتابة الافتراضية الصامتة
            game_dir = os.path.join(tmp, "RenPyFake")
            os.makedirs(os.path.join(game_dir, "game"), exist_ok=True)
            os.makedirs(os.path.join(game_dir, "renpy"), exist_ok=True)
            with open(os.path.join(game_dir, "renpy", "__init__.py"), "w", encoding="utf-8") as f:
                f.write("version_tuple = (8, 2, 0, 0)\n")
            with open(os.path.join(game_dir, "game", "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Hello"\n')
            uf_rep = AutoTranslatorPipeline().update_font(game_dir, font_path=missing_font)
            self.assertFalse(uf_rep.success)
            self.assertTrue(any("غير موجود" in e for e in uf_rep.errors))

    def test_ops01_translator_bat_windowsapps_filter_and_cli_passthrough(self) -> None:
        bat_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "Translator.bat")
        )
        with open(bat_path, "r", encoding="utf-8") as f:
            bat_txt = f.read()
        self.assertIn("\\Microsoft\\WindowsApps\\", bat_txt)
        self.assertIn("goto :run_cli", bat_txt)
        self.assertIn("exit /b %errorlevel%", bat_txt)

        if os.name == "nt":
            proc = subprocess.run(
                ["cmd.exe", "/c", bat_path, "--help"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("scan", proc.stdout)
            self.assertIn("update-font", proc.stdout)

            # تمرير معامل يحتوي '!' لا يُفسده delayed expansion ويعيد رمز الخروج الصحيح
            with tempfile.TemporaryDirectory() as tmp:
                bang_dir = os.path.join(tmp, "Game!Test")
                proc_bang = subprocess.run(
                    ["cmd.exe", "/c", bat_path, "scan", bang_dir],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                self.assertEqual(proc_bang.returncode, 1)

    def test_ops01_main_console_utf8_reconfigure_all_streams(self) -> None:
        calls = []

        class _FakeStream:
            def __init__(self, name: str, boom: bool = False) -> None:
                self.name = name
                self.boom = boom

            def reconfigure(self, **kwargs) -> None:
                if self.boom:
                    raise ValueError("closed stream")
                calls.append((self.name, kwargs))

        with (
            patch.object(sys, "stdout", _FakeStream("stdout")),
            patch.object(sys, "stderr", _FakeStream("stderr")),
            patch.object(sys, "stdin", _FakeStream("stdin", boom=True)),
        ):
            cli_main._configure_console_utf8()

        self.assertEqual(
            calls,
            [
                ("stdout", {"encoding": "utf-8", "errors": "replace"}),
                ("stderr", {"encoding": "utf-8", "errors": "replace"}),
            ],
        )

    def test_ops02_pyproject_toml_gitignore_and_test_helpers(self) -> None:
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        pyproject_path = os.path.join(root, "pyproject.toml")
        gitignore_path = os.path.join(root, ".gitignore")

        self.assertTrue(os.path.isfile(pyproject_path))
        with open(pyproject_path, "rb") as f:
            meta = tomllib.load(f)
        self.assertEqual(meta["project"]["name"], "lingoforge")
        self.assertEqual(meta["project"]["requires-python"], ">=3.10")
        self.assertEqual(meta["project"]["dependencies"], [])
        self.assertIn("packages", meta["tool"]["setuptools"])
        self.assertIn("main", meta["tool"]["setuptools"]["py-modules"])
        self.assertNotIn("unittest", meta["tool"])

        with open(gitignore_path, "r", encoding="utf-8") as f:
            gi = f.read()
        for pat in ("*.obj", "*.exp", "*.lib", "*.pdb"):
            self.assertIn(pat, gi)

        # التوافق التام بين tests.test_helpers و tests.test_translator_pipeline
        self.assertIs(test_helpers.make_minimal_x64_pe, test_translator_pipeline._make_minimal_x64_pe)
        self.assertIs(
            test_helpers.build_minimal_dotnet_pe_with_us,
            test_translator_pipeline._build_minimal_dotnet_pe_with_us,
        )
        pe = test_helpers.make_minimal_x64_pe()
        self.assertTrue(pe.startswith(b"MZ"))
        dotnet_pe = test_helpers.build_minimal_dotnet_pe_with_us(["Play"])
        self.assertIn(b"#US\x00", dotnet_pe)


if __name__ == "__main__":
    unittest.main()
