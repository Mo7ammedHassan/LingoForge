# -*- coding: utf-8 -*-
"""محلل ومرقّع نصوص GDScript الثنائية (.gdc) والنصية (.gd) لمحرك Godot (3.x / 4.x)."""

from dataclasses import dataclass
import os
import re
import struct
import threading
from typing import Dict, List, Optional, Sequence, Set, Tuple

from engines.godot.pck_parser import PckEntry, PckInfo, read_pck_entry_bytes
from engines.godot.scanner import STRIP_TOKENS_RE, is_translatable_value


GDSC_MAGIC = b"GDSC"

# ثوابت أنواع Variant في Godot 3 GDScript Bytecode (encode_variant)
_GDC_NIL = 0
_GDC_BOOL = 1
_GDC_INT = 2
_GDC_REAL = 3
_GDC_STRING = 4
_GDC_VECTOR2 = 5
_GDC_RECT2 = 6
_GDC_VECTOR3 = 7
_GDC_TRANSFORM2D = 8
_GDC_PLANE = 9
_GDC_QUAT = 10
_GDC_AABB = 11
_GDC_BASIS = 12
_GDC_TRANSFORM = 13
_GDC_COLOR = 14
_GDC_NODE_PATH = 15
_GDC_RID = 16
_GDC_DICTIONARY = 18
_GDC_ARRAY = 19
_GDC_POOL_BYTE_ARRAY = 20
_GDC_POOL_INT_ARRAY = 21
_GDC_POOL_REAL_ARRAY = 22
_GDC_POOL_STRING_ARRAY = 23
_GDC_POOL_VECTOR2_ARRAY = 24
_GDC_POOL_VECTOR3_ARRAY = 25
_GDC_POOL_COLOR_ARRAY = 26

_GDC_ENCODE_FLAG_64 = 1 << 16

_ENGLISH_LANG_SUFFIXES = {"en", "en_us", "en-us", "en_gb", "en-gb", "eng", "english"}
_NON_ENGLISH_LANG_SUFFIXES = {
    "es", "es_latam", "es-latam", "es_sv", "fr", "de", "ru", "it", "pt", "pt_br", "pt-br",
    "zh", "zh_cn", "zh-cn", "zh_tw", "zh-tw", "zh_hans", "zh-hans", "zh_hant", "zh-hant",
    "ch", "ja", "jp", "ko", "pl", "po", "tr", "nl", "nb", "nb_no", "no", "sv", "da", "fi",
    "cs", "uk", "hu", "el", "th", "vi", "id", "ar", "eo", "ta", "bn", "mr", "te", "kn", "ml",
    "gu", "pa", "si", "ne", "my", "km", "lo", "ka", "hy", "az", "uz", "kk", "ky", "tg", "tk",
    "mn", "am", "sw", "af", "sq", "bs", "mk", "be", "et", "lv", "lt", "is", "ga", "cy", "gd",
    "mt", "lb", "he", "fa", "hi", "ca", "eu", "gl", "ro", "bg", "hr", "sk", "sl", "sr",
}
_ALL_LANG_SUFFIXES = sorted(
    _ENGLISH_LANG_SUFFIXES | _NON_ENGLISH_LANG_SUFFIXES,
    key=lambda s: (-len(s), s),
)
_DIVERSE_SIBLING_PRIORITY: Dict[str, int] = {
    "ru": 0, "ch": 1, "zh": 2, "zh_cn": 3, "zh_tw": 4, "ja": 5, "jp": 6, "ko": 7,
    "ar": 8, "el": 9, "th": 10, "uk": 11, "fr": 12, "de": 13, "es": 14,
    "es_latam": 15, "it": 16, "pt": 17, "pt_br": 18, "pl": 19, "po": 20, "nb": 21,
}

_SNAKE_CASE_TOKEN_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+\b")
_KEBAB_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)+$")
_SLASH_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$")
_MUSIC_NOTATION_RE = re.compile(r"(?:\^[a-gA-G]|[a-gA-G]#\d|\[[a-gA-G^#0-9]+\])")
_ANY_BRACED_RE = re.compile(r"\{[^}\n]+\}")
_CODE_OP_RE = re.compile(r"(?:==|!=|<=|>=|&&|\|\||->|:=)")
_DEBUG_LOG_PREFIX_RE = re.compile(
    r"^(?:error:|warning:|failed to |cannot |invalid |debug:|assert |err:|warn:)",
    re.IGNORECASE,
)
_BRACKET_LOG_PREFIX_RE = re.compile(r"^\[([A-Za-z][A-Za-z0-9_ .:-]{1,40})\]\s+")
_BBCODE_TAG_NAMES = frozenset({
    "b", "i", "u", "s", "code", "center", "right", "left", "fill", "indent",
    "color", "bgcolor", "fgcolor", "font", "font_size", "outline_size", "outline_color",
    "url", "img", "wave", "tornado", "shake", "pulse", "fade", "rainbow", "dropcap", "table", "cell",
})
_HTTP_HEADER_RE = re.compile(
    r"^(?:content-type|user-agent|authorization|accept|accept-encoding|cache-control|content-length|host|cookie|set-cookie):\s*\S+$",
    re.IGNORECASE,
)
_JS_SNIPPET_RE = re.compile(r"^\(?\s*function\s*\(|document\.createElement\(", re.IGNORECASE)
_CLI_FLAG_LINE_RE = re.compile(r"^--[a-z0-9-]+(?:\s|$)")
_TITLE_UI_WORD_RE = re.compile(r"^[A-Z][a-z]{2,19}$")
_UPPER_UI_WORD_RE = re.compile(r"^[A-Z]{2,20}$")
_GODOT_BUILTIN_WORDS = {
    "Button", "Label", "Control", "Node", "Sprite", "Camera", "Texture",
    "Shader", "Material", "Theme", "Font", "Audio", "Music", "Sound",
    "Fadein", "Fadeout", "Animation", "Panel", "Container", "Window",
    "Dialog", "Popup", "Timer", "Tween", "Canvas", "Viewport", "Scene",
}
_UPPER_TECH_WORDS = {
    "OK", "ID", "UI", "PC", "OS", "FPS", "SFX", "BGM", "RGB", "RGBA",
    "HTTP", "HTTPS", "JSON", "HTML", "XML", "CSV", "UTF", "ASCII",
    "NULL", "TRUE", "FALSE", "NONE", "NAN", "INF", "API", "SDK",
    "URL", "URI", "GPU", "CPU", "RAM", "VRAM",
}
_NATIVE_LANGUAGE_NAME_TOKENS = {
    "español",
    "français",
    "português",
    "italiano",
    "polski",
    "norsk",
    "bokmål",
    "deutsch",
    "русский",
    "nihongo",
    "svenska",
    "dansk",
    "suomi",
    "türkçe",
    "nederlands",
}
_UNICODE_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)
_SENTENCE_PUNCT_RE = re.compile(r"[.?!,:]")
_ALPHA_WORD_RE = re.compile(r"[A-Za-z]{2,}")
_ALPHA_ANY_RE = re.compile(r"[A-Za-z]")

_UNSAFE_GODOT_CALL_NAMES = {
    # فحص وبحث العقد في شجرة المشهد
    "get_node", "get_node_or_null", "has_node", "find_node", "find_child",
    "find_children", "find_parent", "get_node_and_resource",
    # الإشارات والاستدعاء الديناميكي والحركات (Tween) وRPC
    "connect", "disconnect", "is_connected", "emit_signal", "has_signal",
    "has_user_signal", "add_user_signal", "connect_signal",
    "call", "call_deferred", "callv", "has_method", "set", "get",
    "set_deferred", "get_indexed", "set_indexed", "has", "erase",
    "has_meta", "get_meta", "set_meta", "remove_meta",
    "interpolate_property", "interpolate_method", "interpolate_callback",
    "interpolate_deferred_callback", "tween_property", "tween_method", "tween_callback",
    "rpc", "rpc_id", "rpc_unreliable", "rpc_unreliable_id", "rpc_config",
    "rset", "rset_id", "rset_unreliable", "rset_unreliable_id",
    "sort_custom", "funcref", "yield",
    # المجموعات
    "is_in_group", "add_to_group", "remove_from_group", "get_nodes_in_group",
    "call_group", "call_group_flags", "set_group", "notify_group", "has_group",
    # الرسوم المتحركة والصوت والمظللات (Shaders)
    "play", "play_backwards", "has_animation", "add_animation", "get_animation",
    "remove_animation", "rename_animation", "animation_set_next", "queue", "travel",
    "start", "stop", "advance",
    "get_bus_index", "get_bus_name", "set_bus_name", "set_bus_volume_db",
    "get_bus_volume_db", "set_bus_mute", "is_bus_mute", "set_bus_solo",
    "set_bus_send", "get_bus_send", "change_bus_volume",
    "set_shader_param", "get_shader_param", "set_shader_parameter", "get_shader_parameter",
    "set_instance_shader_parameter",
    # تجاوزات السمات والخطوط
    "get_font", "has_font", "has_font_override", "add_font_override", "remove_font_override",
    "get_color", "has_color", "has_color_override", "add_color_override", "remove_color_override",
    "get_stylebox", "has_stylebox", "has_stylebox_override", "add_stylebox_override", "remove_stylebox_override",
    "get_constant", "has_constant", "has_constant_override", "add_constant_override", "remove_constant_override",
    "get_icon", "has_icon", "has_icon_override", "add_icon_override", "remove_icon_override",
    # أفعال الإدخال
    "is_action_pressed", "is_action_just_pressed", "is_action_just_released",
    "is_action_released", "is_action", "get_action_strength", "get_action_raw_strength",
    "get_axis", "get_vector", "action_press", "action_release", "has_action",
    "add_action", "erase_action", "action_add_event", "action_erase_event",
    "action_has_event", "action_get_events", "action_set_deadzone",
    # مطابقة السلاسل والتحليل النصي
    "begins_with", "ends_with", "find", "findn", "rfind", "rfindn", "match", "matchn",
    "split", "rsplit", "trim_prefix", "trim_suffix", "get_slice", "get_slice_count",
    "count", "countn", "lstrip", "rstrip", "compile",
    # الموارد والملفات والإعدادات والنظام وSteam والتحليلات والسجلات
    "preload", "load", "load_interactive", "exists", "change_scene",
    "change_scene_to_file", "change_scene_to_packed", "load_resource_pack",
    "open", "open_encrypted", "open_encrypted_with_pass", "file_exists", "dir_exists",
    "make_dir", "make_dir_recursive", "remove", "rename", "copy", "plus_file", "path_join",
    "get_setting", "set_setting", "has_setting", "get_value", "set_value",
    "has_section", "has_section_key", "erase_section", "erase_section_key",
    "has_feature", "has_singleton", "get_singleton", "get_environment", "set_environment",
    "has_environment", "execute", "shell_open", "set_locale", "get_locale", "get_locale_name",
    "add_autoload_singleton", "remove_autoload_singleton",
    "set_achievement", "clear_achievement", "get_achievement", "indicate_achievement_progress",
    "set_stat", "get_stat", "set_rich_presence", "store_stats",
    "post_event", "track_event", "send_event", "log_event", "request", "request_raw",
    "print", "prints", "printt", "printraw", "printerr", "print_debug", "print_verbose",
    "print_rich", "push_error", "push_warning", "assert",
    "str", "colorn", "type_exists", "str2var", "parse_json", "validate_json", "hash",
    "nodepath", "stringname", "color", "eval",
}
_UNSAFE_GODOT_CALL_PREFIXES = (
    "find_node", "get_node", "has_node", "set_shader_", "get_shader_",
    "get_theme_", "has_theme_", "add_theme_", "remove_theme_", "is_action_",
    "export_", "play_", "stop_", "load_", "save_", "parse_",
)
_UNSAFE_GODOT_CALL_SUFFIXES = (
    "_signal", "_bus_volume", "_achievement", "_autoload_singleton",
)
_UNSAFE_GODOT_RECEIVERS = {
    "input", "inputmap", "os", "engine", "projectsettings", "translationserver",
    "audioserver", "classdb", "resourceloader", "resourcesaver", "diraccess",
    "fileaccess", "directory", "file", "configfile", "regex", "javascript",
    "javascriptbridge", "ip", "httpclient", "httprequest", "steam", "performance",
    "visualserver", "renderingserver", "physicsserver", "physics2dserver",
    "physicsserver2d", "physicsserver3d", "navigationserver",
    "navigationserver2d", "navigationserver3d", "displayserver",
    "textservermanager", "time", "marshalls", "json",
}
_UNSAFE_GODOT_ASSIGN_EXACT = {
    "animation", "current_animation", "assigned_animation", "autoplay", "name", "bus",
    "shader", "theme", "font", "signal", "method", "path", "scene", "url", "token",
    "prefix", "postfix", "suffix", "steam_id", "id", "key", "tag", "group", "state",
    "mode", "type", "action", "cursor", "pointer", "category", "event", "version_number",
    "context", "properties", "headers", "http_headers", "user_agent", "content_type",
    "track_name", "music_name", "sound_name", "sfx_name",
}
_UNSAFE_GODOT_ASSIGN_SUFFIXES = (
    "_path", "_paths", "_url", "_urls", "_id", "_ids", "_key", "_keys", "_ref", "_refs",
    "_reference", "_references", "_animation", "_anim", "_bus", "_signal", "_method",
    "_group", "_tag", "_action", "_scene", "_dir", "_file", "_ext", "_prefix", "_postfix",
    "_suffix", "_token", "_color", "_shader", "_font", "_theme", "_state", "_mode",
)
_SAFE_UI_ASSIGN_EXACT = {
    "text", "bbcode_text", "placeholder_text", "tooltip_text", "hint_tooltip",
    "dialog_text", "window_title", "title", "subtitle", "caption", "description",
    "desc", "message", "msg", "heading", "header", "summary", "hint", "prompt",
    "dialogue", "dialog", "chapter_name", "scenario_name", "scenario_time",
    "revealed_title", "hidden_title",
}
_SAFE_UI_ASSIGN_SUFFIXES = (
    "_text", "_title", "_subtitle", "_caption", "_description", "_desc",
    "_message", "_msg", "_label", "_hint", "_prompt", "_dialogue", "_dialog", "_tooltip",
)
_SAFE_UI_CALL_NAMES = {
    "tr", "set_text", "set_bbcode_text", "set_placeholder_text", "set_tooltip",
    "set_tooltip_text", "set_title", "set_window_title", "set_dialog_text",
    "add_item", "set_item_text", "set_tab_title", "append_bbcode", "add_text",
    "show_comment", "show_message", "show_dialog", "show_notification", "show_toast",
    "display_text",
}
_TELEMETRY_SCRIPT_STEMS = {"analytics", "telemetry", "mixpanel", "metrics"}

# ثوابت رموز GDScript Tokenizer (Godot 3.1-3.6 bytecode version 13)
_GDC_TK_IDENTIFIER = 1
_GDC_TK_CONSTANT = 2
_GDC_TK_SELF = 3
_GDC_TK_BUILT_IN_TYPE = 4
_GDC_TK_BUILT_IN_FUNC = 5
_GDC_TK_OP_IN = 6
_GDC_TK_OP_EQUAL = 7
_GDC_TK_OP_NOT_EQUAL = 8
_GDC_TK_OP_ASSIGN = 23
_GDC_TK_OP_ASSIGN_ADD = 24
_GDC_TK_PR_PRELOAD = 63
_GDC_TK_PR_ASSERT = 64
_GDC_TK_PR_YIELD = 65
_GDC_TK_BRACKET_OPEN = 76
_GDC_TK_BRACKET_CLOSE = 77
_GDC_TK_CURLY_OPEN = 78
_GDC_TK_CURLY_CLOSE = 79
_GDC_TK_PAREN_OPEN = 80
_GDC_TK_PAREN_CLOSE = 81
_GDC_TK_COMMA = 82
_GDC_TK_SEMICOLON = 83
_GDC_TK_PERIOD = 84
_GDC_TK_COLON = 86
_GDC_TK_DOLLAR = 87
_GDC_TK_NEWLINE = 89
_GDC_TK_EOF = 96


def _is_unsafe_call_target(call_name: str, receiver_name: Optional[str] = None) -> bool:
    if call_name in ("<BFUNC>", "<BTYPE>", "<PRELOAD>", "preload", "assert", "yield"):
        return True
    if receiver_name and receiver_name.lower() in _UNSAFE_GODOT_RECEIVERS:
        return True
    low = call_name.lower()
    return (
        low in _UNSAFE_GODOT_CALL_NAMES
        or low.startswith(_UNSAFE_GODOT_CALL_PREFIXES)
        or low.endswith(_UNSAFE_GODOT_CALL_SUFFIXES)
    )


def _is_unsafe_assign_lhs(lhs: str) -> bool:
    low = lhs.lower()
    return low in _UNSAFE_GODOT_ASSIGN_EXACT or low.endswith(_UNSAFE_GODOT_ASSIGN_SUFFIXES)


def _is_safe_ui_assign_lhs(lhs: str) -> bool:
    low = lhs.lower()
    return low in _SAFE_UI_ASSIGN_EXACT or low.endswith(_SAFE_UI_ASSIGN_SUFFIXES)


def _is_telemetry_script_path(res_path: str) -> bool:
    stem = os.path.splitext(os.path.basename(res_path.replace("\\", "/")))[0].lower()
    return stem in _TELEMETRY_SCRIPT_STEMS


@dataclass
class GdcConstant:
    """يمثل ثابتاً واحداً في جدول ثوابت ملف Godot 3 .gdc."""

    index: int
    vtype: int
    start_off: int
    end_off: int
    value: object


@dataclass
class GdcParsed:
    """التمثيل المفكوك الكامل لملف Godot 3/4 .gdc bytecode."""

    version: int
    identifiers: List[str]
    constants: List[GdcConstant]
    const_start: int
    const_end: int
    line_count: int
    token_count: int
    tokens: bytes
    payload: bytes = b""
    is_godot4: bool = False


@dataclass
class GdStringSpan:
    """يمثل نصاً حرفياً موقعه محدد داخل سكربت GDScript نصي (.gd)."""

    index: int
    start: int
    end: int
    quote: str
    value: str
    context_safe: bool
    high_priority: bool = False


_MAX_GDC_DECOMPRESSED_BYTES = 64 * 1024 * 1024
_GDC_ZSTD_CACHE_LOCK = threading.Lock()
_GDC_ZSTD_FUNCS: Optional[Tuple[object, object, object, object]] = None


def _get_gdc_zstd_funcs():
    """تحميل دوال Zstd المتاحة (Python 3.14/zstandard/pyzstd أو libzstd.dll/zstd.dll) بدون تبعيات إلزامية."""
    global _GDC_ZSTD_FUNCS
    with _GDC_ZSTD_CACHE_LOCK:
        if _GDC_ZSTD_FUNCS is not None:
            return _GDC_ZSTD_FUNCS
        for mod_name in ("compression.zstd", "zstandard", "pyzstd"):
            try:
                mod = __import__(mod_name, fromlist=["decompress"])
                _GDC_ZSTD_FUNCS = ("mod", mod, None, None)
                return _GDC_ZSTD_FUNCS
            except Exception:
                pass
        import ctypes

        probe_paths: List[str] = []
        translator_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        for pd in (
            os.path.join(translator_root, "assets", "zstd"),
            os.path.join(translator_root, "tools"),
            r"C:\Program Files\Git\mingw64\bin",
        ):
            if os.path.isdir(pd):
                for dll_name in ("libzstd.dll", "zstd.dll"):
                    dp = os.path.join(pd, dll_name)
                    if os.path.isfile(dp):
                        probe_paths.append(dp)
        probe_paths.extend(["libzstd.dll", "zstd.dll"])
        for dp in probe_paths:
            try:
                lib = ctypes.CDLL(dp)
                d_fn = lib.ZSTD_decompress
                d_fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t]
                d_fn.restype = ctypes.c_size_t
                err_fn = lib.ZSTD_isError
                err_fn.argtypes = [ctypes.c_size_t]
                err_fn.restype = ctypes.c_uint
                c_fn = getattr(lib, "ZSTD_compress", None)
                cb_fn = getattr(lib, "ZSTD_compressBound", None)
                if c_fn is not None and cb_fn is not None:
                    c_fn.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
                    c_fn.restype = ctypes.c_size_t
                    cb_fn.argtypes = [ctypes.c_size_t]
                    cb_fn.restype = ctypes.c_size_t
                _GDC_ZSTD_FUNCS = ("dll", (d_fn, err_fn, c_fn, cb_fn), None, None)
                return _GDC_ZSTD_FUNCS
            except Exception:
                continue
        _GDC_ZSTD_FUNCS = ("none", None, None, None)
        return _GDC_ZSTD_FUNCS


def _try_gdc_zstd_decompress(chunk: bytes, expected_size: int) -> Optional[bytes]:
    if not chunk or expected_size <= 0 or expected_size > _MAX_GDC_DECOMPRESSED_BYTES:
        return None
    kind, obj, _, _ = _get_gdc_zstd_funcs()
    if kind == "mod" and obj is not None:
        try:
            if hasattr(obj, "ZstdDecompressor"):
                dec = obj.ZstdDecompressor()
                try:
                    out = dec.decompress(chunk, max_output_size=expected_size)
                except TypeError:
                    try:
                        out = dec.decompress(chunk, max_length=expected_size)
                    except TypeError:
                        out = dec.decompress(chunk)
                return bytes(out)
            if hasattr(obj, "decompress"):
                return bytes(obj.decompress(chunk))
        except Exception:
            return None
    if kind == "dll" and obj is not None:
        import ctypes

        d_fn, err_fn, _, _ = obj
        try:
            src_buf = ctypes.create_string_buffer(chunk)
            dst_buf = ctypes.create_string_buffer(expected_size)
            res_sz = d_fn(dst_buf, expected_size, src_buf, len(chunk))
            if not err_fn(res_sz) and res_sz == expected_size:
                return dst_buf.raw[:res_sz]
        except Exception:
            return None
    return None


def _try_gdc_zstd_compress(data: bytes) -> Optional[bytes]:
    if not data:
        return None
    kind, obj, _, _ = _get_gdc_zstd_funcs()
    if kind == "mod" and obj is not None:
        try:
            if hasattr(obj, "ZstdCompressor"):
                return bytes(obj.ZstdCompressor().compress(data))
            if hasattr(obj, "compress"):
                return bytes(obj.compress(data))
        except Exception:
            return None
    if kind == "dll" and obj is not None:
        import ctypes

        _, err_fn, c_fn, cb_fn = obj
        if c_fn is None or cb_fn is None:
            return None
        try:
            bound = int(cb_fn(len(data)))
            if bound <= 0 or bound > _MAX_GDC_DECOMPRESSED_BYTES:
                return None
            src_buf = ctypes.create_string_buffer(data)
            dst_buf = ctypes.create_string_buffer(bound)
            res_sz = c_fn(dst_buf, bound, src_buf, len(data), 3)
            if not err_fn(res_sz):
                return dst_buf.raw[:res_sz]
        except Exception:
            return None
    return None


def _skip_gdc_variant(
    raw: bytes, pos: int, n: int, depth: int = 0, *, is_godot4: bool = False
) -> Tuple[Optional[int], int, object]:
    """قراءة وتخطي قيمة Variant واحدة من جدول ثوابت .gdc مع إرجاع (نوعها, الموقع الجديد, القيمة)."""
    if depth > 16 or pos + 4 > n:
        return None, pos, None

    vt = struct.unpack_from("<I", raw, pos)[0]
    pos += 4
    vtype = vt & 0xFFFF
    is64 = bool(vt & _GDC_ENCODE_FLAG_64)

    if vtype == _GDC_NIL:
        return vtype, pos, None
    if vtype == _GDC_BOOL:
        if pos + 4 > n:
            return None, pos, None
        val = bool(struct.unpack_from("<I", raw, pos)[0])
        return vtype, pos + 4, val
    if vtype == _GDC_INT:
        sz = 8 if is64 else 4
        if pos + sz > n:
            return None, pos, None
        val = struct.unpack_from("<q" if is64 else "<i", raw, pos)[0]
        return vtype, pos + sz, val
    if vtype == _GDC_REAL:
        sz = 8 if is64 else 4
        if pos + sz > n:
            return None, pos, None
        val = struct.unpack_from("<d" if is64 else "<f", raw, pos)[0]
        return vtype, pos + sz, val
    if vtype == _GDC_STRING or (is_godot4 and vtype == 21):
        if pos + 4 > n:
            return None, pos, None
        slen = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        pad = (-slen) % 4
        if pos + slen + pad > n:
            return None, pos, None
        val = raw[pos : pos + slen].decode("utf-8", errors="replace")
        return vtype, pos + slen + pad, val

    if is_godot4:
        fixed_g4 = {
            5: 16 if is64 else 8,    # VECTOR2
            6: 8,                    # VECTOR2I
            7: 32 if is64 else 16,   # RECT2
            8: 16,                   # RECT2I
            9: 24 if is64 else 12,   # VECTOR3
            10: 12,                  # VECTOR3I
            11: 48 if is64 else 24,  # TRANSFORM2D
            12: 32 if is64 else 16,  # VECTOR4
            13: 16,                  # VECTOR4I
            14: 32 if is64 else 16,  # PLANE
            15: 32 if is64 else 16,  # QUATERNION
            16: 48 if is64 else 24,  # AABB
            17: 72 if is64 else 36,  # BASIS
            18: 96 if is64 else 48,  # TRANSFORM3D
            19: 128 if is64 else 64, # PROJECTION
            20: 16,                  # COLOR
            23: 0,                   # RID
        }
        if vtype in fixed_g4:
            sz = fixed_g4[vtype]
            return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
        if vtype == 22:  # NODE_PATH
            vtype = _GDC_NODE_PATH
        elif vtype == 27:  # DICTIONARY
            vtype = _GDC_DICTIONARY
        elif vtype == 28:  # ARRAY
            vtype = _GDC_ARRAY
        elif vtype == 29:  # PACKED_BYTE_ARRAY
            vtype = _GDC_POOL_BYTE_ARRAY
        elif vtype == 30:  # PACKED_INT32_ARRAY
            vtype = _GDC_POOL_INT_ARRAY
        elif vtype == 31:  # PACKED_INT64_ARRAY
            if pos + 4 > n:
                return None, pos, None
            cnt = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            sz = cnt * 8
            return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
        elif vtype == 32:  # PACKED_FLOAT32_ARRAY
            if pos + 4 > n:
                return None, pos, None
            cnt = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            sz = cnt * 4
            return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
        elif vtype == 33:  # PACKED_FLOAT64_ARRAY
            if pos + 4 > n:
                return None, pos, None
            cnt = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            sz = cnt * 8
            return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
        elif vtype == 34:  # PACKED_STRING_ARRAY
            vtype = _GDC_POOL_STRING_ARRAY
        elif vtype == 35:  # PACKED_VECTOR2_ARRAY
            vtype = _GDC_POOL_VECTOR2_ARRAY
        elif vtype == 36:  # PACKED_VECTOR3_ARRAY
            vtype = _GDC_POOL_VECTOR3_ARRAY
        elif vtype == 37:  # PACKED_COLOR_ARRAY
            vtype = _GDC_POOL_COLOR_ARRAY
        elif vtype == 38:  # PACKED_VECTOR4_ARRAY
            if pos + 4 > n:
                return None, pos, None
            cnt = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            sz = cnt * (32 if is64 else 16)
            return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
        else:
            return None, pos, None
    if vtype == _GDC_VECTOR2:
        sz = 16 if is64 else 8
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_RECT2:
        sz = 32 if is64 else 16
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_VECTOR3:
        sz = 24 if is64 else 12
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_TRANSFORM2D:
        sz = 48 if is64 else 24
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype in (_GDC_PLANE, _GDC_QUAT):
        sz = 32 if is64 else 16
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_AABB:
        sz = 48 if is64 else 24
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_BASIS:
        sz = 72 if is64 else 36
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_TRANSFORM:
        sz = 96 if is64 else 48
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_COLOR:
        return (vtype, pos + 16, None) if pos + 16 <= n else (None, pos, None)
    if vtype == _GDC_NODE_PATH:
        if pos + 4 > n:
            return None, pos, None
        nc = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        if nc & 0x80000000:
            nc &= 0x7FFFFFFF
            if pos + 8 > n:
                return None, pos, None
            sc = struct.unpack_from("<I", raw, pos)[0]
            _flags = struct.unpack_from("<I", raw, pos + 4)[0]
            pos += 8
            for _ in range(nc + sc):
                if pos + 4 > n:
                    return None, pos, None
                sl = struct.unpack_from("<I", raw, pos)[0]
                pos += 4
                pad = (-sl) % 4
                if pos + sl + pad > n:
                    return None, pos, None
                pos += sl + pad
        else:
            pad = (-nc) % 4
            if pos + nc + pad > n:
                return None, pos, None
            pos += nc + pad
        return vtype, pos, None
    if vtype == _GDC_RID:
        return vtype, pos, None
    if vtype == _GDC_DICTIONARY:
        if pos + 4 > n:
            return None, pos, None
        cnt = struct.unpack_from("<I", raw, pos)[0] & 0x7FFFFFFF
        pos += 4
        if cnt > 200_000:
            return None, pos, None
        for _ in range(cnt):
            kt, pos, _ = _skip_gdc_variant(raw, pos, n, depth + 1, is_godot4=is_godot4)
            if kt is None:
                return None, pos, None
            vt2, pos, _ = _skip_gdc_variant(raw, pos, n, depth + 1, is_godot4=is_godot4)
            if vt2 is None:
                return None, pos, None
        return vtype, pos, None
    if vtype == _GDC_ARRAY:
        if pos + 4 > n:
            return None, pos, None
        cnt = struct.unpack_from("<I", raw, pos)[0] & 0x7FFFFFFF
        pos += 4
        if cnt > 200_000:
            return None, pos, None
        for _ in range(cnt):
            it, pos, _ = _skip_gdc_variant(raw, pos, n, depth + 1, is_godot4=is_godot4)
            if it is None:
                return None, pos, None
        return vtype, pos, None
    if vtype == _GDC_POOL_BYTE_ARRAY:
        if pos + 4 > n:
            return None, pos, None
        cnt = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        pad = (-cnt) % 4
        if pos + cnt + pad > n:
            return None, pos, None
        return vtype, pos + cnt + pad, None
    if vtype == _GDC_POOL_INT_ARRAY:
        if pos + 4 > n:
            return None, pos, None
        cnt = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        sz = cnt * 4
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_POOL_REAL_ARRAY:
        if pos + 4 > n:
            return None, pos, None
        cnt = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        sz = cnt * (8 if is64 else 4)
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_POOL_STRING_ARRAY:
        if pos + 4 > n:
            return None, pos, None
        cnt = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        if cnt > 200_000:
            return None, pos, None
        for _ in range(cnt):
            if pos + 4 > n:
                return None, pos, None
            sl = struct.unpack_from("<I", raw, pos)[0]
            pos += 4
            pad = (-sl) % 4
            if pos + sl + pad > n:
                return None, pos, None
            pos += sl + pad
        return vtype, pos, None
    if vtype == _GDC_POOL_VECTOR2_ARRAY:
        if pos + 4 > n:
            return None, pos, None
        cnt = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        sz = cnt * (16 if is64 else 8)
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_POOL_VECTOR3_ARRAY:
        if pos + 4 > n:
            return None, pos, None
        cnt = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        sz = cnt * (24 if is64 else 12)
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)
    if vtype == _GDC_POOL_COLOR_ARRAY:
        if pos + 4 > n:
            return None, pos, None
        cnt = struct.unpack_from("<I", raw, pos)[0]
        pos += 4
        sz = cnt * 16
        return (vtype, pos + sz, None) if pos + sz <= n else (None, pos, None)

    return None, pos, None


def _parse_godot4_gdc_bytecode(raw_bytes: bytes, ver: int) -> Optional[GdcParsed]:
    """تحليل ثنائي لملف GDScript bytecode (.gdc) في Godot 4 (الإصدارات >= 100 بما فيها المضغوطة بـ Zstd)."""
    n_raw = len(raw_bytes)
    if ver == 100:
        if n_raw < 24:
            return None
        payload = raw_bytes[8:]
    else:
        if n_raw < 12:
            return None
        uncomp_sz = struct.unpack_from("<I", raw_bytes, 8)[0]
        body = raw_bytes[12:]
        if uncomp_sz == 0:
            payload = body
        else:
            dec = _try_gdc_zstd_decompress(body, uncomp_sz)
            if dec is None:
                return None
            payload = dec

    n = len(payload)
    if n < 16:
        return None
    id_cnt, c_cnt, l_cnt, t_cnt = struct.unpack_from("<IIII", payload, 0)
    if id_cnt > 500_000 or c_cnt > 500_000 or l_cnt > 5_000_000 or t_cnt > 10_000_000:
        return None

    pos = 16
    identifiers: List[str] = []
    for _ in range(id_cnt):
        if pos + 4 > n:
            return None
        slen = struct.unpack_from("<I", payload, pos)[0]
        pos += 4
        byte_len = slen * 4
        if slen > 1_000_000 or pos + byte_len > n:
            return None
        chars = struct.unpack_from(f"<{slen}I", payload, pos)
        pos += byte_len
        ident_chars: List[str] = []
        for ch_code in chars:
            uc = ch_code ^ 0xB6B6B6B6
            if uc == 0:
                continue
            ident_chars.append(chr(uc) if 0 <= uc <= 0x10FFFF else "\ufffd")
        identifiers.append("".join(ident_chars))

    const_start = pos
    constants: List[GdcConstant] = []
    for ci in range(c_cnt):
        start_off = pos
        vtype, next_pos, val = _skip_gdc_variant(payload, pos, n, is_godot4=True)
        if vtype is None:
            return None
        constants.append(
            GdcConstant(
                index=ci,
                vtype=vtype,
                start_off=start_off,
                end_off=next_pos,
                value=val,
            )
        )
        pos = next_pos
    const_end = pos

    rem = n - pos
    tokens_bytes_len = t_cnt * 8
    lines_bytes = rem - tokens_bytes_len
    if lines_bytes not in (l_cnt * 16, l_cnt * 8) or pos + lines_bytes + tokens_bytes_len != n:
        return None
    tokens_start = pos + lines_bytes

    return GdcParsed(
        version=ver,
        identifiers=identifiers,
        constants=constants,
        const_start=const_start,
        const_end=const_end,
        line_count=l_cnt,
        token_count=t_cnt,
        tokens=payload[tokens_start:],
        payload=payload,
        is_godot4=True,
    )


def parse_gdc_bytecode(raw_bytes: bytes) -> Optional[GdcParsed]:
    """تحليل ثنائي لملف GDScript bytecode (.gdc) في Godot 3 و Godot 4 مع تحقق صارم حتى نهاية الملف."""
    n = len(raw_bytes)
    if n < 12 or raw_bytes[:4] != GDSC_MAGIC:
        return None

    ver = struct.unpack_from("<I", raw_bytes, 4)[0]
    if ver >= 100:
        return _parse_godot4_gdc_bytecode(raw_bytes, ver)

    if n < 24:
        return None
    _, ver, id_cnt, c_cnt, l_cnt, t_cnt = struct.unpack_from("<4sIIIII", raw_bytes, 0)
    if id_cnt > 500_000 or c_cnt > 500_000 or l_cnt > 5_000_000 or t_cnt > 10_000_000:
        return None

    pos = 24
    identifiers: List[str] = []
    for _ in range(id_cnt):
        if pos + 4 > n:
            return None
        slen = struct.unpack_from("<I", raw_bytes, pos)[0]
        pos += 4
        if pos + slen > n:
            return None
        decoded = bytes(b ^ 0xB6 for b in raw_bytes[pos : pos + slen])
        pos += slen
        identifiers.append(decoded.rstrip(b"\x00").decode("utf-8", errors="replace"))

    const_start = pos
    constants: List[GdcConstant] = []
    for ci in range(c_cnt):
        start_off = pos
        vtype, next_pos, val = _skip_gdc_variant(raw_bytes, pos, n)
        if vtype is None:
            return None
        constants.append(
            GdcConstant(
                index=ci,
                vtype=vtype,
                start_off=start_off,
                end_off=next_pos,
                value=val,
            )
        )
        pos = next_pos
    const_end = pos

    lines_bytes = l_cnt * 8
    if pos + lines_bytes > n:
        return None
    pos += lines_bytes

    tokens_start = pos
    for _ in range(t_cnt):
        if pos >= n:
            return None
        if raw_bytes[pos] & 0x80:
            if pos + 4 > n:
                return None
            pos += 4
        else:
            pos += 1

    if pos != n:
        return None

    return GdcParsed(
        version=ver,
        identifiers=identifiers,
        constants=constants,
        const_start=const_start,
        const_end=const_end,
        line_count=l_cnt,
        token_count=t_cnt,
        tokens=raw_bytes[tokens_start:],
    )


def patch_gdc_bytecode(raw_bytes: bytes, replacements_by_const_idx: Dict[int, str]) -> bytes:
    """ترقيع الثوابت النصية داخل ملف .gdc (Godot 3 و Godot 4) مع الحفاظ على المعرّفات والأكواد والأسطر."""
    parsed = parse_gdc_bytecode(raw_bytes)
    if parsed is None:
        raise ValueError("تعذر تحليل ملف .gdc أو التثبت من نهايته بشكل سليم.")

    src_buf = parsed.payload if parsed.is_godot4 else raw_bytes
    out = bytearray(src_buf[: parsed.const_start])
    for const in parsed.constants:
        if const.index in replacements_by_const_idx and const.vtype == _GDC_STRING:
            utf8 = replacements_by_const_idx[const.index].encode("utf-8")
            pad = (-len(utf8)) % 4
            out.extend(struct.pack("<II", _GDC_STRING, len(utf8)))
            out.extend(utf8)
            if pad:
                out.extend(b"\x00" * pad)
        else:
            out.extend(src_buf[const.start_off : const.end_off])
    out.extend(src_buf[parsed.const_end :])

    if parsed.is_godot4:
        patched_payload = bytes(out)
        if parsed.version == 100:
            patched = GDSC_MAGIC + struct.pack("<I", 100) + patched_payload
        else:
            comp = _try_gdc_zstd_compress(patched_payload)
            if comp is not None:
                patched = GDSC_MAGIC + struct.pack("<II", parsed.version, len(patched_payload)) + comp
            else:
                patched = GDSC_MAGIC + struct.pack("<II", parsed.version, 0) + patched_payload
    else:
        patched = bytes(out)

    if parse_gdc_bytecode(patched) is None:
        raise ValueError("فشل التحقق من سلامة ملف .gdc المرقّع بعد البناء.")
    return patched


def build_gdc_bytecode_blob(
    identifiers: Sequence[str],
    constants: Sequence[object],
    tokens: bytes = b"",
    version: int = 13,
) -> bytes:
    """بناء حزمة .gdc ثنائية قياسية لأغراض الاختبار والتحقق."""
    ident_buf = bytearray()
    for ident in identifiers:
        raw_id = ident.encode("utf-8") + b"\x00"
        ident_buf.extend(struct.pack("<I", len(raw_id)))
        ident_buf.extend(bytes(b ^ 0xB6 for b in raw_id))

    const_buf = bytearray()
    for val in constants:
        if val is None:
            const_buf.extend(struct.pack("<I", _GDC_NIL))
        elif isinstance(val, bool):
            const_buf.extend(struct.pack("<II", _GDC_BOOL, 1 if val else 0))
        elif isinstance(val, int):
            const_buf.extend(struct.pack("<Ii", _GDC_INT, val))
        elif isinstance(val, float):
            const_buf.extend(struct.pack("<If", _GDC_REAL, val))
        elif isinstance(val, str):
            utf8 = val.encode("utf-8")
            pad = (-len(utf8)) % 4
            const_buf.extend(struct.pack("<II", _GDC_STRING, len(utf8)))
            const_buf.extend(utf8)
            if pad:
                const_buf.extend(b"\x00" * pad)
        else:
            raise ValueError(f"نوع ثابت غير مدعوم في build_gdc_bytecode_blob: {type(val)}")

    t_cnt = 0
    ti = 0
    while ti < len(tokens):
        t_cnt += 1
        ti += 4 if (tokens[ti] & 0x80) else 1

    hdr = struct.pack(
        "<4sIIIII",
        GDSC_MAGIC,
        version,
        len(identifiers),
        len(constants),
        0,
        t_cnt,
    )
    return hdr + bytes(ident_buf) + bytes(const_buf) + tokens


def _unescape_gd_string(raw_inner: str) -> str:
    out: List[str] = []
    i = 0
    n = len(raw_inner)
    simple = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
    while i < n:
        ch = raw_inner[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        nxt = raw_inner[i + 1]
        if nxt in simple:
            out.append(simple[nxt])
            i += 2
        elif nxt == "u" and i + 6 <= n:
            try:
                out.append(chr(int(raw_inner[i + 2 : i + 6], 16)))
                i += 6
            except ValueError:
                out.append("\\u")
                i += 2
        elif nxt == "U" and i + 10 <= n:
            try:
                out.append(chr(int(raw_inner[i + 2 : i + 10], 16)))
                i += 10
            except ValueError:
                out.append("\\U")
                i += 2
        elif nxt == "x" and i + 4 <= n:
            try:
                out.append(chr(int(raw_inner[i + 2 : i + 4], 16)))
                i += 4
            except ValueError:
                out.append("\\x")
                i += 2
        else:
            out.append(nxt)
            i += 2
    return "".join(out)


def _escape_gd_string(value: str, quote: str) -> str:
    if quote in ('"""', "'''"):
        escaped = value.replace("\\", "\\\\").replace(quote, "\\" + quote[0] * len(quote))
        return f"{quote}{escaped}{quote}"
    escaped = (
        value.replace("\\", "\\\\")
        .replace("\r", "")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
        .replace(quote, f"\\{quote}")
    )
    return f"{quote}{escaped}{quote}"


def _find_assign_lhs_from_tokens(toks: Sequence[Tuple[str, object]], eq_idx: int) -> Optional[str]:
    """استخراج اسم المتغير/الخاصية على يسار معامل الإسناد في مجرى رموز GDScript."""
    k = eq_idx - 1
    if k >= 0 and toks[k][0] == "]":
        depth = 1
        k -= 1
        while k >= 0 and depth > 0:
            if toks[k][0] == "]":
                depth += 1
            elif toks[k][0] == "[":
                depth -= 1
            k -= 1
    if k >= 1 and toks[k][0] in ("ID", "BTYPE") and toks[k - 1][0] == ":":
        k -= 2
    if k >= 0 and toks[k][0] == "ID":
        return str(toks[k][1])
    return None


def _classify_token_stream(toks: Sequence[Tuple[str, object]]) -> Dict[int, List[Tuple[bool, bool]]]:
    """تحليل سياق كل نص حرفي داخل مجرى رموز GDScript لإرجاع (آمن, عرض_واجهة) لكل ظهور."""
    n = len(toks)
    stack: List[Tuple[str, Optional[str], Optional[str], bool]] = []
    occ: Dict[int, List[Tuple[bool, bool]]] = {}
    cur_line_lhs: Optional[str] = None

    for idx, (kind, payload) in enumerate(toks):
        if kind in ("NEWLINE", ";", ":"):
            if not stack:
                cur_line_lhs = None
            continue
        if kind == "ASSIGN":
            if not stack:
                cur_line_lhs = _find_assign_lhs_from_tokens(toks, idx)
            continue
        if kind == "(":
            prev_k, prev_p = toks[idx - 1] if idx > 0 else ("OTHER", None)
            recv_name: Optional[str] = None
            if prev_k == "ID":
                cname: Optional[str] = str(prev_p)
                if idx >= 3 and toks[idx - 2][0] == "." and toks[idx - 3][0] == "ID":
                    recv_name = str(toks[idx - 3][1])
            elif prev_k in ("BFUNC", "BTYPE", "PRELOAD"):
                cname = f"<{prev_k}>"
            else:
                cname = None
            stack.append(("(", cname, recv_name, False))
            continue
        if kind == "[":
            prev_k = toks[idx - 1][0] if idx > 0 else "OTHER"
            is_unsafe_bracket = prev_k in ("ID", "SELF", "]", ")", "IN")
            stack.append(("[", None, None, is_unsafe_bracket))
            continue
        if kind == "{":
            stack.append(("{", None, None, False))
            continue
        if kind in (")", "]", "}"):
            if stack:
                stack.pop()
            continue

        if kind == "STR" and payload is not None:
            prev1_k = toks[idx - 1][0] if idx > 0 else "OTHER"
            next1_k = toks[idx + 1][0] if idx + 1 < n else "OTHER"
            safe = True
            ui_display = False

            if prev1_k in ("PREFIX_OP", "KW_DECL"):
                safe = False
            elif not stack and prev1_k == "NEWLINE" and next1_k == "NEWLINE":
                safe = False
            elif prev1_k in ("IN", "EQ", "NEQ") or next1_k in ("IN", "EQ", "NEQ"):
                safe = False
            elif next1_k == ":":
                safe = False
            elif not stack and next1_k == ",":
                j = idx + 1
                while j < n and toks[j][0] not in ("NEWLINE", ":", ";"):
                    j += 1
                if j < n and toks[j][0] == ":":
                    safe = False

            if safe and any(op == "[" and is_ub for op, _, _, is_ub in stack):
                safe = False

            if safe:
                innermost_call_checked = False
                for op, cn, rn, _ in reversed(stack):
                    if op == "(" and cn is not None:
                        if _is_unsafe_call_target(cn, rn):
                            safe = False
                            ui_display = False
                            break
                        if not innermost_call_checked:
                            innermost_call_checked = True
                            if cn.lower() in _SAFE_UI_CALL_NAMES:
                                ui_display = True

            if safe and cur_line_lhs:
                if _is_unsafe_assign_lhs(cur_line_lhs):
                    safe = False
                    ui_display = False
                elif _is_safe_ui_assign_lhs(cur_line_lhs) and not any(
                    op in ("[", "{") or (op == "(" and cn is not None)
                    for op, cn, _, _ in stack
                ):
                    ui_display = True

            occ.setdefault(int(payload), []).append((safe, ui_display))

    return occ


def _tokenize_gd_script_with_spans(text: str) -> Tuple[List[Tuple[str, object]], List[Tuple[int, int, str, str]]]:
    """تحليل معجمي لملف GDScript نصي (.gd) لإنتاج مجرى الرموز ومواضع النصوص الحرفية."""
    toks: List[Tuple[str, object]] = []
    raw_spans: List[Tuple[int, int, str, str]] = []
    n = len(text)
    i = 0

    while i < n:
        ch = text[i]
        if ch in (" ", "\t", "\r"):
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            j = i + 1
            while j < n and text[j] in (" ", "\t", "\r"):
                j += 1
            if j < n and text[j] == "\n":
                i = j + 1
                continue
        if ch == "\n":
            toks.append(("NEWLINE", None))
            i += 1
            continue
        if ch == "#":
            nl = text.find("\n", i)
            i = n if nl == -1 else nl
            continue

        if ch in ('"', "'"):
            if text[i : i + 3] == ch * 3:
                quote = ch * 3
                start = i
                i += 3
                buf: List[str] = []
                while i < n:
                    if text[i] == "\\" and i + 1 < n:
                        buf.append(text[i : i + 2])
                        i += 2
                        continue
                    if text[i : i + 3] == quote:
                        i += 3
                        end = i
                        val = _unescape_gd_string("".join(buf))
                        span_idx = len(raw_spans)
                        raw_spans.append((start, end, quote, val))
                        toks.append(("STR", span_idx))
                        break
                    buf.append(text[i])
                    i += 1
                else:
                    i = n
                continue

            quote = ch
            start = i
            i += 1
            buf = []
            while i < n:
                cur = text[i]
                if cur == "\\" and i + 1 < n:
                    buf.append(text[i : i + 2])
                    i += 2
                    continue
                if cur == quote:
                    i += 1
                    end = i
                    val = _unescape_gd_string("".join(buf))
                    span_idx = len(raw_spans)
                    raw_spans.append((start, end, quote, val))
                    toks.append(("STR", span_idx))
                    break
                if cur == "\n":
                    i += 1
                    break
                buf.append(cur)
                i += 1
            continue

        two = text[i : i + 2]
        if two in ("==", "!="):
            toks.append(("EQ" if two == "==" else "NEQ", two))
            i += 2
            continue
        if two in ("+=", ":=") or text[i : i + 3] in ("<<=", ">>="):
            step = 3 if text[i : i + 3] in ("<<=", ">>=") else 2
            toks.append(("ASSIGN", text[i : i + step]))
            i += step
            continue
        if two in ("<=", ">=", "&&", "||", "->", "*=", "/=", "%=", "-=", "&=", "|=", "^=", "<<", ">>"):
            toks.append(("OTHER", two))
            i += 2
            continue

        if ch in ("(", ")", "[", "]", "{", "}", ",", ":", ";", "."):
            toks.append((ch, ch))
            i += 1
            continue
        if ch == "=":
            toks.append(("ASSIGN", "="))
            i += 1
            continue
        if ch in ("$", "%", "^", "@", "&"):
            toks.append(("PREFIX_OP", ch))
            i += 1
            continue

        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            ident = text[i:j]
            if ident == "self":
                toks.append(("SELF", ident))
            elif ident == "in":
                toks.append(("IN", ident))
            elif ident == "preload":
                toks.append(("PRELOAD", ident))
            elif ident in ("class_name", "extends", "signal"):
                toks.append(("KW_DECL", ident))
            else:
                toks.append(("ID", ident))
            i = j
            continue

        if ch.isdigit():
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in (".", "_")):
                j += 1
            toks.append(("OTHER", text[i:j]))
            i = j
            continue

        toks.append(("OTHER", ch))
        i += 1

    return toks, raw_spans


def extract_gd_script_strings(text: str) -> List[GdStringSpan]:
    """استخراج النصوص الحرفية من ملف GDScript نصي (.gd) مع تحليل السياق اللغوي بأمان."""
    toks, raw_spans = _tokenize_gd_script_with_spans(text)
    occ = _classify_token_stream(toks)
    spans: List[GdStringSpan] = []
    for idx, (start, end, quote, val) in enumerate(raw_spans):
        safe, hi = occ.get(idx, [(True, False)])[0]
        spans.append(GdStringSpan(idx, start, end, quote, val, safe, hi))
    return spans


def patch_gd_script_text(
    text: str,
    spans: Sequence[GdStringSpan],
    replacements_by_idx: Dict[int, str],
) -> str:
    """ترقيع النصوص الحرفية في ملف .gd بناءً على مواضعها الدقيقة بترتيب عكسي."""
    by_idx = {sp.index: sp for sp in spans}
    edits: List[Tuple[int, int, str]] = []
    for idx, new_val in replacements_by_idx.items():
        sp = by_idx.get(idx)
        if sp is None:
            continue
        edits.append((sp.start, sp.end, _escape_gd_string(new_val, sp.quote)))

    edits.sort(key=lambda item: item[0], reverse=True)
    out = text
    for start, end, replacement in edits:
        out = out[:start] + replacement + out[end:]
    return out


def _split_script_lang_stem(stem_low: str) -> Tuple[str, Optional[str]]:
    for suf in _ALL_LANG_SUFFIXES:
        for sep in ("_", ".", "-"):
            tail = sep + suf
            if stem_low.endswith(tail) and len(stem_low) > len(tail):
                return stem_low[: -len(tail)], suf
    return stem_low, None


def find_sibling_script_paths(
    all_res_paths: Sequence[str],
    target_res_path: str,
) -> Tuple[bool, List[str]]:
    """تحديد ما إذا كان السكربت نسخة لغة غير إنجليزية وإرجاع السكربتات الشقيقة لبقية اللغات."""
    norm_target = target_res_path.replace("\\", "/")
    target_dir = os.path.dirname(norm_target).lower()
    target_base = os.path.basename(norm_target).lower()
    target_stem, target_ext = os.path.splitext(target_base)
    if not target_ext:
        return False, []

    base_group, target_lang = _split_script_lang_stem(target_stem)
    group_members: List[Tuple[str, Optional[str]]] = []

    for rp in all_res_paths:
        norm_rp = rp.replace("\\", "/")
        if os.path.dirname(norm_rp).lower() != target_dir:
            continue
        rp_stem, rp_ext = os.path.splitext(os.path.basename(norm_rp).lower())
        if rp_ext != target_ext:
            continue
        rp_base, rp_lang = _split_script_lang_stem(rp_stem)
        # مطابقة القاعدة المشتركة (إما نفس الاسم بدون لاحقة أو مع لاحقة لغة معروفة)
        if rp_base == base_group or (target_lang is None and rp_base == target_stem):
            group_members.append((rp, rp_lang))

    if len(group_members) < 2:
        return False, []

    # التحقق من وجود شقيق واحد على الأقل بلاحقة لغة فعلية
    has_lang_variant = any(lang is not None for _, lang in group_members)
    if not has_lang_variant:
        return False, []

    if target_lang is not None and target_lang not in _ENGLISH_LANG_SUFFIXES:
        return True, []

    siblings: List[Tuple[int, str]] = []
    for rp, lang in group_members:
        if rp.lower() == target_res_path.lower():
            continue
        if lang is not None and lang not in _ENGLISH_LANG_SUFFIXES:
            prio = _DIVERSE_SIBLING_PRIORITY.get(lang.replace("-", "_"), 50)
            siblings.append((prio, rp))

    siblings.sort(key=lambda item: (item[0], item[1].lower()))
    return False, [rp for _, rp in siblings]


def is_safe_standalone_script_string(
    text: str,
    *,
    allow_single_word: bool = True,
    allow_upper_ui_word: bool = False,
) -> bool:
    """تصفية صارمة لثوابت السكربتات الإنجليزية الأحادية لمنع استخراج أي شروط أو مسارات أو معرّفات برمجية."""
    if not is_translatable_value("script", text):
        return False
    stripped = text.strip()
    if not stripped:
        return False
    if stripped.startswith(".") and not stripped.startswith("..."):
        return False
    if _SLASH_PATH_RE.fullmatch(stripped) or _KEBAB_ID_RE.fullmatch(stripped):
        return False
    if _MUSIC_NOTATION_RE.search(stripped):
        return False
    if not _ANY_BRACED_RE.sub("", stripped).strip():
        return False
    if any(
        tok in _NATIVE_LANGUAGE_NAME_TOKENS
        for tok in _UNICODE_WORD_RE.findall(stripped.lower())
    ):
        return False

    without_tokens = STRIP_TOKENS_RE.sub("", stripped).strip()
    if not without_tokens or not _ALPHA_ANY_RE.search(without_tokens):
        return False
    if _SNAKE_CASE_TOKEN_RE.search(without_tokens):
        return False
    if _CODE_OP_RE.search(stripped):
        return False
    if _DEBUG_LOG_PREFIX_RE.match(without_tokens):
        return False
    m_br_log = _BRACKET_LOG_PREFIX_RE.match(stripped)
    if m_br_log:
        tag_head = m_br_log.group(1).split("=", 1)[0].split(" ", 1)[0].strip().lower()
        if tag_head not in _BBCODE_TAG_NAMES:
            return False
    if _HTTP_HEADER_RE.match(stripped) or _JS_SNIPPET_RE.search(stripped) or _CLI_FLAG_LINE_RE.match(stripped):
        return False
    if text != text.lstrip() and not _SENTENCE_PUNCT_RE.search(without_tokens):
        return False

    words = _ALPHA_WORD_RE.findall(without_tokens)
    if len(words) >= 2:
        return True
    if len(words) == 1:
        if "?" in without_tokens or "!" in without_tokens:
            return True
        if without_tokens[0].isupper() and without_tokens.endswith("."):
            return True
        if (
            without_tokens != stripped
            and " " in stripped
            and not _SNAKE_CASE_TOKEN_RE.search(stripped)
            and len(words[0]) >= 3
            and (words[0][0].isupper() or allow_upper_ui_word)
        ):
            return True
    if allow_single_word and _TITLE_UI_WORD_RE.fullmatch(stripped) and stripped not in _GODOT_BUILTIN_WORDS:
        return True
    if (
        allow_upper_ui_word
        and _UPPER_UI_WORD_RE.fullmatch(stripped)
        and stripped not in _GODOT_BUILTIN_WORDS
        and stripped not in _UPPER_TECH_WORDS
    ):
        return True
    return False


def _passes_sibling_diff_filter(text: str) -> bool:
    if not is_translatable_value("script", text):
        return False
    without_tokens = STRIP_TOKENS_RE.sub("", text.strip()).strip()
    if not without_tokens or not _ALPHA_ANY_RE.search(without_tokens):
        return False
    if _SNAKE_CASE_TOKEN_RE.search(without_tokens):
        return False
    return True


def _decode_gdc_tokens(tokens_bytes: bytes) -> List[Tuple[int, int]]:
    """فك مجرى رموز .gdc مع دعم ترميز البايت الواحد (index==0) وترميز 4 بايتات."""
    decoded: List[Tuple[int, int]] = []
    i = 0
    n = len(tokens_bytes)
    while i < n:
        if tokens_bytes[i] & 0x80:
            if i + 4 > n:
                break
            v = struct.unpack_from("<I", tokens_bytes, i)[0]
            decoded.append((v & 0x7F, v >> 8))
            i += 4
        else:
            decoded.append((tokens_bytes[i], 0))
            i += 1
    return decoded


def _analyze_godot4_gdc_constant_contexts(parsed: GdcParsed) -> Dict[int, List[Tuple[bool, bool]]]:
    """تحليل سياق ثوابت Godot 4 .gdc باستخدام جدول الرموز (u32 token_word, u32 line)."""
    if len(parsed.tokens) < parsed.token_count * 8 or parsed.token_count <= 0:
        return {}
    raw_pairs = struct.unpack_from(f"<{parsed.token_count * 2}I", parsed.tokens, 0)
    abstract_toks: List[Tuple[str, object]] = []
    prev_ln = -1
    for idx in range(parsed.token_count):
        tw = raw_pairs[idx * 2]
        ln = raw_pairs[idx * 2 + 1]
        if prev_ln != -1 and ln != prev_ln:
            abstract_toks.append(("NEWLINE", None))
        prev_ln = ln
        t = tw & 0xFF
        d = tw >> 8
        if t == 0x82:
            ident = parsed.identifiers[d] if d < len(parsed.identifiers) else f"ID#{d}"
            abstract_toks.append(("ID", ident))
        elif t == 0x83:
            if d < len(parsed.constants) and parsed.constants[d].vtype == _GDC_STRING:
                abstract_toks.append(("STR", d))
            else:
                abstract_toks.append(("OTHER", d))
        elif t == 0x88:
            abstract_toks.append(("EQ", None))
        elif t == 0x89:
            abstract_toks.append(("NEQ", None))
        elif 0x9C <= t <= 0xA7:
            abstract_toks.append(("ASSIGN", None))
        elif t in (0xB0, 0xB1):
            abstract_toks.append(("NEWLINE", None))
        elif t in (0xB7, 0xB8):
            abstract_toks.append(("KW_DECL", None))
        elif t == 0xC9:
            abstract_toks.append(("[", None))
        elif t == 0xCA:
            abstract_toks.append(("]", None))
        elif t == 0xCB:
            abstract_toks.append(("{", None))
        elif t == 0xCC:
            abstract_toks.append(("}", None))
        elif t == 0xCD:
            abstract_toks.append(("(", None))
        elif t == 0xCE:
            abstract_toks.append((")", None))
        elif t == 0xCF:
            abstract_toks.append((",", None))
        elif t == 0xD0:
            abstract_toks.append((";", None))
        elif t == 0xD1:
            abstract_toks.append((".", None))
        elif t == 0xD4:
            abstract_toks.append((":", None))
        elif t == 0xD5:
            abstract_toks.append(("PREFIX_OP", "$"))
        else:
            abstract_toks.append(("OTHER", None))
    return _classify_token_stream(abstract_toks)


def analyze_gdc_constant_contexts(parsed: GdcParsed) -> Dict[int, List[Tuple[bool, bool]]]:
    """تحليل سياق كل ثابت نصي في مجرى رموز .gdc لإرجاع [(is_safe, is_ui_display), ...] لكل فهرس ثابت."""
    if parsed.is_godot4:
        return _analyze_godot4_gdc_constant_contexts(parsed)

    raw_toks = _decode_gdc_tokens(parsed.tokens)
    if not raw_toks:
        return {}

    if parsed.version != 13:
        # مسار محافظ لإصدارات البايتكود الأقدم من v13: فحص الرموز الثابتة 1..8 فقط
        occ_legacy: Dict[int, List[Tuple[bool, bool]]] = {}
        n_raw = len(raw_toks)
        for idx, (t, d) in enumerate(raw_toks):
            if t != _GDC_TK_CONSTANT or d >= len(parsed.constants):
                continue
            if parsed.constants[d].vtype != _GDC_STRING:
                continue
            prev_t = raw_toks[idx - 1][0] if idx > 0 else 0
            next_t = raw_toks[idx + 1][0] if idx + 1 < n_raw else 0
            safe = (
                prev_t not in (_GDC_TK_OP_IN, _GDC_TK_OP_EQUAL, _GDC_TK_OP_NOT_EQUAL, _GDC_TK_BUILT_IN_TYPE, _GDC_TK_BUILT_IN_FUNC)
                and next_t not in (_GDC_TK_OP_IN, _GDC_TK_OP_EQUAL, _GDC_TK_OP_NOT_EQUAL)
            )
            occ_legacy.setdefault(d, []).append((safe, False))
        return occ_legacy

    abstract_toks: List[Tuple[str, object]] = []
    for t, d in raw_toks:
        if t == _GDC_TK_IDENTIFIER:
            ident = parsed.identifiers[d] if d < len(parsed.identifiers) else f"ID#{d}"
            abstract_toks.append(("ID", ident))
        elif t == _GDC_TK_CONSTANT:
            if d < len(parsed.constants) and parsed.constants[d].vtype == _GDC_STRING:
                abstract_toks.append(("STR", d))
            else:
                abstract_toks.append(("OTHER", d))
        elif t == _GDC_TK_SELF:
            abstract_toks.append(("SELF", None))
        elif t == _GDC_TK_BUILT_IN_TYPE:
            abstract_toks.append(("BTYPE", d))
        elif t == _GDC_TK_BUILT_IN_FUNC:
            abstract_toks.append(("BFUNC", d))
        elif t == _GDC_TK_OP_IN:
            abstract_toks.append(("IN", None))
        elif t == _GDC_TK_OP_EQUAL:
            abstract_toks.append(("EQ", None))
        elif t == _GDC_TK_OP_NOT_EQUAL:
            abstract_toks.append(("NEQ", None))
        elif t in (_GDC_TK_OP_ASSIGN, _GDC_TK_OP_ASSIGN_ADD):
            abstract_toks.append(("ASSIGN", None))
        elif t == _GDC_TK_PR_PRELOAD:
            abstract_toks.append(("PRELOAD", None))
        elif t in (_GDC_TK_PR_ASSERT, _GDC_TK_PR_YIELD):
            abstract_toks.append(("ID", "assert" if t == _GDC_TK_PR_ASSERT else "yield"))
        elif t == _GDC_TK_BRACKET_OPEN:
            abstract_toks.append(("[", None))
        elif t == _GDC_TK_BRACKET_CLOSE:
            abstract_toks.append(("]", None))
        elif t == _GDC_TK_CURLY_OPEN:
            abstract_toks.append(("{", None))
        elif t == _GDC_TK_CURLY_CLOSE:
            abstract_toks.append(("}", None))
        elif t == _GDC_TK_PAREN_OPEN:
            abstract_toks.append(("(", None))
        elif t == _GDC_TK_PAREN_CLOSE:
            abstract_toks.append((")", None))
        elif t == _GDC_TK_COMMA:
            abstract_toks.append((",", None))
        elif t == _GDC_TK_SEMICOLON:
            abstract_toks.append((";", None))
        elif t == _GDC_TK_PERIOD:
            abstract_toks.append((".", None))
        elif t == _GDC_TK_COLON:
            abstract_toks.append((":", None))
        elif t == _GDC_TK_DOLLAR:
            abstract_toks.append(("PREFIX_OP", "$"))
        elif t == _GDC_TK_NEWLINE:
            abstract_toks.append(("NEWLINE", None))
        elif t == _GDC_TK_EOF:
            break
        else:
            abstract_toks.append(("OTHER", None))

    return _classify_token_stream(abstract_toks)


def extract_translatable_gdc_entries(
    pck_info: PckInfo,
    entry: PckEntry,
    covered_strings: Optional[Set[str]] = None,
    raw_bytes: Optional[bytes] = None,
    all_res_paths: Optional[Sequence[str]] = None,
    pre_read_map: Optional[Dict[str, bytes]] = None,
) -> Tuple[bool, List[Tuple[int, str, str]], bool]:
    """استخراج الثوابت النصية القابلة للترجمة من ملف .gdc مع التحليل السياقي والتفاضلي للغات الشقيقة."""
    all_paths = list(all_res_paths) if all_res_paths is not None else [e.res_path for e in pck_info.entries]
    is_sibling, sibling_paths = find_sibling_script_paths(all_paths, entry.res_path)
    if is_sibling:
        return True, [], False

    raw = raw_bytes if raw_bytes is not None else (
        pre_read_map.get(entry.res_path) if pre_read_map else None
    )
    if raw is None:
        raw = read_pck_entry_bytes(pck_info, entry)
    parsed = parse_gdc_bytecode(raw)
    if parsed is None:
        return False, [], False

    picked_siblings = sibling_paths[:4]
    by_path_lower = pck_info.entries_by_res_lower or {e.res_path.lower(): e for e in pck_info.entries}
    sibling_sets: List[Set[str]] = []
    for sp in picked_siblings:
        se = by_path_lower.get(sp.lower())
        if se is None or se.encrypted:
            continue
        sib_raw = pre_read_map.get(se.res_path) if pre_read_map else None
        if sib_raw is None:
            sib_raw = read_pck_entry_bytes(pck_info, se)
        s_parsed = parse_gdc_bytecode(sib_raw)
        if s_parsed is not None:
            sibling_sets.append(
                {c.value for c in s_parsed.constants if c.vtype == _GDC_STRING and isinstance(c.value, str)}
            )

    used_diff = bool(sibling_sets)
    if not used_diff and _is_telemetry_script_path(entry.res_path):
        return False, [], False

    protect_threshold = min(2, len(sibling_sets)) if used_diff else 0
    covered_low = {s.strip().lower() for s in covered_strings} if covered_strings else set()
    const_contexts = analyze_gdc_constant_contexts(parsed)

    results: List[Tuple[int, str, str]] = []
    for const in parsed.constants:
        if const.vtype != _GDC_STRING or not isinstance(const.value, str):
            continue
        val = const.value
        occ = const_contexts.get(const.index)
        if occ and not all(s for s, _ in occ):
            continue

        if used_diff:
            in_sibs = sum(1 for ss in sibling_sets if val in ss)
            if in_sibs >= protect_threshold:
                continue
            if not _passes_sibling_diff_filter(val):
                continue
        else:
            if covered_low and val.strip().lower() in covered_low:
                continue
            if occ:
                any_ui = any(u for _, u in occ)
                if not is_safe_standalone_script_string(
                    val,
                    allow_single_word=any_ui,
                    allow_upper_ui_word=any_ui,
                ):
                    continue
            elif not is_safe_standalone_script_string(val):
                continue
        results.append((const.index, f"const_{const.index}", val))

    return False, results, used_diff


def extract_translatable_gd_entries(
    pck_info: Optional[PckInfo],
    entry_or_res_path: object,
    raw_text: Optional[str] = None,
    all_res_paths: Optional[Sequence[str]] = None,
    covered_strings: Optional[Set[str]] = None,
    pre_read_map: Optional[Dict[str, bytes]] = None,
) -> Tuple[bool, List[Tuple[int, str, str]], bool, List[GdStringSpan]]:
    """استخراج النصوص الآمنة للترجمة من ملف .gd (سواء من حزمة .pck أو من القرص)."""
    if isinstance(entry_or_res_path, PckEntry):
        res_path = entry_or_res_path.res_path
        if raw_text is None and pck_info is not None:
            raw_b = pre_read_map.get(res_path) if pre_read_map else None
            if raw_b is None:
                raw_b = read_pck_entry_bytes(pck_info, entry_or_res_path)
            raw_text = raw_b.decode("utf-8-sig", errors="replace")
    else:
        res_path = str(entry_or_res_path)

    if raw_text is None:
        return False, [], False, []

    paths_list = list(all_res_paths) if all_res_paths is not None else (
        [e.res_path for e in pck_info.entries] if pck_info is not None else [res_path]
    )
    is_sibling, sibling_paths = find_sibling_script_paths(paths_list, res_path)
    if is_sibling:
        return True, [], False, []

    spans = extract_gd_script_strings(raw_text)
    sibling_sets: List[Set[str]] = []
    if pck_info is not None and sibling_paths:
        by_path_lower = pck_info.entries_by_res_lower or {e.res_path.lower(): e for e in pck_info.entries}
        for sp in sibling_paths[:4]:
            se = by_path_lower.get(sp.lower())
            if se is None or se.encrypted:
                continue
            sib_b = pre_read_map.get(se.res_path) if pre_read_map else None
            if sib_b is None:
                sib_b = read_pck_entry_bytes(pck_info, se)
            stxt = sib_b.decode("utf-8-sig", errors="replace")
            sibling_sets.append({s.value for s in extract_gd_script_strings(stxt)})

    used_diff = bool(sibling_sets)
    if not used_diff and _is_telemetry_script_path(res_path):
        return False, [], False, spans

    protect_threshold = min(2, len(sibling_sets)) if used_diff else 0
    covered_low = {s.strip().lower() for s in covered_strings} if covered_strings else set()

    results: List[Tuple[int, str, str]] = []
    for sp in spans:
        if not sp.context_safe:
            continue
        val = sp.value
        if used_diff:
            in_sibs = sum(1 for ss in sibling_sets if val in ss)
            if in_sibs >= protect_threshold:
                continue
            if not _passes_sibling_diff_filter(val):
                continue
        else:
            if covered_low and val.strip().lower() in covered_low:
                continue
            if not is_safe_standalone_script_string(
                val,
                allow_single_word=sp.high_priority,
                allow_upper_ui_word=sp.high_priority,
            ):
                continue
        results.append((sp.index, f"gd_{sp.index}", val))

    return False, results, used_diff, spans
