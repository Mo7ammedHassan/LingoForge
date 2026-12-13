# -*- coding: utf-8 -*-
"""الواجهة الرسومية الحديثة (GUI) لأداة التعريب التلقائية LingoForge باستخدام Tkinter."""

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk
from typing import Any, Callable, Dict, List, Optional, Tuple

_ORIG_ASKYESNO = messagebox.askyesno

from core.backup import BackupManager, TransactionJournal
from core.fonts import list_available_arabic_fonts, validate_custom_font_arg
from core.models import PipelineReport
from core.pipeline import AutoTranslatorPipeline
from translators.glossary import ensure_game_glossary_template
from ui.theme import (
    CUSTOMIZABLE_COLOR_FIELDS,
    DEFAULT_THEME_NAME,
    THEMES,
    THEME_ORDER,
    ThemedButton,
    ThemedCheckbutton,
    apply_windows_titlebar_theme,
    build_stage_styles,
    configure_ttk_styles,
    enable_windows_dpi_awareness,
    get_theme_config_path,
    get_window_dpi_scale,
    load_bundled_ui_fonts,
    load_theme_config,
    resolve_palette,
    resolve_preview_font_family,
    save_theme_config,
)


def _lower_current_thread_priority() -> None:
    """خفض أولوية الخيط الخلفي على ويندوز لإبقاء واجهة المستخدم سلسة."""
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.SetThreadPriority(kernel32.GetCurrentThread(), -1)
    except Exception:
        pass


class TranslatorGUI:
    """النافذة الرئيسية لاختيار مجلد اللعبة، الفحص، التعريب التلقائي، والاسترجاع."""

    _STAGE_STYLES: Dict[str, Tuple[str, str, str, bool]] = {
        "idle": ("جاهز", "#64748b", "#eef2f7", False),
        "detect": ("اكتشاف المحرك", "#0284c7", "#e0f2fe", True),
        "scan": ("فحص الملفات", "#0284c7", "#e0f2fe", True),
        "select": ("تقييم المصادر", "#0284c7", "#e0f2fe", True),
        "glossary": ("القاموس", "#7c3aed", "#f3e8ff", True),
        "read": ("قراءة الملفات", "#0d9488", "#ccfbf1", True),
        "extract": ("استخراج النصوص", "#0f766e", "#ccfbf1", True),
        "translate": ("ترجمة", "#2563eb", "#dbeafe", False),
        "stage": ("تجهيز الملفات", "#d97706", "#fef3c7", True),
        "commit": ("تطبيق وحقن", "#d97706", "#fef3c7", True),
        "font": ("تحديث الخط", "#7c3aed", "#f3e8ff", True),
        "done": ("مكتمل", "#16a34a", "#dcfce7", False),
        "paused": ("متوقف مؤقتاً", "#ca8a04", "#fef9c3", False),
        "error": ("خطأ", "#dc2626", "#fee2e2", False),
    }

    _CUSTOM_FONT_LABEL = "خط مخصص من الجهاز..."
    _PREVIEW_SAMPLE_TEXT = "مرحباً بك في عالم اللعبة — استعد للمغامرة!"
    _DEFAULT_PATH_HINT = (
        "يمكنك اختيار المجلد الرئيسي للعبة أو أي مجلد داخلي — سيبحث البرنامج تلقائياً عن ملفات اللعبة واللغة."
    )

    def __init__(
        self,
        root: Optional[tk.Tk] = None,
        initial_game_dir: str = "",
        pipeline: Optional[AutoTranslatorPipeline] = None,
    ) -> None:
        self._owns_root = root is None
        if root is None:
            enable_windows_dpi_awareness()
        self.root = root if root is not None else tk.Tk()
        self._dpi_scale = get_window_dpi_scale(self.root)
        self.root.title("LingoForge — أداة التعريب التلقائية للألعاب")
        try:
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
        except tk.TclError:
            sw, sh = 1920, 1080
        win_w = min(self._s(960), max(820, sw - 60))
        win_h = min(self._s(760), max(620, sh - 80))
        min_w = min(self._s(820), max(640, sw - 80))
        min_h = min(self._s(620), max(500, sh - 100))
        self.root.geometry(f"{win_w}x{win_h}")
        self.root.minsize(min_w, min_h)

        self._ui_font = load_bundled_ui_fonts(self.root)
        self._theme_name, self._theme_overrides = load_theme_config()
        self._palette = resolve_palette(self._theme_name, self._theme_overrides)
        self._stage_styles = build_stage_styles(self._palette)
        self._current_stage = "idle"
        self._active_tab = "quick"
        self._log_expanded = True
        self._engine_supported_state: Optional[bool] = None
        self._backup_state_kind = "clean"
        self._has_active_backup = False
        self._translation_completed_dir: Optional[str] = None
        self._is_translating = False
        self._suppress_hint_reset = False
        self._game_dir_trace_id: Optional[str] = None
        self._theme_dialog: Optional[tk.Toplevel] = None
        self._last_game_picker_dialog: Optional[tk.Toplevel] = None
        self._style = ttk.Style(self.root)

        self._custom_pipeline = pipeline
        self._ui_queue: "queue.Queue[tuple]" = queue.Queue()
        self._is_busy = False
        self._closing = False
        self._worker_stage = "idle"
        self._poll_after_id: Optional[str] = None
        self._init_scan_after_id: Optional[str] = None
        self._cancel_event = threading.Event()
        self._progress_indeterminate = False
        self._active_scan_proc: Optional[subprocess.Popen] = None
        self._active_worker_proc: Optional[subprocess.Popen] = None
        self._active_bg_thread: Optional[threading.Thread] = None
        self.last_report: Optional[PipelineReport] = None

        self.game_dir_var = tk.StringVar(value=initial_game_dir)
        self.path_hint_var = tk.StringVar(value=self._DEFAULT_PATH_HINT)
        self.engine_label_var = tk.StringVar(value="—")
        self.arch_label_var = tk.StringVar(value="—")
        self.file_label_var = tk.StringVar(value="—")
        self.score_label_var = tk.StringVar(value="—")
        self.backup_label_var = tk.StringVar(value="—")
        self.header_engine_var = tk.StringVar(value="جاهز للفحص")
        self.card_score_badge_var = tk.StringVar(value="—")
        self.progress_pct_var = tk.StringVar(value="")
        self.theme_btn_var = tk.StringVar(value="")
        self.log_toggle_var = tk.StringVar(value="▾  السجل المباشر")

        self.shape_var = tk.BooleanVar(value=True)
        self.inject_var = tk.BooleanVar(value=True)
        self.rpgmaker_fix_var = tk.BooleanVar(value=True)
        self.deep_scan_var = tk.BooleanVar(value=True)
        self.clear_cache_var = tk.BooleanVar(value=False)
        self.use_glossary_var = tk.BooleanVar(
            value=getattr(pipeline, "use_glossary", True) if pipeline is not None else True
        )
        self.custom_glossary_var = tk.StringVar(
            value=(getattr(pipeline, "glossary_path", None) or "") if pipeline is not None else ""
        )
        self._font_options = list_available_arabic_fonts()
        default_font_label = (
            self._font_options[0]["display_name"]
            if self._font_options
            else self._CUSTOM_FONT_LABEL
        )
        default_font_desc = (
            self._font_options[0]["description"] if self._font_options else ""
        )
        self.font_choice_var = tk.StringVar(value=default_font_label)
        self.custom_font_path_var = tk.StringVar(value="")
        self.font_desc_var = tk.StringVar(value=default_font_desc)
        init_font = getattr(pipeline, "font_path", None) if pipeline is not None else None
        if init_font:
            matched = next(
                (
                    opt
                    for opt in self._font_options
                    if init_font.lower()
                    in (
                        opt["id"].lower(),
                        opt["display_name"].lower(),
                        opt["filename"].lower(),
                        opt["path"].lower(),
                    )
                ),
                None,
            )
            if matched is not None:
                self.font_choice_var.set(matched["display_name"])
                self.font_desc_var.set(matched["description"])
            else:
                self.font_choice_var.set(self._CUSTOM_FONT_LABEL)
                self.custom_font_path_var.set(init_font)
                self.font_desc_var.set(os.path.basename(init_font))
        self.stage_badge_var = tk.StringVar(value="جاهز")
        self.progress_text_var = tk.StringVar(value="جاهز — اختر مجلد اللعبة للبدء.")

        self._themed_buttons: List[ThemedButton] = []
        self._themed_checks: List[ThemedCheckbutton] = []
        self._build_widgets()
        self.apply_theme(self._theme_name, self._theme_overrides, persist=False)
        self._update_font_preview()
        try:
            self._game_dir_trace_id = self.game_dir_var.trace_add(
                "write", self._on_game_dir_changed
            )
        except Exception:
            self._game_dir_trace_id = None
        self._on_game_dir_changed()

        self.root.bind("<Destroy>", self._on_root_destroy, add="+")
        if self._owns_root:
            self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)
        self._poll_after_id = self.root.after(50, self._poll_queue)

        if initial_game_dir and os.path.isdir(initial_game_dir):
            self._init_scan_after_id = self.root.after(50, self.start_scan_async)

    # ------------------------------------------------------------------
    # بناء الواجهة الحديثة (RTL Flat-Modern Cards + 2 Tabs + Collapsible Log)
    # ------------------------------------------------------------------

    def _s(self, px: int) -> int:
        """تحويل القياس بالبكسل حسب معامل DPI للشاشة للحفاظ على تناسق المساحات."""
        return max(1, int(round(px * self._dpi_scale)))

    def _make_check(
        self,
        parent: tk.Misc,
        text: str,
        variable: tk.BooleanVar,
    ) -> ThemedCheckbutton:
        chk = ThemedCheckbutton(
            parent,
            text=text,
            variable=variable,
            palette=self._palette,
            font=(self._ui_font, 9),
            dpi_scale=self._dpi_scale,
        )
        self._themed_checks.append(chk)
        return chk

    def _make_btn(
        self,
        parent: tk.Misc,
        text: str = "",
        command: Optional[Callable[[], Any]] = None,
        variant: str = "secondary",
        **kwargs: Any,
    ) -> ThemedButton:
        if "padx" in kwargs:
            kwargs["padx"] = self._s(int(kwargs["padx"]))
        if "pady" in kwargs:
            kwargs["pady"] = self._s(int(kwargs["pady"]))
        btn = ThemedButton(
            parent,
            text=text,
            command=command,
            variant=variant,
            palette=self._palette,
            font=kwargs.pop("font", (self._ui_font, 9, "bold" if variant == "primary" else "normal")),
            **kwargs,
        )
        self._themed_buttons.append(btn)
        return btn

    def _make_card(self, parent: tk.Misc) -> tk.Frame:
        return tk.Frame(parent, bd=0, highlightthickness=1)

    def _build_widgets(self) -> None:
        ui = self._ui_font

        # 0. الشريط العلوي (Header Bar)
        self._header_bar = tk.Frame(self.root, padx=16, pady=10)
        self._header_bar.pack(fill=tk.X)
        self._header_divider = tk.Frame(self.root, height=1)
        self._header_divider.pack(fill=tk.X)

        # الجانب الأيمن: الشعار والعنوان
        brand_box = tk.Frame(self._header_bar)
        brand_box.pack(side=tk.RIGHT)
        self._brand_box = brand_box

        self._logo_badge = tk.Label(
            brand_box,
            text="LF",
            font=(ui, 10, "bold"),
            padx=8,
            pady=3,
        )
        self._logo_badge.pack(side=tk.RIGHT, padx=(8, 0))

        self._brand_title = tk.Label(
            brand_box,
            text="LingoForge",
            font=(ui, 13, "bold"),
        )
        self._brand_title.pack(side=tk.RIGHT, padx=(8, 0))

        self._brand_subtitle = tk.Label(
            brand_box,
            text="معرّب الألعاب التلقائي",
            font=(ui, 8),
            padx=8,
            pady=2,
        )
        self._brand_subtitle.pack(side=tk.RIGHT)

        # الجانب الأيسر: شارة المحرك + تبديل السمة + تخصيص الألوان
        tools_box = tk.Frame(self._header_bar)
        tools_box.pack(side=tk.LEFT)
        self._header_tools_box = tools_box

        self.customize_colors_btn = self._make_btn(
            tools_box,
            text="ألوان",
            command=self._open_theme_customizer_dialog,
            variant="ghost",
            font=(ui, 8),
            padx=9,
            pady=4,
        )
        self.customize_colors_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.theme_cycle_btn = self._make_btn(
            tools_box,
            textvariable=self.theme_btn_var,
            command=self.cycle_theme,
            variant="ghost",
            font=(ui, 8),
            padx=9,
            pady=4,
        )
        self.theme_cycle_btn.pack(side=tk.LEFT, padx=(0, 8))

        self._header_engine_pill = tk.Label(
            tools_box,
            textvariable=self.header_engine_var,
            font=(ui, 8, "bold"),
            padx=10,
            pady=4,
        )
        self._header_engine_pill.pack(side=tk.LEFT)

        # الحاوية الرئيسية
        self._main_frame = tk.Frame(self.root, padx=14, pady=12)
        self._main_frame.pack(fill=tk.BOTH, expand=True)

        # 1. بطاقة اختيار مجلد اللعبة (RTL: التسمية يميناً -> الإدخال -> استعراض -> فحص يساراً)
        self._path_card = self._make_card(self._main_frame)
        self._path_card.pack(fill=tk.X, pady=(0, 10))
        self._path_inner = tk.Frame(self._path_card, padx=12, pady=10)
        self._path_inner.pack(fill=tk.X)

        self._path_title_lbl = tk.Label(
            self._path_inner,
            text="مجلد اللعبة:",
            font=(ui, 10, "bold"),
            anchor="e",
        )
        self._path_title_lbl.pack(side=tk.RIGHT, padx=(10, 0))

        self._dir_entry_wrap = tk.Frame(self._path_inner, highlightthickness=1, padx=6, pady=4)
        self._dir_entry_wrap.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=(8, 0))

        self.dir_entry = tk.Entry(
            self._dir_entry_wrap,
            textvariable=self.game_dir_var,
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            font=(ui, 10),
        )
        self.dir_entry.pack(fill=tk.X, expand=True)

        self.browse_btn = self._make_btn(
            self._path_inner,
            text="استعراض...",
            command=self.browse_game_dir,
            variant="secondary",
            font=(ui, 9),
            padx=12,
            pady=5,
        )
        self.browse_btn.pack(side=tk.RIGHT, padx=(6, 0))

        self.scan_btn = self._make_btn(
            self._path_inner,
            text="فحص اللعبة",
            command=self.start_scan_async,
            variant="accent",
            font=(ui, 9, "bold"),
            padx=14,
            pady=5,
        )
        self.scan_btn.pack(side=tk.RIGHT)

        self._path_hint_lbl = tk.Label(
            self._path_card,
            textvariable=self.path_hint_var,
            font=(ui, 8),
            anchor="e",
            justify=tk.RIGHT,
            padx=12,
            pady=0,
        )
        self._path_hint_lbl.pack(fill=tk.X, pady=(0, 6))

        # 2. شريط بطاقات الملخص الذكية (4 بطاقات متساوية من اليمين إلى اليسار)
        self._summary_grid = tk.Frame(self._main_frame)
        self._summary_grid.pack(fill=tk.X, pady=(0, 10))
        for col in range(4):
            self._summary_grid.columnconfigure(col, weight=1, uniform="summary")

        # البطاقة 1 (أقصى اليمين — العمود 3): المحرك والمعمارية
        self._card_engine = self._make_card(self._summary_grid)
        self._card_engine.grid(row=0, column=3, sticky="nsew", padx=(6, 0))
        self._card_engine_in = tk.Frame(self._card_engine, padx=10, pady=8)
        self._card_engine_in.pack(fill=tk.BOTH, expand=True)
        self._card_engine_hdr = tk.Frame(self._card_engine_in)
        self._card_engine_hdr.pack(fill=tk.X)
        self._card_engine_title = tk.Label(
            self._card_engine_hdr, text="المحرك", font=(ui, 8, "bold"), anchor="e"
        )
        self._card_engine_title.pack(side=tk.RIGHT)
        self._engine_dot = tk.Label(self._card_engine_hdr, text="●", font=(ui, 9))
        self._engine_dot.pack(side=tk.LEFT)
        self._card_engine_val = tk.Label(
            self._card_engine_in,
            textvariable=self.engine_label_var,
            font=(ui, 10, "bold"),
            anchor="e",
            justify=tk.RIGHT,
        )
        self._card_engine_val.pack(fill=tk.X, pady=(3, 1))
        self._card_arch_val = tk.Label(
            self._card_engine_in,
            textvariable=self.arch_label_var,
            font=(ui, 8),
            anchor="e",
            justify=tk.RIGHT,
            wraplength=self._s(200),
        )
        self._card_arch_val.pack(fill=tk.X)

        # البطاقة 2 (العمود 2): مصدر النصوص الفائز
        self._card_file = self._make_card(self._summary_grid)
        self._card_file.grid(row=0, column=2, sticky="nsew", padx=4)
        self._card_file_in = tk.Frame(self._card_file, padx=10, pady=8)
        self._card_file_in.pack(fill=tk.BOTH, expand=True)
        self._card_file_hdr = tk.Frame(self._card_file_in)
        self._card_file_hdr.pack(fill=tk.X)
        self._card_file_title = tk.Label(
            self._card_file_hdr, text="مصدر النصوص", font=(ui, 8, "bold"), anchor="e"
        )
        self._card_file_title.pack(side=tk.RIGHT)
        self._score_pill = tk.Label(
            self._card_file_hdr,
            textvariable=self.card_score_badge_var,
            font=(ui, 8, "bold"),
            padx=6,
            pady=1,
        )
        self._score_pill.pack(side=tk.LEFT)
        self._card_file_val = tk.Label(
            self._card_file_in,
            textvariable=self.file_label_var,
            font=(ui, 9, "bold"),
            anchor="e",
            justify=tk.RIGHT,
            wraplength=self._s(200),
        )
        self._card_file_val.pack(fill=tk.X, pady=(3, 0))

        # البطاقة 3 (العمود 1): درجة الثقة والكمية
        self._card_score = self._make_card(self._summary_grid)
        self._card_score.grid(row=0, column=1, sticky="nsew", padx=4)
        self._card_score_in = tk.Frame(self._card_score, padx=10, pady=8)
        self._card_score_in.pack(fill=tk.BOTH, expand=True)
        self._card_score_title = tk.Label(
            self._card_score_in, text="الثقة والقابل للترجمة", font=(ui, 8, "bold"), anchor="e"
        )
        self._card_score_title.pack(fill=tk.X)
        self._card_score_val = tk.Label(
            self._card_score_in,
            textvariable=self.score_label_var,
            font=(ui, 9),
            anchor="e",
            justify=tk.RIGHT,
            wraplength=self._s(200),
        )
        self._card_score_val.pack(fill=tk.X, pady=(4, 0))

        # البطاقة 4 (أقصى اليسار — العمود 0): النسخ الاحتياطي والأمان
        self._card_backup = self._make_card(self._summary_grid)
        self._card_backup.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self._card_backup_in = tk.Frame(self._card_backup, padx=10, pady=8)
        self._card_backup_in.pack(fill=tk.BOTH, expand=True)
        self._card_backup_hdr = tk.Frame(self._card_backup_in)
        self._card_backup_hdr.pack(fill=tk.X)
        self._card_backup_title = tk.Label(
            self._card_backup_hdr, text="النسخ الاحتياطي", font=(ui, 8, "bold"), anchor="e"
        )
        self._card_backup_title.pack(side=tk.RIGHT)
        self._backup_dot = tk.Label(self._card_backup_hdr, text="●", font=(ui, 9))
        self._backup_dot.pack(side=tk.LEFT)
        self._card_backup_val = tk.Label(
            self._card_backup_in,
            textvariable=self.backup_label_var,
            font=(ui, 9),
            anchor="e",
            justify=tk.RIGHT,
            wraplength=self._s(200),
        )
        self._card_backup_val.pack(fill=tk.X, pady=(4, 0))

        # 3. منطقة العمل الرئيسية بنظام تبويبين (التعريب السريع / خيارات متقدمة وأدوات)
        self._workspace_card = self._make_card(self._main_frame)
        self._workspace_card.pack(fill=tk.X, pady=(0, 10))

        self._tab_bar = tk.Frame(self._workspace_card, padx=12)
        self._tab_bar.pack(fill=tk.X)
        self._tab_divider = tk.Frame(self._workspace_card, height=1)
        self._tab_divider.pack(fill=tk.X)

        self._tab_quick_wrap = tk.Frame(self._tab_bar)
        self._tab_quick_wrap.pack(side=tk.RIGHT, padx=(10, 0))
        self._tab_quick_btn = tk.Button(
            self._tab_quick_wrap,
            text="التعريب السريع",
            command=lambda: self._select_tab("quick"),
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            font=(ui, 9, "bold"),
            padx=10,
            pady=8,
        )
        self._tab_quick_btn.pack(fill=tk.X)
        self._tab_quick_ind = tk.Frame(self._tab_quick_wrap, height=2)
        self._tab_quick_ind.pack(fill=tk.X)

        self._tab_adv_wrap = tk.Frame(self._tab_bar)
        self._tab_adv_wrap.pack(side=tk.RIGHT)
        self._tab_adv_btn = tk.Button(
            self._tab_adv_wrap,
            text="خيارات متقدمة وأدوات",
            command=lambda: self._select_tab("advanced"),
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            font=(ui, 9),
            padx=10,
            pady=8,
        )
        self._tab_adv_btn.pack(fill=tk.X)
        self._tab_adv_ind = tk.Frame(self._tab_adv_wrap, height=2)
        self._tab_adv_ind.pack(fill=tk.X)

        self._tab_body = tk.Frame(self._workspace_card, padx=14, pady=12)
        self._tab_body.pack(fill=tk.X)

        # --- محتوى التبويب الأول: التعريب السريع ---
        self._quick_pane = tk.Frame(self._tab_body)
        self._quick_pane.pack(fill=tk.X)

        # صف الخط العربي + المعاينة الحية للخط
        font_row = tk.Frame(self._quick_pane)
        font_row.pack(fill=tk.X, pady=(0, 8))
        self._font_row = font_row

        self._font_lbl = tk.Label(font_row, text="الخط العربي:", font=(ui, 9, "bold"))
        self._font_lbl.pack(side=tk.RIGHT, padx=(8, 0))

        font_values = [opt["display_name"] for opt in self._font_options] + [
            self._CUSTOM_FONT_LABEL
        ]
        self.font_combo = ttk.Combobox(
            font_row,
            textvariable=self.font_choice_var,
            values=font_values,
            state="readonly",
            style="Modern.TCombobox",
            width=26,
        )
        self.font_combo.pack(side=tk.RIGHT, padx=(6, 0))
        self.font_combo.bind("<<ComboboxSelected>>", self._on_font_combo_selected)

        self.browse_font_btn = self._make_btn(
            font_row,
            text="ملف خط...",
            command=self.browse_custom_font,
            variant="secondary",
            font=(ui, 9),
            padx=10,
            pady=4,
        )
        self.browse_font_btn.pack(side=tk.RIGHT, padx=(8, 0))

        self._font_preview_box = tk.Frame(font_row, highlightthickness=1, padx=10, pady=4)
        self._font_preview_box.pack(side=tk.RIGHT, fill=tk.X, expand=True)
        self._font_preview_label = tk.Label(
            self._font_preview_box,
            text=self._PREVIEW_SAMPLE_TEXT,
            font=(ui, 11),
            anchor="e",
            justify=tk.RIGHT,
        )
        self._font_preview_label.pack(fill=tk.X, expand=True)

        self.font_desc_label = tk.Label(
            self._quick_pane,
            textvariable=self.font_desc_var,
            font=(ui, 8),
            anchor="e",
        )
        self.font_desc_label.pack(fill=tk.X, pady=(0, 8))

        # صف القاموس السريع
        quick_glossary_row = tk.Frame(self._quick_pane)
        quick_glossary_row.pack(fill=tk.X, pady=(0, 10))
        self._quick_glossary_row = quick_glossary_row

        self.glossary_chk = self._make_check(
            quick_glossary_row,
            text="تفعيل قاموس مصطلحات الألعاب (تصحيح القوائم وحماية الأسماء)",
            variable=self.use_glossary_var,
        )
        self.glossary_chk.pack(side=tk.RIGHT)

        self.open_game_glossary_btn = self._make_btn(
            quick_glossary_row,
            text="فتح / إنشاء قاموس اللعبة",
            command=self.open_or_create_game_glossary,
            variant="secondary",
            font=(ui, 9),
            padx=11,
            pady=4,
        )
        self.open_game_glossary_btn.pack(side=tk.LEFT)

        self._quick_divider = tk.Frame(self._quick_pane, height=1)
        self._quick_divider.pack(fill=tk.X, pady=(0, 10))

        # شريط التنفيذ الرئيسي (أخضر للتعريب يميناً، كهرماني للإيقاف، أحمر محدد للاسترجاع يساراً)
        actions_row = tk.Frame(self._quick_pane)
        actions_row.pack(fill=tk.X)
        self._quick_actions_row = actions_row

        self.translate_btn = self._make_btn(
            actions_row,
            text="▶   تعريب تلقائي كامل",
            command=self.start_translate_async,
            variant="primary",
            font=(ui, 10, "bold"),
            padx=18,
            pady=7,
        )
        self.translate_btn.pack(side=tk.RIGHT, padx=(8, 0))

        self.pause_btn = self._make_btn(
            actions_row,
            text="⏸   حفظ وإيقاف مؤقت",
            command=self.on_pause_click,
            variant="warning",
            state=tk.DISABLED,
            font=(ui, 9, "bold"),
            padx=14,
            pady=7,
        )
        self.pause_btn.pack(side=tk.RIGHT)

        self.rollback_btn = self._make_btn(
            actions_row,
            text="↺   استرجاع النسخة الأصلية (Rollback)",
            command=self.on_rollback_click,
            variant="danger",
            state=tk.DISABLED,
            font=(ui, 9, "bold"),
            padx=12,
            pady=7,
        )
        self.rollback_btn.pack(side=tk.LEFT)

        # شارة الاكتمال التعبيرية التي تحل محل أزرار التنفيذ بعد انتهاء التعريب بنجاح
        self._completed_banner = tk.Frame(
            actions_row,
            bd=0,
            highlightthickness=1,
            padx=self._s(12),
            pady=self._s(6),
        )
        self._completed_badge = tk.Label(
            self._completed_banner,
            text="✓ مكتمل",
            font=(ui, 9, "bold"),
            padx=self._s(10),
            pady=self._s(2),
        )
        self._completed_badge.pack(side=tk.RIGHT, padx=(self._s(10), 0))
        self._completed_label = tk.Label(
            self._completed_banner,
            text="تم تعريب اللعبة بنجاح — جاهزة للتشغيل",
            font=(ui, 9, "bold"),
            anchor="e",
            justify=tk.RIGHT,
        )
        self._completed_label.pack(side=tk.RIGHT, fill=tk.X, expand=True)

        # --- محتوى التبويب الثاني: خيارات متقدمة وأدوات ---
        self._adv_pane = tk.Frame(self._tab_body)

        self._adv_opts_title = tk.Label(
            self._adv_pane,
            text="خيارات المعالجة والمحركات",
            font=(ui, 9, "bold"),
            anchor="e",
        )
        self._adv_opts_title.pack(fill=tk.X, pady=(0, 4))

        self.shape_chk = self._make_check(
            self._adv_pane,
            text="تشبيك الحروف العربية وعكس الاتجاه (Visual BiDi — مناسب لمحركات LTR)",
            variable=self.shape_var,
        )
        self.shape_chk.pack(anchor="e", pady=2)

        self.inject_chk = self._make_check(
            self._adv_pane,
            text="بناء وحقن دعم الخط العربي وقت التشغيل (عند توفره للمحرك)",
            variable=self.inject_var,
        )
        self.inject_chk.pack(anchor="e", pady=2)

        self.rpgmaker_fix_chk = self._make_check(
            self._adv_pane,
            text="RPG Maker: رسم الحوار العربي متصلاً بدل حرفاً حرفاً (إضافة JS قابلة للاسترجاع)",
            variable=self.rpgmaker_fix_var,
        )
        self.rpgmaker_fix_chk.pack(anchor="e", pady=2)

        self.deep_scan_chk = self._make_check(
            self._adv_pane,
            text="فحص عميق ذكي لمصادر Unity (الأصول والمشاهد وAddressables — سريع بالفهارس)",
            variable=self.deep_scan_var,
        )
        self.deep_scan_chk.pack(anchor="e", pady=(2, 8))

        # صف القاموس الإضافي
        adv_glossary_row = tk.Frame(self._adv_pane)
        adv_glossary_row.pack(fill=tk.X, pady=(0, 10))
        self._adv_glossary_row = adv_glossary_row

        self._glossary_lbl = tk.Label(
            adv_glossary_row, text="قاموس إضافي (JSON):", font=(ui, 9)
        )
        self._glossary_lbl.pack(side=tk.RIGHT, padx=(8, 0))

        self._glossary_entry_wrap = tk.Frame(
            adv_glossary_row, highlightthickness=1, padx=6, pady=3
        )
        self._glossary_entry_wrap.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=(6, 0))

        self.glossary_entry = tk.Entry(
            self._glossary_entry_wrap,
            textvariable=self.custom_glossary_var,
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            font=(ui, 9),
        )
        self.glossary_entry.pack(fill=tk.X, expand=True)

        self.browse_glossary_btn = self._make_btn(
            adv_glossary_row,
            text="اختيار ملف...",
            command=self.browse_custom_glossary,
            variant="secondary",
            font=(ui, 9),
            padx=10,
            pady=4,
        )
        self.browse_glossary_btn.pack(side=tk.RIGHT, padx=(6, 0))

        self.clear_glossary_btn = self._make_btn(
            adv_glossary_row,
            text="مسح",
            command=self.clear_custom_glossary,
            variant="ghost",
            font=(ui, 9),
            padx=10,
            pady=4,
        )
        self.clear_glossary_btn.pack(side=tk.RIGHT)

        self._adv_divider = tk.Frame(self._adv_pane, height=1)
        self._adv_divider.pack(fill=tk.X, pady=(0, 8))

        # صف أدوات الصيانة الثانوية
        adv_tools_row = tk.Frame(self._adv_pane)
        adv_tools_row.pack(fill=tk.X)
        self._adv_tools_row = adv_tools_row

        self.update_font_btn = self._make_btn(
            adv_tools_row,
            text="تحديث الخط العربي",
            command=self.on_update_font_click,
            variant="secondary",
            font=(ui, 9),
            padx=12,
            pady=5,
        )
        self.update_font_btn.pack(side=tk.RIGHT, padx=(8, 0))

        self.captured_btn = self._make_btn(
            adv_tools_row,
            text="ترجمة النصوص الملتقطة",
            command=self.on_translate_captured_click,
            variant="secondary",
            font=(ui, 9),
            padx=12,
            pady=5,
        )
        self.captured_btn.pack(side=tk.RIGHT)

        self.delete_cache_btn = self._make_btn(
            adv_tools_row,
            text="حذف الكاش",
            command=self.on_delete_cache_click,
            variant="danger",
            font=(ui, 9),
            padx=12,
            pady=5,
        )
        self.delete_cache_btn.pack(side=tk.LEFT)

        # 4. شريط النشاط المباشر والتقدم
        self._prog_frame = tk.Frame(self._main_frame)
        self._prog_frame.pack(fill=tk.X, pady=(0, 8))

        self.activity_bar = tk.Frame(
            self._prog_frame, bd=0, highlightthickness=1, padx=10, pady=6
        )
        self.activity_bar.pack(fill=tk.X, pady=(0, 6))

        self.stage_badge_label = tk.Label(
            self.activity_bar,
            textvariable=self.stage_badge_var,
            font=(ui, 9, "bold"),
            fg="#FFFFFF",
            bg="#64748B",
            padx=10,
            pady=2,
        )
        self.stage_badge_label.pack(side=tk.RIGHT, padx=(10, 0))

        self.progress_status_label = tk.Label(
            self.activity_bar,
            textvariable=self.progress_text_var,
            font=(ui, 9),
            anchor="e",
            justify=tk.RIGHT,
        )
        self.progress_status_label.pack(side=tk.RIGHT, fill=tk.X, expand=True)

        self.progress_pct_label = tk.Label(
            self.activity_bar,
            textvariable=self.progress_pct_var,
            font=(ui, 9, "bold"),
            padx=6,
        )
        self.progress_pct_label.pack(side=tk.LEFT)

        self.progress_bar = ttk.Progressbar(
            self._prog_frame,
            mode="determinate",
            maximum=100,
            value=0,
            style="Modern.Horizontal.TProgressbar",
        )
        self.progress_bar.pack(fill=tk.X)

        # 5. السجل المباشر الملوّن والقابل للطي
        self._log_card = self._make_card(self._main_frame)
        self._log_card.pack(fill=tk.BOTH, expand=True)

        self._log_header = tk.Frame(self._log_card, padx=10, pady=6)
        self._log_header.pack(fill=tk.X)

        self._log_toggle_btn = tk.Button(
            self._log_header,
            textvariable=self.log_toggle_var,
            command=self._toggle_log_panel,
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            font=(ui, 9, "bold"),
            padx=4,
            pady=2,
        )
        self._log_toggle_btn.pack(side=tk.RIGHT)

        self.clear_log_btn = self._make_btn(
            self._log_header,
            text="مسح",
            command=self.clear_log,
            variant="ghost",
            font=(ui, 8),
            padx=10,
            pady=2,
        )
        self.clear_log_btn.pack(side=tk.LEFT)

        self.copy_log_btn = self._make_btn(
            self._log_header,
            text="نسخ السجل",
            command=self.copy_log,
            variant="ghost",
            font=(ui, 8),
            padx=10,
            pady=2,
        )
        self.copy_log_btn.pack(side=tk.LEFT, padx=(0, 6))

        self._log_divider = tk.Frame(self._log_card, height=1)
        self._log_divider.pack(fill=tk.X)

        self._log_body = tk.Frame(self._log_card, padx=2, pady=2)
        self._log_body.pack(fill=tk.BOTH, expand=True)

        self._log_scroll = ttk.Scrollbar(
            self._log_body, orient=tk.VERTICAL, style="Modern.Vertical.TScrollbar"
        )
        self._log_scroll.pack(side=tk.LEFT, fill=tk.Y)

        self.log_text = tk.Text(
            self._log_body,
            height=11,
            wrap=tk.WORD,
            state=tk.DISABLED,
            font=("Consolas", 9),
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            padx=10,
            pady=8,
            yscrollcommand=self._log_scroll.set,
        )
        self.log_text.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)
        self._log_scroll.configure(command=self.log_text.yview)

    # ------------------------------------------------------------------
    # إدارة التبويبات وطي السجل والمعاينة الحية للخط
    # ------------------------------------------------------------------

    def _select_tab(self, tab_name: str) -> None:
        self._active_tab = "advanced" if tab_name == "advanced" else "quick"
        if self._active_tab == "quick":
            self._adv_pane.pack_forget()
            self._quick_pane.pack(fill=tk.X)
        else:
            self._quick_pane.pack_forget()
            self._adv_pane.pack(fill=tk.X)
        self._sync_tab_styles()

    def _sync_tab_styles(self) -> None:
        p = self._palette
        ui = self._ui_font
        is_quick = self._active_tab == "quick"
        self._tab_quick_btn.configure(
            bg=p["surface"],
            fg=p["accent"] if is_quick else p["text_muted"],
            activebackground=p["surface_hover"],
            activeforeground=p["text"],
            font=(ui, 9, "bold" if is_quick else "normal"),
        )
        self._tab_quick_ind.configure(bg=p["accent"] if is_quick else p["surface"])

        self._tab_adv_btn.configure(
            bg=p["surface"],
            fg=p["accent"] if not is_quick else p["text_muted"],
            activebackground=p["surface_hover"],
            activeforeground=p["text"],
            font=(ui, 9, "bold" if not is_quick else "normal"),
        )
        self._tab_adv_ind.configure(bg=p["accent"] if not is_quick else p["surface"])

    def _toggle_log_panel(self) -> None:
        self._log_expanded = not self._log_expanded
        if self._log_expanded:
            self._log_divider.pack(fill=tk.X)
            self._log_body.pack(fill=tk.BOTH, expand=True)
            self._log_card.pack_configure(fill=tk.BOTH, expand=True)
            self.log_toggle_var.set("▾  السجل المباشر")
        else:
            self._log_body.pack_forget()
            self._log_divider.pack_forget()
            self._log_card.pack_configure(fill=tk.X, expand=False)
            self.log_toggle_var.set("▸  السجل المباشر")

    def _update_font_preview(self) -> None:
        selected = self.get_selected_font_path()
        fam = resolve_preview_font_family(selected, self._ui_font, root=self.root)
        try:
            self._font_preview_label.configure(font=(fam, 11))
        except tk.TclError:
            self._font_preview_label.configure(font=(self._ui_font, 11))

    # ------------------------------------------------------------------
    # نظام السمات والألوان القابل للتغيير بسلاسة
    # ------------------------------------------------------------------

    def apply_theme(
        self,
        theme_name: Optional[str] = None,
        overrides: Optional[Dict[str, str]] = None,
        persist: bool = False,
    ) -> None:
        """تطبيق السمة والألوان على كل عناصر الواجهة فوراً دون إعادة تشغيل."""
        if theme_name is not None:
            self._theme_name = theme_name if theme_name in THEMES else DEFAULT_THEME_NAME
        if overrides is not None:
            self._theme_overrides = dict(overrides)

        self._palette = resolve_palette(self._theme_name, self._theme_overrides)
        self._stage_styles = build_stage_styles(self._palette)
        p = self._palette

        if persist:
            save_theme_config(self._theme_name, self._theme_overrides)

        label_text = str(p.get("label", self._theme_name)).split("(")[0].strip()
        self.theme_btn_var.set(f"المظهر: {label_text}")

        configure_ttk_styles(self.root, self._style, p, self._ui_font, dpi_scale=self._dpi_scale)
        apply_windows_titlebar_theme(self.root, bool(p.get("is_dark", True)))

        try:
            self.root.configure(bg=p["bg"])
        except tk.TclError:
            pass

        # الشريط العلوي
        self._header_bar.configure(bg=p["header_bg"])
        self._header_divider.configure(bg=p["border"])
        self._brand_box.configure(bg=p["header_bg"])
        self._header_tools_box.configure(bg=p["header_bg"])
        self._logo_badge.configure(bg=p["primary"], fg=p["on_primary"])
        self._brand_title.configure(bg=p["header_bg"], fg=p["text"])
        self._brand_subtitle.configure(bg=p["surface"], fg=p["text_muted"])
        self._header_engine_pill.configure(
            bg=p["badge_engine_bg"], fg=p["badge_engine_fg"]
        )

        self._main_frame.configure(bg=p["bg"])

        # بطاقة المسار
        self._path_card.configure(bg=p["surface"], highlightbackground=p["border"], highlightcolor=p["border"])
        self._path_inner.configure(bg=p["surface"])
        self._path_title_lbl.configure(bg=p["surface"], fg=p["text"])
        self._path_hint_lbl.configure(bg=p["surface"], fg=p["text_muted"])
        self._dir_entry_wrap.configure(
            bg=p["inset"],
            highlightbackground=p["border"],
            highlightcolor=p["accent"],
        )
        self.dir_entry.configure(
            bg=p["inset"],
            fg=p["text"],
            insertbackground=p["accent"],
            selectbackground=p["accent"],
            selectforeground=p["on_accent"],
        )

        # بطاقات الملخص الـ 4
        self._summary_grid.configure(bg=p["bg"])
        for card, inner in (
            (self._card_engine, self._card_engine_in),
            (self._card_file, self._card_file_in),
            (self._card_score, self._card_score_in),
            (self._card_backup, self._card_backup_in),
        ):
            card.configure(bg=p["surface"], highlightbackground=p["border"], highlightcolor=p["border"])
            inner.configure(bg=p["surface"])

        self._card_engine_hdr.configure(bg=p["surface"])
        self._card_engine_title.configure(bg=p["surface"], fg=p["text_muted"])
        self._card_engine_val.configure(bg=p["surface"], fg=p["text"])
        self._card_arch_val.configure(bg=p["surface"], fg=p["text_muted"])

        self._card_file_hdr.configure(bg=p["surface"])
        self._card_file_title.configure(bg=p["surface"], fg=p["text_muted"])
        self._score_pill.configure(bg=p["accent_bg"], fg=p["accent"])
        self._card_file_val.configure(bg=p["surface"], fg=p["text"])

        self._card_score_title.configure(bg=p["surface"], fg=p["text_muted"])
        self._card_score_val.configure(bg=p["surface"], fg=p["text_secondary"])

        self._card_backup_hdr.configure(bg=p["surface"])
        self._card_backup_title.configure(bg=p["surface"], fg=p["text_muted"])
        self._card_backup_val.configure(bg=p["surface"], fg=p["text_secondary"])

        self._sync_status_dots()

        # منطقة التبويبات والخيارات
        self._workspace_card.configure(bg=p["surface"], highlightbackground=p["border"], highlightcolor=p["border"])
        self._tab_bar.configure(bg=p["surface"])
        self._tab_quick_wrap.configure(bg=p["surface"])
        self._tab_adv_wrap.configure(bg=p["surface"])
        self._tab_divider.configure(bg=p["border"])
        self._tab_body.configure(bg=p["surface"])
        self._sync_tab_styles()

        for pane in (
            self._quick_pane,
            self._font_row,
            self._quick_glossary_row,
            self._quick_actions_row,
            self._adv_pane,
            self._adv_glossary_row,
            self._adv_tools_row,
        ):
            pane.configure(bg=p["surface"])

        self._font_lbl.configure(bg=p["surface"], fg=p["text"])
        self._font_preview_box.configure(
            bg=p["inset"],
            highlightbackground=p["border"],
            highlightcolor=p["border"],
        )
        self._font_preview_label.configure(bg=p["inset"], fg=p["text"])
        self.font_desc_label.configure(bg=p["surface"], fg=p["text_muted"])
        self._quick_divider.configure(bg=p["border"])
        self._completed_banner.configure(
            bg=p["success_bg"],
            highlightbackground=p["success_border"],
            highlightcolor=p["success_border"],
        )
        self._completed_badge.configure(bg=p["success"], fg="#FFFFFF")
        self._completed_label.configure(bg=p["success_bg"], fg=p["success_fg"])

        self._adv_opts_title.configure(bg=p["surface"], fg=p["text"])
        self._glossary_lbl.configure(bg=p["surface"], fg=p["text_secondary"])
        self._glossary_entry_wrap.configure(
            bg=p["inset"],
            highlightbackground=p["border"],
            highlightcolor=p["accent"],
        )
        self.glossary_entry.configure(
            bg=p["inset"],
            fg=p["text"],
            insertbackground=p["accent"],
            selectbackground=p["accent"],
            selectforeground=p["on_accent"],
        )
        self._adv_divider.configure(bg=p["border"])

        # شريط التقدم
        self._prog_frame.configure(bg=p["bg"])
        self.activity_bar.configure(highlightbackground=p["border"], highlightcolor=p["border"])
        self._set_activity_status(
            self._current_stage,
            self.progress_text_var.get(),
            progress_value=None if self._progress_indeterminate else int(float(self.progress_bar["value"])),
        )

        # السجل المباشر
        self._log_card.configure(bg=p["inset"], highlightbackground=p["border"], highlightcolor=p["border"])
        self._log_header.configure(bg=p["surface_alt"])
        self._log_toggle_btn.configure(
            bg=p["surface_alt"],
            fg=p["text"],
            activebackground=p["surface_hover"],
            activeforeground=p["text"],
        )
        self._log_divider.configure(bg=p["border"])
        self._log_body.configure(bg=p["inset"])
        self.log_text.configure(
            bg=p["inset"],
            fg=p["text_secondary"],
            insertbackground=p["text"],
            selectbackground=p["accent"],
            selectforeground=p["on_accent"],
        )
        self.log_text.tag_configure("log_header", foreground=p["log_header"], font=("Consolas", 9, "bold"))
        self.log_text.tag_configure("log_info", foreground=p["log_info"])
        self.log_text.tag_configure("log_success", foreground=p["log_success"])
        self.log_text.tag_configure("log_warning", foreground=p["log_warning"])
        self.log_text.tag_configure("log_error", foreground=p["log_error"], font=("Consolas", 9, "bold"))
        self.log_text.tag_configure("log_muted", foreground=p["log_muted"])

        # تحديث جميع الأزرار ومربعات الاختيار المنسّقة
        alive_buttons: List[ThemedButton] = []
        for btn in self._themed_buttons:
            try:
                if btn.winfo_exists():
                    btn.apply_theme(p)
                    alive_buttons.append(btn)
            except tk.TclError:
                pass
        self._themed_buttons = alive_buttons

        alive_checks: List[ThemedCheckbutton] = []
        for chk in self._themed_checks:
            try:
                if chk.winfo_exists():
                    chk.apply_theme(p)
                    alive_checks.append(chk)
            except tk.TclError:
                pass
        self._themed_checks = alive_checks

    def _sync_status_dots(self) -> None:
        p = self._palette
        if self._engine_supported_state is True:
            eng_dot_color = p["success"]
        elif self._engine_supported_state is False:
            eng_dot_color = p["danger"]
        else:
            eng_dot_color = p["text_muted"]
        self._engine_dot.configure(bg=p["surface"], fg=eng_dot_color)

        if self._backup_state_kind == "ok":
            bkp_dot_color = p["success"]
        elif self._backup_state_kind == "warn":
            bkp_dot_color = p["warning"]
        else:
            bkp_dot_color = p["text_muted"]
        self._backup_dot.configure(bg=p["surface"], fg=bkp_dot_color)

    def cycle_theme(self) -> None:
        """التبديل السلس بين القوالب الأربعة وحفظ الاختيار."""
        try:
            idx = THEME_ORDER.index(self._theme_name)
            next_name = THEME_ORDER[(idx + 1) % len(THEME_ORDER)]
        except ValueError:
            next_name = DEFAULT_THEME_NAME
        self.apply_theme(next_name, overrides={}, persist=True)

    def _open_theme_customizer_dialog(self) -> None:
        """نافذة بسيطة لتبديل القالب أو تعديل الألوان الأساسية لحظياً."""
        if self._theme_dialog is not None:
            try:
                if self._theme_dialog.winfo_exists():
                    self._theme_dialog.lift()
                    self._theme_dialog.focus_set()
                    return
            except tk.TclError:
                pass

        p = self._palette
        ui = self._ui_font
        dlg = tk.Toplevel(self.root)
        self._theme_dialog = dlg
        dlg.title("تخصيص المظهر والألوان")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.configure(bg=p["bg"])
        apply_windows_titlebar_theme(dlg, bool(p.get("is_dark", True)))

        body = tk.Frame(dlg, bg=p["bg"], padx=self._s(16), pady=self._s(14))
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            body,
            text="اختر مظهراً جاهزاً أو عدّل أي لون وشاهده مباشرة:",
            bg=p["bg"],
            fg=p["text"],
            font=(ui, 10, "bold"),
            anchor="e",
        ).pack(fill=tk.X, pady=(0, 10))

        # 1. بطاقات القوالب الجاهزة
        presets_frame = tk.Frame(body, bg=p["bg"])
        presets_frame.pack(fill=tk.X, pady=(0, 12))
        for col in range(2):
            presets_frame.columnconfigure(col, weight=1, uniform="preset")

        def _refresh_dialog_colors() -> None:
            cp = self._palette
            dlg.configure(bg=cp["bg"])
            body.configure(bg=cp["bg"])
            apply_windows_titlebar_theme(dlg, bool(cp.get("is_dark", True)))
            for key, swatch in swatch_buttons.items():
                swatch.configure(bg=cp[key], highlightbackground=cp["border_strong"])
                hex_labels[key].configure(text=cp[key], bg=cp["surface"], fg=cp["text_muted"])

        def _choose_preset(name: str) -> None:
            self.apply_theme(name, overrides={}, persist=True)
            _refresh_dialog_colors()

        for idx, tname in enumerate(THEME_ORDER):
            spec = THEMES[tname]
            btn = ThemedButton(
                presets_frame,
                text=str(spec["label"]),
                command=lambda n=tname: _choose_preset(n),
                variant="secondary",
                palette=p,
                font=(ui, 9),
                padx=10,
                pady=6,
            )
            btn.grid(row=idx // 2, column=1 - (idx % 2), sticky="ew", padx=4, pady=4)
            self._themed_buttons.append(btn)

        # 2. مربعات الألوان الأساسية القابلة للنقر
        swatches_card = tk.Frame(
            body, bg=p["surface"], highlightthickness=1, highlightbackground=p["border"], padx=self._s(12), pady=self._s(10)
        )
        swatches_card.pack(fill=tk.X, pady=(0, 12))

        swatch_buttons: Dict[str, tk.Button] = {}
        hex_labels: Dict[str, tk.Label] = {}

        def _pick_color(key: str, title: str) -> None:
            initial = self._palette.get(key, "#0F172A")
            picked = colorchooser.askcolor(color=initial, title=f"اختر {title}", parent=dlg)
            if picked and picked[1]:
                new_hex = str(picked[1]).upper()
                new_ov = dict(self._theme_overrides)
                new_ov[key] = new_hex
                self.apply_theme(self._theme_name, overrides=new_ov, persist=True)
                _refresh_dialog_colors()

        for key, ar_label in CUSTOMIZABLE_COLOR_FIELDS:
            row = tk.Frame(swatches_card, bg=p["surface"])
            row.pack(fill=tk.X, pady=4)
            tk.Label(
                row, text=ar_label, bg=p["surface"], fg=p["text"], font=(ui, 9), anchor="e"
            ).pack(side=tk.RIGHT)
            sw = tk.Button(
                row,
                text="",
                width=4,
                relief=tk.FLAT,
                bd=0,
                highlightthickness=1,
                highlightbackground=p["border_strong"],
                bg=p[key],
                cursor="hand2",
                command=lambda k=key, lbl=ar_label: _pick_color(k, lbl),
            )
            sw.pack(side=tk.LEFT, padx=(0, 8))
            swatch_buttons[key] = sw
            hlbl = tk.Label(
                row,
                text=p[key],
                bg=p["surface"],
                fg=p["text_muted"],
                font=("Consolas", 9),
            )
            hlbl.pack(side=tk.LEFT, padx=(0, 8))
            hex_labels[key] = hlbl

        # 3. أزرار التحكم السفلية
        footer = tk.Frame(body, bg=p["bg"])
        footer.pack(fill=tk.X)

        def _reset_default() -> None:
            self.apply_theme(DEFAULT_THEME_NAME, overrides={}, persist=True)
            _refresh_dialog_colors()

        def _open_json() -> None:
            cfg_path = get_theme_config_path()
            if not os.path.isfile(cfg_path):
                save_theme_config(self._theme_name, self._theme_overrides, cfg_path)
            self._open_file_in_os(cfg_path)

        close_btn = ThemedButton(
            footer, text="إغلاق", command=dlg.destroy, variant="primary", palette=p, font=(ui, 9, "bold")
        )
        close_btn.pack(side=tk.LEFT)
        self._themed_buttons.append(close_btn)

        reset_btn = ThemedButton(
            footer, text="استعادة الافتراضي", command=_reset_default, variant="secondary", palette=p, font=(ui, 9)
        )
        reset_btn.pack(side=tk.RIGHT, padx=(6, 0))
        self._themed_buttons.append(reset_btn)

        json_btn = ThemedButton(
            footer, text="فتح ui_theme.json", command=_open_json, variant="ghost", palette=p, font=(ui, 9)
        )
        json_btn.pack(side=tk.RIGHT)
        self._themed_buttons.append(json_btn)

        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.update_idletasks()
        try:
            rx = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - dlg.winfo_width()) // 2)
            ry = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - dlg.winfo_height()) // 2)
            dlg.geometry(f"+{rx}+{ry}")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # إدارة الخطوط وإعدادات Pipeline
    # ------------------------------------------------------------------

    def get_selected_font_path(self) -> Optional[str]:
        """إرجاع معرّف الخط المدمج المختار أو مسار ملف الخط المخصص."""
        choice = self.font_choice_var.get().strip()
        if choice == self._CUSTOM_FONT_LABEL:
            custom_p = self.custom_font_path_var.get().strip()
            return custom_p or None
        for opt in self._font_options:
            if opt["display_name"] == choice:
                return opt["id"]
        return None

    def _on_font_combo_selected(self, _event=None) -> None:
        choice = self.font_choice_var.get().strip()
        if choice == self._CUSTOM_FONT_LABEL:
            if not self.custom_font_path_var.get().strip():
                chosen = self.browse_custom_font()
                if not chosen and self._font_options:
                    self.font_choice_var.set(self._font_options[0]["display_name"])
                    self.font_desc_var.set(self._font_options[0]["description"])
            else:
                self.font_desc_var.set(
                    os.path.basename(self.custom_font_path_var.get().strip())
                )
            self._update_font_preview()
            return
        self.custom_font_path_var.set("")
        for opt in self._font_options:
            if opt["display_name"] == choice:
                self.font_desc_var.set(opt["description"])
                self.append_log(f"[الخط] تم اختيار الخط: {opt['display_name']}")
                break
        self._update_font_preview()

    def browse_custom_font(self) -> Optional[str]:
        """اختيار ملف خط عربي مخصص (TTF/OTF) من جهاز المستخدم."""
        current = self.custom_font_path_var.get().strip()
        initial_dir = os.path.dirname(current) if current and os.path.exists(current) else None
        chosen = filedialog.askopenfilename(
            title="اختر ملف الخط العربي (TTF / OTF)",
            initialdir=initial_dir,
            filetypes=[("Font Files", "*.ttf *.otf"), ("All Files", "*.*")],
        )
        if chosen:
            ok_font, err_font = validate_custom_font_arg(chosen)
            if not ok_font:
                messagebox.showerror("خط عربي غير صالح", err_font or "ملف الخط المحدد غير صالح.")
                return None
            self.custom_font_path_var.set(chosen)
            self.font_choice_var.set(self._CUSTOM_FONT_LABEL)
            self.font_desc_var.set(os.path.basename(chosen))
            self.append_log(f"[الخط] تم اختيار خط مخصص: {chosen}")
            self._update_font_preview()
            return chosen
        return None

    def _snapshot_pipeline_config(self) -> Dict[str, object]:
        """التقاط نسخة عادية من إعدادات الواجهة على الخيط الرئيسي فقط دون لمس tk.Variable في الخلفية."""
        return {
            "shape_arabic": bool(self.shape_var.get()),
            "inject": bool(self.inject_var.get()),
            "rpgmaker_text_fix": bool(self.rpgmaker_fix_var.get()),
            "deep_scan": bool(self.deep_scan_var.get()),
            "use_glossary": bool(self.use_glossary_var.get()),
            "clear_cache": bool(self.clear_cache_var.get()),
            "glossary_path": self.custom_glossary_var.get().strip() or None,
            "font_path": self.get_selected_font_path(),
        }

    def _build_pipeline_from_snapshot(
        self, cfg: Dict[str, object]
    ) -> AutoTranslatorPipeline:
        shape_flag = bool(cfg["shape_arabic"])
        use_glossary = bool(cfg["use_glossary"])
        custom_glossary = cfg["glossary_path"]
        selected_font = cfg["font_path"]
        engine_options: Dict[str, object] = {
            "rpgmaker_text_fix": bool(cfg["rpgmaker_text_fix"]),
            "deep_scan": bool(cfg["deep_scan"]),
        }
        if selected_font:
            engine_options["font_path"] = selected_font
        if self._custom_pipeline is not None:
            self._custom_pipeline.shape_arabic = shape_flag
            self._custom_pipeline.use_glossary = use_glossary
            self._custom_pipeline.glossary_path = custom_glossary  # type: ignore[assignment]
            self._custom_pipeline.font_path = selected_font  # type: ignore[assignment]
            if isinstance(getattr(self._custom_pipeline, "engine_options", None), dict):
                self._custom_pipeline.engine_options.update(engine_options)
            return self._custom_pipeline
        return AutoTranslatorPipeline(
            shape_arabic=shape_flag,
            engine_options=engine_options,
            use_glossary=use_glossary,
            glossary_path=custom_glossary,  # type: ignore[arg-type]
            font_path=selected_font,  # type: ignore[arg-type]
        )

    def _get_pipeline(self) -> AutoTranslatorPipeline:
        return self._build_pipeline_from_snapshot(self._snapshot_pipeline_config())

    def _is_translation_completed_for_current_dir(self) -> bool:
        if not self._translation_completed_dir:
            return False
        target = self.game_dir_var.get().strip()
        if not target:
            return False
        try:
            return os.path.abspath(target) == self._translation_completed_dir
        except OSError:
            return False

    def _sync_action_buttons_state(self) -> None:
        """مزامنة حالة أزرار التنفيذ والاكتمال والاسترجاع مع حالة اللعبة الحالية."""
        try:
            if not self.root.winfo_exists():
                return
        except tk.TclError:
            return

        completed = (not self._is_busy) and self._is_translation_completed_for_current_dir()
        if completed:
            if self.translate_btn.winfo_manager():
                self.translate_btn.pack_forget()
            if self.pause_btn.winfo_manager():
                self.pause_btn.pack_forget()
            self.translate_btn.configure(state=tk.DISABLED)
            self.pause_btn.configure(state=tk.DISABLED)
            if not self._completed_banner.winfo_manager():
                self._completed_banner.pack(
                    side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=(self._s(10), 0)
                )
        else:
            if self._completed_banner.winfo_manager():
                self._completed_banner.pack_forget()
            if not self.translate_btn.winfo_manager():
                self.translate_btn.pack(side=tk.RIGHT, padx=(8, 0))
            if not self.pause_btn.winfo_manager():
                self.pause_btn.pack(side=tk.RIGHT)
            self.translate_btn.configure(state=tk.DISABLED if self._is_busy else tk.NORMAL)
            self.pause_btn.configure(
                state=tk.NORMAL if (self._is_busy and self._is_translating) else tk.DISABLED
            )

        can_rollback = (not self._is_busy) and bool(self._has_active_backup)
        self.rollback_btn.configure(state=tk.NORMAL if can_rollback else tk.DISABLED)

    def _on_game_dir_changed(self, *_args: Any) -> None:
        if self._closing:
            return
        if not self._suppress_hint_reset:
            self.path_hint_var.set(self._DEFAULT_PATH_HINT)
        target = self.game_dir_var.get().strip()
        if target:
            try:
                abs_t = os.path.abspath(target)
                norm = os.path.dirname(abs_t) if os.path.isfile(abs_t) else abs_t
            except OSError:
                norm = ""
            if self._translation_completed_dir and norm != self._translation_completed_dir:
                self._translation_completed_dir = None
            try:
                if norm and os.path.isdir(norm):
                    self._has_active_backup = bool(
                        BackupManager.get_backup_summary(norm).get("has_backup")
                    )
                else:
                    self._has_active_backup = False
            except OSError:
                self._has_active_backup = False
        else:
            self._translation_completed_dir = None
            self._has_active_backup = False
        self._sync_action_buttons_state()

    def _set_busy(self, busy: bool, translating: bool = False) -> None:
        self._is_busy = busy
        self._is_translating = bool(busy and translating)
        state = tk.DISABLED if busy else tk.NORMAL
        for btn in (
            self.browse_btn,
            self.scan_btn,
            self.update_font_btn,
            self.captured_btn,
            self.browse_glossary_btn,
            self.clear_glossary_btn,
            self.open_game_glossary_btn,
            self.browse_font_btn,
            self.delete_cache_btn,
        ):
            btn.configure(state=state)
        self.font_combo.configure(state="disabled" if busy else "readonly")
        self._sync_action_buttons_state()

    def _set_indeterminate(self, active: bool, value: Optional[int] = None) -> None:
        if active:
            if not self._progress_indeterminate:
                self.progress_bar.configure(mode="indeterminate")
                self.progress_bar.start(35)
                self._progress_indeterminate = True
        else:
            if self._progress_indeterminate:
                self.progress_bar.stop()
                self.progress_bar.configure(mode="determinate")
                self._progress_indeterminate = False
            if value is not None:
                self.progress_bar.configure(value=value)

    def _set_activity_status(
        self, stage: str, detail: str, progress_value: Optional[int] = None
    ) -> None:
        """تحديث شريط النشاط المباشر ولون المرحلة وحالة شريط التقدم المتحرك."""
        self._current_stage = stage
        badge_text, badge_bg, bar_bg, bar_fg, indeterminate = self._stage_styles.get(
            stage, self._stage_styles["idle"]
        )
        self.stage_badge_var.set(badge_text)
        self.progress_text_var.set(detail)
        self.activity_bar.configure(bg=bar_bg)
        self.stage_badge_label.configure(bg=badge_bg, fg="#FFFFFF")
        self.progress_status_label.configure(bg=bar_bg, fg=bar_fg)
        self.progress_pct_label.configure(bg=bar_bg, fg=badge_bg)
        self._set_indeterminate(indeterminate, value=progress_value)

        if not indeterminate and progress_value is not None and (stage == "translate" or progress_value > 0):
            self.progress_pct_var.set(f"{progress_value}%")
        else:
            self.progress_pct_var.set("")

        pb_style = (
            "Success.Horizontal.TProgressbar"
            if stage == "done"
            else "Modern.Horizontal.TProgressbar"
        )
        self.progress_bar.configure(style=pb_style)

    def on_pause_click(self) -> None:
        """طلب إيقاف آمن مع حفظ التقدم المحقق دون المساس بملفات اللعبة."""
        if not self._is_busy:
            return
        self._cancel_event.set()
        wproc = self._active_worker_proc
        if wproc is not None and wproc.poll() is None and wproc.stdin is not None:
            try:
                wproc.stdin.write("cancel\n")
                wproc.stdin.flush()
            except (OSError, ValueError):
                pass
        self.pause_btn.configure(state=tk.DISABLED)
        self._set_activity_status(
            "paused", "جاري حفظ التقدم والإيقاف بأمان دون المساس باللعبة..."
        )
        self.append_log("طلب إيقاف مؤقت آمن — جاري حفظ آخر دفعة مكتملة...")

    def _cancel_scheduled_afters(self) -> None:
        for attr in ("_poll_after_id", "_init_scan_after_id"):
            job_id = getattr(self, attr, None)
            if job_id is not None:
                setattr(self, attr, None)
                try:
                    self.root.after_cancel(job_id)
                except tk.TclError:
                    pass

    def _on_root_destroy(self, event=None) -> None:
        if event is None or getattr(event, "widget", None) is self.root:
            self._closing = True
            self._cancel_scheduled_afters()
            if self._game_dir_trace_id is not None:
                try:
                    self.game_dir_var.trace_remove("write", self._game_dir_trace_id)
                except Exception:
                    pass
                self._game_dir_trace_id = None

    def _on_window_close(self) -> None:
        self._closing = True
        self._cancel_event.set()
        self._cancel_scheduled_afters()
        wproc = self._active_worker_proc
        if wproc is not None and wproc.poll() is None:
            if wproc.stdin is not None:
                try:
                    wproc.stdin.write("cancel\n")
                    wproc.stdin.flush()
                except (OSError, ValueError):
                    pass
            try:
                wproc.wait(timeout=2.5)
            except subprocess.TimeoutExpired:
                if self._worker_stage != "commit":
                    try:
                        wproc.terminate()
                        wproc.wait(timeout=1.0)
                    except (OSError, subprocess.TimeoutExpired):
                        pass
            except OSError:
                pass
        proc = self._active_scan_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        bg_t = self._active_bg_thread
        if bg_t is not None and bg_t.is_alive() and bg_t is not threading.current_thread():
            try:
                bg_t.join(timeout=3.0)
            except RuntimeError:
                pass
        try:
            self._set_indeterminate(False)
            self.root.destroy()
        except tk.TclError:
            pass

    @staticmethod
    def _classify_log_tag(line: str) -> Optional[str]:
        stripped = line.lstrip()
        if stripped.startswith("==="):
            return "log_header"
        if "[خطأ]" in stripped or "فشل" in stripped:
            return "log_error"
        if "[تحذير]" in stripped or "طلب إيقاف" in stripped:
            return "log_warning"
        if stripped.startswith("✓") or "✓ " in stripped or "بنجاح" in stripped:
            return "log_success"
        if any(tag in stripped for tag in ("[الخط]", "[قاموس]", "[أمان]", "[نسخ احتياطي]", "[تحديد المسار]")):
            return "log_info"
        if line.startswith("  ") and (stripped.startswith("•") or stripped.startswith("-") or stripped.startswith("+")):
            return "log_muted"
        return None

    def append_log(self, msg: str) -> None:
        """إضافة سطر إلى نافذة السجل المباشر مع تلوين دلالي واضح."""
        clean = msg.rstrip()
        tag = self._classify_log_tag(clean)
        self.log_text.configure(state=tk.NORMAL)
        if tag is not None:
            self.log_text.insert(tk.END, clean + "\n", (tag,))
        else:
            self.log_text.insert(tk.END, clean + "\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def clear_log(self) -> None:
        """مسح محتوى السجل المباشر."""
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def copy_log(self) -> None:
        """نسخ محتوى السجل المباشر إلى الحافظة."""
        content = self.log_text.get("1.0", tk.END).strip()
        if not content:
            self.progress_text_var.set("السجل فارغ حالياً.")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        self.root.update_idletasks()
        self.progress_text_var.set("تم نسخ السجل إلى الحافظة.")

    def browse_game_dir(self) -> Optional[str]:
        """فتح نافذة اختيار مجلد اللعبة وتشغيل الفحص التلقائي فور الاختيار."""
        initial = self.game_dir_var.get().strip()
        chosen = filedialog.askdirectory(
            title="اختر المجلد الرئيسي للعبة (أو أي مجلد بداخلها)",
            initialdir=initial if initial and os.path.isdir(initial) else None,
        )
        if chosen:
            self.game_dir_var.set(chosen)
            self.start_scan_async(chosen, prompt_backup=True)
            return chosen
        return None

    def browse_custom_glossary(self) -> Optional[str]:
        """اختيار ملف قاموس JSON مخصص لتمريره أثناء التعريب."""
        current = self.custom_glossary_var.get().strip()
        initial_dir = os.path.dirname(current) if current and os.path.exists(current) else None
        chosen = filedialog.askopenfilename(
            title="اختر ملف القاموس المخصص (JSON)",
            initialdir=initial_dir,
            filetypes=[("JSON Glossary", "*.json"), ("All Files", "*.*")],
        )
        if chosen:
            self.custom_glossary_var.set(chosen)
            self.append_log(f"[قاموس] تم اختيار القاموس المخصص: {chosen}")
            return chosen
        return None

    def clear_custom_glossary(self) -> None:
        """إلغاء مسار القاموس المخصص."""
        self.custom_glossary_var.set("")

    @staticmethod
    def _open_file_in_os(path: str) -> None:
        try:
            if hasattr(os, "startfile"):
                os.startfile(path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except OSError:
            pass

    def open_or_create_game_glossary(self, open_in_editor: bool = True) -> Optional[str]:
        """إنشاء قالب قاموس اللعبة المخصص (.arabic_translator/glossary.json) إن لم يوجد وفتحه للتعديل."""
        target = self._resolve_target_dir(None)
        if not target:
            return None
        glossary_path, created = ensure_game_glossary_template(target)
        if created:
            self.append_log(f"[قاموس] تم إنشاء قالب قاموس اللعبة: {glossary_path}")
            self.progress_text_var.set("تم إنشاء قاموس اللعبة المخصص — يمكنك تعديله الآن.")
        else:
            self.append_log(f"[قاموس] فتح قاموس اللعبة الموجود: {glossary_path}")
            self.progress_text_var.set("تم فتح قاموس اللعبة المخصص.")
        if open_in_editor:
            self._open_file_in_os(glossary_path)
        return glossary_path

    def _resolve_target_dir(self, game_dir: Optional[str]) -> Optional[str]:
        target = (game_dir if game_dir is not None else self.game_dir_var.get()).strip()
        if target and os.path.isfile(target):
            target = os.path.dirname(os.path.abspath(target))
        if not target or not os.path.isdir(target):
            self.append_log("[خطأ] يرجى تحديد مسار مجلد لعبة صالح أولاً.")
            if not self._is_busy:
                self._set_activity_status(
                    "error", "مسار غير صالح — يرجى اختيار مجلد لعبة موجود.", progress_value=0
                )
            else:
                self.progress_text_var.set("مسار غير صالح — يرجى اختيار مجلد لعبة موجود.")
            return None
        if self.game_dir_var.get().strip() != target:
            self.game_dir_var.set(target)
        return target

    def _refresh_backup_status(self, game_dir: str) -> Dict[str, object]:
        summary = BackupManager.get_backup_summary(game_dir)
        interrupted = TransactionJournal.get_interrupted_session_summary(game_dir)
        if interrupted.get("needs_recovery"):
            self._backup_state_kind = "warn"
            self.backup_label_var.set(
                "تنبيه: جلسة متوقفة أثناء الكتابة (تُستعاد اللعبة تلقائياً مع حفظ التقدم)"
            )
        elif interrupted.get("has_interrupted"):
            self._backup_state_kind = "warn"
            done = interrupted.get("completed_lines", 0)
            total = interrupted.get("total_unique_lines", 0)
            pct = interrupted.get("percent", 0)
            self.backup_label_var.set(
                f"تقدم محفوظ ({done}/{total} — {pct}%) — ملفات اللعبة الأصلية لم تُمس"
            )
        elif summary.get("has_backup"):
            self._backup_state_kind = "ok"
            self.backup_label_var.set(
                f"متوفر ومحفوظ — ملفات أصلية مؤمّنة: {summary['replaced_count']} | "
                f"ملفات مضافة: {summary['created_count']} (يمكنك الاسترجاع أو إعادة التجربة)"
            )
        else:
            self._backup_state_kind = "clean"
            self.backup_label_var.set("لا يوجد نسخ احتياطي نشط (اللعبة بحالتها الأصلية)")
        self._has_active_backup = bool(summary.get("has_backup"))
        self._sync_status_dots()
        self._sync_action_buttons_state()
        return summary

    def prompt_interrupted_session_if_present(self, game_dir: str) -> bool:
        """التحقق من وجود ترجمة متوقفة/منقطعة واستعادة أو استكمال التقدم المحفوظ بأمان."""
        summary = TransactionJournal.get_interrupted_session_summary(game_dir)
        if not summary.get("has_interrupted"):
            return False

        if summary.get("needs_recovery"):
            recovered, restored, warnings = TransactionJournal.recover_if_interrupted_commit(game_dir)
            self._refresh_backup_status(game_dir)
            if recovered:
                self.append_log(
                    f"[أمان] تمت استعادة ({len(restored)}) ملفاً لحالتها الأصلية بعد انقطاع الكتابة مع الاحتفاظ بكاش الترجمة."
                )
            for w in warnings:
                self.append_log(f"[تحذير] {w}")
            messagebox.showinfo(
                "استعادة تلقائية بعد انقطاع",
                (
                    "تم اكتشاف انقطاع مفاجئ أثناء مرحلة الكتابة الأخيرة.\n"
                    f"تمت استعادة ملفات اللعبة الأصلية بأمان ({len(restored)} ملفاً) مع الاحتفاظ بكل التقدم المحفوظ."
                ),
            )
            return True

        done = summary.get("completed_lines", 0)
        total = summary.get("total_unique_lines", 0)
        pct = summary.get("percent", 0)
        resume_now = messagebox.askyesno(
            "تقدم ترجمة محفوظ (لم تُعدّل اللعبة بعد)",
            (
                "تم العثور على جلسة ترجمة متوقفة سابقاً لهذه اللعبة:\n"
                f"• التقدم المحفوظ: {done} / {total} سطراً ({pct}%)\n"
                "• حالة ملفات اللعبة: سليمة 100% ولم تُمس بعد.\n\n"
                "هل تريد استكمال الترجمة من حيث توقفت الآن؟"
            ),
        )
        if resume_now:
            self.start_translate_async()
        else:
            self.append_log(
                f"تم الإبقاء على التقدم المحفوظ ({done}/{total}) دون لمس اللعبة؛ اضغط «تعريب تلقائي كامل» وقتما تشاء للاستكمال."
            )
        return True

    def _show_backup_decision_dialog(
        self, game_dir: str, summary: Dict[str, object]
    ) -> bool:
        """نافذة مخصصة وأنيقة عند اكتشاف تعريب ونسخة احتياطية سابقة."""
        p = self._palette
        ui = self._ui_font
        dlg = tk.Toplevel(self.root)
        dlg.title("تم اكتشاف نسخة احتياطية سابقة")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.configure(bg=p["bg"])
        apply_windows_titlebar_theme(dlg, bool(p.get("is_dark", True)))

        has_cache = BackupManager.has_translation_cache(game_dir)
        result: Dict[str, bool] = {"restore": False}

        body = tk.Frame(dlg, bg=p["bg"], padx=self._s(16), pady=self._s(14))
        body.pack(fill=tk.BOTH, expand=True)

        # شريط العنوان داخل النافذة
        hdr_card = tk.Frame(
            body,
            bg=p["surface"],
            highlightthickness=1,
            highlightbackground=p["border"],
            padx=self._s(12),
            pady=self._s(10),
        )
        hdr_card.pack(fill=tk.X, pady=(0, 10))

        badge = tk.Label(
            hdr_card,
            text="نسخة أصلية مؤمّنة",
            bg=p["success_bg"],
            fg=p["success_fg"],
            font=(ui, 8, "bold"),
            padx=8,
            pady=3,
        )
        badge.pack(side=tk.LEFT)

        tk.Label(
            hdr_card,
            text="هذه اللعبة معرّبة مسبقاً ولها نسخة احتياطية",
            bg=p["surface"],
            fg=p["text"],
            font=(ui, 10, "bold"),
            anchor="e",
        ).pack(side=tk.RIGHT)

        # بطاقتا الإحصاءات (ملفات مؤمّنة / ملفات مضافة)
        stats_row = tk.Frame(body, bg=p["bg"])
        stats_row.pack(fill=tk.X, pady=(0, 10))
        stats_row.columnconfigure(0, weight=1, uniform="dlgstat")
        stats_row.columnconfigure(1, weight=1, uniform="dlgstat")

        for col, title, count, fg_color in (
            (1, "ملفات أصلية مؤمّنة", summary.get("replaced_count", 0), p["accent"]),
            (0, "ملفات تعريب وحقن مضافة", summary.get("created_count", 0), p["primary"]),
        ):
            scard = tk.Frame(
                stats_row,
                bg=p["surface"],
                highlightthickness=1,
                highlightbackground=p["border"],
                padx=self._s(12),
                pady=self._s(8),
            )
            scard.grid(row=0, column=col, sticky="nsew", padx=(4 if col == 1 else 0, 4 if col == 0 else 0))
            tk.Label(
                scard, text=str(count), bg=p["surface"], fg=fg_color, font=(ui, 14, "bold"), anchor="e"
            ).pack(fill=tk.X)
            tk.Label(
                scard, text=title, bg=p["surface"], fg=p["text_muted"], font=(ui, 8), anchor="e"
            ).pack(fill=tk.X)

        # توضيح الخيارات
        guide_card = tk.Frame(
            body,
            bg=p["surface_alt"],
            highlightthickness=1,
            highlightbackground=p["border"],
            padx=12,
            pady=10,
        )
        guide_card.pack(fill=tk.X, pady=(0, 10))

        guide_text = (
            "اختر الإجراء المناسب للمتابعة:\n"
            "• «إبقاء ومتابعة (لا)»: الاحتفاظ بالتعريب والنسخة الأصلية لإعادة التجربة أو تحديث الخط.\n"
            "• «استرجاع الأصل (نعم)»: استعادة ملفات اللعبة الأصلية وحذف التعريب فوراً (Rollback)."
        )
        tk.Label(
            guide_card,
            text=guide_text,
            bg=p["surface_alt"],
            fg=p["text_secondary"],
            font=(ui, 9),
            justify=tk.RIGHT,
            anchor="e",
        ).pack(fill=tk.X)

        # شريط حالة الكاش + زر حذف الكاش فقط
        cache_status_var = tk.StringVar(
            value="موجود" if has_cache else "غير موجود"
        )
        cache_card = tk.Frame(
            body,
            bg=p["surface"],
            highlightthickness=1,
            highlightbackground=p["border"],
            padx=self._s(12),
            pady=self._s(8),
        )
        cache_card.pack(fill=tk.X, pady=(0, 12))

        tk.Label(
            cache_card,
            text="كاش الترجمة المحفوظ (translation_cache.json):",
            bg=p["surface"],
            fg=p["text"],
            font=(ui, 9, "bold"),
        ).pack(side=tk.RIGHT)

        cache_pill = tk.Label(
            cache_card,
            textvariable=cache_status_var,
            bg=p["accent_bg"] if has_cache else p["inset"],
            fg=p["accent"] if has_cache else p["text_muted"],
            font=(ui, 8, "bold"),
            padx=8,
            pady=2,
        )
        cache_pill.pack(side=tk.RIGHT, padx=(8, 8))

        def _on_restore() -> None:
            result["restore"] = True
            dlg.destroy()

        def _on_keep() -> None:
            result["restore"] = False
            dlg.destroy()

        def _on_delete_cache_only() -> None:
            removed = BackupManager.clear_translation_cache(game_dir)
            still_has = BackupManager.has_translation_cache(game_dir)
            if removed and not still_has:
                cache_status_var.set("تم الحذف ✓")
                cache_pill.configure(bg=p["success_bg"], fg=p["success_fg"])
                delete_cache_btn.configure(state=tk.DISABLED)
                self.append_log("✓ تم حذف كاش الترجمة المحفوظ (translation_cache.json).")
                self._refresh_backup_status(game_dir)
            elif not still_has:
                cache_status_var.set("غير موجود")
                cache_pill.configure(bg=p["inset"], fg=p["text_muted"])
                delete_cache_btn.configure(state=tk.DISABLED)
            else:
                cache_status_var.set("تعذر حذف بعض الملفات")
                cache_pill.configure(bg=p["danger_bg"], fg=p["danger_fg"])

        delete_cache_btn = ThemedButton(
            cache_card,
            text="حذف الكاش فقط",
            command=_on_delete_cache_only,
            variant="warning",
            palette=p,
            font=(ui, 8, "bold"),
            padx=10,
            pady=4,
            state=tk.NORMAL if has_cache else tk.DISABLED,
        )
        delete_cache_btn.pack(side=tk.LEFT)

        # أزرار القرار النهائي
        btns = tk.Frame(body, bg=p["bg"])
        btns.pack(fill=tk.X)

        keep_btn = ThemedButton(
            btns,
            text="إبقاء ومتابعة (لا)",
            command=_on_keep,
            variant="primary",
            palette=p,
            font=(ui, 9, "bold"),
            padx=14,
            pady=6,
        )
        keep_btn.pack(side=tk.RIGHT)

        restore_btn = ThemedButton(
            btns,
            text="↺  استرجاع الأصل (نعم)",
            command=_on_restore,
            variant="danger",
            palette=p,
            font=(ui, 9, "bold"),
            padx=14,
            pady=6,
        )
        restore_btn.pack(side=tk.LEFT)

        # حفظ مراجع عناصر النافذة لتسهيل الفحص في الاختبارات الآلية
        dlg._dialog_widgets = {  # type: ignore[attr-defined]
            "cache_status_var": cache_status_var,
            "restore_btn": restore_btn,
            "keep_btn": keep_btn,
            "delete_cache_btn": delete_cache_btn,
        }
        self._last_backup_dialog = dlg

        dlg.protocol("WM_DELETE_WINDOW", _on_keep)
        dlg.bind("<Escape>", lambda _e: _on_keep())
        dlg.update_idletasks()
        try:
            rx = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - dlg.winfo_width()) // 2)
            ry = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - dlg.winfo_height()) // 2)
            dlg.geometry(f"+{rx}+{ry}")
        except Exception:
            pass
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.focus_set()
        self.root.wait_window(dlg)
        return result["restore"]

    def prompt_backup_decision_if_present(
        self, game_dir: str, async_rollback: bool = False
    ) -> bool:
        """عرض خيار استرجاع النسخة الأصلية أو إبقاء النسخة الاحتياطية عند وجود تعريب سابق."""
        summary = BackupManager.get_backup_summary(game_dir)
        if not summary.get("has_backup"):
            return False

        if messagebox.askyesno is not _ORIG_ASKYESNO:
            restore_now = bool(
                messagebox.askyesno(
                    "تم اكتشاف نسخة احتياطية سابقة",
                    (
                        "تم العثور على نسخة احتياطية محفوظة لهذه اللعبة على القرص:\n"
                        f"• ملفات أصلية مؤمّنة: {summary['replaced_count']}\n"
                        f"• ملفات تعريب/حقن مضافة: {summary['created_count']}\n\n"
                        "هل تريد استرجاع اللعبة لحالتها الأصلية الآن (Rollback)؟\n"
                        "• اختر «نعم (Yes)» لاستعادة الأصل وحذف التعريب فوراً.\n"
                        "• اختر «لا (No)» للإبقاء على النسخة الاحتياطية الأصلية وإعادة تجربة التعريب."
                    ),
                )
            )
        else:
            restore_now = self._show_backup_decision_dialog(game_dir, summary)

        if restore_now:
            if async_rollback:
                self.start_rollback_async(
                    game_dir, rescan_after=True, clear_cache=False
                )
            else:
                self.run_rollback(game_dir, clear_cache=False)
                self.run_scan(game_dir)
            return True

        self.append_log("تم الإبقاء على النسخة الاحتياطية الأصلية؛ يمكنك إعادة التعريب أو الاسترجاع في أي وقت.")
        return False

    def _update_info_from_report(self, report: PipelineReport) -> None:
        eng = report.engine
        self._engine_supported_state = bool(eng.supported)
        sup_txt = "مدعوم" if eng.supported else "غير مدعوم"
        self.engine_label_var.set(f"{eng.engine_name} ({sup_txt})")
        self.header_engine_var.set(f"{eng.engine_name} • {eng.architecture}")
        if eng.engine_name.lower() == "unity" or eng.has_tmp or eng.has_ugui:
            self.arch_label_var.set(
                f"{eng.architecture} | {eng.scripting_backend} | "
                f"TMP: {'نعم' if eng.has_tmp else 'لا'} | UGUI: {'نعم' if eng.has_ugui else 'لا'}"
            )
        else:
            self.arch_label_var.set(f"{eng.architecture} | {eng.scripting_backend}")
        if report.selected_file is not None:
            sel = report.selected_file
            extra_count = len(report.selected_files)
            if extra_count > 1:
                self.file_label_var.set(f"{extra_count} ملفات (أولها: {sel.relative_path}) [{sel.format_name}]")
            else:
                self.file_label_var.set(f"{sel.relative_path} [{sel.format_name}]")
            self.card_score_badge_var.set(f"{sel.score}/100")
            self.score_label_var.set(
                f"{sel.score}/100 | نصوص قابلة للترجمة: {sel.translatable_entries}/{sel.total_entries}"
            )
        else:
            self.file_label_var.set("لم يُحدد ملف لغة موثوق")
            self.card_score_badge_var.set("—")
            self.score_label_var.set("—")
        self._refresh_backup_status(eng.game_dir)

    @staticmethod
    def _format_report_log_lines(report: PipelineReport, phase: str) -> List[str]:
        lines: List[str] = []
        eng = report.engine
        lines.append(
            f"=== [{phase}] المحرك: {eng.engine_name} | {eng.architecture} | {eng.scripting_backend} ==="
        )
        if getattr(eng, "resolution_kind", "direct") in ("nested", "parent") and getattr(eng, "requested_dir", ""):
            lines.append(
                f"[تحديد المسار] مجلد اللعبة الفعلي: {eng.game_dir} (من: {eng.requested_dir})"
            )
        discovered_games = getattr(eng, "discovered_game_dirs", None) or []
        if getattr(eng, "resolution_kind", "") == "ambiguous" and discovered_games:
            lines.append(f"[تحديد المسار] تم العثور على {len(discovered_games)} ألعاب داخل المجلد:")
            for idx, g in enumerate(discovered_games, start=1):
                lines.append(
                    f"  [{idx}] {g.get('relative_path', '')} | {g.get('engine_name', '')} -> {g.get('game_dir', '')}"
                )
        u_ver = getattr(eng, "unity_version", "")
        loc_sys = getattr(eng, "localization_systems", [])
        if u_ver or loc_sys:
            parts = []
            if u_ver:
                parts.append(f"إصدار Unity: {u_ver}")
            if loc_sys:
                parts.append(f"أنظمة التعريب: {', '.join(loc_sys)}")
            lines.append(" | ".join(parts))
        if report.selected_file is not None:
            sel = report.selected_file
            lines.append(
                f"المصدر المختار: {sel.relative_path} ({sel.format_name}) — الدرجة {sel.score}/100"
            )
            lines.append(f"  • المسار الكامل: {sel.path}")
            for reason in sel.reasons:
                lines.append(f"  • {reason}")
            if len(report.selected_files) > 1:
                lines.append(f"المصادر الإضافية المدمجة ({len(report.selected_files) - 1}):")
                for extra in report.selected_files[1:]:
                    lines.append(
                        f"  + {extra.relative_path} ({extra.format_name}) — {extra.score}/100"
                    )
                    lines.append(f"    المسار: {extra.path}")
        if report.candidates and (report.selected_file is None or len(report.candidates) > 1):
            selected_paths = {s.path for s in (report.selected_files or ([report.selected_file] if report.selected_file else []))}
            other_cands = [c for c in report.candidates if c.path not in selected_paths][:5]
            if other_cands:
                lines.append(f"ملفات لغة مرشحة أخرى ({len(other_cands)}):")
                for cand in other_cands:
                    lines.append(
                        f"  • {cand.relative_path} ({cand.format_name}) — {cand.score}/100 | {cand.path}"
                    )
        if report.stats is not None:
            st = report.stats
            lines.append(
                f"الإحصائيات: إجمالي {st.total_keys} | قابل للترجمة {st.translatable_keys} | "
                f"أسطر فريدة {st.unique_lines} | من القاموس {st.glossary_hits} | "
                f"من الكاش {st.cached_lines} | دفعات {st.batches_sent} | متغيرات مُصلحة {st.repaired_placeholders}"
            )
        if report.injection is not None:
            inj = report.injection
            lines.append(
                f"الحقن ({inj.method}): {'نجاح' if inj.success else 'فشل'} — {inj.message}"
            )
        seen_warnings = set(report.warnings)
        if report.dll_hints:
            extra_hints = [h for h in report.dll_hints if h not in seen_warnings]
            if extra_hints:
                lines.append("ملاحظات الفحص:")
                max_hints = 20
                for hint in extra_hints[:max_hints]:
                    lines.append(f"  - {hint}")
                if len(extra_hints) > max_hints:
                    lines.append(f"  - ... (+{len(extra_hints) - max_hints} ملاحظات إضافية)")
        for w in report.warnings:
            lines.append(f"[تحذير] {w}")
        for e in report.errors:
            lines.append(f"[خطأ] {e}")
        return lines

    def _show_game_picker_dialog(
        self, discovered_games: List[Dict[str, str]]
    ) -> Optional[str]:
        """نافذة اختيار اللعبة المطلوبة عند احتواء المجلد على أكثر من لعبة."""
        p = self._palette
        ui = self._ui_font
        dlg = tk.Toplevel(self.root)
        dlg.title("اختر اللعبة المطلوبة")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.configure(bg=p["bg"])
        apply_windows_titlebar_theme(dlg, bool(p.get("is_dark", True)))

        result: Dict[str, Optional[str]] = {"chosen": None}

        body = tk.Frame(dlg, bg=p["bg"], padx=self._s(16), pady=self._s(14))
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            body,
            text=f"تم العثور على {len(discovered_games)} ألعاب داخل المجلد المحدد:",
            bg=p["bg"],
            fg=p["text"],
            font=(ui, 10, "bold"),
            anchor="e",
            justify=tk.RIGHT,
        ).pack(fill=tk.X, pady=(0, 4))

        tk.Label(
            body,
            text="اختر اللعبة التي تريد فحصها وتعريبها للمتابعة بأمان:",
            bg=p["bg"],
            fg=p["text_muted"],
            font=(ui, 9),
            anchor="e",
            justify=tk.RIGHT,
        ).pack(fill=tk.X, pady=(0, 10))

        list_frame = tk.Frame(
            body,
            bg=p["surface"],
            highlightthickness=1,
            highlightbackground=p["border"],
            padx=self._s(6),
            pady=self._s(6),
        )
        list_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 12))

        listbox = tk.Listbox(
            list_frame,
            width=64,
            height=min(10, max(4, len(discovered_games))),
            bg=p["surface"],
            fg=p["text"],
            selectbackground=p["primary"],
            selectforeground=p["on_primary"],
            font=(ui, 9),
            relief=tk.FLAT,
            bd=0,
            highlightthickness=0,
            activestyle="none",
        )
        listbox.pack(fill=tk.BOTH, expand=True)

        for idx, g in enumerate(discovered_games, start=1):
            rel_p = g.get("relative_path") or g.get("game_dir") or ""
            eng_name = g.get("engine_name") or ""
            arch = g.get("architecture") or ""
            label = f"{idx}. {rel_p}  —  {eng_name} ({arch})"
            listbox.insert(tk.END, label)
        if discovered_games:
            listbox.selection_set(0)

        def _on_select() -> None:
            sel = listbox.curselection()
            if not sel:
                return
            idx = int(sel[0])
            if 0 <= idx < len(discovered_games):
                result["chosen"] = discovered_games[idx].get("game_dir")
            dlg.destroy()

        def _on_cancel() -> None:
            result["chosen"] = None
            dlg.destroy()

        listbox.bind("<Double-Button-1>", lambda _e: _on_select())

        btns = tk.Frame(body, bg=p["bg"])
        btns.pack(fill=tk.X)

        select_btn = ThemedButton(
            btns,
            text="اختيار اللعبة",
            command=_on_select,
            variant="primary",
            palette=p,
            font=(ui, 9, "bold"),
            padx=14,
            pady=6,
        )
        select_btn.pack(side=tk.RIGHT)

        cancel_btn = ThemedButton(
            btns,
            text="إلغاء",
            command=_on_cancel,
            variant="secondary",
            palette=p,
            font=(ui, 9),
            padx=14,
            pady=6,
        )
        cancel_btn.pack(side=tk.LEFT)

        dlg._dialog_widgets = {  # type: ignore[attr-defined]
            "listbox": listbox,
            "select_btn": select_btn,
            "cancel_btn": cancel_btn,
        }
        self._last_game_picker_dialog = dlg

        dlg.protocol("WM_DELETE_WINDOW", _on_cancel)
        dlg.bind("<Escape>", lambda _e: _on_cancel())
        dlg.bind("<Return>", lambda _e: _on_select())
        dlg.update_idletasks()
        try:
            rx = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - dlg.winfo_width()) // 2)
            ry = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - dlg.winfo_height()) // 2)
            dlg.geometry(f"+{rx}+{ry}")
        except Exception:
            pass
        try:
            dlg.grab_set()
        except Exception:
            pass
        dlg.focus_set()
        self.root.wait_window(dlg)
        return result["chosen"]

    def _prompt_ambiguous_game_selection(self, report: PipelineReport) -> Optional[str]:
        """استدعاء نافذة اختيار اللعبة إذا عُثر على عدة ألعاب في المجلد."""
        eng = getattr(report, "engine", None)
        if eng is None or getattr(eng, "resolution_kind", "") != "ambiguous":
            return None
        discovered = getattr(eng, "discovered_game_dirs", None) or []
        if not discovered:
            return None
        return self._show_game_picker_dialog(discovered)

    def _apply_scan_completion(self, report: PipelineReport, target: str) -> None:
        self.last_report = report
        eng = getattr(report, "engine", None)
        effective_dir = (eng.game_dir or target) if eng else target

        if eng and eng.supported and effective_dir and os.path.isdir(effective_dir):
            try:
                is_diff = os.path.normcase(os.path.abspath(effective_dir)) != os.path.normcase(
                    os.path.abspath(target)
                )
            except OSError:
                is_diff = effective_dir != target
            if is_diff:
                self._suppress_hint_reset = True
                try:
                    self.game_dir_var.set(effective_dir)
                finally:
                    self._suppress_hint_reset = False
                self.path_hint_var.set(
                    f"✓ تم تحديد مجلد اللعبة الفعلي تلقائياً: {effective_dir}"
                )
                self.append_log(
                    f"[تحديد المسار] تم اكتشاف مجلد اللعبة الفعلي تلقائياً: {effective_dir}"
                )
            elif report.selected_file is not None:
                self.path_hint_var.set(
                    f"✓ موقع ملف اللغة: {report.selected_file.relative_path}"
                )
        elif eng and getattr(eng, "resolution_kind", "") == "ambiguous":
            self.path_hint_var.set(
                "تم العثور على أكثر من لعبة داخل هذا المجلد — اختر مجلد اللعبة المطلوبة."
            )

        self._update_info_from_report(report)

        for ln in self._format_report_log_lines(report, "فحص"):
            self.append_log(ln)

        if effective_dir and os.path.isdir(effective_dir):
            if BackupManager.get_backup_summary(effective_dir).get("has_backup"):
                self.append_log(
                    "[نسخ احتياطي] توجد نسخة احتياطية محفوظة في المجلد — يمكنك استرجاع الأصل (Rollback) أو إعادة الترجمة بأمان."
                )

        if report.success and report.selected_file is not None:
            self._set_activity_status(
                "done",
                f"اكتمل الفحص — جاهز للتعريب ({report.selected_file.relative_path}).",
                progress_value=0,
            )
        elif report.errors:
            self._set_activity_status(
                "error", "اكتمل الفحص مع وجود ملاحظات أو أخطاء.", progress_value=0
            )
        else:
            self._set_activity_status(
                "paused", "اكتمل الفحص مع وجود ملاحظات أو أخطاء.", progress_value=0
            )

    def _build_scan_worker_cmd(
        self, target: str, cfg: Optional[Dict[str, object]] = None
    ) -> List[str]:
        if cfg is None:
            cfg = self._snapshot_pipeline_config()
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "scan-worker", target]
        else:
            main_py = os.path.abspath(
                os.path.join(os.path.dirname(__file__), "..", "main.py")
            )
            cmd = [sys.executable, main_py, "scan-worker", target]
        if not bool(cfg["deep_scan"]):
            cmd.append("--fast-scan")
        return cmd

    def _build_translate_worker_cmd(
        self, target: str, cfg: Optional[Dict[str, object]] = None
    ) -> List[str]:
        if cfg is None:
            cfg = self._snapshot_pipeline_config()
        if getattr(sys, "frozen", False):
            cmd = [sys.executable, "translate-worker", target]
        else:
            main_py = os.path.abspath(
                os.path.join(os.path.dirname(__file__), "..", "main.py")
            )
            cmd = [sys.executable, main_py, "translate-worker", target]
        if not bool(cfg["inject"]):
            cmd.append("--skip-inject")
        if not bool(cfg["shape_arabic"]):
            cmd.append("--no-shape")
        if not bool(cfg["deep_scan"]):
            cmd.append("--fast-scan")
        if not bool(cfg["rpgmaker_text_fix"]):
            cmd.append("--no-rpgmaker-text-fix")
        if not bool(cfg["use_glossary"]):
            cmd.append("--no-glossary")
        if bool(cfg.get("clear_cache")):
            cmd.append("--clear-cache")
        custom_glossary = cfg.get("glossary_path")
        if isinstance(custom_glossary, str) and custom_glossary:
            cmd.extend(["--glossary", custom_glossary])
        selected_font = cfg.get("font_path")
        if isinstance(selected_font, str) and selected_font:
            cmd.extend(["--font", selected_font])
        return cmd

    @staticmethod
    def _spawn_stderr_drainer(
        stderr_pipe, tail_chunks: List[str], max_chars: int = 8192
    ) -> Optional[threading.Thread]:
        if stderr_pipe is None:
            return None

        def _drain() -> None:
            total_len = 0
            try:
                while True:
                    chunk = stderr_pipe.read(1024)
                    if not chunk:
                        break
                    tail_chunks.append(chunk)
                    total_len += len(chunk)
                    while total_len > max_chars and len(tail_chunks) > 1:
                        removed = tail_chunks.pop(0)
                        total_len -= len(removed)
            except Exception:
                pass

        t = threading.Thread(target=_drain, daemon=True)
        t.start()
        return t

    def start_scan_async(
        self, game_dir: Optional[str] = None, prompt_backup: bool = False
    ) -> None:
        """تشغيل فحص اللعبة في عملية منفصلة لمنع تجمد حركة الشريط بسبب الـ GIL."""
        if self._is_busy:
            return
        target = self._resolve_target_dir(game_dir)
        if not target:
            return

        cfg = self._snapshot_pipeline_config()
        use_subprocess = self._custom_pipeline is None

        self._cancel_event.clear()
        self._translation_completed_dir = None
        self._worker_stage = "scan"
        self._set_busy(True)
        self._set_activity_status(
            "scan", "جاري فحص اللعبة واكتشاف مصادر النصوص...", progress_value=0
        )

        def _worker() -> None:
            if use_subprocess:
                proc: Optional[subprocess.Popen] = None
                finished = False
                stderr_tail: List[str] = []
                try:
                    cmd = self._build_scan_worker_cmd(target, cfg)
                    env = os.environ.copy()
                    env["PYTHONIOENCODING"] = "utf-8"
                    env["PYTHONUTF8"] = "1"
                    env["PYTHONUNBUFFERED"] = "1"
                    cwd = (
                        None
                        if getattr(sys, "frozen", False)
                        else os.path.abspath(
                            os.path.join(os.path.dirname(__file__), "..")
                        )
                    )
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        env=env,
                        cwd=cwd,
                    )
                    self._active_scan_proc = proc
                    drain_t = self._spawn_stderr_drainer(proc.stderr, stderr_tail)
                    if proc.stdout is not None:
                        while not self._cancel_event.is_set():
                            raw_line = proc.stdout.readline()
                            if not raw_line:
                                break
                            line = raw_line.strip()
                            if not line:
                                continue
                            try:
                                payload = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(payload, dict):
                                continue
                            msg_type = payload.get("type")
                            if msg_type == "status":
                                self._worker_stage = str(payload.get("stage", "scan"))
                                self._ui_queue.put(
                                    (
                                        "status",
                                        self._worker_stage,
                                        str(payload.get("detail", "")),
                                    )
                                )
                            elif msg_type == "done":
                                report = PipelineReport.from_dict(
                                    payload.get("report") or {}
                                )
                                finished = True
                                self._ui_queue.put(
                                    ("scan_done", report, target, prompt_backup)
                                )
                            elif msg_type == "error":
                                finished = True
                                self._ui_queue.put(
                                    (
                                        "error",
                                        str(payload.get("message", "فشل الفحص.")),
                                    )
                                )
                    proc.wait()
                    if drain_t is not None:
                        drain_t.join(timeout=1.0)
                except Exception:
                    finished = False
                finally:
                    self._active_scan_proc = None
                    if proc is not None:
                        for stream in (proc.stdout, proc.stderr):
                            if stream is not None:
                                try:
                                    stream.close()
                                except OSError:
                                    pass

                if finished or self._cancel_event.is_set():
                    return

            _lower_current_thread_priority()
            try:
                pipeline = self._build_pipeline_from_snapshot(cfg)
                report = pipeline.scan(
                    target,
                    status_cb=lambda st, msg: self._ui_queue.put(("status", st, msg)),
                )
                self._ui_queue.put(("scan_done", report, target, prompt_backup))
            except Exception as exc:
                self._ui_queue.put(("error", str(exc)))

        def _tracked_worker() -> None:
            try:
                _worker()
            finally:
                if self._active_bg_thread is threading.current_thread():
                    self._active_bg_thread = None

        t = threading.Thread(target=_tracked_worker, daemon=True)
        self._active_bg_thread = t
        t.start()

    def run_scan(self, game_dir: Optional[str] = None) -> Optional[PipelineReport]:
        """فحص اللعبة وتحديث معلومات الواجهة دون تعديل الملفات."""
        target = self._resolve_target_dir(game_dir)
        if not target:
            return None

        self._translation_completed_dir = None
        self._set_activity_status(
            "scan", "جاري فحص اللعبة واكتشاف مصادر النصوص...", progress_value=0
        )
        pipeline = self._get_pipeline()
        report = pipeline.scan(target, status_cb=self._set_activity_status)
        self._apply_scan_completion(report, target)
        return report

    def _apply_translate_completion(self, report: PipelineReport) -> None:
        self.last_report = report
        if report.success:
            completed_dir = (
                getattr(report.engine, "game_dir", "") or self.game_dir_var.get().strip()
            )
            try:
                self._translation_completed_dir = (
                    os.path.abspath(completed_dir) if completed_dir else None
                )
            except OSError:
                self._translation_completed_dir = None
        else:
            self._translation_completed_dir = None
        self._update_info_from_report(report)
        for ln in self._format_report_log_lines(report, "تعريب"):
            self.append_log(ln)
        if report.success:
            self._set_activity_status(
                "done", "اكتمل التعريب والحقن بنجاح.", progress_value=100
            )
        elif getattr(report, "interrupted", False):
            self._set_activity_status(
                "paused",
                "تم حفظ التقدم وإيقاف العملية بأمان — ملفات اللعبة لم تُمس.",
                progress_value=0,
            )
        else:
            self._set_activity_status(
                "error", "انتهى التعريب بوجود أخطاء — راجع السجل.", progress_value=0
            )

    def run_translate_sync(
        self,
        game_dir: Optional[str] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> Optional[PipelineReport]:
        """تنفيذ التعريب بشكل متزامن (مناسب للاختبارات الآلية)."""
        target = self._resolve_target_dir(game_dir)
        if not target:
            return None

        self._set_activity_status("scan", "جاري بدء عملية التعريب...", progress_value=0)

        def _sync_progress(cur: int, total: int) -> None:
            pct = int((cur / max(1, total)) * 100)
            self._set_activity_status(
                "translate",
                f"جاري الترجمة: الدفعة {cur} / {total}...",
                progress_value=pct,
            )
            self.append_log(f"جاري الترجمة: الدفعة {cur} / {total}...")
            if progress_cb is not None:
                progress_cb(cur, total)

        pipeline = self._get_pipeline()
        report = pipeline.translate(
            target,
            dry_run=False,
            skip_inject=not bool(self.inject_var.get()),
            progress_cb=_sync_progress,
            status_cb=self._set_activity_status,
            clear_cache=bool(self.clear_cache_var.get()),
        )
        self._apply_translate_completion(report)
        return report

    def start_translate_async(self) -> None:
        """تشغيل التعريب في عملية منفصلة (أو خيط خلفي لمسار الاختبار) مع إبقاء الواجهة سلسة."""
        if self._is_busy:
            return
        target = self._resolve_target_dir(None)
        if not target:
            return

        cfg = self._snapshot_pipeline_config()
        shape_flag = bool(cfg["shape_arabic"])
        inject_flag = bool(cfg["inject"])
        clear_cache_flag = bool(cfg["clear_cache"])
        use_subprocess = self._custom_pipeline is None
        pipeline = None if use_subprocess else self._build_pipeline_from_snapshot(cfg)

        self._cancel_event.clear()
        self._translation_completed_dir = None
        self._worker_stage = "scan"
        self._set_busy(True, translating=True)
        self._set_activity_status(
            "scan", "جاري فحص وقراءة ملفات اللعبة قبل الترجمة...", progress_value=0
        )
        self.append_log(f"بدء التعريب التلقائي للمجلد: {target}")

        def _worker() -> None:
            if use_subprocess:
                proc: Optional[subprocess.Popen] = None
                finished = False
                launched = False
                stderr_tail: List[str] = []
                try:
                    cmd = self._build_translate_worker_cmd(target, cfg)
                    env = os.environ.copy()
                    env["PYTHONIOENCODING"] = "utf-8"
                    env["PYTHONUTF8"] = "1"
                    env["PYTHONUNBUFFERED"] = "1"
                    cwd = (
                        None
                        if getattr(sys, "frozen", False)
                        else os.path.abspath(
                            os.path.join(os.path.dirname(__file__), "..")
                        )
                    )
                    proc = subprocess.Popen(
                        cmd,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        env=env,
                        cwd=cwd,
                    )
                    launched = True
                    self._active_worker_proc = proc
                    if self._cancel_event.is_set() and proc.stdin is not None:
                        try:
                            proc.stdin.write("cancel\n")
                            proc.stdin.flush()
                        except (OSError, ValueError):
                            pass
                    drain_t = self._spawn_stderr_drainer(proc.stderr, stderr_tail)
                    if proc.stdout is not None:
                        while True:
                            raw_line = proc.stdout.readline()
                            if not raw_line:
                                break
                            line = raw_line.strip()
                            if not line:
                                continue
                            try:
                                payload = json.loads(line)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(payload, dict):
                                continue
                            msg_type = payload.get("type")
                            if msg_type == "status":
                                self._worker_stage = str(payload.get("stage", "scan"))
                                self._ui_queue.put(
                                    (
                                        "status",
                                        self._worker_stage,
                                        str(payload.get("detail", "")),
                                    )
                                )
                            elif msg_type == "progress":
                                self._ui_queue.put(
                                    (
                                        "progress",
                                        int(payload.get("cur", 0)),
                                        int(payload.get("total", 0)),
                                    )
                                )
                            elif msg_type == "done":
                                report = PipelineReport.from_dict(
                                    payload.get("report") or {}
                                )
                                finished = True
                                self._ui_queue.put(("translate_done", report))
                            elif msg_type == "error":
                                finished = True
                                self._ui_queue.put(
                                    (
                                        "error",
                                        f"حدث خطأ غير متوقع أثناء التعريب: {payload.get('message', '')}",
                                    )
                                )
                    rc = proc.wait()
                    if drain_t is not None:
                        drain_t.join(timeout=1.0)
                    if not finished:
                        err_detail = "".join(stderr_tail).strip()
                        self._ui_queue.put(
                            (
                                "error",
                                f"توقفت عملية التعريب بشكل غير متوقع (رمز الخروج: {rc})"
                                + (f": {err_detail}" if err_detail else "."),
                            )
                        )
                        finished = True
                except OSError:
                    if launched and not finished:
                        finished = True
                        self._ui_queue.put(
                            ("error", "حدث خطأ غير متوقع أثناء التواصل مع عملية التعريب.")
                        )
                except Exception as exc:
                    if launched and not finished:
                        finished = True
                        self._ui_queue.put(
                            ("error", f"حدث خطأ غير متوقع أثناء التعريب: {exc}")
                        )
                finally:
                    self._active_worker_proc = None
                    if proc is not None:
                        for stream in (proc.stdin, proc.stdout, proc.stderr):
                            if stream is not None:
                                try:
                                    stream.close()
                                except OSError:
                                    pass

                if finished:
                    return

            _lower_current_thread_priority()
            try:
                active_pipe = (
                    pipeline if pipeline is not None else self._build_pipeline_from_snapshot(cfg)
                )
                active_pipe.shape_arabic = shape_flag

                def _bg_progress(cur: int, total: int) -> None:
                    self._ui_queue.put(("progress", cur, total))

                def _bg_status(st: str, msg: str) -> None:
                    self._worker_stage = st
                    self._ui_queue.put(("status", st, msg))

                report = active_pipe.translate(
                    target,
                    dry_run=False,
                    skip_inject=not inject_flag,
                    progress_cb=_bg_progress,
                    cancel_event=self._cancel_event,
                    status_cb=_bg_status,
                    clear_cache=clear_cache_flag,
                )
                self._ui_queue.put(("translate_done", report))
            except Exception as exc:
                self._ui_queue.put(("error", f"حدث خطأ غير متوقع أثناء التعريب: {exc}"))

        def _tracked_worker() -> None:
            try:
                _worker()
            finally:
                if self._active_bg_thread is threading.current_thread():
                    self._active_bg_thread = None

        t = threading.Thread(target=_tracked_worker, daemon=True)
        self._active_bg_thread = t
        t.start()

    def on_rollback_click(self) -> None:
        if self._is_busy:
            return
        target = self._resolve_target_dir(None)
        if not target:
            return
        confirm = messagebox.askyesno(
            "تأكيد الاسترجاع",
            f"هل تريد استعادة النسخ الأصلية وحذف ملفات التعريب والحقن من:\n{target}؟",
        )
        if confirm:
            self.start_rollback_async(
                target, rescan_after=False, clear_cache=False
            )

    def on_delete_cache_click(self) -> None:
        """زر مستقل لحذف كاش الترجمة المحفوظ (translation_cache.json) لمجلد اللعبة المحدد."""
        if self._is_busy:
            return
        target = self._resolve_target_dir(None)
        if not target:
            return
        if not BackupManager.has_translation_cache(target):
            messagebox.showinfo(
                "حذف الكاش",
                "لا يوجد كاش ترجمة محفوظ (translation_cache.json) لهذا المجلد.",
            )
            self.append_log("لا يوجد كاش ترجمة محفوظ للحذف.")
            return
        confirm = messagebox.askyesno(
            "تأكيد حذف الكاش",
            (
                f"هل تريد حذف كاش الترجمة المحفوظ (translation_cache.json) من:\n{target}؟\n\n"
                "• لن تتأثر ملفات اللعبة أو النسخ الاحتياطية.\n"
                "• عند التعريب القادم ستُرفع النصوص وتُترجم من الصفر."
            ),
        )
        if not confirm:
            return
        removed = BackupManager.clear_translation_cache(target)
        self._refresh_backup_status(target)
        if removed and not BackupManager.has_translation_cache(target):
            self.append_log("✓ تم حذف كاش الترجمة المحفوظ (translation_cache.json).")
            self._set_activity_status(
                "done", "تم حذف كاش الترجمة بنجاح.", progress_value=0
            )
        else:
            self.append_log(
                "[تحذير] تعذر حذف بعض ملفات كاش الترجمة (translation_cache.json)."
            )
            self._set_activity_status(
                "error", "تعذر حذف بعض ملفات الكاش.", progress_value=0
            )

    def run_rollback(
        self, game_dir: Optional[str] = None, clear_cache: bool = False
    ) -> Tuple[List[str], List[str]]:
        """استرجاع النسخة الأصلية وحذف الملفات المضافة."""
        target = self._resolve_target_dir(game_dir)
        if not target:
            return [], ["مسار مجلد اللعبة غير صالح."]

        restored, warnings = AutoTranslatorPipeline.rollback(
            target, clear_cache=clear_cache
        )
        self.append_log(f"=== [استرجاع Rollback] الملفات المسترجعة/المحذوفة ({len(restored)}) ===")
        for item in restored:
            self.append_log(f"  ✓ {item}")
        for w in warnings:
            self.append_log(f"[تحذير] {w}")

        self._translation_completed_dir = None
        self._refresh_backup_status(target)
        self._set_activity_status(
            "done",
            f"اكتمل الاسترجاع ({len(restored)} عنصر)."
            if restored
            else "اكتمل فحص الاسترجاع.",
            progress_value=0,
        )
        return restored, warnings

    def start_rollback_async(
        self,
        game_dir: Optional[str] = None,
        rescan_after: bool = False,
        clear_cache: bool = False,
    ) -> None:
        """تنفيذ استرجاع النسخة الأصلية في خيط خلفي دون تجميد الواجهة."""
        if self._is_busy:
            return
        target = self._resolve_target_dir(game_dir)
        if not target:
            return

        self._cancel_event.clear()
        self._set_busy(True)
        self._set_activity_status(
            "commit", "جاري استرجاع النسخة الأصلية وحذف ملفات التعريب...", progress_value=0
        )

        def _worker() -> None:
            _lower_current_thread_priority()
            try:
                restored, warnings = AutoTranslatorPipeline.rollback(
                    target, clear_cache=clear_cache
                )
                self._ui_queue.put(
                    ("rollback_done", target, restored, warnings, rescan_after)
                )
            except Exception as exc:
                self._ui_queue.put(("error", f"فشل استرجاع النسخة الأصلية: {exc}"))
            finally:
                if self._active_bg_thread is threading.current_thread():
                    self._active_bg_thread = None

        t = threading.Thread(target=_worker, daemon=True)
        self._active_bg_thread = t
        t.start()

    def on_update_font_click(self) -> None:
        if self._is_busy:
            return
        target = self._resolve_target_dir(None)
        if not target:
            return
        self._set_busy(True)
        self._set_activity_status("font", "جاري نشر وتحديث الخط العربي...", progress_value=0)
        selected_font = self.get_selected_font_path()
        pipeline = self._get_pipeline()

        def _worker() -> None:
            _lower_current_thread_priority()
            try:
                report = pipeline.update_font(target, font_path=selected_font)
                self._ui_queue.put(("update_font_done", report))
            except Exception as exc:
                self._ui_queue.put(("error", str(exc)))
            finally:
                if self._active_bg_thread is threading.current_thread():
                    self._active_bg_thread = None

        t = threading.Thread(target=_worker, daemon=True)
        self._active_bg_thread = t
        t.start()

    def on_translate_captured_click(self) -> None:
        if self._is_busy:
            return
        target = self._resolve_target_dir(None)
        if not target:
            return
        cfg = self._snapshot_pipeline_config()
        pipeline = self._build_pipeline_from_snapshot(cfg)
        skip_inject = not bool(cfg["inject"])
        clear_cache_flag = bool(cfg["clear_cache"])

        self._cancel_event.clear()
        self._worker_stage = "read"
        self._set_busy(True, translating=True)
        self._set_activity_status(
            "read", "جاري قراءة وترجمة النصوص الملتقطة وقت التشغيل...", progress_value=0
        )

        def _worker() -> None:
            _lower_current_thread_priority()

            def _bg_progress(cur: int, total: int) -> None:
                self._ui_queue.put(("progress", cur, total))

            try:
                report = pipeline.translate_captured_texts(
                    target,
                    skip_inject=skip_inject,
                    progress_cb=_bg_progress,
                    status_cb=lambda st, msg: self._ui_queue.put(("status", st, msg)),
                    cancel_event=self._cancel_event,
                    clear_cache=clear_cache_flag,
                )
                self._ui_queue.put(("captured_done", report))
            except Exception as exc:
                self._ui_queue.put(("error", str(exc)))
            finally:
                if self._active_bg_thread is threading.current_thread():
                    self._active_bg_thread = None

        t = threading.Thread(target=_worker, daemon=True)
        self._active_bg_thread = t
        t.start()

    def _poll_queue(self) -> None:
        self._poll_after_id = None
        if self._closing:
            return
        try:
            if not self.root.winfo_exists():
                return
        except tk.TclError:
            return
        pending_status: Optional[Tuple[str, str]] = None
        processed = 0
        try:
            while processed < 64:
                item = self._ui_queue.get_nowait()
                processed += 1
                kind = item[0]
                if kind == "status":
                    pending_status = (item[1], item[2])
                elif kind == "progress":
                    pending_status = None
                    cur, total = item[1], item[2]
                    pct = int((cur / max(1, total)) * 100)
                    self._set_activity_status(
                        "translate",
                        f"جاري الترجمة: الدفعة {cur} / {total}...",
                        progress_value=pct,
                    )
                    self.append_log(f"جاري الترجمة: الدفعة {cur} / {total}...")
                elif kind == "log":
                    self.append_log(item[1])
                elif kind == "scan_done":
                    pending_status = None
                    self._set_busy(False)
                    report, target, prompt_backup = item[1], item[2], item[3]
                    self._apply_scan_completion(report, target)
                    effective_dir = (
                        (report.engine.game_dir or target)
                        if getattr(report, "engine", None)
                        else target
                    )
                    if (
                        getattr(report, "engine", None) is not None
                        and getattr(report.engine, "resolution_kind", "") == "ambiguous"
                        and getattr(report.engine, "discovered_game_dirs", None)
                    ):
                        chosen_dir = self._prompt_ambiguous_game_selection(report)
                        if chosen_dir:
                            self.game_dir_var.set(chosen_dir)
                            self.start_scan_async(chosen_dir, prompt_backup=True)
                    elif prompt_backup and effective_dir:
                        if not self.prompt_interrupted_session_if_present(effective_dir):
                            self.prompt_backup_decision_if_present(
                                effective_dir, async_rollback=True
                            )
                elif kind == "rollback_done":
                    pending_status = None
                    self._translation_completed_dir = None
                    self._set_busy(False)
                    target, restored, warnings, rescan_after = (
                        item[1],
                        item[2],
                        item[3],
                        item[4],
                    )
                    self.append_log(
                        f"=== [استرجاع Rollback] الملفات المسترجعة/المحذوفة ({len(restored)}) ==="
                    )
                    for r_item in restored:
                        self.append_log(f"  ✓ {r_item}")
                    for w in warnings:
                        self.append_log(f"[تحذير] {w}")
                    self._refresh_backup_status(target)
                    self._set_activity_status(
                        "done",
                        f"اكتمل الاسترجاع ({len(restored)} عنصر)."
                        if restored
                        else "اكتمل فحص الاسترجاع.",
                        progress_value=0,
                    )
                    if rescan_after:
                        self.start_scan_async(target, prompt_backup=False)
                elif kind == "update_font_done":
                    pending_status = None
                    self._set_busy(False)
                    report = item[1]
                    if report.injection:
                        self.append_log(f"=== [تحديث الخط العربي] {report.injection.message} ===")
                    for err in report.errors:
                        self.append_log(f"[خطأ] {err}")
                    if report.success:
                        self._set_activity_status(
                            "done", "تم تحديث الخط العربي بنجاح.", progress_value=100
                        )
                    else:
                        self._set_activity_status(
                            "error", "فشل تحديث الخط العربي.", progress_value=0
                        )
                elif kind == "translate_done":
                    pending_status = None
                    self._set_busy(False)
                    self._apply_translate_completion(item[1])
                elif kind == "captured_done":
                    pending_status = None
                    self._set_busy(False)
                    report = item[1]
                    for line in self._format_report_log_lines(report, "ترجمة الملتقطات"):
                        self.append_log(line)
                    if report.success:
                        self._set_activity_status(
                            "done",
                            "تمت ترجمة النصوص الملتقطة ودمجها في ArabicOverride.json بنجاح.",
                            progress_value=100,
                        )
                    elif getattr(report, "interrupted", False):
                        self._set_activity_status(
                            "paused",
                            "تم إيقاف ترجمة النصوص الملتقطة بأمان وحفظ التقدم في الكاش.",
                            progress_value=0,
                        )
                    else:
                        self._set_activity_status(
                            "error",
                            "تعذر ترجمة النصوص الملتقطة — راجع السجل.",
                            progress_value=0,
                        )
                elif kind == "error":
                    pending_status = None
                    self._set_busy(False)
                    self._set_activity_status(
                        "error", "فشل التنفيذ — راجع السجل.", progress_value=0
                    )
                    self.append_log(f"[خطأ] {item[1]}")
        except queue.Empty:
            pass

        if pending_status is not None:
            self._set_activity_status(pending_status[0], pending_status[1])

        if not self._closing:
            try:
                if self.root.winfo_exists():
                    self._poll_after_id = self.root.after(50, self._poll_queue)
            except tk.TclError:
                pass


def launch_gui(initial_game_dir: str = "") -> int:
    """تشغيل الواجهة الرسومية الرئيسية."""
    enable_windows_dpi_awareness()
    app = TranslatorGUI(initial_game_dir=initial_game_dir)
    app.root.mainloop()
    return 0
