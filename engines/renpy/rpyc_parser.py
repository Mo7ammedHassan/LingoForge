# -*- coding: utf-8 -*-
"""محلل آمن بلغة Python خالصة لملفات Ren'Py المترجمة الثنائية (.rpyc / .rpymc) بدون تنفيذ أي كود."""

import ast
from collections import OrderedDict, defaultdict
from dataclasses import dataclass
import io
import pickle
import re
import struct
from typing import Any, Dict, List, Optional, Set, Tuple, Type
import zlib


@dataclass
class RenPyTextEntry:
    """عنصر نصي مستخرج من سكربت Ren'Py (.rpy أو .rpyc)."""

    kind: str
    text: str
    source_file: str
    line_no: int = 0
    identifier: Optional[str] = None
    alternate: Optional[str] = None
    speaker: Optional[str] = None
    language: Optional[str] = None
    old_key: Optional[str] = None


class _InertPyExpr(str):
    """بديل آمن لصنف renpy.ast.PyExpr يمثّل تعبير بايثون نصياً دون تقييمه."""

    def __new__(cls, value: Any = "", *args: Any, **kwargs: Any):
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        elif value is None:
            value = ""
        else:
            value = str(value)
        return super().__new__(cls, value)

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, tuple) and len(state) == 2:
            d, s = state
            if isinstance(d, dict):
                self.__dict__.update(d)
            if isinstance(s, dict):
                self.__dict__.update(s)
        elif isinstance(state, dict):
            self.__dict__.update(state)


class _InertRevertableList(list):
    """بديل آمن لصنف renpy.revertable.RevertableList."""

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, dict):
            self.__dict__.update(state)


class _InertRevertableDict(dict):
    """بديل آمن لصنف renpy.revertable.RevertableDict."""

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, dict):
            self.__dict__.update(state)


class _InertRevertableSet(set):
    """بديل آمن لصنف renpy.revertable.RevertableSet."""

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, dict):
            self.__dict__.update(state)


class _InertAstObject:
    """كائن خامل آمن يمثّل أي عقدة AST من وحدات renpy.* دون تنفيذ سلوكها."""

    _ast_module: str = ""
    _ast_class: str = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if args:
            self._init_args = args
        if kwargs:
            self.__dict__.update(kwargs)

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, dict):
            self.__dict__.update(state)
        elif isinstance(state, tuple):
            if len(state) == 2 and (isinstance(state[0], dict) or state[0] is None):
                if isinstance(state[0], dict):
                    self.__dict__.update(state[0])
                if isinstance(state[1], dict):
                    self.__dict__.update(state[1])
            else:
                self._raw_state = state


_INERT_CLASS_CACHE: Dict[Tuple[str, str], Type[_InertAstObject]] = {}


def _get_inert_ast_class(module: str, name: str) -> Type[_InertAstObject]:
    key = (module, name)
    cached = _INERT_CLASS_CACHE.get(key)
    if cached is not None:
        return cached
    cls = type(
        f"Inert_{name}",
        (_InertAstObject,),
        {"_ast_module": module, "_ast_class": name},
    )
    _INERT_CLASS_CACHE[key] = cls
    return cls


_MAX_PICKLE_BYTES_ALLOC = 16 * 1024 * 1024


class _SecurityUnpicklingError(pickle.UnpicklingError):
    """استثناء أمني عند اكتشاف كائن أو وحدة محظورة داخل .rpyc."""


def _safe_rpyc_bytes(*args: Any) -> bytes:
    if len(args) == 1 and isinstance(args[0], int):
        if args[0] < 0 or args[0] > _MAX_PICKLE_BYTES_ALLOC:
            raise _SecurityUnpicklingError(f"تخصيص bytes مرفوض داخل .rpyc: {args[0]}")
    return bytes(*args)


def _safe_rpyc_bytearray(*args: Any) -> bytearray:
    if len(args) == 1 and isinstance(args[0], int):
        if args[0] < 0 or args[0] > _MAX_PICKLE_BYTES_ALLOC:
            raise _SecurityUnpicklingError(f"تخصيص bytearray مرفوض داخل .rpyc: {args[0]}")
    return bytearray(*args)


def _safe_reconstructor(cls: type, base: type, state: Any = None):
    allowed_bases = (object, str, list, dict, set, tuple, _InertAstObject, _InertPyExpr)
    if not (isinstance(cls, type) and (issubclass(cls, (_InertAstObject, _InertPyExpr, _InertRevertableList, _InertRevertableDict, _InertRevertableSet)))):
        raise _SecurityUnpicklingError(f"فئة غير مسموحة في _reconstructor: {cls}")
    if base not in allowed_bases and not issubclass(base, (_InertAstObject, _InertPyExpr, _InertRevertableList, _InertRevertableDict, _InertRevertableSet)):
        raise _SecurityUnpicklingError(f"فئة أساس غير مسموحة في _reconstructor: {base}")
    if base is object:
        obj = object.__new__(cls)
    else:
        obj = base.__new__(cls, state)
        if base.__init__ is not object.__init__ and state is not None and not isinstance(obj, str):
            try:
                base.__init__(obj, state)
            except Exception:
                pass
    return obj


class _InertAstUnpickler(pickle.Unpickler):
    """مفكك AST خامل لملفات .rpyc يحظر استيراد أي وحدة تنفيذية مثل os أو subprocess."""

    def find_class(self, module: str, name: str):
        if (module, name) in (("copy_reg", "_reconstructor"), ("copyreg", "_reconstructor")):
            return _safe_reconstructor
        if (module, name) in (("_codecs", "encode"), ("codecs", "encode")):
            import codecs

            return codecs.encode
        if (module, name) in (("collections", "OrderedDict"),):
            return OrderedDict
        if (module, name) in (("collections", "defaultdict"),):
            return defaultdict

        if module in ("builtins", "__builtin__"):
            safe_builtins = {
                "set": set,
                "frozenset": frozenset,
                "slice": slice,
                "bytearray": _safe_rpyc_bytearray,
                "bytes": _safe_rpyc_bytes,
                "complex": complex,
                "object": object,
                "str": str,
                "unicode": str,
                "int": int,
                "long": int,
                "float": float,
                "bool": bool,
                "list": list,
                "dict": dict,
                "tuple": tuple,
            }
            if name in safe_builtins:
                return safe_builtins[name]
            raise _SecurityUnpicklingError(f"Builtin غير مسموح به في .rpyc: {module}.{name}")

        if (module, name) == ("renpy.ast", "PyExpr") or (module, name) == ("renpy.astsupport", "PyExpr"):
            return _InertPyExpr
        if module in ("renpy.revertable", "renpy.python", "renpy.rollback"):
            if name == "RevertableList":
                return _InertRevertableList
            if name == "RevertableDict":
                return _InertRevertableDict
            if name == "RevertableSet":
                return _InertRevertableSet

        if module == "renpy" or module.startswith("renpy.") or module == "store" or module.startswith("store."):
            return _get_inert_ast_class(module, name)

        raise _SecurityUnpicklingError(f"Global غير مسموح به في .rpyc: {module}.{name}")


def extract_rpyc_slots(data: bytes) -> Dict[int, bytes]:
    """استخراج شرائح البيانات (Slots) من ملف .rpyc / .rpymc."""
    if not data:
        return {}
    if data.startswith(b"RENPY RPC2"):
        slots: Dict[int, bytes] = {}
        pos = 10
        data_len = len(data)
        while pos + 12 <= data_len:
            slot_id, start, length = struct.unpack_from("<III", data, pos)
            pos += 12
            if slot_id == 0 and start == 0 and length == 0:
                break
            if slot_id != 0 and start >= 0 and length > 0 and start + length <= data_len:
                slots[slot_id] = data[start : start + length]
        return slots
    return {1: data}


def _normalize_renpy_p_string(text: str) -> str:
    """تطبيع دالة _p() في Ren'Py: دمج الأسطر داخل الفقرة وحفظ فواصل الفقرات (سطرين)."""
    lines = [ln.strip() for ln in text.splitlines()]
    paragraphs: List[str] = []
    cur: List[str] = []
    for ln in lines:
        if not ln:
            if cur:
                paragraphs.append(" ".join(cur))
                cur = []
        else:
            cur.append(ln)
    if cur:
        paragraphs.append(" ".join(cur))
    return "\n\n".join(paragraphs)


def _ast_const_str(node: Optional[ast.AST]) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_func_name(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _call_func_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _replace_ne_outside_strings(line: str) -> str:
    """استبدال معامل <> في بايثون 2 بـ != خارج السلاسل النصية."""
    if "<>" not in line:
        return line
    out: List[str] = []
    in_q: Optional[str] = None
    escaped = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if escaped:
            out.append(ch)
            escaped = False
            i += 1
            continue
        if in_q is not None:
            out.append(ch)
            if ch == "\\":
                escaped = True
            elif line.startswith(in_q, i):
                qlen = len(in_q)
                if qlen > 1:
                    out.append(line[i + 1 : i + qlen])
                in_q = None
                i += qlen
                continue
            i += 1
            continue
        if line.startswith('"""', i) or line.startswith("'''", i):
            in_q = line[i : i + 3]
            out.append(in_q)
            i += 3
            continue
        if ch in ('"', "'"):
            in_q = ch
            out.append(ch)
            i += 1
            continue
        if ch == "#":
            out.append(line[i:])
            break
        if line.startswith("<>", i):
            out.append("!=")
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_python_ast_lenient(code: str) -> Optional[ast.AST]:
    cleaned = (code or "").strip()
    if not cleaned:
        return None
    try:
        return ast.parse(cleaned)
    except SyntaxError:
        # دعم صياغات بايثون 2 القديمة في Ren'Py 6.99 / 7.x (print / except E, e / <>)
        fixed_lines = []
        for ln in cleaned.splitlines():
            stripped = ln.lstrip()
            indent = ln[: len(ln) - len(stripped)]
            if re.match(r"^print\b(?!\s*\()", stripped):
                fixed_lines.append(f"{indent}pass")
                continue
            ln2 = _replace_ne_outside_strings(ln)
            ln2 = re.sub(
                r"^(\s*except\s+.+?),\s*([A-Za-z_][A-Za-z0-9_]*)\s*:",
                r"\1 as \2:",
                ln2,
            )
            fixed_lines.append(ln2)
        try:
            return ast.parse("\n".join(fixed_lines))
        except SyntaxError:
            return None


_PY_REGEX_CALL_RE = re.compile(
    r"""(?<![A-Za-z0-9_.])(_|__|renpy\.translate_string|_p|Character|ADVCharacter|NVLCharacter|DynamicCharacter|renpy\.Character|Notify|Confirm|Tooltip|renpy\.notify|renpy\.input|renpy\.say)\s*\(\s*(?:[^,)"']+\s*,\s*)?([uUrR]?(?:'''[\s\S]*?'''|\"\"\"[\s\S]*?\"\"\"|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"))"""
)
_PY_REGEX_ASSIGN_RE = re.compile(
    r"""\b(config\.name|gui\.about|build\.name|config\.window_title)\s*=\s*([uUrR]?(?:'''[\s\S]*?'''|\"\"\"[\s\S]*?\"\"\"|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"))"""
)


def _extract_python_code_texts_regex(
    code: str,
    source_file: str,
    line_no: int = 0,
    language: Optional[str] = None,
) -> List[RenPyTextEntry]:
    """استخراج احتياطي آمن عندما يتعذر تحليل كود بايثون 2 بشجرة AST."""
    entries: List[RenPyTextEntry] = []
    for m in _PY_REGEX_CALL_RE.finditer(code or ""):
        fname, raw_lit = m.group(1), m.group(2)
        lit = try_eval_python_string_literal(raw_lit)
        if not lit:
            continue
        rel_line = line_no + code[: m.start()].count("\n") + 1
        if fname in ("_", "__", "renpy.translate_string", "_p"):
            val = _normalize_renpy_p_string(lit) if fname == "_p" else lit
            if val:
                entries.append(
                    RenPyTextEntry(
                        kind="translatable_call",
                        text=val,
                        source_file=source_file,
                        line_no=rel_line,
                        language=language,
                    )
                )
        elif fname in ("Character", "ADVCharacter", "NVLCharacter", "DynamicCharacter", "renpy.Character"):
            entries.append(
                RenPyTextEntry(
                    kind="character_name",
                    text=lit,
                    source_file=source_file,
                    line_no=rel_line,
                    language=language,
                )
            )
        elif fname in ("Notify", "Confirm", "Tooltip", "renpy.notify", "renpy.input"):
            entries.append(
                RenPyTextEntry(
                    kind="screen_text",
                    text=lit,
                    source_file=source_file,
                    line_no=rel_line,
                    language=language,
                )
            )
        elif fname == "renpy.say":
            entries.append(
                RenPyTextEntry(
                    kind="say",
                    text=lit,
                    source_file=source_file,
                    line_no=rel_line,
                    language=language,
                )
            )

    for m in _PY_REGEX_ASSIGN_RE.finditer(code or ""):
        lit = try_eval_python_string_literal(m.group(2))
        if lit:
            rel_line = line_no + code[: m.start()].count("\n") + 1
            entries.append(
                RenPyTextEntry(
                    kind="config_text",
                    text=lit,
                    source_file=source_file,
                    line_no=rel_line,
                    language=language,
                )
            )
    return entries


_PY_TEXT_DICT_KEYS = frozenset({
    "title", "name", "display_name", "label", "text", "caption", "desc",
    "description", "dialogue", "dialog", "line", "lines", "message", "msg",
    "messages", "prompt", "hint", "tip", "tooltip", "bio", "about", "summary",
    "story", "lore", "note", "notes", "content", "body", "subject", "header",
    "footer", "quest", "objective", "objectives", "goal", "task", "mission",
    "choice", "choices", "option", "options", "reply", "replies", "response",
    "answer", "question", "status", "location", "place", "room", "greeting",
    "farewell", "quote", "entry", "journal", "diary", "clue", "evidence",
    "info", "detail", "details", "effect", "subtitle", "heading", "button",
    "confirm", "warning", "error", "notification", "notify", "achievement",
    "rank", "role", "job", "occupation", "personality", "hobby", "mood",
    "sender",
})

_PY_TECH_DICT_KEYS = frozenset({
    "id", "key", "code", "type", "class", "cls", "image", "img", "icon",
    "sprite", "bg", "background", "avatar", "portrait", "sound", "sfx",
    "music", "bgm", "voice", "audio", "movie", "video", "font", "color",
    "colour", "style", "screen", "jump", "call", "target", "action", "flag",
    "var", "path", "file", "filename", "url", "uri", "tag", "tags", "cond",
    "condition", "expr", "script", "align", "pos", "size", "width", "height",
    "x", "y", "z", "zoom", "alpha", "rotate", "transition", "at", "channel",
    "layer", "transform", "shader", "language", "locale", "version", "uuid",
    "guid", "hash", "eval", "label_name", "next_label",
})

_PY_IGNORED_CALLS = frozenset({
    "Transform", "Solid", "Image", "Frame", "Style", "At", "AlphaMask",
    "Composite", "LiveComposite", "Animation", "Movie", "AudioData",
    "FontGroup", "Jump", "Call", "Show", "Hide", "Play", "Stop", "Queue",
    "SetVariable", "ToggleVariable", "SetField", "SetDict",
    "SetScreenVariable", "FileSave", "FileLoad", "FileDelete", "OpenURL",
    "Function", "Language", "Preference", "StylePreference",
    "renpy.music.play", "renpy.sound.play", "renpy.show", "renpy.hide",
    "renpy.jump", "renpy.call", "renpy.scene", "renpy.with_statement",
    "renpy.pause",
})

_PY_ASSIGN_TEXT_SUFFIXES = (
    "_title", "_text", "_desc", "_description", "_message", "_msg", "_prompt",
    "_caption", "_tooltip", "_hint", "_dialogue", "_story", "_bio",
    "_objective", "_summary", "_notification",
)
_PY_ASSIGN_TEXT_EXACT_NAMES = frozenset({
    "title", "text", "desc", "description", "message", "msg", "prompt",
    "caption", "tooltip", "hint", "dialogue", "story", "bio",
    "objective", "summary", "notification",
})
_PY_ASSIGN_LIST_NAMES = frozenset({
    "tips", "hints", "quotes", "messages", "objectives", "notifications",
    "loading_tips", "splash_texts", "credits_lines", "lore_entries",
})
_PY_ASSIGN_TECH_SUFFIXES = (
    "_font", "_size", "_color", "_colour", "_style", "_path", "_file",
    "_image", "_icon", "_screen", "_id", "_key", "_var", "_tag", "_sound",
    "_music", "_sfx", "_bgm", "_voice", "_audio", "_channel", "_layer",
)

_PY_AMBIGUOUS_DATA_KEYS = frozenset({
    "name", "label", "status", "info", "entry", "role", "mood", "rank",
    "location", "place", "room", "button", "sender", "job",
})
_PY_ASSET_OR_PATH_RE = re.compile(
    r"^(?:gui|images|audio|music|sfx|voice|fonts|tl|renpy|screens|cache)/|"
    r"\.(?:png|jpe?g|webp|gif|bmp|svg|ico|ogg|mp3|wav|flac|opus|webm|mp4|ttf|otf|rpy[mc]?|rpa|json|xml|csv|txt|shader|glsl)$",
    re.IGNORECASE,
)
_PY_SNAKE_OR_CAMEL_RE = re.compile(
    r"^(?:[a-z0-9]+_[a-z0-9_]+|[A-Z0-9]+_[A-Z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*|[a-z0-9_.-]+)$"
)
_PY_TITLE_RE = re.compile(r"[A-Z][a-z]")
_PY_PLACEHOLDER_STRIP_RE = re.compile(r"\{[^{}\n]*\}|%[-+#0 ]*[0-9]*(?:\.[0-9]+)?[sdifuxXoOgGc%]")


def _is_clean_py_data_string(
    key_hint: str,
    val: str,
    is_template: bool = False,
) -> bool:
    if not isinstance(val, str):
        return False
    stripped = val.strip()
    if not stripped or len(stripped) < 2 or len(stripped) > 1500:
        return False
    if _PY_ASSET_OR_PATH_RE.search(stripped):
        return False
    if stripped.startswith(("#", "http://", "https://", "mailto:", "res://", "user://")):
        return False
    plain = _PY_PLACEHOLDER_STRIP_RE.sub(" ", stripped)
    alpha_runs = re.findall(r"[A-Za-z]{2,}|[AIai]", plain)
    if not alpha_runs:
        return False
    if is_template:
        # تجنب قوالب المسارات أو المعرّفات مثل "{0}_{1}" أو "item_{0}"
        if "/" in stripped or "\\" in stripped:
            return False
        if len(alpha_runs) == 1 and " " not in plain.strip():
            return False
        return True
    if " " not in stripped:
        if _PY_SNAKE_OR_CAMEL_RE.fullmatch(stripped):
            return False
        kl = (key_hint or "").strip().lower()
        if kl in _PY_AMBIGUOUS_DATA_KEYS and not _PY_TITLE_RE.search(stripped):
            return False
    return True


def _reconstruct_fstring_template(node: ast.JoinedStr) -> Optional[str]:
    """تحويل ast.JoinedStr (f-string) إلى قالب آمن بصيغة {0}, {1} إذا احتوى نصاً بشرياً حقيقياً."""
    parts: List[str] = []
    static_chars = 0
    holes = 0
    for val in node.values:
        if isinstance(val, ast.Constant) and isinstance(val.value, str):
            s = val.value
            parts.append(s.replace("{", "{{").replace("}", "}}"))
            static_chars += sum(1 for ch in s if ch.isalpha())
        elif isinstance(val, ast.FormattedValue):
            if holes >= 4:
                return None
            parts.append(f"{{{holes}}}")
            holes += 1
        else:
            return None
    if holes == 0 or static_chars < 2:
        return None
    tmpl = "".join(parts)
    if not _is_clean_py_data_string("", tmpl, is_template=True):
        return None
    return tmpl


def _reconstruct_binop_percent_template(node: ast.BinOp) -> Optional[str]:
    """استخراج قالب من تعبير `"text %s" % val` إذا كان النص بشرياً."""
    if not isinstance(node.op, ast.Mod):
        return None
    left = _ast_const_str(node.left)
    if not left or "%" not in left:
        return None
    if not _is_clean_py_data_string("", left, is_template=True):
        return None
    return left


def _extract_format_call_template(node: ast.Call) -> Optional[Tuple[str, bool]]:
    """استخراج نص `.format(...)` وتحديد هل يحتوي على فجوات قالب."""
    if (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == "format"
    ):
        base = _ast_const_str(node.func.value)
        if not base:
            return None
        has_holes = "{" in base and "}" in base
        if has_holes and not _is_clean_py_data_string("", base, is_template=True):
            return None
        return base, has_holes
    return None


def _extract_string_or_template(node: Optional[ast.AST]) -> Optional[Tuple[str, bool]]:
    """إرجاع (النص, is_template) من سلسلة ثابتة أو f-string أو .format() أو %."""
    if node is None:
        return None
    lit = _ast_const_str(node)
    if lit is not None:
        return lit, False
    if isinstance(node, ast.JoinedStr):
        tmpl = _reconstruct_fstring_template(node)
        if tmpl is not None:
            return tmpl, True
        return None
    if isinstance(node, ast.BinOp):
        tmpl = _reconstruct_binop_percent_template(node)
        if tmpl is not None:
            return tmpl, True
        return None
    if isinstance(node, ast.Call):
        fmt = _extract_format_call_template(node)
        if fmt is not None:
            return fmt
    return None


def extract_python_code_texts(
    code: str,
    source_file: str,
    line_no: int = 0,
    language: Optional[str] = None,
) -> List[RenPyTextEntry]:
    """استخراج النصوص القابلة للترجمة (الدوال، القواميس، القوائم، الكلاسات، والقوالب) من كود بايثون بأمان."""
    entries: List[RenPyTextEntry] = []
    tree = _parse_python_ast_lenient(code)
    if tree is None:
        return _extract_python_code_texts_regex(code, source_file, line_no, language=language)

    # تتبع العقد المعالجة لتجنب تكرار الاستخراج عبر الدوال والحاويات المتداخلة
    handled_node_ids: Set[int] = set()

    def _mark_tree_handled(n: Optional[ast.AST]) -> None:
        if n is None:
            return
        for sub in ast.walk(n):
            handled_node_ids.add(id(sub))

    def _emit_str_or_tmpl(
        node: Optional[ast.AST],
        plain_kind: str,
        key_hint: str = "",
        require_clean: bool = False,
        normalize_p: bool = False,
    ) -> bool:
        res = _extract_string_or_template(node)
        if res is None:
            return False
        txt, is_tmpl = res
        if normalize_p and not is_tmpl:
            txt = _normalize_renpy_p_string(txt)
        if not txt:
            return False
        if require_clean and not _is_clean_py_data_string(key_hint, txt, is_template=is_tmpl):
            return False
        entries.append(
            RenPyTextEntry(
                kind="python_template" if is_tmpl else plain_kind,
                text=txt,
                source_file=source_file,
                line_no=line_no + getattr(node, "lineno", 0),
                language=language,
            )
        )
        _mark_tree_handled(node)
        return True

    for node in ast.walk(tree):
        if id(node) in handled_node_ids:
            continue

        if isinstance(node, ast.Call):
            fname = _call_func_name(node.func)
            base_name = fname.split(".")[-1] if fname else ""

            if fname in ("_", "__", "_p", "renpy.translate_string") or base_name in ("_", "__", "_p"):
                if node.args:
                    _emit_str_or_tmpl(
                        node.args[0],
                        "translatable_call",
                        normalize_p=(base_name == "_p"),
                    )
                handled_node_ids.add(id(node))

            elif fname in ("Character", "ADVCharacter", "NVLCharacter", "DynamicCharacter", "renpy.Character"):
                name_node: Optional[ast.expr] = node.args[0] if node.args else None
                if name_node is None:
                    for kw in node.keywords:
                        if kw.arg == "name":
                            name_node = kw.value
                            break
                if name_node is not None and id(name_node) not in handled_node_ids:
                    _emit_str_or_tmpl(name_node, "character_name")

            elif fname in (
                "Notify", "Confirm", "Tooltip",
                "renpy.notify", "renpy.display_notify", "renpy.confirm",
                "renpy.input", "ui.text", "ui.textbutton", "Text",
            ):
                msg_node = node.args[0] if node.args else None
                if msg_node is not None and id(msg_node) not in handled_node_ids:
                    _emit_str_or_tmpl(msg_node, "screen_text")

            elif fname in ("renpy.call_screen", "renpy.show_screen"):
                # المعامل الأول هو اسم الشاشة التقني، نفحص فقط الوسائط المسماة النصية
                for kw in node.keywords:
                    if not kw.arg or id(kw.value) in handled_node_ids:
                        continue
                    k_low = kw.arg.lower()
                    if k_low in _PY_TEXT_DICT_KEYS and k_low not in _PY_TECH_DICT_KEYS:
                        _emit_str_or_tmpl(kw.value, "screen_text", key_hint=k_low, require_clean=True)

            elif fname == "renpy.say" and len(node.args) >= 2:
                what_node = node.args[1]
                if id(what_node) not in handled_node_ids:
                    _emit_str_or_tmpl(what_node, "say")

            elif fname in ("narrator", "nvl_narrator") and node.args:
                if id(node.args[0]) not in handled_node_ids:
                    _emit_str_or_tmpl(node.args[0], "say")

            elif fname not in _PY_IGNORED_CALLS and node.keywords:
                for kw in node.keywords:
                    if not kw.arg or id(kw.value) in handled_node_ids:
                        continue
                    k_low = kw.arg.lower()
                    if k_low in _PY_TEXT_DICT_KEYS and k_low not in _PY_TECH_DICT_KEYS:
                        if isinstance(kw.value, (ast.List, ast.Tuple)):
                            for el in kw.value.elts:
                                if id(el) not in handled_node_ids:
                                    _emit_str_or_tmpl(el, "python_data", key_hint=k_low, require_clean=True)
                        else:
                            _emit_str_or_tmpl(kw.value, "python_data", key_hint=k_low, require_clean=True)

        elif isinstance(node, ast.Dict):
            for k_node, v_node in zip(node.keys, node.values):
                if k_node is None or id(v_node) in handled_node_ids:
                    continue
                k_str = _ast_const_str(k_node)
                if not k_str:
                    continue
                k_low = k_str.strip().lower()
                if k_low not in _PY_TEXT_DICT_KEYS or k_low in _PY_TECH_DICT_KEYS:
                    continue
                if isinstance(v_node, (ast.List, ast.Tuple)):
                    for el in v_node.elts:
                        if id(el) not in handled_node_ids:
                            _emit_str_or_tmpl(el, "python_data", key_hint=k_low, require_clean=True)
                else:
                    _emit_str_or_tmpl(v_node, "python_data", key_hint=k_low, require_clean=True)

        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                tname = _call_func_name(tgt)
                if not tname:
                    continue
                if tname in ("config.name", "gui.about", "build.name", "config.window_title"):
                    _emit_str_or_tmpl(node.value, "config_text")
                    break
                leaf = tname.split(".")[-1].lower()
                if leaf.endswith(_PY_ASSIGN_TECH_SUFFIXES):
                    continue
                is_text_var = (
                    leaf.endswith(_PY_ASSIGN_TEXT_SUFFIXES)
                    or leaf in _PY_ASSIGN_TEXT_EXACT_NAMES
                )
                is_list_var = leaf in _PY_ASSIGN_LIST_NAMES or is_text_var
                if is_text_var and id(node.value) not in handled_node_ids:
                    if _emit_str_or_tmpl(node.value, "python_data", key_hint=leaf, require_clean=True):
                        break
                if is_list_var and isinstance(node.value, (ast.List, ast.Tuple)):
                    for el in node.value.elts:
                        if id(el) in handled_node_ids:
                            continue
                        res_el = _extract_string_or_template(el)
                        if res_el is None:
                            continue
                        txt_el, is_tmpl_el = res_el
                        # للقوائم المسندة لمتغيرات: نشترط جملة متعددة الكلمات لتجنب المعرفات
                        plain_el = _PY_PLACEHOLDER_STRIP_RE.sub(" ", txt_el)
                        words_el = re.findall(r"[A-Za-z]{2,}|[AIai]", plain_el)
                        if " " in txt_el.strip() and len(words_el) >= 2 and _is_clean_py_data_string(
                            leaf, txt_el, is_template=is_tmpl_el
                        ):
                            _emit_str_or_tmpl(el, "python_data", key_hint=leaf, require_clean=True)
                    break

    return entries


def try_eval_python_string_literal(expr: str) -> Optional[str]:
    """محاولة استخراج سلسلة نصية صرفة من تعبير بايثون بدون تنفيذ أي كود."""
    cleaned = (expr or "").strip()
    if not cleaned:
        return None
    try:
        val = ast.literal_eval(cleaned)
        if isinstance(val, str):
            return val
    except Exception:
        pass
    return None


def _unquote_speaker_expr(who: Any) -> Optional[str]:
    if not isinstance(who, str):
        return None
    s = who.strip()
    if len(s) >= 2 and s[0] in ('"', "'") and s[-1] == s[0]:
        return try_eval_python_string_literal(s)
    return None


_SCREEN_INVOKE_RE = re.compile(r"^(?:show|call)\s+screen\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_SCREEN_TEXT_KW_NAMES = frozenset(
    ("message", "prompt", "title", "caption", "tooltip", "text", "label", "alt", "who", "what", "msg", "description")
)


def extract_screen_invocation_texts(
    stmt: str,
    source_file: str,
    line_no: int = 0,
    language: Optional[str] = None,
) -> List[RenPyTextEntry]:
    """استخراج النصوص من استدعاءات show screen / call screen مثل phone_message(\"Name\", \"Text\")."""
    s = (stmt or "").strip()
    m = _SCREEN_INVOKE_RE.match(s)
    if not m:
        return []
    open_idx = m.end() - 1
    depth = 0
    in_q: Optional[str] = None
    escaped = False
    end_idx = -1
    for i in range(open_idx, len(s)):
        ch = s[i]
        if escaped:
            escaped = False
            continue
        if in_q is not None:
            if ch == "\\":
                escaped = True
            elif ch == in_q:
                in_q = None
            continue
        if ch in ('"', "'"):
            in_q = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                end_idx = i + 1
                break
    if end_idx <= open_idx:
        return []
    call_expr = f"_screen_call{s[open_idx:end_idx]}"
    tree = _parse_python_ast_lenient(call_expr)
    if tree is None:
        return extract_python_code_texts(s[open_idx:end_idx], source_file, line_no, language=language)

    entries: List[RenPyTextEntry] = []
    wrapped_ids: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_func_name(node.func) in ("_", "__", "_p", "renpy.translate_string"):
            wrapped_ids.add(id(node))

    call_node = None
    if getattr(tree, "body", None) and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Call):
        call_node = tree.body[0].value
    if call_node is None:
        return entries

    for arg in call_node.args:
        if id(arg) in wrapped_ids:
            continue
        val = _ast_const_str(arg)
        if val and (" " in val or (val[0].isupper() and "_" not in val and "/" not in val and "." not in val)):
            entries.append(
                RenPyTextEntry(
                    kind="screen_text",
                    text=val,
                    source_file=source_file,
                    line_no=line_no,
                    language=language,
                )
            )
    for kw in call_node.keywords:
        if kw.arg in _SCREEN_TEXT_KW_NAMES and id(kw.value) not in wrapped_ids:
            val = _ast_const_str(kw.value)
            if val:
                entries.append(
                    RenPyTextEntry(
                        kind="screen_text",
                        text=val,
                        source_file=source_file,
                        line_no=line_no,
                        language=language,
                    )
                )
    entries.extend(extract_python_code_texts(s[open_idx:end_idx], source_file, line_no, language=language))
    return entries


def _get_code_source(code_obj: Any) -> str:
    if code_obj is None:
        return ""
    if isinstance(code_obj, bytes):
        return code_obj.decode("utf-8", errors="replace")
    if isinstance(code_obj, str):
        return code_obj
    src = getattr(code_obj, "source", None)
    if isinstance(src, bytes):
        return src.decode("utf-8", errors="replace")
    if isinstance(src, str):
        return src
    raw = getattr(code_obj, "_raw_state", None)
    if isinstance(raw, tuple) and len(raw) >= 2:
        if isinstance(raw[1], bytes):
            return raw[1].decode("utf-8", errors="replace")
        if isinstance(raw[1], str):
            return raw[1]
    return ""


def _walk_rpyc_node(
    node: Any,
    source_file: str,
    entries: List[RenPyTextEntry],
    visited: Set[int],
    tl_ctx: Tuple[Optional[str], Optional[str], Optional[str]] = (None, None, None),
) -> None:
    if node is None:
        return
    if isinstance(node, (str, bytes, int, float, bool)):
        return

    obj_id = id(node)
    if obj_id in visited:
        return
    visited.add(obj_id)

    if isinstance(node, (list, tuple)):
        for item in node:
            _walk_rpyc_node(item, source_file, entries, visited, tl_ctx)
        return
    if isinstance(node, dict):
        for val in node.values():
            _walk_rpyc_node(val, source_file, entries, visited, tl_ctx)
        return

    cls_name = getattr(node, "_ast_class", "") or type(node).__name__
    line_no = int(getattr(node, "linenumber", 0) or 0)
    tl_id, tl_alt, tl_lang = tl_ctx

    if cls_name in ("Translate", "TranslateBlock", "TranslateEarlyBlock"):
        new_ctx = (
            getattr(node, "identifier", None) or tl_id,
            getattr(node, "alternate", None) or tl_alt,
            getattr(node, "language", None) if getattr(node, "language", None) is not None else tl_lang,
        )
        _walk_rpyc_node(getattr(node, "block", None), source_file, entries, visited, new_ctx)
        return

    if cls_name in ("Say", "TranslateSay"):
        what = getattr(node, "what", None)
        who = getattr(node, "who", None)
        eff_id = getattr(node, "identifier", None) or tl_id
        eff_alt = getattr(node, "alternate", None) or tl_alt
        eff_lang = getattr(node, "language", None) if getattr(node, "language", None) is not None else tl_lang
        if isinstance(what, str) and what:
            entries.append(
                RenPyTextEntry(
                    kind="tl_dialogue" if eff_lang else "say",
                    text=what,
                    source_file=source_file,
                    line_no=line_no,
                    identifier=eff_id,
                    alternate=eff_alt,
                    speaker=str(who) if who is not None else None,
                    language=eff_lang,
                )
            )
        quoted_speaker = _unquote_speaker_expr(who)
        if quoted_speaker and not eff_lang:
            entries.append(
                RenPyTextEntry(
                    kind="character_name",
                    text=quoted_speaker,
                    source_file=source_file,
                    line_no=line_no,
                )
            )
        return

    if cls_name == "TranslateString":
        old_s = getattr(node, "old", None)
        new_s = getattr(node, "new", None)
        lang = getattr(node, "language", None) or tl_lang
        if isinstance(old_s, str):
            text_val = new_s if isinstance(new_s, str) and new_s else old_s
            entries.append(
                RenPyTextEntry(
                    kind="tl_string",
                    text=text_val,
                    old_key=old_s,
                    source_file=source_file,
                    line_no=line_no,
                    language=lang,
                )
            )
        return

    if cls_name == "Menu":
        items = getattr(node, "items", None) or []
        for item in items:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            label, _cond, block = item[0], item[1], item[2]
            if isinstance(label, str) and label:
                entries.append(
                    RenPyTextEntry(
                        kind="menu_caption" if block is None else "menu_choice",
                        text=label,
                        source_file=source_file,
                        line_no=line_no,
                        language=tl_lang,
                    )
                )
            if block is not None:
                _walk_rpyc_node(block, source_file, entries, visited, tl_ctx)
        return

    if cls_name == "SLDisplayable":
        disp = getattr(node, "displayable", None)
        disp_name = ""
        if disp is not None:
            disp_name = (
                getattr(disp, "_ast_class", "")
                or getattr(disp, "name", "")
                or str(disp)
            ).lower()
        else:
            disp_name = str(getattr(node, "name", "") or "").lower()

        is_text_disp = any(
            disp_name.endswith(tok) or disp_name == tok
            for tok in ("_text", "text", "_textbutton", "textbutton", "_label", "label", "_tooltip", "tooltip", "_input", "input")
        )
        pos_args = getattr(node, "positional", None) or []
        for arg in pos_args:
            arg_str = str(arg) if isinstance(arg, str) else ""
            if not arg_str:
                continue
            lit = try_eval_python_string_literal(arg_str)
            if lit is not None and is_text_disp:
                entries.append(
                    RenPyTextEntry(
                        kind="screen_text",
                        text=lit,
                        source_file=source_file,
                        line_no=line_no,
                        language=tl_lang,
                    )
                )
            else:
                entries.extend(extract_python_code_texts(arg_str, source_file, line_no, language=tl_lang))

        kw_args = getattr(node, "keyword", None) or []
        for kw in kw_args:
            if not isinstance(kw, (list, tuple)) or len(kw) < 2:
                continue
            k_name, k_expr = str(kw[0] or ""), str(kw[1] or "")
            if not k_expr:
                continue
            if k_name in ("tooltip", "alt", "label", "caption", "prompt", "text", "title", "message"):
                lit = try_eval_python_string_literal(k_expr)
                if lit is not None:
                    entries.append(
                        RenPyTextEntry(
                            kind="screen_text",
                            text=lit,
                            source_file=source_file,
                            line_no=line_no,
                            language=tl_lang,
                        )
                    )
                    continue
            entries.extend(extract_python_code_texts(k_expr, source_file, line_no, language=tl_lang))

        _walk_rpyc_node(getattr(node, "children", None), source_file, entries, visited, tl_ctx)
        return

    if cls_name == "SLUse":
        args_obj = getattr(node, "args", None)
        arg_pairs = getattr(args_obj, "arguments", None) if args_obj is not None else None
        if isinstance(arg_pairs, (list, tuple)):
            for pair in arg_pairs:
                if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                    continue
                k_name = str(pair[0] or "")
                k_expr = str(pair[1] or "")
                if not k_expr:
                    continue
                if k_name in ("message", "prompt", "title", "caption", "tooltip", "text", "label", "alt"):
                    lit = try_eval_python_string_literal(k_expr)
                    if lit is not None:
                        entries.append(
                            RenPyTextEntry(
                                kind="screen_text",
                                text=lit,
                                source_file=source_file,
                                line_no=line_no,
                                language=tl_lang,
                            )
                        )
                        continue
                entries.extend(extract_python_code_texts(k_expr, source_file, line_no, language=tl_lang))
        for attr in ("block", "children"):
            child = getattr(node, attr, None)
            if child is not None:
                _walk_rpyc_node(child, source_file, entries, visited, tl_ctx)
        return

    if cls_name in ("Define", "Default"):
        varname = str(getattr(node, "varname", "") or "")
        store_name = str(getattr(node, "store", "store") or "store")
        full_var = f"{store_name}.{varname}" if store_name and store_name != "store" else varname
        src = _get_code_source(getattr(node, "code", None))
        if src:
            lit = try_eval_python_string_literal(src)
            if lit is not None and full_var in ("config.name", "gui.about", "build.name", "config.window_title"):
                entries.append(
                    RenPyTextEntry(
                        kind="config_text",
                        text=lit,
                        source_file=source_file,
                        line_no=line_no,
                        language=tl_lang,
                    )
                )
            else:
                entries.extend(extract_python_code_texts(src, source_file, line_no, language=tl_lang))
        return

    if cls_name in ("Python", "EarlyPython", "TranslatePython"):
        src = _get_code_source(getattr(node, "code", None))
        if src:
            eff_lang = getattr(node, "language", None) if getattr(node, "language", None) is not None else tl_lang
            entries.extend(extract_python_code_texts(src, source_file, line_no, language=eff_lang))
        return

    if cls_name == "SLPython":
        src = _get_code_source(getattr(node, "code", None))
        if src:
            entries.extend(extract_python_code_texts(src, source_file, line_no, language=tl_lang))
        return

    if cls_name == "UserStatement":
        stmt_line = getattr(node, "line", None)
        if isinstance(stmt_line, str) and stmt_line:
            entries.extend(extract_screen_invocation_texts(stmt_line, source_file, line_no, language=tl_lang))
        return

    # فحص الحقول البنائية الشائعة في عقد AST و Screen Language
    for attr in ("screen", "block", "children", "entries", "fallback"):
        child = getattr(node, attr, None)
        if child is not None:
            _walk_rpyc_node(child, source_file, entries, visited, tl_ctx)


_MAX_RPYC_SLOT_BYTES = 64 * 1024 * 1024


def _decompress_rpyc_slot_bounded(data: bytes, max_bytes: int = _MAX_RPYC_SLOT_BYTES) -> bytes:
    decomp = zlib.decompressobj()
    chunks: List[bytes] = []
    total = 0
    chunk_size = 262144
    for pos in range(0, len(data), chunk_size):
        piece = decomp.decompress(data[pos : pos + chunk_size], max_bytes - total + 1)
        total += len(piece)
        if total > max_bytes:
            raise ValueError(f"تجاوز فك ضغط شريحة .rpyc الحد الأقصى المسموح ({max_bytes} بايت).")
        if piece:
            chunks.append(piece)
    tail = decomp.flush(max_bytes - total + 1)
    total += len(tail)
    if total > max_bytes:
        raise ValueError(f"تجاوز فك ضغط شريحة .rpyc الحد الأقصى المسموح ({max_bytes} بايت).")
    if tail:
        chunks.append(tail)
    return b"".join(chunks)


def extract_rpyc_entries(data: bytes, source_file: str) -> List[RenPyTextEntry]:
    """استخراج جميع النصوص القابلة للترجمة من بايتات ملف .rpyc / .rpymc بأمان."""
    slots = extract_rpyc_slots(data)
    # نفضّل الشريحة 2 (تحتوي عقد Translate بمعرّفات AST النهائية) ثم الشريحة 1 عند فشل 2 أو غيابها
    for slot_id in (2, 1):
        slot_payload = slots.get(slot_id)
        if not slot_payload:
            continue

        try:
            decompressed = _decompress_rpyc_slot_bounded(slot_payload)
        except ValueError:
            continue
        except zlib.error:
            decompressed = slot_payload

        try:
            unpacked = _InertAstUnpickler(
                io.BytesIO(decompressed), encoding="utf-8", errors="replace"
            ).load()
        except _SecurityUnpicklingError:
            raise
        except Exception:
            continue

        entries: List[RenPyTextEntry] = []
        visited: Set[int] = set()
        if isinstance(unpacked, tuple) and len(unpacked) >= 2:
            _walk_rpyc_node(unpacked[1], source_file, entries, visited)
        else:
            _walk_rpyc_node(unpacked, source_file, entries, visited)
        return entries
    return []


# --- أدوات بناء .rpyc صالحة للاختبارات ---

@dataclass
class RpycAstNode:
    """عقدة AST اختبارية لتوليد بايتات .rpyc مطابقة لتنسيق Ren'Py الفعلي."""

    module: str
    cls_name: str
    attrs: Dict[str, Any]


def _encode_rpyc_pickle_value(val: Any, buf: bytearray) -> None:
    if isinstance(val, RpycAstNode):
        buf.extend(f"c{val.module}\n{val.cls_name}\n".encode("ascii"))
        buf.extend(b")\x81")  # EMPTY_TUPLE, NEWOBJ
        buf.extend(b"}(")     # EMPTY_DICT, MARK
        for k, v in val.attrs.items():
            _encode_rpyc_pickle_value(k, buf)
            _encode_rpyc_pickle_value(v, buf)
        buf.extend(b"ub")     # SETITEMS, BUILD
        return
    if isinstance(val, list):
        buf.extend(b"](")     # EMPTY_LIST, MARK
        for item in val:
            _encode_rpyc_pickle_value(item, buf)
        buf.append(ord("e"))  # APPENDS
        return
    if isinstance(val, tuple):
        if len(val) == 0:
            buf.append(ord(")"))
        elif len(val) == 1:
            _encode_rpyc_pickle_value(val[0], buf)
            buf.append(0x85)  # TUPLE1
        elif len(val) == 2:
            _encode_rpyc_pickle_value(val[0], buf)
            _encode_rpyc_pickle_value(val[1], buf)
            buf.append(0x86)  # TUPLE2
        elif len(val) == 3:
            _encode_rpyc_pickle_value(val[0], buf)
            _encode_rpyc_pickle_value(val[1], buf)
            _encode_rpyc_pickle_value(val[2], buf)
            buf.append(0x87)  # TUPLE3
        else:
            buf.append(ord("("))
            for item in val:
                _encode_rpyc_pickle_value(item, buf)
            buf.append(ord("t"))
        return
    if isinstance(val, dict):
        buf.extend(b"}(")
        for k, v in val.items():
            _encode_rpyc_pickle_value(k, buf)
            _encode_rpyc_pickle_value(v, buf)
        buf.append(ord("u"))
        return
    # أي قيمة بايثون قياسية (str, int, bool, None, bytes)
    raw = pickle.dumps(val, protocol=2)
    # تجريد PROTO 2 (\x80\x02) والـ STOP (.)
    if raw.startswith(b"\x80\x02") and raw.endswith(b"."):
        buf.extend(raw[2:-1])
    else:
        raise TypeError(f"Unsupported test value for RPYC pickle: {type(val)}")


def build_rpyc_v2_bytes(stmts: list, header: Optional[dict] = None) -> bytes:
    """بناء بايتات ملف RENPY RPC2 مضغوط بـ zlib للاختبارات."""
    hdr = header if header is not None else {"version": 5003000, "key": "test"}
    buf = bytearray(b"\x80\x02")
    _encode_rpyc_pickle_value((hdr, stmts), buf)
    buf.append(ord("."))
    compressed = zlib.compress(bytes(buf))

    out = bytearray(b"RENPY RPC2")
    header_size = 12 * 2
    slot_start = 10 + header_size
    out.extend(struct.pack("<III", 1, slot_start, len(compressed)))
    out.extend(struct.pack("<III", 0, 0, 0))
    out.extend(compressed)
    return bytes(out)
