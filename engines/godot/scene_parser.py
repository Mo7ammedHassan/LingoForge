# -*- coding: utf-8 -*-
"""محلل ومرقّع مشاهد Godot (.tscn) وملفات الحوار النصية (.dtl و .dialogue)."""

from dataclasses import dataclass
import os
import re
import struct
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from engines.godot.pck_parser import (
    PckInfo,
    RSRC_MAGIC,
    _BinaryReader,
    _decompress_rscc_if_needed,
    _get_rsrc_string_name,
    read_pck_entry_bytes,
)
from engines.godot.scanner import is_translatable_value


TRANSLATABLE_TSCN_PROPS = {
    "text",
    "bbcode_text",
    "placeholder_text",
    "hint_tooltip",
    "tooltip_text",
    "dialog_text",
    "window_title",
    "title",
    "label",
    "caption",
    "subtitle",
    "heading",
    "description",
    "display_name",
    "prompt",
    "message",
}
_TRANSLATABLE_TSCN_PROP_SUFFIXES = (
    "_text",
    "_label",
    "_title",
    "_caption",
    "_description",
    "_tooltip",
    "_prompt",
    "_message",
)
_EXCLUDED_TSCN_PROPS = {
    "editor_description",
}


def is_translatable_tscn_prop(prop_name: str) -> bool:
    """تحديد ما إذا كانت خاصية العقدة في مشهد Godot خاصية نصية للواجهة قابلة للترجمة."""
    low = prop_name.strip().lower()
    if not low or low.startswith("_") or low in _EXCLUDED_TSCN_PROPS:
        return False
    return low in TRANSLATABLE_TSCN_PROPS or low.endswith(_TRANSLATABLE_TSCN_PROP_SUFFIXES)

_LOCALE_NODE_NAMES = {
    "en", "en_us", "en_gb", "es", "es_latam", "es_sv", "fr", "de", "ru",
    "it", "pt", "pt_br", "zh", "zh_cn", "zh_tw", "ch", "ja", "jp", "ko",
    "pl", "po", "tr", "nl", "nb", "no", "sv", "da", "fi", "cs", "uk", "hu",
}
_NON_ASCII_RE = re.compile(r"[^\x00-\x7F]")
_ALLCAPS_PLACEHOLDER_RE = re.compile(r"^[A-Z]{2,}[0-9]+$")
_RES_SCRIPT_REF_RE = re.compile(r'path\s*=\s*"(res://[^"\s]+\.(?:gd|gdc))"', re.IGNORECASE)
_REMAP_PATH_RE = re.compile(r'path\s*=\s*"(res://[^"]+)"')
_DCH_DISPLAY_NAME_RE = re.compile(r'(&?"display_name"\s*:\s*)"((?:[^"\\]|\\.)*)"')

_DTL_COMMAND_PREFIXES = (
    "join ", "leave ", "update ", "jump ", "label ", "set ", "var ",
    "if ", "elif ", "else:", "do ", "return ", "call ", "audio ",
    "music ", "voice ", "background ", "style ", "history ",
    "glossary ", "text_input ",
)
_DM_SKIP_PREFIXES = (
    "#", "~ ", "=>", "=><", "do ", "set ", "if ", "elif ", "else",
    "endif", "using ", "import ", "match ", "when ",
)


@dataclass
class TscnStringSpan:
    """يمثل قيمة نصية داخل عقدة [node ...] في ملف .tscn مع موقعها الدقيق."""

    index: int
    prop_name: str
    node_path: str
    start: int
    end: int
    value: str


def _unescape_tscn_string(raw_inner: str) -> str:
    out: List[str] = []
    i = 0
    n = len(raw_inner)
    simple = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'"}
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
        else:
            out.append(nxt)
            i += 2
    return "".join(out)


def _escape_tscn_string(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )


def _scan_quoted_literal(text: str, quote_start: int) -> Tuple[int, str]:
    """قراءة نص مقتبس داخل .tscn بدءاً من علامة التنصيص الأولى حتى علامة الإغلاق المطابقة."""
    n = len(text)
    i = quote_start + 1
    buf: List[str] = []
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            buf.append(text[i : i + 2])
            i += 2
            continue
        if ch == '"':
            return i + 1, _unescape_tscn_string("".join(buf))
        buf.append(ch)
        i += 1
    return n, _unescape_tscn_string("".join(buf))


def _extract_attr(header: str, attr_name: str) -> Optional[str]:
    m = re.search(rf'\b{re.escape(attr_name)}\s*=\s*"([^"]*)"', header)
    return m.group(1) if m else None


def _compute_node_path(name: Optional[str], parent: Optional[str]) -> str:
    n = name or ""
    if parent is None:
        return "."
    if parent == ".":
        return n
    return f"{parent}/{n}" if n else parent


def _detect_excluded_sibling_subtrees(
    nodes_children: Dict[str, Set[str]],
    texts_by_node_path: Dict[str, List[str]],
) -> List[str]:
    """اكتشاف فروع اللغات الثانوية داخل .tscn (مثل 0..9 أو en/es/fr) لاستبعاد غير الإنجليزية."""
    excluded_prefixes: List[str] = []

    def _subtree_texts(prefix: str) -> List[str]:
        out: List[str] = []
        sub = prefix + "/"
        for np, tlist in texts_by_node_path.items():
            if np == prefix or np.startswith(sub):
                out.extend(tlist)
        return out

    for parent_path, child_names in nodes_children.items():
        if len(child_names) < 2:
            continue

        numeric_children = sorted(
            [c for c in child_names if c.isdigit()],
            key=lambda x: int(x),
        )
        locale_children = sorted(
            c for c in child_names if c.lower() in _LOCALE_NODE_NAMES
        )

        primary_child: Optional[str] = None
        other_children: List[str] = []

        if "0" in numeric_children and "1" in numeric_children and len(numeric_children) >= 2:
            primary_child = "0"
            other_children = [c for c in numeric_children if c != "0"]
        elif any(c.lower() in ("en", "en_us", "en_gb") for c in locale_children) and len(locale_children) >= 2:
            primary_child = next(c for c in locale_children if c.lower() in ("en", "en_us", "en_gb"))
            other_children = [c for c in locale_children if c != primary_child]

        if primary_child is None or not other_children:
            continue

        base = "" if parent_path == "." else parent_path
        prim_prefix = f"{base}/{primary_child}" if base else primary_child
        prim_texts = _subtree_texts(prim_prefix)
        if not prim_texts:
            continue
        prim_has_ascii = any(re.search(r"[A-Za-z]", t) for t in prim_texts)
        if not prim_has_ascii:
            continue

        # التأكد من أن الأشقاء يحملون فعلاً نصوص ترجمة (غير ASCII أو >= 3 فروع متوازية بنصوص)
        sibling_has_text = 0
        sibling_has_non_ascii = False
        for oc in other_children:
            oc_prefix = f"{base}/{oc}" if base else oc
            oc_texts = _subtree_texts(oc_prefix)
            if oc_texts:
                sibling_has_text += 1
                if any(_NON_ASCII_RE.search(t) for t in oc_texts):
                    sibling_has_non_ascii = True

        if sibling_has_non_ascii or (len(other_children) >= 2 and sibling_has_text >= 2):
            for oc in other_children:
                oc_prefix = f"{base}/{oc}" if base else oc
                excluded_prefixes.append(oc_prefix)

    return excluded_prefixes


def extract_tscn_entries(
    text: str,
    covered_strings: Optional[Set[str]] = None,
) -> List[TscnStringSpan]:
    """استخراج خصائص النصوص من أقسام [node] في .tscn مع فلترة فروع اللغات المكررة."""
    n = len(text)
    i = 0
    in_node = False
    cur_node_path = "."
    nodes_children: Dict[str, Set[str]] = {}
    raw_items: List[Tuple[str, str, int, int, str]] = []
    texts_by_node_path: Dict[str, List[str]] = {}

    while i < n:
        # بداية سطر جديد
        line_start = i
        if text[i] == "[":
            # قراءة ترويسة القسم
            hdr_end = text.find("]", i)
            nl = text.find("\n", i)
            if hdr_end == -1:
                break
            if nl != -1 and hdr_end > nl:
                i = nl + 1
                continue
            header = text[i : hdr_end + 1]
            if header.startswith("[node ") or header == "[node]":
                in_node = True
                node_name = _extract_attr(header, "name")
                parent_attr = _extract_attr(header, "parent")
                cur_node_path = _compute_node_path(node_name, parent_attr)
                if parent_attr is not None and node_name is not None:
                    nodes_children.setdefault(parent_attr, set()).add(node_name)
            else:
                in_node = False
            i = nl + 1 if nl != -1 else n
            continue

        # مسح سطر خاصية داخل قسم
        nl = text.find("\n", i)
        line_end = nl if nl != -1 else n
        line = text[line_start:line_end]

        if in_node and "=" in line:
            eq_idx = line.find("=")
            prop_name = line[:eq_idx].strip()
            after_eq = line_start + eq_idx + 1
            while after_eq < line_end and text[after_eq] in (" ", "\t"):
                after_eq += 1
            if is_translatable_tscn_prop(prop_name) and after_eq < n and text[after_eq] == '"':
                val_end, val_str = _scan_quoted_literal(text, after_eq)
                raw_items.append((prop_name, cur_node_path, after_eq, val_end, val_str))
                texts_by_node_path.setdefault(cur_node_path, []).append(val_str)
                # التقدم لما بعد نهاية النص المقتبس (قد يكون متعدد الأسطر)
                next_nl = text.find("\n", val_end)
                i = next_nl + 1 if next_nl != -1 else n
                continue

        # إذا احتوى السطر على نص مقتبس متعدد الأسطر خارج الخصائص المطلوبة، نتجاوزه بأمان
        j = line_start
        while j < line_end:
            if text[j] == '"':
                q_end, _ = _scan_quoted_literal(text, j)
                if q_end > line_end:
                    line_end = text.find("\n", q_end)
                    if line_end == -1:
                        line_end = n
                    break
                j = q_end
            else:
                j += 1
        i = line_end + 1 if line_end < n else n

    excluded_prefixes = _detect_excluded_sibling_subtrees(nodes_children, texts_by_node_path)
    covered_exact = {s for s in covered_strings} if covered_strings else set()

    spans: List[TscnStringSpan] = []
    for prop_name, node_path, start, end, val in raw_items:
        if excluded_prefixes:
            if any(node_path == pref or node_path.startswith(pref + "/") for pref in excluded_prefixes):
                continue

        stripped = val.strip()
        if not stripped:
            continue
        if len(stripped) < 2 and " " not in stripped:
            continue
        if _ALLCAPS_PLACEHOLDER_RE.fullmatch(stripped):
            continue
        if covered_exact and val in covered_exact:
            continue
        if not is_translatable_value(prop_name, val):
            continue

        spans.append(
            TscnStringSpan(
                index=len(spans),
                prop_name=prop_name,
                node_path=node_path,
                start=start,
                end=end,
                value=val,
            )
        )

    return spans


def patch_tscn_text(
    text: str,
    spans: Sequence[TscnStringSpan],
    replacements_by_idx: Dict[int, str],
) -> str:
    """ترقيع النصوص المقتبسة داخل ملف .tscn دون المساس بالبنية أو المعرّفات."""
    by_idx = {sp.index: sp for sp in spans}
    edits: List[Tuple[int, int, str]] = []
    for idx, new_val in replacements_by_idx.items():
        sp = by_idx.get(idx)
        if sp is None:
            continue
        edits.append((sp.start, sp.end, f'"{_escape_tscn_string(new_val)}"'))

    edits.sort(key=lambda item: item[0], reverse=True)
    out = text
    for start, end, replacement in edits:
        out = out[:start] + replacement + out[end:]
    return out


def extract_tscn_script_references_from_text(
    scene_res_path: str,
    text: str,
    refs: Dict[str, List[str]],
) -> None:
    """استخراج مراجع السكربتات (.gd و .gdc) من نص مشهد .tscn وتحديث القاموس المشترك."""
    for match in _RES_SCRIPT_REF_RE.findall(text):
        low = match.replace("\\", "/").lower()
        stem = os.path.splitext(low)[0]
        for variant in (low, f"{stem}.gd", f"{stem}.gdc"):
            lst = refs.setdefault(variant, [])
            if scene_res_path not in lst:
                lst.append(scene_res_path)


def collect_tscn_script_references(pck_info: PckInfo) -> Dict[str, List[str]]:
    """تجميع خريطة تربط مسارات السكربتات (.gd و .gdc) بالمشاهد .tscn التي تستدعيها."""
    refs: Dict[str, List[str]] = {}
    tscn_entries = [
        e for e in pck_info.entries
        if not e.encrypted and e.res_path.lower().endswith(".tscn")
    ]
    if not tscn_entries:
        return refs
    try:
        with open(pck_info.container_path, "rb") as fp:
            for entry in tscn_entries:
                raw = read_pck_entry_bytes(pck_info, entry, fp=fp)
                if not raw:
                    continue
                txt = raw.decode("utf-8-sig", errors="replace")
                extract_tscn_script_references_from_text(entry.res_path, txt, refs)
    except OSError:
        pass
    return refs


# ---------------------------------------------------------------------------
# محلل ومرقّع Dialogic 2 (.dtl) و Dialogue Manager (.dialogue)
# ---------------------------------------------------------------------------

_DTL_CHOICE_RE = re.compile(r"^(\s*-\s+)(.+?)(\s*\[if\s+[^\]]+\]\s*)?$")
_DTL_SPEAKER_RE = re.compile(
    r"^(\s*[A-Za-z0-9_.-]+(?:\s+\([^)\n]+\))?\s*:\s*)(.+)$"
)
_DM_TRAIL_TAGS_RE = re.compile(
    r"(?:\s*(?:=>\s*[^\s\[]+|\[if\s+[^\]]+\]|\[#[^\]\n]+\]))+\s*$"
)
_DM_CHOICE_RE = re.compile(r"^(\s*-\s+)(.+)$")
_DM_SPEAKER_RE = re.compile(r"^(\s*[A-Za-z0-9_.\s-]{1,32}:\s+)(.+)$")


def extract_dtl_entries(text: str) -> List[Tuple[int, str, str, str, str]]:
    """استخراج سطور الحوار والخيارات من ملف Dialogic (.dtl) مع حفظ البادئة واللاحقة."""
    records: List[Tuple[int, str, str, str, str]] = []
    for idx, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "[")):
            continue
        if stripped == "return" or any(stripped.startswith(cmd) for cmd in _DTL_COMMAND_PREFIXES):
            continue

        prefix = ""
        core = line
        suffix = ""

        m_ch = _DTL_CHOICE_RE.match(line)
        if m_ch:
            prefix = m_ch.group(1)
            core = m_ch.group(2)
            suffix = m_ch.group(3) or ""
        else:
            m_sp = _DTL_SPEAKER_RE.match(line)
            if m_sp:
                prefix = m_sp.group(1)
                core = m_sp.group(2)
            else:
                m_ws = re.match(r"^(\s*)(.*)$", line)
                if m_ws:
                    prefix, core = m_ws.group(1), m_ws.group(2)

        core_stripped = core.strip()
        if core_stripped and is_translatable_value("dtl", core_stripped):
            lead = core[: len(core) - len(core.lstrip())]
            trail = core[len(core.rstrip()) :]
            records.append((idx, f"dtl_{idx}", prefix + lead, core_stripped, trail + suffix))
    return records


def patch_dtl_text(
    text: str,
    records: Sequence[Tuple[int, str, str, str, str]],
    replacements_by_idx: Dict[int, str],
) -> str:
    """ترقيع ملف Dialogic (.dtl) مع الحفاظ على المسافات وأسماء المتحدثين وشروط الاختيارات."""
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()
    had_trailing_nl = text.endswith(("\n", "\r"))
    rec_by_line = {r[0]: r for r in records}

    for line_idx, _, prefix, _, suffix in rec_by_line.values():
        if line_idx in replacements_by_idx and 0 <= line_idx < len(lines):
            lines[line_idx] = f"{prefix}{replacements_by_idx[line_idx]}{suffix}"

    result = eol.join(lines)
    if had_trailing_nl:
        result += eol
    return result


def extract_dialogue_manager_entries(text: str) -> List[Tuple[int, str, str, str, str]]:
    """استخراج سطور الحوار والخيارات من ملف Dialogue Manager (.dialogue)."""
    records: List[Tuple[int, str, str, str, str]] = []
    for idx, line in enumerate(text.splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith(_DM_SKIP_PREFIXES):
            continue

        suffix = ""
        body = line
        m_tail = _DM_TRAIL_TAGS_RE.search(line)
        if m_tail:
            suffix = m_tail.group(0)
            body = line[: m_tail.start()]

        prefix = ""
        core = body
        m_ch = _DM_CHOICE_RE.match(body)
        if m_ch:
            prefix = m_ch.group(1)
            core = m_ch.group(2)
            m_sp_inner = _DM_SPEAKER_RE.match(core)
            if m_sp_inner:
                prefix += m_sp_inner.group(1)
                core = m_sp_inner.group(2)
        else:
            m_sp = _DM_SPEAKER_RE.match(body)
            if m_sp:
                prefix = m_sp.group(1)
                core = m_sp.group(2)
            else:
                m_ws = re.match(r"^(\s*)(.*)$", body)
                if m_ws:
                    prefix, core = m_ws.group(1), m_ws.group(2)

        core_stripped = core.strip()
        if core_stripped and is_translatable_value("dialogue", core_stripped):
            lead = core[: len(core) - len(core.lstrip())]
            trail = core[len(core.rstrip()) :]
            records.append((idx, f"dlg_{idx}", prefix + lead, core_stripped, trail + suffix))
    return records


def patch_dialogue_manager_text(
    text: str,
    records: Sequence[Tuple[int, str, str, str, str]],
    replacements_by_idx: Dict[int, str],
) -> str:
    """ترقيع ملف Dialogue Manager (.dialogue) مع حفظ الوسوم والأوامر والانتقالات."""
    return patch_dtl_text(text, records, replacements_by_idx)


def resolve_remap_target_path(remap_text: str) -> Optional[str]:
    """استخراج مسار المورد الفعلي (res://...) من ملف .remap / .import."""
    m = _REMAP_PATH_RE.search(remap_text)
    return m.group(1) if m else None


def _read_scn_rsrc_variant(
    reader: _BinaryReader,
    string_table: List[str],
    use_real64: bool,
    ver_format: int,
    depth: int = 0,
) -> Tuple[str, Any]:
    """قراءة قيمة Variant واحدة من مورد PackedScene ثنائي (RSRC v3–v6)."""
    if depth > 16 or reader.remaining() < 4:
        return ("EOF", None)
    vt_raw = reader.u32()
    vt = vt_raw & 0xFFFF

    if vt == 1:
        return ("NIL", None)
    if vt == 2:
        if reader.remaining() < 4:
            return ("EOF", None)
        return ("BOOL", bool(reader.u32()))
    if vt == 3:
        if reader.remaining() < 4:
            return ("EOF", None)
        return ("INT", reader.i32())
    if vt == 4:
        sz = 8 if use_real64 else 4
        if reader.remaining() < sz:
            return ("EOF", None)
        return ("FLOAT", reader.f64() if use_real64 else reader.f32())
    if vt == 5:
        return ("STRING", reader.unicode_string())
    if vt == 10:
        sz = 16 if use_real64 else 8
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("VEC2", None)
    if vt == 11:
        sz = 32 if use_real64 else 16
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("RECT2", None)
    if vt == 12:
        sz = 24 if use_real64 else 12
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("VEC3", None)
    if vt in (13, 14):
        sz = 32 if use_real64 else 16
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("PLANE" if vt == 13 else "QUAT", None)
    if vt == 15:
        sz = 48 if use_real64 else 24
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("AABB", None)
    if vt == 16:
        sz = 72 if use_real64 else 36
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("BASIS", None)
    if vt == 17:
        sz = 96 if use_real64 else 48
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("XFORM3D", None)
    if vt == 18:
        sz = 48 if use_real64 else 24
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("XFORM2D", None)
    if vt == 20:
        if reader.remaining() < 16:
            return ("EOF", None)
        reader.read_bytes(16)
        return ("COLOR", None)
    if vt == 22:
        if reader.remaining() < 4:
            return ("EOF", None)
        nc, sc = struct.unpack_from(reader.endian + "HH", reader.data, reader.pos)
        reader.pos += 4
        sc &= 0x7FFF
        if nc + sc > 200_000:
            return ("UNKNOWN", vt_raw)
        for _ in range(nc + sc):
            if reader.remaining() < 4:
                return ("EOF", None)
            idx = reader.u32()
            if idx & 0x80000000:
                reader.unicode_string()
        if ver_format < 3:
            if reader.remaining() < 4:
                return ("EOF", None)
            reader.u32()
        return ("NODE_PATH", None)
    if vt == 23:
        if reader.remaining() < 4:
            return ("EOF", None)
        reader.u32()
        return ("RID", None)
    if vt == 24:
        if reader.remaining() < 4:
            return ("EOF", None)
        ok = reader.u32()
        if ok == 1:
            reader.unicode_string()
            reader.unicode_string()
        elif ok in (2, 3):
            if reader.remaining() < 4:
                return ("EOF", None)
            reader.u32()
        return ("OBJECT", ok)
    if vt == 26:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32() & 0x7FFFFFFF
        if cnt > 200_000:
            return ("UNKNOWN", vt_raw)
        d: Dict[Any, Any] = {}
        for _ in range(cnt):
            kt, kv = _read_scn_rsrc_variant(reader, string_table, use_real64, ver_format, depth + 1)
            vt2, vv = _read_scn_rsrc_variant(reader, string_table, use_real64, ver_format, depth + 1)
            if kt in ("UNKNOWN", "EOF"):
                return (kt, kv)
            if vt2 in ("UNKNOWN", "EOF"):
                return (vt2, vv)
            if isinstance(kv, str):
                d[kv] = vv
        return ("DICT", d)
    if vt == 30:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32() & 0x7FFFFFFF
        if cnt > 200_000:
            return ("UNKNOWN", vt_raw)
        arr: List[Tuple[str, Any]] = []
        for _ in range(cnt):
            it, iv = _read_scn_rsrc_variant(reader, string_table, use_real64, ver_format, depth + 1)
            if it in ("UNKNOWN", "EOF"):
                return (it, iv)
            arr.append((it, iv))
        return ("ARRAY", arr)
    if vt == 31:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32()
        pad = (-cnt) % 4
        if reader.remaining() < cnt + pad:
            return ("EOF", None)
        raw = reader.read_bytes(cnt)
        if pad:
            reader.pos += pad
        return ("PBA", raw)
    if vt == 32:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32()
        if cnt > 500_000 or reader.remaining() < cnt * 4:
            return ("EOF", None)
        vals = list(struct.unpack_from(reader.endian + f"{cnt}i", reader.data, reader.pos))
        reader.pos += cnt * 4
        return ("PI32", vals)
    if vt == 33:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32()
        if cnt > 500_000 or reader.remaining() < cnt * 4:
            return ("EOF", None)
        reader.pos += cnt * 4
        return ("PF32", None)
    if vt == 34:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32()
        if cnt > 200_000:
            return ("EOF", None)
        return ("PSA", [reader.unicode_string() for _ in range(cnt)])
    if vt == 35:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32()
        elem_sz = 24 if use_real64 else 12
        if cnt > 500_000 or reader.remaining() < cnt * elem_sz:
            return ("EOF", None)
        reader.pos += cnt * elem_sz
        return ("PV3", None)
    if vt == 36:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32()
        if cnt > 500_000 or reader.remaining() < cnt * 16:
            return ("EOF", None)
        reader.pos += cnt * 16
        return ("PCOL", None)
    if vt == 37:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32()
        elem_sz = 16 if use_real64 else 8
        if cnt > 500_000 or reader.remaining() < cnt * elem_sz:
            return ("EOF", None)
        reader.pos += cnt * elem_sz
        return ("PV2", None)
    if vt == 40:
        if reader.remaining() < 8:
            return ("EOF", None)
        return ("INT64", reader.i64())
    if vt == 41:
        if reader.remaining() < 8:
            return ("EOF", None)
        return ("DOUBLE", reader.f64())
    if vt in (42, 43):
        return ("CALL_SIG", None)
    if vt == 44:
        return ("STRING_NAME", reader.unicode_string())
    if vt == 45:
        if reader.remaining() < 8:
            return ("EOF", None)
        reader.read_bytes(8)
        return ("VEC2I", None)
    if vt == 46:
        if reader.remaining() < 16:
            return ("EOF", None)
        reader.read_bytes(16)
        return ("RECT2I", None)
    if vt == 47:
        if reader.remaining() < 12:
            return ("EOF", None)
        reader.read_bytes(12)
        return ("VEC3I", None)
    if vt in (48, 49):
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32()
        if cnt > 500_000 or reader.remaining() < cnt * 8:
            return ("EOF", None)
        reader.pos += cnt * 8
        return ("PI64" if vt == 48 else "PF64", None)
    if vt == 50:
        sz = 32 if use_real64 else 16
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("VEC4", None)
    if vt == 51:
        if reader.remaining() < 16:
            return ("EOF", None)
        reader.read_bytes(16)
        return ("VEC4I", None)
    if vt == 52:
        sz = 128 if use_real64 else 64
        if reader.remaining() < sz:
            return ("EOF", None)
        reader.read_bytes(sz)
        return ("PROJ", None)
    if vt == 53:
        if reader.remaining() < 4:
            return ("EOF", None)
        cnt = reader.u32()
        elem_sz = 32 if use_real64 else 16
        if cnt > 500_000 or reader.remaining() < cnt * elem_sz:
            return ("EOF", None)
        reader.pos += cnt * elem_sz
        return ("PV4", None)
    return ("UNKNOWN", vt_raw)


def extract_scn_entries(
    raw_bytes: bytes,
    covered_strings: Optional[Set[str]] = None,
) -> List[Tuple[str, str, str]]:
    """استخراج خصائص النصوص القابلة للترجمة من مشهد ثنائي Godot (.scn / PackedScene RSRC)."""
    raw_bytes = _decompress_rscc_if_needed(raw_bytes)
    if len(raw_bytes) < 64 or raw_bytes[:4] != RSRC_MAGIC:
        return []

    big_endian = bool(struct.unpack_from("<I", raw_bytes, 4)[0])
    reader = _BinaryReader(raw_bytes, big_endian=big_endian)
    reader.pos = 8
    use_real64 = bool(reader.u32())
    _ver_major = reader.u32()
    _ver_minor = reader.u32()
    ver_format = reader.u32()
    res_type = reader.unicode_string()
    if res_type != "PackedScene":
        return []

    _importmd_ofs = reader.u64()
    flags = 0
    if ver_format >= 4:
        flags = reader.u32()
        _uid = reader.u64()
        if flags & 0x08:
            reader.unicode_string()
        reader.read_bytes(11 * 4)
    else:
        reader.read_bytes(14 * 4)

    if reader.remaining() < 4:
        return []
    string_count = reader.u32()
    if string_count > 100_000:
        return []
    string_table = [reader.unicode_string() for _ in range(string_count)]

    if reader.remaining() < 4:
        return []
    ext_count = reader.u32()
    if ext_count > 10_000:
        return []
    for _ in range(ext_count):
        reader.unicode_string()
        reader.unicode_string()
        if ver_format >= 4 and (flags & 0x02):
            if reader.remaining() < 8:
                return []
            reader.u64()

    if reader.remaining() < 4:
        return []
    int_count = reader.u32()
    if int_count <= 0 or int_count > 10_000:
        return []
    int_offsets: List[Tuple[str, int]] = []
    for _ in range(int_count):
        path = reader.unicode_string()
        if reader.remaining() < 8:
            return []
        ofs = reader.u64()
        int_offsets.append((path, ofs))

    bundled: Optional[Dict[str, Any]] = None
    for _, ofs in reversed(int_offsets):
        if ofs <= 0 or ofs >= len(raw_bytes):
            continue
        reader.pos = ofs
        obj_type = reader.unicode_string()
        if obj_type != "PackedScene":
            continue
        if reader.remaining() < 4:
            continue
        prop_count = reader.u32()
        for _ in range(min(prop_count, 256)):
            if reader.remaining() < 4:
                break
            name_idx = reader.u32()
            prop_name = _get_rsrc_string_name(name_idx, string_table, reader)
            vtag, vval = _read_scn_rsrc_variant(reader, string_table, use_real64, ver_format)
            if vtag in ("UNKNOWN", "EOF"):
                break
            if prop_name == "_bundled" and vtag == "DICT" and isinstance(vval, dict):
                bundled = vval
                break
        if bundled is not None:
            break

    if not bundled:
        return []

    raw_names = bundled.get("names") or []
    names: List[str] = [
        item[1] if isinstance(item, tuple) and len(item) == 2 else str(item)
        for item in raw_names
    ]
    variants = bundled.get("variants") or []
    nodes = bundled.get("nodes") or []
    node_count = bundled.get("node_count") or 0
    if not isinstance(nodes, list) or not isinstance(variants, list) or not isinstance(node_count, int) or node_count <= 0:
        return []

    nodes_children: Dict[str, Set[str]] = {}
    texts_by_node_path: Dict[str, List[str]] = {}
    raw_items: List[Tuple[str, str, str]] = []
    node_paths_by_idx: List[str] = []

    bundled_version = bundled.get("version") or 0
    name_mask = (
        0x3FFFF
        if (isinstance(bundled_version, int) and bundled_version >= 3) or ver_format >= 4
        else 0x3FFFFFFF
    )

    idx = 0
    n_nodes_len = len(nodes)
    for _ in range(node_count):
        if idx + 6 > n_nodes_len:
            return []
        n_parent = nodes[idx]
        _n_owner = nodes[idx + 1]
        _n_type = nodes[idx + 2]
        n_name = nodes[idx + 3]
        _n_inst = nodes[idx + 4]
        prop_cnt = nodes[idx + 5]
        idx += 6
        if prop_cnt < 0 or idx + prop_cnt * 2 >= n_nodes_len:
            return []

        name_idx = n_name & name_mask
        node_name = names[name_idx] if 0 <= name_idx < len(names) else ""

        if n_parent == -1:
            parent_path: Optional[str] = None
        elif 0 <= n_parent < len(node_paths_by_idx):
            parent_path = node_paths_by_idx[n_parent]
        else:
            parent_path = "."

        cur_node_path = _compute_node_path(node_name, parent_path)
        node_paths_by_idx.append(cur_node_path)
        if parent_path is not None and node_name:
            nodes_children.setdefault(parent_path, set()).add(node_name)

        for _ in range(prop_cnt):
            pn = nodes[idx]
            pv = nodes[idx + 1]
            idx += 2
            pn_idx = pn & 0x3FFFFFFF
            prop_name = names[pn_idx] if 0 <= pn_idx < len(names) else ""
            if is_translatable_tscn_prop(prop_name) and 0 <= pv < len(variants):
                v_item = variants[pv]
                if isinstance(v_item, tuple) and len(v_item) == 2 and v_item[0] in ("STRING", "STRING_NAME") and isinstance(v_item[1], str):
                    val_str = v_item[1]
                    raw_items.append((cur_node_path, prop_name, val_str))
                    texts_by_node_path.setdefault(cur_node_path, []).append(val_str)

        if idx >= n_nodes_len:
            return []
        grp_cnt = nodes[idx]
        if grp_cnt < 0 or idx + 1 + grp_cnt > n_nodes_len:
            return []
        idx += 1 + grp_cnt

    if idx != n_nodes_len:
        return []

    excluded_prefixes = _detect_excluded_sibling_subtrees(nodes_children, texts_by_node_path)
    covered_exact = {s for s in covered_strings} if covered_strings else set()

    results: List[Tuple[str, str, str]] = []
    for node_path, prop_name, val in raw_items:
        if excluded_prefixes:
            if any(node_path == pref or node_path.startswith(pref + "/") for pref in excluded_prefixes):
                continue
        stripped = val.strip()
        if not stripped:
            continue
        if len(stripped) < 2 and " " not in stripped:
            continue
        if _ALLCAPS_PLACEHOLDER_RE.fullmatch(stripped):
            continue
        if covered_exact and val in covered_exact:
            continue
        if not is_translatable_value(prop_name, val):
            continue
        results.append((node_path, prop_name, val))

    return results


def extract_dch_entries(text: str) -> List[Tuple[int, str, int, int, str]]:
    """استخراج أسماء العرض القابلة للترجمة من ملفات شخصيات Dialogic (.dch)."""
    records: List[Tuple[int, str, int, int, str]] = []
    for idx, m in enumerate(_DCH_DISPLAY_NAME_RE.finditer(text)):
        val = _unescape_tscn_string(m.group(2))
        if val.strip() and is_translatable_value("display_name", val):
            records.append(
                (idx, f"dch_display_name_{idx}", m.start(2) - 1, m.end(2) + 1, val)
            )
    return records


def patch_dch_text(
    text: str,
    records: Sequence[Tuple[int, str, int, int, str]],
    replacements_by_idx: Dict[int, str],
) -> str:
    """ترقيع أسماء العرض داخل ملف شخصية Dialogic (.dch) مع الحفاظ على باقي البنية."""
    by_idx = {r[0]: r for r in records}
    edits: List[Tuple[int, int, str]] = []
    for idx, new_val in replacements_by_idx.items():
        rec = by_idx.get(idx)
        if rec is None:
            continue
        _, _, start, end, _ = rec
        edits.append((start, end, f'"{_escape_tscn_string(new_val)}"'))

    edits.sort(key=lambda item: item[0], reverse=True)
    out = text
    for start, end, replacement in edits:
        out = out[:start] + replacement + out[end:]
    return out


# ---------------------------------------------------------------------------
# محلل ومرقّع موارد البيانات المخصّصة (.tres النصي و .res الثنائي)
# ---------------------------------------------------------------------------

_NON_TEXT_TRES_TYPES = frozenset({
    "theme",
    "dynamicfont",
    "dynamicfontdata",
    "fontfile",
    "fontvariation",
    "systemfont",
    "bitmapfont",
    "styleboxflat",
    "styleboxtexture",
    "styleboxempty",
    "styleboxline",
    "shader",
    "shadermaterial",
    "visualshader",
    "canvasitemmaterial",
    "spatialmaterial",
    "standardmaterial3d",
    "ormmaterial3d",
    "texture",
    "texture2d",
    "compressedtexture2d",
    "imagetexture",
    "atlastexture",
    "gradienttexture",
    "gradienttexture1d",
    "gradienttexture2d",
    "noisetexture",
    "noisetexture2d",
    "image",
    "audiostream",
    "audiostreamoggvorbis",
    "audiostreammp3",
    "audiostreamwav",
    "audiostreamsample",
    "animation",
    "animationlibrary",
    "mesh",
    "arraymesh",
    "primitivemesh",
    "shape2d",
    "shape3d",
    "rectangleshape2d",
    "circleshape2d",
    "capsuleshape2d",
    "boxshape3d",
    "collisionshape2d",
    "tileset",
    "spriteframes",
    "environment",
    "sky",
    "worldenvironment",
    "curve",
    "curve2d",
    "curve3d",
    "gradient",
    "inputevent",
    "inputeventkey",
    "translation",
    "optimizedtranslation",
    "phashtranslation",
    "packedscene",
    "gdscript",
    "csharpscript",
    "navigationmesh",
    "navigationpolygon",
    "occluderpolygon2d",
    "particlesprocessmaterial",
})

TRANSLATABLE_RESOURCE_PROPS = TRANSLATABLE_TSCN_PROPS | {
    "name",
    "bio",
    "lore",
    "story",
    "summary",
    "dialogue",
    "dialog",
    "lines",
    "choices",
    "options",
    "quest",
    "objective",
    "objectives",
    "hint",
    "flavor",
    "flavor_text",
    "item_name",
    "quest_name",
    "speaker",
    "speaker_name",
    "content",
    "body",
    "note",
    "notes",
    "info",
    "detail",
    "details",
    "effect",
    "ability",
    "skill",
    "status",
    "greeting",
    "farewell",
    "reply",
    "answer",
    "question",
    "clue",
    "evidence",
    "entry",
    "journal",
    "diary",
    "character_name",
    "display_title",
    "short_description",
    "long_description",
    "header",
    "footer",
}

_RESOURCE_TEXT_PROP_SUFFIXES = _TRANSLATABLE_TSCN_PROP_SUFFIXES + (
    "_name",
    "_hint",
    "_summary",
    "_story",
    "_lore",
    "_bio",
    "_note",
    "_notes",
    "_content",
    "_body",
    "_dialogue",
    "_dialog",
    "_lines",
    "_choices",
    "_options",
    "_objective",
    "_objectives",
    "_quest",
    "_greeting",
    "_farewell",
    "_reply",
    "_answer",
    "_question",
    "_clue",
)

_RESOURCE_TECH_PROP_SUFFIXES = (
    "_path",
    "_file",
    "_id",
    "_key",
    "_icon",
    "_texture",
    "_image",
    "_sound",
    "_sfx",
    "_music",
    "_audio",
    "_scene",
    "_script",
    "_font",
    "_color",
    "_shader",
    "_node",
    "_uid",
    "_type",
    "_enum",
    "_flag",
    "_var",
    "_tag",
    "_animation",
    "_anim",
    "_state",
    "_signal",
    "_method",
    "_action",
    "_layer",
    "_group",
)

_AMBIGUOUS_SINGLE_WORD_PROPS = frozenset({"name", "label", "status", "info", "entry", "skill", "ability", "effect"})
_SNAKE_OR_LOWER_ID_RE = re.compile(r"^[a-z0-9_.-]+$")
_TITLE_OR_SENTENCE_RE = re.compile(r"[A-Z][a-z]")


def is_translatable_resource_prop(prop_name: str) -> bool:
    """تحديد هل خاصية المورد تمثّل نصاً بشرياً قابلاً للترجمة دون الحقول التقنية."""
    low = prop_name.strip().lower()
    if not low or low.startswith("_") or low in _EXCLUDED_TSCN_PROPS:
        return False
    if low.endswith(_RESOURCE_TECH_PROP_SUFFIXES):
        return False
    return low in TRANSLATABLE_RESOURCE_PROPS or low.endswith(_RESOURCE_TEXT_PROP_SUFFIXES)


def _is_clean_resource_text_value(
    prop_name: str,
    val: str,
    covered_exact: Set[str],
) -> bool:
    stripped = val.strip()
    if not stripped:
        return False
    if len(stripped) < 2 and " " not in stripped:
        return False
    if _ALLCAPS_PLACEHOLDER_RE.fullmatch(stripped):
        return False
    if covered_exact and val in covered_exact:
        return False
    if not is_translatable_value(prop_name, val):
        return False
    low_prop = prop_name.strip().lower()
    if low_prop in _AMBIGUOUS_SINGLE_WORD_PROPS and " " not in stripped:
        if _SNAKE_OR_LOWER_ID_RE.fullmatch(stripped) or not _TITLE_OR_SENTENCE_RE.search(stripped):
            return False
    return True


def _skip_ws_and_comments(text: str, pos: int, limit: int) -> int:
    while pos < limit:
        ch = text[pos]
        if ch in (" ", "\t", "\r", "\n"):
            pos += 1
        elif ch == ";":
            nl = text.find("\n", pos, limit)
            pos = nl + 1 if nl != -1 else limit
        else:
            break
    return pos


def _scan_balanced_expr_end(text: str, start: int, limit: int) -> int:
    """إيجاد نهاية تعبير (.tres) مع احترام الأقواس والنصوص المقتبسة متعددة الأسطر."""
    n = min(limit, len(text))
    i = start
    depth = 0
    while i < n:
        ch = text[i]
        if ch == '"':
            q_end, _ = _scan_quoted_literal(text, i)
            i = q_end
            continue
        if ch in ("(", "[", "{"):
            depth += 1
        elif ch in (")", "]", "}"):
            if depth > 0:
                depth -= 1
        elif ch == "\n" and depth == 0:
            return i
        i += 1
    return n


def _extract_tres_expr_string_spans(
    text: str,
    expr_start: int,
    expr_end: int,
    prop_name: str,
    section_path: str,
    covered_exact: Set[str],
    out_items: List[Tuple[str, str, int, int, str]],
) -> None:
    """استخراج السلاسل النصية القابلة للترجمة من قيمة خاصية (.tres) سواء نصاً أو مصفوفة أو قاموساً."""
    pos = _skip_ws_and_comments(text, expr_start, expr_end)
    if pos >= expr_end:
        return

    if text[pos] == '"':
        val_end, val_str = _scan_quoted_literal(text, pos)
        if _is_clean_resource_text_value(prop_name, val_str, covered_exact):
            out_items.append((prop_name, section_path, pos, val_end, val_str))
        return

    # مصفوفة نصوص: PackedStringArray("..."), PoolStringArray("..."), Array[String]([...]), ["..."]
    arr_prefix = text[pos : min(expr_end, pos + 32)]
    is_array_like = (
        text[pos] == "["
        or arr_prefix.startswith(("PackedStringArray(", "PoolStringArray(", "Array["))
    )
    if is_array_like and text[pos] != "{":
        i = pos
        while i < expr_end:
            if text[i] == '"':
                q_end, val_str = _scan_quoted_literal(text, i)
                if _is_clean_resource_text_value(prop_name, val_str, covered_exact):
                    out_items.append((prop_name, section_path, i, q_end, val_str))
                i = q_end
            else:
                i += 1
        return

    # قاموس: {"title": "...", "items": ["..."]}
    if text[pos] == "{":
        # تحليل أزواج المفتاح: القيمة مع تتبع عمق الأقواس
        i = pos + 1
        expect_key = True
        cur_key: Optional[str] = None
        brace_stack: List[Tuple[Optional[str], bool]] = []
        while i < expr_end:
            i = _skip_ws_and_comments(text, i, expr_end)
            if i >= expr_end:
                break
            ch = text[i]
            if ch == "{":
                brace_stack.append((cur_key, expect_key))
                cur_key = None
                expect_key = True
                i += 1
                continue
            if ch == "}":
                if brace_stack:
                    cur_key, expect_key = brace_stack.pop()
                else:
                    break
                i += 1
                continue
            if ch == ",":
                expect_key = True
                cur_key = None
                i += 1
                continue
            if ch == ":":
                expect_key = False
                i += 1
                continue
            if ch == '"':
                q_end, q_val = _scan_quoted_literal(text, i)
                if expect_key:
                    cur_key = q_val
                elif cur_key and is_translatable_resource_prop(cur_key):
                    if _is_clean_resource_text_value(cur_key, q_val, covered_exact):
                        out_items.append((cur_key, section_path, i, q_end, q_val))
                i = q_end
                continue
            if ch == "[":
                # مصفوفة داخل قاموس: نقبل عناصرها إذا كان المفتاح الحالي قابلاً للترجمة
                arr_depth = 1
                j = i + 1
                while j < expr_end and arr_depth > 0:
                    c2 = text[j]
                    if c2 == '"':
                        q_end, q_val = _scan_quoted_literal(text, j)
                        if cur_key and is_translatable_resource_prop(cur_key):
                            if _is_clean_resource_text_value(cur_key, q_val, covered_exact):
                                out_items.append((cur_key, section_path, j, q_end, q_val))
                        j = q_end
                        continue
                    if c2 == "[":
                        arr_depth += 1
                    elif c2 == "]":
                        arr_depth -= 1
                    j += 1
                i = j
                continue
            i += 1


def extract_custom_tres_entries(
    text: str,
    covered_strings: Optional[Set[str]] = None,
) -> List[TscnStringSpan]:
    """استخراج خصائص النصوص البشرية من موارد Godot المخصّصة (.tres) مع تجاهل الخطوط والثيمات والشادرات."""
    if not text or "[gd_resource" not in text:
        return []

    hdr_match = re.search(r"\[gd_resource\b([^\]]*)\]", text)
    if not hdr_match:
        return []
    root_type = (_extract_attr(hdr_match.group(0), "type") or "").strip().lower()
    if root_type in _NON_TEXT_TRES_TYPES:
        return []

    covered_exact = {s for s in covered_strings} if covered_strings else set()
    n = len(text)
    i = 0
    in_section = False
    section_path = "resource"
    raw_items: List[Tuple[str, str, int, int, str]] = []

    while i < n:
        if text[i] == "[":
            hdr_end = text.find("]", i)
            nl = text.find("\n", i)
            if hdr_end == -1:
                break
            if nl != -1 and hdr_end > nl:
                i = nl + 1
                continue
            header = text[i : hdr_end + 1]
            if header == "[resource]" or header.startswith("[resource "):
                in_section = True
                section_path = "resource"
            elif header.startswith("[sub_resource "):
                sub_type = (_extract_attr(header, "type") or "").strip().lower()
                sub_id = (_extract_attr(header, "id") or "sub").strip()
                in_section = sub_type not in _NON_TEXT_TRES_TYPES
                section_path = f"sub_resource:{sub_id}"
            else:
                in_section = False
            i = nl + 1 if nl != -1 else n
            continue

        nl = text.find("\n", i)
        line_end = nl if nl != -1 else n
        line = text[i:line_end]

        if in_section and "=" in line:
            eq_idx = line.find("=")
            prop_name = line[:eq_idx].strip()
            expr_start = i + eq_idx + 1
            expr_end = _scan_balanced_expr_end(text, expr_start, n)
            if prop_name and not prop_name.startswith("_"):
                # قبول الخصائص المصنفة كنصية أو القواميس/المصفوفات ذات المفاتيح النصية
                first_non_ws = _skip_ws_and_comments(text, expr_start, expr_end)
                is_dict_expr = first_non_ws < expr_end and text[first_non_ws] == "{"
                if is_translatable_resource_prop(prop_name) or (
                    is_dict_expr and not prop_name.lower().endswith(_RESOURCE_TECH_PROP_SUFFIXES)
                ):
                    _extract_tres_expr_string_spans(
                        text,
                        expr_start,
                        expr_end,
                        prop_name,
                        section_path,
                        covered_exact,
                        raw_items,
                    )
            i = expr_end + 1 if expr_end < n else n
            continue

        # تجاوز أي سلاسل مقتبسة متعددة الأسطر في خصائص غير مطلوبة
        j = i
        while j < line_end:
            if text[j] == '"':
                q_end, _ = _scan_quoted_literal(text, j)
                if q_end > line_end:
                    line_end = text.find("\n", q_end)
                    if line_end == -1:
                        line_end = n
                    break
                j = q_end
            else:
                j += 1
        i = line_end + 1 if line_end < n else n

    spans: List[TscnStringSpan] = []
    for prop_name, sec_path, start, end, val in raw_items:
        spans.append(
            TscnStringSpan(
                index=len(spans),
                prop_name=prop_name,
                node_path=sec_path,
                start=start,
                end=end,
                value=val,
            )
        )
    return spans


def patch_tres_text(
    text: str,
    spans: Sequence[TscnStringSpan],
    replacements_by_idx: Dict[int, str],
) -> str:
    """ترقيع النصوص المقتبسة داخل مورد Godot (.tres) دون المساس ببنيته."""
    return patch_tscn_text(text, spans, replacements_by_idx)


def extract_binary_res_entries(
    raw_bytes: bytes,
    covered_strings: Optional[Set[str]] = None,
) -> List[Tuple[str, str, str]]:
    """استخراج خصائص النصوص البشرية من موارد Godot الثنائية المخصّصة (.res / RSRC v3–v6)."""
    raw_bytes = _decompress_rscc_if_needed(raw_bytes)
    if len(raw_bytes) < 64 or raw_bytes[:4] != RSRC_MAGIC:
        return []

    big_endian = bool(struct.unpack_from("<I", raw_bytes, 4)[0])
    reader = _BinaryReader(raw_bytes, big_endian=big_endian)
    reader.pos = 8
    use_real64 = bool(reader.u32())
    _ver_major = reader.u32()
    _ver_minor = reader.u32()
    ver_format = reader.u32()
    res_type = reader.unicode_string()
    if not res_type or res_type.strip().lower() in _NON_TEXT_TRES_TYPES:
        return []

    _importmd_ofs = reader.u64()
    flags = 0
    if ver_format >= 4:
        flags = reader.u32()
        _uid = reader.u64()
        if flags & 0x08:
            reader.unicode_string()
        reader.read_bytes(11 * 4)
    else:
        reader.read_bytes(14 * 4)

    if reader.remaining() < 4:
        return []
    string_count = reader.u32()
    if string_count > 100_000:
        return []
    string_table = [reader.unicode_string() for _ in range(string_count)]

    if reader.remaining() < 4:
        return []
    ext_count = reader.u32()
    if ext_count > 10_000:
        return []
    for _ in range(ext_count):
        reader.unicode_string()
        reader.unicode_string()
        if ver_format >= 4 and (flags & 0x02):
            if reader.remaining() < 8:
                return []
            reader.u64()

    if reader.remaining() < 4:
        return []
    int_count = reader.u32()
    if int_count <= 0 or int_count > 10_000:
        return []
    int_offsets: List[Tuple[str, int]] = []
    for _ in range(int_count):
        path = reader.unicode_string()
        if reader.remaining() < 8:
            return []
        ofs = reader.u64()
        int_offsets.append((path, ofs))

    covered_exact = {s for s in covered_strings} if covered_strings else set()
    results: List[Tuple[str, str, str]] = []

    def _collect_variant_strings(
        obj_path: str,
        prop_name: str,
        vtag: str,
        vval: Any,
        depth: int = 0,
    ) -> None:
        if depth > 6:
            return
        if vtag in ("STRING", "STRING_NAME") and isinstance(vval, str):
            if _is_clean_resource_text_value(prop_name, vval, covered_exact):
                results.append((obj_path, prop_name, vval))
        elif vtag == "PSA" and isinstance(vval, list):
            for s in vval:
                if isinstance(s, str) and _is_clean_resource_text_value(prop_name, s, covered_exact):
                    results.append((obj_path, prop_name, s))
        elif vtag == "ARRAY" and isinstance(vval, list):
            for it, iv in vval:
                _collect_variant_strings(obj_path, prop_name, it, iv, depth + 1)
        elif vtag == "DICT" and isinstance(vval, dict):
            for dk, dv in vval.items():
                if not isinstance(dk, str):
                    continue
                if isinstance(dv, str):
                    if is_translatable_resource_prop(dk) and _is_clean_resource_text_value(dk, dv, covered_exact):
                        results.append((obj_path, dk, dv))
                elif isinstance(dv, list) and is_translatable_resource_prop(dk):
                    for item in dv:
                        if isinstance(item, str) and _is_clean_resource_text_value(dk, item, covered_exact):
                            results.append((obj_path, dk, item))
                        elif isinstance(item, tuple) and len(item) == 2:
                            _collect_variant_strings(obj_path, dk, item[0], item[1], depth + 1)
                elif isinstance(dv, dict):
                    _collect_variant_strings(obj_path, dk, "DICT", dv, depth + 1)

    for idx_obj, (res_path_int, ofs) in enumerate(int_offsets):
        if ofs <= 0 or ofs >= len(raw_bytes):
            continue
        reader.pos = ofs
        obj_type = reader.unicode_string()
        if not obj_type or obj_type.strip().lower() in _NON_TEXT_TRES_TYPES:
            continue
        if reader.remaining() < 4:
            continue
        prop_count = reader.u32()
        obj_label = res_path_int or f"res_{idx_obj}"
        for _ in range(min(prop_count, 512)):
            if reader.remaining() < 4:
                break
            name_idx = reader.u32()
            prop_name = _get_rsrc_string_name(name_idx, string_table, reader)
            vtag, vval = _read_scn_rsrc_variant(reader, string_table, use_real64, ver_format)
            if vtag in ("UNKNOWN", "EOF"):
                break
            if not prop_name or prop_name.startswith("_"):
                continue
            if is_translatable_resource_prop(prop_name) or (
                vtag == "DICT" and not prop_name.lower().endswith(_RESOURCE_TECH_PROP_SUFFIXES)
            ):
                _collect_variant_strings(obj_label, prop_name, vtag, vval)

    return results
