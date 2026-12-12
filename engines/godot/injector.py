# -*- coding: utf-8 -*-
"""حاقن الخط العربي وإعدادات التعريب لمحرك Godot (3.x / 4.x) عبر override.cfg و arabic_l10n/."""

import os
import re
import shutil
from typing import Dict, List, Optional, Tuple

from core.backup import BackupManager, atomic_write_bytes, atomic_write_text
from core.fonts import deploy_normalized_arabic_font, resolve_arabic_font_path
from core.models import EngineInfo, InjectionResult
from engines.godot.detector import find_godot_containers
from engines.godot.pck_parser import (
    build_godot_pck_blob,
    parse_pck_header_and_entries,
    parse_project_binary,
    parse_project_godot_text,
    read_pck_entry_bytes,
)


ARABIC_DIR_NAME = "arabic_l10n"
PCK_OVERRIDES_DIR = "_pck_overrides"
OVERRIDE_FILENAME = "override.cfg"
GODOT3_FONT_TRES = "arabic_font.tres"
ARABIC_THEME_TRES = "arabic_theme.tres"
ARABIC_AUTOLOAD_GD = "arabic_autoload.gd"
PATCH_PCK_NAME = "arabic_patch.pck"

_SIBLING_LANG_STEMS = {
    "fr", "de", "es", "es_sv", "es_latam", "es_419", "ru", "it", "pt", "pt_br", "pt_pt",
    "ja", "jp", "zh", "zh_cn", "zh_tw", "zh_hans", "zh_hant", "hans", "hant", "ch", "ko",
    "pl", "po", "tr", "nl", "uk", "cs", "hu", "sv", "no", "nb", "nb_no", "nn", "da", "fi",
    "el", "th", "vi", "id", "ca", "eu", "gl", "ro", "bg", "hr", "sk", "sl", "sr", "he", "fa",
    "hi", "ms", "tl", "fil", "eo", "ta", "bn", "mr", "te", "kn", "ml", "gu", "pa", "si",
    "ne", "my", "km", "lo", "ka", "hy", "az", "uz", "kk", "ky", "tg", "tk", "mn", "am",
    "sw", "af", "sq", "bs", "mk", "be", "et", "lv", "lt", "is", "ga", "cy", "gd", "mt", "lb",
    "french", "german", "spanish", "russian", "italian", "portuguese", "norwegian", "bokmal",
    "japanese", "chinese", "korean", "polish", "turkish", "dutch", "esperanto", "tamil",
}


def _is_godot3(engine: EngineInfo) -> bool:
    return bool(engine.requires_arabic_shaping or "godot 3" in engine.engine_name.lower())


def _format_godot_string_array(paths: List[str], is_godot3: bool) -> str:
    quoted = ", ".join(f'"{p}"' for p in paths)
    ctor = "PoolStringArray" if is_godot3 else "PackedStringArray"
    return f"{ctor}({quoted})"


def _parse_cfg_sections(text: str) -> Tuple[List[str], Dict[str, List[Tuple[str, str]]]]:
    """تحليل بسيط وآمن لملف override.cfg مع الحفاظ على ترتيب الأقسام والمفاتيح غير المتعلقة بالتعريب."""
    section_order: List[str] = []
    sections: Dict[str, List[Tuple[str, str]]] = {}
    current_section = ""

    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith((";", "#")):
            continue
        if stripped.startswith("[") and stripped.endswith("]"):
            current_section = stripped[1:-1].strip()
            if current_section not in sections:
                sections[current_section] = []
                section_order.append(current_section)
            continue
        if "=" in stripped:
            k, v = stripped.split("=", 1)
            k = k.strip()
            v = v.strip()
            if current_section not in sections:
                sections[current_section] = []
                section_order.append(current_section)
            existing = sections[current_section]
            replaced = False
            for idx, (ek, _) in enumerate(existing):
                if ek == k:
                    existing[idx] = (k, v)
                    replaced = True
                    break
            if not replaced:
                existing.append((k, v))

    return section_order, sections


def _set_cfg_key(
    section_order: List[str],
    sections: Dict[str, List[Tuple[str, str]]],
    section: str,
    key: str,
    value: str,
) -> None:
    if section not in sections:
        sections[section] = []
        section_order.append(section)
    items = sections[section]
    for idx, (k, _) in enumerate(items):
        if k == key:
            items[idx] = (key, value)
            return
    items.append((key, value))


def _serialize_cfg(
    section_order: List[str],
    sections: Dict[str, List[Tuple[str, str]]],
) -> str:
    lines: List[str] = []
    for sec in section_order:
        items = sections.get(sec, [])
        if not items:
            continue
        if sec:
            lines.append(f"[{sec}]")
        for k, v in items:
            lines.append(f"{k}={v}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _find_custom_theme_source(engine: EngineInfo) -> Tuple[bool, Optional[str], Optional[str]]:
    """البحث عن مسار الثيم المخصص وقراءة نصه (.tres) من القرص أو من .pck للحفاظ على الأنماط."""
    game_dir = os.path.abspath(engine.game_dir)
    theme_res_path: Optional[str] = None
    pck_infos = []

    proj_path = os.path.join(game_dir, "project.godot")
    if os.path.isfile(proj_path):
        try:
            with open(proj_path, "r", encoding="utf-8-sig", errors="replace") as f:
                meta = parse_project_godot_text(f.read())
            if meta.get("custom_theme"):
                theme_res_path = str(meta["custom_theme"]).strip()
        except OSError:
            pass

    pck_files, exe_files, _ = find_godot_containers(game_dir)
    for container in pck_files + exe_files:
        pck = parse_pck_header_and_entries(container)
        if pck is None or pck.dir_encrypted:
            continue
        pck_infos.append(pck)
        if theme_res_path:
            continue
        for entry in pck.entries:
            low = entry.res_path.lower()
            if low == "res://project.godot":
                raw = read_pck_entry_bytes(pck, entry)
                meta = parse_project_godot_text(raw.decode("utf-8-sig", errors="replace"))
                if meta.get("custom_theme"):
                    theme_res_path = str(meta["custom_theme"]).strip()
                    break
            elif low == "res://project.binary":
                raw = read_pck_entry_bytes(pck, entry)
                meta = parse_project_binary(raw)
                if meta.get("custom_theme"):
                    theme_res_path = str(meta["custom_theme"]).strip()
                    break

    if not theme_res_path:
        cfg_path = os.path.join(game_dir, OVERRIDE_FILENAME)
        if os.path.isfile(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8-sig", errors="replace") as f:
                    _, secs = _parse_cfg_sections(f.read())
                for k, v in secs.get("gui", []):
                    val = v.strip('"').strip()
                    if k == "theme/custom" and val and ARABIC_THEME_TRES not in val:
                        theme_res_path = val
                        break
            except OSError:
                pass

    if not theme_res_path:
        return False, None, None

    norm_res = theme_res_path.replace("\\", "/")
    if not norm_res.startswith("res://"):
        norm_res = "res://" + norm_res.lstrip("/")

    rel_disk = norm_res[6:].lstrip("/")
    disk_path = os.path.join(game_dir, rel_disk.replace("/", os.sep))
    orig_tres_text: Optional[str] = None

    if os.path.isfile(disk_path) and disk_path.lower().endswith(".tres"):
        try:
            with open(disk_path, "r", encoding="utf-8-sig", errors="replace") as f:
                candidate_txt = f.read()
            if "[gd_resource" in candidate_txt and 'type="Theme"' in candidate_txt:
                orig_tres_text = candidate_txt
        except OSError:
            pass

    if orig_tres_text is None and norm_res.lower().endswith(".tres"):
        for pck in pck_infos:
            for entry in pck.entries:
                if entry.res_path.lower() == norm_res.lower() and not entry.encrypted:
                    raw = read_pck_entry_bytes(pck, entry)
                    if raw:
                        candidate_txt = raw.decode("utf-8-sig", errors="replace")
                        if "[gd_resource" in candidate_txt and 'type="Theme"' in candidate_txt:
                            orig_tres_text = candidate_txt
                            break
            if orig_tres_text is not None:
                break

    return True, norm_res, orig_tres_text


def _build_merged_arabic_theme_tres(
    orig_tres_text: str,
    font_res_path: str,
    is_godot3: bool,
) -> str:
    """دمج الخط العربي داخل نسخة من الثيم الأصلي (.tres) مع حفظ كل الأنماط والألوان."""
    ext_type = "DynamicFont" if is_godot3 else "FontFile"
    if is_godot3:
        used_ids = {int(m) for m in re.findall(r"\[ext_resource[^\]]*\bid\s*=\s*(\d+)", orig_tres_text)}
        fid_num = 99
        while fid_num in used_ids:
            fid_num += 1
        ext_line = f'[ext_resource path="{font_res_path}" type="{ext_type}" id={fid_num}]'
        font_expr = f"ExtResource( {fid_num} )"
    else:
        used_str_ids = set(re.findall(r'\[ext_resource[^\]]*\bid\s*=\s*"([^"]+)"', orig_tres_text))
        fid_str = "99_ar"
        idx = 0
        while fid_str in used_str_ids:
            idx += 1
            fid_str = f"99_ar_{idx}"
        ext_line = f'[ext_resource type="{ext_type}" path="{font_res_path}" id="{fid_str}"]'
        font_expr = f'ExtResource("{fid_str}")'

    lines = orig_tres_text.splitlines()
    # تحديث load_steps في ترويسة [gd_resource ...]
    new_ext_count = len(re.findall(r"^\[ext_resource\b", orig_tres_text, re.MULTILINE)) + 1
    new_sub_count = len(re.findall(r"^\[sub_resource\b", orig_tres_text, re.MULTILINE))
    expected_steps = new_ext_count + new_sub_count + 1
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith("[gd_resource"):
            if re.search(r"\bload_steps\s*=\s*\d+", ln):
                lines[i] = re.sub(
                    r"\bload_steps\s*=\s*(\d+)",
                    lambda m: f"load_steps={max(int(m.group(1)) + 1, expected_steps)}",
                    ln,
                )
            else:
                lines[i] = ln.rstrip("]") + f" load_steps={expected_steps}]"
            break

    # إدراج [ext_resource] للخط العربي بعد آخر [ext_resource] أو قبل [sub_resource]/[resource]
    insert_idx = None
    last_ext_idx = None
    for i, ln in enumerate(lines):
        s = ln.lstrip()
        if s.startswith("[ext_resource"):
            last_ext_idx = i
        elif insert_idx is None and s.startswith(("[sub_resource", "[resource]")):
            insert_idx = i
    if last_ext_idx is not None:
        lines.insert(last_ext_idx + 1, ext_line)
    elif insert_idx is not None:
        lines.insert(insert_idx, ext_line)
        lines.insert(insert_idx + 1, "")
    else:
        lines.append(ext_line)

    # تحديث [resource]: تعيين default_font واستبدال خصائص الخطوط الفرعية مع إبقاء الأنماط والألوان
    res_idx = next((i for i, ln in enumerate(lines) if ln.strip() == "[resource]"), None)
    if res_idx is None:
        lines.extend(["", "[resource]", f"default_font = {font_expr}"])
    else:
        found_default = False
        font_prop_re = re.compile(r"^([A-Za-z0-9_]+/fonts?/[A-Za-z0-9_]+\s*=)\s*.*$")
        for i in range(res_idx + 1, len(lines)):
            s = lines[i].strip()
            if s.startswith("["):
                break
            if re.match(r"^default_font\s*=", s):
                lines[i] = f"default_font = {font_expr}"
                found_default = True
            else:
                m_fp = font_prop_re.match(s)
                if m_fp:
                    lines[i] = f"{m_fp.group(1)} {font_expr}"
        if not found_default:
            lines.insert(res_idx + 1, f"default_font = {font_expr}")

    return "\n".join(lines).rstrip() + "\n"


def _inspect_project_settings(engine: EngineInfo) -> Tuple[List[str], bool]:
    """فحص إعدادات المشروع (project.godot / project.binary / override.cfg) لمعرفة مسارات الترجمة ووجود ثيم مخصص."""
    game_dir = os.path.abspath(engine.game_dir)
    translations: List[str] = []
    has_custom_theme = False

    proj_path = os.path.join(game_dir, "project.godot")
    if os.path.isfile(proj_path):
        try:
            with open(proj_path, "r", encoding="utf-8-sig", errors="replace") as f:
                meta = parse_project_godot_text(f.read())
            translations.extend(meta.get("translations", []))
            if meta.get("custom_theme"):
                has_custom_theme = True
        except OSError:
            pass

    pck_files, exe_files, _ = find_godot_containers(game_dir)
    for container in pck_files + exe_files:
        pck = parse_pck_header_and_entries(container)
        if pck is None or pck.dir_encrypted:
            continue
        for entry in pck.entries:
            low = entry.res_path.lower()
            if low == "res://project.godot":
                raw = read_pck_entry_bytes(pck, entry)
                meta = parse_project_godot_text(raw.decode("utf-8-sig", errors="replace"))
                translations.extend(meta.get("translations", []))
                if meta.get("custom_theme"):
                    has_custom_theme = True
            elif low == "res://project.binary":
                raw = read_pck_entry_bytes(pck, entry)
                meta = parse_project_binary(raw)
                translations.extend(meta.get("translations", []))
                if meta.get("custom_theme"):
                    has_custom_theme = True

    cfg_path = os.path.join(game_dir, OVERRIDE_FILENAME)
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, "r", encoding="utf-8-sig", errors="replace") as f:
                _, secs = _parse_cfg_sections(f.read())
            for k, v in secs.get("gui", []):
                if k == "theme/custom" and v.strip('"') and ARABIC_THEME_TRES not in v:
                    has_custom_theme = True
        except OSError:
            pass

    return translations, has_custom_theme


def _collect_translation_res_paths(engine: EngineInfo) -> List[str]:
    """تجميع مسارات ملفات الترجمة المنشأة أو الموجودة كصيغة res://... لإدراجها في override.cfg."""
    game_dir = os.path.abspath(engine.game_dir)
    collected: List[str] = []
    seen = set()

    def _add(res_path: str) -> None:
        norm = res_path.replace("\\", "/")
        if not norm.startswith("res://"):
            norm = "res://" + norm.lstrip("/")
        if norm.lower() not in seen:
            seen.add(norm.lower())
            collected.append(norm)

    l10n_dir = os.path.join(game_dir, ARABIC_DIR_NAME)
    if os.path.isdir(l10n_dir):
        l10n_found: List[Tuple[int, str]] = []
        for root, dirs, files in os.walk(l10n_dir):
            dirs[:] = [d for d in sorted(dirs) if d.lower() != PCK_OVERRIDES_DIR]
            for fname in sorted(files):
                ext = os.path.splitext(fname.lower())[1]
                if ext in (".translation", ".po", ".csv", ".tsv"):
                    full = os.path.join(root, fname)
                    rel = os.path.relpath(full, game_dir).replace(os.sep, "/")
                    prio = 0 if ext == ".translation" else 1
                    l10n_found.append((prio, f"res://{rel}"))
        l10n_found.sort(key=lambda item: (item[0], item[1].lower()))
        for _, rp in l10n_found:
            _add(rp)

    # إذا لم توجد ملفات معربة داخل arabic_l10n/، نجمع الملفات الخارجية المترجمة على القرص في مجلدات اللغة
    if not collected:
        for folder in ("translations", "locale", "localization", "lang", "i18n"):
            sub = os.path.join(game_dir, folder)
            if not os.path.isdir(sub):
                continue
            for root, _, files in os.walk(sub):
                for fname in sorted(files):
                    low = fname.lower()
                    if low.endswith(".bak"):
                        continue
                    ext = os.path.splitext(low)[1]
                    if ext not in (".po", ".csv", ".tsv", ".translation"):
                        continue
                    tokens = {p for p in re.split(r"[._\-]+", os.path.splitext(low)[0]) if p}
                    if tokens & _SIBLING_LANG_STEMS and "en" not in tokens and "ar" not in tokens:
                        continue
                    full = os.path.join(root, fname)
                    rel = os.path.relpath(full, game_dir).replace(os.sep, "/")
                    _add(f"res://{rel}")

    # دمج مسارات project.godot / project.binary الأصلية مع تخطي المسارات المرقّعة في _pck_overrides/
    overrides_dir = os.path.join(l10n_dir, PCK_OVERRIDES_DIR)
    proj_translations, _ = _inspect_project_settings(engine)
    for rp in proj_translations:
        norm_rp = rp.replace("\\", "/")
        rel_sub = norm_rp[6:].lstrip("/") if norm_rp.startswith("res://") else norm_rp.lstrip("/")
        if rel_sub and os.path.isfile(os.path.join(overrides_dir, rel_sub.replace("/", os.sep))):
            continue
        _add(rp)

    return collected


def _collect_pck_font_and_autoload_info(
    engine: EngineInfo,
) -> Tuple[List[str], List[str], bool]:
    """جمع مسارات الخطوط (.ttf/.otf) وموارد DynamicFont ووجود autoload من الحزمة/المشروع."""
    game_dir = os.path.abspath(engine.game_dir)
    pck_font_paths: List[str] = []
    pck_dynamic_font_tres_paths: List[str] = []
    has_game_autoloads = False
    seen_fonts = set()
    seen_tres = set()

    proj_path = os.path.join(game_dir, "project.godot")
    if os.path.isfile(proj_path):
        try:
            with open(proj_path, "r", encoding="utf-8-sig", errors="replace") as f:
                meta = parse_project_godot_text(f.read())
            if meta.get("autoloads"):
                has_game_autoloads = True
        except OSError:
            pass

    pck_files, exe_files, _ = find_godot_containers(game_dir)
    for container in pck_files + exe_files:
        pck = parse_pck_header_and_entries(container)
        if pck is None or pck.dir_encrypted:
            continue
        for entry in pck.entries:
            if entry.encrypted:
                continue
            low = entry.res_path.lower()
            ext = os.path.splitext(low)[1]
            if ext in (".ttf", ".otf"):
                if low not in seen_fonts:
                    seen_fonts.add(low)
                    pck_font_paths.append(entry.res_path)
            elif low.endswith((".ttf.import", ".otf.import")):
                orig_font_res = entry.res_path[:-7]
                orig_low = orig_font_res.lower()
                if orig_low not in seen_fonts and orig_low not in seen_tres:
                    seen_tres.add(orig_low)
                    pck_dynamic_font_tres_paths.append(orig_font_res)
            elif low.endswith(".tres.remap") and ("font" in low or "theme" in low):
                orig_tres_res = entry.res_path[:-6]
                if orig_tres_res.lower() not in seen_tres:
                    seen_tres.add(orig_tres_res.lower())
                    pck_dynamic_font_tres_paths.append(orig_tres_res)
            elif ext in (".tres", ".theme"):
                raw = read_pck_entry_bytes(pck, entry)
                if raw:
                    head = raw[:1024].decode("utf-8-sig", errors="replace")
                    if (
                        ext == ".theme"
                        or 'type="DynamicFont"' in head
                        or 'type="FontFile"' in head
                        or 'type="FontVariation"' in head
                        or 'type="Theme"' in head
                    ) and low not in seen_tres:
                        seen_tres.add(low)
                        pck_dynamic_font_tres_paths.append(entry.res_path)
            elif low == "res://project.godot":
                raw = read_pck_entry_bytes(pck, entry)
                meta = parse_project_godot_text(raw.decode("utf-8-sig", errors="replace"))
                if meta.get("autoloads"):
                    has_game_autoloads = True
            elif low == "res://project.binary":
                raw = read_pck_entry_bytes(pck, entry)
                meta = parse_project_binary(raw)
                if meta.get("autoloads"):
                    has_game_autoloads = True

    return pck_font_paths, pck_dynamic_font_tres_paths, has_game_autoloads


def _has_non_translation_pck_overrides(game_dir: str) -> bool:
    overrides_dir = os.path.join(os.path.abspath(game_dir), ARABIC_DIR_NAME, PCK_OVERRIDES_DIR)
    if not os.path.isdir(overrides_dir):
        return False
    for _, _, files in os.walk(overrides_dir):
        for fname in files:
            ext = os.path.splitext(fname.lower())[1]
            if ext not in (".translation", ".po", ".csv", ".tsv"):
                return True
    return False


def _collect_patched_translation_res_paths(game_dir: str) -> List[str]:
    """جمع مسارات ملفات .translation المعرّبة (في arabic_l10n/ و _pck_overrides/) لإعادة تحميلها وقت التشغيل."""
    abs_game = os.path.abspath(game_dir)
    l10n_dir = os.path.join(abs_game, ARABIC_DIR_NAME)
    overrides_dir = os.path.join(l10n_dir, PCK_OVERRIDES_DIR)
    paths: List[str] = []
    seen = set()

    def _add(rp: str) -> None:
        if rp.lower() not in seen:
            seen.add(rp.lower())
            paths.append(rp)

    if os.path.isdir(overrides_dir):
        for root, _, files in os.walk(overrides_dir):
            for fname in sorted(files):
                if os.path.splitext(fname.lower())[1] in (".translation", ".po", ".csv", ".tsv"):
                    full = os.path.join(root, fname)
                    rel = os.path.relpath(full, overrides_dir).replace(os.sep, "/")
                    _add(f"res://{rel}")

    if os.path.isdir(l10n_dir):
        for root, dirs, files in os.walk(l10n_dir):
            dirs[:] = [d for d in sorted(dirs) if d.lower() != PCK_OVERRIDES_DIR]
            for fname in sorted(files):
                if os.path.splitext(fname.lower())[1] in (".translation", ".po", ".csv", ".tsv"):
                    full = os.path.join(root, fname)
                    rel = os.path.relpath(full, abs_game).replace(os.sep, "/")
                    _add(f"res://{rel}")

    return paths


def _format_gd_string_list(items: List[str]) -> str:
    quoted = ", ".join('"' + p.replace("\\", "\\\\").replace('"', '\\"') + '"' for p in items)
    return f"[{quoted}]"


def _write_text_atomic_tracked(game_dir: str, path: str, content: str) -> None:
    BackupManager.track_target_before_write(game_dir, path)
    atomic_write_text(path, content, encoding="utf-8", newline="\n")


class GodotInjector:
    """ينشر الخط العربي وملف override.cfg (وحزمة تكميلية عند الحاجة) مع تتبع كامل في BackupManager."""

    def deploy_arabic_font(
        self,
        engine: EngineInfo,
        custom_font_path: Optional[str] = None,
        create_theme_override: bool = False,
        orig_theme_text: Optional[str] = None,
    ) -> Tuple[Optional[str], Optional[str], Optional[str], List[str]]:
        """نسخ الخط العربي إلى arabic_l10n/ وتجهيز .tres للخط والثيم عند اللزوم."""
        src_font = resolve_arabic_font_path(custom_font_path)
        if not src_font or not os.path.isdir(engine.game_dir):
            return None, None, None, []

        game_dir = os.path.abspath(engine.game_dir)
        l10n_dir = os.path.join(game_dir, ARABIC_DIR_NAME)
        os.makedirs(l10n_dir, exist_ok=True)

        font_filename = os.path.basename(src_font)
        dst_font = os.path.join(l10n_dir, font_filename)
        BackupManager.track_target_before_write(game_dir, dst_font)
        deploy_normalized_arabic_font(src_font, dst_font)

        created_files: List[str] = [dst_font]
        font_res_path = f"res://{ARABIC_DIR_NAME}/{font_filename}"
        theme_res_path: Optional[str] = None
        is_g3 = _is_godot3(engine)

        if is_g3:
            tres_path = os.path.join(l10n_dir, GODOT3_FONT_TRES)
            tres_content = (
                '[gd_resource type="DynamicFont" load_steps=2 format=2]\n\n'
                f'[ext_resource path="{font_res_path}" type="DynamicFontData" id=1]\n\n'
                "[resource]\n"
                "size = 18\n"
                "use_mipmaps = true\n"
                "use_filter = true\n"
                "font_data = ExtResource( 1 )\n"
            )
            _write_text_atomic_tracked(game_dir, tres_path, tres_content)
            created_files.append(tres_path)
            font_res_path = f"res://{ARABIC_DIR_NAME}/{GODOT3_FONT_TRES}"

            if create_theme_override:
                theme_path = os.path.join(l10n_dir, ARABIC_THEME_TRES)
                if orig_theme_text:
                    theme_content = _build_merged_arabic_theme_tres(orig_theme_text, font_res_path, True)
                else:
                    theme_content = (
                        '[gd_resource type="Theme" load_steps=2 format=2]\n\n'
                        f'[ext_resource path="{font_res_path}" type="DynamicFont" id=1]\n\n'
                        "[resource]\n"
                        "default_font = ExtResource( 1 )\n"
                    )
                _write_text_atomic_tracked(game_dir, theme_path, theme_content)
                created_files.append(theme_path)
                theme_res_path = f"res://{ARABIC_DIR_NAME}/{ARABIC_THEME_TRES}"
        elif create_theme_override:
            theme_path = os.path.join(l10n_dir, ARABIC_THEME_TRES)
            if orig_theme_text:
                theme_content = _build_merged_arabic_theme_tres(orig_theme_text, font_res_path, False)
            else:
                theme_content = (
                    '[gd_resource type="Theme" load_steps=2 format=3]\n\n'
                    f'[ext_resource type="FontFile" path="{font_res_path}" id="1_ar"]\n\n'
                    "[resource]\n"
                    'default_font = ExtResource("1_ar")\n'
                )
            _write_text_atomic_tracked(game_dir, theme_path, theme_content)
            created_files.append(theme_path)
            theme_res_path = f"res://{ARABIC_DIR_NAME}/{ARABIC_THEME_TRES}"

        return dst_font, font_res_path, theme_res_path, created_files

    def _deploy_runtime_autoload(
        self,
        engine: EngineInfo,
        font_res_path: Optional[str],
        raw_font_res_path: Optional[str],
        custom_theme_res_path: Optional[str] = None,
        pck_font_paths: Optional[List[str]] = None,
        pck_dynamic_font_tres_paths: Optional[List[str]] = None,
        has_game_autoloads: bool = False,
        translation_res_paths: Optional[List[str]] = None,
    ) -> Optional[str]:
        """نشر سكربت Autoload لتركيب arabic_patch.pck واستبدال الخطوط والترجمات وقت التشغيل."""
        game_dir = os.path.abspath(engine.game_dir)
        has_project_godot = os.path.isfile(os.path.join(game_dir, "project.godot"))
        has_non_trans_overrides = _has_non_translation_pck_overrides(game_dir)
        font_paths = list(pck_font_paths or [])
        dyn_font_paths = list(pck_dynamic_font_tres_paths or [])

        l10n_dir = os.path.join(game_dir, ARABIC_DIR_NAME)
        trans_paths = _collect_patched_translation_res_paths(game_dir)
        if translation_res_paths:
            seen_tp = {p.lower() for p in trans_paths}
            for rp in translation_res_paths:
                norm_rp = rp.replace("\\", "/")
                if not norm_rp.startswith("res://"):
                    norm_rp = "res://" + norm_rp.lstrip("/")
                if norm_rp.lower() not in seen_tp:
                    rel_disk = norm_rp[6:].lstrip("/")
                    if norm_rp.lower().startswith(f"res://{ARABIC_DIR_NAME}/") or os.path.isfile(
                        os.path.join(game_dir, rel_disk.replace("/", os.sep))
                    ):
                        seen_tp.add(norm_rp.lower())
                        trans_paths.append(norm_rp)

        has_pck_container = False
        has_scn_remaps = False
        pck_files_chk, exe_files_chk, _ = find_godot_containers(game_dir)
        for _c in pck_files_chk + exe_files_chk:
            _p = parse_pck_header_and_entries(_c)
            if _p is not None:
                has_pck_container = True
                if not _p.dir_encrypted and any(
                    e.res_path.lower().endswith((".tscn.remap", ".scn", ".tres.remap", ".res"))
                    for e in _p.entries
                ):
                    has_scn_remaps = True
                    break

        if not (
            has_project_godot
            or has_non_trans_overrides
            or font_paths
            or dyn_font_paths
            or has_game_autoloads
            or has_scn_remaps
            or bool(trans_paths)
            or (has_pck_container and (bool(translation_res_paths) or bool(font_res_path)))
        ):
            return None

        os.makedirs(l10n_dir, exist_ok=True)
        gd_path = os.path.join(l10n_dir, ARABIC_AUTOLOAD_GD)

        trans_list_gd = _format_gd_string_list(trans_paths)
        font_list_gd = _format_gd_string_list(font_paths)
        dyn_list_gd = _format_gd_string_list(dyn_font_paths)

        theme_patch_g3 = ""
        theme_patch_g4 = ""
        if custom_theme_res_path:
            theme_patch_g3 = (
                f'\tif _ar_font != null and ResourceLoader.exists("{custom_theme_res_path}"):\n'
                f'\t\tvar _orig_theme = load("{custom_theme_res_path}")\n'
                "\t\tif _orig_theme is Theme:\n"
                "\t\t\t_patch_theme_fonts(_orig_theme)\n"
                "\t\t\t_orig_theme.default_font = _ar_font\n"
            )
            theme_patch_g4 = (
                f'\tif _ar_font != null and ResourceLoader.exists("{custom_theme_res_path}"):\n'
                f'\t\tvar _orig_theme = load("{custom_theme_res_path}")\n'
                "\t\tif _orig_theme is Theme:\n"
                "\t\t\t_patch_theme_fonts(_orig_theme)\n"
                "\t\t\t_orig_theme.default_font = _ar_font\n"
            )

        if _is_godot3(engine):
            gd_code = (
                "extends Node\n\n"
                f"const _TRANSLATION_PATHS = {trans_list_gd}\n"
                f"const _FONT_DATA_PATHS = {font_list_gd}\n"
                f"const _DYNAMIC_FONT_PATHS = {dyn_list_gd}\n"
                'const _FONT_SLOTS = ["font", "normal_font", "bold_font", "italics_font", "bold_italics_font", "mono_font"]\n\n'
                "var _ar_font = null\n"
                "var _ar_font_data = null\n"
                "var _fonts_patched = false\n"
                "var _pending_nodes = []\n"
                "var _pending_elapsed = 0.0\n"
                "var _locale_check_elapsed = 0.0\n"
                "var _guard_elapsed = 0.0\n"
                "var _guard_total = 0.0\n"
                "var _wrapped_cache = {}\n\n"
                "func _find_patch_pck():\n"
                "\tvar exe_dir = OS.get_executable_path().get_base_dir()\n"
                "\tvar candidates = [\n"
                f'\t\texe_dir.plus_file("{ARABIC_DIR_NAME}/{PATCH_PCK_NAME}"),\n'
                f'\t\texe_dir.get_base_dir().plus_file("{ARABIC_DIR_NAME}/{PATCH_PCK_NAME}"),\n'
                f'\t\tProjectSettings.globalize_path("res://{ARABIC_DIR_NAME}/{PATCH_PCK_NAME}"),\n'
                "\t]\n"
                "\tvar f = File.new()\n"
                "\tfor cand in candidates:\n"
                "\t\tif f.file_exists(cand):\n"
                "\t\t\treturn cand\n"
                '\treturn ""\n\n'
                "func _init():\n"
                "\tvar pck_path = _find_patch_pck()\n"
                '\tif pck_path != "":\n'
                "\t\tProjectSettings.load_resource_pack(pck_path, true)\n"
                "\t_load_arabic_fonts()\n"
                "\t_reload_translations()\n"
                '\tTranslationServer.set_locale("ar")\n'
                "\t_patch_cached_fonts()\n\n"
                "func _load_arabic_fonts():\n"
                f'\tif "{raw_font_res_path or ""}" != "" and ResourceLoader.exists("{raw_font_res_path or ""}"):\n'
                f'\t\t_ar_font_data = ResourceLoader.load("{raw_font_res_path or ""}", "", true)\n'
                "\t\tif _ar_font_data == null:\n"
                "\t\t\tvar _fd_new = DynamicFontData.new()\n"
                f'\t\t\t_fd_new.font_path = "{raw_font_res_path or ""}"\n'
                "\t\t\t_ar_font_data = _fd_new\n"
                f'\tif "{font_res_path or ""}" != "" and ResourceLoader.exists("{font_res_path or ""}"):\n'
                f'\t\t_ar_font = load("{font_res_path or ""}")\n\n'
                "func _reload_translations():\n"
                "\tfor tp in _TRANSLATION_PATHS:\n"
                "\t\tif ResourceLoader.exists(tp):\n"
                '\t\t\tvar tr_res = ResourceLoader.load(tp, "", true)\n'
                "\t\t\tif tr_res is Translation:\n"
                "\t\t\t\tTranslationServer.add_translation(tr_res)\n\n"
                "func _ensure_dynamic_font_arabic(df):\n"
                "\tif df == null or not (df is DynamicFont) or _ar_font_data == null:\n"
                "\t\treturn\n"
                "\tvar _has_fb = false\n"
                "\tfor i in range(df.get_fallback_count()):\n"
                "\t\tvar fb = df.get_fallback(i)\n"
                "\t\tif fb == _ar_font_data or (fb is DynamicFontData and fb.font_path == _ar_font_data.font_path):\n"
                "\t\t\t_has_fb = true\n"
                "\t\t\tbreak\n"
                "\tif not _has_fb:\n"
                "\t\tdf.add_fallback(_ar_font_data)\n"
                "\tif df.font_data != _ar_font_data:\n"
                "\t\tdf.font_data = _ar_font_data\n\n"
                "func _patch_theme_fonts(theme_res):\n"
                "\tif theme_res == null or not (theme_res is Theme):\n"
                "\t\treturn\n"
                "\tif theme_res.default_font is DynamicFont:\n"
                "\t\t_ensure_dynamic_font_arabic(theme_res.default_font)\n"
                "\tvar _types = []\n"
                "\tif theme_res.has_method(\"get_font_type_list\"):\n"
                "\t\t_types = theme_res.get_font_type_list()\n"
                "\telif theme_res.has_method(\"get_type_list\"):\n"
                "\t\t_types = theme_res.get_type_list()\n"
                "\telif theme_res.has_method(\"get_font_types\"):\n"
                "\t\t_types = theme_res.get_font_types()\n"
                "\telse:\n"
                '\t\t_types = ["Label", "Button", "CheckBox", "CheckButton", "LineEdit", "TextEdit", "RichTextLabel", "OptionButton", "MenuButton", "TabContainer", "Tabs", "Tree", "ItemList", "PopupMenu", "WindowDialog", "AcceptDialog", "TooltipLabel"]\n'
                "\tfor t in _types:\n"
                '\t\tif theme_res.has_method("get_font_list"):\n'
                "\t\t\tfor fn in theme_res.get_font_list(t):\n"
                "\t\t\t\tif not theme_res.has_method(\"has_font\") or theme_res.has_font(fn, t):\n"
                "\t\t\t\t\t_ensure_dynamic_font_arabic(theme_res.get_font(fn, t))\n\n"
                "func _patch_cached_fonts():\n"
                "\tif _fonts_patched or _ar_font_data == null:\n"
                "\t\treturn\n"
                "\t_fonts_patched = true\n"
                "\tfor dfp in _DYNAMIC_FONT_PATHS:\n"
                "\t\tif ResourceLoader.exists(dfp):\n"
                "\t\t\tvar res = ResourceLoader.load(dfp)\n"
                "\t\t\tif res is DynamicFont:\n"
                "\t\t\t\t_ensure_dynamic_font_arabic(res)\n"
                "\t\t\telif res is Theme:\n"
                "\t\t\t\t_patch_theme_fonts(res)\n\n"
                "func _reapply_all():\n"
                '\tif TranslationServer.get_locale() != "ar":\n'
                '\t\tTranslationServer.set_locale("ar")\n'
                "\t_patch_cached_fonts()\n"
                "\tif get_tree() != null and get_tree().get_root() != null:\n"
                "\t\t_apply_tree(get_tree().get_root())\n\n"
                "func _on_lang_changed(_a = null, _b = null):\n"
                "\t_fonts_patched = false\n"
                '\tcall_deferred("_reapply_all")\n\n'
                "func _ready():\n"
                '\tTranslationServer.set_locale("ar")\n'
                "\t_load_arabic_fonts()\n"
                "\t_reload_translations()\n"
                "\t_fonts_patched = false\n"
                "\t_patch_cached_fonts()\n"
                f"{theme_patch_g3}"
                '\tget_tree().connect("node_added", self, "_on_node_added")\n'
                "\tvar _root = get_tree().get_root()\n"
                "\t_root.propagate_notification(NOTIFICATION_TRANSLATION_CHANGED)\n"
                "\t_apply_tree(_root)\n"
                "\tfor _ch in _root.get_children():\n"
                '\t\tif _ch != self and _ch.has_signal("language_changed"):\n'
                '\t\t\tif not _ch.is_connected("language_changed", self, "_on_lang_changed"):\n'
                '\t\t\t\t_ch.connect("language_changed", self, "_on_lang_changed")\n'
                '\tcall_deferred("_reapply_all")\n\n'
                "func _flush_pending_nodes():\n"
                "\tif _pending_nodes.size() == 0:\n"
                "\t\treturn\n"
                "\tvar batch = _pending_nodes.duplicate()\n"
                "\t_pending_nodes.clear()\n"
                "\tfor n in batch:\n"
                "\t\tif is_instance_valid(n):\n"
                "\t\t\t_apply_node(n)\n\n"
                "func _process(delta):\n"
                "\tif _pending_nodes.size() > 0:\n"
                "\t\t_pending_elapsed += delta\n"
                "\t\tif _pending_elapsed >= 0.15:\n"
                "\t\t\t_pending_elapsed = 0.0\n"
                "\t\t\t_flush_pending_nodes()\n"
                "\tif _guard_total < 4.0:\n"
                "\t\t_guard_total += delta\n"
                "\t\t_guard_elapsed += delta\n"
                "\t\tif _guard_elapsed >= 0.5:\n"
                "\t\t\t_guard_elapsed = 0.0\n"
                "\t\t\t_reapply_all()\n"
                "\telse:\n"
                "\t\t_locale_check_elapsed += delta\n"
                "\t\tif _locale_check_elapsed >= 2.0:\n"
                "\t\t\t_locale_check_elapsed = 0.0\n"
                '\t\t\tif TranslationServer.get_locale() != "ar":\n'
                "\t\t\t\t_reapply_all()\n\n"
                "func _on_node_added(node):\n"
                "\t_apply_node(node)\n"
                "\tif node is Control and _pending_nodes.size() < 512:\n"
                "\t\t_pending_nodes.append(node)\n\n"
                "func _apply_tree(root):\n"
                "\tif root == null or not is_instance_valid(root):\n"
                "\t\treturn\n"
                "\t_apply_node(root)\n"
                "\tfor ch in root.get_children():\n"
                "\t\t_apply_tree(ch)\n\n"
                "func _apply_node(node):\n"
                "\tif node == null or not is_instance_valid(node):\n"
                "\t\treturn\n"
                "\tif node is Control:\n"
                "\t\tif node.theme != null:\n"
                "\t\t\t_patch_theme_fonts(node.theme)\n"
                "\t\tfor slot in _FONT_SLOTS:\n"
                "\t\t\tif node.has_font_override(slot) or node.has_font(slot):\n"
                "\t\t\t\tvar cur_f = node.get_font(slot)\n"
                "\t\t\t\tif cur_f is DynamicFont:\n"
                "\t\t\t\t\t_ensure_dynamic_font_arabic(cur_f)\n"
                "\t\t\t\telif cur_f is BitmapFont and _ar_font != null:\n"
                "\t\t\t\t\tnode.add_font_override(slot, _ar_font)\n"
                "\t\tvar _auto_tr = true\n"
                '\t\tif "auto_translate" in node:\n'
                '\t\t\t_auto_tr = bool(node.get("auto_translate"))\n'
                "\t\tif not (node is LineEdit or node is TextEdit) and _auto_tr:\n"
                "\t\t\tif node is Label or node is Button or node is RichTextLabel:\n"
                '\t\t\t\tvar _cur_t = node.get("text")\n'
                '\t\t\t\tif typeof(_cur_t) == TYPE_STRING and _cur_t != "":\n'
                "\t\t\t\t\tvar _xlated = TranslationServer.translate(_cur_t)\n"
                '\t\t\t\t\tif _xlated != "" and _xlated != _cur_t:\n'
                '\t\t\t\t\t\tnode.set("text", _xlated)\n'
                "\t\t_apply_rtl_wrap_node(node)\n\n"
                "func _has_arabic_pf(s):\n"
                "\tif typeof(s) != TYPE_STRING or s == \"\":\n"
                "\t\treturn false\n"
                "\tfor i in range(s.length()):\n"
                "\t\tvar c = s.ord_at(i)\n"
                "\t\tif (c >= 0xFE70 and c <= 0xFEFF) or (c >= 0x0600 and c <= 0x06FF):\n"
                "\t\t\treturn true\n"
                "\treturn false\n\n"
                "func _strip_bbcode_tags(s):\n"
                "\tvar out = \"\"\n"
                "\tvar i = 0\n"
                "\tvar n = s.length()\n"
                "\twhile i < n:\n"
                "\t\tif s[i] == \"[\":\n"
                "\t\t\tvar cl = s.find(\"]\", i + 1)\n"
                "\t\t\tif cl > i + 1:\n"
                "\t\t\t\tvar inner = s.substr(i + 1, cl - i - 1)\n"
                "\t\t\t\tvar c0 = inner.ord_at(0) if inner.length() > 0 else 0\n"
                "\t\t\t\tvar is_tag = (c0 == 47) or (c0 >= 97 and c0 <= 122) or (c0 >= 65 and c0 <= 90)\n"
                "\t\t\t\tif is_tag and inner.find(\"[\") == -1:\n"
                "\t\t\t\t\ti = cl + 1\n"
                "\t\t\t\t\tcontinue\n"
                "\t\tout += s[i]\n"
                "\t\ti += 1\n"
                "\treturn out\n\n"
                "func _classify_rtl_token(tok, bbcode_mode):\n"
                "\tvar vis = _strip_bbcode_tags(tok) if bbcode_mode else tok\n"
                "\tif _has_arabic_pf(vis):\n"
                "\t\treturn 1\n"
                "\tfor i in range(vis.length()):\n"
                "\t\tvar c = vis.ord_at(i)\n"
                "\t\tif (c >= 65 and c <= 90) or (c >= 97 and c <= 122) or (c >= 48 and c <= 57):\n"
                "\t\t\treturn 2\n"
                "\treturn 0\n\n"
                "func _tokenize_rtl_line(line, bbcode_mode):\n"
                "\tvar out = []\n"
                "\tif not bbcode_mode:\n"
                "\t\tvar parts = line.split(\" \", false)\n"
                "\t\tfor p in parts:\n"
                "\t\t\tvar pt = p.strip_edges()\n"
                "\t\t\tif pt != \"\":\n"
                "\t\t\t\tout.append([pt, _classify_rtl_token(pt, false)])\n"
                "\t\treturn out\n"
                "\tvar open_tags = []\n"
                "\tvar tok = \"\"\n"
                "\tvar has_vis = false\n"
                "\tvar pos = 0\n"
                "\tvar n = line.length()\n"
                "\twhile pos < n:\n"
                "\t\tvar ch = line[pos]\n"
                "\t\tif ch == \" \" or ch == \"\\t\":\n"
                "\t\t\tif has_vis:\n"
                "\t\t\t\tfor k in range(open_tags.size() - 1, -1, -1):\n"
                "\t\t\t\t\ttok += open_tags[k][1]\n"
                "\t\t\t\tout.append([tok, _classify_rtl_token(tok, true)])\n"
                "\t\t\ttok = \"\"\n"
                "\t\t\thas_vis = false\n"
                "\t\t\tpos += 1\n"
                "\t\t\tcontinue\n"
                "\t\tif ch == \"[\":\n"
                "\t\t\tvar cl = line.find(\"]\", pos + 1)\n"
                "\t\t\tif cl > pos + 1:\n"
                "\t\t\t\tvar inner = line.substr(pos + 1, cl - pos - 1)\n"
                "\t\t\t\tvar c0 = inner.ord_at(0) if inner.length() > 0 else 0\n"
                "\t\t\t\tif inner.find(\"[\") == -1 and ((c0 == 47) or (c0 >= 97 and c0 <= 122) or (c0 >= 65 and c0 <= 90)):\n"
                "\t\t\t\t\tvar tag_full = line.substr(pos, cl - pos + 1)\n"
                "\t\t\t\t\tif c0 == 47:\n"
                "\t\t\t\t\t\tvar cname = inner.substr(1, inner.length() - 1).to_lower()\n"
                "\t\t\t\t\t\tfor k in range(open_tags.size() - 1, -1, -1):\n"
                "\t\t\t\t\t\t\tif open_tags[k][2] == cname:\n"
                "\t\t\t\t\t\t\t\topen_tags.remove(k)\n"
                "\t\t\t\t\t\t\t\tbreak\n"
                "\t\t\t\t\t\tif has_vis:\n"
                "\t\t\t\t\t\t\ttok += tag_full\n"
                "\t\t\t\t\telse:\n"
                "\t\t\t\t\t\tvar eq_i = inner.find(\"=\")\n"
                "\t\t\t\t\t\tvar sp_i = inner.find(\" \")\n"
                "\t\t\t\t\t\tvar end_n = inner.length()\n"
                "\t\t\t\t\t\tif eq_i > 0:\n"
                "\t\t\t\t\t\t\tend_n = min(end_n, eq_i)\n"
                "\t\t\t\t\t\tif sp_i > 0:\n"
                "\t\t\t\t\t\t\tend_n = min(end_n, sp_i)\n"
                "\t\t\t\t\t\tvar tname = inner.substr(0, end_n).to_lower()\n"
                "\t\t\t\t\t\tif tok == \"\" and open_tags.size() > 0:\n"
                "\t\t\t\t\t\t\tfor ot in open_tags:\n"
                "\t\t\t\t\t\t\t\ttok += ot[0]\n"
                "\t\t\t\t\t\tif tname == \"img\" or tname == \"br\":\n"
                "\t\t\t\t\t\t\ttok += tag_full\n"
                "\t\t\t\t\t\t\thas_vis = true\n"
                "\t\t\t\t\t\telse:\n"
                "\t\t\t\t\t\t\topen_tags.append([tag_full, \"[/\" + tname + \"]\", tname])\n"
                "\t\t\t\t\t\t\ttok += tag_full\n"
                "\t\t\t\t\tpos = cl + 1\n"
                "\t\t\t\t\tcontinue\n"
                "\t\tif tok == \"\" and open_tags.size() > 0:\n"
                "\t\t\tfor ot in open_tags:\n"
                "\t\t\t\ttok += ot[0]\n"
                "\t\ttok += ch\n"
                "\t\thas_vis = true\n"
                "\t\tpos += 1\n"
                "\tif has_vis:\n"
                "\t\tfor k in range(open_tags.size() - 1, -1, -1):\n"
                "\t\t\ttok += open_tags[k][1]\n"
                "\t\tout.append([tok, _classify_rtl_token(tok, true)])\n"
                "\treturn out\n\n"
                "func _next_ltr_before_rtl(tokens, start_idx):\n"
                "\tfor i in range(start_idx, tokens.size()):\n"
                "\t\tif tokens[i][1] == 2:\n"
                "\t\t\treturn true\n"
                "\t\tif tokens[i][1] == 1:\n"
                "\t\t\treturn false\n"
                "\treturn false\n\n"
                "func _flip_run_order(tokens):\n"
                "\tvar runs = []\n"
                "\tvar i = 0\n"
                "\twhile i < tokens.size():\n"
                "\t\tif tokens[i][1] == 2:\n"
                "\t\t\tvar run = [tokens[i]]\n"
                "\t\t\twhile i + 1 < tokens.size():\n"
                "\t\t\t\tif tokens[i + 1][1] == 2:\n"
                "\t\t\t\t\ti += 1\n"
                "\t\t\t\t\trun.append(tokens[i])\n"
                "\t\t\t\telif tokens[i + 1][1] == 0 and _next_ltr_before_rtl(tokens, i + 2):\n"
                "\t\t\t\t\ti += 1\n"
                "\t\t\t\t\trun.append(tokens[i])\n"
                "\t\t\t\telse:\n"
                "\t\t\t\t\tbreak\n"
                "\t\t\truns.append(run)\n"
                "\t\t\ti += 1\n"
                "\t\telse:\n"
                "\t\t\truns.append([tokens[i]])\n"
                "\t\t\ti += 1\n"
                "\tvar out = []\n"
                "\tfor r in range(runs.size() - 1, -1, -1):\n"
                "\t\tfor item in runs[r]:\n"
                "\t\t\tout.append(item)\n"
                "\treturn out\n\n"
                "func _join_visual_line(prefix, line_tokens):\n"
                "\tvar vis = _flip_run_order(line_tokens)\n"
                "\tvar parts = []\n"
                "\tfor t in vis:\n"
                "\t\tparts.append(t[0])\n"
                "\treturn prefix + PoolStringArray(parts).join(\" \")\n\n"
                "func _measure_gd_line(font, s, bbcode_mode):\n"
                "\tvar plain = _strip_bbcode_tags(s) if bbcode_mode else s\n"
                "\treturn font.get_string_size(plain).x\n\n"
                "func _peel_gd_prefix(line):\n"
                "\tvar col_idx = line.find(\": \")\n"
                "\tif col_idx >= 1 and col_idx <= 28:\n"
                "\t\tvar spk = line.substr(0, col_idx)\n"
                "\t\tif spk.find(\" \") == -1 and spk.find(\"[\") == -1 and not _has_arabic_pf(spk):\n"
                "\t\t\tvar rest = line.substr(col_idx + 2, line.length() - col_idx - 2)\n"
                "\t\t\tif _has_arabic_pf(rest):\n"
                "\t\t\t\treturn [line.substr(0, col_idx + 2), rest]\n"
                "\treturn [\"\", line]\n\n"
                "func _wrap_rtl_paragraph(line, max_w, font, bbcode_mode):\n"
                "\tif line == \"\" or not _has_arabic_pf(line) or _measure_gd_line(font, line, bbcode_mode) <= max_w:\n"
                "\t\treturn line\n"
                "\tvar pb = _peel_gd_prefix(line)\n"
                "\tvar prefix = pb[0]\n"
                "\tvar body = pb[1]\n"
                "\tvar tokens = _tokenize_rtl_line(body, bbcode_mode)\n"
                "\tif tokens.size() <= 1:\n"
                "\t\treturn line\n"
                "\tvar logical = _flip_run_order(tokens)\n"
                "\tvar out_lines = []\n"
                "\tvar cur = []\n"
                "\tvar is_first = true\n"
                "\tfor tok in logical:\n"
                "\t\tif cur.size() == 0:\n"
                "\t\t\tcur.append(tok)\n"
                "\t\t\tif is_first and prefix != \"\":\n"
                "\t\t\t\tvar cand0 = _join_visual_line(prefix, cur)\n"
                "\t\t\t\tif _measure_gd_line(font, cand0, bbcode_mode) > max_w and _measure_gd_line(font, tok[0], bbcode_mode) <= max_w:\n"
                "\t\t\t\t\tout_lines.append(prefix.strip_edges())\n"
                "\t\t\t\t\tis_first = false\n"
                "\t\t\tcontinue\n"
                "\t\tcur.append(tok)\n"
                "\t\tvar pfx = prefix if is_first else \"\"\n"
                "\t\tvar cand = _join_visual_line(pfx, cur)\n"
                "\t\tif _measure_gd_line(font, cand, bbcode_mode) <= max_w:\n"
                "\t\t\tcontinue\n"
                "\t\tcur.pop_back()\n"
                "\t\tout_lines.append(_join_visual_line(pfx, cur))\n"
                "\t\tis_first = false\n"
                "\t\tcur = [tok]\n"
                "\tif cur.size() > 0:\n"
                "\t\tvar pfx2 = prefix if is_first else \"\"\n"
                "\t\tout_lines.append(_join_visual_line(pfx2, cur))\n"
                "\treturn PoolStringArray(out_lines).join(\"\\n\")\n\n"
                "func _wrap_rtl_text(text, max_w, font, bbcode_mode):\n"
                "\tif text == \"\" or max_w <= 4.0 or not _has_arabic_pf(text):\n"
                "\t\treturn text\n"
                "\tvar paras = text.split(\"\\n\", true)\n"
                "\tvar res = []\n"
                "\tfor p in paras:\n"
                "\t\tres.append(_wrap_rtl_paragraph(p, max_w, font, bbcode_mode))\n"
                "\treturn PoolStringArray(res).join(\"\\n\")\n\n"
                "func _apply_rtl_wrap_node(node):\n"
                "\tif not (node is Label) and not (node is RichTextLabel):\n"
                "\t\treturn\n"
                "\tif not node.visible or node.rect_size.x <= 16.0:\n"
                "\t\treturn\n"
                "\tvar is_rtl_lbl = (node is RichTextLabel)\n"
                "\tvar bb = is_rtl_lbl and node.bbcode_enabled\n"
                "\tif not is_rtl_lbl and not node.autowrap:\n"
                "\t\treturn\n"
                "\tvar cur = (node.bbcode_text if bb else node.text) if is_rtl_lbl else node.text\n"
                "\tif not _has_arabic_pf(cur):\n"
                "\t\treturn\n"
                "\tvar fnt = node.get_font(\"normal_font\" if is_rtl_lbl else \"font\")\n"
                "\tif fnt == null:\n"
                "\t\treturn\n"
                "\tvar max_w = node.rect_size.x - (8.0 if is_rtl_lbl else 4.0)\n"
                "\tif max_w <= 4.0:\n"
                "\t\treturn\n"
                "\tvar wb = int(round(max_w / 2.0))\n"
                "\tvar key = node.get_instance_id()\n"
                "\tvar src = cur\n"
                "\tif _wrapped_cache.has(key):\n"
                "\t\tvar ent = _wrapped_cache[key]\n"
                "\t\tif ent[\"wrapped\"] == cur:\n"
                "\t\t\tif ent[\"wb\"] == wb:\n"
                "\t\t\t\treturn\n"
                "\t\t\tsrc = ent[\"unwrapped\"]\n"
                "\tvar wrapped = _wrap_rtl_text(src, max_w, fnt, bb)\n"
                "\tif _wrapped_cache.size() >= 512:\n"
                "\t\t_wrapped_cache.clear()\n"
                "\t_wrapped_cache[key] = {\"unwrapped\": src, \"wrapped\": wrapped, \"wb\": wb}\n"
                "\tif wrapped != cur:\n"
                "\t\tif is_rtl_lbl:\n"
                "\t\t\tif bb:\n"
                "\t\t\t\tnode.bbcode_text = wrapped\n"
                "\t\t\telse:\n"
                "\t\t\t\tnode.text = wrapped\n"
                "\t\telse:\n"
                "\t\t\tnode.text = wrapped\n"
            )
        else:
            font_filename = os.path.basename(raw_font_res_path) if raw_font_res_path else ""
            gd_code = (
                "extends Node\n\n"
                f"const _TRANSLATION_PATHS = {trans_list_gd}\n"
                f"const _FONT_DATA_PATHS = {font_list_gd}\n"
                f"const _DYNAMIC_FONT_PATHS = {dyn_list_gd}\n"
                'const _FONT_SLOTS = ["font", "normal_font", "bold_font", "italics_font", "bold_italics_font", "mono_font"]\n\n'
                "var _ar_font: Font = null\n"
                "var _patched_font_refs: Array = []\n"
                "var _loaded_translations: Array = []\n"
                "var _fonts_patched: bool = false\n"
                "var _pending_nodes: Array = []\n"
                "var _pending_elapsed: float = 0.0\n"
                "var _locale_check_elapsed: float = 0.0\n"
                "var _guard_elapsed: float = 0.0\n"
                "var _guard_total: float = 0.0\n\n"
                "func _find_patch_pck() -> String:\n"
                "\tvar exe_dir: String = OS.get_executable_path().get_base_dir()\n"
                "\tvar candidates: Array = [\n"
                f'\t\texe_dir.path_join("{ARABIC_DIR_NAME}/{PATCH_PCK_NAME}"),\n'
                f'\t\texe_dir.get_base_dir().path_join("{ARABIC_DIR_NAME}/{PATCH_PCK_NAME}"),\n'
                f'\t\tProjectSettings.globalize_path("res://{ARABIC_DIR_NAME}/{PATCH_PCK_NAME}"),\n'
                "\t]\n"
                "\tfor cand in candidates:\n"
                "\t\tif FileAccess.file_exists(cand):\n"
                "\t\t\treturn cand\n"
                '\treturn ""\n\n'
                "func _find_arabic_font_file() -> String:\n"
                f'\tif "{font_filename}" == "":\n'
                '\t\treturn ""\n'
                "\tvar exe_dir: String = OS.get_executable_path().get_base_dir()\n"
                "\tvar candidates: Array = [\n"
                f'\t\texe_dir.path_join("{ARABIC_DIR_NAME}/{font_filename}"),\n'
                f'\t\texe_dir.get_base_dir().path_join("{ARABIC_DIR_NAME}/{font_filename}"),\n'
                f'\t\tProjectSettings.globalize_path("{raw_font_res_path or ""}"),\n'
                "\t]\n"
                "\tfor cand in candidates:\n"
                '\t\tif cand != "" and FileAccess.file_exists(cand):\n'
                "\t\t\treturn cand\n"
                '\treturn ""\n\n'
                "func _init() -> void:\n"
                "\tvar pck_path: String = _find_patch_pck()\n"
                '\tif pck_path != "":\n'
                "\t\tProjectSettings.load_resource_pack(pck_path, true)\n"
                "\t_load_arabic_fonts()\n"
                "\t_reload_translations()\n"
                '\tTranslationServer.set_locale("ar")\n'
                "\t_patch_cached_fonts()\n\n"
                "func _load_arabic_fonts() -> void:\n"
                "\tif _ar_font != null:\n"
                "\t\treturn\n"
                "\tvar font_disk: String = _find_arabic_font_file()\n"
                '\tif font_disk != "":\n'
                "\t\tvar ff: FontFile = FontFile.new()\n"
                "\t\tif ff.load_dynamic_font(font_disk) == OK:\n"
                "\t\t\t_ar_font = ff\n"
                "\t\t\treturn\n"
                f'\tif "{font_res_path or ""}" != "" and ResourceLoader.exists("{font_res_path or ""}"):\n'
                f'\t\t_ar_font = load("{font_res_path or ""}")\n\n'
                "func _unescape_po_str(s: String) -> String:\n"
                '\tvar out: String = ""\n'
                "\tvar i: int = 0\n"
                "\tvar n: int = s.length()\n"
                "\twhile i < n:\n"
                "\t\tvar ch: String = s[i]\n"
                '\t\tif ch == "\\\\" and i + 1 < n:\n'
                "\t\t\tvar nxt: String = s[i + 1]\n"
                '\t\t\tif nxt == "n":\n'
                '\t\t\t\tout += "\\n"\n'
                '\t\t\telif nxt == "t":\n'
                '\t\t\t\tout += "\\t"\n'
                '\t\t\telif nxt == "r":\n'
                '\t\t\t\tout += "\\r"\n'
                "\t\t\telif nxt == '\"':\n"
                "\t\t\t\tout += '\"'\n"
                '\t\t\telif nxt == "\\\\":\n'
                '\t\t\t\tout += "\\\\"\n'
                "\t\t\telse:\n"
                "\t\t\t\tout += nxt\n"
                "\t\t\ti += 2\n"
                "\t\telse:\n"
                "\t\t\tout += ch\n"
                "\t\t\ti += 1\n"
                "\treturn out\n\n"
                "func _load_po_translation_fallback(tp: String) -> Translation:\n"
                '\tvar rel: String = tp.trim_prefix("res://")\n'
                "\tvar exe_dir: String = OS.get_executable_path().get_base_dir()\n"
                "\tvar candidates: Array = [tp, exe_dir.path_join(rel), exe_dir.get_base_dir().path_join(rel)]\n"
                "\tvar f: FileAccess = null\n"
                "\tfor cand in candidates:\n"
                "\t\tif FileAccess.file_exists(cand):\n"
                "\t\t\tf = FileAccess.open(cand, FileAccess.READ)\n"
                "\t\t\tif f != null:\n"
                "\t\t\t\tbreak\n"
                "\tif f == null:\n"
                "\t\treturn null\n"
                "\tvar text: String = f.get_as_text()\n"
                "\tf.close()\n"
                "\tvar tr_obj: Translation = Translation.new()\n"
                '\ttr_obj.locale = "ar"\n'
                '\tvar cur_ctx: String = ""\n'
                '\tvar cur_id: String = ""\n'
                '\tvar cur_str: String = ""\n'
                "\tvar mode: int = 0\n"
                "\tvar count: int = 0\n"
                '\tfor raw_ln in text.split("\\n"):\n'
                "\t\tvar ln: String = raw_ln.strip_edges()\n"
                '\t\tif ln == "" or ln.begins_with("#"):\n'
                '\t\t\tif cur_id != "" and cur_str != "":\n'
                '\t\t\t\tif cur_ctx != "":\n'
                "\t\t\t\t\ttr_obj.add_message(cur_id, cur_str, cur_ctx)\n"
                "\t\t\t\telse:\n"
                "\t\t\t\t\ttr_obj.add_message(cur_id, cur_str)\n"
                "\t\t\t\tcount += 1\n"
                '\t\t\tcur_ctx = ""\n'
                '\t\t\tcur_id = ""\n'
                '\t\t\tcur_str = ""\n'
                "\t\t\tmode = 0\n"
                '\t\telif ln.begins_with("msgctxt "):\n'
                '\t\t\tif cur_id != "" and cur_str != "":\n'
                '\t\t\t\tif cur_ctx != "":\n'
                "\t\t\t\t\ttr_obj.add_message(cur_id, cur_str, cur_ctx)\n"
                "\t\t\t\telse:\n"
                "\t\t\t\t\ttr_obj.add_message(cur_id, cur_str)\n"
                "\t\t\t\tcount += 1\n"
                "\t\t\tvar q1c: int = ln.find('\"')\n"
                "\t\t\tvar q2c: int = ln.rfind('\"')\n"
                '\t\t\tcur_ctx = _unescape_po_str(ln.substr(q1c + 1, q2c - q1c - 1)) if (q1c >= 0 and q2c > q1c) else ""\n'
                '\t\t\tcur_id = ""\n'
                '\t\t\tcur_str = ""\n'
                "\t\t\tmode = 3\n"
                '\t\telif ln.begins_with("msgid "):\n'
                "\t\t\tif mode != 3:\n"
                '\t\t\t\tif cur_id != "" and cur_str != "":\n'
                '\t\t\t\t\tif cur_ctx != "":\n'
                "\t\t\t\t\t\ttr_obj.add_message(cur_id, cur_str, cur_ctx)\n"
                "\t\t\t\t\telse:\n"
                "\t\t\t\t\t\ttr_obj.add_message(cur_id, cur_str)\n"
                "\t\t\t\t\tcount += 1\n"
                '\t\t\t\tcur_ctx = ""\n'
                "\t\t\tvar q1: int = ln.find('\"')\n"
                "\t\t\tvar q2: int = ln.rfind('\"')\n"
                '\t\t\tcur_id = _unescape_po_str(ln.substr(q1 + 1, q2 - q1 - 1)) if (q1 >= 0 and q2 > q1) else ""\n'
                '\t\t\tcur_str = ""\n'
                "\t\t\tmode = 1\n"
                '\t\telif ln.begins_with("msgid_plural "):\n'
                "\t\t\tmode = 4\n"
                '\t\telif ln.begins_with("msgstr ") or ln.begins_with("msgstr[0] "):\n'
                "\t\t\tvar q1: int = ln.find('\"')\n"
                "\t\t\tvar q2: int = ln.rfind('\"')\n"
                '\t\t\tcur_str = _unescape_po_str(ln.substr(q1 + 1, q2 - q1 - 1)) if (q1 >= 0 and q2 > q1) else ""\n'
                "\t\t\tmode = 2\n"
                '\t\telif ln.begins_with("msgstr["):\n'
                "\t\t\tmode = 4\n"
                "\t\telif ln.begins_with('\"') and ln.ends_with('\"') and ln.length() >= 2:\n"
                "\t\t\tvar seg: String = _unescape_po_str(ln.substr(1, ln.length() - 2))\n"
                "\t\t\tif mode == 1:\n"
                "\t\t\t\tcur_id += seg\n"
                "\t\t\telif mode == 2:\n"
                "\t\t\t\tcur_str += seg\n"
                "\t\t\telif mode == 3:\n"
                "\t\t\t\tcur_ctx += seg\n"
                '\tif cur_id != "" and cur_str != "":\n'
                '\t\tif cur_ctx != "":\n'
                "\t\t\ttr_obj.add_message(cur_id, cur_str, cur_ctx)\n"
                "\t\telse:\n"
                "\t\t\ttr_obj.add_message(cur_id, cur_str)\n"
                "\t\tcount += 1\n"
                "\treturn tr_obj if count > 0 else null\n\n"
                "func _reload_translations() -> void:\n"
                "\tfor tp in _TRANSLATION_PATHS:\n"
                "\t\tvar tr_res = null\n"
                "\t\tif ResourceLoader.exists(tp):\n"
                '\t\t\ttr_res = ResourceLoader.load(tp, "", ResourceLoader.CACHE_MODE_REPLACE)\n'
                '\t\tif tr_res == null and tp.ends_with(".po"):\n'
                "\t\t\ttr_res = _load_po_translation_fallback(tp)\n"
                "\t\tif tr_res is Translation:\n"
                "\t\t\tTranslationServer.add_translation(tr_res)\n"
                "\t\t\tif not (tr_res in _loaded_translations):\n"
                "\t\t\t\t_loaded_translations.append(tr_res)\n\n"
                "func _ensure_font_arabic(f: Font) -> void:\n"
                "\tif f == null or not (_ar_font is Font) or f == _ar_font:\n"
                "\t\treturn\n"
                "\tif f is FontFile or f is FontVariation or f is SystemFont:\n"
                "\t\tif not (_ar_font in f.fallbacks):\n"
                "\t\t\tvar fbs: Array[Font] = []\n"
                "\t\t\tfor item in f.fallbacks:\n"
                "\t\t\t\tif item is Font:\n"
                "\t\t\t\t\tfbs.append(item)\n"
                "\t\t\tfbs.append(_ar_font)\n"
                "\t\t\tf.fallbacks = fbs\n\n"
                "func _patch_theme_fonts(theme_res: Theme) -> void:\n"
                "\tif theme_res == null:\n"
                "\t\treturn\n"
                "\tif theme_res.default_font != null:\n"
                "\t\t_ensure_font_arabic(theme_res.default_font)\n"
                "\tvar _types = []\n"
                "\tif theme_res.has_method(\"get_font_type_list\"):\n"
                "\t\t_types = theme_res.get_font_type_list()\n"
                "\telif theme_res.has_method(\"get_type_list\"):\n"
                "\t\t_types = theme_res.get_type_list()\n"
                "\tfor t in _types:\n"
                "\t\tif theme_res.has_method(\"get_font_list\"):\n"
                "\t\t\tfor fn in theme_res.get_font_list(t):\n"
                "\t\t\t\tif not theme_res.has_method(\"has_font\") or theme_res.has_font(fn, t):\n"
                "\t\t\t\t\t_ensure_font_arabic(theme_res.get_font(fn, t))\n\n"
                "func _patch_cached_fonts() -> void:\n"
                "\tif _fonts_patched:\n"
                "\t\treturn\n"
                "\t_fonts_patched = true\n"
                "\tif _ar_font is Font:\n"
                '\t\tvar _tdb = Engine.get_singleton("ThemeDB") if Engine.has_singleton("ThemeDB") else null\n'
                "\t\tif _tdb != null:\n"
                '\t\t\tvar proj_theme = _tdb.call("get_project_theme") if _tdb.has_method("get_project_theme") else null\n'
                "\t\t\tif proj_theme is Theme:\n"
                "\t\t\t\t_patch_theme_fonts(proj_theme)\n"
                '\t\t\tvar def_theme = _tdb.call("get_default_theme") if _tdb.has_method("get_default_theme") else null\n'
                "\t\t\tif def_theme is Theme:\n"
                "\t\t\t\t_patch_theme_fonts(def_theme)\n"
                '\t\t\tvar fb_f = _tdb.get("fallback_font")\n'
                "\t\t\tif fb_f is Font:\n"
                "\t\t\t\t_ensure_font_arabic(fb_f)\n"
                "\t\t\telse:\n"
                '\t\t\t\t_tdb.set("fallback_font", _ar_font)\n'
                "\t\telse:\n"
                '\t\t\tvar _proj_theme_path: String = str(ProjectSettings.get_setting("gui/theme/custom", ""))\n'
                '\t\t\tif _proj_theme_path != "" and ResourceLoader.exists(_proj_theme_path):\n'
                "\t\t\t\tvar _pt_res = ResourceLoader.load(_proj_theme_path)\n"
                "\t\t\t\tif _pt_res is Theme:\n"
                "\t\t\t\t\t_patch_theme_fonts(_pt_res)\n"
                "\t\tfor fp in _FONT_DATA_PATHS + _DYNAMIC_FONT_PATHS:\n"
                "\t\t\tif ResourceLoader.exists(fp):\n"
                "\t\t\t\tvar f = ResourceLoader.load(fp)\n"
                "\t\t\t\tif f is Font:\n"
                "\t\t\t\t\t_ensure_font_arabic(f)\n"
                "\t\t\t\t\tif not (f in _patched_font_refs):\n"
                "\t\t\t\t\t\t_patched_font_refs.append(f)\n"
                "\t\t\t\telif f is Theme:\n"
                "\t\t\t\t\t_patch_theme_fonts(f)\n\n"
                "func _reapply_all() -> void:\n"
                '\tif TranslationServer.get_locale() != "ar":\n'
                '\t\tTranslationServer.set_locale("ar")\n'
                "\t_patch_cached_fonts()\n"
                "\tif get_tree() != null and get_tree().root != null:\n"
                "\t\t_apply_tree(get_tree().root)\n\n"
                "func _on_lang_changed(_a = null, _b = null) -> void:\n"
                "\t_fonts_patched = false\n"
                '\tcall_deferred("_reapply_all")\n\n'
                "func _ready() -> void:\n"
                '\tTranslationServer.set_locale("ar")\n'
                "\t_load_arabic_fonts()\n"
                "\t_reload_translations()\n"
                "\t_fonts_patched = false\n"
                "\t_patch_cached_fonts()\n"
                f"{theme_patch_g4}"
                "\tget_tree().node_added.connect(_on_node_added)\n"
                "\tvar _root: Window = get_tree().root\n"
                "\t_root.propagate_notification(NOTIFICATION_TRANSLATION_CHANGED)\n"
                "\t_apply_tree(_root)\n"
                "\tfor _ch in _root.get_children():\n"
                '\t\tif _ch != self and _ch.has_signal("language_changed"):\n'
                '\t\t\tif not _ch.is_connected("language_changed", _on_lang_changed):\n'
                '\t\t\t\t_ch.connect("language_changed", _on_lang_changed)\n'
                '\tcall_deferred("_reapply_all")\n\n'
                "func _exit_tree() -> void:\n"
                "\t_patched_font_refs.clear()\n"
                "\t_loaded_translations.clear()\n"
                "\t_pending_nodes.clear()\n\n"
                "func _flush_pending_nodes() -> void:\n"
                "\tif _pending_nodes.is_empty():\n"
                "\t\treturn\n"
                "\tvar batch: Array = _pending_nodes.duplicate()\n"
                "\t_pending_nodes.clear()\n"
                "\tfor n in batch:\n"
                "\t\tif is_instance_valid(n):\n"
                "\t\t\t_apply_node(n)\n\n"
                "func _process(delta: float) -> void:\n"
                "\tif not _pending_nodes.is_empty():\n"
                "\t\t_pending_elapsed += delta\n"
                "\t\tif _pending_elapsed >= 0.15:\n"
                "\t\t\t_pending_elapsed = 0.0\n"
                "\t\t\t_flush_pending_nodes()\n"
                "\tif _guard_total < 4.0:\n"
                "\t\t_guard_total += delta\n"
                "\t\t_guard_elapsed += delta\n"
                "\t\tif _guard_elapsed >= 0.5:\n"
                "\t\t\t_guard_elapsed = 0.0\n"
                "\t\t\t_reapply_all()\n"
                "\telse:\n"
                "\t\t_locale_check_elapsed += delta\n"
                "\t\tif _locale_check_elapsed >= 2.0:\n"
                "\t\t\t_locale_check_elapsed = 0.0\n"
                '\t\t\tif TranslationServer.get_locale() != "ar":\n'
                "\t\t\t\t_reapply_all()\n\n"
                "func _on_node_added(node: Node) -> void:\n"
                "\t_apply_node(node)\n"
                "\tif node is Control and _pending_nodes.size() < 512:\n"
                "\t\t_pending_nodes.append(node)\n\n"
                "func _apply_tree(root: Node) -> void:\n"
                "\tif root == null or not is_instance_valid(root):\n"
                "\t\treturn\n"
                "\t_apply_node(root)\n"
                "\tfor ch in root.get_children():\n"
                "\t\t_apply_tree(ch)\n\n"
                "func _has_arabic_text(s: String) -> bool:\n"
                "\tfor i in range(s.length()):\n"
                "\t\tvar c: int = s.unicode_at(i)\n"
                "\t\tif (c >= 0x0600 and c <= 0x06FF) or (c >= 0xFE70 and c <= 0xFEFF):\n"
                "\t\t\treturn true\n"
                "\treturn false\n\n"
                "func _fit_fixed_button(btn: Button) -> void:\n"
                "\tif btn == null or not is_instance_valid(btn) or (btn.get_parent() is Container):\n"
                "\t\treturn\n"
                "\tif btn.text == \"\" or not _has_arabic_text(btn.text):\n"
                "\t\treturn\n"
                "\tvar fnt: Font = btn.get_theme_font(\"font\")\n"
                "\tif fnt == null:\n"
                "\t\treturn\n"
                "\tvar fs: int = btn.get_theme_font_size(\"font_size\")\n"
                "\tif fs <= 0:\n"
                "\t\tfs = 16\n"
                "\tvar text_w: float = fnt.get_string_size(btn.text, HORIZONTAL_ALIGNMENT_LEFT, -1, fs).x\n"
                "\tvar pad: float = 20.0\n"
                "\tvar needed_w: float = text_w + pad\n"
                "\tvar cur_w: float = btn.size.x\n"
                "\tif cur_w <= 1.0 or needed_w <= cur_w:\n"
                "\t\treturn\n"
                "\tvar par = btn.get_parent()\n"
                "\tvar par_w: float = 0.0\n"
                "\tif par is Control:\n"
                "\t\tpar_w = par.size.x\n"
                "\telif btn.get_viewport() != null:\n"
                "\t\tpar_w = float(btn.get_viewport().get_visible_rect().size.x)\n"
                "\tvar extra: float = needed_w - cur_w\n"
                "\tif par_w > 0.0 and (btn.position.x + cur_w * 0.5) > par_w * 0.6:\n"
                "\t\tvar shift: float = min(extra, max(0.0, btn.position.x - 10.0))\n"
                "\t\tif shift > 0.5:\n"
                "\t\t\tbtn.offset_left -= shift\n"
                "\t\t\tcur_w += shift\n"
                "\telif par_w > 0.0 and (btn.position.x + cur_w * 0.5) < par_w * 0.4:\n"
                "\t\tvar grow: float = min(extra, max(0.0, par_w - 10.0 - (btn.position.x + cur_w)))\n"
                "\t\tif grow > 0.5:\n"
                "\t\t\tbtn.offset_right += grow\n"
                "\t\t\tcur_w += grow\n"
                "\tif needed_w > cur_w and fs > 10:\n"
                "\t\tvar target_fs: int = maxi(10, int(floor(float(fs) * max(1.0, cur_w - 8.0) / max(1.0, text_w))))\n"
                "\t\tif target_fs < fs:\n"
                "\t\t\tbtn.add_theme_font_size_override(\"font_size\", target_fs)\n\n"
                "func _apply_node(node: Node) -> void:\n"
                "\tif node == null or not is_instance_valid(node):\n"
                "\t\treturn\n"
                "\tif node is Control:\n"
                "\t\tif (not (node.get_parent() is Control) or node.layout_direction == Control.LAYOUT_DIRECTION_LOCALE) and node.layout_direction != Control.LAYOUT_DIRECTION_LTR:\n"
                "\t\t\tnode.layout_direction = Control.LAYOUT_DIRECTION_LTR\n"
                "\t\tif _ar_font != null:\n"
                "\t\t\tif node.theme != null:\n"
                "\t\t\t\t_patch_theme_fonts(node.theme)\n"
                "\t\t\tif node is Label and node.label_settings != null and node.label_settings.font != null:\n"
                "\t\t\t\t_ensure_font_arabic(node.label_settings.font)\n"
                "\t\t\tfor slot in _FONT_SLOTS:\n"
                "\t\t\t\tif node.has_theme_font_override(slot) or node.has_theme_font(slot):\n"
                "\t\t\t\t\tvar cur_f = node.get_theme_font(slot)\n"
                "\t\t\t\t\tif cur_f is Font:\n"
                "\t\t\t\t\t\t_ensure_font_arabic(cur_f)\n"
                "\t\t\t\t\telif node.has_theme_font_override(slot):\n"
                "\t\t\t\t\t\tnode.add_theme_font_override(slot, _ar_font)\n"
                "\t\tvar _is_editable: bool = (node is LineEdit or node is TextEdit)\n"
                "\t\tvar _is_display_ctrl: bool = (node is Label or node is Button or node is RichTextLabel or node is LinkButton)\n"
                "\t\tvar _auto_tr: bool = true\n"
                '\t\tif node.has_method("can_auto_translate"):\n'
                "\t\t\t_auto_tr = node.can_auto_translate()\n"
                '\t\telif "auto_translate_mode" in node:\n'
                '\t\t\t_auto_tr = int(node.get("auto_translate_mode")) != 2\n'
                '\t\telif "auto_translate" in node:\n'
                '\t\t\t_auto_tr = bool(node.get("auto_translate"))\n'
                '\t\tif not _is_editable and _auto_tr and _is_display_ctrl and "text" in node:\n'
                '\t\t\tvar _cur_t = node.get("text")\n'
                '\t\t\tif _cur_t is String and _cur_t != "":\n'
                "\t\t\t\tvar _xlated: String = TranslationServer.translate(_cur_t)\n"
                '\t\t\t\tif _xlated != "" and _xlated != _cur_t:\n'
                '\t\t\t\t\tnode.set("text", _xlated)\n'
                '\t\t\t\t\t_cur_t = _xlated\n'
                '\t\t\t\tif _has_arabic_text(_cur_t) and "text_direction" in node:\n'
                '\t\t\t\t\tvar _td: int = int(node.get("text_direction"))\n'
                "\t\t\t\t\tif _td != Control.TEXT_DIRECTION_AUTO and _td != Control.TEXT_DIRECTION_RTL:\n"
                '\t\t\t\t\t\tnode.set("text_direction", Control.TEXT_DIRECTION_AUTO)\n'
                "\t\tif node is Button:\n"
                "\t\t\t_fit_fixed_button(node)\n"
            )

        _write_text_atomic_tracked(game_dir, gd_path, gd_code)
        return f"res://{ARABIC_DIR_NAME}/{ARABIC_AUTOLOAD_GD}"

    def _upsert_override_cfg(
        self,
        engine: EngineInfo,
        font_res_path: Optional[str],
        translation_res_paths: List[str],
        update_locale: bool = True,
        theme_res_path: Optional[str] = None,
        autoload_res_path: Optional[str] = None,
    ) -> str:
        """إنشاء أو تحديث override.cfg بالصيغة الصحيحة لـ Godot 3 ([locale]) و Godot 4 ([internationalization])."""
        game_dir = os.path.abspath(engine.game_dir)
        cfg_path = os.path.join(game_dir, OVERRIDE_FILENAME)
        BackupManager.track_target_before_write(game_dir, cfg_path)
        existing_text = ""
        if os.path.exists(cfg_path):
            with open(cfg_path, "r", encoding="utf-8-sig", errors="replace") as f:
                existing_text = f.read()

        section_order, sections = _parse_cfg_sections(existing_text)
        is_g3 = _is_godot3(engine)

        if update_locale:
            if is_g3:
                _set_cfg_key(section_order, sections, "locale", "test", '"ar"')
                _set_cfg_key(section_order, sections, "locale", "fallback", '"en"')
                if translation_res_paths:
                    _set_cfg_key(
                        section_order,
                        sections,
                        "locale",
                        "translations",
                        _format_godot_string_array(translation_res_paths, True),
                    )
            else:
                _set_cfg_key(section_order, sections, "internationalization", "locale/test", '"ar"')
                _set_cfg_key(section_order, sections, "internationalization", "locale/fallback", '"en"')
                if translation_res_paths:
                    _set_cfg_key(
                        section_order,
                        sections,
                        "internationalization",
                        "locale/translations",
                        _format_godot_string_array(translation_res_paths, False),
                    )

        if font_res_path:
            _set_cfg_key(
                section_order,
                sections,
                "gui",
                "theme/custom_font",
                f'"{font_res_path}"',
            )
        if theme_res_path:
            _set_cfg_key(
                section_order,
                sections,
                "gui",
                "theme/custom",
                f'"{theme_res_path}"',
            )
        elif "gui" in sections:
            sections["gui"] = [
                (k, v)
                for k, v in sections["gui"]
                if not (k == "theme/custom" and ARABIC_THEME_TRES in v)
            ]
        if autoload_res_path:
            _set_cfg_key(
                section_order,
                sections,
                "autoload",
                "ArabicL10n",
                f'"*{autoload_res_path}"',
            )

        serialized = _serialize_cfg(section_order, sections)
        atomic_write_text(cfg_path, serialized, encoding="utf-8", newline="\n")
        return cfg_path

    def _build_supplementary_pck(
        self,
        engine: EngineInfo,
        src_font_path: Optional[str] = None,
        pck_font_paths: Optional[List[str]] = None,
    ) -> Optional[str]:
        """بناء حزمة .pck تكميلية (arabic_patch.pck) تحتوي الترجمات والسكربتات والخطوط بمساراتها الأصلية."""
        game_dir = os.path.abspath(engine.game_dir)
        pck_files, exe_files, _ = find_godot_containers(game_dir)
        base_pck = None
        for p in pck_files + exe_files:
            base_pck = parse_pck_header_and_entries(p)
            if base_pck is not None:
                break
        if base_pck is None:
            return None

        l10n_dir = os.path.join(game_dir, ARABIC_DIR_NAME)
        if not os.path.isdir(l10n_dir):
            return None

        packed_files: Dict[str, bytes] = {}
        for root, dirs, files in os.walk(l10n_dir):
            dirs[:] = [d for d in sorted(dirs) if d.lower() != PCK_OVERRIDES_DIR]
            for fname in sorted(files):
                if fname.lower() == PATCH_PCK_NAME:
                    continue
                full = os.path.join(root, fname)
                rel = os.path.relpath(full, game_dir).replace(os.sep, "/")
                with open(full, "rb") as f:
                    packed_files[f"res://{rel}"] = f.read()

        overrides_dir = os.path.join(l10n_dir, PCK_OVERRIDES_DIR)
        if os.path.isdir(overrides_dir):
            for root, _, files in os.walk(overrides_dir):
                for fname in sorted(files):
                    full = os.path.join(root, fname)
                    rel = os.path.relpath(full, overrides_dir).replace(os.sep, "/")
                    with open(full, "rb") as f:
                        packed_files[f"res://{rel}"] = f.read()

        if pck_font_paths and src_font_path and os.path.isfile(src_font_path):
            with open(src_font_path, "rb") as f:
                font_bytes = f.read()
            for fp in pck_font_paths:
                norm_fp = fp.replace("\\", "/")
                if not norm_fp.startswith("res://"):
                    norm_fp = "res://" + norm_fp.lstrip("/")
                packed_files[norm_fp] = font_bytes

        if not packed_files:
            return None

        patch_pck_path = os.path.join(l10n_dir, PATCH_PCK_NAME)
        BackupManager.track_target_before_write(game_dir, patch_pck_path)

        blob = build_godot_pck_blob(
            packed_files,
            pack_format_version=base_pck.pack_format_version,
            godot_version=(base_pck.godot_major, base_pck.godot_minor, base_pck.godot_patch),
        )
        atomic_write_bytes(patch_pck_path, blob)
        return patch_pck_path

    def inject(
        self,
        engine: EngineInfo,
        skip_runtime_font: bool = False,
        custom_font_path: Optional[str] = None,
    ) -> InjectionResult:
        """حقن الخط العربي وإعدادات override.cfg و arabic_patch.pck لمحرك Godot 3 / Godot 4."""
        translation_res_paths = _collect_translation_res_paths(engine)
        has_custom_theme, custom_theme_res_path, orig_theme_text = _find_custom_theme_source(engine)
        pck_font_paths, pck_dyn_fonts, has_game_autoloads = _collect_pck_font_and_autoload_info(engine)

        if skip_runtime_font:
            autoload_res_path = self._deploy_runtime_autoload(
                engine,
                font_res_path=None,
                raw_font_res_path=None,
                custom_theme_res_path=None,
                pck_font_paths=[],
                pck_dynamic_font_tres_paths=[],
                has_game_autoloads=has_game_autoloads,
                translation_res_paths=translation_res_paths,
            )
            if not translation_res_paths and not autoload_res_path:
                return InjectionResult(
                    success=True,
                    method="skipped",
                    message="تم تخطي حقن الخط العربي بناءً على طلب المستخدم.",
                )
            cfg_path = self._upsert_override_cfg(
                engine,
                font_res_path=None,
                translation_res_paths=translation_res_paths,
                update_locale=True,
                autoload_res_path=autoload_res_path,
            )
            output_files = [cfg_path]
            if autoload_res_path:
                output_files.append(
                    os.path.join(os.path.abspath(engine.game_dir), ARABIC_DIR_NAME, ARABIC_AUTOLOAD_GD)
                )
            patch_pck = self._build_supplementary_pck(engine)
            if patch_pck:
                output_files.append(patch_pck)
            return InjectionResult(
                success=True,
                method="godot_override_locale_only",
                output_files=output_files,
                message="تم تحديث override.cfg بمسارات الترجمة مع تخطي حقن الخط.",
            )

        create_theme_override = bool(
            has_custom_theme
            and (
                orig_theme_text is not None
                or (custom_theme_res_path or "").lower().endswith(".tres")
            )
        )
        if custom_theme_res_path and not create_theme_override and custom_theme_res_path not in pck_dyn_fonts:
            pck_dyn_fonts.append(custom_theme_res_path)

        dst_font, font_res_path, theme_res_path, font_files = self.deploy_arabic_font(
            engine,
            custom_font_path=custom_font_path,
            create_theme_override=create_theme_override,
            orig_theme_text=orig_theme_text,
        )
        if not dst_font or not font_res_path:
            return InjectionResult(
                success=False,
                method="font_not_found",
                message="تعذر العثور على ملف الخط العربي (IBMPlexSansArabic-Regular.ttf).",
            )

        raw_font_res_path = f"res://{ARABIC_DIR_NAME}/{os.path.basename(dst_font)}"
        autoload_res_path = self._deploy_runtime_autoload(
            engine,
            font_res_path=font_res_path,
            raw_font_res_path=raw_font_res_path,
            custom_theme_res_path=custom_theme_res_path,
            pck_font_paths=pck_font_paths,
            pck_dynamic_font_tres_paths=pck_dyn_fonts,
            has_game_autoloads=has_game_autoloads,
            translation_res_paths=translation_res_paths,
        )
        cfg_path = self._upsert_override_cfg(
            engine,
            font_res_path=font_res_path,
            translation_res_paths=translation_res_paths,
            update_locale=True,
            theme_res_path=theme_res_path,
            autoload_res_path=autoload_res_path,
        )
        output_files = list(font_files) + [cfg_path]
        if autoload_res_path:
            output_files.append(
                os.path.join(os.path.abspath(engine.game_dir), ARABIC_DIR_NAME, ARABIC_AUTOLOAD_GD)
            )
        patch_pck = self._build_supplementary_pck(
            engine,
            src_font_path=dst_font,
            pck_font_paths=pck_font_paths,
        )
        if patch_pck:
            output_files.append(patch_pck)

        return InjectionResult(
            success=True,
            method="godot_override_cfg",
            output_files=output_files,
            message=(
                f"تم نشر الخط العربي ({os.path.basename(dst_font)}) وتحديث override.cfg "
                f"({engine.engine_name}) بنجاح."
            ),
        )

    def update_arabic_font(
        self,
        engine: EngineInfo,
        custom_font_path: Optional[str] = None,
    ) -> InjectionResult:
        """إضافة أو تحديث الخط العربي الافتراضي في override.cfg و arabic_patch.pck دون مساس بالنصوص."""
        has_custom_theme, custom_theme_res_path, orig_theme_text = _find_custom_theme_source(engine)
        pck_font_paths, pck_dyn_fonts, has_game_autoloads = _collect_pck_font_and_autoload_info(engine)
        create_theme_override = bool(
            has_custom_theme
            and (
                orig_theme_text is not None
                or (custom_theme_res_path or "").lower().endswith(".tres")
            )
        )
        if custom_theme_res_path and not create_theme_override and custom_theme_res_path not in pck_dyn_fonts:
            pck_dyn_fonts.append(custom_theme_res_path)

        dst_font, font_res_path, theme_res_path, font_files = self.deploy_arabic_font(
            engine,
            custom_font_path=custom_font_path,
            create_theme_override=create_theme_override,
            orig_theme_text=orig_theme_text,
        )
        if not dst_font or not font_res_path:
            return InjectionResult(
                success=False,
                method="font_not_found",
                message="تعذر العثور على ملف الخط العربي (IBMPlexSansArabic-Regular.ttf).",
            )

        raw_font_res_path = f"res://{ARABIC_DIR_NAME}/{os.path.basename(dst_font)}"
        translation_res_paths = _collect_translation_res_paths(engine)
        autoload_res_path = self._deploy_runtime_autoload(
            engine,
            font_res_path=font_res_path,
            raw_font_res_path=raw_font_res_path,
            custom_theme_res_path=custom_theme_res_path,
            pck_font_paths=pck_font_paths,
            pck_dynamic_font_tres_paths=pck_dyn_fonts,
            has_game_autoloads=has_game_autoloads,
            translation_res_paths=translation_res_paths,
        )

        cfg_path = os.path.join(os.path.abspath(engine.game_dir), OVERRIDE_FILENAME)
        cfg_exists = os.path.isfile(cfg_path)
        cfg_path = self._upsert_override_cfg(
            engine,
            font_res_path=font_res_path,
            translation_res_paths=translation_res_paths,
            update_locale=not cfg_exists,
            theme_res_path=theme_res_path,
            autoload_res_path=autoload_res_path,
        )
        output_files = list(font_files) + [cfg_path]
        if autoload_res_path:
            output_files.append(
                os.path.join(os.path.abspath(engine.game_dir), ARABIC_DIR_NAME, ARABIC_AUTOLOAD_GD)
            )
        patch_pck = self._build_supplementary_pck(
            engine,
            src_font_path=dst_font,
            pck_font_paths=pck_font_paths,
        )
        if patch_pck:
            output_files.append(patch_pck)

        return InjectionResult(
            success=True,
            method="godot_override_cfg",
            output_files=output_files,
            message=(
                f"تم تحديث الخط العربي ({os.path.basename(dst_font)}) في override.cfg بنجاح."
            ),
        )
