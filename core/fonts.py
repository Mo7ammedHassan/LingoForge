# -*- coding: utf-8 -*-
"""سجل وإدارة الخطوط العربية المدمجة (Noto Kufi Arabic كافتراضي مع إمكانية التبديل)."""

from dataclasses import dataclass
import os
from typing import Dict, List, Optional, Tuple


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


def get_translator_root() -> str:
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
    return bool(path and os.path.isfile(path) and os.path.getsize(path) > 1024)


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


def resolve_arabic_font_path(custom_font_path: Optional[str] = None) -> Optional[str]:
    """تحديد مسار الخط العربي (معرّف مدمج أو مسار ملف مخصص، والافتراضي Noto Kufi Arabic)."""
    fonts_dir = get_assets_fonts_dir()

    if custom_font_path:
        spec = _find_bundled_spec(custom_font_path)
        if spec is not None:
            cand = os.path.join(fonts_dir, spec.regular_filename)
            if _is_usable_font_file(cand):
                return cand
        abs_custom = os.path.abspath(custom_font_path)
        if _is_usable_font_file(abs_custom):
            return abs_custom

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
            resolved_custom = resolve_arabic_font_path(custom_font_path)
            if resolved_custom:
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

    # إذا كان الخط المخصص ملفاً خارجياً باسم <Family>-Regular.ttf وبجانبه Bold/Light نربطهما تلقائياً
    low_base = src_base.lower()
    if low_base.endswith("-regular.ttf") and src_dir:
        prefix = src_base[: -len("-Regular.ttf")]
        for key, suffix in (("bold", "-Bold.ttf"), ("light", "-Light.ttf")):
            cand = os.path.join(src_dir, prefix + suffix)
            if _is_usable_font_file(cand):
                weights[key] = cand

    return weights
