# -*- coding: utf-8 -*-
"""اختبارات شاملة لنواة التعريب، حماية المتغيرات، التشبيك، الاكتشاف، والنسخ الاحتياطي."""

import base64
import codecs
import gzip
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import unittest
from unittest.mock import patch
import urllib.error
import xml.etree.ElementTree as ET
import zlib

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from arabic.protector import mask_line, unmask_line, verify_placeholders
from arabic.shaper import process_text
from core.backup import BackupManager, TransactionJournal, compute_sha256
from core.models import CandidateFile, EngineInfo
from core.pipeline import AutoTranslatorPipeline
from engines.unity.adapter import UnityAdapter
from engines.unity.assets_extractor import (
    _extract_tmp_text_from_monobehaviour,
    _extract_ugui_text_from_monobehaviour,
    _is_assembly_qualified_type_name,
    _pack_aligned_string,
    build_unity_i2_languages_blob,
    build_unity_localization_string_table_blob,
    build_unity_monoscript_blob,
    build_unity_serialized_file_blob,
    build_unity_text_asset_blob,
    build_unity_tmp_text_blob,
    build_unity_ugui_text_blob,
    build_unityfs_bundle_blob,
    clear_assets_extraction_cache,
    decode_compressed_or_encoded_payload,
    extract_assets_localization_blocks,
    extract_scene_ui_texts_from_bytes,
    extract_unity_localization_string_tables_from_bytes,
    extract_unity_version_from_file,
    extract_unityfs_nodes_from_bytes,
    parse_serialized_file_index_from_file,
)
from engines.unity.detector import UnityDetector
from engines.unity.il2cpp_metadata import (
    build_il2cpp_global_metadata_blob,
    build_il2cpp_modern_metadata_blob,
    extract_il2cpp_metadata_strings,
)
from engines.unity.injector import (
    UnityInjector,
    find_coreclr_runtime,
    find_csc_compiler,
    resolve_arabic_font_path,
)
from engines.unity.scanner import (
    UnityLanguageScanner,
    _is_clean_code_ui_string,
    detect_candidate_format,
    extract_code_ui_strings_from_file,
    is_sibling_lang_asset,
    is_translatable_value,
    parse_addressables_catalog,
    score_candidate_file,
)
from formats.csv_handler import CsvFormatHandler
from formats.ini_handler import IniFormatHandler
from formats.json_handler import (
    apply_json_translations,
    clean_jsonc,
    flatten_json_strings,
    write_json_atomic_and_verify,
)
from formats.po_handler import PoFormatHandler
from formats.registry import get_format_handler
from formats.xml_handler import XmlFormatHandler
from translators.google_batch import GoogleBatchTranslator, TranslationInterruptedError
from ui.gui import TranslatorGUI


class ProtectorTests(unittest.TestCase):
    def test_mask_and_self_heal_corrupted_tokens(self):
        orig = "  Press {0} to charge <color=#00FF00>{1:P0}</color>  "
        masked = mask_line(orig)
        self.assertEqual(
            masked.placeholders,
            ["{0}", "<color=#00FF00>", "{1:P0}", "</color>"],
        )

        # محاكاة تشويه المترجم للأقواس وتحويل الأرقام لعربية وفقدان الوسم الأخير
        corrupted = "اضغط [ [ ٠ ] ] لشحن 【١】 نسبة [ [ [ 2 ] ] ]"
        unmasked, repairs = unmask_line(
            corrupted, masked.placeholders, masked.lead_ws, masked.trail_ws
        )
        self.assertGreaterEqual(repairs, 3)
        self.assertEqual(verify_placeholders(masked.placeholders, unmasked), [])
        self.assertIn("{0}", unmasked)
        self.assertIn("<color=#00FF00>", unmasked)
        self.assertIn("{1:P0}", unmasked)
        self.assertIn("</color>", unmasked)
        self.assertTrue(unmasked.startswith("  ") and unmasked.endswith("  "))

    def test_url_domain_and_email_protection(self):
        pos_cases = [
            ("(Itch.io)", "([[[0]]])", ["Itch.io"]),
            ("(APP PAGE link,  Itch.io)", "(APP PAGE link,  [[[0]]])", ["Itch.io"]),
            ("Update, Suggest, Rate on Itch.io", "Update, Suggest, Rate on [[[0]]]", ["Itch.io"]),
            (
                "Visit https://capericonic.itch.io/survatory!",
                "Visit [[[0]]]!",
                ["https://capericonic.itch.io/survatory"],
            ),
            (
                "Go to www.example.com/path?a=1.",
                "Go to [[[0]]].",
                ["www.example.com/path?a=1"],
            ),
            (
                "Contact support@example.com for help.",
                "Contact [[[0]]] for help.",
                ["support@example.com"],
            ),
            (
                "Join discord.gg/abc123!",
                "Join [[[0]]]!",
                ["discord.gg/abc123"],
            ),
            (
                "[url=https://example.com]Info[/url]",
                "[[[0]]]Info[[[1]]]",
                ["[url=https://example.com]", "[/url]"],
            ),
        ]
        for orig, exp_masked, exp_ph in pos_cases:
            masked = mask_line(orig)
            self.assertEqual(masked.masked, exp_masked, f"Failed mask for: {orig}")
            self.assertEqual(masked.placeholders, exp_ph, f"Failed placeholders for: {orig}")
            unmasked, repairs = unmask_line(
                masked.masked, masked.placeholders, masked.lead_ws, masked.trail_ws
            )
            self.assertEqual(repairs, 0)
            self.assertEqual(unmasked, orig)

        neg_cases = [
            "Hello.World",
            "Wait.Info",
            "Done.App",
            "Save.Game",
            "config.com.bak",
            "v1.0",
        ]
        for orig in neg_cases:
            masked = mask_line(orig)
            self.assertEqual(masked.placeholders, [], f"False positive domain match for: {orig}")
            self.assertEqual(masked.masked, orig)


class ShaperTests(unittest.TestCase):
    def test_shaping_lam_alef_paired_tags_and_ltr(self):
        sample = "<color=#FFFF00><b>لا تضغط Seatruck ({0})</b></color>"
        shaped = process_text(sample)
        self.assertTrue(shaped.startswith("<color=#FFFF00><b>"))
        self.assertTrue(shaped.endswith("</b></color>"))
        # بقاء الكلمة الإنجليزية والمتغير غير معكوسين
        self.assertIn("Seatruck", shaped)
        self.assertIn("{0}", shaped)
        # ظهور وصلة لا (U+FEFB) بعد التشبيك
        self.assertIn("\uFEFB", shaped)
        # عدم وجود حروف عربية غير مشكلة متبقية
        self.assertNotRegex(shaped, r"[\u0621-\u064A]")


class JsonHandlerTests(unittest.TestCase):
    def test_fault_tolerant_jsonc_and_nested_preserve_order(self):
        raw = """\ufeff// تعليق بداية الملف
        {
          /* تعليق متعدد الأسطر */
          "url": "https://example.com/a//b",
          "ui": {
            "play": "Play",
            "quit": "Quit", // تعليق جانبي
          },
          "list": ["New Game", "Continue",],
        }"""
        parsed = json.loads(clean_jsonc(raw))
        self.assertEqual(parsed["url"], "https://example.com/a//b")
        flat = flatten_json_strings(parsed)
        keys = [k for _, k, _ in flat]
        self.assertEqual(keys, ["url", "ui.play", "ui.quit", "list.0", "list.1"])

        repl = {flat[1][0]: "العب"}
        updated = apply_json_translations(parsed, repl)
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "out.json")
            write_json_atomic_and_verify(out_path, updated)
            with open(out_path, "r", encoding="utf-8") as f:
                reloaded = json.load(f)
            self.assertEqual(list(reloaded.keys()), ["url", "ui", "list"])
            self.assertEqual(reloaded["ui"]["play"], "العب")


class GoogleBatchTranslatorTests(unittest.TestCase):
    def test_dedup_endpoint_rotation_and_binary_split(self):
        calls = []

        def fake_caller(batch_text, ep, sl, tl):
            calls.append((ep, batch_text.splitlines()))
            if len(calls) == 1:
                raise urllib.error.HTTPError("http://x", 429, "Too Many", {}, None)
            lines = batch_text.splitlines()
            if len(lines) > 2:
                # محاكاة دمج الأسطر لإجبار الانقسام الثنائي التلقائي
                return " | ".join(f"ترجمة:{ln}" for ln in lines)
            return "\n".join(f"ترجمة:{ln}" for ln in lines)

        translator = GoogleBatchTranslator(
            max_chars=5000,
            max_lines=50,
            inter_batch_delay=0.0,
            endpoint_caller=fake_caller,
        )
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = os.path.join(tmp, "cache.json")
            src = ["Line A", "Line B", "Line A", "Line C", "Line D"]
            res, batches_sent, cached = translator.translate_lines(src, cache_path=cache_file)
            self.assertEqual(cached, 0)
            self.assertEqual(batches_sent, 1)
            self.assertEqual(len(res), 4)
            self.assertEqual(res["Line C"], "ترجمة:Line C")
            # التحقق من تبديل السيرفر بعد خطأ 429
            self.assertEqual(calls[0][0], "gtx")
            self.assertEqual(calls[1][0], "clients5")
            # التحقق من استخدام الكاش في التشغيل الثاني
            res2, batches_sent2, cached2 = translator.translate_lines(src, cache_path=cache_file)
            self.assertEqual(batches_sent2, 0)
            self.assertEqual(cached2, 4)
            self.assertEqual(res2, res)


class ScannerBackupAndPipelineTests(unittest.TestCase):
    def test_translatability_filter_and_scoring(self):
        self.assertFalse(is_translatable_value("k1", "player_walk_01"))
        self.assertFalse(is_translatable_value("k2", "Assets/Prefabs/UI.prefab"))
        self.assertFalse(is_translatable_value("k3", "mainMenuPanel"))
        self.assertFalse(is_translatable_value("k4", "{0}"))
        self.assertFalse(is_translatable_value("k5", "لعبة جديدة"))
        self.assertTrue(is_translatable_value("k6", "Play"))
        self.assertTrue(is_translatable_value("k7", "Press {0} to dive"))

        with tempfile.TemporaryDirectory() as tmp:
            lang_dir = os.path.join(tmp, "Game_Data", "StreamingAssets", "LanguageFiles")
            os.makedirs(lang_dir)
            en_path = os.path.join(lang_dir, "English.json")
            cat_path = os.path.join(tmp, "Game_Data", "StreamingAssets", "catalog.json")

            with open(en_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "Menu_Play": "New Game",
                        "Menu_Cont": "Continue",
                        "Menu_Opt": "Options",
                        "Menu_Audio": "Audio Settings",
                        "Menu_Save": "Save Game",
                        "Menu_Quit": "Quit",
                        "Hint_1": "Press {0} to interact with <color=yellow>item</color>.",
                    },
                    f,
                )
            with open(os.path.join(lang_dir, "French.json"), "w", encoding="utf-8") as f:
                json.dump({"Menu_Play": "Nouvelle partie"}, f)
            with open(os.path.join(lang_dir, "German.json"), "w", encoding="utf-8") as f:
                json.dump({"Menu_Play": "Neues Spiel"}, f)
            with open(cat_path, "w", encoding="utf-8") as f:
                json.dump({"m_LocatorId": "AddressablesMainContentCatalog", "m_InternalIds": ["a", "b", "c"]}, f)

            hints = ["LanguageFiles/{0}.json", "English"]
            siblings = {"english", "french", "german"}
            cand_en = score_candidate_file(en_path, tmp, hints, siblings)
            cand_cat = score_candidate_file(cat_path, tmp, hints, set())
            self.assertIsNotNone(cand_en)
            self.assertGreaterEqual(cand_en.score, 85)
            self.assertTrue(cand_cat is None or cand_cat.score < 20)

    def test_backup_protects_original_bak_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            lang = os.path.join(tmp, "English.json")
            bak = lang + ".bak"
            with open(bak, "w", encoding="utf-8") as f:
                f.write('{"k": "Original English"}')
            with open(lang, "w", encoding="utf-8") as f:
                f.write('{"k": "نص عربي قديم محفوظ"}')

            chosen, warnings = BackupManager.backup_file(tmp, lang)
            self.assertEqual(chosen, bak)
            self.assertTrue(any("عربية" in w for w in warnings))
            with open(bak, "r", encoding="utf-8") as f:
                self.assertIn("Original English", f.read())

            restored, _ = BackupManager.rollback(tmp)
            self.assertEqual(restored, ["English.json"])
            with open(lang, "r", encoding="utf-8") as f:
                self.assertIn("Original English", f.read())

    def test_end_to_end_pipeline_on_mock_unity_game_and_unsupported_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. مجلد غير مدعوم يتوقف بأمان بدون تعديل
            unreal_dir = os.path.join(tmp, "UnrealGame")
            os.makedirs(os.path.join(unreal_dir, "Engine", "Binaries"))
            pipeline = AutoTranslatorPipeline()
            rep_bad = pipeline.translate(unreal_dir)
            self.assertFalse(rep_bad.success)
            self.assertEqual(rep_bad.engine.engine_name, "Unreal Engine")

            # 2. لعبة Unity Mono تجريبية كاملة
            unity_dir = os.path.join(tmp, "UnityGame")
            managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
            lang_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "Localization")
            os.makedirs(managed)
            os.makedirs(lang_dir)
            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(b"MZ" + b"\x00" * 62)
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")
            with open(os.path.join(managed, "Unity.TextMeshPro.dll"), "wb") as f:
                f.write(b"MZ")

            en_file = os.path.join(lang_dir, "English.json")
            with open(en_file, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "Play": "New Game",
                        "Continue": "Continue",
                        "Options": "Options",
                        "Audio": "Audio Settings",
                        "Save": "Save Game",
                        "Quit": "Quit",
                        "Hint": "Press {0} to start",
                        "TechId": "ui_main_panel",
                    },
                    f,
                )

            def fake_ep(batch_text, ep, sl, tl):
                mapping = {
                    "New Game": "لعبة جديدة",
                    "Continue": "متابعة",
                    "Options": "خيارات",
                    "Audio Settings": "إعدادات الصوت",
                    "Save Game": "حفظ اللعبة",
                    "Quit": "خروج",
                    "Press [[[0]]] to start": "اضغط [[[0]]] للبدء",
                }
                return "\n".join(mapping.get(ln, ln) for ln in batch_text.splitlines())

            fake_translator = GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            pipe = AutoTranslatorPipeline(translator=fake_translator)
            rep = pipe.translate(unity_dir, skip_inject=True)
            self.assertTrue(rep.success)
            self.assertTrue(os.path.isfile(en_file + ".bak"))
            with open(en_file, "r", encoding="utf-8") as f:
                out_json = json.load(f)
            # المعرف التقني بقي بدون ترجمة
            self.assertEqual(out_json["TechId"], "ui_main_panel")
            # النص المترجم تم تشكيله مع حفظ المتغير {0}
            self.assertIn("{0}", out_json["Hint"])
            self.assertRegex(out_json["Play"], r"[\uFE70-\uFEFF]")


def _make_minimal_x64_pe() -> bytes:
    """بناء ترويسة PE صالحة لمعمارية x64 للاختبارات."""
    buf = bytearray(256)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0x8664)
    return bytes(buf)


class MultiFormatHandlersTests(unittest.TestCase):
    def test_csv_i2_multilang_and_arabic_column(self):
        csv_content = (
            "Key,Type,Desc,English,French,German,Arabic\r\n"
            "MENU_PLAY,Text,Main button,New Game,Nouvelle partie,Neues Spiel,\r\n"
            "MENU_QUIT,Text,Exit button,Quit,Quitter,Beenden,\r\n"
        )
        handler = CsvFormatHandler()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "Localization.csv")
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                f.write(csv_content)

            doc = handler.load(path)
            self.assertEqual(len(doc.entries), 2)
            self.assertEqual([v for _, _, v in doc.entries], ["New Game", "Quit"])

            replacements = {
                doc.entries[0][0]: "لعبة جديدة",
                doc.entries[1][0]: "خروج",
            }
            handler.save(path, doc, replacements)

            with open(path, "r", encoding="utf-8", newline="") as f:
                saved = f.read()
            self.assertIn("Nouvelle partie", saved)
            self.assertIn("Neues Spiel", saved)
            self.assertIn("MENU_PLAY,Text,Main button,لعبة جديدة,Nouvelle partie,Neues Spiel,لعبة جديدة", saved)
            self.assertIn("MENU_QUIT,Text,Exit button,خروج,Quitter,Beenden,خروج", saved)

    def test_xml_handler_preserves_ids_and_declaration(self):
        xml_content = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            "<resources>\n"
            '  <string name="menu_play">New Game</string>\n'
            '  <item id="btn_quit" value="Quit Game" />\n'
            "</resources>\n"
        )
        handler = XmlFormatHandler()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "English.xml")
            with open(path, "w", encoding="utf-8") as f:
                f.write(xml_content)

            doc = handler.load(path)
            values = [v for _, _, v in doc.entries]
            self.assertEqual(values, ["New Game", "Quit Game"])
            keys = [k for _, k, _ in doc.entries]
            self.assertEqual(keys, ["string[menu_play]", "item[btn_quit]@value"])

            repl = {
                doc.entries[0][0]: "لعبة جديدة",
                doc.entries[1][0]: "خروج من اللعبة",
            }
            handler.save(path, doc, repl)

            with open(path, "r", encoding="utf-8") as f:
                raw_out = f.read()
            self.assertTrue(raw_out.startswith("<?xml"))
            root = ET.fromstring(raw_out)
            s_node = root.find("string")
            i_node = root.find("item")
            self.assertEqual(s_node.attrib["name"], "menu_play")
            self.assertEqual(s_node.text, "لعبة جديدة")
            self.assertEqual(i_node.attrib["id"], "btn_quit")
            self.assertEqual(i_node.attrib["value"], "خروج من اللعبة")

    def test_ini_handler_preserves_comments_sections_quotes_and_newlines(self):
        ini_content = (
            "; Top comment\n"
            "GLOBAL_TITLE=Submerged World\n"
            "\n"
            "[Menu]\n"
            "# Button label\n"
            'PLAY_BTN = "New Game\\nStart Adventure"\n'
            "TECH_ID = ui_panel_01\n"
        )
        handler = IniFormatHandler()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "English.ini")
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(ini_content)

            doc = handler.load(path)
            self.assertEqual(len(doc.entries), 3)
            self.assertEqual(doc.entries[0][1:], ("GLOBAL_TITLE", "Submerged World"))
            self.assertEqual(doc.entries[1][1:], ("Menu.PLAY_BTN", "New Game\nStart Adventure"))

            repl = {
                doc.entries[0][0]: "عالم مغمور",
                doc.entries[1][0]: "لعبة جديدة\nابدأ المغامرة",
            }
            handler.save(path, doc, repl)

            with open(path, "r", encoding="utf-8", newline="") as f:
                out_lines = f.read().splitlines()
            self.assertEqual(out_lines[0], "; Top comment")
            self.assertEqual(out_lines[1], "GLOBAL_TITLE=عالم مغمور")
            self.assertEqual(out_lines[3], "[Menu]")
            self.assertEqual(out_lines[4], "# Button label")
            self.assertEqual(out_lines[5], 'PLAY_BTN = "لعبة جديدة\\nابدأ المغامرة"')
            self.assertEqual(out_lines[6], "TECH_ID = ui_panel_01")

    def test_po_handler_standard_symbolic_and_multiline(self):
        po_content = (
            'msgid ""\n'
            'msgstr ""\n'
            '"Content-Type: text/plain; charset=UTF-8\\n"\n\n'
            "#: menu.cs:12\n"
            'msgctxt "MainMenu"\n'
            'msgid "New Game"\n'
            'msgstr ""\n\n'
            'msgid "MENU_QUIT"\n'
            'msgstr "Quit"\n\n'
            'msgid ""\n'
            '"Line one\\n"\n'
            '"Line two"\n'
            'msgstr ""\n'
        )
        handler = PoFormatHandler()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "English.po")
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(po_content)

            doc = handler.load(path)
            self.assertEqual(len(doc.entries), 3)
            self.assertEqual(doc.entries[0][1:], ("MainMenu.New Game", "New Game"))
            self.assertEqual(doc.entries[1][1:], ("MENU_QUIT", "Quit"))
            self.assertEqual(doc.entries[2][1:], ("Line one\nLine two", "Line one\nLine two"))

            repl = {
                doc.entries[0][0]: "لعبة جديدة",
                doc.entries[1][0]: "خروج",
                doc.entries[2][0]: "السطر الأول\nالسطر الثاني",
            }
            handler.save(path, doc, repl)

            with open(path, "r", encoding="utf-8", newline="") as f:
                out_po = f.read()
            self.assertIn('"Content-Type: text/plain; charset=UTF-8\\n"', out_po)
            self.assertIn('#: menu.cs:12', out_po)
            self.assertIn('msgid "New Game"\nmsgstr "لعبة جديدة"', out_po)
            self.assertIn('msgid "MENU_QUIT"\nmsgstr "خروج"', out_po)
            self.assertIn('"السطر الأول\\n"\n"السطر الثاني"', out_po)


class DoorstopAndMultiFormatPipelineTests(unittest.TestCase):
    def test_pipeline_csv_with_doorstop_deploy_and_clean_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "UnityCsvGame")
            managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
            lang_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "Localization")
            os.makedirs(managed)
            os.makedirs(lang_dir)

            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            for dll in ("Assembly-CSharp.dll", "Unity.TextMeshPro.dll"):
                with open(os.path.join(managed, dll), "wb") as f:
                    f.write(b"MZ")

            csv_path = os.path.join(lang_dir, "Localization.csv")
            orig_csv = (
                "Key,Type,English,French\r\n"
                "Menu_Play,Text,New Game,Nouvelle partie\r\n"
                "Menu_Cont,Text,Continue,Continuer\r\n"
                "Menu_Opt,Text,Options,Options\r\n"
                "Menu_Audio,Text,Audio Settings,Audio\r\n"
                "Menu_Save,Text,Save Game,Sauvegarder\r\n"
                "Menu_Quit,Text,Quit,Quitter\r\n"
                "Hint_Start,Text,Press {0} to start,Appuyez sur {0}\r\n"
            )
            with open(csv_path, "w", encoding="utf-8", newline="") as f:
                f.write(orig_csv)

            def fake_ep(batch_text, ep, sl, tl):
                mapping = {
                    "New Game": "لعبة جديدة",
                    "Continue": "متابعة",
                    "Options": "خيارات",
                    "Audio Settings": "إعدادات الصوت",
                    "Save Game": "حفظ اللعبة",
                    "Quit": "خروج",
                    "Press [[[0]]] to start": "اضغط [[[0]]] للبدء",
                }
                return "\n".join(mapping.get(ln, ln) for ln in batch_text.splitlines())

            def fake_compile(self_inj, engine, output_dll_path, include_input_utils=False):
                os.makedirs(os.path.dirname(output_dll_path), exist_ok=True)
                with open(output_dll_path, "wb") as df:
                    df.write(b"MZ_FAKE_INJECTOR")
                return True, "compiled ok"

            fake_translator = GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            pipe = AutoTranslatorPipeline(translator=fake_translator)

            with patch.object(type(pipe.adapter.injector), "compile_injector", fake_compile):
                rep = pipe.translate(unity_dir, skip_inject=False)

            self.assertTrue(rep.success)
            self.assertIsNotNone(rep.injection)
            self.assertEqual(rep.injection.method, "doorstop")

            winhttp_dst = os.path.join(unity_dir, "winhttp.dll")
            cfg_dst = os.path.join(unity_dir, "doorstop_config.ini")
            inj_dll_dst = os.path.join(managed, "ArabicRuntimeInjector.dll")
            self.assertTrue(os.path.isfile(winhttp_dst))
            self.assertTrue(os.path.isfile(cfg_dst))
            self.assertTrue(os.path.isfile(inj_dll_dst))

            with open(winhttp_dst, "rb") as f:
                pe_data = f.read(512)
            pe_off = struct.unpack_from("<I", pe_data, 0x3C)[0]
            self.assertEqual(struct.unpack_from("<H", pe_data, pe_off + 4)[0], 0x8664)

            with open(cfg_dst, "r", encoding="utf-8") as f:
                cfg_txt = f.read()
            self.assertIn("[General]", cfg_txt)
            self.assertIn("target_assembly=", cfg_txt)
            self.assertIn("[UnityDoorstop]", cfg_txt)
            self.assertIn("targetAssembly=", cfg_txt)

            with open(csv_path, "r", encoding="utf-8", newline="") as f:
                tr_csv = f.read()
            self.assertIn("Nouvelle partie", tr_csv)
            self.assertIn("{0}", tr_csv)
            self.assertRegex(tr_csv, r"[\uFE70-\uFEFF]")

            # التحقق من أن Rollback يعيد ملف اللغة الأصلي ويحذف ملفات Doorstop المضافة
            restored, warnings = AutoTranslatorPipeline.rollback(unity_dir)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(winhttp_dst))
            self.assertFalse(os.path.exists(cfg_dst))
            self.assertFalse(os.path.exists(inj_dll_dst))
            with open(csv_path, "r", encoding="utf-8", newline="") as f:
                self.assertEqual(f.read(), orig_csv)

    def test_preexisting_winhttp_is_restored_not_deleted_on_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "ModdedUnity")
            managed = os.path.join(unity_dir, "Game_Data", "Managed")
            lang_dir = os.path.join(unity_dir, "Game_Data", "StreamingAssets", "Localization")
            os.makedirs(managed)
            os.makedirs(lang_dir)

            with open(os.path.join(unity_dir, "Game.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            for dll in ("Assembly-CSharp.dll", "Unity.TextMeshPro.dll"):
                with open(os.path.join(managed, dll), "wb") as f:
                    f.write(b"MZ")

            existing_winhttp = os.path.join(unity_dir, "winhttp.dll")
            with open(existing_winhttp, "wb") as f:
                f.write(b"ORIGINAL_MOD_WINHTTP")

            po_path = os.path.join(lang_dir, "English.po")
            with open(po_path, "w", encoding="utf-8") as f:
                f.write(
                    'msgid "New Game"\nmsgstr ""\n\n'
                    'msgid "Continue"\nmsgstr ""\n\n'
                    'msgid "Options"\nmsgstr ""\n\n'
                    'msgid "Audio Settings"\nmsgstr ""\n\n'
                    'msgid "Save Game"\nmsgstr ""\n\n'
                    'msgid "Press {0} to start"\nmsgstr ""\n\n'
                    'msgid "Quit"\nmsgstr ""\n'
                )

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("نص:" + ln for ln in batch_text.splitlines())

            def fake_compile(self_inj, engine, output_dll_path, include_input_utils=False):
                with open(output_dll_path, "wb") as df:
                    df.write(b"MZ_FAKE")
                return True, "ok"

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            with patch.object(type(pipe.adapter.injector), "compile_injector", fake_compile):
                rep = pipe.translate(unity_dir, skip_inject=False)

            self.assertTrue(rep.success)
            self.assertTrue(os.path.isfile(existing_winhttp + ".bak"))

            AutoTranslatorPipeline.rollback(unity_dir)
            self.assertTrue(os.path.isfile(existing_winhttp))
            with open(existing_winhttp, "rb") as f:
                self.assertEqual(f.read(), b"ORIGINAL_MOD_WINHTTP")


class PackedAssetsAndGuiPhase3Tests(unittest.TestCase):
    def test_assets_textasset_extraction_override_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "PackedUnityGame")
            data_dir = os.path.join(unity_dir, "MyGame_Data")
            managed = os.path.join(data_dir, "Managed")
            os.makedirs(managed)

            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            for dll in ("Assembly-CSharp.dll", "Unity.TextMeshPro.dll"):
                with open(os.path.join(managed, dll), "wb") as f:
                    f.write(b"MZ")

            text_payload = json.dumps(
                {
                    "Menu_Play": "New Game",
                    "Menu_Cont": "Continue",
                    "Menu_Opt": "Options",
                    "Menu_Save": "Save Game",
                    "Menu_Quit": "Quit",
                    "Hint_Dive": "Press {0} to dive",
                    "TechId": "ui_main_panel",
                }
            )
            french_payload = json.dumps(
                {
                    "Menu_Play": "Nouvelle partie",
                    "Menu_Cont": "Continuer",
                    "Menu_Quit": "Quitter",
                }
            )
            blob = (
                b"\xAA\xBB\xCC\xDD" * 8
                + build_unity_text_asset_blob("English", text_payload)
                + build_unity_text_asset_blob("French", french_payload)
                + b"\x00\x11\x22\x33" * 4
            )
            res_assets = os.path.join(data_dir, "resources.assets")
            with open(res_assets, "wb") as f:
                f.write(blob)
            orig_sha = compute_sha256(res_assets)

            def fake_ep(batch_text, ep, sl, tl):
                mapping = {
                    "New Game": "لعبة جديدة",
                    "Continue": "متابعة",
                    "Options": "خيارات",
                    "Save Game": "حفظ اللعبة",
                    "Quit": "خروج",
                    "Press [[[0]]] to dive": "اضغط [[[0]]] للغوص",
                }
                return "\n".join(mapping.get(ln, ln) for ln in batch_text.splitlines())

            def fake_compile(self_inj, engine, output_dll_path, include_input_utils=False):
                with open(output_dll_path, "wb") as df:
                    df.write(b"MZ_FAKE")
                return True, "ok"

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            with patch.object(type(pipe.adapter.injector), "compile_injector", fake_compile):
                rep = pipe.translate(unity_dir, skip_inject=False)

            self.assertTrue(rep.success)
            self.assertIsNotNone(rep.selected_file)
            self.assertEqual(rep.selected_file.format_name, "unity_assets")
            self.assertEqual(compute_sha256(res_assets), orig_sha)
            self.assertFalse(os.path.exists(res_assets + ".bak"))

            override_path = os.path.join(unity_dir, "ArabicOverride.json")
            self.assertTrue(os.path.isfile(override_path))
            with open(override_path, "r", encoding="utf-8") as f:
                override_data = json.load(f)

            self.assertIn("Menu_Play", override_data["by_key"])
            self.assertIn("English.Menu_Play", override_data["by_key"])
            self.assertNotIn("TechId", override_data["by_key"])
            self.assertNotIn("Nouvelle partie", override_data["by_source"])
            self.assertIn("Press {0} to dive", override_data["by_source"])
            self.assertIn("{0}", override_data["by_source"]["Press {0} to dive"])
            self.assertRegex(override_data["by_source"]["New Game"], r"[\uFE70-\uFEFF]")

            restored, warnings = AutoTranslatorPipeline.rollback(unity_dir)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(override_path))
            self.assertFalse(os.path.exists(os.path.join(unity_dir, "winhttp.dll")))
            self.assertFalse(os.path.exists(os.path.join(unity_dir, "doorstop_config.ini")))
            self.assertEqual(compute_sha256(res_assets), orig_sha)
            self.assertTrue(any("ArabicOverride.json" in r for r in restored))

    def test_assets_i2languages_binary_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "I2BinaryUnityGame")
            data_dir = os.path.join(unity_dir, "I2Game_Data")
            managed = os.path.join(data_dir, "Managed")
            os.makedirs(managed)

            with open(os.path.join(unity_dir, "I2Game.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            i2_blob = build_unity_i2_languages_blob(
                "I2Languages",
                terms=[
                    ("MENU_PLAY", ["Nouvelle partie", "New Game"]),
                    ("MENU_OPTIONS", ["Options", "Options"]),
                    ("MENU_AUDIO", ["Audio", "Audio Settings"]),
                    ("MENU_QUIT", ["Quitter", "Quit"]),
                ],
                languages=["French", "English"],
            )
            shared_assets = os.path.join(data_dir, "sharedassets0.assets")
            with open(shared_assets, "wb") as f:
                f.write(b"\x01\x02\x03\x04" * 4 + i2_blob + b"\x00" * 16)
            orig_sha = compute_sha256(shared_assets)

            def fake_ep(batch_text, ep, sl, tl):
                mapping = {
                    "New Game": "لعبة جديدة",
                    "Options": "خيارات",
                    "Audio Settings": "إعدادات الصوت",
                    "Quit": "خروج",
                }
                return "\n".join(mapping.get(ln, ln) for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(unity_dir, skip_inject=True)
            self.assertTrue(rep.success)
            self.assertIsNotNone(rep.selected_file)
            self.assertEqual(rep.selected_file.format_name, "unity_assets")
            self.assertEqual(compute_sha256(shared_assets), orig_sha)

            override_path = os.path.join(unity_dir, "ArabicOverride.json")
            self.assertTrue(os.path.isfile(override_path))
            with open(override_path, "r", encoding="utf-8") as f:
                override_data = json.load(f)
            self.assertIn("MENU_PLAY", override_data["by_key"])
            self.assertIn("I2Languages.MENU_PLAY", override_data["by_key"])
            self.assertIn("Audio Settings", override_data["by_source"])
            self.assertNotIn("Nouvelle partie", override_data["by_source"])

    def test_assets_i2languages_with_description_and_non_text_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "I2DescUnityGame")
            data_dir = os.path.join(unity_dir, "I2Desc_Data")
            managed = os.path.join(data_dir, "Managed")
            os.makedirs(managed)

            with open(os.path.join(unity_dir, "I2Desc.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            i2_blob = build_unity_i2_languages_blob(
                "I2Languages",
                terms=[
                    ("Apply", ["Apply", "Применить"]),
                    ("Back", ["Back", "Назад"]),
                    ("START_NEW_GAME", ["New Game", "Новая игра"]),
                    ("AUDIO_SETTINGS", ["Audio Settings", "Настройки звука"]),
                    ("Noway Regular SDF", ["Noway Regular SDF", "NotoSansCJK Regular SDF"]),
                    ("DIALOG_01", ["Line one\nLine two", "Строка 1\nСтрока 2"]),
                    ("Quit", ["Quit", "Выйти"]),
                ],
                languages=["English", "Russian"],
                descriptions=["Apply settings", "Go back", "Start game", "Audio menu", "", "", "Exit game"],
                term_types=[0, 0, 0, 0, 7, 0, 0],
                pre_terms_ints=[0, 0, 1],
            )
            res_assets = os.path.join(data_dir, "resources.assets")
            with open(res_assets, "wb") as f:
                f.write(b"\x00\x00\x00\x00" * 4 + i2_blob + b"\x00" * 16)
            orig_sha = compute_sha256(res_assets)

            def fake_ep(batch_text, ep, sl, tl):
                mapping = {
                    "Apply": "تطبيق",
                    "Back": "رجوع",
                    "New Game": "لعبة جديدة",
                    "Audio Settings": "إعدادات الصوت",
                    "Line one": "السطر الأول",
                    "Line two": "السطر الثاني",
                    "Quit": "خروج",
                }
                return "\n".join(mapping.get(ln, ln) for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(unity_dir, skip_inject=True)
            self.assertTrue(rep.success)
            self.assertIsNotNone(rep.selected_file)
            self.assertEqual(rep.selected_file.format_name, "unity_assets")
            self.assertEqual(compute_sha256(res_assets), orig_sha)

            override_path = os.path.join(unity_dir, "ArabicOverride.json")
            with open(override_path, "r", encoding="utf-8") as f:
                ov = json.load(f)
            self.assertIn("Apply", ov["by_key"])
            self.assertIn("DIALOG_01", ov["by_key"])
            self.assertNotIn("Noway Regular SDF", ov["by_key"])
            self.assertNotIn("Noway Regular SDF", ov["by_source"])
            self.assertIn("Line one", ov["by_source"])
            self.assertIn("Line two", ov["by_source"])

    def test_compile_real_csharp_injector_with_csc(self):
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        core_stub_cs = r"""
using System;
namespace UnityEngine
{
    public enum HideFlags { None = 0, DontSave = 52, HideAndDontSave = 61 }
    public enum RuntimeInitializeLoadType { AfterSceneLoad = 0 }
    [AttributeUsage(AttributeTargets.Method)]
    public sealed class RuntimeInitializeOnLoadMethodAttribute : Attribute
    {
        public RuntimeInitializeOnLoadMethodAttribute(RuntimeInitializeLoadType t) {}
    }
    public enum TextureFormat { Alpha8 = 1 }
    public struct Color32 { public byte r, g, b, a; }
    public enum KeyCode { None = 0 }
    public class Object
    {
        public HideFlags hideFlags { get; set; }
        public string name { get; set; }
        public static void DontDestroyOnLoad(Object target) {}
        public static void Destroy(Object obj) {}
    }
    public class Component : Object
    {
        public GameObject gameObject { get { return null; } }
    }
    public class MonoBehaviour : Component {}
    public class ScriptableObject : Object
    {
        public static T CreateInstance<T>() where T : ScriptableObject, new() { return new T(); }
    }
    public sealed class GameObject : Object
    {
        public GameObject(string name) {}
        public bool activeInHierarchy { get { return true; } }
        public T AddComponent<T>() where T : Component, new() { return new T(); }
    }
    public sealed class Camera : Component
    {
        public delegate void CameraCallback(Camera cam);
        public static event CameraCallback onPreRender;
    }
    public static class Application
    {
        public static string dataPath { get { return string.Empty; } }
        public static string streamingAssetsPath { get { return string.Empty; } }
        public static event Action onBeforeRender;
    }
    public static class Time { public static int frameCount { get { return 1; } } }
    public static class Resources
    {
        public static T[] FindObjectsOfTypeAll<T>() where T : Object { return new T[0]; }
        public static Object[] FindObjectsOfTypeAll(Type t) { return new Object[0]; }
    }
    public sealed class Font : Object
    {
        public Font(string name) {}
        public static Font CreateDynamicFontFromOSFont(string[] names, int size) { return null; }
        public bool HasCharacter(char c) { return false; }
    }
    public sealed class Texture2D : Object
    {
        public Texture2D(int w, int h, TextureFormat fmt, bool mip) {}
        public void SetPixels32(Color32[] cols) {}
        public void Apply(bool u, bool r) {}
    }
    public sealed class Shader : Object { public static Shader Find(string n) { return null; } }
    public sealed class Material : Object
    {
        public Shader shader { get { return null; } }
        public Material(Shader s) {}
        public void SetTexture(int id, Texture2D tex) {}
        public void SetFloat(int id, float v) {}
    }
    public static class Input
    {
        public static bool anyKey { get { return false; } }
        public static bool anyKeyDown { get { return false; } }
        public static bool GetKeyDown(KeyCode k) { return false; }
        public static bool GetKeyUp(KeyCode k) { return false; }
        public static bool GetKey(KeyCode k) { return false; }
        public static float GetAxis(string a) { return 0f; }
    }
}
"""
        tmp_stub_cs = r"""
using System.Collections.Generic;
using UnityEngine;
namespace UnityEngine.TextCore
{
    public struct FaceInfo {}
    public struct GlyphRect { public GlyphRect(int x, int y, int w, int h) {} }
    public class Glyph { public int atlasIndex { get; set; } }
}
namespace UnityEngine.TextCore.LowLevel
{
    public enum GlyphRenderMode { SDFAA = 4165 }
    public enum GlyphPackingMode { BestShortSideFit = 0 }
    public enum FontEngineError { Success = 0 }
    public static class FontEngine
    {
        public static FontEngineError InitializeFontEngine() { return FontEngineError.Success; }
        public static FontEngineError LoadFontFace(string p, int pt) { return FontEngineError.Success; }
        public static FontEngineError LoadFontFace(byte[] b, int pt) { return FontEngineError.Success; }
        public static bool TryAddGlyphToTexture(uint idx, int pad, GlyphPackingMode m, List<GlyphRect> f, List<GlyphRect> u, GlyphRenderMode r, Texture2D t, out Glyph g) { g = new Glyph(); return true; }
        public static void ResetAtlasTexture(Texture2D t) {}
        public static FaceInfo GetFaceInfo() { return new FaceInfo(); }
        public static bool TryGetGlyphIndex(uint cp, out uint idx) { idx = 0; return false; }
    }
}
namespace TMPro
{
    using UnityEngine.TextCore;
    using UnityEngine.TextCore.LowLevel;
    public enum AtlasPopulationMode { Static = 0, Dynamic = 1 }
    public class TMP_Character { public TMP_Character(uint u, TMP_FontAsset f, Glyph g) {} }
    public class TMP_FontAsset : ScriptableObject
    {
        public List<Glyph> glyphTable { get; set; }
        public List<TMP_Character> characterTable { get; set; }
        public Dictionary<uint, TMP_Character> characterLookupTable { get; set; }
        public Texture2D atlasTexture { get; set; }
        public Texture2D[] atlasTextures { get; set; }
        public bool isMultiAtlasTexturesEnabled { get; set; }
        public Material material { get; set; }
        public FaceInfo faceInfo { get; set; }
        public AtlasPopulationMode atlasPopulationMode { get; set; }
        public float normalStyle { get { return 0f; } }
        public float boldStyle { get { return 0f; } }
        public static TMP_FontAsset CreateFontAsset(Font f, int s, int p, GlyphRenderMode r, int w, int h, AtlasPopulationMode m, bool e) { return null; }
        public bool TryAddCharacters(uint[] c, out uint[] m, bool i) { m = null; return true; }
        public void ReadFontAssetDefinition() {}
    }
    public class TMP_Settings
    {
        public static TMP_Settings instance { get { return null; } }
        public static List<TMP_FontAsset> fallbackFontAssets { get { return null; } }
    }
    public class TMP_Text : Component
    {
        public string text { get; set; }
        public void ForceMeshUpdate(bool i, bool f) {}
        public void SetAllDirty() {}
    }
    public static class ShaderUtilities
    {
        public static Shader ShaderRef_MobileSDF { get { return null; } }
        public static int ID_MainTex = 1;
        public static int ID_TextureWidth = 2;
        public static int ID_TextureHeight = 3;
        public static int ID_GradientScale = 4;
        public static int ID_WeightNormal = 5;
        public static int ID_WeightBold = 6;
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            managed = os.path.join(tmp, "Game_Data", "Managed")
            os.makedirs(managed)
            fx_dir = os.path.dirname(csc)
            for fx_dll in ("mscorlib.dll", "System.dll", "System.Core.dll"):
                shutil.copy2(os.path.join(fx_dir, fx_dll), os.path.join(managed, fx_dll))

            core_cs_path = os.path.join(tmp, "CoreStub.cs")
            tmp_cs_path = os.path.join(tmp, "TmpStub.cs")
            with open(core_cs_path, "w", encoding="utf-8") as f:
                f.write(core_stub_cs)
            with open(tmp_cs_path, "w", encoding="utf-8") as f:
                f.write(tmp_stub_cs)

            core_dll = os.path.join(managed, "UnityEngine.CoreModule.dll")
            tmp_dll = os.path.join(managed, "Unity.TextMeshPro.dll")

            p1 = subprocess.run(
                [csc, "/nologo", "/target:library", f"/out:{core_dll}", core_cs_path],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)

            # التحقق أولاً من مسار UGUI بدون Unity.TextMeshPro.dll
            engine = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="Mono",
                managed_dir=managed,
                has_tmp=False,
                has_ugui=True,
            )
            injector = UnityInjector()
            ugui_out = os.path.join(tmp, "OutUgui.dll")
            ok_ugui, msg_ugui = injector.compile_injector(engine, ugui_out, include_input_utils=False)
            self.assertTrue(ok_ugui, msg_ugui)
            self.assertTrue(os.path.isfile(ugui_out))

            # التحقق ثانياً من مسار USE_TMP + INCLUDE_INPUT_UTILS
            p2 = subprocess.run(
                [csc, "/nologo", "/target:library", f"/r:{core_dll}", f"/out:{tmp_dll}", tmp_cs_path],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)

            engine.has_tmp = True
            tmp_out = os.path.join(tmp, "OutTmp.dll")
            ok_tmp, msg_tmp = injector.compile_injector(engine, tmp_out, include_input_utils=True)
            self.assertTrue(ok_tmp, msg_tmp)
            with open(tmp_out, "rb") as f:
                self.assertEqual(f.read(2), b"MZ")

    def test_gui_workflow_scan_translate_and_rollback(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")

        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                unity_dir = os.path.join(tmp, "GuiUnityGame")
                managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
                lang_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "Localization")
                os.makedirs(managed)
                os.makedirs(lang_dir)

                with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                    f.write(_make_minimal_x64_pe())
                for dll in ("Assembly-CSharp.dll", "Unity.TextMeshPro.dll"):
                    with open(os.path.join(managed, dll), "wb") as f:
                        f.write(b"MZ")

                en_path = os.path.join(lang_dir, "English.json")
                orig_json = {
                    "Play": "New Game",
                    "Continue": "Continue",
                    "Options": "Options",
                    "Audio": "Audio Settings",
                    "Quit": "Quit",
                }
                with open(en_path, "w", encoding="utf-8") as f:
                    json.dump(orig_json, f)

                def fake_ep(batch_text, ep, sl, tl):
                    return "\n".join("عربي:" + ln for ln in batch_text.splitlines())

                fake_pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
                )
                app = TranslatorGUI(root=root, initial_game_dir="", pipeline=fake_pipe)
                app.inject_var.set(False)

                scan_rep = app.run_scan(unity_dir)
                self.assertIsNotNone(scan_rep)
                self.assertTrue(scan_rep.success)
                self.assertIn("Unity", app.engine_label_var.get())
                self.assertIn("English.json", app.file_label_var.get())
                self.assertIn("100", app.score_label_var.get() + str(scan_rep.selected_file.score))

                tr_rep = app.run_translate_sync(unity_dir)
                self.assertIsNotNone(tr_rep)
                self.assertTrue(tr_rep.success)
                self.assertEqual(float(app.progress_bar["value"]), 100.0)
                self.assertTrue(os.path.isfile(en_path + ".bak"))
                with open(en_path, "r", encoding="utf-8") as f:
                    translated_data = json.load(f)
                self.assertRegex(translated_data["Play"], r"[\uFE70-\uFEFF]")

                restored, warnings = app.run_rollback(unity_dir)
                self.assertEqual(warnings, [])
                self.assertTrue(any("English.json" in r for r in restored))
                with open(en_path, "r", encoding="utf-8") as f:
                    self.assertEqual(json.load(f), orig_json)
        finally:
            root.destroy()


class Il2CppPhase4Tests(unittest.TestCase):
    def test_il2cpp_detection_and_global_metadata_hints(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "Il2CppMetaGame")
            data_dir = os.path.join(unity_dir, "MyGame_Data")
            meta_dir = os.path.join(data_dir, "il2cpp_data", "Metadata")
            lang_dir = os.path.join(data_dir, "StreamingAssets", "LanguageFiles")
            os.makedirs(meta_dir)
            os.makedirs(lang_dir)

            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(unity_dir, "GameAssembly.dll"), "wb") as f:
                f.write(_make_minimal_x64_pe())

            meta_path = os.path.join(meta_dir, "global-metadata.dat")
            meta_blob = build_il2cpp_global_metadata_blob(
                string_literals=["LanguageFiles/{0}.json", "English", "Press {0} to start"],
                identifiers=["Unity.TextMeshPro.dll", "TMP_FontAsset", "UnityEngine.UI.dll"],
            )
            with open(meta_path, "wb") as f:
                f.write(meta_blob)

            en_path = os.path.join(lang_dir, "English.json")
            with open(en_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "Menu_Play": "New Game",
                        "Menu_Cont": "Continue",
                        "Menu_Opt": "Options",
                        "Menu_Save": "Save Game",
                        "Menu_Quit": "Quit",
                        "Hint": "Press {0} to start",
                    },
                    f,
                )
            with open(os.path.join(lang_dir, "French.json"), "w", encoding="utf-8") as f:
                json.dump({"Menu_Play": "Nouvelle partie"}, f)
            with open(os.path.join(lang_dir, "German.json"), "w", encoding="utf-8") as f:
                json.dump({"Menu_Play": "Neues Spiel"}, f)

            engine = UnityDetector().detect(unity_dir)
            self.assertTrue(engine.supported)
            self.assertEqual(engine.scripting_backend, "IL2CPP")
            self.assertEqual(engine.architecture, "x64")
            self.assertIsNone(engine.managed_dir)
            self.assertEqual(engine.il2cpp_metadata_path, meta_path)
            self.assertEqual(engine.mod_loader, "none")
            self.assertTrue(engine.has_tmp)
            self.assertTrue(engine.has_ugui)

            candidates, hints = UnityLanguageScanner().scan(engine)
            self.assertIn("LanguageFiles/{0}.json", hints)
            self.assertTrue(candidates)
            top = candidates[0]
            self.assertEqual(top.relative_path.replace("\\", "/"), "MyGame_Data/StreamingAssets/LanguageFiles/English.json")
            self.assertTrue(top.dll_matched)
            self.assertGreaterEqual(top.score, 85)

    def test_il2cpp_vanilla_packed_assets_doorstop_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "VanillaIl2CppPacked")
            data_dir = os.path.join(unity_dir, "MyGame_Data")
            meta_dir = os.path.join(data_dir, "il2cpp_data", "Metadata")
            dotnet_dir = os.path.join(unity_dir, "dotnet")
            os.makedirs(meta_dir)
            os.makedirs(dotnet_dir)

            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(unity_dir, "GameAssembly.dll"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(dotnet_dir, "coreclr.dll"), "wb") as f:
                f.write(b"MZ_CORECLR")

            meta_path = os.path.join(meta_dir, "global-metadata.dat")
            with open(meta_path, "wb") as f:
                f.write(
                    build_il2cpp_global_metadata_blob(
                        string_literals=["Localization", "English"],
                        identifiers=["Unity.TextMeshPro.dll", "TMP_Text"],
                    )
                )

            text_payload = json.dumps(
                {
                    "Menu_Play": "New Game",
                    "Menu_Cont": "Continue",
                    "Menu_Opt": "Options",
                    "Menu_Save": "Save Game",
                    "Menu_Quit": "Quit",
                    "Hint_Start": "Press {0} to start",
                }
            )
            res_assets = os.path.join(data_dir, "resources.assets")
            with open(res_assets, "wb") as f:
                f.write(b"\xAA\xBB\xCC\xDD" * 4 + build_unity_text_asset_blob("English", text_payload))
            orig_sha = compute_sha256(res_assets)

            def fake_ep(batch_text, ep, sl, tl):
                mapping = {
                    "New Game": "لعبة جديدة",
                    "Continue": "متابعة",
                    "Options": "خيارات",
                    "Save Game": "حفظ اللعبة",
                    "Quit": "خروج",
                    "Press [[[0]]] to start": "اضغط [[[0]]] للبدء",
                }
                return "\n".join(mapping.get(ln, ln) for ln in batch_text.splitlines())

            def fake_compile_il2cpp(self_inj, engine, output_dll_path):
                os.makedirs(os.path.dirname(os.path.abspath(output_dll_path)), exist_ok=True)
                with open(output_dll_path, "wb") as df:
                    df.write(b"MZ_IL2CPP_INJECTOR")
                return True, "ok"

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            with patch.object(type(pipe.adapter.injector), "compile_il2cpp_injector", fake_compile_il2cpp):
                rep = pipe.translate(unity_dir, skip_inject=False)

            self.assertTrue(rep.success)
            self.assertIsNotNone(rep.selected_file)
            self.assertEqual(rep.selected_file.format_name, "unity_assets")
            self.assertIsNotNone(rep.injection)
            self.assertEqual(rep.injection.method, "il2cpp_doorstop")
            self.assertEqual(compute_sha256(res_assets), orig_sha)

            override_path = os.path.join(unity_dir, "ArabicOverride.json")
            inj_dll = os.path.join(unity_dir, "ArabicRuntimeInjector.dll")
            winhttp_dst = os.path.join(unity_dir, "winhttp.dll")
            cfg_dst = os.path.join(unity_dir, "doorstop_config.ini")
            for p in (override_path, inj_dll, winhttp_dst, cfg_dst):
                self.assertTrue(os.path.isfile(p), f"Missing deployed file: {p}")

            with open(override_path, "r", encoding="utf-8") as f:
                ov = json.load(f)
            self.assertIn("{0}", ov["by_source"]["Press {0} to start"])
            self.assertRegex(ov["by_source"]["New Game"], r"[\uFE70-\uFEFF]")

            with open(cfg_dst, "r", encoding="utf-8") as f:
                cfg_txt = f.read()
            self.assertIn("[Il2Cpp]", cfg_txt)
            self.assertIn("coreclr_path=", cfg_txt)
            self.assertIn("corlib_dir=", cfg_txt)
            self.assertIn("target_assembly=ArabicRuntimeInjector.dll", cfg_txt)

            restored, warnings = AutoTranslatorPipeline.rollback(unity_dir)
            self.assertEqual(warnings, [])
            for p in (override_path, inj_dll, winhttp_dst, cfg_dst):
                self.assertFalse(os.path.exists(p), f"File left after rollback: {p}")
            self.assertEqual(compute_sha256(res_assets), orig_sha)
            self.assertTrue(any("ArabicRuntimeInjector.dll" in r for r in restored))

    def test_il2cpp_bepinex_and_melonloader_injection_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. BepInEx 6 IL2CPP
            bep_dir = os.path.join(tmp, "BepInExIl2CppGame")
            os.makedirs(os.path.join(bep_dir, "BepInEx", "interop"))
            os.makedirs(os.path.join(bep_dir, "MyGame_Data", "il2cpp_data", "Metadata"))
            with open(os.path.join(bep_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(bep_dir, "GameAssembly.dll"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(bep_dir, "BepInEx", "interop", "Unity.TextMeshPro.dll"), "wb") as f:
                f.write(b"MZ")
            existing_cfg = os.path.join(bep_dir, "doorstop_config.ini")
            with open(existing_cfg, "w", encoding="utf-8") as f:
                f.write("# existing BepInEx doorstop config\n")

            eng_bep = UnityDetector().detect(bep_dir)
            self.assertEqual(eng_bep.scripting_backend, "IL2CPP")
            self.assertEqual(eng_bep.mod_loader, "BepInEx")
            self.assertTrue(eng_bep.has_tmp)
            self.assertIsNotNone(eng_bep.il2cpp_interop_dir)

            def fake_compile_il2cpp(self_inj, engine, output_dll_path):
                os.makedirs(os.path.dirname(os.path.abspath(output_dll_path)), exist_ok=True)
                with open(output_dll_path, "wb") as df:
                    df.write(b"MZ_IL2CPP_PLUGIN")
                return True, "ok"

            inj = UnityInjector()
            with patch.object(UnityInjector, "compile_il2cpp_injector", fake_compile_il2cpp):
                res_bep = inj.inject(eng_bep, skip_runtime_font=False)

            self.assertTrue(res_bep.success)
            self.assertEqual(res_bep.method, "il2cpp_bepinex")
            bep_plugin = os.path.join(bep_dir, "BepInEx", "plugins", "ArabicRuntimeInjector.dll")
            self.assertTrue(os.path.isfile(bep_plugin))
            with open(existing_cfg, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "# existing BepInEx doorstop config\n")

            _, warn_bep = AutoTranslatorPipeline.rollback(bep_dir)
            self.assertEqual(warn_bep, [])
            self.assertFalse(os.path.exists(bep_plugin))
            self.assertTrue(os.path.isfile(existing_cfg))

            # 2. MelonLoader IL2CPP
            melon_dir = os.path.join(tmp, "MelonIl2CppGame")
            os.makedirs(os.path.join(melon_dir, "MelonLoader", "Il2CppAssemblies"))
            os.makedirs(os.path.join(melon_dir, "MyGame_Data", "il2cpp_data", "Metadata"))
            with open(os.path.join(melon_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(melon_dir, "GameAssembly.dll"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(melon_dir, "MelonLoader", "Il2CppAssemblies", "UnityEngine.UI.dll"), "wb") as f:
                f.write(b"MZ")

            eng_melon = UnityDetector().detect(melon_dir)
            self.assertEqual(eng_melon.scripting_backend, "IL2CPP")
            self.assertEqual(eng_melon.mod_loader, "MelonLoader")
            self.assertTrue(eng_melon.has_ugui)
            self.assertIsNotNone(eng_melon.il2cpp_interop_dir)

            with patch.object(UnityInjector, "compile_il2cpp_injector", fake_compile_il2cpp):
                res_melon = inj.inject(eng_melon, skip_runtime_font=False)

            self.assertTrue(res_melon.success)
            self.assertEqual(res_melon.method, "il2cpp_melonloader")
            melon_mod = os.path.join(melon_dir, "Mods", "ArabicRuntimeInjector.dll")
            self.assertTrue(os.path.isfile(melon_mod))

            _, warn_melon = AutoTranslatorPipeline.rollback(melon_dir)
            self.assertEqual(warn_melon, [])
            self.assertFalse(os.path.exists(melon_mod))

    def test_compile_real_il2cpp_injector_with_csc(self):
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        with tempfile.TemporaryDirectory() as tmp:
            engine = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="IL2CPP",
                managed_dir=None,
                has_tmp=True,
                has_ugui=True,
            )
            out_dll = os.path.join(tmp, "ArabicRuntimeInjector.dll")
            ok, msg = UnityInjector().compile_il2cpp_injector(engine, out_dll)
            self.assertTrue(ok, msg)
            self.assertTrue(os.path.isfile(out_dll))
            with open(out_dll, "rb") as f:
                self.assertEqual(f.read(2), b"MZ")


class BackupUxAndGeneralizationTests(unittest.TestCase):
    def test_persistent_backup_summary_and_gui_prompt_choice(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")

        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                unity_dir = os.path.join(tmp, "PersistentBackupGame")
                managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
                lang_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "Localization")
                os.makedirs(managed)
                os.makedirs(lang_dir)

                with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                    f.write(_make_minimal_x64_pe())
                for dll in ("Assembly-CSharp.dll", "Unity.TextMeshPro.dll"):
                    with open(os.path.join(managed, dll), "wb") as f:
                        f.write(b"MZ")

                en_path = os.path.join(lang_dir, "English.json")
                orig_json = {
                    "Play": "New Game",
                    "Continue": "Continue",
                    "Options": "Options",
                    "Audio": "Audio Settings",
                    "Quit": "Quit",
                }
                with open(en_path, "w", encoding="utf-8") as f:
                    json.dump(orig_json, f)

                self.assertFalse(BackupManager.get_backup_summary(unity_dir)["has_backup"])

                def fake_ep(batch_text, ep, sl, tl):
                    return "\n".join("عربي:" + ln for ln in batch_text.splitlines())

                def fake_compile(self_inj, engine, output_dll_path, include_input_utils=False):
                    with open(output_dll_path, "wb") as df:
                        df.write(b"MZ_FAKE")
                    return True, "ok"

                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
                )
                with patch.object(type(pipe.adapter.injector), "compile_injector", fake_compile):
                    rep = pipe.translate(unity_dir, skip_inject=False)
                self.assertTrue(rep.success)

                font_log = os.path.join(unity_dir, "arabic_font_log.txt")
                with open(font_log, "w", encoding="utf-8") as f:
                    f.write("dummy log\n")

                summary = BackupManager.get_backup_summary(unity_dir)
                self.assertTrue(summary["has_backup"])
                self.assertGreaterEqual(summary["replaced_count"], 1)
                self.assertGreaterEqual(summary["created_count"], 1)

                # محاكاة فتح البرنامج من جديد واختيار المستخدم "لا" للإبقاء على النسخة الاحتياطية وإعادة التجربة
                app2 = TranslatorGUI(root=root, initial_game_dir="", pipeline=pipe)
                with patch("ui.gui.messagebox.askyesno", return_value=False) as mock_ask:
                    app2.run_scan(unity_dir)
                    restored_flag = app2.prompt_backup_decision_if_present(unity_dir)
                    self.assertTrue(mock_ask.called)
                    self.assertFalse(restored_flag)
                self.assertTrue(BackupManager.get_backup_summary(unity_dir)["has_backup"])

                # اختيار المستخدم "نعم" لاسترجاع النسخة الأصلية فوراً
                with patch("ui.gui.messagebox.askyesno", return_value=True) as mock_ask:
                    restored_flag = app2.prompt_backup_decision_if_present(unity_dir)
                    self.assertTrue(mock_ask.called)
                    self.assertTrue(restored_flag)

                self.assertFalse(BackupManager.get_backup_summary(unity_dir)["has_backup"])
                self.assertFalse(os.path.exists(font_log))
                self.assertFalse(os.path.exists(os.path.join(unity_dir, "winhttp.dll")))
                with open(en_path, "r", encoding="utf-8") as f:
                    self.assertEqual(json.load(f), orig_json)
        finally:
            root.destroy()

    def test_bytes_json_autodetect_and_serialized_kv_table_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            # أ) ملف لغة بامتداد .bytes يحوي JSON مع استبعاد .bytes ثنائي
            bytes_game = os.path.join(tmp, "BytesJsonGame")
            managed_b = os.path.join(bytes_game, "Game_Data", "Managed")
            loc_b = os.path.join(bytes_game, "Game_Data", "StreamingAssets", "Localization")
            os.makedirs(managed_b)
            os.makedirs(loc_b)
            with open(os.path.join(bytes_game, "Game.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed_b, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            en_bytes = os.path.join(loc_b, "English.bytes")
            with open(en_bytes, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "Menu_Play": "New Game",
                        "Menu_Cont": "Continue",
                        "Menu_Opt": "Options",
                        "Menu_Audio": "Audio Settings",
                        "Menu_Quit": "Quit",
                    },
                    f,
                )
            with open(os.path.join(loc_b, "BundleData.bytes"), "wb") as f:
                f.write(b"UnityFS\x00\x00\x00\x075.x.x\x00" * 4)

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("ع:" + ln for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep_b = pipe.translate(bytes_game, skip_inject=True)
            self.assertTrue(rep_b.success)
            self.assertIsNotNone(rep_b.selected_file)
            self.assertEqual(rep_b.selected_file.format_name, "json")
            self.assertTrue(rep_b.selected_file.relative_path.endswith("English.bytes"))
            with open(en_bytes, "r", encoding="utf-8") as f:
                out_b = json.load(f)
            self.assertRegex(out_b["Menu_Play"], r"[\uFE70-\uFEFF]")

            # ب) جدول نصوص متسلسل (Key/Value) داخل globalgamemanagers.assets
            kv_game = os.path.join(tmp, "KvAssetsGame")
            data_kv = os.path.join(kv_game, "Game_Data")
            managed_kv = os.path.join(data_kv, "Managed")
            os.makedirs(managed_kv)
            with open(os.path.join(kv_game, "Game.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed_kv, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            kv_pairs = [
                ("MENU_NEW_GAME", "New Game"),
                ("MENU_CONTINUE", "Continue"),
                ("MENU_OPTIONS", "Options"),
                ("MENU_AUDIO", "Audio Settings"),
                ("MENU_SAVE", "Save Game"),
                ("MENU_QUIT", "Quit"),
            ]
            kv_blob = bytearray(_pack_aligned_string("EnglishStringTable"))
            kv_blob.extend(struct.pack("<I", len(kv_pairs)))
            for k, v in kv_pairs:
                kv_blob.extend(_pack_aligned_string(k))
                kv_blob.extend(_pack_aligned_string(v))

            ggm_assets = os.path.join(data_kv, "globalgamemanagers.assets")
            with open(ggm_assets, "wb") as f:
                f.write(b"\x01\x02\x03\x04" * 4 + bytes(kv_blob) + b"\x00" * 16)
            orig_sha = compute_sha256(ggm_assets)

            rep_kv = pipe.translate(kv_game, skip_inject=True)
            self.assertTrue(rep_kv.success)
            self.assertIsNotNone(rep_kv.selected_file)
            self.assertEqual(rep_kv.selected_file.format_name, "unity_assets")
            self.assertEqual(compute_sha256(ggm_assets), orig_sha)
            ov_path = os.path.join(kv_game, "ArabicOverride.json")
            self.assertTrue(os.path.isfile(ov_path))
            with open(ov_path, "r", encoding="utf-8") as f:
                ov_data = json.load(f)
            self.assertIn("MENU_NEW_GAME", ov_data["by_key"])
            self.assertIn("Audio Settings", ov_data["by_source"])


class Unity6Il2CppAndUnityFsTests(unittest.TestCase):
    def test_modern_il2cpp_metadata_v108_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta_path = os.path.join(tmp, "global-metadata.dat")
            blob = build_il2cpp_modern_metadata_blob(
                string_literals=["New Game", "Bring home", "Options", "Quit"],
                identifiers=["Assembly-CSharp.dll", "CatMenuController", "Unity.TextMeshPro"],
                version=108,
            )
            with open(meta_path, "wb") as f:
                f.write(blob)

            extracted = extract_il2cpp_metadata_strings(meta_path)
            for expected in ("New Game", "Bring home", "CatMenuController", "Unity.TextMeshPro"):
                self.assertIn(expected, extracted)

    def test_unityfs_lz4_bundle_and_scene_text_extraction(self):
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "UnityFsGame")
            data_dir = os.path.join(game_dir, "UnityFsGame_Data")
            meta_dir = os.path.join(data_dir, "il2cpp_data", "Metadata")
            os.makedirs(meta_dir)

            with open(os.path.join(game_dir, "UnityFsGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(game_dir, "GameAssembly.dll"), "wb") as f:
                f.write(b"MZ")
            with open(os.path.join(data_dir, "ScriptingAssemblies.json"), "w", encoding="utf-8") as f:
                json.dump({"names": ["Unity.TextMeshPro.dll", "UnityEngine.UI.dll"]}, f)
            with open(os.path.join(meta_dir, "global-metadata.dat"), "wb") as f:
                f.write(
                    build_il2cpp_modern_metadata_blob(
                        ["New Game", "Options", "Quit"],
                        ["TMP_Text", "LocalizationManager"],
                        version=108,
                    )
                )

            level0_buf = bytearray(b"\x00" * 64)
            for label in (
                "New Game",
                "Continue",
                "Options",
                "Settings",
                "Audio",
                "Back",
                "Quit",
                "Always on top",
                "Click me to open menu!",
            ):
                level0_buf.extend(struct.pack("<7I", 0, 0, 0, 0, 0, 1, 0))
                level0_buf.extend(_pack_aligned_string(label))
                level0_buf.extend(struct.pack("<II", 0, 0))
            level0_buf.extend(_pack_aligned_string("Drag to move and right click to pet."))

            bundle_bytes = build_unityfs_bundle_blob(
                [
                    ("level0", bytes(level0_buf)),
                    ("level0.resS", b"\xFF" * 2048),
                ],
                compress_lz4=True,
            )
            nodes = extract_unityfs_nodes_from_bytes(bundle_bytes)
            self.assertEqual([n for n, _ in nodes], ["level0"])

            unity3d_path = os.path.join(data_dir, "data.unity3d")
            with open(unity3d_path, "wb") as f:
                f.write(bundle_bytes)
            orig_sha = compute_sha256(unity3d_path)

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("ع:" + ln for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(game_dir, skip_inject=True)
            self.assertTrue(rep.success)
            self.assertIsNotNone(rep.selected_file)
            self.assertEqual(rep.selected_file.format_name, "unity_assets")
            self.assertTrue(rep.selected_file.relative_path.endswith("data.unity3d"))
            self.assertEqual(compute_sha256(unity3d_path), orig_sha)

            ov_path = os.path.join(game_dir, "ArabicOverride.json")
            self.assertTrue(os.path.isfile(ov_path))
            with open(ov_path, "r", encoding="utf-8") as f:
                ov = json.load(f)
            self.assertIn("New Game", ov["by_source"])
            self.assertIn("Always on top", ov["by_source"])
            self.assertIn("Drag to move and right click to pet.", ov["by_source"])

            restored, warnings = AutoTranslatorPipeline.rollback(game_dir)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(ov_path))

    def test_csc_compiled_dll_internal_assembly_name_and_coreclr_delegate(self):
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        with tempfile.TemporaryDirectory() as tmp:
            engine = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="IL2CPP",
                managed_dir=None,
                has_tmp=True,
                has_ugui=True,
            )
            dll_path = os.path.join(tmp, "ArabicRuntimeInjector.dll")
            ok, msg = UnityInjector().compile_il2cpp_injector(engine, dll_path)
            self.assertTrue(ok, msg)

            with open(dll_path, "rb") as f:
                dll_bytes = f.read()
            self.assertIn(b"\x00ArabicRuntimeInjector\x00", dll_bytes)
            self.assertNotIn(b".dll.tmp", dll_bytes)

            coreclr_info = find_coreclr_runtime(tmp, "x64")
            if not coreclr_info:
                self.skipTest("CoreCLR runtime غير مثبت على هذا الجهاز")
            coreclr_path, corlib_dir = coreclr_info
            probe_code = (
                "import ctypes, os, sys\n"
                "coreclr_path, corlib_dir, dll_path, work_dir = sys.argv[1:5]\n"
                "clr = ctypes.CDLL(coreclr_path)\n"
                "tpa = [os.path.join(corlib_dir, f) for f in os.listdir(corlib_dir) if f.endswith('.dll')]\n"
                "tpa.append(dll_path)\n"
                "keys = (ctypes.c_char_p * 1)(b'TRUSTED_PLATFORM_ASSEMBLIES')\n"
                "vals = (ctypes.c_char_p * 1)(';'.join(tpa).encode('utf-8'))\n"
                "hh = ctypes.c_void_p()\n"
                "did = ctypes.c_uint32()\n"
                "hr1 = clr.coreclr_initialize(work_dir.encode('utf-8'), b'Doorstop Domain', 1, keys, vals, ctypes.byref(hh), ctypes.byref(did))\n"
                "fn = ctypes.c_void_p()\n"
                "hr2 = clr.coreclr_create_delegate(hh, did, b'ArabicRuntimeInjector', b'Doorstop.Entrypoint', b'Start', ctypes.byref(fn))\n"
                "assert hr1 == 0 and hr2 == 0 and fn.value, f'hr1={hr1:#x} hr2={hr2:#x}'\n"
                "print('CORECLR_DELEGATE_OK')\n"
            )
            proc = subprocess.run(
                [sys.executable, "-c", probe_code, coreclr_path, corlib_dir, dll_path, tmp],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)
            self.assertIn("CORECLR_DELEGATE_OK", proc.stdout)


class CompressedAndLocalizationTableTests(unittest.TestCase):
    def test_compressed_bytes_and_base64_text_asset_extraction(self):
        sample_json = json.dumps(
            {
                "menu_play": "Play Game",
                "menu_opts": "Open Settings",
                "menu_quit": "Exit to Desktop",
                "menu_save": "Save Progress Now",
            }
        )
        gz_payload = gzip.compress(sample_json.encode("utf-8"))
        zlib_payload = zlib.compress(sample_json.encode("utf-8"))
        b64_gz_payload = base64.b64encode(gz_payload)

        self.assertIsNotNone(decode_compressed_or_encoded_payload(gz_payload))
        self.assertIsNotNone(decode_compressed_or_encoded_payload(zlib_payload))
        decoded_nested = decode_compressed_or_encoded_payload(b64_gz_payload)
        self.assertIsNotNone(decoded_nested)
        self.assertIn("Play Game", decoded_nested)

        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "CompressedBytesGame")
            managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
            stream_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets")
            os.makedirs(managed)
            os.makedirs(stream_dir)
            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            bytes_path = os.path.join(stream_dir, "English.bytes")
            with open(bytes_path, "wb") as f:
                f.write(gz_payload)

            eng = UnityDetector().detect(unity_dir)
            cands, _ = UnityLanguageScanner().scan(eng)
            self.assertTrue(cands, "Expected compressed .bytes candidate")
            self.assertEqual(cands[0].format_name, "unity_assets")
            self.assertTrue(cands[0].relative_path.endswith("English.bytes"))

            blocks = extract_assets_localization_blocks(bytes_path)
            self.assertEqual(len(blocks), 1)
            self.assertEqual(blocks[0].block_kind, "Bytes:json")
            self.assertGreaterEqual(len(blocks[0].entries), 4)

    def test_unity_localization_string_table_and_addressables_bundle(self):
        rows = [
            (10001, "Continue Adventure"),
            (10002, "Graphics Options"),
            (10003, "Return to Main Menu"),
            (10004, "Press {0} to interact"),
        ]
        table_blob = build_unity_localization_string_table_blob("UI_English", rows)
        parsed = extract_unity_localization_string_tables_from_bytes(table_blob)
        self.assertEqual(len(parsed), 1)
        self.assertIn(parsed[0][0], ("UI_English", "en"))
        self.assertEqual(len(parsed[0][1]), 4)

        bundle_bytes = build_unityfs_bundle_blob(
            [("CAB-loc123", b"\x00\x00\x00\x00" + table_blob)]
        )

        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "AddressablesLocGame")
            managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
            aa_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "aa")
            aa_win = os.path.join(aa_dir, "StandaloneWindows64")
            os.makedirs(managed)
            os.makedirs(aa_win)
            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")
            with open(os.path.join(aa_dir, "catalog.json"), "w", encoding="utf-8") as f:
                f.write('{"m_LocatorId": "AddressablesMainContentCatalog", "m_InternalIds": ["a", "b", "c", "d"]}')
            bundle_path = os.path.join(aa_win, "localization-strings.bundle")
            with open(bundle_path, "wb") as f:
                f.write(bundle_bytes)

            eng = UnityDetector().detect(unity_dir)
            cands, _ = UnityLanguageScanner().scan(eng)
            self.assertTrue(cands, "Expected Addressables .bundle candidate")
            self.assertFalse(any("catalog.json" in c.relative_path for c in cands))
            self.assertEqual(cands[0].format_name, "unity_assets")
            self.assertIn("localization-strings.bundle", cands[0].relative_path)

            blocks = extract_assets_localization_blocks(bundle_path)
            self.assertTrue(any(b.block_kind == "UnityLocalization:binary" for b in blocks))


class DefaultArabicFontAndUpdateTests(unittest.TestCase):
    def test_resolve_default_noto_kufi_arabic_and_invalid_custom_fallback(self):
        default_font = resolve_arabic_font_path()
        self.assertIsNotNone(default_font)
        self.assertTrue(os.path.isfile(default_font))
        self.assertIn("NotoKufiArabic", os.path.basename(default_font))

        with tempfile.TemporaryDirectory() as tmp:
            bad_font = os.path.join(tmp, "tiny.ttf")
            with open(bad_font, "wb") as f:
                f.write(b"BAD")
            resolved = resolve_arabic_font_path(bad_font)
            self.assertEqual(resolved, default_font)

    def test_update_font_on_already_translated_mono_game_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "AlreadyTranslatedMono")
            managed = os.path.join(game_dir, "MyGame_Data", "Managed")
            lang_dir = os.path.join(game_dir, "MyGame_Data", "StreamingAssets")
            os.makedirs(managed)
            os.makedirs(lang_dir)
            with open(os.path.join(game_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            en_json = os.path.join(lang_dir, "English.json")
            with open(en_json, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "play": "Start New Adventure",
                        "settings": "Open Video and Audio Settings",
                        "menu": "Return to Main Menu",
                        "save": "Save Current Progress Now",
                        "load": "Load Previous Checkpoint",
                        "quit": "Exit to Desktop",
                    },
                    f,
                )

            def fake_ep(ep, text, src_lang, tgt_lang):
                return text

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            # محاكاة لعبة معرّبة مسبقاً مع skip_inject=True (بدون الخط المدمج)
            rep1 = pipe.translate(game_dir, skip_inject=True)
            self.assertTrue(rep1.success)
            font_dst = os.path.join(game_dir, "ArabicFont.ttf")
            self.assertFalse(os.path.exists(font_dst))
            translated_sha = compute_sha256(en_json)

            def fake_compile(self_inj, engine, output_dll_path, include_input_utils=False):
                os.makedirs(os.path.dirname(os.path.abspath(output_dll_path)), exist_ok=True)
                with open(output_dll_path, "wb") as df:
                    df.write(b"MZ_UPDATED")
                return True, "ok"

            with patch.object(UnityInjector, "compile_injector", fake_compile):
                rep2 = pipe.update_font(game_dir)

            self.assertTrue(rep2.success, rep2.errors)
            self.assertTrue(os.path.isfile(font_dst))
            self.assertGreater(os.path.getsize(font_dst), 100000)
            self.assertEqual(compute_sha256(en_json), translated_sha)

            # استدعاء update_font مرة ثانية لا يكرر created_files في المانيفست
            with patch.object(UnityInjector, "compile_injector", fake_compile):
                rep3 = pipe.update_font(game_dir)
            self.assertTrue(rep3.success)
            manifest = BackupManager.load_manifest(game_dir)
            created = manifest.get("created_files", [])
            self.assertEqual(len(created), len(set(created)))

            restored, warnings = AutoTranslatorPipeline.rollback(game_dir)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(font_dst))
            self.assertTrue(any("English.json" in r for r in restored))


class EdgeCasesAndResilienceTests(unittest.TestCase):
    def test_corrupt_compressed_and_base64_payloads_do_not_crash(self):
        bad_payloads = [
            b"\x1f\x8b\x08\x00truncated_gzip",
            b"\x78\x9c\x00\x01corrupt_zlib",
            base64.b64encode(b"\x1f\x8b\x08bad_nested_gzip"),
            b"NotBase64!@#$%^&*()_+",
            b"\x00\x01\x02\x03",
        ]
        for payload in bad_payloads:
            self.assertIsNone(decode_compressed_or_encoded_payload(payload))

        with tempfile.TemporaryDirectory() as tmp:
            bad_bytes = os.path.join(tmp, "Corrupt.bytes")
            with open(bad_bytes, "wb") as f:
                f.write(b"\x1f\x8b\x08\x00\xff\xff\x00")
            self.assertEqual(extract_assets_localization_blocks(bad_bytes), [])

    def test_nested_rich_text_tags_and_placeholders_with_shaping(self):
        src = "<color=#FF0000><b>Hello {0}, HP: {1:P0}</b></color>"
        masked = mask_line(src)
        simulated_ar = masked.masked.replace("Hello", "مرحبا").replace("HP:", "الصحة:")
        unmasked, _ = unmask_line(
            simulated_ar, masked.placeholders, masked.lead_ws, masked.trail_ws
        )
        issues = verify_placeholders(masked.placeholders, unmasked)
        self.assertEqual(issues, [])
        shaped = process_text(unmasked)
        self.assertIn("<color=#FF0000>", shaped)
        self.assertIn("</color>", shaped)
        self.assertIn("{0}", shaped)
        self.assertIn("{1:P0}", shaped)

    def test_rollback_cleans_runtime_logs_and_captured_texts(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "ArabicOverride.json")
            with open(target, "w", encoding="utf-8") as f:
                f.write("{}")
            BackupManager.register_created_file(tmp, target)
            BackupManager.register_created_file(tmp, target)
            manifest = BackupManager.load_manifest(tmp)
            self.assertEqual(len(manifest.get("created_files", [])), 1)

            for fname in ("arabic_font_log.txt", "arabic_translator_log.txt", "arabic_captured_texts.txt"):
                with open(os.path.join(tmp, fname), "w", encoding="utf-8") as f:
                    f.write("sample")

            _, warnings = BackupManager.rollback(tmp)
            self.assertEqual(warnings, [])
            for fname in ("ArabicOverride.json", "arabic_font_log.txt", "arabic_translator_log.txt", "arabic_captured_texts.txt"):
                self.assertFalse(os.path.exists(os.path.join(tmp, fname)))


class EngineRegistryAndMultiEngineTests(unittest.TestCase):
    def test_registry_selects_custom_rtl_multi_file_engine_and_update_font_unsupported(self):
        from core.models import CandidateFile, EngineInfo, InjectionResult
        from engines.base import GameEngineAdapter
        from engines.unity.adapter import UnityAdapter

        class MockRtlEngineAdapter(GameEngineAdapter):
            def detect(self, game_dir: str) -> EngineInfo:
                marker = os.path.join(game_dir, "mock_engine.cfg")
                if os.path.isfile(marker):
                    return EngineInfo(
                        engine_name="MockRTL",
                        supported=True,
                        game_dir=game_dir,
                        architecture="x64",
                        scripting_backend="GDScript",
                        requires_arabic_shaping=False,
                    )
                return EngineInfo(
                    engine_name="MockRTL",
                    supported=False,
                    game_dir=game_dir,
                    unsupported_reason="Not MockRTL",
                )

            def scan_language_files(self, engine: EngineInfo):
                cands = []
                for fname in ("ui.json", "dialogue.json"):
                    fpath = os.path.join(engine.game_dir, fname)
                    cands.append(
                        CandidateFile(
                            path=fpath,
                            relative_path=fname,
                            format_name="json",
                            score=90,
                            total_entries=2,
                            translatable_entries=2,
                        )
                    )
                return cands, []

            def select_language_files(self, engine, candidates, min_score: int = 45):
                return [c for c in candidates if c.score >= min_score]

            def is_translatable_value(self, key: str, value: str) -> bool:
                return bool(value.strip())

            def inject(self, engine, language_file, skip_runtime_font: bool = False):
                return InjectionResult(success=True, method="mock_rtl_native", message="ok")

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "mock_engine.cfg"), "w", encoding="utf-8") as f:
                f.write("mock=1")
            with open(os.path.join(tmp, "ui.json"), "w", encoding="utf-8") as f:
                json.dump({"start": "Start Game"}, f)
            with open(os.path.join(tmp, "dialogue.json"), "w", encoding="utf-8") as f:
                json.dump({"hello": "Hello World"}, f)

            def fake_ep(text, ep, src_lang, tgt_lang):
                return text.replace("Start Game", "ابدأ اللعبة").replace("Hello World", "مرحبا بالعالم")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                adapters=[UnityAdapter(), MockRtlEngineAdapter()],
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "MockRTL")
            self.assertEqual(len(rep.selected_files), 2)
            self.assertEqual(rep.stats.translatable_keys, 2)

            # requires_arabic_shaping=False يجب أن يحافظ على الحروف المنطقية بدون تشبيك Presentation Forms-B
            with open(os.path.join(tmp, "ui.json"), "r", encoding="utf-8") as f:
                ui_ar = json.load(f)["start"]
            self.assertEqual(ui_ar, "ابدأ اللعبة")

            with open(os.path.join(tmp, "dialogue.json"), "r", encoding="utf-8") as f:
                dlg_ar = json.load(f)["hello"]
            self.assertEqual(dlg_ar, "مرحبا بالعالم")

            # update_font على محرك لا ينفذها يرجع رسالة واضحة، وعلى مجلد غير مدعوم لا يرمي AttributeError
            uf_rep = pipe.update_font(tmp)
            self.assertFalse(uf_rep.success)
            self.assertIn("MockRTL", uf_rep.errors[0])

            empty_dir = os.path.join(tmp, "empty_unsupported")
            os.makedirs(empty_dir)
            uf_empty = pipe.update_font(empty_dir)
            self.assertFalse(uf_empty.success)
            self.assertTrue(uf_empty.errors)


class RpgMakerMvMzTests(unittest.TestCase):
    def test_rpgmaker_escape_codes_protection(self):
        line = r"Welcome \N[1]! You have \V[10] \G and \C[2]\{Power\}\C[0]\. \| \! \< \> \^ \$ \P[1] \I[5]"
        masked = mask_line(line)
        self.assertEqual(len(masked.placeholders), 16)
        for token in (
            r"\N[1]", r"\V[10]", r"\G", r"\C[2]", r"\{", r"\}", r"\C[0]",
            r"\.", r"\|", r"\!", r"\<", r"\>", r"\^", r"\$", r"\P[1]", r"\I[5]",
        ):
            if token != r"\C[0]":  # C[2] and C[0] both captured
                self.assertIn(token, masked.placeholders)
        self.assertIn(r"\C[0]", masked.placeholders)

        translated_core = masked.masked.replace("Welcome", "أهلاً").replace("You have", "لديك").replace("Power", "قوة")
        unmasked, repairs = unmask_line(translated_core, masked.placeholders, masked.lead_ws, masked.trail_ws)
        self.assertEqual(repairs, 0)
        self.assertEqual(verify_placeholders(masked.placeholders, unmasked), [])
        self.assertIn(r"\N[1]", unmasked)
        self.assertIn(r"\V[10]", unmasked)
        self.assertIn(r"\G", unmasked)

    def test_rpgmaker_mv_end_to_end_multifile_font_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            mv_data = os.path.join(tmp, "www", "data")
            mv_fonts = os.path.join(tmp, "www", "fonts")
            os.makedirs(mv_data)
            os.makedirs(mv_fonts)

            with open(os.path.join(tmp, "Game.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(tmp, "www", "index.html"), "w", encoding="utf-8") as f:
                f.write("<html><body></body></html>")

            orig_css = "@font-face {\n    font-family: GameFont;\n    src: url('mplus-1m-regular.ttf');\n}\n"
            css_path = os.path.join(mv_fonts, "gamefont.css")
            with open(css_path, "w", encoding="utf-8") as f:
                f.write(orig_css)

            system_data = {
                "gameTitle": "Heroic Quest",
                "currencyUnit": "Gold",
                "locale": "en_US",
                "switches": ["", "QuestStarted", "BossDefeated"],
                "variables": ["", "GoldCount"],
                "titleBgm": {"name": "Theme6", "pan": 0, "pitch": 100, "volume": 90},
                "sounds": [{"name": "Cursor2", "pan": 0, "pitch": 100, "volume": 90}],
                "terms": {
                    "commands": ["Fight", "Escape"],
                    "messages": {"victory": "%1 was victorious!"},
                },
            }
            actors_data = [
                None,
                {
                    "id": 1,
                    "name": "Harold",
                    "nickname": "The Brave",
                    "profile": "A young knight from the northern village.",
                    "note": "<Passive State: 5>",
                    "characterName": "Actor1",
                    "faceName": "Actor1",
                },
            ]
            items_data = [
                None,
                {
                    "id": 1,
                    "name": "Potion",
                    "description": "Restores 50 HP to one ally.",
                    "note": "<Custom Effect>",
                    "damage": {"formula": "a.atk * 4 - b.def * 2"},
                },
            ]
            map001_data = {
                "displayName": "Starting Village",
                "bgm": {"name": "Town1", "pan": 0, "pitch": 100, "volume": 90},
                "note": "<NoSave>",
                "events": [
                    None,
                    {
                        "id": 1,
                        "name": "EV001_Guide",
                        "pages": [
                            {
                                "list": [
                                    {"code": 101, "indent": 0, "parameters": ["People", 0, 0, 2]},
                                    {"code": 401, "indent": 0, "parameters": [r"Hello \N[1]! Welcome to \C[2]\{our town\}\C[0]\."]},
                                    {"code": 102, "indent": 0, "parameters": [["Enter Inn", "Leave"], 1, 0, 2, 0]},
                                    {"code": 108, "indent": 0, "parameters": ["Light 150 white"]},
                                    {"code": 231, "indent": 0, "parameters": [1, "World Map", 0, 0, 0, 0, 100, 100, 255, 0]},
                                    {"code": 283, "indent": 0, "parameters": ["Grassland", "Cobblestones"]},
                                    {"code": 284, "indent": 0, "parameters": ["BlueSky", True, False, 0, 0]},
                                    {"code": 322, "indent": 0, "parameters": [1, "HeroChar", 0, "HeroFace", 0, "HeroBattler"]},
                                    {"code": 355, "indent": 0, "parameters": ["$gameActors.actor(1).gainExp(100);"]},
                                    {"code": 356, "indent": 0, "parameters": ["QuestJournal open"]},
                                    {"code": 241, "indent": 0, "parameters": [{"name": "Town_Night", "pan": 0, "pitch": 100, "volume": 90}]},
                                ]
                            }
                        ],
                    },
                ],
            }
            common_events_data = [
                None,
                {
                    "id": 1,
                    "name": "InitEvent",
                    "list": [
                        {"code": 401, "indent": 0, "parameters": ["Your journey begins now."]},
                    ],
                },
            ]

            tilesets_data = [
                None,
                {"id": 1, "name": "Outside", "note": "<Tileset>", "tilesetNames": ["World_A1", "World_A2"]},
            ]
            files_map = {
                "System.json": system_data,
                "Actors.json": actors_data,
                "Items.json": items_data,
                "Map001.json": map001_data,
                "CommonEvents.json": common_events_data,
                "Tilesets.json": tilesets_data,
            }
            orig_contents = {}
            for fname, payload in files_map.items():
                p = os.path.join(mv_data, fname)
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)
                with open(p, "r", encoding="utf-8") as f:
                    orig_contents[p] = f.read()

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("ع:" + ln for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "RPG Maker MV")
            self.assertEqual(rep.engine.scripting_backend, "MV")
            self.assertFalse(rep.engine.requires_arabic_shaping)
            self.assertEqual(len(rep.selected_files), 5)

            # التحقق من ترجمة النصوص البشرية وبقاء الحقول التقنية سليمة
            with open(os.path.join(mv_data, "System.json"), "r", encoding="utf-8") as f:
                sys_ar = json.load(f)
            self.assertTrue(sys_ar["gameTitle"].startswith("ع:"))
            self.assertEqual(sys_ar["locale"], "en_US")
            self.assertEqual(sys_ar["titleBgm"]["name"], "Theme6")
            self.assertEqual(sys_ar["switches"][1], "QuestStarted")
            self.assertIn("%1", sys_ar["terms"]["messages"]["victory"])
            self.assertTrue(sys_ar["terms"]["messages"]["victory"].startswith("ع:"))

            with open(os.path.join(mv_data, "Tilesets.json"), "r", encoding="utf-8") as f:
                ts_ar = json.load(f)
            self.assertEqual(ts_ar[1]["name"], "Outside")

            with open(os.path.join(mv_data, "Actors.json"), "r", encoding="utf-8") as f:
                act_ar = json.load(f)
            self.assertTrue(act_ar[1]["name"].startswith("ع:"))
            self.assertEqual(act_ar[1]["note"], "<Passive State: 5>")
            self.assertEqual(act_ar[1]["faceName"], "Actor1")

            with open(os.path.join(mv_data, "Map001.json"), "r", encoding="utf-8") as f:
                map_ar = json.load(f)
            self.assertTrue(map_ar["displayName"].startswith("ع:"))
            self.assertEqual(map_ar["events"][1]["name"], "EV001_Guide")
            ev_list = map_ar["events"][1]["pages"][0]["list"]
            # code 101 faceName ("People") بدون أرقام يجب ألا يُترجم أبداً
            self.assertEqual(ev_list[0]["parameters"][0], "People")
            dlg = ev_list[1]["parameters"][0]
            self.assertTrue(dlg.startswith("ع:"))
            self.assertIn(r"\N[1]", dlg)
            self.assertIn(r"\C[2]", dlg)
            self.assertIn(r"\{", dlg)
            self.assertTrue(ev_list[2]["parameters"][0][0].startswith("ع:"))
            # code 108 comment, 231 picture, 283 battleback, 284 parallax, 322 images, 355 script, 356 plugin cmd, 241 bgm
            self.assertEqual(ev_list[3]["parameters"][0], "Light 150 white")
            self.assertEqual(ev_list[4]["parameters"][1], "World Map")
            self.assertEqual(ev_list[5]["parameters"], ["Grassland", "Cobblestones"])
            self.assertEqual(ev_list[6]["parameters"][0], "BlueSky")
            self.assertEqual(ev_list[7]["parameters"][1], "HeroChar")
            self.assertEqual(ev_list[7]["parameters"][3], "HeroFace")
            self.assertEqual(ev_list[7]["parameters"][5], "HeroBattler")
            self.assertEqual(ev_list[8]["parameters"][0], "$gameActors.actor(1).gainExp(100);")
            self.assertEqual(ev_list[9]["parameters"][0], "QuestJournal open")
            self.assertEqual(ev_list[10]["parameters"][0]["name"], "Town_Night")

            # التحقق من حقن الخط و CSS
            font_dst = os.path.join(mv_fonts, "NotoKufiArabic-Regular.ttf")
            self.assertTrue(os.path.isfile(font_dst))
            with open(css_path, "r", encoding="utf-8") as f:
                new_css = f.read()
            self.assertIn("NotoKufiArabic-Regular.ttf", new_css)
            self.assertIn("direction: rtl;", new_css)

            # التحقق من Rollback الكامل
            restored, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(font_dst))
            with open(css_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), orig_css)
            for p, content in orig_contents.items():
                with open(p, "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), content)

    def test_rpgmaker_mz_end_to_end_and_update_font(self):
        with tempfile.TemporaryDirectory() as tmp:
            mz_data = os.path.join(tmp, "data")
            mz_fonts = os.path.join(tmp, "fonts")
            mz_css = os.path.join(tmp, "css")
            os.makedirs(mz_data)
            os.makedirs(mz_fonts)
            os.makedirs(mz_css)

            with open(os.path.join(tmp, "Game.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(tmp, "index.html"), "w", encoding="utf-8") as f:
                f.write("<html></html>")
            orig_game_css = "body { margin: 0; }"
            game_css_path = os.path.join(mz_css, "game.css")
            with open(game_css_path, "w", encoding="utf-8") as f:
                f.write(orig_game_css)

            system_path = os.path.join(mz_data, "System.json")
            with open(system_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "gameTitle": "MZ Adventure",
                        "battleBgm": {"name": "Battle1"},
                        "advanced": {"mainFontFilename": "mplus-1m-regular.ttf", "fallbackFonts": "Verdana, sans-serif"},
                        "terms": {"commands": ["Start", "Options"]},
                    },
                    f,
                )
            map001_path = os.path.join(mz_data, "Map001.json")
            with open(map001_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "displayName": "Crystal Cavern",
                        "events": [
                            None,
                            {
                                "id": 1,
                                "name": "EV001",
                                "pages": [
                                    {
                                        "list": [
                                            {"code": 101, "indent": 0, "parameters": ["People", 0, 0, 2, "Elder Rowan"]},
                                            {"code": 401, "indent": 0, "parameters": ["The crystal awaits you."]},
                                            {"code": 405, "indent": 0, "parameters": ["Chapter One: Dawn"]},
                                            {"code": 357, "indent": 0, "parameters": ["VisuMZ_Message", "OpenLog", "Open Log", {"mode": "normal"}]},
                                        ]
                                    }
                                ],
                            },
                        ],
                    },
                    f,
                )

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("ع:" + ln for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "RPG Maker MZ")
            self.assertEqual(rep.engine.scripting_backend, "MZ")

            with open(system_path, "r", encoding="utf-8") as f:
                sys_mz = json.load(f)
            self.assertEqual(sys_mz["battleBgm"]["name"], "Battle1")
            self.assertEqual(sys_mz["advanced"]["fallbackFonts"], "Verdana, sans-serif")

            with open(map001_path, "r", encoding="utf-8") as f:
                map_mz = json.load(f)
            ev_mz = map_mz["events"][1]["pages"][0]["list"]
            self.assertEqual(ev_mz[0]["parameters"][0], "People")
            self.assertTrue(ev_mz[0]["parameters"][4].startswith("ع:"))
            self.assertTrue(ev_mz[1]["parameters"][0].startswith("ع:"))
            self.assertTrue(ev_mz[2]["parameters"][0].startswith("ع:"))
            self.assertEqual(ev_mz[3]["parameters"][0], "VisuMZ_Message")
            self.assertEqual(ev_mz[3]["parameters"][2], "Open Log")

            font_dst = os.path.join(mz_fonts, "NotoKufiArabic-Regular.ttf")
            css_path = os.path.join(mz_fonts, "gamefont.css")
            self.assertTrue(os.path.isfile(font_dst))
            self.assertTrue(os.path.isfile(css_path))
            with open(game_css_path, "r", encoding="utf-8") as f:
                game_css_txt = f.read()
            self.assertIn("../fonts/NotoKufiArabic-Regular.ttf", game_css_txt)
            self.assertIn("direction: rtl;", game_css_txt)

            # اختبار update_font المستقل بدون تكرار كتلة CSS
            uf_rep = pipe.update_font(tmp)
            self.assertTrue(uf_rep.success, uf_rep.errors)
            with open(css_path, "r", encoding="utf-8") as f:
                css_text = f.read()
            self.assertEqual(css_text.count("AutoTranslator Arabic Font & RTL START"), 1)
            with open(game_css_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read().count("AutoTranslator Arabic Font & RTL START"), 1)

            restored, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(font_dst))
            self.assertFalse(os.path.exists(css_path))
            with open(game_css_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), orig_game_css)


def _make_minimal_x86_pe() -> bytes:
    """بناء ترويسة PE صالحة لمعمارية x86 للاختبارات."""
    buf = bytearray(256)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0x014C)
    return bytes(buf)


class Godot3And4Tests(unittest.TestCase):
    def test_godot_bbcode_and_named_placeholders_protection_and_shaping(self):
        line = "[color=#FFD700][b]Welcome, {player_name}! Score: {score:0.0} ([url=https://example.com]Info[/url])[/b][/color]"
        masked = mask_line(line)
        for token in (
            "[color=#FFD700]",
            "[b]",
            "{player_name}",
            "{score:0.0}",
            "[url=https://example.com]",
            "[/url]",
            "[/b]",
            "[/color]",
        ):
            self.assertIn(token, masked.placeholders)

        translated = (
            masked.masked
            .replace("Welcome", "أهلاً")
            .replace("Score:", "النتيجة:")
            .replace("Info", "معلومات")
        )
        unmasked, repairs = unmask_line(
            translated, masked.placeholders, masked.lead_ws, masked.trail_ws
        )
        self.assertEqual(repairs, 0)
        self.assertEqual(verify_placeholders(masked.placeholders, unmasked), [])

        # تشبيك Godot 3 يحافظ على BBCode والمتغيرات المسماة دون عكس الأقواس
        shaped = process_text(unmasked)
        self.assertIn("[color=#FFD700]", shaped)
        self.assertIn("[/color]", shaped)
        self.assertIn("{player_name}", shaped)
        self.assertIn("{score:0.0}", shaped)
        self.assertIn("[url=https://example.com]", shaped)
        self.assertIn("[/url]", shaped)
        self.assertRegex(shaped, r"[\uFE70-\uFEFF]")

    def test_godot_translatability_filter_and_project_godot_detection(self):
        from engines.godot.detector import GodotDetector
        from engines.godot.scanner import is_translatable_value as godot_translatable

        self.assertFalse(godot_translatable("k1", "res://scenes/main.tscn"))
        self.assertFalse(godot_translatable("k2", "user://save_01.dat"))
        self.assertFalse(godot_translatable("k3", "ui_accept"))
        self.assertFalse(godot_translatable("k4", "/root/Main/HUD/Label"))
        self.assertFalse(godot_translatable("k5", "../UI/HealthBar"))
        self.assertFalse(godot_translatable("k6", "%PlayerStats"))
        self.assertFalse(godot_translatable("k7", "$AnimatedSprite2D"))
        self.assertFalse(godot_translatable("k8", "_on_start_button_pressed"))
        self.assertFalse(godot_translatable("k9", "player_walk_01"))
        self.assertFalse(godot_translatable("node.node_path", "MainMenu"))
        self.assertFalse(godot_translatable("k10", "[b]{player_name}[/b]"))

        self.assertTrue(godot_translatable("MENU_PLAY", "Play"))
        self.assertTrue(godot_translatable("GREETING", "[color=#FF0]Hello, {player_name}![/color]"))

        detector = GodotDetector()
        with tempfile.TemporaryDirectory() as tmp:
            g3_dir = os.path.join(tmp, "Godot3Proj")
            g4_dir = os.path.join(tmp, "Godot4Proj")
            os.makedirs(g3_dir)
            os.makedirs(g4_dir)
            with open(os.path.join(g3_dir, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=4\n[application]\nconfig/name="G3"\n')
            with open(os.path.join(g4_dir, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n[application]\nconfig/name="G4"\n')

            info3 = detector.detect(g3_dir)
            info4 = detector.detect(g4_dir)
            self.assertTrue(info3.supported)
            self.assertEqual(info3.engine_name, "Godot 3")
            self.assertTrue(info3.requires_arabic_shaping)

            self.assertTrue(info4.supported)
            self.assertEqual(info4.engine_name, "Godot 4")
            self.assertFalse(info4.requires_arabic_shaping)

    def test_godot3_standalone_pck_v1_csv_po_shaping_override_update_font_and_rollback(self):
        from engines.godot.pck_parser import build_godot_pck_blob, parse_pck_header_and_entries

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "MyGodot3Game.exe")
            pck_path = os.path.join(tmp, "MyGodot3Game.pck")
            with open(exe_path, "wb") as f:
                f.write(_make_minimal_x86_pe())

            csv_bytes = (
                "keys,en,fr\n"
                'UI_WELCOME,"[b]Welcome, {player_name}![/b]","[b]Bienvenue, {player_name}![/b]"\n'
                'UI_PLAY,"Play Game","Jouer"\n'
                'TECH_RES,"res://scenes/world.tscn","res://scenes/world.tscn"\n'
                'TECH_INPUT,"ui_accept","ui_accept"\n'
                'TECH_NODE,"/root/Main/HUD","/root/Main/HUD"\n'
            ).encode("utf-8")

            po_en_bytes = (
                'msgid ""\n'
                'msgstr ""\n'
                '"Content-Type: text/plain; charset=UTF-8\\n"\n'
                '"Language: en\\n"\n\n'
                'msgid "DLG_QUEST"\n'
                'msgstr "[color=#00FF00]Find the ancient key.[/color]"\n\n'
                'msgid "DLG_LINK"\n'
                'msgstr "Visit [url=https://example.org]Journal[/url] for {quest_count} hints."\n'
            ).encode("utf-8")

            po_fr_bytes = (
                'msgid ""\n'
                'msgstr ""\n'
                '"Language: fr\\n"\n\n'
                'msgid "DLG_QUEST"\n'
                'msgstr "Trouvez la clé ancienne."\n'
            ).encode("utf-8")

            pck_blob = build_godot_pck_blob(
                {
                    "res://locale/strings.csv": csv_bytes,
                    "res://translations/dialogue.en.po": po_en_bytes,
                    "res://translations/dialogue.fr.po": po_fr_bytes,
                },
                pack_format_version=1,
                godot_version=(3, 5, 2),
            )
            with open(pck_path, "wb") as f:
                f.write(pck_blob)
            orig_pck_sha = compute_sha256(pck_path)

            orig_override = "[display]\nwindow/size/width=1280\n"
            override_path = os.path.join(tmp, "override.cfg")
            with open(override_path, "w", encoding="utf-8") as f:
                f.write(orig_override)

            def fake_ep(batch_text, ep, sl, tl):
                lines = []
                for ln in batch_text.splitlines():
                    out = (
                        ln.replace("Welcome", "أهلاً")
                        .replace("Play Game", "ابدأ اللعبة")
                        .replace("Find the ancient key.", "ابحث عن المفتاح القديم.")
                        .replace("Visit", "زر")
                        .replace("Journal", "المفكرة")
                        .replace("for", "لرؤية")
                        .replace("hints.", "تلميحات.")
                    )
                    lines.append(out)
                return "\n".join(lines)

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "Godot 3")
            self.assertEqual(rep.engine.architecture, "x86")
            self.assertTrue(rep.engine.requires_arabic_shaping)
            self.assertEqual(len(rep.selected_files), 2)
            selected_rels = {c.relative_path for c in rep.selected_files}
            self.assertTrue(any("strings.csv" in r for r in selected_rels))
            self.assertTrue(any("dialogue.en.po" in r for r in selected_rels))
            self.assertFalse(any("dialogue.fr.po" in r for r in selected_rels))

            # بصمة .pck الأصلية لم تتغير إطلاقاً
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

            # التحقق من الملفات المستخرجة والمعربة في arabic_l10n/ وتطبيق التشبيك (Godot 3)
            out_csv = os.path.join(tmp, "arabic_l10n", "locale", "strings.csv")
            out_po = os.path.join(tmp, "arabic_l10n", "translations", "dialogue.ar.po")
            self.assertTrue(os.path.isfile(out_csv))
            self.assertTrue(os.path.isfile(out_po))

            with open(out_csv, "r", encoding="utf-8") as f:
                csv_text = f.read()
            self.assertIn("{player_name}", csv_text)
            self.assertIn("[b]", csv_text)
            self.assertIn("[/b]", csv_text)
            self.assertRegex(csv_text, r"[\uFE70-\uFEFF]")
            self.assertIn("res://scenes/world.tscn", csv_text)
            self.assertIn("ui_accept", csv_text)

            with open(out_po, "r", encoding="utf-8") as f:
                po_text = f.read()
            self.assertIn("Language: ar", po_text)
            self.assertIn("[color=#00FF00]", po_text)
            self.assertIn("[/color]", po_text)
            self.assertIn("{quest_count}", po_text)
            self.assertRegex(po_text, r"[\uFE70-\uFEFF]")

            # التحقق من الخط و .tres و override.cfg و arabic_patch.pck
            font_dst = os.path.join(tmp, "arabic_l10n", "NotoKufiArabic-Regular.ttf")
            tres_dst = os.path.join(tmp, "arabic_l10n", "arabic_font.tres")
            patch_pck = os.path.join(tmp, "arabic_l10n", "arabic_patch.pck")
            self.assertTrue(os.path.isfile(font_dst))
            self.assertTrue(os.path.isfile(tres_dst))
            self.assertTrue(os.path.isfile(patch_pck))

            patch_info = parse_pck_header_and_entries(patch_pck)
            self.assertIsNotNone(patch_info)
            self.assertEqual(patch_info.pack_format_version, 1)

            with open(override_path, "r", encoding="utf-8") as f:
                cfg_txt = f.read()
            self.assertIn("window/size/width=1280", cfg_txt)
            self.assertIn('test="ar"', cfg_txt)
            self.assertIn("PoolStringArray(", cfg_txt)
            self.assertIn('theme/custom_font="res://arabic_l10n/arabic_font.tres"', cfg_txt)

            # update_font المستقل لا يكرر الأقسام ويحافظ على إعدادات العرض والترجمة
            uf_rep = pipe.update_font(tmp)
            self.assertTrue(uf_rep.success, uf_rep.errors)
            with open(override_path, "r", encoding="utf-8") as f:
                cfg_after_uf = f.read()
            self.assertEqual(cfg_after_uf.count("[gui]"), 1)
            self.assertEqual(cfg_after_uf.count("[locale]"), 1)
            self.assertIn("window/size/width=1280", cfg_after_uf)

            # Rollback الكامل
            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(font_dst))
            self.assertFalse(os.path.exists(tres_dst))
            self.assertFalse(os.path.exists(out_csv))
            self.assertFalse(os.path.exists(out_po))
            self.assertFalse(os.path.exists(patch_pck))
            with open(override_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), orig_override)
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

    def test_godot4_embedded_exe_pck_v2_translation_rsrc_and_po_no_shaping_rollback(self):
        from engines.godot.pck_parser import (
            build_godot_pck_blob,
            build_godot_translation_rsrc_blob,
            parse_pck_header_and_entries,
        )

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "Godot4Adventure.exe")
            proj_txt = (
                'config_version=5\n'
                '[application]\n'
                'config/name="Godot 4 Adventure"\n'
                '[internationalization]\n'
                'locale/translations=PackedStringArray("res://translations/ui.en.translation")\n'
            ).encode("utf-8")

            rsrc_trans = build_godot_translation_rsrc_blob(
                locale="en",
                messages={
                    "MENU_START": "Start New Journey",
                    "MENU_QUIT": "Exit to Desktop",
                    "PATH_REF": "res://scenes/menu.tscn",
                },
                optimized=False,
                godot_version=(4, 2, 1),
            )
            opt_trans = build_godot_translation_rsrc_blob(
                locale="en",
                messages={
                    "OPT_1": "Press [b]Space[/b] to jump, {hero_name}.",
                },
                optimized=True,
                godot_version=(4, 2, 1),
            )
            po_story = (
                'msgid ""\n'
                'msgstr ""\n'
                '"Content-Type: text/plain; charset=UTF-8\\n"\n'
                '"Language: en\\n"\n\n'
                'msgid "STORY_1"\n'
                'msgstr "[wave amp=50 freq=2]The stars align for {hero_name}.[/wave]"\n'
            ).encode("utf-8")

            embedded_exe = build_godot_pck_blob(
                {
                    "res://project.godot": proj_txt,
                    "res://translations/ui.en.translation": rsrc_trans,
                    "res://translations/hints.en.translation": opt_trans,
                    "res://translations/story.en.po": po_story,
                },
                pack_format_version=2,
                godot_version=(4, 2, 1),
                embedded_exe_prefix=_make_minimal_x64_pe() + (b"\x90" * 512),
            )
            with open(exe_path, "wb") as f:
                f.write(embedded_exe)
            orig_exe_sha = compute_sha256(exe_path)

            def fake_ep(batch_text, ep, sl, tl):
                lines = []
                for ln in batch_text.splitlines():
                    out = (
                        ln.replace("Start New Journey", "ابدأ رحلة جديدة")
                        .replace("Exit to Desktop", "الخروج إلى سطح المكتب")
                        .replace("Press", "اضغط")
                        .replace("Space", "مسافة")
                        .replace("to jump,", "للقفز،")
                        .replace("The stars align for", "تتراصف النجوم لأجل")
                    )
                    lines.append(out)
                return "\n".join(lines)

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "Godot 4")
            self.assertEqual(rep.engine.architecture, "x64")
            self.assertFalse(rep.engine.requires_arabic_shaping)
            self.assertEqual(len(rep.selected_files), 3)

            # بصمة .exe المدمج لم تتغير إطلاقاً
            self.assertEqual(compute_sha256(exe_path), orig_exe_sha)

            ui_ar_po = os.path.join(tmp, "arabic_l10n", "translations", "ui.ar.po")
            hints_ar_po = os.path.join(tmp, "arabic_l10n", "translations", "hints.ar.po")
            story_ar_po = os.path.join(tmp, "arabic_l10n", "translations", "story.ar.po")
            self.assertTrue(os.path.isfile(ui_ar_po))
            self.assertTrue(os.path.isfile(hints_ar_po))
            self.assertTrue(os.path.isfile(story_ar_po))

            # Godot 4 يحافظ على الحروف العربية المنطقية بدون Presentation Forms-B
            with open(ui_ar_po, "r", encoding="utf-8") as f:
                ui_txt = f.read()
            self.assertIn("ابدأ رحلة جديدة", ui_txt)
            self.assertNotRegex(ui_txt, r"[\uFE70-\uFEFF]")
            self.assertNotIn("res://scenes/menu.tscn", ui_txt)

            with open(hints_ar_po, "r", encoding="utf-8") as f:
                hints_txt = f.read()
            self.assertIn("[b]", hints_txt)
            self.assertIn("[/b]", hints_txt)
            self.assertIn("{hero_name}", hints_txt)

            with open(story_ar_po, "r", encoding="utf-8") as f:
                story_txt = f.read()
            self.assertIn("[wave amp=50 freq=2]", story_txt)
            self.assertIn("[/wave]", story_txt)
            self.assertIn("{hero_name}", story_txt)
            self.assertIn("تتراصف النجوم لأجل", story_txt)

            override_path = os.path.join(tmp, "override.cfg")
            self.assertTrue(os.path.isfile(override_path))
            with open(override_path, "r", encoding="utf-8") as f:
                cfg_txt = f.read()
            self.assertIn("[internationalization]", cfg_txt)
            self.assertIn('locale/test="ar"', cfg_txt)
            self.assertIn('locale/fallback="en"', cfg_txt)
            self.assertIn("locale/translations=PackedStringArray(", cfg_txt)
            self.assertIn("res://arabic_l10n/translations/ui.ar.po", cfg_txt)
            self.assertIn(
                'theme/custom_font="res://arabic_l10n/NotoKufiArabic-Regular.ttf"',
                cfg_txt,
            )
            self.assertIn("[autoload]", cfg_txt)
            self.assertIn('ArabicL10n="*res://arabic_l10n/arabic_autoload.gd"', cfg_txt)
            autoload_gd = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            self.assertTrue(os.path.isfile(autoload_gd))

            patch_pck = os.path.join(tmp, "arabic_l10n", "arabic_patch.pck")
            self.assertTrue(os.path.isfile(patch_pck))
            patch_info = parse_pck_header_and_entries(patch_pck)
            self.assertIsNotNone(patch_info)
            self.assertEqual(patch_info.pack_format_version, 2)

            # Rollback الكامل يحذف override.cfg و arabic_l10n/*
            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(override_path))
            self.assertFalse(os.path.exists(autoload_gd))
            self.assertFalse(os.path.exists(ui_ar_po))
            self.assertFalse(os.path.exists(hints_ar_po))
            self.assertFalse(os.path.exists(story_ar_po))
            self.assertFalse(os.path.exists(patch_pck))
            self.assertEqual(compute_sha256(exe_path), orig_exe_sha)

    def test_godot_printf_ellipsis_custom_theme_autoload_and_encrypted_pck_fixes(self):
        from engines.godot.pck_parser import PCK_MAGIC, parse_pck_header_and_entries
        from engines.godot.scanner import is_translatable_value as godot_translatable

        # 1. التحقق من عدم رفض الكلمات المنتهية بثلاث نقاط ("Loading...") مع رفض المسارات المنقوطة التقنية
        self.assertTrue(godot_translatable("MSG_LOAD", "Loading..."))
        self.assertTrue(godot_translatable("MSG_WAIT", "Wait..."))
        self.assertFalse(godot_translatable("MSG_KEY", "ui.menu.start"))

        # 2. التحقق من حماية صيغ % في GDScript دون كسر النسب المئوية العادية ("50% discount")
        line_fmt = "HP: %03d / %.2f%% (%-10s) - 50% discount"
        masked = mask_line(line_fmt)
        for tok in ("%03d", "%.2f", "%%", "%-10s"):
            self.assertIn(tok, masked.placeholders)
        self.assertIn("discount", masked.masked)
        unmasked, repairs = unmask_line(
            masked.masked.replace("discount", "خصم"),
            masked.placeholders,
            masked.lead_ws,
            masked.trail_ws,
        )
        self.assertEqual(repairs, 0)
        self.assertEqual(verify_placeholders(masked.placeholders, unmasked), [])

        # 3. مشروع Godot 4 مع custom_theme + ملف خارجي + التحقق من توليد arabic_theme.tres و arabic_autoload.gd
        with tempfile.TemporaryDirectory() as tmp:
            tr_dir = os.path.join(tmp, "translations")
            os.makedirs(tr_dir)
            with open(os.path.join(tmp, "project.godot"), "w", encoding="utf-8") as f:
                f.write(
                    'config_version=5\n'
                    '[application]\n'
                    'config/name="CustomThemeGame"\n'
                    '[internationalization]\n'
                    'locale/translations=PackedStringArray("res://translations/en.po")\n'
                    '[gui]\n'
                    'theme/custom="res://themes/dark.tres"\n'
                )
            po_path = os.path.join(tr_dir, "en.po")
            with open(po_path, "w", encoding="utf-8") as f:
                f.write(
                    'msgid ""\n'
                    'msgstr ""\n'
                    '"Language: en\\n"\n\n'
                    'msgid "LOADING"\n'
                    'msgstr "Loading..."\n'
                )

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Loading...", "جاري التحميل...")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertTrue(any("Custom Theme" in h for h in rep.dll_hints))

            with open(po_path, "r", encoding="utf-8") as f:
                self.assertIn("جاري التحميل...", f.read())

            theme_tres = os.path.join(tmp, "arabic_l10n", "arabic_theme.tres")
            autoload_gd = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            override_path = os.path.join(tmp, "override.cfg")
            self.assertTrue(os.path.isfile(theme_tres))
            self.assertTrue(os.path.isfile(autoload_gd))
            with open(override_path, "r", encoding="utf-8") as f:
                cfg_txt = f.read()
            self.assertIn('theme/custom="res://arabic_l10n/arabic_theme.tres"', cfg_txt)
            self.assertIn('ArabicL10n="*res://arabic_l10n/arabic_autoload.gd"', cfg_txt)

            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(theme_tres))
            self.assertFalse(os.path.exists(autoload_gd))
            self.assertFalse(os.path.exists(override_path))

        # 4. حزمة .pck مشفّرة الفهرس لا تنهار وتُبلغ بتحذير واضح
        with tempfile.TemporaryDirectory() as tmp:
            enc_pck = os.path.join(tmp, "Encrypted.pck")
            hdr = bytearray(96)
            struct.pack_into("<4sIIII", hdr, 0, PCK_MAGIC, 2, 4, 2, 0)
            struct.pack_into("<IQ", hdr, 20, 1, 96)  # flags=1 (PACK_DIR_ENCRYPTED)
            with open(enc_pck, "wb") as f:
                f.write(hdr)

            info = parse_pck_header_and_entries(enc_pck)
            self.assertIsNotNone(info)
            self.assertTrue(info.dir_encrypted)
            rep = AutoTranslatorPipeline().scan(tmp)
            self.assertTrue(rep.engine.supported)
            self.assertFalse(rep.success)
            self.assertTrue(any("PACK_DIR_ENCRYPTED" in h for h in rep.dll_hints))


class UnrealEngineTests(unittest.TestCase):
    @staticmethod
    def _build_pe_exe(path: str, x64: bool = True) -> None:
        buf = bytearray(256)
        buf[0:2] = b"MZ"
        struct.pack_into("<I", buf, 0x3C, 0x80)
        buf[0x80:0x84] = b"PE\x00\x00"
        struct.pack_into("<H", buf, 0x84, 0x8664 if x64 else 0x014C)
        with open(path, "wb") as f:
            f.write(buf)

    @staticmethod
    def _build_pak_v11_single_entry(internal_rel: str, payload: bytes, mount_point: str = "../../../") -> bytes:
        import hashlib
        from formats.locres_handler import write_fstring

        sha1 = hashlib.sha1(payload).digest()
        local_hdr = struct.pack("<qqqI", 0, len(payload), len(payload), 0) + sha1 + struct.pack("<BI", 0, 0)
        data_section = local_hdr + payload

        # EncodedPakEntry: offset=0 (32-bit), uncomp=len (32-bit), method=0, block_count=0
        flags = (1 << 31) | (1 << 30)
        encoded_entry = struct.pack("<III", flags, 0, len(payload))

        dir_part = os.path.dirname(internal_rel).replace("\\", "/")
        if dir_part:
            dir_part = "/" + dir_part.strip("/") + "/"
        else:
            dir_part = "/"
        file_part = os.path.basename(internal_rel)

        full_dir_bytes = (
            struct.pack("<I", 1)
            + write_fstring(dir_part)
            + struct.pack("<I", 1)
            + write_fstring(file_part)
            + struct.pack("<i", 0)
        )
        full_dir_offset = len(data_section)
        full_dir_hash = hashlib.sha1(full_dir_bytes).digest()

        index_offset = full_dir_offset + len(full_dir_bytes)
        index_bytes = (
            write_fstring(mount_point)
            + struct.pack("<iQ", 1, 0x123456789ABCDEF0)
            + struct.pack("<i", 0)  # bHasPathHashIndex = 0
            + struct.pack("<i", 1)  # bHasFullDirectoryIndex = 1
            + struct.pack("<qq", full_dir_offset, len(full_dir_bytes))
            + full_dir_hash
            + struct.pack("<i", len(encoded_entry))
            + encoded_entry
            + struct.pack("<i", 0)  # NonEncodedEntriesCount = 0
        )
        index_hash = hashlib.sha1(index_bytes).digest()

        footer = (
            b"\x00" * 16  # EncryptionKeyGuid
            + b"\x00"     # bEncryptedIndex = 0
            + struct.pack("<IIqq", 0x5A6F12E1, 11, index_offset, len(index_bytes))
            + index_hash
            + b"\x00" * (5 * 32)
        )
        return data_section + full_dir_bytes + index_bytes + footer

    def test_locres_all_versions_read_write_preserves_keys_hashes_and_shared_refs(self):
        from formats.locres_handler import (
            VERSION_COMPACT,
            VERSION_LEGACY,
            VERSION_OPTIMIZED,
            VERSION_OPTIMIZED_CITYHASH64,
            build_locres_bytes,
            parse_locres_bytes,
            serialize_locres_bytes,
        )

        items = [
            ("UI", "BtnPlay", "Play"),
            ("UI", "BtnStart", "Play"),  # نص مشترك لاختبار RefCount
            ("Dialog", "Greeting", "Hello {PlayerName}!"),
        ]
        hashes = [0x11111111, 0x22222222, 0x33333333]

        for ver in (VERSION_LEGACY, VERSION_COMPACT, VERSION_OPTIMIZED, VERSION_OPTIMIZED_CITYHASH64):
            blob = build_locres_bytes(items, version=ver, source_hashes=hashes)
            parsed = parse_locres_bytes(blob)
            self.assertEqual(parsed.version, ver)
            self.assertEqual(len(parsed.namespaces), 2)
            self.assertEqual(parsed.namespaces[0].entries[0].source_hash, 0x11111111)
            self.assertEqual(parsed.namespaces[0].entries[1].text, "Play")

            # ترجمة BtnPlay فقط مع إبقاء BtnStart بالإنجليزية للتأكد من عدم تداخل الجدول المشترك
            updated_blob = serialize_locres_bytes(
                parsed,
                replacements={
                    (0, 0): "العب",
                    (1, 0): "مرحباً {PlayerName}!",
                },
            )
            reparsed = parse_locres_bytes(updated_blob)
            self.assertEqual(reparsed.version, ver)
            self.assertEqual(reparsed.namespaces[0].entries[0].key, "BtnPlay")
            self.assertEqual(reparsed.namespaces[0].entries[0].text, "العب")
            self.assertEqual(reparsed.namespaces[0].entries[0].source_hash, 0x11111111)
            self.assertEqual(reparsed.namespaces[0].entries[1].text, "Play")
            self.assertEqual(reparsed.namespaces[1].entries[0].text, "مرحباً {PlayerName}!")
            self.assertEqual(reparsed.namespaces[1].entries[0].source_hash, 0x33333333)
            if ver >= VERSION_OPTIMIZED:
                self.assertEqual(reparsed.namespaces[0].name_hash, parsed.namespaces[0].name_hash)
                self.assertEqual(
                    reparsed.namespaces[1].entries[0].key_hash,
                    parsed.namespaces[1].entries[0].key_hash,
                )

    def test_unreal_detection_ue4_vs_ue5_pak_extraction_and_encrypted_iostore_warnings(self):
        from engines.unreal.detector import UnrealDetector
        from engines.unreal.pak_parser import (
            extract_pak_entry_by_path,
            parse_pak_header_and_entries,
        )
        from engines.unreal.scanner import is_translatable_value as ue_translatable
        from formats.locres_handler import build_locres_bytes, parse_locres_bytes

        # 1. فلتر قابلية الترجمة في Unreal
        self.assertTrue(ue_translatable("UI.Load", "Loading..."))
        self.assertTrue(ue_translatable("HUD.Prompt", "Press {Key} to interact"))
        self.assertTrue(ue_translatable("HUD.Warn", "<Bold>Warning:</> {PlayerName}"))
        self.assertFalse(ue_translatable("Asset.Path", "/Game/UI/Widgets/WBP_Main"))
        self.assertFalse(ue_translatable("BP.Class", "BP_PlayerCharacter_C"))
        self.assertFalse(ue_translatable("Tag.Id", "UI_Main_Menu"))
        self.assertFalse(ue_translatable("Tex.File", "T_Icon_Sword.uasset"))

        # 2. كشف UE4 (.uproject 4.27 + Win64 Shipping + pak v11) واستخراج .locres من v11 بدون تعديل الأصل
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "QuestUE4.uproject"), "w", encoding="utf-8") as f:
                json.dump({"FileVersion": 3, "EngineAssociation": "4.27"}, f)
            exe_path = os.path.join(tmp, "QuestUE4-Win64-Shipping.exe")
            self._build_pe_exe(exe_path, x64=True)
            paks_dir = os.path.join(tmp, "QuestUE4", "Content", "Paks")
            os.makedirs(paks_dir)

            locres_blob = build_locres_bytes([("Game", "Title", "Shadow Realm")], version=2)
            pak_v11 = os.path.join(paks_dir, "pakchunk0-WindowsNoEditor.pak")
            with open(pak_v11, "wb") as f:
                f.write(
                    self._build_pak_v11_single_entry(
                        "QuestUE4/Content/Localization/Game/en/Game.locres",
                        locres_blob,
                    )
                )
            pak_sha_before = compute_sha256(pak_v11)

            info = UnrealDetector().detect(tmp)
            self.assertTrue(info.supported)
            self.assertEqual(info.engine_name, "Unreal Engine")
            self.assertEqual(info.architecture, "x64")
            self.assertIn("UE4", info.scripting_backend)
            self.assertFalse(info.requires_arabic_shaping)

            parsed_pak = parse_pak_header_and_entries(pak_v11)
            self.assertIsNotNone(parsed_pak)
            self.assertEqual(parsed_pak.version, 11)
            extracted = extract_pak_entry_by_path(
                pak_v11, "QuestUE4/Content/Localization/Game/en/Game.locres"
            )
            self.assertIsNotNone(extracted)
            loc = parse_locres_bytes(extracted[2])
            self.assertEqual(loc.namespaces[0].entries[0].text, "Shadow Realm")
            self.assertEqual(compute_sha256(pak_v11), pak_sha_before)

            # التحقق أيضاً من استخراج .locres مضغوط بـ Zlib داخل حزمة .pak v8
            import hashlib
            import zlib
            from formats.locres_handler import write_fstring

            zlib_blob = zlib.compress(locres_blob)
            raw_sha1 = hashlib.sha1(zlib_blob).digest()
            local_hdr = (
                struct.pack("<qqqI", 0, len(zlib_blob), len(locres_blob), 1)
                + raw_sha1
                + struct.pack("<I", 1)
                + struct.pack("<qq", 53 + 4 + 16, 53 + 4 + 16 + len(zlib_blob))
                + struct.pack("<BI", 0, len(locres_blob))
            )
            payload_start = len(local_hdr) - len(zlib_blob)
            # إعادة حساب إزاحة البلوك النسبية لبداية السجل المحلي
            hdr_len = 28 + 20 + 4 + 16 + 5
            local_hdr = (
                struct.pack("<qqqI", 0, len(zlib_blob), len(locres_blob), 1)
                + raw_sha1
                + struct.pack("<I", 1)
                + struct.pack("<qq", hdr_len, hdr_len + len(zlib_blob))
                + struct.pack("<BI", 0, len(locres_blob))
            )
            idx_offset = len(local_hdr) + len(zlib_blob)
            idx_bytes = (
                write_fstring("../../../")
                + struct.pack("<I", 1)
                + write_fstring("QuestUE4/Content/Localization/Game/en/Game.locres")
                + struct.pack("<qqqI", 0, len(zlib_blob), len(locres_blob), 1)
                + raw_sha1
                + struct.pack("<I", 1)
                + struct.pack("<qq", hdr_len, hdr_len + len(zlib_blob))
                + struct.pack("<BI", 0, len(locres_blob))
            )
            zlib_pak = os.path.join(paks_dir, "pakchunk1-Zlib.pak")
            methods_slots = b"Zlib".ljust(32, b"\x00") + b"\x00" * (4 * 32)
            with open(zlib_pak, "wb") as f:
                f.write(
                    local_hdr
                    + zlib_blob
                    + idx_bytes
                    + b"\x00" * 16
                    + b"\x00"
                    + struct.pack("<IIqq", 0x5A6F12E1, 8, idx_offset, len(idx_bytes))
                    + hashlib.sha1(idx_bytes).digest()
                    + methods_slots
                )
            extracted_zlib = extract_pak_entry_by_path(
                zlib_pak, "QuestUE4/Content/Localization/Game/en/Game.locres"
            )
            self.assertIsNotNone(extracted_zlib)
            self.assertEqual(
                parse_locres_bytes(extracted_zlib[2]).namespaces[0].entries[0].text,
                "Shadow Realm",
            )

        # 3. كشف UE5 عبر IoStore (.utoc/.ucas) + حزمة .pak مشفّرة بـ AES دون انهيار
        with tempfile.TemporaryDirectory() as tmp:
            paks_dir = os.path.join(tmp, "NovaGame", "Content", "Paks")
            os.makedirs(paks_dir)
            with open(os.path.join(paks_dir, "pakchunk0-Windows.utoc"), "wb") as f:
                f.write(b"-==--==--==--==-")
            with open(os.path.join(paks_dir, "pakchunk0-Windows.ucas"), "wb") as f:
                f.write(b"\x00" * 32)
            # .pak ذو فهرس مشفر bEncryptedIndex=1
            enc_pak = os.path.join(paks_dir, "pakchunk0-Windows.pak")
            footer = (
                b"\x00" * 16
                + b"\x01"  # bEncryptedIndex = 1
                + struct.pack("<IIqq", 0x5A6F12E1, 8, 0, 64)
                + b"\x00" * 20
                + b"\x00" * (5 * 32)
            )
            with open(enc_pak, "wb") as f:
                f.write(b"\x00" * 64 + footer)

            rep = AutoTranslatorPipeline().scan(tmp)
            self.assertTrue(rep.engine.supported)
            self.assertIn("UE5", rep.engine.scripting_backend)
            self.assertFalse(rep.success)
            self.assertTrue(any("AES" in h for h in rep.dll_hints))
            self.assertTrue(any("IoStore" in h for h in rep.dll_hints))

    def test_unreal_richtext_and_named_placeholders_protection_and_shaping(self):
        sample = '<Bold>Welcome</> {PlayerName}, click <span style="Highlight">Start</> <img id="Icon"/> ({0})'
        masked = mask_line(sample)
        for token in ("<Bold>", "</>", "{PlayerName}", '<span style="Highlight">', '<img id="Icon"/>', "{0}"):
            self.assertIn(token, masked.placeholders)

        translated = masked.masked.replace("Welcome", "أهلاً").replace("click", "اضغط").replace("Start", "ابدأ")
        unmasked, repairs = unmask_line(
            translated,
            masked.placeholders,
            masked.lead_ws,
            masked.trail_ws,
        )
        self.assertEqual(repairs, 0)
        self.assertEqual(verify_placeholders(masked.placeholders, unmasked), [])

        # التحقق من أن process_text يحافظ على أزواج Unreal RichText (<Bold>...</>) دون قلب الوسوم
        shaped = process_text("<Bold>مرحبا بكم</> {PlayerName}")
        self.assertTrue(shaped.startswith("<Bold>") or "{PlayerName}" in shaped)
        self.assertIn("<Bold>", shaped)
        self.assertIn("</>", shaped)
        self.assertLess(shaped.index("<Bold>"), shaped.index("</>"))

    def test_unreal_pak_end_to_end_mods_pak_font_update_and_rollback(self):
        from engines.unreal.pak_parser import (
            build_unreal_pak_blob,
            extract_pak_entry_by_path,
            parse_pak_header_and_entries,
        )
        from formats.locres_handler import build_locres_bytes, parse_locres_bytes

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "StarOdyssey-Win64-Shipping.exe")
            self._build_pe_exe(exe_path, x64=True)
            paks_dir = os.path.join(tmp, "StarOdyssey", "Content", "Paks")
            os.makedirs(paks_dir)

            locres_blob = build_locres_bytes(
                [
                    ("MainMenu", "Play", "Start Adventure"),
                    ("MainMenu", "Quit", "Exit Game"),
                    ("HUD", "Greeting", "<Bold>Hello</> {PlayerName}!"),
                    ("Sys", "Ref", "/Game/UI/MainMenu"),
                ],
                version=3,
            )
            base_pak = os.path.join(paks_dir, "pakchunk0-WindowsNoEditor.pak")
            with open(base_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "StarOdyssey/Content/Localization/Game/en/Game.locres": locres_blob,
                            "StarOdyssey/Config/DefaultEngine.ini": (
                                b"[/Script/EngineSettings.GameMapsSettings]\n"
                                b"GameDefaultMap=/Game/Maps/Main\n"
                            ),
                        },
                        mount_point="../../../",
                        version=8,
                    )
                )
            base_sha_before = compute_sha256(base_pak)

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Start Adventure", "ابدأ المغامرة")
                    .replace("Exit Game", "خروج من اللعبة")
                    .replace("Hello", "مرحباً")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "Unreal Engine")
            self.assertEqual(rep.engine.architecture, "x64")
            self.assertFalse(rep.engine.requires_arabic_shaping)
            self.assertIsNotNone(rep.injection)
            self.assertTrue(rep.injection.success)
            self.assertEqual(rep.injection.method, "unreal_mods_pak")

            # بصمة .pak الأصلية لم تتغير بايتاً واحداً
            self.assertEqual(compute_sha256(base_pak), base_sha_before)

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            font_disk = os.path.join(
                tmp, "StarOdyssey", "Content", "Localization", "ArabicFonts", "NotoKufiArabic-Regular.ttf"
            )
            ini_disk = os.path.join(tmp, "StarOdyssey", "Config", "DefaultEngine.ini")
            self.assertTrue(os.path.isfile(mod_pak))
            self.assertTrue(os.path.isfile(font_disk))
            self.assertTrue(os.path.isfile(ini_disk))
            with open(ini_disk, "r", encoding="utf-8") as f:
                ini_txt = f.read()
            self.assertIn("GameDefaultMap=/Game/Maps/Main", ini_txt)
            self.assertNotIn("ArabicFontPath", ini_txt)

            mod_info = parse_pak_header_and_entries(mod_pak)
            self.assertIsNotNone(mod_info)
            extracted = extract_pak_entry_by_path(
                mod_pak, "StarOdyssey/Content/Localization/Game/en/Game.locres"
            )
            self.assertIsNotNone(extracted)
            ar_locres = parse_locres_bytes(extracted[2])
            self.assertEqual(ar_locres.version, 3)
            self.assertEqual(ar_locres.namespaces[0].entries[0].text, "\u200e\u202bابدأ المغامرة\u202c")
            self.assertEqual(ar_locres.namespaces[0].entries[1].text, "\u200e\u202bالخروج من اللعبة\u202c")
            # عدم التشبيك (harfBuzz أصلي في UE) + تثبيت BiDi + حماية الوسوم والمتغيرات
            self.assertEqual(ar_locres.namespaces[1].entries[0].text, "\u200e\u202b<Bold>مرحباً</> {PlayerName}!\u202c")
            self.assertEqual(ar_locres.namespaces[2].entries[0].text, "/Game/UI/MainMenu")

            # اختبار update_font يحافظ على النصوص المترجمة داخل ~mods
            uf_rep = pipe.update_font(tmp)
            self.assertTrue(uf_rep.success, uf_rep.errors)
            extracted_after = extract_pak_entry_by_path(
                mod_pak, "StarOdyssey/Content/Localization/Game/en/Game.locres"
            )
            self.assertIsNotNone(extracted_after)
            self.assertEqual(
                parse_locres_bytes(extracted_after[2]).namespaces[0].entries[0].text,
                "\u200e\u202bابدأ المغامرة\u202c",
            )

            # الاسترجاع الكامل
            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(mod_pak))
            self.assertFalse(os.path.exists(font_disk))
            self.assertFalse(os.path.exists(ini_disk))
            self.assertEqual(compute_sha256(base_pak), base_sha_before)

    def test_unreal_external_locres_end_to_end_sibling_skip_and_rollback(self):
        from formats.locres_handler import build_locres_bytes, parse_locres_bytes

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "Engine", "Binaries"))
            en_dir = os.path.join(tmp, "MyGame", "Content", "Localization", "Game", "en")
            fr_dir = os.path.join(tmp, "MyGame", "Content", "Localization", "Game", "fr")
            cfg_dir = os.path.join(tmp, "MyGame", "Config")
            os.makedirs(en_dir)
            os.makedirs(fr_dir)
            os.makedirs(cfg_dir)

            en_locres = os.path.join(en_dir, "Game.locres")
            fr_locres = os.path.join(fr_dir, "Game.locres")
            with open(en_locres, "wb") as f:
                f.write(build_locres_bytes([("Menu", "NewGame", "New Game")], version=2))
            with open(fr_locres, "wb") as f:
                f.write(build_locres_bytes([("Menu", "NewGame", "Nouvelle partie")], version=2))

            ini_path = os.path.join(cfg_dir, "DefaultEngine.ini")
            with open(ini_path, "w", encoding="utf-8") as f:
                f.write("[/Script/EngineSettings.GeneralProjectSettings]\nProjectName=MyGame\n")

            en_sha_orig = compute_sha256(en_locres)
            fr_sha_orig = compute_sha256(fr_locres)
            ini_sha_orig = compute_sha256(ini_path)

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("New Game", "لعبة جديدة")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(len(rep.selected_files), 1)
            self.assertTrue(rep.selected_files[0].relative_path.endswith("en/Game.locres"))

            with open(en_locres, "rb") as f:
                self.assertEqual(
                    parse_locres_bytes(f.read()).namespaces[0].entries[0].text,
                    "\u200e\u202bلعبة جديدة\u202c",
                )
            self.assertEqual(compute_sha256(fr_locres), fr_sha_orig)

            with open(ini_path, "r", encoding="utf-8") as f:
                ini_txt = f.read()
            self.assertIn("ProjectName=MyGame", ini_txt)
            self.assertIn("[Internationalization]", ini_txt)

            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertEqual(compute_sha256(en_locres), en_sha_orig)
            self.assertEqual(compute_sha256(ini_path), ini_sha_orig)

    def test_unreal_mount_point_sig_locmeta_and_packed_json_datatables(self):
        from engines.unreal.pak_parser import (
            build_unreal_pak_blob,
            extract_pak_entry_by_path,
            parse_pak_header_and_entries,
        )
        from formats.locres_handler import LOCMETA_MAGIC, build_locres_bytes, write_fstring

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "Echoes-Win64-Shipping.exe")
            self._build_pe_exe(exe_path, x64=True)
            paks_dir = os.path.join(tmp, "Echoes", "Content", "Paks")
            os.makedirs(paks_dir)

            # ملف .locmeta يحدد en-US كثقافة أم
            locmeta_blob = (
                LOCMETA_MAGIC
                + struct.pack("<B", 1)
                + write_fstring("en-US")
                + write_fstring("en-US/Game.locres")
                + struct.pack("<I", 1)
                + write_fstring("en-US")
            )
            locres_blob = build_locres_bytes([("HUD", "Hint", "Press Jump")], version=2)
            dialogue_json = json.dumps({"intro_1": "Welcome traveler"}, ensure_ascii=False).encode("utf-8")

            # حزمة أصلية تستخدم MountPoint نسبي بالمشروع ../../../Echoes/
            base_pak = os.path.join(paks_dir, "pakchunk0-WindowsNoEditor.pak")
            with open(base_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "Content/Localization/Game/Game.locmeta": locmeta_blob,
                            "Content/Localization/Game/en-US/Game.locres": locres_blob,
                            "Content/Dialogue/en/Story.json": dialogue_json,
                            "Config/DefaultEngine.ini": b"[/Script/Engine.Engine]\nNetClientTicksPerSecond=200\n",
                        },
                        mount_point="../../../Echoes/",
                        version=8,
                    )
                )
            # وجود ملف .sig بجانب الحزمة
            with open(os.path.join(paks_dir, "pakchunk0-WindowsNoEditor.sig"), "wb") as f:
                f.write(b"\x00" * 16)

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Press Jump", "اضغط للقفز")
                    .replace("Welcome traveler", "أهلاً أيها المسافر")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertTrue(any(".sig" in h for h in rep.dll_hints))
            self.assertTrue(any("en-US" in h for h in rep.dll_hints))
            self.assertIn(".sig", rep.injection.message)

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            mod_info = parse_pak_header_and_entries(mod_pak)
            self.assertIsNotNone(mod_info)
            # التحقق من عدم مضاعفة Echoes/Echoes داخل MountPoint
            self.assertEqual(mod_info.mount_point, "../../../")
            entry_paths = [e.path for e in mod_info.entries]
            self.assertIn("Echoes/Content/Localization/Game/en-US/Game.locres", entry_paths)
            self.assertIn("Echoes/Content/Dialogue/en/Story.json", entry_paths)
            self.assertFalse(any("Echoes/Echoes" in p for p in entry_paths))

            extracted_json = extract_pak_entry_by_path(mod_pak, "Echoes/Content/Dialogue/en/Story.json")
            self.assertIsNotNone(extracted_json)
            self.assertEqual(json.loads(extracted_json[2].decode("utf-8"))["intro_1"], "\u200e\u202bأهلاً أيها المسافر\u202c")

            ini_path = os.path.join(tmp, "Echoes", "Config", "DefaultEngine.ini")
            with open(ini_path, "r", encoding="utf-8") as f:
                self.assertIn("+LocalizationPaths=", f.read())

            AutoTranslatorPipeline.rollback(tmp)

    def test_unreal_utf16_datatable_csv_and_ftext_plural_protection(self):
        # 1. حماية صيغة FText plural/gender ووسوم RPG Maker NameBox
        ue_line = "Found {Count}|plural(one=1 apple,other={Count} apples)!"
        masked_ue = mask_line(ue_line)
        self.assertEqual(masked_ue.placeholders, ["{Count}|plural(one=1 apple,other={Count} apples)"])
        unmasked_ue, rep_ue = unmask_line(
            masked_ue.masked.replace("Found", "تم العثور على"),
            masked_ue.placeholders,
            "",
            "",
        )
        self.assertEqual(rep_ue, 0)
        self.assertEqual(unmasked_ue, "تم العثور على {Count}|plural(one=1 apple,other={Count} apples)!")

        # 2. جدول Unreal DataTable CSV بترميز UTF-16-LE BOM وصف رأس ---
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "Engine", "Binaries"))
            dt_dir = os.path.join(tmp, "MyGame", "Content", "Data")
            os.makedirs(dt_dir)
            csv_path = os.path.join(dt_dir, "QuestTable.csv")
            csv_body = "---,Title,Description\r\nQ_01,First Steps,Talk to the elder\r\n"
            with open(csv_path, "wb") as f:
                f.write(csv_body.encode("utf-16"))

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("First Steps", "الخطوات الأولى")
                    .replace("Talk to the elder", "تحدث إلى الحكيم")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            with open(csv_path, "rb") as f:
                raw_out = f.read()
            # الحفاظ على UTF-16 وحفظ رأس الأعمدة ---,Title,Description بدون ترجمة
            self.assertTrue(raw_out.startswith((b"\xff\xfe", b"\xfe\xff")))
            decoded = raw_out.decode("utf-16")
            self.assertTrue(decoded.startswith("---,Title,Description"))
            self.assertIn("Q_01,\u200e\u202bالخطوات الأولى\u202c,\u200e\u202bتحدث إلى الحكيم\u202c", decoded)


class CrossEngineHardeningTests(unittest.TestCase):
    def test_rpgmaker_locale_protection_custom_css_font_and_namebox_escape(self):
        from engines.rpgmaker.scanner import is_translatable_value as rm_translatable

        # 1. مفتاح locale الجذري في System.json لا يُترجم، ووسم \n<Hero> و \c[#FF0000] يُحمى كوحدة واحدة
        self.assertFalse(rm_translatable("locale", "en"))
        self.assertFalse(rm_translatable("locale", "English"))

        rm_line = r"\n<Hero> \c[#FF0000]Watch out!"
        masked_rm = mask_line(rm_line)
        self.assertIn(r"\n<Hero>", masked_rm.placeholders)
        self.assertIn(r"\c[#FF0000]", masked_rm.placeholders)
        unmasked_rm, repairs = unmask_line(
            masked_rm.masked.replace("Watch out!", "احذر!"),
            masked_rm.placeholders,
            "",
            "",
        )
        self.assertEqual(repairs, 0)
        self.assertEqual(verify_placeholders(masked_rm.placeholders, unmasked_rm), [])

        # 2. تغطية خط مخصص في gamefont.css عبر unicode-range
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "www", "data")
            fonts_dir = os.path.join(tmp, "www", "fonts")
            os.makedirs(data_dir)
            os.makedirs(fonts_dir)
            with open(os.path.join(data_dir, "System.json"), "w", encoding="utf-8") as f:
                json.dump({"locale": "en", "gameTitle": "Fantasy Quest"}, f)
            css_path = os.path.join(fonts_dir, "gamefont.css")
            with open(css_path, "w", encoding="utf-8") as f:
                f.write("@font-face {\n  font-family: 'PixelFantasy';\n  src: url('pixel.ttf');\n}\n")

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Fantasy Quest", "مهمة الخيال")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            with open(os.path.join(data_dir, "System.json"), "r", encoding="utf-8") as f:
                sys_out = json.load(f)
            self.assertEqual(sys_out["locale"], "en")
            self.assertEqual(sys_out["gameTitle"], "مهمة الخيال")

            with open(css_path, "r", encoding="utf-8") as f:
                css_out = f.read()
            self.assertIn("font-family: 'PixelFantasy';", css_out)
            self.assertIn("unicode-range:", css_out)

    def test_backup_detects_arabic_inside_bak_and_locres_bak(self):
        from core.backup import is_file_likely_arabic
        from formats.locres_handler import build_locres_bytes

        with tempfile.TemporaryDirectory() as tmp:
            json_bak = os.path.join(tmp, "English.json.bak")
            with open(json_bak, "w", encoding="utf-8") as f:
                json.dump({"title": "مرحبا بكم في اللعبة التجريبية"}, f, ensure_ascii=False)
            self.assertTrue(is_file_likely_arabic(json_bak))

            locres_bak = os.path.join(tmp, "Game.locres.bak")
            with open(locres_bak, "wb") as f:
                f.write(build_locres_bytes([("UI", "Title", "مرحبا بكم في اللعبة")], version=2))
            self.assertTrue(is_file_likely_arabic(locres_bak))


_RPGM_JS_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const pluginPath = process.argv[2];
const variant = process.argv[3];
const draws = [];
const ctx = { console };
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(`
function Window_Base() {}
Window_Base._iconWidth = 32;
Window_Base.prototype.textWidth = function(t) { return t.length * 10; };
Window_Base.prototype.contentsWidth = function() { return 400; };
Window_Base.prototype.drawIcon = function() {};
Window_Base.prototype.processNewLine = function(ts) { ts.x = ts.left || 0; ts.y += ts.height; ts.index++; };
Window_Base.prototype.processNormalCharacter = function(ts) {
  var c = ts.text[ts.index++]; var w = this.textWidth(c);
  this.contents.drawText(c, ts.x, ts.y, w * 2, ts.height); ts.x += w;
};
Window_Base.prototype.processDrawIcon = function(i, ts) { ts.x += 36; };
function Window_Message() {}
Window_Message.prototype = Object.create(Window_Base.prototype);
Window_Message.prototype.constructor = Window_Message;
Window_Message.prototype.newPage = function(ts) { ts.x = 0; ts.y = 0; ts.left = 0; ts.height = 36; };
function Game_Interpreter() {}
Game_Interpreter.prototype.pluginCommand = function() {};
var PluginManager = { parameters: function() { return {}; } };
`, ctx);
if (variant === 'mz') {
  vm.runInContext(`
  Window_Base.prototype.flushTextState = function() {};
  Window_Message.prototype.canBreakHere = function(ts) { return true; };
  PluginManager.registerCommand = function() {};
  `, ctx);
}
vm.runInContext(fs.readFileSync(pluginPath, 'utf8'), ctx);
const out = { draws };
if (variant === 'mv') {
  const win = new ctx.Window_Message();
  win.contents = { drawText: (t, x) => draws.push([t, x]) };
  const run = (text) => {
    const ts = { text: text, index: 0 };
    win.newPage(ts);
    while (ts.index < ts.text.length) {
      const c = ts.text[ts.index];
      if (c === '\n') win.processNewLine(ts);
      else if (c === '\x1b') { ts.index += 1; while (/[A-Z]/.test(ts.text[ts.index])) ts.index++;
        if (ts.text[ts.index] === '[') ts.index = ts.text.indexOf(']', ts.index) + 1; }
      else win.processNormalCharacter(ts);
    }
  };
  run('\u0645\u0631\u062d\u0628\u0627 \u0628\u0643 \x1bC[2]Bob\x1bC[0] \u0647\u0646\u0627\nHello world');
  ctx.Game_Interpreter.prototype.pluginCommand.call({}, 'ArabicText', ['off']);
  out.disabled = ctx.AutoTranslatorArabicText.enabled === false;
} else {
  const win = new ctx.Window_Message();
  const text = '\u0645\u0631\u062d\u0628\u0627 \u0628\u0643 Hi';
  out.breaks = [];
  for (let i = 1; i < text.length; i++) out.breaks.push(win.canBreakHere({ text: text, index: i }) ? 1 : 0);
  const latin = 'Hello';
  out.latinBreaks = [];
  for (let i = 1; i < latin.length; i++) out.latinBreaks.push(win.canBreakHere({ text: latin, index: i }) ? 1 : 0);
}
process.stdout.write(JSON.stringify(out));
"""


class RpgMakerArabicDialogueFixTests(unittest.TestCase):
    def _make_mv_game(self, tmp, plugins_js_text):
        data = os.path.join(tmp, "www", "data")
        js_dir = os.path.join(tmp, "www", "js")
        os.makedirs(data)
        os.makedirs(os.path.join(js_dir, "plugins"))
        os.makedirs(os.path.join(tmp, "www", "fonts"))
        with open(os.path.join(tmp, "Game.exe"), "wb") as f:
            f.write(_make_minimal_x64_pe())
        with open(os.path.join(data, "System.json"), "w", encoding="utf-8") as f:
            json.dump({"gameTitle": "Hero Saga", "terms": {"commands": ["Fight", "Escape"]}}, f)
        plugins_js = os.path.join(js_dir, "plugins.js")
        if plugins_js_text is not None:
            with open(plugins_js, "w", encoding="utf-8") as f:
                f.write(plugins_js_text)
        return plugins_js

    @staticmethod
    def _fake_pipe(**kw):
        def fake_ep(batch_text, ep, sl, tl):
            return "\n".join("ع:" + ln for ln in batch_text.splitlines())

        return AutoTranslatorPipeline(
            translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep), **kw
        )

    def test_plugins_js_upsert_preserves_other_plugins_and_is_idempotent(self):
        from engines.rpgmaker.plugin_patch import (
            PLUGIN_NAME, build_plugin_entry, parse_plugins_js, upsert_plugin_entry,
        )

        original = (
            "// Generated by RPG Maker.\n// Do not edit this file directly.\nvar $plugins =\n[\n"
            '{"name":"Community_Basic","status":true,"description":"Basic plugin","parameters":{"cacheLimit":"20"}},\n'
            '{"name":"YEP_MessageCore","status":false,"description":"Msg \\"core\\"","parameters":{"Font Name":"GameFont"}}\n'
            "];\n"
        )
        new_text, changed = upsert_plugin_entry(original, build_plugin_entry())
        self.assertTrue(changed)
        self.assertTrue(new_text.startswith("// Generated by RPG Maker."))
        self.assertTrue(new_text.rstrip().endswith("];"))
        # الإضافات الأصلية محفوظة حرفياً
        self.assertIn('{"name":"YEP_MessageCore","status":false,"description":"Msg \\"core\\"","parameters":{"Font Name":"GameFont"}}', new_text)
        _, plugins, _ = parse_plugins_js(new_text)
        self.assertEqual([p["name"] for p in plugins], ["Community_Basic", "YEP_MessageCore", PLUGIN_NAME])

        again, changed2 = upsert_plugin_entry(new_text, build_plugin_entry())
        self.assertFalse(changed2)
        self.assertEqual(again, new_text)

        switched, changed3 = upsert_plugin_entry(new_text, build_plugin_entry(mode="line"))
        self.assertTrue(changed3)
        _, plugins3, _ = parse_plugins_js(switched)
        self.assertEqual(len(plugins3), 3)
        self.assertEqual(plugins3[2]["parameters"]["Mode"], "line")

        empty_text, _ = upsert_plugin_entry("var $plugins =\n[\n];\n", build_plugin_entry())
        self.assertEqual(len(parse_plugins_js(empty_text)[1]), 1)

        with self.assertRaises(ValueError):
            parse_plugins_js("var $plugins = [ {broken ];")
        with self.assertRaises(ValueError):
            parse_plugins_js("console.log('no plugins');")

    def test_mv_pipeline_deploys_plugin_and_rollback_restores_plugins_js(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig_plugins = (
                "var $plugins =\n[\n"
                '{"name":"Community_Basic","status":true,"description":"","parameters":{}}\n'
                "];\n"
            )
            plugins_js = self._make_mv_game(tmp, orig_plugins)
            rep = self._fake_pipe().translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            from engines.rpgmaker.plugin_patch import PLUGIN_FILENAME, is_arabic_text_plugin_registered

            plugin_file = os.path.join(tmp, "www", "js", "plugins", PLUGIN_FILENAME)
            self.assertTrue(os.path.isfile(plugin_file))
            self.assertTrue(is_arabic_text_plugin_registered(plugins_js))
            self.assertIn(plugin_file, rep.injection.output_files)

            # update_font لا يكرر تسجيل الإضافة
            uf = self._fake_pipe().update_font(tmp)
            self.assertTrue(uf.success, uf.errors)
            with open(plugins_js, "r", encoding="utf-8") as f:
                self.assertEqual(f.read().count("AutoTranslator_ArabicText"), 1)

            restored, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(plugin_file))
            with open(plugins_js, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), orig_plugins)

    def test_plugin_disabled_option_missing_and_corrupt_plugins_js(self):
        from engines.rpgmaker.plugin_patch import PLUGIN_FILENAME

        # 1. تعطيل الخيار: لا يُمس plugins.js
        with tempfile.TemporaryDirectory() as tmp:
            orig = 'var $plugins =\n[\n];\n'
            plugins_js = self._make_mv_game(tmp, orig)
            rep = self._fake_pipe(engine_options={"rpgmaker_text_fix": False}).translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            with open(plugins_js, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), orig)
            self.assertFalse(os.path.exists(os.path.join(tmp, "www", "js", "plugins", PLUGIN_FILENAME)))

        # 2. غياب plugins.js: تنبيه دون فشل
        with tempfile.TemporaryDirectory() as tmp:
            self._make_mv_game(tmp, None)
            rep = self._fake_pipe().translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertTrue(rep.injection.success)
            self.assertIn("plugins.js", rep.injection.message)

        # 3. plugins.js تالف: لا تعديل ولا ملف إضافة يتيم
        with tempfile.TemporaryDirectory() as tmp:
            corrupt = "var $plugins = [ {oops ];\n"
            plugins_js = self._make_mv_game(tmp, corrupt)
            rep = self._fake_pipe().translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            with open(plugins_js, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), corrupt)
            self.assertFalse(os.path.exists(os.path.join(tmp, "www", "js", "plugins", PLUGIN_FILENAME)))
            AutoTranslatorPipeline.rollback(tmp)
            with open(plugins_js, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), corrupt)

    @unittest.skipUnless(shutil.which("node"), "Node.js غير متوفر لمحاكاة رسم الحوار")
    def test_js_plugin_draws_arabic_words_connected_in_mv_and_mz(self):
        from engines.rpgmaker.plugin_patch import get_plugin_source_path

        with tempfile.TemporaryDirectory() as tmp:
            harness = os.path.join(tmp, "harness.js")
            with open(harness, "w", encoding="utf-8") as f:
                f.write(_RPGM_JS_HARNESS)

            def run(variant):
                proc = subprocess.run(
                    ["node", harness, get_plugin_source_path(), variant],
                    capture_output=True, text=True, encoding="utf-8", timeout=60,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                return json.loads(proc.stdout)

            mv = run("mv")
            texts = [
                t.replace("\u202a", "").replace("\u202b", "").replace("\u202c", "")
                for t, _ in mv["draws"]
            ]
            # الكلمات العربية تُرسم كاملة (لا حروف منفردة) والسطر الإنجليزي يبقى حرفاً حرفاً كالأصل
            self.assertIn("مرحبا ", texts)
            self.assertIn("بك ", texts)
            self.assertIn("Bob", texts)
            self.assertIn("هنا", [t.strip() for t in texts])
            self.assertNotIn("م", texts)
            self.assertIn("H", texts)
            self.assertIn("w", texts)
            # الاتجاه RTL: أول كلمة عربية تبدأ من يمين الصندوق (x يتناقص)
            xs = [x for t, x in mv["draws"][:3]]
            self.assertEqual(xs, sorted(xs, reverse=True))
            self.assertTrue(mv["draws"][0][0].startswith("\u202b"))
            self.assertTrue(mv["disabled"])

            mz = run("mz")
            text = "مرحبا بك Hi"
            allowed = [i + 1 for i, b in enumerate(mz["breaks"]) if b]
            # الكسر مسموح فقط عند بداية كل كلمة
            self.assertEqual(allowed, [text.index("بك"), text.index("Hi")])
            self.assertEqual(mz["latinBreaks"], [1, 1, 1, 1])


class GodotSmazAndThemeMergeTests(unittest.TestCase):
    def test_smaz_compress_decompress_and_optimized_translation_pck_pipeline(self):
        from engines.godot.pck_parser import (
            build_godot_pck_blob,
            build_godot_translation_rsrc_blob,
            extract_translation_resource_entries,
            smaz_compress,
            smaz_decompress,
        )

        # 1. ضغط وفك ضغط SMAZ قياسي + التعامل الآمن مع البيانات التالفة
        samples = [
            "Welcome to the ancient kingdom!",
            "Press [b]Space[/b] to jump, {player_name}.",
            "Loading... 100% complete! http://example.com",
            "Quick UTF-8 check: café & résumé",
        ]
        for s in samples:
            raw = s.encode("utf-8")
            comp = smaz_compress(raw)
            dec = smaz_decompress(comp, expected_size=len(raw))
            self.assertEqual(dec, raw)
        self.assertIsNone(smaz_decompress(b"\xfe"))  # 254 ناقص البايت التالي
        self.assertIsNone(smaz_decompress(b"\xff\x05abc"))  # 255 بطول أكبر من المتبقي

        # 2. مورد OptimizedTranslation مضغوط بـ SMAZ داخل .pck وترجمته بالكامل
        with tempfile.TemporaryDirectory() as tmp:
            pck_path = os.path.join(tmp, "SmazGame.pck")
            proj_txt = (
                'config_version=5\n'
                '[application]\n'
                'config/name="SmazQuest"\n'
                '[internationalization]\n'
                'locale/translations=PackedStringArray("res://translations/dialog.en.translation")\n'
            ).encode("utf-8")

            opt_smaz = build_godot_translation_rsrc_blob(
                locale="en",
                messages={
                    "K1": "The sun rises over the valley.",
                    "K2": "Talk to the elder for your quest.",
                },
                optimized=True,
                godot_version=(4, 2, 1),
                compress_smaz=True,
            )
            parsed = extract_translation_resource_entries(opt_smaz)
            self.assertIsNotNone(parsed)
            self.assertEqual(len(parsed[1]), 2)
            vals = [v for _, v in parsed[1]]
            self.assertIn("The sun rises over the valley.", vals)
            self.assertIn("Talk to the elder for your quest.", vals)

            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://project.godot": proj_txt,
                            "res://translations/dialog.en.translation": opt_smaz,
                        },
                        pack_format_version=2,
                        godot_version=(4, 2, 1),
                    )
                )

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("The sun rises over the valley.", "تشرق الشمس فوق الوادي.")
                    .replace("Talk to the elder for your quest.", "تحدث إلى الحكيم من أجل مهمتك.")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            ar_po = os.path.join(tmp, "arabic_l10n", "translations", "dialog.ar.po")
            self.assertTrue(os.path.isfile(ar_po))
            with open(ar_po, "r", encoding="utf-8") as f:
                po_txt = f.read()
            self.assertIn("تشرق الشمس فوق الوادي.", po_txt)
            self.assertIn("تحدث إلى الحكيم من أجل مهمتك.", po_txt)

    def test_godot_custom_theme_tres_merge_preserves_styles_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            themes_dir = os.path.join(tmp, "themes")
            tr_dir = os.path.join(tmp, "translations")
            os.makedirs(themes_dir)
            os.makedirs(tr_dir)

            with open(os.path.join(tmp, "project.godot"), "w", encoding="utf-8") as f:
                f.write(
                    'config_version=5\n'
                    '[application]\n'
                    'config/name="StyledThemeGame"\n'
                    '[internationalization]\n'
                    'locale/translations=PackedStringArray("res://translations/en.po")\n'
                    '[gui]\n'
                    'theme/custom="res://themes/dark.tres"\n'
                )

            orig_theme = (
                '[gd_resource type="Theme" load_steps=3 format=3]\n\n'
                '[ext_resource type="FontFile" path="res://fonts/old.ttf" id="1_old"]\n\n'
                '[sub_resource type="StyleBoxFlat" id="StyleBoxFlat_1"]\n'
                'bg_color = Color(0.1, 0.1, 0.2, 1)\n\n'
                '[resource]\n'
                'default_font = ExtResource("1_old")\n'
                'Button/colors/font_color = Color(1, 0.9, 0.2, 1)\n'
                'Button/fonts/font = ExtResource("1_old")\n'
                'Button/styles/normal = SubResource("StyleBoxFlat_1")\n'
            )
            with open(os.path.join(themes_dir, "dark.tres"), "w", encoding="utf-8") as f:
                f.write(orig_theme)

            with open(os.path.join(tr_dir, "en.po"), "w", encoding="utf-8") as f:
                f.write('msgid ""\nmsgstr ""\n"Language: en\\n"\n\nmsgid "PLAY"\nmsgstr "Play Now"\n')

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Play Now", "العب الآن")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            merged_theme_path = os.path.join(tmp, "arabic_l10n", "arabic_theme.tres")
            self.assertTrue(os.path.isfile(merged_theme_path))
            with open(merged_theme_path, "r", encoding="utf-8") as f:
                merged_txt = f.read()

            # الحفاظ على الأنماط والألوان الأصلية مع استبدال الخط الافتراضي بالخط العربي
            self.assertIn('[sub_resource type="StyleBoxFlat" id="StyleBoxFlat_1"]', merged_txt)
            self.assertIn("bg_color = Color(0.1, 0.1, 0.2, 1)", merged_txt)
            self.assertIn("Button/colors/font_color = Color(1, 0.9, 0.2, 1)", merged_txt)
            self.assertIn('Button/styles/normal = SubResource("StyleBoxFlat_1")', merged_txt)
            self.assertIn('path="res://arabic_l10n/NotoKufiArabic-Regular.ttf"', merged_txt)
            self.assertIn('default_font = ExtResource("99_ar")', merged_txt)
            self.assertIn('Button/fonts/font = ExtResource("99_ar")', merged_txt)

            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(merged_theme_path))


class UnrealIoStoreStringTableAndFontDiagTests(unittest.TestCase):
    def test_utoc_header_parsing_and_ustringtable_uasset_inspection(self):
        from engines.unreal.pak_parser import (
            build_mock_ustringtable_uasset_uexp,
            build_utoc_blob,
            inspect_uasset_bytes,
            parse_utoc_header,
        )

        with tempfile.TemporaryDirectory() as tmp:
            utoc_path = os.path.join(tmp, "pakchunk0-Windows.utoc")
            blob = build_utoc_blob(
                toc_entry_count=12,
                compression_methods=["Zlib", "Oodle"],
                directory_paths=[
                    "MyGame/Content/Localization/Game/en/Game.locres",
                    "MyGame/Content/UI/ST_MainMenu.uasset",
                    "MyGame/Content/Fonts/Roboto_FontFace.uasset",
                ],
                version=5,
                compressed=True,
                encrypted=False,
                signed=True,
                indexed=True,
            )
            with open(utoc_path, "wb") as f:
                f.write(blob)

            uinfo = parse_utoc_header(utoc_path)
            self.assertIsNotNone(uinfo)
            self.assertTrue(uinfo.valid_magic)
            self.assertTrue(uinfo.header_complete)
            self.assertEqual(uinfo.version, 5)
            self.assertEqual(uinfo.toc_entry_count, 12)
            self.assertTrue(uinfo.compressed)
            self.assertFalse(uinfo.encrypted)
            self.assertTrue(uinfo.signed)
            self.assertTrue(uinfo.indexed)
            self.assertIn("Zlib", uinfo.compression_methods)
            self.assertIn("Oodle", uinfo.compression_methods)
            self.assertTrue(any(p.endswith(".locres") for p in uinfo.detected_locres_paths))
            self.assertTrue(any("ST_MainMenu" in p for p in uinfo.detected_string_tables))
            self.assertTrue(any("Roboto" in p for p in uinfo.detected_font_assets))

        uasset_bytes, uexp_bytes = build_mock_ustringtable_uasset_uexp(
            "UI_Menu",
            [("PlayBtn", "Start Game"), ("QuitBtn", "Exit to Desktop")],
        )
        insp = inspect_uasset_bytes(uasset_bytes, uexp_bytes)
        self.assertTrue(insp.is_uasset)
        self.assertEqual(insp.asset_kind, "StringTable")
        self.assertEqual(insp.string_table_namespace, "UI_Menu")
        self.assertEqual(
            insp.string_table_entries,
            [("PlayBtn", "Start Game"), ("QuitBtn", "Exit to Desktop")],
        )

    def test_unreal_font_readiness_report_arabic_vs_latin_and_cooked_tables(self):
        from engines.unreal.pak_parser import (
            build_mock_ustringtable_uasset_uexp,
            build_unreal_pak_blob,
            build_utoc_blob,
        )

        # 1. حالة وجود خطوط لاتينية فقط + StringTable مطبوخ بدون .locres -> تحذير مربعات واضح
        with tempfile.TemporaryDirectory() as tmp:
            paks_dir = os.path.join(tmp, "SkyGame", "Content", "Paks")
            slate_fonts = os.path.join(tmp, "Engine", "Content", "Slate", "Fonts")
            os.makedirs(paks_dir)
            os.makedirs(slate_fonts)
            with open(os.path.join(slate_fonts, "Roboto-Regular.ttf"), "wb") as f:
                f.write(b"\x00\x01\x00\x00")
            with open(os.path.join(paks_dir, "pakchunk0-Windows.utoc"), "wb") as f:
                f.write(
                    build_utoc_blob(
                        toc_entry_count=4,
                        compression_methods=["Oodle"],
                        directory_paths=["SkyGame/Content/Localization/ST_Dialog.uasset"],
                    )
                )

            uasset_b, uexp_b = build_mock_ustringtable_uasset_uexp(
                "ST_Dialog", [("Hello", "Greetings traveler")]
            )
            with open(os.path.join(paks_dir, "pakchunk0-Windows.pak"), "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "SkyGame/Content/Localization/ST_Dialog.uasset": uasset_b,
                            "SkyGame/Content/Localization/ST_Dialog.uexp": uexp_b,
                        },
                        version=8,
                    )
                )

            rep = AutoTranslatorPipeline().scan(tmp)
            self.assertTrue(rep.engine.supported)
            self.assertTrue(any("UStringTable" in h for h in rep.dll_hints))
            self.assertTrue(any("تحذير مربعات محتمل" in h for h in rep.dll_hints))
            self.assertTrue(any("IoStore" in h and "4 أصل" in h for h in rep.dll_hints))

            # 2. إضافة خط عربي مدعوم إلى Slate/Fonts -> يصبح تقرير الخط العربي (جاهز)
            with open(os.path.join(slate_fonts, "NotoSansArabic-Regular.ttf"), "wb") as f:
                f.write(b"\x00\x01\x00\x00")
            rep2 = AutoTranslatorPipeline().scan(tmp)
            self.assertTrue(any("تقرير الخط العربي (جاهز)" in h for h in rep2.dll_hints))


class YamlUnityMultiFileAndCapturedTextsTests(unittest.TestCase):
    def test_yaml_handler_nested_lists_comments_quotes_utf16_and_rollback(self):
        from formats.yaml_handler import YamlFormatHandler

        yaml_text = (
            "# Main localization file\n"
            "ui:\n"
            '  play: "Start Game" # button\n'
            "  quit: 'Exit Game'\n"
            "  count: 42\n"
            "  enabled: true\n"
            "  notes: |\n"
            "    First line\n"
            "    Second line\n"
            "items:\n"
            '  - "Health Potion"\n'
            "  - id: 1\n"
            "    name: Iron Sword\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            yml_path = os.path.join(tmp, "strings.yml")
            with open(yml_path, "wb") as f:
                f.write(yaml_text.encode("utf-16"))

            handler = YamlFormatHandler()
            doc = handler.load(yml_path)
            keys = [k for _, k, _ in doc.entries]
            self.assertIn("ui.play", keys)
            self.assertIn("ui.quit", keys)
            self.assertIn("ui.notes", keys)
            self.assertIn("items.0", keys)
            self.assertIn("items.1.name", keys)
            self.assertNotIn("ui.count", keys)
            self.assertNotIn("ui.enabled", keys)

            repl = {}
            for pt, k, _ in doc.entries:
                if k == "ui.play":
                    repl[pt] = "ابدأ: اللعبة"
                elif k == "ui.quit":
                    repl[pt] = "خروج\u200e من اللعبة"
                elif k == "ui.notes":
                    repl[pt] = "السطر الأول\nالسطر الثاني"
                elif k == "items.0":
                    repl[pt] = "جرعة صحة"
                elif k == "items.1.name":
                    repl[pt] = "سيف: حديدي"

            handler.save(yml_path, doc, repl)
            with open(yml_path, "rb") as f:
                raw_out = f.read()
            self.assertTrue(raw_out.startswith((b"\xff\xfe", b"\xfe\xff")))
            decoded = raw_out.decode("utf-16")
            self.assertIn("# Main localization file", decoded)
            self.assertIn("# button", decoded)
            self.assertIn("count: 42", decoded)
            self.assertNotIn("\u200e", decoded)

            reloaded = handler.load(yml_path)
            by_k = {k: v for _, k, v in reloaded.entries}
            self.assertEqual(by_k["ui.play"], "ابدأ: اللعبة")
            self.assertEqual(by_k["ui.quit"], "خروج من اللعبة")
            self.assertEqual(by_k["ui.notes"], "السطر الأول\nالسطر الثاني")
            self.assertEqual(by_k["items.0"], "جرعة صحة")
            self.assertEqual(by_k["items.1.name"], "سيف: حديدي")

    def test_protector_preserves_literal_single_brackets_and_strips_directional_marks(self):
        # 1. [1] العادية لا تتحول إلى متغير إذا لم يكن مفقوداً
        plain = "اختر الخيار [1] أو [2]"
        unmasked_plain, rep_plain = unmask_line(plain, [], "", "")
        self.assertEqual(rep_plain, 0)
        self.assertEqual(unmasked_plain, plain)

        masked = mask_line("Player {0} chose option [1]")
        self.assertEqual(masked.placeholders, ["{0}"])
        # علامات اتجاه خفية داخل [[[0]]] تُنظف، و [1] العادية تبقى كما هي
        trans = "اللاعب [[[\u200e0\u200f]]] اختار [1] من [0]"
        # ملاحظة: [[[0]]] موجودة لذا [0] تبقى حرفية أيضاً ولا تُفسر خطأً
        out, repairs = unmask_line(trans, masked.placeholders, "", "")
        self.assertEqual(out, "اللاعب {0} اختار [1] من [0]")
        self.assertNotIn("\u200e", out)
        self.assertNotIn("\u200f", out)

    def test_unity_multifile_english_dir_selection_and_sibling_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            managed = os.path.join(tmp, "Demo_Data", "Managed")
            en_dir = os.path.join(tmp, "Demo_Data", "StreamingAssets", "Localization", "en")
            fr_dir = os.path.join(tmp, "Demo_Data", "StreamingAssets", "Localization", "fr")
            os.makedirs(managed)
            os.makedirs(en_dir)
            os.makedirs(fr_dir)
            with open(os.path.join(managed, "UnityEngine.CoreModule.dll"), "wb") as f:
                f.write(b"MZ")

            ui_en = os.path.join(en_dir, "ui.json")
            items_en = os.path.join(en_dir, "items.json")
            quests_en = os.path.join(en_dir, "quests.yaml")
            ui_fr = os.path.join(fr_dir, "ui.json")

            with open(ui_en, "w", encoding="utf-8") as f:
                json.dump({"play": "Play Game", "opt": "Options", "quit": "Exit Game"}, f)
            with open(items_en, "w", encoding="utf-8") as f:
                json.dump({"potion": "Health Potion", "sword": "Iron Sword", "shield": "Oak Shield"}, f)
            with open(quests_en, "w", encoding="utf-8") as f:
                f.write('q1: "Save the village"\nq2: "Find the lost key"\nq3: "Defeat the dragon"\n')
            with open(ui_fr, "w", encoding="utf-8") as f:
                json.dump({"play": "Jouer", "opt": "Options", "quit": "Quitter"}, f)
            fr_sha = compute_sha256(ui_fr)

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("ع:" + ln for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            sel_rels = {c.relative_path.replace("\\", "/") for c in rep.selected_files}
            self.assertEqual(len(sel_rels), 3)
            self.assertTrue(any(r.endswith("en/ui.json") for r in sel_rels))
            self.assertTrue(any(r.endswith("en/items.json") for r in sel_rels))
            self.assertTrue(any(r.endswith("en/quests.yaml") for r in sel_rels))
            self.assertFalse(any("/fr/" in r for r in sel_rels))
            self.assertEqual(compute_sha256(ui_fr), fr_sha)

            with open(quests_en, "r", encoding="utf-8") as f:
                q_txt = f.read()
            self.assertRegex(q_txt, r"[\uFE70-\uFEFF]")

            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            with open(quests_en, "r", encoding="utf-8") as f:
                self.assertIn("Save the village", f.read())

    def test_translate_captured_texts_merges_override_and_rollback(self):
        from main import main as cli_main

        with tempfile.TemporaryDirectory() as tmp:
            managed = os.path.join(tmp, "Cap_Data", "Managed")
            os.makedirs(managed)
            with open(os.path.join(managed, "UnityEngine.CoreModule.dll"), "wb") as f:
                f.write(b"MZ")

            # حالة الخطأ عند عدم وجود arabic_captured_texts.txt
            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Press Any Key", "اضغط أي مفتاح")
                    .replace("Score", "النقاط")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            missing_rep = pipe.translate_captured_texts(tmp, skip_inject=True)
            self.assertFalse(missing_rep.success)
            self.assertTrue(missing_rep.errors)

            # وجود ArabicOverride.json سابق + arabic_captured_texts.txt جديد
            override_path = os.path.join(tmp, "ArabicOverride.json")
            with open(override_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "version": 1,
                        "by_key": {"MENU_PLAY": "ابدأ"},
                        "by_source": {"Play": "ابدأ"},
                    },
                    f,
                    ensure_ascii=False,
                )
            with open(os.path.join(tmp, "arabic_captured_texts.txt"), "w", encoding="utf-8") as f:
                f.write("Press Any Key\nScore: {0}\\nLevel Up\n12345\n")

            rep = pipe.translate_captured_texts(tmp, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.stats.translatable_keys, 2)

            with open(override_path, "r", encoding="utf-8") as f:
                ov = json.load(f)
            # الحفاظ على المدخلات السابقة ودمج الملتقطة المشكّلة مع حفظ المتغير {0}
            self.assertEqual(ov["by_key"]["MENU_PLAY"], "ابدأ")
            self.assertEqual(ov["by_source"]["Play"], "ابدأ")
            self.assertIn("Press Any Key", ov["by_source"])
            self.assertRegex(ov["by_source"]["Press Any Key"], r"[\uFE70-\uFEFF]")
            self.assertIn("Score: {0}\nLevel Up", ov["by_source"])
            self.assertIn("{0}", ov["by_source"]["Score: {0}\nLevel Up"])

            # التحقق من CLI translate-captured على مجلد مفقود يُرجع 1 بأمان
            self.assertEqual(cli_main(["translate-captured", os.path.join(tmp, "missing_sub"), "--skip-inject"]), 1)

            # Rollback يسترجع ArabicOverride.json الأصلي وينظف arabic_captured_texts.txt
            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            with open(override_path, "r", encoding="utf-8") as f:
                restored_ov = json.load(f)
            self.assertNotIn("Press Any Key", restored_ov["by_source"])
            self.assertEqual(restored_ov["by_key"]["MENU_PLAY"], "ابدأ")


class UnrealPakYamlAndGodotRootResolutionTests(unittest.TestCase):
    def test_unreal_pak_handler_yaml_yml_existing_and_unsupported_extensions(self):
        from engines.unreal.pak_parser import build_unreal_pak_blob
        from formats.unreal_pak_handler import UnrealPakFormatHandler, _get_inner_text_handler
        from formats.yaml_handler import YamlFormatHandler

        self.assertEqual(_get_inner_text_handler(".yaml")[0], "yaml")
        self.assertEqual(_get_inner_text_handler(".yml")[0], "yaml")
        self.assertIsInstance(_get_inner_text_handler(".yaml")[1], YamlFormatHandler)
        self.assertIsInstance(_get_inner_text_handler(".yml")[1], YamlFormatHandler)
        self.assertEqual(_get_inner_text_handler(".csv")[0], "csv")
        self.assertEqual(_get_inner_text_handler(".tsv")[0], "csv")
        self.assertEqual(_get_inner_text_handler(".json")[0], "json")
        self.assertEqual(_get_inner_text_handler(".po")[0], "po")
        self.assertEqual(_get_inner_text_handler(".ini")[0], "ini")
        with self.assertRaises(ValueError):
            _get_inner_text_handler(".xml")

        yaml_bytes = (
            "# UI localization\n"
            "menu:\n"
            '  play: "Start Game" # main button\n'
            "  count: 3\n"
        ).encode("utf-8")
        yml_bytes = (
            "dialogue:\n"
            '  greeting: "Welcome, {Hero}!"\n'
        ).encode("utf-8")
        json_bytes = json.dumps({"title": "Echoes"}, ensure_ascii=False).encode("utf-8")
        xml_bytes = b"<strings><item id='1'>Hello</item></strings>"

        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "Engine", "Binaries"))
            paks_dir = os.path.join(tmp, "MyGame", "Content", "Paks")
            os.makedirs(paks_dir)
            pak_path = os.path.join(paks_dir, "pakchunk0-WindowsNoEditor.pak")
            with open(pak_path, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "MyGame/Content/Localization/Game/en/Menu.yaml": yaml_bytes,
                            "MyGame/Content/Dialogue/en/Intro.yml": yml_bytes,
                            "MyGame/Content/Localization/Game/en/Meta.json": json_bytes,
                            "MyGame/Content/Data/Unsupported.xml": xml_bytes,
                        },
                        mount_point="../../../",
                        version=8,
                    )
                )

            handler = UnrealPakFormatHandler()

            doc_yaml = handler.load(f"{pak_path}::MyGame/Content/Localization/Game/en/Menu.yaml")
            self.assertEqual(doc_yaml.raw_data["inner_mode"], "yaml")
            self.assertEqual([k for _, k, _ in doc_yaml.entries], ["menu.play"])
            handler.save(
                f"{pak_path}::MyGame/Content/Localization/Game/en/Menu.yaml",
                doc_yaml,
                {doc_yaml.entries[0][0]: "ابدأ اللعبة"},
            )

            doc_yml = handler.load(f"{pak_path}::MyGame/Content/Dialogue/en/Intro.yml")
            self.assertEqual(doc_yml.raw_data["inner_mode"], "yaml")
            self.assertEqual([k for _, k, _ in doc_yml.entries], ["dialogue.greeting"])
            handler.save(
                f"{pak_path}::MyGame/Content/Dialogue/en/Intro.yml",
                doc_yml,
                {doc_yml.entries[0][0]: "مرحباً {Hero}!"},
            )

            doc_json = handler.load(f"{pak_path}::MyGame/Content/Localization/Game/en/Meta.json")
            self.assertEqual(doc_json.raw_data["inner_mode"], "json")
            self.assertEqual(doc_json.entries[0][2], "Echoes")

            with self.assertRaises(ValueError):
                handler.load(f"{pak_path}::MyGame/Content/Data/Unsupported.xml")

            staged_yaml = os.path.join(
                tmp, ".arabic_translator", "unreal_staging", "files",
                "MyGame", "Content", "Localization", "Game", "en", "Menu.yaml",
            )
            staged_yml = os.path.join(
                tmp, ".arabic_translator", "unreal_staging", "files",
                "MyGame", "Content", "Dialogue", "en", "Intro.yml",
            )
            self.assertTrue(os.path.isfile(staged_yaml))
            self.assertTrue(os.path.isfile(staged_yml))
            with open(staged_yaml, "r", encoding="utf-8") as f:
                staged_yaml_txt = f.read()
            self.assertIn("# UI localization", staged_yaml_txt)
            self.assertIn("# main button", staged_yaml_txt)
            self.assertIn("count: 3", staged_yaml_txt)
            reloaded_yaml = YamlFormatHandler().load(staged_yaml)
            self.assertEqual(reloaded_yaml.entries[0][2], "ابدأ اللعبة")

            reloaded_yml = YamlFormatHandler().load(staged_yml)
            self.assertEqual(reloaded_yml.entries[0][2], "مرحباً {Hero}!")

    def test_unreal_pak_yaml_yml_end_to_end_pipeline_and_rollback(self):
        from engines.unreal.pak_parser import build_unreal_pak_blob, extract_pak_entry_by_path
        from formats.yaml_handler import YamlFormatHandler

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "YamlQuest-Win64-Shipping.exe")
            UnrealEngineTests._build_pe_exe(exe_path, x64=True)
            paks_dir = os.path.join(tmp, "YamlQuest", "Content", "Paks")
            os.makedirs(paks_dir)

            base_pak = os.path.join(paks_dir, "pakchunk0-WindowsNoEditor.pak")
            with open(base_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "YamlQuest/Content/Localization/Game/en/UI.yaml": (
                                "# Menu strings\n"
                                "ui:\n"
                                '  start: "Start Journey"\n'
                                '  quit: "Exit Game"\n'
                            ).encode("utf-8"),
                            "YamlQuest/Content/Dialogue/en/Quest.yml": (
                                "quest:\n"
                                '  intro: "Speak to the guardian, {PlayerName}."\n'
                            ).encode("utf-8"),
                            "YamlQuest/Content/Dialogue/fr/Quest.yml": (
                                "quest:\n"
                                '  intro: "Parlez au gardien."\n'
                            ).encode("utf-8"),
                        },
                        mount_point="../../../",
                        version=8,
                    )
                )
            base_sha = compute_sha256(base_pak)

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Start Journey", "ابدأ الرحلة")
                    .replace("Exit Game", "إنهاء اللعبة")
                    .replace("Speak to the guardian,", "تحدث إلى الحارس،")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(compute_sha256(base_pak), base_sha)

            sel_rels = {c.relative_path.replace("\\", "/") for c in rep.selected_files}
            self.assertTrue(any(r.endswith("en/UI.yaml") for r in sel_rels))
            self.assertTrue(any(r.endswith("en/Quest.yml") for r in sel_rels))
            self.assertFalse(any("fr/Quest.yml" in r for r in sel_rels))

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            self.assertTrue(os.path.isfile(mod_pak))

            ext_yaml = extract_pak_entry_by_path(mod_pak, "YamlQuest/Content/Localization/Game/en/UI.yaml")
            ext_yml = extract_pak_entry_by_path(mod_pak, "YamlQuest/Content/Dialogue/en/Quest.yml")
            self.assertIsNotNone(ext_yaml)
            self.assertIsNotNone(ext_yml)

            yaml_tmp = os.path.join(tmp, "_check_ui.yaml")
            yml_tmp = os.path.join(tmp, "_check_quest.yml")
            with open(yaml_tmp, "wb") as f:
                f.write(ext_yaml[2])
            with open(yml_tmp, "wb") as f:
                f.write(ext_yml[2])

            parsed_yaml = {k: v for _, k, v in YamlFormatHandler().load(yaml_tmp).entries}
            parsed_yml = {k: v for _, k, v in YamlFormatHandler().load(yml_tmp).entries}
            self.assertEqual(parsed_yaml["ui.start"], "ابدأ الرحلة")
            self.assertEqual(parsed_yaml["ui.quit"], "الخروج من اللعبة")
            self.assertEqual(parsed_yml["quest.intro"], "تحدث إلى الحارس، {PlayerName}.")

            os.remove(yaml_tmp)
            os.remove(yml_tmp)

            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(mod_pak))
            self.assertEqual(compute_sha256(base_pak), base_sha)

    def test_godot_pck_root_resolution_layouts_without_mocks(self):
        from engines.godot.pck_parser import build_godot_pck_blob
        from formats.godot_pck_handler import GodotPckFormatHandler

        po_bytes = (
            'msgid ""\n'
            'msgstr ""\n'
            '"Language: en\\n"\n\n'
            'msgid "PLAY"\n'
            'msgstr "Play Game"\n'
        ).encode("utf-8")
        pck_blob = build_godot_pck_blob(
            {"res://locale/strings.en.po": po_bytes},
            pack_format_version=2,
            godot_version=(4, 2, 1),
        )
        handler = GodotPckFormatHandler()

        with tempfile.TemporaryDirectory() as tmp:
            # 1. مشروع Godot يحتوي project.godot في الجذر وحزمة .pck داخل مجلد فرعي (كان يفشل سابقاً)
            proj_root = os.path.join(tmp, "ProjectLayout")
            exports_sub = os.path.join(proj_root, "exports")
            os.makedirs(exports_sub)
            with open(os.path.join(proj_root, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n[application]\nconfig/name="ProjLayout"\n')
            proj_pck = os.path.join(exports_sub, "ExtraPack.pck")
            with open(proj_pck, "wb") as f:
                f.write(pck_blob)

            doc = handler.load(f"{proj_pck}::res://locale/strings.en.po")
            handler.save(f"{proj_pck}::res://locale/strings.en.po", doc, {doc.entries[0][0]: "ابدأ اللعبة"})
            self.assertTrue(os.path.isfile(os.path.join(proj_root, "arabic_l10n", "locale", "strings.ar.po")))
            self.assertFalse(os.path.exists(os.path.join(exports_sub, "arabic_l10n")))

            # 2. لعبة مصدّرة: التنفيذي في الجذر وحزمة .pck مطابقة الاسم في مجلد فرعي (كان يفشل سابقاً)
            exe_root = os.path.join(tmp, "ExeAndSubPck")
            data_sub = os.path.join(exe_root, "data")
            os.makedirs(data_sub)
            with open(os.path.join(exe_root, "Adventure.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            sub_pck = os.path.join(data_sub, "Adventure.pck")
            with open(sub_pck, "wb") as f:
                f.write(pck_blob)

            doc2 = handler.load(f"{sub_pck}::res://locale/strings.en.po")
            handler.save(f"{sub_pck}::res://locale/strings.en.po", doc2, {doc2.entries[0][0]: "ابدأ اللعبة"})
            self.assertTrue(os.path.isfile(os.path.join(exe_root, "arabic_l10n", "locale", "strings.ar.po")))
            self.assertFalse(os.path.exists(os.path.join(data_sub, "arabic_l10n")))

            # 3. مجلد تصدير كامل (exe + pck معاً) داخل مجلد مشروع أب يحتوي project.godot -> يجب أن يبقى الجذر في مجلد التصدير
            parent_proj = os.path.join(tmp, "ParentWithBuild")
            build_dir = os.path.join(parent_proj, "build")
            os.makedirs(build_dir)
            with open(os.path.join(parent_proj, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n')
            with open(os.path.join(build_dir, "Exported.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            build_pck = os.path.join(build_dir, "Exported.pck")
            with open(build_pck, "wb") as f:
                f.write(pck_blob)

            doc3 = handler.load(f"{build_pck}::res://locale/strings.en.po")
            handler.save(f"{build_pck}::res://locale/strings.en.po", doc3, {doc3.entries[0][0]: "ابدأ اللعبة"})
            self.assertTrue(os.path.isfile(os.path.join(build_dir, "arabic_l10n", "locale", "strings.ar.po")))
            self.assertFalse(os.path.exists(os.path.join(parent_proj, "arabic_l10n")))

            # 4. تنفيذي غير ذي صلة في مجلد أب لا يجذب حزمة مستقلة باسم مختلف
            shared_parent = os.path.join(tmp, "SharedGamesDir")
            mod_dir = os.path.join(shared_parent, "StandaloneMod")
            os.makedirs(mod_dir)
            with open(os.path.join(shared_parent, "OtherGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            solo_pck = os.path.join(mod_dir, "CustomPack.pck")
            with open(solo_pck, "wb") as f:
                f.write(pck_blob)

            doc4 = handler.load(f"{solo_pck}::res://locale/strings.en.po")
            handler.save(f"{solo_pck}::res://locale/strings.en.po", doc4, {doc4.entries[0][0]: "ابدأ اللعبة"})
            self.assertTrue(os.path.isfile(os.path.join(mod_dir, "arabic_l10n", "locale", "strings.ar.po")))
            self.assertFalse(os.path.exists(os.path.join(shared_parent, "arabic_l10n")))

    def test_godot_pipeline_end_to_end_split_exe_and_nested_pck_layout(self):
        from engines.godot.pck_parser import build_godot_pck_blob, parse_pck_header_and_entries

        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = os.path.join(tmp, "bin")
            packs_dir = os.path.join(tmp, "packs")
            os.makedirs(bin_dir)
            os.makedirs(packs_dir)

            with open(os.path.join(bin_dir, "Launcher.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())

            pck_path = os.path.join(packs_dir, "data0.pck")
            proj_txt = (
                'config_version=5\n'
                '[application]\n'
                'config/name="SplitLayoutGame"\n'
                '[internationalization]\n'
                'locale/translations=PackedStringArray("res://translations/ui.en.po")\n'
            ).encode("utf-8")
            po_bytes = (
                'msgid ""\n'
                'msgstr ""\n'
                '"Content-Type: text/plain; charset=UTF-8\\n"\n'
                '"Language: en\\n"\n\n'
                'msgid "MENU_START"\n'
                'msgstr "Start Adventure"\n'
            ).encode("utf-8")
            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://project.godot": proj_txt,
                            "res://translations/ui.en.po": po_bytes,
                        },
                        pack_format_version=2,
                        godot_version=(4, 2, 1),
                    )
                )
            orig_pck_sha = compute_sha256(pck_path)

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Start Adventure", "ابدأ المغامرة")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "Godot 4")
            self.assertEqual(rep.engine.architecture, "x64")
            self.assertEqual(rep.engine.game_dir, os.path.abspath(tmp))

            # المخرجات في جذر اللعبة (tmp) وليس داخل packs/
            out_po = os.path.join(tmp, "arabic_l10n", "translations", "ui.ar.po")
            override_cfg = os.path.join(tmp, "override.cfg")
            patch_pck = os.path.join(tmp, "arabic_l10n", "arabic_patch.pck")
            self.assertTrue(os.path.isfile(out_po))
            self.assertTrue(os.path.isfile(override_cfg))
            self.assertTrue(os.path.isfile(patch_pck))
            self.assertFalse(os.path.exists(os.path.join(packs_dir, "arabic_l10n")))
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

            with open(out_po, "r", encoding="utf-8") as f:
                self.assertIn("ابدأ المغامرة", f.read())
            with open(override_cfg, "r", encoding="utf-8") as f:
                cfg_txt = f.read()
            self.assertIn("res://arabic_l10n/translations/ui.ar.po", cfg_txt)
            patch_info = parse_pck_header_and_entries(patch_pck)
            self.assertIsNotNone(patch_info)
            self.assertTrue(any(e.res_path == "res://arabic_l10n/translations/ui.ar.po" for e in patch_info.entries))

            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(out_po))
            self.assertFalse(os.path.exists(override_cfg))
            self.assertFalse(os.path.exists(patch_pck))
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

    def test_godot_root_precedence_and_nested_container_discovery(self):
        from engines.godot.detector import GodotDetector, find_godot_containers
        from engines.godot.pck_parser import build_godot_pck_blob, build_godot_translation_rsrc_blob
        from formats.godot_pck_handler import GodotPckFormatHandler

        po_bytes = (
            'msgid ""\n'
            'msgstr ""\n'
            '"Language: en\\n"\n\n'
            'msgid "HELLO"\n'
            'msgstr "Hello World"\n'
        ).encode("utf-8")
        pck_v2 = build_godot_pck_blob(
            {"res://locale/strings.en.po": po_bytes},
            pack_format_version=2,
            godot_version=(4, 2, 1),
        )
        handler = GodotPckFormatHandler()

        with tempfile.TemporaryDirectory() as tmp:
            # 1. .arabic_translator في المجلد الأب لا يتجاوز بناءً مصدّراً مكتفياً بذاته في build/
            parent_proj = os.path.join(tmp, "ParentWithState")
            build_dir = os.path.join(parent_proj, "build")
            os.makedirs(os.path.join(parent_proj, ".arabic_translator"))
            os.makedirs(build_dir)
            with open(os.path.join(build_dir, "Exported.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            build_pck = os.path.join(build_dir, "Exported.pck")
            with open(build_pck, "wb") as f:
                f.write(pck_v2)

            doc1 = handler.load(f"{build_pck}::res://locale/strings.en.po")
            handler.save(f"{build_pck}::res://locale/strings.en.po", doc1, {doc1.entries[0][0]: "مرحباً"})
            self.assertTrue(os.path.isfile(os.path.join(build_dir, "arabic_l10n", "locale", "strings.ar.po")))
            self.assertFalse(os.path.exists(os.path.join(parent_proj, "arabic_l10n")))

            # 2. .arabic_translator في مجلد أب بعيد لا يتجاوز مشروع project.godot أقرب
            outer_state = os.path.join(tmp, "OuterWithState")
            nested_proj = os.path.join(outer_state, "MyProj")
            nested_packs = os.path.join(nested_proj, "packs")
            os.makedirs(os.path.join(outer_state, ".arabic_translator"))
            os.makedirs(nested_packs)
            with open(os.path.join(nested_proj, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n[application]\nconfig/name="NestedProj"\n')
            nested_proj_pck = os.path.join(nested_packs, "Extra.pck")
            with open(nested_proj_pck, "wb") as f:
                f.write(pck_v2)

            doc2 = handler.load(f"{nested_proj_pck}::res://locale/strings.en.po")
            handler.save(f"{nested_proj_pck}::res://locale/strings.en.po", doc2, {doc2.entries[0][0]: "مرحباً"})
            self.assertTrue(os.path.isfile(os.path.join(nested_proj, "arabic_l10n", "locale", "strings.ar.po")))
            self.assertFalse(os.path.exists(os.path.join(outer_state, "arabic_l10n")))

            # 3. override.cfg في الأب مقابل مجلد التنفيذي: وجود التنفيذي في bin/ يثبت الجذر في bin/
            parent_cfg = os.path.join(tmp, "ParentOverrideVsExe")
            exe_sub = os.path.join(parent_cfg, "bin")
            os.makedirs(exe_sub)
            with open(os.path.join(parent_cfg, "override.cfg"), "w", encoding="utf-8") as f:
                f.write("[display]\n")
            with open(os.path.join(exe_sub, "Game.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            exe_pck = os.path.join(exe_sub, "Game.pck")
            with open(exe_pck, "wb") as f:
                f.write(pck_v2)

            doc3 = handler.load(f"{exe_pck}::res://locale/strings.en.po")
            handler.save(f"{exe_pck}::res://locale/strings.en.po", doc3, {doc3.entries[0][0]: "مرحباً"})
            self.assertTrue(os.path.isfile(os.path.join(exe_sub, "arabic_l10n", "locale", "strings.ar.po")))
            self.assertFalse(os.path.exists(os.path.join(parent_cfg, "arabic_l10n")))

            # 4. تصدير Godot 4 متداخل داخل مشروع مصدر Godot 3 لا يتجاوز إصدار المشروع ولا يكرر الترجمات ولا يحقن arabic_patch.pck
            src_proj = os.path.join(tmp, "Godot3SourceWithExport")
            src_tr = os.path.join(src_proj, "translations")
            src_exp = os.path.join(src_proj, "exports")
            os.makedirs(src_tr)
            os.makedirs(src_exp)
            with open(os.path.join(src_proj, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=4\n[application]\nconfig/name="SrcG3"\n')
            with open(os.path.join(src_tr, "en.po"), "wb") as f:
                f.write(po_bytes)
            compiled_trans = build_godot_translation_rsrc_blob(
                locale="en",
                messages={"HELLO": "Hello World"},
                optimized=False,
                godot_version=(4, 2, 1),
            )
            with open(os.path.join(src_exp, "WinExport.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(src_exp, "WinExport.pck"), "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {"res://.godot/imported/en.translation": compiled_trans},
                        pack_format_version=2,
                        godot_version=(4, 2, 1),
                    )
                )

            pcks_found, exes_found, proj_found = find_godot_containers(src_proj)
            self.assertEqual(pcks_found, [])
            self.assertEqual(exes_found, [])
            self.assertEqual(proj_found, os.path.join(src_proj, "project.godot"))

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Hello World", "مرحباً بالعالم")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(src_proj)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "Godot 3")
            self.assertEqual(len(rep.selected_files), 1)
            self.assertEqual(rep.selected_files[0].format_name, "po")
            self.assertFalse(os.path.exists(os.path.join(src_proj, "arabic_l10n", "arabic_patch.pck")))
            AutoTranslatorPipeline.rollback(src_proj)

            # 5. مجلد أب يغلف مجلد لعبة مستقلة (exe+pck أو exe مدمج أو project.godot أو pck منفرد) لا يُكتشف كلعبة Godot
            def _write_bytes(path: str, data: bytes) -> None:
                with open(path, "wb") as f:
                    f.write(data)

            def _write_text(path: str, text: str) -> None:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)

            detector = GodotDetector()
            for case_name, files_spec in (
                ("WrapperExePck", [("G.exe", _make_minimal_x64_pe()), ("G.pck", pck_v2)]),
                (
                    "WrapperEmbeddedExe",
                    [
                        (
                            "Embedded.exe",
                            build_godot_pck_blob(
                                {"res://locale/strings.en.po": po_bytes},
                                pack_format_version=2,
                                godot_version=(4, 2, 1),
                                embedded_exe_prefix=_make_minimal_x64_pe(),
                            ),
                        )
                    ],
                ),
                ("WrapperNestedProj", [("project.godot", "config_version=5\n"), ("data.pck", pck_v2)]),
                ("WrapperSoloPck", [("Solo.pck", pck_v2)]),
            ):
                wrapper = os.path.join(tmp, case_name)
                sub_game = os.path.join(wrapper, "NestedGame")
                os.makedirs(sub_game)
                for fname, payload in files_spec:
                    fpath = os.path.join(sub_game, fname)
                    if isinstance(payload, bytes):
                        _write_bytes(fpath, payload)
                    else:
                        _write_text(fpath, payload)
                info = detector.detect(wrapper)
                self.assertFalse(info.supported, f"{case_name} should not detect wrapper dir as Godot game")


def _build_minimal_dotnet_pe_with_us(us_strings: list) -> bytes:
    """بناء ملف .NET PE DLL صالح يحتوي مجرى #US للاختبارات الآلية."""
    us_buf = bytearray(b"\x00")
    for s in us_strings:
        raw = s.encode("utf-16-le")
        blen = len(raw) + 1
        if blen < 0x80:
            us_buf.append(blen)
        else:
            us_buf.extend(struct.pack(">H", 0x8000 | blen))
        us_buf.extend(raw)
        us_buf.append(0x00)
    while len(us_buf) % 4 != 0:
        us_buf.append(0)

    ver_bytes = b"v4.0"
    stream_hdr = struct.pack("<II", 20 + 4 + 12, len(us_buf)) + b"#US\x00"
    # streams_hdr at meta_off + 20: flags(2) + num_streams(2) + stream_hdr(12) = 16
    s_off = 20 + 4 + 12
    stream_hdr = struct.pack("<II", s_off, len(us_buf)) + b"#US\x00"
    meta_hdr = (
        b"BSJB"
        + b"\x00" * 8
        + struct.pack("<I", len(ver_bytes))
        + ver_bytes
        + struct.pack("<HH", 0, 1)
        + stream_hdr
        + bytes(us_buf)
    )

    total_size = 0x250 + len(meta_hdr) + 64
    buf = bytearray(total_size)
    buf[0:2] = b"MZ"
    pe_off = 0x80
    struct.pack_into("<I", buf, 0x3C, pe_off)
    buf[pe_off : pe_off + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_off + 6, 1)  # num_sections
    opt_hdr_size = 0xE0
    struct.pack_into("<H", buf, pe_off + 20, opt_hdr_size)
    opt_off = pe_off + 24
    struct.pack_into("<H", buf, opt_off, 0x10B)  # PE32
    clr_dir_off = opt_off + 96 + 14 * 8
    struct.pack_into("<II", buf, clr_dir_off, 0x2000, 72)

    sec_table_off = opt_off + opt_hdr_size
    struct.pack_into("<IIII", buf, sec_table_off + 8, 0x2000, 0x2000, 0x2000, 0x200)

    # CLR header at 0x200 (RVA 0x2000) -> meta_rva at +8 = 0x2050 (file 0x250)
    struct.pack_into("<II", buf, 0x200 + 8, 0x2050, len(meta_hdr))
    buf[0x250 : 0x250 + len(meta_hdr)] = meta_hdr
    return bytes(buf)


def _build_addressables_catalog_json(
    internal_ids: list,
    resource_types: list,
    entries_spec: list,
    buckets_spec: list,
) -> dict:
    """بناء بنية catalog.json بصيغة Addressables القياسية مع m_EntryDataString وm_BucketDataString."""
    entry_buf = bytearray(struct.pack("<I", len(entries_spec)))
    for row in entries_spec:
        entry_buf.extend(struct.pack("<7i", *row))

    bucket_buf = bytearray(struct.pack("<I", len(buckets_spec)))
    for data_off, e_indices in buckets_spec:
        bucket_buf.extend(struct.pack("<ii", data_off, len(e_indices)))
        for e_idx in e_indices:
            bucket_buf.extend(struct.pack("<i", e_idx))

    return {
        "m_LocatorId": "AddressablesMainContentCatalog",
        "m_InternalIds": internal_ids,
        "m_resourceTypes": [
            {"m_AssemblyName": "UnityEngine.CoreModule", "m_ClassName": cls_name}
            for cls_name in resource_types
        ],
        "m_EntryDataString": base64.b64encode(bytes(entry_buf)).decode("ascii"),
        "m_BucketDataString": base64.b64encode(bytes(bucket_buf)).decode("ascii"),
    }


class UnitySmartDeepScanAndIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_assets_extraction_cache()

    def test_serialized_file_index_v22_v17_monobehaviour_textmesh_and_media_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. SerializedFile v22 يحتوي TextAsset (49) + ScriptableObject dialogue (114) + TextMesh (102)
            ta_payload = _pack_aligned_string("MenuStrings") + _pack_aligned_string(
                json.dumps({"play": "Start Game", "opt": "Graphics Options", "quit": "Exit to Desktop"})
            )
            mb_so_payload = (
                struct.pack("<iq", 0, 0)  # m_GameObject (ScriptableObject: pathID=0)
                + struct.pack("<i", 1)
                + struct.pack("<iq", 0, 99)  # m_Script
                + _pack_aligned_string("ElderDialogue")
                + _pack_aligned_string("Welcome to the ancient citadel.")
                + _pack_aligned_string("Please bring me the silver key.")
                + _pack_aligned_string("The northern gate opens at dawn.")
            )
            tm_payload = struct.pack("<iq", 0, 42) + _pack_aligned_string("Press Space to Begin")
            blob_v22 = build_unity_serialized_file_blob(
                [
                    (101, 49, ta_payload),
                    (102, 114, mb_so_payload),
                    (103, 102, tm_payload),
                    (104, 28, b"\xFF\x00" * 64),  # Texture2D
                ],
                unity_version="2022.3.15f1",
                version=22,
            )
            path_v22 = os.path.join(tmp, "resources_v22.assets")
            with open(path_v22, "wb") as f:
                f.write(blob_v22)

            self.assertEqual(extract_unity_version_from_file(path_v22), "2022.3.15f1")
            sf_idx = parse_serialized_file_index_from_file(path_v22)
            self.assertIsNotNone(sf_idx)
            self.assertEqual(sf_idx.version, 22)
            self.assertEqual(len(sf_idx.objects), 4)

            blocks_v22 = extract_assets_localization_blocks(path_v22)
            kinds_v22 = {b.block_kind for b in blocks_v22}
            self.assertIn("TextAsset:json", kinds_v22)
            self.assertIn("MonoBehaviour:dialogue", kinds_v22)
            self.assertIn("SceneText:binary", kinds_v22)
            all_vals = {v for b in blocks_v22 for _, _, v in b.entries}
            self.assertIn("Welcome to the ancient citadel.", all_vals)
            self.assertIn("Press Space to Begin", all_vals)
            self.assertIn("Start Game", all_vals)

            # 2. SerializedFile v17 (ترويسة 20 بايت)
            blob_v17 = build_unity_serialized_file_blob(
                [(201, 114, mb_so_payload), (202, 28, b"\x00" * 32)],
                unity_version="2019.4.40f1",
                version=17,
            )
            path_v17 = os.path.join(tmp, "shared_v17.assets")
            with open(path_v17, "wb") as f:
                f.write(blob_v17)

            self.assertEqual(extract_unity_version_from_file(path_v17), "2019.4.40f1")
            blocks_v17 = extract_assets_localization_blocks(path_v17)
            self.assertTrue(any(b.block_kind == "MonoBehaviour:dialogue" for b in blocks_v17))

            # 3. ملف وسائط فقط (Texture2D / AudioClip / Mesh) يحتوي بايتات مضللة: يتم تخطيه من الفهرس فوراً
            decoy_media_payload = (
                b"\x00" * 16
                + _pack_aligned_string("This looks like a real English sentence inside texture metadata!")
                + _pack_aligned_string("Another decoy sentence inside audio metadata!")
                + _pack_aligned_string("Third decoy sentence inside mesh metadata!")
            )
            media_blob = build_unity_serialized_file_blob(
                [
                    (301, 28, decoy_media_payload),
                    (302, 83, decoy_media_payload),
                    (303, 43, decoy_media_payload),
                ],
                unity_version="2022.3.15f1",
                version=22,
            )
            media_path = os.path.join(tmp, "media_only.assets")
            with open(media_path, "wb") as f:
                f.write(media_blob)
            self.assertEqual(extract_assets_localization_blocks(media_path), [])

    def test_addressables_catalog_decoding_priority_and_pure_media_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "CatalogGame")
            data_dir = os.path.join(unity_dir, "MyGame_Data")
            managed = os.path.join(data_dir, "Managed")
            aa_dir = os.path.join(data_dir, "StreamingAssets", "aa")
            aa_win = os.path.join(aa_dir, "StandaloneWindows64")
            os.makedirs(managed)
            os.makedirs(aa_win)
            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            cat_dict = _build_addressables_catalog_json(
                internal_ids=[
                    "{Runtime}/StandaloneWindows64/loc_en.bundle",
                    "{Runtime}/StandaloneWindows64/textures_only.bundle",
                    "Assets/Loc/UI_English.asset",
                    "Assets/Art/Hero.png",
                    "Assets/Audio/Bgm.wav",
                ],
                resource_types=[
                    "UnityEngine.ResourceManagement.ResourceProviders.IAssetBundleResource",
                    "UnityEngine.Localization.Tables.StringTable",
                    "UnityEngine.Texture2D",
                    "UnityEngine.AudioClip",
                ],
                entries_spec=[
                    (0, 0, -1, 0, 0, 0, 0),
                    (1, 0, -1, 0, 0, 1, 0),
                    (2, 1, 0, 1, 0, 2, 1),
                    (3, 1, 1, 2, 0, 3, 2),
                    (4, 1, 1, 3, 0, 4, 3),
                ],
                buckets_spec=[
                    (0, [0]),
                    (4, [1]),
                ],
            )
            with open(os.path.join(aa_dir, "catalog.json"), "w", encoding="utf-8") as f:
                json.dump(cat_dict, f)

            loc_bundle = os.path.join(aa_win, "loc_en.bundle")
            tex_bundle = os.path.join(aa_win, "textures_only.bundle")
            unmapped_bundle = os.path.join(aa_win, "unmapped_extra.bundle")

            loc_blob = build_unity_localization_string_table_blob(
                "UI_English",
                [(1, "New Game"), (2, "Options"), (3, "Return to Main Menu")],
            )
            extra_blob = build_unity_text_asset_blob(
                "ExtraText",
                json.dumps({"tip1": "Explore the dungeon", "tip2": "Find the hidden chest", "tip3": "Defeat the boss"}),
            )
            with open(loc_bundle, "wb") as f:
                f.write(build_unityfs_bundle_blob([("CAB-loc", b"\x00\x00\x00\x00" + loc_blob)]))
            # يحتوي textures_only.bundle على نصوص مضللة، لكن catalog يثبت أنه وسائط فقط فيُتخطى تماماً
            with open(tex_bundle, "wb") as f:
                f.write(build_unityfs_bundle_blob([("CAB-tex", b"\x00\x00\x00\x00" + extra_blob)]))
            with open(unmapped_bundle, "wb") as f:
                f.write(build_unityfs_bundle_blob([("CAB-ext", b"\x00\x00\x00\x00" + extra_blob)]))

            eng = UnityDetector().detect(unity_dir)
            cat_info = parse_addressables_catalog(eng)
            self.assertIn("loc_en.bundle", cat_info.priority_bundles)
            self.assertIn("textures_only.bundle", cat_info.skip_bundles)
            self.assertNotIn("unmapped_extra.bundle", cat_info.skip_bundles)

            cands, _ = UnityLanguageScanner().scan(eng, deep_scan=True)
            cand_names = {os.path.basename(c.relative_path) for c in cands}
            self.assertIn("loc_en.bundle", cand_names)
            self.assertIn("unmapped_extra.bundle", cand_names)
            self.assertNotIn("textures_only.bundle", cand_names)
            self.assertEqual(os.path.basename(cands[0].relative_path), "loc_en.bundle")

    def test_multi_asset_level_merging_and_sibling_bundle_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "MultiAssetGame")
            data_dir = os.path.join(unity_dir, "MyGame_Data")
            managed = os.path.join(data_dir, "Managed")
            aa_win = os.path.join(data_dir, "StreamingAssets", "aa", "StandaloneWindows64")
            os.makedirs(managed)
            os.makedirs(aa_win)
            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            res_path = os.path.join(data_dir, "resources.assets")
            lvl1_path = os.path.join(data_dir, "level1")
            lvl2_path = os.path.join(data_dir, "level2")
            loc_en_path = os.path.join(aa_win, "loc_en.bundle")
            loc_fr_path = os.path.join(aa_win, "loc_fr.bundle")

            with open(res_path, "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [
                            (
                                1,
                                49,
                                _pack_aligned_string("English")
                                + _pack_aligned_string(
                                    json.dumps(
                                        {
                                            "play": "New Game",
                                            "opt": "Options",
                                            "quit": "Quit",
                                        }
                                    )
                                ),
                            )
                        ]
                    )
                )
            with open(lvl1_path, "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [
                            (
                                2,
                                114,
                                struct.pack("<iq", 0, 0)
                                + struct.pack("<i", 1)
                                + struct.pack("<iq", 0, 10)
                                + _pack_aligned_string("Level1Dlg")
                                + _pack_aligned_string("Enter the forest of shadows.")
                                + _pack_aligned_string("Watch out for hidden traps.")
                                + _pack_aligned_string("Find the ancient lantern."),
                            )
                        ]
                    )
                )
            with open(lvl2_path, "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [
                            (
                                3,
                                114,
                                struct.pack("<iq", 0, 0)
                                + struct.pack("<i", 1)
                                + struct.pack("<iq", 0, 11)
                                + _pack_aligned_string("Level2Dlg")
                                + _pack_aligned_string("Cross the frozen bridge now.")
                                + _pack_aligned_string("Speak with the mountain guardian.")
                                + _pack_aligned_string("Claim the crown of ice."),
                            )
                        ]
                    )
                )
            en_table = build_unity_localization_string_table_blob(
                "EN_Bundle", [(10, "Continue"), (11, "Audio Settings"), (12, "Back")]
            )
            fr_table = build_unity_localization_string_table_blob(
                "FR_Bundle", [(10, "Continuer"), (11, "Options Audio"), (12, "Retour")]
            )
            with open(loc_en_path, "wb") as f:
                f.write(build_unityfs_bundle_blob([("CAB-en", b"\x00\x00\x00\x00" + en_table)]))
            with open(loc_fr_path, "wb") as f:
                f.write(build_unityfs_bundle_blob([("CAB-fr", b"\x00\x00\x00\x00" + fr_table)]))

            self.assertTrue(is_sibling_lang_asset("MyGame_Data/StreamingAssets/aa/StandaloneWindows64/loc_fr.bundle"))
            self.assertFalse(is_sibling_lang_asset("MyGame_Data/StreamingAssets/aa/StandaloneWindows64/loc_en.bundle"))

            orig_hashes = {p: compute_sha256(p) for p in (res_path, lvl1_path, lvl2_path, loc_en_path, loc_fr_path)}

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("عربي:" + ln for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(unity_dir, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)

            selected_names = {os.path.basename(c.relative_path) for c in rep.selected_files}
            self.assertEqual(selected_names, {"resources.assets", "level1", "level2", "loc_en.bundle"})
            self.assertNotIn("loc_fr.bundle", selected_names)

            override_path = os.path.join(unity_dir, "ArabicOverride.json")
            self.assertTrue(os.path.isfile(override_path))
            with open(override_path, "r", encoding="utf-8") as f:
                ov = json.load(f)
            self.assertIn("New Game", ov["by_source"])
            self.assertIn("Enter the forest of shadows.", ov["by_source"])
            self.assertIn("Cross the frozen bridge now.", ov["by_source"])
            self.assertIn("Audio Settings", ov["by_source"])
            self.assertNotIn("Continuer", ov["by_source"])
            self.assertGreaterEqual(len(ov.get("source_assets", [])), 4)

            for p, h in orig_hashes.items():
                self.assertEqual(compute_sha256(p), h)

            _, warnings = AutoTranslatorPipeline.rollback(unity_dir)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(override_path))

    def test_deep_scan_default_vs_fast_scan_and_duplicate_suppression(self):
        with tempfile.TemporaryDirectory() as tmp:
            def _make_mixed_game(name: str, same_content: bool) -> tuple:
                gdir = os.path.join(tmp, name)
                data_dir = os.path.join(gdir, "MyGame_Data")
                managed = os.path.join(data_dir, "Managed")
                loc_dir = os.path.join(data_dir, "StreamingAssets", "Localization")
                os.makedirs(managed)
                os.makedirs(loc_dir)
                with open(os.path.join(gdir, "MyGame.exe"), "wb") as f:
                    f.write(_make_minimal_x64_pe())
                with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                    f.write(b"MZ")

                ext_payload = {
                    "play": "New Game",
                    "cont": "Continue",
                    "opt": "Options",
                    "audio": "Audio Settings",
                    "quit": "Quit",
                }
                en_json = os.path.join(loc_dir, "English.json")
                with open(en_json, "w", encoding="utf-8") as f:
                    json.dump(ext_payload, f)

                if same_content:
                    asset_payload = ext_payload
                    asset_name = "resources.assets"
                else:
                    asset_payload = {
                        "lvl_title": "Chapter One: Awakening",
                        "lvl_hint": "Press Tab to open map",
                        "lvl_npc": "Welcome to the harbor",
                        "lvl_exit": "Return to Main Menu",
                    }
                    asset_name = "level1"

                asset_path = os.path.join(data_dir, asset_name)
                with open(asset_path, "wb") as f:
                    f.write(
                        build_unity_serialized_file_blob(
                            [
                                (
                                    10,
                                    49,
                                    _pack_aligned_string("SceneExtra")
                                    + _pack_aligned_string(json.dumps(asset_payload)),
                                )
                            ]
                        )
                    )
                return gdir, en_json, asset_path

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("ع:" + ln for ln in batch_text.splitlines())

            # 1. لعبة مختلطة (ملف خارجي + level1 مختلف): الافتراضي (deep_scan=True) يعرّب الاثنين
            mixed_dir, mixed_json, _ = _make_mixed_game("MixedDeep", same_content=False)
            pipe_deep = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep_deep = pipe_deep.translate(mixed_dir, skip_inject=True)
            self.assertTrue(rep_deep.success, rep_deep.errors)
            sel_deep = {os.path.basename(c.relative_path) for c in rep_deep.selected_files}
            self.assertEqual(sel_deep, {"English.json", "level1"})
            self.assertTrue(os.path.isfile(os.path.join(mixed_dir, "ArabicOverride.json")))
            self.assertTrue(os.path.isfile(mixed_json + ".bak"))
            AutoTranslatorPipeline.rollback(mixed_dir)
            self.assertFalse(os.path.exists(os.path.join(mixed_dir, "ArabicOverride.json")))

            # 2. نفس اللعبة المختلطة مع تعطيل الفحص العميق (deep_scan=False): يتوقف عند English.json
            pipe_fast = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                engine_options={"deep_scan": False},
            )
            rep_fast = pipe_fast.translate(mixed_dir, skip_inject=True)
            self.assertTrue(rep_fast.success, rep_fast.errors)
            sel_fast = {os.path.basename(c.relative_path) for c in rep_fast.selected_files}
            self.assertEqual(sel_fast, {"English.json"})
            self.assertFalse(os.path.exists(os.path.join(mixed_dir, "ArabicOverride.json")))

            # 3. لعبة محتوى مكرر (English.json + resources.assets بنفس النصوص): deep_scan يتجاهل النسخة المكررة
            dup_dir, _, _ = _make_mixed_game("DupGame", same_content=True)
            rep_dup = pipe_deep.translate(dup_dir, skip_inject=True)
            self.assertTrue(rep_dup.success, rep_dup.errors)
            self.assertEqual([os.path.basename(c.relative_path) for c in rep_dup.selected_files], ["English.json"])
            self.assertFalse(os.path.exists(os.path.join(dup_dir, "ArabicOverride.json")))

    def test_code_strings_fallback_deep_scan_and_noise_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "CodeOnlyUnity")
            managed = os.path.join(gdir, "MyGame_Data", "Managed")
            os.makedirs(managed)
            with open(os.path.join(gdir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())

            dll_bytes = _build_minimal_dotnet_pe_with_us(
                [
                    "New Game",
                    "Continue",
                    "Options",
                    "Audio Settings",
                    "Press Space to jump",
                    "Return to Main Menu",
                    "NullReferenceException",
                    "Failed to load texture",
                    "UnityEngine.UI.Button",
                    "ui_panel_01",
                    "Error: missing audio clip",
                ]
            )
            asm_path = os.path.join(managed, "Assembly-CSharp.dll")
            with open(asm_path, "wb") as f:
                f.write(dll_bytes)
            asm_sha = compute_sha256(asm_path)

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("ع:" + ln for ln in batch_text.splitlines())

            pipe_fast = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                engine_options={"deep_scan": False},
            )
            rep_fast = pipe_fast.scan(gdir)
            self.assertFalse(rep_fast.success)

            pipe_deep = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
            )
            rep = pipe_deep.translate(gdir, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.selected_file.format_name, "unity_code")
            self.assertEqual(compute_sha256(asm_path), asm_sha)

            override_path = os.path.join(gdir, "ArabicOverride.json")
            self.assertTrue(os.path.isfile(override_path))
            with open(override_path, "r", encoding="utf-8") as f:
                ov = json.load(f)
            self.assertIn("Press Space to jump", ov["by_source"])
            self.assertIn("Audio Settings", ov["by_source"])
            self.assertNotIn("NullReferenceException", ov["by_source"])
            self.assertNotIn("Failed to load texture", ov["by_source"])
            self.assertNotIn("UnityEngine.UI.Button", ov["by_source"])

            _, warnings = AutoTranslatorPipeline.rollback(gdir)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(override_path))
            self.assertEqual(compute_sha256(asm_path), asm_sha)

    def test_inventory_gui_deep_scan_toggle_and_cli_fast_scan(self):
        from main import main as cli_main
        from ui.gui import TranslatorGUI

        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "InventoryAndControlsGame")
            data_dir = os.path.join(gdir, "MyGame_Data")
            managed = os.path.join(data_dir, "Managed")
            loc_dir = os.path.join(data_dir, "StreamingAssets", "Localization")
            aa_dir = os.path.join(data_dir, "StreamingAssets", "aa")
            os.makedirs(managed)
            os.makedirs(loc_dir)
            os.makedirs(aa_dir)

            with open(os.path.join(gdir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(gdir, "EasyAntiCheat_EOS.dll"), "wb") as f:
                f.write(b"MZ")
            for dll in ("Assembly-CSharp.dll", "Unity.Localization.dll", "I2.Localization.dll", "YarnSpinner.dll"):
                with open(os.path.join(managed, dll), "wb") as f:
                    f.write(b"MZ")
            with open(os.path.join(aa_dir, "catalog.json"), "w", encoding="utf-8") as f:
                json.dump({"m_LocatorId": "Catalog", "m_InternalIds": []}, f)
            with open(os.path.join(data_dir, "globalgamemanagers"), "wb") as f:
                f.write(build_unity_serialized_file_blob([(1, 1, b"\x00" * 16)], unity_version="6000.0.12f1", version=22))
            with open(os.path.join(loc_dir, "English.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "play": "New Game",
                        "cont": "Continue",
                        "opt": "Options",
                        "audio": "Audio Settings",
                        "quit": "Quit",
                    },
                    f,
                )
            with open(os.path.join(data_dir, "level1"), "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [
                            (
                                2,
                                49,
                                _pack_aligned_string("SceneStrings")
                                + _pack_aligned_string(
                                    json.dumps(
                                        {
                                            "chapter": "Chapter One",
                                            "hint": "Press Tab for inventory",
                                            "gate": "Unlock the stone door",
                                        }
                                    )
                                ),
                            )
                        ],
                        unity_version="6000.0.12f1",
                        version=22,
                    )
                )

            pipe = AutoTranslatorPipeline()
            rep = pipe.scan(gdir)
            self.assertTrue(rep.success)
            self.assertEqual(rep.engine.unity_version, "6000.0.12f1")
            self.assertEqual(
                set(rep.engine.localization_systems),
                {"Unity.Localization", "I2.Localization", "Addressables", "YarnSpinner"},
            )
            self.assertTrue(any("EasyAntiCheat" in w for w in rep.warnings))
            self.assertEqual({os.path.basename(c.relative_path) for c in rep.selected_files}, {"English.json", "level1"})

            # التحقق من CLI --fast-scan
            rc = cli_main(["scan", gdir, "--fast-scan"])
            self.assertEqual(rc, 0)

            # التحقق من الواجهة الرسومية: الافتراضي True ويمكن إلغاء تحديده
            try:
                root = tk.Tk()
            except tk.TclError as exc:
                self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")
            root.withdraw()
            try:
                app = TranslatorGUI(root=root, initial_game_dir="", pipeline=pipe)
                self.assertTrue(app.deep_scan_var.get())
                scan_deep = app.run_scan(gdir)
                self.assertEqual(
                    {os.path.basename(c.relative_path) for c in scan_deep.selected_files},
                    {"English.json", "level1"},
                )

                app.deep_scan_var.set(False)
                scan_fast = app.run_scan(gdir)
                self.assertEqual(
                    [os.path.basename(c.relative_path) for c in scan_fast.selected_files],
                    ["English.json"],
                )
            finally:
                root.destroy()


class PowerLossAndTransactionalSafetyTests(unittest.TestCase):
    def test_wal_per_batch_durability_and_truncated_tail_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_file = os.path.join(tmp, "translation_cache.json")
            # كتابة نسخة أولية صالحة ثم نسخة ثانية لتوليد .prev سليم مع بقاء .wal.jsonl مبتور الطرف
            GoogleBatchTranslator._save_cache_atomic(cache_file, {"Line 1": "ترجمة:Line 1"})
            GoogleBatchTranslator._save_cache_atomic(cache_file, {"Line 1": "ترجمة:Line 1"})

            batch_calls = []

            def failing_caller(batch_text, ep, sl, tl):
                lines = batch_text.splitlines()
                batch_calls.append(lines)
                if len(batch_calls) >= 3:
                    raise RuntimeError("Simulated sudden outage on batch 3")
                return "\n".join(f"ترجمة:{ln}" for ln in lines)

            tr = GoogleBatchTranslator(
                max_chars=5000,
                max_lines=2,
                inter_batch_delay=0.0,
                endpoint_caller=failing_caller,
            )
            all_lines = [f"Line {i}" for i in range(1, 9)]
            with patch("translators.google_batch.time.sleep"):
                with self.assertRaises(RuntimeError):
                    tr.translate_lines(all_lines, cache_path=cache_file)

            # محاكاة تلف الملف الرئيسي أثناء الدمج ووجود سطر مبتور في ذيل WAL
            with open(cache_file, "w", encoding="utf-8") as f:
                f.write("{CORRUPT_POWER_CUT")
            wal_path = cache_file + ".wal.jsonl"
            self.assertTrue(os.path.isfile(wal_path))
            with open(wal_path, "a", encoding="utf-8") as f:
                f.write('[["Line 6", "تر')  # سطر مبتور بدون نهاية JSON

            recovered = GoogleBatchTranslator._load_cache(cache_file)
            for i in range(1, 6):
                self.assertEqual(recovered[f"Line {i}"], f"ترجمة:Line {i}")
            self.assertNotIn("Line 6", recovered)

            # استكمال التشغيل: يترجم الأسطر المتبقية فقط (6، 7، 8)
            resumed_calls = []

            def clean_caller(batch_text, ep, sl, tl):
                lines = batch_text.splitlines()
                resumed_calls.append(lines)
                return "\n".join(f"ترجمة:{ln}" for ln in lines)

            tr2 = GoogleBatchTranslator(
                max_chars=5000,
                max_lines=2,
                inter_batch_delay=0.0,
                endpoint_caller=clean_caller,
            )
            final_map, sent_batches, cached_count = tr2.translate_lines(
                all_lines, cache_path=cache_file
            )
            self.assertEqual(cached_count, 5)
            self.assertEqual(sent_batches, 2)
            self.assertEqual(resumed_calls, [["Line 6", "Line 7"], ["Line 8"]])
            self.assertEqual(len(final_map), 8)
            self.assertFalse(os.path.exists(wal_path))

    def test_zero_touch_phase1_crash_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "ZeroTouchGame")
            managed = os.path.join(gdir, "MyGame_Data", "Managed")
            en_dir = os.path.join(gdir, "MyGame_Data", "StreamingAssets", "Localization", "en")
            os.makedirs(managed)
            os.makedirs(en_dir)
            exe_path = os.path.join(gdir, "MyGame.exe")
            dll_path = os.path.join(managed, "Assembly-CSharp.dll")
            ui_json = os.path.join(en_dir, "ui.json")
            items_json = os.path.join(en_dir, "items.json")

            with open(exe_path, "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(dll_path, "wb") as f:
                f.write(b"MZ")
            with open(ui_json, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "play": "New Game",
                        "cont": "Continue",
                        "opt": "Options",
                        "quit": "Quit",
                    },
                    f,
                )
            with open(items_json, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "sword": "Iron Sword",
                        "shield": "Oak Shield",
                        "potion": "Health Potion",
                        "key": "Silver Key",
                    },
                    f,
                )

            orig_hashes = {p: compute_sha256(p) for p in (exe_path, dll_path, ui_json, items_json)}

            calls = []

            def crash_on_second_batch(batch_text, ep, sl, tl):
                lines = batch_text.splitlines()
                calls.append(lines)
                if len(calls) >= 2:
                    raise RuntimeError("Power cut during translation")
                return "\n".join("ع:" + ln for ln in lines)

            pipe1 = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    max_chars=5000,
                    max_lines=3,
                    inter_batch_delay=0.0,
                    endpoint_caller=crash_on_second_batch,
                ),
                use_glossary=False,
            )
            with patch("translators.google_batch.time.sleep"):
                rep1 = pipe1.translate(gdir, skip_inject=False)
            self.assertFalse(rep1.success)

            # التحقق الصارم: ولا ملف لعبة تأثر أو أُنشئ له .bak أو حُقن DLL
            for p, h in orig_hashes.items():
                self.assertEqual(compute_sha256(p), h)
            self.assertFalse(os.path.exists(ui_json + ".bak"))
            self.assertFalse(os.path.exists(items_json + ".bak"))
            self.assertFalse(os.path.exists(os.path.join(gdir, "winhttp.dll")))
            self.assertFalse(BackupManager.get_backup_summary(gdir)["has_backup"])

            summary = TransactionJournal.get_interrupted_session_summary(gdir)
            self.assertTrue(summary["has_interrupted"])
            self.assertTrue(summary["game_untouched"])
            self.assertFalse(summary["needs_recovery"])
            self.assertEqual(summary["completed_lines"], 3)
            self.assertEqual(summary["total_unique_lines"], 8)

            # الاستئناف بعد عودة الكهرباء: يكمل من الكاش ويطبق بنجاح
            pipe2 = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    max_chars=5000,
                    max_lines=3,
                    inter_batch_delay=0.0,
                    endpoint_caller=lambda bt, ep, s, t: "\n".join(
                        "ع:" + ln for ln in bt.splitlines()
                    ),
                ),
                use_glossary=False,
            )
            rep2 = pipe2.translate(gdir, skip_inject=True)
            self.assertTrue(rep2.success, rep2.errors)
            self.assertEqual(rep2.stats.cached_lines, 3)
            self.assertFalse(TransactionJournal.get_interrupted_session_summary(gdir)["has_interrupted"])
            self.assertFalse(os.path.isdir(TransactionJournal.get_staging_dir(gdir)))

            with open(ui_json, "r", encoding="utf-8") as f:
                self.assertRegex(json.load(f)["play"], r"[\uFE70-\uFEFF]")
            with open(items_json, "r", encoding="utf-8") as f:
                self.assertRegex(json.load(f)["sword"], r"[\uFE70-\uFEFF]")

            _, warnings = AutoTranslatorPipeline.rollback(gdir)
            self.assertEqual(warnings, [])
            for p, h in orig_hashes.items():
                self.assertEqual(compute_sha256(p), h)

    def test_zero_touch_phase2_staging_failure_leaves_game_untouched(self):
        from formats.json_handler import JsonFormatHandler

        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "StagingFailGame")
            managed = os.path.join(gdir, "MyGame_Data", "Managed")
            en_dir = os.path.join(gdir, "MyGame_Data", "StreamingAssets", "Localization", "en")
            os.makedirs(managed)
            os.makedirs(en_dir)
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            f1 = os.path.join(en_dir, "a_ui.json")
            f2 = os.path.join(en_dir, "b_items.json")
            with open(f1, "w", encoding="utf-8") as f:
                json.dump({"play": "New Game", "opt": "Options", "quit": "Quit"}, f)
            with open(f2, "w", encoding="utf-8") as f:
                json.dump({"sword": "Iron Sword", "shield": "Oak Shield", "potion": "Health Potion"}, f)

            h1 = compute_sha256(f1)
            h2 = compute_sha256(f2)

            orig_save = JsonFormatHandler.save
            save_calls = []

            def fail_second_stage(self_h, path, doc, replacements):
                save_calls.append(path)
                if len(save_calls) == 2:
                    raise OSError("Simulated disk failure during staging")
                return orig_save(self_h, path, doc, replacements)

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    inter_batch_delay=0.0,
                    endpoint_caller=lambda bt, ep, s, t: "\n".join(
                        "ع:" + ln for ln in bt.splitlines()
                    ),
                ),
                use_glossary=False,
            )
            with patch.object(JsonFormatHandler, "save", fail_second_stage):
                rep1 = pipe.translate(gdir, skip_inject=True)

            self.assertFalse(rep1.success)
            # كلا الملفين الأصليين سليمان 100% ولم يُنشأ .bak واحد
            self.assertEqual(compute_sha256(f1), h1)
            self.assertEqual(compute_sha256(f2), h2)
            self.assertFalse(os.path.exists(f1 + ".bak"))
            self.assertFalse(os.path.exists(f2 + ".bak"))
            self.assertFalse(os.path.isdir(TransactionJournal.get_staging_dir(gdir)))

            # إعادة التشغيل بدون خلل تستفيد من الكاش (0 دفعات مرسلة)
            rep2 = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep2.success, rep2.errors)
            self.assertEqual(rep2.stats.batches_sent, 0)
            self.assertEqual(rep2.stats.cached_lines, 6)

    def test_auto_recovery_from_interrupted_phase3_commit_and_cli_recover(self):
        from main import main as cli_main

        def _setup_interrupted_commit_game(base_dir: str):
            managed = os.path.join(base_dir, "MyGame_Data", "Managed")
            en_dir = os.path.join(base_dir, "MyGame_Data", "StreamingAssets", "Localization", "en")
            os.makedirs(managed)
            os.makedirs(en_dir)
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            f1 = os.path.join(en_dir, "a_ui.json")
            f2 = os.path.join(en_dir, "b_items.json")
            with open(f1, "w", encoding="utf-8") as f:
                json.dump({"play": "New Game", "opt": "Options", "quit": "Quit"}, f)
            with open(f2, "w", encoding="utf-8") as f:
                json.dump({"sword": "Iron Sword", "shield": "Oak Shield", "potion": "Health Potion"}, f)

            h1 = compute_sha256(f1)
            h2 = compute_sha256(f2)

            # محاكاة انقطاع الكهرباء في منتصف المرحلة 3: نُسخ f1 احتياطياً ثم كُتب عليه جزئياً، ووُجد ملف .tmp و winhttp.dll
            BackupManager.backup_file(base_dir, f1)
            with open(f1, "w", encoding="utf-8") as f:
                json.dump({"play": "ترجمة جزئية", "opt": "خيارات", "quit": "خروج"}, f)
            stray_tmp = f2 + ".arabic_commit.tmp"
            with open(stray_tmp, "w", encoding="utf-8") as f:
                f.write("half written")
            winhttp = os.path.join(base_dir, "winhttp.dll")
            BackupManager.register_created_file(base_dir, winhttp)
            with open(winhttp, "wb") as f:
                f.write(b"MZ_DOORSTOP")

            cache_path = os.path.join(BackupManager.get_state_dir(base_dir), "translation_cache.json")
            GoogleBatchTranslator._save_cache_atomic(
                cache_path,
                {
                    "New Game": "لعبة جديدة",
                    "Options": "خيارات",
                    "Quit": "خروج",
                    "Iron Sword": "سيف حديدي",
                    "Oak Shield": "درع بلوط",
                    "Health Potion": "جرعة صحة",
                },
            )
            TransactionJournal.save_session(
                base_dir,
                {
                    "status": "committing",
                    "total_unique_lines": 6,
                    "completed_lines": 6,
                },
            )
            return f1, f2, h1, h2, stray_tmp, winhttp, cache_path

        with tempfile.TemporaryDirectory() as tmp:
            # 1. التحقق من CLI recover
            g1 = os.path.join(tmp, "RecoverCliGame")
            f1, f2, h1, h2, stray1, win1, cache1 = _setup_interrupted_commit_game(g1)
            self.assertTrue(TransactionJournal.get_interrupted_session_summary(g1)["needs_recovery"])

            rc = cli_main(["recover", g1])
            self.assertEqual(rc, 0)
            self.assertEqual(compute_sha256(f1), h1)
            self.assertEqual(compute_sha256(f2), h2)
            self.assertFalse(os.path.exists(stray1))
            self.assertFalse(os.path.exists(win1))
            self.assertFalse(BackupManager.get_backup_summary(g1)["has_backup"])
            self.assertTrue(os.path.isfile(cache1))  # الكاش محفوظ للاستكمال الفوري
            self.assertFalse(TransactionJournal.get_interrupted_session_summary(g1)["has_interrupted"])

            # 2. التحقق من الاستعادة التلقائية قبل البدء في pipe.translate() مع استهلاك الكاش المحفوظ
            g2 = os.path.join(tmp, "AutoPreflightGame")
            gf1, gf2, gh1, gh2, stray2, win2, _ = _setup_interrupted_commit_game(g2)

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    inter_batch_delay=0.0,
                    endpoint_caller=lambda bt, ep, s, t: self.fail("Should not call remote translator when cache is intact"),
                ),
                use_glossary=False,
            )
            rep = pipe.translate(g2, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            self.assertFalse(os.path.exists(stray2))
            self.assertFalse(os.path.exists(win2))
            self.assertEqual(rep.stats.batches_sent, 0)
            self.assertEqual(rep.stats.cached_lines, 6)
            self.assertTrue(any("انقطاع" in w for w in rep.warnings))
            with open(gf1, "r", encoding="utf-8") as f:
                self.assertRegex(json.load(f)["play"], r"[\uFE70-\uFEFF]")
                # فحص بعد rollback للتأكد من بقاء النسخة الأصلية النظيفة
            AutoTranslatorPipeline.rollback(g2)
            self.assertEqual(compute_sha256(gf1), gh1)
            self.assertEqual(compute_sha256(gf2), gh2)

    def test_gui_safe_pause_button_and_interrupted_resume_prompt(self):
        from ui.gui import TranslatorGUI

        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "GuiPauseGame")
            managed = os.path.join(gdir, "MyGame_Data", "Managed")
            loc_dir = os.path.join(gdir, "MyGame_Data", "StreamingAssets", "Localization")
            os.makedirs(managed)
            os.makedirs(loc_dir)
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")
            en_json = os.path.join(loc_dir, "English.json")
            with open(en_json, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "k1": "New Game",
                        "k2": "Continue",
                        "k3": "Options",
                        "k4": "Audio Settings",
                        "k5": "Save Game",
                        "k6": "Quit",
                    },
                    f,
                )
            orig_sha = compute_sha256(en_json)

            cancel_ev = threading.Event()

            def pause_after_first_batch(bt, ep, s, t):
                cancel_ev.set()
                return "\n".join("ع:" + ln for ln in bt.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    max_chars=5000,
                    max_lines=2,
                    inter_batch_delay=0.0,
                    endpoint_caller=pause_after_first_batch,
                ),
                use_glossary=False,
            )
            rep_paused = pipe.translate(gdir, skip_inject=True, cancel_event=cancel_ev)
            self.assertFalse(rep_paused.success)
            self.assertTrue(rep_paused.interrupted)
            self.assertEqual(compute_sha256(en_json), orig_sha)
            self.assertFalse(os.path.exists(en_json + ".bak"))

            try:
                root = tk.Tk()
            except tk.TclError as exc:
                self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")
            root.withdraw()
            try:
                app = TranslatorGUI(root=root, initial_game_dir="", pipeline=pipe)
                app.run_scan(gdir)
                self.assertIn("لم تُمس", app.backup_label_var.get())
                self.assertIn("2/6", app.backup_label_var.get())

                app._is_busy = True
                app.on_pause_click()
                self.assertTrue(app._cancel_event.is_set())
                app._is_busy = False

                with patch("ui.gui.messagebox.askyesno", return_value=False) as mock_ask:
                    prompted = app.prompt_interrupted_session_if_present(gdir)
                    self.assertTrue(prompted)
                    self.assertTrue(mock_ask.called)
            finally:
                root.destroy()


class UguiAndScannerHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_assets_extraction_cache()

    def test_ugui_text_extraction_single_word_multiline_and_single_entry_scene(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. SerializedFile v17 (Unity 2018) مع كلمات مفردة ونص متعدد الأسطر وكائن Image مضلل
            cull_sig = b"UnityEngine.UI.MaskableGraphic+CullStateChangedEvent, UnityEngine.UI, Version=1.0.0.0, Culture=neutral, PublicKeyToken=null"
            decoy_image_payload = (
                struct.pack("<iq", 0, 10)
                + struct.pack("<I", 1)
                + struct.pack("<iq", 1, 200)
                + _pack_aligned_string("")
                + struct.pack("<iq4fII", 0, 0, 1.0, 1.0, 1.0, 1.0, 1, 0)
                + _pack_aligned_string(cull_sig.decode("ascii"))
                + b"\x00" * 40
            )
            multiline_ctrl = "CONTROLLER\nLeft Joystick to move\nRight Joystick to look\nA to barrel roll"
            v17_objs = [
                (78, 114, build_unity_ugui_text_blob("Play", sf_version=17)),
                (79, 114, build_unity_ugui_text_blob("Quit", sf_version=17)),
                (80, 114, build_unity_ugui_text_blob("Controls", sf_version=17)),
                (81, 114, build_unity_ugui_text_blob("Back", sf_version=17)),
                (82, 114, build_unity_ugui_text_blob("EverLight", sf_version=17)),
                (85, 114, build_unity_ugui_text_blob(multiline_ctrl, sf_version=17)),
                (88, 114, decoy_image_payload),
            ]
            self.assertIsNone(_extract_ugui_text_from_monobehaviour(decoy_image_payload, sf_version=17))
            self.assertEqual(
                _extract_ugui_text_from_monobehaviour(v17_objs[5][2], sf_version=17),
                multiline_ctrl,
            )

            lvl0_path = os.path.join(tmp, "level0")
            with open(lvl0_path, "wb") as f:
                f.write(build_unity_serialized_file_blob(v17_objs, unity_version="2018.1.0f2", version=17))
            blocks_v17 = extract_assets_localization_blocks(lvl0_path)
            self.assertEqual(len(blocks_v17), 1)
            self.assertEqual(blocks_v17[0].block_kind, "UGUI:Text")
            vals_v17 = [v for _, _, v in blocks_v17[0].entries]
            self.assertEqual(vals_v17, ["Play", "Quit", "Controls", "Back", "EverLight", multiline_ctrl])

            # 2. مشهد بنص واحد فقط (level1)
            lvl1_path = os.path.join(tmp, "level1")
            with open(lvl1_path, "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [(979, 114, build_unity_ugui_text_blob("Space or A to Skip", sf_version=17))],
                        unity_version="2018.1.0f2",
                        version=17,
                    )
                )
            blocks_lvl1 = extract_assets_localization_blocks(lvl1_path)
            self.assertEqual(len(blocks_lvl1), 1)
            self.assertEqual(blocks_lvl1[0].block_kind, "UGUI:Text")
            self.assertEqual([v for _, _, v in blocks_lvl1[0].entries], ["Space or A to Skip"])

            # 3. Unity 2020+ (بدون m_TypeName) على SerializedFile v22
            v22_path = os.path.join(tmp, "level_v22")
            v22_objs = [
                (10, 114, build_unity_ugui_text_blob("New Game", sf_version=22, include_cull_type_name=False)),
                (
                    11,
                    114,
                    build_unity_ugui_text_blob(
                        "Press Space\nto Continue", sf_version=22, include_cull_type_name=False
                    ),
                ),
            ]
            with open(v22_path, "wb") as f:
                f.write(build_unity_serialized_file_blob(v22_objs, unity_version="2021.3.20f1", version=22))
            blocks_v22 = extract_assets_localization_blocks(v22_path)
            self.assertEqual(len(blocks_v22), 1)
            self.assertEqual(blocks_v22[0].block_kind, "UGUI:Text")
            self.assertEqual([v for _, _, v in blocks_v22[0].entries], ["New Game", "Press Space\nto Continue"])

            # 4. extract_scene_ui_texts_from_bytes تقبل الأسطر المتعددة للترويسات الموثّقة وترفض غير الموثّقة
            tmp_blob = (
                struct.pack("<7I", 0, 0, 0, 0, 0, 1, 0)
                + _pack_aligned_string("Line One\nLine Two")
                + struct.pack("<II", 0, 1)
            )
            ugui_blob = build_unity_ugui_text_blob("KEYBOARD\nWASD to move", sf_version=17)
            unverified_blob = (
                b"\x00" * 32
                + _pack_aligned_string("Unverified Line One\nUnverified Line Two")
                + b"\x00" * 16
            )
            extracted_raw = [
                v for _, v in extract_scene_ui_texts_from_bytes(tmp_blob + ugui_blob + unverified_blob)
            ]
            self.assertIn("Line One\nLine Two", extracted_raw)
            self.assertIn("KEYBOARD\nWASD to move", extracted_raw)
            self.assertNotIn("Unverified Line One\nUnverified Line Two", extracted_raw)

    def test_ugui_level_selection_primary_and_complementary_with_external(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. المسار الأساسي: لعبة UGUI خالصة بمشاهد متعددة (منها مشاهد بنص واحد وكلمة مفردة) + Assembly-CSharp.dll
            gdir = os.path.join(tmp, "UguiOnlyGame")
            data_dir = os.path.join(gdir, "MyGame_Data")
            managed = os.path.join(data_dir, "Managed")
            os.makedirs(managed)
            with open(os.path.join(gdir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(
                    _build_minimal_dotnet_pe_with_us(
                        [
                            "Setting camera movement to freefrom movement",
                            "New Game",
                            "Continue",
                            "Options",
                            "Audio Settings",
                            "Press Space to jump",
                        ]
                    )
                )

            kb_multi = "KEYBOARD\nWASD to move\nMouse to look\nSpace to barrel roll"
            level_specs = {
                "level0": ["Play", "Quit", "Controls", "Back", "EverLight", kb_multi],
                "level1": ["Space or A to Skip"],
                "level2": ["Press B to Continue"],
                "level3": ["Paused", "Options", "Main Menu", "Set Sensitivity", "Invert Y Axis"],
                "level4": ["Skip"],
            }
            orig_hashes = {}
            for lvl_name, texts in level_specs.items():
                lvl_path = os.path.join(data_dir, lvl_name)
                objs = [
                    (100 + idx, 114, build_unity_ugui_text_blob(txt, sf_version=17))
                    for idx, txt in enumerate(texts)
                ]
                with open(lvl_path, "wb") as f:
                    f.write(build_unity_serialized_file_blob(objs, unity_version="2018.1.0f2", version=17))
                orig_hashes[lvl_path] = compute_sha256(lvl_path)

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join("ع:" + ln for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            selected_names = {os.path.basename(c.relative_path) for c in rep.selected_files}
            self.assertEqual(selected_names, {"level0", "level1", "level2", "level3", "level4"})
            self.assertTrue(all(c.format_name == "unity_assets" for c in rep.selected_files))
            self.assertFalse(any(c.format_name == "unity_code" for c in rep.selected_files))

            override_path = os.path.join(gdir, "ArabicOverride.json")
            self.assertTrue(os.path.isfile(override_path))
            with open(override_path, "r", encoding="utf-8") as f:
                ov = json.load(f)
            self.assertIn("Play", ov["by_source"])
            self.assertIn("Space or A to Skip", ov["by_source"])
            self.assertIn("Skip", ov["by_source"])
            self.assertIn(kb_multi, ov["by_source"])
            self.assertIn("Paused", ov["by_source"])
            for p, h in orig_hashes.items():
                self.assertEqual(compute_sha256(p), h)

            _, rb_warns = AutoTranslatorPipeline.rollback(gdir)
            self.assertEqual(rb_warns, [])
            self.assertFalse(os.path.exists(override_path))

            # 2. المسار التكميلي مع ملف خارجي + مشهد TextMesh بنص واحد
            gdir2 = os.path.join(tmp, "MixedUguiExternalGame")
            data2 = os.path.join(gdir2, "MyGame_Data")
            managed2 = os.path.join(data2, "Managed")
            loc2 = os.path.join(data2, "StreamingAssets", "Localization")
            os.makedirs(managed2)
            os.makedirs(loc2)
            with open(os.path.join(gdir2, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed2, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")
            with open(os.path.join(loc2, "English.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "play": "New Game",
                        "cont": "Continue",
                        "opt": "Options",
                        "audio": "Audio Settings",
                        "quit": "Quit",
                    },
                    f,
                )
            with open(os.path.join(data2, "level1"), "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [(201, 114, build_unity_ugui_text_blob("Space or A to Skip", sf_version=17))],
                        unity_version="2018.1.0f2",
                        version=17,
                    )
                )
            with open(os.path.join(data2, "level2"), "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [(202, 114, build_unity_ugui_text_blob("New Game", sf_version=17))],
                        unity_version="2018.1.0f2",
                        version=17,
                    )
                )
            tm_payload = struct.pack("<iq", 0, 42) + _pack_aligned_string("Press Space")
            with open(os.path.join(data2, "level5"), "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [(205, 102, tm_payload)],
                        unity_version="2018.1.0f2",
                        version=22,
                    )
                )

            rep2 = pipe.scan(gdir2)
            self.assertTrue(rep2.success)
            sel2 = {os.path.basename(c.relative_path) for c in rep2.selected_files}
            self.assertEqual(sel2, {"English.json", "level1", "level5"})
            self.assertNotIn("level2", sel2)

    def test_unity_code_noise_filtering_blocks_shaders_bindings_and_sdk_warnings(self):
        noisy_strings = [
            "Hidden/Post FX/Bloom",
            "Hidden/Post FX/Uber Shader",
            "Sprites/Default",
            "joystick button 0",
            "joystick button 7",
            "Controller_Mouse X",
            "FOVKick camera is null, please supply the camera to the constructor",
            "This script need an Image with a readbale Texture2D to work.",
            " not found in the FMOD project.",
            "There is already a virtual axis named ",
            "Shader not found ({0})",
            "Attempting to remove a RenderTexture that was not allocated: {0}",
        ]
        clean_strings = [
            "New Game",
            "Options",
            "Audio Settings",
            "Press Space to jump",
        ]
        for s in noisy_strings:
            self.assertFalse(_is_clean_code_ui_string(s), f"Should reject noisy string: {s!r}")
        for s in clean_strings:
            self.assertTrue(_is_clean_code_ui_string(s), f"Should accept UI string: {s!r}")

        with tempfile.TemporaryDirectory() as tmp:
            dll_path = os.path.join(tmp, "Assembly-CSharp.dll")
            with open(dll_path, "wb") as f:
                f.write(_build_minimal_dotnet_pe_with_us(noisy_strings + clean_strings))
            extracted = extract_code_ui_strings_from_file(dll_path)
            self.assertEqual(extracted, clean_strings)

    def test_arabic_captured_texts_and_logs_excluded_from_rescan(self):
        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "RescanGame")
            data_dir = os.path.join(gdir, "MyGame_Data")
            managed = os.path.join(data_dir, "Managed")
            os.makedirs(managed)
            with open(os.path.join(gdir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")
            with open(os.path.join(data_dir, "level0"), "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [
                            (1, 114, build_unity_ugui_text_blob("Play", sf_version=17)),
                            (2, 114, build_unity_ugui_text_blob("Quit", sf_version=17)),
                            (3, 114, build_unity_ugui_text_blob("Controls", sf_version=17)),
                        ],
                        unity_version="2018.1.0f2",
                        version=17,
                    )
                )

            cap_path = os.path.join(gdir, "arabic_captured_texts.txt")
            font_log = os.path.join(gdir, "arabic_font_log.txt")
            tr_log = os.path.join(gdir, "arabic_translator_log.txt")
            sample_body = "\n".join(
                ["New Game", "Continue", "Options", "Settings", "Controls", "Play", "Quit"]
            )
            for p in (cap_path, font_log, tr_log):
                with open(p, "w", encoding="utf-8") as f:
                    f.write(sample_body)

            eng = UnityDetector().detect(gdir)
            cands, _ = UnityLanguageScanner().scan(eng, deep_scan=True)
            cand_names = {os.path.basename(c.relative_path).lower() for c in cands}
            self.assertNotIn("arabic_captured_texts.txt", cand_names)
            self.assertNotIn("arabic_font_log.txt", cand_names)
            self.assertNotIn("arabic_translator_log.txt", cand_names)
            self.assertIn("level0", cand_names)

            direct_cap = score_candidate_file(cap_path, gdir, [], set())
            self.assertTrue(direct_cap is None or direct_cap.score < 20)


class MonoScriptTmpAndDiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_assets_extraction_cache()

    def test_monoscript_externals_resolution_and_engine_blocklist(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. بناء globalgamemanagers.assets يحتوي MonoScripts (ClassID 115)
            ggm_path = os.path.join(tmp, "globalgamemanagers.assets")
            ggm_objs = [
                (434, 115, build_unity_monoscript_blob("Text", "UnityEngine.UI", "UnityEngine.UI.dll", sf_version=22)),
                (1186, 115, build_unity_monoscript_blob("TextMeshProUGUI", "TMPro", "Unity.TextMeshPro.dll", sf_version=22)),
                (2001, 115, build_unity_monoscript_blob("TMP_SpriteAsset", "TMPro", "Unity.TextMeshPro.dll", sf_version=22)),
                (2002, 115, build_unity_monoscript_blob("Image", "UnityEngine.UI", "UnityEngine.UI.dll", sf_version=22)),
            ]
            with open(ggm_path, "wb") as f:
                f.write(build_unity_serialized_file_blob(ggm_objs, unity_version="2020.3.30f1", version=22))

            # UGUI Text برأس مزاح (مؤكد عبر MonoScript file_id=1, path_id=434)
            shifted_ugui = (
                struct.pack("<iq", 0, 10)
                + struct.pack("<I", 1)
                + struct.pack("<iq", 1, 434)
                + _pack_aligned_string("")
                + struct.pack("<iq4fI", 0, 0, 1.0, 1.0, 1.0, 1.0, 1)
                + b"\xAA\xBB\xCC\xDD" * 4  # حقل إضافي غير مألوف قبل m_FontData
                + struct.pack("<iq", 0, 10102)
                + struct.pack("<iiiiiiiiiif", 48, 0, 0, 10, 65, 4, 0, 1, 1, 1, 1.0)
                + _pack_aligned_string("To be continued...")
            )
            # TMP_SpriteAsset مضلل يحتوي كلمات إنجليزية (يجب تجاهله بالكامل بفضل MonoScript)
            sprite_decoy = (
                struct.pack("<iq", 0, 0)
                + struct.pack("<I", 1)
                + struct.pack("<iq", 1, 2001)
                + _pack_aligned_string("Default Sprite Asset")
                + _pack_aligned_string("Smiling face with eyes")
                + _pack_aligned_string("Wink at player")
                + _pack_aligned_string("Grinning face icon")
            )
            # UI.Image مضلل يحتوي نصاً عشوائياً (يجب تجاهله بالكامل بفضل MonoScript)
            image_decoy = (
                struct.pack("<iq", 0, 11)
                + struct.pack("<I", 1)
                + struct.pack("<iq", 1, 2002)
                + _pack_aligned_string("")
                + _pack_aligned_string("This is an image decoy sentence.")
                + _pack_aligned_string("Another decoy sentence inside image.")
                + _pack_aligned_string("Third decoy sentence inside image.")
            )
            tmp_obj = build_unity_tmp_text_blob(
                "Continue",
                sf_version=22,
                include_raycast_padding=True,
                script_file_id=1,
                script_path_id=1186,
            )

            lvl_path = os.path.join(tmp, "level0")
            with open(lvl_path, "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [(1, 114, shifted_ugui), (2, 114, tmp_obj), (3, 114, sprite_decoy), (4, 114, image_decoy)],
                        unity_version="2020.3.30f1",
                        version=22,
                        externals=["globalgamemanagers.assets"],
                    )
                )

            sf_idx = parse_serialized_file_index_from_file(lvl_path)
            self.assertIsNotNone(sf_idx)
            self.assertEqual(sf_idx.externals, ["globalgamemanagers.assets"])

            blocks = extract_assets_localization_blocks(lvl_path)
            kinds = {b.block_kind for b in blocks}
            self.assertEqual(kinds, {"UGUI:Text", "TMP:Text"})
            all_vals = {v for b in blocks for _, _, v in b.entries}
            self.assertEqual(all_vals, {"To be continued...", "Continue"})

            # 2. التحقق داخل حزمة UnityFS مضغوطة (globalgamemanagers + level0 كعقدتين مترابطتين)
            ggm_bytes = build_unity_serialized_file_blob(ggm_objs, unity_version="2020.3.30f1", version=22)
            lvl_bytes = build_unity_serialized_file_blob(
                [(2, 114, tmp_obj), (3, 114, sprite_decoy)],
                unity_version="2020.3.30f1",
                version=22,
                externals=["globalgamemanagers.assets"],
            )
            bundle_path = os.path.join(tmp, "data.unity3d")
            with open(bundle_path, "wb") as f:
                f.write(build_unityfs_bundle_blob([("globalgamemanagers.assets", ggm_bytes), ("level0", lvl_bytes)]))
            b_blocks = extract_assets_localization_blocks(bundle_path)
            self.assertEqual([b.block_kind for b in b_blocks], ["TMP:Text"])
            self.assertEqual([v for _, _, v in b_blocks[0].entries], ["Continue"])

    def test_tmp_text_extraction_across_versions_coexistence_and_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. اختبار استخراج TMP_Text عبر Unity 2018 و 2019 و 2020+
            blob_2018 = build_unity_tmp_text_blob("Start", sf_version=17, include_cull_type_name=True)
            blob_2019 = build_unity_tmp_text_blob("Settings", sf_version=21, include_raycast_padding=False)
            blob_2020 = build_unity_tmp_text_blob("Little\ntown", sf_version=22, include_raycast_padding=True)
            self.assertEqual(_extract_tmp_text_from_monobehaviour(blob_2018, sf_version=17), "Start")
            self.assertEqual(_extract_tmp_text_from_monobehaviour(blob_2019, sf_version=21), "Settings")
            self.assertEqual(_extract_tmp_text_from_monobehaviour(blob_2020, sf_version=22), "Little\ntown")

            # 2. تعايش MonoBehaviour:dialogue + TMP:Text في المشهد نفسه + مشهد بنص TMP واحد فقط
            gdir = os.path.join(tmp, "TmpAndDialogueGame")
            data_dir = os.path.join(gdir, "MyGame_Data")
            managed = os.path.join(data_dir, "Managed")
            os.makedirs(managed)
            with open(os.path.join(gdir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            dlg_payload = (
                struct.pack("<iq", 0, 0)
                + struct.pack("<i", 1)
                + struct.pack("<iq", 0, 99)
                + _pack_aligned_string("CombatLog")
                + _pack_aligned_string("An enemy appeared...")
                + _pack_aligned_string("Player's turn...")
                + _pack_aligned_string("Enemy defeated!")
            )
            lvl2_objs = [
                (10, 114, dlg_payload),
                (11, 114, build_unity_tmp_text_blob("Continue", sf_version=22)),
                (12, 114, build_unity_tmp_text_blob("Main Menu", sf_version=22)),
                (13, 114, build_unity_tmp_text_blob("Pause\n", sf_version=22)),
            ]
            with open(os.path.join(data_dir, "level2"), "wb") as f:
                f.write(build_unity_serialized_file_blob(lvl2_objs, unity_version="2020.3.30f1", version=22))
            with open(os.path.join(data_dir, "level8"), "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [
                            (20, 114, build_unity_tmp_text_blob("Quit", sf_version=22)),
                            (21, 114, build_unity_ugui_text_blob("To be continued...", sf_version=22, include_cull_type_name=False)),
                        ],
                        unity_version="2020.3.30f1",
                        version=22,
                    )
                )
            with open(os.path.join(data_dir, "level9"), "wb") as f:
                f.write(
                    build_unity_serialized_file_blob(
                        [(30, 114, build_unity_tmp_text_blob("Skip", sf_version=22))],
                        unity_version="2020.3.30f1",
                        version=22,
                    )
                )

            lvl2_blocks = extract_assets_localization_blocks(os.path.join(data_dir, "level2"))
            self.assertEqual({b.block_kind for b in lvl2_blocks}, {"MonoBehaviour:dialogue", "TMP:Text"})

            rep = AutoTranslatorPipeline().scan(gdir)
            self.assertTrue(rep.success)
            self.assertEqual({os.path.basename(c.relative_path) for c in rep.selected_files}, {"level2", "level8", "level9"})

            # 3. الدمج التكميلي مع ملف خارجي English.json يلتقط مشهد TMP ذي النص الواحد غير المكرر
            loc_dir = os.path.join(data_dir, "StreamingAssets", "Localization")
            os.makedirs(loc_dir)
            with open(os.path.join(loc_dir, "English.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {"play": "New Game", "cont": "Continue", "opt": "Options", "audio": "Audio Settings", "quit": "Quit"},
                    f,
                )
            rep_mixed = AutoTranslatorPipeline().scan(gdir)
            sel_mixed = {os.path.basename(c.relative_path) for c in rep_mixed.selected_files}
            self.assertIn("English.json", sel_mixed)
            self.assertIn("level9", sel_mixed)

    def test_assembly_qualified_type_names_rejected_while_natural_dialogue_kept(self):
        rejected = [
            "GameStateChanger, Assembly-CSharp",
            "PlayerSpawner, Assembly-CSharp",
            "UnityEngine.UI.Button, UnityEngine.UI, Version=1.0.0.0",
            "MyNs.StateCtrl, MyGame.Runtime",
        ]
        kept = [
            "Hi, Sensei.",
            "Hello, World",
            "Yes, please",
            "Wait, stop",
            "Dedicated to A.T, T.U and J.R",
        ]
        for s in rejected:
            self.assertTrue(_is_assembly_qualified_type_name(s), f"Should detect type name: {s!r}")
            self.assertFalse(_is_clean_code_ui_string(s), f"Should reject in unity_code: {s!r}")
        for s in kept:
            self.assertFalse(_is_assembly_qualified_type_name(s), f"Should keep natural dialogue: {s!r}")

        with tempfile.TemporaryDirectory() as tmp:
            # كائن Event يحتوي فقط أسماء أنواع UnityEvent يجب ألا يستخرج كحوار
            event_payload = (
                struct.pack("<iq", 0, 10)
                + struct.pack("<i", 1)
                + struct.pack("<iq", 0, 50)
                + _pack_aligned_string("")
                + _pack_aligned_string("GameStateChanger, Assembly-CSharp")
                + _pack_aligned_string("GameStateSO, Assembly-CSharp")
                + _pack_aligned_string("PreferenceSystem, Assembly-CSharp")
            )
            # كائن حوار حقيقي يحتوي جمل بفواصل طبيعية
            dlg_payload = (
                struct.pack("<iq", 0, 0)
                + struct.pack("<i", 1)
                + struct.pack("<iq", 0, 51)
                + _pack_aligned_string("Gabe&SenseiMagic")
                + _pack_aligned_string("Hi, Sensei.")
                + _pack_aligned_string("Hello, World")
                + _pack_aligned_string("Yes, please")
            )
            lvl_path = os.path.join(tmp, "sharedassets2.assets")
            with open(lvl_path, "wb") as f:
                f.write(build_unity_serialized_file_blob([(1, 114, event_payload), (2, 114, dlg_payload)], version=22))
            blocks = extract_assets_localization_blocks(lvl_path)
            self.assertEqual(len(blocks), 1)
            self.assertEqual(blocks[0].block_name, "Gabe&SenseiMagic")
            self.assertEqual([v for _, _, v in blocks[0].entries], ["Hi, Sensei.", "Hello, World", "Yes, please"])

    def test_standalone_import_order_no_circular_import(self):
        translator_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        code = (
            "import sys; "
            f"sys.path.insert(0, {translator_root!r}); "
            "from engines.unity.assets_extractor import extract_assets_localization_blocks; "
            "from formats.registry import get_format_handler; "
            "assert get_format_handler('json') is not None; "
            "assert get_format_handler('unity_assets') is not None"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)


class MisnamedPlainTextSplitDirAndUguiFontTests(unittest.TestCase):
    def test_utf16_misnamed_json_sniffed_as_txt_and_preserves_lines_encoding_and_bak(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. ملف نصي سطري بترميز UTF-16-LE وبامتداد .json يحتوي فواصل حوارية وعلامات اقتباس وأسطر فارغة
            plain_json = os.path.join(tmp, "1.json")
            orig_lines = [
                "•  Pandemonica, the Tired Demon  •\r\n",
                "\r\n",
                '"Name\'s Pandemonica, Hell\'s Customer Service."\r\n',
                "How may I serve you?\r\n",
                "https://vanripper.itch.io/artbook2\r\n",
            ]
            with open(plain_json, "wb") as f:
                f.write(codecs.BOM_UTF16_LE + "".join(orig_lines).encode("utf-16-le"))

            self.assertEqual(detect_candidate_format(plain_json, ".json"), "txt")

            # 2. ملف JSON حقيقي بترميز UTF-16 يجب أن يظل json
            real_json = os.path.join(tmp, "real.json")
            with open(real_json, "wb") as f:
                f.write(codecs.BOM_UTF16_LE + '{"a": "Hello world"}\r\n'.encode("utf-16-le"))
            self.assertEqual(detect_candidate_format(real_json, ".json"), "json")

            # 3. جدول CSV حقيقي داخل .json أو .txt يجب أن يظل csv
            csv_in_json = os.path.join(tmp, "table.json")
            with open(csv_in_json, "w", encoding="utf-8") as f:
                f.write("Key,English,French\nmenu_play,Play,Jouer\nmenu_quit,Quit,Quitter\n")
            self.assertEqual(detect_candidate_format(csv_in_json, ".json"), "csv")

            # 4. ملف ثنائي غير نصي بامتداد .json يجب أن يُرفض (None)
            bin_json = os.path.join(tmp, "bin.json")
            with open(bin_json, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x01")
            self.assertIsNone(detect_candidate_format(bin_json, ".json"))

            # 5. تحميل وحفظ عبر get_format_handler("txt") ثم عبر امتداد .bak يحافظان على UTF-16 وعدد الأسطر والفراغات
            handler = get_format_handler("txt")
            self.assertIsNotNone(handler)
            doc = handler.load(plain_json)
            self.assertEqual(doc.format_name, "txt")
            self.assertEqual([k for _, k, _ in doc.entries], ["line_0", "line_2", "line_3", "line_4"])

            replacements = {
                (0,): "•  بانديمونيكا، شيطانة متعبة  •",
                (2,): '"اسمها بانديمونيكا، خدمة عملاء الجحيم."',
                (3,): "كيف يمكنني خدمتك؟",
                (4,): "https://vanripper.itch.io/artbook2",
            }
            out_path = os.path.join(tmp, "out.json")
            handler.save(out_path, doc, replacements)
            with open(out_path, "rb") as f:
                raw_out = f.read()
            self.assertTrue(raw_out.startswith(codecs.BOM_UTF16_LE))
            reloaded = raw_out.decode("utf-16").splitlines(keepends=True)
            self.assertEqual(len(reloaded), len(orig_lines))
            self.assertEqual(reloaded[1], "\r\n")
            self.assertIn('"اسمها بانديمونيكا، خدمة عملاء الجحيم."', reloaded[2])

            bak_path = plain_json + ".bak"
            shutil.copy2(plain_json, bak_path)
            bak_doc = handler.load(bak_path)
            self.assertEqual(bak_doc.format_name, "txt")
            self.assertEqual(len(bak_doc.entries), len(doc.entries))

    def test_split_localization_directories_selected_without_breaking_monolithic_dirs(self):
        adapter = UnityAdapter()
        engine = EngineInfo(engine_name="Unity", supported=True, game_dir="/tmp/game")

        def mk_cand(rel: str, fmt: str = "txt", score: int = 80, dll_matched: bool = True) -> CandidateFile:
            return CandidateFile(
                path=f"/tmp/game/{rel}",
                relative_path=rel.replace("/", os.sep),
                format_name=fmt,
                score=score,
                dll_matched=dll_matched,
                total_entries=10,
                translatable_entries=8,
            )

        # 1. مجلدات تقسيم نصوص متعددة + مجلد ثانٍ مطابق لـ DLL
        split_cands = [
            mk_cand("local/m.json"),
            mk_cand("local/1.json"),
            mk_cand("local/2.json"),
            mk_cand("localHM/hm_m.json"),
            mk_cand("localHM/hm_0.json"),
        ]
        selected_split = adapter.select_language_files(engine, split_cands)
        self.assertEqual(
            {c.relative_path.replace("\\", "/") for c in selected_split},
            {"local/m.json", "local/1.json", "local/2.json", "localHM/hm_m.json", "localHM/hm_0.json"},
        )

        # 2. مجلد أحادي اللغة مقابل لغات شقيقة (Subnautica-like): يُختار English.json فقط
        mono_cands = [
            mk_cand("Subnautica_Data/StreamingAssets/SNUnmanagedData/LanguageFiles/English.json", fmt="json", score=95),
            mk_cand("Subnautica_Data/StreamingAssets/SNUnmanagedData/LanguageFiles/French.json", fmt="json", score=75),
            mk_cand("Subnautica_Data/StreamingAssets/SNUnmanagedData/LanguageFiles/German.json", fmt="json", score=75),
            mk_cand("Subnautica_Data/StreamingAssets/SNUnmanagedData/LanguageFiles/Spanish.json", fmt="json", score=75),
        ]
        selected_mono = adapter.select_language_files(engine, mono_cands)
        self.assertEqual(
            [c.relative_path.replace("\\", "/") for c in selected_mono],
            ["Subnautica_Data/StreamingAssets/SNUnmanagedData/LanguageFiles/English.json"],
        )

        # 3. ملف في الجذر لا يسحب ملفات عشوائية أخرى في الجذر
        root_cands = [
            mk_cand("strings.json", fmt="json", score=80, dll_matched=False),
            mk_cand("other.json", fmt="json", score=65, dll_matched=False),
        ]
        selected_root = adapter.select_language_files(engine, root_cands)
        self.assertEqual([c.relative_path for c in selected_root], ["strings.json"])

    def test_end_to_end_pipeline_helltaker_style_utf16_split_dirs_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "HelltakerLike")
            managed = os.path.join(gdir, "Helltaker_Data", "Managed")
            local_dir = os.path.join(gdir, "local")
            local_hm_dir = os.path.join(gdir, "localHM")
            os.makedirs(managed)
            os.makedirs(local_dir)
            os.makedirs(local_hm_dir)

            with open(os.path.join(gdir, "Helltaker.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(
                    _build_minimal_dotnet_pe_with_us(
                        ["/local/m.json", "/localHM/hm_m.json", "\\local\\1.json"]
                    )
                )
            with open(os.path.join(managed, "UnityEngine.UI.dll"), "wb") as f:
                f.write(b"MZ" + b"\x00" * 64)

            files_spec = {
                os.path.join(local_dir, "m.json"): [
                    "•  PAUSE MENU  •\r\n",
                    "\r\n",
                    "MAIN MENU\r\n",
                    "RESUME\r\n",
                    "-\r\n",
                    "https://example.com/artbook\r\n",
                ],
                os.path.join(local_dir, "1.json"): [
                    "•  Pandemonica, the Tired Demon  •\r\n",
                    "Name's Pandemonica, Hell's Customer Service.\r\n",
                    "How may I serve you?\r\n",
                ],
                os.path.join(local_hm_dir, "hm_m.json"): [
                    "Bonus Chapter - Examtaker\r\n",
                    "GOD MODE\r\n",
                    "Thanks for playing!\r\n",
                ],
            }
            orig_bytes = {}
            for path, lines in files_spec.items():
                raw = codecs.BOM_UTF16_LE + "".join(lines).encode("utf-16-le")
                with open(path, "wb") as f:
                    f.write(raw)
                orig_bytes[path] = raw

            translations_ar = {
                "•  PAUSE MENU  •": "•  قائمة الإيقاف  •",
                "MAIN MENU": "القائمة الرئيسية",
                "RESUME": "استئناف",
                "•  Pandemonica, the Tired Demon  •": "•  بانديمونيكا، شيطانة متعبة  •",
                "Name's Pandemonica, Hell's Customer Service.": "اسمي بانديمونيكا، خدمة عملاء الجحيم.",
                "How may I serve you?": "كيف يمكنني خدمتك؟",
                "Bonus Chapter - Examtaker": "فصل إضافي - الممتحِنة",
                "GOD MODE": "الوضع الخارق",
                "Thanks for playing!": "شكراً للعب!",
            }

            def fake_ep(batch_text, ep, src, tgt):
                lines = batch_text.split("\n")
                out = []
                for ln in lines:
                    if not ln.strip():
                        out.append("")
                    else:
                        out.append(translations_ar.get(ln, "ترجمة: " + ln))
                return "\n".join(out)

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            selected_rels = {c.relative_path.replace("\\", "/") for c in rep.selected_files}
            self.assertEqual(selected_rels, {"local/m.json", "local/1.json", "localHM/hm_m.json"})

            for path, orig_lines in files_spec.items():
                with open(path, "rb") as f:
                    raw = f.read()
                self.assertTrue(raw.startswith(codecs.BOM_UTF16_LE), path)
                dec_lines = raw.decode("utf-16").splitlines(keepends=True)
                self.assertEqual(len(dec_lines), len(orig_lines), path)
                self.assertTrue(any("\uFE70" <= ch <= "\uFEFF" or "\u0600" <= ch <= "\u06FF" for ch in "".join(dec_lines)))

            with open(os.path.join(local_dir, "m.json"), "r", encoding="utf-16") as f:
                m_lines = f.read().splitlines()
            self.assertEqual(m_lines[1], "")
            self.assertEqual(m_lines[4], "-")
            self.assertEqual(m_lines[5], "https://example.com/artbook")

            ok_rb, rb_warns = AutoTranslatorPipeline.rollback(gdir)
            self.assertTrue(ok_rb, rb_warns)
            for path, expected_raw in orig_bytes.items():
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), expected_raw, path)

    def test_arabic_runtime_injector_pretranslated_ugui_font_switch_and_csc_compile(self):
        cs_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "injectors",
                "unity_runtime",
                "ArabicRuntimeInjector.cs",
            )
        )
        with open(cs_path, "r", encoding="utf-8") as f:
            cs_src = f.read()

        # يجب ألا تحجب HasOverrides استدعاء ApplyActiveUiTextOverrides أو تبديل خط UGUI للنصوص المعرّبة مسبقاً
        idx_apply = cs_src.index("private static void ApplyActiveUiTextOverrides()")
        body_apply = cs_src[idx_apply : idx_apply + 220]
        self.assertNotIn("if (!_store.HasOverrides)", body_apply)

        idx_os = cs_src.index("private static void ApplyOsFontTextOverrides(")
        body_os = cs_src[idx_os : idx_os + 3200]
        self.assertIn("bool hasArabic = false;", body_os)
        self.assertIn("ContainsArabicPresentationForms(curText)", body_os)
        self.assertIn("if (hasArabic)", body_os)

        idx_interop = cs_src.index("private static void UpdateUiComponentTexts(")
        body_interop = cs_src[idx_interop : idx_interop + 3500]
        self.assertIn("ContainsArabicPresentationForms(curText)", body_interop)
        self.assertIn("if (hasArabic && !isTmp && fontProp != null && fontType != null)", body_interop)

        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        with tempfile.TemporaryDirectory() as tmp:
            # التحقق من مسار IL2CPP مباشرة عبر UnityInjector
            il2cpp_engine = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="IL2CPP",
                managed_dir=None,
                has_tmp=True,
                has_ugui=True,
            )
            il2cpp_dll = os.path.join(tmp, "ArabicIl2Cpp.dll")
            ok_il, msg_il = UnityInjector().compile_il2cpp_injector(il2cpp_engine, il2cpp_dll)
            self.assertTrue(ok_il, msg_il)

            # التحقق من مسار UGUI Mono بدون الحاجة لملفات ألعاب خارجية
            managed = os.path.join(tmp, "Stub_Data", "Managed")
            os.makedirs(managed)
            fx_dir = os.path.dirname(csc)
            for fx_dll in ("mscorlib.dll", "System.dll", "System.Core.dll"):
                shutil.copy2(os.path.join(fx_dir, fx_dll), os.path.join(managed, fx_dll))
            core_stub = r"""
using System;
namespace UnityEngine
{
    public enum HideFlags { None = 0, DontSave = 52, HideAndDontSave = 61 }
    public enum RuntimeInitializeLoadType { AfterSceneLoad = 0 }
    [AttributeUsage(AttributeTargets.Method)]
    public sealed class RuntimeInitializeOnLoadMethodAttribute : Attribute
    {
        public RuntimeInitializeOnLoadMethodAttribute(RuntimeInitializeLoadType t) {}
    }
    public class Object
    {
        public HideFlags hideFlags { get; set; }
        public string name { get; set; }
        public static void DontDestroyOnLoad(Object target) {}
        public static void Destroy(Object obj) {}
    }
    public class Component : Object { public GameObject gameObject { get { return null; } } }
    public class MonoBehaviour : Component {}
    public sealed class GameObject : Object
    {
        public GameObject(string name) {}
        public bool activeInHierarchy { get { return true; } }
        public T AddComponent<T>() where T : Component, new() { return new T(); }
    }
    public sealed class Camera : Component
    {
        public delegate void CameraCallback(Camera cam);
        public static event CameraCallback onPreRender;
    }
    public static class Application
    {
        public static string dataPath { get { return string.Empty; } }
        public static string streamingAssetsPath { get { return string.Empty; } }
        public static event Action onBeforeRender;
    }
    public static class Time { public static int frameCount { get { return 1; } } }
    public static class Resources { public static Object[] FindObjectsOfTypeAll(Type t) { return new Object[0]; } }
    public sealed class Font : Object
    {
        public Font(string name) {}
        public static Font CreateDynamicFontFromOSFont(string[] names, int size) { return null; }
        public bool HasCharacter(char c) { return false; }
    }
}
"""
            stub_cs = os.path.join(tmp, "UnityStub.cs")
            with open(stub_cs, "w", encoding="utf-8") as f:
                f.write(core_stub)
            core_dll = os.path.join(managed, "UnityEngine.CoreModule.dll")
            p_stub = subprocess.run(
                [csc, "/nologo", "/target:library", f"/out:{core_dll}", stub_cs],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_stub.returncode, 0, p_stub.stdout + p_stub.stderr)

            ugui_engine = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="Mono",
                managed_dir=managed,
                has_tmp=False,
                has_ugui=True,
            )
            ugui_dll = os.path.join(tmp, "ArabicUgui.dll")
            ok_ug, msg_ug = UnityInjector().compile_injector(ugui_engine, ugui_dll, include_input_utils=False)
            self.assertTrue(ok_ug, msg_ug)

    def test_detect_candidate_format_bracketed_plaintext_json_and_malformed_json_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            def write_utf16(name: str, text: str) -> str:
                p = os.path.join(tmp, name)
                with open(p, "wb") as f:
                    f.write(codecs.BOM_UTF16_LE + text.encode("utf-16-le"))
                return p

            def write_utf8(name: str, text: str) -> str:
                p = os.path.join(tmp, name)
                with open(p, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
                return p

            p1 = write_utf16(
                "1.json",
                "[ Zmora ]\r\nUghhhh, my head...\r\nYou fixed the shields, didn't you?\r\n",
            )
            self.assertEqual(detect_candidate_format(p1, ".json"), "txt")

            p_ar = write_utf16(
                "1_ar.json",
                "[ ﺍﺭﻮﻣﺯ ]\r\nﺃﻭﻭﻩ، ﺭﺃﺳﻲ...\r\nﻟﻘﺪ ﺃﺻﻠﺤﺖ ﺍﻟﺪﺭﻭﻉ، أﻟﻴﺲ ﻛﺬﻟﻚ؟\r\nﺍﻧﺘﻈﺮ، ﻣﺎﺫﺍ؟\r\n",
            )
            self.assertEqual(detect_candidate_format(p_ar, ".json"), "txt")

            p_comment = write_utf8(
                "comment_plain.json",
                "// Translator note\nStart\nQuit\nOptions\n",
            )
            self.assertEqual(detect_candidate_format(p_comment, ".json"), "txt")

            p_brace = write_utf8(
                "brace_plain.json",
                "{Player} fixed the shields!\nNext line here.\n",
            )
            self.assertEqual(detect_candidate_format(p_brace, ".json"), "txt")

            p_num_bracket = write_utf8(
                "num_bracket.json",
                "[1] Intro\nWelcome to the tunnels.\nFix the shields.\n",
            )
            self.assertEqual(detect_candidate_format(p_num_bracket, ".json"), "txt")

            p_ini = write_utf8(
                "ini_in_json.json",
                "[Menu]\nPLAY=New Game\nQUIT=Exit\n",
            )
            self.assertEqual(detect_candidate_format(p_ini, ".json"), "ini")

            p_arr = write_utf8("arr.json", '["Hello", "World"]')
            self.assertEqual(detect_candidate_format(p_arr, ".json"), "json")

            p_arr_obj = write_utf8("arr_obj.json", '[{"a": "Hello"}]')
            self.assertEqual(detect_candidate_format(p_arr_obj, ".json"), "json")

            p_jsonc = write_utf8("jsonc.json", '// note\n{"a": "Hello",}')
            self.assertEqual(detect_candidate_format(p_jsonc, ".json"), "json")

            p_bad_obj = write_utf8("bad_obj.json", '{\n  "title": "Hello",\n  "broken": ')
            self.assertEqual(detect_candidate_format(p_bad_obj, ".json"), "json")

            p_bad_arr = write_utf8("bad_arr.json", '[\n  "Hello",\n  broken')
            self.assertEqual(detect_candidate_format(p_bad_arr, ".json"), "json")

            big_plain = "[ Zmora ]\r\n" + ("You fixed the shields, didn't you?\r\n" * 600)
            p_big_plain = write_utf16("big_plain.json", big_plain)
            self.assertGreater(os.path.getsize(p_big_plain), 16384)
            self.assertEqual(detect_candidate_format(p_big_plain, ".json"), "txt")

            big_json = '{"items": [' + ", ".join(f'"{i}: Hello world"' for i in range(1200)) + "]}"
            p_big_json = write_utf8("big_real.json", big_json)
            self.assertGreater(os.path.getsize(p_big_json), 16384)
            self.assertEqual(detect_candidate_format(p_big_json, ".json"), "json")

    def test_txt_handler_preserves_bracketed_lines_in_plaintext_but_keeps_ini_sections(self):
        handler_txt = get_format_handler("txt")
        self.assertIsNotNone(handler_txt)
        handler_ini = IniFormatHandler()

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Awaria-like UTF-16-LE dialogue file
            chap_path = os.path.join(tmp, "4.json")
            chap_lines = [
                "[ Cutwire 2 ]\r\n",
                "[ Cutwire 1 ]\r\n",
                "HOOOOOOOOOOOOOOOOOOWL!\r\n",
                "UMMMM...\r\n",
                "See? I told you she would give you a kiss.\r\n",
            ]
            with open(chap_path, "wb") as f:
                f.write(codecs.BOM_UTF16_LE + "".join(chap_lines).encode("utf-16-le"))

            doc = handler_txt.load(chap_path)
            self.assertEqual(doc.format_name, "txt")
            self.assertEqual(
                [val for _, _, val in doc.entries],
                [
                    "[ Cutwire 2 ]",
                    "[ Cutwire 1 ]",
                    "HOOOOOOOOOOOOOOOOOOWL!",
                    "UMMMM...",
                    "See? I told you she would give you a kiss.",
                ],
            )
            replacements = {
                doc.entries[0][0]: "[ 2 ﺮﻳﺍﻮﺗﺎﻛ ]",
                doc.entries[1][0]: "[ 1 ﺮﻳﺍﻮﺗﺎﻛ ]",
                doc.entries[2][0]: "!ﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻭﻫ",
                doc.entries[3][0]: "...ﻡﻡﻡﻡﻡ",
                doc.entries[4][0]: ".ﺔﻠﺒﻗ ﻚﻴﻄﻌﺘﺳ ﺎﻬﻧﺃ ﻚﺗﺮﺒﺧﺃ ﺪﻘﻟ ؟ﻯﺮﺗﺃ",
            }
            handler_txt.save(chap_path, doc, replacements)
            with open(chap_path, "rb") as f:
                raw_saved = f.read()
            self.assertTrue(raw_saved.startswith(codecs.BOM_UTF16_LE))
            saved_lines = raw_saved.decode("utf-16").splitlines(keepends=True)
            self.assertEqual(len(saved_lines), 5)
            self.assertEqual(saved_lines[0].strip(), "[ 2 ﺮﻳﺍﻮﺗﺎﻛ ]")

            # 2. Menu-like file containing [default button: SPACE] and //TRANSLATOR NOTE
            m_path = os.path.join(tmp, "m.json")
            m_lines = [
                "DASH\r\n",
                "[default button: SPACE]\r\n",
                "//TRANSLATOR NOTE: keep\r\n",
            ]
            with open(m_path, "wb") as f:
                f.write(codecs.BOM_UTF16_LE + "".join(m_lines).encode("utf-16-le"))

            m_doc = handler_txt.load(m_path)
            self.assertEqual(
                [val for _, _, val in m_doc.entries],
                ["DASH", "[default button: SPACE]"],
            )

            # 3. KV-structured .txt and .ini still treat [Menu] as a section header
            kv_txt_path = os.path.join(tmp, "kv.txt")
            with open(kv_txt_path, "w", encoding="utf-8", newline="") as f:
                f.write("[Menu]\nPLAY=New Game\nQUIT=Exit\n")
            kv_doc = handler_txt.load(kv_txt_path)
            self.assertEqual(
                [(k, v) for _, k, v in kv_doc.entries],
                [("Menu.PLAY", "New Game"), ("Menu.QUIT", "Exit")],
            )

            ini_path = os.path.join(tmp, "real.ini")
            with open(ini_path, "w", encoding="utf-8", newline="") as f:
                f.write("[Menu]\nPLAY=New Game\nQUIT=Exit\n")
            ini_doc = handler_ini.load(ini_path)
            self.assertEqual(
                [(k, v) for _, k, v in ini_doc.entries],
                [("Menu.PLAY", "New Game"), ("Menu.QUIT", "Exit")],
            )

    def test_end_to_end_pipeline_awaria_style_bracketed_utf16_json_and_rescan(self):
        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "AwariaLike")
            managed = os.path.join(gdir, "Awaria_Data", "Managed")
            local_dir = os.path.join(gdir, "local")
            os.makedirs(managed)
            os.makedirs(local_dir)

            with open(os.path.join(gdir, "Awaria.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(_build_minimal_dotnet_pe_with_us(["/local/m.json"]))
            with open(os.path.join(managed, "UnityEngine.UI.dll"), "wb") as f:
                f.write(b"MZ" + b"\x00" * 64)

            files_spec = {
                os.path.join(local_dir, "m.json"): [
                    "Start\r\n",
                    "Settings\r\n",
                    "Quit\r\n",
                    "DASH\r\n",
                    "[default button: SPACE]\r\n",
                    "//TRANSLATOR NOTE: keep untranslated\r\n",
                ],
                os.path.join(local_dir, "1.json"): [
                    "[ Zmora ]\r\n",
                    "Ughhhh, my head... You did something...\r\n",
                    "You fixed the shields, didn't you?\r\n",
                ],
                os.path.join(local_dir, "4.json"): [
                    "[ Cutwire 2 ]\r\n",
                    "[ Cutwire 1 ]\r\n",
                    "HOOOOOOOOOOOOOOOOOOWL!\r\n",
                    "See? I told you she would give you a kiss.\r\n",
                ],
            }
            orig_bytes = {}
            for path, lines in files_spec.items():
                raw = codecs.BOM_UTF16_LE + "".join(lines).encode("utf-16-le")
                with open(path, "wb") as f:
                    f.write(raw)
                orig_bytes[path] = raw

            translations_ar = {
                "Start": "ابدأ",
                "Settings": "الإعدادات",
                "Quit": "خروج",
                "DASH": "اندفاع",
                "[default button: SPACE]": "[الزر الافتراضي: SPACE]",
                "[ Zmora ]": "[ زمورا ]",
                "Ughhhh, my head... You did something...": "أوووه، رأسي... لقد فعلت شيئاً...",
                "You fixed the shields, didn't you?": "لقد أصلحت الدروع، أليس كذلك؟",
                "[ Cutwire 2 ]": "[ كاتواير 2 ]",
                "[ Cutwire 1 ]": "[ كاتواير 1 ]",
                "HOOOOOOOOOOOOOOOOOOWL!": "هووووووووووووووووول!",
                "See? I told you she would give you a kiss.": "أترى؟ أخبرتك أنها ستعطيك قبلة.",
            }

            def fake_ep(batch_text, ep, src, tgt):
                return "\n".join(
                    "" if not ln.strip() else translations_ar.get(ln, "ترجمة: " + ln)
                    for ln in batch_text.split("\n")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            selected_rels = {c.relative_path.replace("\\", "/") for c in rep.selected_files}
            self.assertEqual(selected_rels, {"local/m.json", "local/1.json", "local/4.json"})

            for path, orig_lines in files_spec.items():
                with open(path, "rb") as f:
                    raw = f.read()
                self.assertTrue(raw.startswith(codecs.BOM_UTF16_LE), path)
                dec_lines = raw.decode("utf-16").splitlines(keepends=True)
                self.assertEqual(len(dec_lines), len(orig_lines), path)

            with open(os.path.join(local_dir, "m.json"), "r", encoding="utf-16") as f:
                m_out = f.read().splitlines()
            self.assertEqual(m_out[4], process_text("[الزر الافتراضي: SPACE]"))
            self.assertEqual(m_out[5], "//TRANSLATOR NOTE: keep untranslated")

            with open(os.path.join(local_dir, "1.json"), "r", encoding="utf-16") as f:
                c1_out = f.read().splitlines()
            self.assertEqual(c1_out[0], process_text("[ زمورا ]"))
            self.assertEqual(c1_out[1], process_text("أوووه، رأسي... لقد فعلت شيئاً..."))

            with open(os.path.join(local_dir, "4.json"), "r", encoding="utf-16") as f:
                c4_out = f.read().splitlines()
            self.assertEqual(c4_out[0], process_text("[ كاتواير 2 ]"))
            self.assertEqual(c4_out[1], process_text("[ كاتواير 1 ]"))

            # Re-scan after translation when 1.json and 4.json have 0 ASCII letters
            rescan = pipe.scan(gdir)
            self.assertTrue(rescan.success, rescan.errors)
            rescan_map = {
                c.relative_path.replace("\\", "/"): c for c in rescan.selected_files
            }
            self.assertEqual(set(rescan_map), {"local/m.json", "local/1.json", "local/4.json"})
            for rel, cand in rescan_map.items():
                self.assertEqual(cand.format_name, "txt", rel)
                self.assertTrue(cand.contains_arabic, rel)

            ok_rb, rb_warns = AutoTranslatorPipeline.rollback(gdir)
            self.assertTrue(ok_rb, rb_warns)
            for path, expected_raw in orig_bytes.items():
                with open(path, "rb") as f:
                    self.assertEqual(f.read(), expected_raw, path)


class Unity4LegacyImGuiAndCodeStringsTests(unittest.TestCase):
    def test_unity4_injector_compiles_without_unity5_apis_and_enables_imgui(self):
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        cs_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "injectors",
                "unity_runtime",
                "ArabicRuntimeInjector.cs",
            )
        )
        with open(cs_path, "r", encoding="utf-8") as f:
            cs_src = f.read()

        with tempfile.TemporaryDirectory() as tmp:
            managed = os.path.join(tmp, "U4Game_Data", "Managed")
            os.makedirs(managed)
            fx_dir = os.path.dirname(csc)
            for fx_dll in ("mscorlib.dll", "System.dll", "System.Core.dll"):
                shutil.copy2(os.path.join(fx_dir, fx_dll), os.path.join(managed, fx_dll))

            u4_stub = r"""
using System;
namespace UnityEngine
{
    public enum HideFlags { None = 0, DontSave = 52, HideAndDontSave = 61 }
    public struct Rect { public float x, y, width, height; }
    public class Object
    {
        public HideFlags hideFlags { get; set; }
        public string name { get; set; }
        public int GetInstanceID() { return 1; }
        public static void DontDestroyOnLoad(Object target) {}
        public static void Destroy(Object obj) {}
    }
    public class Texture : Object {}
    public class Component : Object { public GameObject gameObject { get { return null; } } }
    public class Behaviour : Component {}
    public class MonoBehaviour : Behaviour {}
    public sealed class GameObject : Object
    {
        public GameObject(string name) {}
        public bool activeInHierarchy { get { return true; } }
        public T AddComponent<T>() where T : Component, new() { return new T(); }
    }
    public sealed class Camera : Behaviour {}
    public static class Application
    {
        public static string dataPath { get { return string.Empty; } }
        public static string streamingAssetsPath { get { return string.Empty; } }
    }
    public static class Time { public static int frameCount { get { return 1; } } }
    public static class Resources
    {
        public static Object[] FindObjectsOfTypeAll(Type t) { return new Object[0]; }
        public static Object GetBuiltinResource(Type t, string path) { return null; }
    }
    public sealed class Font : Object
    {
        public Font() {}
        public Font(string name) {}
        public string[] fontNames { get; set; }
        public bool dynamic { get { return true; } }
        public void RequestCharactersInTexture(string characters) {}
        public bool HasCharacter(char c) { return false; }
    }
    public sealed class GUIText : Component
    {
        public string text { get; set; }
        public Font font { get; set; }
    }
    public sealed class TextMesh : Component
    {
        public string text { get; set; }
        public Font font { get; set; }
    }
    public sealed class GUIContent
    {
        private static GUIContent s_Text = new GUIContent();
        public GUIContent() {}
        public GUIContent(string text) { this.text = text; }
        public string text { get; set; }
        public string tooltip { get; set; }
        public static GUIContent Temp(string t)
        {
            s_Text.text = t;
            return s_Text;
        }
    }
    public sealed class GUIStyle
    {
        public Font font { get; set; }
    }
    public sealed class GUISkin : Object
    {
        public Font font { get; set; }
        public GUIStyle box { get; set; }
        public GUIStyle label { get; set; }
        public GUIStyle button { get; set; }
        public GUIStyle toggle { get; set; }
        public GUIStyle textField { get; set; }
        public GUIStyle textArea { get; set; }
        public GUIStyle window { get; set; }
        public GUIStyle[] customStyles { get; set; }
    }
    public sealed class GUILayoutOption {}
    public static class GUI
    {
        public static GUISkin skin { get; set; }
        public static void Label(Rect pos, GUIContent content, GUIStyle style) {}
        public static bool Button(Rect pos, GUIContent content, GUIStyle style) { return false; }
        public static void Box(Rect pos, GUIContent content, GUIStyle style) {}
        internal static void DoLabel(Rect pos, GUIContent content, IntPtr style) {}
        internal static void INTERNAL_CALL_DoLabel(ref Rect pos, GUIContent content, IntPtr style) {}
        internal static bool DoButton(Rect pos, GUIContent content, IntPtr style) { return false; }
        internal static bool INTERNAL_CALL_DoButton(ref Rect pos, GUIContent content, IntPtr style) { return false; }
    }
    public static class GUILayout
    {
        internal static bool DoButton(GUIContent content, GUIStyle style, params GUILayoutOption[] options) { return false; }
        internal static void DoLabel(GUIContent content, GUIStyle style, params GUILayoutOption[] options) {}
        internal static void DoBox(GUIContent content, GUIStyle style, params GUILayoutOption[] options) {}
    }
    public static class GUILayoutUtility
    {
        public static Rect GetRect(GUIContent content, GUIStyle style, params GUILayoutOption[] options) { return new Rect(); }
    }
}
"""
            stub_cs = os.path.join(tmp, "Unity4Stub.cs")
            with open(stub_cs, "w", encoding="utf-8") as f:
                f.write(u4_stub)
            ue_dll = os.path.join(managed, "UnityEngine.dll")
            p_stub = subprocess.run(
                [csc, "/nologo", "/target:library", f"/out:{ue_dll}", stub_cs],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_stub.returncode, 0, p_stub.stdout + p_stub.stderr)

            u4_engine = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x86",
                scripting_backend="Mono",
                managed_dir=managed,
                has_tmp=False,
                has_ugui=False,
                unity_version="4.5.5p5",
            )
            out_dll = os.path.join(managed, "ArabicRuntimeInjector.dll")
            ok, msg = UnityInjector().compile_injector(u4_engine, out_dll, include_input_utils=False)
            self.assertTrue(ok, msg)
            self.assertTrue(os.path.isfile(out_dll))

            self.assertIn("#if HAS_RUNTIME_INIT_LOAD", cs_src)
            self.assertIn("#if HAS_IMGUI", cs_src)
            self.assertIn("MonoWndProcBootstrap", cs_src)
            self.assertIn("MonoImGuiInterceptor", cs_src)
            self.assertIn("GetGuiTextType", cs_src)

            runner_cs = os.path.join(tmp, "Runner.cs")
            with open(runner_cs, "w", encoding="utf-8") as f:
                f.write(
                    "using System;\n"
                    "using System.Collections;\n"
                    "using System.Reflection;\n"
                    "class Runner {\n"
                    "  static void Main() {\n"
                    "    Console.OutputEncoding = System.Text.Encoding.UTF8;\n"
                    "    Assembly asm = typeof(Doorstop.Entrypoint).Assembly;\n"
                    "    Type t = asm.GetType(\"ArabicTranslatorRuntime.OverrideTranslationStore\", true);\n"
                    "    object store = Activator.CreateInstance(t);\n"
                    "    t.GetField(\"HasOverrides\").SetValue(store, true);\n"
                    "    IDictionary dict = (IDictionary)t.GetField(\"BySource\").GetValue(store);\n"
                    "    dict[\"START\"] = \"\\uFE83\\uFEAA\\uFE91\\uFE8D\";\n"
                    "    object[] args = new object[] { \"\\u25B8 START \\u25C2\", null };\n"
                    "    bool ok = (bool)t.GetMethod(\"TryTranslateRuntimeText\").Invoke(store, args);\n"
                    "    Console.WriteLine(ok + \"|\" + args[1]);\n"
                    "  }\n"
                    "}\n"
                )
            runner_exe = os.path.join(managed, "Runner.exe")
            p_run_build = subprocess.run(
                [csc, "/nologo", "/target:exe", f"/r:{out_dll}", f"/out:{runner_exe}", runner_cs],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_run_build.returncode, 0, p_run_build.stdout + p_run_build.stderr)
            run_res = subprocess.run(
                [runner_exe],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(run_res.returncode, 0, run_res.stdout + run_res.stderr)
            self.assertEqual(run_res.stdout.strip(), "True|▸ \uFE83\uFEAA\uFE91\uFE8D ◂")

    def test_unity_code_extracts_menu_words_wrapped_labels_and_multiline_credits(self):
        accepted = [
            "START",
            "CREDITS",
            "Return",
            "▸ Return ◂",
            "CONTINUE",
            "QUIT",
            'Created by Krillbite Studio \n\n"The Death of Aase" \nWritten by Edvard Grieg \nPerformed by Oslo Camerata \nUnder license from Naxos International \n\nOriginal fly by sebastian_k',
        ]
        rejected = [
            "Could not find the desired source. List: {0} - Type: {1}\nCheck that it's set in the AudioClipManager.",
            "void main() {\n  return 0;\n}",
            "ACH_EASTEREGG",
            "Controller_Mouse X",
            "Hidden/Post FX/Bloom",
        ]
        for s in accepted:
            self.assertTrue(_is_clean_code_ui_string(s), f"Should accept UI string: {s!r}")
        for s in rejected:
            self.assertFalse(_is_clean_code_ui_string(s), f"Should reject noisy string: {s!r}")


class GodotUniversalGdcSceneAndRsrcV3Tests(unittest.TestCase):
    def test_godot3_rsrc_v3_phash_smaz_and_rscc_patch_with_footer(self):
        import zlib
        from engines.godot.pck_parser import (
            RSCC_MAGIC,
            RSRC_MAGIC,
            build_godot_translation_rsrc_blob,
            extract_translation_resource_entries,
            extract_translation_rsrc_details,
            patch_godot_translation_rsrc_blob,
        )

        blob = build_godot_translation_rsrc_blob(
            locale="en",
            messages={
                "MAIN_READY": "Click anywhere to start",
                "DELETE_DATA_CONFIRM": "Are you sure?",
                "UI_BACK": "back",
            },
            optimized=True,
            godot_version=(3, 4, 4),
            compress_smaz=True,
        )
        self.assertEqual(blob[-4:], RSRC_MAGIC)

        details = extract_translation_rsrc_details(blob)
        self.assertIsNotNone(details)
        self.assertEqual(details["ver_format"], 3)
        self.assertEqual(details["res_type"], "PHashTranslation")
        self.assertEqual(len(details["entries"]), 3)
        orig_hashes = [rec["key_hash"] for rec in details["slot_records"]]

        patched = patch_godot_translation_rsrc_blob(
            blob,
            {0: "اضغط في أي مكان للبدء", 2: "رجوع"},
            target_locale="ar",
        )
        self.assertIsNotNone(patched)
        self.assertEqual(patched[-4:], RSRC_MAGIC)

        re_details = extract_translation_rsrc_details(patched)
        self.assertEqual(re_details["locale"], "ar")
        self.assertEqual([rec["key_hash"] for rec in re_details["slot_records"]], orig_hashes)
        re_vals = [v for _, v in re_details["entries"]]
        self.assertIn("اضغط في أي مكان للبدء", re_vals)
        self.assertIn("Are you sure?", re_vals)
        self.assertIn("رجوع", re_vals)

        # التحقق من فك ضغط RSCC (وضع zlib)
        body_no_magic = blob[4:]
        comp = zlib.compress(body_no_magic)
        rscc_blob = (
            RSCC_MAGIC
            + struct.pack("<IIII", 1, 65536, len(body_no_magic), len(comp))
            + comp
        )
        rscc_parsed = extract_translation_resource_entries(rscc_blob)
        self.assertIsNotNone(rscc_parsed)
        self.assertEqual(len(rscc_parsed[1]), 3)

    def test_gdc_bytecode_sibling_diff_standalone_and_patching(self):
        from engines.godot.gdscript_parser import (
            build_gdc_bytecode_blob,
            extract_translatable_gdc_entries,
            is_safe_standalone_script_string,
            parse_gdc_bytecode,
            patch_gdc_bytecode,
        )
        from engines.godot.pck_parser import build_godot_pck_blob, parse_pck_header_and_entries

        tokens = bytes([0x01, 0x82, 0x00, 0x00, 0x00, 0x04])
        en_gdc = build_gdc_bytecode_blob(
            ["Node", "raw_blocks"],
            [
                "screwdriver",
                "numa_crying and not numa_quest_complete",
                "You take the screwdriver.",
                "yes",
                "no",
                42,
            ],
            tokens=tokens,
        )
        es_gdc = build_gdc_bytecode_blob(
            ["Node", "raw_blocks"],
            ["screwdriver", "numa_crying and not numa_quest_complete", "Tomas el destornillador.", "sí", "no", 42],
            tokens=tokens,
        )
        fr_gdc = build_gdc_bytecode_blob(
            ["Node", "raw_blocks"],
            ["screwdriver", "numa_crying and not numa_quest_complete", "Vous prenez le tournevis.", "oui", "non", 42],
            tokens=tokens,
        )
        ru_gdc = build_gdc_bytecode_blob(
            ["Node", "raw_blocks"],
            ["screwdriver", "numa_crying and not numa_quest_complete", "Вы берёте отвёртку.", "да", "нет", 42],
            tokens=tokens,
        )
        standalone_gdc = build_gdc_bytecode_blob(
            ["Node"],
            [
                "files/file",
                ".save",
                "content/room",
                "^e4 d#4 e4",
                "Button",
                "Fadein",
                "saving-ch",
                "Options",
                "Welcome to the forest.",
            ],
            tokens=tokens,
        )

        parsed_en = parse_gdc_bytecode(en_gdc)
        self.assertIsNotNone(parsed_en)
        self.assertEqual(parsed_en.tokens, tokens)

        with tempfile.TemporaryDirectory() as tmp:
            pck_path = os.path.join(tmp, "gdc_test.pck")
            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://scripts/dialog/all_dialog.gdc": en_gdc,
                            "res://scripts/dialog/all_dialog_es.gdc": es_gdc,
                            "res://scripts/dialog/all_dialog_fr.gdc": fr_gdc,
                            "res://scripts/dialog/all_dialog_ru.gdc": ru_gdc,
                            "res://scripts/standalone.gdc": standalone_gdc,
                        },
                        pack_format_version=1,
                        godot_version=(3, 4, 4),
                    )
                )
            pck_info = parse_pck_header_and_entries(pck_path)
            by_path = {e.res_path: e for e in pck_info.entries}

            is_sib, items, used_diff = extract_translatable_gdc_entries(
                pck_info, by_path["res://scripts/dialog/all_dialog.gdc"]
            )
            self.assertFalse(is_sib)
            self.assertTrue(used_diff)
            vals = [v for _, _, v in items]
            self.assertIn("You take the screwdriver.", vals)
            self.assertIn("yes", vals)
            self.assertIn("no", vals)
            self.assertNotIn("screwdriver", vals)
            self.assertNotIn("numa_crying and not numa_quest_complete", vals)

            is_sib_es, items_es, _ = extract_translatable_gdc_entries(
                pck_info, by_path["res://scripts/dialog/all_dialog_es.gdc"]
            )
            self.assertTrue(is_sib_es)
            self.assertEqual(items_es, [])

            _, standalone_items, standalone_diff = extract_translatable_gdc_entries(
                pck_info, by_path["res://scripts/standalone.gdc"]
            )
            self.assertFalse(standalone_diff)
            s_vals = [v for _, _, v in standalone_items]
            self.assertEqual(s_vals, ["Options", "Welcome to the forest."])
            self.assertFalse(is_safe_standalone_script_string("{él/ella/elle}"))

            patched_en = patch_gdc_bytecode(en_gdc, {2: "أخذت المفك."})
            re_parsed = parse_gdc_bytecode(patched_en)
            self.assertIsNotNone(re_parsed)
            self.assertEqual(re_parsed.tokens, tokens)
            self.assertEqual(re_parsed.constants[0].value, "screwdriver")
            self.assertEqual(re_parsed.constants[2].value, "أخذت المفك.")
            self.assertEqual(re_parsed.constants[5].value, 42)

    def test_gd_plaintext_dtl_and_dialogue_manager_extraction_and_patching(self):
        from engines.godot.gdscript_parser import extract_translatable_gd_entries, patch_gd_script_text
        from engines.godot.scene_parser import (
            extract_dialogue_manager_entries,
            extract_dtl_entries,
            patch_dialogue_manager_text,
            patch_dtl_text,
        )

        gd_src = (
            "extends Control\n"
            'const SCENE = preload("res://scenes/world.tscn")\n'
            'var cfg = {"player_name": "Hero"}\n'
            'func _ready():\n'
            '\t$TitleLabel.text = "Press Start to Begin"\n'
            '\tprint("debug: loaded")\n'
            '\tvar msg = tr("A cold wind blows.")\n'
        )
        is_sib, gd_items, _, gd_spans = extract_translatable_gd_entries(
            None, "res://scripts/menu.gd", raw_text=gd_src
        )
        self.assertFalse(is_sib)
        gd_vals = [v for _, _, v in gd_items]
        self.assertIn("Press Start to Begin", gd_vals)
        self.assertIn("A cold wind blows.", gd_vals)
        self.assertNotIn("player_name", gd_vals)
        self.assertNotIn("debug: loaded", gd_vals)
        self.assertNotIn("res://scenes/world.tscn", gd_vals)

        idx_press = next(idx for idx, _, val in gd_items if val == "Press Start to Begin")
        idx_wind = next(idx for idx, _, val in gd_items if val == "A cold wind blows.")
        patched_gd = patch_gd_script_text(
            gd_src,
            gd_spans,
            {idx_press: "اضغط ابدأ للبدء", idx_wind: "تهب ريح باردة."},
        )
        self.assertIn('$TitleLabel.text = "اضغط ابدأ للبدء"', patched_gd)
        self.assertIn('tr("تهب ريح باردة.")', patched_gd)
        self.assertIn('preload("res://scenes/world.tscn")', patched_gd)

        dtl_src = (
            "join Alice center\n"
            "Alice (happy): Welcome to the cat cafe!\n"
            "- Order coffee [if {coins} > 0]\n"
            "[signal check_order]\n"
        )
        dtl_recs = extract_dtl_entries(dtl_src)
        self.assertEqual([r[3] for r in dtl_recs], ["Welcome to the cat cafe!", "Order coffee"])
        patched_dtl = patch_dtl_text(
            dtl_src,
            dtl_recs,
            {dtl_recs[0][0]: "أهلاً بك في مقهى القطط!", dtl_recs[1][0]: "اطلب قهوة"},
        )
        self.assertIn("Alice (happy): أهلاً بك في مقهى القطط!", patched_dtl)
        self.assertIn("- اطلب قهوة [if {coins} > 0]", patched_dtl)
        self.assertIn("join Alice center", patched_dtl)

        dm_src = (
            "~ intro\n"
            "if visited == false:\n"
            "Nathan: Do you remember the key? [#k1]\n"
            "- Check the drawer => drawer_node\n"
            "=> END\n"
        )
        dm_recs = extract_dialogue_manager_entries(dm_src)
        self.assertEqual([r[3] for r in dm_recs], ["Do you remember the key?", "Check the drawer"])
        patched_dm = patch_dialogue_manager_text(
            dm_src,
            dm_recs,
            {dm_recs[0][0]: "هل تتذكر المفتاح؟", dm_recs[1][0]: "افحص الدرج"},
        )
        self.assertIn("Nathan: هل تتذكر المفتاح؟ [#k1]", patched_dm)
        self.assertIn("- افحص الدرج => drawer_node", patched_dm)

    def test_tscn_multilang_subtrees_dedup_and_patching(self):
        from engines.godot.scene_parser import extract_tscn_entries, patch_tscn_text

        tscn_src = (
            '[gd_scene load_steps=2 format=2]\n'
            '[ext_resource path="res://scripts/flashback.gd" type="Script" id=1]\n\n'
            '[sub_resource type="Animation" id=1]\n'
            'tracks/0/path = NodePath("text:modulate")\n\n'
            '[node name="root" type="Control"]\n\n'
            '[node name="back_btn" type="Button" parent="."]\n'
            'text = "back"\n\n'
            '[node name="letter_a" type="Label" parent="."]\n'
            'text = "A"\n\n'
            '[node name="pronoun" type="Label" parent="."]\n'
            'text = "PRONOUN1"\n\n'
            '[node name="langs" type="Control" parent="."]\n\n'
            '[node name="0" type="Control" parent="langs"]\n'
            '[node name="lbl" type="RichTextLabel" parent="langs/0"]\n'
            'bbcode_text = "You remember [u]the mountains[/u]."\n'
            'text = "You remember the mountains."\n\n'
            '[node name="1" type="Control" parent="langs"]\n'
            '[node name="lbl" type="RichTextLabel" parent="langs/1"]\n'
            'bbcode_text = "Recuerdas las montañas."\n'
            'text = "Recuerdas las montañas."\n\n'
            '[node name="2" type="Control" parent="langs"]\n'
            '[node name="lbl" type="RichTextLabel" parent="langs/2"]\n'
            'bbcode_text = "你想起了群山。"\n'
            'text = "你想起了群山。"\n'
        )
        spans = extract_tscn_entries(tscn_src, covered_strings={"back"})
        vals = [s.value for s in spans]
        self.assertEqual(vals, ["You remember [u]the mountains[/u].", "You remember the mountains."])

        patched = patch_tscn_text(
            tscn_src,
            spans,
            {0: "تتذكر [u]الجبال[/u].", 1: "تتذكر الجبال."},
        )
        self.assertIn('bbcode_text = "تتذكر [u]الجبال[/u]."', patched)
        self.assertIn('text = "تتذكر الجبال."', patched)
        self.assertIn('bbcode_text = "Recuerdas las montañas."', patched)
        self.assertIn('text = "back"', patched)
        self.assertIn('tracks/0/path = NodePath("text:modulate")', patched)

    def test_godot3_exported_pck_end_to_end_overrides_dedup_fonts_autoload_and_rollback(self):
        from engines.godot.gdscript_parser import build_gdc_bytecode_blob, parse_gdc_bytecode
        from engines.godot.pck_parser import (
            build_godot_pck_blob,
            build_godot_translation_rsrc_blob,
            extract_translation_resource_entries,
            parse_pck_header_and_entries,
            read_pck_entry_bytes,
        )

        def _make_ecfg_binary() -> bytes:
            entries = [
                ("application/config/name", "PurrClone"),
                ("autoload/Language", "*res://scripts/language.gd"),
                ("locale/translations", "res://ui_translations.en.translation"),
            ]
            buf = bytearray(b"ECFG")
            buf.extend(struct.pack("<I", len(entries)))
            for k, v in entries:
                kb = k.encode("utf-8")
                buf.extend(struct.pack("<I", len(kb)))
                buf.extend(kb)
                vb_str = v.encode("utf-8") + b"\x00"
                vdata = struct.pack("<II", 4, len(vb_str)) + vb_str
                buf.extend(struct.pack("<I", len(vdata)))
                buf.extend(vdata)
            return bytes(buf)

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "PurrClone.exe")
            pck_path = os.path.join(tmp, "PurrClone.pck")
            with open(exe_path, "wb") as f:
                f.write(_make_minimal_x86_pe())

            ui_en = build_godot_translation_rsrc_blob(
                locale="en",
                messages={"MAIN_READY": "Click to continue", "UI_QUIT": "Quit"},
                optimized=True,
                godot_version=(3, 4, 4),
                compress_smaz=True,
            )
            tokens = bytes([0x01, 0x04])
            all_en = build_gdc_bytecode_blob(
                ["Node"], ["screwdriver", "numa_crying", "Hello, {bio.role_model}!"], tokens=tokens
            )
            all_es = build_gdc_bytecode_blob(
                ["Node"], ["screwdriver", "numa_crying", "¡Hola, {bio.role_model}!"], tokens=tokens
            )
            all_ru = build_gdc_bytecode_blob(
                ["Node"], ["screwdriver", "numa_crying", "Привет, {bio.role_model}!"], tokens=tokens
            )
            dead_gdc = build_gdc_bytecode_blob(
                ["Node"], ["Unused backup dialogue line."], tokens=tokens
            )
            intro_tscn = (
                '[gd_scene load_steps=2 format=2]\n'
                '[ext_resource path="res://scripts/dialog/all_dialog.gd" type="Script" id=1]\n'
                '[node name="intro" type="Control"]\n'
                '[node name="sub1" type="Label" parent="."]\n'
                'text = "A peaceful afternoon."\n'
                '[node name="sub2" type="Label" parent="."]\n'
                'text = "Follow the sound."\n'
            ).encode("utf-8")
            backup_tscn = (
                '[gd_scene load_steps=2 format=2]\n'
                '[ext_resource path="res://scripts/dialog/dead_backup.gd" type="Script" id=1]\n'
                '[node name="bak" type="Control"]\n'
                '[node name="lbl" type="Label" parent="."]\n'
                'text = "Old unused screen."\n'
            ).encode("utf-8")
            temp_tscn = (
                '[gd_scene load_steps=1 format=2]\n'
                '[node name="tmp" type="Label"]\n'
                'text = "Temporary test label."\n'
            ).encode("utf-8")
            dyn_tres = (
                '[gd_resource type="DynamicFont" load_steps=2 format=2]\n'
                '[ext_resource path="res://assets/fonts/FontA.ttf" type="DynamicFontData" id=1]\n'
                '[resource]\n'
                'size = 22\n'
                'font_data = ExtResource( 1 )\n'
            ).encode("utf-8")

            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://project.binary": _make_ecfg_binary(),
                            "res://ui_translations.en.translation": ui_en,
                            "res://scripts/dialog/all_dialog.gdc": all_en,
                            "res://scripts/dialog/all_dialog_es.gdc": all_es,
                            "res://scripts/dialog/all_dialog_ru.gdc": all_ru,
                            "res://scripts/dialog/dead_backup.gdc": dead_gdc,
                            "res://scenes/intro.tscn": intro_tscn,
                            "res://dialog_backup.tscn": backup_tscn,
                            "res://temp.tscn": temp_tscn,
                            "res://assets/fonts/FontA.ttf": b"FAKE_TTF_A",
                            "res://assets/fonts/FontB.otf": b"FAKE_OTF_B",
                            "res://themes/dialog_font.tres": dyn_tres,
                        },
                        pack_format_version=1,
                        godot_version=(3, 4, 4),
                    )
                )
            orig_pck_sha = compute_sha256(pck_path)

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Click to continue", "اضغط للمتابعة")
                    .replace("Quit", "خروج")
                    .replace("Hello", "مرحباً")
                    .replace("A peaceful afternoon.", "ظهيرة هادئة.")
                    .replace("Follow the sound.", "اتبع الصوت.")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            sel_rels = {c.relative_path for c in rep.selected_files}
            self.assertIn("PurrClone.pck::res://ui_translations.en.translation", sel_rels)
            self.assertIn("PurrClone.pck::res://scripts/dialog/all_dialog.gdc", sel_rels)
            self.assertIn("PurrClone.pck::res://scenes/intro.tscn", sel_rels)
            self.assertFalse(any("dead_backup.gdc" in r for r in sel_rels))
            self.assertFalse(any("temp.tscn" in r for r in sel_rels))
            self.assertFalse(any("dialog_backup.tscn" in r for r in sel_rels))

            # التحقق من سلامة الأصل 100%
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

            ar_trans = os.path.join(tmp, "arabic_l10n", "ui_translations.ar.translation")
            ar_po = os.path.join(tmp, "arabic_l10n", "ui_translations.ar.po")
            ov_en_trans = os.path.join(tmp, "arabic_l10n", "_pck_overrides", "ui_translations.en.translation")
            ov_gdc = os.path.join(tmp, "arabic_l10n", "_pck_overrides", "scripts", "dialog", "all_dialog.gdc")
            ov_tscn = os.path.join(tmp, "arabic_l10n", "_pck_overrides", "scenes", "intro.tscn")
            autoload_gd = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            patch_pck = os.path.join(tmp, "arabic_l10n", "arabic_patch.pck")
            override_cfg = os.path.join(tmp, "override.cfg")

            for p in (ar_trans, ar_po, ov_en_trans, ov_gdc, ov_tscn, autoload_gd, patch_pck, override_cfg):
                self.assertTrue(os.path.isfile(p), f"Missing output file: {p}")

            with open(override_cfg, "r", encoding="utf-8") as f:
                cfg_txt = f.read()
            self.assertIn("[autoload]", cfg_txt)
            self.assertIn('ArabicL10n="*res://arabic_l10n/arabic_autoload.gd"', cfg_txt)
            self.assertNotIn("_pck_overrides", cfg_txt)
            self.assertIn("res://arabic_l10n/ui_translations.ar.translation", cfg_txt)

            patch_info = parse_pck_header_and_entries(patch_pck)
            self.assertIsNotNone(patch_info)
            p_by_res = {e.res_path: e for e in patch_info.entries}
            for expected_res in (
                "res://ui_translations.en.translation",
                "res://scripts/dialog/all_dialog.gdc",
                "res://scenes/intro.tscn",
                "res://assets/fonts/FontA.ttf",
                "res://assets/fonts/FontB.otf",
                "res://arabic_l10n/arabic_autoload.gd",
            ):
                self.assertIn(expected_res, p_by_res)

            # التحقق من إزالة التكرار للخطوط داخل arabic_patch.pck
            self.assertEqual(
                p_by_res["res://assets/fonts/FontA.ttf"].offset,
                p_by_res["res://assets/fonts/FontB.otf"].offset,
            )

            # التحقق من محتوى .translation و .gdc داخل arabic_patch.pck
            patched_tr_parsed = extract_translation_resource_entries(
                read_pck_entry_bytes(patch_info, p_by_res["res://ui_translations.en.translation"])
            )
            self.assertRegex("\n".join(v for _, v in patched_tr_parsed[1]), r"[\uFE70-\uFEFF]")
            patched_gdc_parsed = parse_gdc_bytecode(
                read_pck_entry_bytes(patch_info, p_by_res["res://scripts/dialog/all_dialog.gdc"])
            )
            self.assertIsNotNone(patched_gdc_parsed)
            self.assertEqual(patched_gdc_parsed.constants[0].value, "screwdriver")
            self.assertIn("{bio.role_model}", patched_gdc_parsed.constants[2].value)
            self.assertRegex(patched_gdc_parsed.constants[2].value, r"[\uFE70-\uFEFF]")

            # Rollback الكامل
            _, rb_warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(rb_warnings, [])
            for p in (ar_trans, ar_po, ov_en_trans, ov_gdc, ov_tscn, autoload_gd, patch_pck, override_cfg):
                self.assertFalse(os.path.exists(p), f"File survived rollback: {p}")
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

    def test_godot_dotted_placeholders_protection_and_shaping(self):
        from engines.godot.scanner import is_translatable_value as godot_translatable

        self.assertFalse(godot_translatable("k", "{bio.role_model}"))
        line = "Meet {bio.role_model} at level {player.level:d}!"
        masked = mask_line(line)
        self.assertIn("{bio.role_model}", masked.placeholders)
        self.assertIn("{player.level:d}", masked.placeholders)
        unmasked, repairs = unmask_line(
            masked.masked.replace("Meet", "قابل").replace("at level", "في المستوى"),
            masked.placeholders,
            masked.lead_ws,
            masked.trail_ws,
        )
        self.assertEqual(repairs, 0)
        self.assertEqual(verify_placeholders(masked.placeholders, unmasked), [])
        shaped = process_text(unmasked)
        self.assertIn("{bio.role_model}", shaped)
        self.assertIn("{player.level:d}", shaped)

    def test_godot_autoload_unconditional_fallback_and_guard_v3_and_v4(self):
        import tempfile
        from core.models import EngineInfo
        from engines.godot.injector import ARABIC_AUTOLOAD_GD, ARABIC_DIR_NAME, GodotInjector

        injector = GodotInjector()
        slots = [
            "font",
            "normal_font",
            "bold_font",
            "italics_font",
            "bold_italics_font",
            "mono_font",
        ]

        with tempfile.TemporaryDirectory() as tmp3:
            eng3 = EngineInfo(engine_name="Godot 3", supported=True, game_dir=tmp3)
            res3 = injector._deploy_runtime_autoload(
                eng3,
                font_res_path="res://arabic_l10n/arabic_font.tres",
                raw_font_res_path="res://arabic_l10n/IBMPlexSansArabic-Regular.ttf",
                custom_theme_res_path="res://themes/ui_theme.tres",
                pck_font_paths=["res://assets/fonts/Krub-ExtraLight.ttf"],
                pck_dynamic_font_tres_paths=["res://themes/ui_font_24.tres"],
                has_game_autoloads=True,
            )
            self.assertEqual(res3, f"res://{ARABIC_DIR_NAME}/{ARABIC_AUTOLOAD_GD}")
            gd3_path = os.path.join(tmp3, ARABIC_DIR_NAME, ARABIC_AUTOLOAD_GD)
            with open(gd3_path, "r", encoding="utf-8") as fh:
                gd3 = fh.read()
            self.assertIn("func _ensure_dynamic_font_arabic(", gd3)
            self.assertNotIn("get_fallback_count() == 0", gd3)
            self.assertIn("df.add_fallback(_ar_font_data)", gd3)
            self.assertIn("func _patch_theme_fonts(", gd3)
            self.assertIn("language_changed", gd3)
            self.assertIn("func _process(delta):", gd3)
            for slot in slots:
                self.assertIn(f'"{slot}"', gd3)

        with tempfile.TemporaryDirectory() as tmp4:
            eng4 = EngineInfo(
                engine_name="Godot 4",
                supported=True,
                game_dir=tmp4,
                requires_arabic_shaping=False,
            )
            res4 = injector._deploy_runtime_autoload(
                eng4,
                font_res_path="res://arabic_l10n/IBMPlexSansArabic-Regular.ttf",
                raw_font_res_path="res://arabic_l10n/IBMPlexSansArabic-Regular.ttf",
                custom_theme_res_path="res://themes/ui_theme.tres",
                pck_font_paths=["res://assets/fonts/MainFont.ttf"],
                pck_dynamic_font_tres_paths=["res://themes/ui_theme.tres"],
                has_game_autoloads=True,
            )
            self.assertEqual(res4, f"res://{ARABIC_DIR_NAME}/{ARABIC_AUTOLOAD_GD}")
            gd4_path = os.path.join(tmp4, ARABIC_DIR_NAME, ARABIC_AUTOLOAD_GD)
            with open(gd4_path, "r", encoding="utf-8") as fh:
                gd4 = fh.read()
            self.assertIn("func _ensure_font_arabic(", gd4)
            self.assertIn("FontVariation", gd4)
            self.assertIn("func _patch_theme_fonts(", gd4)
            self.assertIn("language_changed", gd4)
            self.assertIn("func _process(delta: float)", gd4)
            for slot in slots:
                self.assertIn(f'"{slot}"', gd4)

    def test_godot_standalone_script_filter_rejects_native_language_labels(self):
        from engines.godot.gdscript_parser import is_safe_standalone_script_string

        for native_label in (
            "español (españa)",
            "français",
            "português (brasil)",
            "norsk (bokmål)",
        ):
            self.assertFalse(
                is_safe_standalone_script_string(native_label),
                msg=f"Should reject native language label: {native_label}",
            )
        self.assertTrue(is_safe_standalone_script_string("Press any button to continue."))

    def test_gdc_and_gd_token_context_protects_node_lookups_match_anims_and_shared_constants(self):
        from core.models import EngineInfo
        from engines.godot.gdscript_parser import (
            build_gdc_bytecode_blob,
            extract_translatable_gd_entries,
            extract_translatable_gdc_entries,
        )
        from engines.godot.injector import ARABIC_AUTOLOAD_GD, ARABIC_DIR_NAME, GodotInjector
        from engines.godot.pck_parser import build_godot_pck_blob, parse_pck_header_and_entries

        identifiers = [
            "spot", "name", "add_phrase", "find_node", "get_node",
            "animation_player", "play", "change_bus_volume", "AudioServer",
            "get_bus_index", "connect", "emit_signal", "x", "d",
            "npc_reference", "npc_references", "phrase_text", "PlayGameButton",
            "text", "close_button", "chapter_name", "String", "description",
            "ui", "show_comment", "pressed", "self", "MyHandler",
        ]
        id_idx = {nm: idx for idx, nm in enumerate(identifiers)}
        constants = [
            "Albert",                                           # 0 (1-byte 0x02!)
            "Bar",                                              # 1
            "Buttons and Labels",                               # 2
            "Pointer",                                          # 3
            "Solvers",                                          # 4
            "Bags",                                             # 5
            "Edward",                                           # 6
            "Oberon",                                           # 7
            "Title",                                            # 8
            "Welcome to the forest.",                           # 9
            "Intro",                                            # 10
            "New Anim",                                         # 11
            "Master",                                           # 12
            "Effects",                                          # 13
            "MyHandler",                                        # 14
            "Done",                                             # 15
            "anim finished!",                                   # 16
            "Ready",                                            # 17
            "First",                                            # 18
            "Second",                                           # 19
            "Key",                                              # 20
            "Sebastian",                                        # 21
            "Edmund",                                           # 22
            "NEW GAME",                                         # 23
            "CONTINUE",                                         # 24
            "Close",                                            # 25
            "Prologue",                                         # 26
            "Two bags filled with coins and gems.",             # 27
            "This clue has been added to the Thinking Panel.",  # 28
            "pressed",                                          # 29
        ]

        def enc(t: int, d: int = 0) -> bytes:
            if t in (1, 2) and d == 0:
                return bytes([t])
            if d:
                return struct.pack("<I", (t & 0x7F) | 0x80 | (d << 8))
            return bytes([t])

        def tid(name: str) -> bytes:
            return enc(1, id_idx[name])

        def tconst(idx: int) -> bytes:
            return enc(2, idx)

        NL = enc(89)
        TOK_IN, TOK_EQ, TOK_ASSIGN = enc(6), enc(7), enc(23)
        TOK_LBR, TOK_RBR = enc(76), enc(77)
        TOK_LCU, TOK_RCU = enc(78), enc(79)
        TOK_LPR, TOK_RPR = enc(80), enc(81)
        TOK_COMMA, TOK_DOT, TOK_COLON, TOK_DOLLAR = enc(82), enc(84), enc(86), enc(87)
        TOK_SELF, TOK_BTYPE_STR, TOK_BFUNC_PRINT = enc(3), enc(4, 4), struct.pack("<I", 5 | 0x80 | (63 << 8))

        tok_buf = bytearray()
        # match spot.name: "Albert": add_phrase(spot, "Albert")  (const[0] shared across match + call!)
        tok_buf += enc(47) + tid("spot") + TOK_DOT + tid("name") + TOK_COLON + NL
        tok_buf += tconst(0) + TOK_COLON + tid("add_phrase") + TOK_LPR + tid("spot") + TOK_COMMA + tconst(0) + TOK_RPR + NL
        # "Bags": pass
        tok_buf += tconst(5) + TOK_COLON + enc(45) + NL
        # "Edward", "Oberon": pass
        tok_buf += tconst(6) + TOK_COMMA + tconst(7) + TOK_COLON + enc(45) + NL
        # find_node("Bar"), find_node("Buttons and Labels"), get_node("Pointer"), $"Solvers"
        tok_buf += tid("find_node") + TOK_LPR + tconst(1) + TOK_RPR + NL
        tok_buf += tid("find_node") + TOK_LPR + tconst(2) + TOK_RPR + NL
        tok_buf += tid("get_node") + TOK_LPR + tconst(3) + TOK_RPR + NL
        tok_buf += TOK_DOLLAR + tconst(4) + NL
        # {"Title": "Welcome to the forest."}
        tok_buf += enc(59) + tid("d") + TOK_ASSIGN + TOK_LCU + tconst(8) + TOK_COLON + tconst(9) + TOK_RCU + NL
        # animation_player.play("Intro"), animation_player.play("New Anim")
        tok_buf += tid("animation_player") + TOK_DOT + tid("play") + TOK_LPR + tconst(10) + TOK_RPR + NL
        tok_buf += tid("animation_player") + TOK_DOT + tid("play") + TOK_LPR + tconst(11) + TOK_RPR + NL
        # change_bus_volume("Master"), AudioServer.get_bus_index("Effects")
        tok_buf += tid("change_bus_volume") + TOK_LPR + tconst(12) + TOK_RPR + NL
        tok_buf += tid("AudioServer") + TOK_DOT + tid("get_bus_index") + TOK_LPR + tconst(13) + TOK_RPR + NL
        # connect("pressed", self, "MyHandler"), emit_signal("Done"), print("anim finished!")
        tok_buf += tid("connect") + TOK_LPR + tconst(29) + TOK_COMMA + TOK_SELF + TOK_COMMA + tconst(14) + TOK_RPR + NL
        tok_buf += tid("emit_signal") + TOK_LPR + tconst(15) + TOK_RPR + NL
        tok_buf += TOK_BFUNC_PRINT + TOK_LPR + tconst(16) + TOK_RPR + NL
        # if x == "Ready": pass ; if x in ["First", "Second"]: pass ; d["Key"]
        tok_buf += enc(38) + tid("x") + TOK_EQ + tconst(17) + TOK_COLON + enc(45) + NL
        tok_buf += enc(38) + tid("x") + TOK_IN + TOK_LBR + tconst(18) + TOK_COMMA + tconst(19) + TOK_RBR + TOK_COLON + enc(45) + NL
        tok_buf += tid("d") + TOK_LBR + tconst(20) + TOK_RBR + NL
        # spot.npc_reference = "Oberon", const npc_references = ["Edward", "Oberon"], var phrase_text = ["Sebastian", "Edmund"]
        tok_buf += tid("spot") + TOK_DOT + tid("npc_reference") + TOK_ASSIGN + tconst(7) + NL
        tok_buf += enc(58) + tid("npc_references") + TOK_ASSIGN + TOK_LBR + tconst(6) + TOK_COMMA + tconst(7) + TOK_RBR + NL
        tok_buf += enc(59) + tid("phrase_text") + TOK_ASSIGN + TOK_LBR + tconst(21) + TOK_COMMA + tconst(22) + TOK_RBR + NL
        # Safe UI/text assignments & calls:
        tok_buf += TOK_DOLLAR + tid("PlayGameButton") + TOK_DOT + tid("text") + TOK_ASSIGN + tconst(23) + NL
        tok_buf += TOK_DOLLAR + tid("PlayGameButton") + TOK_DOT + tid("text") + TOK_ASSIGN + tconst(24) + NL
        tok_buf += tid("close_button") + TOK_DOT + tid("text") + TOK_ASSIGN + tconst(25) + NL
        tok_buf += enc(58) + tid("chapter_name") + TOK_COLON + TOK_BTYPE_STR + TOK_ASSIGN + tconst(26) + NL
        tok_buf += tid("spot") + TOK_DOT + tid("description") + TOK_ASSIGN + tconst(27) + NL
        tok_buf += tid("ui") + TOK_DOT + tid("show_comment") + TOK_LPR + tconst(28) + TOK_RPR + NL
        tok_buf += enc(96)

        main_gdc = build_gdc_bytecode_blob(identifiers, constants, tokens=bytes(tok_buf), version=13)
        analytics_gdc = build_gdc_bytecode_blob(
            ["post_event"],
            ["Game launched", "wrong solution"],
            tokens=enc(1, 0) + TOK_LPR + tconst(0) + TOK_RPR + NL + enc(96),
            version=13,
        )

        with tempfile.TemporaryDirectory() as tmp:
            pck_path = os.path.join(tmp, "ctx_test.pck")
            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://ui_main.gdc": main_gdc,
                            "res://analytics.gdc": analytics_gdc,
                        },
                        pack_format_version=1,
                        godot_version=(3, 4, 4),
                    )
                )
            pck_info = parse_pck_header_and_entries(pck_path)
            by_path = {e.res_path: e for e in pck_info.entries}

            _, gdc_items, used_diff = extract_translatable_gdc_entries(pck_info, by_path["res://ui_main.gdc"])
            self.assertFalse(used_diff)
            gdc_vals = [v for _, _, v in gdc_items]
            self.assertEqual(
                set(gdc_vals),
                {
                    "Welcome to the forest.",
                    "NEW GAME",
                    "CONTINUE",
                    "Close",
                    "Prologue",
                    "Two bags filled with coins and gems.",
                    "This clue has been added to the Thinking Panel.",
                },
            )
            _, analytics_items, _ = extract_translatable_gdc_entries(pck_info, by_path["res://analytics.gdc"])
            self.assertEqual(analytics_items, [])

        gd_src = (
            "extends Control\n"
            'const npc_references: Array[String] = ["Edward", "Oberon"]\n'
            'var phrase_text: Array = ["Sebastian"]\n'
            "func _ready():\n"
            '\tconnect("pressed", self, "MyHandler")\n'
            '\t$Tween.interpolate_property(self, "rect_position", Vector2.ZERO, Vector2.ONE, 0.2)\n'
            '\t$AnimationPlayer.play("New Anim")\n'
            '\tAudioServer.get_bus_index("Master")\n'
            '\tmatch name:\n'
            '\t\t"Bags":\n'
            '\t\t\tpass\n'
            '\tif x == "Ready" or x in ["First", "Second"]:\n'
            '\t\tpass\n'
            '\tspot.npc_reference = "Edward"\n'
            '\t$PlayGameButton.text = "CONTINUE"\n'
            '\tclose_button.text = "Close"\n'
            '\tvar s = tr("Options")\n'
            '\tspot.description = "Two bags filled with coins and gems."\n'
        )
        _, gd_items, _, _ = extract_translatable_gd_entries(None, "res://scripts/ui.gd", raw_text=gd_src)
        gd_vals = [v for _, _, v in gd_items]
        self.assertEqual(
            set(gd_vals),
            {
                "CONTINUE",
                "Close",
                "Options",
                "Two bags filled with coins and gems.",
            },
        )

        # التحقق من وجود حماية is_instance_valid في arabic_autoload.gd لـ Godot 3 و 4
        injector = GodotInjector()
        for eng_name in ("Godot 3", "Godot 4"):
            with tempfile.TemporaryDirectory() as tmp_auto:
                eng = EngineInfo(
                    engine_name=eng_name,
                    supported=True,
                    game_dir=tmp_auto,
                    requires_arabic_shaping=(eng_name == "Godot 3"),
                )
                injector._deploy_runtime_autoload(
                    eng,
                    font_res_path="res://arabic_l10n/IBMPlexSansArabic-Regular.ttf",
                    raw_font_res_path="res://arabic_l10n/IBMPlexSansArabic-Regular.ttf",
                    has_game_autoloads=True,
                )
                with open(os.path.join(tmp_auto, ARABIC_DIR_NAME, ARABIC_AUTOLOAD_GD), "r", encoding="utf-8") as fh:
                    autoload_txt = fh.read()
                self.assertIn("is_instance_valid(root)", autoload_txt)
                self.assertIn("is_instance_valid(node)", autoload_txt)


class GodotPckV3V4AndDialogicTests(unittest.TestCase):
    """اختبارات حزم Godot 4.5–4.7+ (PCK v3/v4) وحوارات Dialogic والخطوط المستوردة."""

    def test_godot_pck_v3_and_v4_standalone_embedded_and_encrypted_dir(self):
        from engines.godot.pck_parser import (
            PCK_MAGIC,
            _PACK_DIR_ENCRYPTED_FLAG,
            _PACK_REL_FILEBASE_FLAG,
            build_godot_pck_blob,
            parse_pck_header_and_entries,
            read_pck_entry_bytes,
        )

        shared_blob = b"IDENTICAL_RESOURCE_PAYLOAD_" * 5
        files = {
            "res://data/a.txt": b"Hello Godot 4.7",
            "res://data/b_dup.txt": shared_blob,
            "res://data/c_dup.txt": shared_blob,
            "data/empty.txt": b"",
        }

        with tempfile.TemporaryDirectory() as tmp:
            for fmt_ver, godot_ver in ((3, (4, 5, 1)), (4, (4, 7, 1))):
                standalone_path = os.path.join(tmp, f"game_v{fmt_ver}.pck")
                standalone_blob = build_godot_pck_blob(
                    files,
                    pack_format_version=fmt_ver,
                    godot_version=godot_ver,
                )
                self.assertEqual(standalone_blob[:4], PCK_MAGIC)
                with open(standalone_path, "wb") as f:
                    f.write(standalone_blob)

                embedded_path = os.path.join(tmp, f"game_v{fmt_ver}.exe")
                embedded_blob = build_godot_pck_blob(
                    files,
                    pack_format_version=fmt_ver,
                    godot_version=godot_ver,
                    embedded_exe_prefix=_make_minimal_x64_pe() + (b"\x90" * 512),
                )
                with open(embedded_path, "wb") as f:
                    f.write(embedded_blob)

                for container_path, expected_embedded in (
                    (standalone_path, False),
                    (embedded_path, True),
                ):
                    info = parse_pck_header_and_entries(container_path)
                    self.assertIsNotNone(info)
                    self.assertEqual(info.is_embedded, expected_embedded)
                    self.assertEqual(info.pack_format_version, fmt_ver)
                    self.assertEqual((info.godot_major, info.godot_minor, info.godot_patch), godot_ver)
                    self.assertTrue(info.flags & _PACK_REL_FILEBASE_FLAG)
                    self.assertEqual(info.files_base, 112)
                    self.assertGreater(info.dir_offset, info.files_base)
                    self.assertEqual(info.dir_offset % 16, 0)
                    self.assertFalse(info.dir_encrypted)

                    by_res = {e.res_path: e for e in info.entries}
                    self.assertEqual(
                        set(by_res.keys()),
                        {
                            "res://data/a.txt",
                            "res://data/b_dup.txt",
                            "res://data/c_dup.txt",
                            "res://data/empty.txt",
                        },
                    )
                    self.assertEqual(by_res["res://data/b_dup.txt"].offset, by_res["res://data/c_dup.txt"].offset)
                    for rp, expected_bytes in {
                        "res://data/a.txt": files["res://data/a.txt"],
                        "res://data/b_dup.txt": shared_blob,
                        "res://data/c_dup.txt": shared_blob,
                        "res://data/empty.txt": b"",
                    }.items():
                        self.assertEqual(read_pck_entry_bytes(info, by_res[rp]), expected_bytes)

            enc_v4_path = os.path.join(tmp, "encrypted_v4.pck")
            enc_hdr = bytearray(
                build_godot_pck_blob(
                    {"res://data/a.txt": b"secret"},
                    pack_format_version=4,
                    godot_version=(4, 7, 1),
                )
            )
            struct.pack_into("<I", enc_hdr, 20, _PACK_DIR_ENCRYPTED_FLAG | _PACK_REL_FILEBASE_FLAG)
            with open(enc_v4_path, "wb") as f:
                f.write(enc_hdr)

            enc_info = parse_pck_header_and_entries(enc_v4_path)
            self.assertIsNotNone(enc_info)
            self.assertTrue(enc_info.dir_encrypted)
            self.assertEqual(enc_info.entries, [])

    def test_godot47_pck_v4_dialogic_dtl_addons_filter_imported_fonts_and_rollback(self):
        from engines.godot.pck_parser import (
            build_godot_pck_blob,
            parse_pck_header_and_entries,
            read_pck_entry_bytes,
        )

        def _make_ecfg_v4() -> bytes:
            entries = [
                ("application/config/name", "The Outplace"),
                ("autoload/Dialogic", "*uid://ds2q0uclmolvu"),
                ("autoload/Keychain", "*uid://dgiia2xg7fsud"),
            ]
            buf = bytearray(b"ECFG")
            buf.extend(struct.pack("<I", len(entries)))
            for k, v in entries:
                kb = k.encode("utf-8")
                buf.extend(struct.pack("<I", len(kb)))
                buf.extend(kb)
                vb = v.encode("utf-8") + b"\x00"
                vdata = struct.pack("<II", 4, len(vb)) + vb
                buf.extend(struct.pack("<I", len(vdata)))
                buf.extend(vdata)
            return bytes(buf)

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "The Outplace.exe")
            pck_path = os.path.join(tmp, "The Outplace.pck")
            with open(exe_path, "wb") as f:
                f.write(_make_minimal_x64_pe())

            report_dtl = (
                "Do you want to report this as an anomaly?\n"
                "- Yes\n"
                '\t[signal arg="report_object"]\n'
                "- No\n"
            ).encode("utf-8")
            librarian_dtl = (
                "join Librarian center\n"
                "Librarian: If you look closely, you will see it.\n"
            ).encode("utf-8")
            addon_en_po = (
                'msgid ""\n'
                'msgstr ""\n'
                '"Language: en\\n"\n\n'
                'msgid "OK"\n'
                'msgstr "OK"\n'
            ).encode("utf-8")
            addon_el_po = (
                'msgid ""\n'
                'msgstr ""\n'
                '"Language: el_GR\\n"\n\n'
                'msgid "OK"\n'
                'msgstr "Εντάξει"\n'
            ).encode("utf-8")
            font_import = (
                "[remap]\n\n"
                'importer="font_data_dynamic"\n'
                'type="FontFile"\n'
                'path="res://.godot/imported/PixeloidSans.ttf-abc.fontdata"\n'
            ).encode("utf-8")

            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://project.binary": _make_ecfg_v4(),
                            "res://data/timelines/report_object.dtl": report_dtl,
                            "res://data/timelines/librarian.dtl": librarian_dtl,
                            "res://addons/keychain/translations/en.po": addon_en_po,
                            "res://addons/keychain/translations/el_GR.po": addon_el_po,
                            "res://assets/font/PixeloidSans.ttf.import": font_import,
                        },
                        pack_format_version=4,
                        godot_version=(4, 7, 1),
                    )
                )
            orig_pck_sha = compute_sha256(pck_path)

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace(
                        "Do you want to report this as an anomaly?",
                        "هل تريد الإبلاغ عن هذا كشذوذ؟",
                    )
                    .replace("Yes", "نعم")
                    .replace("No", "لا")
                    .replace(
                        "If you look closely, you will see it.",
                        "إذا نظرت عن كثب، فستراه.",
                    )
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "Godot 4")
            self.assertEqual(rep.engine.scripting_backend, "GDScript (4.7.1)")
            self.assertFalse(rep.engine.requires_arabic_shaping)

            sel_rels = {c.relative_path for c in rep.selected_files}
            self.assertEqual(
                sel_rels,
                {
                    "The Outplace.pck::res://data/timelines/report_object.dtl",
                    "The Outplace.pck::res://data/timelines/librarian.dtl",
                },
            )
            self.assertFalse(any("addons/keychain" in r for r in sel_rels))
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

            patch_pck = os.path.join(tmp, "arabic_l10n", "arabic_patch.pck")
            autoload_gd = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            override_cfg = os.path.join(tmp, "override.cfg")
            font_ttf = os.path.join(tmp, "arabic_l10n", "NotoKufiArabic-Regular.ttf")
            for expected_path in (patch_pck, autoload_gd, override_cfg, font_ttf):
                self.assertTrue(os.path.isfile(expected_path), f"Missing output: {expected_path}")

            patch_info = parse_pck_header_and_entries(patch_pck)
            self.assertIsNotNone(patch_info)
            self.assertEqual(patch_info.pack_format_version, 4)
            p_by_res = {e.res_path: e for e in patch_info.entries}
            self.assertIn("res://data/timelines/report_object.dtl", p_by_res)
            self.assertIn("res://data/timelines/librarian.dtl", p_by_res)
            self.assertNotIn("res://assets/font/PixeloidSans.ttf", p_by_res)

            patched_report = read_pck_entry_bytes(
                patch_info, p_by_res["res://data/timelines/report_object.dtl"]
            ).decode("utf-8")
            self.assertIn("هل تريد الإبلاغ عن هذا كشذوذ؟", patched_report)
            self.assertIn("- نعم", patched_report)
            self.assertIn("- لا", patched_report)
            self.assertIn('\t[signal arg="report_object"]', patched_report)

            patched_librarian = read_pck_entry_bytes(
                patch_info, p_by_res["res://data/timelines/librarian.dtl"]
            ).decode("utf-8")
            self.assertIn("join Librarian center", patched_librarian)
            self.assertIn("Librarian: إذا نظرت عن كثب، فستراه.", patched_librarian)

            with open(autoload_gd, "r", encoding="utf-8") as fh:
                gd_txt = fh.read()
            self.assertIn("load_dynamic_font", gd_txt)
            self.assertIn("Array[Font]", gd_txt)
            self.assertIn("ThemeDB", gd_txt)
            self.assertIn("res://assets/font/PixeloidSans.ttf", gd_txt)
            patch_fn_body = gd_txt.split("func _patch_cached_fonts() -> void:", 1)[1].split("func _reapply_all()", 1)[0]
            self.assertNotIn("CACHE_MODE_REPLACE", patch_fn_body)

            _, rb_warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(rb_warnings, [])
            for expected_path in (patch_pck, autoload_gd, override_cfg, font_ttf):
                self.assertFalse(os.path.exists(expected_path), f"Survived rollback: {expected_path}")
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

    def test_godot47_binary_scn_remap_dch_po_generation_and_autoload_runtime(self):
        from engines.godot.pck_parser import (
            RSRC_MAGIC,
            _pack_rsrc_str,
            build_godot_pck_blob,
            parse_pck_header_and_entries,
            read_pck_entry_bytes,
        )

        def _build_minimal_godot4_scn_rsrc(nodes_spec) -> bytes:
            names: list = []
            name_map: dict = {}

            def _name_idx(s: str) -> int:
                if s not in name_map:
                    name_map[s] = len(names)
                    names.append(s)
                return name_map[s]

            variants_blobs: list = []

            def _add_variant(kind: str, val) -> int:
                idx = len(variants_blobs)
                if kind == "STRING":
                    variants_blobs.append(struct.pack("<I", 5) + _pack_rsrc_str(str(val)))
                elif kind == "STRING_NAME":
                    variants_blobs.append(struct.pack("<I", 44) + _pack_rsrc_str(str(val)))
                elif kind == "NODE_PATH":
                    variants_blobs.append(
                        struct.pack("<IHHI", 22, 1, 0, 0x80000000) + _pack_rsrc_str(str(val))
                    )
                elif kind == "PV2":
                    variants_blobs.append(struct.pack("<II4f", 37, 2, 0.0, 0.0, 10.0, 20.0))
                else:
                    raise ValueError(f"Unsupported test variant kind: {kind}")
                return idx

            nodes_ints: list = []
            for parent_idx, node_type, node_name, props in nodes_spec:
                t_idx = _name_idx(node_type)
                n_idx = _name_idx(node_name)
                nodes_ints.extend([parent_idx, -1 if parent_idx == -1 else 0, t_idx, n_idx, -1, len(props)])
                for prop_name, kind, val in props:
                    pn = _name_idx(prop_name)
                    pv = _add_variant(kind, val)
                    nodes_ints.extend([pn, pv])
                nodes_ints.append(0)

            hdr = bytearray()
            hdr.extend(RSRC_MAGIC)
            hdr.extend(struct.pack("<IIIII", 0, 0, 4, 7, 6))
            hdr.extend(_pack_rsrc_str("PackedScene"))
            hdr.extend(struct.pack("<Q", 0))  # importmd_ofs
            hdr.extend(struct.pack("<IQ", 3, 0))  # flags, uid
            hdr.extend(b"\x00" * (11 * 4))
            hdr.extend(struct.pack("<I", 1))
            hdr.extend(_pack_rsrc_str("_bundled"))
            hdr.extend(struct.pack("<II", 0, 1))
            hdr.extend(_pack_rsrc_str("local://PackedScene_test"))
            ofs_pos = len(hdr)
            hdr.extend(struct.pack("<Q", 0))
            body_ofs = len(hdr)
            struct.pack_into("<Q", hdr, ofs_pos, body_ofs)

            body = bytearray()
            body.extend(_pack_rsrc_str("PackedScene"))
            body.extend(struct.pack("<I", 1))
            body.extend(struct.pack("<II", 0, 26))  # _bundled: DICT
            body.extend(struct.pack("<I", 5))  # 5 dict entries

            body.extend(struct.pack("<I", 5) + _pack_rsrc_str("names"))
            body.extend(struct.pack("<II", 34, len(names)))
            for nm in names:
                body.extend(_pack_rsrc_str(nm))

            body.extend(struct.pack("<I", 5) + _pack_rsrc_str("variants"))
            body.extend(struct.pack("<II", 30, len(variants_blobs)))
            for vb in variants_blobs:
                body.extend(vb)

            body.extend(struct.pack("<I", 5) + _pack_rsrc_str("node_count"))
            body.extend(struct.pack("<Ii", 3, len(nodes_spec)))

            body.extend(struct.pack("<I", 5) + _pack_rsrc_str("nodes"))
            body.extend(struct.pack("<II", 32, len(nodes_ints)))
            for ni in nodes_ints:
                body.extend(struct.pack("<i", ni))

            body.extend(struct.pack("<I", 5) + _pack_rsrc_str("version"))
            body.extend(struct.pack("<Ii", 3, 3))

            body.extend(RSRC_MAGIC)
            return bytes(hdr) + bytes(body)

        def _make_ecfg_v4() -> bytes:
            entries = [
                ("application/config/name", "The Outplace"),
                ("autoload/Dialogic", "*uid://ds2q0uclmolvu"),
            ]
            buf = bytearray(b"ECFG")
            buf.extend(struct.pack("<I", len(entries)))
            for k, v in entries:
                kb = k.encode("utf-8")
                buf.extend(struct.pack("<I", len(kb)))
                buf.extend(kb)
                vb = v.encode("utf-8") + b"\x00"
                vdata = struct.pack("<II", 4, len(vb)) + vb
                buf.extend(struct.pack("<I", len(vdata)))
                buf.extend(vdata)
            return bytes(buf)

        menu_scn = _build_minimal_godot4_scn_rsrc(
            [
                (-1, "Control", "Menu", [("polygon", "PV2", None)]),
                (
                    0,
                    "Button",
                    "PlayButton",
                    [
                        ("theme_type_variation", "STRING_NAME", "FirstButton"),
                        ("focus_neighbor_top", "NODE_PATH", "../ExitButton"),
                        ("text", "STRING", "Play"),
                    ],
                ),
                (0, "Button", "ExitButton", [("text", "STRING", "Exit game")]),
                (0, "Control", "langs", []),
                (3, "Control", "0", []),
                (4, "Label", "lbl", [("text", "STRING", "Start now")]),
                (3, "Control", "1", []),
                (6, "Label", "lbl", [("text", "STRING", "Empezar ahora")]),
                (3, "Control", "2", []),
                (8, "Label", "lbl", [("text", "STRING", "现在开始")]),
            ]
        )
        controls_scn = _build_minimal_godot4_scn_rsrc(
            [
                (-1, "Control", "Controls", []),
                (0, "Button", "ReturnButton", [("text", "STRING", "Return")]),
            ]
        )
        addon_editor_scn = _build_minimal_godot4_scn_rsrc(
            [
                (-1, "Control", "Editor", []),
                (0, "Button", "AddonBtn", [("text", "STRING", "Addon Editor Button")]),
            ]
        )

        mayor_dch = (
            '{\n'
            '"@path": "res://addons/dialogic/Resources/character.gd",\n'
            '"@subpath": NodePath(""),\n'
            '&"color": Color(1, 1, 1, 1),\n'
            '&"display_name": "Mayor",\n'
            '&"scale": 1.0\n'
            '}\n'
        ).encode("utf-8")
        intro_dtl = b"Mayor: Welcome!\n"
        font_import = (
            "[remap]\n\n"
            'importer="font_data_dynamic"\n'
            'type="FontFile"\n'
            'path="res://.godot/imported/PixeloidSans.ttf-abc.fontdata"\n'
        ).encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "The Outplace.exe")
            pck_path = os.path.join(tmp, "The Outplace.pck")
            with open(exe_path, "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://project.binary": _make_ecfg_v4(),
                            "res://src/Menu/menu.tscn.remap": b'[remap]\n\npath="res://.godot/exported/133200997/export-abc-menu.scn"\n',
                            "res://.godot/exported/133200997/export-abc-menu.scn": menu_scn,
                            "res://src/Menu/controls.tscn.remap": b'[remap]\n\npath="res://.godot/exported/133200997/export-def-controls.scn"\n',
                            "res://.godot/exported/133200997/export-def-controls.scn": controls_scn,
                            "res://addons/dialogic/Editor/editor.tscn.remap": b'[remap]\n\npath="res://.godot/exported/133200997/export-999-editor.scn"\n',
                            "res://.godot/exported/133200997/export-999-editor.scn": addon_editor_scn,
                            "res://data/dialogic_characters/Mayor.dch": mayor_dch,
                            "res://data/timelines/intro.dtl": intro_dtl,
                            "res://assets/font/PixeloidSans.ttf.import": font_import,
                        },
                        pack_format_version=4,
                        godot_version=(4, 7, 1),
                    )
                )
            orig_pck_sha = compute_sha256(pck_path)

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Exit game", "خروج من اللعبة")
                    .replace("Start now", "ابدأ الآن")
                    .replace("Play", "لعب")
                    .replace("Return", "رجوع")
                    .replace("Mayor", "العمدة")
                    .replace("Welcome!", "أهلاً بكم!")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            sel_rels = {c.relative_path for c in rep.selected_files}
            self.assertEqual(
                sel_rels,
                {
                    "The Outplace.pck::res://src/Menu/menu.tscn.remap",
                    "The Outplace.pck::res://src/Menu/controls.tscn.remap",
                    "The Outplace.pck::res://data/dialogic_characters/Mayor.dch",
                    "The Outplace.pck::res://data/timelines/intro.dtl",
                },
            )
            self.assertFalse(any("addons/dialogic" in r or "export-999-editor" in r for r in sel_rels))
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

            menu_po = os.path.join(tmp, "arabic_l10n", "src", "Menu", "menu.ar.po")
            controls_po = os.path.join(tmp, "arabic_l10n", "src", "Menu", "controls.ar.po")
            dch_ov = os.path.join(tmp, "arabic_l10n", "_pck_overrides", "data", "dialogic_characters", "Mayor.dch")
            override_cfg = os.path.join(tmp, "override.cfg")
            autoload_gd = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            patch_pck = os.path.join(tmp, "arabic_l10n", "arabic_patch.pck")

            for p in (menu_po, controls_po, dch_ov, override_cfg, autoload_gd, patch_pck):
                self.assertTrue(os.path.isfile(p), f"Missing output file: {p}")

            with open(menu_po, "r", encoding="utf-8") as fh:
                menu_po_txt = fh.read()
            self.assertIn('"Language: ar\\n"', menu_po_txt)
            self.assertIn('msgid "Play"', menu_po_txt)
            self.assertIn('msgstr "لعب"', menu_po_txt)
            self.assertIn('msgid "Exit game"', menu_po_txt)
            self.assertIn('msgstr "الخروج من اللعبة"', menu_po_txt)
            self.assertIn('msgid "Start now"', menu_po_txt)
            self.assertNotIn("FirstButton", menu_po_txt)
            self.assertNotIn("Empezar ahora", menu_po_txt)
            self.assertNotIn("现在开始", menu_po_txt)

            with open(controls_po, "r", encoding="utf-8") as fh:
                controls_po_txt = fh.read()
            self.assertIn('msgid "Return"', controls_po_txt)
            self.assertIn('msgstr "رجوع"', controls_po_txt)

            with open(dch_ov, "r", encoding="utf-8") as fh:
                dch_txt = fh.read()
            self.assertIn('"@path": "res://addons/dialogic/Resources/character.gd"', dch_txt)
            self.assertIn('&"color": Color(1, 1, 1, 1)', dch_txt)
            self.assertIn('&"display_name": "العمدة"', dch_txt)

            patch_info = parse_pck_header_and_entries(patch_pck)
            self.assertIsNotNone(patch_info)
            p_by_res = {e.res_path: e for e in patch_info.entries}
            self.assertIn("res://data/dialogic_characters/Mayor.dch", p_by_res)
            self.assertIn("res://arabic_l10n/src/Menu/menu.ar.po", p_by_res)
            self.assertIn("res://arabic_l10n/src/Menu/controls.ar.po", p_by_res)
            self.assertEqual(
                read_pck_entry_bytes(patch_info, p_by_res["res://data/dialogic_characters/Mayor.dch"]).decode("utf-8"),
                dch_txt,
            )

            with open(override_cfg, "r", encoding="utf-8") as fh:
                cfg_txt = fh.read()
            self.assertIn("locale/translations=PackedStringArray(", cfg_txt)
            self.assertIn("res://arabic_l10n/src/Menu/menu.ar.po", cfg_txt)
            self.assertIn("res://arabic_l10n/src/Menu/controls.ar.po", cfg_txt)

            with open(autoload_gd, "r", encoding="utf-8") as fh:
                gd_txt = fh.read()
            init_body = gd_txt.split("func _init() -> void:", 1)[1].split("func _load_arabic_fonts()", 1)[0]
            self.assertIn('TranslationServer.set_locale("ar")', init_body)
            self.assertIn("_patched_font_refs", gd_txt)
            self.assertIn("_load_po_translation_fallback", gd_txt)
            self.assertIn("NOTIFICATION_TRANSLATION_CHANGED", gd_txt)

            _, rb_warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(rb_warnings, [])
            for p in (menu_po, controls_po, dch_ov, override_cfg, autoload_gd, patch_pck):
                self.assertFalse(os.path.exists(p), f"Survived rollback: {p}")
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)


class GodotThemeTscnPropsLegacyPckAndPoTemplateTests(unittest.TestCase):
    def test_godot_legacy_pack_format_0_detected_as_unsupported_godot(self):
        from engines.godot.pck_parser import build_godot_pck_blob, parse_pck_header_and_entries
        from engines.registry import detect_engine_adapter

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "LegacyGame.exe")
            blob = build_godot_pck_blob(
                {"res://menu.scn": b"RSRCdummy"},
                pack_format_version=0,
                godot_version=(1, 1, 0),
                embedded_exe_prefix=b"MZ" + b"\x00" * 126,
            )
            with open(exe_path, "wb") as f:
                f.write(blob)

            pck_info = parse_pck_header_and_entries(exe_path)
            self.assertIsNotNone(pck_info)
            self.assertEqual(pck_info.pack_format_version, 0)
            self.assertEqual(pck_info.godot_major, 1)

            adapter, eng = detect_engine_adapter(tmp)
            self.assertEqual(adapter.__class__.__name__, "GodotAdapter")
            self.assertEqual(eng.engine_name, "Godot 1.1")
            self.assertFalse(eng.supported)
            self.assertIn("DynamicFont", eng.unsupported_reason)

    def test_godot3_theme_patch_safe_binary_theme_preserved_and_custom_tscn_props(self):
        from engines.godot.pck_parser import build_godot_pck_blob
        from engines.godot.scene_parser import extract_tscn_entries, patch_tscn_text

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "FlappyLike.exe")
            pck_path = os.path.join(tmp, "FlappyLike.pck")
            with open(exe_path, "wb") as f:
                buf = bytearray(256)
                buf[0:2] = b"MZ"
                struct.pack_into("<I", buf, 0x3C, 0x80)
                buf[0x80:0x84] = b"PE\x00\x00"
                struct.pack_into("<H", buf, 0x84, 0x8664)
                f.write(buf)

            tscn_src = (
                '[gd_scene load_steps=2 format=2]\n\n'
                '[node name="TitleScreen" type="Control"]\n\n'
                '[node name="StartBtn" parent="." instance=ExtResource( 1 )]\n'
                'label = "Singleplayer"\n\n'
                '[node name="OptionsBtn" parent="." instance=ExtResource( 1 )]\n'
                'label = "Options"\n'
                'editor_description = "Internal note"\n'
                'bus = "Sounds"\n\n'
                '[node name="Row" type="Control" parent="."]\n'
                'property_label = "Fullscreen"\n'
            )
            spans = extract_tscn_entries(tscn_src)
            vals = [sp.value for sp in spans]
            self.assertEqual(vals, ["Singleplayer", "Options", "Fullscreen"])
            patched_tscn = patch_tscn_text(
                tscn_src,
                spans,
                {0: "لعب فردي", 1: "خيارات", 2: "ملء الشاشة"},
            )
            self.assertIn('label = "لعب فردي"', patched_tscn)
            self.assertIn('property_label = "ملء الشاشة"', patched_tscn)
            self.assertIn('editor_description = "Internal note"', patched_tscn)

            # Binary project.binary pointing to a binary .theme resource
            proj_bin = (
                b"ECFG\x02\x00\x00\x00"
                + struct.pack("<II", 16, 4) + b"application/name"
                + struct.pack("<II", 4, 10) + b"FlappyLike\x00\x00"
                + struct.pack("<II", 16, 4) + b"gui/theme/custom"
                + struct.pack("<II", 4, 29) + b"res://client/flappy.theme\x00\x00\x00"
            )
            # Build clean ECFG properly: string lengths match exact UTF-8 byte lengths
            def _ecfg_str_entry(key: str, val: str) -> bytes:
                kb = key.encode("utf-8")
                vb = val.encode("utf-8")
                pad = (-len(vb)) % 4
                return struct.pack("<I", len(kb)) + kb + struct.pack("<II", 4, len(vb)) + vb + (b"\x00" * pad)

            proj_bin = b"ECFG" + struct.pack("<I", 2) + _ecfg_str_entry("application/name", "FlappyLike") + _ecfg_str_entry("gui/theme/custom", "res://client/flappy.theme")
            pck_blob = build_godot_pck_blob(
                {
                    "res://project.binary": proj_bin,
                    "res://client/flappy.theme": b"RSCCbinarythemedata",
                    "res://title_screen.tscn": tscn_src.encode("utf-8"),
                },
                pack_format_version=1,
                godot_version=(3, 6, 2),
            )
            with open(pck_path, "wb") as f:
                f.write(pck_blob)

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Singleplayer", "لعب فردي")
                    .replace("Options", "خيارات")
                    .replace("Fullscreen", "ملء الشاشة")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            # Binary .theme must NOT be clobbered by an empty arabic_theme.tres
            self.assertFalse(os.path.exists(os.path.join(tmp, "arabic_l10n", "arabic_theme.tres")))
            with open(os.path.join(tmp, "override.cfg"), "r", encoding="utf-8") as f:
                cfg_txt = f.read()
            self.assertNotIn("arabic_theme.tres", cfg_txt)

            autoload_path = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            self.assertTrue(os.path.isfile(autoload_path))
            with open(autoload_path, "r", encoding="utf-8") as f:
                gd_txt = f.read()
            self.assertIn('theme_res.has_method("get_font_type_list")', gd_txt)
            self.assertIn('theme_res.has_method("get_type_list")', gd_txt)
            self.assertIn('"res://client/flappy.theme"', gd_txt)

            out_tscn = os.path.join(tmp, "arabic_l10n", "_pck_overrides", "title_screen.tscn")
            self.assertTrue(os.path.isfile(out_tscn))
            with open(out_tscn, "r", encoding="utf-8") as f:
                out_tscn_txt = f.read()
            # Godot 3 shaped Arabic for Singleplayer / Options / Fullscreen
            self.assertNotIn('label = "Singleplayer"', out_tscn_txt)
            self.assertNotIn('property_label = "Fullscreen"', out_tscn_txt)

    def test_gdscript_filters_play_prefix_http_headers_and_js_snippets(self):
        from engines.godot.gdscript_parser import (
            analyze_gdc_constant_contexts,
            build_gdc_bytecode_blob,
            extract_gd_script_strings,
            is_safe_standalone_script_string,
            parse_gdc_bytecode,
        )

        gd_src = (
            'extends Node\n'
            'func _ready():\n'
            '    $MusicPlayer.play_track_name("Drozerix - Digital Rendezvous")\n'
            '    var headers = ["Content-Type: application/json"]\n'
            '    $Label.text = "Official servers are offline!"\n'
        )
        spans = extract_gd_script_strings(gd_src)
        by_val = {sp.value: sp for sp in spans}
        self.assertFalse(by_val["Drozerix - Digital Rendezvous"].context_safe)
        self.assertTrue(by_val["Official servers are offline!"].context_safe)
        self.assertTrue(by_val["Official servers are offline!"].high_priority)
        self.assertFalse(is_safe_standalone_script_string("Content-Type: application/json"))
        self.assertFalse(is_safe_standalone_script_string("(function(){document.createElement('div');})()"))
        self.assertFalse(is_safe_standalone_script_string("--help - Shows this message"))

        # Bytecode check for $MusicPlayer.play_track_name("Track Name")
        toks = bytes([
            87, 0x81, 0, 0, 0,       # $MusicPlayer
            84, 0x81, 1, 0, 0,       # .play_track_name
            80, 0x82, 0, 0, 0, 81,   # ("Drozerix - Digital Rendezvous")
            89, 96
        ])
        blob = build_gdc_bytecode_blob(
            identifiers=["MusicPlayer", "play_track_name"],
            constants=["Drozerix - Digital Rendezvous"],
            tokens=toks,
        )
        parsed = parse_gdc_bytecode(blob)
        ctxs = analyze_gdc_constant_contexts(parsed)
        self.assertEqual(ctxs[0], [(False, False)])

    def test_godot_sibling_po_fallback_uses_msgid_and_selects_only_one(self):
        from engines.godot.pck_parser import build_godot_pck_blob

        with tempfile.TemporaryDirectory() as tmp:
            pck_path = os.path.join(tmp, "TabletopLike.pck")
            po_eo = (
                'msgid ""\nmsgstr ""\n"Language: eo\\n"\n\n'
                'msgid "Play Game"\nmsgstr "Ludi Ludon"\n\n'
                'msgid "Quit"\nmsgstr "Eliri"\n'
            ).encode("utf-8")
            po_ta = (
                'msgid ""\nmsgstr ""\n"Language: ta\\n"\n\n'
                'msgid "Play Game"\nmsgstr "விளையாடு"\n\n'
                'msgid "Quit"\nmsgstr "வெளியேறு"\n'
            ).encode("utf-8")
            po_de = (
                'msgid ""\nmsgstr ""\n"Language: de\\n"\n\n'
                'msgid "Play Game"\nmsgstr "Spiel starten"\n\n'
                'msgid "Quit"\nmsgstr "Beenden"\n'
            ).encode("utf-8")

            pck_blob = build_godot_pck_blob(
                {
                    "res://Translations/eo.po": po_eo,
                    "res://Translations/ta.po": po_ta,
                    "res://Translations/de.po": po_de,
                },
                pack_format_version=1,
                godot_version=(3, 6, 3),
            )
            with open(pck_path, "wb") as f:
                f.write(pck_blob)

            translated_inputs = []

            def fake_ep(batch_text, ep, sl, tl):
                translated_inputs.append(batch_text)
                return batch_text.replace("Play Game", "ابدأ اللعبة").replace("Quit", "خروج")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(len(rep.selected_files), 1)
            joined_in = "\n".join(translated_inputs)
            self.assertIn("Play Game", joined_in)
            self.assertNotIn("Ludi Ludon", joined_in)
            self.assertNotIn("Spiel starten", joined_in)

            out_ar_po = os.path.join(tmp, "arabic_l10n", "Translations", "ar.po")
            self.assertTrue(os.path.isfile(out_ar_po))
            with open(out_ar_po, "r", encoding="utf-8") as f:
                ar_txt = f.read()
            self.assertIn('"Language: ar\\n"', ar_txt)
            self.assertIn('msgid "Play Game"', ar_txt)


class UnityTextCoreNguiAndGuiCopyTests(unittest.TestCase):
    def test_collect_managed_references_includes_split_textcore_dlls(self) -> None:
        from engines.unity.injector import collect_managed_references

        with tempfile.TemporaryDirectory() as tmp:
            for name in (
                "mscorlib.dll",
                "UnityEngine.CoreModule.dll",
                "UnityEngine.TextCoreFontEngineModule.dll",
                "UnityEngine.TextCoreTextEngineModule.dll",
                "Unity.TextMeshPro.dll",
            ):
                with open(os.path.join(tmp, name), "wb") as f:
                    f.write(b"MZ")
            refs = {os.path.basename(p) for p in collect_managed_references(tmp)}
            self.assertIn("UnityEngine.TextCoreFontEngineModule.dll", refs)
            self.assertIn("UnityEngine.TextCoreTextEngineModule.dll", refs)

    def test_ngui_noise_filtered_and_unity_code_merged_with_small_assets(self) -> None:
        from engines.unity.adapter import UnityAdapter
        from engines.unity.scanner import _is_clean_code_ui_string

        self.assertFalse(_is_clean_code_ui_string("[NGUI] Mesh"))
        self.assertFalse(_is_clean_code_ui_string("NGUI State: "))
        self.assertFalse(_is_clean_code_ui_string("Localization key '"))
        self.assertTrue(_is_clean_code_ui_string("hey! glad youre online"))

        adapter = UnityAdapter()
        c_assets = CandidateFile(
            path="/game/Game_Data/resources.assets",
            relative_path="Game_Data/resources.assets",
            format_name="unity_assets",
            score=55,
            translatable_entries=7,
        )
        c_code = CandidateFile(
            path="/game/Game_Data/Managed/Assembly-CSharp.dll",
            relative_path="Game_Data/Managed/Assembly-CSharp.dll",
            format_name="unity_code",
            score=75,
            translatable_entries=500,
        )
        selected = adapter.select_language_files(
            EngineInfo(engine_name="Unity", supported=True, game_dir="/game"), [c_assets, c_code]
        )
        self.assertEqual([c.format_name for c in selected], ["unity_assets", "unity_code"])

    def test_injector_cs_has_ngui_uilabel_support(self) -> None:
        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        cs_path = os.path.join(root_dir, "injectors", "unity_runtime", "ArabicRuntimeInjector.cs")
        with open(cs_path, "r", encoding="utf-8") as f:
            src = f.read()
        self.assertIn("ApplyNguiLabelOverrides", src)
        self.assertIn("GetNguiLabelType", src)

    def test_gui_copy_log_copies_text_or_reports_empty(self) -> None:
        from ui.gui import TranslatorGUI

        root = tk.Tk()
        root.withdraw()
        try:
            gui = TranslatorGUI(root)
            gui.copy_log()
            self.assertIn("فارغ", gui.progress_text_var.get())
            gui.append_log("line one")
            gui.append_log("line two")
            gui.copy_log()
            self.assertEqual(root.clipboard_get(), "line one\nline two")
            self.assertIn("نسخ", gui.progress_text_var.get())
        finally:
            root.destroy()


class UniversalInkNguiAndRuntimeTests(unittest.TestCase):
    def test_ink_compiled_json_extraction_universal_rules(self) -> None:
        from engines.unity.assets_extractor import (
            _is_ink_compiled_json,
            build_unity_serialized_file_blob,
            build_unity_text_asset_blob,
            extract_assets_localization_blocks,
            extract_ink_json_entries,
        )

        ink_payload = {
            "inkVersion": 20,
            "root": [
                [
                    "^>>>>FadeToTempBG(DiningCar, white)",
                    "\n",
                    "^Knuckles:: Nope. I have nothing to tell you.",
                    "\n",
                    "^Tip: Press E to interact.",
                    "\n",
                    "^Tails:: ",
                    "ev",
                    {"VAR?": "PLAYER_NAME"},
                    "out",
                    "/ev",
                    "^! I'm over here. ",
                    {"#": "face:left"},
                    "\n",
                    "ev",
                    {"VAR?": "SELECTED_ITEM"},
                    "str",
                    "^hammer",
                    "/str",
                    "==",
                    "/ev",
                    "\n",
                    "ev",
                    "str",
                    "^Can I get a poem about space?",
                    "/str",
                    "/ev",
                    {"*": ".^.c-0", "flg": 4},
                    "ev",
                    "str",
                    "^Is this it? >>>>InventoryChoice",
                    "/str",
                    "/ev",
                    {"*": ".^.c-1", "flg": 4},
                    "^exit:allinstant",
                    "\n",
                    "ev",
                    {"VAR?": "score"},
                    "out",
                    "/ev",
                    "\n",
                    {"->": "next_knot"},
                    ["done", {"#f": 5, "#n": "g-0"}],
                ],
                "done",
                {"listDefs": {"items": {"hammer": 1}}},
            ],
        }
        self.assertTrue(_is_ink_compiled_json(ink_payload))
        self.assertFalse(_is_ink_compiled_json({"menu": {"play": "Play"}}))

        entries = extract_ink_json_entries(ink_payload)
        vals = [v for _, _, v in entries]
        self.assertIn("Nope. I have nothing to tell you.", vals)
        self.assertIn("Tip: Press E to interact.", vals)
        self.assertIn("{PLAYER_NAME}! I'm over here.", vals)
        self.assertIn("Can I get a poem about space?", vals)
        self.assertIn("Is this it?", vals)
        self.assertFalse(any(v.startswith("^") for v in vals))
        self.assertFalse(any(">>>>" in v for v in vals))
        self.assertNotIn("hammer", vals)
        self.assertNotIn("exit:allinstant", vals)
        self.assertNotIn("{score}", vals)
        self.assertNotIn("done", vals)

        with tempfile.TemporaryDirectory() as tmp:
            sf_path = os.path.join(tmp, "sharedassets0.assets")
            sf_blob = build_unity_serialized_file_blob(
                [(10, 49, build_unity_text_asset_blob("story", json.dumps(ink_payload)))]
            )
            with open(sf_path, "wb") as f:
                f.write(sf_blob)
            blocks = extract_assets_localization_blocks(sf_path)
            self.assertEqual(len(blocks), 1)
            self.assertEqual(blocks[0].block_kind, "TextAsset:json")
            b_vals = [v for _, _, v in blocks[0].entries]
            self.assertIn("{PLAYER_NAME}! I'm over here.", b_vals)
            self.assertNotIn("hammer", b_vals)

    def test_ngui_sdk_demo_csv_filtered(self) -> None:
        from engines.unity.assets_extractor import parse_text_payload_entries

        demo_csv = (
            'KEY,English,French\r\n'
            'Flag,Flag-US,Flag-FR\r\n'
            'Info,Localization example,Exemple\r\n'
            'Paragraph,"This example shows how to ""implement"" localization using NGUI. '
            'In order to localize a widget, attach UILocalize.",Français\r\n'
        )
        self.assertIsNone(parse_text_payload_entries("Localization", demo_csv))

    def test_ngui_uilabel_extraction_scoring_and_merge_behavior(self) -> None:
        from engines.unity.adapter import UnityAdapter
        from engines.unity.assets_extractor import (
            build_unity_monoscript_blob,
            build_unity_ngui_label_blob,
            build_unity_serialized_file_blob,
            extract_assets_localization_blocks,
        )
        from engines.unity.scanner import _is_clean_code_ui_string, score_assets_file

        self.assertTrue(_is_clean_code_ui_string("You need a key in order to work this machine"))
        self.assertFalse(_is_clean_code_ui_string(" on a parent object in order to work"))

        with tempfile.TemporaryDirectory() as tmp:
            sf_path = os.path.join(tmp, "level2")
            objs = [
                (1, 115, build_unity_monoscript_blob("UILabel", "", "Assembly-CSharp")),
                (2, 114, build_unity_ngui_label_blob("Sign In", sf_version=17, script_path_id=1)),
                (3, 114, build_unity_ngui_label_blob("Screenname", sf_version=17, script_path_id=1)),
                (4, 114, build_unity_ngui_label_blob("06:38 PM", sf_version=17, script_path_id=1)),
                (5, 114, build_unity_ngui_label_blob("[000000]Are you sure?[-]", sf_version=17, script_path_id=1)),
            ]
            with open(sf_path, "wb") as f:
                f.write(build_unity_serialized_file_blob(objs, unity_version="2017.4.40f1", version=17))
            blocks = extract_assets_localization_blocks(sf_path)
            self.assertEqual(len(blocks), 1)
            self.assertEqual(blocks[0].block_kind, "NGUI:UILabel")
            vals = [v for _, _, v in blocks[0].entries]
            self.assertEqual(vals, ["Sign In", "Screenname", "[000000]Are you sure?[-]"])

            cand = score_assets_file(sf_path, tmp, [])
            self.assertIsNotNone(cand)
            self.assertGreaterEqual(cand.score, 60)

            adapter = UnityAdapter()
            c_code_large = CandidateFile(
                path=os.path.join(tmp, "Assembly-CSharp.dll"),
                relative_path="Assembly-CSharp.dll",
                format_name="unity_code",
                score=75,
                translatable_entries=300,
            )
            sel = adapter.select_language_files(
                EngineInfo(engine_name="Unity", supported=True, game_dir=tmp), [cand, c_code_large]
            )
            self.assertEqual([c.format_name for c in sel], ["unity_assets", "unity_code"])

    def test_ngui_color_tags_protected_and_shaped(self) -> None:
        from arabic.protector import mask_line, unmask_line
        from arabic.shaper import process_text

        src = "[000000]Are you sure?[-][616058]\nAll progress lost[-]"
        m = mask_line(src.splitlines()[0])
        self.assertEqual(m.placeholders, ["[000000]", "[-]", "[616058]"])
        restored, repairs = unmask_line(
            "[[[0]]]هل أنت متأكد؟[[[1]]][[[2]]]", m.placeholders, m.lead_ws, m.trail_ws
        )
        self.assertEqual(repairs, 0)
        self.assertEqual(restored, "[000000]هل أنت متأكد؟[-][616058]")

        shaped = process_text("[000000]مرحبا[-]")
        self.assertTrue(shaped.startswith("[000000]"))
        self.assertTrue(shaped.endswith("[-]"))
        self.assertNotIn("000000", shaped[8:-3])

    def test_compile_injector_guards_use_tmp_without_textcore(self) -> None:
        from engines.unity.injector import UnityInjector

        with tempfile.TemporaryDirectory() as tmp:
            managed = os.path.join(tmp, "Game_Data", "Managed")
            os.makedirs(managed, exist_ok=True)
            for name in ("mscorlib.dll", "UnityEngine.CoreModule.dll", "Unity.TextMeshPro.dll"):
                with open(os.path.join(managed, name), "wb") as f:
                    f.write(b"MZ_NO_TEXTCORE")

            eng = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                managed_dir=managed,
                has_tmp=True,
            )
            captured = {}

            def fake_run(csc, refs, defines, out_dll):
                captured["defines"] = list(defines)
                return True, ""

            inj = UnityInjector()
            with patch.object(inj, "_run_csc_compile", side_effect=fake_run), patch(
                "engines.unity.injector.find_csc_compiler", return_value="csc.exe"
            ):
                ok, _ = inj.compile_injector(eng, os.path.join(tmp, "out.dll"))
            self.assertTrue(ok)
            self.assertNotIn("USE_TMP", captured["defines"])

    def test_injector_cs_has_synchronous_text_setter_detours(self) -> None:
        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        cs_path = os.path.join(root_dir, "injectors", "unity_runtime", "ArabicRuntimeInjector.cs")
        with open(cs_path, "r", encoding="utf-8") as f:
            src = f.read()
        for sym in (
            "ManagedMethodDetour",
            "MonoTextSetterInterceptor",
            "Hook_TmpSetText",
            "Hook_TmpSetTextBool",
            "Hook_UguiSetText",
            "Hook_NguiSetText",
        ):
            self.assertIn(sym, src)

    def test_add_source_mapping_indexes_tilde_alias(self) -> None:
        from formats.assets_override_handler import _add_source_mapping

        by_source = {}
        _add_source_mapping(by_source, "nothing much, what are you up to?~", "~ﺲﻛ")
        self.assertEqual(by_source["nothing much, what are you up to?~"], "~ﺲﻛ")
        self.assertEqual(by_source["nothing much, what are you up to?"], "ﺲﻛ")

        # لا يطغى على المفتاح الدقيق الموجود مسبقاً
        by_source2 = {"emily! hey": "ﺔﺼﺼﺨﻣ"}
        _add_source_mapping(by_source2, "emily! hey~", "~ىﺮﺧﺃ")
        self.assertEqual(by_source2["emily! hey"], "ﺔﺼﺼﺨﻣ")

    def test_live_csharp_composite_runtime_translation(self) -> None:
        from engines.unity.injector import find_csc_compiler

        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe unavailable")

        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        inj_cs = os.path.join(root_dir, "injectors", "unity_runtime", "ArabicRuntimeInjector.cs")

        harness_cs = r"""
using System;
using System.IO;
using ArabicTranslatorRuntime;

public static class TestMain
{
    private static void AssertTrue(bool cond, string msg)
    {
        if (!cond) throw new Exception("ASSERT FAILED: " + msg);
    }

    public static void Main(string[] args)
    {
        string tmpDir = args[0];
        OverrideTranslationStore store = new OverrideTranslationStore();
        store.EnsureLoaded(new string[] { tmpDir }, null);
        AssertTrue(store.HasOverrides, "HasOverrides");

        string outVal;

        // 1. Multi-segment NGUI rich-text
        AssertTrue(store.TryTranslateRuntimeText("[0000F2]emerly35:[-] [000000]so, whats up?[-]", out outVal), "ngui-multi");
        AssertTrue(outVal == "[0000F2]emerly35:[-] [000000]\uFEDF\uFEE3\uFEAE[-]", "ngui-multi-val=" + outVal);

        // 2. Multi-segment TMP rich-text
        AssertTrue(store.TryTranslateRuntimeText("<color=blue>Hero:</color> <color=white>Hello world!</color>", out outVal), "tmp-multi");
        AssertTrue(outVal == "<color=blue>Hero:</color> <color=white>\uFEE3\uFEAE\uFEA3\uFE92\uFE8E</color>", "tmp-multi-val=" + outVal);

        // 3. Numbered choices
        AssertTrue(store.TryTranslateRuntimeText("1. i dont know", out outVal), "num-dot");
        AssertTrue(outVal == "1. \uFEDF\uFE8E \uFE83\uFECB\uFEAE\uFED1", "num-dot-val=" + outVal);
        AssertTrue(store.TryTranslateRuntimeText("2) yeah, totally", out outVal), "num-paren");
        AssertTrue(outVal == "2) \uFEE7\uFECC\uFEE2", "num-paren-val=" + outVal);

        // 4. Trailing ~ alias + blinking cursor |
        AssertTrue(store.TryTranslateRuntimeText("nothing much, what are you up to?", out outVal), "tilde-alias");
        AssertTrue(outVal == "\uFEDF\uFE8E \uFEB7\uFEF2\uFE80", "tilde-alias-val=" + outVal);
        AssertTrue(store.TryTranslateRuntimeText("emily! hey|", out outVal), "cursor-tilde");
        AssertTrue(outVal == "\uFE83\uFEEB\uFEFC|", "cursor-tilde-val=" + outVal);

        // 5. Actor + suffix
        AssertTrue(store.TryTranslateRuntimeText("emerly35 is typing...", out outVal), "actor-suffix");
        AssertTrue(outVal == "emerly35 \uFEF3\uFEDB\uFE98\uFE90", "actor-suffix-val=" + outVal);

        // 6. Mixed multi-line chat log (line 1 already Arabic, line 2 newly appended English)
        string mixed = "[0000F2]emerly35:[-] [000000]\uFEDF\uFEE3\uFEAE[-]\n[0000F2]emerly35:[-] [000000]so, whats up?[-]";
        AssertTrue(store.TryTranslateRuntimeText(mixed, out outVal), "mixed-multiline");
        AssertTrue(outVal == "[0000F2]emerly35:[-] [000000]\uFEDF\uFEE3\uFEAE[-]\n[0000F2]emerly35:[-] [000000]\uFEDF\uFEE3\uFEAE[-]", "mixed-val=" + outVal);
        // Once all lines are Arabic, second pass must return false (no redundant churn)
        string out2;
        AssertTrue(!store.TryTranslateRuntimeText(outVal, out out2), "mixed-idempotent");

        // 7. Defensive typing-script alias resolution (< and #digit) + non-overwrite of explicit clean key
        AssertTrue(store.TryTranslateRuntimeText("haha, yeah im so excited for college, did you pick a school yet?", out outVal), "typing-alias-backspace");
        AssertTrue(outVal == "\uFEA4\uFEE4\uFE97", "typing-alias-backspace-val=" + outVal);
        AssertTrue(store.TryTranslateRuntimeText("Hey, how are you feeling today?", out outVal), "typing-alias-pause");
        AssertTrue(outVal == "\uFEE3\uFEAE\uFEA3\uFE92\uFE8E", "typing-alias-pause-val=" + outVal);
        AssertTrue(store.TryTranslateRuntimeText("oh, theyre shit, i hate that kind of music", out outVal), "typing-alias-no-overwrite");
        AssertTrue(outVal == "\uFEF3\uFEDF\uFE8E \uFE8D\uFEDF\uFE9F\uFEE3\uFEF2\uFEDF", "typing-alias-no-overwrite-val=" + outVal);

        // 8. Short explicit leading-space suffix (e.g. "emerly35 chat")
        AssertTrue(store.TryTranslateRuntimeText("emerly35 chat", out outVal), "short-leading-space-suffix");
        AssertTrue(outVal == "emerly35 \uFEA9\uFEAE\uFEA9\uFEB7\uFE94", "short-suffix-val=" + outVal);

        // 9. ParameterizedOverrideTemplate with proper names and translated captured values (RTL spacing)
        AssertTrue(store.TryTranslateRuntimeText("wow Mohammed, sounds like things are going really well.", out outVal), "param-name");
        AssertTrue(outVal == "\uFEED\uFE8D\uFEED Mohammed!", "param-name-val=" + outVal);
        AssertTrue(store.TryTranslateRuntimeText("so how are you liking engineering school?", out outVal), "param-trans-cap");
        AssertTrue(outVal == "\uFEDF\uFEE3\uFEAE \uFE94\uFEEB\uFEAA\uFEE7\uFEB3\uFE94", "param-trans-cap-val=" + outVal);
        AssertTrue(store.TryTranslateRuntimeText("not great. she found out that I lied.", out outVal), "param-trans-cap-trailws");
        AssertTrue(outVal == "\uFEDF\uFED8\uFEAA  .\uFEDF\uFEF2\uFEB3", "param-trans-cap-trailws-val=" + outVal);

        Console.WriteLine("ALL_CSHARP_COMPOSITE_CHECKS_PASSED");
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            override_json = {
                "version": 1,
                "by_key": {},
                "by_source": {
                    "so, whats up?": "\uFEDF\uFEE3\uFEAE",
                    "Hello world!": "\uFEE3\uFEAE\uFEA3\uFE92\uFE8E",
                    "i dont know": "\uFEDF\uFE8E \uFE83\uFECB\uFEAE\uFED1",
                    "yeah, totally": "\uFEE7\uFECC\uFEE2",
                    "nothing much, what are you up to?~": "~\uFEDF\uFE8E \uFEB7\uFEF2\uFE80",
                    "emily! hey~": "~\uFE83\uFEEB\uFEFC",
                    " is typing...": "\uFEF3\uFEDB\uFE98\uFE90 ",
                    "haha, yeah im so excited for collr<ege, did you pick a school yet?~": "~\uFEA4\uFEE4\uFE97",
                    "#8#6Hey#6, #4how are you#1 feeling#1 today?#8": "\uFEE3\uFEAE\uFEA3\uFE92\uFE8E",
                    "oh, theyre shit, i hs<ate that kind of music~": "\uFEE3\uFEAA\uFEEB\uFE92",
                    "oh, theyre shit, i hate that kind of music": "\uFEF3\uFEDF\uFE8E \uFE8D\uFEDF\uFE9F\uFEE3\uFEF2\uFEDF",
                    " chat": "\uFEA9\uFEAE\uFEA9\uFEB7\uFE94 ",
                    "wow {0}, sounds like things are going really well.": "\uFEED\uFE8D\uFEED {0}!",
                    "so how are you liking {0}?": "\uFEDF\uFEE3\uFEAE {0}",
                    "engineering school": "\uFE94\uFEEB\uFEAA\uFEE7\uFEB3\uFE94",
                    "{0}she found out that I lied.": "\uFEDF\uFED8\uFEAA {0}",
                    "not great.": ".\uFEDF\uFEF2\uFEB3",
                },
            }
            with open(os.path.join(tmp, "ArabicOverride.json"), "w", encoding="utf-8") as f:
                json.dump(override_json, f, ensure_ascii=False)
            driver_cs = os.path.join(tmp, "TestMain.cs")
            with open(driver_cs, "w", encoding="utf-8") as f:
                f.write(harness_cs)
            exe_path = os.path.join(tmp, "CompositeTest.exe")
            p_comp = subprocess.run(
                [
                    csc,
                    "/nologo",
                    "/target:exe",
                    "/main:TestMain",
                    "/define:IL2CPP_BACKEND",
                    f"/out:{exe_path}",
                    inj_cs,
                    driver_cs,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_comp.returncode, 0, p_comp.stdout + p_comp.stderr)
            p_run = subprocess.run([exe_path, tmp], capture_output=True, text=True)
            self.assertEqual(p_run.returncode, 0, p_run.stdout + p_run.stderr)
            self.assertIn("ALL_CSHARP_COMPOSITE_CHECKS_PASSED", p_run.stdout)

    def test_scriptable_object_single_word_title_with_description_extracted(self) -> None:
        from engines.unity.assets_extractor import (
            _extract_monobehaviour_dialogue_strings,
            _pack_aligned_string,
        )

        payload = (
            _pack_aligned_string("Menu")
            + _pack_aligned_string("The Mirage Express dining menu features tasty dishes.")
        )
        # ScriptableObject بمدخلين (عنوان مفرد + جملة وصفية من 4+ كلمات) يُستخرج
        extracted_so = _extract_monobehaviour_dialogue_strings(
            payload, 0, is_scriptable_object=True
        )
        self.assertEqual(
            extracted_so,
            ["Menu", "The Mirage Express dining menu features tasty dishes."],
        )

        # MonoBehaviour عادي (غير SO) لا يلتقطه كجدول ScriptableObject
        self.assertEqual(
            _extract_monobehaviour_dialogue_strings(payload, 0, is_scriptable_object=False),
            [],
        )

        # ضوضاء قصيرة بدون جملة 4+ كلمات لا تُلتقط حتى مع SO
        short_noise = _pack_aligned_string("Menu") + _pack_aligned_string("Open now")
        self.assertEqual(
            _extract_monobehaviour_dialogue_strings(short_noise, 0, is_scriptable_object=True),
            [],
        )

    def test_addressables_catalog_promotes_ui_prefab_bundle_and_skips_sprite_atlas(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "UiBundleGame")
            data_dir = os.path.join(unity_dir, "MyGame_Data")
            managed = os.path.join(data_dir, "Managed")
            aa_dir = os.path.join(data_dir, "StreamingAssets", "aa")
            os.makedirs(managed)
            os.makedirs(aa_dir)
            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            cat_dict = _build_addressables_catalog_json(
                internal_ids=[
                    "{Runtime}/StandaloneWindows64/defaultgroup_assets_all_1234.bundle",
                    "{Runtime}/StandaloneWindows64/portraits_atlas_5678.bundle",
                    "Assets/UI/NameInput.prefab",
                    "Assets/Art/Portraits.spriteatlasv2",
                ],
                resource_types=[
                    "UnityEngine.ResourceManagement.ResourceProviders.IAssetBundleResource",
                    "TMPro.TMP_InputField+SubmitEvent",
                    "UnityEngine.UI.Button+ButtonClickedEvent",
                    "UnityEngine.U2D.SpriteAtlas",
                ],
                entries_spec=[
                    (0, 0, -1, 0, 0, 0, 0),
                    (1, 0, -1, 0, 0, 1, 0),
                    (2, 1, 0, 1, 0, 2, 1),
                    (2, 1, 0, 2, 0, 2, 2),
                    (3, 1, 1, 3, 0, 3, 3),
                ],
                buckets_spec=[
                    (0, [0]),
                    (4, [1]),
                ],
            )
            with open(os.path.join(aa_dir, "catalog.json"), "w", encoding="utf-8") as f:
                json.dump(cat_dict, f)

            eng = UnityDetector().detect(unity_dir)
            cat_info = parse_addressables_catalog(eng)
            self.assertIn("defaultgroup_assets_all_1234.bundle", cat_info.priority_bundles)
            self.assertIn("portraits_atlas_5678.bundle", cat_info.skip_bundles)

    def test_resolve_typing_script_text_and_short_dialogue_extraction(self) -> None:
        from engines.unity.scanner import (
            _is_clean_code_ui_string,
            resolve_typing_script_text,
        )

        self.assertEqual(
            resolve_typing_script_text(
                "haha, yeah im so excited for collr<ege, did you pick a school yet?~"
            ),
            "haha, yeah im so excited for college, did you pick a school yet?",
        )
        self.assertEqual(
            resolve_typing_script_text("oh, theyre shit, i hs<ate that kind of music~"),
            "oh, theyre shit, i hate that kind of music",
        )
        self.assertEqual(
            resolve_typing_script_text(
                "can we talk about things<<<<<<<<<<<<<<<<<<<<<<<<do anything fun recently?~"
            ),
            "do anything fun recently?",
        )
        self.assertEqual(
            resolve_typing_script_text(
                "#8#6Hello#6<<<#1y, #4what's up?#6<<<<<<<<<<#4how are you#1 feeling#1 today?#8"
            ),
            "Hey, how are you feeling today?",
        )
        self.assertEqual(
            resolve_typing_script_text("just in one of my clazses<<<<sses. she's"),
            "just in one of my classes. she's",
        )
        self.assertEqual(
            resolve_typing_script_text(
                "it's {0} loss, you're amazing <<<<<<<<an amazing person.~"
            ),
            "it's {0} loss, you're an amazing person.",
        )

        # نصوص لا تمثل أوامر كتابة يجب عدم تعديلها أبداً
        for preserve in (
            "Emily is Away <3",
            "<color=#FF0000>Hi</color>",
            "You are #1!",
            "<<< WARNING >>>",
            "<<<< Execution failed",
            "a < b",
            "{0}<<<<bad",
        ):
            self.assertIsNone(resolve_typing_script_text(preserve), f"Should ignore: {preserve!r}")

        for accepted in (
            "I'm good",
            "I'm sorry.~",
            "i promise",
            "a friend",
            "hey",
            "hello",
            "howdy",
            "hi!",
            "online",
            "offline",
            "bye~",
            " chat",
        ):
            self.assertTrue(_is_clean_code_ui_string(accepted), f"Should accept: {accepted!r}")

        for rejected in (
            "x y",
            "a = b",
            "KeyboardListener",
            "buddylist_online",
            "{0} seems to have a null sprite!",
            "Last Hit: {0}",
            "{0}no arguments",
        ):
            self.assertFalse(_is_clean_code_ui_string(rejected), f"Should reject: {rejected!r}")

    def test_extract_dotnet_concat_templates_from_compiled_dll(self) -> None:
        from engines.unity.injector import find_csc_compiler
        from engines.unity.scanner import (
            _extract_dotnet_concat_templates,
            _is_clean_concat_template,
            extract_code_ui_strings_from_file,
        )

        self.assertTrue(_is_clean_concat_template("wow {0}, sounds like things are going really well."))
        self.assertTrue(_is_clean_concat_template("me and {0} broke up last week."))
        self.assertTrue(_is_clean_concat_template("{0}she found out that I lied."))
        self.assertFalse(_is_clean_concat_template("/{0}{1}"))
        self.assertFalse(_is_clean_concat_template("{0}.{1}"))
        self.assertFalse(_is_clean_concat_template("{0} chat"))
        self.assertFalse(_is_clean_concat_template("{0} seems to have a null sprite!"))

        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe unavailable")

        cs_src = r"""
using System;
public static class SampleDialogue
{
    public static string Greet(string name, string school)
    {
        string a = "wow " + name + ", sounds like things are going really well.";
        string b = "do you and " + name + " as<rgue alot?~";
        string c = "so how are you liking " + school + "?";
        string noise = "Hidden/" + name + " (TextureClip)";
        return a + "|" + b + "|" + c + "|" + noise;
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src_path = os.path.join(tmp, "SampleDialogue.cs")
            dll_path = os.path.join(tmp, "SampleDialogue.dll")
            with open(src_path, "w", encoding="utf-8") as f:
                f.write(cs_src)
            comp = subprocess.run(
                [csc, "/nologo", "/target:library", f"/out:{dll_path}", src_path],
                capture_output=True,
                text=True,
            )
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)

            raw_tpls = _extract_dotnet_concat_templates(dll_path)
            self.assertIn("wow {0}, sounds like things are going really well.", raw_tpls)
            self.assertIn("do you and {0} as<rgue alot?~", raw_tpls)
            self.assertIn("so how are you liking {0}?", raw_tpls)

            extracted = extract_code_ui_strings_from_file(dll_path)
            self.assertIn("wow {0}, sounds like things are going really well.", extracted)
            self.assertIn("do you and {0} argue alot?", extracted)
            self.assertIn("so how are you liking {0}?", extracted)
            self.assertNotIn("Hidden/{0} (TextureClip)", extracted)

    def test_live_csharp_rtl_line_wrapper_across_ngui_tmp_ugui_and_cache(self) -> None:
        from engines.unity.injector import find_csc_compiler

        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe unavailable")

        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        inj_cs = os.path.join(root_dir, "injectors", "unity_runtime", "ArabicRuntimeInjector.cs")

        harness_cs = r"""
using System;
using System.Text;
using System.Text.RegularExpressions;
using ArabicTranslatorRuntime;

public static class RtlWrapTestMain
{
    private static void AssertTrue(bool cond, string msg)
    {
        if (!cond) throw new Exception("ASSERT FAILED: " + msg);
    }

    private static float MonospaceMeasure(string s)
    {
        if (string.IsNullOrEmpty(s)) return 0f;
        string stripped = Regex.Replace(s, @"\[(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8}|-)\]|</?[A-Za-z][^<>]*>", "");
        return stripped.Length * 10f;
    }

    public static void Main(string[] args)
    {
        // 1. Exact Emily is Away chat message (NGUI speaker + outer color tag)
        string emilyLine = "[0000F2]emerly35:[-] [000000].\uFEE5\uFEF3\uFEAE\uFEA7\uFEF7\uFE8D \uFEE5\uFEE3 \uFEA9\uFEA3\uFE8D\uFEED \uFEF0\uFEDF\uFE87 \uFE90\uFEEB\uFEAC\uFE83\uFEB3 \uFEDB\uFEDF\uFEAC\uFEDF .\uFEF2\uFE97\uFEB3\uFEAE\uFEA9\uFEE3 \uFEF2\uFEDB \uFEF2\uFEDF\uFEED\uFE92\uFED7 \uFEE2\uFE97\uFEF3 \uFEE2\uFEDF \u060C\uFEE9\uFE8D[-]";
        string wrappedEmily = RtlLineWrapper.WrapText(emilyLine, 390f, MonospaceMeasure);
        string[] emilyLines = wrappedEmily.Split('\n');
        AssertTrue(emilyLines.Length >= 2, "emily-multiline=" + wrappedEmily);
        AssertTrue(emilyLines[0].StartsWith("[0000F2]emerly35:[-] [000000]"), "emily-line0-prefix=" + emilyLines[0]);
        AssertTrue(emilyLines[0].EndsWith("\u060C\uFEE9\uFE8D[-]"), "emily-line0-begin=" + emilyLines[0]);
        AssertTrue(emilyLines[1].StartsWith("[000000]"), "emily-line1-open=" + emilyLines[1]);
        AssertTrue(emilyLines[1].EndsWith("[-]"), "emily-line1-close=" + emilyLines[1]);
        AssertTrue(emilyLines[1].Contains(".\uFEE5\uFEF3\uFEAE\uFEA7\uFEF7\uFE8D"), "emily-line1-end=" + emilyLines[1]);
        // Idempotent on second call
        AssertTrue(RtlLineWrapper.WrapText(wrappedEmily, 390f, MonospaceMeasure) == wrappedEmily, "emily-idempotent");

        // 2. Plain Arabic sentence (beginning of sentence stays on line 0, continuation on line 1)
        string plainAr = "\uFE8D\uFEDF\uFEB4\uFE8E\uFE93\uFE8E \uFE8D\uFEDF\uFE9F\uFEE3\uFEF2\uFEDF \uFE8D\uFEDF\uFE9B\uFE8E\uFEE7\uFEF2 \uFE8D\uFEDF\uFE83\uFEED\uFEDF";
        string wrappedPlain = RtlLineWrapper.WrapText(plainAr, 140f, MonospaceMeasure);
        string[] plainLines = wrappedPlain.Split('\n');
        AssertTrue(plainLines.Length == 2, "plain-lines=" + wrappedPlain);
        AssertTrue(plainLines[0] == "\uFE8D\uFEDF\uFE9B\uFE8E\uFEE7\uFEF2 \uFE8D\uFEDF\uFE83\uFEED\uFEDF", "plain-line0=" + plainLines[0]);
        AssertTrue(plainLines[1] == "\uFE8D\uFEDF\uFEB4\uFE8E\uFE93\uFE8E \uFE8D\uFEDF\uFE9F\uFEE3\uFEF2\uFEDF", "plain-line1=" + plainLines[1]);
        AssertTrue(RtlLineWrapper.WrapText(wrappedPlain, 140f, MonospaceMeasure) == wrappedPlain, "plain-idempotent");

        // 3. Mixed Arabic + multi-word English phrase ("The Lord of the Rings")
        string mixed = "\uFEB3\uFEE3\uFE83 The Lord of the Rings \uFE90\uFE8E\uFE97\uFEDB \uFE97\uFE83\uFEAE\uFED7";
        string wrappedMixed = RtlLineWrapper.WrapText(mixed, 230f, MonospaceMeasure);
        string[] mixedLines = wrappedMixed.Split('\n');
        AssertTrue(mixedLines.Length == 2, "mixed-lines=" + wrappedMixed);
        AssertTrue(mixedLines[0] == "The Lord of \uFE90\uFE8E\uFE97\uFEDB \uFE97\uFE83\uFEAE\uFED7", "mixed-line0=" + mixedLines[0]);
        AssertTrue(mixedLines[1] == "\uFEB3\uFEE3\uFE83 the Rings", "mixed-line1=" + mixedLines[1]);

        // 4. Multi-word inline rich-text tags (<color=red> and [FF0000]) maintain balanced tags per line
        string xmlTagged = "\uFEDF\uFEE3\uFEAE <color=red>\uFEE3\uFEAE\uFEA3\uFE92\uFE8E \uFE90\uFEDB\uFEE2</color> \uFE8D\uFEDF\uFEF2\uFEED\uFEE1";
        string wrappedXml = RtlLineWrapper.WrapText(xmlTagged, 140f, MonospaceMeasure);
        foreach (string ln in wrappedXml.Split('\n'))
        {
            int opens = Regex.Matches(ln, @"<color=red>").Count;
            int closes = Regex.Matches(ln, @"</color>").Count;
            AssertTrue(opens == closes, "xml-balanced-line=" + ln);
        }
        string nguiTagged = "[FF0000]\uFEDF\uFEE3\uFEAE \uFEE3\uFEAE\uFEA3\uFE92\uFE8E[-] \uFE90\uFEDB\uFEE2";
        string wrappedNguiTag = RtlLineWrapper.WrapText(nguiTagged, 100f, MonospaceMeasure);
        foreach (string ln in wrappedNguiTag.Split('\n'))
        {
            int opens = Regex.Matches(ln, @"\[FF0000\]").Count;
            int closes = Regex.Matches(ln, @"\[-\]").Count;
            AssertTrue(opens == closes, "ngui-balanced-line=" + ln);
        }

        // 5. Cache behavior: identical width skips re-wrap; resized width re-wraps from Unwrapped
        string outC1;
        AssertTrue(RtlLineWrapper.WrapCached(42L, plainAr, 140f, MonospaceMeasure, out outC1), "cache-first");
        AssertTrue(outC1 == wrappedPlain, "cache-first-val");
        string outC2;
        AssertTrue(!RtlLineWrapper.WrapCached(42L, outC1, 140f, MonospaceMeasure, out outC2), "cache-hit-skip");
        string outResized;
        AssertTrue(RtlLineWrapper.WrapCached(42L, outC1, 400f, MonospaceMeasure, out outResized), "cache-resize-unwrap");
        AssertTrue(outResized == plainAr, "cache-resize-restored=" + outResized);

        // 6. Single-line fitting Arabic & pure English stay untouched
        AssertTrue(RtlLineWrapper.WrapText(plainAr, 500f, MonospaceMeasure) == plainAr, "fit-untouched");
        string pureEn = "This is a long English sentence that should not be altered.";
        AssertTrue(RtlLineWrapper.WrapText(pureEn, 100f, MonospaceMeasure) == pureEn, "en-untouched");

        Console.WriteLine("ALL_RTL_WRAPPER_CHECKS_PASSED");
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            driver_cs = os.path.join(tmp, "RtlWrapTestMain.cs")
            with open(driver_cs, "w", encoding="utf-8") as f:
                f.write(harness_cs)
            exe_path = os.path.join(tmp, "RtlWrapTest.exe")
            p_comp = subprocess.run(
                [
                    csc,
                    "/nologo",
                    "/target:exe",
                    "/main:RtlWrapTestMain",
                    "/define:IL2CPP_BACKEND",
                    f"/out:{exe_path}",
                    inj_cs,
                    driver_cs,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_comp.returncode, 0, p_comp.stdout + p_comp.stderr)
            p_run = subprocess.run([exe_path], capture_output=True, text=True)
            self.assertEqual(p_run.returncode, 0, p_run.stdout + p_run.stderr)
            self.assertIn("ALL_RTL_WRAPPER_CHECKS_PASSED", p_run.stdout)

    def test_godot3_autoload_includes_rtl_wrap_while_godot4_stays_native(self) -> None:
        from engines.godot.injector import ARABIC_AUTOLOAD_GD, ARABIC_DIR_NAME, GodotInjector

        injector = GodotInjector()
        with tempfile.TemporaryDirectory() as tmp:
            g3_dir = os.path.join(tmp, "g3")
            g4_dir = os.path.join(tmp, "g4")
            os.makedirs(g3_dir)
            os.makedirs(g4_dir)
            with open(os.path.join(g3_dir, "project.godot"), "w", encoding="utf-8") as f:
                f.write("[application]\nconfig/name=\"G3\"\n")
            with open(os.path.join(g4_dir, "project.godot"), "w", encoding="utf-8") as f:
                f.write("[application]\nconfig/name=\"G4\"\n")

            eng3 = EngineInfo(
                engine_name="Godot 3",
                supported=True,
                game_dir=g3_dir,
                architecture="x64",
                requires_arabic_shaping=True,
            )
            eng4 = EngineInfo(
                engine_name="Godot 4",
                supported=True,
                game_dir=g4_dir,
                architecture="x64",
                requires_arabic_shaping=False,
            )
            res3 = injector._deploy_runtime_autoload(
                eng3,
                "res://arabic_l10n/arabic_font.tres",
                "res://arabic_l10n/IBMPlexSansArabic-Regular.ttf",
            )
            res4 = injector._deploy_runtime_autoload(
                eng4,
                None,
                "res://arabic_l10n/IBMPlexSansArabic-Regular.ttf",
            )
            self.assertIsNotNone(res3)
            self.assertIsNotNone(res4)

            with open(os.path.join(g3_dir, ARABIC_DIR_NAME, ARABIC_AUTOLOAD_GD), "r", encoding="utf-8") as f:
                gd3 = f.read()
            with open(os.path.join(g4_dir, ARABIC_DIR_NAME, ARABIC_AUTOLOAD_GD), "r", encoding="utf-8") as f:
                gd4 = f.read()

            for sym in ("_apply_rtl_wrap_node", "_wrap_rtl_text", "_flip_run_order", "_wrapped_cache"):
                self.assertIn(sym, gd3)
                self.assertNotIn(sym, gd4)


class Unity2019Tmp2AndI2FungusTests(unittest.TestCase):
    def test_compile_injector_against_tmp2_0_unity2019_signatures(self) -> None:
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe unavailable")

        core_stub_cs = r"""
using System;
namespace UnityEngine
{
    public enum HideFlags { None = 0, DontSave = 52, HideAndDontSave = 61 }
    public enum RuntimeInitializeLoadType { AfterSceneLoad = 0 }
    [AttributeUsage(AttributeTargets.Method)]
    public sealed class RuntimeInitializeOnLoadMethodAttribute : Attribute
    {
        public RuntimeInitializeOnLoadMethodAttribute(RuntimeInitializeLoadType t) {}
    }
    public enum TextureFormat { Alpha8 = 1 }
    public struct Color32 { public byte r, g, b, a; }
    public enum KeyCode { None = 0 }
    public class Object
    {
        public HideFlags hideFlags { get; set; }
        public string name { get; set; }
        public static void DontDestroyOnLoad(Object target) {}
        public static void Destroy(Object obj) {}
    }
    public class Component : Object
    {
        public GameObject gameObject { get { return null; } }
    }
    public class MonoBehaviour : Component {}
    public class ScriptableObject : Object
    {
        public static T CreateInstance<T>() where T : ScriptableObject, new() { return new T(); }
    }
    public sealed class GameObject : Object
    {
        public GameObject(string name) {}
        public bool activeInHierarchy { get { return true; } }
        public T AddComponent<T>() where T : Component, new() { return new T(); }
    }
    public sealed class Camera : Component
    {
        public delegate void CameraCallback(Camera cam);
        public static event CameraCallback onPreRender;
    }
    public static class Application
    {
        public static string dataPath { get { return string.Empty; } }
        public static string streamingAssetsPath { get { return string.Empty; } }
        public static event Action onBeforeRender;
    }
    public static class Time { public static int frameCount { get { return 1; } } }
    public static class Resources
    {
        public static T[] FindObjectsOfTypeAll<T>() where T : Object { return new T[0]; }
        public static Object[] FindObjectsOfTypeAll(Type t) { return new Object[0]; }
    }
    public sealed class Font : Object
    {
        public Font(string name) {}
        public static Font CreateDynamicFontFromOSFont(string[] names, int size) { return null; }
        public bool HasCharacter(char c) { return false; }
    }
    public sealed class Texture2D : Object
    {
        public Texture2D(int w, int h, TextureFormat fmt, bool mip) {}
        public void SetPixels32(Color32[] cols) {}
        public void Apply(bool u, bool r) {}
    }
    public sealed class Shader : Object { public static Shader Find(string n) { return null; } }
    public sealed class Material : Object
    {
        public Shader shader { get { return null; } }
        public Material(Shader s) {}
        public void SetTexture(int id, Texture2D tex) {}
        public void SetFloat(int id, float v) {}
    }
}
"""
        tmp2_stub_cs = r"""
using System.Collections.Generic;
using UnityEngine;
namespace UnityEngine.TextCore
{
    public struct FaceInfo {}
    public struct GlyphRect { public GlyphRect(int x, int y, int w, int h) {} }
    public class Glyph { public int atlasIndex { get; set; } }
}
namespace UnityEngine.TextCore.LowLevel
{
    public enum GlyphRenderMode { SDFAA = 4165 }
    public enum GlyphPackingMode { BestShortSideFit = 0 }
    public enum FontEngineError { Success = 0 }
    public static class FontEngine
    {
        public static FontEngineError InitializeFontEngine() { return FontEngineError.Success; }
        public static FontEngineError LoadFontFace(string p, int pt) { return FontEngineError.Success; }
        public static FontEngineError LoadFontFace(byte[] b, int pt) { return FontEngineError.Success; }
        public static bool TryAddGlyphToTexture(uint idx, int pad, GlyphPackingMode m, List<GlyphRect> f, List<GlyphRect> u, GlyphRenderMode r, Texture2D t, out Glyph g) { g = new Glyph(); return true; }
        public static void ResetAtlasTexture(Texture2D t) {}
        public static FaceInfo GetFaceInfo() { return new FaceInfo(); }
        public static bool TryGetGlyphIndex(uint cp, out uint idx) { idx = 0; return false; }
    }
}
namespace TMPro
{
    using UnityEngine.TextCore;
    using UnityEngine.TextCore.LowLevel;
    public enum AtlasPopulationMode { Static = 0, Dynamic = 1 }
    public class TMP_Character
    {
        public TMP_Character() {}
        public TMP_Character(uint u, Glyph g) {}
    }
    public class TMP_FontAsset : ScriptableObject
    {
        private FaceInfo m_FaceInfo;
        public List<Glyph> glyphTable { get; set; }
        public List<TMP_Character> characterTable { get; set; }
        public Dictionary<uint, TMP_Character> characterLookupTable { get; set; }
        public Texture2D atlasTexture { get { return null; } }
        public Texture2D[] atlasTextures { get; set; }
        public Material material { get; set; }
        public FaceInfo faceInfo { get { return m_FaceInfo; } internal set { m_FaceInfo = value; } }
        public AtlasPopulationMode atlasPopulationMode { get; set; }
        public float normalStyle { get { return 0f; } }
        public float boldStyle { get { return 0f; } }
        public static TMP_FontAsset CreateFontAsset(Font f) { return null; }
        public static TMP_FontAsset CreateFontAsset(Font f, int s, int p, GlyphRenderMode r, int w, int h, AtlasPopulationMode m) { return null; }
        public bool TryAddCharacters(uint[] c) { return true; }
        public bool TryAddCharacters(uint[] c, out uint[] m) { m = null; return true; }
        public void ReadFontAssetDefinition() {}
    }
    public class TMP_Settings
    {
        public static TMP_Settings instance { get { return null; } }
        public static List<TMP_FontAsset> fallbackFontAssets { get { return null; } }
    }
    public class TMP_Text : Component
    {
        public string text { get; set; }
        public void ForceMeshUpdate() {}
        public void ForceMeshUpdate(bool i) {}
        public void SetAllDirty() {}
    }
    public static class ShaderUtilities
    {
        public static Shader ShaderRef_MobileSDF { get { return null; } }
        public static int ID_MainTex = 1;
        public static int ID_TextureWidth = 2;
        public static int ID_TextureHeight = 3;
        public static int ID_GradientScale = 4;
        public static int ID_WeightNormal = 5;
        public static int ID_WeightBold = 6;
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            managed = os.path.join(tmp, "Game_Data", "Managed")
            os.makedirs(managed)
            fx_dir = os.path.dirname(csc)
            for fx_dll in ("mscorlib.dll", "System.dll", "System.Core.dll"):
                shutil.copy2(os.path.join(fx_dir, fx_dll), os.path.join(managed, fx_dll))

            core_cs = os.path.join(tmp, "CoreStub.cs")
            tmp_cs = os.path.join(tmp, "Tmp2Stub.cs")
            with open(core_cs, "w", encoding="utf-8") as f:
                f.write(core_stub_cs)
            with open(tmp_cs, "w", encoding="utf-8") as f:
                f.write(tmp2_stub_cs)

            core_dll = os.path.join(managed, "UnityEngine.CoreModule.dll")
            tmp_dll = os.path.join(managed, "Unity.TextMeshPro.dll")

            p1 = subprocess.run(
                [csc, "/nologo", "/target:library", f"/out:{core_dll}", core_cs],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            p2 = subprocess.run(
                [csc, "/nologo", "/target:library", f"/r:{core_dll}", f"/out:{tmp_dll}", tmp_cs],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)

            eng = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="Mono",
                managed_dir=managed,
                has_tmp=True,
            )
            out_dll = os.path.join(tmp, "ArabicRuntimeInjector.dll")
            ok, msg = UnityInjector().compile_injector(eng, out_dll, include_input_utils=False)
            self.assertTrue(ok, msg)
            self.assertTrue(os.path.isfile(out_dll))

    def test_i2_term_order_extraction_and_lua_register_types_filtering(self) -> None:
        from engines.unity.assets_extractor import (
            build_unity_i2_languages_blob,
            extract_i2_binary_terms_from_bytes,
            parse_text_payload_entries,
        )
        from engines.unity.scanner import is_translatable_value

        terms = [
            ("Dev/fontName", ["PixelMplus12", "PixelMplus12"]),
            ("Global/paused", ["Paused", "Pausado"]),
            ("Global/resume", ["Resume", "Reanudar"]),
            ("Basecamp_Chapter0/SAY.Chapter0.258.", ["Help!", "¡Ayuda!"]),
        ]
        blob = build_unity_i2_languages_blob(
            "I2Languages",
            terms,
            languages=["English", "Spanish"],
            descriptions=["", "", "", ""],
            orders=[0, 1, 2, 3],
        )
        tables = extract_i2_binary_terms_from_bytes(blob)
        self.assertEqual(len(tables), 1)
        name, pairs = tables[0]
        self.assertEqual(name, "I2Languages")
        self.assertEqual(
            pairs,
            [
                ("Dev/fontName", "PixelMplus12"),
                ("Global/paused", "Paused"),
                ("Global/resume", "Resume"),
                ("Basecamp_Chapter0/SAY.Chapter0.258.", "Help!"),
            ],
        )

        self.assertFalse(is_translatable_value("I2Languages.Dev/fontName", "PixelMplus12"))
        self.assertFalse(is_translatable_value("I2Languages.Dev/languageVersion", "1.1"))
        self.assertTrue(is_translatable_value("I2Languages.Global/paused", "Paused"))

        lua_script = (
            "local inspect = {\n"
            "  _VERSION = 'inspect.lua 3.0.2',\n"
            "  _DESCRIPTION = 'human-readable representations of tables',\n"
            "}\n"
            "local function rawlen(t)\n"
            "  return #t\n"
            "end\n"
            "inspect.KEY = setmetatable({}, {__tostring = function() return 'inspect.KEY' end})\n"
        )
        self.assertIsNone(parse_text_payload_entries("inspect", lua_script))

        reg_json = json.dumps(
            {
                "registerTypes": [
                    "Fungus.AnimatorVariable",
                    "Fungus.BooleanVariable",
                    "Fungus.FloatVariable",
                ]
            }
        )
        self.assertIsNone(parse_text_payload_entries("CustomTypes", reg_json))

    def test_fungus_curly_tag_protection_and_bidi_shaping(self) -> None:
        from arabic.protector import mask_line, unmask_line, verify_placeholders
        from arabic.shaper import process_text

        src = "Have you found the {item}Red Magic Book{/item} and {b}{w=0.5}key{/b}?"
        masked_obj = mask_line(src)
        self.assertEqual(
            masked_obj.placeholders,
            ["{item}", "{/item}", "{b}", "{w=0.5}", "{/b}"],
        )
        translated_core = "هل وجدت [[[0]]]الكتاب الأحمر[[[1]]] و[[[2]]][[[3]]]المفتاح[[[4]]]؟"
        unmasked, repairs = unmask_line(
            translated_core,
            masked_obj.placeholders,
            masked_obj.lead_ws,
            masked_obj.trail_ws,
        )
        self.assertEqual(repairs, 0)
        self.assertEqual(verify_placeholders(masked_obj.placeholders, unmasked), [])

        shaped = process_text("هل وجدت {item}الكتاب الأحمر{/item}؟")
        self.assertIn("{item}", shaped)
        self.assertIn("{/item}", shaped)
        self.assertNotIn("}meti", shaped)
        self.assertLess(shaped.index("{item}"), shaped.index("{/item}"))

    def test_live_csharp_auto_size_wrap_width_resolution(self) -> None:
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe unavailable")

        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        inj_cs = os.path.join(root_dir, "injectors", "unity_runtime", "ArabicRuntimeInjector.cs")

        harness_cs = r"""
using System;
using System.Collections.Generic;
using ArabicTranslatorRuntime;

namespace UnityEngine
{
    public struct Vector2
    {
        public float x, y;
        public Vector2(float x, float y) { this.x = x; this.y = y; }
    }
    public class RectOffset
    {
        public int left { get; set; }
        public int right { get; set; }
        public RectOffset(int l, int r) { left = l; right = r; }
    }
    public class Object {}
    public class Component : Object
    {
        internal List<Component> _bag = new List<Component>();
        public Transform transform { get; set; }
        public bool enabled { get; set; }
        public Component() { enabled = true; }
        public T AddComp<T>(T c) where T : Component
        {
            c._bag = _bag;
            c.transform = transform;
            _bag.Add(c);
            return c;
        }
        public Component GetComponent(Type t)
        {
            if (t == null) return null;
            for (int i = 0; i < _bag.Count; i++)
            {
                if (t.IsInstanceOfType(_bag[i])) return _bag[i];
            }
            return null;
        }
        public Component[] GetComponents(Type t)
        {
            List<Component> res = new List<Component>();
            if (t != null)
            {
                for (int i = 0; i < _bag.Count; i++)
                {
                    if (t.IsInstanceOfType(_bag[i])) res.Add(_bag[i]);
                }
            }
            return res.ToArray();
        }
    }
    public class Transform : Component
    {
        public Transform parent { get; set; }
        public Transform() { transform = this; _bag.Add(this); }
    }
    public class RectTransform : Transform
    {
        public Vector2 anchorMin { get; set; }
        public Vector2 anchorMax { get; set; }
    }
    public class Canvas : Component {}
}

namespace UnityEngine.UI
{
    using UnityEngine;
    public class ContentSizeFitter : Component
    {
        public int horizontalFit { get; set; }
    }
    public class LayoutElement : Component
    {
        public bool ignoreLayout { get; set; }
        public float preferredWidth { get; set; }
        public LayoutElement() { preferredWidth = -1f; }
    }
    public class LayoutGroup : Component
    {
        public RectOffset padding { get; set; }
    }
}

public class LayoutMaxSize : UnityEngine.UI.LayoutElement
{
    public float maxWidth = -1f;
}

public class DummyTmpText : UnityEngine.Component {}

public static class AutoSizeWrapTestMain
{
    private static void Assert(bool cond, string msg)
    {
        if (!cond) throw new Exception("ASSERT_FAILED: " + msg);
    }

    public static void Main(string[] args)
    {
        float outW;

        // 1. Fixed-width text (no ContentSizeFitter)
        var nFixed = new UnityEngine.RectTransform();
        var tFixed = nFixed.AddComp(new DummyTmpText());
        Assert(RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(tFixed, 300f, out outW), "case1-ret");
        Assert(Math.Abs(outW - 300f) < 0.01f, "case1-w=" + outW);

        // 2. Direct ContentSizeFitter(horizontalFit=2) on self with no cap
        var nSelfCsf = new UnityEngine.RectTransform();
        nSelfCsf.AddComp(new UnityEngine.UI.ContentSizeFitter { horizontalFit = 2 });
        var tSelfCsf = nSelfCsf.AddComp(new DummyTmpText());
        Assert(!RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(tSelfCsf, 80f, out outW), "case2-ret");

        // 3. Ancestor Panel with ContentSizeFitter(horizontalFit=2) and no cap
        var nPanelUncapped = new UnityEngine.RectTransform();
        nPanelUncapped.AddComp(new UnityEngine.UI.ContentSizeFitter { horizontalFit = 2 });
        var nChildUncapped = new UnityEngine.RectTransform { parent = nPanelUncapped };
        var tChildUncapped = nChildUncapped.AddComp(new DummyTmpText());
        Assert(!RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(tChildUncapped, 90f, out outW), "case3-ret");

        // 4. ASFTU PlaceholderText hierarchy with stale rectWidth = 45f
        var panel = new UnityEngine.RectTransform();
        panel.AddComp(new UnityEngine.UI.ContentSizeFitter { horizontalFit = 2 });
        panel.AddComp(new UnityEngine.UI.LayoutElement { preferredWidth = 250f });

        var expander = new UnityEngine.RectTransform { parent = panel };
        expander.AddComp(new UnityEngine.UI.LayoutGroup { padding = new UnityEngine.RectOffset(10, 10) });

        var textContainer = new UnityEngine.RectTransform { parent = expander };
        textContainer.AddComp(new LayoutMaxSize { maxWidth = 250f });

        var placeholder = new UnityEngine.RectTransform { parent = textContainer };
        placeholder.AddComp(new LayoutMaxSize { maxWidth = 250f });
        var tPlaceholder = placeholder.AddComp(new DummyTmpText());

        Assert(RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(tPlaceholder, 45f, out outW), "case4-ret");
        Assert(Math.Abs(outW - 230f) < 0.01f, "case4-w=" + outW);

        // 5. ASFTU TextMeshPro Story hierarchy through stretched GameObject (ignoreLayout=true, anchor 0..1)
        var stretchedGo = new UnityEngine.RectTransform
        {
            parent = textContainer,
            anchorMin = new UnityEngine.Vector2(0f, 0f),
            anchorMax = new UnityEngine.Vector2(1f, 1f),
        };
        stretchedGo.AddComp(new UnityEngine.UI.LayoutElement { ignoreLayout = true });
        var storyGo = new UnityEngine.RectTransform { parent = stretchedGo };
        var tStory = storyGo.AddComp(new DummyTmpText());

        Assert(RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(tStory, 45f, out outW), "case5-ret");
        Assert(Math.Abs(outW - 230f) < 0.01f, "case5-w=" + outW);

        // 6. Floating non-stretched ignoreLayout=true overlay inside auto-sizing Panel
        var floatingOverlay = new UnityEngine.RectTransform
        {
            parent = panel,
            anchorMin = new UnityEngine.Vector2(1f, 1f),
            anchorMax = new UnityEngine.Vector2(1f, 1f),
        };
        floatingOverlay.AddComp(new UnityEngine.UI.LayoutElement { ignoreLayout = true });
        var tFloating = floatingOverlay.AddComp(new DummyTmpText());

        Assert(RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(tFloating, 120f, out outW), "case6-ret");
        Assert(Math.Abs(outW - 120f) < 0.01f, "case6-w=" + outW);

        // 7. Ancestor ContentSizeFitter(horizontalFit=1 MinSize or 0 Unconstrained)
        var panelMin = new UnityEngine.RectTransform();
        panelMin.AddComp(new UnityEngine.UI.ContentSizeFitter { horizontalFit = 1 });
        var childMin = new UnityEngine.RectTransform { parent = panelMin };
        var tMin = childMin.AddComp(new DummyTmpText());
        Assert(RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(tMin, 180f, out outW), "case7-ret");
        Assert(Math.Abs(outW - 180f) < 0.01f, "case7-w=" + outW);

        Console.WriteLine("ALL_AUTOSIZE_WRAP_CHECKS_PASSED");
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            driver_cs = os.path.join(tmp, "AutoSizeWrapTestMain.cs")
            with open(driver_cs, "w", encoding="utf-8") as f:
                f.write(harness_cs)
            exe_path = os.path.join(tmp, "AutoSizeWrapTest.exe")
            p_comp = subprocess.run(
                [
                    csc,
                    "/nologo",
                    "/target:exe",
                    "/main:AutoSizeWrapTestMain",
                    "/define:IL2CPP_BACKEND",
                    f"/out:{exe_path}",
                    inj_cs,
                    driver_cs,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_comp.returncode, 0, p_comp.stdout + p_comp.stderr)
            p_run = subprocess.run([exe_path], capture_output=True, text=True)
            self.assertEqual(p_run.returncode, 0, p_run.stdout + p_run.stderr)
            self.assertIn("ALL_AUTOSIZE_WRAP_CHECKS_PASSED", p_run.stdout)


class GamingGlossaryAndCustomDictionaryTests(unittest.TestCase):
    def test_default_glossary_exact_ui_preserves_punctuation_tags_and_skips_translator(self) -> None:
        from translators.glossary import DEFAULT_GLOSSARY_PATH, GamingGlossary

        self.assertTrue(os.path.isfile(DEFAULT_GLOSSARY_PATH))
        glossary = GamingGlossary.load()
        self.assertGreaterEqual(glossary.exact_ui_count, 100)

        required_terms = [
            "Resume", "Save", "Save Game", "Load", "Load Game", "Play", "Back",
            "Continue", "New Game", "Options", "Settings", "Exit", "Exit to Desktop",
            "Quit", "Cancel", "Confirm", "Apply", "Reset", "Defaults", "Controls",
            "Keybindings", "Gamepad", "Controller", "Sensitivity", "Invert Y-Axis",
            "Audio", "Sound", "Music", "SFX", "Master Volume", "Graphics", "Display",
            "Fullscreen", "Windowed", "Borderless", "Resolution", "V-Sync",
            "Frame Rate", "FPS", "Subtitles", "Language", "Brightness", "Achievements",
            "Credits", "Tutorial", "Inventory", "Pause", "Paused", "Restart", "Retry",
            "Skip", "Next", "Previous", "Main Menu", "Back to Main Menu", "Yes", "No",
            "OK", "Loading",
        ]
        for term in required_terms:
            matched = glossary.match_exact_ui(term)
            self.assertIsNotNone(matched, f"Missing exact_ui term: {term}")
            self.assertNotRegex(matched, r"[\uFE70-\uFEFF]", f"Glossary must stay logical Arabic: {term}")

        # مطابقة case-insensitive وحفظ المسافات وعلامات الترقيم والوسوم
        self.assertEqual(glossary.match_exact_ui("Resume"), "استئناف")
        self.assertEqual(glossary.match_exact_ui("Resume..."), "استئناف...")
        self.assertEqual(glossary.match_exact_ui("RESUME:"), "استئناف:")
        self.assertEqual(glossary.match_exact_ui("[Play]"), "[لعب]")
        self.assertEqual(glossary.match_exact_ui("  Back  "), "  رجوع  ")
        self.assertEqual(glossary.match_exact_ui("> Options"), "> الخيارات")
        self.assertEqual(glossary.match_exact_ui("Loading..."), "جاري التحميل...")

        m_tag = mask_line("<color=#FFF>Save Game</color>")
        self.assertEqual(glossary.match_exact_ui_masked(m_tag), "[[[0]]]حفظ اللعبة[[[1]]]")

        # عدم مطابقة الجمل الأطول أو القوالب ذات المتغيرات
        self.assertIsNone(glossary.match_exact_ui("Resume the mission"))
        self.assertIsNone(glossary.match_exact_ui_masked(mask_line("Save {0}")))

        # اختبار التكامل مع Pipeline وعدم إرسال عناصر القاموس للمترجم
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n[application]\nconfig/name="GlossaryDemo"\n')
            en_po = os.path.join(tmp, "en.po")
            with open(en_po, "w", encoding="utf-8") as f:
                f.write(
                    'msgid ""\nmsgstr ""\n"Language: en\\n"\n\n'
                    'msgid "UI_RESUME"\nmsgstr "Resume..."\n\n'
                    'msgid "UI_SAVE"\nmsgstr "<color=#FFF>Save Game</color>"\n\n'
                    'msgid "UI_MISSION"\nmsgstr "Resume the mission"\n\n'
                    'msgid "UI_SLOT"\nmsgstr "Save {0}"\n'
                )

            sent_lines = []

            def fake_ep(batch_text, ep, sl, tl):
                lines = batch_text.splitlines()
                sent_lines.extend(lines)
                return "\n".join(
                    ln.replace("Resume the mission", "استأنف المهمة").replace("Save [[[0]]]", "احفظ [[[0]]]")
                    for ln in lines
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.stats.glossary_hits, 2)
            self.assertEqual(rep.stats.batches_sent, 1)
            self.assertEqual(sent_lines, ["Resume the mission", "Save [[[0]]]"])

            with open(en_po, "r", encoding="utf-8") as f:
                po_txt = f.read()
            self.assertIn('msgstr "استئناف..."', po_txt)
            self.assertIn('msgstr "<color=#FFF>حفظ اللعبة</color>"', po_txt)
            self.assertIn('msgstr "استأنف المهمة"', po_txt)
            self.assertIn('msgstr "احفظ {0}"', po_txt)

    def test_glossary_overrides_stale_translation_cache_and_updates_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n[application]\nconfig/name="CacheOverrideDemo"\n')
            en_po = os.path.join(tmp, "en.po")
            with open(en_po, "w", encoding="utf-8") as f:
                f.write(
                    'msgid ""\nmsgstr ""\n"Language: en\\n"\n\n'
                    'msgid "Resume"\nmsgstr "Resume"\n\n'
                    'msgid "Save"\nmsgstr "Save"\n\n'
                    'msgid "An old sentence from cache."\nmsgstr "An old sentence from cache."\n'
                )

            cache_path = os.path.join(BackupManager.get_state_dir(tmp), "translation_cache.json")
            GoogleBatchTranslator._save_cache_atomic(
                cache_path,
                {
                    "Resume": "سيرة ذاتية",
                    "Save": "ينقذ",
                    "An old sentence from cache.": "جملة قديمة من الذاكرة.",
                },
            )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    inter_batch_delay=0.0,
                    endpoint_caller=lambda bt, ep, s, t: self.fail("Should not call translator"),
                )
            )
            rep1 = pipe.translate(tmp, skip_inject=True)
            self.assertTrue(rep1.success, rep1.errors)
            self.assertEqual(rep1.stats.batches_sent, 0)
            self.assertEqual(rep1.stats.glossary_hits, 2)

            with open(en_po, "r", encoding="utf-8") as f:
                po1 = f.read()
            self.assertIn('msgstr "استئناف"', po1)
            self.assertIn('msgstr "حفظ"', po1)
            self.assertNotIn("سيرة ذاتية", po1)
            self.assertNotIn("ينقذ", po1)
            self.assertIn('msgstr "جملة قديمة من الذاكرة."', po1)

            # تعديل قاموس اللعبة وإعادة التعريب يظهر التعديل فوراً متجاوزاً الكاش
            game_glossary = os.path.join(BackupManager.get_state_dir(tmp), "glossary.json")
            with open(game_glossary, "w", encoding="utf-8") as f:
                json.dump(
                    {"exact_ui": {"Resume": "مواصلة اللعب", "Save": "تخزين التقدم"}},
                    f,
                    ensure_ascii=False,
                )

            rep2 = pipe.translate(tmp, skip_inject=True)
            self.assertTrue(rep2.success, rep2.errors)
            with open(en_po, "r", encoding="utf-8") as f:
                po2 = f.read()
            self.assertIn('msgstr "مواصلة اللعب"', po2)
            self.assertIn('msgstr "تخزين التقدم"', po2)

    def test_glossary_precedence_per_game_over_custom_over_global_over_default(self) -> None:
        from translators.glossary import GamingGlossary

        with tempfile.TemporaryDirectory() as tmp:
            def_p = os.path.join(tmp, "default.json")
            glb_p = os.path.join(tmp, "global.json")
            cst_p = os.path.join(tmp, "custom.json")
            gdir = os.path.join(tmp, "MyGame")
            gm_p = os.path.join(BackupManager.get_state_dir(gdir), "glossary.json")
            os.makedirs(os.path.dirname(gm_p), exist_ok=True)

            with open(def_p, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "exact_ui": {
                            "Resume": "الافتراضي_استئناف",
                            "Save": "الافتراضي_حفظ",
                            "Load": "الافتراضي_تحميل",
                            "Back": "الافتراضي_رجوع",
                            "SuppressMe": "موجود",
                        }
                    },
                    f,
                    ensure_ascii=False,
                )
            with open(glb_p, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "exact_ui": {
                            "Resume": "العام_استئناف",
                            "Save": "العام_حفظ",
                            "Load": "العام_تحميل",
                        },
                        "inline_terms": {"Hero": "البطل_عام", "Raya": "رايا_عام"},
                    },
                    f,
                    ensure_ascii=False,
                )
            with open(cst_p, "w", encoding="utf-8") as f:
                f.write(
                    '// JSONC comment supported\n'
                    '{\n'
                    '  "exact_ui": {\n'
                    '    "Resume": "المخصص_استئناف",\n'
                    '    "Save": "المخصص_حفظ",\n'
                    '  },\n'
                    '  "inline_terms": {"Hero": "البطل_مخصص"},\n'
                    '}\n'
                )
            with open(gm_p, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "exact_ui": {
                            "Resume": "اللعبة_استئناف",
                            "SuppressMe": None,
                        },
                        "inline_terms": {"Raya": None},
                    },
                    f,
                    ensure_ascii=False,
                )

            warns = []
            gl = GamingGlossary.load(
                game_dir=gdir,
                custom_glossary_path=cst_p,
                default_glossary_path=def_p,
                global_glossary_path=glb_p,
                warnings=warns,
            )
            self.assertEqual(warns, [])
            self.assertEqual(gl.match_exact_ui("Resume"), "اللعبة_استئناف")
            self.assertEqual(gl.match_exact_ui("Save"), "المخصص_حفظ")
            self.assertEqual(gl.match_exact_ui("Load"), "العام_تحميل")
            self.assertEqual(gl.match_exact_ui("Back"), "الافتراضي_رجوع")
            self.assertIsNone(gl.match_exact_ui("SuppressMe"))

            # تحذير لطيف دون انهيار عند تمرير ملف مخصص مفقود أو تالف
            bad_warns = []
            gl_bad = GamingGlossary.load(
                game_dir=gdir,
                custom_glossary_path=os.path.join(tmp, "missing_glossary.json"),
                default_glossary_path=def_p,
                global_glossary_path=glb_p,
                warnings=bad_warns,
            )
            self.assertEqual(len(bad_warns), 1)
            self.assertEqual(gl_bad.match_exact_ui("Resume"), "اللعبة_استئناف")

    def test_inline_terms_protection_with_tags_word_boundaries_and_cache_safety(self) -> None:
        from translators.glossary import GamingGlossary

        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "InlineGame")
            os.makedirs(gdir)
            with open(os.path.join(gdir, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n[application]\nconfig/name="InlineDemo"\n')
            en_po = os.path.join(gdir, "en.po")
            with open(en_po, "w", encoding="utf-8") as f:
                f.write(
                    'msgid ""\nmsgstr ""\n"Language: en\\n"\n\n'
                    'msgid "L1"\nmsgstr "{item}Atma{/item} and <color=#00FF00>Raya</color> found %s"\n\n'
                    'msgid "L2"\nmsgstr "Take the Magic Book now."\n\n'
                    'msgid "L3"\nmsgstr "Atmospheric Array check."\n\n'
                    'msgid "L4"\nmsgstr "Atma!"\n'
                )

            game_glossary = os.path.join(BackupManager.get_state_dir(gdir), "glossary.json")
            os.makedirs(os.path.dirname(game_glossary), exist_ok=True)
            with open(game_glossary, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "exact_ui": {},
                        "inline_terms": {
                            "Atma": "أتما",
                            "Raya": None,
                            "Magic Book": "كتاب السحر",
                            "item": "عنصر",
                            "color": "لون",
                        },
                    },
                    f,
                    ensure_ascii=False,
                )

            # تحقق مباشر على مستوى apply_inline_terms مع وجود وسوم
            gl_loaded = GamingGlossary.load(game_dir=gdir, use_default=False, use_global=False)
            m1 = mask_line("{item}Atma{/item} and <color=#00FF00>Raya</color> found %s")
            m1_inline, hit1 = gl_loaded.apply_inline_terms(m1)
            self.assertTrue(hit1)
            self.assertEqual(m1_inline.placeholders[:4], ["{item}", "{/item}", "<color=#00FF00>", "</color>"])
            self.assertEqual(m1_inline.placeholders[4], "%s")
            self.assertEqual(m1_inline.placeholders[5:], ["أتما", "Raya"])

            sent_batches = []

            def fake_ep(batch_text, ep, sl, tl):
                lines = batch_text.splitlines()
                sent_batches.append(lines)
                out = []
                for ln in lines:
                    if "Atmospheric" in ln:
                        out.append(ln.replace("Atmospheric Array check.", "فحص Array الجوي."))
                    elif "Take the" in ln:
                        out.append(ln.replace("Take the", "خذ").replace("now.", "الآن."))
                    elif "found" in ln:
                        out.append(ln.replace(" and ", " و").replace(" found ", " وجدا "))
                    else:
                        out.append(ln)
                return "\n".join(out)

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep1 = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep1.success, rep1.errors)

            joined_sent = "\n".join(ln for b in sent_batches for ln in b)
            self.assertNotIn("Atma", joined_sent)
            self.assertNotIn("Raya", joined_sent)
            self.assertNotIn("Magic Book", joined_sent)
            self.assertIn("Atmospheric Array check.", joined_sent)

            with open(en_po, "r", encoding="utf-8") as f:
                txt1 = f.read()
            self.assertIn('msgstr "{item}أتما{/item} و<color=#00FF00>Raya</color> وجدا %s"', txt1)
            self.assertIn('msgstr "خذ كتاب السحر الآن."', txt1)
            self.assertIn('msgstr "فحص Array الجوي."', txt1)
            self.assertIn('msgstr "أتما!"', txt1)

            # تغيير قيمة مصطلح ضمني لا يلوث الكاش ويظهر التعديل فوراً دون إعادة إرسال
            with open(game_glossary, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "exact_ui": {},
                        "inline_terms": {
                            "Atma": "آتما",
                            "Raya": None,
                            "Magic Book": "كتاب السحر",
                            "item": "عنصر",
                            "color": "لون",
                        },
                    },
                    f,
                    ensure_ascii=False,
                )
            sent_batches.clear()
            rep2 = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep2.success, rep2.errors)
            self.assertEqual(rep2.stats.batches_sent, 0)
            self.assertEqual(sent_batches, [])
            with open(en_po, "r", encoding="utf-8") as f:
                txt2 = f.read()
            self.assertIn("{item}آتما{/item}", txt2)
            self.assertIn('msgstr "آتما!"', txt2)

            # إضافة مصطلح جديد "check" يغيّر مفتاح التوكن ويمنع استخدام الكاش القديم الملوث
            with open(game_glossary, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "exact_ui": {},
                        "inline_terms": {
                            "Atma": "آتما",
                            "Raya": None,
                            "Magic Book": "كتاب السحر",
                            "check": "اختبار",
                        },
                    },
                    f,
                    ensure_ascii=False,
                )
            sent_batches.clear()
            rep3 = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep3.success, rep3.errors)
            self.assertEqual(rep3.stats.batches_sent, 1)
            self.assertEqual(len(sent_batches[0]), 1)
            self.assertIn("Atmospheric Array", sent_batches[0][0])

    def test_glossary_logical_arabic_on_rtl_engines_and_shaped_on_unity_plus_captured_texts(self) -> None:
        from formats.assets_override_handler import CAPTURED_TEXTS_FILENAME
        from formats.locres_handler import build_locres_bytes, parse_locres_bytes

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Unreal Engine (RTL أصلي -> عربي منطقي بدون تشبيك)
            ue_dir = os.path.join(tmp, "UeGame")
            ue_loc = os.path.join(ue_dir, "UeGame", "Content", "Localization", "Game", "en")
            os.makedirs(ue_loc)
            with open(os.path.join(ue_dir, "UeGame.uproject"), "w", encoding="utf-8") as f:
                json.dump({"EngineAssociation": "5.3"}, f)
            loc_path = os.path.join(ue_loc, "Game.locres")
            with open(loc_path, "wb") as f:
                f.write(
                    build_locres_bytes(
                        [
                            ("UI", "RESUME", "Resume"),
                            ("UI", "VSYNC", "V-Sync"),
                        ],
                        version=3,
                    )
                )

            pipe_no_net = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    inter_batch_delay=0.0,
                    endpoint_caller=lambda bt, ep, s, t: self.fail("Should skip translator"),
                )
            )
            ue_rep = pipe_no_net.translate(ue_dir, skip_inject=True)
            self.assertTrue(ue_rep.success, ue_rep.errors)
            self.assertFalse(ue_rep.engine.requires_arabic_shaping)
            self.assertEqual(ue_rep.stats.glossary_hits, 2)
            with open(loc_path, "rb") as f:
                parsed_loc = parse_locres_bytes(f.read())
            ue_texts = [e.text for e in parsed_loc.namespaces[0].entries]
            self.assertEqual(ue_texts, ["\u200e\u202bاستئناف\u202c", "\u200e\u202bالمزامنة العمودية\u202c"])
            for txt in ue_texts:
                self.assertNotRegex(txt, r"[\uFE70-\uFEFF]")

            # 2. Unity (LTR -> تشبيك تلقائي لعبارات القاموس + translate_captured_texts)
            unity_dir = os.path.join(tmp, "UnityGlossaryGame")
            managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
            loc_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "Localization")
            os.makedirs(managed)
            os.makedirs(loc_dir)
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")
            en_json = os.path.join(loc_dir, "English.json")
            with open(en_json, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "resume": "Resume",
                        "save": "Save Game",
                        "options": "Options",
                        "audio": "Master Volume",
                        "quit": "Quit",
                        "new_game": "New Game",
                    },
                    f,
                )

            u_rep = pipe_no_net.translate(unity_dir, skip_inject=True)
            self.assertTrue(u_rep.success, u_rep.errors)
            self.assertEqual(u_rep.stats.glossary_hits, 6)
            with open(en_json, "r", encoding="utf-8") as f:
                u_out = json.load(f)
            self.assertEqual(u_out["resume"], process_text("استئناف"))
            self.assertEqual(u_out["save"], process_text("حفظ اللعبة"))
            self.assertRegex(u_out["resume"], r"[\uFE70-\uFEFF]")

            # 3. translate_captured_texts مع القاموس
            cap_path = os.path.join(unity_dir, CAPTURED_TEXTS_FILENAME)
            with open(cap_path, "w", encoding="utf-8") as f:
                f.write("Invert Y-Axis\nBack to Main Menu\nPress the secret switch\n")

            cap_pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    inter_batch_delay=0.0,
                    endpoint_caller=lambda bt, ep, s, t: bt.replace(
                        "Press the secret switch", "اضغط المفتاح السري"
                    ),
                )
            )
            cap_rep = cap_pipe.translate_captured_texts(unity_dir, skip_inject=True)
            self.assertTrue(cap_rep.success, cap_rep.errors)
            self.assertEqual(cap_rep.stats.glossary_hits, 2)
            self.assertEqual(cap_rep.stats.batches_sent, 1)

            with open(os.path.join(unity_dir, "ArabicOverride.json"), "r", encoding="utf-8") as f:
                ov = json.load(f)
            self.assertEqual(ov["by_source"]["Invert Y-Axis"], process_text("عكس المحور العمودي"))
            self.assertEqual(ov["by_source"]["Back to Main Menu"], process_text("العودة إلى القائمة الرئيسية"))
            self.assertEqual(ov["by_source"]["Press the secret switch"], process_text("اضغط المفتاح السري"))

    def test_cli_glossary_flags_and_gui_glossary_controls_and_rollback_preserves_game_glossary(self) -> None:
        from formats.assets_override_handler import CAPTURED_TEXTS_FILENAME
        from main import main as cli_main

        with tempfile.TemporaryDirectory() as tmp:
            # 1. إعداد لعبة Godot 4 لسهولة فحص النص المنطقي عبر CLI
            gdir = os.path.join(tmp, "CliGame")
            os.makedirs(gdir)
            with open(os.path.join(gdir, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n[application]\nconfig/name="CliGlossaryGame"\n')
            en_po = os.path.join(gdir, "en.po")
            with open(en_po, "w", encoding="utf-8") as f:
                f.write('msgid ""\nmsgstr ""\n"Language: en\\n"\n\nmsgid "R"\nmsgstr "Resume"\n')

            custom_gl = os.path.join(tmp, "custom_gl.json")
            with open(custom_gl, "w", encoding="utf-8") as f:
                json.dump({"exact_ui": {"Resume": "استئناف مخصص CLI"}}, f, ensure_ascii=False)

            calls = []

            class DummyFakeTranslator(GoogleBatchTranslator):
                def __init__(self, *args, **kwargs):
                    super().__init__(
                        inter_batch_delay=0.0,
                        endpoint_caller=lambda bt, ep, s, t: (
                            calls.append(bt) or bt.replace("Resume", "بدون قاموس")
                        ),
                    )

            with patch("core.pipeline.GoogleBatchTranslator", DummyFakeTranslator):
                # تشغيل مع --glossary (لا يستدعي المترجم)
                rc1 = cli_main(["translate", gdir, "--skip-inject", "--glossary", custom_gl])
                self.assertEqual(rc1, 0)
                self.assertEqual(calls, [])
                with open(en_po, "r", encoding="utf-8") as f:
                    self.assertIn('msgstr "استئناف مخصص CLI"', f.read())

                # تشغيل مع --no-glossary (يعطّل القاموس المدمج ويستدعي المترجم)
                rc2 = cli_main(["translate", gdir, "--skip-inject", "--no-glossary"])
                self.assertEqual(rc2, 0)
                self.assertEqual(calls, ["Resume"])
                with open(en_po, "r", encoding="utf-8") as f:
                    self.assertIn('msgstr "بدون قاموس"', f.read())

                # اختبار translate-captured مع --glossary
                with open(os.path.join(gdir, CAPTURED_TEXTS_FILENAME), "w", encoding="utf-8") as f:
                    f.write("Resume\n")
                calls.clear()
                rc3 = cli_main(["translate-captured", gdir, "--skip-inject", "--glossary", custom_gl])
                self.assertEqual(rc3, 0)
                self.assertEqual(calls, [])
                with open(os.path.join(gdir, "ArabicOverride.json"), "r", encoding="utf-8") as f:
                    ov = json.load(f)
                self.assertEqual(ov["by_source"]["Resume"], "استئناف مخصص CLI")

            # 2. اختبار واجهة Tkinter للقاموس وزر إنشاء/فتح قاموس اللعبة والحفاظ عليه عند Rollback
            try:
                root = tk.Tk()
            except tk.TclError as exc:
                self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")
            root.withdraw()
            try:
                app = TranslatorGUI(root=root, initial_game_dir="")
                self.assertTrue(app.use_glossary_var.get())
                app.game_dir_var.set(gdir)
                app.custom_glossary_var.set(custom_gl)
                pipe_built = app._get_pipeline()
                self.assertTrue(pipe_built.use_glossary)
                self.assertEqual(pipe_built.glossary_path, custom_gl)

                # إنشاء قالب قاموس اللعبة عبر الزر/الدالة
                created_path = app.open_or_create_game_glossary(open_in_editor=False)
                self.assertIsNotNone(created_path)
                self.assertTrue(os.path.isfile(created_path))
                with open(created_path, "r", encoding="utf-8") as f:
                    tpl = json.load(f)
                self.assertIn("exact_ui", tpl)
                self.assertIn("inline_terms", tpl)

                # تعديل المستخدم للقاموس لا يُستبدل عند الضغط مجدداً ولا يُحذف عند Rollback
                tpl["exact_ui"]["Resume"] = "قاموس_محفوظ"
                with open(created_path, "w", encoding="utf-8") as f:
                    json.dump(tpl, f, ensure_ascii=False)
                app.open_or_create_game_glossary(open_in_editor=False)
                with open(created_path, "r", encoding="utf-8") as f:
                    self.assertEqual(json.load(f)["exact_ui"]["Resume"], "قاموس_محفوظ")

                app.run_rollback(gdir)
                self.assertTrue(os.path.isfile(created_path))

                # فحص تقرير الإحصائيات في السجل
                from core.models import PipelineReport, TranslationStats

                dummy_rep = PipelineReport(
                    engine=EngineInfo(engine_name="Unity", supported=True, game_dir=gdir),
                    stats=TranslationStats(total_keys=10, translatable_keys=8, unique_lines=5, glossary_hits=3),
                    success=True,
                )
                log_lines = app._format_report_log_lines(dummy_rep, "تعريب")
                self.assertTrue(any("من القاموس 3" in ln for ln in log_lines))
            finally:
                root.destroy()

    def test_keyboard_letters_keys_combos_and_context_protection(self) -> None:
        from translators.glossary import GamingGlossary

        glossary = GamingGlossary.load()

        # 1. الحروف المفردة ومفاتيح الوظائف وأزرار التحكم الأساسية عبر exact_ui
        for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            self.assertEqual(glossary.match_exact_ui(ch), ch)
            self.assertEqual(glossary.match_exact_ui(ch.lower()), ch)
        for fn in (f"F{i}" for i in range(1, 13)):
            self.assertEqual(glossary.match_exact_ui(fn), fn)

        exact_cases = {
            "left shift": "Left Shift",
            "Right Shift": "Right Shift",
            "ctrl": "Ctrl",
            "Left Ctrl": "Left Ctrl",
            "Shift": "Shift",
            "enter": "Enter",
            "Space": "Space",
            "Spacebar": "Spacebar",
            "Tab": "Tab",
            "Backspace": "Backspace",
            "Caps Lock": "Caps Lock",
            "Esc": "Esc",
            "Page Up": "Page Up",
            "Page Down": "Page Down",
            "Print Screen": "Print Screen",
            "WASD": "WASD",
            "W / A / S / D": "W / A / S / D",
            "Numpad 5": "Numpad 5",
            "Ctrl + Shift": "Ctrl + Shift",
            "Left Mouse Button": "زر الفأرة الأيسر",
            "Right Click": "نقر يمين",
            "Arrow Up": "سهم لأعلى",
            # الحفاظ على معاني القوائم القائمة وعدم كسر RPG Maker Escape
            "Return": "رجوع",
            "Delete": "حذف",
            "Pause": "إيقاف مؤقت",
        }
        for src, expected in exact_cases.items():
            self.assertEqual(glossary.match_exact_ui(src), expected, f"Failed exact_ui for: {src}")
        self.assertIsNone(glossary.match_exact_ui("Escape"))

        # 2. حماية الأزرار والاختصارات والحروف السياقية داخل الجمل دون تلويث الكلمات العادية
        inline_samples = [
            ("Press Left Shift to sprint", ["Left Shift"]),
            ("Press [Left Shift] to sprint", ["[Left Shift]"]),
            ("Hold Ctrl + Shift + S to save", ["Ctrl + Shift + S"]),
            (" = P/Esc", ["P/Esc"]),
            (" =  WSAD/Arrows ", ["WSAD"]),
            (" =  Left mouse", ["زر الفأرة الأيسر"]),
            ("Press <color=yellow>Enter</color> to continue", ["<color=yellow>", "</color>", "Enter"]),
            ("Press <b>E</b> to interact", ["<b>", "</b>", "E"]),
            ("Press A or D to steer", ["A", "D"]),
            ("Press W, A, S, D to move", ["W", "A", "S", "D"]),
            ("Use the Shift key to run", ["Shift"]),
            ("Jump (Space)", ["Space"]),
            ("Press Escape to pause", ["Escape"]),
        ]
        for text, expected_ph in inline_samples:
            m = mask_line(text)
            applied, hit = glossary.apply_inline_terms(m)
            self.assertTrue(hit, f"Expected keyboard inline hit for: {text}")
            self.assertEqual(applied.placeholders, expected_ph, f"Placeholders mismatch for: {text}")
            self.assertNotIn("[[[[", applied.masked)

        # عدم التقاط الكلمات الإنجليزية العادية خارج سياق لوحة المفاتيح
        non_key_sentences = [
            "Enter your name below.",
            "Find A Key to unlock the door.",
            "Press a button to start.",
            "Space is vast and dark.",
            "Take a break now.",
            "It's not my fault.",
            "You win + 1 point.",
            "Grade A + B test.",
        ]
        for text in non_key_sentences:
            m = mask_line(text)
            _, hit = glossary.apply_inline_terms(m)
            self.assertFalse(hit, f"False positive keyboard match in: {text}")

        # 3. تكامل كامل مع Pipeline على لعبة Godot 4 (عربي منطقي) ولعبة Unity (تشكيل LTR)
        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "KbGodotGame")
            os.makedirs(gdir)
            with open(os.path.join(gdir, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n[application]\nconfig/name="KbDemo"\n')
            en_po = os.path.join(gdir, "en.po")
            with open(en_po, "w", encoding="utf-8") as f:
                f.write(
                    'msgid ""\nmsgstr ""\n"Language: en\\n"\n\n'
                    'msgid "K_SHIFT"\nmsgstr "Left Shift"\n\n'
                    'msgid "K_COMBO"\nmsgstr "Ctrl + Shift"\n\n'
                    'msgid "K_ENTER"\nmsgstr "Enter"\n\n'
                    'msgid "K_W"\nmsgstr "W"\n\n'
                    'msgid "K_HINT1"\nmsgstr "Hold Left Shift to sprint"\n\n'
                    'msgid "K_HINT2"\nmsgstr "Press <color=#FF0>Enter</color> to continue"\n\n'
                    'msgid "K_HINT3"\nmsgstr "Press [Left Shift] or E to interact"\n\n'
                    'msgid "K_NORMAL"\nmsgstr "Enter your name"\n'
                )

            sent_lines = []

            def fake_ep(batch_text, ep, sl, tl):
                lines = batch_text.splitlines()
                sent_lines.extend(lines)
                out = []
                for ln in lines:
                    out.append(
                        ln.replace("Hold ", "اضغط باستمرار على ")
                        .replace(" to sprint", " للركض")
                        .replace("Press ", "اضغط ")
                        .replace(" to continue", " للمتابعة")
                        .replace(" or ", " أو ")
                        .replace(" to interact", " للتفاعل")
                        .replace("Enter your name", "أدخل اسمك")
                    )
                return "\n".join(out)

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            # الكلمات المفردة والاختصارات لا تُرسل للمترجم أصلاً
            self.assertEqual(len(sent_lines), 4)
            self.assertNotIn("Left Shift", "\n".join(sent_lines))
            self.assertNotIn("Ctrl + Shift", "\n".join(sent_lines))

            with open(en_po, "r", encoding="utf-8") as f:
                po_out = f.read()
            self.assertIn('msgstr "Left Shift"', po_out)
            self.assertIn('msgstr "Ctrl + Shift"', po_out)
            self.assertIn('msgstr "Enter"', po_out)
            self.assertIn('msgstr "W"', po_out)
            self.assertIn('msgstr "اضغط باستمرار على Left Shift للركض"', po_out)
            self.assertIn('msgstr "اضغط <color=#FF0>Enter</color> للمتابعة"', po_out)
            self.assertIn('msgstr "اضغط [Left Shift] أو E للتفاعل"', po_out)
            self.assertIn('msgstr "أدخل اسمك"', po_out)

            # السماح بتخصيص ترجمة زر معين عبر قاموس اللعبة المخصص فوق الافتراضي
            game_gl = os.path.join(BackupManager.get_state_dir(gdir), "glossary.json")
            os.makedirs(os.path.dirname(game_gl), exist_ok=True)
            with open(game_gl, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "exact_ui": {"Enter": "إدخال"},
                        "inline_terms": {"Left Shift": "Shift الأيسر"},
                    },
                    f,
                    ensure_ascii=False,
                )
            rep2 = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep2.success, rep2.errors)
            with open(en_po, "r", encoding="utf-8") as f:
                po_out2 = f.read()
            self.assertIn('msgstr "إدخال"', po_out2)
            self.assertIn('msgstr "اضغط باستمرار على Shift الأيسر للركض"', po_out2)

    def test_survatory_glossary_and_keybind_list_protection(self) -> None:
        from translators.glossary import GamingGlossary

        glossary = GamingGlossary.load()

        expected_exact = {
            "Exit Game": "الخروج من اللعبة",
            "Exit to Main Menu": "الخروج إلى القائمة الرئيسية",
            "Exit to Menu": "الخروج إلى القائمة",
            "Exit to Title": "الخروج إلى شاشة البداية",
            "Quit to Title": "الخروج إلى شاشة البداية",
            "External Link": "رابط خارجي",
            "I Agree": "أوافق",
            "I Disagree": "لا أوافق",
            "Properties": "الخصائص",
            "Stamina": "القدرة على التحمل",
        }
        for src, expected in expected_exact.items():
            self.assertEqual(glossary.match_exact_ui(src), expected, f"Failed exact_ui for: {src}")

        keybind_pos = [
            ("F - Torch", "[[[0]]] - Torch", ["F"]),
            ("P - Hide / Show Properties Pannel", "[[[0]]] - Hide / Show Properties Pannel", ["P"]),
            ("E: Interact", "[[[0]]]: Interact", ["E"]),
            ("[F] - Torch", "[[[0]]] - Torch", ["[F]"]),
            ("<b>F</b> - Torch", "[[[0]]][[[2]]][[[1]]] - Torch", ["<b>", "</b>", "F"]),
            ("I - Inventory", "[[[0]]] - Inventory", ["I"]),
            ("Shift - Sprint", "[[[0]]] - Sprint", ["Shift"]),
            ("Torch - F", "Torch - [[[0]]]", ["F"]),
            ("Sprint: Shift", "Sprint: [[[0]]]", ["Shift"]),
        ]
        for text, exp_masked, exp_ph in keybind_pos:
            m = mask_line(text)
            applied, hit = glossary.apply_inline_terms(m)
            self.assertTrue(hit, f"Expected keybind hit for: {text}")
            self.assertEqual(applied.masked, exp_masked, f"Masked mismatch for: {text}")
            self.assertEqual(applied.placeholders, exp_ph, f"Placeholders mismatch for: {text}")

        keybind_neg = [
            "I - I didn't mean to!",
            "I - what?",
            "A - a monster!",
            "S - stop!",
            "W - What?!",
            "X-Ray scan",
            "E-Mail address",
            "T-Shirt",
            "Chapter 1: Escape",
            "Mission: Space",
            "Home - Settings",
            "Control - Panel",
        ]
        for text in keybind_neg:
            m = mask_line(text)
            _, hit = glossary.apply_inline_terms(m)
            self.assertFalse(hit, f"False positive keybind match for: {text}")

        # تحقق تكاملي عبر Pipeline: (Itch.io) يُترك بدون ترجمة، Exit Game من القاموس، و F/P محميان
        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "SurvatoryKeybindDemo")
            os.makedirs(gdir)
            with open(os.path.join(gdir, "project.godot"), "w", encoding="utf-8") as f:
                f.write('config_version=5\n[application]\nconfig/name="KeybindDemo"\n')
            en_po = os.path.join(gdir, "en.po")
            with open(en_po, "w", encoding="utf-8") as f:
                f.write(
                    'msgid ""\nmsgstr ""\n"Language: en\\n"\n\n'
                    'msgid "M_ITCH"\nmsgstr "(Itch.io)"\n\n'
                    'msgid "M_EXIT"\nmsgstr "Exit Game"\n\n'
                    'msgid "M_TORCH"\nmsgstr "F - Torch"\n\n'
                    'msgid "M_PANEL"\nmsgstr "P - Hide / Show Properties Pannel"\n\n'
                    'msgid "M_RATE"\nmsgstr "Update, Suggest, Rate on Itch.io"\n'
                )

            sent_lines = []

            def fake_ep(batch_text, ep, sl, tl):
                lines = batch_text.splitlines()
                sent_lines.extend(lines)
                out = []
                for ln in lines:
                    out.append(
                        ln.replace(" - Torch", " - الشعلة")
                        .replace(" - Hide / Show Properties Pannel", " - إخفاء / إظهار لوحة الخصائص")
                        .replace("Update, Suggest, Rate on ", "تحديث واقتراح وتقييم على ")
                    )
                return "\n".join(out)

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(gdir, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)

            sent_joined = "\n".join(sent_lines)
            self.assertNotIn("Itch.io", sent_joined)
            self.assertNotIn("Exit Game", sent_joined)
            self.assertEqual(len(sent_lines), 3)

            with open(en_po, "r", encoding="utf-8") as f:
                po_out = f.read()
            self.assertIn('msgstr "(Itch.io)"', po_out)
            self.assertIn('msgstr "الخروج من اللعبة"', po_out)
            self.assertIn('msgstr "F - الشعلة"', po_out)
            self.assertIn('msgstr "P - إخفاء / إظهار لوحة الخصائص"', po_out)
            self.assertIn('msgstr "تحديث واقتراح وتقييم على Itch.io"', po_out)

    def test_checkpoint_phrases_override_literal_translations_on_unreal(self) -> None:
        from formats.locres_handler import build_locres_bytes, parse_locres_bytes
        from translators.glossary import GamingGlossary

        glossary = GamingGlossary.load()
        expected_cases = {
            "Checkpoint": "نقطة حفظ",
            "Restart from checkpoint": "إعادة التشغيل من نقطة الحفظ",
            "Restart from Last Checkpoint": "إعادة التشغيل من آخر نقطة حفظ",
            "Start from checkpoint": "البدء من نقطة الحفظ",
            "Load Last Checkpoint": "تحميل آخر نقطة حفظ",
            "Checkpoint Reached": "تم الوصول إلى نقطة الحفظ",
            "Are you sure you want to restart from the last checkpoint?": (
                "هل أنت متأكد أنك تريد إعادة التشغيل من آخر نقطة حفظ؟"
            ),
            "Progress since the last checkpoint will be lost.": (
                "سيتم فقدان التقدم منذ آخر نقطة حفظ."
            ),
        }
        for src, expected in expected_cases.items():
            self.assertEqual(glossary.match_exact_ui(src), expected, f"Failed for: {src}")

        with tempfile.TemporaryDirectory() as tmp:
            ue_dir = os.path.join(tmp, "CheckpointUeGame")
            ue_loc = os.path.join(ue_dir, "CheckpointUeGame", "Content", "Localization", "Game", "en")
            os.makedirs(ue_loc)
            with open(os.path.join(ue_dir, "CheckpointUeGame.uproject"), "w", encoding="utf-8") as f:
                json.dump({"EngineAssociation": "4.27"}, f)
            loc_path = os.path.join(ue_loc, "Game.locres")
            with open(loc_path, "wb") as f:
                f.write(
                    build_locres_bytes(
                        [
                            ("PauseMenu", "RESUME", "Resume"),
                            ("PauseMenu", "RESTART_CP", "Restart from checkpoint"),
                            ("PauseMenu", "SETTINGS", "Settings"),
                            ("PauseMenu", "QUIT_MENU", "Quit to Main Menu"),
                            ("PauseMenu", "QUIT_DESKTOP", "Quit to Desktop"),
                        ],
                        version=3,
                    )
                )

            cache_path = os.path.join(BackupManager.get_state_dir(ue_dir), "translation_cache.json")
            GoogleBatchTranslator._save_cache_atomic(
                cache_path,
                {"Restart from checkpoint": "إعادة التشغيل من نقطة التفتيش"},
            )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    inter_batch_delay=0.0,
                    endpoint_caller=lambda bt, ep, s, t: self.fail("Should resolve all via glossary"),
                )
            )
            rep = pipe.translate(ue_dir, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.stats.glossary_hits, 5)
            self.assertEqual(rep.stats.batches_sent, 0)

            with open(loc_path, "rb") as f:
                parsed = parse_locres_bytes(f.read())
            texts = [e.text for e in parsed.namespaces[0].entries]
            self.assertEqual(
                texts,
                [
                    "\u200e\u202bاستئناف\u202c",
                    "\u200e\u202bإعادة التشغيل من نقطة الحفظ\u202c",
                    "\u200e\u202bالإعدادات\u202c",
                    "\u200e\u202bالخروج إلى القائمة الرئيسية\u202c",
                    "\u200e\u202bالخروج إلى سطح المكتب\u202c",
                ],
            )


class LiveActivityStatusBarTests(unittest.TestCase):
    def test_pipeline_scan_and_translate_emit_expected_status_stages(self):
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "StatusGame")
            managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
            lang_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "Localization")
            os.makedirs(managed)
            os.makedirs(lang_dir)

            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            en_path = os.path.join(lang_dir, "English.json")
            with open(en_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "Greeting": "Welcome hero to the realm",
                        "Play": "New Game",
                        "Options": "Options",
                        "Audio": "Audio Settings",
                        "Quit": "Quit",
                    },
                    f,
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(
                    inter_batch_delay=0.0,
                    endpoint_caller=lambda bt, ep, s, t: "\n".join(
                        "مترجم:" + ln for ln in bt.splitlines()
                    ),
                )
            )

            scan_events = []
            scan_rep = pipe.scan(
                unity_dir,
                status_cb=lambda stage, detail: scan_events.append((stage, detail)),
            )
            self.assertTrue(scan_rep.success)
            self.assertEqual([st for st, _ in scan_events], ["detect", "scan", "select"])
            self.assertTrue(all(detail for _, detail in scan_events))

            tr_events = []
            tr_rep = pipe.translate(
                unity_dir,
                skip_inject=True,
                status_cb=lambda stage, detail: tr_events.append((stage, detail)),
            )
            self.assertTrue(tr_rep.success)
            tr_stages = [st for st, _ in tr_events]
            for expected in ("detect", "scan", "select", "glossary", "read", "extract", "translate", "stage", "commit"):
                self.assertIn(expected, tr_stages)
            self.assertTrue(any("English.json" in detail for st, detail in tr_events if st == "read"))
            self.assertTrue(any("English.json" in detail for st, detail in tr_events if st == "extract"))

    def test_gui_activity_bar_updates_stages_and_resets_determinate_mode(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")

        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                unity_dir = os.path.join(tmp, "GuiStatusGame")
                managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
                lang_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "Localization")
                os.makedirs(managed)
                os.makedirs(lang_dir)

                with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                    f.write(_make_minimal_x64_pe())
                with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                    f.write(b"MZ")

                en_path = os.path.join(lang_dir, "English.json")
                with open(en_path, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "Greeting": "Welcome hero to the realm",
                            "Play": "New Game",
                            "Options": "Options",
                            "Audio": "Audio Settings",
                            "Quit": "Quit",
                        },
                        f,
                    )

                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(
                        inter_batch_delay=0.0,
                        endpoint_caller=lambda bt, ep, s, t: "\n".join(
                            "عربي:" + ln for ln in bt.splitlines()
                        ),
                    )
                )
                app = TranslatorGUI(root=root, initial_game_dir="", pipeline=pipe)
                app.inject_var.set(False)
                self.assertEqual(app.stage_badge_var.get(), "جاهز")

                seen_badges = []
                orig_set_status = app._set_activity_status

                def _spy_status(stage, detail, progress_value=None):
                    orig_set_status(stage, detail, progress_value=progress_value)
                    seen_badges.append((stage, app.stage_badge_var.get(), app.progress_text_var.get()))

                with patch.object(app, "_set_activity_status", side_effect=_spy_status):
                    scan_rep = app.run_scan(unity_dir)
                    self.assertTrue(scan_rep.success)
                    self.assertEqual(app.stage_badge_var.get(), "مكتمل")
                    self.assertFalse(app._progress_indeterminate)
                    self.assertEqual(str(app.progress_bar.cget("mode")), "determinate")

                    seen_badges.clear()
                    tr_rep = app.run_translate_sync(unity_dir)
                    self.assertTrue(tr_rep.success)
                    self.assertEqual(app.stage_badge_var.get(), "مكتمل")
                    self.assertFalse(app._progress_indeterminate)
                    self.assertEqual(str(app.progress_bar.cget("mode")), "determinate")
                    self.assertEqual(float(app.progress_bar["value"]), 100.0)

                    observed_stages = [st for st, _, _ in seen_badges]
                    for expected in ("detect", "scan", "select", "read", "extract", "translate", "stage", "commit", "done"):
                        self.assertIn(expected, observed_stages)
        finally:
            root.destroy()

    def test_pipeline_report_to_dict_and_from_dict_roundtrip(self):
        from core.models import CandidateFile, InjectionResult, PipelineReport, TranslationStats

        cand_a = CandidateFile(
            path="C:/Game/en.json",
            relative_path="en.json",
            format_name="json",
            score=92,
            reasons=["+30 english file", "UI keys"],
            dll_matched=True,
            contains_arabic=False,
            total_entries=10,
            translatable_entries=8,
            skip_backup=False,
        )
        cand_b = CandidateFile(
            path="C:/Game/extra.csv",
            relative_path="extra.csv",
            format_name="csv",
            score=70,
            reasons=["secondary"],
            total_entries=4,
            translatable_entries=3,
        )
        original = PipelineReport(
            engine=EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir="C:/Game",
                architecture="x64",
                scripting_backend="Mono",
                has_tmp=True,
                unity_version="2022.3.1f1",
                localization_systems=["Unity.Localization"],
                risk_warnings=["warn-a"],
            ),
            candidates=[cand_a, cand_b],
            selected_file=cand_a,
            selected_files=[cand_a, cand_b],
            dll_hints=["LanguageFiles/{0}.json"],
            stats=TranslationStats(total_keys=14, translatable_keys=11, unique_lines=9, glossary_hits=2),
            injection=InjectionResult(success=True, method="doorstop", compiled_dll="inj.dll", output_files=["a.dll"], message="ok"),
            warnings=["w1"],
            errors=[],
            success=True,
            interrupted=False,
        )

        payload = json.loads(json.dumps(original.to_dict(), ensure_ascii=False))
        restored = PipelineReport.from_dict(payload)
        self.assertEqual(restored, original)

    def test_scan_worker_subprocess_streams_json_status_and_done_report(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "WorkerScanGame")
            managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
            lang_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "Localization")
            os.makedirs(managed)
            os.makedirs(lang_dir)

            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")
            with open(os.path.join(lang_dir, "English.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "Greeting": "Welcome hero to the realm",
                        "Play": "New Game",
                        "Options": "Options",
                        "Audio": "Audio Settings",
                        "Quit": "Quit",
                    },
                    f,
                )

            main_py = os.path.abspath(
                os.path.join(os.path.dirname(__file__), "..", "main.py")
            )
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            proc = subprocess.run(
                [sys.executable, main_py, "scan-worker", unity_dir],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=env,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            events = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
            stages = [ev["stage"] for ev in events if ev.get("type") == "status"]
            self.assertEqual(stages, ["detect", "scan", "select"])
            done_events = [ev for ev in events if ev.get("type") == "done"]
            self.assertEqual(len(done_events), 1)
            from core.models import PipelineReport

            report = PipelineReport.from_dict(done_events[0]["report"])
            self.assertTrue(report.success)
            self.assertEqual(report.engine.engine_name, "Unity")
            self.assertIsNotNone(report.selected_file)
            self.assertIn("English.json", report.selected_file.relative_path)


class UnrealEncryptedPakAndUniversalSelectionTests(unittest.TestCase):
    @staticmethod
    def _build_pe64_with_text(text_code: bytes) -> bytes:
        hdr_size = 0x400
        text_rsize = ((max(len(text_code), 1) + 511) // 512) * 512
        rdata_rsize = 512
        buf = bytearray(hdr_size + text_rsize + rdata_rsize)
        buf[0:2] = b"MZ"
        e_lfanew = 0x80
        struct.pack_into("<I", buf, 0x3C, e_lfanew)
        buf[e_lfanew : e_lfanew + 4] = b"PE\x00\x00"
        struct.pack_into("<HH", buf, e_lfanew + 4, 0x8664, 2)
        opt_size = 240
        struct.pack_into("<H", buf, e_lfanew + 20, opt_size)
        struct.pack_into("<H", buf, e_lfanew + 24, 0x020B)  # PE32+
        sec_off = e_lfanew + 24 + opt_size
        # .text
        buf[sec_off : sec_off + 8] = b".text\x00\x00\x00"
        struct.pack_into("<IIII", buf, sec_off + 8, len(text_code), 0x1000, text_rsize, hdr_size)
        # .rdata
        rdata_va = 0x1000 + ((text_rsize + 0xFFF) // 0x1000) * 0x1000
        buf[sec_off + 40 : sec_off + 48] = b".rdata\x00\x00"
        struct.pack_into("<IIII", buf, sec_off + 48, 64, rdata_va, rdata_rsize, hdr_size + text_rsize)
        buf[hdr_size : hdr_size + len(text_code)] = text_code
        return bytes(buf)

    @staticmethod
    def _pad16(blob: bytes) -> bytes:
        rem = len(blob) % 16
        return blob if rem == 0 else blob + b"\x00" * (16 - rem)

    @classmethod
    def _build_encrypted_pak_v11(
        cls,
        entries_spec: list,
        aes_key: bytes,
        mount_point: str = "../../../",
    ) -> bytes:
        import hashlib
        import zlib
        from engines.unreal.aes_finder import aes256_ecb_encrypt
        from formats.locres_handler import write_fstring

        data_chunks = []
        cursor = 0
        encoded_chunks = []
        encoded_offset = 0
        dir_map = {}

        for rel_path, payload, use_zlib, enc_entry, use_0x3f in entries_spec:
            entry_offset = cursor
            if use_zlib:
                comp_blob = zlib.compress(payload)
                hdr_len = 28 + 20 + 4 + 16 + 5
                on_disk = (
                    aes256_ecb_encrypt(cls._pad16(comp_blob), aes_key)
                    if enc_entry
                    else comp_blob
                )
                sha1 = hashlib.sha1(on_disk).digest()
                local_hdr = (
                    struct.pack("<qqqI", 0, len(comp_blob), len(payload), 1)
                    + sha1
                    + struct.pack("<I", 1)
                    + struct.pack("<qq", hdr_len, hdr_len + len(comp_blob))
                    + struct.pack("<BI", 1 if enc_entry else 0, len(payload))
                )
                blk_bits = 0x3F if use_0x3f else max(1, (len(payload) + 2047) // 2048)
                flags = (
                    (1 << 31)
                    | (1 << 30)
                    | (1 << 29)
                    | (1 << 23)
                    | ((1 << 22) if enc_entry else 0)
                    | (1 << 6)
                    | (blk_bits & 0x3F)
                )
                if use_0x3f:
                    enc_rec = struct.pack(
                        "<IIIII", flags, len(payload), entry_offset, len(payload), len(comp_blob)
                    )
                else:
                    enc_rec = struct.pack(
                        "<IIII", flags, entry_offset, len(payload), len(comp_blob)
                    )
            else:
                on_disk = (
                    aes256_ecb_encrypt(cls._pad16(payload), aes_key)
                    if enc_entry
                    else payload
                )
                sha1 = hashlib.sha1(on_disk).digest()
                local_hdr = (
                    struct.pack("<qqqI", 0, len(payload), len(payload), 0)
                    + sha1
                    + struct.pack("<BI", 1 if enc_entry else 0, 0)
                )
                flags = (1 << 31) | (1 << 30) | ((1 << 22) if enc_entry else 0)
                enc_rec = struct.pack("<III", flags, entry_offset, len(payload))

            data_chunks.append(local_hdr)
            data_chunks.append(on_disk)
            cursor += len(local_hdr) + len(on_disk)

            clean_rel = rel_path.replace("\\", "/").lstrip("/")
            dir_part = os.path.dirname(clean_rel)
            dir_key = f"/{dir_part}/" if dir_part else "/"
            dir_map.setdefault(dir_key, []).append((os.path.basename(clean_rel), encoded_offset))
            encoded_chunks.append(enc_rec)
            encoded_offset += len(enc_rec)

        data_section = b"".join(data_chunks)
        encoded_bytes = b"".join(encoded_chunks)

        fd_parts = [struct.pack("<I", len(dir_map))]
        for dname, files in dir_map.items():
            fd_parts.append(write_fstring(dname))
            fd_parts.append(struct.pack("<I", len(files)))
            for fname, eloc in files:
                fd_parts.append(write_fstring(fname))
                fd_parts.append(struct.pack("<i", eloc))
        fd_dec = cls._pad16(b"".join(fd_parts))
        fd_hash = hashlib.sha1(fd_dec).digest()
        fd_enc = aes256_ecb_encrypt(fd_dec, aes_key)
        fd_offset = len(data_section)

        index_offset = fd_offset + len(fd_enc)
        index_raw = (
            write_fstring(mount_point)
            + struct.pack("<iQ", len(entries_spec), 0x123456789ABCDEF0)
            + struct.pack("<i", 0)  # bHasPathHashIndex = 0
            + struct.pack("<i", 1)  # bHasFullDirectoryIndex = 1
            + struct.pack("<qq", fd_offset, len(fd_enc))
            + fd_hash
            + struct.pack("<i", len(encoded_bytes))
            + encoded_bytes
            + struct.pack("<i", 0)
        )
        index_dec = cls._pad16(index_raw)
        index_hash = hashlib.sha1(index_dec).digest()
        index_enc = aes256_ecb_encrypt(index_dec, aes_key)

        methods_slots = b"Zlib".ljust(32, b"\x00") + b"\x00" * (4 * 32)
        footer = (
            b"\x00" * 16
            + b"\x01"  # bEncryptedIndex = 1
            + struct.pack("<IIqq", 0x5A6F12E1, 11, index_offset, len(index_enc))
            + index_hash
            + methods_slots
        )
        return data_section + fd_enc + index_enc + footer

    def test_unreal_aes256_ecb_and_encrypted_pak_v11_auto_key_discovery_and_selection(self):
        from engines.unreal.aes_finder import (
            _pure_aes256_ecb_decrypt,
            _pure_aes256_ecb_encrypt,
            aes256_ecb_decrypt,
            aes256_ecb_encrypt,
            parse_aes_key_text,
        )
        from engines.unreal.pak_parser import extract_pak_entry_by_path, parse_pak_header_and_entries
        from formats.locres_handler import LOCMETA_MAGIC, build_locres_bytes, parse_locres_bytes, write_fstring

        # 1. التحقق من متجه NIST FIPS-197 (bcrypt والبديل البرمجي الخالص) وتحليل نص المفتاح
        nist_key = bytes.fromhex("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f")
        nist_pt = bytes.fromhex("00112233445566778899aabbccddeeff")
        nist_ct = bytes.fromhex("8ea2b7ca516745bfeafc49904b496089")
        self.assertEqual(aes256_ecb_encrypt(nist_pt, nist_key), nist_ct)
        self.assertEqual(aes256_ecb_decrypt(nist_ct, nist_key), nist_pt)
        self.assertEqual(_pure_aes256_ecb_encrypt(nist_pt, nist_key), nist_ct)
        self.assertEqual(_pure_aes256_ecb_decrypt(nist_ct, nist_key), nist_pt)

        aes_key = bytes.fromhex("3b644efcef387a760b33b54cc8f63ee61f16e755fad17e11a7f56ff571241371")
        self.assertEqual(parse_aes_key_text("0x" + aes_key.hex()), aes_key)
        self.assertEqual(parse_aes_key_text(base64.b64encode(aes_key).decode("ascii")), aes_key)
        self.assertIsNone(parse_aes_key_text("not_a_key"))

        # 2. تضمين المفتاح في .text عبر تعليمات x64: C7 45 <disp8> <imm32>
        c7_code = bytearray(b"\x90" * 16)
        for i in range(8):
            disp8 = struct.pack("<b", -48 + i * 4)
            c7_code.extend(b"\xc7\x45" + disp8 + aes_key[i * 4 : (i + 1) * 4])
        c7_code.extend(b"\x90" * 16)

        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = os.path.join(tmp, "MyGame", "Binaries", "Win64")
            paks_dir = os.path.join(tmp, "MyGame", "Content", "Paks")
            os.makedirs(bin_dir)
            os.makedirs(paks_dir)
            exe_path = os.path.join(bin_dir, "MyGame-Win64-Shipping.exe")
            with open(exe_path, "wb") as f:
                f.write(self._build_pe64_with_text(bytes(c7_code)))

            locmeta_blob = (
                LOCMETA_MAGIC
                + struct.pack("<B", 1)
                + write_fstring("en")
                + write_fstring("en/Game.locres")
                + struct.pack("<I", 4)
                + write_fstring("en")
                + write_fstring("ms")
                + write_fstring("fil")
                + write_fstring("hi")
            )
            game_en_locres = build_locres_bytes(
                [("Menu", "Play", "Start Journey"), ("Menu", "Exit", "Exit Realm")],
                version=3,
            )
            game_ms_locres = build_locres_bytes([("Menu", "Play", "Mulakan")], version=3)
            game_fil_locres = build_locres_bytes([("Menu", "Play", "Simulan")], version=3)
            game_en_po = b'msgid "Start Journey"\nmsgstr "Start Journey"\n'
            engine_en_locres = build_locres_bytes(
                [(f"EngineNS{i}", f"Key{i}", f"Internal Engine Text {i}") for i in range(6)],
                version=3,
            )
            enc_ini = b"[/Script/Engine.Engine]\nDefaultFontName=Roboto\n"

            pak_path = os.path.join(paks_dir, "MyGame-WindowsNoEditor.pak")
            pak_blob = self._build_encrypted_pak_v11(
                [
                    ("MyGame/Content/Localization/Game/Game.locmeta", locmeta_blob, False, False, False),
                    # استخدام 0x3F لقياس الكتلة الصريح مع ضغط Zlib
                    ("MyGame/Content/Localization/Game/en/Game.locres", game_en_locres, True, False, True),
                    ("MyGame/Content/Localization/Game/ms/Game.locres", game_ms_locres, True, False, True),
                    ("MyGame/Content/Localization/Game/fil/Game.locres", game_fil_locres, True, False, True),
                    ("MyGame/Content/Localization/Game/en/Game.po", game_en_po, True, False, True),
                    ("Engine/Content/Localization/Engine/en/Engine.locres", engine_en_locres, True, False, True),
                    ("MyGame/Config/DefaultEngine.ini", enc_ini, True, True, True),
                ],
                aes_key=aes_key,
            )
            with open(pak_path, "wb") as f:
                f.write(pak_blob)
            pak_sha_before = compute_sha256(pak_path)

            # التحقق من فك التشفير التلقائي وفك ضغط المدخل المشفر DefaultEngine.ini
            pak_info = parse_pak_header_and_entries(pak_path, exe_path=exe_path)
            self.assertIsNotNone(pak_info)
            self.assertTrue(pak_info.index_decrypted)
            self.assertEqual(pak_info.aes_key, aes_key)
            ext_ini = extract_pak_entry_by_path(pak_path, "MyGame/Config/DefaultEngine.ini")
            self.assertIsNotNone(ext_ini)
            self.assertEqual(ext_ini[2], enc_ini)

            # الفحص عبر Pipeline دون لمس مجلد اللعبة
            scan_rep = AutoTranslatorPipeline().scan(tmp)
            self.assertTrue(scan_rep.success)
            self.assertTrue(any("AES-256" in h for h in scan_rep.dll_hints))
            self.assertTrue(any("Cultures=[en, ms, fil, hi]" in h for h in scan_rep.dll_hints))
            self.assertEqual(len(scan_rep.selected_files), 1)
            self.assertTrue(
                scan_rep.selected_files[0].relative_path.endswith("MyGame/Content/Localization/Game/en/Game.locres")
            )
            self.assertFalse(os.path.exists(os.path.join(tmp, ".arabic_translator")))

            # الترجمة الكاملة + بناء ~mods + الاسترجاع
            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Start Journey", "ابدأ الرحلة").replace("Exit Realm", "غادر العالم")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            tr_rep = pipe.translate(tmp)
            self.assertTrue(tr_rep.success, tr_rep.errors)
            self.assertEqual(compute_sha256(pak_path), pak_sha_before)

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            self.assertTrue(os.path.isfile(mod_pak))
            ext_ar = extract_pak_entry_by_path(mod_pak, "MyGame/Content/Localization/Game/en/Game.locres")
            self.assertIsNotNone(ext_ar)
            parsed_ar = parse_locres_bytes(ext_ar[2])
            self.assertEqual(parsed_ar.namespaces[0].entries[0].text, "\u200e\u202bابدأ الرحلة\u202c")
            self.assertEqual(parsed_ar.namespaces[0].entries[1].text, "\u200e\u202bغادر العالم\u202c")

            _, rb_warns = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(rb_warns, [])
            self.assertFalse(os.path.exists(mod_pak))
            self.assertEqual(compute_sha256(pak_path), pak_sha_before)

    def test_unreal_explicit_aes_key_option_and_gui_hints_visibility(self):
        from engines.unreal.pak_parser import extract_pak_entry_by_path
        from formats.locres_handler import build_locres_bytes, parse_locres_bytes
        from core.models import EngineInfo, PipelineReport
        from ui.gui import TranslatorGUI

        aes_key = bytes.fromhex("7a112233445566778899aabbccddeeff00112233445566778899aabbccddeeff")
        with tempfile.TemporaryDirectory() as tmp:
            paks_dir = os.path.join(tmp, "VaultGame", "Content", "Paks")
            os.makedirs(paks_dir)
            en_locres = build_locres_bytes([("UI", "Confirm", "Confirm Action")], version=2)
            pak_path = os.path.join(paks_dir, "VaultGame-WindowsNoEditor.pak")
            with open(pak_path, "wb") as f:
                f.write(
                    self._build_encrypted_pak_v11(
                        [("VaultGame/Content/Localization/Game/en/Game.locres", en_locres, True, True, True)],
                        aes_key=aes_key,
                    )
                )

            # بدون مفتاح: يجب أن يفشل الفحص مع نقل تحذير AES إلى warnings
            no_key_rep = AutoTranslatorPipeline().scan(tmp)
            self.assertFalse(no_key_rep.success)
            self.assertTrue(any("AES" in w for w in no_key_rep.warnings))

            # التحقق من ظهور dll_hints في تنسيق سجل الواجهة دون تكرار warnings
            log_lines = TranslatorGUI._format_report_log_lines(no_key_rep, "فحص")
            self.assertTrue(any("ملاحظات الفحص:" in ln for ln in log_lines))
            self.assertEqual(sum(1 for ln in log_lines if "مشفّر بـ AES" in ln), 1)

            # بتمرير المفتاح صراحةً عبر engine_options: ينجح الفحص والترجمة الكاملة
            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Confirm Action", "تأكيد الإجراء")

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                engine_options={"unreal_aes_key": aes_key.hex()},
            )
            tr_rep = pipe.translate(tmp)
            self.assertTrue(tr_rep.success, tr_rep.errors)
            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            ext_ar = extract_pak_entry_by_path(mod_pak, "VaultGame/Content/Localization/Game/en/Game.locres")
            self.assertIsNotNone(ext_ar)
            self.assertEqual(parse_locres_bytes(ext_ar[2]).namespaces[0].entries[0].text, "\u200e\u202bتأكيد الإجراء\u202c")

            AutoTranslatorPipeline.rollback(tmp)

    def test_unreal_loose_localization_override_saved_game_ini_and_cross_path_rollback(self):
        from formats.locres_handler import (
            LOCRES_MAGIC,
            build_locres_bytes,
            parse_locmeta_bytes,
            parse_locres_bytes,
            serialize_locres_bytes,
            write_fstring,
        )

        # 1. التحقق من الحفاظ الدقيق على نطاق فارغ مرمّز كـ len=1 (\x00) في .locres v3
        v3_body = (
            struct.pack("<II", 1, 1)
            + struct.pack("<I", 0)
            + struct.pack("<i", 1)
            + b"\x00"  # empty namespace encoded as length=1 null byte
            + struct.pack("<II", 1, 0x11223344)
            + write_fstring("Key1")
            + struct.pack("<Ii", 0x55667788, 0)
        )
        v3_str_off = 25 + len(v3_body)
        v3_raw = (
            LOCRES_MAGIC
            + struct.pack("<Bq", 3, v3_str_off)
            + v3_body
            + struct.pack("<I", 1)
            + write_fstring("Open The Secret Door")
            + struct.pack("<i", 1)
        )
        self.assertEqual(serialize_locres_bytes(parse_locres_bytes(v3_raw), {}), v3_raw)

        # 2. اختبار التجاوز المباشر ArabicOverride + Saved/Config/.../Game.ini في LOCALAPPDATA مع حزمة موقّعة (.sig)
        aes_key = bytes.fromhex("3b644efcef387a760b33b54cc8f63ee61f16e755fad17e11a7f56ff571241371")
        with tempfile.TemporaryDirectory() as tmp_game, tempfile.TemporaryDirectory() as tmp_local:
            paks_dir = os.path.join(tmp_game, "ShadowGame", "Content", "Paks")
            bin_dir = os.path.join(tmp_game, "ShadowGame", "Binaries", "Win64")
            os.makedirs(paks_dir)
            os.makedirs(bin_dir)
            with open(os.path.join(bin_dir, "ShadowGame-Win64-Shipping.exe"), "wb") as f:
                f.write(self._build_pe64_with_text(b"\x90" * 16))

            pak_path = os.path.join(paks_dir, "ShadowGame-WindowsNoEditor.pak")
            with open(pak_path, "wb") as f:
                f.write(
                    self._build_encrypted_pak_v11(
                        [("ShadowGame/Content/Localization/Game/en/Game.locres", v3_raw, True, False, True)],
                        aes_key=aes_key,
                    )
                )
            with open(os.path.join(paks_dir, "ShadowGame-WindowsNoEditor.sig"), "wb") as f:
                f.write(b"\xaa\x2d\x83\x73" + b"\x00" * 60)

            user_ini_dir = os.path.join(tmp_local, "ShadowGame", "Saved", "Config", "WindowsNoEditor")
            os.makedirs(user_ini_dir)
            user_game_ini = os.path.join(user_ini_dir, "Game.ini")
            orig_ini_text = "[MyUserSection]\nCustomKey=1\n"
            with open(user_game_ini, "w", encoding="utf-8") as f:
                f.write(orig_ini_text)

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Open The Secret Door", "افتح الباب السري")

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                    engine_options={"unreal_aes_key": aes_key.hex()},
                )
                rep = pipe.translate(tmp_game)
                self.assertTrue(rep.success, rep.errors)
                self.assertIn("ArabicOverride", rep.injection.message)

                ov_dir = os.path.join(tmp_game, "ShadowGame", "Content", "Localization", "ArabicOverride")
                locmeta_path = os.path.join(ov_dir, "ArabicOverride.locmeta")
                en_ov_path = os.path.join(ov_dir, "en", "ArabicOverride.locres")
                ar_ov_path = os.path.join(ov_dir, "ar", "ArabicOverride.locres")
                self.assertTrue(os.path.isfile(locmeta_path))
                self.assertTrue(os.path.isfile(en_ov_path))
                self.assertTrue(os.path.isfile(ar_ov_path))

                with open(locmeta_path, "rb") as f:
                    lm = parse_locmeta_bytes(f.read())
                self.assertEqual(lm.native_culture, "en")
                self.assertEqual(lm.compiled_cultures, ["en", "ar"])

                for lp in (en_ov_path, ar_ov_path):
                    with open(lp, "rb") as f:
                        self.assertEqual(
                            parse_locres_bytes(f.read()).namespaces[0].entries[0].text,
                            "\u200e\u202bافتح الباب السري\u202c",
                        )

                with open(user_game_ini, "r", encoding="utf-8") as f:
                    updated_ini = f.read()
                self.assertIn("[MyUserSection]\nCustomKey=1", updated_ini)
                self.assertIn(
                    "[Internationalization]\n+LocalizationPaths=%GAMEDIR%Content/Localization/ArabicOverride",
                    updated_ini,
                )
                self.assertFalse(os.path.exists(user_game_ini + ".bak"))

                _, rb_warns = AutoTranslatorPipeline.rollback(tmp_game)
                self.assertEqual(rb_warns, [])
                self.assertFalse(os.path.exists(locmeta_path))
                self.assertFalse(os.path.exists(en_ov_path))
                self.assertFalse(os.path.exists(ar_ov_path))
                with open(user_game_ini, "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), orig_ini_text)

    def _run_synthetic_ufontface_scenario(self, with_sig: bool) -> None:
        from engines.unreal.font_patcher import (
            ARABIC_FONTS_PACKAGE_PREFIX,
            check_ttf_glyph_coverage,
            parse_uasset_summary_and_names,
            ue_fname_hashes,
        )
        from engines.unreal.pak_parser import (
            UASSET_MAGIC,
            UASSET_MAGIC_BYTES,
            build_unreal_pak_blob,
            extract_pak_entry_by_path,
        )
        from formats.locres_handler import build_locmeta_bytes, build_locres_bytes, write_fstring

        def _build_sfnt(ranges):
            segments = sorted(ranges) + [(0xFFFF, 0xFFFF)]
            seg_count = len(segments)
            end_counts = b"".join(struct.pack(">H", e) for _, e in segments)
            start_counts = b"".join(struct.pack(">H", s) for s, _ in segments)
            deltas = b"".join(
                struct.pack(">H", (1 - s) & 0xFFFF if s != 0xFFFF else 1)
                for s, _ in segments
            )
            range_offs = b"\x00\x00" * seg_count
            sub_body = end_counts + b"\x00\x00" + start_counts + deltas + range_offs
            sub_len = 14 + len(sub_body)
            sub_hdr = struct.pack(">HHHHHHH", 4, sub_len, 0, seg_count * 2, 2, 0, 0)
            cmap_tbl = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12) + sub_hdr + sub_body
            sfnt_hdr = (
                b"\x00\x01\x00\x00"
                + struct.pack(">HHHH", 1, 16, 0, 0)
                + b"cmap"
                + struct.pack(">III", 0, 28, len(cmap_tbl))
            )
            return sfnt_hdr + cmap_tbl

        def _build_ufontface(pkg_path, obj_name, ufont_src):
            names = [
                pkg_path,
                "/Script/CoreUObject",
                "/Script/Engine",
                "Class",
                obj_name,
                "Default__FontFace",
                "FontFace",
                "None",
                "Package",
                "SourceFilename",
                "StrProperty",
            ]
            name_map = b"".join(
                write_fstring(s) + struct.pack("<HH", *ue_fname_hashes(s))
                for s in names
            )
            src_fstr = write_fstring(ufont_src)
            uexp = (
                struct.pack("<ii", 9, 0)
                + struct.pack("<ii", 10, 0)
                + struct.pack("<ii", len(src_fstr), 0)
                + b"\x00"
                + src_fstr
                + struct.pack("<ii", 7, 0)
                + (b"\x00" * 8)
                + UASSET_MAGIC_BYTES
            )
            imp0 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 1, 0)
            imp1 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 2, 0)
            imp2 = struct.pack("<iiiiiii", 1, 0, 3, 0, -2, 6, 0)
            imports_bytes = imp0 + imp1 + imp2

            name_offset = 193
            imp_offset = name_offset + len(name_map)
            exp_offset = imp_offset + len(imports_bytes)
            depends_offset = exp_offset + 104
            asset_reg_offset = depends_offset + 4
            preload_offset = asset_reg_offset + 4
            total_header_size = preload_offset + 8

            export_buf = bytearray(104)
            struct.pack_into(
                "<iiiiiiIqq",
                export_buf,
                0,
                -3,
                0,
                0,
                0,
                4,
                0,
                0,
                len(uexp) - 4,
                total_header_size,
            )

            pre_sum = (
                struct.pack("<Iiiiiii", UASSET_MAGIC, -7, 0, 0, 0, 0, total_header_size)
                + write_fstring("None")
                + struct.pack("<Iii", 0x80000000, len(names), name_offset)
            )
            summary = bytearray(193)
            summary[: len(pre_sum)] = pre_sum
            struct.pack_into("<iiiiiii", summary, 49, 0, 0, 1, exp_offset, 3, imp_offset, depends_offset)
            struct.pack_into("<ii", summary, 109, 1, 1)
            struct.pack_into("<iii", summary, 165, asset_reg_offset, 0, 0)
            struct.pack_into("<q", summary, 169, total_header_size + len(uexp) - 4)
            struct.pack_into("<ii", summary, 185, 2, preload_offset)

            return (
                bytes(summary)
                + name_map
                + imports_bytes
                + bytes(export_buf)
                + struct.pack("<iii", 0, 0, 0)
                + b"\x00" * 4
            ), uexp

        latin_ufont = _build_sfnt([(0x0030, 0x0039), (0x0041, 0x005A), (0x0061, 0x007A)])
        arabic_ufont = _build_sfnt([(0x0030, 0x0039), (0x0041, 0x005A), (0x0061, 0x007A), (0x0620, 0x064A)])
        self.assertEqual(check_ttf_glyph_coverage(latin_ufont), (True, False))
        self.assertEqual(check_ttf_glyph_coverage(arabic_ufont), (True, True))

        roboto_uasset, roboto_uexp = _build_ufontface(
            "/Engine/EngineFonts/Faces/RobotoRegular",
            "RobotoRegular",
            "../../../Engine/Content/EngineFonts/Faces/RobotoRegular.ufont",
        )
        custom_uasset, custom_uexp = _build_ufontface(
            "/Game/UI/Fonts/CustomFontFace",
            "CustomFontFace",
            "../../../FontGame/Content/UI/Fonts/CustomFontFace.ufont",
        )
        already_ar_uasset, already_ar_uexp = _build_ufontface(
            "/Game/UI/Fonts/ExistingArabicFace",
            "ExistingArabicFace",
            "../../../FontGame/Content/UI/Fonts/ExistingArabicFace.ufont",
        )

        with tempfile.TemporaryDirectory() as tmp_root:
            tmp_game = os.path.join(tmp_root, "GameDir")
            tmp_local = os.path.join(tmp_root, "LocalAppData")
            paks_dir = os.path.join(tmp_game, "FontGame", "Content", "Paks")
            bin_dir = os.path.join(tmp_game, "FontGame", "Binaries", "Win64")
            os.makedirs(paks_dir, exist_ok=True)
            os.makedirs(bin_dir, exist_ok=True)

            exe_path = os.path.join(bin_dir, "FontGame-Win64-Shipping.exe")
            with open(exe_path, "wb") as f:
                f.write(b"MZ" + b"\x00" * 256)

            locmeta_bytes = build_locmeta_bytes("en", "en/Game.locres", ["en"], version=1)
            locres_bytes = build_locres_bytes([("UI", "Start", "Start New Game")])
            base_engine_ini = (
                b"[CoreRedirects]\n"
                b'+PackageRedirects=(OldName="/Engine/OldPkg",NewName="/Engine/NewPkg")\n'
            )

            pak_bytes = build_unreal_pak_blob(
                {
                    "Engine/Config/BaseEngine.ini": base_engine_ini,
                    "Engine/Content/EngineFonts/Faces/RobotoRegular.uasset": roboto_uasset,
                    "Engine/Content/EngineFonts/Faces/RobotoRegular.uexp": roboto_uexp,
                    "Engine/Content/EngineFonts/Faces/RobotoRegular.ufont": latin_ufont,
                    "FontGame/Content/UI/Fonts/CustomFontFace.uasset": custom_uasset,
                    "FontGame/Content/UI/Fonts/CustomFontFace.uexp": custom_uexp,
                    "FontGame/Content/UI/Fonts/CustomFontFace.ufont": latin_ufont,
                    "FontGame/Content/UI/Fonts/ExistingArabicFace.uasset": already_ar_uasset,
                    "FontGame/Content/UI/Fonts/ExistingArabicFace.uexp": already_ar_uexp,
                    "FontGame/Content/UI/Fonts/ExistingArabicFace.ufont": arabic_ufont,
                    "FontGame/Content/Localization/Game/Game.locmeta": locmeta_bytes,
                    "FontGame/Content/Localization/Game/en/Game.locres": locres_bytes,
                },
                mount_point="../../../",
                version=8,
            )
            with open(os.path.join(paks_dir, "FontGame-WindowsNoEditor.pak"), "wb") as f:
                f.write(pak_bytes)
            if with_sig:
                with open(os.path.join(paks_dir, "FontGame-WindowsNoEditor.sig"), "wb") as f:
                    f.write(b"\x00" * 64)

            user_engine_ini = os.path.join(
                tmp_local, "FontGame", "Saved", "Config", "WindowsNoEditor", "Engine.ini"
            )
            os.makedirs(os.path.dirname(user_engine_ini), exist_ok=True)
            orig_engine_text = "[Audio]\nVolume=0.8\n"
            with open(user_engine_ini, "w", encoding="utf-8", newline="\n") as f:
                f.write(orig_engine_text)

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Start New Game", "بدء لعبة جديدة")

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                )
                rep = pipe.translate(tmp_game)
                self.assertTrue(rep.success, rep.errors)

                font_dir = os.path.join(tmp_game, "FontGame", "Content", "Localization", "ArabicFonts")
                mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
                cloned_paths = []
                for obj_name in ("RobotoRegular", "CustomFontFace"):
                    for ext in ("uasset", "uexp", "ufont"):
                        self.assertIsNotNone(
                            extract_pak_entry_by_path(
                                mod_pak, f"FontGame/Content/Localization/ArabicFonts/{obj_name}.{ext}"
                            )
                        )
                    c_uasset_p = os.path.join(font_dir, f"{obj_name}.uasset")
                    c_uexp_p = os.path.join(font_dir, f"{obj_name}.uexp")
                    c_ufont_p = os.path.join(font_dir, f"{obj_name}.ufont")
                    if with_sig:
                        for p in (c_uasset_p, c_uexp_p, c_ufont_p):
                            self.assertFalse(os.path.exists(p), f"Loose file must not exist when .sig present: {p}")
                        continue

                    for p in (c_uasset_p, c_uexp_p, c_ufont_p):
                        self.assertTrue(os.path.isfile(p), f"Missing cloned asset: {p}")
                    cloned_paths.extend((c_uasset_p, c_uexp_p, c_ufont_p))

                    with open(c_uasset_p, "rb") as f:
                        c_uasset = f.read()
                    with open(c_uexp_p, "rb") as f:
                        c_uexp = f.read()

                    parsed_cloned = parse_uasset_summary_and_names(c_uasset)
                    self.assertIsNotNone(parsed_cloned)
                    self.assertEqual(parsed_cloned["exports"][0]["object_name"], obj_name)
                    cloned_names = [n["name"] for n in parsed_cloned["names"]]
                    self.assertIn(f"{ARABIC_FONTS_PACKAGE_PREFIX}/{obj_name}", cloned_names)
                    self.assertIn(obj_name, cloned_names)
                    for n in parsed_cloned["names"]:
                        self.assertEqual(ue_fname_hashes(n["name"]), (n["non_case_hash"], n["case_hash"]))
                    self.assertIn(
                        f"../../../FontGame/Content/Localization/ArabicFonts/{obj_name}.ufont".encode("ascii"),
                        c_uexp,
                    )

                with open(user_engine_ini, "r", encoding="utf-8") as f:
                    eng_text = f.read()
                if with_sig:
                    self.assertEqual(eng_text, orig_engine_text)
                    self.assertNotIn("[CoreRedirects]", eng_text)
                    self.assertIn("EXCLUDE_NONPAK_UE_EXTENSIONS", rep.injection.message)
                else:
                    self.assertIn("[Audio]\nVolume=0.8", eng_text)
                    self.assertIn("[CoreRedirects]", eng_text)
                    self.assertNotIn("+PackageRedirects=", eng_text)
                    self.assertNotIn("+ObjectRedirects=", eng_text)
                    self.assertIn('PackageRedirects=(OldName="/Engine/OldPkg",NewName="/Engine/NewPkg")', eng_text)
                    self.assertIn(
                        f'PackageRedirects=(OldName="/Engine/EngineFonts/Faces/RobotoRegular",NewName="{ARABIC_FONTS_PACKAGE_PREFIX}/RobotoRegular")',
                        eng_text,
                    )
                    self.assertIn(
                        f'PackageRedirects=(OldName="/Game/UI/Fonts/CustomFontFace",NewName="{ARABIC_FONTS_PACKAGE_PREFIX}/CustomFontFace")',
                        eng_text,
                    )
                    self.assertNotIn("ObjectRedirects=(OldName=\"/Game/UI/Fonts/CustomFontFace", eng_text)
                    self.assertNotIn("ExistingArabicFace", eng_text)

                _, rb_warns = AutoTranslatorPipeline.rollback(tmp_game)
                self.assertEqual(rb_warns, [])
                for p in cloned_paths:
                    self.assertFalse(os.path.exists(p), f"Rollback failed to remove {p}")
                with open(user_engine_ini, "r", encoding="utf-8") as f:
                    self.assertEqual(f.read(), orig_engine_text)

    def test_unreal_ufontface_cloning_core_redirects_and_rollback(self):
        self._run_synthetic_ufontface_scenario(with_sig=False)

    def test_unreal_signed_pak_skips_engine_ini_font_redirects(self):
        self._run_synthetic_ufontface_scenario(with_sig=True)

    @staticmethod
    def _build_synthetic_pe64_with_freetype(
        path: str,
        imported_dlls: tuple = ("version.dll", "WINHTTP.dll", "dwmapi.dll"),
        time_date_stamp: int = 0x64ABCDEF,
        ambiguous_decoy: bool = False,
        include_lazy_marker: bool = False,
    ) -> dict:
        # تخطيط أقسام PE64:
        # 0x0000..0x0400: PE Headers
        # .text  rptr=0x0400, vrva=0x1000, size=0x1000
        # .rdata rptr=0x1400, vrva=0x2000, size=0x1000
        # .pdata rptr=0x2400, vrva=0x3000, size=0x1000
        text_rptr, text_vrva = 0x0400, 0x1000
        rdata_rptr, rdata_vrva = 0x1400, 0x2000
        pdata_rptr, pdata_vrva = 0x2400, 0x3000
        size_of_image = 0x4000

        text_buf = bytearray(0x1000)
        rdata_buf = bytearray(0x1000)
        pdata_buf = bytearray(0x1000)

        # جدول الاستيراد في .rdata (بدءاً من rdata+0x000)
        imp_desc_off = 0
        str_off = (len(imported_dlls) + 1) * 20
        for idx, dll in enumerate(imported_dlls):
            name_rva = rdata_vrva + str_off
            struct.pack_into("<IIIII", rdata_buf, imp_desc_off + idx * 20, 0, 0, 0, name_rva, 0)
            b_name = dll.encode("ascii") + b"\x00"
            rdata_buf[str_off : str_off + len(b_name)] = b_name
            str_off += len(b_name)
        imp_sz = (len(imported_dlls) + 1) * 20

        marker_rva = 0
        if include_lazy_marker:
            str_off = (str_off + 3) & ~3
            marker_bytes = "Took %f seconds to synchronously load lazily loaded font".encode("utf-16-le") + b"\x00\x00"
            rdata_buf[str_off : str_off + len(marker_bytes)] = marker_bytes
            marker_rva = rdata_vrva + str_off
            str_off += len(marker_bytes)

        # الدوال داخل .text:
        # 1) lazy_loader (0x1000..0x1080) -> LEA marker_rva, CALL ft_new_memory_face
        # 2) ft_new_memory_face (0x1100..0x1150) -> يحتوي 48 85 d2 و 8d 42 06 و 01 00 00 00 و CALL ft_open_face_internal
        # 3) ft_open_face (0x1180..0x1194) -> غلاف 20 بايت يستدعي ft_open_face_internal
        # 4) ft_open_face_internal (0x1200..0x1400) -> 512 بايت
        # 5) decoy (اختياري 0x1500..0x1550 -> 0x1600..0x1800) لإجبار التحول إلى lazy_font_fallback
        ft_internal_rva = text_vrva + 0x200
        ft_internal_end = ft_internal_rva + 0x200

        ft_new_rva = text_vrva + 0x100
        ft_new_end = ft_new_rva + 0x50
        ft_new_call_site = ft_new_rva + 0x30
        text_buf[0x100:0x112] = (
            b"\x48\x85\xd2"
            + b"\x8d\x42\x06"
            + b"\xc7\x44\x24\x30\x01\x00\x00\x00"
            + b"\x90\x90\x90\x90"
        )
        disp_new = ft_internal_rva - (ft_new_call_site + 5)
        text_buf[0x130:0x135] = b"\xe8" + struct.pack("<i", disp_new)
        text_buf[0x14F] = 0xC3

        ft_open_rva = text_vrva + 0x180
        ft_open_end = ft_open_rva + 0x14
        ft_open_call_site = ft_open_rva + 0x09
        disp_open = ft_internal_rva - (ft_open_call_site + 5)
        text_buf[0x189:0x18E] = b"\xe8" + struct.pack("<i", disp_open)
        text_buf[0x193] = 0xC3

        pdata_entries = [
            (ft_new_rva, ft_new_end),
            (ft_open_rva, ft_open_end),
            (ft_internal_rva, ft_internal_end),
        ]

        if include_lazy_marker:
            lazy_rva = text_vrva + 0x000
            lazy_end = lazy_rva + 0x80
            # LEA rdx, [rip + disp] at +0x10 (bytes 48 8d 15 disp)
            lea_off = 0x10
            disp_lea = marker_rva - (lazy_rva + lea_off + 7)
            text_buf[lea_off : lea_off + 7] = b"\x48\x8d\x15" + struct.pack("<i", disp_lea)
            # CALL ft_new_memory_face at +0x40
            call_lazy_off = 0x40
            disp_call_new = ft_new_rva - (lazy_rva + call_lazy_off + 5)
            text_buf[call_lazy_off : call_lazy_off + 5] = b"\xe8" + struct.pack("<i", disp_call_new)
            text_buf[0x7F] = 0xC3
            pdata_entries.append((lazy_rva, lazy_end))

        if ambiguous_decoy:
            decoy_rva = text_vrva + 0x500
            decoy_end = decoy_rva + 0x50
            decoy_target_rva = text_vrva + 0x600
            decoy_target_end = decoy_target_rva + 0x200
            text_buf[0x500:0x50E] = b"\x48\x85\xd2\x8d\x42\x06\xc7\x44\x24\x30\x01\x00\x00\x00"
            text_buf[0x530:0x535] = b"\xe8" + struct.pack("<i", decoy_target_rva - (decoy_rva + 0x35))
            text_buf[0x54F] = 0xC3
            pdata_entries.extend([(decoy_rva, decoy_end), (decoy_target_rva, decoy_target_end)])

        pdata_entries.sort(key=lambda x: x[0])
        for idx, (b, e) in enumerate(pdata_entries):
            struct.pack_into("<III", pdata_buf, idx * 12, b, e, 0)
        exc_sz = len(pdata_entries) * 12

        hdr = bytearray(0x400)
        hdr[0:2] = b"MZ"
        pe_off = 0x80
        struct.pack_into("<I", hdr, 0x3C, pe_off)
        hdr[pe_off : pe_off + 4] = b"PE\x00\x00"
        opt_size = 240
        # FileHeader: Machine=0x8664, NumberOfSections=3, TimeDateStamp, SizeOfOptionalHeader=240
        struct.pack_into("<HHIIIHH", hdr, pe_off + 4, 0x8664, 3, time_date_stamp, 0, 0, opt_size, 0x0022)
        opt_off = pe_off + 24
        struct.pack_into("<H", hdr, opt_off, 0x020B)
        struct.pack_into("<I", hdr, opt_off + 56, size_of_image)
        struct.pack_into("<I", hdr, opt_off + 108, 16)
        dd_off = opt_off + 112
        struct.pack_into("<II", hdr, dd_off + 8, rdata_vrva, imp_sz)  # IMPORT
        struct.pack_into("<II", hdr, dd_off + 24, pdata_vrva, exc_sz)  # EXCEPTION

        sec_off = opt_off + opt_size
        for idx, (sname, vrva, rptr) in enumerate(
            ((b".text\x00\x00\x00", text_vrva, text_rptr), (b".rdata\x00\x00", rdata_vrva, rdata_rptr), (b".pdata\x00\x00", pdata_vrva, pdata_rptr))
        ):
            s = sec_off + idx * 40
            hdr[s : s + 8] = sname
            struct.pack_into("<IIII", hdr, s + 8, 0x1000, vrva, 0x1000, rptr)

        with open(path, "wb") as f:
            f.write(bytes(hdr) + bytes(text_buf) + bytes(rdata_buf) + bytes(pdata_buf))

        return {
            "time_date_stamp": time_date_stamp,
            "size_of_image": size_of_image,
            "target_rva": ft_internal_rva,
            "call_sites": [ft_new_call_site, ft_open_call_site],
        }

    def test_unreal_runtime_font_proxy_pe_analysis_and_fallback(self):
        from engines.unreal.runtime_font_proxy import inspect_unreal_exe_for_font_proxy

        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = os.path.join(tmp, "MyGame", "Binaries", "Win64")
            os.makedirs(bin_dir, exist_ok=True)
            exe_path = os.path.join(bin_dir, "MyGame-Win64-Shipping.exe")

            # 1. مسح بنيوي عبر .pdata واختيار version.dll
            meta = self._build_synthetic_pe64_with_freetype(exe_path)
            info = inspect_unreal_exe_for_font_proxy(exe_path, tmp)
            self.assertEqual(info.arch, "x64")
            self.assertFalse(info.anti_cheat_detected)
            self.assertEqual(info.chosen_proxy_dll, "version.dll")
            self.assertEqual(info.discovery_method, "pdata_structural")
            self.assertEqual(info.hook_target_rva, meta["target_rva"])
            self.assertEqual(info.hook_call_sites, meta["call_sites"])

            # 2. عند وجود version.dll ثم winhttp.dll غير مُتتبّعين، يتراجع الترتيب إلى winhttp.dll ثم dwmapi.dll
            with open(os.path.join(bin_dir, "version.dll"), "wb") as f:
                f.write(b"MZ")
            info_fb1 = inspect_unreal_exe_for_font_proxy(exe_path, tmp)
            self.assertEqual(info_fb1.chosen_proxy_dll, "winhttp.dll")
            with open(os.path.join(bin_dir, "winhttp.dll"), "wb") as f:
                f.write(b"MZ")
            info_fb2 = inspect_unreal_exe_for_font_proxy(exe_path, tmp)
            self.assertEqual(info_fb2.chosen_proxy_dll, "dwmapi.dll")
            os.remove(os.path.join(bin_dir, "winhttp.dll"))
            os.remove(os.path.join(bin_dir, "version.dll"))

            # 3. تعدد المرشحين يحفّز استراتيجية تتبّع الخط الكسول lazy_font_fallback
            meta2 = self._build_synthetic_pe64_with_freetype(
                exe_path, ambiguous_decoy=True, include_lazy_marker=True
            )
            info_lazy = inspect_unreal_exe_for_font_proxy(exe_path, tmp)
            self.assertEqual(info_lazy.discovery_method, "lazy_font_fallback")
            self.assertEqual(info_lazy.hook_target_rva, meta2["target_rva"])
            self.assertEqual(info_lazy.hook_call_sites, meta2["call_sites"])

            # 4. اكتشاف نظام مكافحة الغش يوقف الحقن بأمان
            eac_path = os.path.join(bin_dir, "EasyAntiCheat_x64.dll")
            with open(eac_path, "wb") as f:
                f.write(b"")
            info_ac = inspect_unreal_exe_for_font_proxy(exe_path, tmp)
            self.assertTrue(info_ac.anti_cheat_detected)
            self.assertIn("EasyAntiCheat", info_ac.anti_cheat_reason or "")
            self.assertIsNone(info_ac.chosen_proxy_dll)

    def test_unreal_signed_pak_runtime_proxy_end_to_end_update_and_rollback(self):
        from engines.unreal.pak_parser import build_unreal_pak_blob
        from formats.locres_handler import build_locmeta_bytes, build_locres_bytes

        with tempfile.TemporaryDirectory() as tmp_root:
            tmp_game = os.path.join(tmp_root, "SignedGame")
            tmp_local = os.path.join(tmp_root, "LocalAppData")
            bin_dir = os.path.join(tmp_game, "SignedGame", "Binaries", "Win64")
            paks_dir = os.path.join(tmp_game, "SignedGame", "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            exe_path = os.path.join(bin_dir, "SignedGame-Win64-Shipping.exe")
            pe_meta = self._build_synthetic_pe64_with_freetype(exe_path)

            locmeta_bytes = build_locmeta_bytes("en", "en/Game.locres", ["en"], version=1)
            locres_bytes = build_locres_bytes([("UI", "Start", "Start New Game")])
            pak_bytes = build_unreal_pak_blob(
                {
                    "SignedGame/Content/Localization/Game/Game.locmeta": locmeta_bytes,
                    "SignedGame/Content/Localization/Game/en/Game.locres": locres_bytes,
                },
                mount_point="../../../",
                version=8,
            )
            with open(os.path.join(paks_dir, "SignedGame-WindowsNoEditor.pak"), "wb") as f:
                f.write(pak_bytes)
            with open(os.path.join(paks_dir, "SignedGame-WindowsNoEditor.sig"), "wb") as f:
                f.write(b"\x00" * 64)

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Start New Game", "بدء لعبة جديدة")

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
                )
                rep = pipe.translate(tmp_game)
                self.assertTrue(rep.success, rep.errors)
                self.assertIn("version.dll", rep.injection.message)

                proxy_dll = os.path.join(bin_dir, "version.dll")
                proxy_ini = os.path.join(bin_dir, "arabic_ue_font.ini")
                proxy_log = os.path.join(bin_dir, "arabic_ue_font.log")
                fonts_dir = os.path.join(tmp_game, "SignedGame", "Content", "Localization", "ArabicFonts")
                reg_font = os.path.join(fonts_dir, "NotoKufiArabic-Regular.ttf")
                bold_font = os.path.join(fonts_dir, "NotoKufiArabic-Bold.ttf")
                light_font = os.path.join(fonts_dir, "NotoKufiArabic-Light.ttf")

                for p in (proxy_dll, proxy_ini, reg_font, bold_font, light_font):
                    self.assertTrue(os.path.isfile(p), f"Missing deployed proxy file: {p}")

                with open(proxy_ini, "r", encoding="utf-8") as f:
                    ini_txt = f.read()
                self.assertIn("TargetExe=SignedGame-Win64-Shipping.exe", ini_txt)
                self.assertIn(f"PeTimeDateStamp=0x{pe_meta['time_date_stamp']:08X}", ini_txt)
                self.assertIn(f"HookTargetRva=0x{pe_meta['target_rva']:X}", ini_txt)
                self.assertIn("BoldFont=", ini_txt)
                self.assertIn("LightFont=", ini_txt)

                # تحديث الخط لخط مخصص يحدث arabic_ue_font.ini تلقائياً
                custom_ttf = os.path.join(tmp_root, "CustomArabic.ttf")
                with open(reg_font, "rb") as f:
                    with open(custom_ttf, "wb") as out:
                        out.write(f.read())
                uf_rep = pipe.update_font(tmp_game, font_path=custom_ttf)
                self.assertTrue(uf_rep.success, uf_rep.errors)
                custom_dst = os.path.join(fonts_dir, "CustomArabic.ttf")
                self.assertTrue(os.path.isfile(custom_dst))
                with open(proxy_ini, "r", encoding="utf-8") as f:
                    ini_custom = f.read()
                self.assertIn("CustomArabic.ttf", ini_custom)
                self.assertNotIn("BoldFont=", ini_custom)

                # محاكاة سجل التشغيل والتحقق من حذفه مع باقي الملفات عند Rollback
                with open(proxy_log, "w", encoding="utf-8") as f:
                    f.write("[ok] test\n")

                _, rb_warns = AutoTranslatorPipeline.rollback(tmp_game)
                self.assertEqual(rb_warns, [])
                for p in (proxy_dll, proxy_ini, proxy_log, reg_font, bold_font, light_font, custom_dst):
                    self.assertFalse(os.path.exists(p), f"Rollback failed to remove {p}")

    def test_unreal_runtime_proxy_dll_forwarding_smoke(self):
        import subprocess
        import sys

        x64_dir = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "injectors",
            "unreal_runtime",
            "x64",
        )
        ver_path = os.path.join(x64_dir, "version.dll")
        dwm_path = os.path.join(x64_dir, "dwmapi.dll")
        wh_path = os.path.join(x64_dir, "winhttp.dll")
        self.assertTrue(os.path.isfile(ver_path))
        self.assertTrue(os.path.isfile(dwm_path))
        self.assertTrue(os.path.isfile(wh_path))

        code = (
            "import ctypes; "
            f"ver=ctypes.WinDLL(r'{ver_path}'); "
            "dummy=ctypes.c_uint(0); "
            "sz=ver.GetFileVersionInfoSizeW(r'C:\\Windows\\System32\\kernel32.dll', ctypes.byref(dummy)); "
            "assert sz > 0, sz; "
            f"d=ctypes.WinDLL(r'{dwm_path}'); "
            "v=ctypes.c_int(0); "
            "hr=d.DwmIsCompositionEnabled(ctypes.byref(v)); "
            "assert hr == 0, hex(hr); "
            f"w=ctypes.WinDLL(r'{wh_path}'); "
            "ok=w.WinHttpCheckPlatform(); "
            "assert ok in (0, 1), ok; "
            "print('PROXY_OK')"
        )
        with tempfile.TemporaryDirectory() as cwd_tmp:
            res = subprocess.run(
                [sys.executable, "-c", code],
                cwd=cwd_tmp,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            self.assertIn("PROXY_OK", res.stdout)
            self.assertFalse(os.path.exists(os.path.join(cwd_tmp, "arabic_ue_font.log")))


class UnrealExeLocTextAndUe58FontProxyTests(unittest.TestCase):
    @staticmethod
    def _build_ue58_combined_pe64(
        path: str,
        project_name: str,
        loctext_entries: list,
    ) -> dict:
        """بناء PE64 متكامل يجمع استيراد dwmapi.dll و FreeType بـ .pdata مجزأة (LTCG) ونصوص LOCTEXT."""
        text_vrva, text_rptr = 0x1000, 0x400
        rdata_vrva, rdata_rptr = 0x3000, 0x2400
        pdata_vrva, pdata_rptr = 0x5000, 0x4400
        size_of_image = 0x6000
        time_date_stamp = 0x67123456

        text_buf = bytearray(0x2000)
        rdata_buf = bytearray(0x2000)
        pdata_buf = bytearray(0x1000)

        # 1) جدول الاستيراد (dwmapi.dll) في .rdata+0x000
        imported_dlls = ["KERNEL32.dll", "dwmapi.dll"]
        imp_desc_off = 0
        str_off = (len(imported_dlls) + 1) * 20
        for idx, dll in enumerate(imported_dlls):
            name_rva = rdata_vrva + str_off
            struct.pack_into("<IIIII", rdata_buf, imp_desc_off + idx * 20, 0, 0, 0, name_rva, 0)
            b_name = dll.encode("ascii") + b"\x00"
            rdata_buf[str_off : str_off + len(b_name)] = b_name
            str_off += len(b_name)
        imp_sz = (len(imported_dlls) + 1) * 20
        str_off = (str_off + 3) & ~3

        # 2) سلاسل UTF-16LE في .rdata
        str_rvas = {}

        def _add_u16(s: str) -> int:
            nonlocal str_off
            if s in str_rvas:
                return str_rvas[s]
            if str_off == 0 or rdata_buf[str_off - 2 : str_off] != b"\x00\x00":
                str_off += 2
            rva = rdata_vrva + str_off
            raw = s.encode("utf-16-le") + b"\x00\x00"
            rdata_buf[str_off : str_off + len(raw)] = raw
            str_off += len(raw)
            str_rvas[s] = rva
            return rva

        anchors = [("InputKeys", "A", "A"), ("InputKeys", "B", "B"), ("InputKeys", "C", "C")]
        for ns, k, v in anchors + list(loctext_entries):
            _add_u16(ns)
            _add_u16(k)
            _add_u16(v)
        _add_u16(f"/Game/{project_name}/Maps/Main")

        # 3) دوال FreeType مع تقسيم .pdata متلاصق لدالة ft_open_face_internal (128B + 440B = 568B)
        ft_internal_rva = text_vrva + 0x200
        ft_internal_chunk1_end = ft_internal_rva + 0x80   # 128 بايت (< 400 بمفردها!)
        ft_internal_chunk2_end = ft_internal_chunk1_end + 0x1B8  # +440 = 568 بايت إجمالاً

        ft_new_rva = text_vrva + 0x100
        ft_new_end = ft_new_rva + 0x50
        ft_new_call_site = ft_new_rva + 0x30
        text_buf[0x100:0x112] = (
            b"\x48\x85\xd2"
            + b"\x8d\x42\x06"
            + b"\xc7\x44\x24\x30\x01\x00\x00\x00"
            + b"\x90\x90\x90\x90"
        )
        text_buf[0x130:0x135] = b"\xe8" + struct.pack("<i", ft_internal_rva - (ft_new_call_site + 5))
        text_buf[0x14F] = 0xC3

        ft_open_rva = text_vrva + 0x180
        ft_open_end = ft_open_rva + 0x14
        ft_open_call_site = ft_open_rva + 0x09
        text_buf[0x189:0x18E] = b"\xe8" + struct.pack("<i", ft_internal_rva - (ft_open_call_site + 5))
        text_buf[0x193] = 0xC3

        # 4) دالة LOCTEXT واستدعاءاتها عند text_buf+0x400
        loctext_fn_rva = text_vrva + 0x400
        text_buf[0x400] = 0xC3
        cursor = 0x440

        def _emit_lea(reg: int, target_rva: int) -> None:
            nonlocal cursor
            rex = 0x4C if reg >= 8 else 0x48
            modrm = 0x05 | ((reg & 7) << 3)
            disp = target_rva - (text_vrva + cursor + 7)
            text_buf[cursor] = rex
            text_buf[cursor + 1] = 0x8D
            text_buf[cursor + 2] = modrm
            struct.pack_into("<i", text_buf, cursor + 3, disp)
            cursor += 7

        def _emit_call(target_rva: int) -> None:
            nonlocal cursor
            disp = target_rva - (text_vrva + cursor + 5)
            text_buf[cursor] = 0xE8
            struct.pack_into("<i", text_buf, cursor + 1, disp)
            cursor += 5

        for ns, k, v in anchors + list(loctext_entries):
            _emit_lea(2, str_rvas[ns])
            _emit_lea(8, str_rvas[k])
            _emit_lea(9, str_rvas[v])
            _emit_call(loctext_fn_rva)

        pdata_entries = [
            (ft_new_rva, ft_new_end),
            (ft_open_rva, ft_open_end),
            (ft_internal_rva, ft_internal_chunk1_end),
            (ft_internal_chunk1_end, ft_internal_chunk2_end),
            (loctext_fn_rva, loctext_fn_rva + 1),
            (text_vrva + 0x440, text_vrva + cursor),
        ]
        pdata_entries.sort(key=lambda x: x[0])
        for idx, (b, e) in enumerate(pdata_entries):
            struct.pack_into("<III", pdata_buf, idx * 12, b, e, 0)
        exc_sz = len(pdata_entries) * 12

        hdr = bytearray(0x400)
        hdr[0:2] = b"MZ"
        pe_off = 0x80
        struct.pack_into("<I", hdr, 0x3C, pe_off)
        hdr[pe_off : pe_off + 4] = b"PE\x00\x00"
        opt_size = 240
        struct.pack_into("<HHIIIHH", hdr, pe_off + 4, 0x8664, 3, time_date_stamp, 0, 0, opt_size, 0x0022)
        opt_off = pe_off + 24
        struct.pack_into("<H", hdr, opt_off, 0x020B)
        struct.pack_into("<I", hdr, opt_off + 56, size_of_image)
        struct.pack_into("<I", hdr, opt_off + 108, 16)
        dd_off = opt_off + 112
        struct.pack_into("<II", hdr, dd_off + 8, rdata_vrva, imp_sz)
        struct.pack_into("<II", hdr, dd_off + 24, pdata_vrva, exc_sz)

        sec_off = opt_off + opt_size
        for idx, (sname, vrva, rptr, sz) in enumerate(
            (
                (b".text\x00\x00\x00", text_vrva, text_rptr, 0x2000),
                (b".rdata\x00\x00", rdata_vrva, rdata_rptr, 0x2000),
                (b".pdata\x00\x00", pdata_vrva, pdata_rptr, 0x1000),
            )
        ):
            s = sec_off + idx * 40
            hdr[s : s + 8] = sname
            struct.pack_into("<IIII", hdr, s + 8, sz, vrva, sz, rptr)

        with open(path, "wb") as f:
            f.write(bytes(hdr) + bytes(text_buf) + bytes(rdata_buf) + bytes(pdata_buf))

        return {
            "time_date_stamp": time_date_stamp,
            "target_rva": ft_internal_rva,
            "call_sites": [ft_new_call_site, ft_open_call_site],
        }

    @staticmethod
    def _build_pak_v11_oodle_entry(internal_rel: str, compressed_stub: bytes) -> bytes:
        import hashlib
        from formats.locres_handler import write_fstring

        sha1 = hashlib.sha1(compressed_stub).digest()
        # Method index = 1 (Oodle في جدول التذييل), block_count = 1
        local_hdr = (
            struct.pack("<qqqI", 0, len(compressed_stub), 64, 1)
            + sha1
            + struct.pack("<IqqBI", 1, 81, 81 + len(compressed_stub), 0, 64)
        )
        data_section = local_hdr + compressed_stub

        flags = (1 << 31) | (1 << 30) | (1 << 29) | (1 << 23) | (1 << 6) | 0x3F
        encoded_entry = struct.pack("<IIII", flags, 64, 0, 64)
        # إعادة ترميز بسجل غير مضغوط في non_encoded_entries عبر entry_loc=-1 لتبسيط الاختبار
        non_encoded = struct.pack("<qqqI", 0, len(compressed_stub), 64, 1) + sha1 + struct.pack("<IqqBI", 1, 0, len(compressed_stub), 0, 64)

        dir_part = "/" + os.path.dirname(internal_rel).replace("\\", "/").strip("/") + "/"
        file_part = os.path.basename(internal_rel)
        full_dir_bytes = (
            struct.pack("<I", 1)
            + write_fstring(dir_part)
            + struct.pack("<I", 1)
            + write_fstring(file_part)
            + struct.pack("<i", -1)
        )
        full_dir_offset = len(data_section)
        full_dir_hash = hashlib.sha1(full_dir_bytes).digest()

        index_offset = full_dir_offset + len(full_dir_bytes)
        index_bytes = (
            write_fstring("../../../")
            + struct.pack("<iQ", 1, 0x123456789ABCDEF0)
            + struct.pack("<i", 0)
            + struct.pack("<i", 1)
            + struct.pack("<qq", full_dir_offset, len(full_dir_bytes))
            + full_dir_hash
            + struct.pack("<i", 0)
            + struct.pack("<i", 1)
            + non_encoded
        )
        index_hash = hashlib.sha1(index_bytes).digest()

        comp_slots = b"Oodle".ljust(32, b"\x00") + b"\x00" * (4 * 32)
        footer = (
            b"\x00" * 16
            + b"\x00"
            + struct.pack("<IIqq", 0x5A6F12E1, 11, index_offset, len(index_bytes))
            + index_hash
            + comp_slots
        )
        return data_section + full_dir_bytes + index_bytes + footer

    def test_unreal_str_crc32_matches_fcrc_and_compact_locres(self):
        import zlib
        from formats.locres_handler import (
            VERSION_COMPACT,
            build_locres_bytes,
            parse_locres_bytes,
            serialize_locres_bytes,
            unreal_str_crc32,
        )

        self.assertEqual(unreal_str_crc32(""), 0)
        for sample in ("Start Game", "Press E to interact", "مرحباً بكم"):
            expected = zlib.crc32(b"".join(struct.pack("<I", ord(ch)) for ch in sample)) & 0xFFFFFFFF
            self.assertEqual(unreal_str_crc32(sample), expected)

        blob = build_locres_bytes([("MyGame", "BtnStart", "Start Game")], version=VERSION_COMPACT)
        parsed = parse_locres_bytes(blob)
        self.assertEqual(parsed.version, VERSION_COMPACT)
        self.assertEqual(parsed.namespaces[0].entries[0].source_hash, unreal_str_crc32("Start Game"))

        updated = serialize_locres_bytes(parsed, {(0, 0): "ابدأ اللعبة"})
        reparsed = parse_locres_bytes(updated)
        self.assertEqual(reparsed.version, VERSION_COMPACT)
        self.assertEqual(reparsed.namespaces[0].entries[0].source_hash, unreal_str_crc32("Start Game"))
        self.assertEqual(reparsed.namespaces[0].entries[0].text, "ابدأ اللعبة")

    def test_exe_loctext_extractor_ue5_branch_pair_and_ue4_order(self):
        from engines.unreal.exe_loctext_extractor import (
            build_mock_unreal_loctext_pe64,
            extract_unreal_exe_loctext,
        )

        with tempfile.TemporaryDirectory() as tmp:
            ue5_exe = os.path.join(tmp, "MockGame-Win64-Shipping.exe")
            entries = [
                ("Engine", "IgnoredEngineKey", "Engine Internal Text"),
                ("Core", "IgnoredCoreKey", "Core Internal Text"),
                ("MockGame", "MainTitle", "MOCK GAME"),
                ("MockGame", "QuitBtn", "Quit Game"),
            ]
            with open(ue5_exe, "wb") as f:
                f.write(
                    build_mock_unreal_loctext_pe64(
                        entries,
                        project_name="MockGame",
                        ue_mode="ue5",
                        include_branch_pair=True,
                        include_far_jmp_tail=True,
                    )
                )

            res5 = extract_unreal_exe_loctext(ue5_exe, project_name="MockGame")
            self.assertEqual(res5.loctext_fn_rva, 0x1000)
            self.assertEqual(res5.arg_order, "ue5_ns_key_src")
            self.assertEqual(res5.selected_namespaces, ["MockGame"])
            kv5 = {e.key: e.source for e in res5.entries}
            self.assertEqual(kv5.get("BranchEmpty"), "Empty slot")
            self.assertEqual(kv5.get("BranchHint"), "Select an item")
            self.assertEqual(kv5.get("ObjDoor"), "Read the security log.")
            self.assertEqual(kv5.get("BatFull"), "The flashlight is already charged.")
            self.assertEqual(kv5.get("MainTitle"), "MOCK GAME")
            self.assertEqual(kv5.get("QuitBtn"), "Quit Game")
            self.assertNotIn("IgnoredEngineKey", kv5)
            self.assertNotIn("IgnoredCoreKey", kv5)

            ue4_exe = os.path.join(tmp, "LegacyGame-Win64-Shipping.exe")
            ue4_entries = [
                ("Slate", "IgnoredSlate", "Slate text"),
                ("LegacyGame", "ContinueBtn", "Continue"),
            ]
            with open(ue4_exe, "wb") as f:
                f.write(
                    build_mock_unreal_loctext_pe64(
                        ue4_entries, project_name="LegacyGame", ue_mode="ue4", include_branch_pair=False
                    )
                )

            res4 = extract_unreal_exe_loctext(ue4_exe, project_name="LegacyGame")
            self.assertEqual(res4.arg_order, "ue4_src_ns_key")
            self.assertEqual(res4.selected_namespaces, ["LegacyGame"])
            self.assertEqual([(e.key, e.source) for e in res4.entries], [("ContinueBtn", "Continue")])

    def test_ue58_iostore_oodle_engine_warning_suppression_exe_loctext_chained_pdata_and_rollback(self):
        from engines.unreal.pak_parser import build_utoc_blob, extract_pak_entry_by_path
        from formats.locres_handler import (
            VERSION_COMPACT,
            parse_locmeta_bytes,
            parse_locres_bytes,
            unreal_str_crc32,
        )

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "Ue58Game")
            tmp_local = os.path.join(tmp_root, "LocalAppData")
            bin_dir = os.path.join(game_dir, "Ue58Game", "Binaries", "Win64")
            paks_dir = os.path.join(game_dir, "Ue58Game", "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            with open(os.path.join(game_dir, "Ue58Game.uproject"), "w", encoding="utf-8") as f:
                json.dump({"FileVersion": 3, "EngineAssociation": "5.8"}, f)

            utoc_path = os.path.join(paks_dir, "Ue58Game-Windows.utoc")
            ucas_path = os.path.join(paks_dir, "Ue58Game-Windows.ucas")
            with open(utoc_path, "wb") as f:
                f.write(build_utoc_blob(toc_entry_count=4, compression_methods=["Oodle"]))
            with open(ucas_path, "wb") as f:
                f.write(b"\x00" * 64)

            pak_path = os.path.join(paks_dir, "Ue58Game-Windows.pak")
            with open(pak_path, "wb") as f:
                f.write(
                    self._build_pak_v11_oodle_entry(
                        "Engine/Content/Localization/Engine/en/Engine.locres",
                        b"\x8c\x02fake_oodle_stream",
                    )
                )

            exe_path = os.path.join(bin_dir, "Ue58Game-Win64-Shipping.exe")
            loctext_entries = [
                ("Engine", "IgnoredEngine", "Engine Text"),
                ("Ue58Game", "StartBtn", "Start Game"),
                ("Ue58Game", "PromptDoor", "Try door"),
            ]
            pe_meta = self._build_ue58_combined_pe64(exe_path, "Ue58Game", loctext_entries)

            translations = {
                "Start Game": "ابدأ اللعبة",
                "Try door": "جرّب الباب",
            }

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join(translations.get(ln, ln) for ln in batch_text.split("\n"))

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                    use_glossary=False,
                )
                scan_rep = pipe.scan(game_dir)
                self.assertTrue(scan_rep.success, scan_rep.warnings)
                self.assertIsNotNone(scan_rep.selected_file)
                self.assertEqual(scan_rep.selected_file.format_name, "unreal_exe_loctext")
                self.assertEqual(scan_rep.selected_file.score, 82)
                self.assertFalse(any("Engine.locres" in w for w in scan_rep.warnings))
                self.assertFalse(
                    any("تنبيه IoStore" in msg for msg in (scan_rep.warnings + scan_rep.dll_hints))
                )
                self.assertTrue(any("ملاحظة Oodle:" in h for h in scan_rep.dll_hints))

                rep = pipe.translate(game_dir)
                self.assertTrue(rep.success, rep.errors)
                self.assertIn("dwmapi.dll", rep.injection.message)

                mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
                self.assertTrue(os.path.isfile(mod_pak))
                ext_en = extract_pak_entry_by_path(mod_pak, "Ue58Game/Content/Localization/Game/en/Game.locres")
                ext_ar = extract_pak_entry_by_path(mod_pak, "Ue58Game/Content/Localization/Game/ar/Game.locres")
                ext_meta = extract_pak_entry_by_path(mod_pak, "Ue58Game/Content/Localization/Game/Game.locmeta")
                self.assertIsNotNone(ext_en)
                self.assertIsNotNone(ext_ar)
                self.assertIsNotNone(ext_meta)

                parsed_loc = parse_locres_bytes(ext_en[2])
                self.assertEqual(parsed_loc.version, VERSION_COMPACT)
                entries_by_k = {e.key: e for e in parsed_loc.namespaces[0].entries}
                self.assertEqual(entries_by_k["StartBtn"].text, "\u200e\u202bابدأ اللعبة\u202c")
                self.assertEqual(entries_by_k["StartBtn"].source_hash, unreal_str_crc32("Start Game"))
                self.assertEqual(entries_by_k["PromptDoor"].text, "\u200e\u202bجرّب الباب\u202c")
                self.assertEqual(entries_by_k["PromptDoor"].source_hash, unreal_str_crc32("Try door"))

                lm = parse_locmeta_bytes(ext_meta[2])
                self.assertEqual(lm.native_culture, "en")
                self.assertIn("ar", lm.compiled_cultures)

                proxy_dll = os.path.join(bin_dir, "dwmapi.dll")
                proxy_ini = os.path.join(bin_dir, "arabic_ue_font.ini")
                self.assertTrue(os.path.isfile(proxy_dll))
                self.assertTrue(os.path.isfile(proxy_ini))
                with open(proxy_ini, "r", encoding="utf-8") as f:
                    ini_txt = f.read()
                self.assertIn(f"HookTargetRva=0x{pe_meta['target_rva']:X}", ini_txt)

                loose_loc = os.path.join(game_dir, "Ue58Game", "Content", "Localization", "ArabicOverride", "en", "ArabicOverride.locres")
                saved_ini = os.path.join(tmp_local, "Ue58Game", "Saved", "Config", "Windows", "Game.ini")
                self.assertTrue(os.path.isfile(loose_loc))
                self.assertTrue(os.path.isfile(saved_ini))

                _, rb_warns = AutoTranslatorPipeline.rollback(game_dir)
                self.assertEqual(rb_warns, [])
                for removed in (mod_pak, proxy_dll, proxy_ini, loose_loc, saved_ini):
                    self.assertFalse(os.path.exists(removed), f"Rollback did not clean {removed}")
                self.assertTrue(os.path.isfile(exe_path))
                self.assertTrue(os.path.isfile(pak_path))


class UnrealUassetFTextAndDirectUfontTests(unittest.TestCase):
    """اختبارات استخراج FText من الأصول المطبوخة وتجاوز .ufont المباشر وحماية خطوط الرموز."""

    @staticmethod
    def _build_minimal_uasset_header(pkg_path: str, obj_name: str, class_name: str) -> bytes:
        from engines.unreal.font_patcher import ue_fname_hashes
        from engines.unreal.pak_parser import UASSET_MAGIC, UASSET_MAGIC_BYTES
        from formats.locres_handler import write_fstring

        names = [
            pkg_path,
            "/Script/CoreUObject",
            "/Script/Engine",
            "Class",
            obj_name,
            f"Default__{class_name}",
            class_name,
            "None",
            "Package",
        ]
        name_map = b"".join(
            write_fstring(s) + struct.pack("<HH", *ue_fname_hashes(s))
            for s in names
        )
        imp0 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 1, 0)
        imp1 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 2, 0)
        imp2 = struct.pack("<iiiiiii", 1, 0, 3, 0, -2, 6, 0)
        imports_bytes = imp0 + imp1 + imp2

        name_offset = 193
        imp_offset = name_offset + len(name_map)
        exp_offset = imp_offset + len(imports_bytes)
        depends_offset = exp_offset + 104
        asset_reg_offset = depends_offset + 4
        preload_offset = asset_reg_offset + 4
        total_header_size = preload_offset + 8

        export_buf = bytearray(104)
        struct.pack_into("<iiiiiiIqq", export_buf, 0, -3, 0, 0, 0, 4, 0, 0, 64, total_header_size)

        pre_sum = (
            struct.pack("<Iiiiiii", UASSET_MAGIC, -7, 0, 0, 0, 0, total_header_size)
            + write_fstring("None")
            + struct.pack("<Iii", 0x80000000, len(names), name_offset)
        )
        summary = bytearray(193)
        summary[: len(pre_sum)] = pre_sum
        struct.pack_into("<iiiiiii", summary, 49, 0, 0, 1, exp_offset, 3, imp_offset, depends_offset)
        struct.pack_into("<ii", summary, 109, 1, 1)
        struct.pack_into("<iii", summary, 165, asset_reg_offset, 0, 0)
        struct.pack_into("<q", summary, 169, total_header_size + 64)
        struct.pack_into("<ii", summary, 185, 2, preload_offset)

        return (
            bytes(summary)
            + name_map
            + imports_bytes
            + bytes(export_buf)
            + struct.pack("<iii", 0, 0, 0)
            + UASSET_MAGIC_BYTES
        )

    @staticmethod
    def _pack_ftext_record(namespace: str, key: str, source: str, flags: int = 8) -> bytes:
        from formats.locres_handler import write_fstring

        return (
            struct.pack("<IB", flags, 0)
            + write_fstring(namespace)
            + write_fstring(key)
            + write_fstring(source)
        )

    def test_uasset_ftext_extraction_dual_namespace_direct_ufont_and_rollback(self):
        from engines.unreal.font_patcher import (
            check_ttf_glyph_coverage,
            ue_fname_hashes,
        )
        from engines.unreal.pak_parser import (
            UASSET_MAGIC,
            UASSET_MAGIC_BYTES,
            build_unreal_pak_blob,
            extract_pak_entry_by_path,
        )
        from formats.locres_handler import (
            VERSION_COMPACT,
            build_locres_bytes,
            parse_locres_bytes,
            unreal_str_crc32,
            write_fstring,
        )
        from formats.unreal_pak_handler import get_unreal_staging_dir

        def _build_sfnt(ranges):
            segments = sorted(ranges) + [(0xFFFF, 0xFFFF)]
            seg_count = len(segments)
            end_counts = b"".join(struct.pack(">H", e) for _, e in segments)
            start_counts = b"".join(struct.pack(">H", s) for s, _ in segments)
            deltas = b"".join(
                struct.pack(">H", (1 - s) & 0xFFFF if s != 0xFFFF else 1)
                for s, _ in segments
            )
            range_offs = b"\x00\x00" * seg_count
            sub_body = end_counts + b"\x00\x00" + start_counts + deltas + range_offs
            sub_len = 14 + len(sub_body)
            sub_hdr = struct.pack(">HHHHHHH", 4, sub_len, 0, seg_count * 2, 2, 0, 0)
            cmap_tbl = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12) + sub_hdr + sub_body
            sfnt_hdr = (
                b"\x00\x01\x00\x00"
                + struct.pack(">HHHH", 1, 16, 0, 0)
                + b"cmap"
                + struct.pack(">III", 0, 28, len(cmap_tbl))
            )
            return sfnt_hdr + cmap_tbl

        def _build_ufontface(pkg_path, obj_name, ufont_src):
            names = [
                pkg_path,
                "/Script/CoreUObject",
                "/Script/Engine",
                "Class",
                obj_name,
                "Default__FontFace",
                "FontFace",
                "None",
                "Package",
                "SourceFilename",
                "StrProperty",
            ]
            name_map = b"".join(
                write_fstring(s) + struct.pack("<HH", *ue_fname_hashes(s))
                for s in names
            )
            src_fstr = write_fstring(ufont_src)
            uexp = (
                struct.pack("<ii", 9, 0)
                + struct.pack("<ii", 10, 0)
                + struct.pack("<ii", len(src_fstr), 0)
                + b"\x00"
                + src_fstr
                + struct.pack("<ii", 7, 0)
                + (b"\x00" * 8)
                + UASSET_MAGIC_BYTES
            )
            imp0 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 1, 0)
            imp1 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 2, 0)
            imp2 = struct.pack("<iiiiiii", 1, 0, 3, 0, -2, 6, 0)
            imports_bytes = imp0 + imp1 + imp2

            name_offset = 193
            imp_offset = name_offset + len(name_map)
            exp_offset = imp_offset + len(imports_bytes)
            depends_offset = exp_offset + 104
            asset_reg_offset = depends_offset + 4
            preload_offset = asset_reg_offset + 4
            total_header_size = preload_offset + 8

            export_buf = bytearray(104)
            struct.pack_into("<iiiiiiIqq", export_buf, 0, -3, 0, 0, 0, 4, 0, 0, len(uexp) - 4, total_header_size)
            pre_sum = (
                struct.pack("<Iiiiiii", UASSET_MAGIC, -7, 0, 0, 0, 0, total_header_size)
                + write_fstring("None")
                + struct.pack("<Iii", 0x80000000, len(names), name_offset)
            )
            summary = bytearray(193)
            summary[: len(pre_sum)] = pre_sum
            struct.pack_into("<iiiiiii", summary, 49, 0, 0, 1, exp_offset, 3, imp_offset, depends_offset)
            struct.pack_into("<ii", summary, 109, 1, 1)
            struct.pack_into("<iii", summary, 165, asset_reg_offset, 0, 0)
            struct.pack_into("<q", summary, 169, total_header_size + len(uexp) - 4)
            struct.pack_into("<ii", summary, 185, 2, preload_offset)

            return (
                bytes(summary)
                + name_map
                + imports_bytes
                + bytes(export_buf)
                + struct.pack("<iii", 0, 0, 0)
                + b"\x00" * 4
            ), uexp

        latin_ufont = _build_sfnt([(0x0030, 0x0039), (0x0041, 0x005A), (0x0061, 0x007A)])
        symbol_ufont = _build_sfnt([(0xE000, 0xE010)])
        self.assertEqual(check_ttf_glyph_coverage(symbol_ufont), (False, False))

        custom_ua, custom_ue = _build_ufontface(
            "/Game/UI/CustomFontFace",
            "CustomFontFace",
            "../../../TestGame/Content/UI/CustomFontFace.ufont",
        )
        sym_ua, sym_ue = _build_ufontface(
            "/Game/UI/SymbolIcons",
            "SymbolIcons",
            "../../../TestGame/Content/UI/SymbolIcons.ufont",
        )

        menu_uasset = self._build_minimal_uasset_header("/Game/UI/MainMenu", "MainMenu", "WidgetBlueprintGeneratedClass")
        menu_uexp = (
            b"\x00\x01\x02\x03"
            + self._pack_ftext_record("[AA7B6485495D7AF19DC981A178FAAA32]", "9A43AA5D48FBB05710B711B4419B9870", "Start game", flags=8)
            + b"\x00\x00"
            + self._pack_ftext_record("", "C5F26B5B431B178F14EC4192A6EB9CC8", "She wouldn\u2019t stop", flags=8)
            + b"\x00\x00"
            + self._pack_ftext_record("", "DEAD0000431B178F14EC4192A6EB9CC8", "CultureInvariantText", flags=0x0A)
            + UASSET_MAGIC_BYTES
        )

        enum_uasset = self._build_minimal_uasset_header("/Game/UI/MenuEnum", "MenuEnum", "UserDefinedEnum")
        enum_uexp = (
            b"\x00\x00"
            + self._pack_ftext_record("[B53EE27D4E6E5E6554B129978FDC03AB]", "8DD706BF417F59C96176FCA5A811F993", "PauseMenu", flags=0)
            + UASSET_MAGIC_BYTES
        )

        engine_locres = build_locres_bytes([("Engine", "InternalKey", "Internal Engine Text")])
        editor_ini = b"[GatherTextStep0]\nSearchDirectoryPaths=Content\n"
        default_engine_ini = b"[URL]\nGameName=TestGame\n"

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "TestGameRoot")
            tmp_local = os.path.join(tmp_root, "LocalAppData")
            bin_dir = os.path.join(game_dir, "TestGame", "Binaries", "Win64")
            paks_dir = os.path.join(game_dir, "TestGame", "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            exe_path = os.path.join(bin_dir, "TestGame-Win64-Shipping.exe")
            UnrealEncryptedPakAndUniversalSelectionTests._build_synthetic_pe64_with_freetype(exe_path)

            pak_path = os.path.join(paks_dir, "TestGame-WindowsNoEditor.pak")
            pak_blob = build_unreal_pak_blob(
                {
                    "Engine/Content/Localization/Engine/en/Engine.locres": engine_locres,
                    "Engine/Config/Localization/Editor.ini": editor_ini,
                    "TestGame/Config/DefaultEngine.ini": default_engine_ini,
                    "TestGame/Content/UI/MainMenu.uasset": menu_uasset,
                    "TestGame/Content/UI/MainMenu.uexp": menu_uexp,
                    "TestGame/Content/UI/MenuEnum.uasset": enum_uasset,
                    "TestGame/Content/UI/MenuEnum.uexp": enum_uexp,
                    "TestGame/Content/UI/CustomFontFace.uasset": custom_ua,
                    "TestGame/Content/UI/CustomFontFace.uexp": custom_ue,
                    "TestGame/Content/UI/CustomFontFace.ufont": latin_ufont,
                    "TestGame/Content/UI/SymbolIcons.uasset": sym_ua,
                    "TestGame/Content/UI/SymbolIcons.uexp": sym_ue,
                    "TestGame/Content/UI/SymbolIcons.ufont": symbol_ufont,
                    "TestGame/Content/UI/EmbeddedBold_0_Default.ufont": latin_ufont,
                },
                mount_point="../../../",
                version=4,
            )
            with open(pak_path, "wb") as f:
                f.write(pak_blob)

            translations = {
                "Start game": "بدء اللعبة",
                "She wouldn\u2019t stop": "لم تتوقف",
            }

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join(translations.get(ln, ln) for ln in batch_text.split("\n"))

            # زرع ملف قديم في unreal_staging للتحقق من تنظيفه تلقائياً
            stale_file = os.path.join(get_unreal_staging_dir(game_dir), "files", "Engine", "stale.txt")
            os.makedirs(os.path.dirname(stale_file), exist_ok=True)
            with open(stale_file, "w", encoding="utf-8") as f:
                f.write("stale")

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                    use_glossary=False,
                )
                scan_rep = pipe.scan(game_dir)
                self.assertTrue(scan_rep.success, scan_rep.warnings)
                self.assertEqual(len(scan_rep.selected_files), 1)
                self.assertEqual(scan_rep.selected_file.format_name, "unreal_uasset_ftext")
                self.assertEqual(scan_rep.selected_file.score, 84)
                self.assertEqual(scan_rep.selected_file.translatable_entries, 2)

                rep = pipe.translate(game_dir)
                self.assertTrue(rep.success, rep.errors)
                self.assertIn("version.dll", rep.injection.message)

                mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
                self.assertTrue(os.path.isfile(mod_pak))
                self.assertIsNone(extract_pak_entry_by_path(mod_pak, "Engine/stale.txt"))

                ext_en = extract_pak_entry_by_path(mod_pak, "TestGame/Content/Localization/Game/en/Game.locres")
                self.assertIsNotNone(ext_en)
                parsed_loc = parse_locres_bytes(ext_en[2])
                self.assertEqual(parsed_loc.version, VERSION_COMPACT)
                ns_map = {
                    (ns.name, e.key): e
                    for ns in parsed_loc.namespaces
                    for e in ns.entries
                }
                self.assertIn(("[AA7B6485495D7AF19DC981A178FAAA32]", "9A43AA5D48FBB05710B711B4419B9870"), ns_map)
                self.assertIn(("", "9A43AA5D48FBB05710B711B4419B9870"), ns_map)
                self.assertEqual(
                    ns_map[("[AA7B6485495D7AF19DC981A178FAAA32]", "9A43AA5D48FBB05710B711B4419B9870")].text,
                    "\u200e\u202bبدء اللعبة\u202c",
                )
                self.assertEqual(
                    ns_map[("", "9A43AA5D48FBB05710B711B4419B9870")].text,
                    "\u200e\u202bبدء اللعبة\u202c",
                )
                self.assertEqual(
                    ns_map[("", "9A43AA5D48FBB05710B711B4419B9870")].source_hash,
                    unreal_str_crc32("Start game"),
                )
                self.assertEqual(
                    ns_map[("", "C5F26B5B431B178F14EC4192A6EB9CC8")].text,
                    "\u200e\u202bلم تتوقف\u202c",
                )
                self.assertNotIn(("[B53EE27D4E6E5E6554B129978FDC03AB]", "8DD706BF417F59C96176FCA5A811F993"), ns_map)
                self.assertNotIn(("", "DEAD0000431B178F14EC4192A6EB9CC8"), ns_map)

                # التحقق من تجاوز .ufont اللاتيني المباشر وحماية خط الرموز
                ov_custom = extract_pak_entry_by_path(mod_pak, "TestGame/Content/UI/CustomFontFace.ufont")
                ov_bold = extract_pak_entry_by_path(mod_pak, "TestGame/Content/UI/EmbeddedBold_0_Default.ufont")
                ov_sym = extract_pak_entry_by_path(mod_pak, "TestGame/Content/UI/SymbolIcons.ufont")
                self.assertIsNotNone(ov_custom)
                self.assertIsNotNone(ov_bold)
                self.assertIsNone(ov_sym)
                self.assertEqual(check_ttf_glyph_coverage(ov_custom[2]), (True, True))
                self.assertEqual(check_ttf_glyph_coverage(ov_bold[2]), (True, True))

                user_engine_ini = os.path.join(tmp_local, "TestGame", "Saved", "Config", "WindowsNoEditor", "Engine.ini")
                with open(user_engine_ini, "r", encoding="utf-8") as f:
                    eng_ini_txt = f.read()
                self.assertIn("CustomFontFace", eng_ini_txt)
                self.assertNotIn("SymbolIcons", eng_ini_txt)

                disk_default_engine = os.path.join(game_dir, "TestGame", "Config", "DefaultEngine.ini")
                with open(disk_default_engine, "r", encoding="utf-8") as f:
                    de_txt = f.read()
                self.assertIn("GameName=TestGame", de_txt)
                self.assertIn("+LocalizationPaths=%GAMEDIR%Content/Localization/Game", de_txt)

                # إعادة الفحص يجب أن تتجاهل ArabicOverride*.locres وتبقى نظيفة
                rescan = pipe.scan(game_dir)
                self.assertTrue(rescan.success)
                self.assertEqual(rescan.selected_file.format_name, "unreal_uasset_ftext")
                self.assertFalse(any("arabicoverride" in c.relative_path.lower() for c in rescan.candidates))

                # التحقق من Rollback الكامل
                _, rb_warns = AutoTranslatorPipeline.rollback(game_dir)
                self.assertEqual(rb_warns, [])
                self.assertFalse(os.path.exists(mod_pak))
                self.assertFalse(os.path.exists(disk_default_engine))
                self.assertFalse(os.path.exists(os.path.join(bin_dir, "version.dll")))
                self.assertTrue(os.path.isfile(pak_path))
                self.assertTrue(os.path.isfile(exe_path))

    def test_unreal_poor_arabic_font_detection_and_bidi_stabilization(self):
        from arabic.shaper import stabilize_unreal_bidi_text
        from engines.unreal.font_patcher import check_ttf_glyph_coverage, is_poor_arabic_font

        def _build_sfnt_with_metrics(ranges, adv_by_cp=None, include_hmtx=True):
            segments = sorted(ranges) + [(0xFFFF, 0xFFFF)]
            seg_count = len(segments)
            end_counts = b"".join(struct.pack(">H", e) for _, e in segments)
            start_counts = b"".join(struct.pack(">H", s) for s, _ in segments)
            # Assign sequential glyph IDs starting at 1 across ranges
            deltas = []
            gid_map = {}
            next_gid = 1
            for s, e in segments:
                if s == 0xFFFF and e == 0xFFFF:
                    deltas.append(struct.pack(">H", 1))
                else:
                    deltas.append(struct.pack(">H", (next_gid - s) & 0xFFFF))
                    for cp in range(s, e + 1):
                        gid_map[cp] = next_gid
                        next_gid += 1
            range_offs = b"\x00\x00" * seg_count
            sub_body = end_counts + b"\x00\x00" + start_counts + b"".join(deltas) + range_offs
            sub_len = 14 + len(sub_body)
            sub_hdr = struct.pack(">HHHHHHH", 4, sub_len, 0, seg_count * 2, 2, 0, 0)
            cmap_tbl = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12) + sub_hdr + sub_body

            tables = [(b"cmap", cmap_tbl)]
            if include_hmtx:
                num_hmetrics = max(next_gid, 2)
                hhea_tbl = bytearray(36)
                struct.pack_into(">H", hhea_tbl, 34, num_hmetrics)
                widths = [500] * num_hmetrics
                if adv_by_cp:
                    for cp, adv in adv_by_cp.items():
                        gid = gid_map.get(cp, 0)
                        if 0 < gid < num_hmetrics:
                            widths[gid] = adv
                hmtx_tbl = b"".join(struct.pack(">Hh", w, 0) for w in widths)
                tables.extend([(b"hhea", bytes(hhea_tbl)), (b"hmtx", hmtx_tbl)])

            tables.sort(key=lambda t: t[0])
            num_tables = len(tables)
            cur_off = 12 + num_tables * 16
            records = bytearray()
            body = bytearray()
            for tag, tbytes in tables:
                records += tag + struct.pack(">III", 0, cur_off, len(tbytes))
                body += tbytes
                cur_off += len(tbytes)
            sfnt_hdr = b"\x00\x01\x00\x00" + struct.pack(">HHHH", num_tables, 16, 0, 0)
            return sfnt_hdr + bytes(records) + bytes(body)

        # 1. خط عربي أحادي العرض (ا = 110, س = 110) مع التشكيل -> رديء (True)
        mono_ar = _build_sfnt_with_metrics(
            [(0x0030, 0x0039), (0x0041, 0x005A), (0x0061, 0x007A), (0x0620, 0x0652)],
            adv_by_cp={0x0627: 110, 0x0633: 110},
        )
        self.assertEqual(check_ttf_glyph_coverage(mono_ar), (True, True))
        self.assertTrue(is_poor_arabic_font(mono_ar))

        # 2. خط عربي متناسب لكن ينقصه التنوين والشدة (0x064B..0x0651) -> رديء (True)
        no_diacritics_ar = _build_sfnt_with_metrics(
            [(0x0030, 0x0039), (0x0041, 0x005A), (0x0061, 0x007A), (0x0620, 0x064A)],
            adv_by_cp={0x0627: 224, 0x0633: 1133},
        )
        self.assertEqual(check_ttf_glyph_coverage(no_diacritics_ar), (True, True))
        self.assertTrue(is_poor_arabic_font(no_diacritics_ar))

        # 3. خط تركيبي بلا جدول hmtx (للاختبارات المصغّرة) -> False للحفاظ على التوافق
        cmap_only_ar = _build_sfnt_with_metrics(
            [(0x0030, 0x0039), (0x0041, 0x005A), (0x0061, 0x007A), (0x0620, 0x064A)],
            include_hmtx=False,
        )
        self.assertFalse(is_poor_arabic_font(cmap_only_ar))

        # 4. خط IBMPlexSansArabic-Regular.ttf المرفق -> سليم (False)
        ibm_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "assets",
            "fonts",
            "IBMPlexSansArabic-Regular.ttf",
        )
        with open(ibm_path, "rb") as f:
            ibm_bytes = f.read()
        self.assertEqual(check_ttf_glyph_coverage(ibm_bytes), (True, True))
        self.assertFalse(is_poor_arabic_font(ibm_bytes))

        # 5. اختبار stabilize_unreal_bidi_text
        self.assertEqual(stabilize_unreal_bidi_text("مرحباً!"), "\u200e\u202bمرحباً!\u202c")
        self.assertEqual(
            stabilize_unreal_bidi_text("السطر الأول\r\nEnglish Only\r\n<Bold>مرحباً</> {PlayerName}!"),
            "\u200e\u202bالسطر الأول\u202c\r\nEnglish Only\r\n\u200e\u202b<Bold>مرحباً</> {PlayerName}!\u202c",
        )
        self.assertEqual(stabilize_unreal_bidi_text("/Game/UI/MainMenu"), "/Game/UI/MainMenu")
        once = stabilize_unreal_bidi_text("يوصى باستخدام العلامات")
        self.assertEqual(stabilize_unreal_bidi_text(once), once)

    def test_unreal_combined_uasset_ftext_and_exe_loctext_with_nested_cache_dir(self):
        from engines.unreal.detector import resolve_unreal_game_root
        from engines.unreal.font_patcher import UASSET_MAGIC_BYTES
        from engines.unreal.pak_parser import build_unreal_pak_blob, extract_pak_entry_by_path
        from formats.locres_handler import build_locres_bytes, parse_locres_bytes

        menu_uasset = self._build_minimal_uasset_header(
            "/Game/UI/Splash", "Splash", "WidgetBlueprintGeneratedClass"
        )
        menu_uexp = (
            b"\x00\x01\x02\x03"
            + self._pack_ftext_record(
                "",
                "F4AE67FF406D40CF6F92ADAC1F2A84CA",
                "This game contains scenes of explicit violence.",
                flags=0,
            )
            + b"\x00\x00"
            + UASSET_MAGIC_BYTES
        )
        engine_locres = build_locres_bytes([("Engine", "InternalKey", "Internal Engine Text")])

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "BioRoot")
            tmp_local = os.path.join(tmp_root, "LocalAppData")
            proj_dir = os.path.join(game_dir, "BioGame")
            bin_dir = os.path.join(proj_dir, "Binaries", "Win64")
            paks_dir = os.path.join(proj_dir, "Content", "Paks")
            os.makedirs(os.path.join(game_dir, "Engine", "Binaries"), exist_ok=True)
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)
            # محاكاة مجلد .arabic_translator متداخل من تشغيل سابق على المجلد الفرعي
            os.makedirs(os.path.join(proj_dir, ".arabic_translator"), exist_ok=True)

            exe_path = os.path.join(bin_dir, "BioGame-Win64-Shipping.exe")
            UnrealExeLocTextAndUe58FontProxyTests._build_ue58_combined_pe64(
                exe_path,
                "BioGame",
                [
                    ("BioGame", "NoSchemeFound", "No URI scheme found"),
                    ("BioGame", "SchemeNotSupported", "The URI scheme is not supported"),
                ],
            )
            pak_path = os.path.join(paks_dir, "BioGame-WindowsNoEditor.pak")
            pak_blob = build_unreal_pak_blob(
                {
                    "Engine/Content/Localization/Engine/en/Engine.locres": engine_locres,
                    "BioGame/Content/UI/Splash.uasset": menu_uasset,
                    "BioGame/Content/UI/Splash.uexp": menu_uexp,
                },
                mount_point="../../../",
                version=8,
            )
            with open(pak_path, "wb") as f:
                f.write(pak_blob)

            self.assertEqual(resolve_unreal_game_root(pak_path), os.path.abspath(game_dir))
            self.assertEqual(resolve_unreal_game_root(exe_path), os.path.abspath(game_dir))

            translations = {
                "This game contains scenes of explicit violence.": "هذه اللعبة تحتوي على مشاهد عنف صريح.",
                "No URI scheme found": "لم يتم العثور على مخطط URI",
                "The URI scheme is not supported": "نظام URI غير مدعوم",
            }

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join(translations.get(ln, ln) for ln in batch_text.split("\n"))

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                    use_glossary=False,
                )
                scan_rep = pipe.scan(game_dir)
                self.assertTrue(scan_rep.success, scan_rep.warnings)
                self.assertEqual(
                    [sf.format_name for sf in scan_rep.selected_files],
                    ["unreal_uasset_ftext", "unreal_exe_loctext"],
                )

                rep = pipe.translate(game_dir)
                self.assertTrue(rep.success, rep.errors)

                mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
                self.assertTrue(os.path.isfile(mod_pak))
                ext_en = extract_pak_entry_by_path(
                    mod_pak, "BioGame/Content/Localization/Game/en/Game.locres"
                )
                self.assertIsNotNone(ext_en)
                parsed_loc = parse_locres_bytes(ext_en[2])
                ns_map = {
                    (ns.name, e.key): e.text
                    for ns in parsed_loc.namespaces
                    for e in ns.entries
                }
                self.assertIn(("", "F4AE67FF406D40CF6F92ADAC1F2A84CA"), ns_map)
                self.assertIn(("BioGame", "NoSchemeFound"), ns_map)
                self.assertEqual(
                    ns_map[("", "F4AE67FF406D40CF6F92ADAC1F2A84CA")],
                    "\u200e\u202bهذه اللعبة تحتوي على مشاهد عنف صريح.\u202c",
                )

                ov_path = os.path.join(
                    proj_dir, "Content", "Localization", "ArabicOverride", "en", "ArabicOverride.locres"
                )
                with open(ov_path, "rb") as f:
                    ov_loc = parse_locres_bytes(f.read())
                ov_map = {
                    (ns.name, e.key): e.text
                    for ns in ov_loc.namespaces
                    for e in ns.entries
                }
                self.assertIn(("", "F4AE67FF406D40CF6F92ADAC1F2A84CA"), ov_map)
                self.assertIn(("BioGame", "NoSchemeFound"), ov_map)

    def test_uasset_kismet_ex_textconst_extraction_ascii_and_unicode(self):
        from engines.unreal.uasset_ftext_extractor import extract_ftexts_from_uasset_blob

        def _pack_kismet_textconst(src: str, key: str, ns: str, unicode_src: bool = False) -> bytes:
            if unicode_src:
                src_expr = b"\x34" + src.encode("utf-16-le") + b"\x00\x00"
            else:
                src_expr = b"\x1f" + src.encode("utf-8") + b"\x00"
            key_expr = b"\x1f" + key.encode("ascii") + b"\x00"
            ns_expr = b"\x1f" + ns.encode("ascii") + b"\x00"
            return b"\x29\x01" + src_expr + key_expr + ns_expr

        blob = (
            b"\x00\x01\x02"
            + _pack_kismet_textconst(
                "Will you take the\r\n<ItemHighlight>{ItemName}</>?",
                "7E39D296411D9B0547E014BFB2E45055",
                "",
            )
            + b"\x16"
            + _pack_kismet_textconst(
                "DANGER — \u201cLow Health\u201d",
                "109607A84978440510AC3C973885EF3B",
                "MyNamespace",
                unicode_src=True,
            )
            + b"\x29\x01\x1fNotAGuidKey\x00\x1fBADKEY\x00\x1f\x00"
        )
        extracted = extract_ftexts_from_uasset_blob(blob, asset_path="UI/BCInventoryWidget.uexp")
        self.assertEqual(len(extracted), 2)
        self.assertEqual(extracted[0].namespace, "")
        self.assertEqual(extracted[0].key, "7E39D296411D9B0547E014BFB2E45055")
        self.assertEqual(extracted[0].source, "Will you take the\r\n<ItemHighlight>{ItemName}</>?")
        self.assertEqual(extracted[1].namespace, "MyNamespace")
        self.assertEqual(extracted[1].key, "109607A84978440510AC3C973885EF3B")
        self.assertEqual(extracted[1].source, "DANGER — \u201cLow Health\u201d")


class PerformanceAndSafetyHardeningTests(unittest.TestCase):
    """اختبارات التحسينات والأمان لمنع التعلّق وتسريع الفحص دون الإخلال بالدقة."""

    def test_google_batch_retry_interrupts_immediately_on_cancel_event(self) -> None:
        import io
        import time
        import urllib.error
        from translators.google_batch import GoogleBatchTranslator, TranslationInterruptedError

        calls = 0

        def always_429(batch_text, ep, sl, tl):
            nonlocal calls
            calls += 1
            raise urllib.error.HTTPError(
                url="https://example.invalid",
                code=429,
                msg="Too Many Requests",
                hdrs={},
                fp=io.BytesIO(b""),
            )

        cancel_ev = threading.Event()
        timer = threading.Timer(0.08, cancel_ev.set)
        timer.start()
        t0 = time.monotonic()
        try:
            tr = GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=always_429)
            with self.assertRaises(TranslationInterruptedError):
                tr.translate_lines(["Hello world"], cancel_event=cancel_ev)
        finally:
            timer.cancel()
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.7)
        self.assertEqual(calls, 1)

    def test_uasset_ftext_skips_pure_media_and_invalidates_cache_on_pak_change(self) -> None:
        from engines.unreal.pak_parser import UASSET_MAGIC_BYTES, build_unreal_pak_blob
        from engines.unreal.uasset_ftext_extractor import (
            clear_uasset_ftext_cache,
            extract_unreal_uasset_ftexts,
        )

        clear_uasset_ftext_cache()
        tex_ua = UnrealUassetFTextAndDirectUfontTests._build_minimal_uasset_header(
            "/Game/Textures/T_Wall", "T_Wall", "Texture2D"
        )
        tex_ue = (
            b"\x00\x00"
            + UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
                "", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "ShouldBeSkippedMedia"
            )
            + UASSET_MAGIC_BYTES
        )
        menu_ua = UnrealUassetFTextAndDirectUfontTests._build_minimal_uasset_header(
            "/Game/UI/MainMenu", "MainMenu", "WidgetBlueprintGeneratedClass"
        )
        menu_ue = (
            b"\x00\x00"
            + UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
                "UI", "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB", "Play Game"
            )
            + UASSET_MAGIC_BYTES
        )
        enum_ua = UnrealUassetFTextAndDirectUfontTests._build_minimal_uasset_header(
            "/Game/UI/MenuEnum", "MenuEnum", "UserDefinedEnum"
        )
        enum_ue = (
            b"\x00\x00"
            + UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
                "UI", "CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC", "EnumOption"
            )
            + UASSET_MAGIC_BYTES
        )
        # أصل غير قياسي يفشل تحليله: يجب ألا يُتخطى أبداً
        weird_ua = b"NOT_A_VALID_UASSET"
        weird_ue = (
            b"\x00\x00"
            + UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
                "UI", "DDDDDDDDDDDDDDDDDDDDDDDDDDDDDDDD", "Fallback Text"
            )
            + UASSET_MAGIC_BYTES
        )

        with tempfile.TemporaryDirectory() as tmp:
            paks_dir = os.path.join(tmp, "TestGame", "Content", "Paks")
            os.makedirs(paks_dir, exist_ok=True)
            pak_path = os.path.join(paks_dir, "TestGame-WindowsNoEditor.pak")
            blob1 = build_unreal_pak_blob(
                {
                    "TestGame/Content/Textures/T_Wall.uasset": tex_ua,
                    "TestGame/Content/Textures/T_Wall.uexp": tex_ue,
                    "TestGame/Content/UI/MainMenu.uasset": menu_ua,
                    "TestGame/Content/UI/MainMenu.uexp": menu_ue,
                    "TestGame/Content/UI/MenuEnum.uasset": enum_ua,
                    "TestGame/Content/UI/MenuEnum.uexp": enum_ue,
                    "TestGame/Content/Data/Weird.uasset": weird_ua,
                    "TestGame/Content/Data/Weird.uexp": weird_ue,
                }
            )
            with open(pak_path, "wb") as f:
                f.write(blob1)

            res1 = extract_unreal_uasset_ftexts(tmp)
            sources1 = {e.source for e in res1.entries}
            self.assertEqual(sources1, {"Play Game", "Fallback Text"})
            self.assertEqual(res1.skipped_enums, 1)
            # تم تخطي Texture2D قبل قراءة .uexp، فتم فحص 3 أصول فقط لا 4
            self.assertEqual(res1.scanned_assets, 3)

            # التحقق من أن تعديل النتيجة لا يلوث الكاش، وأن الكاش يتجدد عند تعديل الحزمة
            res1.entries.clear()
            res2 = extract_unreal_uasset_ftexts(tmp)
            self.assertEqual({e.source for e in res2.entries}, {"Play Game", "Fallback Text"})

            extra_ue = (
                b"\x00\x00"
                + UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
                    "UI", "EEEEEEEEEEEEEEEEEEEEEEEEEEEEEEEE", "New Mission"
                )
                + UASSET_MAGIC_BYTES
            )
            blob2 = build_unreal_pak_blob(
                {
                    "TestGame/Content/UI/MainMenu.uasset": menu_ua,
                    "TestGame/Content/UI/MainMenu.uexp": menu_ue,
                    "TestGame/Content/UI/Extra.uasset": menu_ua,
                    "TestGame/Content/UI/Extra.uexp": extra_ue,
                }
            )
            with open(pak_path, "wb") as f:
                f.write(blob2)

            res3 = extract_unreal_uasset_ftexts(tmp)
            self.assertEqual({e.source for e in res3.entries}, {"Play Game", "New Mission"})

    def test_exe_loctext_mmap_regex_scan_and_cache_invalidation(self) -> None:
        from engines.unreal.exe_loctext_extractor import (
            build_mock_unreal_loctext_pe64,
            clear_exe_loctext_cache,
            extract_unreal_exe_loctext,
        )

        clear_exe_loctext_cache()
        with tempfile.TemporaryDirectory() as tmp:
            exe5 = os.path.join(tmp, "MockGame-Win64-Shipping.exe")
            with open(exe5, "wb") as f:
                f.write(
                    build_mock_unreal_loctext_pe64(
                        [("MockGame", "StartKey", "Start Adventure")],
                        project_name="MockGame",
                        ue_mode="ue5",
                        include_branch_pair=True,
                        include_far_jmp_tail=True,
                    )
                )
            res5 = extract_unreal_exe_loctext(exe5, project_name="MockGame")
            self.assertEqual(res5.arg_order, "ue5_ns_key_src")
            self.assertIn("Start Adventure", {e.source for e in res5.entries})
            self.assertIn("Read the security log.", {e.source for e in res5.entries})

            # يجب إغلاق mmap نظيفاً بحيث نتمكن من استبدال الملف فوراً على Windows وتحديث الكاش
            with open(exe5, "wb") as f:
                f.write(
                    build_mock_unreal_loctext_pe64(
                        [("MockGame", "UpdatedKey", "Updated Mission")],
                        project_name="MockGame",
                        ue_mode="ue4",
                    )
                )
            res4 = extract_unreal_exe_loctext(exe5, project_name="MockGame")
            self.assertEqual(res4.arg_order, "ue4_src_ns_key")
            self.assertEqual({e.source for e in res4.entries}, {"Updated Mission"})

    def test_gui_async_rollback_and_translate_worker_subprocess(self) -> None:
        import subprocess
        import time
        from core.models import PipelineReport
        from ui.gui import TranslatorGUI

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")

        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                unity_dir = os.path.join(tmp, "AsyncGuiGame")
                managed = os.path.join(unity_dir, "MyGame_Data", "Managed")
                loc_dir = os.path.join(unity_dir, "MyGame_Data", "StreamingAssets", "Localization")
                os.makedirs(managed, exist_ok=True)
                os.makedirs(loc_dir, exist_ok=True)
                with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                    f.write(_make_minimal_x64_pe())
                with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                    f.write(b"MZ")
                en_path = os.path.join(loc_dir, "English.json")
                orig_json = {
                    "Play": "New Game",
                    "Continue": "Continue",
                    "Options": "Options",
                    "Audio": "Audio Settings",
                    "Quit": "Quit",
                }
                with open(en_path, "w", encoding="utf-8") as f:
                    json.dump(orig_json, f)

                def fake_ep(batch_text, ep, sl, tl):
                    return "\n".join("ع:" + ln for ln in batch_text.splitlines())

                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
                )
                rep = pipe.translate(unity_dir, skip_inject=True)
                self.assertTrue(rep.success)
                self.assertTrue(BackupManager.get_backup_summary(unity_dir)["has_backup"])

                app = TranslatorGUI(root=root, initial_game_dir="", pipeline=pipe)
                app.game_dir_var.set(unity_dir)
                with patch("ui.gui.messagebox.askyesno", return_value=True):
                    app.on_rollback_click()

                deadline = time.monotonic() + 5.0
                while app._is_busy and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.02)
                root.update()

                self.assertFalse(app._is_busy)
                self.assertFalse(BackupManager.get_backup_summary(unity_dir)["has_backup"])
                with open(en_path, "r", encoding="utf-8") as f:
                    self.assertEqual(json.load(f), orig_json)

                # التحقق من إرسال أمر الإيقاف الآمن عبر stdin لعملية العامل الفرعية
                import io
                fake_stdin = io.StringIO()
                fake_proc = type(
                    "_FakeProc",
                    (),
                    {"stdin": fake_stdin, "poll": lambda self: None},
                )()
                app._active_worker_proc = fake_proc  # type: ignore[assignment]
                app._is_busy = True
                app.on_pause_click()
                self.assertEqual(fake_stdin.getvalue(), "cancel\n")
                app._active_worker_proc = None
                app._is_busy = False

                # التحقق من عامل translate-worker في عملية فرعية مستقلة (--dry-run)
                main_py = os.path.abspath(
                    os.path.join(os.path.dirname(__file__), "..", "main.py")
                )
                proc = subprocess.run(
                    [sys.executable, main_py, "translate-worker", unity_dir, "--dry-run"],
                    cwd=os.path.dirname(main_py),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                events = [json.loads(ln) for ln in proc.stdout.splitlines() if ln.strip()]
                done_ev = next((ev for ev in events if ev.get("type") == "done"), None)
                self.assertIsNotNone(done_ev)
                parsed_rep = PipelineReport.from_dict(done_ev["report"])
                self.assertTrue(parsed_rep.success)
                self.assertEqual(parsed_rep.stats.translatable_keys, 5)
        finally:
            root.destroy()

    def test_glossary_keyboard_fast_path_matches_legacy_behavior(self) -> None:
        from arabic.protector import mask_line, unmask_line
        from translators.glossary import GamingGlossary

        glossary = GamingGlossary(
            inline_terms={"Atma": "أتما"},
            protect_keyboard_context=True,
        )
        samples = [
            "Hello brave warrior",
            "Press E to open the door",
            "Hold Shift + W/A/S/D to sprint",
            "Press <color=#FF0>Enter</color> to continue with Atma",
            "Hold the Space key to jump",
            "Confirm (Tab) or cancel",
        ]
        results = {}
        for s in samples:
            m = mask_line(s)
            out_m, hit = glossary.apply_inline_terms(m)
            unmasked, _ = unmask_line(out_m.masked, out_m.placeholders, out_m.lead_ws, out_m.trail_ws)
            results[s] = (hit, unmasked, out_m.placeholders)

        self.assertFalse(results["Hello brave warrior"][0])
        self.assertTrue(results["Press E to open the door"][0])
        self.assertIn("E", results["Press E to open the door"][2])
        self.assertTrue(results["Hold Shift + W/A/S/D to sprint"][0])
        self.assertIn("Shift + W/A/S/D", results["Hold Shift + W/A/S/D to sprint"][2])
        self.assertTrue(results["Press <color=#FF0>Enter</color> to continue with Atma"][0])
        self.assertIn("Enter", results["Press <color=#FF0>Enter</color> to continue with Atma"][2])
        self.assertIn("أتما", results["Press <color=#FF0>Enter</color> to continue with Atma"][2])
        self.assertTrue(results["Hold the Space key to jump"][0])
        self.assertIn("Space", results["Hold the Space key to jump"][2])
        self.assertTrue(results["Confirm (Tab) or cancel"][0])
        self.assertIn("Tab", results["Confirm (Tab) or cancel"][2])

    def test_uasset_ftext_preserves_soundwave_subtitles_and_skips_plain_soundwave(self) -> None:
        from engines.unreal.pak_parser import UASSET_MAGIC_BYTES, build_unreal_pak_blob
        from engines.unreal.uasset_ftext_extractor import (
            clear_uasset_ftext_cache,
            extract_unreal_uasset_ftexts,
        )

        clear_uasset_ftext_cache()
        plain_sfx_ua = UnrealUassetFTextAndDirectUfontTests._build_minimal_uasset_header(
            "/Game/Audio/SFX_Footstep", "SFX_Footstep", "SoundWave"
        )
        plain_sfx_ue = (
            b"\x00\x00"
            + UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
                "", "11111111111111111111111111111111", "IgnoredRawAudioBlob"
            )
            + UASSET_MAGIC_BYTES
        )

        # ملف SoundWave يحوي إشارة Subtitles داخل الترويسة يجب فحصه واستخراج الحوار منه
        dialog_sfx_ua = (
            UnrealUassetFTextAndDirectUfontTests._build_minimal_uasset_header(
                "/Game/Audio/VO_Intro", "VO_Intro", "SoundWave"
            )
            + b"\x00Subtitles\x00"
        )
        dialog_sfx_ue = (
            b"\x00\x00"
            + UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
                "Dialogue", "22222222222222222222222222222222", "Stay alert, squad!"
            )
            + UASSET_MAGIC_BYTES
        )

        with tempfile.TemporaryDirectory() as tmp:
            paks_dir = os.path.join(tmp, "AudioGame", "Content", "Paks")
            os.makedirs(paks_dir, exist_ok=True)
            pak_path = os.path.join(paks_dir, "AudioGame-WindowsNoEditor.pak")
            blob = build_unreal_pak_blob(
                {
                    "AudioGame/Content/Audio/SFX_Footstep.uasset": plain_sfx_ua,
                    "AudioGame/Content/Audio/SFX_Footstep.uexp": plain_sfx_ue,
                    "AudioGame/Content/Audio/VO_Intro.uasset": dialog_sfx_ua,
                    "AudioGame/Content/Audio/VO_Intro.uexp": dialog_sfx_ue,
                }
            )
            with open(pak_path, "wb") as f:
                f.write(blob)

            res = extract_unreal_uasset_ftexts(tmp)
            self.assertEqual({e.source for e in res.entries}, {"Stay alert, squad!"})
            self.assertEqual(res.scanned_assets, 1)

    def test_uasset_ftext_streams_large_pak_and_loose_umap_without_missing_boundary_entries(self) -> None:
        import zlib
        import engines.unreal.uasset_ftext_extractor as ft_mod
        from engines.unreal.pak_parser import (
            PAK_MAGIC,
            PakEntry,
            PakInfo,
            UASSET_MAGIC_BYTES,
            build_unreal_pak_blob,
            iter_pak_entry_chunks,
        )
        from formats.locres_handler import write_fstring

        ft_mod.clear_uasset_ftext_cache()
        world_ua = UnrealUassetFTextAndDirectUfontTests._build_minimal_uasset_header(
            "/Game/Maps/OpenWorld", "OpenWorld", "World"
        )
        rec_start = UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
            "World", "33333333333333333333333333333333", "Village Gate"
        )
        rec_mid = UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
            "World", "44444444444444444444444444444444", "Crosses Chunk Boundary"
        )
        rec_end = UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
            "World", "55555555555555555555555555555555", "Ancient Citadel"
        )
        # نضع السجل الأوسط ليعبر حدود 256 بايت تماماً للتحقق من تداخل الشرائح
        pad_before_mid = b"\x00" * max(0, 235 - len(rec_start))
        big_uexp = rec_start + pad_before_mid + rec_mid + (b"\x00" * 180) + rec_end + UASSET_MAGIC_BYTES

        with tempfile.TemporaryDirectory() as tmp:
            paks_dir = os.path.join(tmp, "BigWorld", "Content", "Paks")
            maps_dir = os.path.join(tmp, "BigWorld", "Content", "Maps")
            os.makedirs(paks_dir, exist_ok=True)
            os.makedirs(maps_dir, exist_ok=True)

            pak_path = os.path.join(paks_dir, "BigWorld-WindowsNoEditor.pak")
            with open(pak_path, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "BigWorld/Content/Maps/OpenWorld.umap": world_ua,
                            "BigWorld/Content/Maps/OpenWorld.uexp": big_uexp,
                        }
                    )
                )

            # خريطة مفكوكة على القرص (.umap + .uexp)
            loose_umap = os.path.join(maps_dir, "SideDungeon.umap")
            loose_uexp = os.path.join(maps_dir, "SideDungeon.uexp")
            loose_rec = UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
                "Dungeon", "66666666666666666666666666666666", "Secret Vault"
            )
            with open(loose_umap, "wb") as f:
                f.write(world_ua)
            with open(loose_uexp, "wb") as f:
                f.write((b"\x00" * 300) + loose_rec + UASSET_MAGIC_BYTES)

            with (
                patch.object(ft_mod, "_STREAM_UASSET_THRESHOLD_BYTES", 200),
                patch.object(ft_mod, "_STREAM_CHUNK_BYTES", 256),
                patch.object(ft_mod, "_STREAM_OVERLAP_BYTES", 128),
            ):
                res = ft_mod.extract_unreal_uasset_ftexts(tmp)

            self.assertEqual(
                {e.source for e in res.entries},
                {"Village Gate", "Crosses Chunk Boundary", "Ancient Citadel", "Secret Vault"},
            )
            self.assertEqual(res.scanned_assets, 2)
            self.assertEqual(res.matched_assets, 2)

            # التحقق أيضاً من البث المتعدد الكتل المضغوطة بـ Zlib داخل iter_pak_entry_chunks
            b1 = b"A" * 180 + rec_mid[:20]
            b2 = rec_mid[20:] + b"B" * 180
            z1 = zlib.compress(b1)
            z2 = zlib.compress(b2)
            zpak_path = os.path.join(tmp, "zlib_blocks.pak")
            # بناء مدخل .pak v8 بكتلتين Zlib (إزاحات نسبية لبداية المدخل)
            hdr_size = 28 + 20 + 4 + (2 * 16) + 1 + 4
            b1_start = hdr_size
            b1_end = b1_start + len(z1)
            b2_start = b1_end
            b2_end = b2_start + len(z2)
            local_hdr = (
                struct.pack("<qqqI", 0, len(z1) + len(z2), len(b1) + len(b2), 1)
                + (b"\x00" * 20)
                + struct.pack("<I", 2)
                + struct.pack("<qqqq", b1_start, b1_end, b2_start, b2_end)
                + struct.pack("<BI", 0, 256)
            )
            with open(zpak_path, "wb") as f:
                f.write(local_hdr + z1 + z2)
            zp_info = PakInfo(
                container_path=zpak_path,
                version=8,
                mount_point="../../../",
                index_offset=0,
                index_size=0,
                compression_methods=["Zlib"],
            )
            zp_entry = PakEntry(
                path="Maps/ZTest.uexp",
                offset=0,
                compressed_size=len(z1) + len(z2),
                uncompressed_size=len(b1) + len(b2),
                compression_method="Zlib",
            )
            chunks = list(iter_pak_entry_chunks(zp_info, zp_entry, chunk_bytes=200, overlap_bytes=64))
            self.assertGreaterEqual(len(chunks), 2)
            self.assertTrue(any(rec_mid in ch for ch in chunks))


class UnrealFontMetricCalibrationTests(unittest.TestCase):
    """اختبارات استخراج ومواءمة مقاسات الخطوط (unitsPerEm) في Unreal Engine."""

    @staticmethod
    def _build_sfnt_with_metrics(
        ranges,
        upm: int = 2048,
        ascent: int = 1882,
        descent: int = -400,
        line_gap: int = 74,
        advance_units: int = 792,
        weight: int = 400,
    ) -> bytes:
        segments = sorted(ranges) + [(0xFFFF, 0xFFFF)]
        seg_count = len(segments)
        end_counts = b"".join(struct.pack(">H", e) for _, e in segments)
        start_counts = b"".join(struct.pack(">H", s) for s, _ in segments)
        deltas = b"".join(
            struct.pack(">H", (1 - s) & 0xFFFF if s != 0xFFFF else 1)
            for s, _ in segments
        )
        range_offs = b"\x00\x00" * seg_count
        sub_body = end_counts + b"\x00\x00" + start_counts + deltas + range_offs
        sub_len = 14 + len(sub_body)
        sub_hdr = struct.pack(">HHHHHHH", 4, sub_len, 0, seg_count * 2, 2, 0, 0)
        cmap_tbl = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12) + sub_hdr + sub_body

        head_tbl = bytearray(54)
        struct.pack_into(">II", head_tbl, 0, 0x00010000, 0x00010000)
        struct.pack_into(">IIH", head_tbl, 8, 0, 0x5F0F3CF5, 0)
        struct.pack_into(">H", head_tbl, 18, upm)

        hhea_tbl = bytearray(36)
        struct.pack_into(">Ihhh", hhea_tbl, 0, 0x00010000, ascent, descent, line_gap)
        struct.pack_into(">H", hhea_tbl, 34, 2)

        hmtx_tbl = struct.pack(">HhHh", advance_units, 0, advance_units, 0)

        os2_tbl = bytearray(78)
        struct.pack_into(">HhH", os2_tbl, 0, 4, advance_units, weight)
        struct.pack_into(">hhhHH", os2_tbl, 68, ascent, descent, line_gap, max(0, ascent), max(0, -descent))

        tables = [
            (b"OS/2", bytes(os2_tbl)),
            (b"cmap", cmap_tbl),
            (b"head", bytes(head_tbl)),
            (b"hhea", bytes(hhea_tbl)),
            (b"hmtx", hmtx_tbl),
        ]
        num_tables = len(tables)
        cur_off = 12 + num_tables * 16
        dir_entries = []
        blobs = []
        for tag, blob in tables:
            pad = (-len(blob)) % 4
            padded = blob + (b"\x00" * pad)
            dir_entries.append(struct.pack(">4sIII", tag, 0, cur_off, len(blob)))
            blobs.append(padded)
            cur_off += len(padded)
        return b"\x00\x01\x00\x00" + struct.pack(">HHHH", num_tables, 64, 2, 16) + b"".join(dir_entries) + b"".join(blobs)

    def test_extract_patch_and_calibrate_ibm_plex_font(self):
        from engines.unreal.font_patcher import (
            SfntFontMetrics,
            _calc_sfnt_checksum,
            calibrate_sfnt_font_to_metrics,
            check_ttf_glyph_coverage,
            extract_sfnt_font_metrics,
            patch_sfnt_units_per_em,
        )

        ibm_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "assets",
            "fonts",
            "IBMPlexSansArabic-Regular.ttf",
        )
        with open(ibm_path, "rb") as f:
            ibm_bytes = f.read()

        ibm_metrics = extract_sfnt_font_metrics(ibm_bytes)
        self.assertIsNotNone(ibm_metrics)
        self.assertEqual(ibm_metrics.units_per_em, 1000)
        self.assertAlmostEqual(ibm_metrics.line_height_em, 1.50, places=2)
        self.assertAlmostEqual(ibm_metrics.mean_latin_advance_em, 0.471, places=2)
        self.assertEqual(ibm_metrics.weight, 400)

        # 1. التحقق من تعديل unitsPerEm وصحة المجاميع الاختبارية وFreeType
        patched_1304 = patch_sfnt_units_per_em(ibm_bytes, 1304)
        self.assertEqual(len(patched_1304), len(ibm_bytes))
        self.assertEqual(check_ttf_glyph_coverage(patched_1304), (True, True))
        patched_metrics = extract_sfnt_font_metrics(patched_1304)
        self.assertEqual(patched_metrics.units_per_em, 1304)
        self.assertAlmostEqual(patched_metrics.line_height_em, 1500 / 1304, places=3)

        num_tables = struct.unpack_from(">H", patched_1304, 4)[0]
        for i in range(num_tables):
            rec_off = 12 + i * 16
            if patched_1304[rec_off : rec_off + 4] == b"head":
                stored_csum, h_off, h_len = struct.unpack_from(">III", patched_1304, rec_off + 4)
                head_copy = bytearray(patched_1304[h_off : h_off + h_len])
                struct.pack_into(">I", head_copy, 8, 0)
                self.assertEqual(stored_csum, _calc_sfnt_checksum(bytes(head_copy)))
                break
        self.assertEqual((_calc_sfnt_checksum(patched_1304) + 0) & 0xFFFFFFFF, 0xB1B0AFBA)

        try:
            import io
            from PIL import ImageFont

            f_orig = ImageFont.truetype(io.BytesIO(ibm_bytes), 29)
            f_cal = ImageFont.truetype(io.BytesIO(patched_1304), 29)
            self.assertLess(sum(f_cal.getmetrics()), sum(f_orig.getmetrics()))
            self.assertGreater(f_cal.getmask("مرحبا").size[0], 0)
        except ImportError:
            pass

        # 2. التحقق من نسبة المواءمة، وسقف 1.45x، والمنطقة الميتة (< 1.03x)
        compact_orig = SfntFontMetrics(
            units_per_em=2048,
            ascent=1882,
            descent=-400,
            line_gap=74,
            line_height_em=2356 / 2048,
            mean_latin_advance_em=0.387,
            weight=400,
        )
        cal_compact = calibrate_sfnt_font_to_metrics(ibm_bytes, compact_orig)
        self.assertEqual(extract_sfnt_font_metrics(cal_compact).units_per_em, 1304)

        tiny_orig = SfntFontMetrics(
            units_per_em=1000,
            ascent=700,
            descent=-100,
            line_gap=0,
            line_height_em=0.80,
            mean_latin_advance_em=0.30,
            weight=400,
        )
        cal_clamped = calibrate_sfnt_font_to_metrics(ibm_bytes, tiny_orig)
        self.assertEqual(extract_sfnt_font_metrics(cal_clamped).units_per_em, 1450)

        tall_orig = SfntFontMetrics(
            units_per_em=1000,
            ascent=1080,
            descent=-400,
            line_gap=0,
            line_height_em=1.48,
            mean_latin_advance_em=0.47,
            weight=400,
        )
        self.assertEqual(calibrate_sfnt_font_to_metrics(ibm_bytes, tall_orig), ibm_bytes)

    def test_unreal_injector_calibrates_ufont_assets_and_selects_weight(self):
        from engines.unreal.font_patcher import (
            extract_sfnt_font_metrics,
            ue_fname_hashes,
        )
        from engines.unreal.pak_parser import (
            UASSET_MAGIC,
            UASSET_MAGIC_BYTES,
            build_unreal_pak_blob,
            extract_pak_entry_by_path,
        )
        from formats.locres_handler import build_locmeta_bytes, build_locres_bytes, write_fstring

        def _build_ufontface(pkg_path, obj_name, ufont_src):
            names = [
                pkg_path,
                "/Script/CoreUObject",
                "/Script/Engine",
                "Class",
                obj_name,
                "Default__FontFace",
                "FontFace",
                "None",
                "Package",
                "SourceFilename",
                "StrProperty",
            ]
            name_map = b"".join(
                write_fstring(s) + struct.pack("<HH", *ue_fname_hashes(s))
                for s in names
            )
            src_fstr = write_fstring(ufont_src)
            uexp = (
                struct.pack("<ii", 9, 0)
                + struct.pack("<ii", 10, 0)
                + struct.pack("<ii", len(src_fstr), 0)
                + b"\x00"
                + src_fstr
                + struct.pack("<ii", 7, 0)
                + (b"\x00" * 8)
                + UASSET_MAGIC_BYTES
            )
            imp0 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 1, 0)
            imp1 = struct.pack("<iiiiiii", 1, 0, 8, 0, 0, 2, 0)
            imp2 = struct.pack("<iiiiiii", 1, 0, 3, 0, -2, 6, 0)
            imports_bytes = imp0 + imp1 + imp2

            name_offset = 193
            imp_offset = name_offset + len(name_map)
            exp_offset = imp_offset + len(imports_bytes)
            depends_offset = exp_offset + 104
            asset_reg_offset = depends_offset + 4
            preload_offset = asset_reg_offset + 4
            total_header_size = preload_offset + 8

            export_buf = bytearray(104)
            struct.pack_into(
                "<iiiiiiIqq",
                export_buf,
                0,
                -3,
                0,
                0,
                0,
                4,
                0,
                0,
                len(uexp) - 4,
                total_header_size,
            )
            pre_sum = (
                struct.pack("<Iiiiiii", UASSET_MAGIC, -7, 0, 0, 0, 0, total_header_size)
                + write_fstring("None")
                + struct.pack("<Iii", 0x80000000, len(names), name_offset)
            )
            summary = bytearray(193)
            summary[: len(pre_sum)] = pre_sum
            struct.pack_into("<iiiiiii", summary, 49, 0, 0, 1, exp_offset, 3, imp_offset, depends_offset)
            struct.pack_into("<ii", summary, 109, 1, 1)
            struct.pack_into("<iii", summary, 165, asset_reg_offset, 0, 0)
            struct.pack_into("<q", summary, 169, total_header_size + len(uexp) - 4)
            struct.pack_into("<ii", summary, 185, 2, preload_offset)

            return (
                bytes(summary)
                + name_map
                + imports_bytes
                + bytes(export_buf)
                + struct.pack("<iii", 0, 0, 0)
                + b"\x00" * 4
            ), uexp

        compact_reg = self._build_sfnt_with_metrics(
            [(0x0030, 0x0039), (0x0041, 0x005A), (0x0061, 0x007A)],
            upm=2048,
            ascent=1882,
            descent=-400,
            line_gap=74,
            advance_units=792,
            weight=400,
        )
        compact_bold = self._build_sfnt_with_metrics(
            [(0x0030, 0x0039), (0x0041, 0x005A), (0x0061, 0x007A)],
            upm=2048,
            ascent=1900,
            descent=-500,
            line_gap=0,
            advance_units=960,
            weight=700,
        )
        quot_ua, quot_uexp = _build_ufontface(
            "/Game/UI/Quotable",
            "Quotable",
            "../../../CalGame/Content/UI/Quotable.ufont",
        )
        bold_ua, bold_uexp = _build_ufontface(
            "/Engine/EngineFonts/Faces/RobotoBold",
            "RobotoBold",
            "../../../Engine/Content/EngineFonts/Faces/RobotoBold.ufont",
        )

        with tempfile.TemporaryDirectory() as tmp_root:
            tmp_game = os.path.join(tmp_root, "GameDir")
            tmp_local = os.path.join(tmp_root, "LocalAppData")
            paks_dir = os.path.join(tmp_game, "CalGame", "Content", "Paks")
            bin_dir = os.path.join(tmp_game, "CalGame", "Binaries", "Win64")
            os.makedirs(paks_dir, exist_ok=True)
            os.makedirs(bin_dir, exist_ok=True)
            with open(os.path.join(bin_dir, "CalGame-Win64-Shipping.exe"), "wb") as f:
                f.write(b"MZ" + b"\x00" * 256)

            pak_bytes = build_unreal_pak_blob(
                {
                    "CalGame/Content/UI/Quotable.uasset": quot_ua,
                    "CalGame/Content/UI/Quotable.uexp": quot_uexp,
                    "CalGame/Content/UI/Quotable.ufont": compact_reg,
                    "Engine/Content/EngineFonts/Faces/RobotoBold.uasset": bold_ua,
                    "Engine/Content/EngineFonts/Faces/RobotoBold.uexp": bold_uexp,
                    "Engine/Content/EngineFonts/Faces/RobotoBold.ufont": compact_bold,
                    "CalGame/Content/Localization/Game/Game.locmeta": build_locmeta_bytes(
                        "en", "en/Game.locres", ["en"], version=1
                    ),
                    "CalGame/Content/Localization/Game/en/Game.locres": build_locres_bytes(
                        [("UI", "Play", "Play Game")]
                    ),
                },
                mount_point="../../../",
                version=8,
            )
            with open(os.path.join(paks_dir, "CalGame-WindowsNoEditor.pak"), "wb") as f:
                f.write(pak_bytes)

            def fake_ep(batch_text, ep, sl, tl):
                return batch_text.replace("Play Game", "ابدأ اللعب")

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                )
                rep = pipe.translate(tmp_game)
                self.assertTrue(rep.success, rep.errors)

                mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
                loose_quot = os.path.join(
                    tmp_game, "CalGame", "Content", "Localization", "ArabicFonts", "Quotable.ufont"
                )
                loose_bold = os.path.join(
                    tmp_game, "CalGame", "Content", "Localization", "ArabicFonts", "RobotoBold.ufont"
                )
                with open(loose_quot, "rb") as f:
                    qm = extract_sfnt_font_metrics(f.read())
                with open(loose_bold, "rb") as f:
                    bm = extract_sfnt_font_metrics(f.read())
                self.assertEqual(qm.units_per_em, 1450)
                self.assertEqual(qm.weight, 400)
                self.assertGreater(bm.units_per_em, 1000)
                self.assertEqual(bm.weight, 700)

                pak_quot = extract_pak_entry_by_path(mod_pak, "CalGame/Content/UI/Quotable.ufont")
                pak_bold = extract_pak_entry_by_path(
                    mod_pak, "Engine/Content/EngineFonts/Faces/RobotoBold.ufont"
                )
                self.assertIsNotNone(pak_quot)
                self.assertIsNotNone(pak_bold)
                self.assertEqual(extract_sfnt_font_metrics(pak_quot[2]).units_per_em, 1450)
                self.assertEqual(extract_sfnt_font_metrics(pak_bold[2]).units_per_em, bm.units_per_em)
                self.assertEqual(extract_sfnt_font_metrics(pak_bold[2]).weight, 700)

                # ملف الخط الأساسي يظل غير معدّل ليعمل وكيل FreeType بمرونة مع كل خط
                base_ttf = os.path.join(
                    tmp_game,
                    "CalGame",
                    "Content",
                    "Localization",
                    "ArabicFonts",
                    "NotoKufiArabic-Regular.ttf",
                )
                with open(base_ttf, "rb") as f:
                    self.assertEqual(extract_sfnt_font_metrics(f.read()).units_per_em, 1000)

    def test_unreal_stage_locres_with_merge_case_insensitive_and_no_silent_overwrite(self):
        from formats.locres_handler import (
            VERSION_COMPACT,
            LocresData,
            LocresKeyEntry,
            LocresNamespace,
            parse_locres_bytes,
            unreal_str_crc32,
        )
        from formats.unreal_pak_handler import _stage_locres_with_merge, load_staging_manifest

        def _make_locres(ns_name: str, key: str, text: str) -> LocresData:
            return LocresData(
                version=VERSION_COMPACT,
                namespaces=[
                    LocresNamespace(
                        name=ns_name,
                        name_hash=unreal_str_crc32(ns_name),
                        entries=[
                            LocresKeyEntry(
                                key=key,
                                text=text,
                                source_hash=unreal_str_crc32(text),
                                key_hash=unreal_str_crc32(key),
                                string_index=0,
                            )
                        ],
                    )
                ],
            )

        with tempfile.TemporaryDirectory() as tmp_game:
            first = _make_locres("", "K_MENU", "لعبة جديدة")
            second = _make_locres("OnlinePresence", "Away", "بعيد")

            _stage_locres_with_merge(
                game_dir=tmp_game,
                internal_path="Bombarium/Content/Localization/Game/en/Game.locres",
                out_locres=first,
                pak_version=8,
                source_pak="game.pak",
            )
            _stage_locres_with_merge(
                game_dir=tmp_game,
                internal_path="bombarium/content/localization/game/en/game.locres",
                out_locres=second,
                pak_version=8,
                source_pak="game.exe",
            )

            manifest = load_staging_manifest(tmp_game)
            self.assertEqual(len(manifest["entries"]), 1)
            only_meta = next(iter(manifest["entries"].values()))
            with open(only_meta["staged_path"], "rb") as f:
                merged = parse_locres_bytes(f.read())
            ns_names = [ns.name for ns in merged.namespaces]
            self.assertEqual(ns_names, ["", "OnlinePresence"])
            self.assertEqual(merged.namespaces[0].entries[0].text, "لعبة جديدة")
            self.assertEqual(merged.namespaces[1].entries[0].text, "بعيد")

            # في حال تلف الملف المُجهز مسبقاً، يجب رفض الكتابة فوقه بصمت
            with open(only_meta["staged_path"], "wb") as f:
                f.write(b"BAD")
            with self.assertRaises(RuntimeError):
                _stage_locres_with_merge(
                    game_dir=tmp_game,
                    internal_path="Bombarium/Content/Localization/Game/en/Game.locres",
                    out_locres=second,
                    pak_version=8,
                    source_pak="game.exe",
                )


class UnrealIoStoreFullContainerTests(unittest.TestCase):
    @staticmethod
    def _build_zen_blob(header_markers: list[bytes], body: bytes) -> bytes:
        hdr_parts = [b"\x00\x00\x00\x00", b"\x00\x00\x00\x00", b"\x00" * 40]
        for mk in header_markers:
            hdr_parts.append(mk + b"\x00")
        hdr = bytearray(b"".join(hdr_parts))
        struct.pack_into("<I", hdr, 4, len(hdr))
        return bytes(hdr) + body

    def test_iostore_container_uncompressed_zlib_multiblock_and_aes(self):
        from engines.unreal.iostore_parser import (
            build_iostore_container_blobs,
            extract_iostore_entry_by_path,
            iter_iostore_entry_chunks,
            parse_iostore_container,
            read_iostore_entry_bytes,
        )

        payload_a = b"HEADER-" + (b"ABCD1234" * 400)  # > 3 KB -> متعددة الكتل مع block_size=1024
        payload_b = b"SMALL_LOCRES_STUB"
        files = {
            "MyIoGame/Content/UI/Menu.uasset": payload_a,
            "MyIoGame/Content/Localization/Game/en/Game.locres": payload_b,
        }

        with tempfile.TemporaryDirectory() as tmp:
            # 1. غير مضغوط + مضغوط Zlib متعدد الكتل
            for mode in ("None", "Zlib"):
                utoc_b, ucas_b = build_iostore_container_blobs(
                    files,
                    compression_method=mode,
                    compression_block_size=1024,
                )
                utoc_p = os.path.join(tmp, f"test_{mode}.utoc")
                ucas_p = os.path.join(tmp, f"test_{mode}.ucas")
                with open(utoc_p, "wb") as f:
                    f.write(utoc_b)
                with open(ucas_p, "wb") as f:
                    f.write(ucas_b)

                cont = parse_iostore_container(utoc_p)
                self.assertIsNotNone(cont)
                self.assertTrue(cont.ucas_present)
                self.assertEqual(len(cont.entries), 2)

                ext = extract_iostore_entry_by_path(utoc_p, "MyIoGame/Content/UI/Menu.uasset")
                self.assertIsNotNone(ext)
                self.assertEqual(ext[2], payload_a)

                menu_ent = next(e for e in cont.entries if e.path.endswith("Menu.uasset"))
                head_only = read_iostore_entry_bytes(cont, menu_ent, max_bytes=1024)
                self.assertEqual(head_only, payload_a[:1024])

                streamed = b"".join(
                    iter_iostore_entry_chunks(cont, menu_ent, chunk_bytes=1500, overlap_bytes=0)
                )
                self.assertEqual(streamed, payload_a)

            # 2. مشفّر AES-256 + Zlib مع مفتاح في aes_key.txt
            aes_key = bytes(range(32))
            utoc_enc, ucas_enc = build_iostore_container_blobs(
                files,
                compression_method="Zlib",
                compression_block_size=1024,
                aes_key=aes_key,
            )
            enc_dir = os.path.join(tmp, "EncGame", "Content", "Paks")
            os.makedirs(enc_dir, exist_ok=True)
            utoc_ep = os.path.join(enc_dir, "EncGame-Windows.utoc")
            ucas_ep = os.path.join(enc_dir, "EncGame-Windows.ucas")
            with open(utoc_ep, "wb") as f:
                f.write(utoc_enc)
            with open(ucas_ep, "wb") as f:
                f.write(ucas_enc)

            locked = parse_iostore_container(utoc_ep, auto_resolve_key=False)
            self.assertIsNotNone(locked)
            self.assertTrue(locked.encrypted)
            self.assertFalse(locked.index_decrypted)
            self.assertEqual(locked.entries, [])

            with open(os.path.join(enc_dir, "aes_key.txt"), "w", encoding="utf-8") as f:
                f.write(aes_key.hex())
            unlocked = parse_iostore_container(utoc_ep, auto_resolve_key=True)
            self.assertIsNotNone(unlocked)
            self.assertTrue(unlocked.index_decrypted)
            self.assertEqual(len(unlocked.entries), 2)
            ext_enc = extract_iostore_entry_by_path(utoc_ep, "MyIoGame/Content/Localization/Game/en/Game.locres")
            self.assertIsNotNone(ext_enc)
            self.assertEqual(ext_enc[2], payload_b)

    def test_iostore_end_to_end_locres_scan_translate_and_rollback(self):
        from engines.unreal.iostore_parser import build_iostore_container_blobs
        from engines.unreal.pak_parser import extract_pak_entry_by_path
        from formats.locres_handler import (
            VERSION_COMPACT,
            LocresData,
            LocresKeyEntry,
            LocresNamespace,
            build_locmeta_bytes,
            parse_locres_bytes,
            serialize_locres_bytes,
            unreal_str_crc32,
        )

        locres_bytes = serialize_locres_bytes(
            LocresData(
                version=VERSION_COMPACT,
                namespaces=[
                    LocresNamespace(
                        name="UI",
                        name_hash=unreal_str_crc32("UI"),
                        entries=[
                            LocresKeyEntry(
                                key="StartBtn",
                                text="Start Game",
                                source_hash=unreal_str_crc32("Start Game"),
                                key_hash=unreal_str_crc32("StartBtn"),
                                string_index=0,
                            ),
                            LocresKeyEntry(
                                key="QuitBtn",
                                text="Quit Game",
                                source_hash=unreal_str_crc32("Quit Game"),
                                key_hash=unreal_str_crc32("QuitBtn"),
                                string_index=1,
                            ),
                        ],
                    )
                ],
            )
        )
        locmeta_bytes = build_locmeta_bytes("en", "en/Game.locres", ["en"], version=1)

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "IoLocGame")
            tmp_local = os.path.join(tmp_root, "LocalAppData")
            bin_dir = os.path.join(game_dir, "IoLocGame", "Binaries", "Win64")
            paks_dir = os.path.join(game_dir, "IoLocGame", "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)
            with open(os.path.join(game_dir, "IoLocGame.uproject"), "w", encoding="utf-8") as f:
                json.dump({"FileVersion": 3, "EngineAssociation": "5.4"}, f)
            with open(os.path.join(bin_dir, "IoLocGame-Win64-Shipping.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())

            utoc_b, ucas_b = build_iostore_container_blobs(
                {
                    "IoLocGame/Content/Localization/Game/Game.locmeta": locmeta_bytes,
                    "IoLocGame/Content/Localization/Game/en/Game.locres": locres_bytes,
                },
                compression_method="Zlib",
            )
            with open(os.path.join(paks_dir, "IoLocGame-Windows.utoc"), "wb") as f:
                f.write(utoc_b)
            with open(os.path.join(paks_dir, "IoLocGame-Windows.ucas"), "wb") as f:
                f.write(ucas_b)

            translations = {"Start Game": "ابدأ اللعبة", "Quit Game": "خروج"}

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join(translations.get(ln, ln) for ln in batch_text.split("\n"))

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                    use_glossary=False,
                )
                scan_rep = pipe.scan(game_dir)
                self.assertTrue(scan_rep.success, scan_rep.warnings)
                self.assertIsNotNone(scan_rep.selected_file)
                self.assertEqual(scan_rep.selected_file.format_name, "unreal_pak")
                self.assertTrue(scan_rep.selected_file.relative_path.endswith("Game.locres"))

                rep = pipe.translate(game_dir)
                self.assertTrue(rep.success, rep.errors)
                mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
                self.assertTrue(os.path.isfile(mod_pak))
                ext = extract_pak_entry_by_path(mod_pak, "IoLocGame/Content/Localization/Game/en/Game.locres")
                self.assertIsNotNone(ext)
                parsed = parse_locres_bytes(ext[2])
                by_k = {e.key: e.text for e in parsed.namespaces[0].entries}
                self.assertEqual(by_k["StartBtn"], "\u200e\u202bابدأ اللعبة\u202c")
                self.assertEqual(by_k["QuitBtn"], "\u200e\u202bخروج\u202c")

                _restored, warnings = pipe.rollback(game_dir)
                self.assertEqual(warnings, [])
                self.assertFalse(os.path.exists(mod_pak))

    def test_iostore_end_to_end_zen_ftext_stringtable_skip_media_and_enum(self):
        from engines.unreal.iostore_parser import build_iostore_container_blobs
        from engines.unreal.pak_parser import extract_pak_entry_by_path
        from formats.locres_handler import parse_locres_bytes, write_fstring

        def _ftext_bytes(ns: str, key: str, src: str) -> bytes:
            return (
                struct.pack("<IB", 0, 0)
                + write_fstring(ns)
                + write_fstring(key)
                + write_fstring(src)
            )

        widget_zen = self._build_zen_blob(
            [b"WidgetBlueprintGeneratedClass", b"TextBlock"],
            _ftext_bytes("MainUI", "A1B2C3D4E5F60718293A4B5C6D7E8F90", "Play Now"),
        )
        st_zen_body = (
            write_fstring("ST_Menu")
            + struct.pack("<i", 1)
            + write_fstring("ExitKey")
            + write_fstring("Exit Game")
        )
        st_zen = self._build_zen_blob([b"StringTable"], st_zen_body)
        enum_zen = self._build_zen_blob(
            [b"UserDefinedEnum", b"DisplayNameMap"],
            _ftext_bytes("", "11112222333344445555666677778888", "InternalEnumState"),
        )
        # نسيج متعدد الكتل (block_size=512) يحتوي على FText وهمي في الكتلة الأخيرة؛ يجب تخطيه بعد الكتلة 0
        tex_zen = self._build_zen_blob(
            [b"Texture2D"],
            (b"\x00" * 1100) + _ftext_bytes("", "9999AAAABBBBCCCCDDDDEEEEFFFF0000", "ShouldNotScan"),
        )

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "ZenGame")
            tmp_local = os.path.join(tmp_root, "LocalAppData")
            bin_dir = os.path.join(game_dir, "ZenGame", "Binaries", "Win64")
            paks_dir = os.path.join(game_dir, "ZenGame", "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)
            with open(os.path.join(game_dir, "ZenGame.uproject"), "w", encoding="utf-8") as f:
                json.dump({"FileVersion": 3, "EngineAssociation": "5.5"}, f)
            with open(os.path.join(bin_dir, "ZenGame-Win64-Shipping.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())

            utoc_b, ucas_b = build_iostore_container_blobs(
                {
                    "ZenGame/Content/UI/WBP_Main.uasset": widget_zen,
                    "ZenGame/Content/UI/ST_Menu.uasset": st_zen,
                    "ZenGame/Content/Core/E_Mode.uasset": enum_zen,
                    "ZenGame/Content/Textures/T_Wall.uasset": tex_zen,
                },
                compression_method="Zlib",
                compression_block_size=512,
            )
            with open(os.path.join(paks_dir, "ZenGame-Windows.utoc"), "wb") as f:
                f.write(utoc_b)
            with open(os.path.join(paks_dir, "ZenGame-Windows.ucas"), "wb") as f:
                f.write(ucas_b)

            translations = {"Play Now": "العب الآن", "Exit Game": "إنهاء اللعبة"}

            def fake_ep(batch_text, ep, sl, tl):
                return "\n".join(translations.get(ln, ln) for ln in batch_text.split("\n"))

            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                    use_glossary=False,
                )
                scan_rep = pipe.scan(game_dir)
                self.assertTrue(scan_rep.success, scan_rep.warnings)
                self.assertIsNotNone(scan_rep.selected_file)
                self.assertEqual(scan_rep.selected_file.format_name, "unreal_uasset_ftext")
                self.assertEqual(scan_rep.selected_file.translatable_entries, 2)
                self.assertTrue(any("تخطي 1 Enum" in h for h in scan_rep.dll_hints))

                rep = pipe.translate(game_dir)
                self.assertTrue(rep.success, rep.errors)
                mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
                ext = extract_pak_entry_by_path(mod_pak, "ZenGame/Content/Localization/Game/en/Game.locres")
                self.assertIsNotNone(ext)
                parsed = parse_locres_bytes(ext[2])
                ns_map = {ns.name: {e.key: e.text for e in ns.entries} for ns in parsed.namespaces}
                self.assertEqual(
                    ns_map["MainUI"]["A1B2C3D4E5F60718293A4B5C6D7E8F90"],
                    "\u200e\u202bالعب الآن\u202c",
                )
                self.assertEqual(ns_map["ST_Menu"]["ExitKey"], "\u200e\u202bإنهاء اللعبة\u202c")
                self.assertNotIn("11112222333344445555666677778888", str(ns_map))
                self.assertNotIn("9999AAAABBBBCCCCDDDDEEEEFFFF0000", str(ns_map))

                _restored, warnings = pipe.rollback(game_dir)
                self.assertEqual(warnings, [])
                self.assertFalse(os.path.exists(mod_pak))

    def test_pyooz_oodle_availability_and_corrupted_stream(self):
        from engines.unreal.pak_parser import (
            _try_oodle_decompress,
            _try_pyooz_decompress,
            is_oodle_available,
        )

        self.assertTrue(is_oodle_available())
        self.assertIsNone(_try_pyooz_decompress(b"\x8c\x02fake_oodle_stream", 128))
        self.assertIsNone(_try_oodle_decompress(b"\x8c\x02fake_oodle_stream", 128, ""))
        self.assertIsNone(_try_pyooz_decompress(b"", 128))
        self.assertIsNone(_try_pyooz_decompress(b"\x8c\x02", 0))

    def test_iostore_oodle_failure_warning_promotion_and_gui_hint_visibility(self):
        from core.models import PipelineReport
        from engines.unreal.iostore_parser import build_iostore_container_blobs
        from ui.gui import TranslatorGUI

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "OodleWarnGame")
            bin_dir = os.path.join(game_dir, "OodleWarnGame", "Binaries", "Win64")
            paks_dir = os.path.join(game_dir, "OodleWarnGame", "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)
            with open(os.path.join(game_dir, "OodleWarnGame.uproject"), "w", encoding="utf-8") as f:
                json.dump({"FileVersion": 3, "EngineAssociation": "5.5"}, f)
            with open(os.path.join(bin_dir, "OodleWarnGame-Win64-Shipping.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())

            utoc_b, ucas_b = build_iostore_container_blobs(
                {"OodleWarnGame/Content/UI/WBP_Main.uasset": b"\x00" * 128},
                compression_method="Zlib",
                compression_block_size=512,
            )
            utoc_oodle = utoc_b.replace(
                b"Zlib".ljust(32, b"\x00"),
                b"Oodle".ljust(32, b"\x00"),
                1,
            )
            with open(os.path.join(paks_dir, "OodleWarnGame-Windows.utoc"), "wb") as f:
                f.write(utoc_oodle)
            with open(os.path.join(paks_dir, "OodleWarnGame-Windows.ucas"), "wb") as f:
                f.write(ucas_b)

            pipe = AutoTranslatorPipeline(use_glossary=False)
            scan_rep = pipe.scan(game_dir)
            self.assertFalse(scan_rep.success)
            self.assertTrue(
                any(
                    w.startswith("تحذير Oodle:") and "pyooz" in w
                    for w in scan_rep.warnings
                ),
                scan_rep.warnings,
            )
            self.assertTrue(
                any(
                    "تنبيه IoStore: تم فك فهرس حاوية .utoc/.ucas لكن تعذّر فك ضغط بعض أصولها" in w
                    for w in scan_rep.warnings
                ),
                scan_rep.warnings,
            )
            self.assertFalse(
                any("تتطلب استخراجها خارجياً" in w for w in scan_rep.warnings),
                scan_rep.warnings,
            )

            hints_12 = [f"معلومة {i}" for i in range(10)] + [
                "تم استخراج 29/30 نص FText من أصول اللعبة المطبوخة",
                "تقرير الخط العربي (جاهز): NotoNaskhArabicUI-Regular.ttf",
            ]
            rep_12 = PipelineReport(
                engine=scan_rep.engine,
                dll_hints=hints_12,
                success=True,
            )
            log_12 = TranslatorGUI._format_report_log_lines(rep_12, "فحص")
            self.assertTrue(any("29/30 نص FText" in ln for ln in log_12), log_12)
            self.assertTrue(any("NotoNaskhArabicUI-Regular.ttf" in ln for ln in log_12), log_12)
            self.assertFalse(any("ملاحظات إضافية" in ln for ln in log_12), log_12)

            rep_23 = PipelineReport(
                engine=scan_rep.engine,
                dll_hints=[f"معلومة {i}" for i in range(23)],
                success=True,
            )
            log_23 = TranslatorGUI._format_report_log_lines(rep_23, "فحص")
            self.assertTrue(any("(+3 ملاحظات إضافية)" in ln for ln in log_23), log_23)

    def test_unreal_detector_prefers_development_binaries_exe_over_root_stub(self):
        from engines.unreal.detector import find_unreal_layout

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "DevBuildGame")
            bin_dir = os.path.join(game_dir, "DevGame", "Binaries", "Win64")
            eng_bin_dir = os.path.join(game_dir, "Engine", "Binaries", "Win64")
            paks_dir = os.path.join(game_dir, "DevGame", "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(eng_bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            root_stub = os.path.join(game_dir, "DevGame.exe")
            real_bin = os.path.join(bin_dir, "DevGame.exe")
            helper_bin = os.path.join(bin_dir, "HelperTool.exe")
            crash_bin = os.path.join(eng_bin_dir, "CrashReportClient.exe")
            eng_bin = os.path.join(eng_bin_dir, "UnrealGame.exe")

            with open(root_stub, "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(real_bin, "wb") as f:
                f.write(_make_minimal_x64_pe() + b"\x00" * 4096)
            with open(helper_bin, "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(crash_bin, "wb") as f:
                f.write(_make_minimal_x64_pe() + b"\x00" * 8192)
            with open(eng_bin, "wb") as f:
                f.write(_make_minimal_x64_pe() + b"\x00" * 8192)
            with open(os.path.join(paks_dir, "pakchunk0-Windows.utoc"), "wb") as f:
                f.write(b"-==--==--==--==-")

            layout = find_unreal_layout(game_dir)
            self.assertTrue(layout.is_unreal)
            self.assertEqual(os.path.normcase(layout.exe_path), os.path.normcase(real_bin))
            self.assertEqual(layout.project_name, "DevGame")

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "TestBuildGame")
            bin_dir = os.path.join(game_dir, "Binaries", "Win64")
            paks_dir = os.path.join(game_dir, "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            test_bin = os.path.join(bin_dir, "ArenaSample-Win64-Test.exe")
            with open(test_bin, "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(paks_dir, "pakchunk0-Windows.pak"), "wb") as f:
                f.write(b"\x00" * 64)

            layout_test = find_unreal_layout(game_dir)
            self.assertTrue(layout_test.is_unreal)
            self.assertEqual(os.path.normcase(layout_test.exe_path), os.path.normcase(test_bin))
            self.assertEqual(layout_test.project_name, "ArenaSample")

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "DebugBuildGame")
            bin_dir = os.path.join(game_dir, "Binaries", "Win64")
            paks_dir = os.path.join(game_dir, "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            dbg_bin = os.path.join(bin_dir, "ArenaDebug-Win64-DebugGame.exe")
            with open(dbg_bin, "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(paks_dir, "pakchunk0-Windows.pak"), "wb") as f:
                f.write(b"\x00" * 64)

            layout_dbg = find_unreal_layout(game_dir)
            self.assertTrue(layout_dbg.is_unreal)
            self.assertEqual(os.path.normcase(layout_dbg.exe_path), os.path.normcase(dbg_bin))
            self.assertEqual(layout_dbg.project_name, "ArenaDebug")

    def test_unreal_saved_game_ini_sections_to_save_and_readonly_rollback(self):
        import stat
        from core.backup import BackupManager, atomic_write_text
        from engines.unreal.detector import find_unreal_layout
        from engines.unreal.injector import (
            UnrealInjector,
            _write_game_ini_localization_override,
        )

        with tempfile.TemporaryDirectory() as tmp_root:
            game_dir = os.path.join(tmp_root, "PersistGame")
            tmp_local = os.path.join(tmp_root, "LocalAppData")
            proj_dir = os.path.join(game_dir, "PersistGame")
            saved_win_dir = os.path.join(proj_dir, "Saved", "Config", "Windows")
            paks_dir = os.path.join(proj_dir, "Content", "Paks")
            os.makedirs(saved_win_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)
            with open(os.path.join(game_dir, "PersistGame.uproject"), "w", encoding="utf-8") as f:
                json.dump({"FileVersion": 3, "EngineAssociation": "5.5"}, f)
            with open(os.path.join(paks_dir, "pakchunk0-Windows.utoc"), "wb") as f:
                f.write(b"-==--==--==--==-")

            # 1. التحقق المباشر من كتابة [SectionsToSave] بجانب [Internationalization]
            direct_ini = os.path.join(saved_win_dir, "DirectTest.ini")
            _write_game_ini_localization_override(
                game_dir,
                direct_ini,
                ["%GAMEDIR%Content/Localization/ArabicOverride"],
            )
            with open(direct_ini, "r", encoding="utf-8") as f:
                direct_txt = f.read()
            self.assertIn(
                "[Internationalization]\n+LocalizationPaths=%GAMEDIR%Content/Localization/ArabicOverride",
                direct_txt,
            )
            self.assertIn("[SectionsToSave]\n+Section=Internationalization", direct_txt)

            # 2. التحقق من نشر Saved/Config/Windows/Game.ini مع إبقاء Engine.ini دون مساس
            engine_ini = os.path.join(saved_win_dir, "Engine.ini")
            orig_engine_txt = (
                "[CoreRedirects]\n"
                "+PackageRedirects=(OldName=\"/Game/FontA\",NewName=\"/Game/FontB\")\n"
            )
            with open(engine_ini, "w", encoding="utf-8") as f:
                f.write(orig_engine_txt)

            layout = find_unreal_layout(game_dir)
            inj = UnrealInjector()
            with patch.dict(os.environ, {"LOCALAPPDATA": tmp_local}):
                created_files, ini_paths = inj._deploy_loose_localization_override(
                    game_dir=game_dir,
                    proj_dir=proj_dir,
                    proj_name="PersistGame",
                    content_dir=os.path.join(proj_dir, "Content"),
                    staged_files={"PersistGame/Content/Localization/Game/en/Game.locres": b"stub"},
                    layout=layout,
                )
            self.assertTrue(created_files)
            game_ini = os.path.join(saved_win_dir, "Game.ini")
            self.assertIn(game_ini, ini_paths)
            self.assertNotIn(engine_ini, ini_paths)

            with open(game_ini, "r", encoding="utf-8") as f:
                game_txt = f.read()
            self.assertIn(
                "[Internationalization]\n+LocalizationPaths=%GAMEDIR%Content/Localization/ArabicOverride",
                game_txt,
            )
            self.assertIn("[SectionsToSave]\n+Section=Internationalization", game_txt)

            with open(engine_ini, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), orig_engine_txt)

            # 3. التحقق من الكتابة الذرية والتراجع (Rollback) على ملف Game.ini محمي بسمة Read-Only
            os.chmod(game_ini, stat.S_IREAD)
            atomic_write_text(game_ini, game_txt + "; updated\n", encoding="utf-8", newline="\n")
            with open(game_ini, "r", encoding="utf-8") as f:
                self.assertIn("; updated", f.read())

            os.chmod(game_ini, stat.S_IREAD)
            _restored, rb_warns = BackupManager.rollback(game_dir)
            self.assertEqual(rb_warns, [])
            self.assertFalse(os.path.exists(game_ini))
            with open(engine_ini, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), orig_engine_txt)


class UnrealDataTableStrPropertyTests(unittest.TestCase):
    """اختبارات شاملة لاستخراج وتعديل نصوص StrProperty داخل أصول Unreal UDataTable."""

    @staticmethod
    def _build_synthetic_datatable_uasset_uexp(
        asset_pkg_path: str,
        asset_name: str,
        extra_names,
        rows_builder,
    ):
        from engines.unreal.font_patcher import ue_fname_hashes
        from engines.unreal.pak_parser import UASSET_MAGIC, UASSET_MAGIC_BYTES
        from formats.locres_handler import write_fstring

        base_names = [
            "None",
            asset_pkg_path,
            "/Script/CoreUObject",
            "/Script/Engine",
            "Class",
            "DataTable",
            "Default__DataTable",
            asset_name,
            "Package",
            "RowStruct",
            "ObjectProperty",
            "StrProperty",
            "StructProperty",
            "ArrayProperty",
            "IntProperty",
            "UserDefinedStruct",
        ]
        names = list(base_names)
        for n in extra_names:
            if n not in names:
                names.append(n)
        name_idx = {n: i for i, n in enumerate(names)}

        def fname(s: str, num: int = 0) -> bytes:
            return struct.pack("<ii", name_idx[s], num)

        # بناء NameMap
        name_map_bytes = b"".join(
            write_fstring(n) + struct.pack("<HH", *ue_fname_hashes(n)) for n in names
        )

        # بناء 5 Imports (بنفس النمط القياسي في UE4/UE5)
        # -1: /Script/CoreUObject Package
        # -2: /Script/Engine Package
        # -3: DataTable Class (outer -2)
        # -4: Default__DataTable (outer -2)
        # -5: UserDefinedStruct RowStruct (outer -1)
        imports = [
            (name_idx["/Script/CoreUObject"], name_idx["Package"], 0, name_idx["/Script/CoreUObject"]),
            (name_idx["/Script/CoreUObject"], name_idx["Package"], 0, name_idx["/Script/Engine"]),
            (name_idx["/Script/CoreUObject"], name_idx["Class"], -2, name_idx["DataTable"]),
            (name_idx["/Script/Engine"], name_idx["DataTable"], -2, name_idx["Default__DataTable"]),
            (name_idx["/Script/CoreUObject"], name_idx["UserDefinedStruct"], -1, name_idx["UserDefinedStruct"]),
        ]
        import_bytes = b"".join(
            struct.pack("<iiiiiii", cp, 0, cn, 0, outer, obj, 0)
            for cp, cn, outer, obj in imports
        )

        # بناء بيانات .uexp:
        # RowStruct: ObjectProperty = -5 (4 bytes), ثم None، ثم b_has_guid=0، ثم num_rows، ثم الصفوف
        uexp_parts = [
            fname("RowStruct"),
            fname("ObjectProperty"),
            struct.pack("<ii", 4, 0),
            b"\x00",  # has_guid
            struct.pack("<i", -5),
            fname("None"),
            struct.pack("<i", 0),  # b_has_guid
        ]
        uexp_parts.append(rows_builder(fname, write_fstring))
        export_payload = b"".join(uexp_parts)
        uexp_bytes = export_payload + UASSET_MAGIC_BYTES

        # حساب تخطيط Summary وتعبئة الإزاحات
        # Header fixed pre-name part:
        # magic(4) + legacy(-7)(4) + ue3(4) + ue4(4) + licensee(4) + custom_cnt(4) + total_hdr(4) + folder("None")(9) + pkg_flags(4)
        # + name_cnt(4) + name_off(4) + gather_cnt(4) + gather_off(4) + exp_cnt(4) + exp_off(4) + imp_cnt(4) + imp_off(4)
        # + depends_off(4) + soft_cnt(4) + soft_off(4) + search_off(4) + thumb_off(4) + guid(16) + gen_cnt(4)
        # + eng1(10+str) + eng2(10+str) + preload_cnt(4) + preload_off(4) + bulk_start(8)
        folder_fstr = write_fstring("None")
        eng_str = write_fstring("")
        pre_name = bytearray()
        pre_name += struct.pack("<Iiiiii", UASSET_MAGIC, -7, 0, 518, 0, 0)
        total_hdr_off = len(pre_name)
        pre_name += struct.pack("<i", 0)  # placeholder TotalHeaderSize
        pre_name += folder_fstr
        pre_name += struct.pack("<I", 0x80000000)
        name_cnt_off = len(pre_name)
        pre_name += struct.pack("<ii", len(names), 0)  # placeholder NameOffset
        after_name_off = len(pre_name)
        pre_name += struct.pack("<ii", 0, 0)  # GatherableText
        exp_cnt_off = len(pre_name)
        pre_name += struct.pack("<iiii", 1, 0, len(imports), 0)  # placeholder ExpOff, ImpOff
        depends_off_pos = len(pre_name)
        pre_name += struct.pack("<iiiii", 0, 0, 0, 0, 0)  # Depends, SoftCnt, SoftOff, SearchOff, ThumbOff
        pre_name += b"\x11" * 16  # PackageGuid
        pre_name += struct.pack("<i", 0)  # Generations = 0
        pre_name += struct.pack("<HHHI", 4, 21, 0, 0) + eng_str
        pre_name += struct.pack("<HHHI", 4, 21, 0, 0) + eng_str
        bulk_off_pos = len(pre_name)
        pre_name += struct.pack("<q", 0)  # BulkDataStartOffset

        name_offset = len(pre_name)
        imp_offset = name_offset + len(name_map_bytes)
        exp_offset = imp_offset + len(import_bytes)
        export_entry_size = 72
        total_header_size = exp_offset + export_entry_size

        struct.pack_into("<i", pre_name, total_hdr_off, total_header_size)
        struct.pack_into("<i", pre_name, name_cnt_off + 4, name_offset)
        struct.pack_into("<i", pre_name, exp_cnt_off + 4, exp_offset)
        struct.pack_into("<i", pre_name, exp_cnt_off + 12, imp_offset)
        struct.pack_into("<i", pre_name, depends_off_pos, exp_offset + export_entry_size)
        struct.pack_into("<q", pre_name, bulk_off_pos, total_header_size + len(export_payload))

        # Export[0]: class_idx(-3), super(0), tpl(-4), outer(0), obj_name, obj_num(0), flags(1), serial_size(8), serial_off(8), ...
        exp_entry = bytearray(export_entry_size)
        struct.pack_into(
            "<iiiiiiIqq",
            exp_entry,
            0,
            -3,
            0,
            -4,
            0,
            name_idx[asset_name],
            0,
            1,
            len(export_payload),
            total_header_size,
        )

        uasset_bytes = bytes(pre_name) + name_map_bytes + import_bytes + bytes(exp_entry)
        return uasset_bytes, uexp_bytes

    def test_flat_multilang_datatable_extract_and_patch_utf16_roundtrip(self):
        from engines.unreal.uasset_datatable import (
            parse_datatable_uasset_pair,
            patch_datatable_uasset_pair,
        )

        en_col = "English_11_1EBA76BD498DFBB69C373498648285CF"
        fr_col = "Français_13_FA2A2C06412CDD18EFF806AA36E46A5C"

        def build_rows(fname, write_fstr):
            def str_tag(col, val):
                fs = write_fstr(val)
                return fname(col) + fname("StrProperty") + struct.pack("<ii", len(fs), 0) + b"\x00" + fs

            row1 = fname("MEN_new") + str_tag(en_col, "NEW GAME") + str_tag(fr_col, "NOUVELLE PARTIE") + fname("None")
            row2 = fname("MEN_exit") + str_tag(en_col, "EXIT") + str_tag(fr_col, "QUITTER") + fname("None")
            return struct.pack("<i", 2) + row1 + row2

        ua, ue = self._build_synthetic_datatable_uasset_uexp(
            "/Game/Blueprints/DataTables/DT_Texts",
            "DT_Texts",
            [en_col, fr_col, "MEN_new", "MEN_exit"],
            build_rows,
        )
        parsed = parse_datatable_uasset_pair(
            ua, ue,
            uasset_path="MyGame/Content/Blueprints/DataTables/DT_Texts.uasset",
            uexp_path="MyGame/Content/Blueprints/DataTables/DT_Texts.uexp",
        )
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.row_count, 2)
        self.assertEqual(parsed.all_str_field_count, 4)
        self.assertEqual([(f.row_name, f.clean_field_name, f.value) for f in parsed.fields], [
            ("MEN_new", "English", "NEW GAME"),
            ("MEN_exit", "English", "EXIT"),
        ])

        new_ua, new_ue = patch_datatable_uasset_pair(parsed, {0: "لعبة جديدة", 1: "خروج"})
        self.assertIsNotNone(new_ue)
        reparsed = parse_datatable_uasset_pair(new_ua, new_ue, apply_filters=False)
        self.assertIsNotNone(reparsed)
        self.assertEqual(reparsed.row_count, 2)
        self.assertEqual(
            [(f.row_name, f.clean_field_name, f.value) for f in reparsed.fields],
            [
                ("MEN_new", "English", "لعبة جديدة"),
                ("MEN_new", "Français", "NOUVELLE PARTIE"),
                ("MEN_exit", "English", "خروج"),
                ("MEN_exit", "Français", "QUITTER"),
            ],
        )

    def test_nested_struct_array_and_technical_field_filtering(self):
        from engines.unreal.uasset_datatable import (
            parse_datatable_uasset_pair,
            patch_datatable_uasset_pair,
        )

        en_col = "English_11_1EBA76BD498DFBB69C373498648285CF"
        fr_col = "Français_13_FA2A2C06412CDD18EFF806AA36E46A5C"
        title_col = "Title_3_44B014CB4901947F347538B0C4426878"
        struct_name = "STRUCT_Language"

        def build_rows(fname, write_fstr):
            def str_tag(col, val):
                fs = write_fstr(val)
                return fname(col) + fname("StrProperty") + struct.pack("<ii", len(fs), 0) + b"\x00" + fs

            inner_struct = str_tag(en_col, "Press the button.") + str_tag(fr_col, "Appuyer.") + fname("None")
            struct_prop = (
                fname(title_col)
                + fname("StructProperty")
                + struct.pack("<ii", len(inner_struct), 0)
                + fname(struct_name)
                + (b"\x00" * 16)
                + b"\x00"
                + inner_struct
            )
            arr_payload = struct.pack("<i", 2) + write_fstr("First hint") + write_fstr("Second hint")
            arr_prop = (
                fname("Hints")
                + fname("ArrayProperty")
                + struct.pack("<ii", len(arr_payload), 0)
                + fname("StrProperty")
                + b"\x00"
                + arr_payload
            )
            tech_prop = str_tag("SocketName", "hand_r") + str_tag("ItemId", "ITM_01")
            row = fname("Ach01") + struct_prop + arr_prop + tech_prop + fname("None")
            return struct.pack("<i", 1) + row

        ua, ue = self._build_synthetic_datatable_uasset_uexp(
            "/Game/Data/DT_Achievements",
            "DT_Achievements",
            [en_col, fr_col, title_col, struct_name, "Hints", "SocketName", "ItemId", "Ach01"],
            build_rows,
        )
        parsed = parse_datatable_uasset_pair(ua, ue)
        self.assertIsNotNone(parsed)
        self.assertEqual([f.value for f in parsed.fields], [
            "Press the button.",
            "First hint",
            "Second hint",
        ])

        new_ua, new_ue = patch_datatable_uasset_pair(
            parsed,
            {0: "اضغط الزر.", 1: "تلميح أول", 2: "تلميح ثانٍ"},
        )
        reparsed = parse_datatable_uasset_pair(new_ua, new_ue, apply_filters=True)
        self.assertIsNotNone(reparsed)
        self.assertEqual([f.value for f in reparsed.fields], [
            "اضغط الزر.",
            "تلميح أول",
            "تلميح ثانٍ",
        ])

    def test_unreal_datatable_and_ftext_end_to_end_pipeline_and_rollback(self):
        from engines.unreal.pak_parser import build_unreal_pak_blob, extract_pak_entry_by_path
        from engines.unreal.uasset_datatable import parse_datatable_uasset_pair
        from formats.locres_handler import parse_locres_bytes

        en_col = "English_11_1EBA76BD498DFBB69C373498648285CF"
        fr_col = "Français_13_FA2A2C06412CDD18EFF806AA36E46A5C"

        def build_rows(fname, write_fstr):
            def str_tag(col, val):
                fs = write_fstr(val)
                return fname(col) + fname("StrProperty") + struct.pack("<ii", len(fs), 0) + b"\x00" + fs

            r1 = fname("MEN_new") + str_tag(en_col, "NEW GAME") + str_tag(fr_col, "NOUVELLE PARTIE") + fname("None")
            r2 = fname("MEN_exit") + str_tag(en_col, "EXIT") + str_tag(fr_col, "QUITTER") + fname("None")
            return struct.pack("<i", 2) + r1 + r2

        dt_ua, dt_ue = self._build_synthetic_datatable_uasset_uexp(
            "/Game/Blueprints/DataTables/DT_Texts",
            "DT_Texts",
            [en_col, fr_col, "MEN_new", "MEN_exit"],
            build_rows,
        )
        ui_ua = UnrealUassetFTextAndDirectUfontTests._build_minimal_uasset_header(
            "/Game/Blueprints/UI/UI_MainMenu", "UI_MainMenu", "WidgetBlueprintGeneratedClass"
        )
        ui_ue = (
            UnrealUassetFTextAndDirectUfontTests._pack_ftext_record(
                "", "112233445566778899AABBCCDDEEFF00", "YOU DON'T HAVE TIME"
            )
            + b"\xC1\x83\x2A\x9E"
        )

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "HPGE.exe")
            UnrealEngineTests._build_pe_exe(exe_path, x64=True)
            paks_dir = os.path.join(tmp, "HPGE", "Content", "Paks")
            os.makedirs(paks_dir)
            base_pak = os.path.join(paks_dir, "HPGE-WindowsNoEditor.pak")
            with open(base_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "HPGE/Content/Blueprints/DataTables/DT_Texts.uasset": dt_ua,
                            "HPGE/Content/Blueprints/DataTables/DT_Texts.uexp": dt_ue,
                            "HPGE/Content/Blueprints/UI/UI_MainMenu.uasset": ui_ua,
                            "HPGE/Content/Blueprints/UI/UI_MainMenu.uexp": ui_ue,
                        },
                        mount_point="../../../",
                        version=7,
                    )
                )
            base_sha = compute_sha256(base_pak)

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("YOU DON'T HAVE TIME", "ليس لديك الوقت")
                    .replace("NEW GAME", "لعبة جديدة")
                    .replace("EXIT", "خروج")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp, skip_inject=True)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(compute_sha256(base_pak), base_sha)

            sel_formats = {c.format_name for c in rep.selected_files}
            self.assertIn("unreal_uasset_ftext", sel_formats)
            self.assertIn("unreal_uasset_datatable", sel_formats)

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            self.assertTrue(os.path.isfile(mod_pak))

            ext_loc = extract_pak_entry_by_path(mod_pak, "HPGE/Content/Localization/Game/en/Game.locres")
            self.assertIsNotNone(ext_loc)
            loc = parse_locres_bytes(ext_loc[2])
            self.assertIn("ليس لديك الوقت", loc.namespaces[0].entries[0].text)

            ext_dt_ua = extract_pak_entry_by_path(mod_pak, "HPGE/Content/Blueprints/DataTables/DT_Texts.uasset")
            ext_dt_ue = extract_pak_entry_by_path(mod_pak, "HPGE/Content/Blueprints/DataTables/DT_Texts.uexp")
            self.assertIsNotNone(ext_dt_ua)
            self.assertIsNotNone(ext_dt_ue)
            patched_dt = parse_datatable_uasset_pair(ext_dt_ua[2], ext_dt_ue[2], apply_filters=True)
            self.assertIsNotNone(patched_dt)
            self.assertEqual(
                [f.value for f in patched_dt.fields],
                ["\u200e\u202bلعبة جديدة\u202c", "\u200e\u202bخروج\u202c"],
            )

            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(mod_pak))
            self.assertEqual(compute_sha256(base_pak), base_sha)


class UnrealOfflineDistanceFieldFontAndTextRenderTests(unittest.TestCase):
    """اختبارات حقن الخطوط غير المتصلة (RobotoDistanceField) وتشكيل نصوص TextRenderComponent."""

    @staticmethod
    def _build_synthetic_offline_ufont(
        pkg_path: str = "/Engine/EngineFonts/RobotoDistanceField",
        obj_name: str = "RobotoDistanceField",
        tex_w: int = 256,
        tex_h: int = 128,
    ):
        from engines.unreal.font_patcher import ue_fname_hashes
        from engines.unreal.pak_parser import UASSET_MAGIC, UASSET_MAGIC_BYTES
        from formats.locres_handler import write_fstring

        names = [
            "None",
            pkg_path,
            "/Script/CoreUObject",
            "/Script/Engine",
            "Class",
            "Package",
            "Font",
            "Default__Font",
            "Texture2D",
            "Default__Texture2D",
            obj_name,
            f"{obj_name}_PageA",
            "Characters",
            "ArrayProperty",
            "StructProperty",
            "FontCharacter",
            "ImportOptions",
            "FontImportOptionsData",
            "BoolProperty",
            "IntProperty",
            "bUseDistanceFieldAlpha",
            "XPadding",
            "YPadding",
            "TexturePageWidth",
            "ImportedSize",
            "IntPoint",
            "CompressionSettings",
            "ByteProperty",
            "TextureCompressionSettings",
            "TC_DistanceFieldFont",
            "PF_G8",
        ]
        nidx = {n: i for i, n in enumerate(names)}

        def fn(s: str, num: int = 0) -> bytes:
            return struct.pack("<ii", nidx[s], num)

        name_map = b"".join(write_fstring(n) + struct.pack("<HH", *ue_fname_hashes(n)) for n in names)
        imports = [
            (nidx["/Script/CoreUObject"], nidx["Package"], 0, nidx["/Script/Engine"]),
            (nidx["/Script/CoreUObject"], nidx["Class"], -1, nidx["Font"]),
            (nidx["/Script/CoreUObject"], nidx["Class"], -1, nidx["Texture2D"]),
            (nidx["/Script/Engine"], nidx["Font"], -1, nidx["Default__Font"]),
            (nidx["/Script/Engine"], nidx["Texture2D"], -1, nidx["Default__Texture2D"]),
        ]
        import_bytes = b"".join(struct.pack("<iiiiiii", cp, 0, cn, 0, o, obj, 0) for cp, cn, o, obj in imports)

        # Export 0 (UFont): 128 ASCII FontCharacters (21 bytes each)
        chars_blobs = []
        pixels = bytearray(tex_w * tex_h)
        for code in range(128):
            su = 4 + (code % 12) * 18
            sv = 4 + (code // 12) * 10
            us = 10 if code >= 32 else 0
            vs = 16
            chars_blobs.append(struct.pack("<iiiiBi", su, sv, us, vs, 0, 0))
            if code == 72:  # 'H'
                for y in range(sv + 2, sv + 13):
                    for x in range(su + 1, su + 8):
                        if y < tex_h and x < tex_w:
                            pixels[y * tex_w + x] = 200
        chars_raw = b"".join(chars_blobs)
        inner_chars_tag = (
            fn("Characters")
            + fn("StructProperty")
            + struct.pack("<ii", len(chars_raw), 0)
            + fn("FontCharacter")
            + (b"\x00" * 16)
            + b"\x00"
            + chars_raw
        )
        arr_payload = struct.pack("<i", 128) + inner_chars_tag
        chars_prop = (
            fn("Characters")
            + fn("ArrayProperty")
            + struct.pack("<ii", len(arr_payload), 0)
            + fn("StructProperty")
            + b"\x00"
            + arr_payload
        )
        imp_opts_inner = (
            fn("bUseDistanceFieldAlpha") + fn("BoolProperty") + struct.pack("<ii", 0, 0) + b"\x01\x00"
            + fn("XPadding") + fn("IntProperty") + struct.pack("<ii", 4, 0) + b"\x00" + struct.pack("<i", 3)
            + fn("YPadding") + fn("IntProperty") + struct.pack("<ii", 4, 0) + b"\x00" + struct.pack("<i", 3)
            + fn("TexturePageWidth") + fn("IntProperty") + struct.pack("<ii", 4, 0) + b"\x00" + struct.pack("<i", tex_w)
            + fn("None")
        )
        imp_opts_prop = (
            fn("ImportOptions")
            + fn("StructProperty")
            + struct.pack("<ii", len(imp_opts_inner), 0)
            + fn("FontImportOptionsData")
            + (b"\x00" * 16)
            + b"\x00"
            + imp_opts_inner
        )
        exp0_bytes = (
            chars_prop
            + imp_opts_prop
            + fn("None")
            + struct.pack("<ii", 0, 0)  # bHasGuid=0, CharRemap count=0
        )

        # بناء الترويسة مسبقاً لحساب إزاحات الملف الدقيقة (uasset_len)
        folder_fstr = write_fstring("None")
        eng_str = write_fstring("")
        pre_name = bytearray()
        pre_name += struct.pack("<Iiiiii", UASSET_MAGIC, -7, 0, 518, 0, 0)
        total_hdr_off = len(pre_name)
        pre_name += struct.pack("<i", 0)
        pre_name += folder_fstr
        pre_name += struct.pack("<I", 0x80000000)
        name_cnt_off = len(pre_name)
        pre_name += struct.pack("<ii", len(names), 0)
        pre_name += struct.pack("<ii", 0, 0)
        exp_cnt_off = len(pre_name)
        pre_name += struct.pack("<iiii", 2, 0, len(imports), 0)
        depends_off_pos = len(pre_name)
        pre_name += struct.pack("<iiiii", 0, 0, 0, 0, 0)
        pre_name += b"\x22" * 16
        pre_name += struct.pack("<i", 0)
        pre_name += struct.pack("<HHHI", 4, 21, 0, 0) + eng_str
        pre_name += struct.pack("<HHHI", 4, 21, 0, 0) + eng_str
        bulk_off_pos = len(pre_name)
        pre_name += struct.pack("<q", 0)

        name_offset = len(pre_name)
        imp_offset = name_offset + len(name_map)
        exp_offset = imp_offset + len(import_bytes)
        exp_entry_sz = 104
        total_header_size = exp_offset + exp_entry_sz * 2

        # Export 1 (Texture2D)
        exp1_head_props = (
            fn("ImportedSize") + fn("StructProperty") + struct.pack("<ii", 8, 0) + fn("IntPoint") + (b"\x00" * 16) + b"\x00" + struct.pack("<ii", tex_w, tex_h)
            + fn("CompressionSettings") + fn("ByteProperty") + struct.pack("<ii", 8, 0) + fn("TextureCompressionSettings") + b"\x00" + fn("TC_DistanceFieldFont")
            + fn("None")
            + struct.pack("<i", 0)  # bHasGuid
            + b"\x01\x00\x01\x00"  # FStripDataFlags
            + struct.pack("<i", 1)  # bCooked
            + fn("PF_G8")
        )
        pf_str = write_fstring("PF_G8")
        mip_hdr_prefix = (
            struct.pack("<iii", tex_w, tex_h, 1)
            + pf_str
            + struct.pack("<iii", 0, 1, 1)  # FirstMip, NumMips, bMipCooked
        )
        skip_off_rel = len(exp1_head_props)
        mip_bulk_rel = skip_off_rel + 8 + len(mip_hdr_prefix)
        mip_payload_rel = mip_bulk_rel + 20
        exp1_tail = struct.pack("<iii", tex_w, tex_h, 1) + fn("None")
        exp1_len = mip_payload_rel + len(pixels) + len(exp1_tail)

        exp1_buf = bytearray()
        exp1_buf += exp1_head_props
        exp1_buf += struct.pack("<q", total_header_size + len(exp0_bytes) + exp1_len - 8)
        exp1_buf += mip_hdr_prefix
        exp1_buf += struct.pack("<iiiq", 72, len(pixels), len(pixels), total_header_size + len(exp0_bytes) + mip_payload_rel)
        exp1_buf += pixels
        exp1_buf += exp1_tail

        struct.pack_into("<i", pre_name, total_hdr_off, total_header_size)
        struct.pack_into("<i", pre_name, name_cnt_off + 4, name_offset)
        struct.pack_into("<i", pre_name, exp_cnt_off + 4, exp_offset)
        struct.pack_into("<i", pre_name, exp_cnt_off + 12, imp_offset)
        struct.pack_into("<i", pre_name, depends_off_pos, total_header_size)
        struct.pack_into("<q", pre_name, bulk_off_pos, total_header_size + len(exp0_bytes) + len(exp1_buf))

        exp0_entry = bytearray(exp_entry_sz)
        struct.pack_into(
            "<iiiiiiIqq",
            exp0_entry,
            0,
            -2, 0, -4, 0, nidx[obj_name], 0, 1,
            len(exp0_bytes), total_header_size,
        )
        exp1_entry = bytearray(exp_entry_sz)
        struct.pack_into(
            "<iiiiiiIqq",
            exp1_entry,
            0,
            -3, 0, -5, 1, nidx[f"{obj_name}_PageA"], 0, 1,
            len(exp1_buf), total_header_size + len(exp0_bytes),
        )

        uasset_bytes = bytes(pre_name) + name_map + import_bytes + bytes(exp0_entry) + bytes(exp1_entry)
        uexp_bytes = exp0_bytes + bytes(exp1_buf) + UASSET_MAGIC_BYTES
        return uasset_bytes, uexp_bytes

    def test_shape_unreal_text_render_preserves_br_lines_and_strips_bidi_marks(self):
        from arabic.shaper import shape_unreal_text_render

        res = shape_unreal_text_render("\u200e\u202bالباب<br>مغلق\u202c")
        self.assertNotIn("\u200e", res)
        self.assertNotIn("\u202b", res)
        self.assertNotIn("\u202c", res)
        self.assertIn("<br>", res)
        line1, line2 = res.split("<br>")
        # أول سطر يبقى "الباب" والثاني "مغلق" مشبّكين بـ Presentation Forms-B
        self.assertIn("\uFED0", line2)  # ـغـ
        self.assertIn("\uFEE3", line2)  # مـ
        self.assertIn("\uFE8E", line1)  # ـا

    def test_offline_distance_field_ufont_patch_roundtrip(self):
        from engines.unreal.offline_font_patcher import (
            parse_offline_ufont_pair,
            patch_offline_ufont_pair,
        )

        ua, ue = self._build_synthetic_offline_ufont()
        ttf_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "assets", "fonts", "IBMPlexSansArabic-Regular.ttf")
        )
        self.assertTrue(os.path.isfile(ttf_path))

        patched = patch_offline_ufont_pair(ua, ue, ttf_path)
        self.assertIsNotNone(patched)
        new_ua, new_ue = patched
        parsed = parse_offline_ufont_pair(new_ua, new_ue)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.is_remapped, 1)
        self.assertGreater(len(parsed.characters), 250)
        self.assertGreaterEqual(parsed.size_x, 1024)
        self.assertEqual(parsed.char_remap.get(0x200E), 0)
        self.assertIn(0xFEE3, parsed.char_remap)
        self.assertIn(0x0645, parsed.char_remap)

        # التحقق من وجود بكسلات SDF فعلية تتجاوز عتبة 128 للمحرف العربي المضاف
        ch_meem = parsed.characters[parsed.char_remap[0xFEE3]]
        glyph_pixels = [
            parsed.pixel_bytes[y * parsed.size_x + x]
            for y in range(ch_meem.start_v, ch_meem.start_v + ch_meem.v_size)
            for x in range(ch_meem.start_u, ch_meem.start_u + ch_meem.u_size)
        ]
        self.assertGreater(max(glyph_pixels), 135)

        if os.name == "nt":
            patched_gdi = patch_offline_ufont_pair(ua, ue, ttf_path, backend="gdi")
            self.assertIsNotNone(patched_gdi)
            gdi_ua, gdi_ue = patched_gdi
            parsed_gdi = parse_offline_ufont_pair(gdi_ua, gdi_ue)
            self.assertIsNotNone(parsed_gdi)
            self.assertEqual(parsed_gdi.is_remapped, 1)
            self.assertEqual(parsed_gdi.char_remap.get(0x200E), 0)
            self.assertIn(0xFEE3, parsed_gdi.char_remap)
            self.assertIn(0x0645, parsed_gdi.char_remap)
            gdi_meem = parsed_gdi.characters[parsed_gdi.char_remap[0xFEE3]]
            gdi_pixels = [
                parsed_gdi.pixel_bytes[y * parsed_gdi.size_x + x]
                for y in range(gdi_meem.start_v, gdi_meem.start_v + gdi_meem.v_size)
                for x in range(gdi_meem.start_u, gdi_meem.start_u + gdi_meem.u_size)
            ]
            self.assertGreater(max(gdi_pixels), 135)

        # التحقق من عدم تخطي AssetRegistryDataOffset عند وجوده قبل BulkDataStartOffset بـ 4 بايت
        from engines.unreal.offline_font_patcher import _append_uasset_names_for_offline_font
        parsed_orig = parse_offline_ufont_pair(ua, ue)
        self.assertIsNotNone(parsed_orig)
        summary = parsed_orig.parsed_summary
        test_ua = bytearray(ua)
        ar_off = summary["post_engine_off"]
        if parsed_orig.bulk_data_start_off is not None and ar_off <= parsed_orig.bulk_data_start_off - 4:
            probe_off = parsed_orig.bulk_data_start_off - 4
            orig_val = summary["total_header_size"] - 4
            struct.pack_into("<i", test_ua, probe_off, orig_val)
            updated_ua, _map, delta = _append_uasset_names_for_offline_font(
                bytes(test_ua),
                summary,
                ("UniqueProbeNameForOffsetCheck",),
                bulk_data_start_off=parsed_orig.bulk_data_start_off,
            )
            self.assertGreater(delta, 0)
            self.assertEqual(struct.unpack_from("<i", updated_ua, probe_off)[0], orig_val + delta)

    def test_datatable_text_render_vs_umg_classification_and_e2e_mod_pak(self):
        from engines.unreal.font_patcher import ue_fname_hashes
        from engines.unreal.offline_font_patcher import parse_offline_ufont_pair
        from engines.unreal.pak_parser import (
            UASSET_MAGIC,
            UASSET_MAGIC_BYTES,
            build_unreal_pak_blob,
            extract_pak_entry_by_path,
        )
        from engines.unreal.uasset_datatable import parse_datatable_uasset_pair
        from formats.locres_handler import write_fstring

        en_col = "English_11_1EBA76BD498DFBB69C373498648285CF"

        def build_dt_rows(fname, write_fstr):
            def str_tag(col, val):
                fs = write_fstr(val)
                return fname(col) + fname("StrProperty") + struct.pack("<ii", len(fs), 0) + b"\x00" + fs

            r1 = fname("SCREEN_locked") + str_tag(en_col, "LOCKED") + fname("None")
            r2 = fname("MEN_new") + str_tag(en_col, "NEW GAME") + fname("None")
            return struct.pack("<i", 2) + r1 + r2

        dt_ua, dt_ue = UnrealDataTableStrPropertyTests._build_synthetic_datatable_uasset_uexp(
            "/Game/Data/DT_Texts",
            "DT_Texts",
            [en_col, "SCREEN_locked", "MEN_new"],
            build_dt_rows,
        )

        def build_caller_uasset(pkg_path, marker_names):
            names = ["None", pkg_path] + marker_names
            name_map = b"".join(write_fstring(n) + struct.pack("<HH", *ue_fname_hashes(n)) for n in names)
            pre = bytearray()
            pre += struct.pack("<Iiiiii", UASSET_MAGIC, -7, 0, 518, 0, 0)
            pre += struct.pack("<i", 0) + write_fstring("None") + struct.pack("<I", 0x80000000)
            pre += struct.pack("<iiiiii", len(names), len(pre) + 8, 0, 0, 0, 0)
            return bytes(pre) + name_map + UASSET_MAGIC_BYTES

        bp_screen_ua = build_caller_uasset(
            "/Game/Blueprints/BP_Screen",
            ["TextRenderComponent", "SCREEN_locked"],
        )
        ui_menu_ua = build_caller_uasset(
            "/Game/UI/UI_MainMenu",
            ["WidgetBlueprintGeneratedClass", "UserWidget", "MEN_new"],
        )
        rdf_ua, rdf_ue = self._build_synthetic_offline_ufont()

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "ScreenGame.exe")
            UnrealEngineTests._build_pe_exe(exe_path, x64=True)
            paks_dir = os.path.join(tmp, "ScreenGame", "Content", "Paks")
            os.makedirs(paks_dir)
            base_pak = os.path.join(paks_dir, "ScreenGame-WindowsNoEditor.pak")
            with open(base_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "Engine/Content/EngineFonts/RobotoDistanceField.uasset": rdf_ua,
                            "Engine/Content/EngineFonts/RobotoDistanceField.uexp": rdf_ue,
                            "ScreenGame/Content/Data/DT_Texts.uasset": dt_ua,
                            "ScreenGame/Content/Data/DT_Texts.uexp": dt_ue,
                            "ScreenGame/Content/Blueprints/BP_Screen.uasset": bp_screen_ua,
                            "ScreenGame/Content/UI/UI_MainMenu.uasset": ui_menu_ua,
                        },
                        mount_point="../../../",
                        version=7,
                    )
                )

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("LOCKED", "مغلق")
                    .replace("NEW GAME", "لعبة جديدة")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            self.assertTrue(os.path.isfile(mod_pak))

            ext_dt_ua = extract_pak_entry_by_path(mod_pak, "ScreenGame/Content/Data/DT_Texts.uasset")
            ext_dt_ue = extract_pak_entry_by_path(mod_pak, "ScreenGame/Content/Data/DT_Texts.uexp")
            self.assertIsNotNone(ext_dt_ua)
            self.assertIsNotNone(ext_dt_ue)
            patched_dt = parse_datatable_uasset_pair(ext_dt_ua[2], ext_dt_ue[2], apply_filters=True)
            self.assertIsNotNone(patched_dt)
            vals = {f.row_name: f.value for f in patched_dt.fields}
            # TextRender row -> Presentation Forms-B بدون علامات BiDi
            self.assertNotIn("\u200e", vals["SCREEN_locked"])
            self.assertIn("\uFEE3", vals["SCREEN_locked"])
            # UMG row -> منطقية مع تثبيت BiDi لـ HarfBuzz
            self.assertEqual(vals["MEN_new"], "\u200e\u202bلعبة جديدة\u202c")

            ext_rdf_ua = extract_pak_entry_by_path(mod_pak, "Engine/Content/EngineFonts/RobotoDistanceField.uasset")
            ext_rdf_ue = extract_pak_entry_by_path(mod_pak, "Engine/Content/EngineFonts/RobotoDistanceField.uexp")
            self.assertIsNotNone(ext_rdf_ua)
            self.assertIsNotNone(ext_rdf_ue)
            reparsed_font = parse_offline_ufont_pair(ext_rdf_ua[2], ext_rdf_ue[2])
            self.assertIsNotNone(reparsed_font)
            self.assertEqual(reparsed_font.is_remapped, 1)
            self.assertIn(0xFEE3, reparsed_font.char_remap)

            _, warnings = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warnings, [])
            self.assertFalse(os.path.exists(mod_pak))


class BundledArabicFontsAndSwitcherTests(unittest.TestCase):
    @staticmethod
    def _extract_sfnt_tables_and_codepoints(ttf_bytes: bytes):
        num_tables = struct.unpack_from(">H", ttf_bytes, 4)[0]
        tables = {}
        for i in range(num_tables):
            off = 12 + i * 16
            tag = ttf_bytes[off : off + 4]
            t_off, t_len = struct.unpack_from(">II", ttf_bytes, off + 8)
            tables[tag] = (t_off, t_len)
        covered = set()
        cmap_off, _ = tables[b"cmap"]
        num_sub = struct.unpack_from(">H", ttf_bytes, cmap_off + 2)[0]
        for i in range(num_sub):
            pid, eid, rel_off = struct.unpack_from(">HHI", ttf_bytes, cmap_off + 4 + i * 8)
            if (pid, eid) not in ((3, 1), (3, 10), (0, 3), (0, 4)):
                continue
            sub_off = cmap_off + rel_off
            fmt = struct.unpack_from(">H", ttf_bytes, sub_off)[0]
            if fmt == 4:
                seg_count = struct.unpack_from(">H", ttf_bytes, sub_off + 6)[0] // 2
                ends_off = sub_off + 14
                starts_off = ends_off + seg_count * 2 + 2
                deltas_off = starts_off + seg_count * 2
                ranges_off = deltas_off + seg_count * 2
                for s_idx in range(seg_count):
                    end_c = struct.unpack_from(">H", ttf_bytes, ends_off + s_idx * 2)[0]
                    start_c = struct.unpack_from(">H", ttf_bytes, starts_off + s_idx * 2)[0]
                    delta = struct.unpack_from(">h", ttf_bytes, deltas_off + s_idx * 2)[0]
                    id_range_off = struct.unpack_from(">H", ttf_bytes, ranges_off + s_idx * 2)[0]
                    if start_c == 0xFFFF:
                        continue
                    for cp in range(start_c, end_c + 1):
                        if id_range_off == 0:
                            gid = (cp + delta) & 0xFFFF
                        else:
                            gptr = ranges_off + s_idx * 2 + id_range_off + 2 * (cp - start_c)
                            raw_g = struct.unpack_from(">H", ttf_bytes, gptr)[0]
                            gid = ((raw_g + delta) & 0xFFFF) if raw_g else 0
                        if gid != 0:
                            covered.add(cp)
            elif fmt == 12:
                n_groups = struct.unpack_from(">I", ttf_bytes, sub_off + 12)[0]
                for g_idx in range(n_groups):
                    sc, ec, sg = struct.unpack_from(">III", ttf_bytes, sub_off + 16 + g_idx * 12)
                    if ec - sc <= 4096:
                        for cp in range(sc, ec + 1):
                            covered.add(cp)
        return tables, covered

    def test_all_five_bundled_fonts_exist_valid_and_support_presentation_forms_b(self):
        from core.fonts import (
            DEFAULT_FONT_ID,
            list_available_arabic_fonts,
            resolve_arabic_font_path,
            resolve_arabic_font_weights,
        )

        fonts = list_available_arabic_fonts()
        ids = [f["id"] for f in fonts]
        self.assertEqual(
            ids,
            ["noto_kufi", "noto_sans", "vazirmatn", "amiri", "ibm_plex"],
        )
        self.assertEqual(DEFAULT_FONT_ID, "noto_kufi")
        self.assertEqual(
            os.path.basename(resolve_arabic_font_path() or ""),
            "NotoKufiArabic-Regular.ttf",
        )

        required_probes = (
            ord("A"), ord("a"), ord("0"),
            0x0627, 0x0628, 0x0644, 0x064A, 0x064B, 0x0651,
            0xFE8D, 0xFE8E, 0xFE8F, 0xFEB1, 0xFEDD, 0xFEE1, 0xFEFB, 0xFEFC,
        )
        for spec in fonts:
            resolved = resolve_arabic_font_path(spec["id"])
            self.assertEqual(resolved, spec["path"])
            with open(resolved, "rb") as f:
                data = f.read()
            tables, covered = self._extract_sfnt_tables_and_codepoints(data)
            self.assertNotIn(b"fvar", tables, spec["id"])
            for cp in required_probes:
                self.assertIn(cp, covered, f"{spec['id']} missing U+{cp:04X}")

        vaz_weights = resolve_arabic_font_weights("Vazirmatn-Regular.ttf", custom_font_path="vazirmatn")
        self.assertTrue((vaz_weights["bold"] or "").endswith("Vazirmatn-Bold.ttf"))
        self.assertTrue((vaz_weights["light"] or "").endswith("Vazirmatn-Light.ttf"))

        amiri_weights = resolve_arabic_font_weights("Amiri-Regular.ttf", custom_font_path="amiri")
        self.assertTrue((amiri_weights["bold"] or "").endswith("Amiri-Bold.ttf"))
        self.assertIsNone(amiri_weights["light"])

    def test_pipeline_and_gui_font_switcher_propagates_selected_font(self):
        import tkinter as tk
        from ui.gui import TranslatorGUI

        with tempfile.TemporaryDirectory() as tmp:
            www_dir = os.path.join(tmp, "www")
            data_dir = os.path.join(www_dir, "data")
            fonts_dir = os.path.join(www_dir, "fonts")
            os.makedirs(data_dir)
            os.makedirs(fonts_dir)
            with open(os.path.join(tmp, "Game.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(www_dir, "index.html"), "w", encoding="utf-8") as f:
                f.write("<html><body></body></html>")
            with open(os.path.join(fonts_dir, "gamefont.css"), "w", encoding="utf-8") as f:
                f.write("@font-face { font-family: GameFont; src: url('mplus-1m-regular.ttf'); }\n")
            with open(os.path.join(data_dir, "System.json"), "w", encoding="utf-8") as f:
                json.dump({"gameTitle": "Font Switch Quest", "terms": {"basic": ["Level", "LV"]}}, f)

            def fake_ep(ep, text, src, tgt):
                return "مهمة تبديل الخط" if "Font Switch" in text else text

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                font_path="vazirmatn",
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertTrue(os.path.isfile(os.path.join(fonts_dir, "Vazirmatn-Regular.ttf")))
            self.assertFalse(os.path.exists(os.path.join(fonts_dir, "NotoKufiArabic-Regular.ttf")))

            # التبديل لخط Amiri عبر update_font
            uf = pipe.update_font(tmp, font_path="amiri")
            self.assertTrue(uf.success, uf.errors)
            self.assertTrue(os.path.isfile(os.path.join(fonts_dir, "Amiri-Regular.ttf")))

            _, warns = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(warns, [])

            try:
                root = tk.Tk()
                root.withdraw()
            except tk.TclError as exc:
                self.skipTest(f"Tk unavailable: {exc}")
            try:
                app = TranslatorGUI(root=root, initial_game_dir=tmp)
                self.assertEqual(app.get_selected_font_path(), "noto_kufi")
                self.assertIn("Noto Kufi Arabic (الافتراضي)", list(app.font_combo["values"]))
                self.assertIn("Vazirmatn", list(app.font_combo["values"]))
                app.font_choice_var.set("Vazirmatn")
                app._on_font_combo_selected()
                self.assertEqual(app.get_selected_font_path(), "vazirmatn")
                self.assertEqual(app._get_pipeline().font_path, "vazirmatn")
                cmd = app._build_translate_worker_cmd(tmp)
                self.assertIn("--font", cmd)
                self.assertEqual(cmd[cmd.index("--font") + 1], "vazirmatn")
            finally:
                root.destroy()


class RenPySupportTests(unittest.TestCase):
    """اختبارات الدعم الحقيقي الكامل لمحرك Ren'Py (6.99–8.4+ / RPA / RPYC / RPY / RTL / Rollback)."""

    @staticmethod
    def _exec_renpy_hook_script(hook_text: str, env: dict, run_none: bool = False) -> None:
        """محاكاة تنفيذ كتل بايثون في Ren'Py بدقة (مع عزل النطاق في python hide)."""
        import re as _re

        hdr_re = _re.compile(
            r"^(?:init(?:\s+-?\d+)?\s+python(?:\s+hide)?|translate\s+(?:arabic|None)\s+python)\s*:$"
        )
        py_blocks = []
        cur_block = None
        cur_indent = None
        for raw_ln in hook_text.splitlines():
            stripped = raw_ln.strip()
            if hdr_re.match(stripped):
                if cur_block is not None:
                    py_blocks.append((cur_block[0], "\n".join(cur_block[1])))
                cur_block = (stripped, [])
                cur_indent = None
                continue
            if cur_block is not None:
                if stripped and not raw_ln.startswith((" ", "\t")):
                    py_blocks.append((cur_block[0], "\n".join(cur_block[1])))
                    cur_block = None
                else:
                    if stripped and cur_indent is None:
                        cur_indent = len(raw_ln) - len(raw_ln.lstrip(" "))
                    if cur_indent is not None and len(raw_ln) >= cur_indent:
                        cur_block[1].append(raw_ln[cur_indent:])
                    else:
                        cur_block[1].append("")
        if cur_block is not None:
            py_blocks.append((cur_block[0], "\n".join(cur_block[1])))

        for hdr, code in py_blocks:
            is_none_block = hdr == "translate None python:"
            if run_none and not is_none_block:
                continue
            if not run_none and is_none_block:
                continue
            compiled = compile(code, f"<renpy:{hdr}>", "exec")
            if hdr.endswith("hide:"):
                exec(compiled, env, {})
            else:
                exec(compiled, env)

    def test_renpy_detection_versions_and_registry(self) -> None:
        from engines.registry import detect_engine_adapter
        from engines.renpy.adapter import RenPyAdapter

        with tempfile.TemporaryDirectory() as tmp:
            # 1. Ren'Py 8.2+ (HarfBuzz + Python 3 + x64) + اختبار عدم وجود بقايا الوحدة القديمة
            g8 = os.path.join(tmp, "Game8")
            os.makedirs(os.path.join(g8, "game"))
            os.makedirs(os.path.join(g8, "renpy", "text"))
            os.makedirs(os.path.join(g8, "lib", "py3-windows-x86_64"))
            with open(os.path.join(g8, "Game8.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(g8, "renpy", "vc_version.py"), "w", encoding="utf-8") as f:
                f.write("version_tuple = (8, 2, 3, 24061702)\n")
            with open(os.path.join(g8, "game", "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Hello world!"\n')

            adapter, eng = detect_engine_adapter(g8)
            self.assertIsInstance(adapter, RenPyAdapter)
            self.assertEqual(eng.engine_name, "Ren'Py")
            self.assertTrue(eng.supported)
            self.assertFalse(eng.requires_arabic_shaping)
            self.assertEqual(eng.architecture, "x64")
            self.assertIn("8.2.3", eng.scripting_backend)
            self.assertIn("HarfBuzz RTL", eng.localization_systems)

            # تحديد مجلد game/ الفرعي مباشرة يجب أن يرجع الجذر الصحيح
            adapter_sub, eng_sub = detect_engine_adapter(os.path.join(g8, "game"))
            self.assertIsInstance(adapter_sub, RenPyAdapter)
            self.assertEqual(os.path.abspath(eng_sub.game_dir), os.path.abspath(g8))

            # 2. Ren'Py 7.4 (FriBidi + Python 2 + x86)
            g7 = os.path.join(tmp, "Game7")
            os.makedirs(os.path.join(g7, "game"))
            os.makedirs(os.path.join(g7, "renpy"))
            os.makedirs(os.path.join(g7, "lib", "py2-windows-i686"))
            with open(os.path.join(g7, "renpy", "__init__.py"), "w", encoding="utf-8") as f:
                f.write("version_tuple = (7, 4, 11, 2266)\n")
            with open(os.path.join(g7, "game", "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Old RenPy"\n')

            adapter7, eng7 = detect_engine_adapter(g7)
            self.assertIsInstance(adapter7, RenPyAdapter)
            self.assertTrue(eng7.supported)
            self.assertFalse(eng7.requires_arabic_shaping)
            self.assertEqual(eng7.architecture, "x86")
            self.assertIn("7.4.11", eng7.scripting_backend)
            self.assertIn("FriBidi RTL", eng7.localization_systems)

    def test_rpa_v2_and_v3_with_prefix_parsing_without_modifying_archive(self) -> None:
        import pickle
        import zlib
        from core.backup import compute_sha256
        from engines.renpy.rpa_parser import (
            build_rpa_v2_bytes,
            build_rpa_v3_bytes,
            parse_rpa_index,
            read_rpa_member,
        )

        with tempfile.TemporaryDirectory() as tmp:
            p2 = os.path.join(tmp, "legacy.rpa")
            raw_v2 = build_rpa_v2_bytes({"script.rpy": b'label start:\n    "From v2"\n'})
            with open(p2, "wb") as f:
                f.write(raw_v2)
            arc2 = parse_rpa_index(p2)
            self.assertIsNotNone(arc2)
            assert arc2 is not None
            self.assertEqual(arc2.version, "RPA-2.0")
            self.assertEqual(
                read_rpa_member(p2, arc2, "script.rpy"),
                b'label start:\n    "From v2"\n',
            )

            p3 = os.path.join(tmp, "archive.rpa")
            payload = b"RENPY RPC2" + b"\x00" * 24 + b"hello_rpyc_payload"
            raw_v3 = build_rpa_v3_bytes(
                {"sub/script.rpyc": payload, "fonts/Game.ttf": b"TTFDATA"},
                key=0xCAFEBABE,
                prefix_len=6,
            )
            with open(p3, "wb") as f:
                f.write(raw_v3)
            sha_before = compute_sha256(p3)

            arc3 = parse_rpa_index(p3)
            self.assertIsNotNone(arc3)
            assert arc3 is not None
            self.assertEqual(arc3.version, "RPA-3.0")
            self.assertEqual(read_rpa_member(p3, arc3, "sub/script.rpyc"), payload)
            self.assertEqual(read_rpa_member(p3, arc3, "fonts/Game.ttf"), b"TTFDATA")
            self.assertEqual(compute_sha256(p3), sha_before)

            # التحقق من رفض فهارس pickle الخبيثة في RPA بدون تنفيذها
            marker = os.path.join(tmp, "pwned_rpa.txt")

            class EvilRpa:
                def __reduce__(self):
                    return (os.system, (f"echo pwned > {marker}",))

            evil_idx = zlib.compress(pickle.dumps(EvilRpa(), protocol=2))
            bad_rpa = os.path.join(tmp, "evil.rpa")
            hdr = f"RPA-3.0 {34:016x} {0:08x}\n".encode("ascii")
            with open(bad_rpa, "wb") as f:
                f.write(hdr + evil_idx)
            self.assertIsNone(parse_rpa_index(bad_rpa))
            self.assertFalse(os.path.exists(marker))

    def test_rpyc_inert_ast_extraction_and_malicious_pickle_rejection(self) -> None:
        import pickle
        import struct
        import zlib
        from engines.renpy.rpyc_parser import (
            RpycAstNode,
            build_rpyc_v2_bytes,
            extract_rpyc_entries,
        )

        say_node = RpycAstNode(
            "renpy.ast",
            "Say",
            {
                "who": "e",
                "what": "Welcome to the academy!",
                "identifier": "start_11223344",
                "linenumber": 10,
            },
        )
        tl_node = RpycAstNode(
            "renpy.ast",
            "Translate",
            {
                "identifier": "start_55667788",
                "alternate": "start_alt_01",
                "language": None,
                "block": [
                    RpycAstNode(
                        "renpy.ast",
                        "Say",
                        {"who": '"Guard"', "what": "Halt, traveler!", "linenumber": 14},
                    )
                ],
            },
        )
        menu_node = RpycAstNode(
            "renpy.ast",
            "Menu",
            {
                "linenumber": 20,
                "items": [
                    ("Where will you go?", "True", None),
                    ("Enter the castle", "True", [
                        RpycAstNode("renpy.ast", "Say", {"who": None, "what": "The gates creak open.", "linenumber": 24})
                    ]),
                ],
            },
        )
        screen_node = RpycAstNode(
            "renpy.sl2.slast",
            "SLScreen",
            {
                "name": "main_menu",
                "children": [
                    RpycAstNode(
                        "renpy.sl2.slast",
                        "SLDisplayable",
                        {
                            "name": "textbutton",
                            "positional": ['"Start Game"'],
                            "keyword": [("tooltip", '"Begin your adventure"'), ("action", 'Notify("Starting...")')],
                            "linenumber": 30,
                        },
                    )
                ],
            },
        )
        define_node = RpycAstNode(
            "renpy.ast",
            "Define",
            {
                "varname": "e",
                "store": "store",
                "code": RpycAstNode("renpy.ast", "PyCode", {"source": 'Character("Eileen", color="#fff")'}),
                "linenumber": 35,
            },
        )
        python_node = RpycAstNode(
            "renpy.ast",
            "Python",
            {
                "code": RpycAstNode(
                    "renpy.ast",
                    "PyCode",
                    {
                        "source": (
                            'label_txt = __("Save Slot")\n'
                            'para = _p("""First line\n    second line.\n\nNew paragraph.""")\n'
                            'Confirm("Overwrite save?")\n'
                        )
                    },
                ),
                "linenumber": 40,
            },
        )
        tl_str_node = RpycAstNode(
            "renpy.ast",
            "TranslateString",
            {"language": "english", "old": "開始", "new": "Start", "linenumber": 50},
        )

        blob = build_rpyc_v2_bytes(
            [say_node, tl_node, menu_node, screen_node, define_node, python_node, tl_str_node]
        )
        entries = extract_rpyc_entries(blob, "script.rpyc")
        by_text = {e.text: e for e in entries}

        self.assertIn("Welcome to the academy!", by_text)
        self.assertEqual(by_text["Welcome to the academy!"].identifier, "start_11223344")
        self.assertIn("Halt, traveler!", by_text)
        self.assertEqual(by_text["Halt, traveler!"].identifier, "start_55667788")
        self.assertEqual(by_text["Halt, traveler!"].alternate, "start_alt_01")
        self.assertIn("Guard", by_text)
        self.assertEqual(by_text["Guard"].kind, "character_name")
        self.assertIn("Where will you go?", by_text)
        self.assertEqual(by_text["Where will you go?"].kind, "menu_caption")
        self.assertIn("Enter the castle", by_text)
        self.assertEqual(by_text["Enter the castle"].kind, "menu_choice")
        self.assertIn("The gates creak open.", by_text)
        self.assertIn("Start Game", by_text)
        self.assertIn("Begin your adventure", by_text)
        self.assertIn("Starting...", by_text)
        self.assertIn("Eileen", by_text)
        self.assertEqual(by_text["Eileen"].kind, "character_name")
        self.assertIn("Save Slot", by_text)
        self.assertIn("First line second line.\n\nNew paragraph.", by_text)
        self.assertIn("Overwrite save?", by_text)
        self.assertIn("Start", by_text)
        self.assertEqual(by_text["Start"].old_key, "開始")

        # 1b. التحقق من أولوية الشريحة 2 (Slot 2) واستخراج PyCode._raw_state من .rpyc الحقيقي
        import struct as _st
        import zlib as _zl
        import pickle as _pk
        slot1_raw = _zl.compress(_pk.dumps(({"version": 5003000}, [
            RpycAstNode("renpy.ast", "Say", {"who": None, "what": "Slot1 raw line", "linenumber": 1})
        ]), protocol=2)) if False else None
        slot1_bytes = build_rpyc_v2_bytes([
            RpycAstNode("renpy.ast", "Say", {"who": None, "what": "Slot1 raw line", "linenumber": 1})
        ])
        # استخدام الشريحة 1 كشريحة خام والشريحة 2 كشريحة مترجمة بمعرّفات + PyCode بـ _raw_state
        from engines.renpy.rpyc_parser import extract_rpyc_slots
        s1_payload = extract_rpyc_slots(slot1_bytes)[1]
        s2_buf = bytearray(b"\x80\x02")
        from engines.renpy.rpyc_parser import _encode_rpyc_pickle_value
        _encode_rpyc_pickle_value(({"version": 5003000}, [
            RpycAstNode("renpy.ast", "Translate", {
                "identifier": "real_slot2_id",
                "language": None,
                "block": [RpycAstNode("renpy.ast", "Say", {"who": "Viola", "what": "Slot2 translated ID line", "linenumber": 2})],
            }),
            RpycAstNode("renpy.ast", "Define", {
                "varname": "Viola",
                "store": "store",
                "code": RpycAstNode("renpy.ast", "PyCode", {"_raw_state": (1, "Character('Viola', color='#fff')", ("game/script.rpy", 6, "", 1), "eval")}),
            }),
        ]), s2_buf)
        s2_buf.append(ord("."))
        s2_payload = _zl.compress(bytes(s2_buf))
        pos1 = 10 + 36
        pos2 = pos1 + len(s1_payload)
        dual_slot_rpyc = (
            b"RENPY RPC2"
            + _st.pack("<III", 1, pos1, len(s1_payload))
            + _st.pack("<III", 2, pos2, len(s2_payload))
            + _st.pack("<III", 0, 0, 0)
            + s1_payload
            + s2_payload
        )
        dual_entries = extract_rpyc_entries(dual_slot_rpyc, "dual.rpyc")
        dual_by_text = {e.text: e for e in dual_entries}
        self.assertIn("Slot2 translated ID line", dual_by_text)
        self.assertEqual(dual_by_text["Slot2 translated ID line"].identifier, "real_slot2_id")
        self.assertIn("Viola", dual_by_text)
        self.assertEqual(dual_by_text["Viola"].kind, "character_name")

        # التحقق الأمني: رفض pickle خبيث يستدعي os.system
        with tempfile.TemporaryDirectory() as tmp:
            marker = os.path.join(tmp, "pwned_rpyc.txt")

            class EvilAst:
                def __reduce__(self):
                    return (os.system, (f"echo pwned > {marker}",))

            evil_comp = zlib.compress(pickle.dumps((None, [EvilAst()]), protocol=2))
            evil_rpyc = (
                b"RENPY RPC2"
                + struct.pack("<III", 1, 34, len(evil_comp))
                + struct.pack("<III", 0, 0, 0)
                + evil_comp
            )
            with self.assertRaises(pickle.UnpicklingError):
                extract_rpyc_entries(evil_rpyc, "evil.rpyc")
            self.assertFalse(os.path.exists(marker))

    def test_rpy_source_parser_contexts_and_skips(self) -> None:
        from engines.renpy.rpy_parser import extract_rpy_entries

        rpy_src = '''
define e = Character("Eileen", color="#c8ffc8")
define config.name = "Starlight Novel"

style my_text:
    font "fonts/SomeFont.ttf"
    color "#ffffff"

image bg room = "images/room.png"

label start:
    scene bg room
    e happy "Hello [player_name], welcome!" id start_abc01
    extend " Let's begin."
    "Narrator line with\\nescaped newline."
    """Multi-line
triple-quoted text."""
    menu:
        "Choose a path."
        "Go left" if has_key:
            e "Left looks safe."
        "Go right":
            "Right is dark."

screen hud():
    textbutton "Open Bag" tooltip "Check your items" action Notify("Bag opened")

init python:
    status = _("Ready for battle")

translate russian start_abc01:
    e "Привет!"
'''
        entries = extract_rpy_entries(rpy_src, "script.rpy")
        texts = {e.text for e in entries}
        by_text = {e.text: e for e in entries}

        self.assertIn("Eileen", texts)
        self.assertEqual(by_text["Eileen"].kind, "character_name")
        self.assertIn("Starlight Novel", texts)
        self.assertIn("Hello [player_name], welcome!", texts)
        self.assertEqual(by_text["Hello [player_name], welcome!"].identifier, "start_abc01")
        self.assertIn(" Let's begin.", texts)
        self.assertIn("Narrator line with\nescaped newline.", texts)
        self.assertIn("Multi-line\ntriple-quoted text.", texts)
        self.assertIn("Choose a path.", texts)
        self.assertEqual(by_text["Choose a path."].kind, "menu_caption")
        self.assertIn("Go left", texts)
        self.assertEqual(by_text["Go left"].kind, "menu_choice")
        self.assertIn("Left looks safe.", texts)
        self.assertIn("Right is dark.", texts)
        self.assertIn("Open Bag", texts)
        self.assertIn("Check your items", texts)
        self.assertIn("Bag opened", texts)
        self.assertIn("Ready for battle", texts)

        # عدم التقاط الأنماط والصور والترجمات الروسية الشقيقة في مجموعة الأساس
        self.assertNotIn("fonts/SomeFont.ttf", texts)
        self.assertNotIn("#ffffff", texts)
        self.assertNotIn("images/room.png", texts)
        base_only = {e.text for e in entries if not e.language}
        self.assertNotIn("Привет!", base_only)

    def test_non_english_base_with_tl_english_selection(self) -> None:
        from engines.renpy.scanner import collect_renpy_sources

        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            tl_en_dir = os.path.join(game_dir, "tl", "english")
            os.makedirs(os.path.join(tmp, "renpy"))
            os.makedirs(tl_en_dir)
            with open(os.path.join(game_dir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "こんにちは世界"\n    "今日もいい天気ですね"\n')
            with open(os.path.join(tl_en_dir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write(
                    'translate english start_jp001:\n'
                    '    "Hello world"\n\n'
                    'translate english strings:\n'
                    '    old "開始"\n'
                    '    new "Start"\n'
                )

            coll = collect_renpy_sources(tmp)
            self.assertTrue(coll.used_tl_english)
            tl_grp = next((g for g in coll.groups if g.group_id == "tl_english"), None)
            self.assertIsNotNone(tl_grp)
            assert tl_grp is not None
            by_text = {e.text: e for e in tl_grp.entries}
            self.assertEqual(by_text["Hello world"].identifier, "start_jp001")
            self.assertEqual(by_text["Start"].old_key, "開始")

    def test_renpy_placeholder_protection_and_no_regression(self) -> None:
        from arabic.protector import mask_line, unmask_line, verify_placeholders
        from engines.renpy.scanner import RENPY_PLACEHOLDER_RE

        src = (
            "Hello [player_name] ([mc.name!u]), score [score:0=5], item [items[0]], "
            "[[escaped]], {{braces}}, {#disambig}, {color=#ff0000}gold{/color} {w=0.5} %(rank)s {}"
        )
        m = mask_line(src, extra_re=RENPY_PLACEHOLDER_RE)
        self.assertEqual(
            m.placeholders,
            [
                "[player_name]",
                "[mc.name!u]",
                "[score:0=5]",
                "[items[0]]",
                "[[",
                "{{",
                "}}",
                "{#disambig}",
                "{color=#ff0000}",
                "{/color}",
                "{w=0.5}",
                "%(rank)s",
                "{}",
            ],
        )
        fake_trans = (
            "مرحباً [[[0]]] ([[[1]]]), النقاط [[[2]]], العنصر [[[3]]], "
            "[[[4]]]مهرب], [[[5]]]أقواس[[[6]]], [[[7]]], [[[8]]]ذهب[[[9]]] [[[10]]] [[[11]]] [[[12]]]"
        )
        unmasked, repairs = unmask_line(fake_trans, m.placeholders, m.lead_ws, m.trail_ws)
        self.assertEqual(repairs, 0)
        self.assertEqual(verify_placeholders(m.placeholders, unmasked), [])

        # التحقق من عدم التقاط [Press E] كمتغير ومن عدم تراجع [1] في المحركات الأخرى
        press_m = mask_line("Press [Press E] to continue", extra_re=RENPY_PLACEHOLDER_RE)
        self.assertEqual(press_m.placeholders, [])
        std_m = mask_line("[1] Hello {name}")
        self.assertEqual(std_m.placeholders, ["{name}"])

    def test_renpy_full_pipeline_mock_runtime_update_font_and_rollback(self) -> None:
        from types import SimpleNamespace
        from core.backup import compute_sha256
        from engines.renpy.rpa_parser import build_rpa_v3_bytes
        from engines.renpy.rpyc_parser import RpycAstNode, build_rpyc_v2_bytes

        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            fonts_dir = os.path.join(game_dir, "fonts")
            os.makedirs(os.path.join(tmp, "renpy", "text"))
            os.makedirs(os.path.join(tmp, "lib", "py3-windows-x86_64"))
            os.makedirs(fonts_dir)

            with open(os.path.join(tmp, "MyVN.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(tmp, "renpy", "vc_version.py"), "w", encoding="utf-8") as f:
                f.write("version_tuple = (8, 2, 1, 24030407)\n")

            # أرشيف RPA يحتوي على .rpyc + خط اللعبة الأصلي
            rpyc_bytes = build_rpyc_v2_bytes(
                [
                    RpycAstNode(
                        "renpy.ast",
                        "TranslateSay",
                        {
                            "who": "e",
                            "what": "Welcome to the city!",
                            "identifier": "start_city_01",
                            "linenumber": 12,
                        },
                    ),
                    RpycAstNode(
                        "renpy.ast",
                        "Translate",
                        {
                            "identifier": "start_legacy_02",
                            "language": None,
                            "block": [
                                RpycAstNode(
                                    "renpy.ast",
                                    "Say",
                                    {"who": None, "what": "The rain falls softly.", "linenumber": 16},
                                )
                            ],
                        },
                    ),
                ]
            )
            rpa_path = os.path.join(game_dir, "scripts.rpa")
            with open(rpa_path, "wb") as f:
                f.write(
                    build_rpa_v3_bytes(
                        {
                            "story.rpyc": rpyc_bytes,
                            "fonts/DejaVuSans.ttf": b"FAKE_TTF",
                        }
                    )
                )
            rpa_sha_before = compute_sha256(rpa_path)

            # سكربت حر إضافي في game/
            loose_rpy = os.path.join(game_dir, "script.rpy")
            with open(loose_rpy, "w", encoding="utf-8") as f:
                f.write(
                    'define e = Character("Eileen")\n\n'
                    'label start:\n'
                    '    e "Hello [player_name]!"\n'
                    '    menu:\n'
                    '        "Ask about the map":\n'
                    '            e "Here it is."\n'
                )
            loose_sha_before = compute_sha256(loose_rpy)

            trans_dict = {
                "Welcome to the city!": "مرحباً بك في المدينة!",
                "The rain falls softly.": "المطر يتساقط بهدوء.",
                "Eileen": "إيلين",
                "Hello [[[0]]]!": "مرحباً [[[0]]]!",
                "Ask about the map": "اسأل عن الخريطة",
                "Here it is.": "تفضل ها هي.",
            }

            def fake_ep(text, ep, src, tgt):
                lines = text.split("\n")
                return "\n".join(trans_dict.get(ln, f"ع:{ln}") for ln in lines)

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep),
                use_glossary=False,
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.engine_name, "Ren'Py")
            self.assertFalse(rep.engine.requires_arabic_shaping)

            # الأرشيف والسكربت الأصليان لم يتغيرا بايتاً واحداً
            self.assertEqual(compute_sha256(rpa_path), rpa_sha_before)
            self.assertEqual(compute_sha256(loose_rpy), loose_sha_before)

            tl_dir = os.path.join(game_dir, "tl", "arabic")
            data_json = os.path.join(tl_dir, "zz_arabic_data.json")
            strings_rpy = os.path.join(tl_dir, "zz_arabic_strings.rpy")
            hook_rpy = os.path.join(game_dir, "zz_arabic_translator.rpy")
            font_out = os.path.join(tl_dir, "fonts", "NotoKufiArabic-Regular.ttf")

            self.assertTrue(os.path.isfile(data_json))
            self.assertTrue(os.path.isfile(strings_rpy))
            self.assertTrue(os.path.isfile(hook_rpy))
            self.assertTrue(os.path.isfile(font_out))

            # التأكد من حفظ العربية منطقياً بدون Presentation Forms-B
            with open(data_json, "r", encoding="utf-8") as f:
                ar_data = json.load(f)
            self.assertEqual(ar_data["by_id"]["start_city_01"], "مرحباً بك في المدينة!")
            self.assertEqual(ar_data["by_id"]["start_legacy_02"], "المطر يتساقط بهدوء.")
            self.assertEqual(ar_data["by_source"]["Hello [player_name]!"], "مرحباً [player_name]!")
            self.assertEqual(ar_data["character_names"]["Eileen"], "إيلين")
            self.assertFalse(any(0xFE70 <= ord(ch) <= 0xFEFF for ch in ar_data["by_id"]["start_city_01"]))

            with open(strings_rpy, "r", encoding="utf-8") as f:
                strings_content = f.read()
            self.assertIn("translate arabic strings:", strings_content)
            self.assertIn('old "Ask about the map"', strings_content)
            self.assertIn('new "اسأل عن الخريطة"', strings_content)

            # تنفيذ كود game/zz_arabic_translator.rpy فعلياً ضد محاكاة بيئة Ren'Py
            with open(hook_rpy, "r", encoding="utf-8") as f:
                hook_text = f.read()

            executed_log = []

            class MockSay:
                def __init__(self, what, identifier=None, alternate=None):
                    self.what = what
                    self.identifier = identifier
                    self.alternate = alternate

                def execute(self):
                    executed_log.append(("say", self.what))

            class MockTranslateSay(MockSay):
                pass

            class MockTranslate:
                def __init__(self, identifier, inner):
                    self.identifier = identifier
                    self.alternate = None
                    self.inner = inner

                def execute(self):
                    self.inner.execute()

            class MockADVCharacter:
                def __call__(self, what, *args, **kwargs):
                    executed_log.append(("char_call", what))

                def do_display(self, who, what, *args, **kwargs):
                    executed_log.append(("do_display", who, what))

            prefs = SimpleNamespace(language=None)
            mock_config = SimpleNamespace(
                rtl=False,
                gamedir=game_dir,
                font_replacement_map={},
                replace_text=None,
                default_language=None,
                language=None,
            )
            mock_gui = SimpleNamespace(text_font="fonts/DejaVuSans.ttf", name_text_font="fonts/DejaVuSans.ttf")
            mock_style = SimpleNamespace(
                default=SimpleNamespace(font="fonts/DejaVuSans.ttf", shaper="freetype", reading_order="ltr"),
                say_dialogue=SimpleNamespace(font="fonts/DejaVuSans.ttf", text_align=0.0),
                nvl_dialogue=SimpleNamespace(font="fonts/DejaVuSans.ttf", text_align=0.0),
                history_text=SimpleNamespace(font="fonts/DejaVuSans.ttf", text_align=0.0),
            )
            mock_persistent = SimpleNamespace()
            mock_renpy = SimpleNamespace(
                ast=SimpleNamespace(Say=MockSay, TranslateSay=MockTranslateSay, Translate=MockTranslate),
                character=SimpleNamespace(ADVCharacter=MockADVCharacter),
                exports=SimpleNamespace(
                    say=lambda who, what: executed_log.append(("exports_say", who, what)),
                    display_menu=lambda items: executed_log.append(("menu", items)),
                    notify=lambda msg: executed_log.append(("notify", msg)),
                ),
                game=SimpleNamespace(preferences=prefs),
                change_language=lambda lang: setattr(prefs, "language", lang),
                file=lambda rel: open(os.path.join(game_dir, rel), "rb"),
            )

            import sys as _sys

            env = {
                "config": mock_config,
                "gui": mock_gui,
                "style": mock_style,
                "renpy": mock_renpy,
                "_preferences": prefs,
                "persistent": mock_persistent,
            }
            _sys.modules.pop("_lingoforge_renpy_ar_rt", None)
            try:
                self._exec_renpy_hook_script(hook_text, env, run_none=False)

                # 1. التحقق من تفعيل اللغة العربية تلقائياً وإعداد RTL والخطوط
                self.assertEqual(prefs.language, "arabic")
                self.assertTrue(mock_config.rtl)
                self.assertEqual(mock_gui.text_font, "tl/arabic/fonts/NotoKufiArabic-Regular.ttf")
                self.assertEqual(mock_style.default.font, "tl/arabic/fonts/NotoKufiArabic-Regular.ttf")
                self.assertEqual(mock_style.default.shaper, "harfbuzz")
                self.assertEqual(mock_style.say_dialogue.text_align, 1.0)
                self.assertIn(("fonts/DejaVuSans.ttf", False, False), mock_config.font_replacement_map)

                # 2. التحقق من TranslateSay (by_id) و Translate->Say (المكدس) و by_source واستعادة self.what
                s1 = MockTranslateSay("Welcome to the city!", identifier="start_city_01")
                s1.execute()
                self.assertEqual(executed_log[-1], ("say", "مرحباً بك في المدينة!"))
                self.assertEqual(s1.what, "Welcome to the city!")

                inner_s2 = MockSay("The rain falls softly.")
                tl_s2 = MockTranslate("start_legacy_02", inner_s2)
                tl_s2.execute()
                self.assertEqual(executed_log[-1], ("say", "المطر يتساقط بهدوء."))
                self.assertEqual(inner_s2.what, "The rain falls softly.")

                s3 = MockSay("Hello [player_name]!")
                s3.execute()
                self.assertEqual(executed_log[-1], ("say", "مرحباً [player_name]!"))

                ch = MockADVCharacter()
                ch("Here it is.")
                self.assertEqual(executed_log[-1], ("char_call", "تفضل ها هي."))
                ch.do_display("Eileen", "Here it is.")
                self.assertEqual(executed_log[-1], ("do_display", "إيلين", "تفضل ها هي."))

                # 3. التبديل للإنجليزية (translate None python:) يجب أن يعيد الحالة الأصلية
                prefs.language = None
                self._exec_renpy_hook_script(hook_text, env, run_none=True)
                self.assertFalse(mock_config.rtl)
                self.assertEqual(mock_gui.text_font, "fonts/DejaVuSans.ttf")
                s1.execute()
                self.assertEqual(executed_log[-1], ("say", "Welcome to the city!"))
            finally:
                _sys.modules.pop("_lingoforge_renpy_ar_rt", None)

            # 4. تحديث الخط العربي عبر update_font بدون لمس ملفات الترجمة
            data_sha = compute_sha256(data_json)
            strings_sha = compute_sha256(strings_rpy)
            uf = pipe.update_font(tmp, font_path="amiri")
            self.assertTrue(uf.success, uf.errors)
            self.assertTrue(os.path.isfile(os.path.join(tl_dir, "fonts", "Amiri-Regular.ttf")))
            self.assertEqual(compute_sha256(data_json), data_sha)
            self.assertEqual(compute_sha256(strings_rpy), strings_sha)

            # 5. محاكاة ملفات .rpyc المولّدة وقت التشغيل ثم التحقق من Rollback النظيف الكامل
            compiled_hook = os.path.join(game_dir, "zz_arabic_translator.rpyc")
            compiled_strings = os.path.join(tl_dir, "zz_arabic_strings.rpyc")
            with open(compiled_hook, "wb") as f:
                f.write(b"COMPILED_HOOK")
            with open(compiled_strings, "wb") as f:
                f.write(b"COMPILED_STRINGS")

            _, rb_warns = AutoTranslatorPipeline.rollback(tmp)
            self.assertEqual(rb_warns, [])
            self.assertFalse(os.path.exists(hook_rpy))
            self.assertFalse(os.path.exists(compiled_hook))
            self.assertFalse(os.path.exists(strings_rpy))
            self.assertFalse(os.path.exists(compiled_strings))
            self.assertFalse(os.path.exists(data_json))
            self.assertFalse(os.path.exists(font_out))
            self.assertFalse(os.path.exists(os.path.join(tl_dir, "fonts", "Amiri-Regular.ttf")))
            self.assertEqual(compute_sha256(rpa_path), rpa_sha_before)
            self.assertEqual(compute_sha256(loose_rpy), loose_sha_before)

    def test_renpy_runtime_real_exports_aliasing_and_glossary_confirmations(self) -> None:
        """محاكاة مطابقة للواقع: store.renpy = renpy.exports فقط، وتنفيذ متسلسل لـ Translate ثم Say، وتصغير quick_button، والقاموس."""
        import sys
        from types import ModuleType, SimpleNamespace
        from translators.glossary import GamingGlossary
        from core.pipeline import AutoTranslatorPipeline
        from engines.renpy.injector import RenPyInjector
        from formats.renpy_handler import clear_renpy_staging
        from core.backup import atomic_write_text

        # 1. التحقق من القاموس المدمج لعبارات Ren'Py ورسائل التأكيد والتفضيلات
        glossary = GamingGlossary.load(use_default=True, use_global=False, use_game_glossary=False)
        for src, expected in (
            ("Q. Save", "حفظ سريع"),
            ("Q.Load", "تحميل سريع"),
            ("Preferences", "الإعدادات"),
            ("Left", "اليسار"),
            ("Right", "اليمين"),
            ("Disable", "تعطيل"),
            ("Unseen Text", "غير المقروء"),
            ("Sound Volume", "مستوى المؤثرات"),
            ("Are you sure you want to quit?", "هل أنت متأكد أنك تريد الخروج؟"),
            ("Are you sure you want to return to the main menu?", "هل أنت متأكد أنك تريد العودة إلى القائمة الرئيسية؟"),
            ("This will lose unsaved progress.", "سيؤدي هذا إلى فقدان التقدم غير المحفوظ."),
        ):
            self.assertEqual(glossary.match_exact_ui(src), expected)

        # 1b. التحقق من كشف خطوط CJK عبر جدول cmap واستثنائها مع إبقاء الخطوط اللاتينية
        import struct as _st
        from engines.renpy.injector import _font_bytes_have_cjk

        def _make_fake_sfnt(start_cp: int, end_cp: int) -> bytes:
            subtable = _st.pack(">HHHHHHH", 4, 20, 0, 4, 4, 1, 0) + _st.pack(
                ">HHHHHHHH", end_cp, 0xFFFF, 0, start_cp, 0xFFFF, 0, 0, 0,
            )
            # تعديل أطوال subtable ووضع end_off/start_off بدقة: format=4, len=30, lang=0, segCountX2=4, searchRange=4, entrySelector=1, rangeShift=0
            sub = _st.pack(">HHHHHHH", 4, 30, 0, 4, 4, 1, 0) + _st.pack(
                ">HH", end_cp, 0xFFFF
            ) + _st.pack(">H", 0) + _st.pack(">HH", start_cp, 0xFFFF) + _st.pack(">HH", 0, 0) + _st.pack(">HH", 0, 0)
            cmap = _st.pack(">HH", 0, 1) + _st.pack(">HHI", 3, 1, 12) + sub
            header = _st.pack(">IHHHH", 0x00010000, 1, 16, 0, 0)
            rec = _st.pack(">4sIII", b"cmap", 0, 12 + 16, len(cmap))
            return header + rec + cmap

        self.assertTrue(_font_bytes_have_cjk(_make_fake_sfnt(0x4E00, 0x4EFF)))
        self.assertFalse(_font_bytes_have_cjk(_make_fake_sfnt(0x0020, 0x00FF)))

        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            os.makedirs(os.path.join(tmp, "renpy"))
            os.makedirs(os.path.join(game_dir, "fonts"))
            with open(os.path.join(game_dir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Hi"\n')
            with open(os.path.join(game_dir, "fonts", "LatinFont.ttf"), "wb") as f:
                f.write(_make_fake_sfnt(0x0020, 0x00FF))
            with open(os.path.join(game_dir, "fonts", "CustomAsian.ttf"), "wb") as f:
                f.write(_make_fake_sfnt(0x4E00, 0x4EFF))

            kept_fonts = RenPyInjector._collect_game_font_paths(tmp)
            self.assertIn("fonts/LatinFont.ttf", kept_fonts)
            self.assertNotIn("fonts/CustomAsian.ttf", kept_fonts)

            clear_renpy_staging(tmp)
            staging_file = os.path.join(tmp, ".arabic_translator", "renpy_staging", "translations.json")
            atomic_write_text(
                staging_file,
                json.dumps(
                    {
                        "by_id": {"id_linked_01": "مرحباً من الشريحة الثانية!"},
                        "by_source": {"Dynamic speech": "حديث ديناميكي"},
                        "strings": {"Q. Save": "حفظ سريع", "Q. Load": "تحميل سريع"},
                        "character_names": {"Viola": "فيولا"},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            eng = EngineInfo(engine_name="Ren'Py", supported=True, game_dir=tmp, requires_arabic_shaping=False)
            res = RenPyInjector().inject(eng)
            self.assertTrue(res.success, res.message)
            hook_rpy = os.path.join(game_dir, "zz_arabic_translator.rpy")
            with open(hook_rpy, "r", encoding="utf-8") as f:
                hook_text = f.read()

            # بناء وحدات sys.modules حقيقية بحيث store.renpy == renpy.exports فقط (بدون .ast أو .character أو .game!)
            executed_log = []
            prefs = SimpleNamespace(language=None)
            ctx_obj = SimpleNamespace(translate_identifier=None, alternate_translate_identifier=None)

            class RealSay:
                def __init__(self, what, identifier=None, alternate=None):
                    self.what = what
                    self.identifier = identifier
                    self.alternate = alternate

                def execute(self):
                    executed_log.append(("say", self.what))

            class RealTranslate:
                def __init__(self, identifier, alternate=None):
                    self.identifier = identifier
                    self.alternate = alternate

                def execute(self):
                    # في Ren'Py الحقيقي: Translate.execute ينفّذ ثم يعود قبل أن ينفّذ Say.execute!
                    ctx_obj.translate_identifier = self.identifier
                    ctx_obj.alternate_translate_identifier = self.alternate

            class RealEndTranslate:
                def execute(self):
                    ctx_obj.translate_identifier = None
                    ctx_obj.alternate_translate_identifier = None

            class RealADVCharacter:
                def __init__(self, name):
                    self.name = name

                def __call__(self, what, *args, **kwargs):
                    self.do_display(self.name, what)

                def do_display(self, who, what, *args, **kwargs):
                    # المحاكاة الحقيقية: self.name يبقى غير معدّل أثناء التفاعل والحفظ
                    executed_log.append(("do_display", self.name, who, what))

            received_rtl_paragraphs = []

            class RealLayout:
                def rtl_paragraph(self, p):
                    for _ts, s in p:
                        if isinstance(s, bytes):
                            raise TypeError("Argument 's' has incorrect type (expected unicode, got str)")
                    received_rtl_paragraphs.append(list(p))
                    return p, True

            text_mod = ModuleType("renpy.text.text")
            text_mod.Layout = RealLayout

            ast_mod = ModuleType("renpy.ast")
            ast_mod.Say = RealSay
            ast_mod.Translate = RealTranslate
            ast_mod.EndTranslate = RealEndTranslate

            char_mod = ModuleType("renpy.character")
            char_mod.ADVCharacter = RealADVCharacter

            game_mod = ModuleType("renpy.game")
            game_mod.preferences = prefs
            game_mod.context = lambda: ctx_obj

            exp_mod = ModuleType("renpy.exports")
            exp_mod.say = lambda who, what: executed_log.append(("exp_say", who, what))
            exp_mod.display_menu = lambda items: executed_log.append(("menu", items))
            exp_mod.notify = lambda msg: executed_log.append(("notify", msg))
            exp_mod.change_language = lambda lang: setattr(prefs, "language", lang)
            exp_mod.file = lambda rel: open(os.path.join(game_dir, rel), "rb")

            # التحقق أن exp_mod لا يملك .ast أو .character أو .game
            self.assertFalse(hasattr(exp_mod, "ast"))
            self.assertFalse(hasattr(exp_mod, "character"))
            self.assertFalse(hasattr(exp_mod, "game"))

            saved_sys = {
                k: sys.modules.get(k)
                for k in ("renpy.ast", "renpy.character", "renpy.game", "renpy.exports", "renpy.text.text")
            }
            try:
                sys.modules["renpy.ast"] = ast_mod
                sys.modules["renpy.character"] = char_mod
                sys.modules["renpy.game"] = game_mod
                sys.modules["renpy.exports"] = exp_mod
                sys.modules["renpy.text.text"] = text_mod

                class FakeRevertableDict(dict):
                    pass

                class FakeRevertableList(list):
                    pass

                class FakeFontGroup:
                    def __init__(self):
                        self.ranges = []

                    def add(self, font, start, end):
                        self.ranges.append((font, start, end))
                        return self

                mock_config = SimpleNamespace(
                    rtl=False,
                    gamedir=game_dir,
                    font_replacement_map=FakeRevertableDict(),
                    replace_text=None,
                    default_language=None,
                    language=None,
                    change_language_callbacks=FakeRevertableList(),
                )
                mock_gui = SimpleNamespace(text_font="gui/font/Alegreya.otf", quick_button_text_size=18)
                mock_style = SimpleNamespace(
                    default=SimpleNamespace(font="gui/font/Alegreya.otf"),
                    say_dialogue=SimpleNamespace(font="gui/font/Alegreya.otf", text_align=0.0),
                    nvl_dialogue=SimpleNamespace(font="gui/font/Alegreya.otf", text_align=0.0),
                    history_text=SimpleNamespace(font="gui/font/Alegreya.otf", text_align=0.0),
                    quick_button_text=SimpleNamespace(font="gui/font/Alegreya.otf", size=18),
                )
                mock_persistent = SimpleNamespace()

                py_blocks = []
                cur_block = None
                cur_indent = None
                for raw_ln in hook_text.splitlines():
                    stripped = raw_ln.strip()
                    if stripped in ("init -999 python:", "init python:", "translate arabic python:", "translate None python:", "init 999 python:"):
                        if cur_block is not None:
                            py_blocks.append((cur_block[0], "\n".join(cur_block[1])))
                        cur_block = (stripped, [])
                        cur_indent = None
                        continue
                    if cur_block is not None:
                        if stripped and not raw_ln.startswith((" ", "\t")):
                            py_blocks.append((cur_block[0], "\n".join(cur_block[1])))
                            cur_block = None
                        else:
                            if stripped and cur_indent is None:
                                cur_indent = len(raw_ln) - len(raw_ln.lstrip(" "))
                            if cur_indent is not None and len(raw_ln) >= cur_indent:
                                cur_block[1].append(raw_ln[cur_indent:])
                            else:
                                cur_block[1].append("")
                if cur_block is not None:
                    py_blocks.append((cur_block[0], "\n".join(cur_block[1])))

                # تقليد minstore.py بتظليل dict و list بـ RevertableDict/RevertableList
                env = {
                    "dict": FakeRevertableDict,
                    "list": FakeRevertableList,
                    "FontGroup": FakeFontGroup,
                    "config": mock_config,
                    "gui": mock_gui,
                    "style": mock_style,
                    "renpy": exp_mod,
                    "_preferences": prefs,
                    "persistent": mock_persistent,
                }
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                self._exec_renpy_hook_script(hook_text, env, run_none=False)

                self.assertEqual(prefs.language, "arabic")
                self.assertTrue(mock_config.rtl)
                self.assertIsInstance(mock_style.default.font, FakeFontGroup)
                self.assertEqual(mock_style.quick_button_text.size, 13)

                # محاكاة deferred_styles.apply() ثم استدعاء change_language_callbacks
                mock_style.quick_button_text.size = 18
                for cb in mock_config.change_language_callbacks:
                    cb()
                self.assertEqual(mock_style.quick_button_text.size, 13)

                # تنفيذ متسلسل: Translate.execute يعود أولاً ثم Say.execute
                RealTranslate("id_linked_01").execute()
                say_node = RealSay("Untranslated original line")
                say_node.execute()
                RealEndTranslate().execute()
                self.assertEqual(executed_log[-1], ("say", "مرحباً من الشريحة الثانية!"))
                self.assertEqual(say_node.what, "Untranslated original line")

                # اختبار ADVCharacter.__call__ -> do_display لترجمة اسم الشخصية والنص دون تعديل self.name أثناء الحوار
                viola = RealADVCharacter("Viola")
                viola("Dynamic speech")
                self.assertEqual(executed_log[-1], ("do_display", "Viola", "فيولا", "حديث ديناميكي"))
                self.assertEqual(viola.name, "Viola")

                # اختبار حماية rtl_paragraph في Ren'Py 7 ضد مقاطع bytes الناتجة عن {w}/{p}/{fast}
                flag_start = object()
                seg_a = object()
                flag_end = object()
                out_p, is_rtl = RealLayout().rtl_paragraph([(flag_start, b""), (seg_a, "إذا لم أستطع..."), (flag_end, b"")])
                self.assertTrue(is_rtl)
                self.assertEqual(len(received_rtl_paragraphs), 1)
                passed_p = received_rtl_paragraphs[0]
                self.assertIs(passed_p[0][0], flag_start)
                self.assertIs(passed_p[1][0], seg_a)
                self.assertIs(passed_p[2][0], flag_end)
                self.assertEqual(passed_p[0][1], "")
                self.assertEqual(passed_p[1][1], "إذا لم أستطع...")
                self.assertEqual(passed_p[2][1], "")
                self.assertEqual(out_p, passed_p)

                # العودة للإنجليزية تستعيد حجم الخط وتوقف الترجمة
                prefs.language = None
                self._exec_renpy_hook_script(hook_text, env, run_none=True)
                self.assertEqual(mock_style.quick_button_text.size, 18)
                self.assertFalse(mock_config.rtl)
            finally:
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                for k, old_v in saved_sys.items():
                    if old_v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = old_v

    def test_renpy_699_old_gui_rpa_v1_fontgroup_fallback_and_py2_syntax(self) -> None:
        """محاكاة Ren'Py 6.99: واجهة قديمة بدون gui، أرشيف RPA-1.0/.rpi، صياغة Py2، وتوافق FontGroup."""
        import pickle
        import struct
        import sys
        import zlib
        from types import ModuleType, SimpleNamespace
        from engines.registry import detect_engine_adapter
        from engines.renpy.injector import RenPyInjector
        from engines.renpy.rpa_parser import build_rpa_v1_bytes, parse_rpa_index, read_rpa_member
        from engines.renpy.rpyc_parser import RpycAstNode, build_rpyc_v2_bytes, extract_rpyc_entries
        from formats.renpy_handler import clear_renpy_staging
        from core.backup import atomic_write_text

        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            os.makedirs(os.path.join(tmp, "renpy"))
            os.makedirs(os.path.join(tmp, "lib", "windows-i686"))
            os.makedirs(game_dir)

            # 1. كشف Ren'Py 6.99: vc_version.py يحتوي vc_version فقط، وversion_tuple في __init__.py
            with open(os.path.join(tmp, "renpy", "vc_version.py"), "w", encoding="utf-8") as f:
                f.write("vc_version = 1234\n")
            with open(os.path.join(tmp, "renpy", "__init__.py"), "w", encoding="utf-8") as f:
                f.write("version_tuple = (6, 99, 14, vc_version)\n")
            with open(os.path.join(game_dir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Classic 6.99 line"\n')

            _, eng = detect_engine_adapter(tmp)
            self.assertEqual(eng.engine_name, "Ren'Py")
            self.assertIn("6.99.14", eng.scripting_backend)
            self.assertIn("FriBidi RTL", eng.localization_systems)

            # 2. تحليل RPA-1.0 (.rpa + .rpi) مع أسماء UTF-8 مرمزة كبايتات/latin1
            rpa_bytes, rpi_bytes = build_rpa_v1_bytes(
                {"café/script.rpy": b'label start:\n    "From RPA v1"\n'}
            )
            rpa1_path = os.path.join(tmp, "legacy1.rpa")
            rpi1_path = os.path.join(tmp, "legacy1.rpi")
            with open(rpa1_path, "wb") as f:
                f.write(rpa_bytes)
            with open(rpi1_path, "wb") as f:
                f.write(rpi_bytes)
            arc1 = parse_rpa_index(rpa1_path)
            self.assertIsNotNone(arc1)
            assert arc1 is not None
            self.assertEqual(arc1.version, "RPA-1.0")
            self.assertEqual(
                read_rpa_member(rpa1_path, arc1, "café/script.rpy"),
                b'label start:\n    "From RPA v1"\n',
            )

            # 3. تحليل .rpyc يحتوي __builtin__.long + بايتات PyCode + صياغة بايثون 2 (except E, e: / print / <>)
            py2_src = (
                b'try:\n'
                b'    x = 1 <> 2\n'
                b'    print "debug"\n'
                b'    e = Character("LegacyHero")\n'
                b'    msg = _("Classic Button")\n'
                b'except Exception, err:\n'
                b'    pass\n'
            )
            rpyc_py2 = build_rpyc_v2_bytes([
                RpycAstNode("renpy.ast", "Python", {
                    "code": RpycAstNode("renpy.ast", "PyCode", {"source": py2_src}),
                    "linenumber": 5,
                }),
            ])
            # إضافة __builtin__.long عبر pickle خام للتأكد من قبول _InertAstUnpickler
            py2_long_pickle = (
                b"\x80\x02N](c__builtin__\nlong\n(U\x0242tR"
                b"crenpy.ast\nSay\n)\x81}(U\x03whoNU\x04whatU\x10Line after long!ube\x86."
            )
            import struct as _st2, zlib as _zl2
            comp_long = _zl2.compress(py2_long_pickle)
            rpyc_long = (
                b"RENPY RPC2"
                + _st2.pack("<III", 1, 34, len(comp_long))
                + _st2.pack("<III", 0, 0, 0)
                + comp_long
            )
            long_entries = extract_rpyc_entries(rpyc_long, "py2_long.rpyc")
            self.assertIn("Line after long!", {e.text for e in long_entries})

            py2_entries = extract_rpyc_entries(rpyc_py2, "py2_legacy.rpyc")
            py2_texts = {e.text for e in py2_entries}
            self.assertIn("LegacyHero", py2_texts)
            self.assertIn("Classic Button", py2_texts)

            # 4. محاكاة وقت التشغيل لـ 6.99: بدون gui، بدون change_language_callbacks، وFontGroup يرفض None
            clear_renpy_staging(tmp)
            staging_file = os.path.join(tmp, ".arabic_translator", "renpy_staging", "translations.json")
            atomic_write_text(
                staging_file,
                json.dumps({
                    "by_id": {},
                    "by_source": {"Classic 6.99 line": "سطر كلاسيكي 6.99"},
                    "strings": {"Start Game": "ابدأ اللعبة"},
                    "character_names": {},
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            res = RenPyInjector().inject(eng)
            self.assertTrue(res.success, res.message)
            with open(os.path.join(game_dir, "zz_arabic_translator.rpy"), "r", encoding="utf-8") as f:
                hook_text = f.read()

            class OldFontGroup699:
                def __init__(self):
                    self.ranges = []

                def add(self, font, start, end):
                    if start is None or end is None:
                        raise TypeError("6.99 FontGroup requires explicit integer codepoints")
                    self.ranges.append((font, start, end))
                    return self

            rebuild_calls = []

            class OldStyleManager699:
                def __init__(self):
                    self._existing = {
                        "default": SimpleNamespace(font="DejaVuSans.ttf"),
                        "say_dialogue": SimpleNamespace(font="DejaVuSans.ttf", text_align=0.0),
                        "mm_button_text": SimpleNamespace(font="DejaVuSans.ttf"),
                        "menu_choice": SimpleNamespace(font="DejaVuSans.ttf"),
                        "prefs_button_text": SimpleNamespace(font="DejaVuSans.ttf"),
                    }

                def exists(self, name):
                    return name in self._existing

                def rebuild(self):
                    rebuild_calls.append(True)

                def __getattr__(self, name):
                    if name in self._existing:
                        return self._existing[name]
                    raise AttributeError(name)

            prefs = SimpleNamespace(language=None)
            mock_config = SimpleNamespace(
                rtl=False,
                gamedir=game_dir,
                font_replacement_map={},
                replace_text=None,
                default_language=None,
                language=None,
            )
            old_styles = OldStyleManager699()
            mock_pers = SimpleNamespace()
            exp_mod = ModuleType("renpy.exports")
            exp_mod.change_language = lambda lang: setattr(prefs, "language", lang)
            exp_mod.file = lambda rel: open(os.path.join(game_dir, rel), "rb")
            game_mod = ModuleType("renpy.game")
            game_mod.preferences = prefs
            ast_mod = ModuleType("renpy.ast")
            ast_mod.Say = type("OldSay", (), {"execute": lambda self: None})

            saved_sys = {k: sys.modules.get(k) for k in ("renpy.ast", "renpy.exports", "renpy.game")}
            try:
                sys.modules["renpy.ast"] = ast_mod
                sys.modules["renpy.exports"] = exp_mod
                sys.modules["renpy.game"] = game_mod
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)

                env = {
                    "FontGroup": OldFontGroup699,
                    "config": mock_config,
                    "style": old_styles,
                    "renpy": exp_mod,
                    "_preferences": prefs,
                    "persistent": mock_pers,
                }
                self._exec_renpy_hook_script(hook_text, env, run_none=False)

                # التحقق من عدم تلويث store (env) بأي قواميس/حالة قابلة للتسلسل في الحفظ
                self.assertNotIn("_ar_saved_state", env)
                self.assertNotIn("_AR_DATA", env)
                self.assertNotIn("_ar_last_tl_ids", env)
                self.assertIn("_lingoforge_ar_set_language", env)

                # التحقق من تحديث الأنماط الكلاسيكية عبر fallback (0x0000, 0xFFFF) وإعادة بناء style
                self.assertIsInstance(old_styles.mm_button_text.font, OldFontGroup699)
                self.assertEqual(old_styles.mm_button_text.font.ranges[-1], ("DejaVuSans.ttf", 0x0000, 0xFFFF))
                self.assertIsInstance(old_styles.menu_choice.font, OldFontGroup699)
                self.assertIsInstance(old_styles.prefs_button_text.font, OldFontGroup699)
                self.assertGreaterEqual(len(rebuild_calls), 1)
            finally:
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                for k, old_v in saved_sys.items():
                    if old_v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = old_v

    def test_renpy_74_78_dynamic_char_sluse_translate_block_and_harfbuzz_restore(self) -> None:
        """محاكاة Ren'Py 7.4–7.8: صياغات script، DynamicCharacter، SLUse، TranslateBlock، واستعادة shaper/reading_order."""
        import struct
        import sys
        import zlib
        from types import ModuleType, SimpleNamespace
        from engines.registry import detect_engine_adapter
        from engines.renpy.injector import RenPyInjector
        from engines.renpy.rpy_parser import extract_rpy_entries
        from engines.renpy.rpyc_parser import RpycAstNode, _encode_rpyc_pickle_value, extract_rpyc_entries
        from formats.renpy_handler import clear_renpy_staging
        from core.backup import atomic_write_text

        # 1. اختبار rpy_parser لصياغات 7.4+: init python early hide / define -1 / menu (nvl=True) / use confirm(message=...) / u"..."
        rpy_74 = (
            'init -10 python early hide:\n'
            '    tip = _("Early hidden tip")\n\n'
            'define -1 h = Character(u"Heroine")\n\n'
            'screen ask_box():\n'
            '    use confirm(message="Delete this slot?", yes_action=NullAction())\n\n'
            'label start:\n'
            '    menu (nvl=True):\n'
            '        "Open the door":\n'
            '            h "Inside!"\n'
        )
        rpy_entries = extract_rpy_entries(rpy_74, "script_74.rpy")
        rpy_texts = {e.text for e in rpy_entries}
        self.assertIn("Early hidden tip", rpy_texts)
        self.assertIn("Heroine", rpy_texts)
        self.assertIn("Delete this slot?", rpy_texts)
        self.assertIn("Open the door", rpy_texts)
        self.assertIn("Inside!", rpy_texts)

        # 2. اختبار rpyc_parser: SLUse + TranslateBlock بلغة روسية مستبعدة + تراجع Slot 2 التالف إلى Slot 1
        s1_buf = bytearray(b"\x80\x02")
        _encode_rpyc_pickle_value((
            {"version": 5003000},
            [
                RpycAstNode("renpy.sl2.slast", "SLUse", {
                    "target": "confirm",
                    "args": RpycAstNode("renpy.parameter", "ArgumentInfo", {
                        "arguments": [("message", '"Confirm exit?"'), ("other", '_("Yes please")')],
                    }),
                    "linenumber": 10,
                }),
                RpycAstNode("renpy.ast", "TranslateBlock", {
                    "language": "russian",
                    "block": [
                        RpycAstNode("renpy.ast", "Python", {
                            "code": RpycAstNode("renpy.ast", "PyCode", {"source": 'x = _("Russian UI")'}),
                            "linenumber": 20,
                        }),
                    ],
                }),
            ],
        ), s1_buf)
        s1_buf.append(ord("."))
        s1_payload = zlib.compress(bytes(s1_buf))
        bad_s2_payload = b"CORRUPT_SLOT_2_BYTES"
        p1 = 10 + 36
        p2 = p1 + len(s1_payload)
        dual_bad_s2 = (
            b"RENPY RPC2"
            + struct.pack("<III", 1, p1, len(s1_payload))
            + struct.pack("<III", 2, p2, len(bad_s2_payload))
            + struct.pack("<III", 0, 0, 0)
            + s1_payload
            + bad_s2_payload
        )
        rpyc_entries = extract_rpyc_entries(dual_bad_s2, "ui_74.rpyc")
        base_texts = {e.text for e in rpyc_entries if not e.language}
        self.assertIn("Confirm exit?", base_texts)
        self.assertIn("Yes please", base_texts)
        self.assertNotIn("Russian UI", base_texts)

        # 3. كشف Ren'Py 7.8 (VersionTuple + HarfBuzz + Python 2) واختبار DynamicCharacter + glyph_font + استعادة shaper/reading_order
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            os.makedirs(os.path.join(tmp, "renpy", "text"))
            os.makedirs(os.path.join(tmp, "lib", "py2-windows-x86_64"))
            os.makedirs(game_dir)
            with open(os.path.join(tmp, "renpy", "__init__.py"), "w", encoding="utf-8") as f:
                f.write("version_tuple = VersionTuple(7, 8, 7, vc_version)\n")
            with open(os.path.join(game_dir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Hi"\n')

            _, eng = detect_engine_adapter(tmp)
            self.assertIn("7.8.7", eng.scripting_backend)
            self.assertIn("Python 2", eng.scripting_backend)
            self.assertIn("HarfBuzz RTL", eng.localization_systems)

            clear_renpy_staging(tmp)
            atomic_write_text(
                os.path.join(tmp, ".arabic_translator", "renpy_staging", "translations.json"),
                json.dumps({
                    "by_id": {},
                    "by_source": {"Dynamic hello": "مرحباً ديناميكياً"},
                    "strings": {"Enter name:": "أدخل الاسم:"},
                    "character_names": {"Hero": "البطل"},
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            res = RenPyInjector().inject(eng)
            self.assertTrue(res.success, res.message)
            self.assertEqual(res.warnings, [])
            with open(os.path.join(game_dir, "zz_arabic_translator.rpy"), "r", encoding="utf-8") as f:
                hook_text = f.read()

            call_log = []
            prefs = SimpleNamespace(language=None)

            class FakeDynChar:
                def __init__(self, name, dynamic=False):
                    self.name = name
                    self.dynamic = dynamic

                def __call__(self, what, *args, **kwargs):
                    # المحاكاة الحقيقية لـ DynamicCharacter: يقيّم self.name كاسم متغير بايثون ثم يستدعي do_display
                    resolved = "Hero" if self.dynamic and self.name == "mc_var" else self.name
                    self.do_display(resolved, what)

                def do_display(self, who, what, *args, **kwargs):
                    call_log.append((self.name, who, what))

            class FakeFontGroup:
                def __init__(self):
                    self.items = []

                def add(self, font, start, end):
                    self.items.append((font, start, end))
                    return self

            mock_config = SimpleNamespace(
                rtl=False,
                gamedir=game_dir,
                font_replacement_map={},
                font_name_map={"body": "fonts/Main.ttf"},
                replace_text=None,
                default_language=None,
                language=None,
                change_language_callbacks=[],
            )
            mock_gui = SimpleNamespace(text_font="body", glyph_font="fonts/EmojiGlyph.ttf")
            mock_style = SimpleNamespace(
                default=SimpleNamespace(font="body", shaper="freetype", reading_order="ltr"),
                say_dialogue=SimpleNamespace(font="body", text_align=0.0),
                nvl_dialogue=SimpleNamespace(font="body", text_align=0.0),
                history_text=SimpleNamespace(font="body", text_align=0.0),
                rebuild=lambda: call_log.append(("rebuild",)),
            )
            char_mod = ModuleType("renpy.character")
            char_mod.ADVCharacter = FakeDynChar
            exp_mod = ModuleType("renpy.exports")
            exp_mod.change_language = lambda lang: setattr(prefs, "language", lang)
            exp_mod.input = lambda prompt="", *a, **kw: call_log.append(("input", prompt))
            exp_mod.file = lambda rel: open(os.path.join(game_dir, rel), "rb")
            game_mod = ModuleType("renpy.game")
            game_mod.preferences = prefs
            ast_mod = ModuleType("renpy.ast")
            ast_mod.Say = type("Say78", (), {"execute": lambda self: None})

            saved_sys = {k: sys.modules.get(k) for k in ("renpy.ast", "renpy.character", "renpy.exports", "renpy.game")}
            try:
                sys.modules["renpy.ast"] = ast_mod
                sys.modules["renpy.character"] = char_mod
                sys.modules["renpy.exports"] = exp_mod
                sys.modules["renpy.game"] = game_mod
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)

                env = {
                    "FontGroup": FakeFontGroup,
                    "config": mock_config,
                    "gui": mock_gui,
                    "style": mock_style,
                    "renpy": exp_mod,
                    "_preferences": prefs,
                    "persistent": SimpleNamespace(),
                }
                self._exec_renpy_hook_script(hook_text, env, run_none=False)

                # التحقق من DynamicCharacter(dynamic=True): عدم تخريب تعبير self.name، وترجمة who في do_display
                dyn = FakeDynChar("mc_var", dynamic=True)
                dyn("Dynamic hello")
                self.assertEqual(dyn.name, "mc_var")
                self.assertEqual(call_log[-1], ("mc_var", "البطل", "مرحباً ديناميكياً"))

                # التحقق من حماية gui.glyph_font وترجمة renpy.input
                self.assertEqual(mock_gui.glyph_font, "fonts/EmojiGlyph.ttf")
                exp_mod.input("Enter name:")
                self.assertEqual(call_log[-1], ("input", "أدخل الاسم:"))
                self.assertEqual(mock_style.default.shaper, "harfbuzz")
                self.assertEqual(mock_style.default.reading_order, "wrtl")
                self.assertEqual(mock_style.say_dialogue.text_align, 1.0)

                # التبديل لـ None يستعيد shaper و reading_order و text_align بدقة
                prefs.language = None
                self._exec_renpy_hook_script(hook_text, env, run_none=True)
                self.assertEqual(mock_style.default.shaper, "freetype")
                self.assertEqual(mock_style.default.reading_order, "ltr")
                self.assertEqual(mock_style.say_dialogue.text_align, 0.0)
            finally:
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                for k, old_v in saved_sys.items():
                    if old_v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = old_v

    def test_renpy_80_84_translate_say_override_defer_tl_pfb_warning_and_placeholders(self) -> None:
        """محاكاة Ren'Py 8.0–8.4+: TranslateSay المستقلة، defer_tl_scripts، تحذير PFB في FriBidi فقط، ووسوم 8.3."""
        import struct
        import sys
        from types import ModuleType, SimpleNamespace
        from arabic.protector import mask_line
        from core.backup import atomic_write_text
        from engines.registry import detect_engine_adapter
        from engines.renpy.injector import RenPyInjector, _font_bytes_have_arabic_pfb, _font_bytes_have_cjk
        from engines.renpy.scanner import RENPY_PLACEHOLDER_RE
        from formats.renpy_handler import clear_renpy_staging

        # 1. اختبار الوسوم المتقدمة في 8.3+ والتعبيرات السلسلية
        s_83 = "Hello [get_player().name!t], HP [party[0].stats['hp']:02d], {shader=jitter:u__jitter=1.0,1.0}shake{/} {#hint}"
        m_83 = mask_line(s_83, extra_re=RENPY_PLACEHOLDER_RE)
        self.assertEqual(
            m_83.placeholders,
            [
                "[get_player().name!t]",
                "[party[0].stats['hp']:02d]",
                "{shader=jitter:u__jitter=1.0,1.0}",
                "{/}",
                "{#hint}",
            ],
        )

        # 2. اختبار فحص .ttc لـ CJK وفحص PFB للخطوط في FriBidi مقابل HarfBuzz
        def _make_sfnt(start_cp: int, end_cp: int) -> bytes:
            sub = (
                struct.pack(">HHHHHHH", 4, 30, 0, 4, 4, 1, 0)
                + struct.pack(">HH", end_cp, 0xFFFF)
                + struct.pack(">H", 0)
                + struct.pack(">HH", start_cp, 0xFFFF)
                + struct.pack(">HH", 0, 0)
                + struct.pack(">HH", 0, 0)
            )
            cmap = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12) + sub
            header = struct.pack(">IHHHH", 0x00010000, 1, 16, 0, 0)
            rec = struct.pack(">4sIII", b"cmap", 0, 12 + 16, len(cmap))
            return header + rec + cmap

        sfnt_no_pfb = _make_sfnt(0x0600, 0x06FF) + (b"\x00" * 1200)
        sfnt_with_pfb = _make_sfnt(0xFE70, 0xFEFF) + (b"\x00" * 1200)
        self.assertFalse(_font_bytes_have_arabic_pfb(sfnt_no_pfb))
        self.assertTrue(_font_bytes_have_arabic_pfb(sfnt_with_pfb))

        cjk_sfnt = _make_sfnt(0x4E00, 0x4EFF)
        # تغليف داخل حاوية TTC (TrueType Collection) بإزاحة موحّدة
        ttc_hdr = struct.pack(">4sIII", b"ttcf", 0x00010000, 1, 16)
        # إعادة حساب إزاحة جدول cmap داخل TTC لتشير للموقع الحقيقي
        sub_cjk = (
            struct.pack(">HHHHHHH", 4, 30, 0, 4, 4, 1, 0)
            + struct.pack(">HH", 0x4EFF, 0xFFFF)
            + struct.pack(">H", 0)
            + struct.pack(">HH", 0x4E00, 0xFFFF)
            + struct.pack(">HH", 0, 0)
            + struct.pack(">HH", 0, 0)
        )
        cmap_cjk = struct.pack(">HH", 0, 1) + struct.pack(">HHI", 3, 1, 12) + sub_cjk
        ttc_sfnt_hdr = struct.pack(">IHHHH", 0x00010000, 1, 16, 0, 0)
        ttc_rec = struct.pack(">4sIII", b"cmap", 0, 16 + 12 + 16, len(cmap_cjk))
        ttc_blob = ttc_hdr + ttc_sfnt_hdr + ttc_rec + cmap_cjk
        self.assertTrue(_font_bytes_have_cjk(ttc_blob))

        with tempfile.TemporaryDirectory() as tmp:
            # 3. تحذير PFB على Ren'Py 8.0 (FriBidi + __pycache__/vc_version.cpython-39.pyc)
            g80 = os.path.join(tmp, "Game80")
            os.makedirs(os.path.join(g80, "renpy", "__pycache__"))
            os.makedirs(os.path.join(g80, "lib", "py3-windows-x86_64"))
            os.makedirs(os.path.join(g80, "game"))
            with open(os.path.join(g80, "renpy", "__pycache__", "vc_version.cpython-39.pyc"), "wb") as f:
                f.write(b"\x00\x008.0.3.22090809\x00")
            with open(os.path.join(g80, "game", "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Hi"\n')
            custom_no_pfb_font = os.path.join(tmp, "NoPfbArabic.ttf")
            with open(custom_no_pfb_font, "wb") as f:
                f.write(sfnt_no_pfb)

            _, eng80 = detect_engine_adapter(g80)
            self.assertIn("8.0.3", eng80.scripting_backend)
            self.assertIn("FriBidi RTL", eng80.localization_systems)

            clear_renpy_staging(g80)
            res80 = RenPyInjector().inject(eng80, custom_font_path=custom_no_pfb_font)
            self.assertTrue(res80.success)
            self.assertTrue(any("Presentation Forms-B" in w for w in res80.warnings))

            # 4. على Ren'Py 8.3+ (HarfBuzz + VersionTuple): لا تحذير PFB، واختبار TranslateSay المستقل + defer_tl_scripts
            g83 = os.path.join(tmp, "Game83")
            os.makedirs(os.path.join(g83, "renpy", "text"))
            os.makedirs(os.path.join(g83, "lib", "py3-windows-x86_64"))
            os.makedirs(os.path.join(g83, "game"))
            with open(os.path.join(g83, "renpy", "__init__.py"), "w", encoding="utf-8") as f:
                f.write("version_tuple = VersionTuple(8, 3, 4, vc_version)\n")
            with open(os.path.join(g83, "game", "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Hi"\n')

            _, eng83 = detect_engine_adapter(g83)
            self.assertIn("8.3.4", eng83.scripting_backend)
            self.assertIn("HarfBuzz RTL", eng83.localization_systems)

            clear_renpy_staging(g83)
            atomic_write_text(
                os.path.join(g83, ".arabic_translator", "renpy_staging", "translations.json"),
                json.dumps({
                    "by_id": {"ts_override_01": "ترجمة عقدة TranslateSay المستقلة"},
                    "by_source": {},
                    "strings": {},
                    "character_names": {},
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            res83 = RenPyInjector().inject(eng83, custom_font_path=custom_no_pfb_font)
            self.assertTrue(res83.success)
            self.assertEqual(res83.warnings, [])

            with open(os.path.join(g83, "game", "zz_arabic_translator.rpy"), "r", encoding="utf-8") as f:
                hook_text = f.read()

            say_log = []
            change_lang_calls = []
            prefs = SimpleNamespace(language=None)

            class Say83:
                def __init__(self, what, identifier=None):
                    self.what = what
                    self.identifier = identifier

                def execute(self):
                    say_log.append(("Say", self.what))

            class TranslateSay83(Say83):
                def execute(self):
                    # تتجاوز execute وتستدعي super() — يجب عدم الترجمة مرتين واستعادة self.what
                    super().execute()

            ast_mod = ModuleType("renpy.ast")
            ast_mod.Say = Say83
            ast_mod.TranslateSay = TranslateSay83
            exp_mod = ModuleType("renpy.exports")
            exp_mod.is_init_phase = lambda: True
            exp_mod.change_language = lambda lang: change_lang_calls.append(lang)
            exp_mod.file = lambda rel: open(os.path.join(g83, rel), "rb")
            game_mod = ModuleType("renpy.game")
            game_mod.preferences = prefs

            saved_sys = {k: sys.modules.get(k) for k in ("renpy.ast", "renpy.exports", "renpy.game")}
            try:
                sys.modules["renpy.ast"] = ast_mod
                sys.modules["renpy.exports"] = exp_mod
                sys.modules["renpy.game"] = game_mod
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)

                mock_config = SimpleNamespace(
                    rtl=False,
                    gamedir=os.path.join(g83, "game"),
                    font_replacement_map={},
                    replace_text=None,
                    default_language=None,
                    language=None,
                    defer_tl_scripts=True,
                    change_language_callbacks=[],
                )
                env = {
                    "config": mock_config,
                    "style": SimpleNamespace(default=SimpleNamespace(font="DejaVuSans.ttf", shaper="harfbuzz", reading_order=None)),
                    "renpy": exp_mod,
                    "_preferences": prefs,
                    "persistent": SimpleNamespace(),
                }
                self._exec_renpy_hook_script(hook_text, env, run_none=False)

                # أثناء init_phase مع defer_tl_scripts: يتم ضبط language بدون استدعاء change_language المبكر
                self.assertEqual(prefs.language, "arabic")
                self.assertEqual(change_lang_calls, [])

                # تنفيذ TranslateSay83 المتجاوزة
                ts_node = TranslateSay83("Original text", identifier="ts_override_01")
                ts_node.execute()
                self.assertEqual(say_log[-1], ("Say", "ترجمة عقدة TranslateSay المستقلة"))
                self.assertEqual(ts_node.what, "Original text")
            finally:
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                for k, old_v in saved_sys.items():
                    if old_v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = old_v

    def test_renpy_699_config_exception_and_no_define_storemodule_regression(self) -> None:
        """اختبار جذري لـ _Config.__getattr__ (رمي Exception لا AttributeError) ومنع define config.*."""
        import sys
        from types import ModuleType, SimpleNamespace
        from core.backup import atomic_write_text
        from engines.renpy.injector import RenPyInjector
        from formats.renpy_handler import clear_renpy_staging

        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            os.makedirs(os.path.join(tmp, "renpy"))
            os.makedirs(game_dir)
            with open(os.path.join(tmp, "renpy", "vc_version.py"), "w", encoding="utf-8") as f:
                f.write("vc_version = 602\n")
            with open(os.path.join(game_dir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Hi"\n')

            clear_renpy_staging(tmp)
            atomic_write_text(
                os.path.join(tmp, ".arabic_translator", "renpy_staging", "translations.json"),
                json.dumps({"by_id": {}, "by_source": {"Hi": "أهلاً"}, "strings": {}, "character_names": {}}),
                encoding="utf-8",
            )
            eng = EngineInfo(engine_name="Ren'Py", supported=True, game_dir=tmp, requires_arabic_shaping=False)
            res = RenPyInjector().inject(eng)
            self.assertTrue(res.success, res.message)

            hook_path = os.path.join(game_dir, "zz_arabic_translator.rpy")
            with open(hook_path, "r", encoding="utf-8") as f:
                hook_text = f.read()

            # 1. عدم إصدار أي define config.* حتى لا يُنشأ StoreModule لـ store.config في Ren'Py 6.99.5
            self.assertNotRegex(hook_text, r"(?m)^\s*define\s+config\.")

            # 2. محاكاة Ren'Py _Config.__getattr__ الحقيقي الذي يرمي Exception وليس AttributeError
            class StrictRenPy699Config:
                def __init__(self, gdir):
                    object.__setattr__(self, "_vars", {
                        "rtl": False,
                        "gamedir": gdir,
                        "font_replacement_map": {},
                        "default_language": None,
                        "language": None,
                    })

                def __getattr__(self, name):
                    cv = object.__getattribute__(self, "_vars")
                    if name not in cv:
                        raise Exception(f"config.{name} is not a known configuration variable.")
                    return cv[name]

                def __setattr__(self, name, value):
                    cv = object.__getattribute__(self, "_vars")
                    cv[name] = value

            prefs = SimpleNamespace(language="english")
            strict_cfg = StrictRenPy699Config(game_dir)
            pers = SimpleNamespace()
            exp_mod = ModuleType("renpy.exports")
            exp_mod.change_language = lambda lang: setattr(prefs, "language", lang)
            exp_mod.file = lambda rel: open(os.path.join(game_dir, rel), "rb")
            game_mod = ModuleType("renpy.game")
            game_mod.preferences = prefs
            ast_mod = ModuleType("renpy.ast")
            ast_mod.Say = type("Say699", (), {"execute": lambda self: None})

            saved_sys = {k: sys.modules.get(k) for k in ("renpy.ast", "renpy.exports", "renpy.game")}
            try:
                sys.modules["renpy.ast"] = ast_mod
                sys.modules["renpy.exports"] = exp_mod
                sys.modules["renpy.game"] = game_mod
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)

                env = {
                    "config": strict_cfg,
                    "style": SimpleNamespace(default=SimpleNamespace(font="DejaVuSans.ttf")),
                    "renpy": exp_mod,
                    "_preferences": prefs,
                    "persistent": pers,
                }
                self._exec_renpy_hook_script(hook_text, env, run_none=False)
                # RENPY-01: حتى لو كانت اللغة المحفوظة "english"، تُفعّل العربية في أول تشغيل معرّب
                self.assertEqual(prefs.language, "arabic")
                self.assertTrue(pers._lingoforge_ar_inited)
                self.assertTrue(strict_cfg.rtl)

                # وفي التشغيل اللاحق إذا اختار المستخدم الإنجليزية يدوياً، يُحترم اختياره
                prefs.language = "english"
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                self._exec_renpy_hook_script(hook_text, env, run_none=False)
                self.assertEqual(prefs.language, "english")
            finally:
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                for k, old_v in saved_sys.items():
                    if old_v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = old_v

    def test_renpy_batch6_parsers_fontgroup_multisay_cache_and_cross_engine(self) -> None:
        """اختبارات شاملة لـ RENPY-02..05 و CROSS-01..03."""
        import pickle
        import struct
        import sys
        import zlib
        from types import ModuleType, SimpleNamespace
        from core.backup import BackupManager, atomic_write_text
        from engines.registry import detect_engine_adapter
        from engines.renpy.injector import RenPyInjector
        from engines.renpy.rpa_parser import parse_rpa_index, read_rpa_member
        from engines.renpy.rpy_parser import escape_renpy_string, extract_rpy_entries, unescape_renpy_string
        from engines.renpy.rpyc_parser import extract_rpyc_entries
        from engines.renpy.scanner import collect_renpy_sources, invalidate_renpy_collection_cache
        from formats.renpy_handler import RenPyFormatHandler, clear_renpy_staging

        # 1. RENPY-02: الأسطر المتعددة في define gui.about / textbutton + تطبيع \% و \[ و \{
        rpy_src = (
            'define gui.about = _p("""\n'
            '    First line\n\n'
            '    Second line\n'
            '""")\n\n'
            'screen info():\n'
            '    textbutton """Click\n'
            'Me""" action Return()\n'
            '    textbutton _(\n'
            '        "Multiline Btn"\n'
            '    ) action Return()\n\n'
            'label start:\n'
            '    "100\\% complete \\[tag] \\{b}"\n'
        )
        ents = extract_rpy_entries(rpy_src, "multi.rpy")
        texts = {e.text for e in ents}
        self.assertIn("First line\n\nSecond line", texts)
        self.assertIn("Click\nMe", texts)
        self.assertIn("Multiline Btn", texts)
        self.assertIn("100%% complete [[tag] {{b}", texts)
        self.assertEqual(unescape_renpy_string(r"100\% \[a] \{b}"), "100%% [[a] {{b}")
        self.assertEqual(escape_renpy_string(unescape_renpy_string(r"100\% complete")), "100%% complete")

        # 2. RENPY-04 (RPA-3.2 multi-part XOR key) & CROSS-02 (zlib bomb guard)
        with tempfile.TemporaryDirectory() as tmp:
            k1, k2 = 0x12345678, 0xCAFEBABE
            combined_key = k1 ^ k2
            payload = b"hello rpa 3.2"
            body_prefix = b"RPA-3.2 0000000000000000 12345678 cafebabe\n"
            offset = len(body_prefix)
            idx_dict = {"a.txt": [(offset ^ combined_key, len(payload) ^ combined_key)]}
            comp_idx = zlib.compress(pickle.dumps(idx_dict, protocol=2))
            idx_off = offset + len(payload)
            hdr = f"RPA-3.2 {idx_off:016x} {k1:08x} {k2:08x}\n".encode("ascii")
            rpa32_path = os.path.join(tmp, "test32.rpa")
            with open(rpa32_path, "wb") as f:
                f.write(hdr + payload + comp_idx)
            arc32 = parse_rpa_index(rpa32_path)
            self.assertIsNotNone(arc32)
            assert arc32 is not None
            self.assertEqual(read_rpa_member(rpa32_path, arc32, "a.txt"), payload)

            # CROSS-02: قنبلة zlib تتجاوز الحد تُرفض بأمان بدون استهلاك الذاكرة
            import engines.renpy.rpa_parser as rpa_mod
            import engines.renpy.rpyc_parser as rpyc_mod
            bomb_comp = zlib.compress(b"A" * 4096)
            old_rpa_cap, old_rpyc_cap = rpa_mod._MAX_RPA_INDEX_BYTES, rpyc_mod._MAX_RPYC_SLOT_BYTES
            try:
                rpa_mod._MAX_RPA_INDEX_BYTES = 1024
                rpyc_mod._MAX_RPYC_SLOT_BYTES = 1024
                bomb_rpa = os.path.join(tmp, "bomb.rpa")
                with open(bomb_rpa, "wb") as f:
                    b_hdr = f"RPA-2.0 {len('RPA-2.0 0000000000000000\n'):016x}\n".encode("ascii")
                    f.write(b_hdr + bomb_comp)
                self.assertIsNone(parse_rpa_index(bomb_rpa))

                bomb_rpyc = (
                    b"RENPY RPC2"
                    + struct.pack("<III", 1, 34, len(bomb_comp))
                    + struct.pack("<III", 0, 0, 0)
                    + bomb_comp
                )
                self.assertEqual(extract_rpyc_entries(bomb_rpyc, "bomb.rpyc"), [])
            finally:
                rpa_mod._MAX_RPA_INDEX_BYTES = old_rpa_cap
                rpyc_mod._MAX_RPYC_SLOT_BYTES = old_rpyc_cap

        # 3. RENPY-03: كاش collect_renpy_sources بين scan و RenPyFormatHandler.load + تجدد عند التعديل
        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "game")
            os.makedirs(os.path.join(tmp, "renpy"))
            os.makedirs(gdir)
            sc_path = os.path.join(gdir, "script.rpy")
            with open(sc_path, "w", encoding="utf-8") as f:
                f.write('label start:\n    "First line"\n')
            invalidate_renpy_collection_cache(tmp)
            c1 = collect_renpy_sources(tmp)
            c2 = collect_renpy_sources(tmp)
            self.assertIs(c1, c2)
            doc = RenPyFormatHandler().load(gdir)
            self.assertTrue(any(e[2] == "First line" for e in doc.entries))
            with open(sc_path, "w", encoding="utf-8") as f:
                f.write('label start:\n    "First line"\n    "Second added line"\n')
            c3 = collect_renpy_sources(tmp)
            self.assertIsNot(c1, c3)
            self.assertTrue(any(e.text == "Second added line" for g in c3.groups for e in g.entries))

        # 4. RENPY-04 (FontGroup unwrap) & RENPY-05 (multi-Say Translate + nested Say) & CROSS-01 (no .bak on rerun)
        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "game")
            os.makedirs(os.path.join(tmp, "renpy"))
            os.makedirs(gdir)
            with open(os.path.join(gdir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Line one"\n    "Line two"\n')

            clear_renpy_staging(tmp)
            atomic_write_text(
                os.path.join(tmp, ".arabic_translator", "renpy_staging", "translations.json"),
                json.dumps({
                    "by_id": {"multi_tl_1": "السطر الأول المترجم"},
                    "by_source": {"Line two": "السطر الثاني المترجم", "Nested line": "سطر متداخل"},
                    "strings": {},
                    "character_names": {},
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            eng = EngineInfo(engine_name="Ren'Py", supported=True, game_dir=tmp, requires_arabic_shaping=False)
            inj = RenPyInjector()
            r1 = inj.inject(eng)
            self.assertTrue(r1.success)
            r2 = inj.inject(eng)
            self.assertTrue(r2.success)
            r3 = inj.update_arabic_font(eng, custom_font_path="amiri")
            self.assertTrue(r3.success)
            # CROSS-01: إعادة التشغيل و update_font لا تنشئ ملفات .bak للملفات المضافة من الأداة
            self.assertFalse(os.path.exists(os.path.join(gdir, "zz_arabic_translator.rpy.bak")))
            self.assertFalse(os.path.exists(os.path.join(gdir, "tl", "arabic", "zz_arabic_strings.rpy.bak")))

            with open(os.path.join(gdir, "zz_arabic_translator.rpy"), "r", encoding="utf-8") as f:
                hook_text = f.read()

            class FakeFontGroup8:
                def __init__(self):
                    self.map = {}

                def add(self, font, start, end):
                    if start is None:
                        self.map[None] = font
                    else:
                        for cp in range(start, end + 1):
                            self.map[cp] = font
                    return self

            existing_fg = FakeFontGroup8()
            existing_fg.add("fonts/CJK.ttf", 0x4E00, 0x4E05)
            existing_fg.add("fonts/BaseLatin.ttf", None, None)

            say_log = []
            ctx_obj = SimpleNamespace(translate_identifier=None, alternate_translate_identifier=None)

            class SayNode:
                def __init__(self, what, cb=None):
                    self.what = what
                    self.cb = cb

                def execute(self):
                    say_log.append(self.what)
                    if self.cb is not None:
                        self.cb()

            class TlNode:
                def __init__(self, ident):
                    self.identifier = ident
                    self.alternate = None

                def execute(self):
                    ctx_obj.translate_identifier = self.identifier

            class EndTlNode:
                def execute(self):
                    ctx_obj.translate_identifier = None

            prefs = SimpleNamespace(language=None)
            ast_mod = ModuleType("renpy.ast")
            ast_mod.Say = SayNode
            ast_mod.Translate = TlNode
            ast_mod.EndTranslate = EndTlNode
            exp_mod = ModuleType("renpy.exports")
            exp_mod.change_language = lambda lang: setattr(prefs, "language", lang)
            exp_mod.file = lambda rel: open(os.path.join(gdir, rel), "rb")
            game_mod = ModuleType("renpy.game")
            game_mod.preferences = prefs
            game_mod.context = lambda: ctx_obj

            saved_sys = {k: sys.modules.get(k) for k in ("renpy.ast", "renpy.exports", "renpy.game")}
            try:
                sys.modules["renpy.ast"] = ast_mod
                sys.modules["renpy.exports"] = exp_mod
                sys.modules["renpy.game"] = game_mod
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)

                mock_style = SimpleNamespace(default=SimpleNamespace(font=existing_fg))
                mock_cfg = SimpleNamespace(rtl=False, gamedir=gdir, font_replacement_map={}, language=None)
                env = {
                    "FontGroup": FakeFontGroup8,
                    "config": mock_cfg,
                    "style": mock_style,
                    "renpy": exp_mod,
                    "_preferences": prefs,
                    "persistent": SimpleNamespace(),
                }
                self._exec_renpy_hook_script(hook_text, env, run_none=False)

                # RENPY-04: جميع قيم FontGroup يجب أن تكون أسماء خطوط نصية لا كائن FontGroup
                wrapped_fg = mock_style.default.font
                self.assertIsInstance(wrapped_fg, FakeFontGroup8)
                self.assertEqual(wrapped_fg.map[0x4E00], "fonts/CJK.ttf")
                self.assertEqual(wrapped_fg.map[None], "fonts/BaseLatin.ttf")
                self.assertTrue(all(isinstance(v, str) for v in wrapped_fg.map.values()))

                # RENPY-05: Translate متعددة الأسطر تحفظ المعرّف للسطر الثاني، والـ Say المتداخل يعمل بسياقه الخاص
                TlNode("multi_tl_1").execute()
                nested = SayNode("Nested line")
                SayNode("Untranslated A", cb=nested.execute).execute()
                SayNode("Untranslated B").execute()
                EndTlNode().execute()
                SayNode("Line two").execute()
                self.assertEqual(say_log[0], "السطر الأول المترجم")
                self.assertEqual(say_log[1], "سطر متداخل")
                self.assertEqual(say_log[2], "السطر الأول المترجم")
                self.assertEqual(say_log[3], "السطر الثاني المترجم")
            finally:
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                for k, old_v in saved_sys.items():
                    if old_v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = old_v

            _, rb_warns = BackupManager.rollback(tmp)
            self.assertEqual(rb_warns, [])
            self.assertFalse(os.path.exists(os.path.join(gdir, "zz_arabic_translator.rpy")))

        # 5. CROSS-03: مجلد غير معروف يعطي رسالة عامة لا رسالة Ren'Py الخاصة
        with tempfile.TemporaryDirectory() as unknown_dir:
            _, unk_info = detect_engine_adapter(unknown_dir)
            self.assertFalse(unk_info.supported)
            self.assertEqual(unk_info.engine_name, "Unknown")
            self.assertNotIn("لم يتم العثور على بنية محرك Ren'Py", unk_info.unsupported_reason or "")
            self.assertIn("لم يتم التعرف على محرك مدعوم", unk_info.unsupported_reason or "")

        # 6. استخراج show/call screen (UserStatement و .rpy) + ui.text/Text + خطاف Text.set_text
        sc_rpy = (
            'label start:\n'
            '    show screen phone_message("Kelsey", "I arrived in Mexico!")\n'
            '    show screen sex_stop("akki_stop_now")\n'
            '    call screen custom_popup(title="Warning Box")\n'
            '    $ t = ui.text("Dynamic UI label")\n'
        )
        sc_rpy_ents = {e.text for e in extract_rpy_entries(sc_rpy, "sc_call.rpy")}
        self.assertIn("Kelsey", sc_rpy_ents)
        self.assertIn("I arrived in Mexico!", sc_rpy_ents)
        self.assertIn("Warning Box", sc_rpy_ents)
        self.assertIn("Dynamic UI label", sc_rpy_ents)
        self.assertNotIn("akki_stop_now", sc_rpy_ents)

        from engines.renpy.rpyc_parser import RpycAstNode, build_rpyc_v2_bytes
        rpyc_user = build_rpyc_v2_bytes([
            RpycAstNode("renpy.ast", "UserStatement", {
                "line": 'show screen phone_message("Chelsea", "Party tonight!")',
                "linenumber": 12,
            }),
            RpycAstNode("renpy.ast", "UserStatement", {
                "line": 'show screen cum_timer(0.2, "bath_doggy_cum")',
                "linenumber": 14,
            }),
        ])
        rpyc_user_ents = {e.text for e in extract_rpyc_entries(rpyc_user, "user_stmt.rpyc")}
        self.assertIn("Chelsea", rpyc_user_ents)
        self.assertIn("Party tonight!", rpyc_user_ents)
        self.assertNotIn("bath_doggy_cum", rpyc_user_ents)

        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "game")
            os.makedirs(os.path.join(tmp, "renpy"))
            os.makedirs(gdir)
            with open(os.path.join(gdir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Hi"\n')
            clear_renpy_staging(tmp)
            atomic_write_text(
                os.path.join(tmp, ".arabic_translator", "renpy_staging", "translations.json"),
                json.dumps({
                    "by_id": {},
                    "by_source": {"I arrived in Mexico!": "وصلت إلى المكسيك!"},
                    "strings": {"Kelsey": "كيلسي"},
                    "character_names": {},
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            eng = EngineInfo(engine_name="Ren'Py", supported=True, game_dir=tmp, requires_arabic_shaping=False)
            self.assertTrue(RenPyInjector().inject(eng).success)
            with open(os.path.join(gdir, "zz_arabic_translator.rpy"), "r", encoding="utf-8") as f:
                hook_text = f.read()

            rendered_texts = []

            class FakeText:
                def __init__(self):
                    self.tokenized = False

                def set_text(self, text, *a, **kw):
                    rendered_texts.append(text)

            class FakeLayout2:
                def rtl_paragraph(self, p):
                    return p, True

            text_mod = ModuleType("renpy.text.text")
            text_mod.Layout = FakeLayout2
            text_mod.Text = FakeText
            prefs = SimpleNamespace(language=None)
            exp_mod = ModuleType("renpy.exports")
            exp_mod.change_language = lambda lang: setattr(prefs, "language", lang)
            exp_mod.file = lambda rel: open(os.path.join(gdir, rel), "rb")
            game_mod = ModuleType("renpy.game")
            game_mod.preferences = prefs
            ast_mod = ModuleType("renpy.ast")
            ast_mod.Say = type("SayTxt", (), {"execute": lambda self: None})
            saved_sys = {k: sys.modules.get(k) for k in ("renpy.ast", "renpy.exports", "renpy.game", "renpy.text.text")}
            try:
                sys.modules["renpy.ast"] = ast_mod
                sys.modules["renpy.exports"] = exp_mod
                sys.modules["renpy.game"] = game_mod
                sys.modules["renpy.text.text"] = text_mod
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                env = {
                    "config": SimpleNamespace(rtl=False, gamedir=gdir, font_replacement_map={}, language=None),
                    "style": SimpleNamespace(default=SimpleNamespace(font="DejaVuSans.ttf")),
                    "renpy": exp_mod,
                    "_preferences": prefs,
                    "persistent": SimpleNamespace(),
                }
                self._exec_renpy_hook_script(hook_text, env, run_none=False)
                ft = FakeText()
                ft.set_text("Kelsey")
                ft.set_text(["I arrived in Mexico!"])
                self.assertEqual(rendered_texts, ["كيلسي", ["وصلت إلى المكسيك!"]])
            finally:
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                for k, old_v in saved_sys.items():
                    if old_v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = old_v

    def test_renpy_non_english_latin_tl_en_and_language_selector_overlay(self) -> None:
        """اختبار RENPY-08 (سكربت لاتيني غير إنجليزي مثل الإسبانية مع tl/english) و RENPY-09 (زر العربية في شاشة اللغة وإعادة الحقن)."""
        import sys
        from types import ModuleType, SimpleNamespace
        from core.backup import atomic_write_text
        from engines.renpy.injector import RenPyInjector
        from engines.renpy.scanner import collect_renpy_sources, invalidate_renpy_collection_cache
        from formats.renpy_handler import clear_renpy_staging

        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "game")
            tl_en = os.path.join(gdir, "tl", "english")
            os.makedirs(os.path.join(tmp, "renpy"))
            os.makedirs(tl_en)

            # 1. RENPY-08: لعبة إسبانية أساسية مع tl/english/
            base_lines = [
                'define l = Character("Lucy")',
                'label start:',
                '    "Comenzar la aventura con todos los amigos para vivir una nueva historia."',
                '    "¿Cómo estás hoy? Espero que tengas un buen día con nosotros y mucha suerte."',
                '    "No sé qué decir sobre la situación en la ciudad pero vamos a ver qué pasa."',
                '    "Por favor, dime qué quieres hacer ahora porque tenemos poco tiempo para salir."',
            ]
            # تكرار كافٍ لعينات الإسبانية مقابل الإنجليزية
            for idx in range(18):
                base_lines.append(
                    f'    "Esta es una frase en español para la escena {idx} con palabras comunes para probar."'
                )
            with open(os.path.join(gdir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write("\n".join(base_lines) + "\n")

            en_lines = [
                "translate english strings:",
                '    old "Comenzar"',
                '    new "Start"',
                '    old "Salir"',
                '    new "Exit"',
            ]
            for idx in range(22):
                en_lines.extend([
                    f"translate english line_{idx}:",
                    f'    "This is an English line for scene {idx} with common words that should match."',
                ])
            with open(os.path.join(tl_en, "script.rpy"), "w", encoding="utf-8") as f:
                f.write("\n".join(en_lines) + "\n")

            invalidate_renpy_collection_cache(tmp)
            col = collect_renpy_sources(tmp, use_cache=False)
            self.assertTrue(col.used_tl_english)
            tl_grp = next(g for g in col.groups if g.group_id == "tl_english")
            self.assertTrue(any(e.old_key == "Comenzar" and e.text == "Start" for e in tl_grp.entries))
            self.assertTrue(any(e.kind == "character_name" and e.text == "Lucy" for e in tl_grp.entries))

            # التحقق أن لعبة إنجليزية حقيقية مع tl/english صغيرة لا تتحول خطأً إلى tl/english
            eng_tmp = os.path.join(tmp, "EngBase")
            eng_g = os.path.join(eng_tmp, "game")
            eng_tl = os.path.join(eng_g, "tl", "english")
            os.makedirs(os.path.join(eng_tmp, "renpy"))
            os.makedirs(eng_tl)
            with open(os.path.join(eng_g, "script.rpy"), "w", encoding="utf-8") as f:
                f.write(
                    'label start:\n'
                    + "\n".join(
                        f'    "You are standing in the forest and the wind is blowing with that sound {i}."'
                        for i in range(25)
                    )
                    + "\n"
                )
            with open(os.path.join(eng_tl, "script.rpy"), "w", encoding="utf-8") as f:
                f.write(
                    "translate english strings:\n"
                    '    old "Start"\n'
                    '    new "Start"\n'
                )
            col_eng = collect_renpy_sources(eng_tmp, use_cache=False)
            self.assertFalse(col_eng.used_tl_english)

            # 2. RENPY-09: بناء جديد يفعل العربية حتى مع وجود _lingoforge_ar_inited من جولة سابقة + زر العربية في شاشة اللغة
            clear_renpy_staging(tmp)
            atomic_write_text(
                os.path.join(tmp, ".arabic_translator", "renpy_staging", "translations.json"),
                json.dumps({"by_id": {}, "by_source": {}, "strings": {"Comenzar": "ابدأ"}, "character_names": {}}),
                encoding="utf-8",
            )
            eng_info = EngineInfo(engine_name="Ren'Py", supported=True, game_dir=tmp, requires_arabic_shaping=False)
            self.assertTrue(RenPyInjector().inject(eng_info).success)
            with open(os.path.join(gdir, "zz_arabic_translator.rpy"), "r", encoding="utf-8") as f:
                hook_text = f.read()

            pers = SimpleNamespace(_lingoforge_ar_inited=True)
            prefs = SimpleNamespace(language="english")
            active_screens = {"idiomas": True}

            class FakeLangAction:
                def __init__(self, lang):
                    self.language = lang

            class FakeRetAction:
                pass

            class FakeBox:
                def __init__(self):
                    self.children = []

                def add(self, d):
                    self.children.append(d)

            class FakeDetached:
                def add(self, d, key):
                    self.child = d
                    FakeUI.stack.pop()

            class FakeUI:
                stack = ["layer_master"]

                @staticmethod
                def detached():
                    det = FakeDetached()
                    FakeUI.stack.append(det)
                    return det

                @staticmethod
                def textbutton(label, **kw):
                    text_w = SimpleNamespace(text=label)
                    btn = SimpleNamespace(
                        label=label,
                        child=text_w,
                        kwargs=kw,
                        clicked=kw.get("clicked"),
                        action=kw.get("clicked"),
                    )
                    if FakeUI.stack and hasattr(FakeUI.stack[-1], "add"):
                        FakeUI.stack[-1].add(btn, None)
                    return text_w

            class FakeScreenDisplayable:
                def __init__(self, screen_name, builder, transient=False):
                    self.screen_name = (screen_name,)
                    self.transient = transient
                    self.phase = 1
                    self.restarting = False
                    self.child = None
                    self._builder = builder

                def update(self):
                    self.child = self._builder()
                    self.phase = 2
                    return {}

            # محاكاة SL2 AST حقيقية + شاشة تستدعي شاشة فرعية عبر SLUse
            idiomas_ast = SimpleNamespace(
                children=[
                    SimpleNamespace(
                        keyword=[("action", '[Language("english"), SetVariable("persistent.lang_selected", True), Return()]')],
                        children=[],
                    )
                ],
                keyword=[],
            )
            prefs_sub_ast = SimpleNamespace(
                children=[SimpleNamespace(keyword=[("action", 'Language("chinese")')], children=[])],
                keyword=[],
            )
            prefs_ast = SimpleNamespace(
                children=[SimpleNamespace(target="prefs_sub", block=None)],
                keyword=[],
            )
            main_menu_ast = SimpleNamespace(
                children=[SimpleNamespace(keyword=[("action", "Start()")], children=[])],
                keyword=[],
            )

            screen_mod = ModuleType("renpy.display.screen")
            screen_mod.ScreenDisplayable = FakeScreenDisplayable
            screen_mod.screens_by_name = {
                "idiomas": {None: SimpleNamespace(ast=idiomas_ast)},
                "prefs_sub": {None: SimpleNamespace(ast=prefs_sub_ast)},
                "preferences": {None: SimpleNamespace(ast=prefs_ast)},
                "main_menu": {None: SimpleNamespace(ast=main_menu_ast)},
            }

            tl_mod = ModuleType("renpy.translation")

            def _base_change_language(lang):
                prefs.language = lang
                if lang == "chinese":
                    mock_cfg.font_replacement_map[("Fonts/HandyCasual.ttf", False, False)] = ("Fonts/CJK.ttf", False, False)

            tl_mod.change_language = _base_change_language

            exp_mod = ModuleType("renpy.exports")
            exp_mod.change_language = _base_change_language
            exp_mod.file = lambda rel: open(os.path.join(gdir, rel), "rb")
            # محاكاة prepare_screens(): current_screen() == None وقت @renpy.pure Language(...)
            exp_mod.current_screen = lambda: None
            exp_mod.get_screen = lambda sname: object() if active_screens.get(sname) else None
            game_mod = ModuleType("renpy.game")
            game_mod.preferences = prefs
            ast_mod = ModuleType("renpy.ast")
            ast_mod.Say = type("Say9", (), {"execute": lambda self: None})

            saved_sys = {
                k: sys.modules.get(k)
                for k in ("renpy.ast", "renpy.exports", "renpy.game", "renpy.display.screen", "renpy.translation")
            }
            try:
                sys.modules["renpy.ast"] = ast_mod
                sys.modules["renpy.exports"] = exp_mod
                sys.modules["renpy.game"] = game_mod
                sys.modules["renpy.display.screen"] = screen_mod
                sys.modules["renpy.translation"] = tl_mod
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)

                # config بدون change_language_callbacks (كما في Ren'Py 8.x) ومع suppress_overlay=True
                mock_cfg = SimpleNamespace(
                    rtl=False,
                    gamedir=gdir,
                    font_replacement_map={},
                    language=None,
                    overlay_functions=[],
                )
                def_style = SimpleNamespace(font="Fonts/komika.ttf", shaper="unicode", reading_order="ltr")
                env = {
                    "config": mock_cfg,
                    "style": SimpleNamespace(default=def_style),
                    "renpy": exp_mod,
                    "_preferences": prefs,
                    "persistent": pers,
                    "Language": FakeLangAction,
                    "Return": FakeRetAction,
                    "ui": FakeUI,
                    "suppress_overlay": True,
                }
                self._exec_renpy_hook_script(hook_text, env, run_none=False)
                # بناء جديد يفرض العربية مرة واحدة حتى لو كان _lingoforge_ar_inited=True من جولة سابقة
                self.assertEqual(prefs.language, "arabic")
                self.assertTrue(mock_cfg.rtl)
                self.assertEqual(def_style.shaper, "harfbuzz")

                # استدعاء Language أثناء prepare_screens (current_screen() == None)
                FakeLangAction("english")

                # 2أ: شاشة idiomas في splashscreen (suppress_overlay=True) تحصل على زر العربية مباشرة داخل child
                def _build_idiomas():
                    box = FakeBox()
                    box.add(SimpleNamespace(clicked=[FakeLangAction("english"), FakeRetAction()], action=None))
                    return box

                sd_idiomas = FakeScreenDisplayable("idiomas", _build_idiomas, transient=True)
                sd_idiomas.update()
                ar_btns = [c for c in sd_idiomas.child.children if getattr(c, "_lingoforge_ar_lang_btn", False)]
                self.assertEqual(len(ar_btns), 1)
                self.assertEqual(ar_btns[0].label, "العربية (Arabic)")
                self.assertEqual(ar_btns[0].kwargs.get("text_font"), "tl/arabic/fonts/NotoKufiArabic-Regular.ttf")
                self.assertEqual(ar_btns[0].kwargs.get("text_shaper"), "harfbuzz")
                self.assertTrue(isinstance(ar_btns[0].clicked, list))
                self.assertEqual(ar_btns[0].clicked[0].language, "arabic")
                self.assertIsInstance(ar_btns[0].clicked[1], FakeRetAction)
                self.assertEqual(FakeUI.stack, ["layer_master"])

                # تحديث متكرر لا يضاعف الزر
                sd_idiomas.update()
                self.assertEqual(len([c for c in sd_idiomas.child.children if getattr(c, "_lingoforge_ar_lang_btn", False)]), 1)

                # 2ب: شاشة preferences (ترث SLUse + بدون Return) تحصل على زر العربية بدون Return
                sd_prefs = FakeScreenDisplayable("preferences", lambda: FakeBox(), transient=False)
                sd_prefs.update()
                pref_btns = [c for c in sd_prefs.child.children if getattr(c, "_lingoforge_ar_lang_btn", False)]
                self.assertEqual(len(pref_btns), 1)
                self.assertEqual(pref_btns[0].clicked.language, "arabic")

                # 2ج: شاشة SL1/ديناميكية بلا AST (مثل Ren'Py 6.99) تُكتشف من أبنائها في وقت التشغيل
                def _build_sl1_lang():
                    box = FakeBox()
                    box.add(SimpleNamespace(clicked=[FakeLangAction("espanol"), FakeRetAction()], action=None))
                    return box

                sd_sl1 = FakeScreenDisplayable("alt_lang_sl1", _build_sl1_lang, transient=False)
                sd_sl1.update()
                sl1_btns = [c for c in sd_sl1.child.children if getattr(c, "_lingoforge_ar_lang_btn", False)]
                self.assertEqual(len(sl1_btns), 1)
                self.assertIsInstance(sl1_btns[0].clicked, list)

                # 2د: شاشة عادية (main_menu) بدون أزرار لغة لا يضاف لها زر العربية
                sd_mm = FakeScreenDisplayable("main_menu", lambda: FakeBox(), transient=False)
                sd_mm.update()
                self.assertEqual([c for c in sd_mm.child.children if getattr(c, "_lingoforge_ar_lang_btn", False)], [])

                # 2هـ: التبديل من العربية إلى الصينية ثم العودة للعربية عبر tl_mod.change_language
                tl_mod.change_language("chinese")
                self.assertEqual(prefs.language, "chinese")
                self.assertFalse(mock_cfg.rtl)
                self.assertEqual(def_style.font, "Fonts/komika.ttf")
                self.assertEqual(
                    mock_cfg.font_replacement_map.get(("Fonts/HandyCasual.ttf", False, False)),
                    ("Fonts/CJK.ttf", False, False),
                )
                tl_mod.change_language("arabic")
                self.assertEqual(prefs.language, "arabic")
                self.assertTrue(mock_cfg.rtl)
                self.assertEqual(def_style.shaper, "harfbuzz")
                self.assertEqual(def_style.font, "tl/arabic/fonts/NotoKufiArabic-Regular.ttf")
            finally:
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                for k, old_v in saved_sys.items():
                    if old_v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = old_v


class Batch1HardeningRegressionTests(unittest.TestCase):
    """اختبارات انحدار الحزمة 1 (التشبيك المتداخل، الحماية، النسخ الاحتياطي، RPG Maker، و Godot RSRC)."""

    def test_shaper_nested_and_multiline_tags(self) -> None:
        import re as _re

        # 1. وسوم متداخلة من أنواع مختلفة وموحدة بدون تسريب \uE000TAG0\uE001
        nested_samples = [
            "[b]<color=red>مرحبا</color> بكم[/b]",
            "<color=#fff>أ <color=#f00>ب</color> ج</color>",
            "[ff0000][b]مرحبا[/b][-]",
            "{color=#f00}[b]مرحبا[/b]{/color}",
        ]
        for sample in nested_samples:
            out = process_text(sample)
            self.assertNotIn("\uE000", out, f"Sentinel leaked for: {sample}")
            self.assertNotIn("\uE001", out, f"Sentinel leaked for: {sample}")
            self.assertNotRegex(out, r"[\u0621-\u064A]", f"Unshaped Arabic in: {sample}")
            self.assertIn("ﺎﺒﺣﺮﻣ" if "مرحبا" in sample else "ﺏ", out)

        self.assertIn("<color=red>", process_text("[b]<color=red>مرحبا</color> بكم[/b]"))
        self.assertIn("</color>", process_text("[b]<color=red>مرحبا</color> بكم[/b]"))
        self.assertIn("[b]", process_text("[b]<color=red>مرحبا</color> بكم[/b]"))
        self.assertIn("[/b]", process_text("[b]<color=red>مرحبا</color> بكم[/b]"))

        # 2. وسوم متعددة الأسطر منفصلة لا تبتلع السطور بينها
        ml_paired_cases = [
            ("<color=red>مرحبا</color>\n<color=red>بالعالم</color>", "<color=red>", "</color>"),
            ("[b]أهلاً[/b]\n[b]بك[/b]", "[b]", "[/b]"),
            ("{color=#f00}أهلاً{/color}\n{color=#f00}بك{/color}", "{color=#f00}", "{/color}"),
            ("<Bold>أهلاً</>\n<Bold>بك</>", "<Bold>", "</>"),
        ]
        for sample, open_t, close_t in ml_paired_cases:
            out = process_text(sample)
            lines = out.split("\n")
            self.assertEqual(len(lines), 2)
            for ln in lines:
                self.assertTrue(ln.startswith(open_t), f"Line broken: {ln!r}")
                self.assertTrue(ln.endswith(close_t), f"Line broken: {ln!r}")
                self.assertNotIn(f"{open_t}{close_t}", ln)
                self.assertNotRegex(ln, r"[\u0621-\u064A]")

        # 3. وسم حقيقي محيط بكامل النص متعدد الأسطر (بما في ذلك بدون خصائص مثل <b>)
        wrapped_bold = process_text("<b>سطر أول\nسطر ثاني</b>")
        self.assertTrue(wrapped_bold.startswith("<b>"))
        self.assertTrue(wrapped_bold.endswith("</b>"))
        self.assertIn("\n", wrapped_bold)
        self.assertFalse(_re.search(r"[\u0621-\u064A]", wrapped_bold))

        wrapped_ue = process_text("<Style><b>سطر أول</b>\nسطر ثاني</>")
        self.assertTrue(wrapped_ue.startswith("<Style>"))
        self.assertTrue(wrapped_ue.endswith("</>"))
        self.assertIn("<b>", wrapped_ue)
        self.assertIn("</b>", wrapped_ue)
        self.assertFalse(_re.search(r"[\u0621-\u064A]", wrapped_ue))

    def test_protector_hardening_angles_printf_flags_and_unmask(self) -> None:
        import re as _re

        # 1. عدم اصطياد مقارنات الرياضيات والزخارف كوسوم
        for plain in (
            "HP < 50 means weak, > 100",
            "<<< Press Start >>>",
            "a<b and c>d",
            "50% discount on all items",
        ):
            m = mask_line(plain)
            self.assertEqual(m.placeholders, [], f"False placeholder on: {plain}")
            self.assertEqual(m.masked, plain)

        # بقاء الوسوم الحقيقية محمية
        rich = mask_line('<img src="a" /><br /> <#00FF00><b>Hi</b>')
        self.assertEqual(
            rich.placeholders,
            ['<img src="a" />', "<br />", "<#00FF00>", "<b>", "</b>"],
        )

        # 2. محددات طول printf في C/C++
        fmt = mask_line("Score: %lld / %llu (%zu, %I64d, %08llx) 50% off")
        self.assertEqual(fmt.placeholders, ["%lld", "%llu", "%zu", "%I64d", "%08llx"])

        # 3. منع تداخل استعادة المتغيرات على مرحلتين ([1] داخل [slot[1]])
        unmasked_nested, repairs_nested = unmask_line(
            "[[[0]]] مرحبا", ["[slot[1]]", "{val}"], "", ""
        )
        self.assertEqual(repairs_nested, 1)
        self.assertEqual(unmasked_nested, "[slot[1]] مرحبا {val}")
        self.assertEqual(verify_placeholders(["[slot[1]]", "{val}"], unmasked_nested), [])

        # 4. أرقام هندية داخل [[[٠]]] مع وجود [0] حرفي
        out_ar_digit, _ = unmask_line("القيمة [[[٠]]] وخيار [0]", ["{x}"], "", "")
        self.assertEqual(out_ar_digit, "القيمة {x} وخيار [0]")

        # 5. تكرار [0] حرفي مع حذف [[[0]]] لا يسرب [[[0]]] خام
        out_dup, _ = unmask_line("خيار [0] أو [0]", ["{x}"], "", "")
        self.assertNotIn("[[[", out_dup)
        self.assertIn("{x}", out_dup)
        self.assertIn("[0]", out_dup)

        # 6. حفظ رايات extra_re مثل re.IGNORECASE دون إفساد PLACEHOLDER_RE
        extra = _re.compile(r"\{tag\}", _re.IGNORECASE)
        m_flags = mask_line("Hello {TAG} and <color=Red>", extra_re=extra)
        self.assertEqual(m_flags.placeholders, ["{TAG}", "<color=Red>"])

    def test_backup_bak_lifecycle_moved_copied_and_partial_oserror(self) -> None:
        from core import backup as backup_mod

        with tempfile.TemporaryDirectory() as tmp:
            # 1. دورة حياة .bak عبر تحديث اللعبة (v1 -> rollback -> v2 -> translate -> rollback)
            g_ver = os.path.join(tmp, "VersionedGame")
            os.makedirs(g_ver)
            target = os.path.join(g_ver, "lang.json")
            with open(target, "w", encoding="utf-8") as f:
                f.write('{"play": "Play v1"}')

            BackupManager.backup_file(g_ver, target)
            with open(target, "w", encoding="utf-8") as f:
                f.write('{"play": "العب v1"}')
            BackupManager.rollback(g_ver)
            self.assertFalse(os.path.exists(target + ".bak"))
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"play": "Play v1"}')

            # تحديث اللعبة إلى v2
            with open(target, "w", encoding="utf-8") as f:
                f.write('{"play": "Play v2"}')
            BackupManager.backup_file(g_ver, target)
            with open(target, "w", encoding="utf-8") as f:
                f.write('{"play": "العب v2"}')
            BackupManager.rollback(g_ver)
            with open(target, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"play": "Play v2"}')

            # 2. نقل المجلد (Move) ونسخ المجلد (Copy)
            g_orig = os.path.join(tmp, "GameOrig")
            os.makedirs(g_orig)
            orig_file = os.path.join(g_orig, "ui.json")
            with open(orig_file, "w", encoding="utf-8") as f:
                f.write('{"k": "Original English"}')
            BackupManager.backup_file(g_orig, orig_file)
            with open(orig_file, "w", encoding="utf-8") as f:
                f.write('{"k": "نص عربي"}')

            g_copy = os.path.join(tmp, "GameCopy")
            shutil.copytree(g_orig, g_copy)
            copy_summary = BackupManager.get_backup_summary(g_copy)
            self.assertTrue(copy_summary["has_backup"])
            _, copy_warns = BackupManager.rollback(g_copy)
            self.assertEqual(copy_warns, [])
            with open(os.path.join(g_copy, "ui.json"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"k": "Original English"}')
            # المجلد الأصلي لم يتأثر نهائياً بعملية استرجاع النسخة المنسوخة
            with open(orig_file, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"k": "نص عربي"}')

            g_moved = os.path.join(tmp, "GameMoved")
            shutil.move(g_orig, g_moved)
            self.assertTrue(BackupManager.get_backup_summary(g_moved)["has_backup"])
            _, moved_warns = BackupManager.rollback(g_moved)
            self.assertEqual(moved_warns, [])
            with open(os.path.join(g_moved, "ui.json"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), '{"k": "Original English"}')

            # 3. استكمال الاسترجاع وحذف created_files عند فشل OSError لملف واحد
            g_err = os.path.join(tmp, "PartialErrGame")
            os.makedirs(g_err)
            f_a = os.path.join(g_err, "a.json")
            f_b = os.path.join(g_err, "b.json")
            f_created = os.path.join(g_err, "extra.txt")
            with open(f_a, "w", encoding="utf-8") as f:
                f.write("origA")
            with open(f_b, "w", encoding="utf-8") as f:
                f.write("origB")
            BackupManager.backup_file(g_err, f_a)
            BackupManager.backup_file(g_err, f_b)
            with open(f_a, "w", encoding="utf-8") as f:
                f.write("arA")
            with open(f_b, "w", encoding="utf-8") as f:
                f.write("arB")
            with open(f_created, "w", encoding="utf-8") as f:
                f.write("added")
            BackupManager.register_created_file(g_err, f_created)

            real_copy = backup_mod.atomic_copy_file

            def flaky_copy(src, dst, tmp_suffix=".tmp"):
                if os.path.basename(dst) == "a.json" and tmp_suffix == backup_mod.RESTORE_TMP_SUFFIX:
                    raise PermissionError("locked by game")
                return real_copy(src, dst, tmp_suffix=tmp_suffix)

            with patch.object(backup_mod, "atomic_copy_file", side_effect=flaky_copy):
                restored, warns = BackupManager.rollback(g_err)

            self.assertTrue(any("b.json" in r for r in restored))
            self.assertTrue(any("extra.txt" in r for r in restored))
            self.assertTrue(any("a.json" in w for w in warns))
            with open(f_b, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "origB")
            self.assertFalse(os.path.exists(f_created))
            manifest_after = BackupManager.load_manifest(g_err)
            self.assertIn("a.json", manifest_after["files"])
            self.assertNotIn("b.json", manifest_after["files"])

    def test_rpgmaker_encryption_key_and_root_keys(self) -> None:
        from engines.rpgmaker.scanner import is_translatable_value as rpgm_translatable

        self.assertFalse(rpgm_translatable("encryptionKey", "9f86d081884c7d659a2feaa0c55ad015"))
        self.assertFalse(rpgm_translatable("encryptionKey", "af86d081884c7d659a2feaa0c55ad015"))
        self.assertFalse(rpgm_translatable("title1Name", "Title Screen"))
        self.assertFalse(rpgm_translatable("battleback1Name", "Grassland Arena"))
        self.assertFalse(rpgm_translatable("parallaxName", "Night Sky"))
        self.assertTrue(rpgm_translatable("gameTitle", "Heroic Quest"))

    def test_godot_rsrc_real_spec_variant_ids(self) -> None:
        from engines.godot.pck_parser import (
            RSRC_MAGIC,
            extract_translation_rsrc_details,
            patch_godot_translation_rsrc_blob,
        )

        def pack_str(s: str) -> bytes:
            raw = s.encode("utf-8") + b"\x00"
            return struct.pack("<I", len(raw)) + raw

        def build_spec_rsrc(mode: str) -> bytes:
            # Godot 4 real Variant IDs: STRING=5, DICTIONARY=26, PACKED_STRING_ARRAY=34
            hdr = bytearray()
            hdr.extend(RSRC_MAGIC)
            hdr.extend(struct.pack("<IIIII", 0, 0, 4, 2, 4))
            hdr.extend(pack_str("Translation"))
            hdr.extend(struct.pack("<Q", 0))
            hdr.extend(struct.pack("<I", 0))
            hdr.extend(struct.pack("<Q", 0))
            hdr.extend(b"\x00" * (11 * 4))
            hdr.extend(struct.pack("<I", 2))
            hdr.extend(pack_str("locale"))
            hdr.extend(pack_str("messages"))
            hdr.extend(struct.pack("<II", 0, 1))
            hdr.extend(pack_str("local://1"))
            ofs_pos = len(hdr)
            hdr.extend(struct.pack("<Q", 0))
            struct.pack_into("<Q", hdr, ofs_pos, len(hdr))

            body = bytearray()
            body.extend(pack_str("Translation"))
            body.extend(struct.pack("<I", 2))
            body.extend(struct.pack("<II", 0, 5))
            body.extend(pack_str("en"))
            if mode == "dict":
                body.extend(struct.pack("<II", 1, 26))
                body.extend(struct.pack("<I", 2))
                for k, v in (("PLAY", "Play Game"), ("QUIT", "Quit")):
                    body.extend(struct.pack("<I", 5))
                    body.extend(pack_str(k))
                    body.extend(struct.pack("<I", 5))
                    body.extend(pack_str(v))
            else:
                body.extend(struct.pack("<II", 1, 34))
                body.extend(struct.pack("<I", 4))
                for s in ("PLAY", "Play Game", "QUIT", "Quit"):
                    body.extend(pack_str(s))
            body.extend(RSRC_MAGIC)
            return bytes(hdr) + bytes(body)

        dict_blob = build_spec_rsrc("dict")
        dict_det = extract_translation_rsrc_details(dict_blob)
        self.assertIsNotNone(dict_det)
        self.assertEqual(dict_det["entries"], [("PLAY", "Play Game"), ("QUIT", "Quit")])
        patched_dict = patch_godot_translation_rsrc_blob(
            dict_blob, {0: "ابدأ اللعبة"}, target_locale="ar"
        )
        self.assertIsNotNone(patched_dict)
        re_dict = extract_translation_rsrc_details(patched_dict)
        self.assertEqual(re_dict["entries"], [("PLAY", "ابدأ اللعبة"), ("QUIT", "Quit")])
        self.assertIn(struct.pack("<II", 1, 26), patched_dict)

        psa_blob = build_spec_rsrc("psa")
        psa_det = extract_translation_rsrc_details(psa_blob)
        self.assertIsNotNone(psa_det)
        self.assertEqual(psa_det["entries"], [("PLAY", "Play Game"), ("QUIT", "Quit")])
        patched_psa = patch_godot_translation_rsrc_blob(
            psa_blob, {1: "خروج"}, target_locale="ar"
        )
        self.assertIsNotNone(patched_psa)
        re_psa = extract_translation_rsrc_details(patched_psa)
        self.assertEqual(re_psa["entries"], [("PLAY", "Play Game"), ("QUIT", "خروج")])
        self.assertIn(struct.pack("<II", 1, 34), patched_psa)


class UnityFontMetricsAndFamilyRegressionTests(unittest.TestCase):
    @staticmethod
    def _read_ttf_family_and_hhea(ttf_path: str):
        with open(ttf_path, "rb") as f:
            data = f.read()
        num_tables = struct.unpack(">H", data[4:6])[0]
        tables = {}
        for i in range(num_tables):
            tag, _cs, off, ln = struct.unpack(">4sIII", data[12 + i * 16 : 28 + i * 16])
            tables[tag] = (off, ln)

        head_off, _ = tables[b"head"]
        upem = struct.unpack(">H", data[head_off + 18 : head_off + 20])[0]
        hhea_off, _ = tables[b"hhea"]
        ascender, descender, _line_gap = struct.unpack(">hhh", data[hhea_off + 4 : hhea_off + 10])

        name_off, _ = tables[b"name"]
        _fmt, count, str_off = struct.unpack(">HHH", data[name_off : name_off + 6])
        storage_base = name_off + str_off
        win_family = None
        for i in range(count):
            plat, enc, lang, nid, length, off = struct.unpack(
                ">HHHHHH", data[name_off + 6 + i * 12 : name_off + 18 + i * 12]
            )
            if nid == 1 and plat == 3 and enc in (1, 10):
                val = data[storage_base + off : storage_base + off + length].decode(
                    "utf-16-be", errors="ignore"
                ).strip("\x00 ")
                if lang == 0x0409 or win_family is None:
                    win_family = val
                    if lang == 0x0409:
                        break
        return win_family, upem, ascender, descender

    def test_runtime_injector_font_family_and_faceinfo_normalization(self) -> None:
        cs_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "injectors",
                "unity_runtime",
                "ArabicRuntimeInjector.cs",
            )
        )
        with open(cs_path, "r", encoding="utf-8") as f:
            src = f.read()

        for symbol in (
            "NormalizeArabicFaceInfo",
            "NormalizeNativeTmpFaceInfo",
            "ReadTtfFamilyNames",
            "GetBundledArabicFontFamilies",
        ):
            self.assertIn(symbol, src)

        self.assertIn("ps.Length == 8", src)
        self.assertIn("ps[0].ParameterType == typeof(uint)", src)
        self.assertNotIn(
            'typeof(FontEngine).GetMethod(\n                "TryAddGlyphToTexture"',
            src,
        )

        # No hardcoded "IBM Plex Sans Arabic" lookup arrays outside GetBundledArabicFontFamilies fallback
        occurrences = [
            idx + 1
            for idx, line in enumerate(src.splitlines())
            if "IBM Plex Sans Arabic" in line
        ]
        self.assertEqual(len(occurrences), 1, f"Unexpected hardcoded font family lines: {occurrences}")

    def test_bundled_fonts_name_tables_and_metric_thresholds(self) -> None:
        fonts_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "assets", "fonts")
        )
        expected = {
            "NotoKufiArabic-Regular.ttf": ("Noto Kufi Arabic", True),
            "IBMPlexSansArabic-Regular.ttf": ("IBM Plex Sans Arabic", True),
            "NotoSansArabic-Regular.ttf": ("Noto Sans Arabic", True),
            "Vazirmatn-Regular.ttf": ("Vazirmatn", True),
            "Amiri-Regular.ttf": ("Amiri", True),
        }
        for filename, (exp_family, exp_tall) in expected.items():
            ttf_path = os.path.join(fonts_dir, filename)
            self.assertTrue(os.path.isfile(ttf_path), ttf_path)
            family, upem, asc, desc = self._read_ttf_family_and_hhea(ttf_path)
            self.assertEqual(family, exp_family, filename)
            span_ratio = (asc - desc) / float(upem)
            if exp_tall:
                self.assertGreater(span_ratio, 1.30, filename)

    def test_compile_il2cpp_with_font_normalization_and_ttf_reader(self) -> None:
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        with tempfile.TemporaryDirectory() as tmp:
            engine = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="IL2CPP",
                managed_dir=None,
                has_tmp=True,
                has_ugui=True,
            )
            out_dll = os.path.join(tmp, "ArabicRuntimeInjector_il2cpp.dll")
            ok, msg = UnityInjector().compile_il2cpp_injector(engine, out_dll)
            self.assertTrue(ok, msg)
            self.assertTrue(os.path.isfile(out_dll))
            with open(out_dll, "rb") as f:
                self.assertEqual(f.read(2), b"MZ")


class Batch2UnityStabilityRegressionTests(unittest.TestCase):
    def test_unity6_merged_tmp_detection_and_compilation(self) -> None:
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        core_stub_cs = r"""
using System;
namespace UnityEngine
{
    public enum HideFlags { None = 0, DontSave = 52, HideAndDontSave = 61 }
    public enum RuntimeInitializeLoadType { AfterSceneLoad = 0 }
    [AttributeUsage(AttributeTargets.Method)]
    public sealed class RuntimeInitializeOnLoadMethodAttribute : Attribute
    {
        public RuntimeInitializeOnLoadMethodAttribute(RuntimeInitializeLoadType t) {}
    }
    public enum TextureFormat { Alpha8 = 1 }
    public struct Color32 { public byte r, g, b, a; }
    public enum KeyCode { None = 0 }
    public class Object
    {
        public HideFlags hideFlags { get; set; }
        public string name { get; set; }
        public static void DontDestroyOnLoad(Object target) {}
        public static void Destroy(Object obj) {}
    }
    public class Component : Object { public GameObject gameObject { get { return null; } } }
    public class MonoBehaviour : Component {}
    public class ScriptableObject : Object
    {
        public static T CreateInstance<T>() where T : ScriptableObject, new() { return new T(); }
    }
    public sealed class GameObject : Object
    {
        public GameObject(string name) {}
        public bool activeInHierarchy { get { return true; } }
        public T AddComponent<T>() where T : Component, new() { return new T(); }
    }
    public sealed class Camera : Component
    {
        public delegate void CameraCallback(Camera cam);
        public static event CameraCallback onPreRender;
    }
    public static class Application
    {
        public static string dataPath { get { return string.Empty; } }
        public static string streamingAssetsPath { get { return string.Empty; } }
        public static event Action onBeforeRender;
    }
    public static class Time { public static int frameCount { get { return 1; } } }
    public static class Resources
    {
        public static T[] FindObjectsOfTypeAll<T>() where T : Object { return new T[0]; }
        public static Object[] FindObjectsOfTypeAll(Type t) { return new Object[0]; }
    }
    public sealed class Font : Object
    {
        public Font(string name) {}
        public static Font CreateDynamicFontFromOSFont(string[] names, int size) { return null; }
        public bool HasCharacter(char c) { return false; }
    }
    public sealed class Texture2D : Object
    {
        public Texture2D(int w, int h, TextureFormat fmt, bool mip) {}
        public void SetPixels32(Color32[] cols) {}
        public void Apply(bool u, bool r) {}
    }
    public sealed class Shader : Object { public static Shader Find(string n) { return null; } }
    public sealed class Material : Object
    {
        public Shader shader { get { return null; } }
        public Material(Shader s) {}
        public void SetTexture(int id, Texture2D tex) {}
        public void SetFloat(int id, float v) {}
    }
}
"""
        # Unity 6 merges TMPro inside UnityEngine.UI.dll (no Unity.TextMeshPro.dll).
        u6_ui_stub_cs = r"""
using System.Collections.Generic;
using UnityEngine;
namespace UnityEngine.TextCore
{
    public struct FaceInfo {}
    public struct GlyphRect { public GlyphRect(int x, int y, int w, int h) {} }
    public class Glyph { public int atlasIndex { get; set; } }
}
namespace UnityEngine.TextCore.LowLevel
{
    public enum GlyphRenderMode { SDFAA = 4165 }
    public enum GlyphPackingMode { BestShortSideFit = 0 }
    public enum FontEngineError { Success = 0 }
    public static class FontEngine
    {
        public static FontEngineError InitializeFontEngine() { return FontEngineError.Success; }
        public static FontEngineError LoadFontFace(string p, int pt) { return FontEngineError.Success; }
        public static FontEngineError LoadFontFace(byte[] b, int pt) { return FontEngineError.Success; }
        public static bool TryAddGlyphToTexture(uint idx, int pad, GlyphPackingMode m, List<GlyphRect> f, List<GlyphRect> u, GlyphRenderMode r, Texture2D t, out Glyph g) { g = new Glyph(); return true; }
        public static void ResetAtlasTexture(Texture2D t) {}
        public static FaceInfo GetFaceInfo() { return new FaceInfo(); }
        public static bool TryGetGlyphIndex(uint cp, out uint idx) { idx = 0; return false; }
    }
}
namespace UnityEngine.UI
{
    public class Text : Component { public string text { get; set; } public Font font { get; set; } }
}
namespace TMPro
{
    using UnityEngine.TextCore;
    using UnityEngine.TextCore.LowLevel;
    public enum AtlasPopulationMode { Static = 0, Dynamic = 1 }
    public class TMP_Character
    {
        public TMP_Character() {}
        public TMP_Character(uint u, Glyph g) {}
    }
    public class TMP_FontAsset : ScriptableObject
    {
        public List<Glyph> glyphTable { get; set; }
        public List<TMP_Character> characterTable { get; set; }
        public Dictionary<uint, TMP_Character> characterLookupTable { get; set; }
        public Texture2D atlasTexture { get { return null; } }
        public Texture2D[] atlasTextures { get; set; }
        public Material material { get; set; }
        public FaceInfo faceInfo { get; set; }
        public AtlasPopulationMode atlasPopulationMode { get; set; }
        public float normalStyle { get { return 0f; } }
        public float boldStyle { get { return 0f; } }
        public static TMP_FontAsset CreateFontAsset(Font f) { return null; }
        public static TMP_FontAsset CreateFontAsset(Font f, int s, int p, GlyphRenderMode r, int w, int h, AtlasPopulationMode m) { return null; }
        public bool TryAddCharacters(uint[] c) { return true; }
        public bool TryAddCharacters(uint[] c, out uint[] m) { m = null; return true; }
        public void ReadFontAssetDefinition() {}
    }
    public class TMP_Settings
    {
        public static TMP_Settings instance { get { return null; } }
        public static List<TMP_FontAsset> fallbackFontAssets { get { return null; } }
    }
    public class TMP_Text : Component
    {
        public string text { get; set; }
        public TMP_FontAsset font { get; set; }
        public void SetText(string sourceText) {}
        public void SetText(string sourceText, bool syncTextInputBox) {}
        public void ForceMeshUpdate() {}
        public void ForceMeshUpdate(bool i) {}
        public void SetAllDirty() {}
    }
    public class TextMeshProUGUI : TMP_Text {}
    public static class ShaderUtilities
    {
        public static Shader ShaderRef_MobileSDF { get { return null; } }
        public static int ID_MainTex = 1;
        public static int ID_TextureWidth = 2;
        public static int ID_TextureHeight = 3;
        public static int ID_GradientScale = 4;
        public static int ID_WeightNormal = 5;
        public static int ID_WeightBold = 6;
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            mono_dir = os.path.join(tmp, "Unity6Mono")
            managed = os.path.join(mono_dir, "MyGame_Data", "Managed")
            os.makedirs(managed)
            with open(os.path.join(mono_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(mono_dir, "MyGame_Data", "globalgamemanagers"), "wb") as f:
                f.write(build_unity_serialized_file_blob([], unity_version="6000.0.12f1", version=23))

            fx_dir = os.path.dirname(csc)
            for fx_dll in ("mscorlib.dll", "System.dll", "System.Core.dll"):
                shutil.copy2(os.path.join(fx_dir, fx_dll), os.path.join(managed, fx_dll))
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            core_cs = os.path.join(tmp, "Core.cs")
            ui_cs = os.path.join(tmp, "UI.cs")
            with open(core_cs, "w", encoding="utf-8") as f:
                f.write(core_stub_cs)
            with open(ui_cs, "w", encoding="utf-8") as f:
                f.write(u6_ui_stub_cs)

            core_dll = os.path.join(managed, "UnityEngine.CoreModule.dll")
            ui_dll = os.path.join(managed, "UnityEngine.UI.dll")
            p1 = subprocess.run([csc, "/nologo", "/target:library", f"/out:{core_dll}", core_cs], capture_output=True, text=True)
            self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
            p2 = subprocess.run([csc, "/nologo", "/target:library", f"/r:{core_dll}", f"/out:{ui_dll}", ui_cs], capture_output=True, text=True)
            self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
            self.assertFalse(os.path.exists(os.path.join(managed, "Unity.TextMeshPro.dll")))

            eng = UnityDetector().detect(mono_dir)
            self.assertEqual(eng.scripting_backend, "Mono")
            self.assertTrue(eng.has_ugui)
            self.assertTrue(eng.has_tmp)

            out_dll = os.path.join(managed, "ArabicRuntimeInjector.dll")
            ok, msg = UnityInjector().compile_injector(eng, out_dll, include_input_utils=False)
            self.assertTrue(ok, msg)
            with open(out_dll, "rb") as f:
                dll_bytes = f.read()
            self.assertIn(b"Hook_TmpSetText", dll_bytes)
            self.assertIn(b"EnsureTmpComponentArabicFallback", dll_bytes)

            # Unity 6 IL2CPP with BepInEx/interop/UnityEngine.UI.dll only
            il2cpp_dir = os.path.join(tmp, "Unity6Il2Cpp")
            interop_dir = os.path.join(il2cpp_dir, "BepInEx", "interop")
            os.makedirs(interop_dir)
            os.makedirs(os.path.join(il2cpp_dir, "MyGame_Data", "il2cpp_data", "Metadata"))
            with open(os.path.join(il2cpp_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(il2cpp_dir, "GameAssembly.dll"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            shutil.copy2(ui_dll, os.path.join(interop_dir, "UnityEngine.UI.dll"))

            eng_il = UnityDetector().detect(il2cpp_dir)
            self.assertEqual(eng_il.scripting_backend, "IL2CPP")
            self.assertTrue(eng_il.has_ugui)
            self.assertTrue(eng_il.has_tmp)

    def test_il2cpp_bepinex6_and_melonloader_real_adapter_compilation(self) -> None:
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        bep_core_cs = r"""
using System;
namespace BepInEx
{
    [AttributeUsage(AttributeTargets.Class)]
    public sealed class BepInPlugin : Attribute
    {
        public BepInPlugin(string guid, string name, string version) {}
    }
}
"""
        bep_il2cpp_cs = r"""
namespace BepInEx.Unity.IL2CPP
{
    public abstract class BasePlugin
    {
        public abstract void Load();
    }
}
"""
        melon_modern_cs = r"""
using System;
namespace MelonLoader
{
    [AttributeUsage(AttributeTargets.Assembly)]
    public sealed class MelonInfoAttribute : Attribute
    {
        public MelonInfoAttribute(Type type, string name, string version, string author) {}
    }
    public abstract class MelonMod
    {
        public virtual void OnInitializeMelon() {}
        public virtual void OnUpdate() {}
    }
}
"""
        melon_legacy_cs = r"""
using System;
namespace MelonLoader
{
    [AttributeUsage(AttributeTargets.Assembly)]
    public sealed class MelonInfoAttribute : Attribute
    {
        public MelonInfoAttribute(Type type, string name, string version, string author) {}
    }
    public abstract class MelonMod
    {
        public virtual void OnApplicationStart() {}
        public virtual void OnUpdate() {}
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            # 1. BepInEx 6 IL2CPP
            bep_game = os.path.join(tmp, "BepInExGame")
            bep_core_dir = os.path.join(bep_game, "BepInEx", "core")
            os.makedirs(bep_core_dir)
            bep_core_cs_p = os.path.join(tmp, "BepCore.cs")
            bep_il_cs_p = os.path.join(tmp, "BepIl2Cpp.cs")
            with open(bep_core_cs_p, "w", encoding="utf-8") as f:
                f.write(bep_core_cs)
            with open(bep_il_cs_p, "w", encoding="utf-8") as f:
                f.write(bep_il2cpp_cs)
            bep_core_dll = os.path.join(bep_core_dir, "BepInEx.Core.dll")
            bep_il_dll = os.path.join(bep_core_dir, "BepInEx.Unity.IL2CPP.dll")
            self.assertEqual(subprocess.run([csc, "/nologo", "/target:library", f"/out:{bep_core_dll}", bep_core_cs_p], capture_output=True).returncode, 0)
            self.assertEqual(subprocess.run([csc, "/nologo", "/target:library", f"/out:{bep_il_dll}", bep_il_cs_p], capture_output=True).returncode, 0)

            eng_bep = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=bep_game,
                architecture="x64",
                scripting_backend="IL2CPP",
                mod_loader="BepInEx",
            )
            bep_out = os.path.join(bep_game, "BepInEx", "plugins", "ArabicRuntimeInjector.dll")
            ok_bep, msg_bep = UnityInjector().compile_il2cpp_injector(eng_bep, bep_out)
            self.assertTrue(ok_bep, msg_bep)
            with open(bep_out, "rb") as f:
                bep_bytes = f.read()
            self.assertIn(b"LingoForgeBepInExPlugin", bep_bytes)
            self.assertIn(b"BepInEx.Unity.IL2CPP", bep_bytes)
            self.assertIn(b"BepInPlugin", bep_bytes)

            # Missing BepInEx core DLLs must fail cleanly rather than emit dead DLL
            eng_bep_missing = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=os.path.join(tmp, "EmptyBepGame"),
                architecture="x64",
                scripting_backend="IL2CPP",
                mod_loader="BepInEx",
            )
            ok_bm, _ = UnityInjector().compile_il2cpp_injector(eng_bep_missing, os.path.join(tmp, "dead_bep.dll"))
            self.assertFalse(ok_bm)

            # 2. MelonLoader modern (OnInitializeMelon) & legacy (OnApplicationStart)
            for tag, ml_src, exp_sym in (
                ("Modern", melon_modern_cs, b"OnInitializeMelon"),
                ("Legacy", melon_legacy_cs, b"OnApplicationStart"),
            ):
                ml_game = os.path.join(tmp, f"MelonGame_{tag}")
                ml_net6 = os.path.join(ml_game, "MelonLoader", "net6")
                os.makedirs(ml_net6)
                ml_cs_p = os.path.join(tmp, f"Melon_{tag}.cs")
                with open(ml_cs_p, "w", encoding="utf-8") as f:
                    f.write(ml_src)
                ml_dll = os.path.join(ml_net6, "MelonLoader.dll")
                self.assertEqual(subprocess.run([csc, "/nologo", "/target:library", f"/out:{ml_dll}", ml_cs_p], capture_output=True).returncode, 0)

                eng_ml = EngineInfo(
                    engine_name="Unity",
                    supported=True,
                    game_dir=ml_game,
                    architecture="x64",
                    scripting_backend="IL2CPP",
                    mod_loader="MelonLoader",
                )
                ml_out = os.path.join(ml_game, "Mods", "ArabicRuntimeInjector.dll")
                ok_ml, msg_ml = UnityInjector().compile_il2cpp_injector(eng_ml, ml_out)
                self.assertTrue(ok_ml, msg_ml)
                with open(ml_out, "rb") as f:
                    ml_bytes = f.read()
                self.assertIn(b"LingoForgeMelonMod", ml_bytes)
                self.assertIn(b"MelonInfoAttribute", ml_bytes)
                self.assertIn(exp_sym, ml_bytes)

    def test_il2cpp_overload_disambiguation_prot_restore_and_gc_safety(self) -> None:
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        cs_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "injectors",
                "unity_runtime",
                "ArabicRuntimeInjector.cs",
            )
        )
        with open(cs_path, "r", encoding="utf-8") as f:
            src = f.read()

        # UNITY-02: strict parameter-type overload disambiguation
        for sym in (
            "il2cpp_class_get_methods",
            "il2cpp_method_get_param_count",
            "il2cpp_method_get_param",
            "FindMethodByParamTypesInHierarchy",
            '"System.String", "System.Int32", "System.Int32", "System.Int32", null, "System.Int32", "System.Int32"',
            '"UnityEngine.Font"',
            '"System.String", "System.Int32"',
        ):
            self.assertIn(sym, src)

        # UNITY-04: VirtualProtect error check + oldProt restoration + RestoreMethodInfoHook
        self.assertIn("RestoreMethodInfoHook", src)
        self.assertIn("if (!VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, 0x04u, out oldProt))", src)
        self.assertIn("VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, oldProt, out dummy);", src)

        # UNITY-06: GC pinning, write barrier, main-thread I2 invocation, concrete List<T> lookup
        for sym in (
            "il2cpp_gchandle_new",
            "il2cpp_gchandle_free",
            "il2cpp_gc_wbarrier_set_field",
            "PinIl2CppObject",
            "WriteIl2CppManagedRef",
            "_objectGetClass(sourcesList)",
            "_objectGetClass(termsList)",
        ):
            self.assertIn(sym, src)
        self.assertNotIn("else if (_store.HasOverrides)\n                    {\n                        Il2CppNativeApi.ApplyNativeI2LocalizationOverrides", src)
        self.assertIn("private delegate IntPtr Il2CppGcHandleNewDelegate", src)
        self.assertIn("private delegate void Il2CppGcHandleFreeDelegate(IntPtr gchandle)", src)
        self.assertIn("if (_hasUpdateTick && unchecked((uint)now - (uint)_lastUpdateTick) < 1000u)", src)

        with tempfile.TemporaryDirectory() as tmp:
            eng = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="IL2CPP",
            )
            out_dll = os.path.join(tmp, "ArabicRuntimeInjector_il2cpp.dll")
            ok, msg = UnityInjector().compile_il2cpp_injector(eng, out_dll)
            self.assertTrue(ok, msg)

    def test_mono_trampoline_detour_live_execution_and_imgui_injected(self) -> None:
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe غير متوفر على هذا النظام")

        cs_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "injectors",
                "unity_runtime",
                "ArabicRuntimeInjector.cs",
            )
        )
        with open(cs_path, "r", encoding="utf-8") as f:
            cs_src = f.read()
        self.assertIn("DoLabel_Injected", cs_src)
        self.assertIn("DoButton_Injected", cs_src)
        self.assertNotIn("BeginOriginalCall", cs_src)
        self.assertNotIn("EndOriginalCall", cs_src)

        unity_2018_stub_cs = r"""
using System;
namespace UnityEngine
{
    public enum HideFlags { None = 0, DontSave = 52, HideAndDontSave = 61 }
    public struct Rect { public float x, y, width, height; }
    public class Object
    {
        public HideFlags hideFlags { get; set; }
        public string name { get; set; }
        public int GetInstanceID() { return 1; }
        public static void DontDestroyOnLoad(Object target) {}
        public static void Destroy(Object obj) {}
    }
    public class Texture : Object {}
    public class Component : Object { public GameObject gameObject { get { return null; } } }
    public class Behaviour : Component {}
    public class MonoBehaviour : Behaviour {}
    public sealed class GameObject : Object
    {
        public GameObject(string name) {}
        public bool activeInHierarchy { get { return true; } }
        public T AddComponent<T>() where T : Component, new() { return new T(); }
    }
    public sealed class Camera : Behaviour {}
    public static class Application
    {
        public static string dataPath { get { return string.Empty; } }
        public static string streamingAssetsPath { get { return string.Empty; } }
    }
    public static class Time { public static int frameCount { get { return 1; } } }
    public static class Resources
    {
        public static Object[] FindObjectsOfTypeAll(Type t) { return new Object[0]; }
        public static Object GetBuiltinResource(Type t, string path) { return null; }
    }
    public sealed class Font : Object
    {
        public Font(string name) {}
        public static Font CreateDynamicFontFromOSFont(string[] names, int size) { return null; }
        public bool HasCharacter(char c) { return false; }
    }
    public sealed class TextMesh : Component { public string text { get; set; } public Font font { get; set; } }
    public sealed class GUIContent
    {
        private static GUIContent s_Text = new GUIContent();
        public GUIContent() {}
        public GUIContent(string text) { this.text = text; }
        public string text { get; set; }
        public string tooltip { get; set; }
        public static GUIContent Temp(string t) { s_Text.text = t; return s_Text; }
    }
    public sealed class GUIStyle { public Font font { get; set; } }
    public sealed class GUISkin : Object
    {
        public Font font { get; set; }
        public GUIStyle box { get; set; }
        public GUIStyle label { get; set; }
        public GUIStyle button { get; set; }
        public GUIStyle toggle { get; set; }
        public GUIStyle textField { get; set; }
        public GUIStyle textArea { get; set; }
        public GUIStyle window { get; set; }
        public GUIStyle[] customStyles { get; set; }
    }
    public sealed class GUILayoutOption {}
    public static class GUILayoutUtility { public static Rect GetRect(GUIContent c, GUIStyle s, GUILayoutOption[] o) { return new Rect(); } }
    public static class GUILayout
    {
        public static bool DoButton(GUIContent c, GUIStyle s, GUILayoutOption[] o) { return false; }
        public static void DoLabel(GUIContent c, GUIStyle s, GUILayoutOption[] o) {}
        public static void DoBox(GUIContent c, GUIStyle s, GUILayoutOption[] o) {}
    }
    public static class GUI
    {
        public static GUISkin skin { get; set; }
        public static void Label(Rect p, GUIContent c, GUIStyle s) {}
        public static bool Button(Rect p, GUIContent c, GUIStyle s) { return false; }
        public static void Box(Rect p, GUIContent c, GUIStyle s) {}
        internal static void DoLabel(Rect p, GUIContent c, IntPtr s) {}
        internal static void DoLabel_Injected(ref Rect p, GUIContent c, IntPtr s) {}
        internal static bool DoButton(Rect p, GUIContent c, IntPtr s) { return false; }
        internal static bool DoButton_Injected(ref Rect p, GUIContent c, IntPtr s) { return false; }
    }
}
"""
        trampoline_harness_cs = r"""
using System;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Threading;
using ArabicTranslatorRuntime;

public sealed class DummyLabel
{
    public int CallCount;
    public string LastValue;

    [MethodImpl(MethodImplOptions.NoInlining)]
    public void SetText(string value)
    {
        Interlocked.Increment(ref CallCount);
        LastValue = "ORIG:" + (value ?? string.Empty);
    }
}

public static class DetourLiveTestMain
{
    [StructLayout(LayoutKind.Sequential)]
    private struct MEMORY_BASIC_INFORMATION
    {
        public IntPtr BaseAddress;
        public IntPtr AllocationBase;
        public uint AllocationProtect;
        public IntPtr RegionSize;
        public uint State;
        public uint Protect;
        public uint Type;
    }

    [DllImport("kernel32.dll")]
    private static extern IntPtr VirtualQuery(IntPtr lpAddress, out MEMORY_BASIC_INFORMATION lpBuffer, UIntPtr dwLength);

    [DllImport("kernel32.dll")]
    private static extern IntPtr VirtualAlloc(IntPtr lpAddress, UIntPtr dwSize, uint flAllocationType, uint flProtect);

    [DllImport("kernel32.dll")]
    private static extern bool VirtualFree(IntPtr lpAddress, UIntPtr dwSize, uint dwFreeType);

    private static volatile int _guard;

    [MethodImpl(MethodImplOptions.NoInlining)]
    private static void Trampoline_SetText(DummyLabel self, string value)
    {
        _guard = 77;
        if (_guard == 88)
        {
            throw new InvalidOperationException("Stub:" + (value ?? string.Empty) + (self == null ? "0" : "1"));
        }
    }

    [MethodImpl(MethodImplOptions.NoInlining)]
    private static void Hook_SetText(DummyLabel self, string value)
    {
        Trampoline_SetText(self, "[HOOK]" + value);
    }

    public static int Main()
    {
        if (!ManagedMethodDetour.IsSupportedDetourArchitecture())
        {
            Console.Error.WriteLine("Unsupported architecture reported");
            return 2;
        }

        // Short-method guard: 0xC3 (ret) and 0x90 0xCC (nop; int3) must be rejected.
        IntPtr shortMem = VirtualAlloc(IntPtr.Zero, new UIntPtr(64u), 0x3000u, 0x04u);
        try
        {
            Marshal.WriteByte(shortMem, 0, 0xC3);
            int copied;
            if (ManagedMethodDetour.TryComputeRelocatablePrologueLength(shortMem, 12, IntPtr.Size == 8, out copied))
            {
                Console.Error.WriteLine("Short ret buffer should have been rejected");
                return 3;
            }
            Marshal.WriteByte(shortMem, 0, 0x90);
            Marshal.WriteByte(shortMem, 1, 0xCC);
            if (ManagedMethodDetour.TryComputeRelocatablePrologueLength(shortMem, 12, IntPtr.Size == 8, out copied))
            {
                Console.Error.WriteLine("Short int3 buffer should have been rejected");
                return 4;
            }
        }
        finally
        {
            VirtualFree(shortMem, UIntPtr.Zero, 0x8000u);
        }

        MethodInfo mTarget = typeof(DummyLabel).GetMethod("SetText");
        MethodInfo mHook = typeof(DetourLiveTestMain).GetMethod("Hook_SetText", BindingFlags.NonPublic | BindingFlags.Static);
        MethodInfo mStub = typeof(DetourLiveTestMain).GetMethod("Trampoline_SetText", BindingFlags.NonPublic | BindingFlags.Static);
        ManagedMethodDetour detour = ManagedMethodDetour.Install(mTarget, mHook, mStub, delegate(string m) { Console.WriteLine(m); });
        if (detour == null || detour.TrampolinePtr == IntPtr.Zero)
        {
            Console.Error.WriteLine("ManagedMethodDetour.Install returned null");
            return 5;
        }

        // Verify W^X: trampoline page is PAGE_EXECUTE_READ (0x20), NOT RWX (0x40).
        MEMORY_BASIC_INFORMATION mbi;
        if (VirtualQuery(detour.TrampolinePtr, out mbi, new UIntPtr((uint)Marshal.SizeOf(typeof(MEMORY_BASIC_INFORMATION)))) == IntPtr.Zero)
        {
            Console.Error.WriteLine("VirtualQuery failed");
            return 6;
        }
        if (mbi.Protect != 0x20u)
        {
            Console.Error.WriteLine("Expected PAGE_EXECUTE_READ (0x20), got 0x" + mbi.Protect.ToString("X"));
            return 7;
        }

        // Concurrent multi-threaded execution through trampoline (zero unpatch/repatch race).
        DummyLabel shared = new DummyLabel();
        Thread[] threads = new Thread[4];
        for (int t = 0; t < threads.Length; t++)
        {
            int tid = t;
            threads[t] = new Thread(delegate()
            {
                for (int i = 0; i < 100; i++)
                {
                    DummyLabel local = new DummyLabel();
                    local.SetText("T" + tid + "_" + i);
                    if (local.LastValue != "ORIG:[HOOK]T" + tid + "_" + i || local.CallCount != 1)
                    {
                        throw new InvalidOperationException("Unexpected value: " + local.LastValue);
                    }
                    shared.SetText("Shared");
                }
            });
            threads[t].Start();
        }
        for (int t = 0; t < threads.Length; t++)
        {
            threads[t].Join();
        }
        if (shared.CallCount != 400 || shared.LastValue != "ORIG:[HOOK]Shared")
        {
            Console.Error.WriteLine("Unexpected shared CallCount=" + shared.CallCount + ", LastValue=" + shared.LastValue);
            return 8;
        }
        Console.WriteLine("TRAMPOLINE_OK");
        return 0;
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            managed = os.path.join(tmp, "U2018Game_Data", "Managed")
            os.makedirs(managed)
            fx_dir = os.path.dirname(csc)
            for fx_dll in ("mscorlib.dll", "System.dll", "System.Core.dll"):
                shutil.copy2(os.path.join(fx_dir, fx_dll), os.path.join(managed, fx_dll))

            stub_cs_p = os.path.join(tmp, "Unity2018Stub.cs")
            with open(stub_cs_p, "w", encoding="utf-8") as f:
                f.write(unity_2018_stub_cs)
            unity_dll = os.path.join(managed, "UnityEngine.dll")
            p_stub = subprocess.run([csc, "/nologo", "/target:library", f"/out:{unity_dll}", stub_cs_p], capture_output=True, text=True)
            self.assertEqual(p_stub.returncode, 0, p_stub.stdout + p_stub.stderr)

            # Verify HAS_IMGUI compile against Unity 2018+ DoLabel_Injected / DoButton_Injected
            eng = EngineInfo(
                engine_name="Unity",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="Mono",
                managed_dir=managed,
            )
            inj_dll = os.path.join(tmp, "ArabicRuntimeInjector.dll")
            ok_inj, msg_inj = UnityInjector().compile_injector(eng, inj_dll, include_input_utils=False)
            self.assertTrue(ok_inj, msg_inj)

            # Compile and execute live W^X trampoline test harness
            harness_cs_p = os.path.join(tmp, "DetourLiveTest.cs")
            with open(harness_cs_p, "w", encoding="utf-8") as f:
                f.write(trampoline_harness_cs)
            exe_p = os.path.join(managed, "DetourLiveTest.exe")
            p_exe = subprocess.run(
                [
                    csc,
                    "/nologo",
                    "/target:exe",
                    "/main:DetourLiveTestMain",
                    "/optimize+",
                    "/noconfig",
                    "/nostdlib",
                    "/define:HAS_IMGUI",
                    f"/r:{os.path.join(managed, 'mscorlib.dll')}",
                    f"/r:{os.path.join(managed, 'System.dll')}",
                    f"/r:{os.path.join(managed, 'System.Core.dll')}",
                    f"/r:{unity_dll}",
                    f"/out:{exe_p}",
                    harness_cs_p,
                    cs_path,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_exe.returncode, 0, p_exe.stdout + p_exe.stderr)
            p_run = subprocess.run([exe_p], capture_output=True, text=True, timeout=30)
            self.assertEqual(p_run.returncode, 0, p_run.stdout + p_run.stderr)
            self.assertIn("TRAMPOLINE_OK", p_run.stdout)

    def test_unity6_addressables_catalog_bin_and_serialized_file_v23_typetree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unity_dir = os.path.join(tmp, "Unity6CatalogBinGame")
            data_dir = os.path.join(unity_dir, "MyGame_Data")
            managed = os.path.join(data_dir, "Managed")
            aa_dir = os.path.join(data_dir, "StreamingAssets", "aa")
            os.makedirs(managed)
            os.makedirs(aa_dir)
            with open(os.path.join(unity_dir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(managed, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ")

            # Addressables 2.x binary catalog.bin with both ASCII and UTF-16LE entries
            bin_payload = bytearray(b"BINCAT\x00\x01")
            bin_payload.extend(b"\x20\x00\x00\x00{Runtime}/StandaloneWindows64/ui_text_en.bundle\x00")
            bin_payload.extend(b"\x01\x00\x00")  # intentionally odd alignment before UTF-16LE
            bin_payload.extend("Assets/Localization/dialogue_strings.bundle".encode("utf-16-le"))
            bin_payload.extend(b"\x00\x00")
            bin_payload.extend(b"Assets/Localization/dialogue_fr.bundle\x00")
            bin_payload.extend(b"Assets/Art/hero_sprites.bundle\x00")
            with open(os.path.join(aa_dir, "catalog.bin"), "wb") as f:
                f.write(bytes(bin_payload))

            eng = UnityDetector().detect(unity_dir)
            self.assertIn("Addressables", eng.localization_systems)

            cat_info = parse_addressables_catalog(eng)
            self.assertIn("ui_text_en.bundle", cat_info.priority_bundles)
            self.assertIn("dialogue_strings.bundle", cat_info.priority_bundles)
            self.assertNotIn("dialogue_fr.bundle", cat_info.priority_bundles)
            self.assertNotIn("hero_sprites.bundle", cat_info.priority_bundles)
            self.assertEqual(cat_info.skip_bundles, set())

            # SerializedFile v23 with enable_type_tree=True
            ta_payload = _pack_aligned_string("Unity6Strings") + _pack_aligned_string(
                json.dumps({"start": "Start Adventure", "options": "Graphics Options", "quit": "Exit Game"})
            )
            mb_payload = (
                struct.pack("<iq", 0, 0)
                + struct.pack("<i", 1)
                + struct.pack("<iq", 0, 77)
                + _pack_aligned_string("QuestDialogue")
                + _pack_aligned_string("Welcome to the sky citadel.")
                + _pack_aligned_string("Seek the lost relic.")
            )
            blob_v23 = build_unity_serialized_file_blob(
                [(1, 49, ta_payload), (2, 114, mb_payload)],
                unity_version="6000.0.12f1",
                version=23,
                enable_type_tree=True,
            )
            self.assertIn(b"mhtt", blob_v23)
            path_v23 = os.path.join(data_dir, "resources_v23.assets")
            with open(path_v23, "wb") as f:
                f.write(blob_v23)

            idx = parse_serialized_file_index_from_file(path_v23)
            self.assertIsNotNone(idx)
            self.assertEqual(idx.version, 23)
            self.assertEqual(len(idx.objects), 2)

            blocks = extract_assets_localization_blocks(path_v23)
            vals = {v for b in blocks for _, _, v in b.entries}
            self.assertIn("Start Adventure", vals)
            self.assertIn("Welcome to the sky citadel.", vals)

            # Corrupting "mhtt" magic in v23 TypeTreeNodeInfoHandler must reject safely (return None)
            bad_v23_path = os.path.join(data_dir, "resources_v23_bad_magic.assets")
            with open(bad_v23_path, "wb") as f:
                f.write(blob_v23.replace(b"mhtt", b"xxxx", 1))
            self.assertIsNone(parse_serialized_file_index_from_file(bad_v23_path))


class HollowKnightAndLegacyTmpRegressionTests(unittest.TestCase):
    """اختبارات انحدار لحل مشاكل Hollow Knight (تقسيم الصفحات، تصفية اللغات، PlayMaker، المسح على مرحلتين، وLegacy TMP)."""

    def test_shaper_preserves_page_and_br_order_and_override_splits_pages(self) -> None:
        from arabic.shaper import bidi_line_visual
        from formats.assets_override_handler import _add_source_mapping

        src = "الصفحة الأولى<page>الصفحة الثانية<br><br/>الصفحة الثالثة<hpage>النهاية"
        shaped = process_text(src)
        parts = shaped.split("<page>")
        self.assertEqual(len(parts), 2)
        self.assertEqual(parts[0], bidi_line_visual("الصفحة الأولى"))
        sub_br = parts[1].split("<br>")
        self.assertEqual(len(sub_br), 2)
        self.assertEqual(sub_br[0], bidi_line_visual("الصفحة الثانية"))
        sub_br2 = sub_br[1].split("<br/>")
        self.assertEqual(len(sub_br2), 2)
        sub_hpage = sub_br2[1].split("<hpage>")
        self.assertEqual(sub_hpage[0], bidi_line_visual("الصفحة الثالثة"))
        self.assertEqual(sub_hpage[1], bidi_line_visual("النهاية"))

        wrapped_src = "<color=#FF0000>سطر أول<br>سطر ثان</color>"
        wrapped_shaped = process_text(wrapped_src)
        self.assertTrue(wrapped_shaped.startswith("<color=#FF0000>"))
        self.assertTrue(wrapped_shaped.endswith("</color>"))
        inner_parts = wrapped_shaped[len("<color=#FF0000>") : -len("</color>")].split("<br>")
        self.assertEqual(inner_parts[0], bidi_line_visual("سطر أول"))
        self.assertEqual(inner_parts[1], bidi_line_visual("سطر ثان"))

        by_source = {}
        _add_source_mapping(by_source, "Page one<page>Page two", "أول<page>ثان")
        self.assertEqual(by_source.get("Page one"), "أول")
        self.assertEqual(by_source.get("Page two"), "ثان")

        _add_source_mapping(by_source, "Line one.<br> Line two.", "سطر أول<br>سطر ثان")
        self.assertEqual(by_source.get("Line one."), "سطر أول")
        self.assertEqual(by_source.get("Line two."), "سطر ثان")

    def test_finalize_primary_blocks_and_non_text_monoscript_filters(self) -> None:
        from engines.unity.assets_extractor import (
            AssetLocalizationBlock,
            _finalize_primary_blocks,
            _is_non_text_monoscript,
        )

        self.assertTrue(_is_non_text_monoscript(("PlayMakerFSM", "", "Assembly-CSharp")))
        self.assertTrue(_is_non_text_monoscript(("tk2dSprite", "", "Assembly-CSharp")))
        self.assertTrue(_is_non_text_monoscript(("LocalizationSettings", "", "Assembly-CSharp")))
        self.assertTrue(_is_non_text_monoscript(("FsmState", "HutongGames.PlayMaker", "PlayMaker")))
        self.assertFalse(_is_non_text_monoscript(("DialogueBox", "", "Assembly-CSharp")))

        blocks = [
            AssetLocalizationBlock("r.assets", "EN_MainMenu", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "EN_Elderbug", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "ES_Elderbug", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "FR_MainMenu", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "DE_Ghosts", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "BP_Prompts", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "SC_UI", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "JP_UI", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "Notes_Elderbug", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "Word Count_Titles", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "OLD ZH_UI", "TextAsset:xml", []),
            AssetLocalizationBlock("r.assets", "UGUI_resources", "UGUI:Text", []),
        ]
        filtered = _finalize_primary_blocks(blocks)
        names = [b.block_name for b in filtered]
        self.assertEqual(names, ["EN_MainMenu", "EN_Elderbug", "UGUI_resources"])

        # Non-prefixed games without EN_* blocks keep neutral TextAssets & dev-looking neutral names
        neutral_blocks = [
            AssetLocalizationBlock("r.assets", "Dialogues", "TextAsset:json", []),
            AssetLocalizationBlock("r.assets", "Notes_Guide", "TextAsset:txt", []),
            AssetLocalizationBlock("r.assets", "French", "TextAsset:json", []),
        ]
        neutral_filtered = _finalize_primary_blocks(neutral_blocks)
        self.assertEqual([b.block_name for b in neutral_filtered], ["Dialogues", "Notes_Guide"])

    def test_two_phase_priority_scan_skips_scenes_when_centralized_db_present(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            def _make_two_phase_game(name: str, resources_count: int) -> str:
                gdir = os.path.join(tmp, name)
                ddir = os.path.join(gdir, "MyGame_Data")
                mdir = os.path.join(ddir, "Managed")
                os.makedirs(mdir)
                with open(os.path.join(gdir, "MyGame.exe"), "wb") as f:
                    f.write(_make_minimal_x64_pe())
                with open(os.path.join(mdir, "Assembly-CSharp.dll"), "wb") as f:
                    f.write(b"MZ")

                # resources.assets with centralized TextAsset JSON
                entries_dict = {
                    f"k_{i}": f"Welcome traveler number {i} to the ancient hollow kingdom."
                    for i in range(resources_count)
                }
                entries_dict.update(
                    {
                        "new_game": "New Game",
                        "continue": "Continue",
                        "options": "Options",
                        "settings": "Settings",
                        "audio": "Audio",
                        "graphics": "Graphics",
                        "save": "Save",
                        "load": "Load",
                        "quit": "Quit",
                        "exit": "Exit",
                        "credits": "Credits",
                    }
                )
                res_blob = build_unity_serialized_file_blob(
                    [
                        (
                            1,
                            49,
                            _pack_aligned_string("EN_Strings")
                            + _pack_aligned_string(json.dumps(entries_dict)),
                        )
                    ]
                )
                with open(os.path.join(ddir, "resources.assets"), "wb") as f:
                    f.write(res_blob)

                # Create 35 level files (level0..level34)
                for lvl in range(35):
                    lvl_blob = build_unity_serialized_file_blob(
                        [
                            (
                                10 + lvl,
                                114,
                                struct.pack("<iq", 0, 0)
                                + struct.pack("<i", 1)
                                + struct.pack("<iq", 0, 99)
                                + _pack_aligned_string(f"RoomDialogue_{lvl}")
                                + _pack_aligned_string(f"Ancient inscription inside chamber {lvl}.")
                                + _pack_aligned_string(f"Proceed carefully through gate {lvl}.")
                                + _pack_aligned_string(f"Beware the lurking guardian {lvl}."),
                            )
                        ]
                    )
                    with open(os.path.join(ddir, f"level{lvl}"), "wb") as f:
                        f.write(lvl_blob)
                return gdir

            g_central = _make_two_phase_game("CentralizedGame", 120)
            eng_c = UnityDetector().detect(g_central)
            cands_c, _ = UnityLanguageScanner().scan(eng_c, deep_scan=True)
            rels_c = {c.relative_path.replace("\\", "/") for c in cands_c}
            self.assertIn("MyGame_Data/resources.assets", rels_c)
            self.assertIn("MyGame_Data/level0", rels_c)
            self.assertNotIn("MyGame_Data/level15", rels_c)
            self.assertNotIn("MyGame_Data/level34", rels_c)

            g_small = _make_two_phase_game("NoCentralizedGame", 5)
            eng_s = UnityDetector().detect(g_small)
            cands_s, _ = UnityLanguageScanner().scan(eng_s, deep_scan=True)
            rels_s = {c.relative_path.replace("\\", "/") for c in cands_s}
            self.assertIn("MyGame_Data/level15", rels_s)
            self.assertIn("MyGame_Data/level34", rels_s)

    def test_has_textcore_without_use_tmp_compiles_legacy_tmp_support(self) -> None:
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe not available")

        with tempfile.TemporaryDirectory() as tmp:
            gdir = os.path.join(tmp, "LegacyTmpGame")
            ddir = os.path.join(gdir, "MyGame_Data")
            mdir = os.path.join(ddir, "Managed")
            os.makedirs(mdir)
            with open(os.path.join(gdir, "MyGame.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())

            mscorlib = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\mscorlib.dll"
            sys_dll = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\System.dll"
            sys_core = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\System.Core.dll"
            for src in (mscorlib, sys_dll, sys_core):
                if os.path.isfile(src):
                    shutil.copy2(src, os.path.join(mdir, os.path.basename(src)))

            core_cs = os.path.join(tmp, "UnityEngine.CoreModule.cs")
            with open(core_cs, "w", encoding="utf-8") as f:
                f.write(
                    """
namespace UnityEngine {
    public enum HideFlags { None = 0, DontSave = 52, HideAndDontSave = 61 }
    public enum RuntimeInitializeLoadType { AfterSceneLoad = 0 }
    public enum TextureFormat { Alpha8 = 1 }
    public struct Color32 { public byte r, g, b, a; }
    public sealed class RuntimeInitializeOnLoadMethodAttribute : System.Attribute {
        public RuntimeInitializeOnLoadMethodAttribute(RuntimeInitializeLoadType t) {}
    }
    public class Object {
        public string name { get; set; }
        public HideFlags hideFlags { get; set; }
        public int GetInstanceID() { return 1; }
        public static void DontDestroyOnLoad(Object o) {}
        public static void Destroy(Object o) {}
    }
    public class ScriptableObject : Object {
        public static ScriptableObject CreateInstance(System.Type t) { return null; }
        public static T CreateInstance<T>() where T : ScriptableObject { return default(T); }
    }
    public class Component : Object {
        public GameObject gameObject { get { return null; } }
        public Component transform { get { return this; } }
    }
    public class MonoBehaviour : Component {}
    public class GameObject : Object {
        public GameObject(string n) {}
        public bool activeInHierarchy { get { return true; } }
        public T AddComponent<T>() where T : Component { return default(T); }
    }
    public class Camera : Component {
        public static System.Action<Camera> onPreRender;
    }
    public class Application {
        public static string dataPath { get { return ""; } }
        public static string streamingAssetsPath { get { return ""; } }
        public static event System.Action onBeforeRender;
    }
    public class Time { public static int frameCount { get { return 1; } } }
    public class Resources {
        public static Object[] FindObjectsOfTypeAll(System.Type t) { return new Object[0]; }
        public static T[] FindObjectsOfTypeAll<T>() where T : Object { return new T[0]; }
        public static Object GetBuiltinResource(System.Type t, string path) { return null; }
    }
    public class Font : Object {
        public Font(string n) {}
        public string[] fontNames { get; set; }
        public bool HasCharacter(char c) { return false; }
        public void RequestCharactersInTexture(string s) {}
        public static Font CreateDynamicFontFromOSFont(string[] n, int s) { return null; }
    }
    public class Texture : Object {}
    public class Texture2D : Texture {
        public Texture2D(int w, int h, TextureFormat fmt, bool mip) {}
        public void SetPixels32(Color32[] cols) {}
        public void Apply(bool mips, bool makeNoLongerReadable) {}
    }
    public class Shader : Object {
        public static Shader Find(string name) { return null; }
    }
    public class Material : Object {
        public Shader shader { get { return null; } }
        public Material(Shader s) {}
        public void SetTexture(string name, Texture t) {}
        public void SetFloat(string name, float v) {}
    }
    public class Input {
        public static bool anyKey { get { return false; } }
        public static bool anyKeyDown { get { return false; } }
        public static bool GetKeyDown(KeyCode k) { return false; }
        public static bool GetKeyUp(KeyCode k) { return false; }
        public static bool GetKey(KeyCode k) { return false; }
        public static float GetAxis(string n) { return 0f; }
    }
    public enum KeyCode { None = 0 }
}
"""
                )
            tc_cs = os.path.join(tmp, "UnityEngine.TextCoreModule.cs")
            with open(tc_cs, "w", encoding="utf-8") as f:
                f.write(
                    """
using System.Collections.Generic;
using UnityEngine;
namespace UnityEngine.TextCore {
    public struct FaceInfo {
        public int pointSize { get; set; }
        public float ascentLine { get; set; }
        public float descentLine { get; set; }
        public float lineHeight { get; set; }
        public float capLine { get; set; }
    }
    public struct GlyphRect {
        public int x { get; set; }
        public int y { get; set; }
        public int width { get; set; }
        public int height { get; set; }
        public GlyphRect(int x, int y, int w, int h) : this() { this.x = x; this.y = y; width = w; height = h; }
    }
    public struct GlyphMetrics {
        public float horizontalBearingX { get; set; }
        public float horizontalBearingY { get; set; }
        public float horizontalAdvance { get; set; }
    }
    public class Glyph {
        public uint index { get; set; }
        public int atlasIndex { get; set; }
        public GlyphRect glyphRect { get; set; }
        public GlyphMetrics metrics { get; set; }
    }
}
namespace UnityEngine.TextCore.LowLevel {
    public enum FontEngineError { Success = 0 }
    public enum GlyphPackingMode { BestShortSideFit = 0 }
    public enum GlyphRenderMode { SDFAA = 4165 }
    public static class FontEngine {
        public static FontEngineError InitializeFontEngine() { return FontEngineError.Success; }
        public static FontEngineError LoadFontFace(string p, int s) { return FontEngineError.Success; }
        public static FontEngineError LoadFontFace(byte[] b, int s) { return FontEngineError.Success; }
        public static UnityEngine.TextCore.FaceInfo GetFaceInfo() { return new UnityEngine.TextCore.FaceInfo(); }
        public static void ResetAtlasTexture(Texture2D t) {}
        public static bool TryGetGlyphIndex(uint u, out uint g) { g = 0; return false; }
        public static bool TryAddGlyphToTexture(uint g, int pad, GlyphPackingMode pm, List<UnityEngine.TextCore.GlyphRect> fr, List<UnityEngine.TextCore.GlyphRect> ur, GlyphRenderMode rm, Texture2D t, out UnityEngine.TextCore.Glyph gl) { gl = null; return false; }
    }
}
"""
                )

            core_dll = os.path.join(mdir, "UnityEngine.CoreModule.dll")
            tc_dll = os.path.join(mdir, "UnityEngine.TextCoreModule.dll")
            subprocess.run(
                [csc, "/nologo", "/target:library", "/noconfig", "/nostdlib", f"/r:{os.path.join(mdir, 'mscorlib.dll')}", f"/out:{core_dll}", core_cs],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                [csc, "/nologo", "/target:library", "/noconfig", "/nostdlib", f"/r:{os.path.join(mdir, 'mscorlib.dll')}", f"/r:{core_dll}", f"/out:{tc_dll}", tc_cs],
                check=True,
                capture_output=True,
            )
            with open(os.path.join(mdir, "Assembly-CSharp.dll"), "wb") as f:
                f.write(b"MZ_LegacyTMP_Embedded")

            engine = UnityDetector().detect(gdir)
            out_inj = os.path.join(tmp, "ArabicRuntimeInjector.dll")
            ok, msg = UnityInjector().compile_injector(engine, out_inj)
            self.assertTrue(ok, msg)
            self.assertTrue(os.path.isfile(out_inj))
            with open(out_inj, "rb") as f:
                raw_inj = f.read()
            self.assertIn(b"BuildLegacyTmpArabicFontAsset", raw_inj)
            self.assertIn(b"ApplyM2HLocalizationOverrides", raw_inj)

    def test_rtl_wrapper_preserves_page_and_br_tags_across_lines(self) -> None:
        csc = find_csc_compiler()
        if not csc:
            self.skipTest("csc.exe not available")

        root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        inj_cs = os.path.join(root_dir, "injectors", "unity_runtime", "ArabicRuntimeInjector.cs")

        harness_cs = r"""
using System;
using System.Text.RegularExpressions;
using ArabicTranslatorRuntime;

public static class RtlPageTagTestMain
{
    private static void AssertTrue(bool cond, string msg)
    {
        if (!cond) throw new Exception("ASSERT FAILED: " + msg);
    }

    private static float MonospaceMeasure(string s)
    {
        if (string.IsNullOrEmpty(s)) return 0f;
        string stripped = Regex.Replace(s, @"\[(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8}|-)\]|</?[A-Za-z][^<>]*>", "");
        return stripped.Length * 10f;
    }

    public static void Main(string[] args)
    {
        // Hollow Knight TUT_TAB_02-style multi-page Arabic lore text with <br> and <page>.
        string page1Part1 = "\uFE94\uFEE4\uFECB\uFEDF\uFE8D \uFE8D\uFEDF\uFEAA\uFEAE\uFE8D\uFEE7\uFE94 \uFE94\uFECC\uFEE7\uFEDF\uFE8D";
        string page1Part2 = ".\uFED5\uFEDF\uFE8E\uFEDB\uFEDF\uFE8D\uFEED \uFEDB\uFEDF\uFEE4\uFEDF\uFE8D \uFEBD\uFEAE\uFE83 \uFEDF\uFEA8\uFEAA\uFE97 \uFE94\uFE98\uFED8\uFEE7\uFEDF\uFE8D \uFEEB\uFEAB\uFEEB \uFEAA\uFECC\uFE91";
        string page2Body = ".\uFE94\uFEF3\uFEAA\uFE91\uFEF7\uFE8D \uFE94\uFEDB\uFEDF\uFEE4\uFEE4\uFEDF\uFE8D \u060C\uFE94\uFEAA\uFEF3\uFEA3\uFEED\uFEDF\uFE8D\uFEED \uFE94\uFEAD\uFEF3\uFEA7\uFEF7\uFE8D \uFE94\uFEAD\uFE8E\uFEBF\uFEA3\uFEDF\uFE8D \uFEF0\uFEDF\uFECC \uFEAA\uFEEB\uFEB7\uFE8D";
        string lore = page1Part1 + "<br><br>" + page1Part2 + "<br><page>" + page2Body + "<br><br>Hallownest";

        string wrapped = RtlLineWrapper.WrapText(lore, 180f, MonospaceMeasure);
        AssertTrue(!wrapped.Contains("</page>"), "no-closing-page-tag=" + wrapped);
        AssertTrue(!wrapped.Contains("</hpage>"), "no-closing-hpage-tag=" + wrapped);
        AssertTrue(!wrapped.Contains("</br>"), "no-closing-br-tag=" + wrapped);
        AssertTrue(wrapped.Contains("<br><br>"), "preserves-double-br=" + wrapped);
        AssertTrue(wrapped.Contains("<br><page>"), "preserves-br-page=" + wrapped);
        AssertTrue(wrapped.EndsWith("<br><br>Hallownest"), "preserves-trailing-en-after-br=" + wrapped);

        int pageSepIdx = wrapped.IndexOf("<br><page>", StringComparison.Ordinal);
        string p1Wrapped = wrapped.Substring(0, pageSepIdx);
        string p2Wrapped = wrapped.Substring(pageSepIdx + "<br><page>".Length);
        AssertTrue(p1Wrapped.Contains("<br><br>"), "p1-keeps-internal-br=" + p1Wrapped);
        AssertTrue(p2Wrapped.Contains("\uFEAA\uFEEB\uFEB7\uFE8D") && !p1Wrapped.Contains("\uFEAA\uFEEB\uFEB7\uFE8D"), "page2-stays-on-page2=" + wrapped);
        AssertTrue(p2Wrapped.Contains("\n"), "page2-still-wraps-long-arabic=" + p2Wrapped);
        AssertTrue(RtlLineWrapper.WrapText(wrapped, 180f, MonospaceMeasure) == wrapped, "page-wrap-idempotent");

        // Also test <hpage>, <br/>, and uppercase <PAGE> separators + inline <color=red> inside one page.
        string mixedTags = "<color=red>" + page2Body + "</color><br/><hpage>" + page1Part2 + "<PAGE>End";
        string wrappedMixed = RtlLineWrapper.WrapText(mixedTags, 180f, MonospaceMeasure);
        AssertTrue(!wrappedMixed.Contains("</page>") && !wrappedMixed.Contains("</PAGE>"), "no-close-page=" + wrappedMixed);
        AssertTrue(!wrappedMixed.Contains("</hpage>"), "no-close-hpage=" + wrappedMixed);
        AssertTrue(wrappedMixed.Contains("<br/><hpage>"), "keeps-br-slash-hpage=" + wrappedMixed);
        AssertTrue(wrappedMixed.EndsWith("<PAGE>End"), "keeps-uppercase-PAGE=" + wrappedMixed);

        Console.WriteLine("RTL_PAGE_TAG_CHECKS_PASSED");
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            driver_cs = os.path.join(tmp, "RtlPageTagTestMain.cs")
            with open(driver_cs, "w", encoding="utf-8") as f:
                f.write(harness_cs)
            exe_path = os.path.join(tmp, "RtlPageTagTest.exe")
            p_comp = subprocess.run(
                [
                    csc,
                    "/nologo",
                    "/target:exe",
                    "/main:RtlPageTagTestMain",
                    "/define:IL2CPP_BACKEND",
                    f"/out:{exe_path}",
                    inj_cs,
                    driver_cs,
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(p_comp.returncode, 0, p_comp.stdout + p_comp.stderr)
            p_run = subprocess.run([exe_path], capture_output=True, text=True)
            self.assertEqual(p_run.returncode, 0, p_run.stdout + p_run.stderr)
            self.assertIn("RTL_PAGE_TAG_CHECKS_PASSED", p_run.stdout)


if __name__ == "__main__":
    unittest.main()
