# LingoForge (`translator/`) — Known Issues, Future Hazards & Technical Debt Audit

> **Audit Date:** 2026-12-03 / 2026-12-13  
> **Project Root:** `c:\Users\asus\OneDrive\Desktop\tr\translator`  
> **Baseline Test Suite:** `cd translator; python -m unittest discover -s tests -q` (**291 tests passing**, including `Batch1HardeningRegressionTests`, `UnityFontMetricsAndFamilyRegressionTests`, `Batch2UnityStabilityRegressionTests`, `Batch3UnrealHardeningTests`, `HollowKnightAndLegacyTmpRegressionTests`, `Batch4UnrealProxyHardeningTests`, `Batch5CoreHardeningTests`, `Batch5FormatHandlersHardeningTests`, `RenPySupportTests`, `Batch7GodotRenPyDeepSmartTests`, `Batch6bGodotRpgmCrossHardeningTests`, `Batch7OpsPackagingHardeningTests`, and `Batch8SecurityAndHardeningTests`)

---

## AI Agent Usage Guide

Read this section before picking up any issue from this backlog:

0. **Root-Cause First (الهدف هو جذر المشكلة وليس اللعبة):**
   - Test games exist solely to expose gaps and engine-level bugs in `translator/`. Always fix the underlying root cause in `translator/` and every similar pattern across versions/engines — never patch a single game as a workaround. Once verified and covered by regression tests, the test game itself is disposable.

1. **Runtime Constraints (Zero Third-Party Python Dependencies):**
   - Core Python code in `translator/` MUST stay pure Python standard library (`ctypes`, `struct`, `zlib`, `gzip`, `lzma`, `json`, `re`, `tkinter`, `urllib`, etc.) unless an explicitly optional feature is gated. Do not introduce PyPI dependencies without explicit user approval.
   - Windows is the primary target (`pwsh`, Win32 APIs, MSVC/Roslyn/Doorstop/MASM).
2. **Backward Compatibility & Safety:**
   - Preserve existing public function signatures, CLI flags (`main.py`), GUI behavior (`ui/gui.py`), and JSON schemas (`backup_manifest.json`, `session_state.json`, `translation_cache.json`, `ArabicOverride.json`) unless migration logic handles legacy files.
   - Always check all callers with `Select-String` / `rg` before altering shared helpers (`core/backup.py`, `arabic/shaper.py`, `arabic/protector.py`, `formats/base.py`, `engines/base.py`).
3. **Verification Workflow for Every Fix:**
   - Add targeted regression tests in `tests/test_translator_pipeline.py` (or split test modules if refactoring `OPS-02`).
   - Run the full suite after the final edit:
     ```pwsh
     cd translator; python -m unittest discover -s tests -q
     ```
   - Do not mark an issue `[x]` unless the fix is implemented, diff-reviewed for unintended side effects, and verified with passing tests.
4. **Status Tracking:**
   - `[x]` = Fixed and verified by regression tests.
   - `[ ]` = Open — ready for planning and execution.

---

## Summary & Suggested Execution Batches

| Subsystem | Resolved (`[x]`) | Critical (`[ ]`) | High (`[ ]`) | Medium (`[ ]`) | Low (`[ ]`) | Total Open |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| Core, Pipeline, GUI, Translator & Formats | 26 | 0 | 0 | 0 | 0 | 0 |
| Unreal Engine & Native C++ Proxy | 20 | 0 | 1 | 0 | — | 1 |
| Unity Engine & C# Runtime Injector | 11 | 0 | 1 | 0 | 0 | 1 |
| Godot Engine | 5 | 0 | 0 | 0 | 0 | 0 |
| Ren'Py Engine | 9 | 0 | 0 | 0 | 0 | 0 |
| RPG Maker MV / MZ | 3 | 0 | 1 | 0 | 0 | 1 |
| Cross-Engine, Security, Packaging & Repo | 8 | 0 | 1 | 1 | 0 | 2 |
| **Total** | **82** | **0** | **4** | **1** | **0** | **5** |

> *Note:* `UNREAL-20`, `CORE-20`, `OPS-01`, and `OPS-02` bundle multiple cohesive Medium/Low sub-items with exact per-item file locations so nothing from the audit is lost.

### Recommended Batch Order
- **Batch 1 (Done `[x]`):** `CORE-01`, `CORE-02`, `CORE-03`, `RPGM-01`, `GODOT-01` (`Batch1HardeningRegressionTests`).
- **Batch 2 (Done `[x]` — Unity 6 & IL2CPP Stability):** `UNITY-01` .. `UNITY-08` (`UnityFontMetricsAndFamilyRegressionTests`, `Batch2UnityStabilityRegressionTests`).
- **Batch 3 (Done `[x]` — Unreal Engine Python Pipeline, IoStore & UE 5.4+/5.5+):** `UNREAL-01`, `UNREAL-04` .. `UNREAL-12`, `UNREAL-14` .. `UNREAL-17`, `UNREAL-19`, plus all Python sub-items of `UNREAL-20` (`Batch3UnrealHardeningTests`).
- **Post-Batch 3 Hotfix (Done `[x]` — Hollow Knight / Legacy TMP 1.0.x, M2H & Multi-Scene Scan Speed):** `CORE-21`, `UNITY-09` .. `UNITY-11` (`HollowKnightAndLegacyTmpRegressionTests`).
- **Batch 4 (Done `[x]` — Unreal Native C++ Proxy & System32 Exports):** `UNREAL-02`, `UNREAL-03`, `UNREAL-13`, `UNREAL-18`, plus remaining C++/ASM sub-items of `UNREAL-20` (#5, C++ parts of #6 & #11) (`Batch4UnrealProxyHardeningTests` + MSVC/MASM rebuilt `version.dll` / `winhttp.dll` / `dwmapi.dll`).
- **Batch 5 (Done `[x]` — GUI Concurrency, Worker Protocol, GoogleBatch & Format Handlers):** `CORE-04` .. `CORE-20` (`Batch5CoreHardeningTests`, `Batch5FormatHandlersHardeningTests`).
- **Batch 6a (Done `[x]` — Ren'Py Root-Cause Hardening & Cross-Engine Backup/Registry):** `RENPY-01` .. `RENPY-09`, `CROSS-01`, `CROSS-03`, plus Ren'Py `zlib` bounds of `CROSS-02` (`RenPySupportTests`).
- **Batch 6b (Done `[x]` — Godot, RPG Maker & Remaining Cross-Engine Cleanup):** `GODOT-02` .. `GODOT-05`, `RPGM-02`, `RPGM-03`, `CROSS-02` (Unity/Godot), `CROSS-04` (`Batch6bGodotRpgmCrossHardeningTests`).
- **Batch 7 (Done `[x]` — Packaging, PyInstaller Readiness & Repo Hygiene):** `OPS-01`, `OPS-02` (`Batch7OpsPackagingHardeningTests`).
- **Batch 8 (Done `[x]` — Security, DoS, Backup Safety & Core Hardening):** `SEC-01`, `SEC-02`, `CORE-22` .. `CORE-26` (`Batch8SecurityAndHardeningTests`).
- **Batch 9 (Planned `[ ]` — Runtime C++/C#/JS, DLL Trust Boundary & Win32 Ops):** `SEC-03`, `RPGM-04`, `UNREAL-21`, `UNITY-12`, `OPS-03`.

---

## 1. Resolved Issues (Batch 1, Batch 2, Batch 3, Batch 4, Batch 5, Batch 6a, Batch 6b, Batch 7 & Batch 8 — Verified)

- [x] **CORE-01 — Nested rich-text tags sentinel leak & greedy multiline tags (`arabic/shaper.py`)** `[Critical]`
  - **Fix Applied:** Restored `tag_placeholders` in reverse order in `bidi_line_visual`; prevented same-name cross-nesting across the 5 paired-tag regexes; gated `process_text` multiline wrappers via `_is_outer_tag_wrapping_whole` and fixed attribute-less multiline tags (`<b>...\n...</b>`); tightened `_SHAPER_ANGLE_TAG_RE` and `_SHAPER_PRINTF_RE`.
  - **Verification:** `Batch1HardeningRegressionTests.test_shaper_nested_and_multiline_tags`.

- [x] **CORE-02 — Placeholder `<[^>]+>` greediness, missing C printf length modifiers, `extra_re.flags` loss, & sequential unmask clobbering (`arabic/protector.py`)** `[High]`
  - **Fix Applied:** Replaced `<[^>]+>` with `_ANGLE_TAG_RE` and expanded `_PRINTF_VAR_RE` (`%lld`, `%llu`, `%zu`, `%I64d`, etc.); preserved `extra_re.flags` scoped inside `_compile_combined_placeholder_re`; made `_normalize_corrupted_tokens` Arabic-digit aware with single-claim limit for `[0]`; converted `unmask_line` to a two-pass sentinel replacement (`\uE002PH{idx}\uE003`).
  - **Verification:** `Batch1HardeningRegressionTests.test_protector_hardening_angles_printf_flags_and_unmask`.

- [x] **CORE-03 — Stale `.bak` surviving `rollback()`, absolute paths breaking moved/copied folders, & unhandled `OSError` in `rollback()` (`core/backup.py`)** `[Critical]`
  - **Fix Applied:** Tracked `bak_created_by_tool` and `internal_backup_rel`; removed tool-created `.bak` and internal backups upon successful restore (while protecting pre-existing `.bak`); added `_resolve_entry_paths` to resolve in-game files relative to current `game_dir`; wrapped per-file restore in `try/except OSError` and checked `.prev` manifest in `get_backup_summary`.
  - **Verification:** `Batch1HardeningRegressionTests.test_backup_bak_lifecycle_moved_copied_and_partial_oserror`.

- [x] **RPGM-01 — `System.json` `encryptionKey` and top-level technical keys flagged as translatable (`engines/rpgmaker/scanner.py`)** `[Critical]`
  - **Fix Applied:** Added `.encryptionkey` to `IGNORED_EXACT_SUFFIXES`, derived `IGNORED_EXACT_LEAF_KEYS`, added `HEX_HASH_RE` (`32..64` hex chars), and filtered leaf keys directly in `is_translatable_value`.
  - **Verification:** `Batch1HardeningRegressionTests.test_rpgmaker_encryption_key_and_root_keys`.

- [x] **GODOT-01 — Wrong RSRC Variant type IDs in `engines/godot/pck_parser.py`** `[Critical]`
  - **Fix Applied:** Aligned `_RSRC_VARIANT_*` constants with Godot `core/io/resource_format_binary.cpp` (`NODE_PATH=22`, `RID=23`, `OBJECT=24`, `INPUT_EVENT=25`, `DICTIONARY=26`, `ARRAY=30`, `PACKED_FLOAT32_ARRAY=33`, `PACKED_STRING_ARRAY=34`, `STRING_NAME=44`, `PACKED_INT64_ARRAY=48`, `PACKED_FLOAT64_ARRAY=49`, etc.) and added bounds checks in `_read_rsrc_variant`.
  - **Verification:** `Batch1HardeningRegressionTests.test_godot_rsrc_real_spec_variant_ids`.

- [x] **UNITY-07 — Custom Arabic font (`--font`) ignored on UGUI/IL2CPP, `AmbiguousMatchException` on TMP fallback, & bloated `FaceInfo` metrics blanking fixed-height TMP `Truncate` UI controls (`injectors/unity_runtime/ArabicRuntimeInjector.cs`)** `[High]`
  - **Fix Applied:** Added `OverrideTranslationStore.ReadTtfFamilyNames` + `GetBundledArabicFontFamilies` to parse OpenType/TTF `name` tables dynamically and replace all 5 hardcoded `"IBM Plex Sans Arabic"` lookup arrays across Mono TMP/UGUI/Interop and IL2CPP; disambiguated `FontEngine.TryAddGlyphToTexture` 8-arg `(uint, ..., Texture2D, out Glyph)` overload; added `NormalizeArabicFaceInfo` (Mono dynamic & FontEngine paths) and `NormalizeNativeTmpFaceInfo` (IL2CPP) clamping bloated `hhea` vertical metrics (`ascentLine <= 0.95*ps`, `descentLine >= -0.30*ps`, `lineHeight <= 1.30*ps`) so fonts like Noto Kufi Arabic fit fixed-height `TextOverflowModes.Truncate` buttons without blanking text.
  - **Verification:** `UnityFontMetricsAndFamilyRegressionTests` + real Mono/TMP build & `update-font` against `Subnautica: Below Zero`.

- [x] **UNITY-01 — Unity 6 (`6000.x`) merged TMP detection & `USE_TMP` compilation (`engines/unity/detector.py`, `il2cpp_metadata.py`, `injector.py`)** `[Critical]`
  - **Fix Applied:** Added `_dll_has_tmp_markers` in `detector.py`, Interop `UnityEngine.UI.dll` inspection in `detect_il2cpp_ui_frameworks_from_files`, and merged `UnityEngine.UI.dll` `TMP_Text`/`TMP_FontAsset`/`TextMeshProUGUI` inspection in `UnityInjector.compile_injector` so Unity 6 games without standalone `Unity.TextMeshPro.dll` set `has_tmp=True` and compile with `/define:USE_TMP`.
  - **Verification:** `Batch2UnityStabilityRegressionTests.test_unity6_merged_tmp_detection_and_compilation`.

- [x] **UNITY-02 — IL2CPP `CreateNativeTmpFontAsset` 7-arg overload collision (`injectors/unity_runtime/ArabicRuntimeInjector.cs`)** `[Critical]`
  - **Fix Applied:** Bound `il2cpp_class_get_methods`, `il2cpp_method_get_name`, `il2cpp_method_get_param_count`, `il2cpp_method_get_param`, `il2cpp_class_from_il2cpp_type`, `il2cpp_class_get_name`, `il2cpp_class_get_namespace`, `il2cpp_type_get_name`, and `il2cpp_free`; added `FindMethodByParamTypesInHierarchy` to strictly match `CreateFontAsset(System.String, ...)` vs `CreateFontAsset(UnityEngine.Font, ...)` and disambiguate `CreateDynamicFontFromOSFont(System.String, System.Int32)` and `Font..ctor(System.String)`.
  - **Verification:** `Batch2UnityStabilityRegressionTests.test_il2cpp_overload_disambiguation_prot_restore_and_gc_safety`.

- [x] **UNITY-03 — BepInEx 6 IL2CPP & MelonLoader IL2CPP loadable plugin adapters (`engines/unity/injector.py`, `injectors/unity_runtime/ArabicRuntimeInjector.cs`)** `[Critical]`
  - **Fix Applied:** Added conditional `LingoForgeBepInExPlugin` (`[BepInPlugin]`/`BasePlugin` for both `BepInEx.Unity.IL2CPP` and `BepInEx.IL2CPP`) and `LingoForgeMelonMod` (`[assembly: MelonInfo]`/`MelonMod` supporting both `OnInitializeMelon` and `OnApplicationStart`); updated `compile_il2cpp_injector` with `_resolve_il2cpp_mod_loader_build` and `_collect_dotnet6_base_refs` (failing explicitly when loader core DLLs are missing).
  - **Verification:** `Batch2UnityStabilityRegressionTests.test_il2cpp_bepinex6_and_melonloader_real_adapter_compilation`.

- [x] **UNITY-04 — `TryInstallMethodInfoHook` `VirtualProtect` restoration & failure handling (`injectors/unity_runtime/ArabicRuntimeInjector.cs`)** `[Critical]`
  - **Fix Applied:** Checked `VirtualProtect` return value before writing `methodInfo`, immediately restored `oldProt` inside `finally`, and added `RestoreMethodInfoHook()` before falling back to `TryInstallWndProcHook`.
  - **Verification:** `Batch2UnityStabilityRegressionTests.test_il2cpp_overload_disambiguation_prot_restore_and_gc_safety`.

- [x] **UNITY-05 — Mono `ManagedMethodDetour` W^X trampoline, arch gate, short-method guard, & Unity 2018+ IMGUI icalls (`injectors/unity_runtime/ArabicRuntimeInjector.cs`)** `[High]`
  - **Fix Applied:** Added PE machine verification via `kernel32.dll` (`IsSupportedDetourArchitecture`), x86/x64 instruction boundary & short-method validator (`TryComputeRelocatablePrologueLength` / `HasSafeReplacementPrologue`), W^X (`PAGE_READWRITE` -> `PAGE_EXECUTE_READ`) executable trampoline with register-preserving jump-back (`FF 25 00 00 00 00`) and dedicated `[NoInlining]` `Trampoline_*` stubs (removing `BeginOriginalCall`/`EndOriginalCall` unpatch-repatch races), plus `DoLabel_Injected`/`DoButton_Injected` fallback in `MonoImGuiInterceptor`.
  - **Verification:** `Batch2UnityStabilityRegressionTests.test_mono_trampoline_detour_live_execution_and_imgui_injected`.

- [x] **UNITY-06 — IL2CPP GC pinning, write barrier, main-thread I2 overrides, & concrete `List<T>` lookup (`injectors/unity_runtime/ArabicRuntimeInjector.cs`)** `[High]`
  - **Fix Applied:** Bound `il2cpp_gchandle_new`/`il2cpp_gchandle_free`/`il2cpp_gc_wbarrier_set_field`; pinned `_nativeArabicOsFont` and `_nativeArabicFontAsset` via `PinIl2CppObject`; routed `langsArr` element writes through `WriteIl2CppManagedRef`; resolved concrete `List<T>`/`LanguageSourceData`/`TermData` classes via `_objectGetClass`; moved native `ApplyNativeI2LocalizationOverrides` exclusively onto main-thread ticks.
  - **Verification:** `Batch2UnityStabilityRegressionTests.test_il2cpp_overload_disambiguation_prot_restore_and_gc_safety`.

- [x] **UNITY-08 — Unity 6 Addressables 2.x `catalog.bin` & SerializedFile v23+ TypeTree support (`engines/unity/detector.py`, `scanner.py`, `assets_extractor.py`)** `[Medium]`
  - **Fix Applied:** Added `_is_addressables_catalog_filename` and linear ASCII/UTF-16LE `catalog.bin` bundle path extraction (`_parse_addressables_binary_catalog`) for priority localization bundles; implemented SerializedFile v23+ `TypeTreeNodeInfoHandler` (`Hash128` + `serialized_size` + `mhtt` blob) parsing in `_parse_serialized_file_metadata` and matching `enable_type_tree` emission in `build_unity_serialized_file_blob`.
  - **Verification:** `Batch2UnityStabilityRegressionTests.test_unity6_addressables_catalog_bin_and_serialized_file_v23_typetree`.

- [x] **UNREAL-01 — Unseeded `DefaultEngine.ini` shadowing packaged engine config (`engines/unreal/injector.py`)** `[Critical]`
  - **Fix Applied:** Updated `UnrealInjector._deploy_font_and_ini` to seed `Config/DefaultEngine.ini` from both `.pak` (`extract_pak_entry_by_path`) and IoStore `.utoc`/`.ucas` (`extract_iostore_entry_by_path`) sorted by `pak_patch_priority` with `aes_key`; prevented creating an unseeded loose `DefaultEngine.ini` on packaged builds; removed bogus `[/Script/Engine.Engine] ArabicFontPath`.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal01_default_engine_seeding_and_no_shadowing` + updated `test_translator_pipeline.py` end-to-end fixtures.

- [x] **UNREAL-04 — User `--aes-key` propagation across format handlers, IoStore, and injector (`engines/unreal/`, `formats/unreal_pak_handler.py`)** `[Critical]`
  - **Fix Applied:** Added thread-safe registered/container AES key caches (`register_game_aes_key`, `get_registered_game_aes_key`, `get_cached_container_aes_key`) in `aes_finder.py`; cached/threaded keys even for unencrypted-index / entry-encrypted `.pak`s (`pak_parser.py`) and `.utoc`/`.ucas` with PE scan fallback (`iostore_parser.py`); threaded `aes_key` across `UnrealAdapter`, `unreal_pak_handler.py`, `font_patcher.py`, `uasset_datatable.py`, `uasset_ftext_extractor.py`, `offline_font_patcher.py`, and `injector.py`.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal04_19_aes_propagation_negative_cache_and_avx2_pe_scan`.

- [x] **UNREAL-05 — OOM hazard in `_classify_datatable_text_render_rows` (`engines/unreal/uasset_datatable.py`)** `[Critical]`
  - **Fix Applied:** Eliminated `asset_records` raw-buffer retention by streaming `.uasset`/`.umap` assets one-by-one across `.pak`s, IoStore containers, and loose files (O(1) raw memory).
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal05_06_ue54_datatable_and_iostore_only_extraction`.

- [x] **UNREAL-06 — UE 5.4+/5.5+ asset parsing & IoStore support for DataTables and Offline UFonts (`engines/unreal/`)** `[High]`
  - **Fix Applied:** Implemented unified `parse_uasset_property_tag` (`font_patcher.py`) handling UE4–UE5.6+ including `FPropertyTypeName` (`>= 1012`), `SavedHash` 20B (`>= 1011`), `DoubleProperty`, `SoftObjectProperty`, and `ArrayProperty`; removed `file_version_ue5 >= 1012` rejections in `uasset_datatable.py` and `offline_font_patcher.py`; wired IoStore `.utoc`/`.ucas` scanning into `discover_game_font_faces`, `extract_unreal_datatable_strings`, and `patch_game_offline_ufonts`.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal05_06_ue54_datatable_and_iostore_only_extraction`, `test_unreal10_12_font_patcher_ue54_summary_and_icon_cjk_guards`, and `test_unreal10_offline_ufont_multimip_multipage_and_iostore`.

- [x] **UNREAL-07 — UE5 unversioned Zen `.uasset` DataAssets skipped & UE 4.26–4.27 Zen header mismatch (`engines/unreal/uasset_ftext_extractor.py`)** `[High]`
  - **Fix Applied:** Updated `_get_zen_header_slice` to recognize both UE5 `FZenPackageSummary` and UE 4.26–4.27 `FPackageSummary`; fixed `_should_skip_zen_media_header` to preserve `<= 64 KB` assets, DataAssets with structured properties, and only skip pure-media assets.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal07_zen_header_custom_key_and_utf16_namespace`.

- [x] **UNREAL-08 — Pak v9 `bFrozenIndex` desync, Pak v3 downgrade prevention, & Zstd decompression (`engines/unreal/pak_parser.py`, `injector.py`, `formats/unreal_pak_handler.py`)** `[High]`
  - **Fix Applied:** Fixed Pak v9 1-byte `bFrozenIndex` offset at `magic_pos + 45` (`CompressionMethods`) and footer length `205` in `aes_finder.py`/`pak_parser.py` (including emission in `build_unreal_pak_blob`); added `normalize_mod_pak_version` (`<=3 -> 3`, `<8 -> 4`, `else -> 8`); added `_try_zstd_decompress` (`compression.zstd` / `zstandard` / `pyzstd` / `zstd.dll` / `libzstd.dll`) in `_decompress_chunk`.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal08_pak_v9_frozen_index_and_version_normalization` & `test_unreal20_python_hardening_items`.

- [x] **UNREAL-09 — `.locres` v3 (`Optimized_CityHash64`) hash corruption (`formats/locres_handler.py`, `formats/unreal_pak_handler.py`)** `[High]`
  - **Fix Applied:** Implemented verified pure-Python `cityhash64`, `unreal_cityhash64_utf16_hash`, and `unreal_text_key_hash` in `locres_handler.py`; updated `build_locres_bytes(..., version=3)` and `_merge_locres_data` to hash keys/namespaces via CityHash64 (preserving `unreal_str_crc32` for `source_hash`) and added v0–v3 bounds checks.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal09_locres_cityhash64_and_bounds`.

- [x] **UNREAL-10 — Offline UFont multi-mip `Texture2D`, UE <= 4.19 tail, multi-page exports, & `0x200E` verify bug (`engines/unreal/offline_font_patcher.py`)** `[High]`
  - **Fix Applied:** Preserved actual trailing `FName("None")` on multi-mip `Texture2D` exports, added `mip_has_size_z` detection (16B vs 20B tail), added `extra_exports_info` shifting for multi-page offline `UFont`s (`export_count > 2`), fixed `0x200E` verify check, and truncated GDI font family names to 31 chars.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal10_offline_ufont_multimip_multipage_and_iostore`.

- [x] **UNREAL-11 — Non-additive `Game.ini` `LocalizationPaths`, Read-Only hazard, UE5 `Windows` config routing, & `unreal_staging` rollback (`engines/unreal/injector.py`, `detector.py`, `core/backup.py`)** `[High]`
  - **Fix Applied:** Switched `_write_game_ini_localization_override` defaults to `additive=True, protect_readonly=False` (preserving existing DLC/plugin `+LocalizationPaths`); added PE `VS_FIXEDFILEINFO` and `-Windows.pak` (v11) UE5 detection in `detector.py` so monolithic UE5 games resolve `Saved/Config/Windows/`; deleted `.arabic_translator/unreal_staging` in `BackupManager.rollback()`.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal11_additive_game_ini_and_staging_rollback` & `test_unreal14_15_16_17_detection_anticheat_and_priority`.

- [x] **UNREAL-12 — Blind 32-bit integer sweep in `FPackageFileSummary` (`engines/unreal/font_patcher.py`, `offline_font_patcher.py`)** `[High]`
  - **Fix Applied:** Replaced blind 32-bit header sweep with exact `_walk_exact_summary_fields` and `patch_summary_offsets_after_name_resize` supporting pre-UE4.15 (`legacy_ver=-5`), UE4, and UE5–UE5.6+ (`SavedHash`, `PayloadTocOffset`, `DataResourceOffset`, `MetaDataOffset`).
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal10_12_font_patcher_ue54_summary_and_icon_cjk_guards`.

- [x] **UNREAL-14 — Shallow Anti-Cheat scan & missing `DELAY_IMPORT` inspection (`engines/unreal/runtime_font_proxy.py`)** `[High]`
  - **Fix Applied:** Expanded `_ANTI_CHEAT_PATH_TOKENS` and `_ANTI_CHEAT_IMPORT_TOKENS` (ACE/SGuard, Denuvo, EQU8, Ricochet, PunkBuster, BlackCipher, Wellbia, etc. without false positives like `ResearchLab`); raised `_detect_anti_cheat` depth to 5 (skipping heavy asset dirs); added PE64 `DataDirectory[13]` (`DELAY_IMPORT`) DLL parsing in `_parse_pe64`.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal14_15_16_17_detection_anticheat_and_priority`.

- [x] **UNREAL-15 — Inverted `*_P.pak` / IoStore patch precedence (`engines/unreal/pak_parser.py`, `scanner.py`, `adapter.py`, `font_patcher.py`, `uasset_datatable.py`, `uasset_ftext_extractor.py`)** `[High]`
  - **Fix Applied:** Implemented `pak_patch_priority` (ranking base < `_P` < `_0_P` < `_1_P` deterministically) and sorted containers descending before deduplication across scanner, adapter language selection, font discovery, DataTable extraction, and FText extraction.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal14_15_16_17_detection_anticheat_and_priority`.

- [x] **UNREAL-16 — Sibling non-English `.locres` suppressing `UAsset FText` & `EXE LOCTEXT` fallback (`engines/unreal/scanner.py`)** `[High]`
  - **Fix Applied:** Gated `has_project_locres_cand` on `c.score >= 45` so low-scoring non-English sibling `.locres` files no longer suppress fallback FText/LOCTEXT extraction.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal14_15_16_17_detection_anticheat_and_priority`.

- [x] **UNREAL-17 — `detector.py` `~mods` filtering, `WinArm64`, `Support/Content` overwrite, & `Engine/Content/Paks` inclusion (`engines/unreal/detector.py`)** `[High]`
  - **Fix Applied:** Switched `~mods` filtering to exact path-segment checks (`"~mods" in rel_parts`) across `.pak`, `.sig`, `.utoc`, and `.ucas`; added `WinArm64`; scored `Content` candidates (`content_dir` tie-breaker) so shallow folders don't overwrite project `Content/`; kept `Engine/Content/Paks` files in `fallback_*` lists only used when project paks are absent.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal14_15_16_17_detection_anticheat_and_priority`.

- [x] **UNREAL-19 — AES PE scanner CPU/RAM exhaustion, negative-cache poisoning, AVX2, & key-file mismatch (`engines/unreal/aes_finder.py`, `iostore_parser.py`)** `[High]`
  - **Fix Applied:** Replaced backtracking regexes with linear bytecode/data scans (`mmap` + `memoryview` cleanup); bounded `_KeyTester` (`max_tests=200_000`, `_tested` cap 50,000) and `_scan_static_data_arrays`; added AVX2 `vmovdqu`/`vmovdqa` (`C5`/`C4` `6F`) RIP-relative scanning; unified `collect_user_key_file_candidates` across `.pak` and `.utoc`; fixed negative cache poisoning so registered/key-file keys always override prior `None`.
  - **Verification:** `Batch3UnrealHardeningTests.test_unreal04_19_aes_propagation_negative_cache_and_avx2_pe_scan`.

- [x] **CORE-21 — `process_text` & `RtlLineWrapper` reversing/splitting `<page>`, `<hpage>`, `<br>`, `<br/>` pagination tags (`arabic/shaper.py`, `formats/assets_override_handler.py`, `injectors/unity_runtime/ArabicRuntimeInjector.cs`)** `[High]`
  - **Fix Applied:** Added `LINE_OR_PAGE_BREAK_RE` (`\r?\n|<br\s*/?>|<h?page>`, case-insensitive) in `arabic/shaper.py` (`process_text`) so multi-page dialogues and `<br>`-separated lines shape each segment independently while keeping logical page/line order (including inside full-wrapping rich-text tags); added `<page>`/`<hpage>` and `<br>`/`<br/>` splitting in `formats/assets_override_handler.py` (`_add_source_mapping`) so per-page and per-line `by_source` entries are also registered for runtime lookup; updated `RtlLineWrapper.WrapText` and `TokenizeRtlLine` in `injectors/unity_runtime/ArabicRuntimeInjector.cs` via `TryFindNextLineOrPageBreak` to wrap paragraphs independently across `<br>`, `<br/>`, `<page>`, `<hpage>` and treat `page`/`hpage` as self-closing TMP tags (preventing spurious `</page>` / `</hpage>` injection on word wrap).
  - **Verification:** `HollowKnightAndLegacyTmpRegressionTests.test_shaper_preserves_page_and_br_order_and_override_splits_pages`, `HollowKnightAndLegacyTmpRegressionTests.test_rtl_wrapper_preserves_page_and_br_tags_across_lines` + verified `EN_Elderbug.entry[ELDERBUG_CROSSROADS_INFECTED]` / `EN_Lore Tablets.entry[TUT_TAB_02]` and split `<br>` `by_source` keys in Hollow Knight `ArabicOverride.json`.

- [x] **UNITY-09 — Legacy Asset-Store TextMeshPro 1.0.x embedded in `Assembly-CSharp.dll` untranslated & missing Arabic SDF fallback (`engines/unity/injector.py`, `injectors/unity_runtime/ArabicRuntimeInjector.cs`)** `[Critical]`
  - **Fix Applied:** Emitted `/define:HAS_TEXTCORE` in `UnityInjector.compile_injector` when `UnityEngine.TextCoreModule.dll` is present even without `Unity.TextMeshPro.dll`; extracted shared `TryPackArabicFontAtlas` in `ArabicRuntimeInjector.cs`; added reflection-based Legacy TMP support under `#if !USE_TMP` (`BuildLegacyTmpArabicFontAsset` under `#if HAS_TEXTCORE` with IL-verified top-down `TMP_Glyph.y = atlasH - gr.y - gr.height` and pre-`ReadFontDefinition` initialization of `m_kerningInfo`/`kerningPairs`/`fallbackFontAssets`, `EnsureLegacyTmpFontHasArabicFallback`, `AttachLegacyTmpFallback`, `TryWrapLegacyTmpText`, `ApplyLegacyTmpOverrides`, and `MonoTextSetterInterceptor` detours for `TMP_Text.set_text`/`SetText(string)`/`SetText(string,bool)`).
  - **Verification:** `HollowKnightAndLegacyTmpRegressionTests.test_has_textcore_without_use_tmp_compiles_legacy_tmp_support`, `Batch2UnityStabilityRegressionTests`, and real `csc.exe` compilation against `Hollow Knight` (`ArabicRuntimeInjector.dll`).

- [x] **UNITY-10 — Missing M2H Localization (`Language.Language.currentEntrySheets`) runtime sheet patching (`injectors/unity_runtime/ArabicRuntimeInjector.cs`)** `[High]`
  - **Fix Applied:** Added `RuntimeOverrideReflection.ApplyM2HLocalizationOverrides` called from `ArabicFontInjector.EnsureInitialized()` and `OnUpdate()` to detect `Language.Language.currentEntrySheets` (`Dictionary<string, Dictionary<string, string>>`) and patch entries in-place using `EN_<sheet>.entry[<key>]`, `<sheet>.entry[<key>]`, `entry[<key>]`, `<key>`, and `by_source` fallback (re-applying automatically on language/sheet changes and refreshing active `SetTextMeshProGameText` / `AutoLocalizeTextUI` scene components via `RefreshActiveM2HSceneComponents`).
  - **Verification:** `HollowKnightAndLegacyTmpRegressionTests.test_has_textcore_without_use_tmp_compiles_legacy_tmp_support` + real `Hollow Knight` DLL build confirming `ApplyM2HLocalizationOverrides` emission (`3,644` entries patched at runtime).

- [x] **UNITY-11 — Multi-language `TextAsset` prefixes, PlayMaker/tk2d `MonoBehaviour:dialogue` explosion, & 20+ minute exhaustive scan/merge across 675 scene files (`engines/unity/assets_extractor.py`, `scanner.py`, `adapter.py`)** `[High]`
  - **Fix Applied:** Expanded `_is_non_text_monoscript` to skip `PlayMakerFSM`, `tk2d*`, `InControl*`, `DOTween*`, `LocalizationSettings`, and related plugin namespaces; upgraded `_finalize_primary_blocks` with `_classify_block_language` to filter prefixed/suffixed sibling languages (`ES_*`, `FR_*`, `DE_*`, `BP_*`, `SC_*`, `JP_*`, etc.) and dev-meta `TextAsset`s (`Notes_*`, `Word Count_*`, `OLD ZH*`, `STEAM POS*`) when `EN_*` `TextAsset`s are present; implemented two-phase priority scanning in `UnityLanguageScanner.scan` (`phase_a` centralized/early assets first, skipping `phase_b` gameplay rooms when a centralized DB scores `>= 70` with `>= 100` entries) and matching centralized-table filtering in `UnityAdapter.select_language_files`.
  - **Verification:** `HollowKnightAndLegacyTmpRegressionTests.test_finalize_primary_blocks_and_non_text_monoscript_filters` + `test_two_phase_priority_scan_skips_scenes_when_centralized_db_present`, plus real `Hollow Knight` benchmark (scan `20+ min -> 11.10s`, selected files `676 -> 3`, translatable `295,747 -> 4,647`, unique lines `31,948 -> 3,341`, `ArabicOverride.json` `27.3 MB -> 3.14 MB`, 0 sibling/dev keys).

- [x] **UNREAL-02 — Missing x64 `.pdata` unwind metadata in `ProxyDispatchCommon` + Loader-Lock & RWX violations in `DllMain` (`injectors/unreal_runtime/build_proxies.py`, `unreal_font_proxy.cpp`)** `[Critical]`
  - **Fix Applied:** Split ASM dispatch into `ProxyDispatchSlow PROC FRAME` (with `.pushreg`, `.allocstack 68h`, `.endprolog`, and `movdqu`) and leaf `ProxyDispatchCommon PROC`; deferred `InitializeArabicFontHook` and `InitRealDllCallback` (`GetModuleHandleW` + `LoadLibraryExW(..., LOAD_LIBRARY_SEARCH_SYSTEM32)`) out of `DllMain` onto a `DeferredInitThreadProc` (`GetModuleHandleExW` + `FreeLibraryAndExitThread`) with bounded retry delays `(0..350 ms)` for packed/SteamStub EXEs; switched `AllocNearRelayPage` to W^X (`PAGE_READWRITE` -> `VirtualProtect(..., PAGE_EXECUTE_READ)`).
  - **Verification:** `Batch4UnrealProxyHardeningTests.test_unreal02_asm_pdata_unwind_movdqu_and_wx_hardening` + `dumpbin /UNWINDINFO` on rebuilt `version.dll`, `winhttp.dll`, `dwmapi.dll`.

- [x] **UNREAL-03 — Native FreeType hook ABI & calling-convention hazards (`injectors/unreal_runtime/unreal_font_proxy.cpp`, `engines/unreal/runtime_font_proxy.py`)** `[Critical]`
  - **Fix Applied:** Added `static_assert`s on `FT_StreamRec_Win64` and `FT_Open_Args_Win64`; isolated POD SEH helpers (`SafeInspectOpenArgs`, `SafeRestoreStreamPos`, `SafeCloseStream`) catching invalid/LTCG-shifted `args` pointers cleanly; normalized Variable Font / TTC `face_index > 0` to `0` (and `< 0` queries to `-1`); cleared `args->driver = nullptr` and `FT_OPEN_DRIVER` on TTF swap while preserving `FT_OPEN_PARAMS`; closed `FT_OPEN_STREAM` once on `rc == 0` and restored stream position + fell back on `rc != 0`.
  - **Verification:** `Batch4UnrealProxyHardeningTests.test_unreal03_20_native_cpp_harness_execution` (real x64 MSVC C++ harness).

- [x] **UNREAL-13 — Frozen System32 proxy DLL export tables (`74` `NONAME` ordinals in `dwmapi.dll`) (`injectors/unreal_runtime/build_proxies.py`, `engines/unreal/runtime_font_proxy.py`)** `[High]`
  - **Fix Applied:** Filtered `NONAME` private ordinals out of `read_system_dll_exports(include_noname=False)`, omitted hardcoded `@ord` numbers from `.def` and `kProxyExports` for named exports so `ResolveRealProc` binds strictly by symbol name against System32, added `version.dll` proxy candidate (`PROXY_CANDIDATES = ("version.dll", "winhttp.dll", "dwmapi.dll")`), routed `.lib`/`.exp` artifacts into temp `work_dir`, and suppressed stray `arabic_ue_font.log` creation when `arabic_ue_font.ini` is absent.
  - **Verification:** `Batch4UnrealProxyHardeningTests.test_unreal13_zero_noname_exports_and_version_dll_priority` + `test_unreal_runtime_proxy_dll_forwarding_smoke`.

- [x] **UNREAL-18 — Native proxy self-scan divergence & brittle FreeType signatures (`NO_LOGGING=1` / Clang) (`injectors/unreal_runtime/unreal_font_proxy.cpp`, `engines/unreal/runtime_font_proxy.py`)** `[High]`
  - **Fix Applied:** Unified Python and C++ FreeType scanners with `EffectivePdataSpan` (`400..12000B`), `32..240B` caller range, `12..64B` 2-hop thin wrapper resolution, Clang + MSVC instruction patterns (`HasRdxNullCheck`, `HasFtInvalidArg6`, `HasFtOpenMemory1`), and Strategy C log-independent structural disambiguation (`pdata_structural_disambiguated`) for `NO_LOGGING=1` builds.
  - **Verification:** `Batch4UnrealProxyHardeningTests.test_unreal18_clang_patterns_2hop_and_nologging_disambiguation` + native C++ harness test #10.

- [x] **UNREAL-20 — Unreal Medium & Low hardening backlog (`engines/unreal/` Python items + `injectors/unreal_runtime/` C++/ASM items)** `[Medium]`
  - **Fix Applied (Batch 3 Python + Batch 4 C++/ASM):** Completed all 11 sub-items — #5 `MAX_PATH` eliminated in `unreal_font_proxy.cpp` via `kLongPathCap = 4096` heap-allocated buffers and `CanonicalizeLongPathW` (`GetFullPathNameW` + `\\?\` / `\\?\UNC\`); #6 CJK & PUA icon-font detection (`is_icon_or_cjk`) + `OTTO`/CFF guard in `PatchSfntUnitsPerEm`; #11 bounded 64-entry quantized `g_cal_cache` (`SRWLOCK`), `UEPrereq`/`PrereqSetup` process skipping, and `movdqu` in `ProxyDispatchSlow` (replacing `CRITICAL_SECTION` / `movdqa`).
  - **Verification:** `Batch3UnrealHardeningTests` + `Batch4UnrealProxyHardeningTests.test_unreal03_20_native_cpp_harness_execution`.

- [x] **CORE-04 — Tkinter thread-safety violation, dangling `_poll_queue` timer, & orphan `translate-worker` race (`ui/gui.py`, `core/backup.py`)** `[Critical]`
  - **Fix Applied:** Added `_snapshot_pipeline_config()` + `_build_pipeline_from_snapshot()` on the main thread before launching background workers; tracked and cancelled `_poll_after_id` / `_init_scan_after_id` in `_cancel_scheduled_afters()` on `<Destroy>` and `_on_window_close()`; added graceful worker cancellation/wait on close (preserving `commit` stage without forced kill); added unique `PID+UUID` `.tmp` names (`_make_unique_tmp_path`) and per-game `GameProcessLock` (`.arabic_translator/process.lock` with stale-PID recovery and re-entrancy).
  - **Verification:** `Batch5CoreHardeningTests.test_core04_gui_snapshot_after_cancel_and_commit_close`, `Batch5CoreHardeningTests.test_core05_process_lock_blocks_live_pid_recovers_stale_and_reenters`.

- [x] **CORE-05 — Worker stdout JSON protocol breaks on stray `print()` or library warnings (`main.py`, `ui/gui.py`)** `[High]`
  - **Fix Applied:** Saved private `proto_out = sys.stdout` inside `scan-worker` / `translate-worker`, redirected `sys.stdout = sys.stderr` while pipeline/adapters run, serialized JSONL writes under `threading.Lock`, and caught `(BrokenPipeError, OSError, ValueError)` cleanly.
  - **Verification:** `Batch5CoreHardeningTests.test_core06_worker_stdout_isolation_and_broken_pipe`, `PerformanceAndSafetyHardeningTests.test_gui_async_rollback_and_translate_worker_subprocess`, `LiveActivityStatusBarTests.test_scan_worker_subprocess_streams_json_status_and_done_report`.

- [x] **CORE-06 — Staging path traversal / pre-backup live overwrite for external or `..` `relative_path` (`core/pipeline.py`)** `[High]`
  - **Fix Applied:** Added `_resolve_safe_staging_path()` using `BackupManager.make_manifest_key`, stripping drive letters and `..`/`.` segments and asserting `os.path.commonpath` stays inside `.arabic_translator/staging` (falling back to staging `_external/`).
  - **Verification:** `Batch5CoreHardeningTests.test_core07_staging_containment_and_overlay_clean_source`.

- [x] **CORE-07 — `UnityAssetsFormatHandler` and `UnityCodeStringsFormatHandler` ignore `doc.game_dir` (`formats/assets_override_handler.py`)** `[High]`
  - **Fix Applied:** Added `UnityAssetsFormatHandler.resolve_doc_game_dir(doc, file_path)` preferring `doc.game_dir`, and updated `resolve_game_dir_from_assets` to prefer root `*_Data` folders next to `.exe` / `UnityPlayer.dll` instead of stopping at nested `*_Data` subdirectories.
  - **Verification:** `Batch5CoreHardeningTests.test_core08_override_game_dir_derived_overwrite_and_corrupt_backup`.

- [x] **CORE-08 — `merge_translations_into_override` freezes stale derived `by_source` keys & wipes on parse error (`formats/assets_override_handler.py`)** `[High]`
  - **Fix Applied:** Passed `overwrite=overwrite` and `primary_sources` protection into `_add_source_mapping` (preserving `overwrite=False` default for direct helper callers) so `merge_translations_into_override` refreshes derived aliases without overwriting primary keys; backed up corrupt `ArabicOverride.json` to `.corrupt.<ts>.bak` with structured warnings.
  - **Verification:** `Batch5CoreHardeningTests.test_core08_override_game_dir_derived_overwrite_and_corrupt_backup`, `UniversalInkNguiAndRuntimeTests.test_add_source_mapping_indexes_tilde_alias`.

- [x] **CORE-09 — Untouched multi-language files with >5% Arabic are hard-blocked + 200KB read cap (`core/backup.py`, `core/pipeline.py`)** `[High]`
  - **Fix Applied:** Made `is_file_likely_arabic()` inspect CSV/TSV source columns (`target_cols` / `arabic_col_idx`) via `CsvFormatHandler` instead of whole-file raw Arabic ratio when an Arabic sibling column already exists, and added start/middle/end multi-chunk sampling for large text files `> 200 KB`; synced `_resolve_clean_source` Arabic re-check.
  - **Verification:** `Batch5CoreHardeningTests.test_core09_multilang_csv_and_large_file_sampling`.

- [x] **CORE-10 — Case-sensitive `inline_terms` overwrite each other & flat regex alternation scalability trap (`translators/glossary.py`)** `[High]`
  - **Fix Applied:** Keyed `_inline_rules` by `(term if cs else term.lower(), cs)` and enforced exact case-sensitive same-as-source detection; replaced O(terms) flat alternation on standard word-boundary rules with O(1) first-word bucket dispatch (`_wb_by_first_word` + `_WORD_TOKEN_RE`) merged with `_non_wb_pattern` spans.
  - **Verification:** `Batch5CoreHardeningTests.test_core10_glossary_case_sensitivity_and_performance` (2,000 terms × 10,000 lines benchmark).

- [x] **CORE-11 — `YamlFormatHandler` corrupts multi-line quoted/plain scalars and passes its own self-check (`formats/yaml_handler.py`)** `[High]`
  - **Fix Applied:** Added full multiline double-quoted, single-quoted, and indentation-aware plain scalar collection & span replacement, preserved sequence/chomp headers (`((?::|-)\s*)>([+-]?)`), and checked `unparsed_lines` consistency on reload verification.
  - **Verification:** `Batch5FormatHandlersHardeningTests.test_core11_yaml_multiline_variants`.

- [x] **CORE-12 — `CsvFormatHandler` multi-line delimiter corruption, `arabic_col_idx` overwrite bug, & 128KB field cap (`formats/csv_handler.py`)** `[High]`
  - **Fix Applied:** Maintained quote state across physical lines inside `_detect_delimiter`; restricted `arabic_col_idx` redirection strictly to single-target-column tables (`effective_arabic_col = arabic_col_idx if len(target_cols) == 1 else None`); raised `csv.field_size_limit(min(sys.maxsize, 16 * 1024 * 1024))`.
  - **Verification:** `Batch5FormatHandlersHardeningTests.test_core12_csv_multiline_multilang_and_huge_field`.

- [x] **CORE-13 — `XmlFormatHandler` drops `elem.tail`, strips CDATA/comments/DOCTYPE, loses UTF-16, & mutates global namespaces (`formats/xml_handler.py`)** `[High]`
  - **Fix Applied:** Added `elem.tail` extraction and replacement, `TreeBuilder(insert_comments=True, insert_pis=True)`, `DOCTYPE` & `CDATA` round-trip preservation, and `_XML_NS_LOCK`-guarded `ET._namespace_map` save/restore without permanent global mutation.
  - **Verification:** `Batch5FormatHandlersHardeningTests.test_core13_xml_tail_comments_doctype_cdata_and_namespace_isolation`.

- [x] **CORE-14 — `PoFormatHandler` drops plural forms and leaves `#, fuzzy` active (`formats/po_handler.py`)** `[High]`
  - **Fix Applied:** Added `msgid_plural` and indexed `msgstr[0..N]` extraction and saving (`(block_idx, plural_idx)`), stripped `fuzzy` from `#, ...` flag lines when an entry is translated, and switched verification to physical line splitting.
  - **Verification:** `Batch5FormatHandlersHardeningTests.test_core15_po_plurals_fuzzy_and_u2028`.

- [x] **CORE-15 — `GoogleBatchTranslator` single lines >5000 chars, burst 429s on binary split, `clients5` truncation, O(N²) cache I/O, & Windows `os.replace` `PermissionError` (`translators/google_batch.py`, `core/backup.py`, `core/pipeline.py`)** `[High]`
  - **Fix Applied:** Added `_split_oversized_line()` for lines exceeding `max_chars`, inter-batch delays `_wait_inter_batch()` between oversized/binary splits, bare `\r`/`\n` sanitization, non-list/`None` `payload[0]` guards, full `clients5` segment joining, 250-batch cache compaction cadence + `write_prev=False` for intermediate checkpoints, and 5-attempt `_replace_with_retry()` backoff on `PermissionError` / `WinError 5, 32, 33`.
  - **Verification:** `Batch5CoreHardeningTests.test_core17_google_batch_and_replace_retry`.

- [x] **CORE-16 — Encoding detection & output preservation bugs (`formats/base.py`, `formats/json_handler.py`, `formats/xml_handler.py`, `formats/csv_handler.py`)** `[Medium]`
  - **Fix Applied:** Checked UTF-32 BOMs before UTF-16 BOMs in `detect_bytes_encoding_and_bom()`, separated `utf-16-le` vs `utf-16-be`, added strict UTF-8 -> `cp1252` fallback (`read_text_file_with_encoding_meta`), preserved `utf-8-sig` / original encodings in `resolve_output_encoding()` and JSON/XML/CSV/YAML/INI/PO handlers, and synced XML declaration encoding.
  - **Verification:** `Batch5FormatHandlersHardeningTests.test_core14_encoding_and_bom_round_trip`.

- [x] **CORE-17 — `IniFormatHandler` quote/comment/backslash & Unicode-linebreak verification failures (`formats/ini_handler.py`, `formats/po_handler.py`, `formats/base.py`)** `[Medium]`
  - **Fix Applied:** Added `_parse_ini_quoted_value()` preserving trailing `; comment` & whitespace `suffix`, fixed trailing backslash escaping/unescaping in `_unescape_ini_value`/`_escape_ini_value`, and added `split_physical_lines()` (`\r\n`/`\r`/`\n` only) so `\u2028`/`\u2029` never trigger false line-count mismatches.
  - **Verification:** `Batch5FormatHandlersHardeningTests.test_core16_ini_inline_comment_trailing_backslash_and_u2028`, `Batch5FormatHandlersHardeningTests.test_core15_po_plurals_fuzzy_and_u2028`.

- [x] **CORE-18 — Text format handlers leak `.tmp` files on error and omit read-only clearing (`formats/base.py`, `formats/*_handler.py`, `core/backup.py`)** `[Medium]`
  - **Fix Applied:** Added shared `write_text_atomic_and_verify()` and `write_bytes_atomic_and_verify()` (using `_make_unique_tmp_path`, `_replace_with_retry`, read-only clearing via `_ensure_writable_if_exists`, and guaranteed `.tmp` cleanup on error) across all 6 text format handlers (`json`, `csv`, `xml`, `yaml`, `ini`, `po`), plus `_remove_file_force()` in `core/backup.py`.
  - **Verification:** `Batch5CoreHardeningTests.test_core18_transaction_journal_tmp_cleanup_and_readonly` and all format handler round-trip tests.

- [x] **CORE-19 — `translate_captured_texts` cannot be cancelled and lacks error/session wrapping (`core/pipeline.py`, `ui/gui.py`, `main.py`)** `[Medium]`
  - **Fix Applied:** Wired `cancel_event`, `clear_cache`, `TranslationInterruptedError`, and structured `try/except` error handling in `AutoTranslatorPipeline.translate_captured_texts()`, `main.py` (`KeyboardInterrupt` / interrupted return code), and `ui/gui.py`.
  - **Verification:** `Batch5CoreHardeningTests.test_core19_core20_captured_texts_cancel_windows_path_and_clear_cache`.

- [x] **CORE-20 — Low-priority Core scalability, cache lifecycle, & allowlist maintenance (`core/backup.py`, `core/pipeline.py`, `formats/assets_override_handler.py`, `main.py`, `ui/gui.py`)** `[Low]`
  - **Fix Applied:** Gated full `os.walk` in `recover_if_interrupted_commit()` behind `TMP_CLEANUP_MARKER` / `"committing"` state (targeted directory cleanup otherwise); freed `prepared_files[pf_idx] = None` during Stage 2 commit; added `--clear-cache` CLI flag and GUI checkbox wired to `translate` and `translate_captured_texts`; hardened `load_captured_texts_file()` (`JSON` string decoding + `_decode_legacy_captured_line` preserving `C:\new`); unified `_OVERLAY_FORMATS` across `_resolve_clean_source()` and Stage 2.
  - **Verification:** `Batch5CoreHardeningTests.test_core07_staging_containment_and_overlay_clean_source`, `Batch5CoreHardeningTests.test_core18_transaction_journal_tmp_cleanup_and_readonly`, `Batch5CoreHardeningTests.test_core19_core20_captured_texts_cancel_windows_path_and_clear_cache`.

- [x] **RENPY-01 — `bootstrap_init999` fails on previously played games & `_ar_char_call` mutates `self_char.name` during `ui.interact()` (`engines/renpy/injector.py`)** `[High]`
  - **Fix Applied:** Activated `"arabic"` on first translated launch (`not persistent._lingoforge_ar_inited`) even when `prefs.language` was previously saved as `"english"` / `""` / `"en"`, while preserving subsequent manual language switches and calling `apply_arabic()` immediately when active; removed `self_char.name` mutation from `_ar_char_call` and hooked `do_add`, `do_display`, `do_done`, and `add_history` on `ADVCharacter` / `NVLCharacter` to translate `who` and `what` in-flight without corrupting mid-dialogue saves.
  - **Verification:** `RenPySupportTests.test_renpy_runtime_real_exports_aliasing_and_glossary_confirmations`, `RenPySupportTests.test_renpy_699_config_exception_and_no_define_storemodule_regression`.

- [x] **RENPY-02 — `.rpy` parser misses multiline `define`/`default`/`screen` statements & double-escapes `\%`/`\[`/`\{` (`engines/renpy/rpy_parser.py`)** `[High]`
  - **Fix Applied:** Added `re.DOTALL` to `_INIT_PYTHON_ONELINER_RE`, `_DEFINE_DEFAULT_RE`, and `_SCREEN_TEXT_STMT_RE` for multiline `define gui.about = _p("""...""")` and multiline `textbutton`; aligned `unescape_renpy_string` with Ren'Py `lexer.py`/`parser.py` (`\%` -> `%%`, `\[` -> `[[`, `\{` -> `{{`) so `.rpy` and `.rpyc` match without `\\` double-escaping.
  - **Verification:** `RenPySupportTests.test_renpy_batch6_parsers_fontgroup_multisay_cache_and_cross_engine`.

- [x] **RENPY-03 — `RenPyFormatHandler.load()` re-parses the entire game per candidate group `O(G × N)` (`engines/renpy/scanner.py`)** `[Medium]`
  - **Fix Applied:** Added thread-safe bounded LRU cache (`_COLLECTION_CACHE`, max 8) in `collect_renpy_sources()` keyed by `(normcase(root_dir), file_fingerprint)` using `(rel_path, size, mtime_ns)` plus `invalidate_renpy_collection_cache()`.
  - **Verification:** `RenPySupportTests.test_renpy_batch6_parsers_fontgroup_multisay_cache_and_cross_engine`.

- [x] **RENPY-04 — `FontGroup` wrapping passes `FontGroup` object to `fg.add()` & `RPA-3.2`/`4.0` ignores multi-part XOR keys (`engines/renpy/injector.py`, `rpa_parser.py`)** `[Medium]`
  - **Fix Applied:** Updated `_make_font_spec` and `_extract_font_names_from_spec` to unwrap existing `FontGroup.map` / `FontGroup.fonts` into contiguous string-font spans and fallbacks (never passing a `FontGroup` instance into `fg.add()`); updated `parse_rpa_index` for `RPA-3.2` and `RPA-4.0` to XOR all hex key tokens in `parts[2:]`.
  - **Verification:** `RenPySupportTests.test_renpy_batch6_parsers_fontgroup_multisay_cache_and_cross_engine`.

- [x] **RENPY-05 — Multi-`Say` `Translate` blocks lose `identifier` after the first line & nested `Say` inherits outer ID or is skipped (`engines/renpy/injector.py`)** `[Low]`
  - **Fix Applied:** Replaced global `_in_say` boolean with per-node `_active_say_nodes` tracking; preserved `_last_tl_ids` across sibling `Say` nodes until `EndTranslate.execute()` (with `prev_id`/`prev_alt` save/restore when `EndTranslate` is absent) and isolated nested `Say` lookups via `allow_ctx_tl=not is_nested`.
  - **Verification:** `RenPySupportTests.test_renpy_batch6_parsers_fontgroup_multisay_cache_and_cross_engine`.

- [x] **RENPY-06 — Ren'Py 6.99 `define config.*` replaces `store.config` with empty `StoreModule` & `_Config.__getattr__` raises `Exception` on unknown vars (`engines/renpy/injector.py`)** `[High]`
  - **Fix Applied:** Replaced `define config.default_language = "arabic"` (which triggered `Define.early_execute() -> create_store("store.config")` before `init -1700` in Ren'Py 6.99.5, crashing `00library.rpy` with `AttributeError: 'StoreModule' object has no attribute 'overlay_functions'`) with `init python:` wrapped in `try/except`; added `_safe_getattr` / `_cfg_get` guards across all `config` / `style` / `FontGroup` accesses because Ren'Py's `_Config.__getattr__` raises `Exception` (not `AttributeError`) for version-specific config vars (`replace_text`, `font_name_map`, `change_language_callbacks`, `font_replacement_map`, `rtl`).
  - **Verification:** `RenPySupportTests.test_renpy_699_config_exception_and_no_define_storemodule_regression` + live verification launching `Cute Demon Crashers!` (`Ren'Py 6.99.5.602`) with zero tracebacks.

- [x] **RENPY-07 — `show screen` / `call screen` (`UserStatement`), `Text`/`ui.text`, and Ren'Py 6.99 UI text missed at extraction & runtime (`engines/renpy/rpyc_parser.py`, `rpy_parser.py`, `injector.py`)** `[High]`
  - **Fix Applied:** Added `extract_screen_invocation_texts()` for `show screen` / `call screen` (`UserStatement` AST nodes in `.rpyc` and statements in `.rpy`, extracting human text/names/keyword args while filtering snake_case label targets) and `Text` / `ui.text` / `ui.textbutton` extraction in `extract_python_code_texts()`; hooked `renpy.text.text.Text.set_text` in `injector.py` so screen/UI strings are translated at runtime across all versions (including Ren'Py 6.99.x lacking `config.replace_text`, without touching `Jump` targets).
  - **Verification:** `RenPySupportTests.test_renpy_batch6_parsers_fontgroup_multisay_cache_and_cross_engine` + verified `phone_message` extraction on `Cute Demon Crashers!`.

- [x] **RENPY-08 — Non-English Latin-script base games (Spanish/French/Portuguese/German) fail `use_tl_en` detection & lose `character_name` (`engines/renpy/scanner.py`)** `[High]`
  - **Fix Applied:** Added `_latin_lang_profile()` and `_is_non_english_latin_base()` comparing English stopword rate vs non-English diacritics/stopwords so Latin-script non-English games with `game/tl/english/` select `tl_english` cleanly (instead of feeding Spanish/French into `sl=en` translation), while preserving uncovered base `character_name` / `config_text` entries.
  - **Verification:** `RenPySupportTests.test_renpy_non_english_latin_tl_en_and_language_selector_overlay` + verified `Reckless_Love-0.3.0-win` switches to `used_tl_english=True` (`Comenzar` -> `Start`, `Lucy` preserved).

- [x] **RENPY-09 — Built-in `Language(...)` splashscreen/menu selectors lock out Arabic, `suppress_overlay=True` + `@renpy.pure` hide overlay buttons, Ren'Py 8 dropped `change_language_callbacks`, & static `_lingoforge_ar_inited` blocks re-translation (`engines/renpy/injector.py`)** `[High]`
  - **Root Causes Uncovered:** (1) Ren'Py sets `store.suppress_overlay = True` during `splashscreen` (`00start.rpy`) and `_enter_menu()` (`00gamemenu.rpy` for `main_menu`/`preferences`), skipping `config.overlay_functions` completely; (2) `Language` is decorated with `@renpy.pure`, so `SLBlock.prepare()` evaluates `Language(...)` during `prepare_screens()` while `current_screen()` is `None`; (3) `ui.textbutton(...)` returns the inner `Text` (`w._main`) rather than the `Button` (`det.child`); (4) Ren'Py 8 removed `config.change_language_callbacks` in favor of `renpy.translation.change_language`.
  - **Fix Applied:** Replaced static boolean `_lingoforge_ar_inited` gating with unique per-build `_build_id` (`persistent._lingoforge_ar_build`) so each fresh build activates Arabic once even if an earlier run switched to `"english"`. Added static `SL2` AST scanning (`screens_by_name` + transitive `SLUse` propagation) plus runtime displayable-tree inspection (`6.99`/SL1 fallback) + `ScreenDisplayable.update()` hook inserting an actual `Button` (captured via `ui.detached().child` with `style="default"`, `text_font`, `text_shaper="harfbuzz"`) directly onto `screen_disp.child` (ignoring `suppress_overlay=True` and `modal=True`). Wrapped `renpy.translation.change_language` and `renpy.exports.change_language` alongside `config.change_language_callbacks` so switching `arabic <-> other` restores original/CJK/Russian fonts cleanly and re-applies Arabic RTL/HarfBuzz without clobbering target language font maps.
  - **Verification:** `RenPySupportTests.test_renpy_non_english_latin_tl_en_and_language_selector_overlay` + end-to-end verification inside the real Ren'Py 8.5.2 engine (`idiomas`, `preferences`, `main_menu`, and `english`/`chinese`/`arabic` switching).

- [x] **CROSS-01 — Re-running `inject()` / `update_font()` in Godot, Ren'Py, and RPG Maker backed up tool-created files as `.bak` (`core/backup.py`, `engines/{godot,renpy,rpgmaker}/injector.py`)** `[High]`
  - **Fix Applied:** Added `BackupManager.track_target_before_write()` checking `manifest["created_files"]` before backing up, migrated `Ren'Py`, `Godot`, and `RPG Maker` injectors onto it, and added `renpy_staging` cleanup to `BackupManager.rollback()`.
  - **Verification:** `RenPySupportTests.test_renpy_batch6_parsers_fontgroup_multisay_cache_and_cross_engine` (re-inject + `update_arabic_font` + `rollback` with zero `.bak` files on tool-created files).

- [x] **CROSS-03 — Misleading "Ren'Py not found" error for any unrecognized/unsupported game (`engines/registry.py`)** `[Low]`
  - **Fix Applied:** Updated `detect_engine_adapter()` to return a generic `Unknown` multi-engine unsupported message instead of propagating the last adapter's fallback reason when no engine matched.
  - **Verification:** `RenPySupportTests.test_renpy_batch6_parsers_fontgroup_multisay_cache_and_cross_engine` + CLI unsupported-directory test.

- [x] **GODOT-02 — Godot 4 `.scn` `n_name` bitmask (`0x3FFFFFFF` vs `0x3FFFF`) & unconditional RSRC v4+ external UID read (`engines/godot/scene_parser.py`, `pck_parser.py`)** `[High]`
  - **Fix Applied:** Masked `n_name` with `0x3FFFF` when `bundled_version >= 3` or `ver_format >= 4` in `extract_scn_entries` so child node paths and `_detect_excluded_sibling_subtrees` resolve cleanly; gated external resource 8-byte UID reads on `ver_format >= 4 and (flags & 0x02)` (`FORMAT_FLAG_UIDS`) across `extract_scn_entries`, `extract_binary_res_entries`, and `extract_translation_rsrc_details`.
  - **Verification:** `Batch7GodotRenPyDeepSmartTests.test_godot_scn_godot4_name_mask_uid_flag_and_rscc_bomb_guard` & `Batch6bGodotRpgmCrossHardeningTests.test_godot02_scn_mask_sibling_exclusion_and_rsrc_v4_ext_uid_gating`.

- [x] **GODOT-03 — Runtime autoload fails on Godot 4.0 (`ThemeDB`), isn't deployed for PCK-only games without fonts/autoloads, & forces `auto_translate=false` controls (`engines/godot/injector.py`)** `[High]`
  - **Fix Applied:** Preserved dynamic `Engine.get_singleton("ThemeDB")` access plus Godot 4.0 `ProjectSettings.get_setting("gui/theme/custom")` fallback without bare `ThemeDB.` references; deployed `arabic_autoload.gd` for PCK-only games having translation resources or fonts; fixed `_apply_node` in both Godot 3 and Godot 4 templates to skip `LineEdit`/`TextEdit` and controls where `can_auto_translate()` / `auto_translate_mode` / `auto_translate` disables translation.
  - **Verification:** `Batch6bGodotRpgmCrossHardeningTests.test_godot03_40_themedb_pck_only_autoload_and_auto_translate_false`.

- [x] **GODOT-04 — Periodic full-`SceneTree` traversal + font reload every 1.5s & incomplete `.po` fallback parser (`engines/godot/injector.py`)** `[Medium]`
  - **Fix Applied:** Added `_fonts_patched` one-time font cache (reset only on `_ready` / `_on_lang_changed`), throttled incremental `_pending_nodes` flushing on `node_added`, limited `_process` full-tree guard to the `< 4.0s` startup window followed by lightweight 2s locale checks, and added `msgctxt`, `msgid_plural`, and `msgstr[0]` support (without `msgstr[1..N]` clobbering) in `_load_po_translation_fallback`.
  - **Verification:** `Batch6bGodotRpgmCrossHardeningTests.test_godot04_no_periodic_full_tree_scan_and_po_fallback_msgctxt_plurals`.

- [x] **GODOT-05 — Godot 4 RTL layout mirroring & button clipping, `.pck` JSON/INI/YAML override path mismatch, technical JSON/workflow filtering, & Godot 4 `.gdc` (`v100`/`v101` Zstd) bytecode unsupported (`engines/godot/`, `formats/godot_pck_handler.py`)** `[High]`
  - **Root Causes Uncovered:** (1) `TranslationServer.set_locale("ar")` caused Godot 4 `Control` nodes (including `CanvasLayer` children) with `LAYOUT_DIRECTION_INHERITED` to mirror LTR HUD positions/containers horizontally while fixed-width `Button` rects clipped longer Arabic labels; (2) `GodotPckFormatHandler.save()` wrote `.json`/`.ini`/`.yaml` to `arabic_l10n/` instead of `arabic_l10n/_pck_overrides/`, so `arabic_patch.pck` never overrode `res://data/...` paths; (3) `scanner.py` lacked structured-data filtering for engine keys (`type`, `id`, `char`, `expr`, `label`, `jump`, `language`) and ComfyUI/tooling workflow JSONs (`class_type` + `inputs`) / `res://tests/`, and counted `.json` as `TranslationServer`; (4) `gdscript_parser.py` only supported Godot 3 `.gdc`, missing Godot 4 `.gdc` (`version >= 100` / Zstd-compressed `version >= 101`) and formatted UI strings like `"Attraction: %d/10"`.
  - **Fix Applied:** Locked non-`Control`-parent and `LAYOUT_DIRECTION_LOCALE` controls to `Control.LAYOUT_DIRECTION_LTR` with `Control.TEXT_DIRECTION_AUTO` for Arabic text plus `_fit_fixed_button()` inward width/font-size adjustment in `engines/godot/injector.py`; routed `.pck` `.json`/`.ini`/`.yaml` saves into `_pck_overrides/` in `formats/godot_pck_handler.py`; added `is_translatable_structured_value()`, `_is_non_game_workflow_json()`, `/tests/` path filtering, and `_TRANSLATION_SERVER_EXTS` separation in `engines/godot/scanner.py` and `adapter.py`; added full Godot 4 `.gdc` (`v100`/`v101` Zstd + UTF-32 `0xB6B6B6B6` identifiers + Variant v4 + token context + bare docstring filter + formatted UI template support) in `engines/godot/gdscript_parser.py`.
  - **Verification:** `Batch6bGodotRpgmCrossHardeningTests.test_godot4_gdc_v100_v101_parser_context_docstring_and_patcher` & `test_godot_pck_json_override_path_workflow_filter_and_ltr_layout_guard` (278/278 tests passing).

- [x] **RPGM-02 — Runtime plugin & CSS defects: face portrait overlap, broken escape-code RTL in non-message windows, `YEP_MessageCore` WordWrap bypass, global canvas RTL, & hardcoded `format('truetype')` (`injectors/rpgmaker_runtime/AutoTranslator_ArabicText.js`, `engines/rpgmaker/injector.py`)** `[High]`
  - **Fix Applied:** Respected `win.newLineX()` / `textState.left` (`arabicMinX`) with soft line wrapping in `setupMessageLine`/`drawPiece`/`processDrawIcon` so text never overlaps face portraits; hooked `Window_Base.prototype.drawTextEx` and `processNewLine` for RTL escape-code ordering in non-message windows (`Window_Help`, `Window_ChoiceList`, `Window_BattleLog`); preserved `checkWordWrap` (`YEP_MessageCore`) via mirrored LTR X coordinates; added `LRE`/`PDF` isolation on Latin/numeric runs in `wrapDirection`; switched CSS to dynamic `_detect_css_font_format` (`woff2`/`woff`/`opentype`/`truetype`), separated `canvas { direction: ltr; }` from `body { direction: rtl; }`, and extracted MZ `System.json` `advanced` / `FontManager` families.
  - **Verification:** `Batch6bGodotRpgmCrossHardeningTests.test_rpgm02_js_face_margin_non_message_rtl_wordwrap_lre_and_css_format_mz` & `RpgMakerArabicDialogueFixTests.test_js_plugin_draws_arabic_words_connected_in_mv_and_mz`.

- [x] **RPGM-03 — Strict JSON parser rejects valid `js/plugins.js`, non-fsync/read-only write hazard, & `CommonEvents`/`MapInfos` editor names translated (`engines/rpgmaker/plugin_patch.py`, `scanner.py`, `adapter.py`)** `[Medium]`
  - **Fix Applied:** Added comment/string-aware `_find_plugins_array_bounds` + `clean_jsonc` parsing in `parse_plugins_js` and trailing-comma-safe `upsert_plugin_entry`; replaced local non-atomic file writes with `BackupManager.track_target_before_write`, `atomic_copy_file`, and `atomic_write_text` (`fsync` + read-only clearing); filtered `^\d+\.name$` in `CommonEvents.json` and `MapInfos.json` inside `is_translatable_entry_in_data` while preserving `displayName` and `Actors.json`/`Items.json` names.
  - **Verification:** `Batch6bGodotRpgmCrossHardeningTests.test_rpgm03_lenient_plugins_js_jsonc_readonly_and_commonevents_mapinfos`.

- [x] **CROSS-02 — Unbounded decompression (zip-bomb / OOM) across Ren'Py, Unity, and Godot parsers (`engines/renpy/`, `engines/unity/assets_extractor.py`, `engines/godot/pck_parser.py`)** `[Medium]`
  - **Fix Applied:** Added streaming size-capped `_decompress_zlib_bounded`, `_decompress_gzip_bounded`, and `_decompress_lzma_bounded` in `engines/unity/assets_extractor.py` (covering GZip/Zlib/Raw-Deflate `decode_compressed_or_encoded_payload` and UnityFS LZMA index/block decompression), complementing bounded `RSCC` (`_decompress_zlib_bounded_chunk` in `engines/godot/pck_parser.py`) and Ren'Py (`rpa_parser.py`/`rpyc_parser.py`).
  - **Verification:** `RenPySupportTests`, `Batch7GodotRenPyDeepSmartTests`, & `Batch6bGodotRpgmCrossHardeningTests.test_cross02_unity_bounded_gzip_zlib_deflate_lzma_bombs`.

- [x] **CROSS-04 — Raw TTF `hhea`/`OS/2` inflated vertical metrics clip legacy Unity `UGUI` (`UI.Text`) & widen line heights in non-TMP engines (`core/fonts.py`, `injectors/unity_runtime/ArabicRuntimeInjector.cs`, `engines/{unity,godot,renpy,rpgmaker}/injector.py`)** `[Medium]`
  - **Fix Applied:** Added pure-Python `normalize_ttf_vertical_metrics_bytes` and `deploy_normalized_arabic_font` in `core/fonts.py` clamping `hhea` and `OS/2` vertical metrics (`<= 1.30× em`) with exact SFNT per-table and `head.checkSumAdjustment` (`0xB1B0AFBA`) recalculation on deployed copies across Unity, Godot, Ren'Py, and RPG Maker without altering `assets/fonts/`; added `EnsureUguiArabicVerticalOverflow` in `ArabicRuntimeInjector.cs` switching tight fixed-height `Truncate` `UI.Text` controls to `VerticalWrapMode.Overflow`.
  - **Verification:** `Batch6bGodotRpgmCrossHardeningTests.test_cross04_ttf_hhea_os2_normalization_checksums_and_ugui_overflow` + real `csc.exe` IL2CPP compilation.

- [x] **OPS-01 — Frozen/PyInstaller packaging, font lookup gaps, `Translator.bat` Microsoft Store stub, & console encoding (`core/fonts.py`, `translators/glossary.py`, `core/history.py`, `ui/theme.py`, `main.py`, `core/pipeline.py`, `Translator.bat`)** `[Medium]`
  - **Fix Applied:** Added `sys._MEIPASS` resolution in `get_translator_root()` and `%APPDATA%\LingoForge` (with `sys.executable` dir fallback) in `get_user_data_dir()`, wired into `glossary.py` (`get_default_glossary_path`, `get_global_user_glossary_path`), `core/history.py`, `ui/theme.py`, `engines/unity/injector.py`, `engines/rpgmaker/plugin_patch.py`, `engines/unreal/runtime_font_proxy.py`, `engines/unreal/pak_parser.py`, and `engines/godot/gdscript_parser.py`; validated font magic headers (`TTF`/`OTF`/`TTC`/`WOFF`/`WOFF2`) in `_is_usable_font_file`, added `.otf` weight companion lookup (`resolve_arabic_font_weights`), and added `validate_custom_font_arg` + `strict` mode failing cleanly on missing/corrupt `--font` in `main.py` and `pipeline.update_font()` (with warning in `translate()`); updated `Translator.bat` to skip `\Microsoft\WindowsApps\` stubs and attach CLI runs synchronously returning `%errorlevel%`; reconfigured `stdout`/`stderr`/`stdin` to UTF-8 safely via `_configure_console_utf8()`.
  - **Verification:** `Batch7OpsPackagingHardeningTests.test_ops01_frozen_meipass_and_appdata_user_data_paths`, `test_ops01_font_magic_validation_otf_weights_and_cli_font_error`, `test_ops01_translator_bat_windowsapps_filter_and_cli_passthrough`, & `test_ops01_main_console_utf8_reconfigure_all_streams`.

- [x] **OPS-02 — Repository hygiene, git checkpointing, & monolith maintainability (`translator/`)** `[Medium]`
  - **Fix Applied:** Checkpointed logical milestones in git (`52ba91c`, `a577278`, `8e01248`, plus Batch 7), confirmed `translator/` clean of stray `.log`/`.obj`/`.exp`/`.lib` artifacts, added `*.obj`/`*.exp`/`*.lib`/`*.pdb`/`*.ilk` to `.gitignore`, created `pyproject.toml` (`requires-python >= 3.10`, zero runtime deps, `[tool.setuptools]` flat-layout config, `ruff`/`mypy`), and began test modularization by extracting shared PE fixture helpers into `tests/test_helpers.py` alongside focused `test_batch3..7_*.py` suites (existing `test_translator_pipeline.py` and `ArabicRuntimeInjector.cs` remain intact for stability). *(External host note: `C:\.git` lies outside the `translator/` workspace and was intentionally left untouched for manual user review.)*
  - **Verification:** `Batch7OpsPackagingHardeningTests.test_ops02_pyproject_toml_gitignore_and_test_helpers`.

- [x] **SEC-01 — Zip Slip / Arbitrary File Write via untrusted archive paths in Godot `.pck` & Unreal `.pak`/`.utoc` (`formats/godot_pck_handler.py`, `formats/unreal_pak_handler.py`, `engines/unreal/pak_parser.py`)** `[High]`
  - **Fix Applied:** Stripped Windows drive letters, `..`/`.` segments, and colon segments in `engines/unreal/pak_parser.py` (`_normalize_internal_path`), `formats/godot_pck_handler.py` (`_resolve_output_relpath`), and `formats/unreal_pak_handler.py` (`_sanitize_unreal_rel_path`, applied to both filesystem staging paths and `staging_manifest.json` keys); added strict `os.path.commonpath` containment helpers (`_resolve_safe_under` in `formats/unreal_pak_handler.py` and `_safe_join_under` in `formats/godot_pck_handler.py`) across all `.locres`/`.ini`/DataTable/Godot output writes.
  - **Verification:** `Batch8SecurityAndHardeningTests.test_sec01_zip_slip_blocked_in_godot_pck_and_unreal_pak_handlers`.

- [x] **SEC-02 — Remaining unbounded decompression & memory allocations (`engines/unreal/pak_parser.py`, `engines/unity/assets_extractor.py`, `engines/renpy/rpa_parser.py`, `engines/renpy/rpyc_parser.py`)** `[High]`
  - **Fix Applied:** Added streaming bounded `_decompress_zlib_bounded` (covering `zlib` & `gzip`) and `_MAX_PAK_DECOMPRESSED_CHUNK_BYTES` (256 MB) caps in `engines/unreal/pak_parser.py` (`_decompress_chunk`, `_try_oodle_decompress`, bounded `_try_zstd_decompress` with `max_output_size`/`max_length` + output-length checks, and `remaining <= 0` termination in `_read_pak_entry_from_handle`); clamped `copy_len` to remaining `uncompressed_size - len(dst)` in `lz4_decompress_block` (`engines/unity/assets_extractor.py`); bounded RPA index reads to 64 MB in `parse_rpa_index` and added 16 MB allocation caps on `bytes`/`bytearray` in `_SafeRpaIndexUnpickler` (`rpa_parser.py`) and `_InertAstUnpickler` (`rpyc_parser.py`).
  - **Verification:** `Batch8SecurityAndHardeningTests.test_sec02_bounded_decompression_and_allocations`.

- [x] **CORE-22 — Exponential ReDoS ($O(2^N)$) in `_normalize_corrupted_tokens` & missing `re.DOTALL` in `mask_line` (`arabic/protector.py`)** `[High]`
  - **Fix Applied:** Replaced nested-quantifier `token_pat` with linear-time `([\[【](?:\s*[\[【])*)\s*([0-9\u0660-\u0669\u06F0-\u06F9]+)\s*((?:\]|\】)(?:\s*(?:\]|\】))*)` and added `re.DOTALL` to `mask_line()`.
  - **Verification:** `Batch8SecurityAndHardeningTests.test_core22_protector_redos_linear_and_multiline_mask`.

- [x] **CORE-23 — Case-sensitive `BackupManager` keys risking data loss, unlocked `rollback()`/`update_font()`, & daemon threads killed on GUI close (`core/backup.py`, `core/pipeline.py`, `ui/gui.py`)** `[High]`
  - **Fix Applied:** Added `os.path.normcase` comparison (`_manifest_has_file_key`) across `backup_file()`, `register_created_file()`, and `track_target_before_write()`; wrapped `AutoTranslatorPipeline.rollback()` and `update_font()` in `GameProcessLock` (with empty `.arabic_translator` cleanup in `GameProcessLock.__exit__` and `engine_name="Unknown"` fix on lock `RuntimeError` reports); tracked and joined `_active_bg_thread` across `start_scan_async`, `start_translate_async`, `start_rollback_async`, `on_update_font_click`, and `on_translate_captured_click` in `TranslatorGUI._on_window_close()`.
  - **Verification:** `Batch8SecurityAndHardeningTests.test_core23_backup_case_insensitive_locks_and_gui_close`.

- [x] **CORE-24 — Raw `os.replace()` calls without `_replace_with_retry` (`engines/unity/injector.py`, `formats/locres_handler.py`, `formats/unreal_pak_handler.py`)** `[Medium]`
  - **Fix Applied:** Switched `UnityInjector._run_csc_compile` to `_replace_with_retry`, `LocresFormatHandler.save` and `_stage_locres_with_merge` to `atomic_write_bytes`, and `save_staging_manifest` to `atomic_write_text`.
  - **Verification:** `Batch8SecurityAndHardeningTests.test_core24_atomic_replace_retry_unity_locres_unreal`.

- [x] **CORE-25 — `GoogleBatchTranslator` fails without splitting on HTTP `400`/`413`/`414` & ignores `Retry-After` on `429` (`translators/google_batch.py`)** `[Medium]`
  - **Fix Applied:** Added automatic binary-split on HTTP `400`/`413`/`414` when `len(lines) > 1` and safe capped `Retry-After` (`[wait, 60.0]`) handling on HTTP `429` in `_translate_batch_with_retry()`.
  - **Verification:** `Batch8SecurityAndHardeningTests.test_core25_google_batch_split_on_400_413_414_and_retry_after`.

- [x] **CORE-26 — Edge hardening: XML comments before `DOCTYPE`, `arabic_ue_font.log` rollback cleanup, & `IoStore`/`.utoc` header cap (`formats/xml_handler.py`, `core/backup.py`, `engines/unreal/iostore_parser.py`, `engines/unreal/pak_parser.py`)** `[Medium]`
  - **Fix Applied:** Added `_PROLOG_BEFORE_DOCTYPE_RE` and `prolog_before_doctype` preservation in `XmlFormatHandler` so leading XML comments/PIs and `<!DOCTYPE ...>` both survive round-trip saves; added `arabic_ue_font.log` cleanup in `BackupManager.rollback()` (both root and beside removed `arabic_ue_font.ini`); widened `toc_header_size` cap to `1024` in both `iostore_parser.py` and `pak_parser.py` (`parse_utoc_header`) and removed dead `register_game_aes_key(..., None)` in `iostore_parser.py`.
  - **Verification:** `Batch8SecurityAndHardeningTests.test_core26_xml_comment_before_doctype_ue_log_cleanup_and_iostore_header`.

---

## 2. Open Issues by Subsystem

### A. Core, Pipeline, GUI, Translator & Formats

> *All 26 Core, Pipeline, GUI, Cache, Glossary & Formats issues (`CORE-01` .. `CORE-26`) have been resolved and verified in Section 1.*

---

### B. Unreal Engine & Native C++ Runtime Proxy

> *`UNREAL-01` .. `UNREAL-20` are resolved and verified in Section 1 (`Batch3UnrealHardeningTests`, `Batch4UnrealProxyHardeningTests`). One newly audited issue (`UNREAL-21`) is open below for Batch 9.*

- [ ] **UNREAL-21 — `AllocNearRelayPage` downward ASLR search bug + `DeferredInitThreadProc` startup race & cross-cacheline patch (`injectors/unreal_runtime/unreal_font_proxy.cpp:1928-1943, 2150-2182`)** `[High · Batch 9]`
  - **Root Cause:** When downward `VirtualQuery` encounters a large `MEM_FREE` block starting gigabytes below `exe_base` (common with Windows High-Entropy ASLR), `AllocNearRelayPage` tests `InRel32Range(reg_start)` instead of clamping near `min(probe, reg_end - gran)` and aborts immediately (`break`), causing font injection to fail silently. Additionally, `DeferredInitThreadProc` races Slate's initial font load on fast SSDs and patches 4-byte `E8/E9` displacements non-atomically across cache lines.
  - **Suggested Fix:** Clamp downward probe candidates to `min(probe, reg_end - gran)` inside `[reg_start, reg_end]`, rebuild `version.dll`/`winhttp.dll`/`dwmapi.dll` via `build_proxies.py`, and re-verify with the C++ test harness.

---

### C. Unity Engine & C# Runtime Injector

> *`UNITY-01` .. `UNITY-11` are resolved and verified in Section 1 (`UnityFontMetricsAndFamilyRegressionTests`, `Batch2UnityStabilityRegressionTests`, `HollowKnightAndLegacyTmpRegressionTests`). One newly audited issue (`UNITY-12`) is open below for Batch 9.*

- [ ] **UNITY-12 — Uncaught exceptions across C++ boundary in IL2CPP `MethodInfo` hooks + unconditional `WndProc` unhook (`injectors/unity_runtime/ArabicRuntimeInjector.cs:325-329, 10257-10325`)** `[High · Batch 9]`
  - **Root Cause:** `HookedStaticVoidMethod` and `HookedStaticOneArgMethod` are invoked directly from native C++ (`UnityPlayer.dll`) without outer `try/catch`, so any exception crashes the game; direct `0x00` `MethodInfo` pointer assumptions are fragile on Unity 6.x / IL2CPP v31+; `MonoWndProcBootstrap` restores `_origWndProc` unconditionally without checking `GetWindowLongPtr == hookPtr`, risking breaking Steam/Discord overlays hooked after it.
  - **Suggested Fix:** Guard native-invoked hook callbacks with `try/catch` and verify current `GWLP_WNDPROC` matches `hookPtr` before restoring `_origWndProc`.

---

### D. Godot Engine

*All 5 audited Godot Engine issues (`GODOT-01` .. `GODOT-05`) have been resolved and verified in Section 1 (`Batch1HardeningRegressionTests`, `Batch7GodotRenPyDeepSmartTests`, `Batch6bGodotRpgmCrossHardeningTests`).*

---

### E. Ren'Py Engine

*All 9 audited & discovered Ren'Py Engine issues (`RENPY-01` .. `RENPY-09`) have been resolved and verified in Section 1 (`RenPySupportTests`).*

---

### F. RPG Maker MV / MZ

> *`RPGM-01` .. `RPGM-03` are resolved and verified in Section 1 (`Batch1HardeningRegressionTests`, `Batch6bGodotRpgmCrossHardeningTests`). One newly audited issue (`RPGM-04`) is open below for Batch 9.*

- [ ] **RPGM-04 — MV `YEP_MessageCore` `checkWordWrap` infinite freeze on oversized words & multi-column `drawTextEx` overlap (`injectors/rpgmaker_runtime/AutoTranslator_ArabicText.js:231, 252-272, 304-316`)** `[High · Batch 9]`
  - **Root Cause:** When a single word/URL exceeds the box width and `checkWordWrap` returns `true` at the start of a line, `processNormalCharacter` calls `processNewLine`, restores `textState.index = savedIdx`, and returns without advancing, creating an infinite loop that freezes the game; `drawTextEx` also sets `arabicRightX = win.contentsWidth()`, overlapping columns in multi-column windows.
  - **Suggested Fix:** Only honor `shouldWrap` when the cursor has already advanced past the start of the line (`x < rightX` in RTL / `x > minX` in LTR), and respect column rects in `drawTextEx`.

---

### G. Cross-Engine, Security, Packaging & Repo Hygiene

> *`CROSS-01` .. `CROSS-04`, `OPS-01`, `OPS-02`, `SEC-01`, and `SEC-02` are resolved and verified in Section 1 (`RenPySupportTests`, `Batch6bGodotRpgmCrossHardeningTests`, `Batch7OpsPackagingHardeningTests`, `Batch8SecurityAndHardeningTests`). Two newly audited Security & Ops issues (`SEC-03`, `OPS-03`) are open below for Batch 9.*

- [ ] **SEC-03 — Arbitrary DLL loading from untrusted game folders & unqualified CWD/PATH DLL search during read-only `scan` (`engines/unreal/pak_parser.py:598-735, 786-834`, `engines/godot/gdscript_parser.py:368-371`)** `[High · Batch 9]`
  - **Root Cause:** Scanning an untrusted game probes and loads `oo2core_*.dll` / `libzstd.dll` / `zstd.dll` directly from the game directory and parent folders via `ctypes.WinDLL`/`CDLL` (executing `DllMain`), and `gdscript_parser.py` probes unqualified `libzstd.dll`/`zstd.dll` on PATH/CWD.
  - **Suggested Fix:** Restrict `zstd` DLL loading to stdlib/Python modules and trusted `translator/assets/zstd/`, remove unqualified PATH/CWD DLL names, and gate game-dir `oo2core_*.dll` loading behind an explicit user-consent option or `assets/oodle/`.

- [ ] **OPS-03 — Windows `GameProcessLock` PID-reuse permanent lock & deep `MAX_PATH` (260-char) overflow (`core/backup.py:29-31, 60-89, 156-159, 469`)** `[Medium · Batch 9]`
  - **Root Cause:** `_is_pid_alive` treats `ERROR_ACCESS_DENIED (5)` as alive, so after a crash + reboot if a system service reuses the stale PID, `process.lock` stays permanently locked; additionally `.arabic_translator\backups\...` + `.PID.UUID.arabic_commit.tmp` can exceed Windows 260-char `MAX_PATH` on deep OneDrive/Steam paths without `\\?\` long-path handling.
  - **Suggested Fix:** Store process creation timestamp (`GetProcessTimes`) in `process.lock` to detect PID reuse, and apply canonical `\\?\` prefixing when paths approach 240+ chars.
