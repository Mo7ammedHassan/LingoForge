# -*- coding: utf-8 -*-
"""اختبارات Batch 7 للفحص العميق والذكي وسرعة الخوارزمية في محركي Godot و Ren'Py."""

import ast
import json
import os
import shutil
import struct
import sys
import tempfile
import textwrap
import types
import unittest
import zlib

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.backup import BackupManager, compute_sha256
from core.pipeline import AutoTranslatorPipeline
from engines.godot.detector import GodotDetector
from engines.godot.pck_parser import (
    RSCC_MAGIC,
    RSRC_MAGIC,
    _decompress_rscc_if_needed,
    _decompress_zlib_bounded_chunk,
    _pack_rsrc_str,
    build_godot_pck_blob,
    build_godot_translation_rsrc_blob,
    extract_translation_rsrc_details,
    invalidate_pck_cache,
)
from engines.godot.scanner import GodotLanguageScanner, invalidate_godot_scanner_caches
from engines.godot.scene_parser import extract_scn_entries
from engines.renpy.rpa_parser import build_rpa_v3_bytes
from engines.renpy.rpyc_parser import RpycAstNode, build_rpyc_v2_bytes, extract_rpyc_entries
from engines.renpy.scanner import collect_renpy_sources, invalidate_renpy_collection_cache
from formats.registry import get_format_handler
from tests.test_translator_pipeline import _build_minimal_dotnet_pe_with_us
from translators.google_batch import GoogleBatchTranslator


def _make_ecfg_v4(app_name: str = "Batch7Game") -> bytes:
    entries = [("application/config/name", app_name)]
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


def _build_binary_res_blob(
    res_type: str,
    props: list,
    *,
    ver_format: int = 4,
    flags: int = 0,
    with_uid: bool = False,
) -> bytes:
    """بناء مورد Godot RSRC ثنائي (غير PackedScene) مثل QuestData أو CustomResource."""
    string_table = [name for name, _val in props]
    hdr = bytearray()
    hdr.extend(RSRC_MAGIC)
    hdr.extend(struct.pack("<IIIII", 0, 0, 4, 2, ver_format))
    hdr.extend(_pack_rsrc_str(res_type))
    hdr.extend(struct.pack("<Q", 0))  # importmd_ofs
    if ver_format >= 4:
        hdr.extend(struct.pack("<I", flags))
        if (flags & 0x02) or with_uid:
            hdr.extend(struct.pack("<Q", 0x123456789ABCDEF0))
        else:
            hdr.extend(struct.pack("<Q", 0))
        hdr.extend(b"\x00" * (11 * 4))
    else:
        hdr.extend(b"\x00" * (14 * 4))

    hdr.extend(struct.pack("<I", len(string_table)))
    for name in string_table:
        hdr.extend(_pack_rsrc_str(name))
    hdr.extend(struct.pack("<I", 0))  # ext_resources
    hdr.extend(struct.pack("<I", 1))  # int_resources
    hdr.extend(_pack_rsrc_str("local://custom_res"))
    ofs_pos = len(hdr)
    hdr.extend(struct.pack("<Q", 0))
    body_ofs = len(hdr)
    struct.pack_into("<Q", hdr, ofs_pos, body_ofs)

    body = bytearray()
    body.extend(_pack_rsrc_str(res_type))
    body.extend(struct.pack("<I", len(props)))
    for idx, (_name, val) in enumerate(props):
        body.extend(struct.pack("<I", idx))
        body.extend(struct.pack("<I", 5))  # VARIANT_STRING
        body.extend(_pack_rsrc_str(str(val)))
    body.extend(RSRC_MAGIC)
    return bytes(hdr) + bytes(body)


def _build_godot4_scn_rsrc_with_mask_and_uid(nodes_spec: list) -> bytes:
    """بناء PackedScene RSRC بصيغة Godot 4 مع علم UID وقناع البت 0x3FFFF في n_name."""
    names: list = []
    name_map: dict = {}

    def _name_idx(s: str) -> int:
        if s not in name_map:
            name_map[s] = len(names)
            names.append(s)
        return name_map[s]

    variants_blobs: list = []
    for _parent, _ntype, _nname, props in nodes_spec:
        for _pn, kind, val in props:
            if kind == "STRING":
                variants_blobs.append(struct.pack("<I", 5) + _pack_rsrc_str(str(val)))
            else:
                raise ValueError(f"Unsupported variant kind: {kind}")

    nodes_ints: list = []
    v_cursor = 0
    for parent_idx, node_type, node_name, props in nodes_spec:
        t_idx = _name_idx(node_type)
        # ضبط بتات عليا فوق 18 بت لاختبار قناع 0x3FFFF في GODOT-02
        masked_n_idx = _name_idx(node_name) | (7 << 20)
        nodes_ints.extend([parent_idx, -1 if parent_idx == -1 else 0, t_idx, masked_n_idx, -1, len(props)])
        for prop_name, _kind, _val in props:
            pn = _name_idx(prop_name)
            nodes_ints.extend([pn, v_cursor])
            v_cursor += 1
        nodes_ints.append(0)

    hdr = bytearray()
    hdr.extend(RSRC_MAGIC)
    hdr.extend(struct.pack("<IIIII", 0, 0, 4, 2, 4))
    hdr.extend(_pack_rsrc_str("PackedScene"))
    hdr.extend(struct.pack("<Q", 0))  # importmd_ofs
    # flags = 0x02 فقط (UID موجود في ver_format >= 4 حتى بدون NAMED_SCENE_IDS)
    hdr.extend(struct.pack("<IQ", 0x02, 0xCAFEBABE12345678))
    hdr.extend(b"\x00" * (11 * 4))
    hdr.extend(struct.pack("<I", 1))
    hdr.extend(_pack_rsrc_str("_bundled"))
    hdr.extend(struct.pack("<II", 0, 1))
    hdr.extend(_pack_rsrc_str("local://PackedScene_god4"))
    ofs_pos = len(hdr)
    hdr.extend(struct.pack("<Q", 0))
    body_ofs = len(hdr)
    struct.pack_into("<Q", hdr, ofs_pos, body_ofs)

    body = bytearray()
    body.extend(_pack_rsrc_str("PackedScene"))
    body.extend(struct.pack("<I", 1))
    body.extend(struct.pack("<II", 0, 26))  # _bundled DICT
    body.extend(struct.pack("<I", 5))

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
    body.extend(struct.pack("<Ii", 3, 2))

    body.extend(RSRC_MAGIC)
    return bytes(hdr) + bytes(body)


def _build_minimal_godot_exe(path: str) -> None:
    buf = bytearray(0x220)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, 0x80)
    buf[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 0x84, 0x8664)  # x64
    with open(path, "wb") as f:
        f.write(bytes(buf))


class Batch7GodotRenPyDeepSmartTests(unittest.TestCase):
    def setUp(self) -> None:
        invalidate_pck_cache()
        invalidate_godot_scanner_caches()
        invalidate_renpy_collection_cache()

    def tearDown(self) -> None:
        invalidate_pck_cache()
        invalidate_godot_scanner_caches()
        invalidate_renpy_collection_cache()

    def test_godot_custom_tres_and_binary_res_end_to_end(self) -> None:
        """التحقق من استخراج وترجمة موارد .tres/.res المخصصة مع تجاهل الموارد غير النصية والتراجع النظيف."""
        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "DeepQuest.exe")
            pck_path = os.path.join(tmp, "DeepQuest.pck")
            _build_minimal_godot_exe(exe_path)

            potion_tres = (
                '[gd_resource type="Resource" load_steps=2 format=3]\n\n'
                '[resource]\n'
                'id = "potion_minor"\n'
                'title = "Healing Potion"\n'
                'description = "Restores 50 health points."\n'
            ).encode("utf-8")

            shader_tres = (
                '[gd_resource type="Shader" format=3]\n\n'
                '[resource]\n'
                'code = "shader_type canvas_item; void fragment() {}"\n'
                'title = "ShouldBeSkippedShader"\n'
            ).encode("utf-8")

            quest_res = _build_binary_res_blob(
                "QuestData",
                [
                    ("id", "q_dragon_01"),
                    ("title", "Slay the Dragon"),
                    ("description", "Defeat the red dragon in the peak."),
                ],
            )

            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://project.binary": _make_ecfg_v4("DeepQuest"),
                            "res://data/items/potion.tres": potion_tres,
                            "res://data/shaders/water.tres": shader_tres,
                            "res://data/quests/main_quest.res": quest_res,
                        },
                        pack_format_version=2,
                        godot_version=(4, 2, 1),
                    )
                )

            ext_dir = os.path.join(tmp, "data", "items")
            os.makedirs(ext_dir, exist_ok=True)
            ext_tres_path = os.path.join(ext_dir, "sword.tres")
            orig_ext_tres = (
                '[gd_resource type="Resource" format=3]\n\n'
                '[resource]\n'
                'title = "Iron Sword"\n'
                'description = "A sharp blade forged in stone."\n'
            )
            with open(ext_tres_path, "w", encoding="utf-8") as f:
                f.write(orig_ext_tres)
            orig_pck_sha = compute_sha256(pck_path)

            mapping = {
                "Healing Potion": "جرعة شفاء",
                "Restores 50 health points.": "تستعيد 50 نقطة صحة.",
                "Slay the Dragon": "اقضِ على التنين",
                "Defeat the red dragon in the peak.": "اهزم التنين الأحمر عند القمة.",
                "Iron Sword": "سيف حديدي",
                "A sharp blade forged in stone.": "نصل حاد مطروق في الحجر.",
            }

            def fake_ep(batch_text, ep, sl, tl):
                out = batch_text
                for src, dst in mapping.items():
                    out = out.replace(src, dst)
                return out

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            # التأكد من اختيار الملف الخارجي والمضغوط معاً واستبعاد Shader و id
            selected_formats = {c.format_name for c in rep.selected_files}
            self.assertIn("godot_pck", selected_formats)
            self.assertIn("godot_tres", selected_formats)
            self.assertEqual(compute_sha256(pck_path), orig_pck_sha)

            with open(ext_tres_path, "r", encoding="utf-8") as f:
                patched_ext = f.read()
            self.assertIn('title = "سيف حديدي"', patched_ext)
            self.assertIn('description = "نصل حاد مطروق في الحجر."', patched_ext)

            potion_override = os.path.join(tmp, "arabic_l10n", "_pck_overrides", "data", "items", "potion.tres")
            quest_po = os.path.join(tmp, "arabic_l10n", "data", "quests", "main_quest.ar.po")
            self.assertTrue(os.path.isfile(potion_override))
            self.assertTrue(os.path.isfile(quest_po))
            with open(potion_override, "r", encoding="utf-8") as f:
                potion_txt = f.read()
            self.assertIn('title = "جرعة شفاء"', potion_txt)
            self.assertIn('id = "potion_minor"', potion_txt)
            with open(quest_po, "r", encoding="utf-8") as f:
                quest_po_txt = f.read()
            self.assertIn("اقضِ على التنين", quest_po_txt)
            self.assertFalse(os.path.exists(os.path.join(tmp, "arabic_l10n", "_pck_overrides", "data", "shaders", "water.tres")))

            ok_rb, _ = BackupManager.rollback(tmp)
            self.assertTrue(ok_rb)
            with open(ext_tres_path, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), orig_ext_tres)
            self.assertFalse(os.path.exists(potion_override))
            self.assertFalse(os.path.exists(quest_po))

    def test_godot_csharp_dll_us_strings_end_to_end(self) -> None:
        """التحقق من استخراج وترجمة سلاسل واجهة C# (#US) في ألعاب Godot Mono عبر Runtime Overlay."""
        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "MonoKnight.exe")
            pck_path = os.path.join(tmp, "MonoKnight.pck")
            _build_minimal_godot_exe(exe_path)

            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {"res://project.binary": _make_ecfg_v4("MonoKnight")},
                        pack_format_version=2,
                        godot_version=(4, 3, 0),
                    )
                )

            data_dir = os.path.join(tmp, "data_MonoKnight_windows_x86_64")
            os.makedirs(data_dir, exist_ok=True)
            with open(os.path.join(data_dir, "GodotSharp.dll"), "wb") as f:
                f.write(b"MZ" + b"\x00" * 64)
            game_dll = os.path.join(data_dir, "MonoKnight.dll")
            dll_bytes = _build_minimal_dotnet_pe_with_us(
                [
                    "Godot.CharacterBody2D",
                    "res://scenes/main.tscn",
                    "Hold the torch carefully",
                    "Inventory Full",
                ]
            )
            with open(game_dll, "wb") as f:
                f.write(dll_bytes)

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Hold the torch carefully", "امسك الشعلة بحذر")
                    .replace("Inventory Full", "الحقيبة ممتلئة")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)
            self.assertEqual(rep.engine.scripting_backend, "C# / GDScript (4.3.0)")
            self.assertIn("godot_csharp", {c.format_name for c in rep.selected_files})

            csharp_po = os.path.join(tmp, "arabic_l10n", "MonoKnight_csharp.ar.po")
            self.assertTrue(os.path.isfile(csharp_po))
            with open(csharp_po, "r", encoding="utf-8") as f:
                po_txt = f.read()
            self.assertIn('msgid "Hold the torch carefully"', po_txt)
            self.assertIn('msgstr "امسك الشعلة بحذر"', po_txt)
            self.assertIn('msgid "Inventory Full"', po_txt)
            self.assertIn('msgstr "الحقيبة ممتلئة"', po_txt)
            self.assertNotIn("Godot.CharacterBody2D", po_txt)
            autoload_gd = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            self.assertTrue(os.path.isfile(os.path.join(tmp, "override.cfg")))
            self.assertTrue(os.path.isfile(autoload_gd))

            ok_rb, _ = BackupManager.rollback(tmp)
            self.assertTrue(ok_rb)
            self.assertFalse(os.path.exists(csharp_po))
            self.assertFalse(os.path.exists(os.path.join(tmp, "override.cfg")))
            self.assertFalse(os.path.exists(autoload_gd))

    def test_godot_scn_godot4_name_mask_uid_flag_and_rscc_bomb_guard(self) -> None:
        """التحقق من إصلاح GODOT-02 (قناع 0x3FFFF + علم UID 0x02) وحماية فك ضغط RSCC."""
        scn_blob = _build_godot4_scn_rsrc_with_mask_and_uid(
            [
                (-1, "Control", "MainMenu", [("text", "STRING", "Enter the Citadel")]),
                (0, "Button", "PlayBtn", [("text", "STRING", "Start Expedition")]),
            ]
        )
        entries = extract_scn_entries(scn_blob)
        texts = [e[2] for e in entries]
        self.assertEqual(texts, ["Enter the Citadel", "Start Expedition"])

        # اختبار .translation بصيغة Godot 4 مع flags=0x02 (UID بدون NAMED_SCENE_IDS)
        base_tr = bytearray(
            build_godot_translation_rsrc_blob(
                "en",
                {"GREETING": "Welcome Hero"},
                optimized=False,
                godot_version=(4, 2, 1),
            )
        )
        # في build_godot_translation_rsrc_blob يأتي flags بعد importmd_ofs مباشرة (بعد res_type)
        # نتحقق من استخراج .translation الأصلية ثم نبني واحدة بعلم 0x02 مباشرة
        details_orig = extract_translation_rsrc_details(bytes(base_tr))
        self.assertIsNotNone(details_orig)
        self.assertEqual(details_orig["entries"], [("GREETING", "Welcome Hero")])

        # بناء Translation RSRC بصيغة Godot 4 مع flags = 0x02 (UID موجود)
        hdr = bytearray()
        hdr.extend(RSRC_MAGIC)
        hdr.extend(struct.pack("<IIIII", 0, 0, 4, 2, 4))
        hdr.extend(_pack_rsrc_str("Translation"))
        hdr.extend(struct.pack("<Q", 0))
        hdr.extend(struct.pack("<IQ", 0x02, 0x1122334455667788))
        hdr.extend(b"\x00" * (11 * 4))
        hdr.extend(struct.pack("<I", 2))
        hdr.extend(_pack_rsrc_str("locale"))
        hdr.extend(_pack_rsrc_str("messages"))
        hdr.extend(struct.pack("<II", 0, 1))
        hdr.extend(_pack_rsrc_str("local://tr"))
        ofs_pos = len(hdr)
        hdr.extend(struct.pack("<Q", 0))
        struct.pack_into("<Q", hdr, ofs_pos, len(hdr))
        body = bytearray()
        body.extend(_pack_rsrc_str("Translation"))
        body.extend(struct.pack("<II", 2, 0))
        body.extend(struct.pack("<I", 5) + _pack_rsrc_str("en"))
        body.extend(struct.pack("<III", 1, 26, 1))
        body.extend(struct.pack("<I", 5) + _pack_rsrc_str("KEY_HI"))
        body.extend(struct.pack("<I", 5) + _pack_rsrc_str("Greetings Traveler"))
        body.extend(RSRC_MAGIC)
        details_uid = extract_translation_rsrc_details(bytes(hdr) + bytes(body))
        self.assertIsNotNone(details_uid)
        self.assertEqual(details_uid["entries"], [("KEY_HI", "Greetings Traveler")])

        # حماية RSCC: حجم معلن يتجاوز السقف (100MB) لا يُفك ولا يُغرق الذاكرة
        oversized_blk = zlib.compress(b"x" * 32)
        oversized_rscc = (
            RSCC_MAGIC
            + struct.pack("<IIII", 1, 4096, 100 * 1024 * 1024, len(oversized_blk))
            + oversized_blk
        )
        self.assertEqual(_decompress_rscc_if_needed(oversized_rscc), oversized_rscc)

        # حماية RSCC: قنبلة zlib مضغوطة 512KB داخل ترويسة تدّعي 16 بايت فقط
        bomb_payload = zlib.compress(b"A" * (512 * 1024))
        self.assertIsNone(_decompress_zlib_bounded_chunk(bomb_payload, zlib.MAX_WBITS, 1024))
        bomb_rscc = (
            RSCC_MAGIC
            + struct.pack("<IIII", 1, 4096, 16, len(bomb_payload))
            + bomb_payload
        )
        self.assertEqual(_decompress_rscc_if_needed(bomb_rscc), bomb_rscc)

    def test_godot_smart_addons_and_parallel_pck_scan(self) -> None:
        """التحقق من الفلترة الذكية لمجلد addons/ والفحص المتوازي لحزم PCK الكبيرة."""
        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "BigWorld.exe")
            pck_path = os.path.join(tmp, "BigWorld.pck")
            _build_minimal_godot_exe(exe_path)

            files = {
                "res://project.binary": _make_ecfg_v4("BigWorld"),
                "res://addons/gut/test_runner.tscn": (
                    '[gd_scene format=3]\n'
                    '[node name="GutRunner" type="Control"]\n'
                    'text = "Run All Unit Tests"\n'
                ).encode("utf-8"),
                "res://addons/gut/gut.gd": 'var label = tr("Internal GUT Runner")\n'.encode("utf-8"),
                "res://addons/dialogic/timelines/intro.dtl": (
                    'Keeper: Welcome to the ancient library.\n'
                ).encode("utf-8"),
                "res://addons/dialogue_manager/story.dialogue": (
                    '~ start\nOracle: Seek the hidden shrine.\n=> END\n'
                ).encode("utf-8"),
                "res://locales/en.po": (
                    'msgid "Menu.Start"\n'
                    'msgstr "Begin Adventure"\n'
                ).encode("utf-8"),
            }
            for i in range(24):
                files[f"res://scenes/room_{i:02d}.tscn"] = (
                    f'[gd_scene format=3]\n'
                    f'[node name="Room{i:02d}" type="Label"]\n'
                    f'text = "Chamber Number {i:02d}"\n'
                    f'tooltip_text = "Explore room {i:02d}"\n'
                ).encode("utf-8")

            with open(pck_path, "wb") as f:
                f.write(build_godot_pck_blob(files, pack_format_version=2, godot_version=(4, 4, 0)))

            engine = GodotDetector().detect(tmp)
            scanner = GodotLanguageScanner()
            cands1, _w1 = scanner.scan(engine)
            cands2, _w2 = scanner.scan(engine)

            # حتمية الترتيب والمخرجات مع المعالجة المتوازية
            self.assertEqual(
                [(c.relative_path, c.translatable_entries) for c in cands1],
                [(c.relative_path, c.translatable_entries) for c in cands2],
            )
            rel_paths = [c.relative_path for c in cands1]

            # استخراج النصوص الفعلية من كل مرشح عبر FormatHandler للتحقق من المحتوى
            all_texts = set()
            for c in cands1:
                handler = get_format_handler(c.format_name)
                if handler is None:
                    continue
                doc = handler.load(c.path)
                for _pt, _key, val in doc.entries:
                    all_texts.add(val)

            # إضافة الأدوات البرمجية تُستبعد وإضافات الحوار تُستخرج مع جميع الغرف الـ 24
            self.assertNotIn("Run All Unit Tests", all_texts)
            self.assertNotIn("Internal GUT Runner", all_texts)
            self.assertTrue(all("/addons/gut/" not in p.lower() for p in rel_paths))
            self.assertIn("Welcome to the ancient library.", all_texts)
            self.assertIn("Seek the hidden shrine.", all_texts)
            self.assertIn("Begin Adventure", all_texts)
            self.assertIn("Chamber Number 00", all_texts)
            self.assertIn("Chamber Number 23", all_texts)
            self.assertTrue(any("PO" in s or "Dialogic" in s for s in engine.localization_systems))

    def test_renpy_external_and_rpa_data_files_end_to_end(self) -> None:
        """التحقق من استخراج وترجمة ملفات البيانات المهيكلة (.json/.csv/.yaml/.ini) خارج وداخل .rpa."""
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            renpy_dir = os.path.join(tmp, "renpy")
            data_dir = os.path.join(game_dir, "data")
            os.makedirs(data_dir, exist_ok=True)
            os.makedirs(renpy_dir, exist_ok=True)
            with open(os.path.join(renpy_dir, "__init__.py"), "w", encoding="utf-8") as f:
                f.write('version_tuple = (8, 2, 1, 0)\n')

            with open(os.path.join(game_dir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write('label start:\n    "Welcome to Eldoria."\n    return\n')

            with open(os.path.join(data_dir, "quests.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {"quest_1": {"title": "Broken Bridge", "description": "Repair the northern bridge."}},
                    f,
                )
            with open(os.path.join(data_dir, "items.csv"), "w", encoding="utf-8") as f:
                f.write("id,name,desc\np1,Silver Compass,Points toward ancient ruins.\n")

            rpa_bytes = build_rpa_v3_bytes(
                {
                    "data/codex.yaml": (
                        "codex_entry:\n"
                        "  heading: \"Sunken Library\"\n"
                        "  summary: \"A forgotten archive beneath the sea.\"\n"
                    ).encode("utf-8"),
                    "data/hints.ini": (
                        "[tips]\n"
                        "loading = Save often before entering dungeons.\n"
                    ).encode("utf-8"),
                }
            )
            with open(os.path.join(game_dir, "archive.rpa"), "wb") as f:
                f.write(rpa_bytes)

            mapping = {
                "Welcome to Eldoria.": "مرحباً بك في إلدوريا.",
                "Broken Bridge": "الجسر المحطم",
                "Repair the northern bridge.": "أصلح الجسر الشمالي.",
                "Silver Compass": "البوصلة الفضية",
                "Points toward ancient ruins.": "تشير نحو الأطلال القديمة.",
                "Sunken Library": "المكتبة الغارقة",
                "A forgotten archive beneath the sea.": "أرشيف منسي تحت البحر.",
                "Save often before entering dungeons.": "احفظ كثيراً قبل دخول الزنازين.",
            }

            def fake_ep(batch_text, ep, sl, tl):
                out = batch_text
                for src, dst in mapping.items():
                    out = out.replace(src, dst)
                return out

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            self.assertTrue(
                any(c.path.endswith("__renpy_data__") for c in rep.selected_files),
                [c.path for c in rep.selected_files],
            )
            data_json = os.path.join(game_dir, "tl", "arabic", "zz_arabic_data.json")
            self.assertTrue(os.path.isfile(data_json))
            with open(data_json, "r", encoding="utf-8") as f:
                payload = json.load(f)
            by_source = payload.get("by_source", {})
            for src, dst in mapping.items():
                self.assertEqual(by_source.get(src), dst, f"Missing translation for {src}")

            ok_rb, _ = BackupManager.rollback(tmp)
            self.assertTrue(ok_rb)
            self.assertFalse(os.path.exists(data_json))

    def test_renpy_deep_python_ast_dicts_classes_fstrings_and_runtime_templates(self) -> None:
        """التحقق من استخراج AST للـ dicts والفئات و f-strings وتنفيذ مطابقة القوالب في _ArRuntime."""
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            renpy_dir = os.path.join(tmp, "renpy")
            os.makedirs(game_dir, exist_ok=True)
            os.makedirs(renpy_dir, exist_ok=True)
            with open(os.path.join(renpy_dir, "__init__.py"), "w", encoding="utf-8") as f:
                f.write("version_tuple = (8, 3, 2, 0)\n")

            rpy_text = textwrap.dedent(
                '''\
                init python:
                    QUEST_DB = {
                        "id": "q_crown_01",
                        "icon": "crown.png",
                        "title": "Lost Crown",
                        "description": "Find the crown in the ruins.",
                    }
                    REWARD = QuestItem(title="Ancient Key", summary="Opens the iron gate.")
                    def notify_player(item, gold):
                        renpy.notify("Checkpoint Reached!")
                        found_msg = f"You found {item}!"
                        quest_message = "Quest '%s' completed!" % item
                        reward_text = "Received {} gold coins.".format(gold)
                        return found_msg, quest_message, reward_text

                label start:
                    "Press Continue to explore."
                    return
                '''
            )
            with open(os.path.join(game_dir, "script.rpy"), "w", encoding="utf-8") as f:
                f.write(rpy_text)

            # التحقق أيضاً من استخراج Python العميق من عقد .rpyc المصرّفة
            rpyc_blob = build_rpyc_v2_bytes(
                [
                    RpycAstNode(
                        "renpy.ast",
                        "Python",
                        {
                            "linenumber": 5,
                            "code": RpycAstNode(
                                "renpy.ast",
                                "PyCode",
                                {"source": 'STATUS = {"title": "Dragon Awoken", "id": "st_1"}\nmsg_text = f"Entered {zone_name} now!"\n'},
                            ),
                        },
                    )
                ]
            )
            rpyc_entries = extract_rpyc_entries(rpyc_blob, "compiled_test.rpyc")
            rpyc_map = {(e.kind, e.text) for e in rpyc_entries}
            self.assertIn(("python_data", "Dragon Awoken"), rpyc_map)
            self.assertIn(("python_template", "Entered {0} now!"), rpyc_map)
            self.assertNotIn(("python_data", "st_1"), rpyc_map)

            mapping = {
                "Lost Crown": "التاج المفقود",
                "Find the crown in the ruins.": "اعثر على التاج في الأطلال.",
                "Ancient Key": "المفتاح القديم",
                "Opens the iron gate.": "يفتح البوابة الحديدية.",
                "Checkpoint Reached!": "تم الوصول لنقطة الحفظ!",
                "You found [[[0]]]!": "لقد وجدت [[[0]]]!",
                "You found {0}!": "لقد وجدت {0}!",
                "Quest '[[[0]]]' completed!": "المهمة '[[[0]]]' اكتملت!",
                "Quest '%s' completed!": "المهمة '%s' اكتملت!",
                "Received [[[0]]] gold coins.": "تم استلام [[[0]]] عملة ذهبية.",
                "Received {} gold coins.": "تم استلام {} عملة ذهبية.",
                "Press Continue to explore.": "اضغط متابعة للاستكشاف.",
            }

            def fake_ep(batch_text, ep, sl, tl):
                out = batch_text
                # استبدال النصوص الأطول أولاً لتفادي تداخل المحتويات
                for src in sorted(mapping, key=len, reverse=True):
                    out = out.replace(src, mapping[src])
                return out

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            tl_dir = os.path.join(game_dir, "tl", "arabic")
            data_json_path = os.path.join(tl_dir, "zz_arabic_data.json")
            rt_rpy_path = os.path.join(game_dir, "zz_arabic_translator.rpy")
            with open(data_json_path, "r", encoding="utf-8") as f:
                data_json = json.load(f)
            tmpl_dict = dict(data_json.get("templates", []))
            self.assertEqual(tmpl_dict.get("You found {0}!"), "لقد وجدت {0}!")
            self.assertEqual(tmpl_dict.get("Quest '%s' completed!"), "المهمة '%s' اكتملت!")
            self.assertEqual(tmpl_dict.get("Received {} gold coins."), "تم استلام {} عملة ذهبية.")
            self.assertNotIn("q_crown_01", data_json.get("ui_exact_fallback", {}))
            self.assertNotIn("crown.png", data_json.get("ui_exact_fallback", {}))

            # تنفيذ جسم _ArRuntime المولّد فعلياً للتحقق من خلوّه من أخطاء الصياغة ودقة القوالب وقت التشغيل
            with open(rt_rpy_path, "r", encoding="utf-8") as f:
                rpy_code = f.read()
            start = rpy_code.index("init -999 python hide:\n") + len("init -999 python hide:\n")
            end = rpy_code.index("\ninit python:")
            py_body = textwrap.dedent(rpy_code[start:end])
            ast.parse(py_body)

            config_ns = types.SimpleNamespace(basedir=tmp, gamedir=game_dir, language="arabic")
            prefs_ns = types.SimpleNamespace(language="arabic")
            exports_mod = types.ModuleType("renpy.exports")
            exports_mod.config = config_ns
            renpy_pkg = types.ModuleType("renpy")
            renpy_pkg.config = config_ns
            renpy_pkg.exports = exports_mod
            renpy_pkg.store = types.SimpleNamespace(preferences=prefs_ns)

            fake_ns = {
                "config": config_ns,
                "preferences": prefs_ns,
                "renpy": renpy_pkg,
                "_": lambda s: s,
            }
            old_mods = {k: sys.modules.get(k) for k in ("renpy", "renpy.exports", "_lingoforge_renpy_ar_rt")}
            try:
                sys.modules["renpy"] = renpy_pkg
                sys.modules["renpy.exports"] = exports_mod
                sys.modules.pop("_lingoforge_renpy_ar_rt", None)
                exec(compile(py_body, rt_rpy_path, "exec"), fake_ns)
                rt = sys.modules["_lingoforge_renpy_ar_rt"].runtime
                rt.load_translation_data()

                # مطابقة القالب + ترجمة الوسيط الملتقط غير العودية
                self.assertEqual(rt.lookup_dialogue("You found Ancient Key!"), "لقد وجدت المفتاح القديم!")
                self.assertEqual(rt.lookup_ui_string("Quest 'Lost Crown' completed!"), "المهمة 'التاج المفقود' اكتملت!")
                self.assertEqual(rt.lookup_ui_string("Received 250 gold coins."), "تم استلام 250 عملة ذهبية.")
            finally:
                for k, prev in old_mods.items():
                    if prev is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = prev

    def test_renpy_parallel_rpa_batch_read_and_cache_invalidation(self) -> None:
        """التحقق من القراءة الدفعية المرتبة بالإزاحة، التفضيل المتوازي، والرجوع إلى .rpy وإبطال الذاكرة المخبأة."""
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "game")
            renpy_dir = os.path.join(tmp, "renpy")
            os.makedirs(game_dir, exist_ok=True)
            os.makedirs(renpy_dir, exist_ok=True)
            with open(os.path.join(renpy_dir, "__init__.py"), "w", encoding="utf-8") as f:
                f.write("version_tuple = (8, 1, 0, 0)\n")

            files = {}
            for i in range(22):
                files[f"scripts/ch_{i:02d}.rpyc"] = build_rpyc_v2_bytes(
                    [
                        RpycAstNode(
                            "renpy.ast",
                            "Say",
                            {"who": None, "what": f"Chapter {i:02d} begins now.", "identifier": f"ch_{i:02d}_1"},
                        )
                    ]
                )
            # إضافة .rpyc تالف بجانب .rpy سليم للتحقق من خطوة الاسترداد الثانية
            files["scripts/corrupt_scene.rpyc"] = b"NOT_A_VALID_RPYC_FILE"
            files["scripts/corrupt_scene.rpy"] = (
                'label corrupt_fallback:\n    "Fallback line recovered safely."\n    return\n'
            ).encode("utf-8")

            with open(os.path.join(game_dir, "scripts.rpa"), "wb") as f:
                f.write(build_rpa_v3_bytes(files))

            res1 = collect_renpy_sources(tmp)
            res2 = collect_renpy_sources(tmp)
            texts1 = {e.text for g in res1.groups for e in g.entries}
            texts2 = {e.text for g in res2.groups for e in g.entries}
            self.assertEqual(texts1, texts2)
            self.assertIn("Chapter 00 begins now.", texts1)
            self.assertIn("Chapter 21 begins now.", texts1)
            self.assertIn("Fallback line recovered safely.", texts1)

            # تعديل ملف بيانات خارجي يبطل بصمة المسح المخبأة فوراً
            data_dir = os.path.join(game_dir, "data")
            os.makedirs(data_dir, exist_ok=True)
            extra_json = os.path.join(data_dir, "extra.json")
            with open(extra_json, "w", encoding="utf-8") as f:
                json.dump({"notice": "New Secret Unlocked"}, f)

            res3 = collect_renpy_sources(tmp)
            texts3 = {e.text for g in res3.groups for e in g.entries}
            self.assertIn("New Secret Unlocked", texts3)


if __name__ == "__main__":
    unittest.main()
