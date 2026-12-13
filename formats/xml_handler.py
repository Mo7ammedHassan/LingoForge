# -*- coding: utf-8 -*-
"""محلل وكاتب ملفات XML مع حفظ السمات التعريفية دون تعديل والتحقق الذري بعد الكتابة."""

import copy
import re
import threading
from typing import Dict, List, Optional, Set, Tuple
import xml.etree.ElementTree as ET

from formats.base import (
    FormatHandler,
    ParsedDocument,
    PathTuple,
    encode_text_with_encoding,
    read_text_file_with_encoding_meta,
    resolve_output_encoding,
    write_bytes_atomic_and_verify,
)


ID_ATTR_NAMES = ("key", "name", "id", "term", "code")
TRANSLATABLE_ATTR_NAMES = {
    "value",
    "text",
    "translation",
    "en",
    "english",
    "label",
    "caption",
    "title",
    "message",
    "desc",
    "description",
    "tooltip",
}
XMLNS_RE = re.compile(r'xmlns(?::([A-Za-z0-9_-]+))?=["\']([^"\']+)["\']')
_XML_DECL_RE = re.compile(r"^\s*<\?xml[^?]*\?>\s*", re.IGNORECASE)
_DOCTYPE_RE = re.compile(
    r"<!DOCTYPE\s+[^\s\[>]+(?:\s+[^\[>]+)?(?:\s*\[[\s\S]*?\])?\s*>",
    re.IGNORECASE,
)
_PROLOG_BEFORE_DOCTYPE_RE = re.compile(
    r"^((?:\s|<!--[\s\S]*?-->|<\?[\s\S]*?\?>)*)("
    r"<!DOCTYPE\s+[^\s\[>]+(?:\s+[^\[>]+)?(?:\s*\[[\s\S]*?\])?\s*>"
    r")",
    re.IGNORECASE,
)
_COMMENT_OR_CDATA_RE = re.compile(
    r"(<!--[\s\S]*?-->|<\?[\s\S]*?\?>)|<!\[CDATA\[([\s\S]*?)\]\]>"
)
_CDATA_TOKEN_RE = re.compile(r"\uE010CDATA(\d+)\uE011")
_XML_NS_LOCK = threading.Lock()


def _extract_namespaces(raw_text: str) -> List[Tuple[str, str]]:
    """استخلاص مساحات الأسماء دون تعديل ET._namespace_map العام بشكل دائم."""
    scrubbed = _COMMENT_OR_CDATA_RE.sub("", raw_text)
    return [(prefix or "", uri) for prefix, uri in XMLNS_RE.findall(scrubbed)]


def _element_label(elem: ET.Element) -> str:
    """استخراج اسم تعريفي مقروء للعنصر من سماته أو وسمه."""
    if not isinstance(elem.tag, str):
        return "node"
    tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
    lower_map = {k.lower(): v for k, v in elem.attrib.items()}
    for id_attr in ID_ATTR_NAMES:
        val = lower_map.get(id_attr)
        if val and val.strip():
            return f"{tag}[{val.strip()}]"
    return tag


def _unwrap_cdata_tokens(text: Optional[str], cdata_items: List[str]) -> Tuple[Optional[str], bool]:
    if not text or "\uE010CDATA" not in text:
        return text, False
    had_cdata = False

    def _repl(m: re.Match) -> str:
        nonlocal had_cdata
        idx = int(m.group(1))
        if 0 <= idx < len(cdata_items):
            had_cdata = True
            return cdata_items[idx]
        return m.group(0)

    return _CDATA_TOKEN_RE.sub(_repl, text), had_cdata


class XmlFormatHandler(FormatHandler):
    """محلل وكاتب ملفات الترجمة بصيغة XML."""

    format_names = ("xml",)

    def load(self, file_path: str) -> ParsedDocument:
        raw_text, detected_enc, has_bom = read_text_file_with_encoding_meta(file_path)

        cleaned = raw_text.lstrip()
        has_decl = cleaned.startswith("<?xml")
        namespaces = _extract_namespaces(cleaned)

        doctype = ""
        prolog_before_doctype = ""
        body_for_parse = _XML_DECL_RE.sub("", cleaned, count=1).lstrip()
        m_doc = _PROLOG_BEFORE_DOCTYPE_RE.match(body_for_parse)
        if m_doc:
            prolog_before_doctype = m_doc.group(1).strip()
            doctype = m_doc.group(2)
            body_for_parse = body_for_parse[m_doc.end() :].lstrip()

        cdata_items: List[str] = []

        def _hide_cdata(m: re.Match) -> str:
            if m.group(1) is not None:
                return m.group(1)
            idx = len(cdata_items)
            cdata_items.append(m.group(2))
            return f"\uE010CDATA{idx}\uE011"

        body_for_parse = _COMMENT_OR_CDATA_RE.sub(_hide_cdata, body_for_parse)
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
        root = ET.fromstring(body_for_parse, parser=parser)

        cdata_paths: Set[Tuple[int, str]] = set()
        entries: List[Tuple[PathTuple, str, str]] = []
        for elem_idx, elem in enumerate(root.iter()):
            is_element = isinstance(elem.tag, str)
            label = _element_label(elem)
            if is_element:
                unwrapped_txt, txt_cdata = _unwrap_cdata_tokens(elem.text, cdata_items)
                if txt_cdata:
                    elem.text = unwrapped_txt
                    cdata_paths.add((elem_idx, "text"))
                if elem.text and elem.text.strip():
                    entries.append(((elem_idx, "text"), label, elem.text))
                for attr_k, attr_v in elem.attrib.items():
                    if attr_k.lower() in TRANSLATABLE_ATTR_NAMES and attr_v and attr_v.strip():
                        entries.append(
                            ((elem_idx, "attr", attr_k), f"{label}@{attr_k}", attr_v)
                        )
            unwrapped_tail, tail_cdata = _unwrap_cdata_tokens(elem.tail, cdata_items)
            if tail_cdata:
                elem.tail = unwrapped_tail
                cdata_paths.add((elem_idx, "tail"))
            if elem.tail and elem.tail.strip():
                entries.append(((elem_idx, "tail"), f"{label}.tail", elem.tail))

        return ParsedDocument(
            format_name="xml",
            raw_data={
                "root": root,
                "has_decl": has_decl,
                "prolog_before_doctype": prolog_before_doctype,
                "doctype": doctype,
                "namespaces": namespaces,
                "cdata_paths": cdata_paths,
                "encoding": detected_enc,
                "has_bom": has_bom,
            },
            entries=entries,
            encoding=detected_enc,
            has_bom=has_bom,
        )

    def save(
        self,
        file_path: str,
        doc: ParsedDocument,
        replacements: Dict[PathTuple, str],
    ) -> None:
        raw = doc.raw_data
        root_copy: ET.Element = copy.deepcopy(raw["root"])
        has_decl: bool = bool(raw.get("has_decl"))
        prolog_before_doctype: str = str(raw.get("prolog_before_doctype") or "")
        doctype: str = str(raw.get("doctype") or "")
        namespaces: List[Tuple[str, str]] = list(raw.get("namespaces") or [])
        cdata_paths: Set[Tuple[int, str]] = set(raw.get("cdata_paths") or set())
        out_enc = resolve_output_encoding(str(raw.get("encoding") or getattr(doc, "encoding", "utf-8")))
        has_bom = bool(raw.get("has_bom", getattr(doc, "has_bom", False)))
        elements = list(root_copy.iter())

        for path_tuple, new_val in replacements.items():
            if not path_tuple:
                continue
            elem_idx = int(path_tuple[0])
            if not (0 <= elem_idx < len(elements)):
                continue
            elem = elements[elem_idx]
            kind = path_tuple[1] if len(path_tuple) > 1 else ""
            if kind == "text" and isinstance(elem.tag, str):
                elem.text = new_val
            elif kind == "tail":
                elem.tail = new_val
            elif kind == "attr" and len(path_tuple) >= 3 and isinstance(elem.tag, str):
                attr_name = str(path_tuple[2])
                elem.attrib[attr_name] = new_val

        out_cdata_blocks: List[str] = []
        for elem_idx, kind in sorted(cdata_paths):
            if not (0 <= elem_idx < len(elements)):
                continue
            elem = elements[elem_idx]
            val = elem.text if kind == "text" else elem.tail
            if val is None:
                continue
            safe_cdata = val.replace("]]>", "]]]]><![CDATA[>")
            tok_idx = len(out_cdata_blocks)
            out_cdata_blocks.append(f"<![CDATA[{safe_cdata}]]>")
            placeholder = f"\uE012OUTCDATA{tok_idx}\uE013"
            if kind == "text":
                elem.text = placeholder
            else:
                elem.tail = placeholder

        with _XML_NS_LOCK:
            ns_map = getattr(ET, "_namespace_map", None)
            prev_ns = dict(ns_map) if isinstance(ns_map, dict) else None
            try:
                for prefix, uri in namespaces:
                    try:
                        ET.register_namespace(prefix, uri)
                    except ValueError:
                        pass
                xml_body = ET.tostring(root_copy, encoding="unicode")
            finally:
                if prev_ns is not None and isinstance(ns_map, dict):
                    ns_map.clear()
                    ns_map.update(prev_ns)

        for tok_idx, cdata_markup in enumerate(out_cdata_blocks):
            xml_body = xml_body.replace(f"\uE012OUTCDATA{tok_idx}\uE013", cdata_markup)

        decl_enc = "utf-16" if out_enc.startswith("utf-16") else (
            "utf-32" if out_enc.startswith("utf-32") else "utf-8"
        )
        parts: List[str] = []
        if has_decl:
            parts.append(f'<?xml version="1.0" encoding="{decl_enc}"?>\n')
        if prolog_before_doctype:
            parts.append(prolog_before_doctype + "\n")
        if doctype:
            parts.append(doctype + "\n")
        parts.append(xml_body)
        full_xml = "".join(parts)

        out_bytes = encode_text_with_encoding(full_xml, out_enc, has_bom=has_bom)

        def _verify(tmp_path: str) -> None:
            raw_ver, _, _ = read_text_file_with_encoding_meta(tmp_path)
            ver_body = _XML_DECL_RE.sub("", raw_ver.lstrip(), count=1)
            ET.fromstring(ver_body)

        write_bytes_atomic_and_verify(file_path, out_bytes, verify_fn=_verify)
