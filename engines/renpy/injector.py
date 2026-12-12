# -*- coding: utf-8 -*-
"""حاقن الترجمة والخطوط العربية ودعم RTL الرسمي لمحرك Ren'Py (6.99 / 7.x / 8.x)."""

import json
import os
import re
import struct
import uuid
from typing import Dict, List, Optional, Tuple

from core.backup import BackupManager, atomic_write_text
from core.fonts import (
    deploy_normalized_arabic_font,
    resolve_arabic_font_path,
    resolve_arabic_font_weights,
)
from core.models import EngineInfo, InjectionResult
from engines.renpy.detector import detect_renpy_version_and_harfbuzz, resolve_renpy_game_root
from engines.renpy.rpa_parser import list_rpa_font_members, parse_rpa_index, read_rpa_member
from engines.renpy.rpy_parser import escape_renpy_string
from engines.renpy.scanner import collect_renpy_sources


_ICON_FONT_RE = re.compile(
    r"(?:icon|awesome|symbol|emoji|glyph|dingbat|webdings|wingdings|material)",
    re.IGNORECASE,
)
_CJK_FONT_NAME_RE = re.compile(
    r"(?:cjk|youyuan|simhei|simsun|msyh|noto.*(?:jp|sc|tc|kr|cjk)|sourcehan|"
    r"meiryo|hiragino|malgun|nanum|yahei|heiti|mingliu|batang|gulim|kaiti|fangsong|mplus|vlgothic)",
    re.IGNORECASE,
)
_CJK_RANGES = (
    (0x4E00, 0x9FFF),  # CJK Unified Ideographs
    (0x3040, 0x30FF),  # Hiragana & Katakana
    (0xAC00, 0xD7AF),  # Hangul Syllables
)
_RENPY_TEMPLATE_PH_RE = re.compile(
    r"\{[0-9A-Za-z_]*\}|%[-+#0 ]*[0-9]*(?:\.[0-9]+)?[sdifuxXoOgGc]"
)


def _count_range_overlap(start: int, end: int) -> int:
    total = 0
    for r_start, r_end in _CJK_RANGES:
        if start <= r_end and end >= r_start:
            total += min(end, r_end) - max(start, r_start) + 1
    return total


def _iter_sfnt_cmap_ranges(data: bytes):
    """تكرار نطاقات الترميز (start, end) من جداول cmap لخطوط TTF/OTF/TTC."""
    if not data or len(data) < 12:
        return
    font_offsets: List[int] = []
    if data.startswith(b"ttcf"):
        if len(data) < 12:
            return
        try:
            num_fonts = struct.unpack_from(">I", data, 8)[0]
        except struct.error:
            return
        for idx in range(min(num_fonts, 64)):
            pos = 12 + idx * 4
            if pos + 4 > len(data):
                break
            font_offsets.append(struct.unpack_from(">I", data, pos)[0])
    else:
        font_offsets.append(0)

    for base_off in font_offsets:
        if base_off < 0 or base_off + 12 > len(data):
            continue
        try:
            num_tables = struct.unpack_from(">H", data, base_off + 4)[0]
        except struct.error:
            continue

        cmap_off: Optional[int] = None
        for i in range(min(num_tables, 256)):
            pos = base_off + 12 + i * 16
            if pos + 16 > len(data):
                break
            tag, _, off, _ = struct.unpack_from(">4sIII", data, pos)
            if tag == b"cmap":
                cmap_off = off
                break
        if cmap_off is None or cmap_off + 4 > len(data):
            continue

        num_sub = struct.unpack_from(">H", data, cmap_off + 2)[0]
        for i in range(min(num_sub, 64)):
            sub_hdr = cmap_off + 4 + i * 8
            if sub_hdr + 8 > len(data):
                break
            pid, eid, sub_off = struct.unpack_from(">HHI", data, sub_hdr)
            if (pid, eid) not in ((3, 1), (3, 10), (0, 3), (0, 4)):
                continue
            pos = cmap_off + sub_off
            if pos + 2 > len(data):
                continue
            fmt = struct.unpack_from(">H", data, pos)[0]
            if fmt == 4 and pos + 14 <= len(data):
                seg_count = struct.unpack_from(">H", data, pos + 6)[0] // 2
                end_off = pos + 14
                start_off = end_off + 2 * seg_count + 2
                if start_off + 2 * seg_count > len(data):
                    continue
                for s_i in range(seg_count):
                    e_cp = struct.unpack_from(">H", data, end_off + 2 * s_i)[0]
                    s_cp = struct.unpack_from(">H", data, start_off + 2 * s_i)[0]
                    if s_cp <= e_cp and s_cp != 0xFFFF:
                        yield s_cp, e_cp
            elif fmt == 12 and pos + 16 <= len(data):
                ng = struct.unpack_from(">I", data, pos + 12)[0]
                for g in range(min(ng, 25000)):
                    g_off = pos + 16 + g * 12
                    if g_off + 12 > len(data):
                        break
                    s_cp, e_cp, _ = struct.unpack_from(">III", data, g_off)
                    if s_cp <= e_cp:
                        yield s_cp, e_cp


def _font_bytes_have_cjk(data: bytes) -> bool:
    """التحقق عبر جدول cmap في SFNT/TTC من كون الخط مخصصاً للغات CJK لتفادي استبداله."""
    cjk_hits = 0
    for s_cp, e_cp in _iter_sfnt_cmap_ranges(data):
        cjk_hits += _count_range_overlap(s_cp, e_cp)
        if cjk_hits >= 100:
            return True
    return False


def _font_bytes_have_arabic_pfb(data: bytes) -> bool:
    """التحقق من تغطية الخط لأشكال العرض العربية (Presentation Forms-B) المطلوبة في إصدارات FriBidi."""
    if not data or len(data) < 12:
        return False
    covered = set()
    for s_cp, e_cp in _iter_sfnt_cmap_ranges(data):
        if s_cp <= 0xFEFC and e_cp >= 0xFE80:
            covered.update(range(max(s_cp, 0xFE80), min(e_cp, 0xFEFC) + 1))
            if len(covered) >= 80:
                return True
    return len(covered) >= 80


def _remove_if_exists(path: str) -> None:
    if os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _build_zz_arabic_strings_rpy(strings_map: Dict[str, str]) -> str:
    """توليد ملف ترجمة السلاسل الرسمي (translate arabic strings:) المتوافق مع Ren'Py."""
    lines = [
        "# -*- coding: utf-8 -*-",
        "# Auto-generated by LingoForge — Official Ren'Py Arabic String Translations",
        "",
        "translate arabic strings:",
        "",
    ]
    if not strings_map:
        lines.append("    pass")
        lines.append("")
        return "\n".join(lines)

    for old_text in sorted(strings_map.keys()):
        new_text = strings_map[old_text]
        if not old_text or not new_text:
            continue
        lines.append(f'    old "{escape_renpy_string(old_text)}"')
        lines.append(f'    new "{escape_renpy_string(new_text)}"')
        lines.append("")
    return "\n".join(lines)


def _build_zz_arabic_translator_rpy(
    regular_rel: Optional[str],
    bold_rel: Optional[str],
    game_fonts: List[str],
    apply_font: bool = True,
    build_id: Optional[str] = None,
) -> str:
    """توليد سكربت Ren'Py متوافق مع Py2/Py3 وإصدارات 6.99–8.4+ بدون تلويث store."""
    reg_lit = json.dumps(regular_rel or "")
    bold_lit = json.dumps(bold_rel or "")
    fonts_lit = json.dumps(game_fonts, ensure_ascii=True)
    apply_font_lit = "True" if (apply_font and regular_rel) else "False"
    build_id_lit = json.dumps(build_id or uuid.uuid4().hex[:12])

    return f'''# -*- coding: utf-8 -*-
# Auto-generated by LingoForge — Ren'Py Arabic Runtime & RTL Support (6.99–8.4+, Py2/Py3)

init -999 python:
    def _lingoforge_ar_set_language(active):
        import sys as _s
        _m = _s.modules.get("_lingoforge_renpy_ar_rt")
        _rt = getattr(_m, "runtime", None) if _m is not None else None
        if _rt is not None:
            if active:
                _rt.apply_arabic()
            else:
                _rt.restore_originals()

init -999 python hide:
    import io as _ar_io
    import json as _ar_json
    import os as _ar_os
    import re as _ar_re
    import sys as _ar_sys
    import types as _ar_types
    try:
        import builtins as _ar_builtins
    except ImportError:
        import __builtin__ as _ar_builtins

    class _ArRuntime(object):
        _GUI_FONT_ATTRS = (
            "text_font",
            "name_text_font",
            "interface_text_font",
            "button_text_font",
            "choice_button_text_font",
            "system_font",
            "main_font",
        )
        _GUI_SIZE_SPECS = (
            ("quick_button_text_size", 0.72, 12, 14),
            ("check_button_text_size", 0.85, 14, 18),
            ("radio_button_text_size", 0.85, 14, 18),
        )
        _STYLE_FONT_NAMES = (
            "default",
            "text",
            "say_dialogue",
            "say_label",
            "say_thought",
            "choice_button_text",
            "button_text",
            "label_text",
            "notify_text",
            "nvl_dialogue",
            "nvl_label",
            "nvl_thought",
            "history_text",
            "history_name_text",
            "confirm_prompt_text",
            "input",
            "quick_button_text",
            "check_button_text",
            "radio_button_text",
            "navigation_button_text",
            "slot_time_text",
            "slot_name_text",
            "page_label_text",
            "page_button_text",
            "tooltip_text",
            "about_text",
            "help_text",
            "mm_button_text",
            "gm_button_text",
            "prefs_button_text",
            "prefs_label_text",
            "menu_choice",
            "menu_choice_button_text",
            "menu_caption",
            "file_picker_button_text",
            "file_picker_nav_button_text",
            "yesno_label_text",
            "prompt",
        )
        _STYLE_SIZE_SPECS = (
            ("quick_button_text", "quick_button_text_size", 0.72, 12, 14),
            ("check_button_text", "check_button_text_size", 0.85, 14, 18),
            ("radio_button_text", "radio_button_text_size", 0.85, 14, 18),
        )
        _ALIGN_STYLE_NAMES = (
            "say_dialogue",
            "say_thought",
            "nvl_dialogue",
            "nvl_thought",
            "history_text",
        )

        def __init__(self, store_ns, builtins_mod, io_mod, json_mod, os_mod, re_mod, sys_mod):
            self._store = store_ns
            self.py_dict = builtins_mod.dict
            self.py_list = builtins_mod.list
            self.py_bytes = builtins_mod.bytes
            self.py_tuple = builtins_mod.tuple
            try:
                self.str_types = (builtins_mod.basestring,)
            except AttributeError:
                self.str_types = (builtins_mod.str,)

            self._io = io_mod
            self._json = json_mod
            self._os = os_mod
            self._re = re_mod
            self._sys = sys_mod
            self._unset = object()

            self._regular_font = {reg_lit}
            self._bold_font = {bold_lit}
            self._game_fonts = self.py_list({fonts_lit})
            self._apply_font = {apply_font_lit}
            self._build_id = {build_id_lit}

            self._protected_font_re = re_mod.compile(
                r"(?:icon|awesome|symbol|emoji|glyph|dingbat|webdings|wingdings|material|"
                r"cjk|youyuan|simhei|simsun|msyh|noto.*(?:jp|sc|tc|kr|cjk)|sourcehan|"
                r"meiryo|hiragino|malgun|nanum|yahei|heiti|mingliu|batang|gulim|kaiti|fangsong|mplus|vlgothic)",
                re_mod.IGNORECASE,
            )

            self._saved = self.py_dict({{
                "captured": False,
                "rtl": False,
                "gui_fonts": self.py_dict(),
                "gui_sizes": self.py_dict(),
                "style_fonts": self.py_dict(),
                "style_sizes": self.py_dict(),
                "style_aligns": self.py_dict(),
                "font_map": self.py_dict(),
                "default_shaper": self._unset,
                "default_reading_order": self._unset,
            }})

            self.data = self.py_dict({{
                "by_id": self.py_dict(),
                "by_source": self.py_dict(),
                "character_names": self.py_dict(),
                "ui_exact_fallback": self.py_dict(),
                "templates": self.py_list(),
            }})
            self._tmpl_by_prefix = self.py_dict()
            self._tmpl_short = self.py_list()
            self._tmpl_ph_re = re_mod.compile(
                r"\\{{(?:[0-9]+|[A-Za-z_][A-Za-z0-9_]*)\\}}|\\{{\\}}|%[-+#0 ]*[0-9]*(?:\\.[0-9]+)?[sdifuxXoOgGc]"
            )
            self._last_tl_ids = self.py_list([None, None])
            self._active_say_nodes = self.py_dict()
            self._lang_screens = self.py_dict()
            self._inspected_screens = self.py_dict()
            self._in_apply = False
            self._applied = False
            self._lang_expr_re = re_mod.compile(
                r"\\b(?:Language|change_language)\\s*\\(|\\bpreferences\\.language\\b"
            )
            self._native_ar_expr_re = re_mod.compile(
                r"""\\bLanguage\\s*\\(\\s*['"]arabic['"]\\s*\\)"""
            )
            self._return_expr_re = re_mod.compile(r"\\bReturn\\s*\\(")

        def _get_mod(self, full_name, renpy_attr):
            mod = self._sys.modules.get(full_name)
            if mod is not None:
                return mod
            renpy_obj = self._store.get("renpy")
            if renpy_obj is not None and renpy_attr:
                mod = getattr(renpy_obj, renpy_attr, None)
                if mod is not None:
                    return mod
            return renpy_obj if full_name == "renpy.exports" else None

        def _get_prefs(self):
            game_mod = self._get_mod("renpy.game", "game")
            prefs = getattr(game_mod, "preferences", None) if game_mod is not None else None
            if prefs is None:
                prefs = self._store.get("_preferences")
            return prefs

        def _get_style(self, style_obj, sname):
            if style_obj is None:
                return None
            exists_fn = getattr(style_obj, "exists", None)
            if callable(exists_fn):
                try:
                    if not exists_fn(sname):
                        return None
                except Exception:
                    pass
            try:
                return getattr(style_obj, sname, None)
            except Exception:
                return None

        def _is_protected_font_name(self, font_name):
            if not isinstance(font_name, self.str_types) or not font_name:
                return False
            if font_name in (self._regular_font, self._bold_font):
                return False
            return bool(self._protected_font_re.search(font_name))

        def _safe_getattr(self, obj, attr, default=None):
            if obj is None:
                return default
            try:
                return getattr(obj, attr, default)
            except Exception:
                return default

        def _cfg_get(self, config_obj, attr, default=None):
            return self._safe_getattr(config_obj, attr, default)

        def _resolve_font_alias(self, font_spec, config_obj):
            if isinstance(font_spec, self.str_types) and config_obj is not None:
                fn_map = self._cfg_get(config_obj, "font_name_map", None)
                if fn_map and font_spec in fn_map:
                    return fn_map[font_spec]
            return font_spec

        def _extract_font_names_from_spec(self, font_spec, config_obj):
            names = self.py_list()
            fg_cls = self._store.get("FontGroup")
            if fg_cls is not None and isinstance(font_spec, fg_cls):
                fmap = self._safe_getattr(font_spec, "map", None)
                if isinstance(fmap, self.py_dict):
                    for v in fmap.values():
                        resolved = self._resolve_font_alias(v, config_obj)
                        if isinstance(resolved, self.str_types) and resolved and resolved not in names:
                            names.append(resolved)
                fonts_seq = self._safe_getattr(font_spec, "fonts", None)
                if fonts_seq:
                    for v in fonts_seq:
                        resolved = self._resolve_font_alias(v, config_obj)
                        if isinstance(resolved, self.str_types) and resolved and resolved not in names:
                            names.append(resolved)
                return names
            resolved = self._resolve_font_alias(font_spec, config_obj)
            if isinstance(resolved, self.str_types) and resolved:
                names.append(resolved)
            return names

        @staticmethod
        def _is_arabic_override_cp(cp):
            if not isinstance(cp, int):
                return False
            return (
                (0x0020 <= cp <= 0x007E)
                or (0x00AB <= cp <= 0x00BB)
                or (0x0600 <= cp <= 0x06FF)
                or (0x0750 <= cp <= 0x077F)
                or (0x08A0 <= cp <= 0x08FF)
                or (0x200C <= cp <= 0x2027)
                or (0xFB50 <= cp <= 0xFDFF)
                or (0xFE70 <= cp <= 0xFEFF)
            )

        def _add_font_fallback(self, fg, fallback_font):
            if not isinstance(fallback_font, self.str_types) or not fallback_font:
                return False
            try:
                fg.add(fallback_font, None, None)
                return True
            except Exception:
                try:
                    fg.add(fallback_font, 0x0000, 0xFFFF)
                    return True
                except Exception:
                    return False

        def _make_font_spec(self, orig_font):
            config_obj = self._store.get("config")
            orig_font = self._resolve_font_alias(orig_font, config_obj)
            if not self._regular_font:
                return orig_font
            fg_cls = self._store.get("FontGroup")
            if fg_cls is None:
                return self._regular_font
            if orig_font is None or orig_font == self._regular_font:
                return self._regular_font
            if self._safe_getattr(orig_font, "_ar_wrapped", False):
                return orig_font
            is_str = isinstance(orig_font, self.str_types)
            is_fg = isinstance(orig_font, fg_cls)
            if is_str and self._is_protected_font_name(orig_font):
                return orig_font
            if not (is_str or is_fg) or (is_str and not orig_font):
                return self._regular_font
            try:
                fg = fg_cls()
                fg.add(self._regular_font, 0x0020, 0x007E)
                fg.add(self._regular_font, 0x00AB, 0x00BB)
                fg.add(self._regular_font, 0x0600, 0x06FF)
                fg.add(self._regular_font, 0x0750, 0x077F)
                fg.add(self._regular_font, 0x08A0, 0x08FF)
                fg.add(self._regular_font, 0x200C, 0x2027)
                fg.add(self._regular_font, 0xFB50, 0xFDFF)
                fg.add(self._regular_font, 0xFE70, 0xFEFF)
                if is_str:
                    if not self._add_font_fallback(fg, orig_font):
                        return self._regular_font
                else:
                    # تفكيك FontGroup القائم إلى أسماء خطوط نصية فقط لتفادي تمرير كائن FontGroup إلى get_font()
                    added_any = False
                    orig_map = self._safe_getattr(orig_font, "map", None)
                    if isinstance(orig_map, self.py_dict) and orig_map:
                        int_items = self.py_list()
                        for cp_key, sub_font in orig_map.items():
                            if isinstance(cp_key, int) and not self._is_arabic_override_cp(cp_key):
                                resolved_sub = self._resolve_font_alias(sub_font, config_obj)
                                if isinstance(resolved_sub, self.str_types) and resolved_sub:
                                    int_items.append((cp_key, resolved_sub))
                        int_items.sort()
                        if int_items:
                            span_start = int_items[0][0]
                            span_end = span_start
                            span_font = int_items[0][1]
                            for cp_val, sub_font in int_items[1:]:
                                if sub_font == span_font and cp_val == span_end + 1:
                                    span_end = cp_val
                                else:
                                    try:
                                        fg.add(span_font, span_start, span_end)
                                        added_any = True
                                    except Exception:
                                        pass
                                    span_start = cp_val
                                    span_end = cp_val
                                    span_font = sub_font
                            try:
                                fg.add(span_font, span_start, span_end)
                                added_any = True
                            except Exception:
                                pass
                        def_sub = self._resolve_font_alias(orig_map.get(None), config_obj)
                        if self._add_font_fallback(fg, def_sub):
                            added_any = True
                    if not added_any:
                        sub_names = self._extract_font_names_from_spec(orig_font, config_obj)
                        if sub_names and self._add_font_fallback(fg, sub_names[0]):
                            added_any = True
                    if not added_any:
                        return self._regular_font
                fg._ar_wrapped = True
                return fg
            except Exception:
                return self._regular_font

        @staticmethod
        def _scaled_button_size(orig_sz, ratio, min_sz, floor_trigger):
            if isinstance(orig_sz, (int, float)) and orig_sz >= floor_trigger:
                return max(min_sz, int(round(orig_sz * ratio)))
            return None

        def _rebuild_styles(self):
            style_obj = self._store.get("style")
            rebuilt = False
            if style_obj is not None and hasattr(style_obj, "rebuild"):
                try:
                    style_obj.rebuild()
                    rebuilt = True
                except Exception:
                    pass
            if not rebuilt:
                style_mod = self._get_mod("renpy.style", "style")
                if style_mod is not None and hasattr(style_mod, "rebuild"):
                    try:
                        style_mod.rebuild()
                    except Exception:
                        pass
            font_mod = self._get_mod("renpy.text.font", None)
            if font_mod is not None and hasattr(font_mod, "free_memory"):
                try:
                    font_mod.free_memory()
                except Exception:
                    pass

        def capture_originals(self):
            if self._saved["captured"]:
                return
            self._saved["captured"] = True
            config_obj = self._store.get("config")
            self._saved["rtl"] = bool(self._cfg_get(config_obj, "rtl", False))
            try:
                fmap = self._cfg_get(config_obj, "font_replacement_map", None)
                self._saved["font_map"] = self.py_dict(fmap or self.py_dict())
            except Exception:
                self._saved["font_map"] = self.py_dict()

            gui_obj = self._store.get("gui")
            if gui_obj is not None:
                for attr in self._GUI_FONT_ATTRS:
                    if hasattr(gui_obj, attr):
                        self._saved["gui_fonts"][attr] = getattr(gui_obj, attr)
                for sattr, _, _, _ in self._GUI_SIZE_SPECS:
                    if hasattr(gui_obj, sattr):
                        self._saved["gui_sizes"][sattr] = getattr(gui_obj, sattr)

            style_obj = self._store.get("style")
            if style_obj is not None:
                for sname in self._STYLE_FONT_NAMES:
                    st = self._get_style(style_obj, sname)
                    if st is not None:
                        try:
                            self._saved["style_fonts"][sname] = getattr(st, "font", None)
                        except Exception:
                            pass
                for sname, _, _, _, _ in self._STYLE_SIZE_SPECS:
                    st = self._get_style(style_obj, sname)
                    if st is not None and hasattr(st, "size"):
                        try:
                            self._saved["style_sizes"][sname] = getattr(st, "size", None)
                        except Exception:
                            pass
                for align_name in self._ALIGN_STYLE_NAMES:
                    st = self._get_style(style_obj, align_name)
                    if st is not None and hasattr(st, "text_align"):
                        try:
                            self._saved["style_aligns"][align_name] = getattr(st, "text_align")
                        except Exception:
                            pass
                def_st = self._get_style(style_obj, "default")
                if def_st is not None:
                    if hasattr(def_st, "shaper"):
                        try:
                            self._saved["default_shaper"] = getattr(def_st, "shaper")
                        except Exception:
                            pass
                    if hasattr(def_st, "reading_order"):
                        try:
                            self._saved["default_reading_order"] = getattr(def_st, "reading_order")
                        except Exception:
                            pass

        def apply_arabic(self):
            if self._in_apply:
                return
            self._in_apply = True
            try:
                self.capture_originals()
                self._applied = True
                config_obj = self._store.get("config")
                if config_obj is not None:
                    try:
                        config_obj.rtl = True
                    except Exception:
                        pass

                style_obj = self._store.get("style")
                gui_obj = self._store.get("gui")
                if style_obj is not None:
                    for align_name in self._ALIGN_STYLE_NAMES:
                        st = self._get_style(style_obj, align_name)
                        if st is not None:
                            try:
                                st.text_align = 1.0
                            except Exception:
                                pass
                    def_st = self._get_style(style_obj, "default")
                    if def_st is not None:
                        try:
                            if hasattr(def_st, "shaper"):
                                def_st.shaper = "harfbuzz"
                            if hasattr(def_st, "reading_order"):
                                def_st.reading_order = "wrtl"
                        except Exception:
                            pass

                if not self._apply_font or not self._regular_font:
                    self._rebuild_styles()
                    return

                if gui_obj is not None:
                    for attr in self._GUI_FONT_ATTRS:
                        if hasattr(gui_obj, attr):
                            try:
                                orig_gfont = self._saved["gui_fonts"].get(attr)
                                setattr(gui_obj, attr, self._make_font_spec(orig_gfont))
                            except Exception:
                                pass
                    for sattr, ratio, min_sz, trig in self._GUI_SIZE_SPECS:
                        orig_gsz = self._saved["gui_sizes"].get(sattr)
                        new_gsz = self._scaled_button_size(orig_gsz, ratio, min_sz, trig)
                        if new_gsz is not None:
                            try:
                                setattr(gui_obj, sattr, new_gsz)
                            except Exception:
                                pass

                if config_obj is not None:
                    fmap = self._cfg_get(config_obj, "font_replacement_map", self._unset)
                    if fmap is self._unset:
                        fmap = None
                    elif fmap is None:
                        try:
                            config_obj.font_replacement_map = self.py_dict()
                            fmap = config_obj.font_replacement_map
                        except Exception:
                            fmap = None

                    if fmap is not None:
                        known_fonts = self.py_list(self._game_fonts)
                        for val in self._saved["gui_fonts"].values():
                            for resolved in self._extract_font_names_from_spec(val, config_obj):
                                if resolved not in known_fonts:
                                    known_fonts.append(resolved)
                        for val in self._saved["style_fonts"].values():
                            for resolved in self._extract_font_names_from_spec(val, config_obj):
                                if resolved not in known_fonts:
                                    known_fonts.append(resolved)

                        for gf in known_fonts:
                            if self._is_protected_font_name(gf):
                                continue
                            for is_bold in (False, True):
                                for is_italic in (False, True):
                                    target_font = self._bold_font if (is_bold and self._bold_font) else self._regular_font
                                    try:
                                        fmap[(gf, is_bold, is_italic)] = (target_font, False, is_italic)
                                    except Exception:
                                        pass

                        if self._bold_font:
                            try:
                                fmap[(self._regular_font, True, False)] = (self._bold_font, False, False)
                                fmap[(self._regular_font, True, True)] = (self._bold_font, False, True)
                            except Exception:
                                pass

                if style_obj is not None:
                    for sname in self._STYLE_FONT_NAMES:
                        st = self._get_style(style_obj, sname)
                        if st is not None:
                            try:
                                orig_sfont = self._saved["style_fonts"].get(sname)
                                st.font = self._make_font_spec(orig_sfont)
                            except Exception:
                                pass
                    for sname, gattr, ratio, min_sz, trig in self._STYLE_SIZE_SPECS:
                        st = self._get_style(style_obj, sname)
                        if st is not None:
                            try:
                                orig_sz = self._saved["style_sizes"].get(sname)
                                if orig_sz is None and gui_obj is not None:
                                    orig_sz = self._saved["gui_sizes"].get(gattr)
                                new_sz = self._scaled_button_size(orig_sz, ratio, min_sz, trig)
                                if new_sz is not None:
                                    st.size = new_sz
                            except Exception:
                                pass

                self._rebuild_styles()
            finally:
                self._in_apply = False

        def _style_uses_ar_font(self, font_val):
            if not self._regular_font:
                return False
            if isinstance(font_val, self.str_types):
                return font_val == self._regular_font or font_val == self._bold_font
            if isinstance(font_val, (self.py_list, self.py_tuple)):
                for item in font_val:
                    if isinstance(item, self.str_types) and (item == self._regular_font or item == self._bold_font):
                        return True
            return False

        def _restore_style_attrs(self, only_leaked_arabic=False):
            changed = False
            config_obj = self._store.get("config")
            if config_obj is not None:
                saved_rtl = self._saved.get("rtl", False)
                if not only_leaked_arabic or bool(self._cfg_get(config_obj, "rtl", False)) != bool(saved_rtl):
                    if not only_leaked_arabic or (bool(self._cfg_get(config_obj, "rtl", False)) and not saved_rtl):
                        try:
                            config_obj.rtl = saved_rtl
                            changed = True
                        except Exception:
                            pass
            style_obj = self._store.get("style")
            if style_obj is not None:
                for sname, val in self._saved["style_fonts"].items():
                    st = self._get_style(style_obj, sname)
                    if st is not None:
                        try:
                            if not only_leaked_arabic or self._style_uses_ar_font(getattr(st, "font", None)):
                                st.font = val
                                changed = True
                        except Exception:
                            pass
                for sname, val in self._saved["style_sizes"].items():
                    st = self._get_style(style_obj, sname)
                    if st is not None and not only_leaked_arabic:
                        try:
                            st.size = val
                        except Exception:
                            pass
                for align_name, val in self._saved["style_aligns"].items():
                    st = self._get_style(style_obj, align_name)
                    if st is not None:
                        try:
                            if not only_leaked_arabic or (getattr(st, "text_align", None) == 1.0 and val != 1.0):
                                st.text_align = val
                                changed = True
                        except Exception:
                            pass
                def_st = self._get_style(style_obj, "default")
                if def_st is not None:
                    if self._saved["default_shaper"] is not self._unset and hasattr(def_st, "shaper"):
                        try:
                            if not only_leaked_arabic or getattr(def_st, "shaper", None) == "harfbuzz":
                                def_st.shaper = self._saved["default_shaper"]
                                changed = True
                        except Exception:
                            pass
                    if self._saved["default_reading_order"] is not self._unset and hasattr(def_st, "reading_order"):
                        try:
                            if not only_leaked_arabic or getattr(def_st, "reading_order", None) == "wrtl":
                                def_st.reading_order = self._saved["default_reading_order"]
                                changed = True
                        except Exception:
                            pass
            if changed:
                self._rebuild_styles()

        def restore_originals(self):
            if not self._saved["captured"] or self._in_apply:
                return
            self._in_apply = True
            self._applied = False
            try:
                config_obj = self._store.get("config")
                if config_obj is not None:
                    try:
                        config_obj.font_replacement_map = self.py_dict(self._saved.get("font_map", self.py_dict()))
                    except Exception:
                        pass

                gui_obj = self._store.get("gui")
                if gui_obj is not None:
                    for attr, val in self._saved["gui_fonts"].items():
                        try:
                            setattr(gui_obj, attr, val)
                        except Exception:
                            pass
                    for sattr, val in self._saved["gui_sizes"].items():
                        try:
                            setattr(gui_obj, sattr, val)
                        except Exception:
                            pass

                self._restore_style_attrs(only_leaked_arabic=False)
                self._rebuild_styles()
            finally:
                self._in_apply = False

        def restore_leaked_arabic_styles(self):
            if not self._saved["captured"] or self._in_apply or self.is_arabic_active():
                return
            self._in_apply = True
            try:
                self._restore_style_attrs(only_leaked_arabic=True)
            finally:
                self._in_apply = False

        def load_translation_data(self):
            raw_text = None
            exp_mod = self._get_mod("renpy.exports", "exports")
            config_obj = self._store.get("config")
            if exp_mod is not None and hasattr(exp_mod, "file"):
                try:
                    with exp_mod.file("tl/arabic/zz_arabic_data.json") as fp:
                        raw_bytes = fp.read()
                    if isinstance(raw_bytes, bytes):
                        raw_text = raw_bytes.decode("utf-8", "replace")
                    else:
                        raw_text = raw_bytes
                except Exception:
                    pass

            if raw_text is None:
                try:
                    gamedir = getattr(config_obj, "gamedir", "") if config_obj is not None else ""
                    if gamedir:
                        fpath = self._os.path.join(gamedir, "tl", "arabic", "zz_arabic_data.json")
                        if self._os.path.isfile(fpath):
                            with self._io.open(fpath, "r", encoding="utf-8") as fp:
                                raw_text = fp.read()
                except Exception:
                    pass

            if raw_text:
                try:
                    loaded = self._json.loads(raw_text)
                    if isinstance(loaded, self.py_dict):
                        for key in ("by_id", "by_source", "character_names", "ui_exact_fallback"):
                            val = loaded.get(key)
                            if isinstance(val, self.py_dict):
                                self.data[key] = val
                        tmpl_val = loaded.get("templates")
                        if isinstance(tmpl_val, self.py_list):
                            self.data["templates"] = tmpl_val
                            self._compile_templates()
                except Exception:
                    pass

        def is_arabic_active(self):
            try:
                prefs = self._get_prefs()
                lang = getattr(prefs, "language", None) if prefs is not None else None
                if lang == "arabic":
                    return True
                config_obj = self._store.get("config")
                if lang is None and config_obj is not None and getattr(config_obj, "language", None) == "arabic":
                    return True
            except Exception:
                pass
            return False

        def lookup_dialogue(self, what, identifier=None, alternate=None, allow_ctx_tl=True):
            if not isinstance(what, self.str_types) or not what:
                return what
            by_id = self.data.get("by_id") or {{}}
            for cand_id in (identifier, alternate):
                if cand_id and cand_id in by_id:
                    return by_id[cand_id]
            if allow_ctx_tl:
                if self._last_tl_ids[0] or self._last_tl_ids[1]:
                    for cand_id in self._last_tl_ids:
                        if cand_id and cand_id in by_id:
                            return by_id[cand_id]
                game_mod = self._get_mod("renpy.game", "game")
                if game_mod is not None and hasattr(game_mod, "context"):
                    try:
                        _ctx = game_mod.context()
                        for cand_id in (
                            getattr(_ctx, "translate_identifier", None),
                            getattr(_ctx, "alternate_translate_identifier", None),
                        ):
                            if cand_id and cand_id in by_id:
                                return by_id[cand_id]
                    except Exception:
                        pass
            by_source = self.data.get("by_source") or {{}}
            if what in by_source:
                return by_source[what]
            norm = what.replace("\\r\\n", "\\n")
            if norm in by_source:
                return by_source[norm]
            tmpl_hit = self._match_template(norm)
            if tmpl_hit is not None:
                return tmpl_hit
            return what

        def lookup_character_name(self, who):
            if not isinstance(who, self.str_types) or not who:
                return who
            names = self.data.get("character_names") or {{}}
            return names.get(who, who)

        def _compile_templates(self):
            self._tmpl_by_prefix = self.py_dict()
            self._tmpl_short = self.py_list()
            raw_list = self.data.get("templates")
            if not isinstance(raw_list, self.py_list):
                return
            re_mod = self._re
            ph_re = self._tmpl_ph_re
            dotall_flag = getattr(re_mod, "DOTALL", 16)
            for item in raw_list:
                if not isinstance(item, self.py_list) or len(item) < 2:
                    continue
                src_tmpl = item[0]
                dst_tmpl = item[1]
                if not isinstance(src_tmpl, self.str_types) or not isinstance(dst_tmpl, self.str_types):
                    continue
                if not src_tmpl or not dst_tmpl:
                    continue
                src_matches = self.py_list(ph_re.finditer(src_tmpl))
                dst_matches = self.py_list(ph_re.finditer(dst_tmpl))
                if not src_matches or len(src_matches) != len(dst_matches) or len(src_matches) > 4:
                    continue
                src_tokens = self.py_list()
                regex_parts = self.py_list(["^"])
                static_chars = 0
                pos = 0
                for m in src_matches:
                    lit = src_tmpl[pos:m.start()]
                    if lit:
                        static_chars += len(lit.replace(" ", "").replace("\\t", "").replace("\\n", ""))
                        regex_parts.append(re_mod.escape(lit))
                    regex_parts.append("(.+?)")
                    src_tokens.append(m.group(0))
                    pos = m.end()
                tail = src_tmpl[pos:]
                if tail:
                    static_chars += len(tail.replace(" ", "").replace("\\t", "").replace("\\n", ""))
                    regex_parts.append(re_mod.escape(tail))
                regex_parts.append("$")
                if static_chars < 3:
                    continue
                dst_tokens = self.py_list([m.group(0) for m in dst_matches])
                used = self.py_list([False] * len(src_tokens))
                dst_map = self.py_list()
                mapping_ok = True
                for d_tok in dst_tokens:
                    found_idx = -1
                    for s_i, s_tok in enumerate(src_tokens):
                        if not used[s_i] and s_tok == d_tok:
                            found_idx = s_i
                            used[s_i] = True
                            break
                    if found_idx < 0:
                        for s_i, s_tok in enumerate(src_tokens):
                            if not used[s_i]:
                                found_idx = s_i
                                used[s_i] = True
                                break
                    if found_idx < 0:
                        mapping_ok = False
                        break
                    dst_map.append(found_idx)
                if not mapping_ok:
                    continue
                dst_parts = self.py_list()
                d_pos = 0
                for d_m in dst_matches:
                    dst_parts.append(dst_tmpl[d_pos:d_m.start()])
                    d_pos = d_m.end()
                dst_parts.append(dst_tmpl[d_pos:])
                try:
                    compiled_re = re_mod.compile("".join(regex_parts), dotall_flag)
                except Exception:
                    continue
                first_lit = src_tmpl[:src_matches[0].start()]
                entry = (compiled_re, dst_parts, dst_map)
                if len(first_lit) >= 2:
                    pfx = first_lit[:2]
                    bucket = self._tmpl_by_prefix.get(pfx)
                    if bucket is None:
                        bucket = self.py_list()
                        self._tmpl_by_prefix[pfx] = bucket
                    bucket.append(entry)
                else:
                    self._tmpl_short.append(entry)

        def _match_template(self, text):
            if not isinstance(text, self.str_types) or not text:
                return None
            if not self._tmpl_by_prefix and not self._tmpl_short:
                return None
            candidates = self.py_list()
            if len(text) >= 2:
                bucket = self._tmpl_by_prefix.get(text[:2])
                if bucket:
                    for item in bucket:
                        candidates.append(item)
            for item in self._tmpl_short:
                candidates.append(item)
            if not candidates:
                return None
            ui_map = self.data.get("ui_exact_fallback") or {{}}
            by_source = self.data.get("by_source") or {{}}
            for entry in candidates:
                compiled_re, dst_parts, dst_map = entry
                m = compiled_re.match(text)
                if m is None:
                    continue
                groups = m.groups()
                out_parts = self.py_list()
                for idx, d_idx in enumerate(dst_map):
                    out_parts.append(dst_parts[idx])
                    arg_val = groups[d_idx]
                    if arg_val in ui_map:
                        arg_val = ui_map[arg_val]
                    elif arg_val in by_source:
                        arg_val = by_source[arg_val]
                    out_parts.append(arg_val)
                out_parts.append(dst_parts[-1])
                return "".join(out_parts)
            return None

        def lookup_ui_string(self, text):
            if not isinstance(text, self.str_types) or not text:
                return text
            ui_map = self.data.get("ui_exact_fallback") or {{}}
            if text in ui_map:
                return ui_map[text]
            by_source = self.data.get("by_source") or {{}}
            if text in by_source:
                return by_source[text]
            tmpl_hit = self._match_template(text)
            if tmpl_hit is not None:
                return tmpl_hit
            return text

        def _scan_lang_screens(self):
            screen_mod = self._get_mod("renpy.display.screen", None)
            if screen_mod is None:
                try:
                    screen_mod = __import__("renpy.display.screen", fromlist=["ScreenDisplayable"])
                except Exception:
                    screen_mod = None
            by_name = getattr(screen_mod, "screens_by_name", None) if screen_mod is not None else None
            if not isinstance(by_name, self.py_dict):
                return

            info_map = self.py_dict()
            uses_map = self.py_dict()

            for sname, variants in by_name.items():
                if not isinstance(sname, self.str_types) or not sname:
                    continue
                if not isinstance(variants, self.py_dict):
                    continue
                info = self.py_dict({{"has_lang": False, "has_return": False, "native_ar": False}})
                used = self.py_list()
                seen = self.py_dict()
                stack = self.py_list()

                for scr_obj in variants.values():
                    if scr_obj is None:
                        continue
                    ast_root = getattr(scr_obj, "ast", None)
                    if ast_root is None:
                        fn_obj = getattr(scr_obj, "function", None)
                        if fn_obj is not None and (hasattr(fn_obj, "children") or hasattr(fn_obj, "const_ast")):
                            ast_root = fn_obj
                    if ast_root is not None:
                        stack.append(ast_root)

                while stack:
                    node = stack.pop()
                    if node is None:
                        continue
                    nid = id(node)
                    if nid in seen:
                        continue
                    seen[nid] = True

                    kw_list = getattr(node, "keyword", None)
                    if isinstance(kw_list, (self.py_list, self.py_tuple)):
                        for kw_pair in kw_list:
                            if isinstance(kw_pair, (self.py_list, self.py_tuple)) and len(kw_pair) >= 2:
                                expr_s = kw_pair[1]
                                if isinstance(expr_s, self.str_types) and self._lang_expr_re.search(expr_s):
                                    info["has_lang"] = True
                                    if self._return_expr_re.search(expr_s):
                                        info["has_return"] = True
                                    if self._native_ar_expr_re.search(expr_s):
                                        info["native_ar"] = True

                    code_obj = getattr(node, "code", None)
                    code_src = getattr(code_obj, "source", None) if code_obj is not None else None
                    if isinstance(code_src, self.str_types) and self._lang_expr_re.search(code_src):
                        info["has_lang"] = True
                        if self._return_expr_re.search(code_src):
                            info["has_return"] = True
                        if self._native_ar_expr_re.search(code_src):
                            info["native_ar"] = True

                    tgt = getattr(node, "target", None)
                    if isinstance(tgt, self.str_types) and tgt and tgt not in used:
                        used.append(tgt)

                    for attr_name in ("const_ast", "not_const_ast", "block"):
                        sub = getattr(node, attr_name, None)
                        if sub is not None:
                            stack.append(sub)
                    children = getattr(node, "children", None)
                    if isinstance(children, (self.py_list, self.py_tuple)):
                        for ch in children:
                            stack.append(ch)
                    entries = getattr(node, "entries", None)
                    if isinstance(entries, (self.py_list, self.py_tuple)):
                        for ent in entries:
                            if isinstance(ent, (self.py_list, self.py_tuple)) and len(ent) >= 2:
                                stack.append(ent[1])
                            else:
                                stack.append(ent)

                info_map[sname] = info
                if used:
                    uses_map[sname] = used

            changed = True
            while changed:
                changed = False
                for parent_sn, targets in uses_map.items():
                    p_info = info_map.get(parent_sn)
                    if p_info is None:
                        continue
                    for tgt_sn in targets:
                        c_info = info_map.get(tgt_sn)
                        if c_info is not None and c_info.get("has_lang"):
                            if not p_info.get("has_lang"):
                                p_info["has_lang"] = True
                                changed = True
                            if c_info.get("has_return") and not p_info.get("has_return"):
                                p_info["has_return"] = True
                                changed = True
                            if c_info.get("native_ar") and not p_info.get("native_ar"):
                                p_info["native_ar"] = True
                                changed = True

            for sname, info in info_map.items():
                if info.get("has_lang"):
                    self._record_lang_screen(
                        sname,
                        has_return=info.get("has_return", False),
                        native_ar=info.get("native_ar", False),
                    )

        def _record_lang_screen(self, base_sn, has_return=False, native_ar=False):
            if not isinstance(base_sn, self.str_types) or not base_sn:
                return
            prev = self._lang_screens.get(base_sn)
            if isinstance(prev, self.py_dict):
                if has_return:
                    prev["has_return"] = True
                if native_ar:
                    prev["native_ar"] = True
            else:
                self._lang_screens[base_sn] = self.py_dict({{
                    "has_return": bool(has_return),
                    "native_ar": bool(native_ar),
                }})

        def _inspect_screen_child_for_lang(self, root_child, base_sn):
            lang_cls = self._store.get("Language")
            ret_cls = self._store.get("Return")
            if root_child is None or lang_cls is None:
                return
            queue = self.py_list([root_child])
            seen = self.py_dict()
            found_lang = False
            found_return = False
            found_native_ar = False
            count = 0

            while queue and count < 256:
                node = queue.pop(0)
                if node is None:
                    continue
                nid = id(node)
                if nid in seen:
                    continue
                seen[nid] = True
                count += 1
                if getattr(node, "_lingoforge_ar_lang_btn", False):
                    continue

                for attr_name in ("clicked", "action"):
                    raw_act = getattr(node, attr_name, None)
                    if raw_act is None:
                        continue
                    act_stack = self.py_list([raw_act])
                    acts = self.py_list()
                    while act_stack:
                        cur_a = act_stack.pop(0)
                        if isinstance(cur_a, (self.py_list, self.py_tuple)):
                            for sub_a in cur_a:
                                act_stack.append(sub_a)
                        elif cur_a is not None:
                            acts.append(cur_a)
                    grp_lang = False
                    grp_ret = False
                    for a in acts:
                        if isinstance(a, lang_cls):
                            grp_lang = True
                            if getattr(a, "language", None) == "arabic":
                                found_native_ar = True
                        elif ret_cls is not None and isinstance(a, ret_cls):
                            grp_ret = True
                    if grp_lang:
                        found_lang = True
                        if grp_ret:
                            found_return = True

                ch_list = getattr(node, "children", None)
                if isinstance(ch_list, (self.py_list, self.py_tuple)):
                    for ch in ch_list:
                        queue.append(ch)
                ch_single = getattr(node, "child", None)
                if ch_single is not None:
                    queue.append(ch_single)

            if found_lang:
                self._record_lang_screen(base_sn, has_return=found_return, native_ar=found_native_ar)

        def _build_lang_btn_params(self, has_return=False):
            ui_mod = self._store.get("ui")
            l_cls = self._store.get("Language")
            if ui_mod is None or l_cls is None or not hasattr(ui_mod, "textbutton"):
                return None, None, None
            ret_cls = self._store.get("Return")
            if has_return and ret_cls is not None:
                act = self.py_list([l_cls("arabic"), ret_cls()])
            else:
                act = l_cls("arabic")

            is_ar = self.is_arabic_active()
            label_text = "العربية (Arabic)"
            btn_kwargs = self.py_dict(
                clicked=act,
                style="default",
                text_style="default",
                substitute=False,
                xpos=0.5,
                xanchor=0.5,
                ypos=14,
                background="#14532DE6" if is_ar else "#0F172AE6",
                hover_background="#166534F2" if is_ar else "#1D4ED8F2",
                xpadding=20,
                ypadding=9,
                text_color="#FFFFFF",
                text_hover_color="#DBEAFE",
                text_size=26,
            )
            if self._regular_font:
                btn_kwargs["text_font"] = self._regular_font
            style_obj = self._store.get("style")
            def_st = self._get_style(style_obj, "default")
            if def_st is not None and hasattr(def_st, "shaper"):
                btn_kwargs["text_shaper"] = "harfbuzz"
            return ui_mod, label_text, btn_kwargs

        def _create_lang_button_widget(self, ui_mod, label_text, btn_kwargs, detached=False):
            candidates = self.py_list([btn_kwargs])
            if "text_shaper" in btn_kwargs:
                fallback_kw = self.py_dict(btn_kwargs)
                fallback_kw.pop("text_shaper", None)
                candidates.append(fallback_kw)

            pushed_layer = False
            try:
                if detached:
                    stk = getattr(ui_mod, "stack", None)
                    if isinstance(stk, self.py_list) and not stk and hasattr(ui_mod, "layer"):
                        ui_mod.layer("screens")
                        pushed_layer = True
                det_fn = getattr(ui_mod, "detached", None) if detached else None
                last_exc = None
                for cand_kw in candidates:
                    det_obj = None
                    detached_pushed = False
                    try:
                        if callable(det_fn):
                            det_obj = det_fn()
                            detached_pushed = True
                        ret_val = ui_mod.textbutton(label_text, **cand_kw)
                        det_child = getattr(det_obj, "child", None) if det_obj is not None else None
                        return det_child if det_child is not None else ret_val
                    except Exception as exc:
                        last_exc = exc
                        if detached_pushed:
                            stk2 = getattr(ui_mod, "stack", None)
                            if isinstance(stk2, self.py_list) and stk2 and stk2[-1].__class__.__name__ == "Detached":
                                stk2.pop()
                if last_exc is not None:
                    raise last_exc
            finally:
                if pushed_layer and hasattr(ui_mod, "close"):
                    try:
                        ui_mod.close()
                    except Exception:
                        pass

        def _attach_lang_button_to_screen(self, screen_disp):
            if screen_disp is None or getattr(screen_disp, "restarting", False):
                return
            phase = getattr(screen_disp, "phase", 1)
            if phase in (3, 4):
                return
            sc_name = getattr(screen_disp, "screen_name", None)
            if not sc_name:
                return
            base_sn = sc_name[0] if isinstance(sc_name, self.py_tuple) else sc_name
            if not isinstance(base_sn, self.str_types) or not base_sn:
                return
            child_box = getattr(screen_disp, "child", None)
            if child_box is None:
                return

            if base_sn not in self._lang_screens and base_sn not in self._inspected_screens:
                self._inspected_screens[base_sn] = True
                self._inspect_screen_child_for_lang(child_box, base_sn)

            info = self._lang_screens.get(base_sn)
            if not isinstance(info, self.py_dict) or info.get("native_ar"):
                return
            if phase == 0 or not hasattr(child_box, "add"):
                return
            existing = getattr(child_box, "children", None)
            if isinstance(existing, (self.py_list, self.py_tuple)):
                for ch in existing:
                    if getattr(ch, "_lingoforge_ar_lang_btn", False):
                        return

            use_ret = bool(info.get("has_return")) or bool(getattr(screen_disp, "transient", False))
            ui_mod, label_text, btn_kwargs = self._build_lang_btn_params(has_return=use_ret)
            if ui_mod is None:
                return
            btn = self._create_lang_button_widget(ui_mod, label_text, btn_kwargs, detached=True)
            if btn is not None:
                try:
                    btn._lingoforge_ar_lang_btn = True
                except Exception:
                    pass
                child_box.add(btn)

        def install_runtime_hooks(self):
            rt = self
            text_mod = self._sys.modules.get("renpy.text.text")
            if text_mod is None:
                try:
                    text_mod = __import__("renpy.text.text", fromlist=["Layout"])
                except Exception:
                    text_mod = None
            if text_mod is not None and hasattr(text_mod, "Layout"):
                layout_cls = text_mod.Layout
                if hasattr(layout_cls, "rtl_paragraph") and not getattr(layout_cls, "_lingoforge_ar_rtl_patched", False):
                    layout_cls._lingoforge_ar_rtl_patched = True
                    _orig_rtl_paragraph = layout_cls.rtl_paragraph

                    def _ar_rtl_paragraph(self_layout, p):
                        if p:
                            needs_fix = False
                            for item in p:
                                if isinstance(item, rt.py_tuple) and len(item) >= 2 and isinstance(item[1], rt.py_bytes):
                                    needs_fix = True
                                    break
                            if needs_fix:
                                fixed_p = rt.py_list()
                                for item in p:
                                    if isinstance(item, rt.py_tuple) and len(item) >= 2 and isinstance(item[1], rt.py_bytes):
                                        fixed_p.append((item[0], item[1].decode("utf-8", "replace")) + item[2:])
                                    else:
                                        fixed_p.append(item)
                                p = fixed_p
                        return _orig_rtl_paragraph(self_layout, p)

                    layout_cls.rtl_paragraph = _ar_rtl_paragraph

            if text_mod is not None and hasattr(text_mod, "Text"):
                text_cls = text_mod.Text
                if hasattr(text_cls, "set_text") and not getattr(text_cls, "_lingoforge_ar_text_patched", False):
                    text_cls._lingoforge_ar_text_patched = True
                    _orig_set_text = text_cls.set_text

                    def _ar_set_text(self_text, text, *args, **kwargs):
                        if rt.is_arabic_active() and not getattr(self_text, "tokenized", False):
                            if isinstance(text, rt.str_types):
                                text = rt.lookup_ui_string(text)
                            elif isinstance(text, rt.py_list) and len(text) == 1 and isinstance(text[0], rt.str_types):
                                mapped = rt.lookup_ui_string(text[0])
                                if mapped != text[0]:
                                    text = rt.py_list([mapped])
                        return _orig_set_text(self_text, text, *args, **kwargs)

                    text_cls.set_text = _ar_set_text

            ast_mod = self._get_mod("renpy.ast", "ast")
            char_mod = self._get_mod("renpy.character", "character")
            exp_mod = self._get_mod("renpy.exports", "exports")
            config_obj = self._store.get("config")

            guard_target = ast_mod if ast_mod is not None else exp_mod
            if guard_target is not None and not getattr(guard_target, "_lingoforge_ar_hooks_installed", False):
                guard_target._lingoforge_ar_hooks_installed = True

                if ast_mod is not None:
                    _has_end_tl = hasattr(ast_mod, "EndTranslate") and hasattr(ast_mod.EndTranslate, "execute")
                    if hasattr(ast_mod, "Translate") and hasattr(ast_mod.Translate, "execute"):
                        _orig_tl_execute = ast_mod.Translate.execute

                        def _ar_tl_execute(self_node):
                            prev_id = rt._last_tl_ids[0]
                            prev_alt = rt._last_tl_ids[1]
                            rt._last_tl_ids[0] = getattr(self_node, "identifier", None)
                            rt._last_tl_ids[1] = getattr(self_node, "alternate", None)
                            if _has_end_tl:
                                return _orig_tl_execute(self_node)
                            try:
                                return _orig_tl_execute(self_node)
                            finally:
                                rt._last_tl_ids[0] = prev_id
                                rt._last_tl_ids[1] = prev_alt

                        ast_mod.Translate.execute = _ar_tl_execute

                    if _has_end_tl:
                        _orig_end_tl_execute = ast_mod.EndTranslate.execute

                        def _ar_end_tl_execute(self_node):
                            rt._last_tl_ids[0] = None
                            rt._last_tl_ids[1] = None
                            return _orig_end_tl_execute(self_node)

                        ast_mod.EndTranslate.execute = _ar_end_tl_execute

                    def _wrap_say_exec(orig_exec):
                        def _ar_say_execute(self_node):
                            nid = id(self_node)
                            if nid in rt._active_say_nodes:
                                return orig_exec(self_node)
                            is_nested = bool(rt._active_say_nodes)
                            rt._active_say_nodes[nid] = True
                            try:
                                if rt.is_arabic_active() and hasattr(self_node, "what"):
                                    orig_what = self_node.what
                                    trans_what = rt.lookup_dialogue(
                                        orig_what,
                                        identifier=getattr(self_node, "identifier", None),
                                        alternate=getattr(self_node, "alternate", None),
                                        allow_ctx_tl=not is_nested,
                                    )
                                    if trans_what != orig_what:
                                        self_node.what = trans_what
                                        try:
                                            return orig_exec(self_node)
                                        finally:
                                            self_node.what = orig_what
                                return orig_exec(self_node)
                            finally:
                                rt._active_say_nodes.pop(nid, None)

                        return _ar_say_execute

                    if hasattr(ast_mod, "Say") and hasattr(ast_mod.Say, "execute"):
                        _orig_say_exec = ast_mod.Say.execute
                        ast_mod.Say.execute = _wrap_say_exec(_orig_say_exec)
                        _ts_cls = getattr(ast_mod, "TranslateSay", None)
                        if _ts_cls is not None and hasattr(_ts_cls, "execute"):
                            if _ts_cls.execute is not _orig_say_exec and _ts_cls.execute is not ast_mod.Say.execute:
                                _ts_cls.execute = _wrap_say_exec(_ts_cls.execute)

                _char_classes = rt.py_list()
                if char_mod is not None and hasattr(char_mod, "ADVCharacter"):
                    _char_classes.append(char_mod.ADVCharacter)
                _nvl_cls = rt._store.get("NVLCharacter")
                if _nvl_cls is not None and _nvl_cls not in _char_classes:
                    _char_classes.append(_nvl_cls)

                _wrapped_char_methods = rt.py_dict()
                for _char_cls in _char_classes:
                    if hasattr(_char_cls, "__call__"):
                        _orig_char_call = _char_cls.__call__
                        if id(_orig_char_call) not in _wrapped_char_methods:
                            def _make_char_call(orig_fn):
                                def _ar_char_call(self_char, what, *args, **kwargs):
                                    if rt.is_arabic_active():
                                        what = rt.lookup_dialogue(what)
                                    return orig_fn(self_char, what, *args, **kwargs)
                                return _ar_char_call

                            _wrapped = _make_char_call(_orig_char_call)
                            _wrapped_char_methods[id(_orig_char_call)] = _wrapped
                            _char_cls.__call__ = _wrapped

                    for _mname in ("do_add", "do_display", "do_done"):
                        if hasattr(_char_cls, _mname):
                            _orig_m = getattr(_char_cls, _mname)
                            if id(_orig_m) not in _wrapped_char_methods:
                                def _make_who_what_hook(orig_fn):
                                    def _ar_who_what(self_char, who, what, *args, **kwargs):
                                        if rt.is_arabic_active():
                                            who = rt.lookup_character_name(who)
                                            what = rt.lookup_dialogue(what)
                                        return orig_fn(self_char, who, what, *args, **kwargs)
                                    return _ar_who_what

                                _wrapped_m = _make_who_what_hook(_orig_m)
                                _wrapped_char_methods[id(_orig_m)] = _wrapped_m
                                setattr(_char_cls, _mname, _wrapped_m)

                    if hasattr(_char_cls, "add_history"):
                        _orig_hist = _char_cls.add_history
                        if id(_orig_hist) not in _wrapped_char_methods:
                            def _make_hist_hook(orig_fn):
                                def _ar_add_history(self_char, kind, who, what, *args, **kwargs):
                                    if rt.is_arabic_active():
                                        who = rt.lookup_character_name(who)
                                        what = rt.lookup_dialogue(what)
                                    return orig_fn(self_char, kind, who, what, *args, **kwargs)
                                return _ar_add_history

                            _wrapped_h = _make_hist_hook(_orig_hist)
                            _wrapped_char_methods[id(_orig_hist)] = _wrapped_h
                            _char_cls.add_history = _wrapped_h

                if exp_mod is not None:
                    if hasattr(exp_mod, "say"):
                        _orig_exports_say = exp_mod.say

                        def _ar_exports_say(who, what, *args, **kwargs):
                            if rt.is_arabic_active():
                                who = rt.lookup_character_name(who)
                                what = rt.lookup_dialogue(what)
                            return _orig_exports_say(who, what, *args, **kwargs)

                        exp_mod.say = _ar_exports_say

                    if hasattr(exp_mod, "display_menu"):
                        _orig_display_menu = exp_mod.display_menu

                        def _ar_display_menu(items, *args, **kwargs):
                            if rt.is_arabic_active() and isinstance(items, (rt.py_list, rt.py_tuple)):
                                mapped = rt.py_list()
                                for it in items:
                                    if isinstance(it, rt.py_tuple) and len(it) >= 2 and isinstance(it[0], rt.str_types):
                                        mapped.append((rt.lookup_ui_string(it[0]),) + it[1:])
                                    else:
                                        mapped.append(it)
                                items = mapped
                            return _orig_display_menu(items, *args, **kwargs)

                        exp_mod.display_menu = _ar_display_menu

                    if hasattr(exp_mod, "notify"):
                        _orig_notify = exp_mod.notify

                        def _ar_notify(message, *args, **kwargs):
                            if rt.is_arabic_active():
                                message = rt.lookup_ui_string(message)
                            return _orig_notify(message, *args, **kwargs)

                        exp_mod.notify = _ar_notify

                    if hasattr(exp_mod, "input"):
                        _orig_input = exp_mod.input

                        def _ar_input(prompt="", *args, **kwargs):
                            if rt.is_arabic_active() and isinstance(prompt, rt.str_types):
                                prompt = rt.lookup_ui_string(prompt)
                            return _orig_input(prompt, *args, **kwargs)

                        exp_mod.input = _ar_input

                if config_obj is not None:
                    _prev_replace_text = self._cfg_get(config_obj, "replace_text", self._unset)
                    if _prev_replace_text is not self._unset:
                        def _ar_replace_text(text):
                            if _prev_replace_text is not None:
                                text = _prev_replace_text(text)
                            if rt.is_arabic_active() and isinstance(text, rt.str_types):
                                ui_map = rt.data.get("ui_exact_fallback") or {{}}
                                if text in ui_map:
                                    return ui_map[text]
                            return text

                        try:
                            config_obj.replace_text = _ar_replace_text
                        except Exception:
                            pass

            if guard_target is not None and config_obj is not None and not getattr(guard_target, "_lingoforge_ar_cb_installed", False):
                guard_target._lingoforge_ar_cb_installed = True

                def _ar_on_change_language():
                    if rt.is_arabic_active():
                        rt.apply_arabic()
                    else:
                        rt.restore_originals()

                try:
                    _cb_list = self._cfg_get(config_obj, "change_language_callbacks", self._unset)
                    if _cb_list is not self._unset:
                        if isinstance(_cb_list, self.py_list):
                            _cb_list.append(_ar_on_change_language)
                        elif _cb_list is None:
                            config_obj.change_language_callbacks = self.py_list([_ar_on_change_language])
                except Exception:
                    pass

                tl_mod = self._get_mod("renpy.translation", None)
                if tl_mod is None:
                    try:
                        tl_mod = __import__("renpy.translation", fromlist=["change_language"])
                    except Exception:
                        tl_mod = None

                def _make_change_lang_hook(orig_fn):
                    def _ar_change_language(language, *args, **kwargs):
                        if language != "arabic" and rt._applied:
                            rt.restore_originals()
                        rv = orig_fn(language, *args, **kwargs)
                        if language == "arabic" or rt.is_arabic_active():
                            rt.apply_arabic()
                        else:
                            rt.restore_leaked_arabic_styles()
                        return rv

                    try:
                        _ar_change_language._lingoforge_ar_patched = True
                    except Exception:
                        pass
                    return _ar_change_language

                for _lang_mod in (tl_mod, exp_mod):
                    if _lang_mod is not None and hasattr(_lang_mod, "change_language"):
                        _cur_cl = getattr(_lang_mod, "change_language", None)
                        if callable(_cur_cl) and not getattr(_cur_cl, "_lingoforge_ar_patched", False):
                            try:
                                _lang_mod.change_language = _make_change_lang_hook(_cur_cl)
                            except Exception:
                                pass

                lang_cls = self._store.get("Language")
                if lang_cls is not None and hasattr(lang_cls, "__init__") and not getattr(lang_cls, "_lingoforge_ar_patched", False):
                    lang_cls._lingoforge_ar_patched = True
                    _orig_lang_init = lang_cls.__init__

                    def _ar_lang_init(self_act, language, *args, **kwargs):
                        try:
                            if language != "arabic" and exp_mod is not None:
                                cur_sc_fn = getattr(exp_mod, "current_screen", None)
                                cur_sc = cur_sc_fn() if callable(cur_sc_fn) else None
                                sc_name = getattr(cur_sc, "screen_name", None) if cur_sc is not None else None
                                if sc_name:
                                    base_sn = sc_name[0] if isinstance(sc_name, rt.py_tuple) else sc_name
                                    if isinstance(base_sn, rt.str_types) and base_sn:
                                        rt._record_lang_screen(base_sn)
                        except Exception:
                            pass
                        return _orig_lang_init(self_act, language, *args, **kwargs)

                    lang_cls.__init__ = _ar_lang_init

                screen_mod = self._get_mod("renpy.display.screen", None)
                if screen_mod is None:
                    try:
                        screen_mod = __import__("renpy.display.screen", fromlist=["ScreenDisplayable"])
                    except Exception:
                        screen_mod = None
                sd_cls = getattr(screen_mod, "ScreenDisplayable", None) if screen_mod is not None else None
                if sd_cls is not None and hasattr(sd_cls, "update") and not getattr(sd_cls, "_lingoforge_ar_sd_patched", False):
                    sd_cls._lingoforge_ar_sd_patched = True
                    _orig_sd_update = sd_cls.update

                    def _ar_sd_update(self_sd, *args, **kwargs):
                        rv = _orig_sd_update(self_sd, *args, **kwargs)
                        try:
                            rt._attach_lang_button_to_screen(self_sd)
                        except Exception:
                            pass
                        return rv

                    sd_cls.update = _ar_sd_update
                    rt._screen_update_patched = True

                try:
                    _ov_list = self._cfg_get(config_obj, "overlay_functions", self._unset)
                    if isinstance(_ov_list, self.py_list):
                        def _ar_lang_overlay():
                            try:
                                if getattr(rt, "_screen_update_patched", False):
                                    return
                                if not rt._lang_screens or exp_mod is None:
                                    return
                                get_sc = getattr(exp_mod, "get_screen", None)
                                if not callable(get_sc):
                                    return
                                active_sc = None
                                active_info = None
                                for sname, sinfo in rt.py_list(rt._lang_screens.items()):
                                    try:
                                        if get_sc(sname) is not None:
                                            active_sc = sname
                                            active_info = sinfo
                                            break
                                    except Exception:
                                        pass
                                if active_sc is None:
                                    return
                                if isinstance(active_info, rt.py_dict) and active_info.get("native_ar"):
                                    return
                                use_ret = (
                                    isinstance(active_info, rt.py_dict) and bool(active_info.get("has_return"))
                                ) or (active_sc != "preferences")
                                ui_mod, label_text, btn_kwargs = rt._build_lang_btn_params(has_return=use_ret)
                                if ui_mod is not None:
                                    rt._create_lang_button_widget(ui_mod, label_text, btn_kwargs, detached=False)
                            except Exception:
                                pass

                        _ov_list.append(_ar_lang_overlay)
                except Exception:
                    pass

        def bootstrap_init999(self):
            config_obj = self._store.get("config")
            if config_obj is not None:
                try:
                    config_obj.default_language = "arabic"
                except Exception:
                    pass
            self.capture_originals()
            self.load_translation_data()
            self.install_runtime_hooks()
            self._scan_lang_screens()

            pers = self._store.get("persistent")
            if pers is not None and getattr(pers, "_lingoforge_ar_build", None) != self._build_id:
                pers._lingoforge_ar_build = self._build_id
                pers._lingoforge_ar_inited = True
                try:
                    prefs = self._get_prefs()
                    cur_lang = getattr(prefs, "language", None) if prefs is not None else None
                    if prefs is not None and cur_lang != "arabic":
                        exp_mod = self._get_mod("renpy.exports", "exports")
                        is_init_fn = getattr(exp_mod, "is_init_phase", None) if exp_mod is not None else None
                        in_init = False
                        if callable(is_init_fn):
                            try:
                                in_init = bool(is_init_fn())
                            except Exception:
                                in_init = False
                        if in_init:
                            prefs.language = "arabic"
                        elif exp_mod is not None and hasattr(exp_mod, "change_language"):
                            exp_mod.change_language("arabic")
                        else:
                            prefs.language = "arabic"
                except Exception:
                    pass

            if self.is_arabic_active():
                self.apply_arabic()

    _mod = _ar_sys.modules.get("_lingoforge_renpy_ar_rt")
    if _mod is None:
        _mod = _ar_types.ModuleType("_lingoforge_renpy_ar_rt")
        _ar_sys.modules["_lingoforge_renpy_ar_rt"] = _mod
    _mod.runtime = _ArRuntime(
        store_ns=globals(),
        builtins_mod=_ar_builtins,
        io_mod=_ar_io,
        json_mod=_ar_json,
        os_mod=_ar_os,
        re_mod=_ar_re,
        sys_mod=_ar_sys,
    )

init python:
    try:
        config.default_language = "arabic"
    except Exception:
        pass

translate arabic python:
    _lingoforge_ar_set_language(True)

translate None python:
    _lingoforge_ar_set_language(False)

init 999 python hide:
    import sys as _ar_sys
    _m = _ar_sys.modules.get("_lingoforge_renpy_ar_rt")
    _rt = getattr(_m, "runtime", None) if _m is not None else None
    if _rt is not None:
        _rt.bootstrap_init999()
'''


class RenPyInjector:
    """ينشر حزمة اللغة العربية (game/tl/arabic/) والخط العربي وحاقن RTL في Ren'Py."""

    @staticmethod
    def _deploy_fonts(
        root_dir: str,
        tl_fonts_dir: str,
        custom_font_path: Optional[str] = None,
    ) -> Tuple[Optional[str], Optional[str], List[str]]:
        src_regular = resolve_arabic_font_path(custom_font_path)
        if not src_regular:
            return None, None, []

        os.makedirs(tl_fonts_dir, exist_ok=True)
        weights = resolve_arabic_font_weights(src_regular, custom_font_path=custom_font_path)

        copied_files: List[str] = []
        rel_map: Dict[str, Optional[str]] = {"regular": None, "bold": None}

        for key in ("regular", "bold", "light"):
            src = weights.get(key)
            if not src or not os.path.isfile(src):
                continue
            fname = os.path.basename(src)
            dst = os.path.join(tl_fonts_dir, fname)
            BackupManager.track_target_before_write(root_dir, dst)
            deploy_normalized_arabic_font(src, dst)
            copied_files.append(dst)
            if key in rel_map:
                rel_map[key] = f"tl/arabic/fonts/{fname}"

        return rel_map["regular"], rel_map["bold"], copied_files

    @staticmethod
    def _collect_game_font_paths(root_dir: str) -> List[str]:
        collection = collect_renpy_sources(root_dir)
        game_sub = os.path.join(resolve_renpy_game_root(root_dir), "game")

        rpa_archives = []
        if os.path.isdir(game_sub):
            for r, dirs, files in os.walk(game_sub):
                dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", "cache", "saves")]
                for fn in sorted(files):
                    if fn.lower().endswith(".rpa"):
                        arc = parse_rpa_index(os.path.join(r, fn))
                        if arc is not None:
                            rpa_archives.append(arc)

        out: List[str] = []
        for fpath in collection.detected_fonts:
            low = fpath.lower()
            if low.startswith("tl/arabic/"):
                continue
            bname = os.path.basename(low)
            if _ICON_FONT_RE.search(bname) or _CJK_FONT_NAME_RE.search(bname):
                continue

            font_bytes = b""
            disk_path = os.path.join(game_sub, fpath.replace("/", os.sep))
            if os.path.isfile(disk_path):
                try:
                    with open(disk_path, "rb") as fp:
                        font_bytes = fp.read()
                except OSError:
                    font_bytes = b""
            else:
                for arc in rpa_archives:
                    try:
                        font_bytes = read_rpa_member(arc.path, arc, fpath)
                        if font_bytes:
                            break
                    except KeyError:
                        continue

            if font_bytes and _font_bytes_have_cjk(font_bytes):
                continue
            out.append(fpath)
        return out

    @staticmethod
    def _write_created_or_backed_up(root_dir: str, target_path: str, content: str) -> None:
        BackupManager.track_target_before_write(root_dir, target_path)
        atomic_write_text(target_path, content, encoding="utf-8")

    def inject(
        self,
        engine: EngineInfo,
        skip_runtime_font: bool = False,
        custom_font_path: Optional[str] = None,
    ) -> InjectionResult:
        from formats.renpy_handler import load_renpy_staging

        root_dir = resolve_renpy_game_root(engine.game_dir)
        game_sub = os.path.join(root_dir, "game")
        if not os.path.isdir(game_sub):
            return InjectionResult(
                success=False,
                method="renpy_tl_arabic",
                message="مجلد game/ غير موجود لتطبيق تعريب Ren'Py.",
            )

        staging = load_renpy_staging(root_dir)
        strings_map: Dict[str, str] = dict(staging.get("strings") or {})
        by_id: Dict[str, str] = dict(staging.get("by_id") or {})
        by_source: Dict[str, str] = dict(staging.get("by_source") or {})
        character_names: Dict[str, str] = dict(staging.get("character_names") or {})
        templates_map: Dict[str, str] = dict(staging.get("templates") or {})

        # نسخ احتياطي آمن لاحتياط السلاسل البرمجية غير المغلفة بـ _() (دون متغيرات [])
        ui_exact_fallback = {
            k: v
            for k, v in strings_map.items()
            if k and v and "[" not in k and "{" not in k
        }
        for k, v in character_names.items():
            if k and v and "[" not in k and "{" not in k:
                ui_exact_fallback.setdefault(k, v)
        for k, v in strings_map.items():
            if (
                k
                and v
                and k != v
                and "[" not in k
                and "{{" not in k
                and _RENPY_TEMPLATE_PH_RE.search(k)
            ):
                templates_map.setdefault(k, v)

        template_pairs = sorted(
            ((k, v) for k, v in templates_map.items() if k and v and k != v),
            key=lambda kv: (
                -len(_RENPY_TEMPLATE_PH_RE.sub("", kv[0]).strip()),
                -len(kv[0]),
                kv[0],
            ),
        )

        tl_arabic_dir = os.path.join(game_sub, "tl", "arabic")
        tl_fonts_dir = os.path.join(tl_arabic_dir, "fonts")
        os.makedirs(tl_arabic_dir, exist_ok=True)

        output_files: List[str] = []

        # 1. بيانات الحوار والشخصيات بصيغة JSON
        data_json_path = os.path.join(tl_arabic_dir, "zz_arabic_data.json")
        data_payload = {
            "by_id": by_id,
            "by_source": by_source,
            "character_names": character_names,
            "ui_exact_fallback": ui_exact_fallback,
            "templates": [[k, v] for k, v in template_pairs],
        }
        self._write_created_or_backed_up(
            root_dir,
            data_json_path,
            json.dumps(data_payload, ensure_ascii=False, indent=2),
        )
        output_files.append(data_json_path)

        # 2. ملف السلاسل الرسمي translate arabic strings:
        strings_rpy_path = os.path.join(tl_arabic_dir, "zz_arabic_strings.rpy")
        strings_rpyc_path = os.path.join(tl_arabic_dir, "zz_arabic_strings.rpyc")
        _remove_if_exists(strings_rpyc_path)
        BackupManager.register_created_file(root_dir, strings_rpyc_path)
        self._write_created_or_backed_up(
            root_dir,
            strings_rpy_path,
            _build_zz_arabic_strings_rpy(strings_map),
        )
        output_files.append(strings_rpy_path)

        # 3. نشر الخطوط العربية وفحص تغطية Presentation Forms-B لإصدارات FriBidi
        regular_rel: Optional[str] = None
        bold_rel: Optional[str] = None
        warnings: List[str] = []
        _, has_hb = detect_renpy_version_and_harfbuzz(root_dir)
        if not skip_runtime_font:
            regular_rel, bold_rel, font_outputs = self._deploy_fonts(
                root_dir, tl_fonts_dir, custom_font_path=custom_font_path
            )
            output_files.extend(font_outputs)
            if regular_rel and not has_hb:
                reg_disk = os.path.join(game_sub, regular_rel.replace("/", os.sep))
                try:
                    with open(reg_disk, "rb") as fp:
                        reg_bytes = fp.read()
                    if reg_bytes and not _font_bytes_have_arabic_pfb(reg_bytes):
                        warnings.append(
                            f"تنبيه: هذا الإصدار من Ren'Py يستخدم FriBidi (بدون HarfBuzz)، والخط المختار "
                            f"({os.path.basename(regular_rel)}) لا يغطي أشكال العرض العربية (Presentation Forms-B) "
                            f"بشكل كافٍ؛ يُنصح باستخدام IBMPlexSansArabic أو NotoKufiArabic."
                        )
                except OSError:
                    pass

        # 4. توليد حاقن وقت التشغيل وRTL في game/zz_arabic_translator.rpy
        game_fonts = self._collect_game_font_paths(root_dir) if not skip_runtime_font else []
        hook_rpy_path = os.path.join(game_sub, "zz_arabic_translator.rpy")
        hook_rpyc_path = os.path.join(game_sub, "zz_arabic_translator.rpyc")
        _remove_if_exists(hook_rpyc_path)
        BackupManager.register_created_file(root_dir, hook_rpyc_path)
        self._write_created_or_backed_up(
            root_dir,
            hook_rpy_path,
            _build_zz_arabic_translator_rpy(
                regular_rel=regular_rel,
                bold_rel=bold_rel,
                game_fonts=game_fonts,
                apply_font=not skip_runtime_font,
            ),
        )
        output_files.append(hook_rpy_path)

        if skip_runtime_font:
            return InjectionResult(
                success=True,
                method="renpy_tl_locale_only",
                output_files=output_files,
                warnings=warnings,
                message="تم نشر حزمة الترجمة العربية (game/tl/arabic/) وتفعيل RTL مع تخطي حقن الخط.",
            )

        font_msg = os.path.basename(regular_rel) if regular_rel else "النظام"
        return InjectionResult(
            success=True,
            method="renpy_tl_arabic",
            output_files=output_files,
            warnings=warnings,
            message=(
                f"تم نشر الترجمة العربية وحزمة game/tl/arabic/ وتفعيل config.rtl مع الخط ({font_msg})."
            ),
        )

    def update_arabic_font(
        self,
        engine: EngineInfo,
        custom_font_path: Optional[str] = None,
    ) -> InjectionResult:
        """تحديث الخط العربي داخل لعبة Ren'Py معرّبة مسبقاً دون المساس بملفات الترجمة."""
        root_dir = resolve_renpy_game_root(engine.game_dir)
        game_sub = os.path.join(root_dir, "game")
        if not os.path.isdir(game_sub):
            return InjectionResult(
                success=False,
                method="renpy_font_update",
                message="مجلد game/ غير موجود لتحديث الخط العربي.",
            )

        tl_fonts_dir = os.path.join(game_sub, "tl", "arabic", "fonts")
        regular_rel, bold_rel, font_outputs = self._deploy_fonts(
            root_dir, tl_fonts_dir, custom_font_path=custom_font_path
        )
        if not regular_rel:
            return InjectionResult(
                success=False,
                method="renpy_font_update",
                message="تعذر العثور على ملف الخط العربي المطلوب.",
            )

        warnings: List[str] = []
        _, has_hb = detect_renpy_version_and_harfbuzz(root_dir)
        if not has_hb:
            reg_disk = os.path.join(game_sub, regular_rel.replace("/", os.sep))
            try:
                with open(reg_disk, "rb") as fp:
                    reg_bytes = fp.read()
                if reg_bytes and not _font_bytes_have_arabic_pfb(reg_bytes):
                    warnings.append(
                        f"تنبيه: هذا الإصدار من Ren'Py يستخدم FriBidi (بدون HarfBuzz)، والخط المختار "
                        f"({os.path.basename(regular_rel)}) لا يغطي أشكال العرض العربية (Presentation Forms-B) "
                        f"بشكل كافٍ؛ يُنصح باستخدام IBMPlexSansArabic أو NotoKufiArabic."
                    )
            except OSError:
                pass

        game_fonts = self._collect_game_font_paths(root_dir)
        hook_rpy_path = os.path.join(game_sub, "zz_arabic_translator.rpy")
        hook_rpyc_path = os.path.join(game_sub, "zz_arabic_translator.rpyc")
        _remove_if_exists(hook_rpyc_path)
        BackupManager.register_created_file(root_dir, hook_rpyc_path)
        self._write_created_or_backed_up(
            root_dir,
            hook_rpy_path,
            _build_zz_arabic_translator_rpy(
                regular_rel=regular_rel,
                bold_rel=bold_rel,
                game_fonts=game_fonts,
                apply_font=True,
            ),
        )

        return InjectionResult(
            success=True,
            method="renpy_font_update",
            output_files=font_outputs + [hook_rpy_path],
            warnings=warnings,
            message=f"تم تحديث الخط العربي ({os.path.basename(regular_rel)}) في Ren'Py بنجاح.",
        )
