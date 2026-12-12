# -*- coding: utf-8 -*-
"""نشر إضافة AutoTranslator_ArabicText.js في RPG Maker MV / MZ وتسجيلها في js/plugins.js بأمان.

المشكلة: Window_Base.processNormalCharacter (MV) يرسم الحوار حرفاً حرفاً، وفي MZ يُفرَّغ
المخزن بعد كل حرف أثناء تأثير الآلة الكاتبة؛ فتنفصل الحروف العربية وينعكس ترتيبها.
الحل: إضافة JS خفيفة تجمع الكلمات/المقاطع العربية وترسمها دفعة واحدة، مع تتبع كامل في
BackupManager (نسخ plugins.js احتياطياً وتسجيل ملف الإضافة كملف مضاف) لضمان Rollback نظيف.
"""

import json
import os
import re
from typing import Dict, List, Optional, Tuple

from core.backup import BackupManager, atomic_copy_file, atomic_write_text
from core.models import EngineInfo
from formats.json_handler import clean_jsonc


PLUGIN_NAME = "AutoTranslator_ArabicText"
PLUGIN_FILENAME = PLUGIN_NAME + ".js"
PLUGIN_DESCRIPTION = (
    "[AutoTranslator] Draws Arabic message text as connected words/lines "
    "(no isolated letters) with RTL lines."
)

_PLUGINS_DECL_RE = re.compile(r"\$plugins\s*=\s*", re.MULTILINE)


def get_plugin_source_path() -> str:
    """مسار ملف الإضافة المرجعي داخل مجلد الأداة."""
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    return os.path.join(root, "injectors", "rpgmaker_runtime", PLUGIN_FILENAME)


def resolve_js_dir(engine: EngineInfo) -> str:
    """تحديد مجلد js الخاص باللعبة (www/js في MV المصدّر، أو js في MZ)."""
    if engine.data_dir:
        base_root = os.path.dirname(os.path.abspath(engine.data_dir))
        return os.path.join(base_root, "js")
    www_js = os.path.join(engine.game_dir, "www", "js")
    if os.path.isdir(www_js):
        return www_js
    return os.path.join(engine.game_dir, "js")


def _skip_ws_and_comments(text: str, pos: int) -> int:
    n = len(text)
    while pos < n:
        ch = text[pos]
        if ch in (" ", "\t", "\r", "\n"):
            pos += 1
        elif ch == "/" and pos + 1 < n and text[pos + 1] == "/":
            pos += 2
            while pos < n and text[pos] not in ("\r", "\n"):
                pos += 1
        elif ch == "/" and pos + 1 < n and text[pos + 1] == "*":
            pos += 2
            while pos + 1 < n and not (text[pos] == "*" and text[pos + 1] == "/"):
                pos += 1
            pos = min(n, pos + 2)
        else:
            break
    return pos


def _find_plugins_array_bounds(text: str) -> Tuple[int, int]:
    """العثور على حدود مصفوفة `$plugins = [...]` مع تجاهل التعليقات والسلاسل النصية."""
    n = len(text)
    i = 0
    in_quote: Optional[str] = None
    while i < n:
        ch = text[i]
        if in_quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue

        if ch in ('"', "'", "`"):
            in_quote = ch
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] not in ("\r", "\n"):
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i = min(n, i + 2)
            continue

        if text.startswith("$plugins", i):
            before_ok = i == 0 or not (text[i - 1].isalnum() or text[i - 1] in ("_", "$"))
            after_pos = i + 8
            after_ok = after_pos >= n or not (text[after_pos].isalnum() or text[after_pos] in ("_", "$"))
            if before_ok and after_ok:
                j = _skip_ws_and_comments(text, after_pos)
                if j < n and text[j] == "=":
                    k = _skip_ws_and_comments(text, j + 1)
                    if k < n and text[k] == "[":
                        start = k
                        depth = 0
                        q: Optional[str] = None
                        p = start
                        while p < n:
                            c = text[p]
                            if q is not None:
                                if c == "\\" and p + 1 < n:
                                    p += 2
                                    continue
                                if c == q:
                                    q = None
                                p += 1
                                continue
                            if c in ('"', "'", "`"):
                                q = c
                                p += 1
                                continue
                            if c == "/" and p + 1 < n and text[p + 1] == "/":
                                p += 2
                                while p < n and text[p] not in ("\r", "\n"):
                                    p += 1
                                continue
                            if c == "/" and p + 1 < n and text[p + 1] == "*":
                                p += 2
                                while p + 1 < n and not (text[p] == "*" and text[p + 1] == "/"):
                                    p += 1
                                p = min(n, p + 2)
                                continue
                            if c == "[":
                                depth += 1
                            elif c == "]":
                                depth -= 1
                                if depth == 0:
                                    return start, p + 1
                            p += 1
                        raise ValueError("مصفوفة $plugins غير مغلقة داخل plugins.js")
        i += 1

    if not _PLUGINS_DECL_RE.search(text):
        raise ValueError("لم يُعثر على تعريف $plugins داخل plugins.js")
    raise ValueError("لم يُعثر على مصفوفة $plugins داخل plugins.js")


def parse_plugins_js(text: str) -> Tuple[str, List[Dict], str]:
    """تحليل js/plugins.js إلى (البادئة، قائمة الإضافات، اللاحقة) دون إتلاف بقية الملف.

    يدعم تعليقات JSONC (// و /* */) والفواصل الزائدة داخل مصفوفة $plugins.
    يرفع ValueError عند تعذر العثور على مصفوفة $plugins صالحة.
    """
    raw = text or ""
    start, end = _find_plugins_array_bounds(raw)
    cleaned_array = clean_jsonc(raw[start:end])
    try:
        plugins = json.loads(cleaned_array)
    except json.JSONDecodeError as exc:
        raise ValueError(f"مصفوفة $plugins ليست JSON صالحاً: {exc}") from exc
    if not isinstance(plugins, list):
        raise ValueError("$plugins ليست مصفوفة")
    return raw[:start], plugins, raw[end:]


def build_plugin_entry(enabled: bool = True, mode: str = "word", rtl_messages: bool = True) -> Dict:
    return {
        "name": PLUGIN_NAME,
        "status": True,
        "description": PLUGIN_DESCRIPTION,
        "parameters": {
            "Enabled": "true" if enabled else "false",
            "Mode": "line" if str(mode).lower() == "line" else "word",
            "RtlMessages": "true" if rtl_messages else "false",
        },
    }


def _serialize_plugins_array(plugins: List[Dict]) -> str:
    """تسلسل المصفوفة بنفس أسلوب محرر RPG Maker (إضافة واحدة في كل سطر)."""
    if not plugins:
        return "[\n]"
    lines = [json.dumps(p, ensure_ascii=False, separators=(",", ":")) for p in plugins]
    return "[\n" + ",\n".join(lines) + "\n]"


def _line_has_unquoted_comment(line: str) -> bool:
    q: Optional[str] = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == q:
                q = None
            i += 1
            continue
        if ch in ('"', "'", "`"):
            q = ch
        elif ch == "/" and i + 1 < n and line[i + 1] == "/":
            return True
        i += 1
    return False


def upsert_plugin_entry(text: str, entry: Dict) -> Tuple[str, bool]:
    """إضافة/تحديث سجل الإضافة داخل نص plugins.js وإرجاع (النص الجديد، هل تغيّر).

    عند الإضافة الأولى يُدرج السطر نصياً قبل قوس الإغلاق للحفاظ على تنسيق الإضافات الأخرى
    حرفياً؛ وعند وجود السجل مسبقاً يُستبدل السجل فقط.
    """
    prefix, plugins, suffix = parse_plugins_js(text)
    existing_idx = next(
        (i for i, p in enumerate(plugins) if isinstance(p, dict) and p.get("name") == PLUGIN_NAME),
        None,
    )
    if existing_idx is not None:
        if plugins[existing_idx] == entry:
            return text, False
        plugins[existing_idx] = entry
        new_text = prefix + _serialize_plugins_array(plugins) + suffix
    else:
        array_text = text[len(prefix): len(text) - len(suffix)]
        close_idx = array_text.rfind("]")
        body = array_text[:close_idx].rstrip()
        entry_line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        last_line = body.rsplit("\n", 1)[-1]
        has_trailing_comment = body.endswith("*/") or _line_has_unquoted_comment(last_line)
        if plugins:
            if not has_trailing_comment and body.endswith(","):
                new_array = body + "\n" + entry_line + "\n]"
            elif not has_trailing_comment and body.endswith("}"):
                new_array = body + ",\n" + entry_line + "\n]"
            else:
                new_array = _serialize_plugins_array(plugins + [entry])
        else:
            new_array = "[\n" + entry_line + "\n]"
        new_text = prefix + new_array + suffix

    # تحقق ذاتي: يجب أن يبقى الملف قابلاً للتحليل وأن يحتوي السجل مرة واحدة فقط
    _, check_plugins, _ = parse_plugins_js(new_text)
    count = sum(1 for p in check_plugins if isinstance(p, dict) and p.get("name") == PLUGIN_NAME)
    if count != 1 or len(check_plugins) != len(plugins) + (0 if existing_idx is not None else 1):
        raise ValueError("فشل التحقق من سلامة plugins.js بعد التعديل")
    return new_text, True


def deploy_arabic_text_plugin(
    engine: EngineInfo,
    mode: str = "word",
    rtl_messages: bool = True,
) -> Tuple[List[str], List[str]]:
    """نشر ملف الإضافة وتسجيلها في js/plugins.js مع تتبع كامل للاسترجاع.

    يعيد (الملفات المكتوبة، التحذيرات). لا يرفع استثناءات عند فشل التحليل بل يتخطى بأمان.
    """
    warnings: List[str] = []
    written: List[str] = []
    src = get_plugin_source_path()
    if not os.path.isfile(src):
        warnings.append(f"ملف إضافة الحوار العربي غير موجود: {src}")
        return written, warnings

    js_dir = resolve_js_dir(engine)
    plugins_js = os.path.join(js_dir, "plugins.js")
    if not os.path.isfile(plugins_js):
        warnings.append(
            "لم يُعثر على js/plugins.js؛ تم تخطي إضافة إصلاح رسم الحوار العربي (قد تنفصل الحروف في صندوق الحوار)."
        )
        return written, warnings

    try:
        with open(plugins_js, "r", encoding="utf-8-sig") as f:
            original_text = f.read()
        new_text, changed = upsert_plugin_entry(
            original_text, build_plugin_entry(True, mode=mode, rtl_messages=rtl_messages)
        )
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        warnings.append(f"تعذر تحليل js/plugins.js بأمان ({exc})؛ تم تخطي إضافة إصلاح الحوار العربي دون تعديل.")
        return written, warnings

    plugins_dir = os.path.join(js_dir, "plugins")
    os.makedirs(plugins_dir, exist_ok=True)
    dst = os.path.join(plugins_dir, PLUGIN_FILENAME)
    BackupManager.track_target_before_write(engine.game_dir, dst)
    atomic_copy_file(src, dst)
    written.append(dst)

    if changed:
        BackupManager.track_target_before_write(engine.game_dir, plugins_js)
        atomic_write_text(plugins_js, new_text, encoding="utf-8", newline="")
    written.append(plugins_js)
    return written, warnings


def is_arabic_text_plugin_registered(plugins_js_path: str) -> bool:
    try:
        with open(plugins_js_path, "r", encoding="utf-8-sig") as f:
            _, plugins, _ = parse_plugins_js(f.read())
    except (OSError, ValueError):
        return False
    return any(isinstance(p, dict) and p.get("name") == PLUGIN_NAME and p.get("status") for p in plugins)
