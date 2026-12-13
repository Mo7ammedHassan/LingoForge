# -*- coding: utf-8 -*-
"""اختبارات توافق حزم Unreal Engine (.pak v3/v4/v8A) و(.locmeta v0/v1) ومنع تكرار وكيل الخط."""

import hashlib
import os
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.backup import BackupManager
from core.models import EngineInfo
from core.pipeline import AutoTranslatorPipeline
from engines.unreal import pak_parser
from engines.unreal.detector import UnrealLayout
from engines.unreal.exe_loctext_extractor import build_mock_unreal_loctext_pe64
from engines.unreal.font_patcher import parse_uasset_summary_and_names
from engines.unreal.injector import UnrealInjector
from engines.unreal.pak_parser import (
    UASSET_MAGIC,
    UASSET_MAGIC_BYTES,
    _resolve_compression_name,
    build_unreal_pak_blob,
    parse_pak_header_and_entries,
    read_pak_entry_bytes,
    read_pak_footer_layout,
)
from engines.unreal.uasset_datatable import (
    clear_uasset_datatable_cache,
    extract_unreal_datatable_strings,
    parse_datatable_uasset_pair,
    patch_datatable_uasset_pair,
)
from engines.unreal.runtime_font_proxy import (
    _runtime_x64_dir,
    deploy_unreal_runtime_font_proxy,
    inspect_unreal_exe_for_font_proxy,
)
from formats.locres_handler import (
    LOCMETA_MAGIC,
    LOCRES_MAGIC,
    VERSION_COMPACT,
    VERSION_LEGACY,
    build_locmeta_bytes,
    build_locres_bytes,
    detect_exe_locres_capabilities,
    parse_locmeta_bytes,
    parse_locres_bytes,
    write_fstring,
)
from formats.unreal_pak_handler import (
    UnrealExeLocTextFormatHandler,
    UnrealPakFormatHandler,
    UnrealUassetFTextFormatHandler,
    clear_unreal_staging,
    load_staging_manifest,
)
from translators.google_batch import GoogleBatchTranslator


def _build_pak_v8a_blob(files: dict, mount_point: str = "../../../") -> bytes:
    """بناء حزمة UE 4.22 Pak v8A تحتوي على 4 خانات لضغط الطرق (172 بايت من النهاية)."""
    base = build_unreal_pak_blob(files, mount_point=mount_point, version=8, compression_slots=4)
    return base


def _build_proxy_test_pe64(path: str, imported_dlls=("version.dll", "dwmapi.dll")) -> None:
    """بناء PE64 تجريبي يحتوي جدول استيراد + دالة FT_New_Memory_Face لقياس اختيار وكيل DLL."""
    text_rptr, text_vrva = 0x0400, 0x1000
    text_size = 0x3000
    rdata_vrva = text_vrva + text_size
    rdata_rptr = text_rptr + text_size
    rdata_size = 0x1000
    pdata_vrva = rdata_vrva + rdata_size
    pdata_rptr = rdata_rptr + rdata_size
    pdata_size = 0x1000
    size_of_image = pdata_vrva + pdata_size

    text_buf = bytearray(text_size)
    rdata_buf = bytearray(rdata_size)
    pdata_buf = bytearray(pdata_size)

    str_off = (len(imported_dlls) + 1) * 20
    for idx, dll in enumerate(imported_dlls):
        name_rva = rdata_vrva + str_off
        struct.pack_into("<IIIII", rdata_buf, idx * 20, 0, 0, 0, name_rva, 0)
        b_name = dll.encode("ascii") + b"\x00"
        rdata_buf[str_off : str_off + len(b_name)] = b_name
        str_off += len(b_name)

    ft_new_rva = 0x1000
    call_site = 0x1050
    target_rva = 0x2000
    code_ft = b"\x48\x89\xd3\x48\x85\xdb\xb8\x06\x00\x00\x00\xc6\x44\x24\x30\x01"
    text_buf[0 : len(code_ft)] = code_ft
    text_buf[call_site - text_vrva : call_site - text_vrva + 5] = b"\xe8" + struct.pack(
        "<i", target_rva - (call_site + 5)
    )

    funcs_spec = [
        (ft_new_rva, ft_new_rva + 0x90),
        (target_rva, target_rva + 2500),
        (target_rva + 2500, target_rva + 5000),
    ]
    for idx, (b, e) in enumerate(funcs_spec):
        struct.pack_into("<III", pdata_buf, idx * 12, b, e, 0)

    pe_off = 0x80
    opt_sz = 0xF0
    num_sec = 3
    hdr = bytearray(text_rptr)
    hdr[0:2] = b"MZ"
    struct.pack_into("<I", hdr, 0x3C, pe_off)
    hdr[pe_off : pe_off + 4] = b"PE\x00\x00"
    struct.pack_into("<HHIIIHH", hdr, pe_off + 4, 0x8664, num_sec, 0x5A271A0E, 0, 0, opt_sz, 0x22)
    opt = pe_off + 24
    struct.pack_into("<H", hdr, opt, 0x20B)
    struct.pack_into("<Q", hdr, opt + 24, 0x140000000)
    struct.pack_into("<II", hdr, opt + 32, 0x1000, 0x200)
    struct.pack_into("<II", hdr, opt + 56, size_of_image, text_rptr)
    struct.pack_into("<I", hdr, opt + 108, 16)
    dd = opt + 112
    struct.pack_into("<II", hdr, dd + 8, rdata_vrva, (len(imported_dlls) + 1) * 20)
    struct.pack_into("<II", hdr, dd + 24, pdata_vrva, len(funcs_spec) * 12)

    sec_off = opt + opt_sz
    for i, (sname, vs, vr, rs, rp, ch) in enumerate(
        (
            (b".text\x00\x00\x00", text_size, text_vrva, text_size, text_rptr, 0x60000020),
            (b".rdata\x00\x00", rdata_size, rdata_vrva, rdata_size, rdata_rptr, 0x40000040),
            (b".pdata\x00\x00", pdata_size, pdata_vrva, pdata_size, pdata_rptr, 0x40000040),
        )
    ):
        struct.pack_into("<8sIIIIIIHHI", hdr, sec_off + i * 40, sname, vs, vr, rs, rp, 0, 0, 0, 0, ch)

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(bytes(hdr) + bytes(text_buf) + bytes(rdata_buf) + bytes(pdata_buf))


class UnrealPakCompatTests(unittest.TestCase):
    def test_ue4_pak_v4_exe_loctext_pipeline_writes_v4_pak_and_v0_locmeta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "HelloNeighbor")
            bin_dir = os.path.join(proj, "Binaries", "Win64")
            paks_dir = os.path.join(proj, "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            exe_path = os.path.join(bin_dir, "HelloNeighbor-Win64-Shipping.exe")
            loctext_pe = build_mock_unreal_loctext_pe64(
                [("HelloNeighbor", "PlayBtn", "Start Game"), ("HelloNeighbor", "QuitBtn", "Quit")],
                project_name="HelloNeighbor",
                ue_mode="ue4",
            )
            with open(exe_path, "wb") as f:
                f.write(loctext_pe)

            engine_locres = build_locres_bytes([("Engine", "Ok", "OK")], version=1)
            engine_locmeta = build_locmeta_bytes("en", "en/Engine.locres", compiled_cultures=[], version=0)
            base_pak = os.path.join(paks_dir, "HelloNeighbor-WindowsNoEditor.pak")
            with open(base_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "Engine/Content/Localization/Engine/en/Engine.locres": engine_locres,
                            "Engine/Content/Localization/Engine/Engine.locmeta": engine_locmeta,
                        },
                        version=4,
                    )
                )

            def fake_ep(batch_text, _ep, _sl, _tl):
                return "\n".join("ع:" + ln for ln in batch_text.splitlines())

            pipe = AutoTranslatorPipeline(
                translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
            )
            rep = pipe.translate(tmp, skip_inject=False)
            self.assertTrue(rep.success, rep.errors)

            manifest = load_staging_manifest(tmp)
            for meta in manifest.get("entries", {}).values():
                self.assertEqual(meta.get("pak_version"), 4)

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            self.assertTrue(os.path.isfile(mod_pak))
            self.assertEqual(read_pak_footer_layout(mod_pak), (4, 5))

            parsed_mod = parse_pak_header_and_entries(mod_pak, auto_resolve_key=False)
            self.assertIsNotNone(parsed_mod)
            self.assertEqual(parsed_mod.version, 4)
            locmeta_entry = next(
                (e for e in parsed_mod.entries if e.path.lower().endswith("game.locmeta")),
                None,
            )
            self.assertIsNotNone(locmeta_entry)
            lm_parsed = parse_locmeta_bytes(read_pak_entry_bytes(parsed_mod, locmeta_entry))
            self.assertEqual(lm_parsed.version, 0)

            override_locmeta = os.path.join(
                proj, "Content", "Localization", "ArabicOverride", "ArabicOverride.locmeta"
            )
            with open(override_locmeta, "rb") as f:
                self.assertEqual(parse_locmeta_bytes(f.read()).version, 0)

    def test_ue4_pak_v3_without_locmeta_writes_v3_pak_and_v0_locmeta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "FinchGame")
            bin_dir = os.path.join(proj, "Binaries", "Win64")
            paks_dir = os.path.join(proj, "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            exe_path = os.path.join(bin_dir, "FinchGame-Win64-Shipping.exe")
            loctext_pe = build_mock_unreal_loctext_pe64(
                [("FinchGame", "Continue", "Continue"), ("FinchGame", "Exit", "Exit")],
                project_name="FinchGame",
                ue_mode="ue4",
            )
            with open(exe_path, "wb") as f:
                f.write(loctext_pe)

            base_pak = os.path.join(paks_dir, "FinchGame_Win64.pak")
            with open(base_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {"FinchGame/Content/Data/Dummy.txt": b"v3"},
                        version=3,
                    )
                )

            handler = UnrealExeLocTextFormatHandler()
            doc = handler.load(f"{exe_path}::LOCTEXT/FinchGame")
            self.assertEqual(doc.raw_data.get("pak_version"), 3)
            doc.game_dir = tmp
            handler.save(f"{exe_path}::LOCTEXT/FinchGame", doc, {doc.entries[0][0]: "متابعة"})

            res = UnrealInjector().inject(
                EngineInfo(
                    engine_name="Unreal Engine",
                    supported=True,
                    game_dir=tmp,
                    architecture="x64",
                    exe_path=exe_path,
                    data_dir=os.path.join(proj, "Content"),
                    requires_arabic_shaping=False,
                ),
                skip_runtime_font=True,
            )
            self.assertTrue(res.success, res.message)

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            self.assertEqual(read_pak_footer_layout(mod_pak), (3, 5))
            parsed_mod = parse_pak_header_and_entries(mod_pak, auto_resolve_key=False)
            self.assertEqual(parsed_mod.version, 3)

            locmeta_entry = next(
                (e for e in parsed_mod.entries if e.path.lower().endswith("game.locmeta")),
                None,
            )
            self.assertIsNotNone(locmeta_entry)
            self.assertEqual(parse_locmeta_bytes(read_pak_entry_bytes(parsed_mod, locmeta_entry)).version, 0)

            override_locmeta = os.path.join(
                proj, "Content", "Localization", "ArabicOverride", "ArabicOverride.locmeta"
            )
            with open(override_locmeta, "rb") as f:
                self.assertEqual(parse_locmeta_bytes(f.read()).version, 0)

    def test_ue422_pak_v8a_four_compression_slots_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "Ue422Game")
            paks_dir = os.path.join(proj, "Content", "Paks")
            os.makedirs(paks_dir, exist_ok=True)
            base_pak = os.path.join(paks_dir, "Ue422Game-WindowsNoEditor.pak")
            loc_en = build_locres_bytes([("Menu", "Play", "Play")], version=2)
            with open(base_pak, "wb") as f:
                f.write(_build_pak_v8a_blob({"Ue422Game/Content/Localization/Game/en/Game.locres": loc_en}))

            self.assertEqual(read_pak_footer_layout(base_pak), (8, 4))

            pak_handler = UnrealPakFormatHandler()
            vpath = f"{base_pak}::Ue422Game/Content/Localization/Game/en/Game.locres"
            doc = pak_handler.load(vpath)
            doc.game_dir = tmp
            pak_handler.save(vpath, doc, {doc.entries[0][0]: "ابدأ"})

            res = UnrealInjector().inject(
                EngineInfo(
                    engine_name="Unreal Engine",
                    supported=True,
                    game_dir=tmp,
                    architecture="x64",
                    data_dir=os.path.join(proj, "Content"),
                    requires_arabic_shaping=False,
                ),
                skip_runtime_font=True,
            )
            self.assertTrue(res.success)
            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            self.assertEqual(read_pak_footer_layout(mod_pak), (8, 4))
            with open(mod_pak, "rb") as f:
                raw_mod = f.read()
            self.assertEqual(raw_mod[-172:-168], b"\xe1\x12\x6f\x5a")

    def test_update_font_heals_poisoned_v8_mod_pak_and_v1_locmeta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "HealGame")
            paks_dir = os.path.join(proj, "Content", "Paks")
            mods_dir = os.path.join(paks_dir, "~mods")
            os.makedirs(mods_dir, exist_ok=True)

            base_pak = os.path.join(paks_dir, "HealGame_Win64.pak")
            with open(base_pak, "wb") as f:
                f.write(build_unreal_pak_blob({"HealGame/Content/Stub.txt": b"v3"}, version=3))

            bad_locres = build_locres_bytes([("UI", "Start", "ابدأ")], version=1)
            bad_locmeta = build_locmeta_bytes("en", "en/Game.locres", compiled_cultures=["en", "ar"], version=1)
            mod_pak = os.path.join(mods_dir, "z_ArabicL10n_P.pak")
            with open(mod_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "HealGame/Content/Localization/Game/en/Game.locres": bad_locres,
                            "HealGame/Content/Localization/Game/ar/Game.locres": bad_locres,
                            "HealGame/Content/Localization/Game/Game.locmeta": bad_locmeta,
                        },
                        version=8,
                    )
                )

            eng = EngineInfo(
                engine_name="Unreal Engine",
                supported=True,
                game_dir=tmp,
                architecture="x64",
                data_dir=os.path.join(proj, "Content"),
                requires_arabic_shaping=False,
            )
            res = UnrealInjector().update_arabic_font(eng)
            self.assertTrue(res.success, res.message)
            self.assertEqual(read_pak_footer_layout(mod_pak), (3, 5))

            healed = parse_pak_header_and_entries(mod_pak, auto_resolve_key=False)
            self.assertEqual(healed.version, 3)
            lm_ent = next((e for e in healed.entries if e.path.lower().endswith("game.locmeta")), None)
            self.assertIsNotNone(lm_ent)
            self.assertEqual(parse_locmeta_bytes(read_pak_entry_bytes(healed, lm_ent)).version, 0)
            lr_ent = next((e for e in healed.entries if e.path.lower().endswith("en/game.locres")), None)
            self.assertIsNotNone(lr_ent)
            parsed_lr = parse_locres_bytes(read_pak_entry_bytes(healed, lr_ent))
            self.assertEqual(parsed_lr.namespaces[0].entries[0].text, "ابدأ")

    def test_duplicate_proxy_dll_prevented_and_stale_duplicate_cleaned_without_touching_third_party(self) -> None:
        # 1. نسخة سابقة غير مسجلة من وكيل الأداة (version.dll): يُعاد استخدامها دون نشر dwmapi.dll
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = os.path.join(tmp, "MyGame", "Binaries", "Win64")
            content_dir = os.path.join(tmp, "MyGame", "Content")
            os.makedirs(exe_dir, exist_ok=True)
            os.makedirs(content_dir, exist_ok=True)
            exe_path = os.path.join(exe_dir, "MyGame-Win64-Shipping.exe")
            _build_proxy_test_pe64(exe_path, imported_dlls=("version.dll", "dwmapi.dll"))

            bundled_ver = os.path.join(_runtime_x64_dir(), "version.dll")
            bundled_dwm = os.path.join(_runtime_x64_dir(), "dwmapi.dll")
            if not (os.path.isfile(bundled_ver) and os.path.isfile(bundled_dwm)):
                self.skipTest("الوكلاء المبنيون غير موجودين.")

            ver_dst = os.path.join(exe_dir, "version.dll")
            dwm_dst = os.path.join(exe_dir, "dwmapi.dll")
            with open(bundled_ver, "rb") as src, open(ver_dst, "wb") as dst:
                dst.write(src.read())
            # وضع نسخة مكررة سابقة من dwmapi.dll أيضاً للتحقق من تنظيفها
            with open(bundled_dwm, "rb") as src, open(dwm_dst, "wb") as dst:
                dst.write(src.read())

            hook_info = inspect_unreal_exe_for_font_proxy(exe_path, tmp)
            self.assertEqual(hook_info.chosen_proxy_dll, "version.dll")

            font_src = os.path.join(_runtime_x64_dir(), "..", "..", "..", "assets", "fonts", "IBMPlexSansArabic-Regular.ttf")
            font_src = os.path.abspath(font_src)
            if not os.path.isfile(font_src):
                font_src = os.path.join(os.path.dirname(os.path.dirname(__file__)), "assets", "fonts", "IBMPlexSansArabic-Regular.ttf")
            dst_font = os.path.join(content_dir, "Localization", "ArabicFonts", os.path.basename(font_src))
            os.makedirs(os.path.dirname(dst_font), exist_ok=True)
            with open(font_src, "rb") as sf, open(dst_font, "wb") as df:
                df.write(sf.read())

            layout = UnrealLayout(game_dir=tmp, is_unreal=True, exe_path=exe_path, content_dir=content_dir)
            created, chosen_name, warns = deploy_unreal_runtime_font_proxy(
                game_dir=tmp,
                content_dir=content_dir,
                dst_font=dst_font,
                layout=layout,
            )
            self.assertEqual(chosen_name, "version.dll")
            self.assertTrue(os.path.isfile(ver_dst))
            self.assertFalse(os.path.exists(ver_dst + ".bak"))
            self.assertFalse(os.path.exists(dwm_dst), f"Duplicate dwmapi.dll should have been removed; warns={warns}")
            self.assertTrue(created)

        # 2. إضافة طرف ثالث في version.dll: لا تُمس ولا تُحذف، ويتم اختيار dwmapi.dll بأمان
        with tempfile.TemporaryDirectory() as tmp2:
            exe_dir2 = os.path.join(tmp2, "ModdedGame", "Binaries", "Win64")
            content_dir2 = os.path.join(tmp2, "ModdedGame", "Content")
            os.makedirs(exe_dir2, exist_ok=True)
            os.makedirs(content_dir2, exist_ok=True)
            exe_path2 = os.path.join(exe_dir2, "ModdedGame-Win64-Shipping.exe")
            _build_proxy_test_pe64(exe_path2, imported_dlls=("version.dll", "dwmapi.dll"))

            third_party_ver = os.path.join(exe_dir2, "version.dll")
            third_party_bytes = b"MZ_THIRD_PARTY_MOD_LOADER_NOT_OURS"
            with open(third_party_ver, "wb") as f:
                f.write(third_party_bytes)

            hook_info2 = inspect_unreal_exe_for_font_proxy(exe_path2, tmp2)
            self.assertEqual(hook_info2.chosen_proxy_dll, "dwmapi.dll")

            dst_font2 = os.path.join(content_dir2, "Localization", "ArabicFonts", os.path.basename(font_src))
            os.makedirs(os.path.dirname(dst_font2), exist_ok=True)
            with open(font_src, "rb") as sf, open(dst_font2, "wb") as df:
                df.write(sf.read())

            layout2 = UnrealLayout(game_dir=tmp2, is_unreal=True, exe_path=exe_path2, content_dir=content_dir2)
            _, chosen_name2, _ = deploy_unreal_runtime_font_proxy(
                game_dir=tmp2,
                content_dir=content_dir2,
                dst_font=dst_font2,
                layout=layout2,
            )
            self.assertEqual(chosen_name2, "dwmapi.dll")
            with open(third_party_ver, "rb") as f:
                self.assertEqual(f.read(), third_party_bytes)
            self.assertTrue(os.path.isfile(os.path.join(exe_dir2, "dwmapi.dll")))

            # التأكد أن التراجع (rollback) يحذف dwmapi.dll ولا يلمس version.dll للطرف الثالث
            BackupManager.rollback(tmp2)
            self.assertTrue(os.path.isfile(third_party_ver))
            self.assertFalse(os.path.exists(os.path.join(exe_dir2, "dwmapi.dll")))

    def test_ue4_legacy_pre_414_binary_writes_and_heals_v0_locres_without_magic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "FinchLegacy")
            bin_dir = os.path.join(proj, "Binaries", "Win64")
            paks_dir = os.path.join(proj, "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            exe_path = os.path.join(bin_dir, "FinchLegacy-Win64-Shipping.exe")
            loctext_pe = build_mock_unreal_loctext_pe64(
                [("FinchLegacy", "Continue", "Continue"), ("FinchLegacy", "Exit", "Exit")],
                project_name="FinchLegacy",
                ue_mode="ue4",
            )
            # تضمين سلسلة ".locres" بـ UTF-16LE فقط بدون LOCRES_MAGIC وبدون .locmeta (بصمة UE 4.10–4.13)
            with open(exe_path, "wb") as f:
                f.write(loctext_pe + ".locres".encode("utf-16-le"))

            self.assertEqual(detect_exe_locres_capabilities(exe_path), (VERSION_LEGACY, False))

            base_pak = os.path.join(paks_dir, "FinchLegacy_Win64.pak")
            with open(base_pak, "wb") as f:
                f.write(build_unreal_pak_blob({"FinchLegacy/Content/Data/Dummy.txt": b"v3"}, version=3))

            handler = UnrealExeLocTextFormatHandler()
            doc = handler.load(f"{exe_path}::LOCTEXT/FinchLegacy")
            self.assertEqual(doc.raw_data["locres"].version, VERSION_LEGACY)
            doc.game_dir = tmp
            handler.save(f"{exe_path}::LOCTEXT/FinchLegacy", doc, {doc.entries[0][0]: "متابعة"})

            res = UnrealInjector().inject(
                EngineInfo(
                    engine_name="Unreal Engine",
                    supported=True,
                    game_dir=tmp,
                    architecture="x64",
                    exe_path=exe_path,
                    data_dir=os.path.join(proj, "Content"),
                    requires_arabic_shaping=False,
                ),
                skip_runtime_font=True,
            )
            self.assertTrue(res.success, res.message)

            mod_pak = os.path.join(paks_dir, "~mods", "z_ArabicL10n_P.pak")
            parsed_mod = parse_pak_header_and_entries(mod_pak, auto_resolve_key=False)
            self.assertEqual(parsed_mod.version, 3)
            self.assertFalse(any(e.path.lower().endswith(".locmeta") for e in parsed_mod.entries))

            lr_ent = next(e for e in parsed_mod.entries if e.path.lower().endswith("en/game.locres"))
            lr_bytes = read_pak_entry_bytes(parsed_mod, lr_ent)
            self.assertFalse(lr_bytes.startswith(LOCRES_MAGIC))
            self.assertEqual(parse_locres_bytes(lr_bytes).version, VERSION_LEGACY)

            loose_en = os.path.join(
                proj, "Content", "Localization", "ArabicOverride", "en", "ArabicOverride.locres"
            )
            loose_lm = os.path.join(
                proj, "Content", "Localization", "ArabicOverride", "ArabicOverride.locmeta"
            )
            self.assertFalse(os.path.exists(loose_lm))
            with open(loose_en, "rb") as f:
                loose_raw = f.read()
            self.assertFalse(loose_raw.startswith(LOCRES_MAGIC))
            self.assertEqual(parse_locres_bytes(loose_raw).version, VERSION_LEGACY)

            # محاكاة إصلاح ذاتي via update_arabic_font عند وجود v1 locres و .locmeta معيبة مسبقاً
            clear_unreal_staging(tmp)
            poisoned_v1 = build_locres_bytes([("FinchLegacy", "Continue", "متابعة")], version=VERSION_COMPACT)
            poisoned_lm = build_locmeta_bytes("en", "en/Game.locres", compiled_cultures=["en", "ar"], version=1)
            with open(mod_pak, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {
                            "FinchLegacy/Content/Localization/Game/en/Game.locres": poisoned_v1,
                            "FinchLegacy/Content/Localization/Game/ar/Game.locres": poisoned_v1,
                            "FinchLegacy/Content/Localization/Game/Game.locmeta": poisoned_lm,
                        },
                        version=3,
                    )
                )
            with open(loose_en, "wb") as f:
                f.write(poisoned_v1)
            with open(loose_lm, "wb") as f:
                f.write(poisoned_lm)

            heal_res = UnrealInjector().update_arabic_font(
                EngineInfo(
                    engine_name="Unreal Engine",
                    supported=True,
                    game_dir=tmp,
                    architecture="x64",
                    exe_path=exe_path,
                    data_dir=os.path.join(proj, "Content"),
                    requires_arabic_shaping=False,
                )
            )
            self.assertTrue(heal_res.success, heal_res.message)

            healed_mod = parse_pak_header_and_entries(mod_pak, auto_resolve_key=False)
            self.assertFalse(any(e.path.lower().endswith(".locmeta") for e in healed_mod.entries))
            healed_lr_ent = next(e for e in healed_mod.entries if e.path.lower().endswith("en/game.locres"))
            healed_lr_bytes = read_pak_entry_bytes(healed_mod, healed_lr_ent)
            self.assertFalse(healed_lr_bytes.startswith(LOCRES_MAGIC))
            healed_lr = parse_locres_bytes(healed_lr_bytes)
            self.assertEqual(healed_lr.version, VERSION_LEGACY)
            self.assertEqual(healed_lr.namespaces[0].entries[0].text, "متابعة")

            self.assertFalse(os.path.exists(loose_lm))
            with open(loose_en, "rb") as f:
                healed_loose = f.read()
            self.assertFalse(healed_loose.startswith(LOCRES_MAGIC))
            self.assertEqual(parse_locres_bytes(healed_loose).version, VERSION_LEGACY)
            self.assertEqual(parse_locres_bytes(healed_loose).namespaces[0].entries[0].text, "متابعة")

    def test_ue4_417_binary_capabilities_preserve_compact_v1_and_locmeta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe_path = os.path.join(tmp, "ModernUE4-Win64-Shipping.exe")
            with open(exe_path, "wb") as f:
                f.write(
                    build_mock_unreal_loctext_pe64(
                        [("Game", "Play", "Play")], project_name="Game", ue_mode="ue4"
                    )
                    + ".locres".encode("utf-16-le")
                    + LOCRES_MAGIC
                    + ".locmeta".encode("utf-16-le")
                    + LOCMETA_MAGIC
                )
            self.assertEqual(detect_exe_locres_capabilities(exe_path), (None, True))
            handler = UnrealExeLocTextFormatHandler()
            doc = handler.load(f"{exe_path}::LOCTEXT/Game")
            self.assertEqual(doc.raw_data["locres"].version, VERSION_COMPACT)

    def test_legacy_pak_compression_flags_bitmask_and_oodle_flag(self) -> None:
        self.assertEqual(_resolve_compression_name(3, 0, []), "None")
        self.assertEqual(_resolve_compression_name(3, 0x01, []), "Zlib")
        self.assertEqual(_resolve_compression_name(3, 0x11, []), "Zlib")
        self.assertEqual(_resolve_compression_name(3, 0x21, []), "Zlib")
        self.assertEqual(_resolve_compression_name(4, 0x12, []), "Gzip")
        self.assertEqual(_resolve_compression_name(3, 0x14, []), "Oodle")
        self.assertEqual(_resolve_compression_name(3, 0x4000, []), "Oodle")
        self.assertEqual(_resolve_compression_name(3, 0x4010, []), "Oodle")
        self.assertEqual(_resolve_compression_name(4, 0x4020, []), "Oodle")

    def test_read_pak_entry_bytes_max_bytes_partial_blocks(self) -> None:
        block_sz = 65536
        plain = (b"HEADER_DATA_" * 6000) + (b"TAIL_PAYLOAD_" * 6000)
        plain = plain[: block_sz * 2 + 1234]
        chunks = [plain[i : i + block_sz] for i in range(0, len(plain), block_sz)]
        comp_chunks = [zlib.compress(c) for c in chunks]

        def _entry_hdr(offset: int, csize: int, usize: int, m_idx: int, sha1: bytes, blk_starts_ends):
            parts = [struct.pack("<qqqI", offset, csize, usize, m_idx), sha1]
            parts.append(struct.pack("<I", len(blk_starts_ends)))
            for bs, be in blk_starts_ends:
                parts.append(struct.pack("<qq", bs, be))
            parts.append(struct.pack("<BI", 0, block_sz))
            return b"".join(parts)

        # Build dummy Pak v3 with 3-block Zlib (0x11 = Zlib | BiasMemory)
        hdr_probe_len = 28 + 20 + 4 + len(comp_chunks) * 16 + 5
        blocks_abs = []
        cursor = hdr_probe_len
        for cc in comp_chunks:
            blocks_abs.append((cursor, cursor + len(cc)))
            cursor += len(cc)
        payload = b"".join(comp_chunks)
        sha1 = hashlib.sha1(payload).digest()
        local_hdr = _entry_hdr(0, len(payload), len(plain), 0x11, sha1, blocks_abs)
        assert len(local_hdr) == hdr_probe_len

        index_off = len(local_hdr) + len(payload)
        idx_blob = b"".join([
            write_fstring("../../../"),
            struct.pack("<I", 1),
            write_fstring("Game/Content/BigAsset.uasset"),
            local_hdr,
        ])
        idx_sha1 = hashlib.sha1(idx_blob).digest()
        # Pak v3 footer: Encrypted(1) + Magic(4) + Version(4) + IndexOffset(8) + IndexSize(8) + IndexHash(20)
        footer = struct.pack("<BIIqq", 0, 0x5A6F12E1, 3, index_off, len(idx_blob)) + idx_sha1
        pak_bytes = local_hdr + payload + idx_blob + footer

        with tempfile.TemporaryDirectory() as tmp:
            pak_path = os.path.join(tmp, "MultiBlock.pak")
            with open(pak_path, "wb") as f:
                f.write(pak_bytes)
            pak = parse_pak_header_and_entries(pak_path, auto_resolve_key=False)
            self.assertIsNotNone(pak)
            ent = pak.entries[0]
            self.assertEqual(ent.compression_method, "Zlib")

            call_count = 0
            orig_decomp = pak_parser._decompress_chunk

            def _counting_decomp(*args, **kwargs):
                nonlocal call_count
                call_count += 1
                return orig_decomp(*args, **kwargs)

            with patch("engines.unreal.pak_parser._decompress_chunk", side_effect=_counting_decomp):
                peeked = read_pak_entry_bytes(pak, ent, max_bytes=4096)
            self.assertEqual(peeked, plain[:4096])
            self.assertEqual(call_count, 1)
            self.assertEqual(read_pak_entry_bytes(pak, ent), plain)

    def test_ue410_monolithic_datatable_in_audio_folder_extract_and_patch(self) -> None:
        names = [
            "/Game/Chapter1/Audio/Chapter1",
            "/Script/CoreUObject",
            "/Script/Engine",
            "Class",
            "Package",
            "ScriptStruct",
            "DataTable",
            "RowStruct",
            "ObjectProperty",
            "StrProperty",
            "En",
            "Fr",
            "De",
            "None",
            "Row_01",
            "DialogueRow",
        ]
        nidx = {n: i for i, n in enumerate(names)}
        name_map_bytes = b"".join(write_fstring(n) for n in names)

        # Build Summary (UE4.10: ver_ue4=482, legacy_ver=-6, NO TemplateIndex, NO HasPropertyGuid)
        pre_buf = bytearray()
        pre_buf += struct.pack("<Iiiii", UASSET_MAGIC, -6, 0, 482, 0)
        pre_buf += struct.pack("<i", 0)  # custom_ver_count
        total_hdr_off = len(pre_buf)
        pre_buf += struct.pack("<i", 0)  # TotalHeaderSize placeholder
        pre_buf += write_fstring("None")
        pre_buf += struct.pack("<I", 0x80000000)  # PackageFlags
        name_cnt_off = len(pre_buf)
        pre_buf += struct.pack("<iii", len(names), 0, 0)  # NameCount, NameOff, GatherableCnt
        after_pre_hdr = len(pre_buf) + 4  # GatherableOff
        # Summary body: GatherableOff(4) + ExpCnt/Off/ImpCnt/Off(16) + Depends/SoftCnt/SoftOff/Thumb(16) + Guid(16) + BulkDataStartOff(8)
        summary_mid_len = 4 + 16 + 16 + 16 + 8
        name_offset = len(pre_buf) + summary_mid_len
        imp_offset = name_offset + len(name_map_bytes)
        imports_bytes = b"".join([
            struct.pack("<iiiiiii", nidx["/Script/CoreUObject"], 0, nidx["Class"], 0, -2, nidx["DataTable"], 0),
            struct.pack("<iiiiiii", nidx["/Script/CoreUObject"], 0, nidx["Package"], 0, 0, nidx["/Script/Engine"], 0),
            struct.pack("<iiiiiii", nidx["/Script/CoreUObject"], 0, nidx["ScriptStruct"], 0, -2, nidx["DialogueRow"], 0),
        ])
        exp_offset = imp_offset + len(imports_bytes)
        exp_entry_len = 64  # 24B (ver<508 without TemplateIndex) + 8B (SerialSize32, SerialOffset32) + padding
        total_hdr_size = exp_offset + exp_entry_len

        # Build export body (UE4.10 ver_ue4=482: NO HasPropertyGuid byte!)
        exp_body = bytearray()
        exp_body += struct.pack(
            "<iiiiii",
            nidx["RowStruct"], 0,
            nidx["ObjectProperty"], 0,
            4, 0,
        )
        exp_body += struct.pack("<i", -3)  # Import 2
        exp_body += struct.pack("<ii", nidx["None"], 0)
        exp_body += struct.pack("<ii", 0, 1)  # bHasGuid=0, num_rows=1
        exp_body += struct.pack("<ii", nidx["Row_01"], 0)
        for col, text_val in (("En", "Hello Hero"), ("Fr", "Bonjour Heros"), ("De", "Hallo Held")):
            fstr = write_fstring(text_val)
            exp_body += struct.pack("<iiiiii", nidx[col], 0, nidx["StrProperty"], 0, len(fstr), 0)
            exp_body += fstr
        exp_body += struct.pack("<ii", nidx["None"], 0)

        bulk_start_val = total_hdr_size + len(exp_body)
        summary_mid = bytearray()
        summary_mid += struct.pack("<i", 0)  # GatherableTextDataOffset
        exp_cnt_off_check = len(pre_buf) + len(summary_mid)
        summary_mid += struct.pack("<iiii", 1, exp_offset, 3, imp_offset)
        summary_mid += struct.pack("<iiii", exp_offset, 0, 0, 0)  # Depends, SoftCnt, SoftOff, Thumb
        summary_mid += b"\x00" * 16  # PackageGuid
        summary_mid += struct.pack("<q", bulk_start_val)  # BulkDataStartOffset

        struct.pack_into("<i", pre_buf, total_hdr_off, total_hdr_size)
        struct.pack_into("<i", pre_buf, name_cnt_off + 4, name_offset)

        exp_entry = bytearray(exp_entry_len)
        struct.pack_into("<iiiiiI", exp_entry, 0, -1, 0, 0, nidx["/Game/Chapter1/Audio/Chapter1"], 0, 0x0001F327)
        struct.pack_into("<ii", exp_entry, 24, len(exp_body), total_hdr_size)

        uasset_bytes = bytes(pre_buf) + bytes(summary_mid) + name_map_bytes + imports_bytes + bytes(exp_entry) + bytes(exp_body) + UASSET_MAGIC_BYTES

        summary = parse_uasset_summary_and_names(uasset_bytes)
        self.assertIsNotNone(summary)
        self.assertEqual(summary["exports"][0]["object_name"], "/Game/Chapter1/Audio/Chapter1")
        self.assertEqual(summary["exports"][0]["object_flags"], 0x0001F327)

        with tempfile.TemporaryDirectory() as tmp:
            proj = os.path.join(tmp, "AudioDtGame")
            paks_dir = os.path.join(proj, "Content", "Paks")
            os.makedirs(paks_dir, exist_ok=True)
            pak_path = os.path.join(paks_dir, "AudioDtGame_Win64.pak")
            with open(pak_path, "wb") as f:
                f.write(
                    build_unreal_pak_blob(
                        {"AudioDtGame/Content/Chapter1/Audio/Chapter1.uasset": uasset_bytes},
                        version=3,
                    )
                )

            clear_uasset_datatable_cache()
            res = extract_unreal_datatable_strings(tmp)
            self.assertEqual(len(res.assets), 1, res.warnings)
            asset = res.assets[0]
            self.assertEqual(asset.pak_version, 3)
            self.assertEqual([f.clean_field_name for f in asset.fields], ["En"])
            self.assertEqual(asset.fields[0].value, "Hello Hero")

            patched_ua, patched_ue = patch_datatable_uasset_pair(asset, {0: "مرحباً بالبطل"})
            self.assertIsNone(patched_ue)
            re_parsed = parse_datatable_uasset_pair(patched_ua, None, uasset_path=asset.uasset_path, pak_version=3)
            self.assertIsNotNone(re_parsed)
            self.assertEqual(re_parsed.fields[0].value, "مرحباً بالبطل")

    def test_verified_official_oodle_dll_sha256_allowlist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game_dir = os.path.join(tmp, "OodleVerifyGame")
            bin_dir = os.path.join(game_dir, "Engine", "Binaries", "ThirdParty", "Oodle", "Win64")
            paks_dir = os.path.join(game_dir, "Game", "Content", "Paks")
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(paks_dir, exist_ok=True)

            fake_pak = os.path.join(paks_dir, "Game_Win64.pak")
            with open(fake_pak, "wb") as f:
                f.write(b"PAK")

            dll_path = os.path.join(bin_dir, "oo2core_4_win64.dll")
            dll_blob = b"MZ" + (b"\xAB" * 120_000)
            with open(dll_path, "wb") as f:
                f.write(dll_blob)
            dll_sha = hashlib.sha256(dll_blob).hexdigest()

            with pak_parser._OODLE_PATH_CACHE_LOCK:
                pak_parser._OODLE_PATH_CACHE.clear()
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LINGOFORGE_ALLOW_GAME_OODLE_DLL", None)
                with patch("engines.unreal.pak_parser.get_translator_root", return_value=tmp):
                    # غير المدرج في قائمة SHA-256 الرسمية يظل مرفوضاً
                    self.assertIsNone(pak_parser._find_oodle_dll(fake_pak))

                    # وعند تطابق بصمة SHA-256 مع القائمة الرسمية يُقبل تلقائياً
                    with pak_parser._OODLE_PATH_CACHE_LOCK:
                        pak_parser._OODLE_PATH_CACHE.clear()
                    with patch.object(pak_parser, "_TRUSTED_OFFICIAL_OODLE_SHA256", frozenset({dll_sha})):
                        found = pak_parser._find_oodle_dll(fake_pak)
                        self.assertIsNotNone(found)
                        self.assertEqual(os.path.normcase(str(found)), os.path.normcase(dll_path))


if __name__ == "__main__":
    unittest.main()
