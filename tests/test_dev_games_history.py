# -*- coding: utf-8 -*-
"""اختبارات سجل الألعاب المعرّبة (DevGamesHistory) والأمر history."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.history import DevGamesHistory, get_dev_games_history_path
from core.models import CandidateFile, EngineInfo, PipelineReport, TranslationStats
from main import main as cli_main


class DevGamesHistoryTests(unittest.TestCase):
    def test_record_deduplicate_rollback_and_engine_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hist_path = os.path.join(tmp, "dev_games_history.json")
            g_unity = os.path.join(tmp, "Games", "Hollow Knight")
            g_renpy = os.path.join(tmp, "Games", "Sakura Novel")

            rep_unity = PipelineReport(
                engine=EngineInfo(
                    engine_name="Unity",
                    supported=True,
                    game_dir=g_unity,
                    architecture="x64",
                    scripting_backend="Mono",
                    exe_path=os.path.join(g_unity, "hollow_knight.exe"),
                ),
                selected_file=CandidateFile(
                    path=os.path.join(g_unity, "ArabicOverride.json"),
                    relative_path="ArabicOverride.json",
                    format_name="unity_assets",
                    score=95,
                ),
                stats=TranslationStats(translatable_keys=120, translated_lines=100),
                success=True,
            )
            rep_renpy = PipelineReport(
                engine=EngineInfo(
                    engine_name="Ren'Py",
                    supported=True,
                    game_dir=g_renpy,
                    architecture="x64",
                    scripting_backend="Ren'Py 8.2",
                    exe_path=os.path.join(g_renpy, "Sakura.exe"),
                ),
                stats=TranslationStats(translatable_keys=400, translated_lines=380),
                success=True,
            )

            DevGamesHistory.record_translate_report(rep_unity, history_path=hist_path)
            DevGamesHistory.record_translate_report(rep_renpy, history_path=hist_path)
            # إعادة تعريب نفس لعبة Unity لا تنشئ صفاً مكرراً بل ترفع attempts
            rep_unity.stats = TranslationStats(translatable_keys=120, translated_lines=120)
            DevGamesHistory.record_translate_report(rep_unity, history_path=hist_path)

            summary = DevGamesHistory.load_summary(history_path=hist_path)
            self.assertEqual(summary["total_games"], 2)
            self.assertEqual(summary["by_engine_counts"], {"Ren'Py": 1, "Unity": 1})

            unity_entry = next(g for g in summary["games"] if g["engine"] == "Unity")
            self.assertEqual(unity_entry["game_name"], "Hollow Knight")
            self.assertEqual(unity_entry["attempts"], 2)
            self.assertEqual(unity_entry["translated_lines"], 120)
            self.assertEqual(unity_entry["last_status"], "success")

            # التراجع يحدّث الحالة إلى rolled_back دون حذف اللعبة من الإحصاء
            self.assertTrue(DevGamesHistory.mark_rolled_back(g_unity, history_path=hist_path))
            summary_after = DevGamesHistory.load_summary(history_path=hist_path)
            self.assertEqual(summary_after["total_games"], 2)
            unity_after = next(g for g in summary_after["games"] if g["engine"] == "Unity")
            self.assertEqual(unity_after["last_status"], "rolled_back")

            # تصفية حسب المحرك
            renpy_only = DevGamesHistory.load_summary(
                history_path=hist_path, engine_filter="Ren'Py"
            )
            self.assertEqual(renpy_only["total_games"], 1)
            self.assertEqual(renpy_only["games"][0]["game_name"], "Sakura Novel")

    def test_skips_dry_run_unsupported_and_temp_dir_default_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hist_path = os.path.join(tmp, "dev_games_history.json")
            rep_ok = PipelineReport(
                engine=EngineInfo(engine_name="Godot 4", supported=True, game_dir=os.path.join(tmp, "MyGodot")),
                success=True,
            )
            rep_bad = PipelineReport(
                engine=EngineInfo(engine_name="Unknown", supported=False, game_dir=os.path.join(tmp, "Bad")),
                success=False,
            )

            self.assertIsNone(DevGamesHistory.record_translate_report(rep_ok, dry_run=True, history_path=hist_path))
            self.assertIsNone(DevGamesHistory.record_translate_report(rep_bad, history_path=hist_path))
            self.assertFalse(os.path.exists(hist_path))

            # المسارات داخل Temp لا تكتب في السجل الافتراضي للمشروع
            default_path = get_dev_games_history_path()
            existed_before = os.path.exists(default_path)
            self.assertIsNone(DevGamesHistory.record_translate_report(rep_ok, history_path=None))
            if not existed_before:
                self.assertFalse(os.path.exists(default_path))

    def test_cli_history_command_json_and_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hist_path = os.path.join(tmp, "dev_games_history.json")
            rep = PipelineReport(
                engine=EngineInfo(engine_name="Ren'Py", supported=True, game_dir=os.path.join(tmp, "DemoNovel")),
                stats=TranslationStats(translatable_keys=50, translated_lines=50),
                success=True,
            )
            DevGamesHistory.record_translate_report(rep, history_path=hist_path)

            with patch("core.history.get_dev_games_history_path", return_value=hist_path):
                buf_json = io.StringIO()
                with redirect_stdout(buf_json):
                    rc = cli_main(["history", "--json"])
                self.assertEqual(rc, 0)
                parsed = json.loads(buf_json.getvalue())
                self.assertEqual(parsed["total_games"], 1)
                self.assertEqual(parsed["by_engine_counts"], {"Ren'Py": 1})

                buf_txt = io.StringIO()
                with redirect_stdout(buf_txt):
                    rc2 = cli_main(["history", "--engine", "Ren'Py"])
                self.assertEqual(rc2, 0)
                self.assertIn("DemoNovel", buf_txt.getvalue())
                self.assertIn("Ren'Py: 1", buf_txt.getvalue())


if __name__ == "__main__":
    unittest.main()
