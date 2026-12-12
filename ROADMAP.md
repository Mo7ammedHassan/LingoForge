# خارطة الطريق والخطط المستقبلية — أداة التعريب التلقائية (LingoForge)

> **آخر تحديث:** 2026-11-23  
> **نقطة البداية الحالية:** إتمام البند الأول (قاموس مصطلحات الألعاب والقاموس المخصص `GamingGlossary` — `141` اختباراً ناجحاً) بجانب دعم Unity وRPG Maker MV/MZ وGodot 3/4 وUnreal Engine.  
> **تنظيم الأولوية:** من الأعلى تأثيراً على جودة الترجمة وتجربة اللاعب (`P1`) إلى التوسع للمحركات الجديدة والتوزيع (`P4`).

---

## P1 — أعلى أثر فوري على جودة الترجمة وتجربة اللاعب

### 1. قاموس مصطلحات الألعاب والقاموس المخصص (`Gaming Glossary & Custom Dictionary`) — *[مُنجز]*
- **ما تم تنفيذه:**
  - إضافة القاموس الافتراضي المدمج في [assets/glossary/default_gaming_glossary.json](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/assets/glossary/default_gaming_glossary.json) بعبارات القوائم والإعدادات الشائعة بالعربية المنطقية وبنية `inline_terms` الموثقة.
  - إضافة وحدة [translators/glossary.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/translators/glossary.py) (`GamingGlossary`, `InlineTermRule`, `ensure_game_glossary_template`) بتسلسل الأولوية: **قاموس اللعبة (`.arabic_translator/glossary.json`) > قاموس مخصص من الواجهة/CLI (`--glossary`) > قاموس المستخدم العام (`assets/glossary/user_glossary.json`) > القاموس الافتراضي المدمج**.
  - طبقة `exact_ui`: مطابقة غير حساسة لحالة الأحرف مع حفظ المسافات وعلامات الترقيم ووسوم التنسيق الغلافية، وعدم إرسالها للمترجم السحابي مع تجاوز `translation_cache.json` القديم.
  - طبقة `inline_terms`: استبدال بحدود الكلمات بعد `mask_line` دون لمس الوسوم والمتغيرات وبعزل آمن للكاش.
  - التكامل الكامل في [core/pipeline.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/core/pipeline.py) (لمساري `translate` و`translate_captured_texts` مع إبقاء العربية منطقية لمحركات RTL وتشبيكها لمحركات LTR) و[core/models.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/core/models.py) (`TranslationStats.glossary_hits`).
  - دعم `--glossary` و`--no-glossary` في [main.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/main.py)، وإضافة خيارات التفعيل واختيار قاموس إضافي وزر إنشاء/فتح قاموس اللعبة في [ui/gui.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/ui/gui.py) (`141` اختباراً ناجحاً `OK`).

### 2. نافذة التصحيح السريع للترجمة ولوحة تشخيص ما بعد التشغيل (`Quick Override Editor & Post-Run Diagnostics`) — *[الخطوة القادمة]*
- **المشكلة الحالية:** تعديل جملة أو مصطلح بعد التجربة داخل اللعبة صعب يدوياً لأن النصوص المحفوظة في ملفات الألعاب LTR أو `ArabicOverride.json` تكون مشبّكة ومعكوسة (`Presentation Forms-B + Visual BiDi`). كما أن فحص `arabic_font_log.txt` و`arabic_captured_texts.txt` يتطلب فتح الملفات يدوياً.
- **النطاق المقترح:**
  - نافذة بحث وتعديل داخل [ui/gui.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/ui/gui.py): البحث بالنص الإنجليزي أو المفتاح، كتابة التصحيح بعربي طبيعي، ثم تطبيق التشبيك/العكس تلقائياً وحفظه في الملف المترجم أو `ArabicOverride.json` + الكاش.
  - لوحة تشخيص بعد التشغيل تعرض ملخص `arabic_font_log.txt` (حالة الخط، عدد النصوص المطبّقة، غير المطابق `unmatched`) مع زر مباشر لترجمة ودمج `arabic_captured_texts.txt` (`translate_captured_texts` الموجود في [core/pipeline.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/core/pipeline.py)).

### 3. مزوّد ترجمة سياقي اختياري (`Context-Aware LLM Translator`)
- **المشكلة الحالية:** الترجمة سطراً بسطر تفقد السياق في ألعاب القصة والحوارات (التذكير والتأنيث، صيغ المخاطَب، التعبيرات الاصطلاحية).
- **النطاق المقترح:**
  - إضافة مزوّد يطبّق `TranslatorProvider` داخل [translators/](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/translators/) يدعم:
    - نماذج محلية مجانية بدون إنترنت (مثل **Ollama** / `OpenAI-compatible` محلي).
    - مفاتيح API اختيارية (مثل Gemini / OpenAI) مع إبقاء Google Batch هو الخيار الافتراضي السريع والمجاني.
  - إرسال دفعات حوارية مع سياق المتحدث/المشهد وحفظ النتيجة في نفس نظام `WAL` + `translation_cache.json`.

---

## P2 — السرعة والمرونة وتخصيص العرض

### 4. تسريع الترجمة + ذاكرة ترجمة عالمية مشتركة (`Concurrency & Global Translation Memory`)
- **المشكلة الحالية:** إرسال الدفعات تسلسلياً يطيل وقت التعريب في الألعاب ذات آلاف السطور، كما تُعاد ترجمة عبارات القوائم المتكررة في كل لعبة جديدة.
- **النطاق المقترح:**
  - إرسال دفعات متوازٍ منضبط (`2–3` عمال كحد أقصى في [translators/google_batch.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/translators/google_batch.py)) مع آلية Backoff ذكية عند ظهور `429` وحماية كتابة `WAL` بقفل آمن.
  - ذاكرة ترجمة عالمية اختيارية (`global_translation_cache.json`) لعبارات القوائم الشائعة بين الألعاب.

### 5. تخصيص الخط العربي وتعدد اللغات المصدر (`Font Profiles & Multi-Source Language`)
- **المشكلة الحالية:**
  - بعض ألعاب الـ Pixel Art تبدو أجمل بخط بيكسل عربي بدلاً من الخط الافتراضي (`IBMPlexSansArabic-Regular.ttf`)، وقد تحتاج بعض الواجهات لتعديل مقياس الخط.
  - متغير `source_lang` مثبّت حالياً على `"en"` داخل [core/pipeline.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/core/pipeline.py).
- **النطاق المقترح:**
  - اختيار ملف خط مخصص أو خط بيكسل من [ui/gui.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/ui/gui.py) و[main.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/main.py) مع معامل مقياس اختياري (`font_scale`) في الحقن.
  - فتح اختيار اللغة المصدر (`auto` / `en` / `ja` / `zh` / `ko` / `ru`) لتعريب الألعاب غير الإنجليزية مباشرة.

---

## P3 — التوسّع لمحركات جديدة

### 6. دعم محرك **Ren'Py** — *[مُنجز]*
- **ما تم تنفيذه:**
  - إنشاء محوّل `engines/renpy/` (`detector.py`, `rpa_parser.py`, `rpyc_parser.py`, `rpy_parser.py`, `scanner.py`, `injector.py`, `adapter.py`) متوافق مع `GameEngineAdapter` ومحلل [formats/renpy_handler.py](file:///c:/Users/asus/OneDrive/Desktop/tr/translator/formats/renpy_handler.py) (`renpy_game`).
  - دعم استخراج النصوص بأمان (دون تنفيذ `pickle` خبيث) من أرشيفات `.rpa` (`RPA-2.0`/`3.0`/`3.2`)، وملفات `.rpyc`/`.rpymc` (`RENPY RPC2`)، وسكربتات `.rpy`/`.rpym`، والكشف التلقائي عن `game/tl/english/` للألعاب غير الإنجليزية، وحماية متغيرات/وسوم Ren'Py (`[var]`, `{tag}`, `%(name)s`, `[[`, `{{`).
  - نشر الترجمة بدون تعديل `.rpa`/`.rpyc` الأصلية عبر `game/tl/arabic/` (`zz_arabic_strings.rpy` و`zz_arabic_data.json` والخطوط العربية) مع `game/zz_arabic_translator.rpy` (متوافق مع Python 2.7 في Ren'Py 7 وPython 3 في Ren'Py 8) لتفعيل `config.rtl = True` والـ HarfBuzz/FriBidi الأصلي (`requires_arabic_shaping=False`) و`Rollback` كامل.

### 7. محركات إضافية حسب الحاجة العملية
- **GameMaker Studio (`data.win` / نصوص JSON/INI الخارجية):** استخراج النصوص وحقن الخط عند توفر ألعاب اختبار فعلية.
- **ألعاب وتطبيقات Electron / HTML5 (`asar` / `locales/*.json`):** تعريب مع دعم `dir="rtl"` التلقائي وحقن الخط عبر CSS.

---

## P4 — التوزيع وحالات متقدمة

### 8. حزمة توزيع مستقلة لنظام ويندوز (`.exe`)
- تغليف الأداة عبر `PyInstaller` / `Nuitka` مع تضمين `assets/fonts/` وثنائيات `injectors/unity_runtime/doorstop/` بحيث تعمل لدى اللاعبين بدون تثبيت Python.

### 9. ترقيات متقدمة لمحرك Unreal Engine
- دعم فك حزم **IoStore** (`.utoc` / `.ucas`) واستبدال خطوط `UFontFace` / Slate المعبأة عند غياب خط عربي احتياطي في الألعاب المبنية بوضع Shipping.
