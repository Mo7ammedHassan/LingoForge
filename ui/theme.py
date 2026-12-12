# -*- coding: utf-8 -*-
"""نظام السمات والألوان القابل للتخصيص السلس لواجهة LingoForge (Pure Tkinter / Zero Pip)."""

import ctypes
import json
import os
import re
import sys
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Any, Dict, List, Optional, Tuple

from core.fonts import BUNDLED_FONT_FAMILIES, get_assets_fonts_dir, get_user_data_dir

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_LOADED_FONT_PATHS: set = set()
_DPI_AWARENESS_SET = False

DEFAULT_THEME_NAME = "charcoal"
THEME_ORDER: Tuple[str, ...] = ("charcoal", "midnight", "forest", "soft_light")

# الحقول الأساسية المعروضة للمستخدم في نافذة تخصيص الألوان السريع
CUSTOMIZABLE_COLOR_FIELDS: Tuple[Tuple[str, str], ...] = (
    ("bg", "الخلفية الرئيسية"),
    ("surface", "خلفية البطاقات"),
    ("primary", "لون زر التعريب الرئيسي"),
    ("accent", "اللون الثانوي وشريط التقدم"),
    ("text", "لون النص الأساسي"),
)

# ربط معرّفات الخطوط المدمجة بأسماء العائلات الفعلية داخل ملفات TTF
_BUNDLED_FONT_FAMILY_NAMES: Dict[str, str] = {
    "noto_kufi": "Noto Kufi Arabic",
    "noto_sans": "Noto Sans Arabic",
    "vazirmatn": "Vazirmatn",
    "amiri": "Amiri",
    "ibm_plex": "IBM Plex Sans Arabic",
}

# القوالب الجاهزة — يمكن تعديل أي قيمة هنا أو عبر ملف ui_theme.json أو من الواجهة مباشرة
THEMES: Dict[str, Dict[str, Any]] = {
    "midnight": {
        "label": "داكن هادئ (Midnight)",
        "is_dark": True,
        "bg": "#0F172A",               # الخلفية الرئيسية للنافذة
        "header_bg": "#0B1220",        # خلفية الشريط العلوي
        "surface": "#1E293B",          # خلفية البطاقات والألواح
        "surface_alt": "#162033",      # خلفية ثانوية (شريط التبويبات/رأس السجل)
        "surface_hover": "#263348",    # خلفية التمرير على العناصر
        "inset": "#0B1120",            # خلفية حقول الإدخال والسجل والمعاينة
        "border": "#334155",           # حدود البطاقات الناعمة (1px)
        "border_strong": "#475569",    # حدود واضحة عند التركيز
        "text": "#F1F5F9",             # لون النص الأساسي
        "text_secondary": "#CBD5E1",   # لون النص الثانوي
        "text_muted": "#94A3B8",       # لون التسميات والوصف
        "primary": "#10B981",          # زر التعريب الأساسي (زمردي)
        "primary_hover": "#059669",
        "primary_active": "#047857",
        "on_primary": "#FFFFFF",
        "accent": "#38BDF8",           # اللون الثانوي (فحص / تبويب نشط / تقدم)
        "accent_hover": "#0EA5E9",
        "accent_bg": "#132B40",
        "on_accent": "#082F49",
        "badge_engine_bg": "#312E81",
        "badge_engine_fg": "#C7D2FE",
        "secondary_btn_bg": "#273449",
        "secondary_btn_hover": "#334155",
        "secondary_btn_fg": "#E2E8F0",
        "secondary_btn_border": "#3B4A63",
        "warning": "#F59E0B",
        "warning_bg": "#2D220D",
        "warning_hover": "#3F2E10",
        "warning_fg": "#FCD34D",
        "warning_border": "#92400E",
        "danger": "#EF4444",
        "danger_bg": "#2B1419",
        "danger_hover": "#421B22",
        "danger_fg": "#FCA5A5",
        "danger_border": "#991B1B",
        "success": "#22C55E",
        "success_bg": "#0F291E",
        "success_fg": "#86EFAC",
        "success_border": "#166534",
        "disabled_bg": "#172033",
        "disabled_fg": "#64748B",
        "disabled_border": "#253047",
        "log_header": "#38BDF8",
        "log_info": "#7DD3FC",
        "log_success": "#4ADE80",
        "log_warning": "#FBBF24",
        "log_error": "#F87171",
        "log_muted": "#94A3B8",
    },
    "charcoal": {
        "label": "فحمي محايد (Charcoal)",
        "is_dark": True,
        "bg": "#18181B",
        "header_bg": "#121215",
        "surface": "#222226",
        "surface_alt": "#1C1C20",
        "surface_hover": "#2C2C32",
        "inset": "#131316",
        "border": "#32323A",
        "border_strong": "#45454F",
        "text": "#F4F4F5",
        "text_secondary": "#D4D4D8",
        "text_muted": "#A1A1AA",
        "primary": "#16A34A",
        "primary_hover": "#15803D",
        "primary_active": "#166534",
        "on_primary": "#FFFFFF",
        "accent": "#60A5FA",
        "accent_hover": "#3B82F6",
        "accent_bg": "#172554",
        "on_accent": "#EFF6FF",
        "badge_engine_bg": "#27272A",
        "badge_engine_fg": "#E4E4E7",
        "secondary_btn_bg": "#2E2E35",
        "secondary_btn_hover": "#3A3A44",
        "secondary_btn_fg": "#F4F4F5",
        "secondary_btn_border": "#444450",
        "warning": "#F59E0B",
        "warning_bg": "#2C210E",
        "warning_hover": "#3D2D12",
        "warning_fg": "#FCD34D",
        "warning_border": "#854D0E",
        "danger": "#EF4444",
        "danger_bg": "#2B1517",
        "danger_hover": "#401D20",
        "danger_fg": "#FCA5A5",
        "danger_border": "#991B1B",
        "success": "#22C55E",
        "success_bg": "#11281B",
        "success_fg": "#86EFAC",
        "success_border": "#166534",
        "disabled_bg": "#1E1E22",
        "disabled_fg": "#71717A",
        "disabled_border": "#2C2C33",
        "log_header": "#60A5FA",
        "log_info": "#93C5FD",
        "log_success": "#4ADE80",
        "log_warning": "#FBBF24",
        "log_error": "#F87171",
        "log_muted": "#A1A1AA",
    },
    "forest": {
        "label": "زمردي داكن (Forest)",
        "is_dark": True,
        "bg": "#0D1514",
        "header_bg": "#09100F",
        "surface": "#152220",
        "surface_alt": "#111C1A",
        "surface_hover": "#1D2E2B",
        "inset": "#0A1211",
        "border": "#253B37",
        "border_strong": "#33524C",
        "text": "#ECFDF5",
        "text_secondary": "#CBE7DC",
        "text_muted": "#8AAFA4",
        "primary": "#10B981",
        "primary_hover": "#059669",
        "primary_active": "#047857",
        "on_primary": "#FFFFFF",
        "accent": "#2DD4BF",
        "accent_hover": "#14B8A6",
        "accent_bg": "#11332E",
        "on_accent": "#042F2E",
        "badge_engine_bg": "#164E63",
        "badge_engine_fg": "#A5F3FC",
        "secondary_btn_bg": "#1F322E",
        "secondary_btn_hover": "#2A423D",
        "secondary_btn_fg": "#E2F5EE",
        "secondary_btn_border": "#314D47",
        "warning": "#F59E0B",
        "warning_bg": "#2D220D",
        "warning_hover": "#3E2F12",
        "warning_fg": "#FCD34D",
        "warning_border": "#92400E",
        "danger": "#F87171",
        "danger_bg": "#2B1518",
        "danger_hover": "#401E23",
        "danger_fg": "#FCA5A5",
        "danger_border": "#991B1B",
        "success": "#34D399",
        "success_bg": "#0D2B21",
        "success_fg": "#6EE7B7",
        "success_border": "#065F46",
        "disabled_bg": "#131E1C",
        "disabled_fg": "#5E7C74",
        "disabled_border": "#20332F",
        "log_header": "#2DD4BF",
        "log_info": "#5EEAD4",
        "log_success": "#4ADE80",
        "log_warning": "#FBBF24",
        "log_error": "#F87171",
        "log_muted": "#8AAFA4",
    },
    "soft_light": {
        "label": "نهاري مريح (Soft Light)",
        "is_dark": False,
        "bg": "#F3F5F8",
        "header_bg": "#FFFFFF",
        "surface": "#FFFFFF",
        "surface_alt": "#F8FAFC",
        "surface_hover": "#EEF2F6",
        "inset": "#F8FAFC",
        "border": "#D5DDE7",
        "border_strong": "#94A3B8",
        "text": "#0F172A",
        "text_secondary": "#334155",
        "text_muted": "#64748B",
        "primary": "#059669",
        "primary_hover": "#047857",
        "primary_active": "#065F46",
        "on_primary": "#FFFFFF",
        "accent": "#0284C7",
        "accent_hover": "#0369A1",
        "accent_bg": "#E0F2FE",
        "on_accent": "#FFFFFF",
        "badge_engine_bg": "#EEF2FF",
        "badge_engine_fg": "#3730A3",
        "secondary_btn_bg": "#E2E8F0",
        "secondary_btn_hover": "#CBD5E1",
        "secondary_btn_fg": "#0F172A",
        "secondary_btn_border": "#CBD5E1",
        "warning": "#D97706",
        "warning_bg": "#FEF3C7",
        "warning_hover": "#FDE68A",
        "warning_fg": "#92400E",
        "warning_border": "#F59E0B",
        "danger": "#DC2626",
        "danger_bg": "#FEE2E2",
        "danger_hover": "#FECACA",
        "danger_fg": "#991B1B",
        "danger_border": "#F87171",
        "success": "#16A34A",
        "success_bg": "#DCFCE7",
        "success_fg": "#166534",
        "success_border": "#86EFAC",
        "disabled_bg": "#E2E8F0",
        "disabled_fg": "#94A3B8",
        "disabled_border": "#CBD5E1",
        "log_header": "#0369A1",
        "log_info": "#0284C7",
        "log_success": "#15803D",
        "log_warning": "#B45309",
        "log_error": "#B91C1C",
        "log_muted": "#64748B",
    },
}


def is_valid_hex_color(value: object) -> bool:
    """التحقق من صحة صيغة اللون الست عشري #RRGGBB."""
    return isinstance(value, str) and bool(_HEX_COLOR_RE.match(value.strip()))


def _hex_to_rgb(color: str) -> Tuple[int, int, int]:
    cleaned = color.lstrip("#")
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def _rgb_to_hex(r: int, g: int, b: int) -> str:
    return "#{:02X}{:02X}{:02X}".format(
        max(0, min(255, int(r))),
        max(0, min(255, int(g))),
        max(0, min(255, int(b))),
    )


def _blend_hex(c1: str, c2: str, ratio: float) -> str:
    """مزج لونين بنسبة محددة [0..1] لاشتقاق درجات التمرير والحدود تلقائياً."""
    if not (is_valid_hex_color(c1) and is_valid_hex_color(c2)):
        return c1
    r1, g1, b1 = _hex_to_rgb(c1)
    r2, g2, b2 = _hex_to_rgb(c2)
    t = max(0.0, min(1.0, float(ratio)))
    return _rgb_to_hex(
        r1 + (r2 - r1) * t,
        g1 + (g2 - g1) * t,
        b1 + (b2 - b1) * t,
    )


def _contrast_text_for(bg_hex: str) -> str:
    """اختيار أبيض أو داكن تلقائياً لضمان وضوح النص فوق أي لون يختاره المستخدم."""
    if not is_valid_hex_color(bg_hex):
        return "#FFFFFF"
    r, g, b = _hex_to_rgb(bg_hex)
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return "#0F172A" if luminance > 0.62 else "#FFFFFF"


def get_theme_config_path() -> str:
    """مسار ملف إعدادات الألوان المخصصة القابل للكتابة (`%APPDATA%\\LingoForge` عند التجميد)."""
    return os.path.join(get_user_data_dir(), "ui_theme.json")


def load_theme_config(
    config_path: Optional[str] = None,
) -> Tuple[str, Dict[str, str]]:
    """قراءة السمة والتخصيصات المحفوظة بأمان دون إنشاء ملف عند غيابه."""
    path = config_path or get_theme_config_path()
    if not os.path.isfile(path):
        return DEFAULT_THEME_NAME, {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return DEFAULT_THEME_NAME, {}
    if not isinstance(data, dict):
        return DEFAULT_THEME_NAME, {}

    theme_name = str(data.get("theme", DEFAULT_THEME_NAME)).strip()
    if theme_name not in THEMES:
        theme_name = DEFAULT_THEME_NAME

    raw_overrides = data.get("overrides")
    overrides: Dict[str, str] = {}
    if isinstance(raw_overrides, dict):
        for key, val in raw_overrides.items():
            if isinstance(key, str) and is_valid_hex_color(val):
                overrides[key] = val.strip().upper()
    return theme_name, overrides


def save_theme_config(
    theme_name: str,
    overrides: Optional[Dict[str, str]] = None,
    config_path: Optional[str] = None,
) -> bool:
    """حفظ السمة والتخصيصات المختارة في ui_theme.json بصيغة نظيفة."""
    path = config_path or get_theme_config_path()
    safe_name = theme_name if theme_name in THEMES else DEFAULT_THEME_NAME
    clean_overrides: Dict[str, str] = {}
    if isinstance(overrides, dict):
        for key, val in overrides.items():
            if isinstance(key, str) and is_valid_hex_color(val):
                clean_overrides[key] = val.strip().upper()
    payload = {
        "theme": safe_name,
        "overrides": clean_overrides,
    }
    try:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        return True
    except OSError:
        return False


def resolve_palette(
    theme_name: str = DEFAULT_THEME_NAME,
    overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """دمج القالب المختار مع التخصيصات واشتقاق درجات التمرير والتباين تلقائياً."""
    safe_name = theme_name if theme_name in THEMES else DEFAULT_THEME_NAME
    palette: Dict[str, Any] = dict(THEMES[safe_name])
    palette["name"] = safe_name

    clean_overrides: Dict[str, str] = {}
    if isinstance(overrides, dict):
        for key, val in overrides.items():
            if key in palette and key != "is_dark" and is_valid_hex_color(val):
                norm = val.strip().upper()
                clean_overrides[key] = norm
                palette[key] = norm

    is_dark = bool(palette.get("is_dark", True))
    shade_target = "#000000" if is_dark else "#0F172A"
    lift_target = "#FFFFFF" if is_dark else "#0F172A"

    # اشتقاق تلقائي لألوان التمرير والخلفيات عند تغيير لون أساسي واحد
    if "bg" in clean_overrides and "header_bg" not in clean_overrides:
        palette["header_bg"] = _blend_hex(palette["bg"], shade_target, 0.22 if is_dark else 0.04)
    if "bg" in clean_overrides and "inset" not in clean_overrides:
        palette["inset"] = _blend_hex(palette["bg"], shade_target, 0.28 if is_dark else 0.03)
    if "surface" in clean_overrides:
        if "surface_alt" not in clean_overrides:
            palette["surface_alt"] = _blend_hex(palette["surface"], palette["bg"], 0.35)
        if "surface_hover" not in clean_overrides:
            palette["surface_hover"] = _blend_hex(
                palette["surface"], lift_target, 0.10 if is_dark else 0.06
            )
    if "primary" in clean_overrides:
        if "primary_hover" not in clean_overrides:
            palette["primary_hover"] = _blend_hex(palette["primary"], shade_target, 0.16)
        if "primary_active" not in clean_overrides:
            palette["primary_active"] = _blend_hex(palette["primary"], shade_target, 0.28)
        if "on_primary" not in clean_overrides:
            palette["on_primary"] = _contrast_text_for(palette["primary"])
    if "accent" in clean_overrides:
        if "accent_hover" not in clean_overrides:
            palette["accent_hover"] = _blend_hex(palette["accent"], shade_target, 0.16)
        if "accent_bg" not in clean_overrides:
            palette["accent_bg"] = _blend_hex(
                palette["surface"], palette["accent"], 0.22 if is_dark else 0.15
            )
        if "on_accent" not in clean_overrides:
            palette["on_accent"] = _contrast_text_for(palette["accent"])
        if "log_header" not in clean_overrides:
            palette["log_header"] = palette["accent"]
    if "text" in clean_overrides:
        if "text_secondary" not in clean_overrides:
            palette["text_secondary"] = _blend_hex(palette["text"], palette["bg"], 0.22)
        if "text_muted" not in clean_overrides:
            palette["text_muted"] = _blend_hex(palette["text"], palette["bg"], 0.45)

    return palette


def build_stage_styles(palette: Dict[str, Any]) -> Dict[str, Tuple[str, str, str, str, bool]]:
    """تجهيز ألوان شريط النشاط ومراحله بما يتناسب مع الثيم الداكن أو الفاتح."""
    is_dark = bool(palette.get("is_dark", True))
    surface_alt = palette["surface_alt"]
    text = palette["text"]
    accent = palette["accent"]
    success = palette["success"]
    warning = palette["warning"]
    danger = palette["danger"]

    if is_dark:
        idle_bar = surface_alt
        info_bar = _blend_hex(surface_alt, accent, 0.14)
        purple_badge = "#7C3AED"
        purple_bar = _blend_hex(surface_alt, purple_badge, 0.18)
        teal_badge = "#0D9488"
        teal_bar = _blend_hex(surface_alt, teal_badge, 0.16)
        blue_badge = "#2563EB"
        blue_bar = _blend_hex(surface_alt, blue_badge, 0.18)
        amber_bar = palette["warning_bg"]
        done_bar = palette["success_bg"]
        err_bar = palette["danger_bg"]
        bar_fg = text
    else:
        idle_bar = "#EEF2F7"
        info_bar = "#E0F2FE"
        purple_badge = "#7C3AED"
        purple_bar = "#F3E8FF"
        teal_badge = "#0D9488"
        teal_bar = "#CCFBF1"
        blue_badge = "#2563EB"
        blue_bar = "#DBEAFE"
        amber_bar = "#FEF3C7"
        done_bar = "#DCFCE7"
        err_bar = "#FEE2E2"
        bar_fg = "#1E293B"

    return {
        "idle": ("جاهز", "#64748B", idle_bar, bar_fg, False),
        "detect": ("اكتشاف المحرك", "#0284C7", info_bar, bar_fg, True),
        "scan": ("فحص الملفات", "#0284C7", info_bar, bar_fg, True),
        "select": ("تقييم المصادر", "#0284C7", info_bar, bar_fg, True),
        "glossary": ("القاموس", purple_badge, purple_bar, bar_fg, True),
        "read": ("قراءة الملفات", teal_badge, teal_bar, bar_fg, True),
        "extract": ("استخراج النصوص", "#0F766E", teal_bar, bar_fg, True),
        "translate": ("ترجمة", blue_badge, blue_bar, bar_fg, False),
        "stage": ("تجهيز الملفات", warning, amber_bar, bar_fg, True),
        "commit": ("تطبيق وحقن", warning, amber_bar, bar_fg, True),
        "font": ("تحديث الخط", purple_badge, purple_bar, bar_fg, True),
        "done": ("مكتمل", success, done_bar, bar_fg, False),
        "paused": ("متوقف مؤقتاً", "#CA8A04", amber_bar, bar_fg, False),
        "error": ("خطأ", danger, err_bar, bar_fg, False),
    }


def enable_windows_dpi_awareness() -> bool:
    """تفعيل الوعي بدقة الشاشة (HiDPI) على ويندوز لمنع تكبير البكسلات والضبابية."""
    global _DPI_AWARENESS_SET
    if sys.platform != "win32":
        return False
    if _DPI_AWARENESS_SET:
        return True
    try:
        shcore = ctypes.windll.shcore  # type: ignore[attr-defined]
        res = shcore.SetProcessDpiAwareness(1)  # PROCESS_SYSTEM_DPI_AWARE
        # S_OK (0) or E_ACCESSDENIED (-2147024891) if already set by host/launcher
        if res == 0 or res == -2147024891:
            _DPI_AWARENESS_SET = True
            return True
    except Exception:
        pass
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        if user32.SetProcessDPIAware():
            _DPI_AWARENESS_SET = True
            return True
    except Exception:
        pass
    return False


def get_window_dpi_scale(window: tk.Misc) -> float:
    """حساب معامل مقياس الشاشة الفعلي للنافذة (مثلاً 1.0 أو 1.25 أو 1.5)."""
    scale = 1.0
    if sys.platform == "win32":
        try:
            window.update_idletasks()
            hwnd = window.winfo_id()
            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            if hwnd and hasattr(user32, "GetDpiForWindow"):
                dpi = int(user32.GetDpiForWindow(hwnd))
                if dpi >= 96:
                    scale = dpi / 96.0
        except Exception:
            pass
    if scale == 1.0:
        try:
            fpix = float(window.winfo_fpixels("1i"))
            if fpix >= 96.0:
                scale = fpix / 96.0
        except Exception:
            pass
    return max(1.0, min(2.5, round(scale, 3)))


def apply_windows_titlebar_theme(window: tk.Misc, dark: bool) -> None:
    """تلوين شريط عنوان النافذة في ويندوز 10/11 بالوضع الداكن أو الفاتح."""
    if sys.platform != "win32":
        return
    try:
        window.update_idletasks()
        hwnd = window.winfo_id()
        if not hwnd:
            return
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        dwmapi = ctypes.windll.dwmapi  # type: ignore[attr-defined]
        parent_hwnd = user32.GetParent(hwnd)
        targets = [h for h in (parent_hwnd, hwnd) if h]
        val = ctypes.c_int(1 if dark else 0)
        for target_hwnd in targets:
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE
                dwmapi.DwmSetWindowAttribute(
                    target_hwnd,
                    attr,
                    ctypes.byref(val),
                    ctypes.sizeof(val),
                )
    except Exception:
        pass


def _register_private_font(font_path: str) -> None:
    """تسجيل ملف خط مؤقتاً على مستوى العملية في ويندوز بدون تثبيت على النظام."""
    if sys.platform != "win32":
        return
    if not font_path or not os.path.isfile(font_path):
        return
    abs_path = os.path.abspath(font_path)
    if abs_path in _LOADED_FONT_PATHS:
        return
    try:
        gdi32 = ctypes.windll.gdi32  # type: ignore[attr-defined]
        added = gdi32.AddFontResourceExW(abs_path, 0x10, 0)  # FR_PRIVATE = 0x10
        if added > 0:
            _LOADED_FONT_PATHS.add(abs_path)
    except Exception:
        pass


def load_bundled_ui_fonts(root: Optional[tk.Misc] = None) -> str:
    """تحميل الخطوط العربية المدمجة للواجهة وإرجاع أنسب خط واجهة متاح."""
    fonts_dir = get_assets_fonts_dir()
    for spec in BUNDLED_FONT_FAMILIES:
        for fname in (spec.regular_filename, spec.bold_filename):
            if fname:
                _register_private_font(os.path.join(fonts_dir, fname))
    try:
        families = set(tkfont.families(root))
    except Exception:
        families = set()
    if "IBM Plex Sans Arabic" in families:
        return "IBM Plex Sans Arabic"
    if "Segoe UI" in families:
        return "Segoe UI"
    return "TkDefaultFont"


def resolve_preview_font_family(
    font_id_or_path: Optional[str],
    fallback_family: str,
    root: Optional[tk.Misc] = None,
) -> str:
    """تحديد اسم عائلة الخط للمعاينة الحية من معرّف مدمج أو مسار ملف TTF/OTF."""
    if not font_id_or_path:
        return fallback_family
    cleaned = font_id_or_path.strip()
    low = cleaned.lower()
    candidate_family = _BUNDLED_FONT_FAMILY_NAMES.get(low)
    if candidate_family is None and os.path.isfile(cleaned):
        _register_private_font(cleaned)
        stem = os.path.splitext(os.path.basename(cleaned))[0]
        for suffix in ("-Regular", "-Bold", "-Light", "-Medium", "-SemiBold"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        candidate_family = stem.replace("_", " ").replace("-", " ")
    if not candidate_family:
        return fallback_family
    try:
        families = set(tkfont.families(root))
        if candidate_family in families:
            return candidate_family
        # مطابقة غير حساسة لحالة الأحرف أو المسافات
        norm = candidate_family.replace(" ", "").lower()
        for fam in families:
            if fam.replace(" ", "").lower() == norm:
                return fam
    except Exception:
        pass
    return fallback_family


class ThemedButton(tk.Button):
    """زر مسطّح حديث يدعم التلوين الكامل وحالات التمرير والتعطيل متوافقاً مع tk.Button."""

    def __init__(
        self,
        master: tk.Misc,
        variant: str = "secondary",
        palette: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        self._variant = variant
        self._palette: Dict[str, Any] = palette or THEMES[DEFAULT_THEME_NAME]
        self._hovered = False

        defaults: Dict[str, Any] = {
            "relief": tk.FLAT,
            "bd": 0,
            "highlightthickness": 1,
            "cursor": "hand2",
            "padx": 12,
            "pady": 6,
            "takefocus": 1,
        }
        for k, v in defaults.items():
            kwargs.setdefault(k, v)

        super().__init__(master, **kwargs)
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.apply_theme(self._palette)

    def _variant_colors(self, palette: Dict[str, Any]) -> Dict[str, str]:
        v = self._variant
        if v == "primary":
            return {
                "bg": palette["primary"],
                "hover": palette["primary_hover"],
                "active": palette["primary_active"],
                "fg": palette["on_primary"],
                "border": palette["primary"],
            }
        if v == "accent":
            return {
                "bg": palette["accent"],
                "hover": palette["accent_hover"],
                "active": palette["accent_hover"],
                "fg": palette["on_accent"],
                "border": palette["accent"],
            }
        if v == "warning":
            return {
                "bg": palette["warning_bg"],
                "hover": palette["warning_hover"],
                "active": palette["warning_hover"],
                "fg": palette["warning_fg"],
                "border": palette["warning_border"],
            }
        if v == "danger":
            return {
                "bg": palette["danger_bg"],
                "hover": palette["danger_hover"],
                "active": palette["danger_hover"],
                "fg": palette["danger_fg"],
                "border": palette["danger_border"],
            }
        if v == "ghost":
            return {
                "bg": palette["surface_alt"],
                "hover": palette["surface_hover"],
                "active": palette["surface_hover"],
                "fg": palette["text_secondary"],
                "border": palette["border"],
            }
        return {
            "bg": palette["secondary_btn_bg"],
            "hover": palette["secondary_btn_hover"],
            "active": palette["secondary_btn_hover"],
            "fg": palette["secondary_btn_fg"],
            "border": palette["secondary_btn_border"],
        }

    def _sync_appearance(self) -> None:
        p = self._palette
        try:
            is_disabled = str(self.cget("state")) == "disabled"
        except tk.TclError:
            return
        if is_disabled:
            super().configure(
                bg=p["disabled_bg"],
                fg=p["disabled_fg"],
                activebackground=p["disabled_bg"],
                activeforeground=p["disabled_fg"],
                disabledforeground=p["disabled_fg"],
                highlightbackground=p["disabled_border"],
                highlightcolor=p["disabled_border"],
                cursor="arrow",
            )
            return
        colors = self._variant_colors(p)
        bg = colors["hover"] if self._hovered else colors["bg"]
        super().configure(
            bg=bg,
            fg=colors["fg"],
            activebackground=colors["active"],
            activeforeground=colors["fg"],
            disabledforeground=p["disabled_fg"],
            highlightbackground=colors["border"],
            highlightcolor=p["accent"],
            cursor="hand2",
        )

    def apply_theme(self, palette: Dict[str, Any], variant: Optional[str] = None) -> None:
        self._palette = palette
        if variant is not None:
            self._variant = variant
        self._sync_appearance()

    def _on_enter(self, _event=None) -> None:
        try:
            if str(self.cget("state")) != "disabled":
                self._hovered = True
                self._sync_appearance()
        except tk.TclError:
            pass

    def _on_leave(self, _event=None) -> None:
        self._hovered = False
        self._sync_appearance()

    def configure(self, cnf: Optional[Dict[str, Any]] = None, **kw: Any) -> Any:
        state_changed = (isinstance(cnf, dict) and "state" in cnf) or ("state" in kw)
        res = super().configure(cnf, **kw)
        if state_changed:
            if str(self.cget("state")) == "disabled":
                self._hovered = False
            self._sync_appearance()
        return res

    config = configure


class ThemedCheckbutton(tk.Frame):
    """مربع اختيار RTL حادّ الوضوح على HiDPI متوافق مع BooleanVar و invoke/state."""

    def __init__(
        self,
        master: tk.Misc,
        text: str = "",
        variable: Optional[tk.BooleanVar] = None,
        palette: Optional[Dict[str, Any]] = None,
        font: Any = None,
        dpi_scale: float = 1.0,
        command: Optional[Any] = None,
        state: str = tk.NORMAL,
    ) -> None:
        self._palette: Dict[str, Any] = palette or THEMES[DEFAULT_THEME_NAME]
        self._var: tk.BooleanVar = variable if variable is not None else tk.BooleanVar(value=False)
        self._command = command
        self._state = str(state)
        self._hovered = False
        self._dpi_scale = max(1.0, float(dpi_scale))
        self._trace_id: Optional[str] = None

        super().__init__(master, bd=0, highlightthickness=0, takefocus=1, cursor="hand2")

        box_size = max(16, int(round(16 * self._dpi_scale)))
        self._box_wrap = tk.Frame(
            self,
            width=box_size,
            height=box_size,
            bd=0,
            highlightthickness=1,
        )
        self._box_wrap.pack_propagate(False)
        self._box_wrap.pack(side=tk.RIGHT, padx=(8, 0), pady=2)

        self._box = tk.Label(
            self._box_wrap,
            text="",
            font=("Segoe UI Symbol", 9, "bold"),
            bd=0,
            highlightthickness=0,
            anchor="center",
        )
        self._box.pack(fill=tk.BOTH, expand=True)

        self._label = tk.Label(
            self,
            text=text,
            font=font if font is not None else ("Segoe UI", 9),
            anchor="e",
            justify=tk.RIGHT,
            bd=0,
            highlightthickness=0,
        )
        self._label.pack(side=tk.RIGHT, fill=tk.X, expand=True)

        for widget in (self, self._box_wrap, self._box, self._label):
            widget.bind("<Button-1>", self._on_click, add="+")
            widget.bind("<Enter>", self._on_enter, add="+")
            widget.bind("<Leave>", self._on_leave, add="+")
        self.bind("<space>", self._on_click, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")

        try:
            self._trace_id = self._var.trace_add("write", self._on_var_changed)
        except Exception:
            self._trace_id = None

        self.apply_theme(self._palette)

    def _on_destroy(self, event=None) -> None:
        if (event is None or getattr(event, "widget", None) is self) and self._trace_id is not None:
            try:
                self._var.trace_remove("write", self._trace_id)
            except Exception:
                pass
            self._trace_id = None

    def _on_var_changed(self, *_args: Any) -> None:
        self._sync_appearance()

    def _on_enter(self, _event=None) -> None:
        if self._state != tk.DISABLED:
            self._hovered = True
            self._sync_appearance()

    def _on_leave(self, _event=None) -> None:
        self._hovered = False
        self._sync_appearance()

    def _on_click(self, _event=None) -> str:
        if self._state == tk.DISABLED:
            return "break"
        self.invoke()
        return "break"

    def invoke(self) -> None:
        if self._state == tk.DISABLED:
            return
        self._var.set(not bool(self._var.get()))
        if self._command is not None:
            self._command()

    def _sync_appearance(self) -> None:
        p = self._palette
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        checked = bool(self._var.get())
        disabled = self._state == tk.DISABLED
        surface_bg = p["surface"]
        super().configure(bg=surface_bg, cursor="arrow" if disabled else "hand2")

        if disabled:
            box_bg = p["disabled_bg"]
            box_fg = p["disabled_fg"]
            box_border = p["disabled_border"]
            lbl_fg = p["disabled_fg"]
        elif checked:
            box_bg = p["primary_hover"] if self._hovered else p["primary"]
            box_fg = p["on_primary"]
            box_border = box_bg
            lbl_fg = p["text"]
        else:
            box_bg = p["surface_hover"] if self._hovered else p["inset"]
            box_fg = p["text"]
            box_border = p["accent"] if self._hovered else p["border_strong"]
            lbl_fg = p["text"]

        self._box_wrap.configure(
            bg=box_bg,
            highlightbackground=box_border,
            highlightcolor=p["accent"],
        )
        self._box.configure(
            text="✓" if checked else "",
            bg=box_bg,
            fg=box_fg,
            cursor="arrow" if disabled else "hand2",
        )
        self._label.configure(
            bg=surface_bg,
            fg=lbl_fg,
            cursor="arrow" if disabled else "hand2",
        )

    def apply_theme(self, palette: Dict[str, Any]) -> None:
        self._palette = palette
        self._sync_appearance()

    def configure(self, cnf: Optional[Dict[str, Any]] = None, **kw: Any) -> Any:
        merged: Dict[str, Any] = {}
        if isinstance(cnf, dict):
            merged.update(cnf)
        merged.update(kw)
        if "state" in merged:
            self._state = str(merged.pop("state"))
            if self._state == tk.DISABLED:
                self._hovered = False
        if "text" in merged:
            self._label.configure(text=merged.pop("text"))
        if "font" in merged:
            self._label.configure(font=merged.pop("font"))
        res = super().configure(**merged) if merged else None
        self._sync_appearance()
        return res

    config = configure

    def cget(self, key: str) -> Any:
        if key == "state":
            return self._state
        if key == "text":
            return self._label.cget("text")
        return super().cget(key)


def configure_ttk_styles(
    root: tk.Misc,
    style: ttk.Style,
    palette: Dict[str, Any],
    ui_font: str,
    dpi_scale: float = 1.0,
) -> None:
    """تهيئة ثيم clam المدمج وتنسيق عناصر ttk لتنسجم مع الألوان المخصصة."""
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    p = palette
    s = max(1.0, float(dpi_scale))
    cb_pad_x = max(8, int(round(8 * s)))
    cb_pad_y = max(5, int(round(5 * s)))
    pb_thick = max(8, int(round(8 * s)))
    sb_width = max(11, int(round(12 * s)))

    style.configure(".", font=(ui_font, 9), background=p["bg"], foreground=p["text"])
    style.configure("TFrame", background=p["bg"])
    style.configure("Surface.TFrame", background=p["surface"])

    style.configure(
        "Card.TCheckbutton",
        background=p["surface"],
        foreground=p["text"],
        indicatorbackground=p["inset"],
        indicatorforeground=p["primary"],
        indicatorrelief=tk.FLAT,
        indicatormargin=4,
        padding=(2, 3),
        font=(ui_font, 9),
    )
    style.map(
        "Card.TCheckbutton",
        background=[("active", p["surface"]), ("disabled", p["surface"])],
        foreground=[("disabled", p["disabled_fg"])],
        indicatorbackground=[
            ("selected", p["primary"]),
            ("active", p["surface_hover"]),
        ],
        indicatorforeground=[("selected", p["on_primary"])],
    )

    style.configure(
        "Modern.TCombobox",
        fieldbackground=p["inset"],
        background=p["secondary_btn_bg"],
        foreground=p["text"],
        arrowcolor=p["text_secondary"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        selectbackground=p["accent"],
        selectforeground=p["on_accent"],
        padding=(cb_pad_x, cb_pad_y),
        font=(ui_font, 9),
    )
    style.map(
        "Modern.TCombobox",
        fieldbackground=[("readonly", p["inset"]), ("disabled", p["disabled_bg"])],
        foreground=[("readonly", p["text"]), ("disabled", p["disabled_fg"])],
        background=[("active", p["secondary_btn_hover"])],
        bordercolor=[("focus", p["accent"]), ("active", p["border_strong"])],
        arrowcolor=[("disabled", p["disabled_fg"])],
    )

    style.configure(
        "Modern.Horizontal.TProgressbar",
        troughcolor=p["inset"],
        background=p["accent"],
        bordercolor=p["border"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
        thickness=pb_thick,
    )
    style.configure(
        "Success.Horizontal.TProgressbar",
        troughcolor=p["inset"],
        background=p["primary"],
        bordercolor=p["border"],
        lightcolor=p["primary"],
        darkcolor=p["primary"],
        thickness=pb_thick,
    )

    style.configure(
        "Modern.Vertical.TScrollbar",
        background=p["secondary_btn_bg"],
        troughcolor=p["inset"],
        bordercolor=p["inset"],
        arrowcolor=p["text_muted"],
        gripcount=0,
        width=sb_width,
    )
    style.map(
        "Modern.Vertical.TScrollbar",
        background=[("active", p["border_strong"])],
    )

    # تلوين القائمة المنسدلة للـ Combobox على ويندوز
    try:
        root.option_add("*TCombobox*Listbox.background", p["surface"])
        root.option_add("*TCombobox*Listbox.foreground", p["text"])
        root.option_add("*TCombobox*Listbox.selectBackground", p["accent"])
        root.option_add("*TCombobox*Listbox.selectForeground", p["on_accent"])
        root.option_add("*TCombobox*Listbox.font", (ui_font, 9))
    except tk.TclError:
        pass
