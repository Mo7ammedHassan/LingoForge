# -*- coding: utf-8 -*-
"""حاقن حزم التعديل (~mods/*.pak) والخط العربي وإعدادات التهيئة لمحرك Unreal Engine."""

import hashlib
import os
import shutil
import stat
import tempfile
from typing import Dict, List, Optional, Set, Tuple

from core.backup import BackupManager, atomic_copy_file, atomic_write_bytes, atomic_write_text
from core.models import EngineInfo, InjectionResult
from engines.unity.injector import resolve_arabic_font_path
from engines.unreal.aes_finder import get_registered_game_aes_key
from engines.unreal.detector import (
    UnrealLayout,
    find_unreal_layout,
    read_pe_version_major_minor,
    resolve_pak_project_prefix,
)
from engines.unreal.font_patcher import (
    ARABIC_FONTS_PACKAGE_PREFIX,
    SfntFontMetrics,
    calibrate_sfnt_font_to_metrics,
    clone_ufontface_uasset_uexp,
    discover_game_font_faces,
)
from engines.unreal.iostore_parser import extract_iostore_entry_by_path
from engines.unreal.offline_font_patcher import patch_game_offline_ufonts
from engines.unreal.pak_parser import (
    build_unreal_pak_blob,
    extract_pak_entry_by_path,
    normalize_mod_pak_version,
    pak_patch_priority,
    parse_pak_header_and_entries,
    read_pak_entry_bytes,
    read_pak_footer_layout,
    read_pak_footer_version,
)
from engines.unreal.runtime_font_proxy import (
    INI_FILENAME,
    deploy_unreal_runtime_font_proxy,
    resolve_arabic_font_weights,
)
from formats.locres_handler import (
    VERSION_LEGACY,
    build_locmeta_bytes,
    convert_locres_bytes_version,
    detect_exe_locres_capabilities,
    parse_locmeta_bytes,
)
from formats.unreal_pak_handler import load_staging_manifest


MOD_PAK_FILENAME = "z_ArabicL10n_P.pak"
MODS_SUBDIR = "~mods"


def _is_tracked_created_file(game_dir: str, target_path: str) -> bool:
    """التحقق مما إذا كان الملف مسجلاً مسبقاً في قائمة الملفات المُنشأة بواسطة الأداة."""
    abs_game = os.path.abspath(game_dir)
    key, _ = BackupManager.make_manifest_key(abs_game, target_path)
    manifest = BackupManager.load_manifest(abs_game)
    return any(p.lower() == key.lower() for p in manifest.get("created_files", []))


def _parse_locres_target_and_culture(internal_path: str) -> Tuple[str, str]:
    """استخراج اسم هدف التعريب (مثل Game) ورمز الثقافة (مثل en) من مسار .locres."""
    norm = internal_path.replace("\\", "/").strip("/")
    parts = [p for p in norm.split("/") if p]
    if len(parts) >= 3:
        culture = parts[-2]
        target_name = parts[-3]
        if target_name.lower() == "localization":
            target_name = os.path.splitext(parts[-1])[0] or "Game"
        return target_name, culture
    if len(parts) == 2:
        culture = parts[-2]
        target_name = os.path.splitext(parts[-1])[0] or "Game"
        return target_name, culture
    return "Game", "en"


def _write_tracked_bytes(game_dir: str, dst_path: str, payload: bytes) -> None:
    """كتابة بايتات إلى ملف مع حفظ نسخة احتياطية أو تسجيل إنشائه في سجل التراجع."""
    existed = os.path.exists(dst_path)
    if existed and not _is_tracked_created_file(game_dir, dst_path):
        BackupManager.backup_file(game_dir, dst_path)
    elif not existed:
        BackupManager.register_created_file(game_dir, dst_path)
    atomic_write_bytes(dst_path, payload)


def _resolve_saved_config_ini_paths(
    game_dir: str,
    proj_dir: str,
    proj_name: str,
    ue_major: Optional[int],
    ini_filename: str = "Game.ini",
) -> List[str]:
    """تحديد مسارات Saved/Config/<Platform>/<IniFilename> التي يقرؤها Unreal Shipping فعلياً."""
    default_plat = "Windows" if ue_major == 5 else "WindowsNoEditor"
    plat_candidates = ("Windows", "WindowsNoEditor") if ue_major == 5 else ("WindowsNoEditor", "Windows")

    paths: List[str] = []
    seen: set = set()

    def _add(p: str) -> None:
        norm = os.path.normcase(os.path.abspath(p))
        if norm not in seen:
            seen.add(norm)
            paths.append(p)

    local_saved = os.path.join(proj_dir, "Saved")
    local_cfg_dir = os.path.join(local_saved, "Config")
    if os.path.isdir(local_saved):
        chosen_local = next(
            (plat for plat in plat_candidates if os.path.isdir(os.path.join(local_cfg_dir, plat))),
            default_plat,
        )
        _add(os.path.join(local_cfg_dir, chosen_local, ini_filename))

    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    temp_root = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
    abs_game_norm = os.path.normcase(os.path.abspath(game_dir))
    allow_local_app = bool(local_app_data) and (
        (not abs_game_norm.startswith(temp_root))
        or os.path.normcase(os.path.abspath(local_app_data)).startswith(temp_root)
    )
    if allow_local_app:
        app_cfg_dir = os.path.join(os.path.abspath(local_app_data), proj_name, "Saved", "Config")
        chosen_app = next(
            (plat for plat in plat_candidates if os.path.isdir(os.path.join(app_cfg_dir, plat))),
            default_plat,
        )
        _add(os.path.join(app_cfg_dir, chosen_app, ini_filename))

    if not paths:
        _add(os.path.join(local_cfg_dir, default_plat, ini_filename))

    return paths


def _resolve_saved_game_ini_paths(
    game_dir: str,
    proj_dir: str,
    proj_name: str,
    ue_major: Optional[int],
) -> List[str]:
    """تحديد مسارات Saved/Config/<Platform>/Game.ini التي يقرؤها Unreal Shipping فعلياً."""
    return _resolve_saved_config_ini_paths(
        game_dir=game_dir,
        proj_dir=proj_dir,
        proj_name=proj_name,
        ue_major=ue_major,
        ini_filename="Game.ini",
    )


def _write_game_ini_localization_override(
    game_dir: str,
    ini_path: str,
    override_rel_paths: List[str],
    *,
    additive: bool = True,
    protect_readonly: bool = False,
) -> None:
    """كتابة مسارات التجاوز المباشر في [Internationalization] وتثبيتها في [SectionsToSave]."""
    existed = os.path.exists(ini_path)
    tracked_created = existed and _is_tracked_created_file(game_dir, ini_path)
    lines: List[str] = []
    if existed:
        if not tracked_created:
            BackupManager.backup_file(game_dir, ini_path)
        with open(ini_path, "r", encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()

    if not any(ln.strip() for ln in lines):
        lines = []

    out_lines: List[str] = []
    current_sec: Optional[str] = None
    found_intl = False
    flushed_intl = False
    found_sections_to_save = False
    has_intl_in_save_list = False
    flushed_save_list = False

    def _append_override_lines() -> None:
        nonlocal flushed_intl
        if flushed_intl:
            return
        prefix = "+" if additive else ""
        for rel_p in override_rel_paths:
            out_lines.append(f"{prefix}LocalizationPaths={rel_p}")
        flushed_intl = True

    def _append_save_section_line() -> None:
        nonlocal flushed_save_list
        if flushed_save_list:
            return
        if not has_intl_in_save_list:
            out_lines.append("+Section=Internationalization")
        flushed_save_list = True

    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]") and "=" not in stripped:
            if current_sec and current_sec.lower() == "internationalization":
                _append_override_lines()
            elif current_sec and current_sec.lower() == "sectionstosave":
                _append_save_section_line()
            current_sec = stripped[1:-1].strip()
            if current_sec.lower() == "internationalization":
                found_intl = True
            elif current_sec.lower() == "sectionstosave":
                found_sections_to_save = True
            out_lines.append(raw)
            continue

        if (
            current_sec
            and current_sec.lower() == "internationalization"
            and "=" in stripped
            and not stripped.startswith((";", "#"))
        ):
            raw_key, raw_val = stripped.split("=", 1)
            if raw_key.strip().lstrip("+-!.").lower() == "localizationpaths":
                if not additive:
                    continue
                if "arabicoverride" in raw_val.lower() or any(
                    rel_p.lower() in raw_val.lower() for rel_p in override_rel_paths
                ):
                    continue

        if (
            current_sec
            and current_sec.lower() == "sectionstosave"
            and "=" in stripped
            and not stripped.startswith((";", "#"))
        ):
            raw_key, raw_val = stripped.split("=", 1)
            if (
                raw_key.strip().lstrip("+-!.").lower() == "section"
                and raw_val.strip().lower() == "internationalization"
            ):
                has_intl_in_save_list = True

        out_lines.append(raw)

    if current_sec and current_sec.lower() == "internationalization":
        _append_override_lines()
    elif current_sec and current_sec.lower() == "sectionstosave":
        _append_save_section_line()

    if not found_intl:
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append("[Internationalization]")
        _append_override_lines()

    if not found_sections_to_save:
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append("[SectionsToSave]")
        _append_save_section_line()

    if not existed:
        BackupManager.register_created_file(game_dir, ini_path)
    atomic_write_text(
        ini_path,
        "\n".join(out_lines).rstrip() + "\n",
        encoding="utf-8",
        newline="\n",
    )
    if protect_readonly and (not existed or tracked_created):
        temp_root = os.path.normcase(os.path.abspath(tempfile.gettempdir()))
        abs_ini = os.path.normcase(os.path.abspath(ini_path))
        if not abs_ini.startswith(temp_root):
            try:
                os.chmod(ini_path, stat.S_IREAD)
            except OSError:
                pass


def _write_engine_ini_core_redirects(
    game_dir: str,
    ini_path: str,
    package_redirects: List[str],
    object_redirects: List[str],
) -> None:
    """كتابة إعادة توجيه الخطوط في [CoreRedirects] داخل Engine.ini مع الحفاظ على التوجيهات الأساسية."""
    existed = os.path.exists(ini_path)
    tracked_created = existed and _is_tracked_created_file(game_dir, ini_path)
    lines: List[str] = []
    if existed:
        if not tracked_created:
            BackupManager.backup_file(game_dir, ini_path)
        with open(ini_path, "r", encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()

    if not any(ln.strip() for ln in lines):
        lines = []

    merged_redirects: List[str] = []
    seen_redirects: set = set()
    for line in list(package_redirects) + list(object_redirects):
        clean = line.strip()
        if clean and clean.lower() not in seen_redirects:
            seen_redirects.add(clean.lower())
            merged_redirects.append(clean)

    out_lines: List[str] = []
    current_sec: Optional[str] = None
    found_core = False
    flushed_core = False
    existing_core_lines: List[str] = []

    def _flush_core() -> None:
        nonlocal flushed_core
        if flushed_core:
            return
        for ext_ln in existing_core_lines:
            norm_ext = ext_ln.strip().lower()
            if norm_ext and norm_ext not in seen_redirects:
                out_lines.append(ext_ln)
        for redir_ln in merged_redirects:
            out_lines.append(redir_ln)
        flushed_core = True

    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]") and "=" not in stripped:
            if current_sec and current_sec.lower() == "coreredirects":
                _flush_core()
            current_sec = stripped[1:-1].strip()
            if current_sec.lower() == "coreredirects":
                found_core = True
            out_lines.append(raw)
            continue

        if current_sec and current_sec.lower() == "coreredirects":
            if stripped and "=" in stripped and not stripped.startswith((";", "#")):
                if ARABIC_FONTS_PACKAGE_PREFIX.lower() in stripped.lower():
                    continue
                norm_key = stripped.split("=", 1)[0].strip().lstrip("+-!").lower()
                if norm_key in ("packageredirects", "objectredirects"):
                    existing_core_lines.append(raw)
                    continue
            out_lines.append(raw)
            continue

        out_lines.append(raw)

    if current_sec and current_sec.lower() == "coreredirects":
        _flush_core()

    if not found_core:
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append("[CoreRedirects]")
        _flush_core()

    if not existed:
        BackupManager.register_created_file(game_dir, ini_path)
    atomic_write_text(
        ini_path,
        "\n".join(out_lines).rstrip() + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _upsert_ini_file(
    game_dir: str,
    ini_path: str,
    updates: Dict[str, Dict[str, str]],
    preserve_existing_keys: Optional[Dict[str, set]] = None,
) -> None:
    """تحديث آمن لملف INI في Unreal مع الحفاظ على الأقسام والمفاتيح والتعليقات الحالية."""
    existed = os.path.exists(ini_path)
    tracked_created = existed and _is_tracked_created_file(game_dir, ini_path)
    lines: List[str] = []
    if existed:
        if not tracked_created:
            BackupManager.backup_file(game_dir, ini_path)
        with open(ini_path, "r", encoding="utf-8-sig", errors="replace") as f:
            lines = f.read().splitlines()

    preserve_map = preserve_existing_keys or {}
    pending = {sec: dict(kv) for sec, kv in updates.items()}
    out_lines: List[str] = []
    current_sec: Optional[str] = None

    def _flush_section(sec_name: Optional[str]) -> None:
        if sec_name and sec_name in pending:
            rem = pending.pop(sec_name)
            for k, v in rem.items():
                out_lines.append(f"{k}={v}")

    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]") and "=" not in stripped:
            _flush_section(current_sec)
            current_sec = stripped[1:-1].strip()
            out_lines.append(raw)
            continue

        if current_sec and current_sec in pending and "=" in stripped and not stripped.startswith((";", "#")):
            k = stripped.split("=", 1)[0].strip()
            if k in pending[current_sec]:
                if k in preserve_map.get(current_sec, set()):
                    pending[current_sec].pop(k)
                    out_lines.append(raw)
                else:
                    new_val = pending[current_sec].pop(k)
                    out_lines.append(f"{k}={new_val}")
                continue
        out_lines.append(raw)

    _flush_section(current_sec)

    for sec, kv in pending.items():
        if not kv:
            continue
        if out_lines and out_lines[-1].strip():
            out_lines.append("")
        out_lines.append(f"[{sec}]")
        for k, v in kv.items():
            out_lines.append(f"{k}={v}")

    if not existed:
        BackupManager.register_created_file(game_dir, ini_path)
    atomic_write_text(ini_path, "\n".join(out_lines).rstrip() + "\n", encoding="utf-8", newline="\n")


def _detect_locmeta_version(
    layout: UnrealLayout,
    pak_version: int = 8,
    aes_key: Optional[bytes] = None,
) -> int:
    """تحديد إصدار .locmeta المتوافق مع محرك اللعبة (0 لإصدارات UE < 4.21، و1 للإصدارات الأحدث)."""
    pe_ver = read_pe_version_major_minor(layout.exe_path)
    if pe_ver is not None:
        if pe_ver[0] == 4 and pe_ver[1] < 21:
            return 0
        if pe_ver[0] >= 5 or (pe_ver[0] == 4 and pe_ver[1] >= 21):
            return 1

    parsed_disk_versions: List[int] = []
    for lm_path in layout.locmeta_files:
        try:
            with open(lm_path, "rb") as f:
                lm = parse_locmeta_bytes(f.read())
            parsed_disk_versions.append(int(lm.version))
        except Exception:
            continue
    if parsed_disk_versions:
        return 1 if any(v >= 1 for v in parsed_disk_versions) else 0

    if layout.pak_files and pak_version <= 4:
        parsed_pak_versions: List[int] = []
        for pak_p in sorted(layout.pak_files, key=pak_patch_priority)[:2]:
            try:
                pinfo = parse_pak_header_and_entries(
                    pak_p,
                    aes_key=aes_key,
                    auto_resolve_key=True,
                    exe_path=layout.exe_path,
                )
            except Exception:
                pinfo = None
            if pinfo is None or (pinfo.encrypted_index and not pinfo.index_decrypted):
                continue
            for ent in pinfo.entries:
                if not ent.path.lower().endswith(".locmeta"):
                    continue
                if ent.encrypted and not pinfo.aes_key:
                    continue
                raw_lm = read_pak_entry_bytes(pinfo, ent)
                if not raw_lm:
                    continue
                try:
                    lm = parse_locmeta_bytes(raw_lm)
                    parsed_pak_versions.append(int(lm.version))
                except Exception:
                    continue
            if parsed_pak_versions:
                break
        if parsed_pak_versions:
            return 1 if any(v >= 1 for v in parsed_pak_versions) else 0
        if layout.ue_major == 4 or pak_version <= 4:
            return 0

    if pak_version <= 4:
        return 0
    return 1


def _enforce_max_locres_version(
    entries: Dict[str, bytes],
    max_locres_ver: Optional[int],
) -> None:
    """تحويل أي ملف .locres داخل القاموس إلى Legacy v0 عندما لا يدعم ثنائي اللعبة صيغة Compact v1+."""
    if max_locres_ver != VERSION_LEGACY:
        return
    for key, blob in list(entries.items()):
        if not key.lower().endswith(".locres") or not blob:
            continue
        try:
            converted = convert_locres_bytes_version(blob, VERSION_LEGACY)
            if converted != blob:
                entries[key] = converted
        except Exception:
            continue


def _augment_pak_locres_metadata(
    pak_payload: Dict[str, bytes],
    locmeta_version: int = 1,
    emit_locmeta: bool = True,
) -> None:
    """إضافة ملف .locmeta ونسخة ثقافة ar/*.locres مطابقة داخل حزمة التعديل عند وجود .locres."""
    existing_low = {k.replace("\\", "/").lower() for k in pak_payload}
    for internal_path, locres_blob in list(pak_payload.items()):
        norm_internal = internal_path.replace("\\", "/").lstrip("/")
        if not norm_internal.lower().endswith(".locres"):
            continue
        target_name, culture = _parse_locres_target_and_culture(norm_internal)
        culture_dir = norm_internal.rsplit("/", 1)[0] if "/" in norm_internal else ""
        target_dir = culture_dir.rsplit("/", 1)[0] if "/" in culture_dir else ""
        locres_filename = norm_internal.rsplit("/", 1)[-1]
        locmeta_rel = f"{target_dir}/{target_name}.locmeta" if target_dir else f"{target_name}.locmeta"
        ar_locres_rel = f"{target_dir}/ar/{locres_filename}" if target_dir else f"ar/{locres_filename}"

        cultures = [culture]
        if culture.lower() != "ar" and not culture.lower().startswith("ar-"):
            cultures.append("ar")
            if ar_locres_rel.lower() not in existing_low:
                pak_payload[ar_locres_rel] = locres_blob
                existing_low.add(ar_locres_rel.lower())

        if emit_locmeta and locmeta_rel.lower() not in existing_low:
            pak_payload[locmeta_rel] = build_locmeta_bytes(
                native_culture=culture,
                native_locres=f"{culture}/{locres_filename}",
                compiled_cultures=cultures,
                version=locmeta_version,
            )
            existing_low.add(locmeta_rel.lower())


class UnrealInjector:
    """يدير بناء حزمة ~mods/z_ArabicL10n_P.pak ونشر الخط العربي وتحديث DefaultEngine.ini."""

    def _resolve_dirs(self, engine: EngineInfo) -> Tuple[str, str, str, str, str]:
        game_dir = os.path.abspath(engine.game_dir)
        layout = find_unreal_layout(game_dir)

        proj_name = layout.project_name or os.path.basename(game_dir) or "Game"
        content_dir = layout.content_dir
        if not content_dir:
            candidate = os.path.join(game_dir, proj_name, "Content")
            if os.path.isdir(os.path.join(game_dir, proj_name)):
                content_dir = candidate
            else:
                content_dir = os.path.join(game_dir, "Content")

        proj_dir = os.path.dirname(content_dir)
        paks_dir = layout.paks_dir or os.path.join(content_dir, "Paks")
        config_dir = layout.config_dir or os.path.join(proj_dir, "Config")
        return game_dir, proj_name, content_dir, paks_dir, config_dir

    def _collect_staged_pak_entries(
        self,
        game_dir: str,
        content_dir: str,
    ) -> Tuple[Dict[str, bytes], str, Optional[int]]:
        manifest = load_staging_manifest(game_dir)
        entries_meta = manifest.get("entries", {})
        if not entries_meta:
            alt_root = os.path.dirname(content_dir)
            if alt_root and alt_root != game_dir:
                manifest = load_staging_manifest(alt_root)
                entries_meta = manifest.get("entries", {})

        packed: Dict[str, bytes] = {}
        mount_point = "../../../"
        pak_version: Optional[int] = None

        for internal_path, meta in entries_meta.items():
            staged_path = meta.get("staged_path")
            if staged_path and os.path.isfile(staged_path):
                with open(staged_path, "rb") as f:
                    packed[internal_path] = f.read()
                if isinstance(meta.get("pak_version"), int) and int(meta["pak_version"]) > 0:
                    norm_ver = normalize_mod_pak_version(int(meta["pak_version"]))
                    pak_version = norm_ver if pak_version is None else min(pak_version, norm_ver)

        # المسارات المخزنة مُطبّعة مسبقاً نسبة إلى الجذر ../../../ لمنع تكرار اسم المشروع
        return packed, mount_point, pak_version

    def _detect_base_pak_layout(
        self,
        game_dir: str,
        layout: Optional[UnrealLayout] = None,
    ) -> Tuple[Optional[int], int]:
        eff_layout = layout or find_unreal_layout(game_dir)
        for p in sorted(eff_layout.pak_files, key=pak_patch_priority, reverse=True)[:3]:
            fl = read_pak_footer_layout(p)
            if fl is not None:
                pver, comp_slots = fl
                return normalize_mod_pak_version(pver), comp_slots
        return None, 5

    def _detect_base_pak_version(self, game_dir: str) -> int:
        ver, _slots = self._detect_base_pak_layout(game_dir)
        return ver if ver is not None else 8

    def _deploy_font_and_ini(
        self,
        game_dir: str,
        content_dir: str,
        config_dir: str,
        custom_font_path: Optional[str] = None,
        layout: Optional[UnrealLayout] = None,
        aes_key: Optional[bytes] = None,
    ) -> Tuple[Optional[str], List[str]]:
        src_font = resolve_arabic_font_path(custom_font_path)
        if not src_font:
            return None, []

        fonts_dir = os.path.join(content_dir, "Localization", "ArabicFonts")
        os.makedirs(fonts_dir, exist_ok=True)
        font_filename = os.path.basename(src_font)
        dst_font = os.path.join(fonts_dir, font_filename)

        existed = os.path.exists(dst_font)
        if existed and not _is_tracked_created_file(game_dir, dst_font):
            BackupManager.backup_file(game_dir, dst_font)
        elif not existed:
            BackupManager.register_created_file(game_dir, dst_font)
        atomic_copy_file(src_font, dst_font)

        eff_aes = aes_key or get_registered_game_aes_key(game_dir)
        ini_path = os.path.join(config_dir, "DefaultEngine.ini")
        is_packaged = bool(layout and (layout.pak_files or layout.utoc_files))
        if not os.path.exists(ini_path) and is_packaged:
            proj_name = (layout.project_name if layout else "") or os.path.basename(
                os.path.dirname(content_dir)
            )
            cand_inis: List[str] = []
            if proj_name:
                cand_inis.append(f"{proj_name}/Config/DefaultEngine.ini")
            cand_inis.append("Config/DefaultEngine.ini")

            seeded_bytes: Optional[bytes] = None
            for pak_p in sorted(layout.pak_files, key=pak_patch_priority, reverse=True):
                for cand_ini in cand_inis:
                    extracted = extract_pak_entry_by_path(pak_p, cand_ini, aes_key=eff_aes)
                    if extracted is not None and extracted[2]:
                        seeded_bytes = extracted[2]
                        break
                if seeded_bytes:
                    break

            if not seeded_bytes and layout.utoc_files:
                for utoc_p in sorted(layout.utoc_files, key=pak_patch_priority, reverse=True):
                    for cand_ini in cand_inis:
                        extracted = extract_iostore_entry_by_path(
                            utoc_p, cand_ini, aes_key=eff_aes
                        )
                        if extracted is not None and extracted[2]:
                            seeded_bytes = extracted[2]
                            break
                    if seeded_bytes:
                        break

            if seeded_bytes:
                BackupManager.register_created_file(game_dir, ini_path)
                atomic_write_bytes(ini_path, seeded_bytes)

        # في الألعاب المحزّمة بدون DefaultEngine.ini على القرص وتعذر استخلاصه من .pak/.utoc:
        # لا تنشئ ملفاً جديداً قد يحجب الإعدادات الأصلية داخل الحزم (Shadowing).
        if is_packaged and not os.path.exists(ini_path):
            return dst_font, [dst_font]

        _upsert_ini_file(
            game_dir,
            ini_path,
            updates={
                "Internationalization": {
                    "+LocalizationPaths": "%GAMEDIR%Content/Localization/Game",
                    "ShouldUseLocalizedPropertyNames": "True",
                },
            },
            preserve_existing_keys={
                "Internationalization": {"+LocalizationPaths", "LocalizationPaths"},
            },
        )
        return dst_font, [dst_font, ini_path]

    def _write_mod_pak(
        self,
        game_dir: str,
        paks_dir: str,
        packed_files: Dict[str, bytes],
        mount_point: str,
        pak_version: int,
        compression_slots: int = 5,
    ) -> str:
        mods_dir = os.path.join(paks_dir, MODS_SUBDIR)
        os.makedirs(mods_dir, exist_ok=True)
        mod_pak_path = os.path.join(mods_dir, MOD_PAK_FILENAME)
        existed = os.path.exists(mod_pak_path)
        if existed and not _is_tracked_created_file(game_dir, mod_pak_path):
            BackupManager.backup_file(game_dir, mod_pak_path)

        blob = build_unreal_pak_blob(
            packed_files,
            mount_point=mount_point,
            version=pak_version,
            compression_slots=compression_slots,
        )
        if not existed:
            BackupManager.register_created_file(game_dir, mod_pak_path)
        atomic_write_bytes(mod_pak_path, blob)
        return mod_pak_path

    def _deploy_loose_localization_override(
        self,
        game_dir: str,
        proj_dir: str,
        proj_name: str,
        content_dir: str,
        staged_files: Dict[str, bytes],
        layout: UnrealLayout,
        locmeta_version: int = 1,
        emit_locmeta: bool = True,
    ) -> Tuple[List[str], List[str]]:
        """نشر ملفات الترجمة المفكوكة ArabicOverride وتوجيه Saved/Config/.../Game.ini لتجاوز الحزم الموقّعة."""
        locres_items = [
            (internal_path, blob)
            for internal_path, blob in sorted(staged_files.items())
            if internal_path.lower().endswith(".locres")
        ]
        if not locres_items:
            return [], []

        created_files: List[str] = []
        override_rel_paths: List[str] = []
        used_targets: set = set()

        for internal_path, locres_bytes in locres_items:
            target_name, culture = _parse_locres_target_and_culture(internal_path)
            base_override = (
                "ArabicOverride"
                if target_name.lower() == "game"
                else f"ArabicOverride_{target_name}"
            )
            override_target = base_override
            suffix_idx = 2
            while override_target.lower() in used_targets:
                override_target = f"{base_override}_{suffix_idx}"
                suffix_idx += 1
            used_targets.add(override_target.lower())

            override_dir = os.path.join(content_dir, "Localization", override_target)
            cultures: List[str] = [culture]
            if culture.lower() != "ar" and not culture.lower().startswith("ar-"):
                cultures.append("ar")

            if emit_locmeta:
                locmeta_path = os.path.join(override_dir, f"{override_target}.locmeta")
                locmeta_bytes = build_locmeta_bytes(
                    native_culture=culture,
                    native_locres=f"{culture}/{override_target}.locres",
                    compiled_cultures=cultures,
                    version=locmeta_version,
                )
                _write_tracked_bytes(game_dir, locmeta_path, locmeta_bytes)
                created_files.append(locmeta_path)

            for c_code in cultures:
                locres_out = os.path.join(override_dir, c_code, f"{override_target}.locres")
                _write_tracked_bytes(game_dir, locres_out, locres_bytes)
                created_files.append(locres_out)

            override_rel_paths.append(f"%GAMEDIR%Content/Localization/{override_target}")

        game_ini_paths = _resolve_saved_game_ini_paths(
            game_dir=game_dir,
            proj_dir=proj_dir,
            proj_name=proj_name,
            ue_major=layout.ue_major,
        )
        for ini_path in game_ini_paths:
            _write_game_ini_localization_override(
                game_dir,
                ini_path,
                override_rel_paths,
                additive=True,
                protect_readonly=False,
            )

        return created_files, game_ini_paths

    def _deploy_arabic_font_face_override(
        self,
        game_dir: str,
        proj_dir: str,
        proj_name: str,
        content_dir: str,
        dst_font: str,
        layout: UnrealLayout,
        custom_font_path: Optional[str] = None,
        aes_key: Optional[bytes] = None,
    ) -> Tuple[List[str], Dict[str, bytes], int, int, bool, List[str]]:
        """استنساخ أصل UFontFace عربي وإعادة توجيه خطوط اللعبة وتجاوز .ufont المباشر داخل الحزمة."""
        discovery = discover_game_font_faces(
            game_dir,
            pak_files=layout.pak_files,
            exe_path=layout.exe_path,
            aes_key=aes_key,
            utoc_files=layout.utoc_files,
        )
        has_embedded_ufonts = bool(discovery.embedded_ufont_pak_paths)
        if not discovery.font_faces_needing_redirect and not discovery.latin_ufont_pak_paths:
            return [], {}, 0, 0, has_embedded_ufonts, list(discovery.warnings)

        try:
            with open(dst_font, "rb") as f:
                ttf_bytes = f.read()
        except OSError:
            return [], {}, 0, 0, has_embedded_ufonts, list(discovery.warnings)

        weight_paths = resolve_arabic_font_weights(dst_font, custom_font_path=custom_font_path)
        weight_bytes: Dict[str, bytes] = {"regular": ttf_bytes}
        for wkey in ("bold", "light"):
            wpath = weight_paths.get(wkey)
            if wpath and os.path.isfile(wpath):
                try:
                    with open(wpath, "rb") as wf:
                        weight_bytes[wkey] = wf.read()
                except OSError:
                    pass

        proj_prefix = resolve_pak_project_prefix(game_dir, proj_name, layout=layout)
        rel_root = "../../../" if proj_prefix else "../../"
        font_assets_dir = os.path.join(content_dir, "Localization", "ArabicFonts")
        created_files: List[str] = []
        pak_entries: Dict[str, bytes] = {}
        warns = list(discovery.warnings)
        has_sig = bool(layout.sig_files)
        cal_cache: Dict[Tuple[int, Optional[SfntFontMetrics]], bytes] = {}

        def _select_arabic_weight_bytes(
            name_hint: str,
            orig_metrics: Optional[SfntFontMetrics],
        ) -> bytes:
            low = name_hint.lower()
            if "bold" in low:
                return weight_bytes.get("bold", ttf_bytes)
            if "light" in low or "thin" in low:
                return weight_bytes.get("light", ttf_bytes)
            if orig_metrics is not None:
                if orig_metrics.weight >= 600:
                    return weight_bytes.get("bold", ttf_bytes)
                if orig_metrics.weight <= 350:
                    return weight_bytes.get("light", ttf_bytes)
            return weight_bytes.get("regular", ttf_bytes)

        def _get_calibrated_font(
            base_bytes: bytes,
            orig_metrics: Optional[SfntFontMetrics],
        ) -> bytes:
            cache_key = (id(base_bytes), orig_metrics)
            cached = cal_cache.get(cache_key)
            if cached is None:
                cached = calibrate_sfnt_font_to_metrics(base_bytes, orig_metrics)
                cal_cache[cache_key] = cached
            return cached

        direct_ufont_count = 0
        if not has_sig and discovery.latin_ufont_pak_paths:
            for uf_path in discovery.latin_ufont_pak_paths:
                orig_metrics = discovery.ufont_pak_metrics.get(uf_path.lower())
                chosen_bytes = _select_arabic_weight_bytes(os.path.basename(uf_path), orig_metrics)
                pak_entries[uf_path] = _get_calibrated_font(chosen_bytes, orig_metrics)
                direct_ufont_count += 1

        if (
            not discovery.font_faces_needing_redirect
            or discovery.template_uasset is None
            or discovery.template_uexp is None
        ):
            return [], pak_entries, 0, direct_ufont_count, has_embedded_ufonts, warns

        cloned_by_pkg: Dict[str, str] = {}
        used_clone_names: Set[str] = set()
        pkg_redirects = list(discovery.base_package_redirects)
        obj_redirects = list(discovery.base_object_redirects)
        redirected_count = 0

        for orig_pkg_path, obj_name in discovery.font_faces_needing_redirect:
            if not obj_name or any(ch in obj_name for ch in ("/", "\\", ":")):
                continue
            pkg_low = orig_pkg_path.lower()

            if pkg_low not in cloned_by_pkg:
                clone_obj_name = obj_name
                if clone_obj_name.lower() in used_clone_names:
                    short_h = hashlib.sha1(pkg_low.encode("utf-8")).hexdigest()[:6]
                    clone_obj_name = f"{obj_name}_{short_h}"
                used_clone_names.add(clone_obj_name.lower())

                target_pkg = f"{ARABIC_FONTS_PACKAGE_PREFIX}/{clone_obj_name}"
                source_filename = (
                    f"{rel_root}{proj_prefix}Content/Localization/ArabicFonts/{clone_obj_name}.ufont"
                )
                cloned = clone_ufontface_uasset_uexp(
                    discovery.template_uasset,
                    discovery.template_uexp,
                    new_package_path=target_pkg,
                    new_object_name=clone_obj_name,
                    new_ufont_source_filename=source_filename,
                )
                if cloned is None:
                    warns.append(f"تعذر استنساخ قالب UFontFace للخط '{obj_name}'.")
                    continue

                orig_metrics = discovery.font_face_metrics.get(pkg_low)
                chosen_bytes = _select_arabic_weight_bytes(obj_name, orig_metrics)
                calibrated_ufont = _get_calibrated_font(chosen_bytes, orig_metrics)

                new_uasset, new_uexp = cloned
                asset_payloads = {
                    f"{clone_obj_name}.uasset": new_uasset,
                    f"{clone_obj_name}.uexp": new_uexp,
                    f"{clone_obj_name}.ufont": calibrated_ufont,
                }
                for fname, payload in asset_payloads.items():
                    pak_entries[f"{proj_prefix}Content/Localization/ArabicFonts/{fname}"] = payload
                    if not has_sig:
                        out_path = os.path.join(font_assets_dir, fname)
                        _write_tracked_bytes(game_dir, out_path, payload)
                        created_files.append(out_path)
                cloned_by_pkg[pkg_low] = target_pkg

            mapped_pkg = cloned_by_pkg.get(pkg_low)
            if mapped_pkg:
                pkg_redirects.append(
                    f'PackageRedirects=(OldName="{orig_pkg_path}",NewName="{mapped_pkg}")'
                )
                redirected_count += 1

        if redirected_count == 0:
            return [], pak_entries, 0, direct_ufont_count, has_embedded_ufonts, warns

        if has_sig:
            warns.append(
                "تم تخطي كتابة [CoreRedirects] في Engine.ini لأن حزم اللعبة محمية بتوقيع (.sig) "
                "وإصدارات Shipping تحظر قراءة ملفات .uasset المفكوكة (EXCLUDE_NONPAK_UE_EXTENSIONS)، "
                "ما يمنع اختفاء النصوص بينما تبقى أصول الخط المستنسخة جاهزة داخل ~mods/z_ArabicL10n_P.pak."
            )
            return [], pak_entries, 0, direct_ufont_count, has_embedded_ufonts, warns

        engine_ini_paths = _resolve_saved_config_ini_paths(
            game_dir=game_dir,
            proj_dir=proj_dir,
            proj_name=proj_name,
            ue_major=layout.ue_major,
            ini_filename="Engine.ini",
        )
        for ini_path in engine_ini_paths:
            _write_engine_ini_core_redirects(
                game_dir,
                ini_path,
                package_redirects=pkg_redirects,
                object_redirects=obj_redirects,
            )
            created_files.append(ini_path)

        return (
            created_files,
            pak_entries,
            redirected_count,
            direct_ufont_count,
            has_embedded_ufonts,
            warns,
        )

    def inject(
        self,
        engine: EngineInfo,
        skip_runtime_font: bool = False,
        custom_font_path: Optional[str] = None,
        aes_key: Optional[bytes] = None,
        preserve_existing_mod_entries: bool = False,
    ) -> InjectionResult:
        """نشر حزمة ~mods/*.pak والتجاوز المباشر ArabicOverride والخط العربي وتهيئة ملفات INI."""
        game_dir, proj_name, content_dir, paks_dir, config_dir = self._resolve_dirs(engine)
        proj_dir = os.path.dirname(content_dir)
        staged_files, mount_point, staged_pak_ver = self._collect_staged_pak_entries(
            game_dir, content_dir
        )
        layout = find_unreal_layout(game_dir)
        exe_max_locres_ver, exe_supports_locmeta = detect_exe_locres_capabilities(layout.exe_path)
        emit_locmeta = exe_supports_locmeta is not False
        _enforce_max_locres_version(staged_files, exe_max_locres_ver)
        base_pak_ver, base_comp_slots = self._detect_base_pak_layout(game_dir, layout=layout)
        if base_pak_ver is not None:
            pak_version = base_pak_ver
        elif staged_pak_ver is not None:
            pak_version = staged_pak_ver
        else:
            pak_version = 8
        effective_aes_key = aes_key or get_registered_game_aes_key(game_dir)

        if skip_runtime_font:
            if not staged_files:
                return InjectionResult(
                    success=True,
                    method="skipped",
                    message="تم تعديل ملف .locres الخارجي وتخطي حقن الخط العربي بناءً على طلب المستخدم.",
                )
            locmeta_ver = _detect_locmeta_version(
                layout, pak_version=pak_version, aes_key=effective_aes_key
            )
            pak_payload_only = dict(staged_files)
            _augment_pak_locres_metadata(
                pak_payload_only, locmeta_version=locmeta_ver, emit_locmeta=emit_locmeta
            )
            mod_pak = self._write_mod_pak(
                game_dir,
                paks_dir,
                pak_payload_only,
                mount_point,
                pak_version,
                compression_slots=base_comp_slots,
            )
            loose_files, game_ini_paths = self._deploy_loose_localization_override(
                game_dir,
                proj_dir,
                proj_name,
                content_dir,
                staged_files,
                layout,
                locmeta_version=locmeta_ver,
                emit_locmeta=emit_locmeta,
            )
            return InjectionResult(
                success=True,
                method="unreal_mod_pak_only",
                output_files=[mod_pak] + loose_files + game_ini_paths,
                message=(
                    f"تم إنشاء حزمة التعديل غير المُتلفة للأصل ({os.path.basename(mod_pak)}) "
                    "مع نشر التجاوز المباشر ArabicOverride وتخطي حقن الخط العربي."
                ),
            )

        dst_font, font_outputs = self._deploy_font_and_ini(
            game_dir,
            content_dir,
            config_dir,
            custom_font_path=custom_font_path,
            layout=layout,
            aes_key=effective_aes_key,
        )
        if not dst_font:
            return InjectionResult(
                success=False,
                method="font_not_found",
                message="تعذر العثور على ملف الخط العربي (IBMPlexSansArabic-Regular.ttf).",
            )

        output_files = list(font_outputs)
        locmeta_ver = _detect_locmeta_version(
            layout, pak_version=pak_version, aes_key=effective_aes_key
        )
        loose_files, game_ini_paths = self._deploy_loose_localization_override(
            game_dir,
            proj_dir,
            proj_name,
            content_dir,
            staged_files,
            layout,
            locmeta_version=locmeta_ver,
            emit_locmeta=emit_locmeta,
        )
        output_files.extend(loose_files)
        output_files.extend(game_ini_paths)

        (
            font_face_files,
            pak_font_entries,
            redirected_count,
            direct_ufont_count,
            has_embedded_ufonts,
            font_face_warnings,
        ) = self._deploy_arabic_font_face_override(
            game_dir=game_dir,
            proj_dir=proj_dir,
            proj_name=proj_name,
            content_dir=content_dir,
            dst_font=dst_font,
            layout=layout,
            custom_font_path=custom_font_path,
            aes_key=effective_aes_key,
        )
        output_files.extend(font_face_files)

        font_filename = os.path.basename(dst_font)
        proj_prefix = resolve_pak_project_prefix(game_dir, proj_name, layout=layout)
        font_note = ""
        if redirected_count > 0:
            font_note = (
                f" تم استنساخ أصل UFontFace عربي وإعادة توجيه {redirected_count} خط "
                f"داخل [CoreRedirects] في Engine.ini."
            )
        if direct_ufont_count > 0:
            font_note += (
                f" تم تجاوز {direct_ufont_count} ملف .ufont لاتيني مباشرةً داخل ~mods/*.pak "
                f"مع حماية خطوط الرموز."
            )
        if font_face_warnings:
            font_note += " " + " ".join(font_face_warnings)

        if (not layout.sig_files) and (layout.pak_files or layout.utoc_files):
            offline_entries, offline_count, offline_warnings = patch_game_offline_ufonts(
                game_dir=game_dir,
                ttf_path=dst_font,
                pak_files=layout.pak_files,
                exe_path=layout.exe_path,
                aes_key=effective_aes_key,
                utoc_files=layout.utoc_files,
            )
            if offline_entries:
                pak_font_entries.update(offline_entries)
            if offline_count > 0:
                font_note += (
                    f" تم حقن محارف العربية في {offline_count} أصل خط غير متصل (SDF/TextRender UFont) "
                    f"داخل ~mods/*.pak لعرض النصوص ثلاثية الأبعاد."
                )
            if offline_warnings:
                font_note += " " + " ".join(offline_warnings)

        need_runtime_proxy = bool(
            layout.sig_files
            or layout.utoc_files
            or has_embedded_ufonts
            or layout.ue_major == 4
            or (redirected_count == 0 and (font_face_warnings or layout.pak_files))
        )
        if need_runtime_proxy and layout.exe_path:
            proxy_files, proxy_dll_name, proxy_warnings = deploy_unreal_runtime_font_proxy(
                game_dir=game_dir,
                content_dir=content_dir,
                dst_font=dst_font,
                layout=layout,
                custom_font_path=custom_font_path,
                tracked_created_checker=_is_tracked_created_file,
            )
            output_files.extend(proxy_files)
            if proxy_dll_name:
                font_note += (
                    f" تم نشر وكيل الخط العربي وقت التشغيل (FreeType Runtime Font Proxy: "
                    f"{proxy_dll_name} + {INI_FILENAME}) لحقن الخط العربي في الذاكرة "
                    f"دون تعديل الحزم الأصلية أو ملف التشغيل."
                )
            elif proxy_warnings:
                font_note += " " + " ".join(proxy_warnings)

        existing_mod_pak = os.path.join(paks_dir, MODS_SUBDIR, MOD_PAK_FILENAME)
        preserved_non_font_entries: Dict[str, bytes] = {}
        preserved_pak_version: Optional[int] = None
        if (preserve_existing_mod_entries or not staged_files) and os.path.isfile(existing_mod_pak):
            existing_mod = parse_pak_header_and_entries(
                existing_mod_pak, auto_resolve_key=False
            )
            if existing_mod is not None:
                preserved_pak_version = normalize_mod_pak_version(existing_mod.version)
                # entry.path مُطبّع بالفعل نسبةً إلى ../../../ فلا تغيّر mount_point وإلا سيتكرر البادئ
                for entry in existing_mod.entries:
                    norm_ep = entry.path.replace("\\", "/").lstrip("/")
                    low_ep = norm_ep.lower()
                    if (
                        "/localization/arabicfonts/" in f"/{low_ep}"
                        or "/slate/fonts/" in f"/{low_ep}"
                        or low_ep.endswith((".ufont", ".ttf", ".otf", ".locmeta"))
                    ):
                        continue
                    data = read_pak_entry_bytes(existing_mod, entry)
                    if data is not None:
                        preserved_non_font_entries[norm_ep] = data

        if (preserve_existing_mod_entries or not staged_files) and exe_max_locres_ver == VERSION_LEGACY:
            loc_root = os.path.join(content_dir, "Localization")
            if os.path.isdir(loc_root):
                for entry_name in os.listdir(loc_root):
                    if not entry_name.lower().startswith("arabicoverride"):
                        continue
                    ov_dir = os.path.join(loc_root, entry_name)
                    if not os.path.isdir(ov_dir):
                        continue
                    for root_ov, _dirs_ov, files_ov in os.walk(ov_dir):
                        for fn_ov in files_ov:
                            fpath_ov = os.path.join(root_ov, fn_ov)
                            low_fn = fn_ov.lower()
                            if low_fn.endswith(".locres"):
                                try:
                                    with open(fpath_ov, "rb") as rf:
                                        raw_ov = rf.read()
                                    conv_ov = convert_locres_bytes_version(raw_ov, VERSION_LEGACY)
                                    if conv_ov != raw_ov:
                                        atomic_write_bytes(fpath_ov, conv_ov)
                                except Exception:
                                    pass
                            elif low_fn.endswith(".locmeta") and not emit_locmeta:
                                try:
                                    os.remove(fpath_ov)
                                except OSError:
                                    pass

        if staged_files or layout.pak_files or pak_font_entries or preserved_non_font_entries:
            pak_payload = dict(preserved_non_font_entries)
            pak_payload.update(staged_files)
            if not staged_files:
                if base_pak_ver is not None:
                    pak_version = base_pak_ver
                elif preserved_pak_version is not None:
                    pak_version = preserved_pak_version
                else:
                    pak_version = 8
                locmeta_ver = _detect_locmeta_version(
                    layout, pak_version=pak_version, aes_key=effective_aes_key
                )
            _enforce_max_locres_version(pak_payload, exe_max_locres_ver)
            _augment_pak_locres_metadata(
                pak_payload, locmeta_version=locmeta_ver, emit_locmeta=emit_locmeta
            )
            with open(dst_font, "rb") as f:
                font_bytes = f.read()
            pak_payload[f"{proj_prefix}Content/Localization/ArabicFonts/{font_filename}"] = font_bytes
            pak_payload[f"{proj_prefix}Content/Slate/Fonts/{font_filename}"] = font_bytes
            pak_payload.update(pak_font_entries)
            mod_pak = self._write_mod_pak(
                game_dir,
                paks_dir,
                pak_payload,
                mount_point,
                pak_version,
                compression_slots=base_comp_slots,
            )
            output_files.append(mod_pak)
            method = "unreal_mods_pak"
            if layout.sig_files:
                if loose_files:
                    sig_note = (
                        " ملاحظة التوقيع (.sig): تم أيضاً نشر ترجمة التجاوز المباشر "
                        "(ArabicOverride + Saved/Config/.../Game.ini) لتعمل حتى عند رفض الحزم غير الموقّعة في ~mods."
                    )
                else:
                    sig_note = (
                        " تنبيه: توجد ملفات توقيع (.sig) بجانب حزم اللعبة؛ "
                        "قد يتطلب تحميل ~mods تعطيل التحقق من التوقيع."
                    )
            else:
                sig_note = ""
            if not font_note:
                font_note = (
                    " ملاحظة تقنية: تعتمد بعض ألعاب UE المجمّعة على أصول UFontFace ثنائية (.uasset/.uexp) "
                    "عند غياب خط Slate احتياطي يدعم العربية."
                )
            msg = (
                f"تم بناء حزمة التعديل '{os.path.basename(mod_pak)}' داخل Content/Paks/~mods/ "
                f"ونشر الخط العربي ({font_filename}) وتحديث DefaultEngine.ini دون لمس الحزم الأصلية."
                f"{font_note}{sig_note}"
            )
        else:
            method = "unreal_font_config"
            if not font_note:
                font_note = (
                    " ملاحظة تقنية: قد تتطلب الألعاب المجمّعة بدون خط Slate عربي احتياطي أصل UFontFace (.uasset)."
                )
            msg = (
                f"تم نشر الخط العربي ({font_filename}) وتحديث DefaultEngine.ini بنجاح."
                f"{font_note}"
            )

        return InjectionResult(
            success=True,
            method=method,
            output_files=output_files,
            message=msg,
        )

    def update_arabic_font(
        self,
        engine: EngineInfo,
        custom_font_path: Optional[str] = None,
        aes_key: Optional[bytes] = None,
    ) -> InjectionResult:
        """تحديث الخط العربي الافتراضي أو المخصص وإعادة تغليف ~mods دون مساس بنصوص .locres."""
        return self.inject(
            engine,
            skip_runtime_font=False,
            custom_font_path=custom_font_path,
            aes_key=aes_key,
            preserve_existing_mod_entries=True,
        )
