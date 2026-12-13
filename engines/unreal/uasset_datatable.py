# -*- coding: utf-8 -*-
"""مستخرج ومعدّل نصوص StrProperty (FString) داخل أصول Unreal Engine UDataTable (.uasset / .uexp)."""

from collections import OrderedDict
from contextlib import ExitStack
from dataclasses import dataclass, field
import hashlib
import os
import re
import struct
import threading
import unicodedata
from typing import Dict, List, Optional, Sequence, Set, Tuple

from engines.unreal.aes_finder import get_registered_game_aes_key
from engines.unreal.detector import find_unreal_layout
from engines.unreal.font_patcher import (
    parse_uasset_property_tag,
    parse_uasset_summary_and_names,
    peek_uasset_total_header_size,
)
from engines.unreal.iostore_parser import (
    IoStoreContainer,
    IoStoreEntry,
    _open_ucas_handles,
    parse_iostore_container,
    read_iostore_entry_bytes,
)
from engines.unreal.pak_parser import (
    UASSET_MAGIC_BYTES,
    PakEntry,
    PakInfo,
    is_oodle_available,
    pak_patch_priority,
    parse_pak_header_and_entries,
    read_pak_entry_bytes,
)
from formats.locres_handler import read_fstring, write_fstring


_USER_STRUCT_SUFFIX_RE = re.compile(r"_\d+_[0-9A-Fa-f]{32}$")
_CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_MAX_DATATABLE_UASSET_BYTES = 8 * 1024 * 1024
_MAX_DATATABLE_ROWS = 500_000
_MAX_STRICT_FSTRING_CHARS = 32768
_MAX_DATATABLE_DEPTH = 16

_ENGLISH_LANG_TOKENS = frozenset({"en", "en_us", "en_gb", "eng", "english"})
_SIBLING_LANG_TOKENS = frozenset({
    "fr", "french", "francais",
    "de", "german", "deutsch",
    "es", "spanish", "espanol",
    "it", "italian", "italiano",
    "pt", "pt_br", "portuguese", "portugues",
    "ru", "russian",
    "ja", "jp", "japanese",
    "zh", "zh_cn", "zh_tw", "chinese",
    "ko", "korean",
    "pl", "polish",
    "tr", "turkish",
    "nl", "dutch",
    "ar", "arabic",
    "cs", "czech",
    "hu", "hungarian",
    "sv", "swedish",
    "uk", "ukrainian",
    "vi", "vietnamese",
    "th", "thai",
    "id", "indonesian",
    "ro", "romanian",
    "el", "greek",
    "he", "hebrew",
    "fa", "persian",
    "no", "norwegian",
    "da", "danish",
    "fi", "finnish",
    "bg", "bulgarian",
    "hr", "croatian",
    "sk", "slovak",
    "sl", "slovenian",
    "sr", "serbian",
})

_TECHNICAL_FIELD_EXACT = frozenset({
    "id", "guid", "uuid", "key", "code", "tag", "tags",
    "path", "file", "filename", "filepath", "url", "uri",
    "asset", "assetname", "assetpath", "class", "classname", "classpath",
    "blueprint", "mesh", "texture", "material", "icon", "sprite",
    "sound", "audio", "cue", "event", "eventname", "socket", "socketname",
    "bone", "bonename", "slot", "slotname", "anim", "animation", "montage",
    "level", "levelname", "map", "mapname", "scene", "world",
    "state", "statename", "action", "actionname", "axis", "axisname",
    "input", "command", "func", "function", "method", "script",
    "formula", "regex", "color", "hex", "font", "style", "enum",
    "rowname", "tablename", "internalname", "debugname",
    "devnote", "editornote", "comment", "author", "version",
})
_TECHNICAL_FIELD_SUFFIX_WORDS = frozenset({
    "id", "guid", "uuid", "key", "code", "tag", "tags",
    "path", "file", "filename", "filepath", "url", "uri",
    "asset", "assetname", "assetpath", "class", "classname", "classpath",
    "blueprint", "mesh", "texture", "material", "icon", "sprite",
    "sound", "audio", "cue", "event", "eventname", "socket", "socketname",
    "bone", "bonename", "slot", "slotname", "anim", "animation", "montage",
    "level", "levelname", "map", "mapname", "scene", "world",
    "state", "statename", "action", "actionname", "axis", "axisname",
    "input", "command", "func", "function", "method", "script",
    "formula", "regex", "color", "hex", "font", "style", "enum",
    "rowname", "tablename", "internalname", "debugname",
    "devnote", "editornote", "comment", "author", "version",
})
_SAFE_TEXT_FIELD_NAMES = frozenset({
    "title", "name", "displayname", "description", "desc", "text", "body",
    "content", "message", "subtitle", "dialogue", "dialog", "line", "speech",
    "prompt", "label", "hint", "tip", "tooltip", "objective", "summary",
    "bio", "lore", "flavor", "english", "en", "value", "header", "footer",
    "caption", "question", "answer", "choice", "option", "reply", "speaker",
    "warning", "error", "status", "notification", "tutorial", "note", "notes",
})

_ATOMIC_RAW_STRUCTS = frozenset({
    "Vector", "Vector2D", "Vector4", "Rotator", "Quat", "Color", "LinearColor",
    "Guid", "IntPoint", "IntVector", "DateTime", "Timespan", "Box", "Box2D",
    "Plane", "Matrix", "SoftObjectPath", "SoftClassPath", "GameplayTag",
    "GameplayTagContainer", "RichCurveKey", "FrameNumber", "FrameTime",
    "PrimaryAssetId", "PrimaryAssetType", "Transform",
})

_IGNORED_MEDIA_DIRS = (
    "/textures/", "/meshes/", "/materials/",
    "/animations/", "/particles/", "/niagara/", "/movies/", "/shaders/", "/maps/",
)
_PEEK_HEADER_BYTES = 65536
_CALLER_SKIP_MEDIA_CLASSES = frozenset({
    "Texture2D", "TextureCube", "Texture2DArray", "VolumeTexture",
    "TextureRenderTarget2D", "LightMapTexture2D", "ShadowMapTexture2D",
    "StaticMesh", "SkeletalMesh", "Skeleton", "PhysicsAsset",
    "AnimSequence", "AnimMontage", "AnimComposite", "BlendSpace", "BlendSpace1D",
    "Material", "MaterialInstanceConstant", "MaterialFunction", "PhysicalMaterial",
    "ParticleSystem", "NiagaraSystem", "NiagaraEmitter",
    "SoundWave", "SoundCue", "AkAudioEvent", "AkAudioBank",
    "FontFace", "FontBulkData", "CurveFloat", "CurveVector", "CurveLinearColor",
    "BodySetup", "NavCollision", "MorphTarget", "VectorFieldStatic", "SubsurfaceProfile",
    "AnimBlueprintGeneratedClass", "BoxComponent", "AtmosphericFog",
    "BillboardComponent", "AbstractNavData", "BlockingVolume",
})

_DATATABLE_CACHE_LOCK = threading.Lock()
_DATATABLE_CACHE: "OrderedDict[Tuple, DataTableScanResult]" = OrderedDict()
_DATATABLE_CACHE_MAX = 4


def clear_uasset_datatable_cache() -> None:
    """مسح ذاكرة التخزين المؤقت لاستخراج جداول بيانات Unreal."""
    with _DATATABLE_CACHE_LOCK:
        _DATATABLE_CACHE.clear()


@dataclass
class DataTableStringField:
    """حقل StrProperty واحد قابل للاستخراج والتعديل داخل UDataTable."""

    asset_path: str
    row_name: str
    field_path: str
    clean_field_name: str
    value: str
    str_offset: int
    str_end: int
    size_offsets: Tuple[int, ...] = ()
    container_scope: Tuple[int, str] = (0, "")
    is_text_render: bool = False


@dataclass
class ParsedDataTableAsset:
    """تمثيل ثنائي كامل لأصل UDataTable مطبوخ مع مواضع التعديل الدقيقة."""

    uasset_path: str
    uexp_path: Optional[str]
    source_pak: Optional[str]
    pak_version: int
    is_split_uexp: bool
    export_serial_size_off: int
    export_serial_size_is_64: bool
    export_serial_size: int
    export_serial_offset: int
    bulk_data_start_off: Optional[int]
    bulk_data_start_val: int
    uasset_bytes: bytes
    uexp_bytes: bytes
    fields: List[DataTableStringField] = field(default_factory=list)
    all_str_field_count: int = 0
    row_count: int = 0


@dataclass
class DataTableScanResult:
    """نتيجة مسح واستخراج أصول UDataTable داخل اللعبة."""

    assets: List[ParsedDataTableAsset] = field(default_factory=list)
    scanned_assets: int = 0
    warnings: List[str] = field(default_factory=list)


def clean_ue_struct_field_name(prop_name: str) -> str:
    """إزالة لاحقة المعرّف العشوائي في UserDefinedStruct مثل _11_1EBA76BD..."""
    if not prop_name:
        return ""
    return _USER_STRUCT_SUFFIX_RE.sub("", prop_name).strip()


def _fold_accents(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def _normalize_field_tokens(clean_name: str) -> Tuple[str, List[str]]:
    folded = _fold_accents(clean_name).strip()
    split_camel = _CAMEL_SPLIT_RE.sub(" ", folded)
    raw_words = [w.lower() for w in re.split(r"[\s_\-.]+", split_camel) if w]
    collapsed = re.sub(r"[\s_\-.]+", "", folded).lower()
    return collapsed, raw_words


def _classify_language_field(clean_name: str) -> Optional[str]:
    """تصنيف اسم الحقل إذا كان يمثل عمود لغة ('en' للإنجليزية أو 'sibling' لغيرها)."""
    folded = _fold_accents(clean_name).strip()
    split_camel = _CAMEL_SPLIT_RE.sub("_", folded)
    norm_under = re.sub(r"[\s_\-.]+", "_", split_camel.lower()).strip("_")
    if not norm_under:
        return None

    if norm_under in _ENGLISH_LANG_TOKENS:
        return "en"
    if (
        norm_under.startswith(("en_", "english_"))
        or norm_under.endswith(("_en", "_english"))
    ):
        return "en"

    if norm_under in _SIBLING_LANG_TOKENS:
        return "sibling"
    parts = [p for p in norm_under.split("_") if p]
    if len(parts) >= 2 and (parts[0] in _SIBLING_LANG_TOKENS or parts[-1] in _SIBLING_LANG_TOKENS):
        return "sibling"
    return None


def _is_technical_field_name(clean_name: str) -> bool:
    """تحديد ما إذا كان اسم الحقل معرفاً تقنياً (ID/Path/Class/Tag...) يجب عدم ترجمته."""
    collapsed, words = _normalize_field_tokens(clean_name)
    if not collapsed:
        return True
    if collapsed in _SAFE_TEXT_FIELD_NAMES:
        return False
    if collapsed in _TECHNICAL_FIELD_EXACT:
        return True
    if words and words[-1] in _TECHNICAL_FIELD_SUFFIX_WORDS:
        return True
    return False


def _read_strict_fstring_span(data: bytes, offset: int) -> Optional[Tuple[str, int]]:
    """قراءة FString بصرامة من بايتات التصدير مع التحقق من الطول والمحرف الصفري."""
    if offset + 4 > len(data):
        return None
    length = struct.unpack_from("<i", data, offset)[0]
    pos = offset + 4
    if length == 0:
        return "", pos
    if length > 0:
        if length > _MAX_STRICT_FSTRING_CHARS or pos + length > len(data):
            return None
        raw = data[pos : pos + length]
        if raw[-1] != 0:
            return None
        try:
            text = raw[:-1].decode("utf-8")
        except UnicodeDecodeError:
            text = raw[:-1].decode("latin-1", errors="replace")
        end = pos + length
    else:
        char_count = -length
        if char_count > _MAX_STRICT_FSTRING_CHARS or pos + char_count * 2 > len(data):
            return None
        raw = data[pos : pos + char_count * 2]
        if raw[-2:] != b"\x00\x00":
            return None
        text = raw[:-2].decode("utf-16-le", errors="replace")
        end = pos + char_count * 2

    if any(ord(ch) < 0x20 and ch not in "\r\n\t" for ch in text):
        return None
    return text, end


def _read_fname(buf: bytes, pos: int, limit: int, names: Sequence[str]) -> Optional[Tuple[str, int, int]]:
    if pos + 8 > limit:
        return None
    name_idx, name_num = struct.unpack_from("<ii", buf, pos)
    if not (0 <= name_idx < len(names)):
        return None
    return names[name_idx], name_num, pos + 8


def _parse_property_list(
    buf: bytes,
    pos: int,
    end_limit: int,
    names: Sequence[str],
    asset_path: str,
    row_index: int,
    row_name: str,
    container_path: str,
    ancestor_size_offsets: Tuple[int, ...],
    out_fields: List[DataTableStringField],
    depth: int = 0,
    file_version_ue5: int = 0,
    file_version_ue4: int = 0,
) -> Optional[int]:
    """تحليل قائمة FPropertyTag متسلسلة حتى 'None' (UE4–UE5.6+) واستخراج StrProperty."""
    if depth > _MAX_DATATABLE_DEPTH:
        return None

    while True:
        tag = parse_uasset_property_tag(
            buf,
            pos,
            end_limit,
            names,
            file_version_ue5=file_version_ue5,
            file_version_ue4=file_version_ue4,
        )
        if tag is None:
            return None
        prop_name = tag["name"]
        if prop_name == "None":
            return tag["next_pos"]

        type_name = tag["type"]
        size_off = tag["size_off"]
        prop_size = tag["prop_size"]
        arr_idx = tag["arr_idx"]
        val_start = tag["val_start"]
        val_end = tag["val_end"]
        type_children = tag.get("type_children") or []
        struct_name = type_children[0] if type_name == "StructProperty" and type_children else ""
        inner_type = type_children[0] if type_name in ("ArrayProperty", "SetProperty", "OptionalProperty") and type_children else ""

        clean_name = clean_ue_struct_field_name(prop_name)
        cur_field_path = f"{container_path}.{clean_name}" if container_path else clean_name
        if arr_idx > 0:
            cur_field_path = f"{cur_field_path}[{arr_idx}]"
        cur_sizes = ancestor_size_offsets + (size_off,)

        if type_name == "StrProperty":
            parsed_str = _read_strict_fstring_span(buf, val_start)
            if parsed_str is None or parsed_str[1] != val_end:
                return None
            str_val, _ = parsed_str
            out_fields.append(
                DataTableStringField(
                    asset_path=asset_path,
                    row_name=row_name,
                    field_path=cur_field_path,
                    clean_field_name=clean_name,
                    value=str_val,
                    str_offset=val_start,
                    str_end=val_end,
                    size_offsets=cur_sizes,
                    container_scope=(row_index, container_path),
                )
            )
        elif type_name == "StructProperty" and prop_size >= 8 and struct_name not in _ATOMIC_RAW_STRUCTS:
            sub_fields: List[DataTableStringField] = []
            sub_end = _parse_property_list(
                buf=buf,
                pos=val_start,
                end_limit=val_end,
                names=names,
                asset_path=asset_path,
                row_index=row_index,
                row_name=row_name,
                container_path=cur_field_path,
                ancestor_size_offsets=cur_sizes,
                out_fields=sub_fields,
                depth=depth + 1,
                file_version_ue5=file_version_ue5,
                file_version_ue4=file_version_ue4,
            )
            if sub_end == val_end:
                out_fields.extend(sub_fields)
        elif type_name == "ArrayProperty" and prop_size >= 4:
            elem_count = struct.unpack_from("<i", buf, val_start)[0]
            if elem_count >= 0:
                if inner_type == "StrProperty":
                    arr_pos = val_start + 4
                    arr_fields: List[DataTableStringField] = []
                    arr_ok = True
                    for idx_e in range(elem_count):
                        parsed_elem = _read_strict_fstring_span(buf, arr_pos)
                        if parsed_elem is None or parsed_elem[1] > val_end:
                            arr_ok = False
                            break
                        elem_val, next_pos = parsed_elem
                        arr_fields.append(
                            DataTableStringField(
                                asset_path=asset_path,
                                row_name=row_name,
                                field_path=f"{cur_field_path}[{idx_e}]",
                                clean_field_name=clean_name,
                                value=elem_val,
                                str_offset=arr_pos,
                                str_end=next_pos,
                                size_offsets=cur_sizes,
                                container_scope=(row_index, container_path),
                            )
                        )
                        arr_pos = next_pos
                    if arr_ok and arr_pos == val_end:
                        out_fields.extend(arr_fields)
                elif inner_type == "StructProperty" and elem_count > 0:
                    inner_struct_name = type_children[1] if len(type_children) > 1 else ""
                    if file_version_ue5 >= 1012:
                        # UE 5.4+: بيانات عناصر المصفوفة تبدأ مباشرة بعد elem_count بدون FPropertyTag داخلي
                        if inner_struct_name not in _ATOMIC_RAW_STRUCTS:
                            arr_fields = []
                            cur_elem_pos = val_start + 4
                            elems_ok = True
                            for idx_e in range(elem_count):
                                elem_scope = f"{cur_field_path}[{idx_e}]"
                                sub_end = _parse_property_list(
                                    buf=buf,
                                    pos=cur_elem_pos,
                                    end_limit=val_end,
                                    names=names,
                                    asset_path=asset_path,
                                    row_index=row_index,
                                    row_name=row_name,
                                    container_path=elem_scope,
                                    ancestor_size_offsets=cur_sizes,
                                    out_fields=arr_fields,
                                    depth=depth + 1,
                                    file_version_ue5=file_version_ue5,
                                    file_version_ue4=file_version_ue4,
                                )
                                if sub_end is None:
                                    elems_ok = False
                                    break
                                cur_elem_pos = sub_end
                            if elems_ok and cur_elem_pos == val_end:
                                out_fields.extend(arr_fields)
                    else:
                        # UE4..5.3: Count(4) + inner FPropertyTag
                        ue4_ver = int(file_version_ue4 or 0)
                        has_struct_guid = (ue4_ver == 0) or (ue4_ver >= 441)
                        has_prop_guid = (ue4_ver == 0) or (ue4_ver >= 503)
                        arr_pos = val_start + 4
                        fn_inner = _read_fname(buf, arr_pos, val_end, names)
                        if fn_inner is not None:
                            _, _, arr_pos = fn_inner
                            ft_inner = _read_fname(buf, arr_pos, val_end, names)
                            if ft_inner is not None and ft_inner[0] == "StructProperty":
                                arr_pos = ft_inner[2]
                                if arr_pos + 8 <= val_end:
                                    inner_size_off = arr_pos
                                    inner_prop_size, _ = struct.unpack_from("<ii", buf, arr_pos)
                                    arr_pos += 8
                                    sn_inner = _read_fname(buf, arr_pos, val_end, names)
                                    if sn_inner is not None and sn_inner[0] not in _ATOMIC_RAW_STRUCTS:
                                        arr_pos = sn_inner[2] + (16 if has_struct_guid else 0)
                                        if arr_pos <= val_end:
                                            if has_prop_guid:
                                                if arr_pos < val_end:
                                                    inner_has_guid = buf[arr_pos]
                                                    arr_pos += 1 + (16 if inner_has_guid else 0)
                                                else:
                                                    inner_has_guid = -1
                                            else:
                                                inner_has_guid = 0
                                            if (
                                                inner_has_guid in (0, 1)
                                                and inner_prop_size >= 0
                                                and arr_pos + inner_prop_size == val_end
                                            ):
                                                struct_sizes = cur_sizes + (inner_size_off,)
                                                arr_fields = []
                                                cur_elem_pos = arr_pos
                                                elems_ok = True
                                                for idx_e in range(elem_count):
                                                    elem_scope = f"{cur_field_path}[{idx_e}]"
                                                    sub_end = _parse_property_list(
                                                        buf=buf,
                                                        pos=cur_elem_pos,
                                                        end_limit=val_end,
                                                        names=names,
                                                        asset_path=asset_path,
                                                        row_index=row_index,
                                                        row_name=row_name,
                                                        container_path=elem_scope,
                                                        ancestor_size_offsets=struct_sizes,
                                                        out_fields=arr_fields,
                                                        depth=depth + 1,
                                                        file_version_ue5=file_version_ue5,
                                                        file_version_ue4=file_version_ue4,
                                                    )
                                                    if sub_end is None:
                                                        elems_ok = False
                                                        break
                                                    cur_elem_pos = sub_end
                                                if elems_ok and cur_elem_pos == val_end:
                                                    out_fields.extend(arr_fields)

        pos = val_end


def _filter_datatable_fields(
    raw_fields: Sequence[DataTableStringField],
    apply_filters: bool = True,
) -> List[DataTableStringField]:
    """تصفية أعمدة اللغات غير الإنجليزية والحقول التقنية مع الحفاظ على الترتيب."""
    if not apply_filters:
        return list(raw_fields)

    scope_has_en: Dict[Tuple[int, str], bool] = {}
    scope_has_sibling: Dict[Tuple[int, str], bool] = {}
    for fld in raw_fields:
        cls = _classify_language_field(fld.clean_field_name)
        if cls == "en":
            scope_has_en[fld.container_scope] = True
        elif cls == "sibling":
            scope_has_sibling[fld.container_scope] = True

    filtered: List[DataTableStringField] = []
    for fld in raw_fields:
        cls = _classify_language_field(fld.clean_field_name)
        if cls == "sibling":
            continue
        if scope_has_en.get(fld.container_scope) and scope_has_sibling.get(fld.container_scope):
            if cls != "en":
                continue
        if _is_technical_field_name(fld.clean_field_name):
            continue
        filtered.append(fld)
    return filtered


def _locate_export0_serial_and_bulk(
    uasset_bytes: bytes,
    parsed: dict,
    expected_serial_size: int,
    expected_serial_offset: int,
    expected_bulk_offset: int,
) -> Optional[Tuple[int, bool, Optional[int]]]:
    """تحديد موقعي SerialSize/SerialOffset في Export[0] وBulkDataStartOffset في Summary."""
    exp_off = parsed["export_offset"]
    ua_len = len(uasset_bytes)

    serial_off: Optional[int] = None
    is_64 = True
    target_pair = (expected_serial_size, expected_serial_offset)
    scan_end = min(ua_len - 16 + 1, exp_off + 112)
    for scan in range(exp_off + 24, scan_end, 4):
        if struct.unpack_from("<qq", uasset_bytes, scan) == target_pair:
            serial_off = scan
            is_64 = True
            break

    if serial_off is None and 0 < parsed["file_version_ue4"] < 511:
        scan_end32 = min(ua_len - 8 + 1, exp_off + 96)
        for scan in range(exp_off + 24, scan_end32, 4):
            if struct.unpack_from("<ii", uasset_bytes, scan) == target_pair:
                serial_off = scan
                is_64 = False
                break

    if serial_off is None:
        return None

    bulk_off: Optional[int] = None
    search_from = max(parsed["after_name_off"], parsed["export_count_off"] + 16)
    name_offset = parsed["name_offset"]
    for b_pos in range(search_from, name_offset - 8 + 1):
        if struct.unpack_from("<q", uasset_bytes, b_pos)[0] == expected_bulk_offset:
            bulk_off = b_pos
            break

    return serial_off, is_64, bulk_off


def parse_datatable_uasset_pair(
    uasset_bytes: bytes,
    uexp_bytes: Optional[bytes] = None,
    uasset_path: str = "",
    uexp_path: Optional[str] = None,
    source_pak: Optional[str] = None,
    pak_version: int = 8,
    apply_filters: bool = True,
) -> Optional[ParsedDataTableAsset]:
    """تحليل ثنائي صارم لأصل UDataTable (UE4.0–UE5.6+، منفصل .uasset/.uexp أو مدمج)."""
    if not uasset_bytes or len(uasset_bytes) < 64:
        return None

    parsed = parse_uasset_summary_and_names(uasset_bytes)
    if parsed is None:
        return None
    if parsed["export_count"] != 1:
        return None

    file_ver_ue4 = int(parsed.get("file_version_ue4", 0) or 0)
    file_ver_ue5 = int(parsed.get("file_version_ue5", 0) or 0)
    exports = parsed["exports"]
    imports = parsed["imports"]
    if not exports or not imports:
        return None

    cls_idx = exports[0]["class_index"]
    if cls_idx >= 0:
        return None
    imp_idx = -cls_idx - 1
    if not (0 <= imp_idx < len(imports)):
        return None
    if imports[imp_idx]["object_name"] != "DataTable":
        return None

    names = [n["name"] for n in parsed["names"]]
    if "StrProperty" not in names:
        return None

    total_header_size = parsed["total_header_size"]
    if uexp_bytes is not None:
        if len(uexp_bytes) < 16 or uexp_bytes[-4:] != UASSET_MAGIC_BYTES:
            return None
        is_split = True
        export_buf = uexp_bytes[:-4]
        expected_serial_size = len(export_buf)
        expected_serial_offset = len(uasset_bytes)
        expected_bulk_offset = len(uasset_bytes) + len(uexp_bytes) - 4
        stored_uexp = uexp_bytes
    else:
        if (
            len(uasset_bytes) <= total_header_size + 16
            or uasset_bytes[-4:] != UASSET_MAGIC_BYTES
        ):
            return None
        is_split = False
        export_buf = uasset_bytes[total_header_size:-4]
        expected_serial_size = len(export_buf)
        expected_serial_offset = total_header_size
        expected_bulk_offset = len(uasset_bytes) - 4
        stored_uexp = b""

    located = _locate_export0_serial_and_bulk(
        uasset_bytes,
        parsed=parsed,
        expected_serial_size=expected_serial_size,
        expected_serial_offset=expected_serial_offset,
        expected_bulk_offset=expected_bulk_offset,
    )
    if located is None:
        return None
    serial_size_off, serial_is_64, bulk_off = located

    exp_len = len(export_buf)
    header_fields: List[DataTableStringField] = []
    pos = _parse_property_list(
        buf=export_buf,
        pos=0,
        end_limit=exp_len,
        names=names,
        asset_path=uasset_path,
        row_index=-1,
        row_name="__TableHeader__",
        container_path="",
        ancestor_size_offsets=(),
        out_fields=header_fields,
        depth=0,
        file_version_ue5=file_ver_ue5,
        file_version_ue4=file_ver_ue4,
    )
    if pos is None or pos + 8 > exp_len:
        return None

    b_has_guid = struct.unpack_from("<i", export_buf, pos)[0]
    pos += 4
    if b_has_guid == 1:
        pos += 16
    elif b_has_guid != 0:
        return None

    if pos + 4 > exp_len:
        return None
    num_rows = struct.unpack_from("<i", export_buf, pos)[0]
    pos += 4
    if not (0 <= num_rows <= _MAX_DATATABLE_ROWS):
        return None

    raw_fields: List[DataTableStringField] = []
    for r_idx in range(num_rows):
        rn = _read_fname(export_buf, pos, exp_len, names)
        if rn is None:
            return None
        row_name, row_num, pos = rn
        disp_row = f"{row_name}_{row_num - 1}" if row_num > 0 else row_name
        next_pos = _parse_property_list(
            buf=export_buf,
            pos=pos,
            end_limit=exp_len,
            names=names,
            asset_path=uasset_path,
            row_index=r_idx,
            row_name=disp_row,
            container_path="",
            ancestor_size_offsets=(),
            out_fields=raw_fields,
            depth=0,
            file_version_ue5=file_ver_ue5,
            file_version_ue4=file_ver_ue4,
        )
        if next_pos is None:
            return None
        pos = next_pos

    if pos != exp_len:
        return None

    filtered_fields = _filter_datatable_fields(raw_fields, apply_filters=apply_filters)
    return ParsedDataTableAsset(
        uasset_path=uasset_path,
        uexp_path=uexp_path,
        source_pak=source_pak,
        pak_version=pak_version,
        is_split_uexp=is_split,
        export_serial_size_off=serial_size_off,
        export_serial_size_is_64=serial_is_64,
        export_serial_size=expected_serial_size,
        export_serial_offset=expected_serial_offset,
        bulk_data_start_off=bulk_off,
        bulk_data_start_val=expected_bulk_offset,
        uasset_bytes=uasset_bytes,
        uexp_bytes=stored_uexp,
        fields=filtered_fields,
        all_str_field_count=len(raw_fields),
        row_count=num_rows,
    )


def patch_datatable_uasset_pair(
    parsed: ParsedDataTableAsset,
    replacements: Dict[int, str],
) -> Tuple[bytes, Optional[bytes]]:
    """تعديل حقول StrProperty داخل UDataTable مع تحديث أحجام الخصائص والتصدير والتحقق الدائري."""
    active_patches: List[Tuple[DataTableStringField, str, bytes, int]] = []
    for idx, new_val in replacements.items():
        if not (0 <= idx < len(parsed.fields)):
            continue
        fld = parsed.fields[idx]
        if not isinstance(new_val, str) or new_val == fld.value:
            continue
        new_fstr = write_fstring(new_val)
        delta = len(new_fstr) - (fld.str_end - fld.str_offset)
        active_patches.append((fld, new_val, new_fstr, delta))

    if not active_patches:
        return (
            parsed.uasset_bytes,
            parsed.uexp_bytes if parsed.is_split_uexp else None,
        )

    orig_export = (
        parsed.uexp_bytes[:-4]
        if parsed.is_split_uexp
        else parsed.uasset_bytes[parsed.export_serial_offset : -4]
    )
    export_buf = bytearray(orig_export)

    size_deltas: Dict[int, int] = {}
    for fld, _new_val, _new_fstr, delta in active_patches:
        if delta == 0:
            continue
        for s_off in fld.size_offsets:
            size_deltas[s_off] = size_deltas.get(s_off, 0) + delta

    for s_off, d_sum in size_deltas.items():
        if d_sum == 0:
            continue
        old_size = struct.unpack_from("<i", export_buf, s_off)[0]
        new_size = old_size + d_sum
        if new_size < 0:
            raise RuntimeError(
                f"حجم خاصية غير صالح ({new_size}) أثناء تعديل '{parsed.uasset_path}'."
            )
        struct.pack_into("<i", export_buf, s_off, new_size)

    for fld, _new_val, new_fstr, _delta in sorted(
        active_patches,
        key=lambda item: item[0].str_offset,
        reverse=True,
    ):
        export_buf[fld.str_offset : fld.str_end] = new_fstr

    total_delta = len(export_buf) - len(orig_export)
    uasset_buf = bytearray(
        parsed.uasset_bytes if parsed.is_split_uexp else parsed.uasset_bytes[: parsed.export_serial_offset]
    )

    if parsed.export_serial_size_is_64:
        struct.pack_into(
            "<q",
            uasset_buf,
            parsed.export_serial_size_off,
            parsed.export_serial_size + total_delta,
        )
    else:
        struct.pack_into(
            "<i",
            uasset_buf,
            parsed.export_serial_size_off,
            parsed.export_serial_size + total_delta,
        )

    if parsed.bulk_data_start_off is not None:
        struct.pack_into(
            "<q",
            uasset_buf,
            parsed.bulk_data_start_off,
            parsed.bulk_data_start_val + total_delta,
        )

    if parsed.is_split_uexp:
        new_uasset = bytes(uasset_buf)
        new_uexp: Optional[bytes] = bytes(export_buf) + UASSET_MAGIC_BYTES
    else:
        new_uasset = bytes(uasset_buf) + bytes(export_buf) + UASSET_MAGIC_BYTES
        new_uexp = None

    verified = parse_datatable_uasset_pair(
        new_uasset,
        new_uexp,
        uasset_path=parsed.uasset_path,
        uexp_path=parsed.uexp_path,
        source_pak=parsed.source_pak,
        pak_version=parsed.pak_version,
        apply_filters=True,
    )
    if verified is None or verified.row_count != parsed.row_count or len(verified.fields) != len(parsed.fields):
        raise RuntimeError(
            f"فشل التحقق الدائري بعد تعديل UDataTable '{parsed.uasset_path}'."
        )
    for idx, new_val in replacements.items():
        if 0 <= idx < len(verified.fields) and verified.fields[idx].value != new_val:
            raise RuntimeError(
                f"عدم تطابق القيمة بعد التعديل في '{parsed.uasset_path}' ({verified.fields[idx].field_path})."
            )

    return new_uasset, new_uexp


def _is_ignored_datatable_path(norm_lower_path: str) -> bool:
    p = norm_lower_path.replace("\\", "/").lstrip("/")
    if p.startswith(("engine/", "editor/")) or "/engine/plugins/" in p:
        return True
    if "/~mods/" in f"/{p}" or p.endswith("z_arabicl10n_p.pak"):
        return True
    if "/localization/arabicfonts/" in p or "/localization/arabicoverride" in p:
        return True
    if "/.arabic_translator/" in f"/{p}":
        return True
    if p.endswith(("_builtdata.uasset", "_builtdata.uexp")):
        return True
    if any(seg in p for seg in _IGNORED_MEDIA_DIRS):
        return True
    return False


def _is_ignored_caller_path(norm_lower_path: str) -> bool:
    p = norm_lower_path.replace("\\", "/").lstrip("/")
    if p.startswith(("engine/", "editor/")) or "/engine/plugins/" in p:
        return True
    if "/~mods/" in f"/{p}" or p.endswith("z_arabicl10n_p.pak"):
        return True
    if "/localization/arabicfonts/" in p or "/localization/arabicoverride" in p:
        return True
    if "/.arabic_translator/" in f"/{p}":
        return True
    if p.endswith(("_builtdata.uasset", "_builtdata.uexp", "_builtdata.umap")):
        return True
    media_no_maps = tuple(d for d in _IGNORED_MEDIA_DIRS if d != "/maps/")
    if any(seg in p for seg in media_no_maps):
        return True
    return False


def _header_definitely_lacks_tokens(
    head: bytes,
    full_size: int,
    tokens: Sequence[bytes],
) -> bool:
    """التحقق السريع من خلو ترويسة الأصل المطبوخ (الـ NameMap) من الرموز المطلوبة قبل فك ضغطه كاملاً."""
    if len(head) >= full_size:
        return not all(tok in head for tok in tokens)
    ths = peek_uasset_total_header_size(head)
    if ths is not None and 64 <= ths <= len(head):
        hdr_slice = head[:ths]
        return not all(tok in hdr_slice for tok in tokens)
    return False


def _header_primary_class(parsed_hdr: Optional[dict]) -> Optional[str]:
    if not parsed_hdr:
        return None
    exports = parsed_hdr.get("exports") or []
    imports = parsed_hdr.get("imports") or []
    if not exports or not imports:
        return None
    cls_idx = exports[0].get("class_index", 0)
    if cls_idx >= 0:
        return None
    imp_idx = -cls_idx - 1
    if not (0 <= imp_idx < len(imports)):
        return None
    return imports[imp_idx].get("object_name")


def _classify_datatable_text_render_rows(
    resolved_paks: Sequence[PakInfo],
    loose_by_low: Dict[str, str],
    datatable_assets: Sequence[ParsedDataTableAsset],
    abs_dir: str,
    resolved_iostore: Sequence[IoStoreContainer] = (),
) -> None:
    """تصنيف صفوف UDataTable المرتبطة بـ TextRenderComponent بالبث الفردي للأصول (O(1) ذاكرة) دون الاحتفاظ بآلاف المخازن المؤقتة."""
    if not datatable_assets:
        return

    all_row_names: Set[str] = {
        fld.row_name
        for asset in datatable_assets
        for fld in asset.fields
        if fld.row_name
    }
    if not all_row_names:
        return

    dt_paths_low: Set[str] = {
        a.uasset_path.replace("\\", "/").lstrip("/").lower()
        for a in datatable_assets
    }
    dt_stems_info: List[Tuple[int, bytes]] = [
        (idx, os.path.splitext(os.path.basename(asset.uasset_path))[0].encode("utf-8", errors="ignore"))
        for idx, asset in enumerate(datatable_assets)
    ]
    dt_stems_info = [(idx, st_b) for idx, st_b in dt_stems_info if len(st_b) >= 3]

    row_encoded: List[Tuple[str, bytes]] = [
        (rn, rn.encode("utf-8", errors="ignore"))
        for rn in sorted(all_row_names)
        if len(rn) >= 2
    ]

    umg_markers = (
        b"WidgetBlueprintGeneratedClass",
        b"UserWidget",
        b"TextBlock",
        b"RichTextBlock",
    )

    dt_ref_umg: Set[int] = set()
    dt_ref_non_umg: Set[int] = set()
    tr_stems: Set[str] = set()
    rows_in_tr: Set[str] = set()
    rows_in_umg: Set[str] = set()
    # تخزين خفيف الوزن لمرشحي القفزة الواحدة (1-hop) دون الاحتفاظ بالبايتات الخام
    pending_1hop_with_names: List[Tuple[Set[str], Set[str]]] = []
    pending_1hop_raw_refs: List[Tuple[str, object, Set[str]]] = []

    def _process_single_blob(norm_low: str, stem: str, blob: bytes, raw_ref: object) -> None:
        is_map = norm_low.endswith(".umap")
        has_tr_marker = b"TextRenderComponent" in blob
        is_umg = (not is_map) and any(m in blob for m in umg_markers)
        is_tr = has_tr_marker and (not is_umg)

        for dt_idx, dt_bytes in dt_stems_info:
            if dt_bytes in blob:
                if is_umg and not has_tr_marker:
                    dt_ref_umg.add(dt_idx)
                else:
                    dt_ref_non_umg.add(dt_idx)

        if is_tr and not is_umg and not is_map and len(stem) >= 3:
            tr_stems.add(stem)

        parsed_hdr = parse_uasset_summary_and_names(blob)
        name_set: Optional[Set[str]] = (
            {n["name"] for n in parsed_hdr["names"]} if parsed_hdr else None
        )
        if name_set is not None:
            matched_rows = all_row_names & name_set
        else:
            matched_rows = {rn for rn, rb in row_encoded if rb in blob}

        if not matched_rows:
            return
        if is_umg:
            rows_in_umg.update(matched_rows)
        elif is_tr:
            rows_in_tr.update(matched_rows)
        elif name_set is not None:
            # نحتفظ فقط بالأسماء التي قد تطابق tr_stems (نحتفظ بـ name_set مؤقتاً فقط إذا طابق صفاً!)
            pending_1hop_with_names.append((matched_rows, name_set))
        else:
            pending_1hop_raw_refs.append((norm_low, raw_ref, matched_rows))

    latest_packed: Dict[str, Tuple[PakInfo, PakEntry]] = {}
    for pinfo in resolved_paks:
        for entry in pinfo.entries:
            norm_low = entry.path.replace("\\", "/").lstrip("/").lower()
            if not norm_low.endswith((".uasset", ".umap")):
                continue
            if _is_ignored_caller_path(norm_low) or norm_low in dt_paths_low:
                continue
            latest_packed[norm_low] = (pinfo, entry)

    latest_io: Dict[str, Tuple[IoStoreContainer, IoStoreEntry]] = {}
    for cont in resolved_iostore:
        for io_ent in cont.entries:
            norm_low = io_ent.path.replace("\\", "/").lstrip("/").lower()
            if not norm_low.endswith((".uasset", ".umap")):
                continue
            if norm_low in latest_packed or _is_ignored_caller_path(norm_low) or norm_low in dt_paths_low:
                continue
            latest_io[norm_low] = (cont, io_ent)

    pak_handles: Dict[str, object] = {}
    try:
        for norm_low in sorted(latest_packed):
            pinfo, entry = latest_packed[norm_low]
            if entry.uncompressed_size > _MAX_DATATABLE_UASSET_BYTES:
                continue
            if entry.encrypted and not pinfo.aes_key:
                continue
            fp = pak_handles.get(pinfo.container_path)
            if fp is None:
                try:
                    fp = open(pinfo.container_path, "rb")
                    pak_handles[pinfo.container_path] = fp
                except OSError:
                    continue
            if entry.uncompressed_size > _PEEK_HEADER_BYTES:
                head = read_pak_entry_bytes(pinfo, entry, file_obj=fp, max_bytes=_PEEK_HEADER_BYTES)
                if not head:
                    continue
                ths = peek_uasset_total_header_size(head)
                if ths is not None and len(head) < ths <= min(entry.uncompressed_size, 2 * 1024 * 1024):
                    head = read_pak_entry_bytes(pinfo, entry, file_obj=fp, max_bytes=ths)
                    if not head:
                        continue
                if ths is not None and 64 <= ths <= len(head):
                    hdr_slice = head[:ths]
                    parsed_h = parse_uasset_summary_and_names(head)
                    if parsed_h is not None:
                        has_refs = (
                            b"TextRenderComponent" in hdr_slice
                            or any(m in hdr_slice for m in umg_markers)
                            or any(dt_b in hdr_slice for _, dt_b in dt_stems_info)
                        )
                        if (not has_refs) and _header_primary_class(parsed_h) in _CALLER_SKIP_MEDIA_CLASSES:
                            continue
                        blob = hdr_slice
                    else:
                        blob = (
                            head
                            if len(head) >= entry.uncompressed_size
                            else read_pak_entry_bytes(pinfo, entry, file_obj=fp)
                        )
                else:
                    blob = (
                        head
                        if len(head) >= entry.uncompressed_size
                        else read_pak_entry_bytes(pinfo, entry, file_obj=fp)
                    )
            else:
                blob = read_pak_entry_bytes(pinfo, entry, file_obj=fp)
            if not blob:
                continue
            stem = os.path.splitext(os.path.basename(entry.path))[0]
            _process_single_blob(norm_low, stem, blob, ("pak", pinfo, entry))
    finally:
        for fp in pak_handles.values():
            try:
                fp.close()
            except OSError:
                pass

    for cont in resolved_iostore:
        cont_keys = [
            nk for nk, (c, _) in latest_io.items() if c is cont
        ]
        if not cont_keys:
            continue
        with ExitStack() as io_stack:
            io_handles = _open_ucas_handles(cont, io_stack)
            if not any(h is not None for h in io_handles):
                continue
            for norm_low in sorted(cont_keys):
                _, io_ent = latest_io[norm_low]
                if io_ent.uncompressed_size > _MAX_DATATABLE_UASSET_BYTES:
                    continue
                blob = read_iostore_entry_bytes(cont, io_ent, partition_handles=io_handles)
                if not blob:
                    continue
                stem = os.path.splitext(os.path.basename(io_ent.path))[0]
                _process_single_blob(norm_low, stem, blob, ("iostore", cont, io_ent))

    for rel_low, full in sorted(loose_by_low.items()):
        if (
            not rel_low.endswith((".uasset", ".umap"))
            or rel_low in latest_packed
            or rel_low in latest_io
            or rel_low in dt_paths_low
        ):
            continue
        try:
            if os.path.getsize(full) > _MAX_DATATABLE_UASSET_BYTES:
                continue
            with open(full, "rb") as f:
                blob = f.read()
        except OSError:
            continue
        stem = os.path.splitext(os.path.basename(full))[0]
        _process_single_blob(rel_low, stem, blob, ("loose", full, None))

    dt_umg_only: Set[int] = dt_ref_umg - dt_ref_non_umg

    if tr_stems:
        for matched_rows, name_set in pending_1hop_with_names:
            if tr_stems & name_set:
                rows_in_tr.update(matched_rows)

        if pending_1hop_raw_refs:
            tr_stem_bytes = [st.encode("utf-8", errors="ignore") for st in tr_stems]
            for _norm_low, raw_ref, matched_rows in pending_1hop_raw_refs:
                kind, obj1, obj2 = raw_ref  # type: ignore[misc]
                blob2: Optional[bytes] = None
                if kind == "pak":
                    blob2 = read_pak_entry_bytes(obj1, obj2)  # type: ignore[arg-type]
                elif kind == "iostore":
                    blob2 = read_iostore_entry_bytes(obj1, obj2)  # type: ignore[arg-type]
                elif kind == "loose":
                    try:
                        with open(obj1, "rb") as f2:  # type: ignore[arg-type]
                            blob2 = f2.read()
                    except OSError:
                        blob2 = None
                if blob2 and any(stb in blob2 for stb in tr_stem_bytes):
                    rows_in_tr.update(matched_rows)

    pure_tr_rows = rows_in_tr - rows_in_umg
    if not pure_tr_rows:
        return

    for idx, asset in enumerate(datatable_assets):
        if idx in dt_umg_only:
            continue
        for fld in asset.fields:
            if fld.row_name in pure_tr_rows:
                fld.is_text_render = True


def extract_unreal_datatable_strings(
    game_dir: str,
    pak_files: Optional[Sequence[str]] = None,
    pak_infos: Optional[Sequence[PakInfo]] = None,
    aes_key: Optional[bytes] = None,
    exe_path: Optional[str] = None,
    utoc_files: Optional[Sequence[str]] = None,
    iostore_containers: Optional[Sequence[IoStoreContainer]] = None,
) -> DataTableScanResult:
    """استخراج جميع أصول UDataTable المحتوية على StrProperty قابلة للترجمة من الحزم وIoStore والملفات المفكوكة."""
    from engines.unreal.scanner import is_translatable_value

    result = DataTableScanResult()
    abs_dir = os.path.abspath(game_dir)
    layout = find_unreal_layout(abs_dir)
    if pak_files is None:
        pak_files = layout.pak_files
    if utoc_files is None:
        utoc_files = layout.utoc_files
    if exe_path is None:
        exe_path = layout.exe_path

    effective_aes_key = aes_key or get_registered_game_aes_key(abs_dir)

    # استبعاد حزم التعديل ~mods/z_ArabicL10n_P.pak دائماً لتجنب تلويث المصدر الأصلي
    filtered_pak_files = [
        os.path.abspath(p)
        for p in (pak_files or ())
        if os.path.basename(p).lower() != "z_arabicl10n_p.pak"
        and "~mods" not in os.path.dirname(os.path.abspath(p)).replace("\\", "/").lower().split("/")
    ]
    filtered_utoc_files = [
        os.path.abspath(u)
        for u in (utoc_files or ())
        if "~mods" not in os.path.dirname(os.path.abspath(u)).replace("\\", "/").lower().split("/")
    ]

    content_dir = layout.content_dir
    loose_by_low: Dict[str, str] = {}
    loose_sigs: List[Tuple[str, int, int]] = []
    if content_dir and os.path.isdir(content_dir):
        for root, dirs, files in os.walk(content_dir):
            dirs[:] = [
                d for d in sorted(dirs)
                if d.lower() not in ("paks", "arabicfonts", "__pycache__", ".git", ".arabic_translator", "~mods")
                and not d.lower().startswith("arabicoverride")
            ]
            for fn in sorted(files):
                low = fn.lower()
                if not low.endswith((".uasset", ".uexp")):
                    continue
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, abs_dir).replace(os.sep, "/").lstrip("/")
                rel_low = rel.lower()
                if _is_ignored_datatable_path(rel_low):
                    continue
                loose_by_low[rel_low] = full
                try:
                    st = os.stat(full)
                    loose_sigs.append(
                        (rel_low, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
                    )
                except OSError:
                    loose_sigs.append((rel_low, 0, 0))

    pak_paths_for_sig = (
        [
            os.path.abspath(p.container_path)
            for p in pak_infos
            if os.path.basename(p.container_path).lower() != "z_arabicl10n_p.pak"
            and "~mods" not in os.path.dirname(os.path.abspath(p.container_path)).replace("\\", "/").lower().split("/")
        ]
        if pak_infos is not None
        else filtered_pak_files
    )
    utoc_paths_for_sig = (
        [os.path.abspath(c.utoc_path) for c in iostore_containers]
        if iostore_containers is not None
        else filtered_utoc_files
    )
    pak_sigs: List[Tuple[str, int, int]] = []
    for ppath in pak_paths_for_sig + utoc_paths_for_sig:
        try:
            st = os.stat(ppath)
            pak_sigs.append(
                (ppath, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
            )
        except OSError:
            pak_sigs.append((ppath, 0, 0))

    aes_sig = hashlib.sha256(effective_aes_key).hexdigest() if effective_aes_key else ""
    oodle_sig = is_oodle_available(
        pak_paths_for_sig[0] if pak_paths_for_sig else (utoc_paths_for_sig[0] if utoc_paths_for_sig else abs_dir)
    )
    cache_key = (abs_dir, tuple(pak_sigs), tuple(loose_sigs), aes_sig, oodle_sig)
    with _DATATABLE_CACHE_LOCK:
        cached = _DATATABLE_CACHE.get(cache_key)
        if cached is not None:
            _DATATABLE_CACHE.move_to_end(cache_key)
            return DataTableScanResult(
                assets=list(cached.assets),
                scanned_assets=cached.scanned_assets,
                warnings=list(cached.warnings),
            )

    resolved_paks: List[PakInfo] = []
    if pak_infos is not None:
        for pinfo in pak_infos:
            p_abs = os.path.abspath(pinfo.container_path)
            if os.path.basename(p_abs).lower() == "z_arabicl10n_p.pak":
                continue
            if "~mods" in os.path.dirname(p_abs).replace("\\", "/").lower().split("/"):
                continue
            resolved_paks.append(pinfo)
    else:
        for ppath in filtered_pak_files:
            pinfo = parse_pak_header_and_entries(
                ppath,
                aes_key=effective_aes_key,
                auto_resolve_key=True,
                exe_path=exe_path,
            )
            if pinfo is None or (pinfo.encrypted_index and not pinfo.index_decrypted):
                continue
            resolved_paks.append(pinfo)

    # ترتيب الحزم تصاعدياً بأولوية *_P.pak حتى يغلب أحدث تصحيح الحزم الأساسية
    resolved_paks.sort(key=lambda p: pak_patch_priority(p.container_path))
    latest_packed_by_low: Dict[str, Tuple[PakInfo, PakEntry, Optional[PakEntry]]] = {}
    for pinfo in resolved_paks:
        entries_by_low = {
            e.path.replace("\\", "/").lstrip("/").lower(): e for e in pinfo.entries
        }
        for norm_low, entry in entries_by_low.items():
            if not norm_low.endswith(".uasset") or _is_ignored_datatable_path(norm_low):
                continue
            uexp_entry = entries_by_low.get(norm_low[:-7] + ".uexp")
            latest_packed_by_low[norm_low] = (pinfo, entry, uexp_entry)

    pak_handles: Dict[str, object] = {}
    pak_oodle_fail_count = 0
    try:
        for norm_low in sorted(latest_packed_by_low):
            pinfo, ua_entry, uexp_entry = latest_packed_by_low[norm_low]
            if ua_entry.uncompressed_size > _MAX_DATATABLE_UASSET_BYTES:
                continue
            if ua_entry.encrypted and not pinfo.aes_key:
                continue
            if uexp_entry is not None and uexp_entry.encrypted and not pinfo.aes_key:
                continue

            fp = pak_handles.get(pinfo.container_path)
            if fp is None:
                try:
                    fp = open(pinfo.container_path, "rb")
                    pak_handles[pinfo.container_path] = fp
                except OSError:
                    continue

            is_oodle_entry = (ua_entry.compression_method or "").strip().lower() == "oodle"
            if uexp_entry is None and ua_entry.uncompressed_size > _PEEK_HEADER_BYTES:
                head = read_pak_entry_bytes(
                    pinfo, ua_entry, file_obj=fp, max_bytes=_PEEK_HEADER_BYTES
                )
                if head is None:
                    if is_oodle_entry:
                        pak_oodle_fail_count += 1
                    continue
                ths = peek_uasset_total_header_size(head)
                if ths is not None and len(head) < ths <= min(ua_entry.uncompressed_size, 2 * 1024 * 1024):
                    head = read_pak_entry_bytes(
                        pinfo, ua_entry, file_obj=fp, max_bytes=ths
                    )
                    if head is None:
                        if is_oodle_entry:
                            pak_oodle_fail_count += 1
                        continue
                if _header_definitely_lacks_tokens(
                    head, ua_entry.uncompressed_size, (b"DataTable", b"StrProperty")
                ):
                    continue
                ua_bytes = (
                    head
                    if len(head) >= ua_entry.uncompressed_size
                    else read_pak_entry_bytes(pinfo, ua_entry, file_obj=fp)
                )
            else:
                ua_bytes = read_pak_entry_bytes(pinfo, ua_entry, file_obj=fp)

            if not ua_bytes:
                if ua_bytes is None and is_oodle_entry:
                    pak_oodle_fail_count += 1
                continue
            if b"DataTable" not in ua_bytes or b"StrProperty" not in ua_bytes:
                continue

            uexp_bytes: Optional[bytes] = None
            if uexp_entry is not None:
                uexp_bytes = read_pak_entry_bytes(pinfo, uexp_entry, file_obj=fp)
                if uexp_bytes is None:
                    if (uexp_entry.compression_method or "").strip().lower() == "oodle":
                        pak_oodle_fail_count += 1
                    continue

            result.scanned_assets += 1
            parsed_dt = parse_datatable_uasset_pair(
                ua_bytes,
                uexp_bytes=uexp_bytes,
                uasset_path=ua_entry.path.replace("\\", "/").lstrip("/"),
                uexp_path=uexp_entry.path.replace("\\", "/").lstrip("/") if uexp_entry else None,
                source_pak=pinfo.container_path,
                pak_version=pinfo.version,
                apply_filters=True,
            )
            if parsed_dt is None or not parsed_dt.fields:
                continue
            if any(
                is_translatable_value(
                    f"{f.row_name}.{f.clean_field_name}", f.value
                )
                for f in parsed_dt.fields
            ):
                result.assets.append(parsed_dt)
    finally:
        for fp in pak_handles.values():
            try:
                fp.close()
            except OSError:
                pass

    if pak_oodle_fail_count > 0:
        result.warnings.append(
            f"تحذير Oodle: تعذر فك ضغط {pak_oodle_fail_count} أصل مضغوط بـ Oodle داخل .pak "
            "لعدم توفر مفكك Oodle متوافق (ثبّت pyooz أو ضع oo2core_*_win64.dll في assets/oodle/ "
            "أو فعّل LINGOFORGE_ALLOW_GAME_OODLE_DLL=1)."
        )

    # مسح حاويات IoStore (.utoc/.ucas) لأصول UDataTable القياسية
    resolved_iostore: List[IoStoreContainer] = []
    if iostore_containers is not None:
        resolved_iostore = [
            c for c in iostore_containers if c.ucas_present and (not c.encrypted or c.index_decrypted)
        ]
    else:
        for upath in filtered_utoc_files:
            cont = parse_iostore_container(
                upath,
                aes_key=effective_aes_key,
                auto_resolve_key=True,
                exe_path=exe_path,
            )
            if cont is not None and cont.ucas_present and (not cont.encrypted or cont.index_decrypted):
                resolved_iostore.append(cont)

    resolved_iostore.sort(key=lambda c: pak_patch_priority(c.utoc_path))
    latest_io_dt: Dict[str, Tuple[IoStoreContainer, IoStoreEntry, Optional[IoStoreEntry]]] = {}
    for cont in resolved_iostore:
        io_by_low = {
            e.path.replace("\\", "/").lstrip("/").lower(): e for e in cont.entries
        }
        for norm_low, io_entry in io_by_low.items():
            if not norm_low.endswith(".uasset") or norm_low in latest_packed_by_low or _is_ignored_datatable_path(norm_low):
                continue
            uexp_entry = io_by_low.get(norm_low[:-7] + ".uexp")
            latest_io_dt[norm_low] = (cont, io_entry, uexp_entry)

    for cont in resolved_iostore:
        io_keys = [nk for nk, (c, _, _) in latest_io_dt.items() if c is cont]
        if not io_keys:
            continue
        with ExitStack() as io_stack:
            io_handles = _open_ucas_handles(cont, io_stack)
            if not any(h is not None for h in io_handles):
                continue
            for norm_low in sorted(io_keys):
                _, ua_ent, uexp_ent = latest_io_dt[norm_low]
                if ua_ent.uncompressed_size > _MAX_DATATABLE_UASSET_BYTES:
                    continue
                ua_bytes = read_iostore_entry_bytes(cont, ua_ent, partition_handles=io_handles)
                if not ua_bytes or b"DataTable" not in ua_bytes or b"StrProperty" not in ua_bytes:
                    continue
                uexp_bytes = None
                if uexp_ent is not None:
                    uexp_bytes = read_iostore_entry_bytes(cont, uexp_ent, partition_handles=io_handles)
                    if uexp_bytes is None:
                        continue
                result.scanned_assets += 1
                parsed_dt = parse_datatable_uasset_pair(
                    ua_bytes,
                    uexp_bytes=uexp_bytes,
                    uasset_path=ua_ent.path.replace("\\", "/").lstrip("/"),
                    uexp_path=uexp_ent.path.replace("\\", "/").lstrip("/") if uexp_ent else None,
                    source_pak=cont.utoc_path,
                    pak_version=8,
                    apply_filters=True,
                )
                if parsed_dt is None or not parsed_dt.fields:
                    continue
                if any(
                    is_translatable_value(
                        f"{f.row_name}.{f.clean_field_name}", f.value
                    )
                    for f in parsed_dt.fields
                ):
                    result.assets.append(parsed_dt)

    # مسح الأصول المفكوكة على القرص فقط إذا لم تكن مغطاة في الحزم أو IoStore
    for rel_low in sorted(loose_by_low):
        if (
            not rel_low.endswith(".uasset")
            or rel_low in latest_packed_by_low
            or rel_low in latest_io_dt
        ):
            continue
        ua_full = loose_by_low[rel_low]
        try:
            if os.path.getsize(ua_full) > _MAX_DATATABLE_UASSET_BYTES:
                continue
            with open(ua_full, "rb") as f:
                ua_bytes = f.read()
        except OSError:
            continue

        if b"DataTable" not in ua_bytes or b"StrProperty" not in ua_bytes:
            continue

        uexp_full = loose_by_low.get(rel_low[:-7] + ".uexp")
        uexp_bytes = None
        if uexp_full:
            try:
                with open(uexp_full, "rb") as f:
                    uexp_bytes = f.read()
            except OSError:
                continue

        result.scanned_assets += 1
        rel_ua = os.path.relpath(ua_full, abs_dir).replace(os.sep, "/")
        rel_uexp = os.path.relpath(uexp_full, abs_dir).replace(os.sep, "/") if uexp_full else None
        parsed_dt = parse_datatable_uasset_pair(
            ua_bytes,
            uexp_bytes=uexp_bytes,
            uasset_path=rel_ua,
            uexp_path=rel_uexp,
            source_pak=None,
            pak_version=8,
            apply_filters=True,
        )
        if parsed_dt is None or not parsed_dt.fields:
            continue
        if any(
            is_translatable_value(
                f"{f.row_name}.{f.clean_field_name}", f.value
            )
            for f in parsed_dt.fields
        ):
            result.assets.append(parsed_dt)

    if result.assets:
        _classify_datatable_text_render_rows(
            resolved_paks=resolved_paks,
            loose_by_low=loose_by_low,
            datatable_assets=result.assets,
            abs_dir=abs_dir,
            resolved_iostore=resolved_iostore,
        )

    with _DATATABLE_CACHE_LOCK:
        _DATATABLE_CACHE[cache_key] = DataTableScanResult(
            assets=list(result.assets),
            scanned_assets=result.scanned_assets,
            warnings=list(result.warnings),
        )
        _DATATABLE_CACHE.move_to_end(cache_key)
        while len(_DATATABLE_CACHE) > _DATATABLE_CACHE_MAX:
            _DATATABLE_CACHE.popitem(last=False)

    return result
