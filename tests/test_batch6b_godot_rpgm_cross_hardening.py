# -*- coding: utf-8 -*-
"""اختبارات الانحدار للدفعة 6b: تحصين Godot و RPG Maker و حدود فك الضغط وتطبيع الخطوط."""

import gzip
import json
import lzma
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.backup import BackupManager
from core.fonts import (
    BUNDLED_FONT_FAMILIES,
    _sfnt_table_checksum,
    deploy_normalized_arabic_font,
    normalize_ttf_vertical_metrics_bytes,
)
from core.models import EngineInfo
from core.pipeline import AutoTranslatorPipeline
from engines.godot.gdscript_parser import (
    GDSC_MAGIC,
    analyze_gdc_constant_contexts,
    extract_translatable_gdc_entries,
    parse_gdc_bytecode,
    patch_gdc_bytecode,
)
from engines.godot.injector import GodotInjector
from engines.godot.pck_parser import (
    RSRC_MAGIC,
    _pack_rsrc_str,
    build_godot_pck_blob,
    build_godot_translation_rsrc_blob,
    extract_translation_rsrc_details,
    invalidate_pck_cache,
    parse_pck_header_and_entries,
    read_pck_entry_bytes,
)
from engines.godot.scanner import invalidate_godot_scanner_caches
from engines.godot.scene_parser import extract_binary_res_entries, extract_scn_entries
from engines.rpgmaker.injector import (
    RPGMakerInjector,
    _build_arabic_css_block,
    _extract_mz_system_font_families,
)
from engines.rpgmaker.plugin_patch import (
    PLUGIN_FILENAME,
    PLUGIN_NAME,
    build_plugin_entry,
    deploy_arabic_text_plugin,
    is_arabic_text_plugin_registered,
    parse_plugins_js,
    upsert_plugin_entry,
)
from engines.rpgmaker.scanner import RPGMakerLanguageScanner, is_translatable_entry_in_data
from engines.unity.assets_extractor import (
    _decompress_gzip_bounded,
    _decompress_lzma_bounded,
    _decompress_zlib_bounded,
    decode_compressed_or_encoded_payload,
    extract_unityfs_nodes_from_bytes,
)
from engines.unity.injector import UnityInjector, find_csc_compiler
from tests.test_batch7_godot_renpy_deep_smart import (
    _build_minimal_godot_exe,
    _make_ecfg_v4,
)
from tests.test_translator_pipeline import _make_minimal_x64_pe
from translators.google_batch import GoogleBatchTranslator


def _build_godot4_scn_with_ext_and_high_bits(
    nodes_spec: list,
    *,
    flags: int = 0,
    ext_paths: list = None,
) -> bytes:
    """بناء PackedScene RSRC v4 يدعم اختبار قناع 0x3FFFF والموارد الخارجية بـ UID أو بدونه."""
    ext_paths = list(ext_paths or [])
    names: list = []
    name_map: dict = {}

    def _nidx(s: str) -> int:
        if s not in name_map:
            name_map[s] = len(names)
            names.append(s)
        return name_map[s]

    variants_blobs: list = []
    for _p, _t, _nm, props in nodes_spec:
        for _pn, val in props:
            variants_blobs.append(struct.pack("<I", 5) + _pack_rsrc_str(str(val)))

    nodes_ints: list = []
    v_cur = 0
    for p_idx, ntype, nname, props in nodes_spec:
        t_idx = _nidx(ntype)
        n_idx = _nidx(nname) | (5 << 19)  # بتات عليا فوق 18 بت
        nodes_ints.extend([p_idx, -1 if p_idx == -1 else 0, t_idx, n_idx, -1, len(props)])
        for pname, _val in props:
            nodes_ints.extend([_nidx(pname), v_cur])
            v_cur += 1
        nodes_ints.append(0)  # groups

    hdr = bytearray()
    hdr.extend(RSRC_MAGIC)
    hdr.extend(struct.pack("<IIIII", 0, 0, 4, 2, 4))
    hdr.extend(_pack_rsrc_str("PackedScene"))
    hdr.extend(struct.pack("<Q", 0))  # importmd_ofs
    hdr.extend(struct.pack("<IQ", flags, 0x1122334455667788))
    hdr.extend(b"\x00" * (11 * 4))
    hdr.extend(struct.pack("<I", 1))
    hdr.extend(_pack_rsrc_str("_bundled"))
    hdr.extend(struct.pack("<I", len(ext_paths)))
    for ep in ext_paths:
        hdr.extend(_pack_rsrc_str("Resource"))
        hdr.extend(_pack_rsrc_str(ep))
        if flags & 0x02:
            hdr.extend(struct.pack("<Q", 0xAABBCCDDEEFF0011))
    hdr.extend(struct.pack("<I", 1))
    hdr.extend(_pack_rsrc_str("local://PackedScene_test"))
    ofs_pos = len(hdr)
    hdr.extend(struct.pack("<Q", 0))
    struct.pack_into("<Q", hdr, ofs_pos, len(hdr))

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
    body.extend(struct.pack("<Ii", 3, 3))
    body.extend(RSRC_MAGIC)
    return bytes(hdr) + bytes(body)


def _build_rsrc_v4_translation_with_ext(*, flags: int, ext_count: int) -> bytes:
    hdr = bytearray()
    hdr.extend(RSRC_MAGIC)
    hdr.extend(struct.pack("<IIIII", 0, 0, 4, 2, 4))
    hdr.extend(_pack_rsrc_str("Translation"))
    hdr.extend(struct.pack("<Q", 0))
    hdr.extend(struct.pack("<IQ", flags, 0x1020304050607080))
    hdr.extend(b"\x00" * (11 * 4))
    hdr.extend(struct.pack("<I", 2))
    hdr.extend(_pack_rsrc_str("locale"))
    hdr.extend(_pack_rsrc_str("messages"))
    hdr.extend(struct.pack("<I", ext_count))
    for i in range(ext_count):
        hdr.extend(_pack_rsrc_str("Resource"))
        hdr.extend(_pack_rsrc_str(f"res://dep_{i}.tres"))
        if flags & 0x02:
            hdr.extend(struct.pack("<Q", 0x9988776655443322 + i))
    hdr.extend(struct.pack("<I", 1))
    hdr.extend(_pack_rsrc_str("local://tr"))
    ofs_pos = len(hdr)
    hdr.extend(struct.pack("<Q", 0))
    struct.pack_into("<Q", hdr, ofs_pos, len(hdr))
    body = bytearray()
    body.extend(_pack_rsrc_str("Translation"))
    body.extend(struct.pack("<II", 2, 0))
    body.extend(struct.pack("<I", 5) + _pack_rsrc_str("en"))
    body.extend(struct.pack("<III", 1, 26, 1))
    body.extend(struct.pack("<I", 5) + _pack_rsrc_str("K_PLAY"))
    body.extend(struct.pack("<I", 5) + _pack_rsrc_str("Play Game"))
    body.extend(RSRC_MAGIC)
    return bytes(hdr) + bytes(body)


def _build_rsrc_v4_custom_res_with_ext(*, flags: int, ext_count: int) -> bytes:
    hdr = bytearray()
    hdr.extend(RSRC_MAGIC)
    hdr.extend(struct.pack("<IIIII", 0, 0, 4, 2, 4))
    hdr.extend(_pack_rsrc_str("QuestData"))
    hdr.extend(struct.pack("<Q", 0))
    hdr.extend(struct.pack("<IQ", flags, 0x5566778899AABBCC))
    hdr.extend(b"\x00" * (11 * 4))
    hdr.extend(struct.pack("<I", 1))
    hdr.extend(_pack_rsrc_str("title"))
    hdr.extend(struct.pack("<I", ext_count))
    for i in range(ext_count):
        hdr.extend(_pack_rsrc_str("Texture2D"))
        hdr.extend(_pack_rsrc_str(f"res://icon_{i}.png"))
        if flags & 0x02:
            hdr.extend(struct.pack("<Q", 0x1010101010101010 + i))
    hdr.extend(struct.pack("<I", 1))
    hdr.extend(_pack_rsrc_str("local://quest"))
    ofs_pos = len(hdr)
    hdr.extend(struct.pack("<Q", 0))
    struct.pack_into("<Q", hdr, ofs_pos, len(hdr))
    body = bytearray()
    body.extend(_pack_rsrc_str("QuestData"))
    body.extend(struct.pack("<III", 1, 0, 5))
    body.extend(_pack_rsrc_str("Ancient Relic"))
    body.extend(RSRC_MAGIC)
    return bytes(hdr) + bytes(body)


class Batch6bGodotRpgmCrossHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        invalidate_pck_cache()
        invalidate_godot_scanner_caches()

    def tearDown(self) -> None:
        invalidate_pck_cache()
        invalidate_godot_scanner_caches()

    def test_godot02_scn_mask_sibling_exclusion_and_rsrc_v4_ext_uid_gating(self) -> None:
        # 1) قناع 0x3FFFF في Godot 4 يحافظ على مسارات العقد الفرعية ويستبعد شجرة اللغة الشقيقة
        scn_blob = _build_godot4_scn_with_ext_and_high_bits(
            [
                (-1, "Control", "LangRoot", []),
                (0, "VBoxContainer", "EN", []),
                (1, "Label", "TitleLbl", [("text", "Begin the Quest")]),
                (0, "VBoxContainer", "ES", []),
                (3, "Label", "TitleLblEs", [("text", "Comenzar la misión")]),
                (0, "VBoxContainer", "FR", []),
                (5, "Label", "TitleLblFr", [("text", "Commencer la quête")]),
            ],
            flags=0x02,
            ext_paths=["res://theme.tres"],
        )
        entries = extract_scn_entries(scn_blob)
        self.assertEqual(entries, [("EN/TitleLbl", "text", "Begin the Quest")])

        # 2) نفس بنية PackedScene بدون علم UID (flags=0) رغم وجود ext_count > 0
        scn_no_uid = _build_godot4_scn_with_ext_and_high_bits(
            [
                (-1, "Control", "Menu", [("text", "Continue")]),
                (0, "Button", "QuitBtn", [("text", "Exit Game")]),
            ],
            flags=0x00,
            ext_paths=["res://font.ttf", "res://style.tres"],
        )
        self.assertEqual(
            extract_scn_entries(scn_no_uid),
            [(".", "text", "Continue"), ("QuitBtn", "text", "Exit Game")],
        )

        # 3) RSRC v4 Translation و CustomResource مع ext_count > 0 لـ flags=0 و flags=0x02
        for flg in (0x00, 0x02):
            tr_details = extract_translation_rsrc_details(
                _build_rsrc_v4_translation_with_ext(flags=flg, ext_count=2)
            )
            self.assertIsNotNone(tr_details, f"flags={flg}")
            self.assertEqual(tr_details["entries"], [("K_PLAY", "Play Game")])

            res_entries = extract_binary_res_entries(
                _build_rsrc_v4_custom_res_with_ext(flags=flg, ext_count=2)
            )
            self.assertEqual(res_entries, [("local://quest", "title", "Ancient Relic")])

    def test_godot03_40_themedb_pck_only_autoload_and_auto_translate_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "PckOnlyGame.exe")
            pck_path = os.path.join(tmp, "PckOnlyGame.pck")
            _build_minimal_godot_exe(exe_path)
            en_tr = build_godot_translation_rsrc_blob(
                "en",
                {"MENU_PLAY": "Start Adventure", "MENU_QUIT": "Quit"},
                optimized=False,
                godot_version=(4, 0, 3),
            )
            # حزمة PCK خالصة: لا خطوط، لا autoloads، لا remaps، فقط .translation و project.binary
            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://project.binary": _make_ecfg_v4("PckOnlyGame"),
                            "res://locales/en.translation": en_tr,
                        },
                        pack_format_version=2,
                        godot_version=(4, 0, 3),
                    )
                )

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Start Adventure", "ابدأ المغامرة")
                    .replace("Quit", "خروج")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            autoload_gd = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            patch_pck = os.path.join(tmp, "arabic_l10n", "arabic_patch.pck")
            override_cfg = os.path.join(tmp, "override.cfg")
            self.assertTrue(os.path.isfile(autoload_gd))
            self.assertTrue(os.path.isfile(patch_pck))
            self.assertTrue(os.path.isfile(override_cfg))
            with open(override_cfg, "r", encoding="utf-8") as f:
                self.assertIn('ArabicL10n="*res://arabic_l10n/arabic_autoload.gd"', f.read())

            with open(autoload_gd, "r", encoding="utf-8") as f:
                gd = f.read()

            # Godot 4.0: لا مرجع مباشر ThemeDB. بدون Engine.get_singleton، مع بديل ProjectSettings
            self.assertIn('Engine.get_singleton("ThemeDB")', gd)
            self.assertNotIn("ThemeDB.", gd)
            self.assertIn('ProjectSettings.get_setting("gui/theme/custom"', gd)

            # احترام auto_translate=false وتجنّب الخطأ المنطقي المعكوس (not _auto_tr)
            self.assertNotIn("(not _auto_tr or _is_display_ctrl)", gd)
            self.assertIn("not _is_editable and _auto_tr and _is_display_ctrl", gd)
            self.assertIn("auto_translate_mode", gd)

    def test_godot04_no_periodic_full_tree_scan_and_po_fallback_msgctxt_plurals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "PerfGame.exe")
            pck_path = os.path.join(tmp, "PerfGame.pck")
            _build_minimal_godot_exe(exe_path)
            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {"res://project.binary": _make_ecfg_v4("PerfGame")},
                        pack_format_version=2,
                        godot_version=(4, 2, 1),
                    )
                )
            engine = EngineInfo(
                engine_name="Godot 4",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="GDScript (4.2.1)",
                requires_arabic_shaping=False,
            )
            res = GodotInjector().inject(engine)
            self.assertTrue(res.success, res.message)
            autoload_gd = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            with open(autoload_gd, "r", encoding="utf-8") as f:
                gd = f.read()

            # GODOT-04: _patch_cached_fonts مخبأة عبر _fonts_patched و _process بلا مسح دوري كامل
            self.assertIn("var _fonts_patched: bool = false", gd)
            self.assertIn("func _flush_pending_nodes() -> void:", gd)
            proc_body = gd.split("func _process(delta: float) -> void:", 1)[1].split("func _on_node_added", 1)[0]
            self.assertNotIn("_apply_tree", proc_body)
            self.assertIn("_flush_pending_nodes()", proc_body)
            self.assertIn("_guard_total < 4.0", proc_body)

            # GODOT-04: _load_po_translation_fallback يدعم msgctxt و msgid_plural و msgstr[0] دون استبدال من msgstr[1]
            po_fn = gd.split("func _load_po_translation_fallback", 1)[1].split("func _reload_translations", 1)[0]
            self.assertIn('ln.begins_with("msgctxt ")', po_fn)
            self.assertIn('ln.begins_with("msgid_plural ")', po_fn)
            self.assertIn('ln.begins_with("msgstr[0] ")', po_fn)
            self.assertIn("tr_obj.add_message(cur_id, cur_str, cur_ctx)", po_fn)

    @unittest.skipUnless(shutil.which("node"), "Node.js غير متوفر لاختبار إضافة RPG Maker")
    def test_rpgm02_js_face_margin_non_message_rtl_wordwrap_lre_and_css_format_mz(self) -> None:
        from engines.rpgmaker.plugin_patch import get_plugin_source_path

        harness_js = r"""
const fs = require('fs');
const vm = require('vm');
const pluginPath = process.argv[2];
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
Window_Base.prototype.resetFontSettings = function() {};
Window_Base.prototype.convertEscapeCharacters = function(t) {
  return String(t).replace(/\\\\V\\[1\\]/g, 'ذهب').replace(/\\\\([A-Za-z])/g, '\\x1b$1');
};
Window_Base.prototype.calcTextHeight = function() { return 36; };
Window_Base.prototype.processCharacter = function(ts) {
  var c = ts.text[ts.index];
  if (c === '\\n') { this.processNewLine(ts); }
  else if (c === '\\x1b') {
    ts.index += 1;
    while (ts.index < ts.text.length && /[A-Za-z]/.test(ts.text[ts.index])) ts.index++;
    if (ts.text[ts.index] === '[') ts.index = ts.text.indexOf(']', ts.index) + 1;
  } else {
    this.processNormalCharacter(ts);
  }
};
Window_Base.prototype.processNewLine = function(ts) { ts.x = ts.left || 0; ts.y += ts.height || 36; ts.index++; };
Window_Base.prototype.processNormalCharacter = function(ts) {
  var c = ts.text[ts.index++]; var w = this.textWidth(c);
  this.contents.drawText(c, ts.x, ts.y, w * 2, ts.height); ts.x += w;
};
Window_Base.prototype.processDrawIcon = function(i, ts) { ts.x += 36; };
Window_Base.prototype.drawTextEx = function(text, x, y) {
  var ts = { index: 0, x: x, y: y, left: x, text: this.convertEscapeCharacters(text), height: 36 };
  while (ts.index < ts.text.length) this.processCharacter(ts);
  return ts.x - x;
};
function Window_Message() {}
Window_Message.prototype = Object.create(Window_Base.prototype);
Window_Message.prototype.constructor = Window_Message;
Window_Message.prototype.newLineX = function() { return 168; };
Window_Message.prototype.newPage = function(ts) { ts.x = 0; ts.y = 0; ts.left = 0; ts.height = 36; };
function Game_Interpreter() {}
Game_Interpreter.prototype.pluginCommand = function() {};
var PluginManager = { parameters: function() { return {}; } };
`, ctx);
vm.runInContext(fs.readFileSync(pluginPath, 'utf8'), ctx);

// 1) اختبار هامش صورة الوجه (newLineX = 168) مع نص طويل يلتف ولا يرسم فوق x < 168
const msgWin = new ctx.Window_Message();
const faceDraws = [];
msgWin.contents = { drawText: (t, x, y) => faceDraws.push({ t, x, y }) };
const msgTs = { text: 'مرحبا بالبطل الشجاع في هذه المغامرة الكبيرة جدا الآن', index: 0 };
msgWin.newPage(msgTs);
while (msgTs.index < msgTs.text.length) msgWin.processCharacter(msgTs);

// 2) اختبار نافذة غير حوارية (Window_Base.drawTextEx) مع رموز هروب + \V[1] عربي + أسطر متعددة مع هامش x=24
const helpWin = new ctx.Window_Base();
const helpDraws = [];
helpWin.contents = { drawText: (t, x, y) => helpDraws.push({ t, x, y }) };
const measuredW = helpWin.drawTextEx('السيف \\C[2]HP: 100\\C[0] القوي', 0, 0);
const varWin = new ctx.Window_Message();
const varDraws = [];
varWin.contents = { drawText: (t, x, y) => varDraws.push({ t, x, y }) };
varWin.drawTextEx('\\V[1]\nالدرع', 24, 0);

// 3) اختبار الحفاظ على استدعاء YEP_MessageCore checkWordWrap بدون إسقاط أول حرف من الكلمة الملتفة
const wrapWin = new ctx.Window_Message();
const wrapDraws = [];
wrapWin.contents = { drawText: (t, x, y) => wrapDraws.push({ t, x, y }) };
let wordWrapCalled = 0;
wrapWin.checkWordWrap = function(ts) {
  wordWrapCalled++;
  return wordWrapCalled === 2; // لف عند الكلمة الثانية
};
const wrapTs = { text: 'أهلا بالعالم الواسع', index: 0 };
wrapWin.newPage(wrapTs);
while (wrapTs.index < wrapTs.text.length) wrapWin.processCharacter(wrapTs);

process.stdout.write(JSON.stringify({
  faceDraws,
  helpDraws,
  varDraws,
  measuredW,
  wordWrapCalled,
  wrapDraws,
  wrapFinalY: wrapTs.y,
  wrappedNum: ctx.AutoTranslatorArabicText.wrapDirection('HP: 100'),
}));
"""
        with tempfile.TemporaryDirectory() as tmp:
            harness = os.path.join(tmp, "rpgm02_harness.js")
            with open(harness, "w", encoding="utf-8") as f:
                f.write(harness_js)
            proc = subprocess.run(
                ["node", harness, get_plugin_source_path()],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            res = json.loads(proc.stdout)

            # هامش الوجه: كل القطع تبقى عند x >= 168 ويلتف السطر إلى y > 0
            self.assertTrue(all(d["x"] >= 168 for d in res["faceDraws"]), res["faceDraws"])
            self.assertTrue(any(d["y"] > 0 for d in res["faceDraws"]), res["faceDraws"])

            # نافذة Window_Help (drawTextEx): القطع المرسومة بترتيب RTL (x يتناقص) والقطعة اللاتينية معزولة بـ LRE/PDF
            help_xs = [d["x"] for d in res["helpDraws"]]
            self.assertGreaterEqual(len(help_xs), 3)
            self.assertEqual(help_xs, sorted(help_xs, reverse=True))
            self.assertGreater(res["measuredW"], 0)
            self.assertTrue(res["wrappedNum"].startswith("\u202a") and res["wrappedNum"].endswith("\u202c"))

            # \V[1] يتوسع للعربية ويُعالج RTL مع بقاء الهامش x >= 24 عبر الأسطر المتعددة
            self.assertEqual(len(res["varDraws"]), 2)
            self.assertTrue(all(d["x"] >= 24 for d in res["varDraws"]), res["varDraws"])

            # YEP_MessageCore checkWordWrap تم استدعاؤها وأدت لانتقال السطر بدون إسقاط أول حرف
            self.assertGreaterEqual(res["wordWrapCalled"], 2)
            self.assertGreater(res["wrapFinalY"], 0)
            wrap_joined = "".join(
                d["t"].replace("\u202a", "").replace("\u202b", "").replace("\u202c", "")
                for d in res["wrapDraws"]
            ).strip()
            self.assertEqual(wrap_joined, "أهلا بالعالم الواسع")

            # CSS: format ديناميكي لـ woff2/woff/otf وعزل canvas { direction: ltr; } + قراءة System.json (MZ)
            css_woff2 = _build_arabic_css_block("../fonts/Custom.woff2", extra_families=["MyGameFont"])
            self.assertIn("format('woff2')", css_woff2)
            self.assertIn("body {\n    direction: rtl;", css_woff2)
            self.assertIn("canvas {\n    direction: ltr;", css_woff2)
            self.assertNotIn("body, canvas {", css_woff2)
            self.assertIn("'rmmz-numberfont'", css_woff2)

            mz_dir = os.path.join(tmp, "mz_game")
            os.makedirs(os.path.join(mz_dir, "data"), exist_ok=True)
            os.makedirs(os.path.join(mz_dir, "css"), exist_ok=True)
            os.makedirs(os.path.join(mz_dir, "fonts"), exist_ok=True)
            with open(os.path.join(mz_dir, "Game.exe"), "wb") as f:
                f.write(_make_minimal_x64_pe())
            with open(os.path.join(mz_dir, "css", "game.css"), "w", encoding="utf-8") as f:
                f.write("body { margin: 0; }\n")
            with open(os.path.join(mz_dir, "data", "System.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "gameTitle": "MZ Font Test",
                        "advanced": {
                            "mainFontFilename": "PixelStory.woff2",
                            "numberFontFilename": "DigitsPro.ttf",
                            "fallbackFonts": "Verdana, CustomFallback",
                        },
                    },
                    f,
                )
            mz_engine = EngineInfo(
                engine_name="RPG Maker MZ",
                supported=True,
                game_dir=mz_dir,
                architecture="x64",
                scripting_backend="MZ",
                data_dir=os.path.join(mz_dir, "data"),
                requires_arabic_shaping=False,
            )
            inj = RPGMakerInjector(enable_text_fix=False).inject(mz_engine)
            self.assertTrue(inj.success, inj.message)
            with open(os.path.join(mz_dir, "css", "game.css"), "r", encoding="utf-8") as f:
                mz_css = f.read()
            self.assertIn("'PixelStory'", mz_css)
            self.assertIn("'DigitsPro'", mz_css)
            self.assertIn("'CustomFallback'", mz_css)

            # MV www/js مع data_dir=None يكتشف FontManager و parameters بدون تخطي www/js
            mv_dir = os.path.join(tmp, "mv_www_game")
            os.makedirs(os.path.join(mv_dir, "www", "js", "plugins"), exist_ok=True)
            with open(os.path.join(mv_dir, "www", "js", "plugins.js"), "w", encoding="utf-8") as f:
                f.write('var $plugins = [{"name":"FontMod","status":true,"parameters":{"Font Name":"MvCustomFont"}}];\n')
            with open(os.path.join(mv_dir, "www", "js", "plugins", "FontMod.js"), "w", encoding="utf-8") as f:
                f.write("FontManager.load('MvLoadedFont', 'mv.woff2');\n")
            mv_fams = _extract_mz_system_font_families(mv_dir, data_dir=None)
            self.assertIn("MvCustomFont", mv_fams)
            self.assertIn("MvLoadedFont", mv_fams)

    def test_rpgm03_lenient_plugins_js_jsonc_readonly_and_commonevents_mapinfos(self) -> None:
        # 1) تعليقات // و /* */ (بما فيها $plugins = وهمي داخل تعليق) + فواصل زائدة
        jsonc_plugins = (
            "// Example: var $plugins = [broken];\n"
            "/* block comment $plugins = [] */\n"
            "var $plugins = [\n"
            '  {"name":"Community_Basic","status":true,"description":"ok","parameters":{},}, // trailing\n'
            '  {"name":"YEP_Core","status":false,"description":"y","parameters":{}},\n'
            "];\n"
        )
        prefix, parsed, suffix = parse_plugins_js(jsonc_plugins)
        self.assertEqual([p["name"] for p in parsed], ["Community_Basic", "YEP_Core"])
        self.assertTrue(prefix.startswith("// Example"))
        self.assertEqual(suffix.strip(), ";")

        updated, changed = upsert_plugin_entry(jsonc_plugins, build_plugin_entry())
        self.assertTrue(changed)
        _, parsed_after, _ = parse_plugins_js(updated)
        self.assertEqual([p["name"] for p in parsed_after], ["Community_Basic", "YEP_Core", PLUGIN_NAME])

        # تعليق في السطر الأخير ينتهي بـ } لا يُنتج فاصلة داخل التعليق
        comment_end_brace = (
            "var $plugins = [\n"
            '  {"name":"A","status":true,"description":"","parameters":{}} // note }\n'
            "];\n"
        )
        upd_c, ch_c = upsert_plugin_entry(comment_end_brace, build_plugin_entry())
        self.assertTrue(ch_c)
        _, parsed_c, _ = parse_plugins_js(upd_c)
        self.assertEqual([p["name"] for p in parsed_c], ["A", PLUGIN_NAME])

        # 2) ملف plugins.js محمي للقراءة فقط (Read-Only) على ويندوز لا يمنع التسجيل
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            js_dir = os.path.join(tmp, "js")
            os.makedirs(data_dir)
            os.makedirs(os.path.join(js_dir, "plugins"))
            plugins_js = os.path.join(js_dir, "plugins.js")
            with open(plugins_js, "w", encoding="utf-8") as f:
                f.write(jsonc_plugins)
            os.chmod(plugins_js, stat.S_IREAD)
            try:
                engine = EngineInfo(
                    engine_name="RPG Maker MZ",
                    supported=True,
                    game_dir=tmp,
                    architecture="x64",
                    scripting_backend="MZ",
                    data_dir=data_dir,
                    requires_arabic_shaping=False,
                )
                written, warnings = deploy_arabic_text_plugin(engine)
                self.assertEqual(warnings, [])
                self.assertTrue(is_arabic_text_plugin_registered(plugins_js))
                self.assertIn(os.path.join(js_dir, "plugins", PLUGIN_FILENAME), written)
            finally:
                if os.path.exists(plugins_js):
                    os.chmod(plugins_js, stat.S_IWRITE | stat.S_IREAD)

        # 3) CommonEvents.json و MapInfos.json يتجاهلان 1.name مع ترجمة الحوار و displayName و Actors 1.name
        common_events = [
            None,
            {"id": 1, "name": "Intro Cutscene", "list": [{"code": 401, "indent": 0, "parameters": ["The storm approaches."]}]},
        ]
        map_infos = [
            None,
            {"id": 1, "expanded": False, "name": "Castle_Floor1", "order": 1, "parentId": 0},
        ]
        actors = [None, {"id": 1, "name": "Arthur"}]
        map001 = {"displayName": "Royal Courtyard", "events": []}

        self.assertFalse(is_translatable_entry_in_data(common_events, (1, "name"), "1.name", "Intro Cutscene", filename="CommonEvents.json"))
        self.assertTrue(is_translatable_entry_in_data(common_events, (1, "list", 0, "parameters", 0), "1.list.0.parameters.0", "The storm approaches.", filename="CommonEvents.json"))
        self.assertFalse(is_translatable_entry_in_data(map_infos, (1, "name"), "1.name", "Castle Floor", filename="MapInfos.json"))
        self.assertTrue(is_translatable_entry_in_data(actors, (1, "name"), "1.name", "Arthur", filename="Actors.json"))
        self.assertTrue(is_translatable_entry_in_data(map001, ("displayName",), "displayName", "Royal Courtyard", filename="Map001.json"))

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "www", "data")
            os.makedirs(data_dir)
            with open(os.path.join(data_dir, "CommonEvents.json"), "w", encoding="utf-8") as f:
                json.dump(common_events, f)
            with open(os.path.join(data_dir, "MapInfos.json"), "w", encoding="utf-8") as f:
                json.dump(map_infos, f)
            eng = EngineInfo(
                engine_name="RPG Maker MV",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                scripting_backend="MV",
                data_dir=data_dir,
            )
            cands, _ = RPGMakerLanguageScanner().scan(eng)
            by_name = {os.path.basename(c.relative_path): c for c in cands}
            self.assertEqual(by_name["CommonEvents.json"].translatable_entries, 1)
            self.assertEqual(by_name["MapInfos.json"].translatable_entries, 0)

    def test_cross02_unity_bounded_gzip_zlib_deflate_lzma_bombs(self) -> None:
        raw_zeros = b"\x00" * (256 * 1024)
        gz_bomb = gzip.compress(raw_zeros)
        zlib_bomb = zlib.compress(raw_zeros)
        co = zlib.compressobj(9, zlib.DEFLATED, -zlib.MAX_WBITS)
        deflate_bomb = co.compress(raw_zeros) + co.flush()
        lzma_bomb = lzma.compress(raw_zeros)

        # تتوقف الدوال المحدودة فوراً عند تجاوز السقف دون إغراق الذاكرة
        self.assertIsNone(_decompress_gzip_bounded(gz_bomb, 4096))
        self.assertIsNone(_decompress_zlib_bounded(zlib_bomb, zlib.MAX_WBITS, 4096))
        self.assertIsNone(_decompress_zlib_bounded(deflate_bomb, -zlib.MAX_WBITS, 4096))
        self.assertIsNone(_decompress_lzma_bounded(lzma_bomb, 4096))
        # تدفق zlib مبتور يُرفض ولا يُعيد بيانات جزئية
        self.assertIsNone(_decompress_zlib_bounded(zlib_bomb[:20], zlib.MAX_WBITS, 1024 * 1024))

        # والتحقق من قبول البيانات ضمن السقف
        small_json = b'{"title": "Bounded Payload"}'
        self.assertEqual(_decompress_gzip_bounded(gzip.compress(small_json), 4096), small_json)
        self.assertEqual(_decompress_zlib_bounded(zlib.compress(small_json), zlib.MAX_WBITS, 4096), small_json)
        self.assertEqual(_decompress_lzma_bounded(lzma.compress(small_json), 4096), small_json)

        # قنبلة 12MB تتجاوز MAX_SCRIPT_LEN (10MB) داخل decode_compressed_or_encoded_payload
        big_gz_bomb = gzip.compress(b"A" * (12 * 1024 * 1024))
        self.assertIsNone(decode_compressed_or_encoded_payload(big_gz_bomb))

        # UnityFS مزوّر بضغط LZMA يدّعي u_info_sz=1024 لكنه يفك 256KB -> يُرفض بأمان
        uf_hdr = bytearray(b"UnityFS\x00")
        uf_hdr.extend(struct.pack(">I", 7))
        uf_hdr.extend(b"5.x.x\x002022.3.1f1\x00")
        uf_hdr.extend(struct.pack(">QII", 512, len(lzma_bomb), 1024))
        uf_hdr.extend(struct.pack(">I", 0x01))  # info_comp = 1 (LZMA)
        self.assertEqual(extract_unityfs_nodes_from_bytes(bytes(uf_hdr) + lzma_bomb), [])

        # UnityFS مزوّر بضغط LZ4 يدّعي u_info_sz = 0x7FFFFFFF -> يُرفض فوراً بدون تخصيص ضخم
        uf_lz4_hdr = bytearray(b"UnityFS\x00")
        uf_lz4_hdr.extend(struct.pack(">I", 7))
        uf_lz4_hdr.extend(b"5.x.x\x002022.3.1f1\x00")
        uf_lz4_hdr.extend(struct.pack(">QII", 512, 8, 0x7FFFFFFF))
        uf_lz4_hdr.extend(struct.pack(">I", 0x02))
        self.assertEqual(extract_unityfs_nodes_from_bytes(bytes(uf_lz4_hdr) + b"\x00" * 8), [])

    def test_cross04_ttf_hhea_os2_normalization_checksums_and_ugui_overflow(self) -> None:
        fonts_dir = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "assets", "fonts")
        )
        for spec in BUNDLED_FONT_FAMILIES:
            src_path = os.path.join(fonts_dir, spec.regular_filename)
            with open(src_path, "rb") as f:
                orig_bytes = f.read()
            norm_bytes = normalize_ttf_vertical_metrics_bytes(orig_bytes)

            # قراءة hhea و OS/2 والتحقق من السقف < 1.30x em وتدقيق SFNT checksum
            num_tables = struct.unpack_from(">H", norm_bytes, 4)[0]
            tbls = {}
            for i in range(num_tables):
                rec = 12 + i * 16
                tag = norm_bytes[rec : rec + 4]
                chk, off, ln = struct.unpack_from(">III", norm_bytes, rec + 4)
                tbls[tag] = (chk, off, ln)

            head_chk, head_off, head_len = tbls[b"head"]
            upem = struct.unpack_from(">H", norm_bytes, head_off + 18)[0]
            hhea_chk, hhea_off, hhea_len = tbls[b"hhea"]
            asc, desc, gap = struct.unpack_from(">hhh", norm_bytes, hhea_off + 4)
            self.assertLessEqual((asc - desc + gap) / float(upem), 1.301, spec.regular_filename)
            self.assertEqual(_sfnt_table_checksum(norm_bytes[hhea_off : hhea_off + hhea_len]), hhea_chk)

            if b"OS/2" in tbls:
                os2_chk, os2_off, os2_len = tbls[b"OS/2"]
                t_asc, t_desc, t_gap, w_asc, w_desc = struct.unpack_from(">hhhHH", norm_bytes, os2_off + 68)
                self.assertLessEqual((t_asc - t_desc + t_gap) / float(upem), 1.301, spec.regular_filename)
                self.assertLessEqual((w_asc + w_desc) / float(upem), 1.301, spec.regular_filename)
                self.assertEqual(_sfnt_table_checksum(norm_bytes[os2_off : os2_off + os2_len]), os2_chk)

            # مجموع الخط الكلي يطابق 0xB1B0AFBA
            self.assertEqual(_sfnt_table_checksum(norm_bytes), 0xB1B0AFBA, spec.regular_filename)
            head_zeroed = bytearray(norm_bytes[head_off : head_off + head_len])
            head_zeroed[8:12] = b"\x00\x00\x00\x00"
            self.assertEqual(_sfnt_table_checksum(bytes(head_zeroed)), head_chk)

        # التحقق من نشر الخط المطبَّع دون المساس بالملف الأصلي
        with tempfile.TemporaryDirectory() as tmp:
            src_noto = os.path.join(fonts_dir, "NotoKufiArabic-Regular.ttf")
            dst_noto = os.path.join(tmp, "ArabicFont.ttf")
            deploy_normalized_arabic_font(src_noto, dst_noto)
            with open(dst_noto, "rb") as f:
                deployed = f.read()
            self.assertEqual(_sfnt_table_checksum(deployed), 0xB1B0AFBA)

        # التحقق من ترجمة ArabicRuntimeInjector.cs مع EnsureUguiArabicVerticalOverflow
        csc = find_csc_compiler()
        if csc:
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
                    eng_il2cpp, os.path.join(tmp, "il2cpp.dll")
                )
                self.assertTrue(ok_il2cpp, msg_il2cpp)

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
            self.assertIn("EnsureUguiArabicVerticalOverflow", cs_src)

    @staticmethod
    def _build_godot4_gdc_blob(
        identifiers: list,
        constants: list,
        token_pairs: list,
        *,
        version: int = 101,
    ) -> bytes:
        ident_buf = bytearray()
        for ident in identifiers:
            ident_buf.extend(struct.pack("<I", len(ident)))
            for ch in ident:
                ident_buf.extend(struct.pack("<I", ord(ch) ^ 0xB6B6B6B6))

        const_buf = bytearray()
        for val in constants:
            if isinstance(val, str):
                utf8 = val.encode("utf-8")
                pad = (-len(utf8)) % 4
                const_buf.extend(struct.pack("<II", 4, len(utf8)))
                const_buf.extend(utf8)
                if pad:
                    const_buf.extend(b"\x00" * pad)
            elif isinstance(val, int):
                const_buf.extend(struct.pack("<Ii", 2, val))
            else:
                const_buf.extend(struct.pack("<I", 0))

        # جدول سطور فارغ متوافق مع line_cnt = 0 (صيغة Godot 4: tok_cnt * (u32 word, u32 line))
        tok_buf = bytearray()
        for tw, ln in token_pairs:
            tok_buf.extend(struct.pack("<II", tw, ln))

        payload = (
            struct.pack("<IIII", len(identifiers), len(constants), 0, len(token_pairs))
            + bytes(ident_buf)
            + bytes(const_buf)
            + bytes(tok_buf)
        )
        if version == 100:
            return GDSC_MAGIC + struct.pack("<I", 100) + payload
        return GDSC_MAGIC + struct.pack("<II", version, 0) + payload

    def test_godot4_gdc_v100_v101_parser_context_docstring_and_patcher(self) -> None:
        # رموز Godot 4: 0x82=ID, 0x83=CONST, 0x9C='=', 0xCD='(', 0xCE=')', 0xD1='.'
        idents = ["print", "attraction_label", "text", "skip_btn"]
        consts = [
            "[Game] Loaded from slot %d",  # 0: داخل print -> يُستبعد
            "Stop playback now.",           # 1: Docstring على سطر مستقل -> يُستبعد
            "Attraction: %d/10",            # 2: إسناد إلى .text -> يُحفظ
            "Auto Skip: OFF",               # 3: إسناد إلى .text -> يُحفظ
        ]
        # بناء تدفق الرموز مع تغير أرقام الأسطر
        toks = [
            (0x82 | (0 << 8), 10), (0xCD, 10), (0x83 | (0 << 8), 10), (0xCE, 10),
            (0x83 | (1 << 8), 12),
            (0x82 | (1 << 8), 14), (0xD1, 14), (0x82 | (2 << 8), 14), (0x9C, 14), (0x83 | (2 << 8), 14),
            (0x82 | (3 << 8), 15), (0xD1, 15), (0x82 | (2 << 8), 15), (0x9C, 15), (0x83 | (3 << 8), 15),
        ]
        for ver in (100, 101):
            blob = self._build_godot4_gdc_blob(idents, consts, toks, version=ver)
            parsed = parse_gdc_bytecode(blob)
            self.assertIsNotNone(parsed, f"ver={ver}")
            self.assertTrue(parsed.is_godot4)
            self.assertEqual(parsed.identifiers, idents)

            ctx = analyze_gdc_constant_contexts(parsed)
            self.assertEqual(ctx[0], [(False, False)])
            self.assertEqual(ctx[1], [(False, False)])
            self.assertEqual(ctx[2], [(True, True)])
            self.assertEqual(ctx[3], [(True, True)])

            with tempfile.TemporaryDirectory() as tmp:
                pck_path = os.path.join(tmp, "g4.pck")
                with open(pck_path, "wb") as f:
                    f.write(
                        build_godot_pck_blob(
                            {"res://scripts/ui.gdc": blob},
                            pack_format_version=2,
                            godot_version=(4, 6, 2),
                        )
                    )
                pck_info = parse_pck_header_and_entries(pck_path)
                ent = pck_info.entries_by_res_lower["res://scripts/ui.gdc"]
                is_sib, items, _ = extract_translatable_gdc_entries(pck_info, ent)
                self.assertFalse(is_sib)
                extracted_vals = [v for _, _, v in items]
                self.assertEqual(extracted_vals, ["Attraction: %d/10", "Auto Skip: OFF"])

            patched = patch_gdc_bytecode(blob, {2: "الإعجاب: %d/10", 3: "التخطي التلقائي: إيقاف"})
            re_parsed = parse_gdc_bytecode(patched)
            self.assertIsNotNone(re_parsed)
            self.assertEqual(re_parsed.constants[0].value, "[Game] Loaded from slot %d")
            self.assertEqual(re_parsed.constants[2].value, "الإعجاب: %d/10")
            self.assertEqual(re_parsed.constants[3].value, "التخطي التلقائي: إيقاف")

    def test_godot_pck_json_override_path_workflow_filter_and_ltr_layout_guard(self) -> None:
        story_json = json.dumps(
            {
                "meta": {"title": "Sigma Date - Episode 1", "version": "7.0", "language": "en"},
                "script": [
                    {"type": "label", "label": "start"},
                    {"type": "bg", "id": "living_room"},
                    {"type": "show", "char": "elena", "expr": "happy"},
                    {"type": "say", "char": "elena", "expr": "happy", "text": "Welcome! I'm Elena."},
                    {"type": "choice", "options": [{"text": "Talk to Elena", "jump": "evening"}]},
                    {"type": "jump", "label": "evening"},
                ],
            },
            ensure_ascii=False,
        ).encode("utf-8")
        workflow_json = json.dumps(
            {
                "1": {"class_type": "Qwen3TTSLoader", "inputs": {"attn_mode": "sdpa", "model_repo": "Qwen/TTS"}},
                "2": {"class_type": "LoadAudio", "inputs": {"audio_path": "voice.mp3", "prompt": "Hello world test"}},
            }
        ).encode("utf-8")
        gdc_blob = self._build_godot4_gdc_blob(
            ["btn", "text"],
            ["Auto Skip: OFF"],
            [(0x82 | (0 << 8), 5), (0xD1, 5), (0x82 | (1 << 8), 5), (0x9C, 5), (0x83 | (0 << 8), 5)],
            version=101,
        )

        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "SigmaTest.exe")
            pck_path = os.path.join(tmp, "SigmaTest.pck")
            _build_minimal_godot_exe(exe_path)
            with open(pck_path, "wb") as f:
                f.write(
                    build_godot_pck_blob(
                        {
                            "res://project.binary": _make_ecfg_v4("SigmaTest"),
                            "res://data/story.json": story_json,
                            "res://workflows/tts_api_test.json": workflow_json,
                            "res://tests/test_ui.gdc": gdc_blob,
                            "res://scripts/hud.gdc": gdc_blob,
                        },
                        pack_format_version=3,
                        godot_version=(4, 6, 2),
                    )
                )

            def fake_ep(batch_text, ep, sl, tl):
                return (
                    batch_text.replace("Sigma Date - Episode 1", "تاريخ سيجما - الحلقة 1")
                    .replace("Welcome! I'm Elena.", "مرحباً! أنا إيلينا.")
                    .replace("Talk to Elena", "تحدث مع إيلينا")
                    .replace("Auto Skip: OFF", "التخطي التلقائي: إيقاف")
                )

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp)
            self.assertTrue(rep.success, rep.errors)

            sel_rels = {c.relative_path for c in rep.selected_files}
            self.assertIn("SigmaTest.pck::res://data/story.json", sel_rels)
            self.assertIn("SigmaTest.pck::res://scripts/hud.gdc", sel_rels)
            self.assertFalse(any("workflows/" in r for r in sel_rels))
            self.assertFalse(any("tests/" in r for r in sel_rels))

            # 1) ملف story.json يُكتب في _pck_overrides ويُحزم في res://data/story.json داخل arabic_patch.pck
            ov_story = os.path.join(tmp, "arabic_l10n", "_pck_overrides", "data", "story.json")
            self.assertTrue(os.path.isfile(ov_story))
            self.assertFalse(os.path.exists(os.path.join(tmp, "arabic_l10n", "data", "story.json")))

            with open(ov_story, "r", encoding="utf-8") as f:
                patched_story = json.load(f)
            self.assertEqual(patched_story["meta"]["language"], "en")
            self.assertEqual(patched_story["meta"]["title"], "تاريخ سيجما - الحلقة 1")
            self.assertEqual(patched_story["script"][0], {"type": "label", "label": "start"})
            self.assertEqual(patched_story["script"][1], {"type": "bg", "id": "living_room"})
            self.assertEqual(patched_story["script"][2], {"type": "show", "char": "elena", "expr": "happy"})
            self.assertEqual(patched_story["script"][3]["type"], "say")
            self.assertEqual(patched_story["script"][3]["char"], "elena")
            self.assertEqual(patched_story["script"][3]["expr"], "happy")
            self.assertEqual(patched_story["script"][3]["text"], "مرحباً! أنا إيلينا.")
            self.assertEqual(patched_story["script"][4]["options"][0]["jump"], "evening")
            self.assertEqual(patched_story["script"][4]["options"][0]["text"], "تحدث مع إيلينا")
            self.assertEqual(patched_story["script"][5], {"type": "jump", "label": "evening"})

            patch_pck = os.path.join(tmp, "arabic_l10n", "arabic_patch.pck")
            patch_info = parse_pck_header_and_entries(patch_pck)
            self.assertIsNotNone(patch_info)
            p_by_res = {e.res_path: e for e in patch_info.entries}
            self.assertIn("res://data/story.json", p_by_res)
            self.assertIn("res://scripts/hud.gdc", p_by_res)
            self.assertNotIn("res://workflows/tts_api_test.json", p_by_res)

            # 2) حاقن Godot 4 يمنع انقلاب واجهة LTR ويضبط text_direction وحجم الأزرار الثابتة
            autoload_gd = os.path.join(tmp, "arabic_l10n", "arabic_autoload.gd")
            with open(autoload_gd, "r", encoding="utf-8") as f:
                gd_txt = f.read()
            self.assertIn("Control.LAYOUT_DIRECTION_LTR", gd_txt)
            self.assertIn("Control.TEXT_DIRECTION_AUTO", gd_txt)
            self.assertIn("func _fit_fixed_button(btn: Button) -> void:", gd_txt)


if __name__ == "__main__":
    unittest.main()
