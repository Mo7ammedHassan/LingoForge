# -*- coding: utf-8 -*-
"""اختبارات نظام السمات والألوان والواجهة الرسومية الحديثة."""

import os
import sys
import tempfile
import tkinter as tk
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.backup import BackupManager
from core.pipeline import AutoTranslatorPipeline
from translators.google_batch import GoogleBatchTranslator
from ui.gui import TranslatorGUI
from ui.theme import (
    DEFAULT_THEME_NAME,
    THEMES,
    THEME_ORDER,
    build_stage_styles,
    enable_windows_dpi_awareness,
    get_window_dpi_scale,
    is_valid_hex_color,
    load_theme_config,
    resolve_palette,
    save_theme_config,
)


class ThemeSystemTests(unittest.TestCase):
    def test_all_builtin_themes_resolve_valid_hex_tokens(self) -> None:
        required_keys = (
            "bg",
            "header_bg",
            "surface",
            "surface_alt",
            "surface_hover",
            "inset",
            "border",
            "text",
            "text_secondary",
            "text_muted",
            "primary",
            "primary_hover",
            "on_primary",
            "accent",
            "accent_hover",
            "on_accent",
            "warning",
            "warning_bg",
            "warning_fg",
            "danger",
            "danger_bg",
            "danger_fg",
            "success",
            "disabled_bg",
            "disabled_fg",
            "log_header",
            "log_success",
            "log_warning",
            "log_error",
        )
        for name in THEME_ORDER:
            self.assertIn(name, THEMES)
            pal = resolve_palette(name)
            for key in required_keys:
                self.assertIn(key, pal, f"Missing {key} in {name}")
                self.assertTrue(
                    is_valid_hex_color(pal[key]),
                    f"Invalid hex {pal[key]!r} for {name}.{key}",
                )
            stages = build_stage_styles(pal)
            for stage_key in ("idle", "scan", "translate", "commit", "done", "paused", "error"):
                self.assertIn(stage_key, stages)

    def test_theme_config_roundtrip_and_invalid_json_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = os.path.join(tmp, "ui_theme.json")

            # غياب الملف يرجع الافتراضي بدون إنشاء ملف
            name, ov = load_theme_config(cfg)
            self.assertEqual(name, DEFAULT_THEME_NAME)
            self.assertEqual(ov, {})
            self.assertFalse(os.path.exists(cfg))

            # حفظ وقراءة مع تصفية الألوان غير الصالحة (باستخدام قالب غير افتراضي)
            ok = save_theme_config(
                "midnight",
                {"primary": "#3b82f6", "accent": "not-a-hex"},
                cfg,
            )
            self.assertTrue(ok)
            name2, ov2 = load_theme_config(cfg)
            self.assertEqual(name2, "midnight")
            self.assertEqual(ov2, {"primary": "#3B82F6"})

            # اشتقاق تلقائي لألوان التمرير والتباين عند تخصيص لون واحد
            pal = resolve_palette("midnight", ov2)
            self.assertEqual(pal["primary"], "#3B82F6")
            self.assertNotEqual(pal["primary_hover"], THEMES["midnight"]["primary_hover"])
            self.assertTrue(is_valid_hex_color(pal["on_primary"]))

            # ملف معطوب لا يسبب استثناء
            with open(cfg, "w", encoding="utf-8") as fh:
                fh.write("{corrupt json")
            name3, ov3 = load_theme_config(cfg)
            self.assertEqual(name3, DEFAULT_THEME_NAME)
            self.assertEqual(ov3, {})


class ModernGuiTests(unittest.TestCase):
    def _make_root(self) -> tk.Tk:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"تعذر تهيئة Tkinter في هذه البيئة: {exc}")
        root.withdraw()
        return root

    def test_gui_live_theme_switching_tabs_preview_and_collapsible_log(self) -> None:
        enable_windows_dpi_awareness()
        root = self._make_root()
        try:
            scale = get_window_dpi_scale(root)
            self.assertGreaterEqual(scale, 1.0)
            self.assertLessEqual(scale, 2.5)

            app = TranslatorGUI(root=root, initial_game_dir="")
            self.assertEqual(app.stage_badge_var.get(), "جاهز")
            self.assertFalse(hasattr(app, "clear_cache_chk"))
            self.assertFalse(hasattr(app, "rollback_clear_cache_chk"))

            # التحقق من ThemedCheckbutton (الضغط + التعديل البرمجي للمتغير + تغيير السمة)
            orig_inject = app.inject_var.get()
            app.inject_chk.invoke()
            self.assertEqual(app.inject_var.get(), not orig_inject)
            app.inject_var.set(False)
            self.assertEqual(app.inject_chk._box.cget("text"), "")
            app.inject_var.set(True)
            self.assertEqual(app.inject_chk._box.cget("text"), "✓")

            # تبديل التبويبات دون أخطاء
            app._select_tab("advanced")
            self.assertEqual(app._active_tab, "advanced")
            app._select_tab("quick")
            self.assertEqual(app._active_tab, "quick")

            # تبديل السمات والألوان المخصصة لحظياً (بدون كتابة على قرص المشروع)
            for theme_name in ("charcoal", "forest", "soft_light", "midnight"):
                app.apply_theme(theme_name, overrides={}, persist=False)
                self.assertEqual(app._theme_name, theme_name)
                self.assertEqual(app._palette["bg"], THEMES[theme_name]["bg"])

            app.apply_theme("midnight", overrides={"primary": "#3B82F6"}, persist=False)
            self.assertEqual(app._palette["primary"], "#3B82F6")
            self.assertEqual(app.translate_btn.cget("bg").upper(), "#3B82F6")

            # شريط التقدم الحتمي والمتحرك
            app._set_activity_status("scan", "فحص...", progress_value=0)
            self.assertTrue(app._progress_indeterminate)
            app._set_activity_status("translate", "ترجمة...", progress_value=55)
            self.assertFalse(app._progress_indeterminate)
            self.assertEqual(str(app.progress_bar.cget("mode")), "determinate")
            self.assertEqual(app.progress_pct_var.get(), "55%")

            # المعاينة الحية للخط وطي/فتح السجل وتصنيف السطور
            if "Vazirmatn" in list(app.font_combo["values"]):
                app.font_choice_var.set("Vazirmatn")
                app._on_font_combo_selected()
            app.append_log("=== [فحص] اختبار ===")
            app.append_log("✓ تم بنجاح")
            app.append_log("[تحذير] تنبيه")
            app.append_log("[خطأ] خطأ")
            app._toggle_log_panel()
            self.assertFalse(app._log_expanded)
            app._toggle_log_panel()
            self.assertTrue(app._log_expanded)
        finally:
            root.destroy()

    def test_redesigned_backup_dialog_preserves_widget_contract(self) -> None:
        root = self._make_root()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                f_path = os.path.join(tmp, "strings.json")
                with open(f_path, "w", encoding="utf-8") as fh:
                    fh.write('{"Play": "Play"}')
                BackupManager.backup_file(tmp, f_path)
                with open(f_path, "w", encoding="utf-8") as fh:
                    fh.write('{"Play": "لعب"}')
                cache_path = os.path.join(
                    BackupManager.get_state_dir(tmp), "translation_cache.json"
                )
                GoogleBatchTranslator._save_cache_atomic(cache_path, {"Play": "لعب"})

                app = TranslatorGUI(
                    root=root, initial_game_dir="", pipeline=AutoTranslatorPipeline()
                )

                def _drive_dialog() -> None:
                    dlg = app._last_backup_dialog
                    w = dlg._dialog_widgets
                    self.assertIn("restore_btn", w)
                    self.assertIn("keep_btn", w)
                    self.assertIn("delete_cache_btn", w)
                    self.assertIn("cache_status_var", w)
                    self.assertEqual(str(w["delete_cache_btn"].cget("state")), "normal")
                    w["delete_cache_btn"].invoke()
                    self.assertEqual(str(w["delete_cache_btn"].cget("state")), "disabled")
                    w["keep_btn"].invoke()

                root.after(50, _drive_dialog)
                restored = app.prompt_backup_decision_if_present(tmp, async_rollback=False)
                self.assertFalse(restored)
                self.assertFalse(BackupManager.has_translation_cache(tmp))
        finally:
            root.destroy()

    def test_action_buttons_and_completed_banner_lifecycle(self) -> None:
        import json

        root = self._make_root()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                # بناء لعبة RPG Maker MV/MZ بسيطة قابلة للتعريب
                www_dir = os.path.join(tmp, "www")
                data_dir = os.path.join(www_dir, "data")
                os.makedirs(data_dir, exist_ok=True)
                with open(os.path.join(tmp, "Game.exe"), "wb") as fh:
                    fh.write(b"MZ" + b"\x00" * 64)
                with open(os.path.join(www_dir, "index.html"), "w", encoding="utf-8") as fh:
                    fh.write("<html><body></body></html>")
                with open(os.path.join(data_dir, "System.json"), "w", encoding="utf-8") as fh:
                    json.dump({"gameTitle": "Fresh Game", "terms": {"basic": ["Level", "LV"]}}, fh)

                def fake_ep(batch_text, _ep, _sl, _tl):
                    return "\n".join("ع:" + ln for ln in batch_text.splitlines())

                pipe = AutoTranslatorPipeline(
                    translator=GoogleBatchTranslator(inter_batch_delay=0.0, endpoint_caller=fake_ep)
                )
                app = TranslatorGUI(root=root, initial_game_dir="", pipeline=pipe)
                app.inject_var.set(False)
                root.update_idletasks()

                # 1) بدون مجلد: زر Rollback معطل وبلونه المطفي وزر التعريب ظاهر ونشط
                self.assertEqual(str(app.rollback_btn.cget("state")), "disabled")
                self.assertEqual(app.rollback_btn.cget("bg"), app._palette["disabled_bg"])
                self.assertEqual(str(app.translate_btn.cget("state")), "normal")
                self.assertEqual(app._completed_banner.winfo_manager(), "")

                # 2) بعد فحص لعبة حديثة غير معربة: زر Rollback يبقى معطلاً ومطفياً
                scan_rep = app.run_scan(tmp)
                self.assertIsNotNone(scan_rep)
                self.assertTrue(scan_rep.success)
                root.update_idletasks()
                self.assertEqual(str(app.rollback_btn.cget("state")), "disabled")
                self.assertEqual(app.rollback_btn.cget("bg"), app._palette["disabled_bg"])
                self.assertEqual(app.translate_btn.winfo_manager(), "pack")
                self.assertEqual(str(app.translate_btn.cget("state")), "normal")
                self.assertEqual(app._completed_banner.winfo_manager(), "")

                # 3) بعد اكتمال التعريب: تختفي أزرار التعريب/الإيقاف وتظهر شارة الاكتمال، ويتفعل Rollback
                tr_rep = app.run_translate_sync(tmp)
                self.assertIsNotNone(tr_rep)
                self.assertTrue(tr_rep.success)
                root.update_idletasks()
                self.assertEqual(app.translate_btn.winfo_manager(), "")
                self.assertEqual(app.pause_btn.winfo_manager(), "")
                self.assertEqual(str(app.translate_btn.cget("state")), "disabled")
                self.assertEqual(app._completed_banner.winfo_manager(), "pack")
                self.assertIn("مكتمل", app._completed_badge.cget("text"))
                self.assertEqual(str(app.rollback_btn.cget("state")), "normal")
                self.assertEqual(app.rollback_btn.cget("bg"), app._palette["danger_bg"])

                # تبديل السمة أثناء ظهور شارة الاكتمال يحدث ألوانها بسلاسة
                app.apply_theme("soft_light", overrides={}, persist=False)
                self.assertEqual(app._completed_banner.cget("bg"), app._palette["success_bg"])
                self.assertEqual(app._completed_badge.cget("bg"), app._palette["success"])

                # 4) بعد الاسترجاع (Rollback): تختفي شارة الاكتمال ويعود زر التعريب وينطفئ زر Rollback
                _restored, warnings = app.run_rollback(tmp)
                self.assertEqual(warnings, [])
                root.update_idletasks()
                self.assertEqual(app._completed_banner.winfo_manager(), "")
                self.assertEqual(app.translate_btn.winfo_manager(), "pack")
                self.assertEqual(str(app.translate_btn.cget("state")), "normal")
                self.assertEqual(app.pause_btn.winfo_manager(), "pack")
                self.assertEqual(str(app.pause_btn.cget("state")), "disabled")
                self.assertEqual(str(app.rollback_btn.cget("state")), "disabled")
                self.assertEqual(app.rollback_btn.cget("bg"), app._palette["disabled_bg"])
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
