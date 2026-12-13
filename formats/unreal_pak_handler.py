# -*- coding: utf-8 -*-
"""معالج موارد الترجمة (.locres و DataTables/Text) المستخرجة من حزم Unreal Engine (.pak) دون تعديل الأصل."""

import json
import os
import shutil
import tempfile
from typing import Dict, List, Optional, Set, Tuple

from core.backup import BackupManager, atomic_write_bytes, atomic_write_text
from engines.unreal.aes_finder import get_cached_container_aes_key, get_registered_game_aes_key
from engines.unreal.detector import (
    find_unreal_layout,
    resolve_pak_project_prefix,
    resolve_unreal_game_root,
)
from engines.unreal.exe_loctext_extractor import extract_unreal_exe_loctext
from engines.unreal.iostore_parser import extract_iostore_entry_by_path
from engines.unreal.pak_parser import (
    extract_pak_entry_by_path,
    normalize_mod_pak_version,
    pak_patch_priority,
    read_pak_footer_version,
)
from engines.unreal.uasset_datatable import (
    ParsedDataTableAsset,
    extract_unreal_datatable_strings,
    patch_datatable_uasset_pair,
)
from engines.unreal.uasset_ftext_extractor import (
    extract_unreal_uasset_ftexts,
    strip_package_namespace,
)
from formats.base import FormatHandler, ParsedDocument, PathTuple
from formats.csv_handler import CsvFormatHandler
from formats.ini_handler import IniFormatHandler
from formats.json_handler import JsonFormatHandler
from formats.locres_handler import (
    VERSION_COMPACT,
    VERSION_LEGACY,
    LocresData,
    LocresKeyEntry,
    LocresNamespace,
    detect_exe_locres_capabilities,
    locres_to_entries,
    parse_locres_bytes,
    serialize_locres_bytes,
    unreal_str_crc32,
    unreal_text_key_hash,
)
from formats.po_handler import PoFormatHandler
from formats.yaml_handler import YamlFormatHandler


STAGING_DIR_NAME = "unreal_staging"
STAGING_MANIFEST_NAME = "staging_manifest.json"


def _split_virtual_pak_path(virtual_path: str) -> Tuple[str, str]:
    if "::" not in virtual_path:
        raise ValueError(f"مسار مورد Unreal غير صالح (ينقصه ::): {virtual_path}")
    pak_path, internal_path = virtual_path.split("::", 1)
    return os.path.abspath(pak_path), internal_path.replace("\\", "/").lstrip("/")


def get_unreal_staging_dir(game_dir: str) -> str:
    return os.path.join(BackupManager.get_state_dir(game_dir), STAGING_DIR_NAME)


def clear_unreal_staging(game_dir: str) -> None:
    """حذف ملفات التحضير المؤقتة السابقة لـ Unreal لمنع تسرب ملفات قديمة إلى ~mods/*.pak."""
    staging_dir = get_unreal_staging_dir(game_dir)
    if os.path.isdir(staging_dir):
        shutil.rmtree(staging_dir, ignore_errors=True)


def load_staging_manifest(game_dir: str) -> Dict:
    manifest_path = os.path.join(get_unreal_staging_dir(game_dir), STAGING_MANIFEST_NAME)
    if not os.path.isfile(manifest_path):
        return {"entries": {}}
    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("entries"), dict):
            return data
    except Exception:
        pass
    return {"entries": {}}


def _sanitize_unreal_rel_path(rel_path: str) -> str:
    """تطهير المسار الداخلي لـ Unreal وإزالة حروف الأقراص ومقاطع اجتياز المسار."""
    _drv, no_drv = os.path.splitdrive(str(rel_path or ""))
    clean_parts = [
        seg
        for seg in no_drv.replace("\\", "/").split("/")
        if seg and seg not in (".", "..") and ":" not in seg
    ]
    if not clean_parts:
        raise ValueError(f"مسار مورد Unreal غير صالح أو فارغ: {rel_path}")
    return "/".join(clean_parts)


def _resolve_safe_under(base_dir: str, rel_path: str) -> str:
    """تطهير المسار الداخلي وضمان بقائه داخل المجلد المحدد لمنع اجتياز المسار أو الكتابة خارجه."""
    abs_base = os.path.abspath(base_dir)
    clean_rel = _sanitize_unreal_rel_path(rel_path)
    candidate = os.path.abspath(os.path.join(abs_base, *clean_rel.split("/")))
    if os.path.commonpath([abs_base, candidate]) != abs_base:
        raise ValueError(f"رفض كتابة مسار يتجاوز المنطقة المعزولة: {rel_path}")
    return candidate


def save_staging_manifest(game_dir: str, manifest: Dict) -> None:
    staging_dir = get_unreal_staging_dir(game_dir)
    os.makedirs(staging_dir, exist_ok=True)
    manifest_path = os.path.join(staging_dir, STAGING_MANIFEST_NAME)
    atomic_write_text(
        manifest_path,
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
        tmp_suffix=".tmp",
    )


def _resolve_localization_prefix(game_dir: str, proj_name: str) -> str:
    """تحديد بادئة مجلد Localization داخل حزمة التعديل بما يتوافق مع جذر اللعبة الفعلي."""
    prefix = resolve_pak_project_prefix(game_dir, proj_name)
    return f"{prefix}Content/Localization"


def _apply_locres_replacements(
    locres: LocresData,
    replacements: Dict[PathTuple, str],
) -> LocresData:
    """بناء نسخة LocresData جديدة مع تطبيق خريطة الاستبدالات المترجمة."""
    out_namespaces: List[LocresNamespace] = []
    for ns_idx, ns in enumerate(locres.namespaces):
        out_entries: List[LocresKeyEntry] = []
        for key_idx, entry in enumerate(ns.entries):
            final_text = replacements.get((ns_idx, key_idx), entry.text)
            out_entries.append(
                LocresKeyEntry(
                    key=entry.key,
                    text=final_text,
                    source_hash=entry.source_hash,
                    key_hash=entry.key_hash,
                    string_index=entry.string_index,
                )
            )
        out_namespaces.append(
            LocresNamespace(
                name=ns.name,
                name_hash=ns.name_hash,
                entries=out_entries,
                empty_as_null=ns.empty_as_null,
            )
        )
    return LocresData(version=locres.version, namespaces=out_namespaces)


def _merge_locres_data(base_locres: LocresData, incoming_locres: LocresData) -> LocresData:
    """دمج ملفَي LocresData في ملف واحد مع حساب هاشات CityHash64 لإصدار v3 أو StrCrc32 لإصدار v2."""
    merged_ver = max(base_locres.version, incoming_locres.version)
    ns_map: Dict[str, LocresNamespace] = {}
    ns_list: List[LocresNamespace] = []
    seen_pairs: Set[Tuple[str, str]] = set()

    def _get_or_add_ns(ns_obj: LocresNamespace, src_ver: int) -> LocresNamespace:
        target = ns_map.get(ns_obj.name)
        if target is None:
            if not ns_obj.name:
                n_hash = 0
            elif src_ver == merged_ver and ns_obj.name_hash:
                n_hash = ns_obj.name_hash
            else:
                n_hash = unreal_text_key_hash(ns_obj.name, merged_ver)
            target = LocresNamespace(
                name=ns_obj.name,
                name_hash=n_hash,
                empty_as_null=ns_obj.empty_as_null,
            )
            ns_map[ns_obj.name] = target
            ns_list.append(target)
        return target

    for src in (base_locres, incoming_locres):
        for ns in src.namespaces:
            dst_ns = _get_or_add_ns(ns, src.version)
            for entry in ns.entries:
                pair = (ns.name, entry.key)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                if not entry.key:
                    k_hash = 0
                elif src.version == merged_ver and entry.key_hash:
                    k_hash = entry.key_hash
                else:
                    k_hash = unreal_text_key_hash(entry.key, merged_ver)
                dst_ns.entries.append(
                    LocresKeyEntry(
                        key=entry.key,
                        text=entry.text,
                        source_hash=entry.source_hash,
                        key_hash=k_hash,
                        string_index=entry.string_index,
                    )
                )

    return LocresData(version=merged_ver, namespaces=ns_list)


def _detect_game_mod_pak_version(game_dir: str) -> Optional[int]:
    """اكتشاف رقم إصدار حزمة ~mods المتوافق مع حزم اللعبة الأصلية."""
    layout = find_unreal_layout(game_dir)
    for p in sorted(layout.pak_files, key=pak_patch_priority, reverse=True)[:3]:
        pver = read_pak_footer_version(p)
        if pver is not None:
            return normalize_mod_pak_version(pver)
    return None


def _detect_game_locres_version(
    game_dir: str,
    exe_path: Optional[str] = None,
    layout=None,
) -> int:
    """تحديد إصدار .locres المناسب لثنائي اللعبة (Legacy v0 لـ UE 4.0–4.13 أو Compact v1 للأحدث)."""
    eff_exe = exe_path or (
        layout.exe_path if layout is not None else find_unreal_layout(game_dir).exe_path
    )
    max_ver, _ = detect_exe_locres_capabilities(eff_exe)
    if max_ver == VERSION_LEGACY:
        return VERSION_LEGACY
    return VERSION_COMPACT


def _stage_locres_with_merge(
    game_dir: str,
    internal_path: str,
    out_locres: LocresData,
    pak_version: Optional[int],
    source_pak: str,
) -> None:
    """تجهيز ملف .locres في منطقة staging مع دمجه مع أي .locres مُجهز مسبقاً بنفس المسار."""
    norm_internal = _sanitize_unreal_rel_path(internal_path)
    norm_low = norm_internal.lower()
    manifest = load_staging_manifest(game_dir)
    entries = manifest["entries"]
    staging_dir = get_unreal_staging_dir(game_dir)

    matched_key = None
    existing_meta = None
    for k, meta in entries.items():
        if isinstance(k, str):
            try:
                if _sanitize_unreal_rel_path(k).lower() == norm_low:
                    matched_key = k
                    existing_meta = meta
                    break
            except ValueError:
                continue

    canonical_key = _sanitize_unreal_rel_path(matched_key) if matched_key else norm_internal
    staged_files_root = os.path.join(staging_dir, "files")
    staged_file = _resolve_safe_under(staged_files_root, canonical_key)

    existing_path = (
        existing_meta.get("staged_path") if isinstance(existing_meta, dict) else None
    )
    if not (existing_path and os.path.isfile(existing_path)) and os.path.isfile(staged_file):
        existing_path = staged_file

    final_locres = out_locres
    if existing_path and os.path.isfile(existing_path):
        try:
            with open(existing_path, "rb") as ef:
                existing_locres = parse_locres_bytes(ef.read())
            final_locres = _merge_locres_data(existing_locres, out_locres)
        except Exception as exc:
            raise RuntimeError(
                f"تعذر دمج ملف .locres المُجهز مسبقاً '{canonical_key}': {exc}"
            ) from exc

    updated_bytes = serialize_locres_bytes(final_locres)
    parse_locres_bytes(updated_bytes)

    atomic_write_bytes(staged_file, updated_bytes)

    prev_ver = (
        int(existing_meta.get("pak_version"))
        if isinstance(existing_meta, dict)
        and isinstance(existing_meta.get("pak_version"), int)
        and int(existing_meta.get("pak_version")) > 0
        else 0
    )
    incoming_ver = int(pak_version) if isinstance(pak_version, int) and pak_version > 0 else 0
    if prev_ver > 0 and incoming_ver > 0:
        merged_pak_ver = min(prev_ver, incoming_ver)
    elif prev_ver > 0:
        merged_pak_ver = prev_ver
    elif incoming_ver > 0:
        merged_pak_ver = incoming_ver
    else:
        merged_pak_ver = _detect_game_mod_pak_version(game_dir) or 8

    entries[canonical_key] = {
        "staged_path": staged_file,
        "mount_point": "../../../",
        "pak_version": merged_pak_ver,
        "source_pak": source_pak,
    }
    save_staging_manifest(game_dir, manifest)


def _get_inner_text_handler(ext: str) -> Tuple[str, FormatHandler]:
    low = ext.lower()
    if low in (".csv", ".tsv"):
        return "csv", CsvFormatHandler()
    if low == ".json":
        return "json", JsonFormatHandler()
    if low in (".po", ".pot"):
        return "po", PoFormatHandler()
    if low in (".ini", ".txt"):
        return "ini", IniFormatHandler()
    if low in (".yaml", ".yml"):
        return "yaml", YamlFormatHandler()
    raise ValueError(f"امتداد غير مدعوم داخل حزمة Unreal: {ext}")


class UnrealPakFormatHandler(FormatHandler):
    """يقرأ .locres أو ملفات النصوص من داخل .pak ويجهز النسخة المعرّبة للتعبئة داخل ~mods/*.pak."""

    format_names = ("unreal_pak",)

    def load(self, file_path: str) -> ParsedDocument:
        pak_path, internal_path = _split_virtual_pak_path(file_path)
        aes_key = (
            get_cached_container_aes_key(pak_path)
            or get_registered_game_aes_key(resolve_unreal_game_root(pak_path))
        )
        if pak_path.lower().endswith(".utoc"):
            io_extracted = extract_iostore_entry_by_path(pak_path, internal_path, aes_key=aes_key)
            if io_extracted is None:
                raise FileNotFoundError(
                    f"تعذر استخراج '{internal_path}' من حاوية IoStore: {pak_path}"
                )
            io_cont, io_entry, raw_bytes = io_extracted
            entry_path = io_entry.path
            mount_point = io_cont.mount_point
            pak_version = 8
        else:
            extracted = extract_pak_entry_by_path(pak_path, internal_path, aes_key=aes_key)
            if extracted is None:
                raise FileNotFoundError(
                    f"تعذر استخراج '{internal_path}' من حزمة Unreal: {pak_path}"
                )
            pak_info, entry, raw_bytes = extracted
            entry_path = entry.path
            mount_point = pak_info.mount_point
            pak_version = pak_info.version
        ext = os.path.splitext(entry_path.lower())[1]

        if ext == ".locres":
            locres = parse_locres_bytes(raw_bytes)
            return ParsedDocument(
                format_name="unreal_pak",
                raw_data={
                    "inner_mode": "locres",
                    "pak_path": pak_path,
                    "internal_path": entry_path,
                    "mount_point": mount_point,
                    "pak_version": pak_version,
                    "locres": locres,
                },
                entries=locres_to_entries(locres),
            )

        inner_mode, inner_handler = _get_inner_text_handler(ext)
        with tempfile.NamedTemporaryFile("wb", suffix=ext or ".txt", delete=False) as tf:
            tf.write(raw_bytes)
            tmp_src = tf.name
        try:
            inner_doc = inner_handler.load(tmp_src)
        finally:
            try:
                os.remove(tmp_src)
            except OSError:
                pass

        return ParsedDocument(
            format_name="unreal_pak",
            raw_data={
                "inner_mode": inner_mode,
                "inner_ext": ext,
                "inner_doc": inner_doc,
                "pak_path": pak_path,
                "internal_path": entry_path,
                "mount_point": mount_point,
                "pak_version": pak_version,
            },
            entries=inner_doc.entries,
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        raw = doc.raw_data
        pak_path = raw["pak_path"]
        internal_path = _sanitize_unreal_rel_path(raw["internal_path"])
        game_dir = doc.game_dir or resolve_unreal_game_root(pak_path)
        inner_mode = raw.get("inner_mode", "locres")
        if inner_mode == "locres":
            locres: LocresData = raw["locres"]
            out_locres = _apply_locres_replacements(locres, replacements)
            _stage_locres_with_merge(
                game_dir=game_dir,
                internal_path=internal_path,
                out_locres=out_locres,
                pak_version=raw.get("pak_version"),
                source_pak=pak_path,
            )
            return

        staging_dir = get_unreal_staging_dir(game_dir)
        staged_file = _resolve_safe_under(os.path.join(staging_dir, "files"), internal_path)
        os.makedirs(os.path.dirname(staged_file), exist_ok=True)
        ext = raw.get("inner_ext") or os.path.splitext(internal_path)[1]
        _, inner_handler = _get_inner_text_handler(ext)
        inner_handler.save(staged_file, raw["inner_doc"], replacements)

        manifest = load_staging_manifest(game_dir)
        manifest["entries"][internal_path] = {
            "staged_path": staged_file,
            "mount_point": "../../../",
            "pak_version": raw.get("pak_version") or _detect_game_mod_pak_version(game_dir) or 8,
            "source_pak": pak_path,
        }
        save_staging_manifest(game_dir, manifest)


def _split_virtual_exe_loctext_path(virtual_path: str) -> Tuple[str, str]:
    if "::" not in virtual_path:
        raise ValueError(f"مسار LOCTEXT غير صالح (ينقصه ::): {virtual_path}")
    exe_path, marker = virtual_path.split("::", 1)
    marker_clean = marker.replace("\\", "/").strip("/")
    proj_name = "Game"
    if marker_clean.upper().startswith("LOCTEXT/"):
        proj_name = marker_clean[len("LOCTEXT/") :].strip("/") or "Game"
    return os.path.abspath(exe_path), proj_name


class UnrealExeLocTextFormatHandler(FormatHandler):
    """يقرأ نصوص C++ LOCTEXT/NSLOCTEXT من EXE ويجهز ملف .locres قياسياً دون تعديل EXE."""

    format_names = ("unreal_exe_loctext",)

    def load(self, file_path: str) -> ParsedDocument:
        exe_path, proj_name = _split_virtual_exe_loctext_path(file_path)
        res = extract_unreal_exe_loctext(exe_path, project_name=proj_name)
        if not res.entries:
            detail = "; ".join(res.warnings) if res.warnings else "لم يُعثر على نصوص LOCTEXT."
            raise ValueError(f"تعذر استخراج نصوص LOCTEXT من '{exe_path}': {detail}")

        ns_map: Dict[str, LocresNamespace] = {}
        ns_list: List[LocresNamespace] = []
        for idx, entry in enumerate(res.entries):
            ns = ns_map.get(entry.namespace)
            if ns is None:
                ns = LocresNamespace(name=entry.namespace)
                ns_map[entry.namespace] = ns
                ns_list.append(ns)
            ns.entries.append(
                LocresKeyEntry(
                    key=entry.key,
                    text=entry.source,
                    source_hash=unreal_str_crc32(entry.source),
                    key_hash=unreal_str_crc32(entry.key),
                    string_index=idx,
                )
            )

        game_dir = resolve_unreal_game_root(exe_path)
        pak_version = _detect_game_mod_pak_version(game_dir)
        if pak_version is None:
            from core.game_locator import resolve_game_root

            loc_res = resolve_game_root(exe_path)
            if loc_res.engine.supported and loc_res.resolved_dir:
                game_dir = loc_res.resolved_dir
                pak_version = _detect_game_mod_pak_version(game_dir)
        locres_ver = _detect_game_locres_version(game_dir, exe_path=exe_path)
        locres = LocresData(version=locres_ver, namespaces=ns_list)
        loc_prefix = _resolve_localization_prefix(game_dir, proj_name)
        internal_path = f"{loc_prefix}/Game/en/Game.locres"

        return ParsedDocument(
            format_name="unreal_exe_loctext",
            raw_data={
                "exe_path": exe_path,
                "proj_name": proj_name,
                "internal_path": internal_path,
                "pak_version": pak_version,
                "locres": locres,
            },
            entries=locres_to_entries(locres),
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        raw = doc.raw_data
        exe_path = raw["exe_path"]
        proj_name = raw.get("proj_name") or "Game"
        game_dir = doc.game_dir or resolve_unreal_game_root(exe_path)
        loc_prefix = _resolve_localization_prefix(game_dir, proj_name)
        internal_path = f"{loc_prefix}/Game/en/Game.locres"

        locres: LocresData = raw["locres"]
        out_locres = _apply_locres_replacements(locres, replacements)
        _stage_locres_with_merge(
            game_dir=game_dir,
            internal_path=internal_path,
            out_locres=out_locres,
            pak_version=raw.get("pak_version") or _detect_game_mod_pak_version(game_dir),
            source_pak=exe_path,
        )


def _split_virtual_uasset_ftext_path(virtual_path: str) -> Tuple[str, str]:
    if "::" not in virtual_path:
        raise ValueError(f"مسار UASSET_FTEXT غير صالح (ينقصه ::): {virtual_path}")
    anchor_path, marker = virtual_path.split("::", 1)
    marker_clean = marker.replace("\\", "/").strip("/")
    proj_name = "Game"
    if marker_clean.upper().startswith("UASSET_FTEXT/"):
        proj_name = marker_clean[len("UASSET_FTEXT/") :].strip("/") or "Game"
    return os.path.abspath(anchor_path), proj_name


class UnrealUassetFTextFormatHandler(FormatHandler):
    """يقرأ نصوص FText من الأصول المطبوخة (.uasset/.uexp) ويجهز ملف .locres قياسياً دون تعديل الأصول."""

    format_names = ("unreal_uasset_ftext",)

    def load(self, file_path: str) -> ParsedDocument:
        anchor_path, proj_name = _split_virtual_uasset_ftext_path(file_path)
        game_dir = anchor_path if os.path.isdir(anchor_path) else resolve_unreal_game_root(anchor_path)
        layout = find_unreal_layout(game_dir)
        aes_key = (
            get_cached_container_aes_key(anchor_path)
            or get_registered_game_aes_key(game_dir)
        )
        res = extract_unreal_uasset_ftexts(
            game_dir,
            pak_files=layout.pak_files,
            aes_key=aes_key,
            exe_path=layout.exe_path,
            utoc_files=layout.utoc_files,
        )
        if not res.entries:
            detail = "; ".join(res.warnings) if res.warnings else "لم يُعثر على نصوص FText مطبوخة."
            raise ValueError(f"تعذر استخراج نصوص الأصول المطبوخة من '{game_dir}': {detail}")

        ns_map: Dict[str, LocresNamespace] = {}
        ns_list: List[LocresNamespace] = []
        text_render_pairs: Set[Tuple[str, str]] = set()
        for idx, entry in enumerate(res.entries):
            ns = ns_map.get(entry.namespace)
            if ns is None:
                ns = LocresNamespace(
                    name=entry.namespace,
                    name_hash=unreal_str_crc32(entry.namespace),
                )
                ns_map[entry.namespace] = ns
                ns_list.append(ns)
            if entry.is_text_render:
                text_render_pairs.add((entry.namespace, entry.key))
            ns.entries.append(
                LocresKeyEntry(
                    key=entry.key,
                    text=entry.source,
                    source_hash=unreal_str_crc32(entry.source),
                    key_hash=unreal_str_crc32(entry.key),
                    string_index=idx,
                )
            )

        text_render_paths = {
            (ns_idx, key_idx)
            for ns_idx, ns in enumerate(ns_list)
            for key_idx, ke in enumerate(ns.entries)
            if (ns.name, ke.key) in text_render_pairs
        }

        locres_ver = _detect_game_locres_version(game_dir, layout=layout)
        locres = LocresData(version=locres_ver, namespaces=ns_list)
        loc_prefix = _resolve_localization_prefix(game_dir, proj_name)
        internal_path = f"{loc_prefix}/Game/en/Game.locres"

        pak_version = _detect_game_mod_pak_version(game_dir)

        return ParsedDocument(
            format_name="unreal_uasset_ftext",
            raw_data={
                "game_dir": game_dir,
                "anchor_path": anchor_path,
                "proj_name": proj_name,
                "loc_prefix": loc_prefix,
                "internal_path": internal_path,
                "pak_version": pak_version,
                "locres": locres,
                "text_render_paths": text_render_paths,
            },
            entries=locres_to_entries(locres),
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        raw = doc.raw_data
        game_dir = doc.game_dir or raw.get("game_dir") or resolve_unreal_game_root(raw["anchor_path"])
        locres: LocresData = raw["locres"]

        out_ns_map: Dict[str, LocresNamespace] = {}
        out_ns_list: List[LocresNamespace] = []
        seen_pairs: Set[Tuple[str, str]] = set()
        alias_candidates: List[Tuple[str, LocresKeyEntry, str]] = []

        def _get_or_create_ns(ns_name: str, empty_as_null: bool = False) -> LocresNamespace:
            ns_obj = out_ns_map.get(ns_name)
            if ns_obj is None:
                ns_obj = LocresNamespace(
                    name=ns_name,
                    name_hash=unreal_str_crc32(ns_name),
                    empty_as_null=empty_as_null,
                )
                out_ns_map[ns_name] = ns_obj
                out_ns_list.append(ns_obj)
            return ns_obj

        for ns_idx, ns in enumerate(locres.namespaces):
            out_ns = _get_or_create_ns(ns.name, empty_as_null=ns.empty_as_null)
            stripped = strip_package_namespace(ns.name)
            for key_idx, entry in enumerate(ns.entries):
                final_text = replacements.get((ns_idx, key_idx), entry.text)
                out_ns.entries.append(
                    LocresKeyEntry(
                        key=entry.key,
                        text=final_text,
                        source_hash=entry.source_hash,
                        key_hash=entry.key_hash,
                    )
                )
                seen_pairs.add((ns.name, entry.key))
                if stripped != ns.name:
                    alias_candidates.append((stripped, entry, final_text))

        # إضافة بدائل بنطاق مجرد من GUID [32-HEX] لدعم UE4.18–UE5 بجانب UE4.16
        for stripped_ns, orig_entry, final_text in alias_candidates:
            pair = (stripped_ns, orig_entry.key)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            alias_ns = _get_or_create_ns(stripped_ns)
            alias_ns.entries.append(
                LocresKeyEntry(
                    key=orig_entry.key,
                    text=final_text,
                    source_hash=orig_entry.source_hash,
                    key_hash=orig_entry.key_hash,
                )
            )

        out_locres = LocresData(version=locres.version, namespaces=out_ns_list)
        proj_name = raw.get("proj_name") or "Game"
        loc_prefix = _resolve_localization_prefix(game_dir, proj_name)
        internal_path = f"{loc_prefix}/Game/en/Game.locres"
        _stage_locres_with_merge(
            game_dir=game_dir,
            internal_path=internal_path,
            out_locres=out_locres,
            pak_version=raw.get("pak_version") or _detect_game_mod_pak_version(game_dir),
            source_pak=raw["anchor_path"],
        )


def _split_virtual_uasset_datatable_path(virtual_path: str) -> Tuple[str, str]:
    if "::" not in virtual_path:
        raise ValueError(f"مسار UASSET_DATATABLE غير صالح (ينقصه ::): {virtual_path}")
    anchor_path, marker = virtual_path.split("::", 1)
    marker_clean = marker.replace("\\", "/").strip("/")
    proj_name = "Game"
    if marker_clean.upper().startswith("UASSET_DATATABLE/"):
        proj_name = marker_clean[len("UASSET_DATATABLE/") :].strip("/") or "Game"
    return os.path.abspath(anchor_path), proj_name


class UnrealUassetDataTableFormatHandler(FormatHandler):
    """يقرأ ويعدّل حقول StrProperty داخل أصول UDataTable ويُجهزها داخل ~mods/*.pak دون لمس الحزم الأصلية."""

    format_names = ("unreal_uasset_datatable",)

    def load(self, file_path: str) -> ParsedDocument:
        anchor_path, proj_name = _split_virtual_uasset_datatable_path(file_path)
        game_dir = anchor_path if os.path.isdir(anchor_path) else resolve_unreal_game_root(anchor_path)
        layout = find_unreal_layout(game_dir)
        aes_key = (
            get_cached_container_aes_key(anchor_path)
            or get_registered_game_aes_key(game_dir)
        )
        res = extract_unreal_datatable_strings(
            game_dir,
            pak_files=layout.pak_files,
            aes_key=aes_key,
            exe_path=layout.exe_path,
            utoc_files=layout.utoc_files,
        )
        if not res.assets:
            detail = "; ".join(res.warnings) if res.warnings else "لم يُعثر على حقول StrProperty قابلة للترجمة داخل UDataTable."
            raise ValueError(f"تعذر استخراج جداول UDataTable من '{game_dir}': {detail}")

        entries: List[Tuple[PathTuple, str, str]] = []
        text_render_paths: Set[PathTuple] = set()
        for asset_idx, asset in enumerate(res.assets):
            asset_stem = os.path.splitext(os.path.basename(asset.uasset_path))[0]
            for field_idx, fld in enumerate(asset.fields):
                flat_key = f"{asset_stem}.{fld.row_name}.{fld.clean_field_name}"
                pt = (asset_idx, field_idx)
                entries.append((pt, flat_key, fld.value))
                if fld.is_text_render:
                    text_render_paths.add(pt)

        return ParsedDocument(
            format_name="unreal_uasset_datatable",
            raw_data={
                "game_dir": game_dir,
                "anchor_path": anchor_path,
                "proj_name": proj_name,
                "assets": res.assets,
                "text_render_paths": text_render_paths,
            },
            entries=entries,
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        raw = doc.raw_data
        game_dir = doc.game_dir or raw.get("game_dir") or resolve_unreal_game_root(raw["anchor_path"])
        assets: List[ParsedDataTableAsset] = raw["assets"]

        by_asset: Dict[int, Dict[int, str]] = {}
        for path_tuple, new_val in replacements.items():
            if len(path_tuple) != 2:
                continue
            asset_idx, field_idx = int(path_tuple[0]), int(path_tuple[1])
            by_asset.setdefault(asset_idx, {})[field_idx] = new_val

        manifest = load_staging_manifest(game_dir)
        staging_dir = get_unreal_staging_dir(game_dir)
        staged_any = False

        for asset_idx, asset in enumerate(assets):
            field_repls = by_asset.get(asset_idx)
            if not field_repls:
                continue
            new_uasset, new_uexp = patch_datatable_uasset_pair(asset, field_repls)
            if new_uasset == asset.uasset_bytes and (
                (not asset.is_split_uexp and new_uexp is None)
                or (asset.is_split_uexp and new_uexp == asset.uexp_bytes)
            ):
                continue

            if asset.source_pak:
                ua_rel = _sanitize_unreal_rel_path(asset.uasset_path)
                staged_files_root = os.path.join(staging_dir, "files")
                ua_staged = _resolve_safe_under(staged_files_root, ua_rel)
                atomic_write_bytes(ua_staged, new_uasset)
                pak_ver = normalize_mod_pak_version(asset.pak_version)
                manifest["entries"][ua_rel] = {
                    "staged_path": ua_staged,
                    "mount_point": "../../../",
                    "pak_version": pak_ver,
                    "source_pak": asset.source_pak,
                }
                if asset.is_split_uexp and asset.uexp_path and new_uexp is not None:
                    ue_rel = _sanitize_unreal_rel_path(asset.uexp_path)
                    ue_staged = _resolve_safe_under(staged_files_root, ue_rel)
                    atomic_write_bytes(ue_staged, new_uexp)
                    manifest["entries"][ue_rel] = {
                        "staged_path": ue_staged,
                        "mount_point": "../../../",
                        "pak_version": pak_ver,
                        "source_pak": asset.source_pak,
                    }
                staged_any = True
            else:
                ua_disk = _resolve_safe_under(game_dir, asset.uasset_path)
                if os.path.isfile(ua_disk):
                    BackupManager.backup_file(game_dir, ua_disk)
                atomic_write_bytes(ua_disk, new_uasset)
                if asset.is_split_uexp and asset.uexp_path and new_uexp is not None:
                    ue_disk = _resolve_safe_under(game_dir, asset.uexp_path)
                    if os.path.isfile(ue_disk):
                        BackupManager.backup_file(game_dir, ue_disk)
                    atomic_write_bytes(ue_disk, new_uexp)

        if staged_any:
            save_staging_manifest(game_dir, manifest)
