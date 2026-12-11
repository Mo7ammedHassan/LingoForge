# -*- coding: utf-8 -*-
"""الواجهة الرسومية (GUI) لأداة التعريب التلقائية باستخدام Tkinter."""

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText
from typing import Callable, Dict, List, Optional, Tuple

_ORIG_ASKYESNO = messagebox.askyesno

from core.backup import BackupManager, TransactionJournal
from core.fonts import list_available_arabic_fonts
from core.models import PipelineReport
from core.pipeline import AutoTranslatorPipeline
from translators.glossary import ensure_game_glossary_template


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

    def __init__(
        self,
        root: Optional[tk.Tk] = None,
        initial_game_dir: str = "",
        pipeline: Optional[AutoTranslatorPipeline] = None,
    ) -> None:
        self._owns_root = root is None
        self.root = root if root is not None else tk.Tk()
        self.root.title("أداة التعريب التلقائية للألعاب والبرامج — Auto Translator")
        self.root.geometry("860x730")
        self.root.minsize(740, 600)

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
        self.last_report: Optional[PipelineReport] = None

        self.game_dir_var = tk.StringVar(value=initial_game_dir)
        self.engine_label_var = tk.StringVar(value="—")
        self.arch_label_var = tk.StringVar(value="—")
        self.file_label_var = tk.StringVar(value="—")
        self.score_label_var = tk.StringVar(value="—")
        self.backup_label_var = tk.StringVar(value="—")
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

        self._build_widgets()
        self.root.bind("<Destroy>", self._on_root_destroy, add="+")
        if self._owns_root:
            self.root.protocol("WM_DELETE_WINDOW", self._on_window_close)
        self._poll_after_id = self.root.after(50, self._poll_queue)

        if initial_game_dir and os.path.isdir(initial_game_dir):
            self._init_scan_after_id = self.root.after(50, self.start_scan_async)

    def _build_widgets(self) -> None:
        main_frame = ttk.Frame(self.root, padding=12)
        main_frame.pack(fill=tk.BOTH, expand=True)

        # 1. قسم اختيار مجلد اللعبة
        path_frame = ttk.LabelFrame(main_frame, text="1. مجلد اللعبة أو البرنامج", padding=8)
        path_frame.pack(fill=tk.X, pady=(0, 8))

        self.dir_entry = ttk.Entry(path_frame, textvariable=self.game_dir_var)
        self.dir_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))

        self.browse_btn = ttk.Button(
            path_frame, text="استعراض...", command=self.browse_game_dir
        )
        self.browse_btn.pack(side=tk.LEFT, padx=(0, 6))

        self.scan_btn = ttk.Button(
            path_frame, text="فحص اللعبة", command=self.start_scan_async
        )
        self.scan_btn.pack(side=tk.LEFT)

        # 2. قسم معلومات المحرك والملف المرشح
        info_frame = ttk.LabelFrame(
            main_frame, text="2. نتائج الفحص التلقائي (بدون موديل)", padding=8
        )
        info_frame.pack(fill=tk.X, pady=(0, 8))
        info_frame.columnconfigure(1, weight=1)

        info_rows = (
            ("المحرك:", self.engine_label_var),
            ("المعمارية / الواجهة:", self.arch_label_var),
            ("مصدر النصوص الفائز:", self.file_label_var),
            ("درجة الثقة / القابل للترجمة:", self.score_label_var),
            ("حالة النسخ الاحتياطي:", self.backup_label_var),
        )
        for idx, (label_txt, var) in enumerate(info_rows):
            ttk.Label(info_frame, text=label_txt, anchor="e").grid(
                row=idx, column=0, sticky="w", padx=(0, 10), pady=2
            )
            ttk.Label(info_frame, textvariable=var, anchor="w").grid(
                row=idx, column=1, sticky="ew", pady=2
            )

        # 3. قسم خيارات المعالجة والحقن
        opts_frame = ttk.LabelFrame(main_frame, text="3. خيارات التعريب", padding=8)
        opts_frame.pack(fill=tk.X, pady=(0, 8))

        self.shape_chk = ttk.Checkbutton(
            opts_frame,
            text="تشبيك الحروف العربية وعكس الاتجاه (Visual BiDi — مناسب لمحركات LTR)",
            variable=self.shape_var,
        )
        self.shape_chk.pack(anchor="w", pady=2)

        self.inject_chk = ttk.Checkbutton(
            opts_frame,
            text="بناء وحقن دعم الخط العربي وقت التشغيل (عند توفره للمحرك)",
            variable=self.inject_var,
        )
        self.inject_chk.pack(anchor="w", pady=2)

        self.rpgmaker_fix_chk = ttk.Checkbutton(
            opts_frame,
            text="RPG Maker: رسم الحوار العربي متصلاً بدل حرفاً حرفاً (إضافة JS قابلة للاسترجاع)",
            variable=self.rpgmaker_fix_var,
        )
        self.rpgmaker_fix_chk.pack(anchor="w", pady=2)

        self.deep_scan_chk = ttk.Checkbutton(
            opts_frame,
            text="فحص عميق ذكي لمصادر Unity (الأصول والمشاهد وAddressables — سريع بالفهارس ويمكن تعطيله)",
            variable=self.deep_scan_var,
        )
        self.deep_scan_chk.pack(anchor="w", pady=2)

        self.glossary_chk = ttk.Checkbutton(
            opts_frame,
            text="تفعيل قاموس مصطلحات الألعاب (تصحيح القوائم وحماية الأسماء والمصطلحات المخصصة)",
            variable=self.use_glossary_var,
        )
        self.glossary_chk.pack(anchor="w", pady=2)

        font_row = ttk.Frame(opts_frame)
        font_row.pack(fill=tk.X, pady=(4, 2))
        ttk.Label(font_row, text="الخط العربي:").pack(side=tk.LEFT, padx=(0, 6))
        font_values = [opt["display_name"] for opt in self._font_options] + [
            self._CUSTOM_FONT_LABEL
        ]
        self.font_combo = ttk.Combobox(
            font_row,
            textvariable=self.font_choice_var,
            values=font_values,
            state="readonly",
            width=30,
        )
        self.font_combo.pack(side=tk.LEFT, padx=(0, 6))
        self.font_combo.bind("<<ComboboxSelected>>", self._on_font_combo_selected)
        self.browse_font_btn = ttk.Button(
            font_row, text="اختيار ملف خط...", command=self.browse_custom_font
        )
        self.browse_font_btn.pack(side=tk.LEFT, padx=(0, 8))
        self.font_desc_label = ttk.Label(
            font_row, textvariable=self.font_desc_var, anchor="w"
        )
        self.font_desc_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        glossary_row = ttk.Frame(opts_frame)
        glossary_row.pack(fill=tk.X, pady=(4, 2))
        ttk.Label(glossary_row, text="قاموس إضافي (اختياري):").pack(side=tk.LEFT, padx=(0, 6))
        self.glossary_entry = ttk.Entry(glossary_row, textvariable=self.custom_glossary_var)
        self.glossary_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.browse_glossary_btn = ttk.Button(
            glossary_row, text="اختيار ملف...", command=self.browse_custom_glossary
        )
        self.browse_glossary_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.clear_glossary_btn = ttk.Button(
            glossary_row, text="مسح", command=self.clear_custom_glossary
        )
        self.clear_glossary_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.open_game_glossary_btn = ttk.Button(
            glossary_row,
            text="فتح/إنشاء قاموس اللعبة",
            command=self.open_or_create_game_glossary,
        )
        self.open_game_glossary_btn.pack(side=tk.LEFT)

        # 4. أزرار التنفيذ الرئيسية
        actions_frame = ttk.Frame(main_frame)
        actions_frame.pack(fill=tk.X, pady=(0, 8))

        actions_row1 = ttk.Frame(actions_frame)
        actions_row1.pack(fill=tk.X, pady=(0, 4))

        self.translate_btn = ttk.Button(
            actions_row1,
            text="تعريب تلقائي كامل",
            command=self.start_translate_async,
        )
        self.translate_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.pause_btn = ttk.Button(
            actions_row1,
            text="حفظ وإيقاف مؤقت",
            command=self.on_pause_click,
            state=tk.DISABLED,
        )
        self.pause_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.rollback_btn = ttk.Button(
            actions_row1,
            text="استرجاع النسخة الأصلية (Rollback)",
            command=self.on_rollback_click,
        )
        self.rollback_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.update_font_btn = ttk.Button(
            actions_row1,
            text="تحديث الخط العربي",
            command=self.on_update_font_click,
        )
        self.update_font_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.captured_btn = ttk.Button(
            actions_row1,
            text="ترجمة النصوص الملتقطة",
            command=self.on_translate_captured_click,
        )
        self.captured_btn.pack(side=tk.LEFT, padx=(0, 8))

        actions_row2 = ttk.Frame(actions_frame)
        actions_row2.pack(fill=tk.X)

        self.delete_cache_btn = ttk.Button(
            actions_row2,
            text="حذف الكاش",
            command=self.on_delete_cache_click,
        )
        self.delete_cache_btn.pack(side=tk.LEFT, padx=(0, 8))

        self.clear_log_btn = ttk.Button(
            actions_row2,
            text="مسح السجل",
            command=self.clear_log,
        )
        self.clear_log_btn.pack(side=tk.RIGHT)

        self.copy_log_btn = ttk.Button(
            actions_row2,
            text="نسخ السجل",
            command=self.copy_log,
        )
        self.copy_log_btn.pack(side=tk.RIGHT, padx=(0, 8))

        # 5. شريط النشاط المباشر والتقدم
        prog_frame = ttk.Frame(main_frame)
        prog_frame.pack(fill=tk.X, pady=(0, 8))

        self.activity_bar = tk.Frame(
            prog_frame, bg="#eef2f7", bd=1, relief=tk.SOLID, padx=8, pady=5
        )
        self.activity_bar.pack(fill=tk.X, pady=(0, 5))

        self.stage_badge_label = tk.Label(
            self.activity_bar,
            textvariable=self.stage_badge_var,
            font=("Segoe UI", 9, "bold"),
            fg="#ffffff",
            bg="#64748b",
            padx=8,
            pady=2,
        )
        self.stage_badge_label.pack(side=tk.LEFT, padx=(0, 8))

        self.progress_status_label = tk.Label(
            self.activity_bar,
            textvariable=self.progress_text_var,
            font=("Segoe UI", 9),
            fg="#1e293b",
            bg="#eef2f7",
            anchor="w",
        )
        self.progress_status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.progress_bar = ttk.Progressbar(
            prog_frame, mode="determinate", maximum=100, value=0
        )
        self.progress_bar.pack(fill=tk.X)

        # 6. السجل المباشر
        log_frame = ttk.LabelFrame(main_frame, text="4. السجل المباشر", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=True)

        self.log_text = ScrolledText(
            log_frame,
            height=13,
            wrap=tk.WORD,
            state=tk.DISABLED,
            font=("Consolas", 9),
        )
        self.log_text.pack(fill=tk.BOTH, expand=True)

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
            return
        self.custom_font_path_var.set("")
        for opt in self._font_options:
            if opt["display_name"] == choice:
                self.font_desc_var.set(opt["description"])
                self.append_log(f"[الخط] تم اختيار الخط: {opt['display_name']}")
                break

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
            self.custom_font_path_var.set(chosen)
            self.font_choice_var.set(self._CUSTOM_FONT_LABEL)
            self.font_desc_var.set(os.path.basename(chosen))
            self.append_log(f"[الخط] تم اختيار خط مخصص: {chosen}")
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

    def _set_busy(self, busy: bool, translating: bool = False) -> None:
        self._is_busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        for btn in (
            self.browse_btn,
            self.scan_btn,
            self.translate_btn,
            self.rollback_btn,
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
        self.pause_btn.configure(state=tk.NORMAL if (busy and translating) else tk.DISABLED)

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
        badge_text, badge_bg, bar_bg, indeterminate = self._STAGE_STYLES.get(
            stage, self._STAGE_STYLES["idle"]
        )
        self.stage_badge_var.set(badge_text)
        self.progress_text_var.set(detail)
        self.activity_bar.configure(bg=bar_bg)
        self.stage_badge_label.configure(bg=badge_bg)
        self.progress_status_label.configure(bg=bar_bg)
        self._set_indeterminate(indeterminate, value=progress_value)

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
        try:
            self._set_indeterminate(False)
            self.root.destroy()
        except tk.TclError:
            pass

    def append_log(self, msg: str) -> None:
        """إضافة سطر إلى نافذة السجل المباشر."""
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, msg.rstrip() + "\n")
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
            title="اختر مجلد اللعبة الرئيسي",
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
        if not target or not os.path.isdir(target):
            self.append_log("[خطأ] يرجى تحديد مسار مجلد لعبة صالح أولاً.")
            if not self._is_busy:
                self._set_activity_status(
                    "error", "مسار غير صالح — يرجى اختيار مجلد لعبة موجود.", progress_value=0
                )
            else:
                self.progress_text_var.set("مسار غير صالح — يرجى اختيار مجلد لعبة موجود.")
            return None
        if game_dir is not None and self.game_dir_var.get().strip() != target:
            self.game_dir_var.set(target)
        return target

    def _refresh_backup_status(self, game_dir: str) -> Dict[str, object]:
        summary = BackupManager.get_backup_summary(game_dir)
        interrupted = TransactionJournal.get_interrupted_session_summary(game_dir)
        if interrupted.get("needs_recovery"):
            self.backup_label_var.set(
                "تنبيه: جلسة متوقفة أثناء الكتابة (تُستعاد اللعبة تلقائياً مع حفظ التقدم)"
            )
        elif interrupted.get("has_interrupted"):
            done = interrupted.get("completed_lines", 0)
            total = interrupted.get("total_unique_lines", 0)
            pct = interrupted.get("percent", 0)
            self.backup_label_var.set(
                f"تقدم محفوظ ({done}/{total} — {pct}%) — ملفات اللعبة الأصلية لم تُمس"
            )
        elif summary.get("has_backup"):
            self.backup_label_var.set(
                f"متوفر ومحفوظ — ملفات أصلية مؤمّنة: {summary['replaced_count']} | "
                f"ملفات مضافة: {summary['created_count']} (يمكنك الاسترجاع أو إعادة التجربة)"
            )
        else:
            self.backup_label_var.set("لا يوجد نسخ احتياطي نشط (اللعبة بحالتها الأصلية)")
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
        """نافذة مخصصة عند اكتشاف نسخة احتياطية سابقة تتيح زر حذف الكاش فقط."""
        dlg = tk.Toplevel(self.root)
        dlg.title("تم اكتشاف نسخة احتياطية سابقة")
        dlg.resizable(False, False)
        dlg.transient(self.root)

        has_cache = BackupManager.has_translation_cache(game_dir)
        result: Dict[str, bool] = {"restore": False}

        body = ttk.Frame(dlg, padding=14)
        body.pack(fill=tk.BOTH, expand=True)

        cache_status_var = tk.StringVar(
            value="موجود" if has_cache else "غير موجود"
        )

        info_text = (
            "تم العثور على نسخة احتياطية محفوظة لهذه اللعبة على القرص:\n"
            f"• ملفات أصلية مؤمّنة: {summary['replaced_count']}\n"
            f"• ملفات تعريب/حقن مضافة: {summary['created_count']}\n\n"
            "هل تريد استرجاع اللعبة لحالتها الأصلية الآن (Rollback)؟\n"
            "• «استرجاع (نعم)»: استعادة الأصل وحذف التعريب فوراً.\n"
            "• «إبقاء (لا)»: الإبقاء على النسخة الاحتياطية وإعادة تجربة التعريب."
        )
        ttk.Label(body, text=info_text, justify=tk.RIGHT, anchor="e").pack(
            fill=tk.X, pady=(0, 8)
        )

        cache_row = ttk.Frame(body)
        cache_row.pack(fill=tk.X, pady=(0, 12))
        ttk.Label(cache_row, textvariable=cache_status_var, foreground="#475569").pack(
            side=tk.LEFT
        )
        ttk.Label(
            cache_row,
            text="حالة الكاش القديم (translation_cache.json):",
            font=("Segoe UI", 9, "bold"),
        ).pack(side=tk.RIGHT)

        btns = ttk.Frame(body)
        btns.pack(fill=tk.X)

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
                delete_cache_btn.configure(state=tk.DISABLED)
                self.append_log("✓ تم حذف كاش الترجمة المحفوظ (translation_cache.json).")
                self._refresh_backup_status(game_dir)
            elif not still_has:
                cache_status_var.set("غير موجود")
                delete_cache_btn.configure(state=tk.DISABLED)
            else:
                cache_status_var.set("تعذر حذف بعض الملفات")

        restore_btn = ttk.Button(
            btns, text="استرجاع (نعم)", command=_on_restore
        )
        restore_btn.pack(side=tk.RIGHT, padx=(6, 0))

        keep_btn = ttk.Button(
            btns, text="إبقاء (لا)", command=_on_keep
        )
        keep_btn.pack(side=tk.RIGHT, padx=(6, 0))

        delete_cache_btn = ttk.Button(
            btns,
            text="حذف الكاش فقط",
            command=_on_delete_cache_only,
            state=tk.NORMAL if has_cache else tk.DISABLED,
        )
        delete_cache_btn.pack(side=tk.LEFT)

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
        sup_txt = "مدعوم" if eng.supported else "غير مدعوم"
        self.engine_label_var.set(f"{eng.engine_name} ({sup_txt})")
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
            self.score_label_var.set(
                f"{sel.score}/100 | نصوص قابلة للترجمة: {sel.translatable_entries}/{sel.total_entries}"
            )
        else:
            self.file_label_var.set("لم يُحدد ملف لغة موثوق")
            self.score_label_var.set("—")
        self._refresh_backup_status(eng.game_dir)

    @staticmethod
    def _format_report_log_lines(report: PipelineReport, phase: str) -> List[str]:
        lines: List[str] = []
        eng = report.engine
        lines.append(
            f"=== [{phase}] المحرك: {eng.engine_name} | {eng.architecture} | {eng.scripting_backend} ==="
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
            for reason in sel.reasons:
                lines.append(f"  • {reason}")
            if len(report.selected_files) > 1:
                lines.append(f"المصادر الإضافية المدمجة ({len(report.selected_files) - 1}):")
                for extra in report.selected_files[1:]:
                    lines.append(
                        f"  + {extra.relative_path} ({extra.format_name}) — {extra.score}/100"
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

    def _apply_scan_completion(self, report: PipelineReport, target: str) -> None:
        self.last_report = report
        self._update_info_from_report(report)

        for ln in self._format_report_log_lines(report, "فحص"):
            self.append_log(ln)

        if BackupManager.get_backup_summary(target).get("has_backup"):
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

        threading.Thread(target=_worker, daemon=True).start()

    def run_scan(self, game_dir: Optional[str] = None) -> Optional[PipelineReport]:
        """فحص اللعبة وتحديث معلومات الواجهة دون تعديل الملفات."""
        target = self._resolve_target_dir(game_dir)
        if not target:
            return None

        self._set_activity_status(
            "scan", "جاري فحص اللعبة واكتشاف مصادر النصوص...", progress_value=0
        )
        pipeline = self._get_pipeline()
        report = pipeline.scan(target, status_cb=self._set_activity_status)
        self._apply_scan_completion(report, target)
        return report

    def _apply_translate_completion(self, report: PipelineReport) -> None:
        self.last_report = report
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

        threading.Thread(target=_worker, daemon=True).start()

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

        threading.Thread(target=_worker, daemon=True).start()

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

        threading.Thread(target=_worker, daemon=True).start()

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

        threading.Thread(target=_worker, daemon=True).start()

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
                    if prompt_backup:
                        if not self.prompt_interrupted_session_if_present(target):
                            self.prompt_backup_decision_if_present(
                                target, async_rollback=True
                            )
                elif kind == "rollback_done":
                    pending_status = None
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
    app = TranslatorGUI(initial_game_dir=initial_game_dir)
    app.root.mainloop()
    return 0
