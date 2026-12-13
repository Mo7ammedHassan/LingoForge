# -*- coding: utf-8 -*-
"""مستخرج نصوص FText الثنائية وUStringTable من أصول Unreal Engine المطبوخة (.uasset / .uexp / .umap)."""

from collections import OrderedDict
from contextlib import ExitStack
from dataclasses import dataclass, field
import hashlib
import mmap
import os
import re
import struct
import threading
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from engines.unreal.aes_finder import get_registered_game_aes_key
from engines.unreal.detector import find_unreal_layout
from engines.unreal.font_patcher import (
    parse_uasset_property_tag,
    parse_uasset_summary_and_names,
    peek_uasset_total_header_size,
)
from engines.unreal.uasset_datatable import (
    _classify_language_field,
    clean_ue_struct_field_name,
)
from engines.unreal.iostore_parser import (
    IoStoreContainer,
    _open_ucas_handles,
    iter_iostore_entry_chunks,
    parse_iostore_container,
    read_iostore_entry_bytes,
)
from engines.unreal.pak_parser import (
    UASSET_MAGIC_BYTES,
    PakEntry,
    PakInfo,
    inspect_uasset_bytes,
    is_oodle_available,
    iter_pak_entry_chunks,
    pak_patch_priority,
    parse_pak_header_and_entries,
    read_pak_entry_bytes,
)


_GUID_KEY_RE = re.compile(rb"\x21\x00\x00\x00([0-9A-F]{32})\x00")
_KISMET_TEXTCONST_RE = re.compile(rb"\x29\x01[\x1f\x34]")
_CUSTOM_FTEXT_BASE_HDR_RE = re.compile(rb"[\x00-\x3f]\x00\x00\x00\x00")
_CUSTOM_KEY_STR_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.\-:]{2,95}$")
_HEX32_KEY_STR_RE = re.compile(r"^[0-9A-F]{32}$")
_PKG_NS_SUFFIX_RE = re.compile(r"(?:\s*\[[0-9A-Fa-f]{32}\])+\s*$")
_FTEXT_NON_KEY_TOKENS = frozenset({
    "None",
    "StrProperty",
    "TextProperty",
    "NameProperty",
    "IntProperty",
    "FloatProperty",
    "DoubleProperty",
    "BoolProperty",
    "ObjectProperty",
    "StructProperty",
    "ArrayProperty",
    "MapProperty",
    "SetProperty",
    "EnumProperty",
    "ByteProperty",
    "SoftObjectProperty",
    "BlueprintGeneratedClass",
    "WidgetBlueprintGeneratedClass",
    "DataTable",
    "UserWidget",
    "TextBlock",
    "RichTextBlock",
})
_MAX_FSTRING_CHARS = 16384
_STREAM_UASSET_THRESHOLD_BYTES = 64 * 1024 * 1024
_MAX_COMPANION_HEADER_BYTES = 64 * 1024 * 1024
_STREAM_CHUNK_BYTES = 16 * 1024 * 1024
_STREAM_OVERLAP_BYTES = 64 * 1024

_PURE_MEDIA_UASSET_CLASSES = frozenset({
    "Texture2D",
    "TextureCube",
    "Texture2DArray",
    "VolumeTexture",
    "TextureRenderTarget2D",
    "LightMapTexture2D",
    "ShadowMapTexture2D",
    "StaticMesh",
    "SkeletalMesh",
    "Skeleton",
    "PhysicsAsset",
    "AnimSequence",
    "AnimMontage",
    "AnimComposite",
    "BlendSpace",
    "BlendSpace1D",
    "AimOffsetBlendSpace",
    "Material",
    "MaterialInstanceConstant",
    "MaterialFunction",
    "MaterialParameterCollection",
    "PhysicalMaterial",
    "FontFace",
    "FontBulkData",
    "NiagaraSystem",
    "NiagaraEmitter",
    "ParticleSystem",
    "CurveFloat",
    "CurveVector",
    "CurveLinearColor",
    "MediaSource",
    "FileMediaSource",
    "AkAudioEvent",
    "AkAudioBank",
    "BodySetup",
    "NavCollision",
    "MorphTarget",
    "VectorFieldStatic",
    "SubsurfaceProfile",
})
_AUDIO_MEDIA_UASSET_CLASSES = frozenset({"SoundWave", "SoundCue"})
_TEXT_OR_SUBTITLE_MARKERS = (
    b"Subtitles",
    b"Subtitle",
    b"TextProperty",
    b"StringTable",
    b"Localized",
)
_UASSET_FTEXT_HEADER_INDICATORS = (
    b"TextProperty",
    b"StringTable",
    b"Subtitles",
    b"Subtitle",
    b"Dialogue",
    b"Dialog",
    b"Function",
    b"LevelScriptBlueprint",
    b"WidgetBlueprintGeneratedClass",
    b"UserWidget",
    b"TextBlock",
    b"RichTextBlock",
    b"TextRenderComponent",
)
_LARGE_UMAP_TEXT_INDICATORS = (
    b"TextProperty",
    b"StringTable",
    b"Subtitles",
    b"Subtitle",
    b"TextRenderComponent",
    b"WidgetBlueprintGeneratedClass",
    b"UserWidget",
    b"TextBlock",
    b"RichTextBlock",
)

_UASSET_FTEXT_CACHE_LOCK = threading.Lock()
_UASSET_FTEXT_CACHE: "OrderedDict[Tuple, UassetFTextResult]" = OrderedDict()
_UASSET_FTEXT_CACHE_MAX = 4


def clear_uasset_ftext_cache() -> None:
    """مسح ذاكرة التخزين المؤقت لاستخراج نصوص FText من أصول Unreal."""
    with _UASSET_FTEXT_CACHE_LOCK:
        _UASSET_FTEXT_CACHE.clear()


@dataclass
class UassetFTextEntry:
    """مدخل نصي (FText أو StringTable) مستخرج من أصل Unreal مطبوخ."""

    namespace: str
    key: str
    source: str
    asset_path: str
    flags: int = 0
    is_text_render: bool = False


@dataclass
class UassetFTextResult:
    """نتيجة استخراج نصوص FText من أصول المشروع المطبوخة."""

    entries: List[UassetFTextEntry] = field(default_factory=list)
    scanned_assets: int = 0
    matched_assets: int = 0
    skipped_enums: int = 0
    warnings: List[str] = field(default_factory=list)


def strip_package_namespace(namespace: str) -> str:
    """إزالة لاحقة GUID الخاصة بنطاق الحزمة [32-HEX] من Namespace."""
    if not namespace:
        return ""
    return _PKG_NS_SUFFIX_RE.sub("", namespace).strip()


def _read_strict_fstring(data: bytes, offset: int) -> Optional[Tuple[str, int]]:
    """قراءة FString بصرامة مع التحقق من الطول ومحرف النهاية NULL وعدم وجود رموز تحكم."""
    if offset + 4 > len(data):
        return None
    length = struct.unpack_from("<i", data, offset)[0]
    pos = offset + 4
    if length == 0:
        return "", pos
    if length > 0:
        if length > _MAX_FSTRING_CHARS or pos + length > len(data):
            return None
        raw = data[pos : pos + length]
        if raw[-1] != 0:
            return None
        try:
            text = raw[:-1].decode("utf-8")
        except UnicodeDecodeError:
            return None
        end = pos + length
    else:
        char_count = -length
        if char_count > _MAX_FSTRING_CHARS or pos + char_count * 2 > len(data):
            return None
        raw = data[pos : pos + char_count * 2]
        if raw[-2:] != b"\x00\x00":
            return None
        try:
            text = raw[:-2].decode("utf-16-le")
        except UnicodeDecodeError:
            return None
        end = pos + char_count * 2

    if any(ord(ch) < 0x20 and ch not in "\r\n\t" for ch in text):
        return None
    return text, end


def _parse_ftext_header_before_key(data: bytes, kpos: int) -> Optional[Tuple[str, int]]:
    """تحليل Flags وHistoryType=0 وNamespace FString (ASCII أو UTF-16) قبل مفتاح FText مباشرة."""
    # الحالة 1: Namespace فارغ بطول 0 (Flags[4] + HistoryType=0[1] + len=0[4])
    if kpos >= 9 and data[kpos - 4 : kpos] == b"\x00\x00\x00\x00" and data[kpos - 5] == 0:
        flags = struct.unpack_from("<I", data, kpos - 9)[0]
        if flags <= 0x3F and not (flags & 0x02):
            return "", flags

    # الحالة 2: Namespace فارغ بطول 1 (Flags[4] + HistoryType=0[1] + len=1[4] + '\0'[1])
    if kpos >= 10 and data[kpos - 5 : kpos] == b"\x01\x00\x00\x00\x00" and data[kpos - 6] == 0:
        flags = struct.unpack_from("<I", data, kpos - 10)[0]
        if flags <= 0x3F and not (flags & 0x02):
            return "", flags

    # الحالة 3: Namespace ASCII/UTF-8 غير فارغ ينتهي بـ NULL قبل kpos مباشرة
    if kpos >= 11 and data[kpos - 1] == 0:
        max_back = min(192, kpos - 8)
        for back in range(2, max_back):
            cand_pos = kpos - back
            if cand_pos < 9:
                break
            cand_len = struct.unpack_from("<i", data, cand_pos - 4)[0]
            if cand_len != back:
                continue
            if data[cand_pos - 5] != 0:
                continue
            flags = struct.unpack_from("<I", data, cand_pos - 9)[0]
            if flags > 0x3F or (flags & 0x02):
                continue
            ns_bytes = data[cand_pos : kpos - 1]
            if all(0x20 <= b <= 0x7E for b in ns_bytes):
                return ns_bytes.decode("ascii"), flags

    # الحالة 4: Namespace UTF-16-LE غير فارغ ينتهي بـ \x00\x00 (طول سالب)
    if kpos >= 13 and data[kpos - 2 : kpos] == b"\x00\x00":
        max_back = min(384, kpos - 8)
        for back in range(4, max_back, 2):
            cand_pos = kpos - back
            if cand_pos < 9:
                break
            cand_len = struct.unpack_from("<i", data, cand_pos - 4)[0]
            if cand_len != -(back // 2):
                continue
            if data[cand_pos - 5] != 0:
                continue
            flags = struct.unpack_from("<I", data, cand_pos - 9)[0]
            if flags > 0x3F or (flags & 0x02):
                continue
            try:
                ns_text = data[cand_pos : kpos - 2].decode("utf-16-le")
            except UnicodeDecodeError:
                continue
            if ns_text and not any(ord(ch) < 0x20 for ch in ns_text):
                return ns_text, flags

    return None


def _read_kismet_string_expr(data: bytes, offset: int) -> Optional[Tuple[str, int]]:
    """قراءة معامل نصي داخل بايت كود Kismet Blueprint (EX_StringConst=0x1F أو EX_UnicodeStringConst=0x34)."""
    if offset >= len(data):
        return None
    opcode = data[offset]
    pos = offset + 1
    if opcode == 0x1F:
        end = data.find(b"\x00", pos, min(len(data), pos + _MAX_FSTRING_CHARS))
        if end == -1:
            return None
        try:
            text = data[pos:end].decode("utf-8")
        except UnicodeDecodeError:
            return None
        next_pos = end + 1
    elif opcode == 0x34:
        max_end = min(len(data) - 1, pos + _MAX_FSTRING_CHARS * 2)
        end = -1
        cur = pos
        while cur < max_end:
            if data[cur] == 0 and data[cur + 1] == 0:
                end = cur
                break
            cur += 2
        if end == -1:
            return None
        try:
            text = data[pos:end].decode("utf-16-le")
        except UnicodeDecodeError:
            return None
        next_pos = end + 2
    else:
        return None

    if any(ord(ch) < 0x20 and ch not in "\r\n\t" for ch in text):
        return None
    return text, next_pos


def _is_valid_custom_ftext_key(key: str, ns: str) -> bool:
    """التحقق الصارم من صلاحية مفتاح FText المخصص لمنع استخراج السلاسل العشوائية كـ BADKEY."""
    if not key or len(key) > 128:
        return False
    if _HEX32_KEY_STR_RE.match(key):
        return True
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in key):
        return False
    if not _CUSTOM_KEY_STR_RE.match(key) or key in _FTEXT_NON_KEY_TOKENS:
        return False
    if any(sep in key for sep in ("_", ".", "-", ":")):
        return True
    return bool(ns.strip())


def _extract_multilang_datatable_ftexts(
    uasset_bytes: Optional[bytes],
    uexp_bytes: Optional[bytes],
    asset_path: str,
) -> Optional[List[UassetFTextEntry]]:
    """استخراج نصوص FText للعمود الإنجليزي فقط من جداول UDataTable متعددة اللغات."""
    if not uasset_bytes:
        return None
    summary = parse_uasset_summary_and_names(uasset_bytes)
    if summary is None:
        return None
    names = [n["name"] for n in summary.get("names", [])]
    if not names:
        return None

    has_en = False
    has_sibling = False
    for raw_name in names:
        cls = _classify_language_field(clean_ue_struct_field_name(raw_name))
        if cls == "en":
            has_en = True
        elif cls == "sibling":
            has_sibling = True
        if has_en and has_sibling:
            break
    if not (has_en and has_sibling):
        return None

    if uexp_bytes is not None:
        buf = uexp_bytes[:-4] if len(uexp_bytes) >= 4 and uexp_bytes.endswith(UASSET_MAGIC_BYTES) else uexp_bytes
        pos = 0
        limit = len(buf)
    else:
        buf = uasset_bytes
        pos = int(summary.get("total_header_size") or 0)
        limit = len(buf)

    if pos < 0 or pos >= limit:
        return None

    file_ver_ue4 = int(summary.get("file_version_ue4") or 0)
    file_ver_ue5 = int(summary.get("file_version_ue5") or 0)
    while True:
        tag = parse_uasset_property_tag(
            buf,
            pos,
            limit,
            names,
            file_version_ue5=file_ver_ue5,
            file_version_ue4=file_ver_ue4,
        )
        if tag is None:
            return None
        pos = tag["next_pos"]
        if tag["name"] == "None":
            break

    if pos + 4 > limit:
        return None
    has_guid = struct.unpack_from("<i", buf, pos)[0]
    if has_guid not in (0, 1):
        return None
    pos += 4 + (16 if has_guid == 1 else 0)
    if pos + 4 > limit:
        return None
    row_count = struct.unpack_from("<i", buf, pos)[0]
    pos += 4
    if not (0 <= row_count <= 500_000):
        return None

    entries: List[UassetFTextEntry] = []
    seen_local: Set[Tuple[str, str]] = set()
    for _ in range(row_count):
        if pos + 8 > limit:
            return None
        ni, _nn = struct.unpack_from("<ii", buf, pos)
        if not (0 <= ni < len(names)):
            return None
        pos += 8
        while True:
            tag = parse_uasset_property_tag(
                buf,
                pos,
                limit,
                names,
                file_version_ue5=file_ver_ue5,
                file_version_ue4=file_ver_ue4,
            )
            if tag is None:
                return None
            pos = tag["next_pos"]
            if tag["name"] == "None":
                break
            lang_cls = _classify_language_field(clean_ue_struct_field_name(tag["name"]))
            if lang_cls == "sibling":
                continue
            val_slice = buf[tag["val_start"] : tag["val_end"]]
            for item in extract_ftexts_from_uasset_blob(val_slice, asset_path=asset_path):
                pair = (item.namespace, item.key)
                if pair not in seen_local:
                    seen_local.add(pair)
                    entries.append(item)

    return entries


def _extract_uasset_ftexts_dispatch(
    blob: bytes,
    ua_bytes: Optional[bytes],
    primary_cls: Optional[str],
    is_uexp: bool,
    asset_path: str,
) -> List[UassetFTextEntry]:
    """اختيار استخراج DataTable متعدد اللغات عند انطباقه، وإلا المسح العام لنصوص FText."""
    if primary_cls == "DataTable" and ua_bytes is not None:
        filtered = _extract_multilang_datatable_ftexts(
            ua_bytes,
            blob if is_uexp else None,
            asset_path=asset_path,
        )
        if filtered is not None:
            return filtered
    return extract_ftexts_from_uasset_blob(blob, asset_path=asset_path)


def extract_ftexts_from_uasset_blob(
    data: bytes,
    asset_path: str = "",
) -> List[UassetFTextEntry]:
    """استخراج مدخلات FText (ETextHistoryType::Base وBlueprint EX_TextConst) من بايتات أصل Unreal."""
    if data is None or len(data) < 24:
        return []

    entries: List[UassetFTextEntry] = []
    seen_local: Set[Tuple[str, str]] = set()

    for m in _GUID_KEY_RE.finditer(data):
        parsed_src = _read_strict_fstring(data, m.end())
        if parsed_src is None:
            continue
        src_text, _ = parsed_src
        if not src_text.strip():
            continue

        hdr = _parse_ftext_header_before_key(data, m.start())
        if hdr is None:
            continue
        ns, flags = hdr
        key = m.group(1).decode("ascii")
        if (ns, key) not in seen_local:
            seen_local.add((ns, key))
            entries.append(
                UassetFTextEntry(
                    namespace=ns,
                    key=key,
                    source=src_text,
                    asset_path=asset_path,
                    flags=flags,
                )
            )

    # استخراج مدخلات ETextHistoryType::Base ذات مفاتيح نصية مخصصة (غير 32-HEX GUID) مثل UI_Play / Quest_01
    for m in _CUSTOM_FTEXT_BASE_HDR_RE.finditer(data):
        hdr_off = m.start()
        flags = struct.unpack_from("<I", data, hdr_off)[0]
        if flags > 0x3F or (flags & 0x02):
            continue
        ns_parsed = _read_strict_fstring(data, hdr_off + 5)
        if ns_parsed is None:
            continue
        ns, key_off = ns_parsed
        if len(ns) > 192 or any(ord(ch) < 0x20 for ch in ns):
            continue
        key_parsed = _read_strict_fstring(data, key_off)
        if key_parsed is None:
            continue
        key, src_off = key_parsed
        if _HEX32_KEY_STR_RE.match(key):
            continue
        if not _is_valid_custom_ftext_key(key, ns):
            continue
        src_parsed = _read_strict_fstring(data, src_off)
        if src_parsed is None:
            continue
        src_text, _ = src_parsed
        if not src_text.strip() or not any(ch.isalpha() for ch in src_text):
            continue
        if (ns, key) not in seen_local:
            seen_local.add((ns, key))
            entries.append(
                UassetFTextEntry(
                    namespace=ns,
                    key=key,
                    source=src_text,
                    asset_path=asset_path,
                    flags=flags,
                )
            )

    # استخراج نصوص Blueprint VM من نوع EX_TextConst (0x29) + EBlueprintTextLiteralType::LocalizedText (0x01)
    for m in _KISMET_TEXTCONST_RE.finditer(data):
        src_parsed = _read_kismet_string_expr(data, m.start() + 2)
        if src_parsed is None:
            continue
        src_text, pos2 = src_parsed
        if not src_text.strip():
            continue

        key_parsed = _read_kismet_string_expr(data, pos2)
        if key_parsed is None:
            continue
        key, pos3 = key_parsed

        ns_parsed = _read_kismet_string_expr(data, pos3)
        if ns_parsed is None:
            continue
        ns, _ = ns_parsed
        if len(ns) > 192 or any(ord(ch) < 0x20 for ch in ns):
            continue
        if not _is_valid_custom_ftext_key(key, ns):
            continue

        if (ns, key) not in seen_local:
            seen_local.add((ns, key))
            entries.append(
                UassetFTextEntry(
                    namespace=ns,
                    key=key,
                    source=src_text,
                    asset_path=asset_path,
                    flags=0,
                )
            )

    return entries


def _get_uasset_primary_class(uasset_bytes: Optional[bytes]) -> Optional[str]:
    """استخراج اسم الصنف الرئيسي للأصل من ترويسة .uasset."""
    if not uasset_bytes:
        return None
    parsed = parse_uasset_summary_and_names(uasset_bytes)
    if not parsed:
        return None
    exports = parsed.get("exports") or []
    imports = parsed.get("imports") or []
    if not exports or not imports:
        return None
    cls_idx = exports[0].get("class_index", 0)
    if cls_idx >= 0:
        return None
    imp_idx = -cls_idx - 1
    if not (0 <= imp_idx < len(imports)):
        return None
    return imports[imp_idx].get("object_name")


def _is_user_defined_enum_uasset(uasset_bytes: Optional[bytes]) -> bool:
    """التحقق مما إذا كان الأصل يعود إلى UserDefinedEnum (أسماء حالات برمجية غير مترجمة)."""
    return _get_uasset_primary_class(uasset_bytes) == "UserDefinedEnum"


def _is_ignored_project_asset_path(norm_lower_path: str) -> bool:
    """استثناء ملفات المحرك والبيانات المبنية وملفات التعديل العربية من المسح."""
    p = norm_lower_path.replace("\\", "/").lstrip("/")
    if p.startswith("engine/") or "/engine/plugins/" in p:
        return True
    if "/localization/arabicfonts/" in p or "/localization/arabicoverride" in p:
        return True
    if p.endswith(("_builtdata.uexp", "_builtdata.uasset")):
        return True
    return False


def _add_unique_entry(
    out_entries: List[UassetFTextEntry],
    seen: Set[Tuple[str, str]],
    entry: UassetFTextEntry,
    entry_by_pair: Optional[Dict[Tuple[str, str], UassetFTextEntry]] = None,
) -> bool:
    pair = (entry.namespace, entry.key)
    if pair in seen:
        if entry_by_pair is not None and not entry.is_text_render:
            prev = entry_by_pair.get(pair)
            if prev is not None:
                prev.is_text_render = False
        return False
    seen.add(pair)
    if entry_by_pair is not None:
        entry_by_pair[pair] = entry
    out_entries.append(entry)
    return True


def _is_pure_text_render_header(hdr_bytes: Optional[bytes]) -> bool:
    """التحقق مما إذا كان الأصل يخص UTextRenderComponent ثلاثي الأبعاد وليس واجهة UMG."""
    if not hdr_bytes or b"TextRenderComponent" not in hdr_bytes:
        return False
    return not any(
        m in hdr_bytes
        for m in (b"WidgetBlueprintGeneratedClass", b"UserWidget", b"TextBlock", b"RichTextBlock")
    )


def _should_skip_media_uasset(
    primary_cls: Optional[str],
    ua_bytes: Optional[bytes],
) -> bool:
    """تحديد هل يمكن تخطي أصل وسائط بحت بأمان دون تفويت ترجمات SoundWave أو StringTable."""
    if primary_cls is None or ua_bytes is None:
        return False
    if b"StringTable" in ua_bytes or b"TextProperty" in ua_bytes:
        return False
    if primary_cls in _PURE_MEDIA_UASSET_CLASSES:
        return True
    if primary_cls in _AUDIO_MEDIA_UASSET_CLASSES:
        return not any(marker in ua_bytes for marker in _TEXT_OR_SUBTITLE_MARKERS)
    return False


_ZEN_KEEP_MARKERS = (
    b"TextProperty",
    b"StringTable",
    b"WidgetBlueprintGeneratedClass",
    b"UserWidget",
    b"WidgetTree",
    b"TextBlock",
    b"RichTextBlock",
    b"DataTable",
    b"DataAsset",
    b"PrimaryDataAsset",
    b"StructProperty",
    b"ArrayProperty",
    b"MapProperty",
    b"BlueprintGeneratedClass",
    b"Subtitles",
    b"Subtitle",
    b"Localized",
    b"Dialogue",
    b"Dialog",
    b"Quest",
    b"Item",
)
_ZEN_PURE_MEDIA_MARKERS = (
    b"Texture2D",
    b"TextureCube",
    b"Texture2DArray",
    b"VolumeTexture",
    b"StaticMesh",
    b"SkeletalMesh",
    b"Skeleton",
    b"PhysicsAsset",
    b"AnimSequence",
    b"AnimMontage",
    b"AnimComposite",
    b"BlendSpace",
    b"MaterialInstanceConstant",
    b"MaterialFunction",
    b"NiagaraSystem",
    b"NiagaraEmitter",
    b"ParticleSystem",
    b"SoundWave",
    b"SoundCue",
)


def _get_zen_header_slice(blob: bytes) -> Tuple[bytes, int]:
    """استخراج شريحة الترويسة لأصل Zen في UE4.26–4.27 (FPackageSummary) وUE5+ (FZenPackageSummary)."""
    n = len(blob)
    if n >= 48 and not blob.startswith(UASSET_MAGIC_BYTES):
        # UE 5.0+ FZenPackageSummary: bHasVersioningInfo (uint32 in 0/1 at +0) + HeaderSize (uint32 at +4)
        ver_flag, header_size = struct.unpack_from("<II", blob, 0)
        if ver_flag in (0, 1) and 48 <= header_size <= n:
            return blob[:header_size], header_size

        # UE 4.26–4.27 FPackageSummary: Name(8) + SourceName(8) + PackageFlags(4) + CookedHeaderSize(4 at +20)
        cooked_hdr_sz, nm_off, nm_sz = struct.unpack_from("<III", blob, 20)
        if 48 <= cooked_hdr_sz <= n and nm_off >= 48 and nm_off + nm_sz <= cooked_hdr_sz:
            return blob[:cooked_hdr_sz], cooked_hdr_sz
    return blob[: min(n, 65536)], 0


def _should_skip_zen_media_header(head_bytes: bytes, full_size: Optional[int] = None) -> bool:
    """فحص سريع لبداية أصل Zen لتخطي أصول الوسائط البحتة فقط دون تفويت DataAssets المحتوية على FText."""
    if not head_bytes:
        return False
    if head_bytes.startswith(UASSET_MAGIC_BYTES):
        cls = _get_uasset_primary_class(head_bytes)
        return _should_skip_media_uasset(cls, head_bytes)

    # إن احتوى المقطع المقروء بالفعل على FText أو أصل صغير (< 64 KB)، لا نتخطاه أبداً
    if _GUID_KEY_RE.search(head_bytes) or _KISMET_TEXTCONST_RE.search(head_bytes):
        return False
    effective_size = full_size if full_size is not None else len(head_bytes)
    if effective_size <= 65536 and len(head_bytes) >= effective_size:
        return False

    hdr_slice, _ = _get_zen_header_slice(head_bytes)
    if any(tok in hdr_slice for tok in _ZEN_KEEP_MARKERS):
        return False
    # DataAsset غير مُصدّر النوع غالباً يستورد /Script/... مع Texture2D أيقونة فقط بدون ترويسة Texture2D أساسية:
    # نتخطى فقط عند وجود نوع وسائط صريح بدون مؤشرات بيانات/خصائص، وبشرط وجود تصدير/حجم كبير أو مسار وسائط واضح
    if any(tok in hdr_slice for tok in _ZEN_PURE_MEDIA_MARKERS):
        # إن احتوت الترويسة على علامات خصائص مهيكلة غير مكتوبة في _ZEN_KEEP_MARKERS نتجنب التخطي
        if b"Property" in hdr_slice or b"Description" in hdr_slice or b"DisplayName" in hdr_slice:
            return False
        return True
    return False


def _detect_zen_primary_class(blob: bytes) -> Optional[str]:
    """تمييز UserDefinedEnum و StringTable في حزم Zen (UE5 IoStore)."""
    if not blob or len(blob) < 48 or blob.startswith(UASSET_MAGIC_BYTES):
        return None
    hdr_slice, _ = _get_zen_header_slice(blob)
    if (
        b"UserDefinedEnum" in hdr_slice
        and b"DisplayNameMap" in hdr_slice
        and not any(tok in hdr_slice for tok in (b"Blueprint", b"Widget", b"DataTable"))
    ):
        return "UserDefinedEnum"
    if (
        b"StringTable" in hdr_slice
        and not any(tok in hdr_slice for tok in (b"Blueprint", b"Widget"))
    ):
        return "StringTable"
    return None


def _extract_zen_string_table_entries(blob: bytes) -> Tuple[str, List[Tuple[str, str]]]:
    """استخراج أزواج UStringTable من حزمة Zen (.uasset داخل IoStore)."""
    from engines.unreal.pak_parser import _try_extract_fstring_table

    _, header_size = _get_zen_header_slice(blob)
    if 48 <= header_size < len(blob):
        ns, entries = _try_extract_fstring_table(blob[header_size:])
        if entries:
            return ns, entries
    return _try_extract_fstring_table(blob)


def _scan_streamed_chunks(
    chunks: Iterable[bytes],
    asset_path: str,
    primary_cls: Optional[str],
    result: UassetFTextResult,
    seen_pairs: Set[Tuple[str, str]],
) -> None:
    """مسح شرائح متداخلة من أصل ضخم واستخراج FText دون تحميله كاملاً في الذاكرة."""
    saw_chunk = False
    matched_here = False
    for chunk in chunks:
        if chunk is None or len(chunk) < 24:
            continue
        if not saw_chunk:
            saw_chunk = True
            result.scanned_assets += 1
        if _GUID_KEY_RE.search(chunk) or _KISMET_TEXTCONST_RE.search(chunk) or _CUSTOM_FTEXT_BASE_HDR_RE.search(chunk):
            if primary_cls == "UserDefinedEnum":
                result.skipped_enums += 1
                return
            for item in extract_ftexts_from_uasset_blob(chunk, asset_path=asset_path):  # type: ignore[arg-type]
                if _add_unique_entry(result.entries, seen_pairs, item):
                    matched_here = True
    if matched_here:
        result.matched_assets += 1


def _iter_loose_file_chunks(
    file_path: str,
    chunk_bytes: int = _STREAM_CHUNK_BYTES,
    overlap_bytes: int = _STREAM_OVERLAP_BYTES,
) -> Iterator[bytes]:
    """قراءة ملف أصل ضخم على القرص عبر mmap (أو شرائح متداخلة احتياطياً) مع ضمان الإغلاق."""
    try:
        with open(file_path, "rb") as f:
            mm_obj: Optional[mmap.mmap] = None
            try:
                mm_obj = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
                yield mm_obj  # type: ignore[misc]
                return
            except (OSError, ValueError):
                pass
            finally:
                if mm_obj is not None:
                    try:
                        mm_obj.close()
                    except Exception:
                        pass

            f.seek(0)
            chunk_sz = max(64, int(chunk_bytes))
            ov_sz = max(0, min(int(overlap_bytes), chunk_sz // 2))
            tail = b""
            while True:
                raw = f.read(chunk_sz)
                if not raw:
                    break
                window = (tail + raw) if tail else raw
                yield window
                if len(raw) < chunk_sz:
                    break
                tail = window[-ov_sz:] if ov_sz > 0 else b""
    except OSError:
        return


def _copy_ftext_result(res: UassetFTextResult) -> UassetFTextResult:
    return UassetFTextResult(
        entries=list(res.entries),
        scanned_assets=res.scanned_assets,
        matched_assets=res.matched_assets,
        skipped_enums=res.skipped_enums,
        warnings=list(res.warnings),
    )


def extract_unreal_uasset_ftexts(
    game_dir: str,
    pak_files: Optional[Sequence[str]] = None,
    pak_infos: Optional[Sequence[PakInfo]] = None,
    aes_key: Optional[bytes] = None,
    exe_path: Optional[str] = None,
    utoc_files: Optional[Sequence[str]] = None,
    iostore_containers: Optional[Sequence[IoStoreContainer]] = None,
) -> UassetFTextResult:
    """استخراج جميع نصوص FText وUStringTable للمشروع من حزم .pak وIoStore (.utoc/.ucas) والملفات المفكوكة."""
    result = UassetFTextResult()
    abs_dir = os.path.abspath(game_dir)
    layout = find_unreal_layout(abs_dir)
    if pak_files is None:
        pak_files = layout.pak_files
    if utoc_files is None:
        utoc_files = layout.utoc_files
    if exe_path is None:
        exe_path = layout.exe_path

    # جمع قائمة الأصول المفكوكة وبصماتها مسبقاً للتحقق من الكاش وتفادي تكرار المشي
    content_dir = layout.content_dir
    loose_by_low: Dict[str, str] = {}
    loose_sigs: List[Tuple[str, int, int]] = []
    if content_dir and os.path.isdir(content_dir):
        for root, dirs, files in os.walk(content_dir):
            dirs[:] = [
                d for d in sorted(dirs)
                if d.lower() not in ("paks", "arabicfonts", "__pycache__", ".git", ".arabic_translator")
                and not d.lower().startswith("arabicoverride")
            ]
            for fn in sorted(files):
                low = fn.lower()
                if low.endswith((".uexp", ".uasset", ".umap")):
                    full = os.path.join(root, fn)
                    rel = os.path.relpath(full, abs_dir).replace(os.sep, "/").lstrip("/")
                    rel_low = rel.lower()
                    if not _is_ignored_project_asset_path(rel_low):
                        loose_by_low[rel_low] = full
                        try:
                            st = os.stat(full)
                            loose_sigs.append(
                                (rel_low, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
                            )
                        except OSError:
                            loose_sigs.append((rel_low, 0, 0))

    pak_paths_for_sig = (
        [p.container_path for p in pak_infos]
        if pak_infos is not None
        else [os.path.abspath(p) for p in (pak_files or ())]
    )
    pak_sigs_list: List[Tuple[str, int, int]] = []
    for ppath in pak_paths_for_sig:
        abs_p = os.path.abspath(ppath)
        try:
            st = os.stat(abs_p)
            pak_sigs_list.append(
                (abs_p, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
            )
        except OSError:
            pak_sigs_list.append((abs_p, 0, 0))

    utoc_paths_for_sig = (
        [c.utoc_path for c in iostore_containers]
        if iostore_containers is not None
        else [os.path.abspath(p) for p in (utoc_files or ())]
    )
    iostore_sigs_list: List[Tuple[str, int, int]] = []
    for upath in utoc_paths_for_sig:
        abs_u = os.path.abspath(upath)
        for cand_p in [abs_u, os.path.splitext(abs_u)[0] + ".ucas"]:
            try:
                st = os.stat(cand_p)
                iostore_sigs_list.append(
                    (cand_p, getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), st.st_size)
                )
            except OSError:
                iostore_sigs_list.append((cand_p, 0, 0))

    effective_aes_input = aes_key or get_registered_game_aes_key(abs_dir)
    aes_sig = hashlib.sha256(effective_aes_input).hexdigest() if effective_aes_input else ""
    oodle_sig = is_oodle_available(
        pak_paths_for_sig[0] if pak_paths_for_sig else (utoc_paths_for_sig[0] if utoc_paths_for_sig else abs_dir)
    )
    cache_key = (abs_dir, tuple(pak_sigs_list), tuple(iostore_sigs_list), tuple(loose_sigs), aes_sig, oodle_sig)

    with _UASSET_FTEXT_CACHE_LOCK:
        cached = _UASSET_FTEXT_CACHE.get(cache_key)
        if cached is not None:
            _UASSET_FTEXT_CACHE.move_to_end(cache_key)
            return _copy_ftext_result(cached)

    resolved_paks: List[PakInfo] = []
    if pak_infos is not None:
        resolved_paks = list(pak_infos)
    else:
        for pak_path in sorted((os.path.abspath(p) for p in (pak_files or ())), key=pak_patch_priority, reverse=True):
            pinfo = parse_pak_header_and_entries(
                pak_path,
                aes_key=effective_aes_input,
                auto_resolve_key=True,
                exe_path=exe_path,
            )
            if pinfo is None or (pinfo.encrypted_index and not pinfo.index_decrypted):
                continue
            resolved_paks.append(pinfo)
    resolved_paks.sort(key=lambda p: pak_patch_priority(p.container_path), reverse=True)

    resolved_iostores: List[IoStoreContainer] = []
    if iostore_containers is not None:
        resolved_iostores = list(iostore_containers)
    else:
        effective_key = effective_aes_input or next((p.aes_key for p in resolved_paks if p.aes_key), None)
        for utoc_path in sorted((os.path.abspath(u) for u in (utoc_files or ())), key=pak_patch_priority, reverse=True):
            cont = parse_iostore_container(
                utoc_path,
                aes_key=effective_key,
                auto_resolve_key=True,
                exe_path=exe_path,
            )
            if cont is None or not cont.ucas_present:
                continue
            if cont.encrypted and not cont.index_decrypted:
                continue
            resolved_iostores.append(cont)
    resolved_iostores.sort(key=lambda c: pak_patch_priority(c.utoc_path), reverse=True)

    seen_pairs: Set[Tuple[str, str]] = set()
    entry_by_pair: Dict[Tuple[str, str], UassetFTextEntry] = {}
    packed_low_seen: Set[str] = set()
    overridden_stems_seen: Set[str] = set()

    # 1. مسح الأصول المطبوخة داخل حزم .pak بمقبض ملف مفتوح واحد لكل حزمة (الأحدث أولاً)
    pak_oodle_fail_count = 0
    for pinfo in resolved_paks:
        by_low: Dict[str, PakEntry] = {}
        for ent in pinfo.entries:
            norm_low = ent.path.replace("\\", "/").lstrip("/").lower()
            by_low[norm_low] = ent

        try:
            pak_fp_ctx = open(pinfo.container_path, "rb")
        except OSError:
            continue

        pak_stems: Set[str] = set()
        with pak_fp_ctx as pak_fp:
            for norm_low, entry in by_low.items():
                if norm_low in packed_low_seen:
                    continue
                stem_low = os.path.splitext(norm_low)[0]
                if stem_low in overridden_stems_seen:
                    continue
                if _is_ignored_project_asset_path(norm_low):
                    continue
                if entry.encrypted and pinfo.aes_key is None:
                    continue

                is_uexp = norm_low.endswith(".uexp")
                is_standalone_uasset = norm_low.endswith((".uasset", ".umap")) and (
                    stem_low + ".uexp" not in by_low
                )
                if not is_uexp and not is_standalone_uasset:
                    continue

                packed_low_seen.add(norm_low)
                pak_stems.add(stem_low)
                is_oodle_entry = (entry.compression_method or "").strip().lower() == "oodle"
                ua_entry = (
                    by_low.get(norm_low[:-5] + ".uasset") or by_low.get(norm_low[:-5] + ".umap")
                    if is_uexp
                    else None
                )
                ua_bytes: Optional[bytes] = None
                primary_cls: Optional[str] = None
                if (
                    ua_entry is not None
                    and ua_entry.uncompressed_size <= _MAX_COMPANION_HEADER_BYTES
                    and ((not ua_entry.encrypted) or (pinfo.aes_key is not None))
                ):
                    ua_bytes = read_pak_entry_bytes(pinfo, ua_entry, file_obj=pak_fp)
                    if ua_bytes is None and (ua_entry.compression_method or "").strip().lower() == "oodle":
                        pak_oodle_fail_count += 1
                    primary_cls = _get_uasset_primary_class(ua_bytes)
                    if _should_skip_media_uasset(primary_cls, ua_bytes):
                        continue

                prefetched_head: Optional[bytes] = None
                if (not is_uexp) and entry.uncompressed_size > 65536:
                    prefetched_head = read_pak_entry_bytes(
                        pinfo, entry, file_obj=pak_fp, max_bytes=65536
                    )
                    if prefetched_head is None:
                        if is_oodle_entry:
                            pak_oodle_fail_count += 1
                        continue
                    ths = peek_uasset_total_header_size(prefetched_head)
                    if ths is not None and len(prefetched_head) < ths <= min(entry.uncompressed_size, 4 * 1024 * 1024):
                        prefetched_head = read_pak_entry_bytes(
                            pinfo, entry, file_obj=pak_fp, max_bytes=ths
                        )
                        if prefetched_head is None:
                            if is_oodle_entry:
                                pak_oodle_fail_count += 1
                            continue
                    if ths is not None and 64 <= ths <= len(prefetched_head):
                        hdr_slice = prefetched_head[:ths]
                        if not any(tok in hdr_slice for tok in _UASSET_FTEXT_HEADER_INDICATORS):
                            continue
                        if (
                            norm_low.endswith(".umap")
                            and entry.uncompressed_size > 2 * 1024 * 1024
                            and not any(tok in hdr_slice for tok in _LARGE_UMAP_TEXT_INDICATORS)
                        ):
                            continue
                    primary_cls = _get_uasset_primary_class(prefetched_head)
                    if _should_skip_media_uasset(primary_cls, prefetched_head):
                        continue

                if entry.uncompressed_size > _STREAM_UASSET_THRESHOLD_BYTES:
                    chunks = iter_pak_entry_chunks(
                        pinfo,
                        entry,
                        file_obj=pak_fp,
                        chunk_bytes=_STREAM_CHUNK_BYTES,
                        overlap_bytes=_STREAM_OVERLAP_BYTES,
                    )
                    _scan_streamed_chunks(chunks, entry.path, primary_cls, result, seen_pairs)
                    continue

                if prefetched_head is not None and len(prefetched_head) >= entry.uncompressed_size:
                    blob = prefetched_head
                else:
                    blob = read_pak_entry_bytes(pinfo, entry, file_obj=pak_fp)
                if not blob:
                    if blob is None and is_oodle_entry:
                        pak_oodle_fail_count += 1
                    continue

                if not is_uexp:
                    ua_bytes = blob
                    primary_cls = _get_uasset_primary_class(ua_bytes)
                    if _should_skip_media_uasset(primary_cls, ua_bytes):
                        continue

                result.scanned_assets += 1
                matched_here = False
                if _GUID_KEY_RE.search(blob) or _KISMET_TEXTCONST_RE.search(blob) or (
                    b"TextProperty" in blob or (ua_bytes and b"TextProperty" in ua_bytes)
                ):
                    if primary_cls == "UserDefinedEnum":
                        result.skipped_enums += 1
                        continue

                    extracted = _extract_uasset_ftexts_dispatch(
                        blob, ua_bytes, primary_cls, is_uexp, entry.path
                    )
                    is_tr_asset = _is_pure_text_render_header(ua_bytes)
                    for item in extracted:
                        item.is_text_render = is_tr_asset
                        if _add_unique_entry(result.entries, seen_pairs, item, entry_by_pair=entry_by_pair):
                            matched_here = True

                # فحص UStringTable في الأصول المطبوخة دون إعادة قراءة .uasset
                if is_uexp and ua_bytes and b"StringTable" in ua_bytes:
                    insp = inspect_uasset_bytes(ua_bytes, blob)
                    if insp.is_uasset and insp.asset_kind == "StringTable" and insp.string_table_entries:
                        st_ns = insp.string_table_namespace
                        ua_disp = ua_entry.path if ua_entry is not None else entry.path
                        for k, v in insp.string_table_entries:
                            if _add_unique_entry(
                                result.entries,
                                seen_pairs,
                                UassetFTextEntry(
                                    namespace=st_ns,
                                    key=k,
                                    source=v,
                                    asset_path=ua_disp,
                                    flags=0,
                                ),
                            ):
                                matched_here = True

                if matched_here:
                    result.matched_assets += 1

        overridden_stems_seen.update(pak_stems)

    if pak_oodle_fail_count > 0:
        result.warnings.append(
            f"تحذير Oodle: تعذر فك ضغط {pak_oodle_fail_count} أصول مضغوطة بـ Oodle داخل .pak "
            "لعدم توفر مفكك Oodle متوافق (ثبّت حزمة pyooz أو ضع oo2core_*_win64.dll في assets/oodle/ "
            "أو فعّل LINGOFORGE_ALLOW_GAME_OODLE_DLL=1)."
        )

    # 1b. مسح الأصول المطبوخة داخل حاويات IoStore (.utoc/.ucas)
    oodle_fail_count = 0
    for cont in resolved_iostores:
        if not cont.ucas_present or not cont.entries:
            continue
        if cont.encrypted and not cont.index_decrypted:
            continue

        with ExitStack() as stack:
            handles = _open_ucas_handles(cont, stack)
            if not any(h is not None for h in handles):
                continue

            for entry in cont.entries:
                norm_low = entry.path.replace("\\", "/").lstrip("/").lower()
                if not norm_low.endswith((".uasset", ".umap")):
                    continue
                stem_low = os.path.splitext(norm_low)[0]
                if (
                    _is_ignored_project_asset_path(norm_low)
                    or norm_low in packed_low_seen
                    or stem_low in overridden_stems_seen
                ):
                    continue
                packed_low_seen.add(norm_low)
                overridden_stems_seen.add(stem_low)

                if entry.uncompressed_size > cont.compression_block_size:
                    head_bytes = read_iostore_entry_bytes(
                        cont,
                        entry,
                        max_bytes=cont.compression_block_size,
                        partition_handles=handles,
                    )
                    if head_bytes is None:
                        if any(m.lower() == "oodle" for m in cont.compression_methods):
                            oodle_fail_count += 1
                        continue
                    if _should_skip_zen_media_header(head_bytes, full_size=entry.uncompressed_size):
                        continue

                if entry.uncompressed_size > _STREAM_UASSET_THRESHOLD_BYTES:
                    chunks = iter_iostore_entry_chunks(
                        cont,
                        entry,
                        partition_handles=handles,
                        chunk_bytes=_STREAM_CHUNK_BYTES,
                        overlap_bytes=_STREAM_OVERLAP_BYTES,
                    )
                    _scan_streamed_chunks(chunks, entry.path, None, result, seen_pairs)
                    continue

                blob = read_iostore_entry_bytes(
                    cont,
                    entry,
                    partition_handles=handles,
                )
                if not blob:
                    if blob is None and any(m.lower() == "oodle" for m in cont.compression_methods):
                        oodle_fail_count += 1
                    continue

                is_legacy_uasset = blob.startswith(UASSET_MAGIC_BYTES)
                primary_cls = (
                    _get_uasset_primary_class(blob)
                    if is_legacy_uasset
                    else _detect_zen_primary_class(blob)
                )
                if is_legacy_uasset:
                    if _should_skip_media_uasset(primary_cls, blob):
                        continue
                else:
                    if _should_skip_zen_media_header(blob, full_size=len(blob)):
                        continue

                result.scanned_assets += 1
                matched_here = False

                if primary_cls == "UserDefinedEnum":
                    result.skipped_enums += 1
                    continue

                if _GUID_KEY_RE.search(blob) or _KISMET_TEXTCONST_RE.search(blob) or _CUSTOM_FTEXT_BASE_HDR_RE.search(blob):
                    is_tr_asset = _is_pure_text_render_header(blob)
                    extracted = _extract_uasset_ftexts_dispatch(
                        blob,
                        blob if is_legacy_uasset else None,
                        primary_cls,
                        False,
                        entry.path,
                    )
                    for item in extracted:
                        item.is_text_render = is_tr_asset
                        if _add_unique_entry(result.entries, seen_pairs, item, entry_by_pair=entry_by_pair):
                            matched_here = True

                if primary_cls == "StringTable" or (is_legacy_uasset and b"StringTable" in blob):
                    if is_legacy_uasset:
                        insp = inspect_uasset_bytes(blob, None)
                        st_ns = insp.string_table_namespace if insp.is_uasset else ""
                        st_entries = insp.string_table_entries if insp.is_uasset else []
                    else:
                        st_ns, st_entries = _extract_zen_string_table_entries(blob)
                    for k, v in st_entries:
                        if _add_unique_entry(
                            result.entries,
                            seen_pairs,
                            UassetFTextEntry(
                                namespace=st_ns,
                                key=k,
                                source=v,
                                asset_path=entry.path,
                                flags=0,
                            ),
                        ):
                            matched_here = True

                if matched_here:
                    result.matched_assets += 1

    if oodle_fail_count > 0:
        result.warnings.append(
            f"تحذير Oodle: تعذر فك ضغط {oodle_fail_count} أصول مضغوطة بـ Oodle داخل IoStore "
            "لعدم توفر مفكك Oodle مناسب (ثبّت حزمة pyooz عبر pip install pyooz أو ضع oo2core_*_win64.dll في assets/oodle/)."
        )

    # 2. مسح الأصول المفكوكة في مجلد Content/ للمشاريع غير المعبأة أو الجزئية
    if loose_by_low:
        for rel_low, full in loose_by_low.items():
            if rel_low in packed_low_seen:
                continue
            is_uexp = rel_low.endswith(".uexp")
            is_standalone = rel_low.endswith((".uasset", ".umap")) and (
                os.path.splitext(rel_low)[0] + ".uexp" not in loose_by_low
            )
            if not is_uexp and not is_standalone:
                continue

            try:
                file_sz = os.path.getsize(full)
            except OSError:
                continue

            ua_bytes = None
            primary_cls = None
            ua_path = (
                loose_by_low.get(rel_low[:-5] + ".uasset")
                or loose_by_low.get(rel_low[:-5] + ".umap")
                if is_uexp
                else None
            )
            if ua_path:
                try:
                    if os.path.getsize(ua_path) <= _MAX_COMPANION_HEADER_BYTES:
                        with open(ua_path, "rb") as f:
                            ua_bytes = f.read()
                except OSError:
                    ua_bytes = None
                primary_cls = _get_uasset_primary_class(ua_bytes)
                if _should_skip_media_uasset(primary_cls, ua_bytes):
                    continue

            rel_disp = os.path.relpath(full, abs_dir).replace(os.sep, "/")
            if file_sz > _STREAM_UASSET_THRESHOLD_BYTES:
                chunks = _iter_loose_file_chunks(
                    full,
                    chunk_bytes=_STREAM_CHUNK_BYTES,
                    overlap_bytes=_STREAM_OVERLAP_BYTES,
                )
                _scan_streamed_chunks(chunks, rel_disp, primary_cls, result, seen_pairs)
                continue

            try:
                with open(full, "rb") as f:
                    blob = f.read()
            except OSError:
                continue

            if not is_uexp:
                ua_bytes = blob
                primary_cls = _get_uasset_primary_class(ua_bytes)
                if _should_skip_media_uasset(primary_cls, ua_bytes):
                    continue

            result.scanned_assets += 1
            matched_here = False
            if _GUID_KEY_RE.search(blob) or _KISMET_TEXTCONST_RE.search(blob) or (
                b"TextProperty" in blob or (ua_bytes and b"TextProperty" in ua_bytes)
            ):
                if primary_cls == "UserDefinedEnum":
                    result.skipped_enums += 1
                    continue

                is_tr_asset = _is_pure_text_render_header(ua_bytes)
                extracted = _extract_uasset_ftexts_dispatch(
                    blob, ua_bytes, primary_cls, is_uexp, rel_disp
                )
                for item in extracted:
                    item.is_text_render = is_tr_asset
                    if _add_unique_entry(result.entries, seen_pairs, item, entry_by_pair=entry_by_pair):
                        matched_here = True

            if is_uexp and ua_bytes and b"StringTable" in ua_bytes and ua_path:
                insp = inspect_uasset_bytes(ua_bytes, blob)
                if insp.is_uasset and insp.asset_kind == "StringTable" and insp.string_table_entries:
                    st_ns = insp.string_table_namespace
                    rel_ua = os.path.relpath(ua_path, abs_dir).replace(os.sep, "/")
                    for k, v in insp.string_table_entries:
                        if _add_unique_entry(
                            result.entries,
                            seen_pairs,
                            UassetFTextEntry(
                                namespace=st_ns,
                                key=k,
                                source=v,
                                asset_path=rel_ua,
                                flags=0,
                            ),
                        ):
                            matched_here = True

            if matched_here:
                result.matched_assets += 1

    with _UASSET_FTEXT_CACHE_LOCK:
        _UASSET_FTEXT_CACHE[cache_key] = _copy_ftext_result(result)
        _UASSET_FTEXT_CACHE.move_to_end(cache_key)
        while len(_UASSET_FTEXT_CACHE) > _UASSET_FTEXT_CACHE_MAX:
            _UASSET_FTEXT_CACHE.popitem(last=False)

    return result
