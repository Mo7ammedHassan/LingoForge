# -*- coding: utf-8 -*-
"""سجل وإدارة الخطوط العربية المدمجة (Noto Kufi Arabic كافتراضي مع إمكانية التبديل)."""

from dataclasses import dataclass
import os
import struct
import sys
from typing import Dict, List, Optional, Tuple

from core.backup import atomic_copy_file, atomic_write_bytes


@dataclass(frozen=True)
class ArabicFontFamilySpec:
    """مواصفة عائلة خط عربي مدمجة مع الأداة."""

    font_id: str
    display_name: str
    regular_filename: str
    bold_filename: Optional[str] = None
    light_filename: Optional[str] = None
    description: str = ""


DEFAULT_FONT_ID = "noto_kufi"

BUNDLED_FONT_FAMILIES: Tuple[ArabicFontFamilySpec, ...] = (
    ArabicFontFamilySpec(
        font_id="noto_kufi",
        display_name="Noto Kufi Arabic (الافتراضي)",
        regular_filename="NotoKufiArabic-Regular.ttf",
        bold_filename="NotoKufiArabic-Bold.ttf",
        light_filename="NotoKufiArabic-Light.ttf",
        description="كوفي هندسي واضح — متوافق مع كل المحركات",
    ),
    ArabicFontFamilySpec(
        font_id="noto_sans",
        display_name="Noto Sans Arabic",
        regular_filename="NotoSansArabic-Regular.ttf",
        bold_filename="NotoSansArabic-Bold.ttf",
        light_filename="NotoSansArabic-Light.ttf",
        description="عصري نظيف وقياسي — واضح في الأحجام الصغيرة",
    ),
    ArabicFontFamilySpec(
        font_id="vazirmatn",
        display_name="Vazirmatn",
        regular_filename="Vazirmatn-Regular.ttf",
        bold_filename="Vazirmatn-Bold.ttf",
        light_filename="Vazirmatn-Light.ttf",
        description="خط شاشات حديث ومريح في الحوارات الطويلة",
    ),
    ArabicFontFamilySpec(
        font_id="amiri",
        display_name="Amiri",
        regular_filename="Amiri-Regular.ttf",
        bold_filename="Amiri-Bold.ttf",
        light_filename=None,
        description="نسخ كلاسيكي فخم — مناسب للفانتازيا والقصص",
    ),
    ArabicFontFamilySpec(
        font_id="ibm_plex",
        display_name="IBM Plex Sans Arabic",
        regular_filename="IBMPlexSansArabic-Regular.ttf",
        bold_filename="IBMPlexSansArabic-Bold.ttf",
        light_filename="IBMPlexSansArabic-Light.ttf",
        description="متوازن وحديث للواجهات والترجمات",
    ),
)

_FAMILIES_BY_ID: Dict[str, ArabicFontFamilySpec] = {
    spec.font_id: spec for spec in BUNDLED_FONT_FAMILIES
}


_VALID_FONT_MAGICS = (b"\x00\x01\x00\x00", b"true", b"OTTO", b"ttcf", b"wOFF", b"wOF2")


def get_translator_root() -> str:
    """إرجاع جذر الموارد المدمجة (يدعم PyInstaller `_MEIPASS` والتشغيل من المصدر)."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return os.path.abspath(str(meipass))
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def get_user_data_dir() -> str:
    """إرجاع مجلد بيانات المستخدم القابلة للكتابة (`%APPDATA%\\LingoForge` عند التجميد)."""
    if getattr(sys, "frozen", False):
        appdata = os.environ.get("APPDATA", "").strip()
        if appdata:
            return os.path.join(os.path.abspath(appdata), "LingoForge")
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def get_assets_fonts_dir() -> str:
    return os.path.join(get_translator_root(), "assets", "fonts")


def _find_bundled_spec(token: str) -> Optional[ArabicFontFamilySpec]:
    cleaned = token.strip()
    if not cleaned:
        return None
    low = cleaned.lower()
    if low in _FAMILIES_BY_ID:
        return _FAMILIES_BY_ID[low]
    for spec in BUNDLED_FONT_FAMILIES:
        if low == spec.display_name.lower():
            return spec
        if low == spec.regular_filename.lower():
            return spec
        stem = os.path.splitext(spec.regular_filename)[0].lower()
        if low == stem:
            return spec
    return None


def _is_usable_font_file(path: Optional[str]) -> bool:
    if not path or not os.path.isfile(path):
        return False
    try:
        if os.path.getsize(path) <= 1024:
            return False
        with open(path, "rb") as f:
            hdr = f.read(4)
        return hdr in _VALID_FONT_MAGICS
    except OSError:
        return False


def validate_custom_font_arg(custom_font_path: Optional[str]) -> Tuple[bool, Optional[str]]:
    """التحقق من صلاحية معامل الخط المخصص (`--font`) دون صمت عند الفقد أو التلف."""
    if not custom_font_path or not str(custom_font_path).strip():
        return True, None
    cleaned = str(custom_font_path).strip()
    spec = _find_bundled_spec(cleaned)
    if spec is not None:
        cand = os.path.join(get_assets_fonts_dir(), spec.regular_filename)
        if _is_usable_font_file(cand):
            return True, None
        return False, f"ملف الخط المدمج غير متوفر أو غير صالح: '{cleaned}'"

    abs_custom = os.path.abspath(cleaned)
    if not os.path.isfile(abs_custom):
        return False, f"ملف الخط المحدد غير موجود: '{cleaned}'"
    if not _is_usable_font_file(abs_custom):
        return (
            False,
            f"ملف الخط المحدد غير صالح أو تالف (ليس TTF/OTF/WOFF/WOFF2 سليماً): '{cleaned}'",
        )
    return True, None


def list_available_arabic_fonts() -> List[Dict[str, str]]:
    """إرجاع قائمة الخطوط العربية المدمجة المتوفرة فعلياً على القرص بالترتيب."""
    fonts_dir = get_assets_fonts_dir()
    available: List[Dict[str, str]] = []
    for spec in BUNDLED_FONT_FAMILIES:
        reg_path = os.path.join(fonts_dir, spec.regular_filename)
        if _is_usable_font_file(reg_path):
            available.append(
                {
                    "id": spec.font_id,
                    "display_name": spec.display_name,
                    "filename": spec.regular_filename,
                    "path": reg_path,
                    "description": spec.description,
                }
            )
    return available


def resolve_arabic_font_path(
    custom_font_path: Optional[str] = None,
    *,
    strict: bool = False,
) -> Optional[str]:
    """تحديد مسار الخط العربي (معرّف مدمج أو مسار ملف مخصص، والافتراضي Noto Kufi Arabic)."""
    fonts_dir = get_assets_fonts_dir()
    cleaned_custom = custom_font_path.strip() if isinstance(custom_font_path, str) else ""

    if cleaned_custom:
        spec = _find_bundled_spec(cleaned_custom)
        if spec is not None:
            cand = os.path.join(fonts_dir, spec.regular_filename)
            if _is_usable_font_file(cand):
                return cand
        abs_custom = os.path.abspath(cleaned_custom)
        if _is_usable_font_file(abs_custom):
            return abs_custom
        if strict:
            return None

    parent_root = os.path.dirname(get_translator_root())
    candidates: List[str] = []
    for spec in BUNDLED_FONT_FAMILIES:
        candidates.append(os.path.join(fonts_dir, spec.regular_filename))
    candidates.extend(
        [
            os.path.join(parent_root, "IBM_Plex_Sans_Arabic", "IBMPlexSansArabic-Regular.ttf"),
            os.path.join(fonts_dir, "ArabicFont.ttf"),
        ]
    )
    for path in candidates:
        if _is_usable_font_file(path):
            return path
    return None


def get_default_arabic_font_filename() -> str:
    resolved = resolve_arabic_font_path()
    if resolved:
        return os.path.basename(resolved)
    return BUNDLED_FONT_FAMILIES[0].regular_filename


def resolve_arabic_font_weights(
    dst_regular_font: str,
    custom_font_path: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    """تحديد مسارات أوزان الخط العربي (Regular / Bold / Light) للخط الافتراضي أو المحدد."""
    weights: Dict[str, Optional[str]] = {
        "regular": dst_regular_font,
        "bold": None,
        "light": None,
    }
    fonts_dir = get_assets_fonts_dir()
    tr_parent = os.path.dirname(get_translator_root())
    ibm_dir = os.path.join(tr_parent, "IBM_Plex_Sans_Arabic")

    spec: Optional[ArabicFontFamilySpec] = None
    src_dir: Optional[str] = None
    src_base: str = os.path.basename(dst_regular_font or "")

    if custom_font_path:
        spec = _find_bundled_spec(custom_font_path)
        if spec is None:
            resolved_custom = resolve_arabic_font_path(custom_font_path, strict=True)
            if not resolved_custom:
                return weights
            src_dir = os.path.dirname(resolved_custom)
            src_base = os.path.basename(resolved_custom)
            spec = _find_bundled_spec(src_base)
    else:
        resolved_default = resolve_arabic_font_path()
        if resolved_default:
            src_dir = os.path.dirname(resolved_default)
            src_base = os.path.basename(resolved_default)
            spec = _find_bundled_spec(src_base)

    search_dirs: List[str] = []
    if src_dir and os.path.isdir(src_dir):
        search_dirs.append(src_dir)
    if fonts_dir not in search_dirs:
        search_dirs.append(fonts_dir)
    if os.path.isdir(ibm_dir) and ibm_dir not in search_dirs:
        search_dirs.append(ibm_dir)

    if spec is not None:
        for key, fname in (("bold", spec.bold_filename), ("light", spec.light_filename)):
            if not fname:
                continue
            for sdir in search_dirs:
                cand = os.path.join(sdir, fname)
                if _is_usable_font_file(cand):
                    weights[key] = cand
                    break
        return weights

    # إذا كان الخط المخصص ملفاً خارجياً باسم <Family>-Regular.ttf/.otf أو <Family>.ttf/.otf وبجانبه Bold/Light
    stem, primary_ext = os.path.splitext(src_base)
    if src_dir and primary_ext.lower() in (".ttf", ".otf"):
        prefix = stem[:-8] if stem.lower().endswith("-regular") else stem
        alt_ext = ".otf" if primary_ext.lower() == ".ttf" else ".ttf"
        if prefix:
            for key, stem_suffix in (("bold", "-Bold"), ("light", "-Light")):
                for ext in (primary_ext, alt_ext):
                    cand = os.path.join(src_dir, prefix + stem_suffix + ext)
                    if _is_usable_font_file(cand):
                        weights[key] = cand
                        break

    return weights


_SFNT_MAGICS = (b"\x00\x01\x00\x00", b"true", b"OTTO")


def _sfnt_table_checksum(data: bytes) -> int:
    """حساب مجموع تدقيق SFNT القياسي (Big-Endian 32-bit word sum)."""
    rem = len(data) % 4
    if rem:
        data = data + (b"\x00" * (4 - rem))
    total = 0
    for (word,) in struct.iter_unpack(">I", data):
        total = (total + word) & 0xFFFFFFFF
    return total


def normalize_ttf_vertical_metrics_bytes(
    font_bytes: bytes,
    max_line_height_ratio: float = 1.30,
    max_ascender_ratio: float = 0.95,
    max_descender_ratio: float = 0.35,
) -> bytes:
    """تطبيع مقاييس الارتفاع العمودي (hhea / OS/2) في ملف TTF/OTF مع إعادة حساب Checksum."""
    if not font_bytes or len(font_bytes) < 12 or font_bytes[:4] not in _SFNT_MAGICS:
        return font_bytes

    num_tables = struct.unpack_from(">H", font_bytes, 4)[0]
    if num_tables <= 0 or 12 + num_tables * 16 > len(font_bytes):
        return font_bytes

    tables: Dict[bytes, Tuple[int, int, int]] = {}
    for idx in range(num_tables):
        rec_off = 12 + idx * 16
        tag = font_bytes[rec_off : rec_off + 4]
        _chk, tbl_off, tbl_len = struct.unpack_from(">III", font_bytes, rec_off + 4)
        if tbl_off + tbl_len > len(font_bytes):
            return font_bytes
        tables[tag] = (rec_off, tbl_off, tbl_len)

    if b"head" not in tables or b"hhea" not in tables:
        return font_bytes
    head_rec, head_off, head_len = tables[b"head"]
    hhea_rec, hhea_off, hhea_len = tables[b"hhea"]
    if head_len < 54 or hhea_len < 10:
        return font_bytes

    upem = struct.unpack_from(">H", font_bytes, head_off + 18)[0]
    if upem <= 0:
        return font_bytes

    max_asc = max(1, int(round(upem * max_ascender_ratio)))
    max_desc = max(1, int(round(upem * max_descender_ratio)))
    max_lh = max(1, int(round(upem * max_line_height_ratio)))

    def _clamp_pair(asc: int, desc: int, gap: int) -> Tuple[int, int, int]:
        n_asc = min(asc, max_asc)
        n_desc = max(desc, -max_desc) if desc <= 0 else 0
        n_gap = max(0, gap)
        if n_asc - n_desc + n_gap > max_lh:
            n_gap = max(0, max_lh - (n_asc - n_desc))
            if n_asc - n_desc > max_lh:
                span = max(1, n_asc - n_desc)
                scale = max_lh / float(span)
                n_asc = max(1, int(round(n_asc * scale)))
                n_desc = -(max_lh - n_asc)
                n_gap = 0
        return n_asc, n_desc, n_gap

    buf = bytearray(font_bytes)
    changed = False

    hhea_asc, hhea_desc, hhea_gap = struct.unpack_from(">hhh", buf, hhea_off + 4)
    n_hhea_asc, n_hhea_desc, n_hhea_gap = _clamp_pair(hhea_asc, hhea_desc, hhea_gap)
    if (n_hhea_asc, n_hhea_desc, n_hhea_gap) != (hhea_asc, hhea_desc, hhea_gap):
        struct.pack_into(">hhh", buf, hhea_off + 4, n_hhea_asc, n_hhea_desc, n_hhea_gap)
        changed = True

    if b"OS/2" in tables:
        os2_rec, os2_off, os2_len = tables[b"OS/2"]
        if os2_len >= 78:
            typo_asc, typo_desc, typo_gap, win_asc, win_desc = struct.unpack_from(
                ">hhhHH", buf, os2_off + 68
            )
            n_typo_asc, n_typo_desc, n_typo_gap = _clamp_pair(
                typo_asc, typo_desc, typo_gap
            )
            n_win_asc = min(win_asc, max_asc)
            n_win_desc = min(win_desc, max_desc)
            if n_win_asc + n_win_desc > max_lh:
                span_w = max(1, n_win_asc + n_win_desc)
                scale_w = max_lh / float(span_w)
                n_win_asc = max(1, int(round(n_win_asc * scale_w)))
                n_win_desc = max(0, max_lh - n_win_asc)
            if (n_typo_asc, n_typo_desc, n_typo_gap, n_win_asc, n_win_desc) != (
                typo_asc,
                typo_desc,
                typo_gap,
                win_asc,
                win_desc,
            ):
                struct.pack_into(
                    ">hhhHH",
                    buf,
                    os2_off + 68,
                    n_typo_asc,
                    n_typo_desc,
                    n_typo_gap,
                    n_win_asc,
                    n_win_desc,
                )
                changed = True
                os2_chk = _sfnt_table_checksum(bytes(buf[os2_off : os2_off + os2_len]))
                struct.pack_into(">I", buf, os2_rec + 4, os2_chk)

    if not changed:
        return font_bytes

    hhea_chk = _sfnt_table_checksum(bytes(buf[hhea_off : hhea_off + hhea_len]))
    struct.pack_into(">I", buf, hhea_rec + 4, hhea_chk)

    struct.pack_into(">I", buf, head_off + 8, 0)
    head_chk = _sfnt_table_checksum(bytes(buf[head_off : head_off + head_len]))
    struct.pack_into(">I", buf, head_rec + 4, head_chk)

    whole_sum = _sfnt_table_checksum(bytes(buf))
    adj = (0xB1B0AFBA - whole_sum) & 0xFFFFFFFF
    struct.pack_into(">I", buf, head_off + 8, adj)
    return bytes(buf)


def deploy_normalized_arabic_font(
    src_path: str,
    dst_path: str,
    normalize_metrics: bool = True,
) -> None:
    """نشر ملف الخط العربي ذرياً مع تطبيع مقاييس الارتفاع العمودي في نسخه المنسوخة."""
    ext = os.path.splitext(src_path or "")[1].lower()
    if normalize_metrics and ext in (".ttf", ".otf"):
        with open(src_path, "rb") as f:
            raw = f.read()
        patched = normalize_ttf_vertical_metrics_bytes(raw)
        atomic_write_bytes(dst_path, patched)
        return
    atomic_copy_file(src_path, dst_path)
