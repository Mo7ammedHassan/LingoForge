using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

#if !IL2CPP_BACKEND
using UnityEngine;
#if USE_TMP
using TMPro;
#endif
#if USE_TMP || HAS_TEXTCORE
using UnityEngine.TextCore;
using UnityEngine.TextCore.LowLevel;
#endif
#endif

#if IL2CPP_BACKEND && MELONLOADER_IL2CPP
[assembly: MelonLoader.MelonInfo(typeof(ArabicTranslatorRuntime.LingoForgeMelonMod), "LingoForge Arabic Runtime", "1.0.0", "LingoForge")]
#endif

namespace Doorstop
{
    public static class Entrypoint
    {
        public static void Start()
        {
#if IL2CPP_BACKEND
            ArabicTranslatorRuntime.Il2CppPluginBootstrap.Initialize();
#else
            ArabicTranslatorRuntime.DeferredMonoBootstrap.Start();
#endif
        }

        public static void Main(string[] args)
        {
            Start();
        }
    }
}

#if INCLUDE_INPUT_UTILS && !IL2CPP_BACKEND
namespace Platform.Utils
{
    public static class InputUtils
    {
        public static bool anyKey
        {
            get { return Input.anyKey; }
        }

        public static bool anyKeyDown
        {
            get { return Input.anyKeyDown; }
        }

        public static void Initialize()
        {
            ArabicTranslatorRuntime.ArabicFontInjector.EnsureInitialized();
        }

        public static void Update()
        {
            ArabicTranslatorRuntime.ArabicFontInjector.OnUpdate();
        }

        public static bool GetKeyDown(KeyCode keyCode)
        {
            return Input.GetKeyDown(keyCode);
        }

        public static bool GetKeyUp(KeyCode keyCode)
        {
            return Input.GetKeyUp(keyCode);
        }

        public static bool GetKey(KeyCode keyCode)
        {
            return Input.GetKey(keyCode);
        }

        public static float GetAxis(string axisName)
        {
            return Input.GetAxis(axisName);
        }

        public static string GetDebugInfoString()
        {
            return string.Empty;
        }

        public static void SetGamePadVibration(float leftIntensity, float rightIntensity)
        {
        }
    }
}
#endif

namespace ArabicTranslatorRuntime
{
#if !IL2CPP_BACKEND
    internal static class DeferredMonoBootstrap
    {
        private static int _started;

        public static void Start()
        {
            if (Interlocked.Exchange(ref _started, 1) != 0)
            {
                return;
            }
            Thread t = new Thread(WaitForEngineReady);
            t.IsBackground = true;
            t.Start();
        }

        private static void WaitForEngineReady()
        {
            try
            {
                for (int i = 0; i < 300; i++)
                {
                    bool ready = false;
                    Assembly[] assemblies = AppDomain.CurrentDomain.GetAssemblies();
                    for (int a = 0; a < assemblies.Length; a++)
                    {
                        try
                        {
                            string name = assemblies[a].GetName().Name;
                            if (string.Equals(name, "Assembly-CSharp", StringComparison.OrdinalIgnoreCase) ||
                                string.Equals(name, "UnityEngine.UI", StringComparison.OrdinalIgnoreCase) ||
                                string.Equals(name, "Unity.TextMeshPro", StringComparison.OrdinalIgnoreCase))
                            {
                                ready = true;
                                break;
                            }
                        }
                        catch
                        {
                        }
                    }

                    if (ready)
                    {
                        Thread.Sleep(400);
                        ActivateMainThreadHooks();
                        return;
                    }
                    Thread.Sleep(100);
                }
            }
            catch
            {
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void ActivateMainThreadHooks()
        {
            ArabicFontInjector.RegisterMainThreadHooks();
        }
    }

    internal static class MonoWndProcBootstrap
    {
        private const uint WM_ARABIC_MONO_TICK = 0x8418u;

        [DllImport("kernel32.dll")]
        private static extern uint GetCurrentProcessId();

        [DllImport("user32.dll")]
        private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

        [DllImport("user32.dll")]
        private static extern bool IsWindowVisible(IntPtr hWnd);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetClassNameW(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

        [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")]
        private static extern IntPtr GetWindowLongPtr64(IntPtr hWnd, int nIndex);

        [DllImport("user32.dll", EntryPoint = "GetWindowLongW")]
        private static extern IntPtr GetWindowLong32(IntPtr hWnd, int nIndex);

        [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW")]
        private static extern IntPtr SetWindowLongPtr64(IntPtr hWnd, int nIndex, IntPtr dwNewLong);

        [DllImport("user32.dll", EntryPoint = "SetWindowLongW")]
        private static extern IntPtr SetWindowLong32(IntPtr hWnd, int nIndex, IntPtr dwNewLong);

        [DllImport("user32.dll")]
        private static extern IntPtr CallWindowProcW(IntPtr lpPrevWndFunc, IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern bool PostMessageW(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate IntPtr WndProcDelegate(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        private static int _started;
        private static int _inTick;
        private static int _unhooked;
        private static Action _tickCallback;
        private static Action<string> _log;
        private static WndProcDelegate _pinnedWndProc;
        private static IntPtr _hwnd;
        private static IntPtr _origWndProc;
        private static IntPtr _hookPtr;

        public static void EnsureStarted(Action tickCallback, Action<string> log)
        {
            _tickCallback = tickCallback;
            _log = log;
            if (Interlocked.Exchange(ref _started, 1) != 0)
            {
                return;
            }
            Thread t = new Thread(PumpLoop);
            t.IsBackground = true;
            t.Start();
        }

        private static void PumpLoop()
        {
            try
            {
                for (int i = 0; i < 60; i++)
                {
                    if (ArabicFontInjector.IsRunnerActive)
                    {
                        return;
                    }
                    if (_hwnd == IntPtr.Zero)
                    {
                        TryInstallHook();
                    }
                    if (_hwnd != IntPtr.Zero && _origWndProc != IntPtr.Zero)
                    {
                        PostMessageW(_hwnd, WM_ARABIC_MONO_TICK, IntPtr.Zero, IntPtr.Zero);
                    }
                    Thread.Sleep(250);
                }
            }
            catch
            {
            }
        }

        private static void TryInstallHook()
        {
            IntPtr hwnd = FindUnityMainWindow();
            if (hwnd == IntPtr.Zero)
            {
                return;
            }
            if (_pinnedWndProc == null)
            {
                _pinnedWndProc = new WndProcDelegate(HookedWndProc);
            }
            IntPtr hookPtr = Marshal.GetFunctionPointerForDelegate(_pinnedWndProc);
            IntPtr curPrev = IntPtr.Size == 8
                ? GetWindowLongPtr64(hwnd, -4)
                : GetWindowLong32(hwnd, -4);
            _hwnd = hwnd;
            _hookPtr = hookPtr;
            if (curPrev != IntPtr.Zero)
            {
                _origWndProc = curPrev;
            }
            IntPtr prev = IntPtr.Size == 8
                ? SetWindowLongPtr64(hwnd, -4, hookPtr)
                : SetWindowLong32(hwnd, -4, hookPtr);
            if (prev == IntPtr.Zero)
            {
                return;
            }
            _origWndProc = prev;
            if (_log != null)
            {
                _log("Installed Unity 4.x Main-Thread WndProc bootstrap hook.");
            }
        }

        private static IntPtr FindUnityMainWindow()
        {
            uint pid = GetCurrentProcessId();
            IntPtr unityHwnd = IntPtr.Zero;
            IntPtr anyHwnd = IntPtr.Zero;
            EnumWindows(delegate(IntPtr hWnd, IntPtr lParam)
            {
                uint winPid;
                GetWindowThreadProcessId(hWnd, out winPid);
                if (winPid != pid || !IsWindowVisible(hWnd))
                {
                    return true;
                }
                StringBuilder sb = new StringBuilder(128);
                GetClassNameW(hWnd, sb, sb.Capacity);
                string cls = sb.ToString();
                if (string.Equals(cls, "UnityWndClass", StringComparison.Ordinal))
                {
                    unityHwnd = hWnd;
                    return false;
                }
                if (anyHwnd == IntPtr.Zero)
                {
                    anyHwnd = hWnd;
                }
                return true;
            }, IntPtr.Zero);
            return unityHwnd != IntPtr.Zero ? unityHwnd : anyHwnd;
        }

        private static IntPtr HookedWndProc(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam)
        {
            if (msg == WM_ARABIC_MONO_TICK)
            {
                if (Interlocked.CompareExchange(ref _inTick, 1, 0) == 0)
                {
                    try
                    {
                        if (_tickCallback != null)
                        {
                            _tickCallback();
                        }
                        if (ArabicFontInjector.IsRunnerActive && _origWndProc != IntPtr.Zero && Interlocked.Exchange(ref _unhooked, 1) == 0)
                        {
                            IntPtr currentProc = IntPtr.Size == 8
                                ? GetWindowLongPtr64(_hwnd, -4)
                                : GetWindowLong32(_hwnd, -4);
                            if (_hookPtr != IntPtr.Zero && currentProc == _hookPtr)
                            {
                                if (IntPtr.Size == 8)
                                {
                                    SetWindowLongPtr64(_hwnd, -4, _origWndProc);
                                }
                                else
                                {
                                    SetWindowLong32(_hwnd, -4, _origWndProc);
                                }
                                if (_log != null)
                                {
                                    _log("Unity 4.x runner initialized via WndProc hook; restored original WndProc.");
                                }
                            }
                            else if (_log != null)
                            {
                                _log("Unity 4.x runner skipped WndProc unhook because another hook is chained on top.");
                            }
                        }
                    }
                    catch
                    {
                    }
                    finally
                    {
                        Interlocked.Exchange(ref _inTick, 0);
                    }
                }
                return IntPtr.Zero;
            }
            try
            {
                return CallWindowProcW(_origWndProc, hWnd, msg, wParam, lParam);
            }
            catch
            {
                return IntPtr.Zero;
            }
        }
    }

    internal sealed class ArabicInjectorBehaviour : MonoBehaviour
    {
        private void Update()
        {
            ArabicFontInjector.MarkBehaviourActive();
            ArabicFontInjector.OnUpdate();
        }
    }

    internal static class ArabicFontInjector
    {
        private static int _frameCounter;
        private static int _overrideTickCounter;
        private static bool _runnerCreated;
        private static ArabicInjectorBehaviour _runnerInstance;
        private static bool _mainThreadHooksRegistered;
        private static int _lastHookFrame = -1;
        private static int _lastBehaviourFrame = -1;

        private static readonly OverrideTranslationStore _store = new OverrideTranslationStore();
        private static Type _i2LocManagerType;
        private static bool _i2Searched;
        private static Type _i2SourceAssetType;
        private static bool _i2SourceAssetSearched;
        private static Type _m2hLanguageType;
        private static bool _m2hSearched;
        private static object _m2hLastPatchedSheetsRef;
        private static string _m2hLastPatchedLang;
        private static int _m2hLastPatchedEntryTotal = -1;
        private static Type _uguiTextType;
        private static bool _uguiSearched;
        private static Type _textMeshType;
        private static bool _textMeshSearched;
        private static Type _guiTextType;
        private static bool _guiTextSearched;
        private static Type _nguiLabelType;
        private static bool _nguiLabelSearched;
        private static Font _uguiArabicOsFont;
        private static MethodInfo _requestCharsMethod;
        private static bool _requestCharsSearched;

        public static bool IsRunnerActive
        {
            get { return _runnerCreated && _runnerInstance != null; }
        }

#if USE_TMP
        private static int _attemptCount;
        private static Type _languageSdfType;
        private static string _lastCachedLanguage;
        private static TMP_FontAsset _arabicFont;
        private static MethodInfo _forceMeshUpdateMethod;
        private static int _forceMeshUpdateArity = -1;
        private static bool _forceMeshUpdateSearched;
        private static ConstructorInfo _tmpCharCtor;
        private static int _tmpCharCtorArity = -1;
        private static bool _tmpCharCtorSearched;
#else
        private static Font _fallbackOsFont;
        private static bool _legacyTmpTypesSearched;
        private static Type _legacyTmpTextType;
        private static Type _legacyTmpFontAssetType;
        private static Type _legacyTmpSettingsType;
        private static Type _legacyTmpFaceInfoType;
        private static Type _legacyTmpGlyphType;
        private static Type _legacyTmpTextUtilType;
        private static PropertyInfo _legacyTmpTextProp;
        private static PropertyInfo _legacyTmpFontProp;
        private static MethodInfo _legacyForceMeshMethod;
        private static int _legacyForceMeshArity = -1;
        private static MethodInfo _legacySetAllDirtyMethod;
        private static UnityEngine.Object _legacyTmpArabicFont;
        private static int _legacyTmpAttemptCount;
        private static bool _legacyTmpWrapInit;
        private static PropertyInfo _legacyTmpWrapProp;
        private static PropertyInfo _legacyTmpWrapModeProp;
        private static FieldInfo _legacyTmpWrapField;
        private static PropertyInfo _legacyTmpRtProp;
        private static PropertyInfo _legacyTmpTcProp;
        private static PropertyInfo _legacyTmpMarginProp;
        private static MethodInfo _legacyTmpGetPrefMethod;
#endif

        private static string GetLogPath()
        {
            try
            {
                string root = Path.GetFullPath(Path.Combine(Application.dataPath, ".."));
                return Path.Combine(root, "arabic_font_log.txt");
            }
            catch
            {
                return "arabic_font_log.txt";
            }
        }

        private static void Log(string message)
        {
            try
            {
                File.AppendAllText(
                    GetLogPath(),
                    "[" + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "] " + message + Environment.NewLine
                );
            }
            catch
            {
            }
        }

#if HAS_RUNTIME_INIT_LOAD
        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        private static void OnAfterSceneLoad()
        {
            RegisterMainThreadHooks();
            EnsureRunner();
            EnsureInitialized();
        }
#endif

        public static void MarkBehaviourActive()
        {
            try
            {
                _lastBehaviourFrame = Time.frameCount;
            }
            catch
            {
            }
        }

        public static void RegisterMainThreadHooks()
        {
            if (_mainThreadHooksRegistered)
            {
                return;
            }
            _mainThreadHooksRegistered = true;

            bool hasRenderEventHook = false;
            try
            {
                MethodInfo camCb = typeof(ArabicFontInjector).GetMethod(
                    "OnCameraPreRender",
                    BindingFlags.NonPublic | BindingFlags.Static
                );
                if (camCb != null)
                {
                    EventInfo preRenderEv = typeof(Camera).GetEvent(
                        "onPreRender",
                        BindingFlags.Public | BindingFlags.Static
                    );
                    if (preRenderEv != null && preRenderEv.EventHandlerType != null)
                    {
                        Delegate del = Delegate.CreateDelegate(preRenderEv.EventHandlerType, camCb, false);
                        if (del != null)
                        {
                            preRenderEv.AddEventHandler(null, del);
                            hasRenderEventHook = true;
                        }
                    }
                    else
                    {
                        FieldInfo preRenderFi = typeof(Camera).GetField(
                            "onPreRender",
                            BindingFlags.Public | BindingFlags.Static
                        );
                        if (preRenderFi != null && preRenderFi.FieldType != null)
                        {
                            Delegate del = Delegate.CreateDelegate(preRenderFi.FieldType, camCb, false);
                            if (del != null)
                            {
                                Delegate existing = preRenderFi.GetValue(null) as Delegate;
                                preRenderFi.SetValue(null, Delegate.Combine(existing, del));
                                hasRenderEventHook = true;
                            }
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                Log("WARNING: Failed to register Camera.onPreRender hook: " + ex.Message);
            }

            try
            {
                EventInfo beforeRenderEv = typeof(Application).GetEvent(
                    "onBeforeRender",
                    BindingFlags.Public | BindingFlags.Static
                );
                if (beforeRenderEv != null && beforeRenderEv.EventHandlerType != null)
                {
                    MethodInfo cb = typeof(ArabicFontInjector).GetMethod(
                        "OnBeforeRenderFallback",
                        BindingFlags.NonPublic | BindingFlags.Static
                    );
                    if (cb != null)
                    {
                        Delegate del = Delegate.CreateDelegate(beforeRenderEv.EventHandlerType, cb, false);
                        if (del != null)
                        {
                            beforeRenderEv.AddEventHandler(null, del);
                            hasRenderEventHook = true;
                        }
                    }
                }
            }
            catch
            {
                // قد لا يتوفر Application.onBeforeRender في إصدارات Unity القديمة جداً
            }

            if (!hasRenderEventHook)
            {
                MonoWndProcBootstrap.EnsureStarted(OnMainThreadRenderTick, Log);
            }
        }

        private static void OnCameraPreRender(Camera cam)
        {
            OnMainThreadRenderTick();
        }

        private static void OnBeforeRenderFallback()
        {
            OnMainThreadRenderTick();
        }

        private static void OnMainThreadRenderTick()
        {
            try
            {
                int frame = Time.frameCount;
                if (frame == _lastHookFrame)
                {
                    return;
                }
                _lastHookFrame = frame;

                EnsureRunner();
#if USE_TMP
                if (_arabicFont == null)
                {
                    EnsureInitialized();
                }
#else
                if (_fallbackOsFont == null)
                {
                    EnsureInitialized();
                }
#endif
                if (_lastBehaviourFrame < 0 || (frame - _lastBehaviourFrame) > 2)
                {
                    OnUpdate();
                }
            }
            catch
            {
            }
        }

        private static void EnsureRunner()
        {
            if (_runnerCreated && _runnerInstance != null)
            {
                return;
            }
            try
            {
                GameObject go = new GameObject("[ArabicFontInjectorRunner]");
                go.hideFlags = HideFlags.HideAndDontSave;
                UnityEngine.Object.DontDestroyOnLoad(go);
                _runnerInstance = go.AddComponent<ArabicInjectorBehaviour>();
                _runnerCreated = true;
            }
            catch
            {
                // قد يُستدعى من Doorstop قبل جهوزية Unity Scene؛ سيتكفل OnCameraPreRender أو OnAfterSceneLoad به
            }
        }

        public static void EnsureInitialized()
        {
            EnsureRunner();
            EnsureOverridesLoaded();
#if USE_TMP
            if (_arabicFont == null && _attemptCount < 10)
            {
                _attemptCount++;
                try
                {
                    Log("Initializing ArabicFallbackSDF (attempt " + _attemptCount + ")...");
                    _arabicFont = BuildArabicFontAsset();
                    if (_arabicFont != null)
                    {
                        Log("ArabicFallbackSDF built successfully. Glyphs=" + _arabicFont.glyphTable.Count + ", Chars=" + _arabicFont.characterTable.Count);
                        ProtectFromLanguageSDF();
                    }
                    else
                    {
                        Log("WARNING: BuildArabicFontAsset returned null on attempt " + _attemptCount + ".");
                    }
                }
                catch (Exception ex)
                {
                    Log("EXCEPTION in EnsureInitialized: " + ex);
                }
            }
            AttachFallback();
#else
            if (_fallbackOsFont == null)
            {
                _fallbackOsFont = GetUguiArabicOsFont();
            }
            EnsureLegacyTmpTypes();
#if HAS_TEXTCORE
            if (_legacyTmpFontAssetType != null && _legacyTmpArabicFont == null && _legacyTmpAttemptCount < 10)
            {
                _legacyTmpAttemptCount++;
                try
                {
                    Log("Initializing Legacy TMP ArabicFallbackSDF (attempt " + _legacyTmpAttemptCount + ")...");
                    _legacyTmpArabicFont = BuildLegacyTmpArabicFontAsset();
                }
                catch (Exception ex)
                {
                    Log("EXCEPTION in BuildLegacyTmpArabicFontAsset: " + ex);
                }
            }
            if (_legacyTmpArabicFont != null)
            {
                AttachLegacyTmpFallback(false);
            }
#endif
#endif
#if HAS_IMGUI
            if (_store.HasOverrides)
            {
                MonoImGuiInterceptor.EnsureInstalled(_store, GetUguiArabicOsFont, Log);
            }
#endif
            MonoTextSetterInterceptor.EnsureInstalled(_store, GetUguiArabicOsFont, Log);
            if (_store.HasOverrides)
            {
                ApplyI2LocalizationOverrides();
                ApplyM2HLocalizationOverrides();
            }
            ApplyActiveUiTextOverrides();
        }

        public static void OnUpdate()
        {
            _frameCounter++;
            _overrideTickCounter++;
            if (!_store.LoadAttempted)
            {
                EnsureOverridesLoaded();
            }
#if HAS_IMGUI
            if (_store.HasOverrides)
            {
                MonoImGuiInterceptor.EnsureInstalled(_store, GetUguiArabicOsFont, Log);
            }
#endif
            MonoTextSetterInterceptor.EnsureInstalled(_store, GetUguiArabicOsFont, Log);
            if (_overrideTickCounter >= 15)
            {
                _overrideTickCounter = 0;
                if (_store.HasOverrides)
                {
                    ApplyI2LocalizationOverrides();
                    ApplyM2HLocalizationOverrides();
                }
                ApplyActiveUiTextOverrides();
            }

#if USE_TMP
            if (_arabicFont == null)
            {
                if (_attemptCount < 10 && _frameCounter >= 30)
                {
                    _frameCounter = 0;
                    EnsureInitialized();
                }
                return;
            }

            if (_frameCounter >= 30)
            {
                _frameCounter = 0;
                bool wiped = _arabicFont.characterTable == null ||
                             _arabicFont.characterTable.Count == 0 ||
                             _arabicFont.glyphTable == null ||
                             _arabicFont.glyphTable.Count == 0;
                if (wiped)
                {
                    Log("Detected ArabicFallbackSDF was cleared; rebuilding...");
                    RebuildAfterWipe();
                }
                else
                {
                    ProtectFromLanguageSDF();
                    string currentLang = GetLanguageSDFCachedLanguage();
                    bool langChanged = !string.IsNullOrEmpty(currentLang) &&
                                       !string.Equals(_lastCachedLanguage, currentLang, StringComparison.Ordinal);
                    if (!string.IsNullOrEmpty(currentLang))
                    {
                        _lastCachedLanguage = currentLang;
                    }
                    if (langChanged)
                    {
                        Log("Detected LanguageSDF initialization (" + currentLang + "); refreshing TMP_Text.");
                    }
                    AttachFallback(langChanged);
                }
            }
#elif HAS_TEXTCORE
            if (_frameCounter >= 30)
            {
                _frameCounter = 0;
                EnsureLegacyTmpTypes();
                if (_legacyTmpArabicFont == null && _legacyTmpFontAssetType != null && _legacyTmpAttemptCount < 10)
                {
                    _legacyTmpAttemptCount++;
                    try
                    {
                        Log("Retrying Legacy TMP ArabicFallbackSDF (attempt " + _legacyTmpAttemptCount + ")...");
                        _legacyTmpArabicFont = BuildLegacyTmpArabicFontAsset();
                        if (_legacyTmpArabicFont != null)
                        {
                            AttachLegacyTmpFallback(true);
                        }
                    }
                    catch (Exception ex)
                    {
                        Log("EXCEPTION in BuildLegacyTmpArabicFontAsset retry: " + ex);
                    }
                }
                else if (_legacyTmpArabicFont != null)
                {
                    AttachLegacyTmpFallback(false);
                }
            }
#endif
        }

#if USE_TMP
        private static void RebuildAfterWipe()
        {
            try
            {
                TMP_FontAsset oldFont = _arabicFont;
                _arabicFont = null;

                if (oldFont != null)
                {
                    List<TMP_FontAsset> globalFallbacks = TMP_Settings.fallbackFontAssets;
                    if (globalFallbacks != null)
                    {
                        globalFallbacks.Remove(oldFont);
                    }
                    UnityEngine.Object.Destroy(oldFont);
                }

                _arabicFont = BuildArabicFontAsset();
                if (_arabicFont != null)
                {
                    Log("ArabicFallbackSDF rebuilt after wipe. Glyphs=" + _arabicFont.glyphTable.Count + ", Chars=" + _arabicFont.characterTable.Count);
                    ProtectFromLanguageSDF();
                    AttachFallback(true);
                }
            }
            catch (Exception ex)
            {
                Log("EXCEPTION in RebuildAfterWipe: " + ex);
            }
        }

        private static Type GetLanguageSDFType()
        {
            if (_languageSdfType != null)
            {
                return _languageSdfType;
            }

            _languageSdfType = Type.GetType("LanguageSDF, Assembly-CSharp", false);
            if (_languageSdfType != null)
            {
                return _languageSdfType;
            }

            Assembly[] assemblies = AppDomain.CurrentDomain.GetAssemblies();
            for (int i = 0; i < assemblies.Length; i++)
            {
                Type t = assemblies[i].GetType("LanguageSDF", false);
                if (t != null)
                {
                    _languageSdfType = t;
                    return t;
                }
            }
            return null;
        }

        private static void ProtectFromLanguageSDF()
        {
            if (_arabicFont == null)
            {
                return;
            }
            try
            {
                Type langSdf = GetLanguageSDFType();
                if (langSdf == null)
                {
                    return;
                }
                FieldInfo clonesFi = langSdf.GetField("clones", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
                if (clonesFi != null)
                {
                    Dictionary<TMP_FontAsset, TMP_FontAsset> clones = clonesFi.GetValue(null) as Dictionary<TMP_FontAsset, TMP_FontAsset>;
                    if (clones != null && !clones.ContainsKey(_arabicFont))
                    {
                        clones[_arabicFont] = _arabicFont;
                    }
                }
            }
            catch (Exception ex)
            {
                Log("WARNING in ProtectFromLanguageSDF: " + ex.Message);
            }
        }

        private static string GetLanguageSDFCachedLanguage()
        {
            try
            {
                Type langSdf = GetLanguageSDFType();
                if (langSdf == null)
                {
                    return null;
                }
                FieldInfo fi = langSdf.GetField("cachedLanguage", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
                if (fi != null)
                {
                    return fi.GetValue(null) as string;
                }
            }
            catch
            {
            }
            return null;
        }

        private static void ClearAllFontLookupCaches()
        {
            FieldInfo searchedStaticFi = typeof(TMP_FontAsset).GetField("k_SearchedFontAssetLookup", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
            if (searchedStaticFi != null)
            {
                HashSet<int> hs = searchedStaticFi.GetValue(null) as HashSet<int>;
                if (hs != null) hs.Clear();
            }

            FieldInfo fallbackLookupFi = typeof(TMP_FontAsset).GetField("FallbackSearchQueryLookup", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            FieldInfo missingUnicodesFi = typeof(TMP_FontAsset).GetField("m_MissingUnicodesFromFontFile", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);

            TMP_FontAsset[] allFonts = Resources.FindObjectsOfTypeAll<TMP_FontAsset>();
            for (int i = 0; i < allFonts.Length; i++)
            {
                TMP_FontAsset f = allFonts[i];
                if (f == null) continue;
                if (fallbackLookupFi != null)
                {
                    HashSet<int> fl = fallbackLookupFi.GetValue(f) as HashSet<int>;
                    if (fl != null) fl.Clear();
                }
                if (missingUnicodesFi != null)
                {
                    HashSet<uint> mu = missingUnicodesFi.GetValue(f) as HashSet<uint>;
                    if (mu != null) mu.Clear();
                }
            }
        }

        private static List<uint> GetTargetCodepoints()
        {
            return OverrideTranslationStore.GetArabicTargetCodepoints();
        }

        private static TMP_FontAsset CreateDynamicTmpFontAsset(
            Font osFont,
            int samplingPointSize,
            int atlasPadding,
            GlyphRenderMode renderMode,
            int atlasWidth,
            int atlasHeight,
            AtlasPopulationMode populationMode,
            bool multiAtlas
        )
        {
            if (osFont == null)
            {
                return null;
            }
            MethodInfo m8 = null;
            MethodInfo m7 = null;
            MethodInfo m1 = null;
            MethodInfo[] methods = typeof(TMP_FontAsset).GetMethods(BindingFlags.Public | BindingFlags.Static);
            for (int i = 0; i < methods.Length; i++)
            {
                MethodInfo m = methods[i];
                if (!string.Equals(m.Name, "CreateFontAsset", StringComparison.Ordinal))
                {
                    continue;
                }
                ParameterInfo[] ps = m.GetParameters();
                if (ps.Length == 8 && ps[0].ParameterType == typeof(Font))
                {
                    m8 = m;
                }
                else if (ps.Length == 7 && ps[0].ParameterType == typeof(Font))
                {
                    m7 = m;
                }
                else if (ps.Length == 1 && ps[0].ParameterType == typeof(Font))
                {
                    m1 = m;
                }
            }
            if (m8 != null)
            {
                return m8.Invoke(null, new object[] { osFont, samplingPointSize, atlasPadding, renderMode, atlasWidth, atlasHeight, populationMode, multiAtlas }) as TMP_FontAsset;
            }
            if (m7 != null)
            {
                return m7.Invoke(null, new object[] { osFont, samplingPointSize, atlasPadding, renderMode, atlasWidth, atlasHeight, populationMode }) as TMP_FontAsset;
            }
            if (m1 != null)
            {
                return m1.Invoke(null, new object[] { osFont }) as TMP_FontAsset;
            }
            return null;
        }

        private static bool TryAddTmpCharacters(TMP_FontAsset fontAsset, uint[] unicodes)
        {
            if (fontAsset == null || unicodes == null)
            {
                return false;
            }
            MethodInfo m3 = null;
            MethodInfo m2 = null;
            MethodInfo m1 = null;
            MethodInfo[] methods = typeof(TMP_FontAsset).GetMethods(BindingFlags.Public | BindingFlags.Instance);
            for (int i = 0; i < methods.Length; i++)
            {
                MethodInfo m = methods[i];
                if (!string.Equals(m.Name, "TryAddCharacters", StringComparison.Ordinal))
                {
                    continue;
                }
                ParameterInfo[] ps = m.GetParameters();
                if (ps.Length < 1 || ps[0].ParameterType != typeof(uint[]))
                {
                    continue;
                }
                if (ps.Length == 3 && ps[1].ParameterType.IsByRef && ps[2].ParameterType == typeof(bool))
                {
                    m3 = m;
                }
                else if (ps.Length == 2 && ps[1].ParameterType.IsByRef)
                {
                    m2 = m;
                }
                else if (ps.Length == 1)
                {
                    m1 = m;
                }
            }
            object res = null;
            if (m3 != null)
            {
                res = m3.Invoke(fontAsset, new object[] { unicodes, null, false });
            }
            else if (m2 != null)
            {
                res = m2.Invoke(fontAsset, new object[] { unicodes, null });
            }
            else if (m1 != null)
            {
                res = m1.Invoke(fontAsset, new object[] { unicodes });
            }
            return (res is bool) && (bool)res;
        }

        private static void SetPropertyOrField(object target, string propName, string fieldName, object value, bool warnIfMissing)
        {
            if (target == null)
            {
                return;
            }
            Type t = target.GetType();
            if (!string.IsNullOrEmpty(propName))
            {
                PropertyInfo pi = t.GetProperty(propName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                if (pi != null)
                {
                    MethodInfo setter = pi.GetSetMethod(true);
                    if (setter != null)
                    {
                        try
                        {
                            setter.Invoke(target, new object[] { value });
                            return;
                        }
                        catch
                        {
                        }
                    }
                }
            }
            if (!string.IsNullOrEmpty(fieldName))
            {
                FieldInfo fi = t.GetField(fieldName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                if (fi != null)
                {
                    fi.SetValue(target, value);
                    return;
                }
            }
            if (warnIfMissing)
            {
                Log("WARNING: Member not found: " + (propName ?? fieldName));
            }
        }

        private static TMP_Character CreateTmpCharacter(uint unicode, TMP_FontAsset fontAsset, Glyph glyph)
        {
            if (!_tmpCharCtorSearched)
            {
                _tmpCharCtorSearched = true;
                Type ct = typeof(TMP_Character);
                ConstructorInfo c3 = ct.GetConstructor(new Type[] { typeof(uint), typeof(TMP_FontAsset), typeof(Glyph) });
                if (c3 != null)
                {
                    _tmpCharCtor = c3;
                    _tmpCharCtorArity = 3;
                }
                else
                {
                    ConstructorInfo c2 = ct.GetConstructor(new Type[] { typeof(uint), typeof(Glyph) });
                    if (c2 != null)
                    {
                        _tmpCharCtor = c2;
                        _tmpCharCtorArity = 2;
                    }
                    else
                    {
                        ConstructorInfo c0 = ct.GetConstructor(Type.EmptyTypes);
                        if (c0 != null)
                        {
                            _tmpCharCtor = c0;
                            _tmpCharCtorArity = 0;
                        }
                    }
                }
            }
            if (_tmpCharCtor != null)
            {
                if (_tmpCharCtorArity == 3)
                {
                    return _tmpCharCtor.Invoke(new object[] { unicode, fontAsset, glyph }) as TMP_Character;
                }
                if (_tmpCharCtorArity == 2)
                {
                    return _tmpCharCtor.Invoke(new object[] { unicode, glyph }) as TMP_Character;
                }
                TMP_Character ch = _tmpCharCtor.Invoke(null) as TMP_Character;
                if (ch != null)
                {
                    SetPropertyOrField(ch, "unicode", "m_Unicode", unicode, false);
                    SetPropertyOrField(ch, "glyph", "m_Glyph", glyph, false);
                    if (glyph != null)
                    {
                        object gIdx = RuntimeOverrideReflection.GetMemberValue(glyph, "index");
                        if (gIdx != null)
                        {
                            SetPropertyOrField(ch, "glyphIndex", "m_GlyphIndex", gIdx, false);
                        }
                    }
                }
                return ch;
            }
            return null;
        }

        private static void ForceTmpMeshUpdate(TMP_Text txt, bool ignoreActiveState, bool forceTextReparsing)
        {
            if (txt == null)
            {
                return;
            }
            if (!_forceMeshUpdateSearched)
            {
                _forceMeshUpdateSearched = true;
                Type t = typeof(TMP_Text);
                MethodInfo m2 = t.GetMethod("ForceMeshUpdate", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(bool), typeof(bool) }, null);
                if (m2 != null)
                {
                    _forceMeshUpdateMethod = m2;
                    _forceMeshUpdateArity = 2;
                }
                else
                {
                    MethodInfo m1 = t.GetMethod("ForceMeshUpdate", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(bool) }, null);
                    if (m1 != null)
                    {
                        _forceMeshUpdateMethod = m1;
                        _forceMeshUpdateArity = 1;
                    }
                    else
                    {
                        MethodInfo m0 = t.GetMethod("ForceMeshUpdate", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
                        if (m0 != null)
                        {
                            _forceMeshUpdateMethod = m0;
                            _forceMeshUpdateArity = 0;
                        }
                    }
                }
            }
            if (_forceMeshUpdateMethod == null)
            {
                return;
            }
            try
            {
                if (_forceMeshUpdateArity == 2)
                {
                    _forceMeshUpdateMethod.Invoke(txt, new object[] { ignoreActiveState, forceTextReparsing });
                }
                else if (_forceMeshUpdateArity == 1)
                {
                    _forceMeshUpdateMethod.Invoke(txt, new object[] { ignoreActiveState });
                }
                else if (_forceMeshUpdateArity == 0)
                {
                    _forceMeshUpdateMethod.Invoke(txt, null);
                }
            }
            catch
            {
            }
        }

        private static bool TryReadBoxedMetric(object target, string propName, string fieldName, out float value)
        {
            value = 0f;
            object raw = RuntimeOverrideReflection.GetMemberValue(target, propName);
            if (raw == null)
            {
                raw = RuntimeOverrideReflection.GetMemberValue(target, fieldName);
            }
            if (raw is float)
            {
                value = (float)raw;
                return true;
            }
            if (raw is int)
            {
                value = (float)(int)raw;
                return true;
            }
            return false;
        }

        private static FaceInfo NormalizeArabicFaceInfo(FaceInfo fi)
        {
            try
            {
                object boxed = fi;
                float ps = 48f;
                float rawPs;
                if (TryReadBoxedMetric(boxed, "pointSize", "m_PointSize", out rawPs) && rawPs > 0f)
                {
                    ps = rawPs;
                }

                float ascent, descent, lineHeight;
                if (!TryReadBoxedMetric(boxed, "ascentLine", "m_AscentLine", out ascent) ||
                    !TryReadBoxedMetric(boxed, "descentLine", "m_DescentLine", out descent) ||
                    !TryReadBoxedMetric(boxed, "lineHeight", "m_LineHeight", out lineHeight))
                {
                    return fi;
                }

                float maxAscent = ps * 0.95f;
                float minDescent = -ps * 0.30f;
                float maxLineHeight = ps * 1.30f;

                float origAscent = ascent;
                float origDescent = descent;
                float origLineHeight = lineHeight;
                bool changed = false;

                if (ascent > maxAscent)
                {
                    ascent = maxAscent;
                    SetPropertyOrField(boxed, "ascentLine", "m_AscentLine", ascent, false);
                    changed = true;
                }
                if (descent < minDescent)
                {
                    descent = minDescent;
                    SetPropertyOrField(boxed, "descentLine", "m_DescentLine", descent, false);
                    changed = true;
                }
                float clampedSpan = ascent - descent;
                if (lineHeight > maxLineHeight)
                {
                    lineHeight = (clampedSpan > maxLineHeight) ? clampedSpan : maxLineHeight;
                    SetPropertyOrField(boxed, "lineHeight", "m_LineHeight", lineHeight, false);
                    changed = true;
                }

                float capLine;
                if (TryReadBoxedMetric(boxed, "capLine", "m_CapLine", out capLine) && capLine > ascent)
                {
                    capLine = ascent * 0.85f;
                    SetPropertyOrField(boxed, "capLine", "m_CapLine", capLine, false);
                    changed = true;
                }

                if (changed)
                {
                    Log(
                        "Normalized ArabicFallbackSDF FaceInfo (ps=" + ps.ToString("F0") +
                        "): ascent " + origAscent.ToString("F1") + "->" + ascent.ToString("F1") +
                        ", descent " + origDescent.ToString("F1") + "->" + descent.ToString("F1") +
                        ", lineHeight " + origLineHeight.ToString("F1") + "->" + lineHeight.ToString("F1")
                    );
                    return (FaceInfo)boxed;
                }
            }
            catch
            {
            }
            return fi;
        }

        private static TMP_FontAsset BuildArabicFontAsset()
        {
            List<uint> codepoints = GetTargetCodepoints();
            string bundledPath = OverrideTranslationStore.FindAndRegisterBundledArabicFont(Log);

            try
            {
                string[] osNames = !string.IsNullOrEmpty(bundledPath)
                    ? OverrideTranslationStore.GetBundledArabicFontFamilies(false, false)
                    : new string[] { "Arial", "Tahoma" };
                Font osFont = Font.CreateDynamicFontFromOSFont(osNames, 48);
                if (osFont != null)
                {
                    TMP_FontAsset dyn = CreateDynamicTmpFontAsset(osFont, 48, 5, GlyphRenderMode.SDFAA, 2048, 2048, AtlasPopulationMode.Dynamic, false);
                    if (dyn != null)
                    {
                        dyn.name = "ArabicFallbackSDF";
                        TryAddTmpCharacters(dyn, codepoints.ToArray());
                        if (dyn.characterLookupTable != null &&
                            dyn.characterLookupTable.ContainsKey(0xFE8E) &&
                            dyn.characterLookupTable.ContainsKey(0x0627))
                        {
                            object dynFiObj = RuntimeOverrideReflection.GetMemberValue(dyn, "faceInfo") ??
                                              RuntimeOverrideReflection.GetMemberValue(dyn, "m_FaceInfo");
                            if (dynFiObj is FaceInfo)
                            {
                                SetPropertyOrField(dyn, "faceInfo", "m_FaceInfo", NormalizeArabicFaceInfo((FaceInfo)dynFiObj), false);
                            }
                            dyn.hideFlags = HideFlags.DontSave;
                            if (dyn.atlasTexture != null) dyn.atlasTexture.hideFlags = HideFlags.DontSave;
                            if (dyn.material != null) dyn.material.hideFlags = HideFlags.DontSave;
                            UnityEngine.Object.DontDestroyOnLoad(dyn);
                            Log("Built ArabicFallbackSDF via OS dynamic font.");
                            return dyn;
                        }
                        UnityEngine.Object.Destroy(dyn);
                    }
                }
            }
            catch (Exception ex)
            {
                Log("OS dynamic font path skipped: " + ex.Message);
            }

            const int pointSize = 48;
            const int padding = 5;
            const int atlasW = 2048;
            const int atlasH = 2048;

            Shader sdfShader = GetMobileSDFShader();
            if (sdfShader == null)
            {
                Log("ShaderRef_MobileSDF not ready yet; deferring.");
                return null;
            }

            PackedArabicAtlasData packed = TryPackArabicFontAtlas(pointSize, padding, atlasW, atlasH);
            if (packed == null || packed.Texture == null)
            {
                return null;
            }

            TMP_FontAsset fa = ScriptableObject.CreateInstance<TMP_FontAsset>();
            fa.name = "ArabicFallbackSDF";
            SetField(fa, "m_Version", "1.1.0");
            SetPropertyOrField(fa, "faceInfo", "m_FaceInfo", NormalizeArabicFaceInfo(packed.FaceInfo), true);
            fa.atlasPopulationMode = AtlasPopulationMode.Static;
            Font dummyFont = new Font("Arial");
            dummyFont.hideFlags = HideFlags.DontSave;
            UnityEngine.Object.DontDestroyOnLoad(dummyFont);
            SetField(fa, "m_SourceFontFile", dummyFont);
            SetField(fa, "m_AtlasWidth", atlasW);
            SetField(fa, "m_AtlasHeight", atlasH);
            SetField(fa, "m_AtlasPadding", padding);
            SetField(fa, "m_AtlasRenderMode", GlyphRenderMode.SDFAA);

            Texture2D tex = packed.Texture;
            SetPropertyOrField(fa, "atlasTextures", "m_AtlasTextures", new Texture2D[] { tex }, true);
            SetPropertyOrField(fa, "atlasTexture", "m_AtlasTexture", tex, false);
            SetPropertyOrField(fa, "atlas", "atlas", tex, false);
            SetPropertyOrField(fa, "isMultiAtlasTexturesEnabled", "m_IsMultiAtlasTexturesEnabled", false, false);
            SetField(fa, "m_FreeGlyphRects", packed.FreeRects);
            SetField(fa, "m_UsedGlyphRects", packed.UsedRects);

            Material mat = new Material(sdfShader);
            mat.name = "ArabicFallbackSDF Material";
            mat.SetTexture(ShaderUtilities.ID_MainTex, tex);
            mat.SetFloat(ShaderUtilities.ID_TextureWidth, (float)atlasW);
            mat.SetFloat(ShaderUtilities.ID_TextureHeight, (float)atlasH);
            mat.SetFloat(ShaderUtilities.ID_GradientScale, (float)(padding + 1));
            mat.SetFloat(ShaderUtilities.ID_WeightNormal, fa.normalStyle);
            mat.SetFloat(ShaderUtilities.ID_WeightBold, fa.boldStyle);
            fa.material = mat;

            List<TMP_Character> charTable = new List<TMP_Character>(packed.Codepoints.Count);
            for (int i = 0; i < packed.Codepoints.Count; i++)
            {
                TMP_Character ch = CreateTmpCharacter(packed.Codepoints[i], fa, packed.Glyphs[i]);
                if (ch != null)
                {
                    charTable.Add(ch);
                }
            }

            SetField(fa, "m_GlyphTable", packed.UniqueGlyphs);
            SetField(fa, "m_CharacterTable", charTable);
            fa.ReadFontAssetDefinition();

            tex.hideFlags = HideFlags.DontSave;
            mat.hideFlags = HideFlags.DontSave;
            fa.hideFlags = HideFlags.DontSave;
            UnityEngine.Object.DontDestroyOnLoad(tex);
            UnityEngine.Object.DontDestroyOnLoad(mat);
            UnityEngine.Object.DontDestroyOnLoad(fa);

            Log("Packed unique glyphs=" + packed.UniqueGlyphCount + ", character entries=" + charTable.Count);
            return fa;
        }

        private static void SetField(object target, string fieldName, object value)
        {
            FieldInfo fi = target.GetType().GetField(fieldName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (fi != null)
            {
                fi.SetValue(target, value);
            }
            else
            {
                Log("WARNING: Field not found: " + fieldName);
            }
        }

        private static Shader GetMobileSDFShader()
        {
            try
            {
                PropertyInfo prop = typeof(ShaderUtilities).GetProperty("ShaderRef_MobileSDF", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
                if (prop != null)
                {
                    Shader s = prop.GetValue(null, null) as Shader;
                    if (s != null) return s;
                }
            }
            catch
            {
            }

            Shader found = Shader.Find("TextMeshPro/Mobile/Distance Field");
            if (found != null) return found;

            found = Shader.Find("TextMeshPro/Distance Field");
            if (found != null) return found;

            try
            {
                TMP_FontAsset defFont = RuntimeOverrideReflection.GetStaticMemberValue(
                    typeof(TMP_Settings),
                    "defaultFontAsset"
                ) as TMP_FontAsset;
                if (defFont != null && defFont.material != null && defFont.material.shader != null)
                {
                    return defFont.material.shader;
                }
            }
            catch
            {
            }

            TMP_FontAsset[] existing = Resources.FindObjectsOfTypeAll<TMP_FontAsset>();
            for (int i = 0; i < existing.Length; i++)
            {
                if (existing[i] != null && existing[i].material != null && existing[i].material.shader != null)
                {
                    return existing[i].material.shader;
                }
            }
            return null;
        }

        private static bool EnsureFontAssetHasArabicFallback(TMP_FontAsset f)
        {
            if (f == null || f == _arabicFont || _arabicFont == null)
            {
                return false;
            }
            try
            {
                PropertyInfo tableProp = typeof(TMP_FontAsset).GetProperty(
                    "fallbackFontAssetTable",
                    BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance
                );
                if (tableProp == null || !tableProp.CanRead)
                {
                    return false;
                }
                List<TMP_FontAsset> tbl = tableProp.GetValue(f, null) as List<TMP_FontAsset>;
                if (tbl == null && tableProp.CanWrite)
                {
                    tbl = new List<TMP_FontAsset>();
                    tableProp.SetValue(f, tbl, null);
                }
                if (tbl != null)
                {
                    int idx = tbl.IndexOf(_arabicFont);
                    if (idx != 0)
                    {
                        if (idx > 0)
                        {
                            tbl.RemoveAt(idx);
                        }
                        tbl.Insert(0, _arabicFont);
                        return true;
                    }
                }
            }
            catch
            {
            }
            return false;
        }

        private static void AttachFallback(bool forceRefresh = false)
        {
            if (_arabicFont == null)
            {
                return;
            }

            bool changed = false;
            try
            {
                TMP_Settings settings = TMP_Settings.instance;
                if (settings != null)
                {
                    List<TMP_FontAsset> globalFallbacks = TMP_Settings.fallbackFontAssets;
                    if (globalFallbacks == null)
                    {
                        globalFallbacks = new List<TMP_FontAsset>();
                        SetField(settings, "m_fallbackFontAssets", globalFallbacks);
                    }
                    if (globalFallbacks != null)
                    {
                        int idx = globalFallbacks.IndexOf(_arabicFont);
                        if (idx != 0)
                        {
                            if (idx > 0)
                            {
                                globalFallbacks.RemoveAt(idx);
                            }
                            globalFallbacks.Insert(0, _arabicFont);
                            changed = true;
                            Log("Inserted ArabicFallbackSDF at index 0 of TMP_Settings.fallbackFontAssets.");
                        }
                    }
                }

                if (GetLanguageSDFType() == null)
                {
                    TMP_FontAsset[] allFonts = Resources.FindObjectsOfTypeAll<TMP_FontAsset>();
                    for (int i = 0; i < allFonts.Length; i++)
                    {
                        if (EnsureFontAssetHasArabicFallback(allFonts[i]))
                        {
                            changed = true;
                        }
                    }
                }

                if (changed || forceRefresh)
                {
                    if (_store.HasOverrides)
                    {
                        ApplyActiveUiTextOverrides();
                    }
                    ClearAllFontLookupCaches();
                    TMP_Text[] texts = Resources.FindObjectsOfTypeAll<TMP_Text>();
                    for (int i = 0; i < texts.Length; i++)
                    {
                        if (texts[i] != null && texts[i].gameObject != null && texts[i].gameObject.activeInHierarchy)
                        {
                            ForceTmpMeshUpdate(texts[i], true, true);
                            texts[i].SetAllDirty();
                        }
                    }
                    Log("Refreshed active TMP_Text components (ForceMeshUpdate).");
                }
            }
            catch (Exception ex)
            {
                Log("EXCEPTION in AttachFallback: " + ex);
            }
        }
#endif

#if USE_TMP || HAS_TEXTCORE
        private sealed class PackedArabicAtlasData
        {
            public Texture2D Texture;
            public UnityEngine.TextCore.FaceInfo FaceInfo;
            public List<uint> Codepoints = new List<uint>();
            public List<Glyph> Glyphs = new List<Glyph>();
            public List<Glyph> UniqueGlyphs = new List<Glyph>();
            public List<GlyphRect> FreeRects = new List<GlyphRect>();
            public List<GlyphRect> UsedRects = new List<GlyphRect>();
            public int UniqueGlyphCount;
        }

        private static string FindSystemArabicFontPathShared()
        {
            string bundled = OverrideTranslationStore.FindAndRegisterBundledArabicFont(Log);
            if (!string.IsNullOrEmpty(bundled) && File.Exists(bundled))
            {
                return bundled;
            }
            string fontsDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "Fonts");
            string[] candidates = new string[]
            {
                Path.Combine(fontsDir, "arial.ttf"),
                Path.Combine(fontsDir, "tahoma.ttf"),
                Path.Combine(fontsDir, "arialbd.ttf"),
                @"C:\Windows\Fonts\arial.ttf",
                @"C:\Windows\Fonts\tahoma.ttf"
            };
            for (int i = 0; i < candidates.Length; i++)
            {
                if (File.Exists(candidates[i]))
                {
                    return candidates[i];
                }
            }
            return null;
        }

        private static bool TryReadTextCoreMetric(object target, string propName, string fieldName, out float value)
        {
            value = 0f;
            object raw = RuntimeOverrideReflection.GetMemberValue(target, propName);
            if (raw == null)
            {
                raw = RuntimeOverrideReflection.GetMemberValue(target, fieldName);
            }
            if (raw is float)
            {
                value = (float)raw;
                return true;
            }
            if (raw is int)
            {
                value = (float)(int)raw;
                return true;
            }
            return false;
        }

        private static void ComputeNormalizedFaceMetrics(
            UnityEngine.TextCore.FaceInfo fi,
            out float ps,
            out float ascent,
            out float descent,
            out float lineHeight,
            out float capLine
        )
        {
            ps = 48f;
            float rawPs;
            if (TryReadTextCoreMetric(fi, "pointSize", "m_PointSize", out rawPs) && rawPs > 0f)
            {
                ps = rawPs;
            }
            if (!TryReadTextCoreMetric(fi, "ascentLine", "m_AscentLine", out ascent))
            {
                ascent = ps * 0.85f;
            }
            if (!TryReadTextCoreMetric(fi, "descentLine", "m_DescentLine", out descent))
            {
                descent = -ps * 0.25f;
            }
            if (!TryReadTextCoreMetric(fi, "lineHeight", "m_LineHeight", out lineHeight))
            {
                lineHeight = ps * 1.2f;
            }
            if (!TryReadTextCoreMetric(fi, "capLine", "m_CapLine", out capLine))
            {
                capLine = ascent * 0.85f;
            }

            float maxAscent = ps * 0.95f;
            float minDescent = -ps * 0.30f;
            float maxLineHeight = ps * 1.30f;
            if (ascent > maxAscent) ascent = maxAscent;
            if (descent < minDescent) descent = minDescent;
            float clampedSpan = ascent - descent;
            if (lineHeight > maxLineHeight)
            {
                lineHeight = (clampedSpan > maxLineHeight) ? clampedSpan : maxLineHeight;
            }
            if (capLine > ascent)
            {
                capLine = ascent * 0.85f;
            }
        }

        private static PackedArabicAtlasData TryPackArabicFontAtlas(int pointSize, int padding, int atlasW, int atlasH)
        {
            string fontPath = FindSystemArabicFontPathShared();
            if (string.IsNullOrEmpty(fontPath))
            {
                Log("ERROR: Could not find Arabic TTF font (bundled or arial/tahoma).");
                return null;
            }
            Log("Loading font face directly from: " + fontPath);

            FontEngineError initErr = FontEngine.InitializeFontEngine();
            Log("FontEngine.InitializeFontEngine => " + initErr);

            FontEngineError loadErr = FontEngine.LoadFontFace(fontPath, pointSize);
            Log("FontEngine.LoadFontFace => " + loadErr);
            if (loadErr != FontEngineError.Success)
            {
                byte[] fontBytes = File.ReadAllBytes(fontPath);
                loadErr = FontEngine.LoadFontFace(fontBytes, pointSize);
                Log("FontEngine.LoadFontFace(bytes) => " + loadErr);
                if (loadErr != FontEngineError.Success)
                {
                    return null;
                }
            }

            MethodInfo tryAddGlyphMethod = null;
            MethodInfo tryAddGlyphFallback = null;
            MethodInfo[] feMethods = typeof(FontEngine).GetMethods(BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
            for (int i = 0; i < feMethods.Length; i++)
            {
                MethodInfo m = feMethods[i];
                if (!string.Equals(m.Name, "TryAddGlyphToTexture", StringComparison.Ordinal))
                {
                    continue;
                }
                ParameterInfo[] ps = m.GetParameters();
                if (ps.Length == 8)
                {
                    if (tryAddGlyphFallback == null)
                    {
                        tryAddGlyphFallback = m;
                    }
                    if (ps[0].ParameterType == typeof(uint) && ps[6].ParameterType == typeof(Texture2D))
                    {
                        tryAddGlyphMethod = m;
                        break;
                    }
                }
            }
            if (tryAddGlyphMethod == null)
            {
                tryAddGlyphMethod = tryAddGlyphFallback;
            }
            if (tryAddGlyphMethod == null)
            {
                Log("ERROR: FontEngine.TryAddGlyphToTexture method not found.");
                return null;
            }

            MethodInfo resetAtlasMethod = typeof(FontEngine).GetMethod(
                "ResetAtlasTexture",
                BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static
            );

            Texture2D tex = new Texture2D(atlasW, atlasH, TextureFormat.Alpha8, false);
            tex.name = "ArabicFallbackSDF Atlas";
            if (resetAtlasMethod != null)
            {
                resetAtlasMethod.Invoke(null, new object[] { tex });
            }
            else
            {
                Color32[] blank = new Color32[atlasW * atlasH];
                tex.SetPixels32(blank);
                tex.Apply(false, false);
            }

            List<GlyphRect> freeRects = new List<GlyphRect> { new GlyphRect(0, 0, atlasW - 1, atlasH - 1) };
            List<GlyphRect> usedRects = new List<GlyphRect>();
            List<uint> targetCps = OverrideTranslationStore.GetArabicTargetCodepoints();
            Dictionary<uint, Glyph> glyphByIndex = new Dictionary<uint, Glyph>();

            PackedArabicAtlasData res = new PackedArabicAtlasData();
            res.Texture = tex;
            res.FaceInfo = FontEngine.GetFaceInfo();
            res.FreeRects = freeRects;
            res.UsedRects = usedRects;

            for (int i = 0; i < targetCps.Count; i++)
            {
                uint cp = targetCps[i];
                uint glyphIndex;
                if (!FontEngine.TryGetGlyphIndex(cp, out glyphIndex) || glyphIndex == 0)
                {
                    continue;
                }

                Glyph glyph;
                if (!glyphByIndex.TryGetValue(glyphIndex, out glyph))
                {
                    object[] args = new object[]
                    {
                        glyphIndex,
                        padding,
                        GlyphPackingMode.BestShortSideFit,
                        freeRects,
                        usedRects,
                        GlyphRenderMode.SDFAA,
                        tex,
                        null
                    };
                    bool ok = (bool)tryAddGlyphMethod.Invoke(null, args);
                    if (!ok || args[7] == null)
                    {
                        continue;
                    }
                    glyph = (Glyph)args[7];
                    glyph.atlasIndex = 0;
                    glyphByIndex[glyphIndex] = glyph;
                    res.UniqueGlyphs.Add(glyph);
                    res.UniqueGlyphCount++;
                }

                res.Codepoints.Add(cp);
                res.Glyphs.Add(glyph);
            }

            tex.Apply(false, false);
            return res;
        }
#endif

#if !USE_TMP
        internal static Type GetLegacyTmpTextTypeInternal()
        {
            EnsureLegacyTmpTypes();
            return _legacyTmpTextType;
        }

        private static void EnsureLegacyTmpTypes()
        {
            if (_legacyTmpTypesSearched)
            {
                return;
            }
            _legacyTmpTextType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("TMPro.TMP_Text");
            if (_legacyTmpTextType == null)
            {
                return;
            }
            _legacyTmpTypesSearched = true;
            _legacyTmpFontAssetType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("TMPro.TMP_FontAsset");
            _legacyTmpSettingsType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("TMPro.TMP_Settings");
            _legacyTmpFaceInfoType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("TMPro.FaceInfo");
            _legacyTmpGlyphType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("TMPro.TMP_Glyph");
            _legacyTmpTextUtilType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("TMPro.TMP_TextUtilities");
            _legacyTmpTextProp = _legacyTmpTextType.GetProperty("text", BindingFlags.Public | BindingFlags.Instance);
            _legacyTmpFontProp = _legacyTmpTextType.GetProperty("font", BindingFlags.Public | BindingFlags.Instance);
            _legacySetAllDirtyMethod = _legacyTmpTextType.GetMethod("SetAllDirty", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);

            MethodInfo m1 = _legacyTmpTextType.GetMethod("ForceMeshUpdate", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(bool) }, null);
            if (m1 != null)
            {
                _legacyForceMeshMethod = m1;
                _legacyForceMeshArity = 1;
            }
            else
            {
                MethodInfo m0 = _legacyTmpTextType.GetMethod("ForceMeshUpdate", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
                if (m0 != null)
                {
                    _legacyForceMeshMethod = m0;
                    _legacyForceMeshArity = 0;
                }
            }
        }

        private static void ForceLegacyTmpMeshUpdate(object txt)
        {
            if (txt == null)
            {
                return;
            }
            try
            {
                if (_legacyForceMeshMethod != null)
                {
                    if (_legacyForceMeshArity == 1)
                    {
                        _legacyForceMeshMethod.Invoke(txt, new object[] { true });
                    }
                    else if (_legacyForceMeshArity == 0)
                    {
                        _legacyForceMeshMethod.Invoke(txt, null);
                    }
                }
                if (_legacySetAllDirtyMethod != null)
                {
                    _legacySetAllDirtyMethod.Invoke(txt, null);
                }
            }
            catch
            {
            }
        }

#if HAS_TEXTCORE
        private static void SetFieldOrBase(object target, string fieldName, object value)
        {
            if (target == null || string.IsNullOrEmpty(fieldName))
            {
                return;
            }
            Type t = target.GetType();
            while (t != null)
            {
                FieldInfo fi = t.GetField(fieldName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance | BindingFlags.DeclaredOnly);
                if (fi != null)
                {
                    fi.SetValue(target, value);
                    return;
                }
                t = t.BaseType;
            }
        }

        private static Shader GetLegacyMobileSDFShader()
        {
            Shader found = Shader.Find("TextMeshPro/Mobile/Distance Field");
            if (found != null) return found;
            found = Shader.Find("TextMeshPro/Distance Field");
            if (found != null) return found;

            try
            {
                if (_legacyTmpSettingsType != null)
                {
                    object defFont = RuntimeOverrideReflection.GetStaticMemberValue(_legacyTmpSettingsType, "defaultFontAsset");
                    if (defFont != null)
                    {
                        Material defMat = RuntimeOverrideReflection.GetMemberValue(defFont, "material") as Material;
                        if (defMat != null && defMat.shader != null)
                        {
                            return defMat.shader;
                        }
                    }
                }
            }
            catch
            {
            }

            if (_legacyTmpFontAssetType != null)
            {
                UnityEngine.Object[] existing = FindAllMonoObjects(_legacyTmpFontAssetType);
                for (int i = 0; i < existing.Length; i++)
                {
                    if (existing[i] == null) continue;
                    Material m = RuntimeOverrideReflection.GetMemberValue(existing[i], "material") as Material;
                    if (m != null && m.shader != null)
                    {
                        return m.shader;
                    }
                }
            }
            return null;
        }

        private static UnityEngine.Object BuildLegacyTmpArabicFontAsset()
        {
            EnsureLegacyTmpTypes();
            if (_legacyTmpFontAssetType == null || _legacyTmpFaceInfoType == null || _legacyTmpGlyphType == null)
            {
                return null;
            }
            MethodInfo addFaceInfo = _legacyTmpFontAssetType.GetMethod("AddFaceInfo", BindingFlags.Public | BindingFlags.Instance);
            MethodInfo addGlyphInfo = _legacyTmpFontAssetType.GetMethod("AddGlyphInfo", BindingFlags.Public | BindingFlags.Instance);
            MethodInfo readFontDef = _legacyTmpFontAssetType.GetMethod("ReadFontDefinition", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
            if (addFaceInfo == null || addGlyphInfo == null || readFontDef == null)
            {
                Log("Legacy TMP AddFaceInfo/AddGlyphInfo/ReadFontDefinition methods not found.");
                return null;
            }

            Shader sdfShader = GetLegacyMobileSDFShader();
            if (sdfShader == null)
            {
                Log("Legacy TMP SDF shader not ready yet; deferring.");
                return null;
            }

            const int pointSize = 48;
            const int padding = 5;
            const int atlasW = 2048;
            const int atlasH = 2048;

            PackedArabicAtlasData packed = TryPackArabicFontAtlas(pointSize, padding, atlasW, atlasH);
            if (packed == null || packed.Texture == null || packed.Glyphs.Count == 0)
            {
                return null;
            }

            float ps, ascent, descent, lineHeight, capLine;
            ComputeNormalizedFaceMetrics(packed.FaceInfo, out ps, out ascent, out descent, out lineHeight, out capLine);

            object legacyFaceInfo = Activator.CreateInstance(_legacyTmpFaceInfoType);
            SetFieldOrBase(legacyFaceInfo, "Name", "ArabicFallbackSDF");
            SetFieldOrBase(legacyFaceInfo, "PointSize", ps);
            SetFieldOrBase(legacyFaceInfo, "Scale", 1f);
            SetFieldOrBase(legacyFaceInfo, "CharacterCount", packed.Glyphs.Count);
            SetFieldOrBase(legacyFaceInfo, "LineHeight", lineHeight);
            SetFieldOrBase(legacyFaceInfo, "Baseline", 0f);
            SetFieldOrBase(legacyFaceInfo, "Ascender", ascent);
            SetFieldOrBase(legacyFaceInfo, "CapHeight", capLine);
            SetFieldOrBase(legacyFaceInfo, "Descender", descent);
            SetFieldOrBase(legacyFaceInfo, "CenterLine", ascent * 0.5f);
            SetFieldOrBase(legacyFaceInfo, "SuperscriptOffset", ascent);
            SetFieldOrBase(legacyFaceInfo, "SubscriptOffset", descent);
            SetFieldOrBase(legacyFaceInfo, "SubSize", 0.5f);
            SetFieldOrBase(legacyFaceInfo, "Underline", descent * 0.4f);
            SetFieldOrBase(legacyFaceInfo, "UnderlineThickness", Math.Max(1f, ps * 0.05f));
            SetFieldOrBase(legacyFaceInfo, "TabWidth", ps * 2.5f);
            SetFieldOrBase(legacyFaceInfo, "Padding", (float)padding);
            SetFieldOrBase(legacyFaceInfo, "AtlasWidth", (float)atlasW);
            SetFieldOrBase(legacyFaceInfo, "AtlasHeight", (float)atlasH);

            Array glyphArray = Array.CreateInstance(_legacyTmpGlyphType, packed.Glyphs.Count);
            for (int i = 0; i < packed.Glyphs.Count; i++)
            {
                uint cp = packed.Codepoints[i];
                Glyph g = packed.Glyphs[i];
                GlyphRect gr = g.glyphRect;
                GlyphMetrics gm = g.metrics;

                object lg = Activator.CreateInstance(_legacyTmpGlyphType);
                SetFieldOrBase(lg, "id", (int)cp);
                SetFieldOrBase(lg, "x", (float)gr.x);
                // Legacy TMP 1.0.x SaveGlyphVertexInfo computes top-down UV: 1 - (y + height) / AtlasHeight
                SetFieldOrBase(lg, "y", (float)(atlasH - gr.y - gr.height));
                SetFieldOrBase(lg, "width", (float)gr.width);
                SetFieldOrBase(lg, "height", (float)gr.height);
                SetFieldOrBase(lg, "xOffset", gm.horizontalBearingX);
                SetFieldOrBase(lg, "yOffset", gm.horizontalBearingY);
                SetFieldOrBase(lg, "xAdvance", gm.horizontalAdvance);
                SetFieldOrBase(lg, "scale", 1f);
                glyphArray.SetValue(lg, i);
            }

            ScriptableObject fa = ScriptableObject.CreateInstance(_legacyTmpFontAssetType);
            if (fa == null)
            {
                return null;
            }
            fa.name = "ArabicFallbackSDF";

            FieldInfo faTypeField = _legacyTmpFontAssetType.GetField("fontAssetType", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (faTypeField != null && faTypeField.FieldType.IsEnum)
            {
                faTypeField.SetValue(fa, Enum.ToObject(faTypeField.FieldType, 1));
            }
            SetFieldOrBase(fa, "atlas", packed.Texture);

            Material mat = new Material(sdfShader);
            mat.name = "ArabicFallbackSDF Material";
            mat.SetTexture("_MainTex", packed.Texture);
            mat.SetFloat("_TextureWidth", (float)atlasW);
            mat.SetFloat("_TextureHeight", (float)atlasH);
            mat.SetFloat("_GradientScale", (float)(padding + 1));
            object normalStyleObj = RuntimeOverrideReflection.GetMemberValue(fa, "normalStyle");
            object boldStyleObj = RuntimeOverrideReflection.GetMemberValue(fa, "boldStyle");
            mat.SetFloat("_WeightNormal", (normalStyleObj is float) ? (float)normalStyleObj : 0f);
            mat.SetFloat("_WeightBold", (boldStyleObj is float) ? (float)boldStyleObj : 0.75f);
            SetFieldOrBase(fa, "material", mat);

            if (_legacyTmpTextUtilType != null)
            {
                MethodInfo hashMethod = _legacyTmpTextUtilType.GetMethod("GetSimpleHashCode", BindingFlags.Public | BindingFlags.Static, null, new Type[] { typeof(string) }, null);
                if (hashMethod != null)
                {
                    object nameHash = hashMethod.Invoke(null, new object[] { fa.name });
                    object matHash = hashMethod.Invoke(null, new object[] { mat.name });
                    if (nameHash is int) SetFieldOrBase(fa, "hashCode", nameHash);
                    if (matHash is int) SetFieldOrBase(fa, "materialHashCode", matHash);
                }
            }

            addFaceInfo.Invoke(fa, new object[] { legacyFaceInfo });
            addGlyphInfo.Invoke(fa, new object[] { glyphArray });

            FieldInfo kerningInfoFi = _legacyTmpFontAssetType.GetField("m_kerningInfo", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (kerningInfoFi != null && kerningInfoFi.GetValue(fa) == null)
            {
                object kt = Activator.CreateInstance(kerningInfoFi.FieldType);
                if (kt != null)
                {
                    FieldInfo kpFi = kerningInfoFi.FieldType.GetField("kerningPairs", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                    if (kpFi != null && kpFi.GetValue(kt) == null)
                    {
                        kpFi.SetValue(kt, Activator.CreateInstance(kpFi.FieldType));
                    }
                    kerningInfoFi.SetValue(fa, kt);
                }
            }
            FieldInfo fbSelfFi = _legacyTmpFontAssetType.GetField("fallbackFontAssets", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (fbSelfFi != null && fbSelfFi.GetValue(fa) == null)
            {
                fbSelfFi.SetValue(fa, Activator.CreateInstance(fbSelfFi.FieldType));
            }

            readFontDef.Invoke(fa, null);

            packed.Texture.hideFlags = HideFlags.DontSave;
            mat.hideFlags = HideFlags.DontSave;
            fa.hideFlags = HideFlags.DontSave;
            UnityEngine.Object.DontDestroyOnLoad(packed.Texture);
            UnityEngine.Object.DontDestroyOnLoad(mat);
            UnityEngine.Object.DontDestroyOnLoad(fa);

            Log("Built Legacy TMP ArabicFallbackSDF successfully (uniqueGlyphs=" + packed.UniqueGlyphCount + ", chars=" + packed.Glyphs.Count + ").");
            return fa;
        }
#endif

        internal static bool EnsureLegacyTmpFontHasArabicFallback(object fontAssetObj)
        {
            if (fontAssetObj == null || _legacyTmpArabicFont == null || object.ReferenceEquals(fontAssetObj, _legacyTmpArabicFont))
            {
                return false;
            }
            try
            {
                Type ft = fontAssetObj.GetType();
                FieldInfo fbField = ft.GetField("fallbackFontAssets", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                IList tbl = (fbField != null) ? (fbField.GetValue(fontAssetObj) as IList) : null;
                if (tbl == null && fbField != null)
                {
                    tbl = Activator.CreateInstance(fbField.FieldType) as IList;
                    if (tbl != null)
                    {
                        fbField.SetValue(fontAssetObj, tbl);
                    }
                }
                if (tbl != null)
                {
                    int idx = tbl.IndexOf(_legacyTmpArabicFont);
                    if (idx != 0)
                    {
                        if (idx > 0)
                        {
                            tbl.RemoveAt(idx);
                        }
                        tbl.Insert(0, _legacyTmpArabicFont);
                        return true;
                    }
                }
            }
            catch
            {
            }
            return false;
        }

        internal static bool EnsureLegacyTmpComponentArabicFallback(object tmpComp)
        {
            if (tmpComp == null || _legacyTmpArabicFont == null || _legacyTmpFontProp == null || !_legacyTmpFontProp.CanRead)
            {
                return false;
            }
            object compFont = _legacyTmpFontProp.GetValue(tmpComp, null);
            return EnsureLegacyTmpFontHasArabicFallback(compFont);
        }

        private static void AttachLegacyTmpFallback(bool forceRefresh)
        {
            if (_legacyTmpArabicFont == null)
            {
                return;
            }
            bool changed = false;
            try
            {
                if (_legacyTmpSettingsType != null)
                {
                    IList globalFallbacks = RuntimeOverrideReflection.GetStaticMemberValue(_legacyTmpSettingsType, "fallbackFontAssets") as IList;
                    if (globalFallbacks == null)
                    {
                        object settingsInst = RuntimeOverrideReflection.GetStaticMemberValue(_legacyTmpSettingsType, "instance");
                        if (settingsInst != null)
                        {
                            FieldInfo mfb = _legacyTmpSettingsType.GetField("m_fallbackFontAssets", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                            if (mfb != null)
                            {
                                globalFallbacks = mfb.GetValue(settingsInst) as IList;
                                if (globalFallbacks == null)
                                {
                                    globalFallbacks = Activator.CreateInstance(mfb.FieldType) as IList;
                                    if (globalFallbacks != null)
                                    {
                                        mfb.SetValue(settingsInst, globalFallbacks);
                                    }
                                }
                            }
                        }
                    }
                    if (globalFallbacks != null)
                    {
                        int idx = globalFallbacks.IndexOf(_legacyTmpArabicFont);
                        if (idx != 0)
                        {
                            if (idx > 0)
                            {
                                globalFallbacks.RemoveAt(idx);
                            }
                            globalFallbacks.Insert(0, _legacyTmpArabicFont);
                            changed = true;
                            Log("Inserted ArabicFallbackSDF at index 0 of Legacy TMP_Settings.fallbackFontAssets.");
                        }
                    }
                }

                if (_legacyTmpFontAssetType != null)
                {
                    UnityEngine.Object[] allFonts = FindAllMonoObjects(_legacyTmpFontAssetType);
                    for (int i = 0; i < allFonts.Length; i++)
                    {
                        if (EnsureLegacyTmpFontHasArabicFallback(allFonts[i]))
                        {
                            changed = true;
                        }
                    }
                }

                if ((changed || forceRefresh) && _legacyTmpTextType != null)
                {
                    if (_store.HasOverrides)
                    {
                        int a, ar, u;
                        ApplyLegacyTmpOverrides(out a, out ar, out u);
                    }
                    UnityEngine.Object[] texts = FindAllMonoObjects(_legacyTmpTextType);
                    for (int i = 0; i < texts.Length; i++)
                    {
                        Component c = texts[i] as Component;
                        if (c != null && c.gameObject != null && c.gameObject.activeInHierarchy)
                        {
                            ForceLegacyTmpMeshUpdate(c);
                        }
                    }
                    Log("Refreshed active Legacy TMP_Text components.");
                }
            }
            catch (Exception ex)
            {
                Log("EXCEPTION in AttachLegacyTmpFallback: " + ex);
            }
        }

        internal static bool TryWrapLegacyTmpText(object comp, string text, out string wrapped)
        {
            wrapped = text;
            if (_inWrapMeasure || comp == null || string.IsNullOrEmpty(text))
            {
                return false;
            }
            if (!OverrideTranslationStore.ContainsArabicPresentationForms(text))
            {
                return false;
            }
            try
            {
                EnsureLegacyTmpTypes();
                if (_legacyTmpTextType == null)
                {
                    return false;
                }
                if (!_legacyTmpWrapInit)
                {
                    _legacyTmpWrapInit = true;
                    _legacyTmpWrapProp = _legacyTmpTextType.GetProperty("enableWordWrapping", BindingFlags.Public | BindingFlags.Instance);
                    _legacyTmpWrapModeProp = _legacyTmpTextType.GetProperty("textWrappingMode", BindingFlags.Public | BindingFlags.Instance);
                    _legacyTmpWrapField = _legacyTmpTextType.GetField("m_enableWordWrapping", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
                    _legacyTmpRtProp = _legacyTmpTextType.GetProperty("rectTransform", BindingFlags.Public | BindingFlags.Instance);
                    _legacyTmpTcProp = _legacyTmpTextType.GetProperty("textContainer", BindingFlags.Public | BindingFlags.Instance);
                    _legacyTmpMarginProp = _legacyTmpTextType.GetProperty("margin", BindingFlags.Public | BindingFlags.Instance);
                    _legacyTmpGetPrefMethod = _legacyTmpTextType.GetMethod("GetPreferredValues", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                }

                if (_legacyTmpGetPrefMethod == null)
                {
                    return false;
                }

                if (_legacyTmpWrapModeProp != null && _legacyTmpWrapModeProp.CanRead)
                {
                    object modeObj = _legacyTmpWrapModeProp.GetValue(comp, null);
                    int mode = (modeObj != null) ? Convert.ToInt32(modeObj) : 0;
                    if (mode != 1 && mode != 2)
                    {
                        return false;
                    }
                }
                else if (_legacyTmpWrapProp != null && _legacyTmpWrapProp.CanRead)
                {
                    object ewObj = _legacyTmpWrapProp.GetValue(comp, null);
                    if (ewObj is bool && !((bool)ewObj))
                    {
                        return false;
                    }
                }
                else if (_legacyTmpWrapField != null)
                {
                    object ewObj = _legacyTmpWrapField.GetValue(comp);
                    if (ewObj is bool && !((bool)ewObj))
                    {
                        return false;
                    }
                }

                float rawW = 0f;
                if (_legacyTmpRtProp != null && _legacyTmpRtProp.CanRead)
                {
                    object rtObj = _legacyTmpRtProp.GetValue(comp, null);
                    UnityEngine.Object rtUnity = rtObj as UnityEngine.Object;
                    if (rtObj != null && rtUnity != null)
                    {
                        object rectObj = RuntimeOverrideReflection.GetMemberValue(rtObj, "rect");
                        object wObj = RuntimeOverrideReflection.GetMemberValue(rectObj, "width");
                        if (wObj is float)
                        {
                            rawW = (float)wObj;
                        }
                    }
                }
                if ((rawW <= 4f || rawW >= 100000f) && _legacyTmpTcProp != null && _legacyTmpTcProp.CanRead)
                {
                    object tcObj = _legacyTmpTcProp.GetValue(comp, null);
                    if (tcObj != null)
                    {
                        object wObj = RuntimeOverrideReflection.GetMemberValue(tcObj, "width");
                        if (wObj is float)
                        {
                            rawW = (float)wObj;
                        }
                    }
                }
                if (rawW <= 4f || rawW >= 100000f)
                {
                    return false;
                }

                float marginX = 0f;
                float marginZ = 0f;
                if (_legacyTmpMarginProp != null && _legacyTmpMarginProp.CanRead)
                {
                    object marginObj = _legacyTmpMarginProp.GetValue(comp, null);
                    if (marginObj != null)
                    {
                        object mx = RuntimeOverrideReflection.GetMemberValue(marginObj, "x");
                        object mz = RuntimeOverrideReflection.GetMemberValue(marginObj, "z");
                        if (mx is float) marginX = (float)mx;
                        if (mz is float) marginZ = (float)mz;
                    }
                }

                float resolvedW;
                if (!RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(comp, rawW, out resolvedW))
                {
                    return false;
                }
                float availW = resolvedW - marginX - marginZ - 2f;
                if (availW <= 4f || availW >= 100000f)
                {
                    return false;
                }

                _inWrapMeasure = true;
                try
                {
                    Func<string, float> measure = delegate(string cand)
                    {
                        object szObj = _legacyTmpGetPrefMethod.Invoke(comp, new object[] { cand });
                        return ReadVector2X(szObj);
                    };
                    return RtlLineWrapper.WrapCached(GetUnityObjectCacheKey(comp), text, availW, measure, out wrapped);
                }
                finally
                {
                    _inWrapMeasure = false;
                }
            }
            catch
            {
                return false;
            }
        }

        private static void ApplyLegacyTmpOverrides(out int activeCount, out int arabicCount, out int unmatchedCount)
        {
            activeCount = 0;
            arabicCount = 0;
            unmatchedCount = 0;
            EnsureLegacyTmpTypes();
            if (_legacyTmpTextType == null || _legacyTmpTextProp == null)
            {
                return;
            }
            try
            {
                UnityEngine.Object[] tmpObjs = FindAllMonoObjects(_legacyTmpTextType);
                for (int i = 0; i < tmpObjs.Length; i++)
                {
                    Component txt = tmpObjs[i] as Component;
                    if (txt == null || txt.gameObject == null || !txt.gameObject.activeInHierarchy)
                    {
                        continue;
                    }
                    bool updated = false;
                    if (EnsureLegacyTmpComponentArabicFallback(txt))
                    {
                        updated = true;
                    }
                    string curText = _legacyTmpTextProp.GetValue(txt, null) as string;
                    if (!string.IsNullOrEmpty(curText))
                    {
                        activeCount++;
                        string translated;
                        string activeText = curText;
                        if (TryTranslateRuntimeText(curText, out translated))
                        {
                            activeText = translated;
                            string wrappedTmp;
                            if (OverrideTranslationStore.ContainsArabicPresentationForms(translated) && TryWrapLegacyTmpText(txt, activeText, out wrappedTmp))
                            {
                                activeText = wrappedTmp;
                            }
                            _legacyTmpTextProp.SetValue(txt, activeText, null);
                            updated = true;
                            arabicCount++;
                        }
                        else if (OverrideTranslationStore.ContainsArabicPresentationForms(curText))
                        {
                            arabicCount++;
                            string wrappedTmp;
                            if (TryWrapLegacyTmpText(txt, curText, out wrappedTmp))
                            {
                                _legacyTmpTextProp.SetValue(txt, wrappedTmp, null);
                                updated = true;
                            }
                        }
                        else
                        {
                            unmatchedCount++;
                        }
                    }
                    if (updated)
                    {
                        ForceLegacyTmpMeshUpdate(txt);
                    }
                }
            }
            catch (Exception ex)
            {
                Log("WARNING in Legacy TMP override loop: " + ex.Message);
            }
        }
#endif

        private static void EnsureOverridesLoaded()
        {
            if (_store.LoadAttempted)
            {
                return;
            }

            List<string> candidates = new List<string>();
            try
            {
                if (!string.IsNullOrEmpty(Application.dataPath))
                {
                    candidates.Add(Path.GetFullPath(Path.Combine(Application.dataPath, "..")));
                    candidates.Add(Application.dataPath);
                }
            }
            catch
            {
            }
            try
            {
                if (!string.IsNullOrEmpty(Application.streamingAssetsPath))
                {
                    candidates.Add(Application.streamingAssetsPath);
                }
            }
            catch
            {
            }
            try
            {
                candidates.Add(AppDomain.CurrentDomain.BaseDirectory);
            }
            catch
            {
            }

            _store.EnsureLoaded(candidates.ToArray(), Log);
        }

        private static bool TryTranslateRuntimeText(string current, out string translated)
        {
            return _store.TryTranslateRuntimeText(current, out translated);
        }

        private static void ApplyI2LocalizationOverrides()
        {
            List<object> extraSources = null;
            try
            {
                if (!_i2SourceAssetSearched)
                {
                    _i2SourceAssetType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("I2.Loc.LanguageSourceAsset");
                    if (_i2SourceAssetType != null)
                    {
                        _i2SourceAssetSearched = true;
                    }
                }
                if (_i2SourceAssetType != null)
                {
                    UnityEngine.Object[] assets = FindAllMonoObjects(_i2SourceAssetType);
                    if (assets != null && assets.Length > 0)
                    {
                        extraSources = new List<object>(assets.Length);
                        for (int i = 0; i < assets.Length; i++)
                        {
                            if (assets[i] == null) continue;
                            object mSrc = RuntimeOverrideReflection.GetMemberValue(assets[i], "mSource") ??
                                          RuntimeOverrideReflection.GetMemberValue(assets[i], "SourceData");
                            if (mSrc != null)
                            {
                                extraSources.Add(mSrc);
                            }
                        }
                    }
                }
            }
            catch
            {
            }
            RuntimeOverrideReflection.ApplyI2LocalizationOverrides(_store, ref _i2LocManagerType, ref _i2Searched, extraSources, Log);
        }

        private static void ApplyM2HLocalizationOverrides()
        {
            bool patched = RuntimeOverrideReflection.ApplyM2HLocalizationOverrides(
                _store,
                ref _m2hLanguageType,
                ref _m2hSearched,
                ref _m2hLastPatchedSheetsRef,
                ref _m2hLastPatchedLang,
                ref _m2hLastPatchedEntryTotal,
                Log
            );
            if (patched)
            {
                RefreshActiveM2HSceneComponents();
            }
        }

        private static void RefreshActiveM2HSceneComponents()
        {
            try
            {
                Type tmpLocType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("SetTextMeshProGameText");
                if (tmpLocType != null)
                {
                    MethodInfo updateM = tmpLocType.GetMethod("UpdateText", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance, null, Type.EmptyTypes, null);
                    if (updateM != null)
                    {
                        UnityEngine.Object[] items = FindAllMonoObjects(tmpLocType);
                        for (int i = 0; i < items.Length; i++)
                        {
                            Component c = items[i] as Component;
                            if (c == null || c.gameObject == null || !c.gameObject.activeInHierarchy) continue;
                            if (RuntimeOverrideReflection.GetMemberValue(c, "textMesh") != null)
                            {
                                try { updateM.Invoke(c, null); } catch { }
                            }
                        }
                    }
                }

                Type uguiLocType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("AutoLocalizeTextUI");
                if (uguiLocType != null)
                {
                    MethodInfo refreshM = uguiLocType.GetMethod("RefreshTextFromLocalization", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance, null, Type.EmptyTypes, null);
                    if (refreshM != null)
                    {
                        UnityEngine.Object[] items = FindAllMonoObjects(uguiLocType);
                        for (int i = 0; i < items.Length; i++)
                        {
                            Component c = items[i] as Component;
                            if (c == null || c.gameObject == null || !c.gameObject.activeInHierarchy) continue;
                            if (RuntimeOverrideReflection.GetMemberValue(c, "textField") != null)
                            {
                                try { refreshM.Invoke(c, null); } catch { }
                            }
                        }
                    }
                }
            }
            catch
            {
            }
        }

        private static Type GetCachedType(string fullName, string assemblyQualifiedFallback, ref Type cached, ref bool searched)
        {
            if (searched)
            {
                return cached;
            }
            searched = true;
            if (!string.IsNullOrEmpty(assemblyQualifiedFallback))
            {
                cached = Type.GetType(assemblyQualifiedFallback, false);
                if (cached != null)
                {
                    return cached;
                }
            }
            cached = RuntimeOverrideReflection.FindTypeInLoadedAssemblies(fullName);
            return cached;
        }

        internal static Type GetUguiTextTypeInternal()
        {
            return GetUguiTextType();
        }

        private static Type GetUguiTextType()
        {
            return GetCachedType("UnityEngine.UI.Text", "UnityEngine.UI.Text, UnityEngine.UI", ref _uguiTextType, ref _uguiSearched);
        }

        private static Type GetTextMeshType()
        {
            return GetCachedType("UnityEngine.TextMesh", "UnityEngine.TextMesh, UnityEngine.TextRenderingModule", ref _textMeshType, ref _textMeshSearched);
        }

        private static Type GetGuiTextType()
        {
            return GetCachedType("UnityEngine.GUIText", "UnityEngine.GUIText, UnityEngine", ref _guiTextType, ref _guiTextSearched);
        }

        internal static Type GetNguiLabelTypeInternal()
        {
            return GetNguiLabelType();
        }

        private static Type GetNguiLabelType()
        {
            return GetCachedType("UILabel", "UILabel, Assembly-CSharp", ref _nguiLabelType, ref _nguiLabelSearched);
        }

#if USE_TMP
        internal static bool EnsureTmpComponentArabicFallback(TMP_Text txt, PropertyInfo tmpFontProp)
        {
            if (txt == null || _arabicFont == null || GetLanguageSDFType() != null || tmpFontProp == null || !tmpFontProp.CanRead)
            {
                return false;
            }
            TMP_FontAsset compFont = tmpFontProp.GetValue(txt, null) as TMP_FontAsset;
            return EnsureFontAssetHasArabicFallback(compFont);
        }
#endif

        internal static bool FontSupportsArabic(Font f)
        {
            if (f == null)
            {
                return false;
            }
            try
            {
                if (!_requestCharsSearched)
                {
                    _requestCharsSearched = true;
                    _requestCharsMethod = typeof(Font).GetMethod(
                        "RequestCharactersInTexture",
                        BindingFlags.Public | BindingFlags.Instance,
                        null,
                        new Type[] { typeof(string) },
                        null
                    );
                }
                if (_requestCharsMethod != null)
                {
                    _requestCharsMethod.Invoke(f, new object[] { "\uFE8E\uFEEF" });
                }
            }
            catch
            {
            }
            try
            {
                return f.HasCharacter('\uFE8E') && f.HasCharacter('\uFEEF');
            }
            catch
            {
                return false;
            }
        }

        internal static Font GetUguiArabicOsFont()
        {
            if (_uguiArabicOsFont != null)
            {
                return _uguiArabicOsFont;
            }
#if !USE_TMP
            if (_fallbackOsFont != null)
            {
                _uguiArabicOsFont = _fallbackOsFont;
                return _uguiArabicOsFont;
            }
#endif
            try
            {
                OverrideTranslationStore.FindAndRegisterBundledArabicFont(Log);
                MethodInfo m = typeof(Font).GetMethod(
                    "CreateDynamicFontFromOSFont",
                    BindingFlags.Public | BindingFlags.Static,
                    null,
                    new Type[] { typeof(string[]), typeof(int) },
                    null
                );
                if (m != null)
                {
                    _uguiArabicOsFont = m.Invoke(null, new object[] { OverrideTranslationStore.GetBundledArabicFontFamilies(true, false), 24 }) as Font;
                    if (_uguiArabicOsFont != null)
                    {
                        _uguiArabicOsFont.hideFlags = HideFlags.DontSave;
                        UnityEngine.Object.DontDestroyOnLoad(_uguiArabicOsFont);
                        Log("Initialized UGUI fallback OS font.");
                        return _uguiArabicOsFont;
                    }
                }
            }
            catch
            {
            }

            try
            {
                MethodInfo getBuiltin = typeof(Resources).GetMethod(
                    "GetBuiltinResource",
                    BindingFlags.Public | BindingFlags.Static,
                    null,
                    new Type[] { typeof(Type), typeof(string) },
                    null
                );
                Font builtin = null;
                if (getBuiltin != null)
                {
                    string[] builtinNames = new string[] { "Arial.ttf", "LegacyRuntime.ttf" };
                    for (int i = 0; i < builtinNames.Length; i++)
                    {
                        try
                        {
                            builtin = getBuiltin.Invoke(null, new object[] { typeof(Font), builtinNames[i] }) as Font;
                            if (builtin != null)
                            {
                                break;
                            }
                        }
                        catch
                        {
                        }
                    }
                }
                if (builtin == null)
                {
                    UnityEngine.Object[] loadedFonts = FindAllMonoObjects(typeof(Font));
                    for (int i = 0; i < loadedFonts.Length; i++)
                    {
                        Font candidate = loadedFonts[i] as Font;
                        if (FontSupportsArabic(candidate))
                        {
                            builtin = candidate;
                            break;
                        }
                    }
                }
                if (builtin != null)
                {
                    if (!FontSupportsArabic(builtin))
                    {
                        PropertyInfo fnProp = typeof(Font).GetProperty("fontNames", BindingFlags.Public | BindingFlags.Instance);
                        if (fnProp != null && fnProp.CanWrite)
                        {
                            try
                            {
                                fnProp.SetValue(builtin, new string[] { "Arial", "Tahoma" }, null);
                            }
                            catch
                            {
                            }
                        }
                    }
                    _uguiArabicOsFont = builtin;
                    Log("Initialized Unity 4.x built-in Arabic OS font: " + (_uguiArabicOsFont.name ?? "Arial"));
                }
            }
            catch
            {
            }
            return _uguiArabicOsFont;
        }

        private static UnityEngine.Object[] FindAllMonoObjects(Type compType)
        {
            if (compType == null)
            {
                return new UnityEngine.Object[0];
            }
            UnityEngine.Object[] items = null;
            try
            {
                items = Resources.FindObjectsOfTypeAll(compType);
            }
            catch
            {
            }
            if (items != null && items.Length > 0)
            {
                return items;
            }
            try
            {
                Type apiType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.ResourcesAPIInternal");
                if (apiType != null)
                {
                    MethodInfo m = apiType.GetMethod(
                        "FindObjectsOfTypeAll",
                        BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
                        null,
                        new Type[] { typeof(Type) },
                        null
                    );
                    if (m != null)
                    {
                        UnityEngine.Object[] fallbackItems = m.Invoke(null, new object[] { compType }) as UnityEngine.Object[];
                        if (fallbackItems != null)
                        {
                            return fallbackItems;
                        }
                    }
                }
            }
            catch
            {
            }
            return items ?? new UnityEngine.Object[0];
        }

        private static string _lastDiagSummary;

        private static void ApplyActiveUiTextOverrides()
        {
            int tmpActive = 0, tmpAr = 0, tmpUnmatched = 0;
#if USE_TMP
            try
            {
                PropertyInfo tmpFontProp = typeof(TMP_Text).GetProperty("font", BindingFlags.Public | BindingFlags.Instance);
                bool allowPerFontFallback = (_arabicFont != null && GetLanguageSDFType() == null && tmpFontProp != null && tmpFontProp.CanRead);
                UnityEngine.Object[] tmpObjs = FindAllMonoObjects(typeof(TMP_Text));
                for (int i = 0; i < tmpObjs.Length; i++)
                {
                    TMP_Text txt = tmpObjs[i] as TMP_Text;
                    if (txt == null || txt.gameObject == null || !txt.gameObject.activeInHierarchy)
                    {
                        continue;
                    }
                    bool updated = false;
                    if (allowPerFontFallback)
                    {
                        TMP_FontAsset compFont = tmpFontProp.GetValue(txt, null) as TMP_FontAsset;
                        if (EnsureFontAssetHasArabicFallback(compFont))
                        {
                            updated = true;
                        }
                    }
                    string curText = txt.text;
                    if (!string.IsNullOrEmpty(curText))
                    {
                        tmpActive++;
                        string translated;
                        string activeText = curText;
                        bool isAr = false;
                        if (TryTranslateRuntimeText(curText, out translated))
                        {
                            activeText = translated;
                            isAr = OverrideTranslationStore.ContainsArabicPresentationForms(translated);
                            string wrappedTmp;
                            if (isAr && TryWrapTmpText(txt, activeText, out wrappedTmp))
                            {
                                activeText = wrappedTmp;
                            }
                            txt.text = activeText;
                            updated = true;
                            tmpAr++;
                        }
                        else if (OverrideTranslationStore.ContainsArabicPresentationForms(curText))
                        {
                            isAr = true;
                            tmpAr++;
                            string wrappedTmp;
                            if (TryWrapTmpText(txt, curText, out wrappedTmp))
                            {
                                txt.text = wrappedTmp;
                                updated = true;
                            }
                        }
                        else
                        {
                            tmpUnmatched++;
                        }
                    }
                    if (updated)
                    {
                        ForceTmpMeshUpdate(txt, true, true);
                        txt.SetAllDirty();
                    }
                }
            }
            catch (Exception ex)
            {
                Log("WARNING in TMP override loop: " + ex.Message);
            }
#else
            ApplyLegacyTmpOverrides(out tmpActive, out tmpAr, out tmpUnmatched);
#endif

            int uguiActive = 0, uguiAr = 0, uguiUnmatched = 0, uguiSwitched = 0;
            int tmActive = 0, tmAr = 0, tmUnmatched = 0, tmSwitched = 0;
            int gtActive = 0, gtAr = 0, gtUnmatched = 0, gtSwitched = 0;
            int nguiActive = 0, nguiAr = 0, nguiUnmatched = 0, nguiSwitched = 0;
            ApplyOsFontTextOverrides(GetUguiTextType(), "UGUI", out uguiActive, out uguiAr, out uguiUnmatched, out uguiSwitched);
            ApplyOsFontTextOverrides(GetTextMeshType(), "TextMesh", out tmActive, out tmAr, out tmUnmatched, out tmSwitched);
            ApplyOsFontTextOverrides(GetGuiTextType(), "GUIText", out gtActive, out gtAr, out gtUnmatched, out gtSwitched);
            ApplyNguiLabelOverrides(out nguiActive, out nguiAr, out nguiUnmatched, out nguiSwitched);

#if HAS_IMGUI
            if (_store.HasOverrides)
            {
                MonoImGuiInterceptor.PatchLoadedGuiSkins(GetUguiArabicOsFont(), Log);
            }
#endif

            if (tmpActive + uguiActive + tmActive + gtActive + nguiActive > 0)
            {
                string summary = "[Diag] TMP(active=" + tmpActive + ", ar=" + tmpAr + ", unmatched=" + tmpUnmatched +
                                 ") UGUI(active=" + uguiActive + ", ar=" + uguiAr + ", unmatched=" + uguiUnmatched + ", fontSwitched=" + uguiSwitched +
                                 ") TextMesh(active=" + tmActive + ", ar=" + tmAr + ", unmatched=" + tmUnmatched + ", fontSwitched=" + tmSwitched + ")";
                if (gtActive > 0)
                {
                    summary += " GUIText(active=" + gtActive + ", ar=" + gtAr + ", unmatched=" + gtUnmatched + ", fontSwitched=" + gtSwitched + ")";
                }
                if (nguiActive > 0)
                {
                    summary += " NGUI(active=" + nguiActive + ", ar=" + nguiAr + ", unmatched=" + nguiUnmatched + ", fontSwitched=" + nguiSwitched + ")";
                }
                if (!string.Equals(summary, _lastDiagSummary, StringComparison.Ordinal))
                {
                    _lastDiagSummary = summary;
                    Log(summary);
                }
            }
        }

        private static void ApplyOsFontTextOverrides(
            Type compType,
            string label,
            out int activeCount,
            out int arabicCount,
            out int unmatchedCount,
            out int fontSwitchedCount
        )
        {
            activeCount = 0;
            arabicCount = 0;
            unmatchedCount = 0;
            fontSwitchedCount = 0;
            if (compType == null)
            {
                return;
            }
            try
            {
                PropertyInfo textProp = compType.GetProperty("text", BindingFlags.Public | BindingFlags.Instance);
                PropertyInfo fontProp = compType.GetProperty("font", BindingFlags.Public | BindingFlags.Instance);
                if (textProp == null)
                {
                    return;
                }

                UnityEngine.Object[] items = FindAllMonoObjects(compType);
                for (int i = 0; i < items.Length; i++)
                {
                    Component comp = items[i] as Component;
                    if (comp == null || comp.gameObject == null || !comp.gameObject.activeInHierarchy)
                    {
                        continue;
                    }
                    string curText = textProp.GetValue(comp, null) as string;
                    if (string.IsNullOrEmpty(curText))
                    {
                        continue;
                    }
                    activeCount++;
                    string translated;
                    string effectiveText = curText;
                    bool textChanged = false;
                    bool hasArabic = false;
                    if (TryTranslateRuntimeText(curText, out translated))
                    {
                        effectiveText = translated;
                        textProp.SetValue(comp, translated, null);
                        hasArabic = true;
                        textChanged = true;
                    }
                    else if (OverrideTranslationStore.ContainsArabicPresentationForms(curText))
                    {
                        hasArabic = true;
                    }
                    else
                    {
                        unmatchedCount++;
                    }

                    if (hasArabic)
                    {
                        arabicCount++;
                        if (fontProp != null)
                        {
                            Font arFont = GetUguiArabicOsFont();
                            if (arFont != null)
                            {
                                Font curFont = fontProp.GetValue(comp, null) as Font;
                                if (!object.ReferenceEquals(curFont, arFont))
                                {
                                    bool needsFallbackFont = (curFont == null) || !FontSupportsArabic(curFont);
                                    if (needsFallbackFont)
                                    {
                                        fontProp.SetValue(comp, arFont, null);
                                        fontSwitchedCount++;
                                    }
                                }
                            }
                        }
                        if (string.Equals(label, "UGUI", StringComparison.Ordinal))
                        {
                            EnsureUguiArabicVerticalOverflow(comp);
                            string wrappedUgui;
                            if (TryWrapUguiText(comp, effectiveText, out wrappedUgui) && !string.Equals(wrappedUgui, textChanged ? effectiveText : curText, StringComparison.Ordinal))
                            {
                                textProp.SetValue(comp, wrappedUgui, null);
                            }
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                Log("WARNING in " + label + " override loop: " + ex.Message);
            }
        }

        private static void ApplyNguiLabelOverrides(
            out int activeCount,
            out int arabicCount,
            out int unmatchedCount,
            out int fontSwitchedCount
        )
        {
            activeCount = 0;
            arabicCount = 0;
            unmatchedCount = 0;
            fontSwitchedCount = 0;
            Type labelType = GetNguiLabelType();
            if (labelType == null)
            {
                return;
            }
            try
            {
                PropertyInfo textProp = labelType.GetProperty("text", BindingFlags.Public | BindingFlags.Instance);
                FieldInfo textField = (textProp == null) ? labelType.GetField("mText", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance) : null;
                if (textProp == null && textField == null)
                {
                    return;
                }
                PropertyInfo bitmapFontProp = labelType.GetProperty("bitmapFont", BindingFlags.Public | BindingFlags.Instance);
                PropertyInfo ttfProp = labelType.GetProperty("trueTypeFont", BindingFlags.Public | BindingFlags.Instance);
                PropertyInfo ambiguousFontProp = labelType.GetProperty("ambiguousFont", BindingFlags.Public | BindingFlags.Instance);
                PropertyInfo fontSizeProp = labelType.GetProperty("fontSize", BindingFlags.Public | BindingFlags.Instance);
                MethodInfo markChangedMethod = labelType.GetMethod("MarkAsChanged", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);

                UnityEngine.Object[] items = FindAllMonoObjects(labelType);
                for (int i = 0; i < items.Length; i++)
                {
                    Component comp = items[i] as Component;
                    if (comp == null || comp.gameObject == null || !comp.gameObject.activeInHierarchy)
                    {
                        continue;
                    }
                    string curText = (textProp != null) ? (textProp.GetValue(comp, null) as string) : (textField.GetValue(comp) as string);
                    if (string.IsNullOrEmpty(curText))
                    {
                        continue;
                    }
                    activeCount++;
                    string translated;
                    string effectiveText = curText;
                    bool hasArabic = false;
                    bool changed = false;
                    if (TryTranslateRuntimeText(curText, out translated))
                    {
                        effectiveText = translated;
                        if (textProp != null && textProp.CanWrite)
                        {
                            textProp.SetValue(comp, translated, null);
                        }
                        else if (textField != null)
                        {
                            textField.SetValue(comp, translated);
                        }
                        hasArabic = OverrideTranslationStore.ContainsArabicPresentationForms(translated);
                        changed = true;
                    }
                    else if (OverrideTranslationStore.ContainsArabicPresentationForms(curText))
                    {
                        hasArabic = true;
                    }
                    else
                    {
                        unmatchedCount++;
                    }

                    if (hasArabic)
                    {
                        arabicCount++;
                        Font arFont = GetUguiArabicOsFont();
                        if (arFont != null)
                        {
                            bool fontSwitched;
                            if (ApplyNguiFontToLabel(comp, arFont, bitmapFontProp, ttfProp, ambiguousFontProp, fontSizeProp, out fontSwitched))
                            {
                                changed = true;
                            }
                            if (fontSwitched)
                            {
                                fontSwitchedCount++;
                            }
                        }
                        string wrappedNgui;
                        if (TryWrapNguiLabelText(comp, effectiveText, out wrappedNgui))
                        {
                            if (textProp != null && textProp.CanWrite)
                            {
                                textProp.SetValue(comp, wrappedNgui, null);
                            }
                            else if (textField != null)
                            {
                                textField.SetValue(comp, wrappedNgui);
                            }
                            changed = true;
                        }
                    }

                    if (changed && markChangedMethod != null)
                    {
                        markChangedMethod.Invoke(comp, null);
                    }
                }
            }
            catch (Exception ex)
            {
                Log("WARNING in NGUI UILabel override loop: " + ex.Message);
            }
        }

        [ThreadStatic]
        private static bool _inWrapMeasure;

        private static bool _monoReflectInit;
        private static MethodInfo _unityObjGetInstanceIdMethod;
        private static FieldInfo _vec2XField;
        private static PropertyInfo _vec2XProp;

        private static void EnsureMonoReflectInit()
        {
            if (_monoReflectInit)
            {
                return;
            }
            _monoReflectInit = true;
            _unityObjGetInstanceIdMethod = typeof(UnityEngine.Object).GetMethod("GetInstanceID", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
        }

        private static long GetUnityObjectCacheKey(object obj)
        {
            EnsureMonoReflectInit();
            if (_unityObjGetInstanceIdMethod != null && obj != null)
            {
                try
                {
                    object idObj = _unityObjGetInstanceIdMethod.Invoke(obj, null);
                    if (idObj is int)
                    {
                        return (int)idObj;
                    }
                }
                catch
                {
                }
            }
            return (obj != null) ? obj.GetHashCode() : 0L;
        }

        private static float ReadVector2X(object vecObj)
        {
            if (vecObj == null)
            {
                return 0f;
            }
            if (_vec2XField == null && _vec2XProp == null)
            {
                Type vt = vecObj.GetType();
                _vec2XField = vt.GetField("x", BindingFlags.Public | BindingFlags.Instance);
                if (_vec2XField == null)
                {
                    _vec2XProp = vt.GetProperty("x", BindingFlags.Public | BindingFlags.Instance);
                }
            }
            if (_vec2XField != null)
            {
                object v = _vec2XField.GetValue(vecObj);
                return (v is float) ? (float)v : 0f;
            }
            if (_vec2XProp != null && _vec2XProp.CanRead)
            {
                object v = _vec2XProp.GetValue(vecObj, null);
                return (v is float) ? (float)v : 0f;
            }
            return 0f;
        }

        private static bool _nguiWrapInit;
        private static PropertyInfo _nguiOverflowProp;
        private static PropertyInfo _nguiMaxLineProp;
        private static PropertyInfo _nguiMultiLineProp;
        private static MethodInfo _nguiUpdateTextMethod;
        private static FieldInfo _nguiRegionWidthField;
        private static MethodInfo _nguiCalcPrintedSizeMethod;

        internal static bool TryWrapNguiLabelText(object comp, string text, out string wrapped)
        {
            wrapped = text;
            if (_inWrapMeasure || comp == null || string.IsNullOrEmpty(text))
            {
                return false;
            }
            if (!OverrideTranslationStore.ContainsArabicPresentationForms(text))
            {
                return false;
            }
            UnityEngine.Object uObj = comp as UnityEngine.Object;
            if (uObj == null)
            {
                return false;
            }

            try
            {
                if (!_nguiWrapInit)
                {
                    _nguiWrapInit = true;
                    Type lblType = GetNguiLabelType();
                    if (lblType != null)
                    {
                        _nguiOverflowProp = lblType.GetProperty("overflowMethod", BindingFlags.Public | BindingFlags.Instance);
                        _nguiMaxLineProp = lblType.GetProperty("maxLineCount", BindingFlags.Public | BindingFlags.Instance);
                        _nguiMultiLineProp = lblType.GetProperty("multiLine", BindingFlags.Public | BindingFlags.Instance);
                        _nguiUpdateTextMethod = lblType.GetMethod("UpdateNGUIText", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance, null, Type.EmptyTypes, null);
                    }
                    Type nguiTextType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("NGUIText");
                    if (nguiTextType != null)
                    {
                        _nguiRegionWidthField = nguiTextType.GetField("regionWidth", BindingFlags.Public | BindingFlags.Static);
                        _nguiCalcPrintedSizeMethod = nguiTextType.GetMethod("CalculatePrintedSize", BindingFlags.Public | BindingFlags.Static, null, new Type[] { typeof(string) }, null);
                    }
                }

                if (_nguiUpdateTextMethod == null || _nguiRegionWidthField == null || _nguiCalcPrintedSizeMethod == null)
                {
                    return false;
                }
                if (_nguiOverflowProp != null && _nguiOverflowProp.CanRead)
                {
                    object ovObj = _nguiOverflowProp.GetValue(comp, null);
                    if (ovObj != null && Convert.ToInt32(ovObj) == 2)
                    {
                        return false;
                    }
                }
                if (_nguiMaxLineProp != null && _nguiMaxLineProp.CanRead)
                {
                    object mlObj = _nguiMaxLineProp.GetValue(comp, null);
                    if (mlObj is int && (int)mlObj == 1)
                    {
                        return false;
                    }
                }
                if (_nguiMultiLineProp != null && _nguiMultiLineProp.CanRead)
                {
                    object multiObj = _nguiMultiLineProp.GetValue(comp, null);
                    if (multiObj is bool && !((bool)multiObj))
                    {
                        return false;
                    }
                }

                _inWrapMeasure = true;
                try
                {
                    _nguiUpdateTextMethod.Invoke(comp, null);
                    object rwObj = _nguiRegionWidthField.GetValue(null);
                    if (!(rwObj is int))
                    {
                        return false;
                    }
                    int regionW = (int)rwObj;
                    if (regionW <= 4 || regionW >= 100000)
                    {
                        return false;
                    }

                    float maxWidth = (float)(regionW - 2);
                    long cacheKey = GetUnityObjectCacheKey(uObj);
                    _nguiRegionWidthField.SetValue(null, 1000000);
                    try
                    {
                        Func<string, float> measure = delegate(string cand)
                        {
                            object szObj = _nguiCalcPrintedSizeMethod.Invoke(null, new object[] { cand });
                            return ReadVector2X(szObj);
                        };
                        return RtlLineWrapper.WrapCached(cacheKey, text, maxWidth, measure, out wrapped);
                    }
                    finally
                    {
                        _nguiRegionWidthField.SetValue(null, regionW);
                    }
                }
                finally
                {
                    _inWrapMeasure = false;
                }
            }
            catch
            {
                return false;
            }
        }

#if USE_TMP
        private static bool _tmpWrapInit;
        private static PropertyInfo _tmpWrapModeProp;
        private static PropertyInfo _tmpEnableWrapProp;
        private static PropertyInfo _tmpRtProp;
        private static PropertyInfo _tmpMarginProp;
        private static MethodInfo _tmpGetPrefMethod;

        internal static bool TryWrapTmpText(TMP_Text txt, string text, out string wrapped)
        {
            wrapped = text;
            if (_inWrapMeasure || txt == null || string.IsNullOrEmpty(text))
            {
                return false;
            }
            if (!OverrideTranslationStore.ContainsArabicPresentationForms(text))
            {
                return false;
            }
            try
            {
                if (!_tmpWrapInit)
                {
                    _tmpWrapInit = true;
                    Type tType = typeof(TMP_Text);
                    _tmpWrapModeProp = tType.GetProperty("textWrappingMode", BindingFlags.Public | BindingFlags.Instance);
                    _tmpEnableWrapProp = tType.GetProperty("enableWordWrapping", BindingFlags.Public | BindingFlags.Instance);
                    _tmpRtProp = tType.GetProperty("rectTransform", BindingFlags.Public | BindingFlags.Instance);
                    _tmpMarginProp = tType.GetProperty("margin", BindingFlags.Public | BindingFlags.Instance);
                    _tmpGetPrefMethod = tType.GetMethod("GetPreferredValues", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                }

                if (_tmpRtProp == null || _tmpGetPrefMethod == null)
                {
                    return false;
                }

                if (_tmpWrapModeProp != null && _tmpWrapModeProp.CanRead)
                {
                    object modeObj = _tmpWrapModeProp.GetValue(txt, null);
                    int mode = (modeObj != null) ? Convert.ToInt32(modeObj) : 0;
                    if (mode != 1 && mode != 2)
                    {
                        return false;
                    }
                }
                else if (_tmpEnableWrapProp != null && _tmpEnableWrapProp.CanRead)
                {
                    object ewObj = _tmpEnableWrapProp.GetValue(txt, null);
                    if (ewObj is bool && !((bool)ewObj))
                    {
                        return false;
                    }
                }

                object rtObj = _tmpRtProp.GetValue(txt, null);
                UnityEngine.Object rtUnity = rtObj as UnityEngine.Object;
                if (rtObj == null || rtUnity == null)
                {
                    return false;
                }
                object rectObj = RuntimeOverrideReflection.GetMemberValue(rtObj, "rect");
                object wObj = RuntimeOverrideReflection.GetMemberValue(rectObj, "width");
                if (!(wObj is float))
                {
                    return false;
                }
                float marginX = 0f;
                float marginZ = 0f;
                if (_tmpMarginProp != null && _tmpMarginProp.CanRead)
                {
                    object marginObj = _tmpMarginProp.GetValue(txt, null);
                    if (marginObj != null)
                    {
                        object mx = RuntimeOverrideReflection.GetMemberValue(marginObj, "x");
                        object mz = RuntimeOverrideReflection.GetMemberValue(marginObj, "z");
                        if (mx is float) marginX = (float)mx;
                        if (mz is float) marginZ = (float)mz;
                    }
                }
                float resolvedW;
                if (!RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(txt, (float)wObj, out resolvedW))
                {
                    return false;
                }
                float availW = resolvedW - marginX - marginZ - 2f;
                if (availW <= 4f || availW >= 100000f)
                {
                    return false;
                }

                _inWrapMeasure = true;
                try
                {
                    Func<string, float> measure = delegate(string cand)
                    {
                        object szObj = _tmpGetPrefMethod.Invoke(txt, new object[] { cand });
                        return ReadVector2X(szObj);
                    };
                    return RtlLineWrapper.WrapCached(GetUnityObjectCacheKey(txt), text, availW, measure, out wrapped);
                }
                finally
                {
                    _inWrapMeasure = false;
                }
            }
            catch
            {
                return false;
            }
        }
#endif

        private static bool _uguiWrapInit;
        private static PropertyInfo _uguiHorizOvProp;
        private static PropertyInfo _uguiRtProp;
        private static PropertyInfo _uguiGenLayoutProp;
        private static MethodInfo _uguiGetGenSettingsMethod;
        private static PropertyInfo _uguiPpuProp;
        private static MethodInfo _tgGetPrefWidthMethod;
        private static FieldInfo _tgsHorizOvField;
        private static object _tgsOverflowEnum;
        private static object _uguiZeroVec2;

        private static bool _uguiVertInit;
        private static PropertyInfo _uguiVertOvProp;
        private static PropertyInfo _uguiFontSizeProp;
        private static PropertyInfo _uguiVertRtProp;
        private static object _uguiVertOverflowEnum;

        internal static void EnsureUguiArabicVerticalOverflow(object comp)
        {
            if (comp == null)
            {
                return;
            }
            try
            {
                if (!_uguiVertInit)
                {
                    Type tType = GetUguiTextType();
                    if (tType != null)
                    {
                        _uguiVertInit = true;
                        _uguiVertOvProp = tType.GetProperty("verticalOverflow", BindingFlags.Public | BindingFlags.Instance);
                        _uguiFontSizeProp = tType.GetProperty("fontSize", BindingFlags.Public | BindingFlags.Instance);
                        _uguiVertRtProp = tType.GetProperty("rectTransform", BindingFlags.Public | BindingFlags.Instance);
                        if (_uguiVertOvProp != null && _uguiVertOvProp.PropertyType.IsEnum)
                        {
                            _uguiVertOverflowEnum = Enum.ToObject(_uguiVertOvProp.PropertyType, 1);
                        }
                    }
                }
                if (_uguiVertOvProp == null || _uguiVertOverflowEnum == null)
                {
                    return;
                }
                object curVo = _uguiVertOvProp.GetValue(comp, null);
                if (curVo == null || Convert.ToInt32(curVo) != 0)
                {
                    return;
                }
                float rectH = 0f;
                if (_uguiVertRtProp != null)
                {
                    object rtObj = _uguiVertRtProp.GetValue(comp, null);
                    object rectObj = RuntimeOverrideReflection.GetMemberValue(rtObj, "rect");
                    object hObj = RuntimeOverrideReflection.GetMemberValue(rectObj, "height");
                    if (hObj is float)
                    {
                        rectH = (float)hObj;
                    }
                }
                float fontSize = 14f;
                if (_uguiFontSizeProp != null)
                {
                    object fsObj = _uguiFontSizeProp.GetValue(comp, null);
                    if (fsObj != null)
                    {
                        fontSize = Convert.ToSingle(fsObj);
                    }
                }
                if (rectH <= 0f || rectH < fontSize * 1.65f)
                {
                    _uguiVertOvProp.SetValue(comp, _uguiVertOverflowEnum, null);
                }
            }
            catch
            {
            }
        }

        internal static bool TryWrapUguiText(object comp, string text, out string wrapped)
        {
            wrapped = text;
            if (_inWrapMeasure || comp == null || string.IsNullOrEmpty(text))
            {
                return false;
            }
            if (!OverrideTranslationStore.ContainsArabicPresentationForms(text))
            {
                return false;
            }
            Component uComp = comp as Component;
            if (uComp == null)
            {
                return false;
            }

            try
            {
                if (!_uguiWrapInit)
                {
                    _uguiWrapInit = true;
                    Type vec2Type = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.Vector2");
                    Type tgType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.TextGenerator");
                    Type tgsType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.TextGenerationSettings");
                    Type tType = GetUguiTextType();
                    if (tType != null && vec2Type != null)
                    {
                        _uguiHorizOvProp = tType.GetProperty("horizontalOverflow", BindingFlags.Public | BindingFlags.Instance);
                        _uguiRtProp = tType.GetProperty("rectTransform", BindingFlags.Public | BindingFlags.Instance);
                        _uguiGenLayoutProp = tType.GetProperty("cachedTextGeneratorForLayout", BindingFlags.Public | BindingFlags.Instance);
                        _uguiGetGenSettingsMethod = tType.GetMethod("GetGenerationSettings", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { vec2Type }, null);
                        _uguiPpuProp = tType.GetProperty("pixelsPerUnit", BindingFlags.Public | BindingFlags.Instance);
                        _uguiZeroVec2 = Activator.CreateInstance(vec2Type);
                    }
                    if (tgType != null && tgsType != null)
                    {
                        _tgGetPrefWidthMethod = tgType.GetMethod("GetPreferredWidth", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string), tgsType }, null);
                        _tgsHorizOvField = tgsType.GetField("horizontalOverflow", BindingFlags.Public | BindingFlags.Instance);
                        if (_tgsHorizOvField != null)
                        {
                            _tgsOverflowEnum = Enum.ToObject(_tgsHorizOvField.FieldType, 1);
                        }
                    }
                }

                if (_uguiHorizOvProp == null || _uguiRtProp == null || _uguiGenLayoutProp == null ||
                    _uguiGetGenSettingsMethod == null || _tgGetPrefWidthMethod == null ||
                    _tgsHorizOvField == null || _tgsOverflowEnum == null || _uguiZeroVec2 == null)
                {
                    return false;
                }

                object hoObj = _uguiHorizOvProp.GetValue(comp, null);
                if (hoObj == null || Convert.ToInt32(hoObj) != 0)
                {
                    return false;
                }

                object rtObj = _uguiRtProp.GetValue(comp, null);
                object rectObj = RuntimeOverrideReflection.GetMemberValue(rtObj, "rect");
                object wObj = RuntimeOverrideReflection.GetMemberValue(rectObj, "width");
                if (!(wObj is float))
                {
                    return false;
                }
                float resolvedW;
                if (!RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(uComp, (float)wObj, out resolvedW))
                {
                    return false;
                }
                float availW = resolvedW - 2f;
                if (availW <= 4f || availW >= 100000f)
                {
                    return false;
                }

                object gen = _uguiGenLayoutProp.GetValue(comp, null);
                if (gen == null)
                {
                    return false;
                }

                float ppu = 1f;
                if (_uguiPpuProp != null && _uguiPpuProp.CanRead)
                {
                    object ppuObj = _uguiPpuProp.GetValue(comp, null);
                    if (ppuObj is float && (float)ppuObj > 0.01f)
                    {
                        ppu = (float)ppuObj;
                    }
                }

                object settings = _uguiGetGenSettingsMethod.Invoke(comp, new object[] { _uguiZeroVec2 });
                if (settings == null)
                {
                    return false;
                }
                _tgsHorizOvField.SetValue(settings, _tgsOverflowEnum);

                long cacheKey = GetUnityObjectCacheKey(uComp);
                _inWrapMeasure = true;
                try
                {
                    Func<string, float> measure = delegate(string cand)
                    {
                        object pwObj = _tgGetPrefWidthMethod.Invoke(gen, new object[] { cand, settings });
                        return (pwObj is float) ? ((float)pwObj / ppu) : 0f;
                    };
                    return RtlLineWrapper.WrapCached(cacheKey, text, availW, measure, out wrapped);
                }
                finally
                {
                    _inWrapMeasure = false;
                }
            }
            catch
            {
                return false;
            }
        }

        internal static bool ApplyNguiFontToLabel(
            object comp,
            Font arFont,
            PropertyInfo bitmapFontProp,
            PropertyInfo ttfProp,
            PropertyInfo ambiguousFontProp,
            PropertyInfo fontSizeProp,
            out bool fontSwitched
        )
        {
            fontSwitched = false;
            if (comp == null || arFont == null)
            {
                return false;
            }
            bool changed = false;
            int savedBmpDefaultSize = 0;
            if (bitmapFontProp != null && bitmapFontProp.CanRead && bitmapFontProp.CanWrite)
            {
                object curBmp = bitmapFontProp.GetValue(comp, null);
                UnityEngine.Object bmpUnityObj = curBmp as UnityEngine.Object;
                bool hasRealBmp = (curBmp != null) && (bmpUnityObj == null ? !(curBmp is UnityEngine.Object) : (bmpUnityObj != null));
                if (hasRealBmp)
                {
                    if (fontSizeProp != null && fontSizeProp.CanRead && fontSizeProp.CanWrite)
                    {
                        object curSzObj = fontSizeProp.GetValue(comp, null);
                        if (curSzObj is int && (int)curSzObj <= 0)
                        {
                            PropertyInfo defSzProp = curBmp.GetType().GetProperty("defaultSize", BindingFlags.Public | BindingFlags.Instance);
                            if (defSzProp != null && defSzProp.CanRead)
                            {
                                object defSzObj = defSzProp.GetValue(curBmp, null);
                                if (defSzObj is int && (int)defSzObj > 0)
                                {
                                    savedBmpDefaultSize = (int)defSzObj;
                                }
                            }
                        }
                    }
                    bitmapFontProp.SetValue(comp, null, null);
                    changed = true;
                }
            }
            if (ttfProp != null && ttfProp.CanRead && ttfProp.CanWrite)
            {
                Font curTtf = ttfProp.GetValue(comp, null) as Font;
                if (!object.ReferenceEquals(curTtf, arFont) && (curTtf == null || !FontSupportsArabic(curTtf)))
                {
                    ttfProp.SetValue(comp, arFont, null);
                    fontSwitched = true;
                    changed = true;
                }
            }
            else if (ambiguousFontProp != null && ambiguousFontProp.CanRead && ambiguousFontProp.CanWrite)
            {
                object curAmb = ambiguousFontProp.GetValue(comp, null);
                Font curAmbFont = curAmb as Font;
                if (!object.ReferenceEquals(curAmbFont, arFont) && (curAmbFont == null || !FontSupportsArabic(curAmbFont)))
                {
                    ambiguousFontProp.SetValue(comp, arFont, null);
                    fontSwitched = true;
                    changed = true;
                }
            }
            if (savedBmpDefaultSize > 0 && fontSizeProp != null && fontSizeProp.CanWrite)
            {
                fontSizeProp.SetValue(comp, savedBmpDefaultSize, null);
                changed = true;
            }
            return changed;
        }
    }
#if HAS_IMGUI

    internal static class MonoImGuiInterceptor
    {
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool VirtualProtect(IntPtr lpAddress, UIntPtr dwSize, uint flNewProtect, out uint lpflOldProtect);

        [DllImport("kernel32.dll")]
        private static extern IntPtr GetCurrentProcess();

        [DllImport("kernel32.dll")]
        private static extern bool FlushInstructionCache(IntPtr hProcess, IntPtr lpBaseAddress, UIntPtr dwSize);

        private delegate void InternalCallDoLabelDelegate(ref Rect position, GUIContent content, IntPtr style);
        private delegate bool InternalCallDoButtonDelegate(ref Rect position, GUIContent content, IntPtr style);

        private static bool _installAttempted;
        private static OverrideTranslationStore _store;
        private static Func<Font> _fontProvider;
        private static Action<string> _log;
        private static GUIContent _cachedSText;
        private static InternalCallDoLabelDelegate _icallDoLabel;
        private static InternalCallDoButtonDelegate _icallDoButton;
        private static readonly HashSet<long> _patchedAddrs = new HashSet<long>();
        private static readonly HashSet<int> _patchedSkinIds = new HashSet<int>();
        private static readonly Dictionary<string, string> _textCache = new Dictionary<string, string>(StringComparer.Ordinal);

        public static void EnsureInstalled(OverrideTranslationStore store, Func<Font> fontProvider, Action<string> log)
        {
            _store = store;
            _fontProvider = fontProvider;
            _log = log;
            if (_installAttempted || store == null || !store.HasOverrides)
            {
                return;
            }
            _installAttempted = true;

            int hooksInstalled = 0;

            try
            {
                MethodInfo tempMethod = typeof(GUIContent).GetMethod(
                    "Temp",
                    BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
                    null,
                    new Type[] { typeof(string) },
                    null
                );
                FieldInfo sTextField = typeof(GUIContent).GetField(
                    "s_Text",
                    BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static
                );
                MethodInfo hookTemp = typeof(MonoImGuiInterceptor).GetMethod(
                    "Hook_GuiContentTemp",
                    BindingFlags.NonPublic | BindingFlags.Static
                );
                if (tempMethod != null && sTextField != null && hookTemp != null)
                {
                    GUIContent tmpInit = tempMethod.Invoke(null, new object[] { string.Empty }) as GUIContent;
                    _cachedSText = (sTextField.GetValue(null) as GUIContent) ?? tmpInit;
                    if (_cachedSText != null && TryPatchStaticMethod(tempMethod, hookTemp, log))
                    {
                        hooksInstalled++;
                    }
                }
            }
            catch (Exception ex)
            {
                if (log != null) log("WARNING: GUIContent.Temp hook skipped: " + ex.Message);
            }

            try
            {
                Type[] glArgs = new Type[] { typeof(GUIContent), typeof(GUIStyle), typeof(GUILayoutOption[]) };
                MethodInfo doBtn = typeof(GUILayout).GetMethod("DoButton", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, glArgs, null);
                MethodInfo hookBtn = typeof(MonoImGuiInterceptor).GetMethod("Hook_GuiLayoutDoButton", BindingFlags.NonPublic | BindingFlags.Static);
                if (doBtn != null && hookBtn != null && TryPatchStaticMethod(doBtn, hookBtn, log))
                {
                    hooksInstalled++;
                }

                MethodInfo doLbl = typeof(GUILayout).GetMethod("DoLabel", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, glArgs, null);
                MethodInfo hookLbl = typeof(MonoImGuiInterceptor).GetMethod("Hook_GuiLayoutDoLabel", BindingFlags.NonPublic | BindingFlags.Static);
                if (doLbl != null && hookLbl != null && TryPatchStaticMethod(doLbl, hookLbl, log))
                {
                    hooksInstalled++;
                }

                MethodInfo doBox = typeof(GUILayout).GetMethod("DoBox", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, glArgs, null);
                MethodInfo hookBox = typeof(MonoImGuiInterceptor).GetMethod("Hook_GuiLayoutDoBox", BindingFlags.NonPublic | BindingFlags.Static);
                if (doBox != null && hookBox != null && TryPatchStaticMethod(doBox, hookBox, log))
                {
                    hooksInstalled++;
                }
            }
            catch (Exception ex)
            {
                if (log != null) log("WARNING: GUILayout hooks skipped: " + ex.Message);
            }

            try
            {
                Type[] guiArgs = new Type[] { typeof(Rect), typeof(GUIContent), typeof(IntPtr) };
                Type[] icallArgs = new Type[] { typeof(Rect).MakeByRefType(), typeof(GUIContent), typeof(IntPtr) };

                MethodInfo doLabel = typeof(GUI).GetMethod("DoLabel", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, guiArgs, null);
                MethodInfo icallLabel = typeof(GUI).GetMethod("INTERNAL_CALL_DoLabel", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, icallArgs, null)
                    ?? typeof(GUI).GetMethod("DoLabel_Injected", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, icallArgs, null);
                MethodInfo hookLabel = typeof(MonoImGuiInterceptor).GetMethod("Hook_GuiDoLabel", BindingFlags.NonPublic | BindingFlags.Static);
                if (doLabel != null && icallLabel != null && hookLabel != null)
                {
                    _icallDoLabel = Delegate.CreateDelegate(typeof(InternalCallDoLabelDelegate), icallLabel, false) as InternalCallDoLabelDelegate;
                    if (_icallDoLabel != null && TryPatchStaticMethod(doLabel, hookLabel, log))
                    {
                        hooksInstalled++;
                    }
                }

                MethodInfo doButton = typeof(GUI).GetMethod("DoButton", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, guiArgs, null);
                MethodInfo icallButton = typeof(GUI).GetMethod("INTERNAL_CALL_DoButton", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, icallArgs, null)
                    ?? typeof(GUI).GetMethod("DoButton_Injected", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static, null, icallArgs, null);
                MethodInfo hookButton = typeof(MonoImGuiInterceptor).GetMethod("Hook_GuiDoButton", BindingFlags.NonPublic | BindingFlags.Static);
                if (doButton != null && icallButton != null && hookButton != null)
                {
                    _icallDoButton = Delegate.CreateDelegate(typeof(InternalCallDoButtonDelegate), icallButton, false) as InternalCallDoButtonDelegate;
                    if (_icallDoButton != null && TryPatchStaticMethod(doButton, hookButton, log))
                    {
                        hooksInstalled++;
                    }
                }
            }
            catch (Exception ex)
            {
                if (log != null) log("WARNING: GUI.Do* hooks skipped: " + ex.Message);
            }

            if (log != null)
            {
                log("Legacy IMGUI interceptor initialized (hooks=" + hooksInstalled + ").");
            }
        }

        private static bool TryPatchStaticMethod(MethodInfo target, MethodInfo hook, Action<string> log)
        {
            if (target == null || hook == null || !ManagedMethodDetour.IsSupportedDetourArchitecture())
            {
                return false;
            }
            try
            {
                RuntimeHelpers.PrepareMethod(target.MethodHandle);
                RuntimeHelpers.PrepareMethod(hook.MethodHandle);
                IntPtr targetPtr = target.MethodHandle.GetFunctionPointer();
                IntPtr hookPtr = hook.MethodHandle.GetFunctionPointer();
                if (targetPtr == IntPtr.Zero || hookPtr == IntPtr.Zero || targetPtr == hookPtr)
                {
                    return false;
                }
                int patchLen = (IntPtr.Size == 4) ? 5 : 12;
                if (!ManagedMethodDetour.HasSafeReplacementPrologue(targetPtr, patchLen, IntPtr.Size == 8))
                {
                    if (log != null) log("WARNING: Skipped IMGUI patch on " + target.Name + " (unsafe/short prologue).");
                    return false;
                }
                long addrKey = targetPtr.ToInt64();
                if (_patchedAddrs.Contains(addrKey))
                {
                    return true;
                }

                if (IntPtr.Size == 4)
                {
                    uint oldProt;
                    if (!VirtualProtect(targetPtr, new UIntPtr(8u), 0x40u, out oldProt))
                    {
                        return false;
                    }
                    try
                    {
                        int rel = unchecked((int)(hookPtr.ToInt32() - (targetPtr.ToInt32() + 5)));
                        Marshal.WriteByte(targetPtr, 0, 0xE9);
                        Marshal.WriteInt32(targetPtr, 1, rel);
                    }
                    finally
                    {
                        uint dummy;
                        VirtualProtect(targetPtr, new UIntPtr(8u), oldProt, out dummy);
                    }
                    FlushInstructionCache(GetCurrentProcess(), targetPtr, new UIntPtr(8u));
                }
                else
                {
                    uint oldProt;
                    if (!VirtualProtect(targetPtr, new UIntPtr(16u), 0x40u, out oldProt))
                    {
                        return false;
                    }
                    try
                    {
                        Marshal.WriteByte(targetPtr, 0, 0x48);
                        Marshal.WriteByte(targetPtr, 1, 0xB8);
                        Marshal.WriteInt64(targetPtr, 2, hookPtr.ToInt64());
                        Marshal.WriteByte(targetPtr, 10, 0xFF);
                        Marshal.WriteByte(targetPtr, 11, 0xE0);
                    }
                    finally
                    {
                        uint dummy;
                        VirtualProtect(targetPtr, new UIntPtr(16u), oldProt, out dummy);
                    }
                    FlushInstructionCache(GetCurrentProcess(), targetPtr, new UIntPtr(16u));
                }

                _patchedAddrs.Add(addrKey);
                return true;
            }
            catch (Exception ex)
            {
                if (log != null) log("WARNING: Failed to patch IMGUI method " + target.Name + ": " + ex.Message);
                return false;
            }
        }

        private static Font ResolveArabicFont()
        {
            if (_fontProvider == null)
            {
                return null;
            }
            try
            {
                return _fontProvider();
            }
            catch
            {
                return null;
            }
        }

        private static string TranslateImGuiText(string raw)
        {
            if (string.IsNullOrEmpty(raw))
            {
                return raw;
            }
            if (OverrideTranslationStore.ContainsArabicPresentationForms(raw))
            {
                EnsureCurrentGuiSkinArabic();
                return raw;
            }
            string cached;
            if (_textCache.TryGetValue(raw, out cached))
            {
                if (!object.ReferenceEquals(cached, raw))
                {
                    EnsureCurrentGuiSkinArabic();
                }
                return cached;
            }
            string translated;
            if (_store != null && _store.TryTranslateRuntimeText(raw, out translated) && !string.IsNullOrEmpty(translated))
            {
                if (_textCache.Count < 4096)
                {
                    _textCache[raw] = translated;
                }
                EnsureCurrentGuiSkinArabic();
                return translated;
            }
            if (_textCache.Count < 4096)
            {
                _textCache[raw] = raw;
            }
            return raw;
        }

        private static void TranslateContent(GUIContent content, GUIStyle style)
        {
            if (content == null)
            {
                return;
            }
            string orig = content.text;
            if (!string.IsNullOrEmpty(orig))
            {
                string updated = TranslateImGuiText(orig);
                if (!string.Equals(orig, updated, StringComparison.Ordinal))
                {
                    content.text = updated;
                }
                if (style != null && OverrideTranslationStore.ContainsArabicPresentationForms(content.text))
                {
                    PatchGuiStyleFont(style, ResolveArabicFont(), true);
                }
            }
        }

        private static void EnsureCurrentGuiSkinArabic()
        {
            try
            {
                GUISkin skin = GUI.skin;
                if (skin != null)
                {
                    PatchGuiSkinFonts(skin, ResolveArabicFont(), _log);
                }
            }
            catch
            {
            }
        }

        public static void PatchLoadedGuiSkins(Font arFont, Action<string> log)
        {
            if (arFont == null)
            {
                return;
            }
            try
            {
                UnityEngine.Object[] skins = Resources.FindObjectsOfTypeAll(typeof(GUISkin));
                if (skins == null)
                {
                    return;
                }
                for (int i = 0; i < skins.Length; i++)
                {
                    GUISkin skin = skins[i] as GUISkin;
                    if (skin != null)
                    {
                        PatchGuiSkinFonts(skin, arFont, log);
                    }
                }
            }
            catch
            {
            }
        }

        public static void PatchGuiSkinFonts(GUISkin skin, Font arFont, Action<string> log)
        {
            if (skin == null || arFont == null)
            {
                return;
            }
            int id = skin.GetInstanceID();
            if (_patchedSkinIds.Contains(id))
            {
                return;
            }
            _patchedSkinIds.Add(id);

            bool changed = false;
            try
            {
                if (skin.font == null || !ArabicFontInjector.FontSupportsArabic(skin.font))
                {
                    skin.font = arFont;
                    changed = true;
                }
                if (PatchGuiStyleFont(skin.box, arFont, false)) changed = true;
                if (PatchGuiStyleFont(skin.label, arFont, false)) changed = true;
                if (PatchGuiStyleFont(skin.button, arFont, false)) changed = true;
                if (PatchGuiStyleFont(skin.toggle, arFont, false)) changed = true;
                if (PatchGuiStyleFont(skin.textField, arFont, false)) changed = true;
                if (PatchGuiStyleFont(skin.textArea, arFont, false)) changed = true;
                if (PatchGuiStyleFont(skin.window, arFont, false)) changed = true;
                GUIStyle[] custom = skin.customStyles;
                if (custom != null)
                {
                    for (int i = 0; i < custom.Length; i++)
                    {
                        if (PatchGuiStyleFont(custom[i], arFont, false))
                        {
                            changed = true;
                        }
                    }
                }
                if (changed && log != null)
                {
                    log("Switched GUISkin '" + (skin.name ?? "unnamed") + "' font to Arabic OS font.");
                }
            }
            catch
            {
            }
        }

        private static bool PatchGuiStyleFont(GUIStyle style, Font arFont, bool patchIfNull)
        {
            if (style == null || arFont == null)
            {
                return false;
            }
            try
            {
                Font cur = style.font;
                if (object.ReferenceEquals(cur, arFont))
                {
                    return false;
                }
                if (cur == null)
                {
                    if (!patchIfNull)
                    {
                        return false;
                    }
                    style.font = arFont;
                    return true;
                }
                if (!ArabicFontInjector.FontSupportsArabic(cur))
                {
                    style.font = arFont;
                    return true;
                }
            }
            catch
            {
            }
            return false;
        }

        private static GUIContent Hook_GuiContentTemp(string t)
        {
            GUIContent c = _cachedSText;
            if (c == null)
            {
                c = new GUIContent();
                _cachedSText = c;
            }
            c.text = TranslateImGuiText(t);
            c.tooltip = string.Empty;
            return c;
        }

        private static bool Hook_GuiLayoutDoButton(GUIContent content, GUIStyle style, GUILayoutOption[] options)
        {
            TranslateContent(content, style);
            return GUI.Button(GUILayoutUtility.GetRect(content, style, options), content, style);
        }

        private static void Hook_GuiLayoutDoLabel(GUIContent content, GUIStyle style, GUILayoutOption[] options)
        {
            TranslateContent(content, style);
            GUI.Label(GUILayoutUtility.GetRect(content, style, options), content, style);
        }

        private static void Hook_GuiLayoutDoBox(GUIContent content, GUIStyle style, GUILayoutOption[] options)
        {
            TranslateContent(content, style);
            GUI.Box(GUILayoutUtility.GetRect(content, style, options), content, style);
        }

        private static void Hook_GuiDoLabel(Rect position, GUIContent content, IntPtr style)
        {
            TranslateContent(content, null);
            _icallDoLabel(ref position, content, style);
        }

        private static bool Hook_GuiDoButton(Rect position, GUIContent content, IntPtr style)
        {
            TranslateContent(content, null);
            return _icallDoButton(ref position, content, style);
        }
    }
#endif

    internal sealed class ManagedMethodDetour
    {
        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool VirtualProtect(IntPtr lpAddress, UIntPtr dwSize, uint flNewProtect, out uint lpflOldProtect);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr VirtualAlloc(IntPtr lpAddress, UIntPtr dwSize, uint flAllocationType, uint flProtect);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool VirtualFree(IntPtr lpAddress, UIntPtr dwSize, uint dwFreeType);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
        private static extern IntPtr GetModuleHandleW(string lpModuleName);

        [DllImport("kernel32.dll")]
        private static extern IntPtr GetCurrentProcess();

        [DllImport("kernel32.dll")]
        private static extern bool FlushInstructionCache(IntPtr hProcess, IntPtr lpBaseAddress, UIntPtr dwSize);

        private static int _cachedArchSupport = -1;

        public MethodInfo TargetMethod;
        public IntPtr TargetPtr;
        public IntPtr TrampolinePtr;
        public IntPtr TrampolineStubPtr;

        private static bool TryReadPeMachine(IntPtr hMod, out ushort machine)
        {
            machine = 0;
            if (hMod == IntPtr.Zero)
            {
                return false;
            }
            if (Marshal.ReadInt16(hMod, 0) != 0x5A4D)
            {
                return false;
            }
            int eLfanew = Marshal.ReadInt32(hMod, 0x3C);
            if (eLfanew <= 0 || eLfanew >= 0x10000)
            {
                return false;
            }
            if (Marshal.ReadInt32(hMod, eLfanew) != 0x00004550)
            {
                return false;
            }
            machine = unchecked((ushort)Marshal.ReadInt16(hMod, eLfanew + 4));
            return true;
        }

        internal static bool IsSupportedDetourArchitecture()
        {
            int cached = _cachedArchSupport;
            if (cached >= 0)
            {
                return cached == 1;
            }
            bool supported = false;
            try
            {
                ushort machine;
                // kernel32.dll reflects the native process ISA even for AnyCPU assemblies under ARM64.
                IntPtr hMod = GetModuleHandleW("kernel32.dll");
                if (hMod == IntPtr.Zero)
                {
                    hMod = GetModuleHandleW(null);
                }
                if (TryReadPeMachine(hMod, out machine))
                {
                    if ((machine == 0x8664 && IntPtr.Size == 8) || (machine == 0x014C && IntPtr.Size == 4))
                    {
                        supported = true;
                    }
                }
            }
            catch
            {
                supported = false;
            }
            _cachedArchSupport = supported ? 1 : 0;
            return supported;
        }

        internal static bool HasSafeReplacementPrologue(IntPtr codePtr, int minBytes, bool is64Bit)
        {
            int dummy;
            return TryDecodePrologueBoundary(codePtr, minBytes, is64Bit, true, out dummy);
        }

        internal static bool TryComputeRelocatablePrologueLength(IntPtr codePtr, int minBytes, bool is64Bit, out int copiedBytes)
        {
            return TryDecodePrologueBoundary(codePtr, minBytes, is64Bit, false, out copiedBytes);
        }

        private static bool TryDecodePrologueBoundary(
            IntPtr codePtr,
            int minBytes,
            bool is64Bit,
            bool allowBranchesAndRip,
            out int copiedBytes
        )
        {
            copiedBytes = 0;
            if (codePtr == IntPtr.Zero || minBytes <= 0)
            {
                return false;
            }

            int pos = 0;
            while (pos < minBytes)
            {
                if (pos >= 32)
                {
                    return false;
                }

                bool has66 = false;
                byte rex = 0;
                byte op = 0;

                while (pos < 32)
                {
                    byte b = Marshal.ReadByte(codePtr, pos);
                    if (b == 0x66)
                    {
                        has66 = true;
                        pos++;
                        continue;
                    }
                    if (b == 0x67 || b == 0xF0 || b == 0xF2 || b == 0xF3 ||
                        b == 0x26 || b == 0x2E || b == 0x36 || b == 0x3E || b == 0x64 || b == 0x65)
                    {
                        pos++;
                        continue;
                    }
                    if (is64Bit && b >= 0x40 && b <= 0x4F)
                    {
                        rex = b;
                        pos++;
                        continue;
                    }
                    op = b;
                    pos++;
                    break;
                }

                if (op == 0 && pos >= 32)
                {
                    return false;
                }

                // Never clobber past ret / int3 / far ret.
                if (op == 0xC2 || op == 0xC3 || op == 0xCA || op == 0xCB || op == 0xCC || op == 0xCD)
                {
                    return false;
                }

                // Single-byte push/pop/nop/pushf/popf
                if ((op >= 0x50 && op <= 0x5F) || op == 0x90 || op == 0x9C || op == 0x9D)
                {
                    continue;
                }

                if (op == 0x68) // push imm32/16
                {
                    pos += has66 ? 2 : 4;
                    continue;
                }
                if (op == 0x6A || (op >= 0xB0 && op <= 0xB7)) // push imm8 / mov r8, imm8
                {
                    pos += 1;
                    continue;
                }
                if (op >= 0xB8 && op <= 0xBF) // mov r, imm
                {
                    if (is64Bit && (rex & 0x08) != 0)
                    {
                        pos += 8;
                    }
                    else
                    {
                        pos += has66 ? 2 : 4;
                    }
                    continue;
                }

                // Control-flow relative branches/calls
                if (op == 0xEB || (op >= 0x70 && op <= 0x7F) || (op >= 0xE0 && op <= 0xE3))
                {
                    if (!allowBranchesAndRip)
                    {
                        return false;
                    }
                    pos += 1;
                    continue;
                }
                if (op == 0xE8 || op == 0xE9)
                {
                    if (!allowBranchesAndRip)
                    {
                        return false;
                    }
                    pos += 4;
                    continue;
                }

                bool hasModRm = false;
                int immBytes = 0;

                if (op == 0x0F)
                {
                    byte op2 = Marshal.ReadByte(codePtr, pos++);
                    if (op2 >= 0x80 && op2 <= 0x8F)
                    {
                        if (!allowBranchesAndRip)
                        {
                            return false;
                        }
                        pos += 4;
                        continue;
                    }
                    if (op2 == 0x1F || op2 == 0xB6 || op2 == 0xB7 || op2 == 0xBE || op2 == 0xBF ||
                        op2 == 0x10 || op2 == 0x11 || op2 == 0x28 || op2 == 0x29 || op2 == 0x57 ||
                        (op2 >= 0x40 && op2 <= 0x4F))
                    {
                        hasModRm = true;
                    }
                    else
                    {
                        return false;
                    }
                }
                else if (
                    (op >= 0x00 && op <= 0x03) || (op >= 0x08 && op <= 0x0B) ||
                    (op >= 0x10 && op <= 0x13) || (op >= 0x18 && op <= 0x1B) ||
                    (op >= 0x20 && op <= 0x23) || (op >= 0x28 && op <= 0x2B) ||
                    (op >= 0x30 && op <= 0x33) || (op >= 0x38 && op <= 0x3B) ||
                    op == 0x63 || (op >= 0x84 && op <= 0x8B) || op == 0x8D ||
                    op == 0x8F || (op >= 0xD0 && op <= 0xD3) || op == 0xFE || op == 0xFF
                )
                {
                    hasModRm = true;
                }
                else if (op == 0x80 || op == 0x82 || op == 0x83 || op == 0xC0 || op == 0xC1 || op == 0xC6 || op == 0x6B)
                {
                    hasModRm = true;
                    immBytes = 1;
                }
                else if (op == 0x81 || op == 0xC7 || op == 0x69)
                {
                    hasModRm = true;
                    immBytes = has66 ? 2 : 4;
                }
                else if (op == 0xF6 || op == 0xF7)
                {
                    hasModRm = true;
                    immBytes = -1; // depends on reg == 0/1
                }
                else
                {
                    return false;
                }

                if (hasModRm)
                {
                    byte modrm = Marshal.ReadByte(codePtr, pos++);
                    int mod = (modrm >> 6) & 3;
                    int reg = (modrm >> 3) & 7;
                    int rm = modrm & 7;

                    if (op == 0xFF && (reg == 2 || reg == 3 || reg == 4 || reg == 5) && !allowBranchesAndRip)
                    {
                        return false;
                    }
                    if (immBytes == -1)
                    {
                        if (reg == 0 || reg == 1)
                        {
                            immBytes = (op == 0xF6) ? 1 : (has66 ? 2 : 4);
                        }
                        else
                        {
                            immBytes = 0;
                        }
                    }

                    if (mod != 3)
                    {
                        if (mod == 0 && rm == 5)
                        {
                            if (is64Bit && !allowBranchesAndRip)
                            {
                                return false;
                            }
                            pos += 4;
                        }
                        else
                        {
                            if (rm == 4)
                            {
                                byte sib = Marshal.ReadByte(codePtr, pos++);
                                if (mod == 0 && (sib & 7) == 5)
                                {
                                    pos += 4;
                                }
                            }
                            if (mod == 1)
                            {
                                pos += 1;
                            }
                            else if (mod == 2)
                            {
                                pos += 4;
                            }
                        }
                    }
                    pos += immBytes;
                }
            }

            copiedBytes = pos;
            return pos >= minBytes && pos <= 40;
        }

        private static byte[] BuildAbsoluteJumpBytes(IntPtr dest)
        {
            if (IntPtr.Size == 4)
            {
                return null;
            }
            byte[] jmp = new byte[12];
            jmp[0] = 0x48;
            jmp[1] = 0xB8;
            Array.Copy(BitConverter.GetBytes(dest.ToInt64()), 0, jmp, 2, 8);
            jmp[10] = 0xFF;
            jmp[11] = 0xE0;
            return jmp;
        }

        private static byte[] BuildJumpBytes(IntPtr fromAddr, IntPtr destAddr)
        {
            if (IntPtr.Size == 4)
            {
                byte[] jmp = new byte[5];
                int rel = unchecked((int)(destAddr.ToInt32() - (fromAddr.ToInt32() + 5)));
                jmp[0] = 0xE9;
                Array.Copy(BitConverter.GetBytes(rel), 0, jmp, 1, 4);
                return jmp;
            }
            return BuildAbsoluteJumpBytes(destAddr);
        }

        public static ManagedMethodDetour Install(MethodInfo target, MethodInfo hook, MethodInfo trampolineStub, Action<string> log)
        {
            if (target == null || hook == null || trampolineStub == null || target.IsAbstract)
            {
                return null;
            }
            if (!IsSupportedDetourArchitecture())
            {
                if (log != null)
                {
                    string typeName = (target.DeclaringType != null) ? target.DeclaringType.Name : "?";
                    log("INFO: Skipped managed detour for " + typeName + "." + target.Name + " on unsupported architecture.");
                }
                return null;
            }

            IntPtr trampolinePtr = IntPtr.Zero;
            try
            {
                RuntimeHelpers.PrepareMethod(target.MethodHandle);
                RuntimeHelpers.PrepareMethod(hook.MethodHandle);
                RuntimeHelpers.PrepareMethod(trampolineStub.MethodHandle);
                IntPtr targetPtr = target.MethodHandle.GetFunctionPointer();
                IntPtr hookPtr = hook.MethodHandle.GetFunctionPointer();
                IntPtr stubPtr = trampolineStub.MethodHandle.GetFunctionPointer();
                if (targetPtr == IntPtr.Zero || hookPtr == IntPtr.Zero || stubPtr == IntPtr.Zero ||
                    targetPtr == hookPtr || targetPtr == stubPtr || hookPtr == stubPtr)
                {
                    return null;
                }

                bool is64Bit = (IntPtr.Size == 8);
                int patchLen = is64Bit ? 12 : 5;
                int copiedLen;
                if (!TryComputeRelocatablePrologueLength(targetPtr, patchLen, is64Bit, out copiedLen))
                {
                    if (log != null)
                    {
                        string typeName = (target.DeclaringType != null) ? target.DeclaringType.Name : "?";
                        log("WARNING: Skipped detour on " + typeName + "." + target.Name + " (short or non-relocatable prologue).");
                    }
                    return null;
                }
                if (!HasSafeReplacementPrologue(stubPtr, patchLen, is64Bit))
                {
                    return null;
                }

                byte[] origBytes = new byte[copiedLen];
                Marshal.Copy(targetPtr, origBytes, 0, copiedLen);

                // W^X: allocate PAGE_READWRITE, populate prologue + register-preserving jump-back, then flip to PAGE_EXECUTE_READ.
                const uint PAGE_SIZE = 64u;
                trampolinePtr = VirtualAlloc(IntPtr.Zero, new UIntPtr(PAGE_SIZE), 0x3000u, 0x04u);
                if (trampolinePtr == IntPtr.Zero)
                {
                    return null;
                }

                Marshal.Copy(origBytes, 0, trampolinePtr, copiedLen);
                IntPtr resumeAddr = new IntPtr(targetPtr.ToInt64() + copiedLen);
                IntPtr jmpBackAddr = new IntPtr(trampolinePtr.ToInt64() + copiedLen);

                if (is64Bit)
                {
                    // FF 25 00 00 00 00 <8-byte addr> preserves all registers including RAX.
                    byte[] indirectJmp = new byte[14];
                    indirectJmp[0] = 0xFF;
                    indirectJmp[1] = 0x25;
                    Array.Copy(BitConverter.GetBytes(resumeAddr.ToInt64()), 0, indirectJmp, 6, 8);
                    Marshal.Copy(indirectJmp, 0, jmpBackAddr, indirectJmp.Length);
                }
                else
                {
                    byte[] relJmp = BuildJumpBytes(jmpBackAddr, resumeAddr);
                    Marshal.Copy(relJmp, 0, jmpBackAddr, relJmp.Length);
                }

                uint trampOldProt;
                if (!VirtualProtect(trampolinePtr, new UIntPtr(PAGE_SIZE), 0x20u, out trampOldProt))
                {
                    VirtualFree(trampolinePtr, UIntPtr.Zero, 0x8000u);
                    return null;
                }
                FlushInstructionCache(GetCurrentProcess(), trampolinePtr, new UIntPtr(PAGE_SIZE));

                byte[] stubJump = BuildJumpBytes(stubPtr, trampolinePtr);
                if (!WriteCodeBytes(stubPtr, stubJump))
                {
                    VirtualFree(trampolinePtr, UIntPtr.Zero, 0x8000u);
                    return null;
                }

                byte[] targetJump = BuildJumpBytes(targetPtr, hookPtr);
                if (!WriteCodeBytes(targetPtr, targetJump))
                {
                    VirtualFree(trampolinePtr, UIntPtr.Zero, 0x8000u);
                    return null;
                }

                ManagedMethodDetour detour = new ManagedMethodDetour();
                detour.TargetMethod = target;
                detour.TargetPtr = targetPtr;
                detour.TrampolinePtr = trampolinePtr;
                detour.TrampolineStubPtr = stubPtr;
                return detour;
            }
            catch (Exception ex)
            {
                if (trampolinePtr != IntPtr.Zero)
                {
                    try { VirtualFree(trampolinePtr, UIntPtr.Zero, 0x8000u); } catch { }
                }
                if (log != null)
                {
                    string typeName = (target.DeclaringType != null) ? target.DeclaringType.Name : "?";
                    log("WARNING: Failed to detour " + typeName + "." + target.Name + ": " + ex.Message);
                }
                return null;
            }
        }

        private static bool WriteCodeBytes(IntPtr addr, byte[] bytes)
        {
            uint oldProt;
            UIntPtr size = new UIntPtr((uint)bytes.Length);
            if (!VirtualProtect(addr, size, 0x40u, out oldProt))
            {
                return false;
            }
            try
            {
                Marshal.Copy(bytes, 0, addr, bytes.Length);
            }
            finally
            {
                uint dummy;
                VirtualProtect(addr, size, oldProt, out dummy);
            }
            FlushInstructionCache(GetCurrentProcess(), addr, size);
            return true;
        }
    }

    internal static class MonoTextSetterInterceptor
    {
        private static OverrideTranslationStore _store;
        private static Func<Font> _osFontProvider;
        private static volatile int _trampolineGuard;

#if USE_TMP
        private static bool _attemptedTmp;
        private static PropertyInfo _tmpFontProp;
        private static ManagedMethodDetour _detourTmpSetText;
        private static ManagedMethodDetour _detourTmpSetTextBool;
        private static ManagedMethodDetour _detourTmpSetText1;
#else
        private static bool _attemptedLegacyTmp;
        private static ManagedMethodDetour _detourLegacyTmpSetText;
        private static ManagedMethodDetour _detourLegacyTmpSetTextBool;
        private static ManagedMethodDetour _detourLegacyTmpSetText1;
#endif

        private static bool _attemptedUgui;
        private static PropertyInfo _uguiFontProp;
        private static ManagedMethodDetour _detourUguiSetText;

        private static bool _attemptedNgui;
        private static PropertyInfo _nguiBmpProp;
        private static PropertyInfo _nguiTtfProp;
        private static PropertyInfo _nguiAmbProp;
        private static PropertyInfo _nguiSizeProp;
        private static MethodInfo _nguiMarkChanged;
        private static ManagedMethodDetour _detourNguiSetText;

        public static void EnsureInstalled(OverrideTranslationStore store, Func<Font> osFontProvider, Action<string> log)
        {
            _store = store;
            _osFontProvider = osFontProvider;
            if (store == null)
            {
                return;
            }
            if (!ManagedMethodDetour.IsSupportedDetourArchitecture())
            {
                return;
            }

            List<string> newHooks = new List<string>();

#if USE_TMP
            if (!_attemptedTmp)
            {
                _attemptedTmp = true;
                try
                {
                    Type tmpType = typeof(TMP_Text);
                    _tmpFontProp = tmpType.GetProperty("font", BindingFlags.Public | BindingFlags.Instance);

                    MethodInfo mSetText = tmpType.GetMethod("set_text", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                    MethodInfo hSetText = typeof(MonoTextSetterInterceptor).GetMethod("Hook_TmpSetText", BindingFlags.NonPublic | BindingFlags.Static);
                    MethodInfo tSetText = typeof(MonoTextSetterInterceptor).GetMethod("Trampoline_TmpSetText", BindingFlags.NonPublic | BindingFlags.Static);
                    if (mSetText != null && hSetText != null && tSetText != null)
                    {
                        _detourTmpSetText = ManagedMethodDetour.Install(mSetText, hSetText, tSetText, log);
                        if (_detourTmpSetText != null)
                        {
                            newHooks.Add("TMP_Text.set_text");
                        }
                    }

                    MethodInfo mSetTextBool = tmpType.GetMethod("SetText", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string), typeof(bool) }, null);
                    MethodInfo hSetTextBool = typeof(MonoTextSetterInterceptor).GetMethod("Hook_TmpSetTextBool", BindingFlags.NonPublic | BindingFlags.Static);
                    MethodInfo tSetTextBool = typeof(MonoTextSetterInterceptor).GetMethod("Trampoline_TmpSetTextBool", BindingFlags.NonPublic | BindingFlags.Static);
                    if (mSetTextBool != null && hSetTextBool != null && tSetTextBool != null)
                    {
                        _detourTmpSetTextBool = ManagedMethodDetour.Install(mSetTextBool, hSetTextBool, tSetTextBool, log);
                        if (_detourTmpSetTextBool != null)
                        {
                            newHooks.Add("TMP_Text.SetText(string,bool)");
                        }
                    }

                    MethodInfo mSetText1 = tmpType.GetMethod("SetText", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                    MethodInfo hSetText1 = typeof(MonoTextSetterInterceptor).GetMethod("Hook_TmpSetText1", BindingFlags.NonPublic | BindingFlags.Static);
                    MethodInfo tSetText1 = typeof(MonoTextSetterInterceptor).GetMethod("Trampoline_TmpSetText1", BindingFlags.NonPublic | BindingFlags.Static);
                    if (mSetText1 != null && hSetText1 != null && tSetText1 != null)
                    {
                        _detourTmpSetText1 = ManagedMethodDetour.Install(mSetText1, hSetText1, tSetText1, log);
                        if (_detourTmpSetText1 != null)
                        {
                            newHooks.Add("TMP_Text.SetText(string)");
                        }
                    }
                }
                catch (Exception ex)
                {
                    if (log != null) log("WARNING: TMP text-setter hook skipped: " + ex.Message);
                }
            }
#else
            if (!_attemptedLegacyTmp)
            {
                Type legacyTmpType = ArabicFontInjector.GetLegacyTmpTextTypeInternal();
                if (legacyTmpType != null)
                {
                    _attemptedLegacyTmp = true;
                    try
                    {
                        MethodInfo mSetText = legacyTmpType.GetMethod("set_text", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                        MethodInfo hSetText = typeof(MonoTextSetterInterceptor).GetMethod("Hook_LegacyTmpSetText", BindingFlags.NonPublic | BindingFlags.Static);
                        MethodInfo tSetText = typeof(MonoTextSetterInterceptor).GetMethod("Trampoline_LegacyTmpSetText", BindingFlags.NonPublic | BindingFlags.Static);
                        if (mSetText != null && hSetText != null && tSetText != null)
                        {
                            _detourLegacyTmpSetText = ManagedMethodDetour.Install(mSetText, hSetText, tSetText, log);
                            if (_detourLegacyTmpSetText != null)
                            {
                                newHooks.Add("LegacyTMP.set_text");
                            }
                        }

                        MethodInfo mSetTextBool = legacyTmpType.GetMethod("SetText", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string), typeof(bool) }, null);
                        MethodInfo hSetTextBool = typeof(MonoTextSetterInterceptor).GetMethod("Hook_LegacyTmpSetTextBool", BindingFlags.NonPublic | BindingFlags.Static);
                        MethodInfo tSetTextBool = typeof(MonoTextSetterInterceptor).GetMethod("Trampoline_LegacyTmpSetTextBool", BindingFlags.NonPublic | BindingFlags.Static);
                        if (mSetTextBool != null && hSetTextBool != null && tSetTextBool != null)
                        {
                            _detourLegacyTmpSetTextBool = ManagedMethodDetour.Install(mSetTextBool, hSetTextBool, tSetTextBool, log);
                            if (_detourLegacyTmpSetTextBool != null)
                            {
                                newHooks.Add("LegacyTMP.SetText(string,bool)");
                            }
                        }

                        MethodInfo mSetText1 = legacyTmpType.GetMethod("SetText", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                        MethodInfo hSetText1 = typeof(MonoTextSetterInterceptor).GetMethod("Hook_LegacyTmpSetText1", BindingFlags.NonPublic | BindingFlags.Static);
                        MethodInfo tSetText1 = typeof(MonoTextSetterInterceptor).GetMethod("Trampoline_LegacyTmpSetText1", BindingFlags.NonPublic | BindingFlags.Static);
                        if (mSetText1 != null && hSetText1 != null && tSetText1 != null)
                        {
                            _detourLegacyTmpSetText1 = ManagedMethodDetour.Install(mSetText1, hSetText1, tSetText1, log);
                            if (_detourLegacyTmpSetText1 != null)
                            {
                                newHooks.Add("LegacyTMP.SetText(string)");
                            }
                        }
                    }
                    catch (Exception ex)
                    {
                        if (log != null) log("WARNING: Legacy TMP text-setter hook skipped: " + ex.Message);
                    }
                }
            }
#endif

            if (!_attemptedUgui)
            {
                Type uguiType = ArabicFontInjector.GetUguiTextTypeInternal();
                if (uguiType != null)
                {
                    _attemptedUgui = true;
                    try
                    {
                        _uguiFontProp = uguiType.GetProperty("font", BindingFlags.Public | BindingFlags.Instance);
                        MethodInfo mUgui = uguiType.GetMethod("set_text", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                        MethodInfo hUgui = typeof(MonoTextSetterInterceptor).GetMethod("Hook_UguiSetText", BindingFlags.NonPublic | BindingFlags.Static);
                        MethodInfo tUgui = typeof(MonoTextSetterInterceptor).GetMethod("Trampoline_UguiSetText", BindingFlags.NonPublic | BindingFlags.Static);
                        if (mUgui != null && hUgui != null && tUgui != null)
                        {
                            _detourUguiSetText = ManagedMethodDetour.Install(mUgui, hUgui, tUgui, log);
                            if (_detourUguiSetText != null)
                            {
                                newHooks.Add("UI.Text.set_text");
                            }
                        }
                    }
                    catch (Exception ex)
                    {
                        if (log != null) log("WARNING: UGUI text-setter hook skipped: " + ex.Message);
                    }
                }
            }

            if (!_attemptedNgui)
            {
                Type nguiType = ArabicFontInjector.GetNguiLabelTypeInternal();
                if (nguiType != null)
                {
                    _attemptedNgui = true;
                    try
                    {
                        _nguiBmpProp = nguiType.GetProperty("bitmapFont", BindingFlags.Public | BindingFlags.Instance);
                        _nguiTtfProp = nguiType.GetProperty("trueTypeFont", BindingFlags.Public | BindingFlags.Instance);
                        _nguiAmbProp = nguiType.GetProperty("ambiguousFont", BindingFlags.Public | BindingFlags.Instance);
                        _nguiSizeProp = nguiType.GetProperty("fontSize", BindingFlags.Public | BindingFlags.Instance);
                        _nguiMarkChanged = nguiType.GetMethod("MarkAsChanged", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);

                        MethodInfo mNgui = nguiType.GetMethod("set_text", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                        MethodInfo hNgui = typeof(MonoTextSetterInterceptor).GetMethod("Hook_NguiSetText", BindingFlags.NonPublic | BindingFlags.Static);
                        MethodInfo tNgui = typeof(MonoTextSetterInterceptor).GetMethod("Trampoline_NguiSetText", BindingFlags.NonPublic | BindingFlags.Static);
                        if (mNgui != null && hNgui != null && tNgui != null)
                        {
                            _detourNguiSetText = ManagedMethodDetour.Install(mNgui, hNgui, tNgui, log);
                            if (_detourNguiSetText != null)
                            {
                                newHooks.Add("UILabel.set_text");
                            }
                        }
                    }
                    catch (Exception ex)
                    {
                        if (log != null) log("WARNING: NGUI text-setter hook skipped: " + ex.Message);
                    }
                }
            }

            if (newHooks.Count > 0 && log != null)
            {
                log("Managed text-setter interceptor initialized (hooks=" + newHooks.Count + ": " + string.Join(", ", newHooks.ToArray()) + ").");
            }
        }

        private static string TranslateSetterValue(string value)
        {
            if (string.IsNullOrEmpty(value))
            {
                return value;
            }
            if (OverrideTranslationStore.ContainsArabicPresentationForms(value))
            {
                return value;
            }
            if (_store == null || !_store.HasOverrides)
            {
                return value;
            }
            try
            {
                string translated;
                if (_store.TryTranslateRuntimeText(value, out translated) && !string.IsNullOrEmpty(translated))
                {
                    return translated;
                }
            }
            catch
            {
            }
            return value;
        }

#if USE_TMP
        private static string PrepareTmpTextValue(TMP_Text self, string value)
        {
            string finalValue = TranslateSetterValue(value);
            try
            {
                if (self != null && OverrideTranslationStore.ContainsArabicPresentationForms(finalValue))
                {
                    ArabicFontInjector.EnsureTmpComponentArabicFallback(self, _tmpFontProp);
                    string wrapped;
                    if (ArabicFontInjector.TryWrapTmpText(self, finalValue, out wrapped))
                    {
                        finalValue = wrapped;
                    }
                }
            }
            catch
            {
            }
            return finalValue;
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Trampoline_TmpSetText(TMP_Text self, string value)
        {
            _trampolineGuard = 1001;
            if (_trampolineGuard == 2001)
            {
                throw new InvalidOperationException("TmpSetText:" + (value ?? string.Empty) + (self ?? (object)string.Empty));
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Hook_TmpSetText(TMP_Text self, string value)
        {
            string finalValue = PrepareTmpTextValue(self, value);
            if (_detourTmpSetText == null)
            {
                return;
            }
            Trampoline_TmpSetText(self, finalValue);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Trampoline_TmpSetTextBool(TMP_Text self, string sourceText, bool syncTextInputBox)
        {
            _trampolineGuard = 1002;
            if (_trampolineGuard == 2002)
            {
                throw new InvalidOperationException("TmpSetTextBool:" + syncTextInputBox + (sourceText ?? string.Empty) + (self ?? (object)string.Empty));
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Hook_TmpSetTextBool(TMP_Text self, string sourceText, bool syncTextInputBox)
        {
            string finalValue = PrepareTmpTextValue(self, sourceText);
            if (_detourTmpSetTextBool == null)
            {
                return;
            }
            Trampoline_TmpSetTextBool(self, finalValue, syncTextInputBox);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Trampoline_TmpSetText1(TMP_Text self, string sourceText)
        {
            _trampolineGuard = 1003;
            if (_trampolineGuard == 2003)
            {
                throw new InvalidOperationException("TmpSetText1:" + (sourceText ?? string.Empty) + (self ?? (object)string.Empty));
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Hook_TmpSetText1(TMP_Text self, string sourceText)
        {
            string finalValue = PrepareTmpTextValue(self, sourceText);
            if (_detourTmpSetText1 == null)
            {
                return;
            }
            Trampoline_TmpSetText1(self, finalValue);
        }
#else
        private static string PrepareLegacyTmpTextValue(object self, string value)
        {
            string finalValue = TranslateSetterValue(value);
            try
            {
                if (self != null && OverrideTranslationStore.ContainsArabicPresentationForms(finalValue))
                {
                    ArabicFontInjector.EnsureLegacyTmpComponentArabicFallback(self);
                    string wrapped;
                    if (ArabicFontInjector.TryWrapLegacyTmpText(self, finalValue, out wrapped))
                    {
                        finalValue = wrapped;
                    }
                }
            }
            catch
            {
            }
            return finalValue;
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Trampoline_LegacyTmpSetText(object self, string value)
        {
            _trampolineGuard = 1006;
            if (_trampolineGuard == 2006)
            {
                throw new InvalidOperationException("LegacyTmpSetText:" + (value ?? string.Empty) + (self ?? string.Empty));
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Hook_LegacyTmpSetText(object self, string value)
        {
            string finalValue = PrepareLegacyTmpTextValue(self, value);
            if (_detourLegacyTmpSetText == null)
            {
                return;
            }
            Trampoline_LegacyTmpSetText(self, finalValue);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Trampoline_LegacyTmpSetTextBool(object self, string sourceText, bool syncTextInputBox)
        {
            _trampolineGuard = 1007;
            if (_trampolineGuard == 2007)
            {
                throw new InvalidOperationException("LegacyTmpSetTextBool:" + syncTextInputBox + (sourceText ?? string.Empty) + (self ?? string.Empty));
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Hook_LegacyTmpSetTextBool(object self, string sourceText, bool syncTextInputBox)
        {
            string finalValue = PrepareLegacyTmpTextValue(self, sourceText);
            if (_detourLegacyTmpSetTextBool == null)
            {
                return;
            }
            Trampoline_LegacyTmpSetTextBool(self, finalValue, syncTextInputBox);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Trampoline_LegacyTmpSetText1(object self, string sourceText)
        {
            _trampolineGuard = 1008;
            if (_trampolineGuard == 2008)
            {
                throw new InvalidOperationException("LegacyTmpSetText1:" + (sourceText ?? string.Empty) + (self ?? string.Empty));
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Hook_LegacyTmpSetText1(object self, string sourceText)
        {
            string finalValue = PrepareLegacyTmpTextValue(self, sourceText);
            if (_detourLegacyTmpSetText1 == null)
            {
                return;
            }
            Trampoline_LegacyTmpSetText1(self, finalValue);
        }
#endif

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Trampoline_UguiSetText(object self, string value)
        {
            _trampolineGuard = 1004;
            if (_trampolineGuard == 2004)
            {
                throw new InvalidOperationException("UguiSetText:" + (value ?? string.Empty) + (self ?? string.Empty));
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Hook_UguiSetText(object self, string value)
        {
            string finalValue = TranslateSetterValue(value);
            try
            {
                if (self != null && OverrideTranslationStore.ContainsArabicPresentationForms(finalValue))
                {
                    if (_uguiFontProp != null && _osFontProvider != null)
                    {
                        Font arFont = _osFontProvider();
                        if (arFont != null)
                        {
                            Font curFont = _uguiFontProp.GetValue(self, null) as Font;
                            if (!object.ReferenceEquals(curFont, arFont) && (curFont == null || !ArabicFontInjector.FontSupportsArabic(curFont)))
                            {
                                _uguiFontProp.SetValue(self, arFont, null);
                            }
                        }
                    }
                    ArabicFontInjector.EnsureUguiArabicVerticalOverflow(self);
                    string wrapped;
                    if (ArabicFontInjector.TryWrapUguiText(self, finalValue, out wrapped))
                    {
                        finalValue = wrapped;
                    }
                }
            }
            catch
            {
            }

            if (_detourUguiSetText == null)
            {
                return;
            }
            Trampoline_UguiSetText(self, finalValue);
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Trampoline_NguiSetText(object self, string value)
        {
            _trampolineGuard = 1005;
            if (_trampolineGuard == 2005)
            {
                throw new InvalidOperationException("NguiSetText:" + (value ?? string.Empty) + (self ?? string.Empty));
            }
        }

        [MethodImpl(MethodImplOptions.NoInlining)]
        private static void Hook_NguiSetText(object self, string value)
        {
            string finalValue = TranslateSetterValue(value);
            bool fontChanged = false;
            try
            {
                if (self != null && OverrideTranslationStore.ContainsArabicPresentationForms(finalValue))
                {
                    if (_osFontProvider != null)
                    {
                        Font arFont = _osFontProvider();
                        if (arFont != null)
                        {
                            bool fontSwitched;
                            fontChanged = ArabicFontInjector.ApplyNguiFontToLabel(
                                self,
                                arFont,
                                _nguiBmpProp,
                                _nguiTtfProp,
                                _nguiAmbProp,
                                _nguiSizeProp,
                                out fontSwitched
                            );
                        }
                    }
                    string wrapped;
                    if (ArabicFontInjector.TryWrapNguiLabelText(self, finalValue, out wrapped))
                    {
                        finalValue = wrapped;
                    }
                }
            }
            catch
            {
            }

            if (_detourNguiSetText == null)
            {
                return;
            }
            Trampoline_NguiSetText(self, finalValue);
            if (fontChanged && _nguiMarkChanged != null && self != null)
            {
                try
                {
                    _nguiMarkChanged.Invoke(self, null);
                }
                catch
                {
                }
            }
        }
    }
#endif

    internal sealed class OverrideTranslationStore
    {
        public bool LoadAttempted;
        public bool HasOverrides;
        public Dictionary<string, string> ByKey = new Dictionary<string, string>(StringComparer.Ordinal);
        public Dictionary<string, string> BySource = new Dictionary<string, string>(StringComparer.Ordinal);
        public List<ParameterizedOverrideTemplate> Templates = new List<ParameterizedOverrideTemplate>();

        [System.Runtime.InteropServices.DllImport("gdi32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
        private static extern int AddFontResourceExW(string lpszFilename, uint fl, IntPtr pdv);

        private static bool _bundledFontChecked;
        private static string _bundledFontPath;
        private static string[] _bundledFontFamilies;
        private static bool _privateFontRegistered;

        private static ushort ReadUInt16BE(byte[] data, int offset)
        {
            return (ushort)((data[offset] << 8) | data[offset + 1]);
        }

        private static uint ReadUInt32BE(byte[] data, int offset)
        {
            return ((uint)data[offset] << 24) |
                   ((uint)data[offset + 1] << 16) |
                   ((uint)data[offset + 2] << 8) |
                   (uint)data[offset + 3];
        }

        private static void AddUniqueFontFamily(List<string> dst, string value)
        {
            if (string.IsNullOrEmpty(value))
            {
                return;
            }
            string trimmed = value.Trim();
            if (trimmed.Length == 0)
            {
                return;
            }
            for (int i = 0; i < dst.Count; i++)
            {
                if (string.Equals(dst[i], trimmed, StringComparison.OrdinalIgnoreCase))
                {
                    return;
                }
            }
            dst.Add(trimmed);
        }

        public static string[] ReadTtfFamilyNames(string fontPath)
        {
            if (string.IsNullOrEmpty(fontPath) || !File.Exists(fontPath))
            {
                return new string[0];
            }
            try
            {
                byte[] data = File.ReadAllBytes(fontPath);
                if (data == null || data.Length < 12)
                {
                    return new string[0];
                }
                int numTables = (int)ReadUInt16BE(data, 4);
                if (numTables <= 0 || 12 + numTables * 16 > data.Length)
                {
                    return new string[0];
                }

                int nameOff = -1;
                int nameLen = 0;
                for (int i = 0; i < numTables; i++)
                {
                    int entryOff = 12 + i * 16;
                    uint tag = ReadUInt32BE(data, entryOff);
                    if (tag == 0x6E616D65u) // "name"
                    {
                        uint rawOff = ReadUInt32BE(data, entryOff + 8);
                        uint rawLen = ReadUInt32BE(data, entryOff + 12);
                        if (rawOff <= (uint)data.Length && rawLen <= (uint)(data.Length - (int)rawOff))
                        {
                            nameOff = (int)rawOff;
                            nameLen = (int)rawLen;
                        }
                        break;
                    }
                }
                if (nameOff < 0 || nameLen < 6)
                {
                    return new string[0];
                }

                int count = (int)ReadUInt16BE(data, nameOff + 2);
                int strOff = (int)ReadUInt16BE(data, nameOff + 4);
                long storageBase = (long)nameOff + strOff;
                if (count <= 0 || (long)nameOff + 6 + (long)count * 12 > data.Length || storageBase >= data.Length)
                {
                    return new string[0];
                }

                List<string> id1EnWin = new List<string>();
                List<string> id1Win = new List<string>();
                List<string> id1Mac = new List<string>();
                List<string> id16EnWin = new List<string>();
                List<string> id16Other = new List<string>();

                for (int i = 0; i < count; i++)
                {
                    int recOff = nameOff + 6 + i * 12;
                    ushort platformId = ReadUInt16BE(data, recOff);
                    ushort encodingId = ReadUInt16BE(data, recOff + 2);
                    ushort languageId = ReadUInt16BE(data, recOff + 4);
                    ushort nameId = ReadUInt16BE(data, recOff + 6);
                    int len = (int)ReadUInt16BE(data, recOff + 8);
                    int off = (int)ReadUInt16BE(data, recOff + 10);

                    if ((nameId != 1 && nameId != 16) || len <= 0)
                    {
                        continue;
                    }
                    long absStrOff = storageBase + off;
                    if (absStrOff < 0 || absStrOff + len > data.Length)
                    {
                        continue;
                    }

                    string decoded = null;
                    if ((platformId == 3 && (encodingId == 1 || encodingId == 10)) || platformId == 0)
                    {
                        decoded = Encoding.BigEndianUnicode.GetString(data, (int)absStrOff, len);
                    }
                    else if (platformId == 1 && encodingId == 0)
                    {
                        decoded = Encoding.ASCII.GetString(data, (int)absStrOff, len);
                    }
                    if (string.IsNullOrEmpty(decoded))
                    {
                        continue;
                    }
                    decoded = decoded.Trim('\0', ' ', '\t', '\r', '\n');
                    if (decoded.Length == 0)
                    {
                        continue;
                    }

                    if (nameId == 1)
                    {
                        if (platformId == 3 && languageId == 0x0409)
                        {
                            AddUniqueFontFamily(id1EnWin, decoded);
                        }
                        else if (platformId == 3)
                        {
                            AddUniqueFontFamily(id1Win, decoded);
                        }
                        else
                        {
                            AddUniqueFontFamily(id1Mac, decoded);
                        }
                    }
                    else
                    {
                        if (platformId == 3 && languageId == 0x0409)
                        {
                            AddUniqueFontFamily(id16EnWin, decoded);
                        }
                        else
                        {
                            AddUniqueFontFamily(id16Other, decoded);
                        }
                    }
                }

                List<string> ordered = new List<string>();
                List<string>[] buckets = new List<string>[] { id1EnWin, id1Win, id1Mac, id16EnWin, id16Other };
                for (int b = 0; b < buckets.Length; b++)
                {
                    for (int k = 0; k < buckets[b].Count; k++)
                    {
                        AddUniqueFontFamily(ordered, buckets[b][k]);
                    }
                }
                return ordered.ToArray();
            }
            catch
            {
                return new string[0];
            }
        }

        public static string[] GetBundledArabicFontFamilies(bool includeSystemFallbacks, bool includeExtendedSystemFallbacks)
        {
            List<string> families = new List<string>();
            if (_bundledFontFamilies != null && _bundledFontFamilies.Length > 0)
            {
                for (int i = 0; i < _bundledFontFamilies.Length; i++)
                {
                    AddUniqueFontFamily(families, _bundledFontFamilies[i]);
                }
            }
            else if (!string.IsNullOrEmpty(_bundledFontPath))
            {
                AddUniqueFontFamily(families, "Noto Kufi Arabic");
                AddUniqueFontFamily(families, "IBM Plex Sans Arabic");
            }

            if (includeSystemFallbacks)
            {
                AddUniqueFontFamily(families, "Arial");
                AddUniqueFontFamily(families, "Tahoma");
            }
            if (includeExtendedSystemFallbacks)
            {
                AddUniqueFontFamily(families, "Segoe UI");
                AddUniqueFontFamily(families, "Microsoft Sans Serif");
            }
            return families.ToArray();
        }

        public static string FindAndRegisterBundledArabicFont(Action<string> log)
        {
            if (_bundledFontChecked)
            {
                return _bundledFontPath;
            }
            _bundledFontChecked = true;

            List<string> dirs = new List<string>();
            try
            {
                string baseDir = AppDomain.CurrentDomain.BaseDirectory;
                if (!string.IsNullOrEmpty(baseDir))
                {
                    dirs.Add(baseDir);
                    DirectoryInfo p1 = Directory.GetParent(baseDir);
                    if (p1 != null)
                    {
                        dirs.Add(p1.FullName);
                        if (p1.Parent != null)
                        {
                            dirs.Add(p1.Parent.FullName);
                        }
                    }
                }
            }
            catch
            {
            }
            try
            {
                string cwd = Directory.GetCurrentDirectory();
                if (!string.IsNullOrEmpty(cwd))
                {
                    dirs.Add(cwd);
                }
            }
            catch
            {
            }

            string[] relCandidates = new string[]
            {
                "ArabicFont.ttf",
                "IBMPlexSansArabic-Regular.ttf",
                Path.Combine("IBM_Plex_Sans_Arabic", "IBMPlexSansArabic-Regular.ttf")
            };

            for (int d = 0; d < dirs.Count; d++)
            {
                string dir = dirs[d];
                if (string.IsNullOrEmpty(dir)) continue;
                for (int r = 0; r < relCandidates.Length; r++)
                {
                    try
                    {
                        string full = Path.Combine(dir, relCandidates[r]);
                        if (File.Exists(full))
                        {
                            FileInfo fi = new FileInfo(full);
                            if (fi.Length > 1024)
                            {
                                _bundledFontPath = full;
                                break;
                            }
                        }
                    }
                    catch
                    {
                    }
                }
                if (_bundledFontPath != null)
                {
                    break;
                }
            }

            if (!string.IsNullOrEmpty(_bundledFontPath))
            {
                _bundledFontFamilies = ReadTtfFamilyNames(_bundledFontPath);
            }

            if (!string.IsNullOrEmpty(_bundledFontPath) && !_privateFontRegistered)
            {
                try
                {
                    int added = AddFontResourceExW(_bundledFontPath, 0x10u, IntPtr.Zero);
                    _privateFontRegistered = (added > 0);
                    if (log != null)
                    {
                        string famDesc = (_bundledFontFamilies != null && _bundledFontFamilies.Length > 0)
                            ? (", family=" + string.Join("/", _bundledFontFamilies))
                            : string.Empty;
                        log("Bundled Arabic font detected: " + _bundledFontPath + " (GDI private registered=" + _privateFontRegistered + famDesc + ").");
                    }
                }
                catch
                {
                }
            }
            return _bundledFontPath;
        }

        public static List<uint> GetArabicTargetCodepoints()
        {
            List<uint> list = new List<uint>();
            for (uint cp = 0x0600; cp <= 0x06FF; cp++)
            {
                list.Add(cp);
            }
            for (uint cp = 0xFE70; cp <= 0xFEFF; cp++)
            {
                list.Add(cp);
            }
            uint[] extras = new uint[]
            {
                0x00AB, 0x00BB, 0x00D7,
                0x2013, 0x201C, 0x201D, 0x2022, 0x2026,
                0x2074, 0x2082, 0x2083, 0x2084, 0x2085, 0x2086, 0x2088
            };
            for (int i = 0; i < extras.Length; i++)
            {
                list.Add(extras[i]);
            }
            return list;
        }

        public static bool ContainsArabicPresentationForms(string text)
        {
            if (string.IsNullOrEmpty(text))
            {
                return false;
            }
            for (int i = 0; i < text.Length; i++)
            {
                char ch = text[i];
                if ((ch >= '\uFE70' && ch <= '\uFEFF') || (ch >= '\u0600' && ch <= '\u06FF'))
                {
                    return true;
                }
            }
            return false;
        }

        public static string FindOverrideJsonPath(string[] candidateDirs)
        {
            if (candidateDirs == null)
            {
                return null;
            }
            for (int i = 0; i < candidateDirs.Length; i++)
            {
                string dir = candidateDirs[i];
                if (string.IsNullOrEmpty(dir))
                {
                    continue;
                }
                try
                {
                    string full = Path.Combine(dir, "ArabicOverride.json");
                    if (File.Exists(full))
                    {
                        return full;
                    }
                }
                catch
                {
                }
            }
            return null;
        }

        public void EnsureLoaded(string[] candidateDirs, Action<string> log)
        {
            if (LoadAttempted)
            {
                return;
            }
            LoadAttempted = true;

            try
            {
                string overridePath = FindOverrideJsonPath(candidateDirs);
                if (string.IsNullOrEmpty(overridePath))
                {
                    return;
                }

                string rawJson = File.ReadAllText(overridePath, Encoding.UTF8);
                Dictionary<string, string> byKey;
                Dictionary<string, string> bySource;
                SimpleOverrideJsonParser.Parse(rawJson, out byKey, out bySource);

                ByKey = byKey ?? new Dictionary<string, string>(StringComparer.Ordinal);
                BySource = bySource ?? new Dictionary<string, string>(StringComparer.Ordinal);
                AugmentBySourceAliases(BySource);
                Templates = BuildOverrideTemplates(BySource);
                HasOverrides = (ByKey.Count > 0 || BySource.Count > 0);

                if (log != null)
                {
                    log(
                        "Loaded ArabicOverride.json from " + overridePath +
                        " (by_key=" + ByKey.Count +
                        ", by_source=" + BySource.Count +
                        ", templates=" + Templates.Count + ")."
                    );
                }
            }
            catch (Exception ex)
            {
                if (log != null)
                {
                    log("WARNING: Failed to load ArabicOverride.json: " + ex.Message);
                }
            }
        }

        private static List<ParameterizedOverrideTemplate> BuildOverrideTemplates(Dictionary<string, string> bySource)
        {
            List<ParameterizedOverrideTemplate> list = new List<ParameterizedOverrideTemplate>();
            if (bySource == null)
            {
                return list;
            }

            foreach (KeyValuePair<string, string> kv in bySource)
            {
                ParameterizedOverrideTemplate tpl = ParameterizedOverrideTemplate.TryCreate(kv.Key, kv.Value);
                if (tpl != null)
                {
                    list.Add(tpl);
                }
            }

            list.Sort(delegate(ParameterizedOverrideTemplate a, ParameterizedOverrideTemplate b)
            {
                return b.LiteralLength.CompareTo(a.LiteralLength);
            });
            return list;
        }

        private readonly HashSet<string> _capturedUnmatched = new HashSet<string>(StringComparer.Ordinal);
        private readonly HashSet<string> _seenUnmatchedOnce = new HashSet<string>(StringComparer.Ordinal);
        private string _captureFilePath;

        private void RecordUnmatchedText(string text)
        {
            if (string.IsNullOrEmpty(text) || _capturedUnmatched.Count >= 500)
            {
                return;
            }
            string trimmed = text.Trim();
            if (trimmed.Length < 2 || trimmed.Length > 300 || ContainsArabicPresentationForms(trimmed))
            {
                return;
            }
            int letters = 0;
            for (int i = 0; i < trimmed.Length; i++)
            {
                char ch = trimmed[i];
                if ((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z'))
                {
                    letters++;
                    if (letters >= 2) break;
                }
            }
            if (letters < 2 || _capturedUnmatched.Contains(trimmed))
            {
                return;
            }
            // تسجيل النص فقط عند ثباته في أكثر من دورة لتجنب التقاط خطوات تأثير الآلة الكاتبة (Typewriter)
            if (_seenUnmatchedOnce.Count > 2000)
            {
                _seenUnmatchedOnce.Clear();
            }
            if (_seenUnmatchedOnce.Add(trimmed))
            {
                return;
            }
            if (!_capturedUnmatched.Add(trimmed))
            {
                return;
            }
            try
            {
                if (string.IsNullOrEmpty(_captureFilePath))
                {
                    _captureFilePath = Path.Combine(AppDomain.CurrentDomain.BaseDirectory ?? ".", "arabic_captured_texts.txt");
                }
                File.AppendAllText(_captureFilePath, trimmed.Replace("\r", "").Replace("\n", "\\n") + Environment.NewLine, Encoding.UTF8);
            }
            catch
            {
            }
        }

        private bool TryLookupDirectOrTemplate(string current, out string translated)
        {
            translated = null;
            if (string.IsNullOrEmpty(current))
            {
                return false;
            }
            string trimmed = current.Trim();
            string leadWs = "";
            string trailWs = "";
            if (trimmed.Length > 0 && trimmed.Length != current.Length)
            {
                int startIdx = current.IndexOf(trimmed, StringComparison.Ordinal);
                if (startIdx >= 0)
                {
                    leadWs = current.Substring(0, startIdx);
                    trailWs = current.Substring(startIdx + trimmed.Length);
                }
            }

            if (BySource != null)
            {
                if (BySource.TryGetValue(current, out translated))
                {
                    return true;
                }
                if (trimmed.Length > 0 && trimmed.Length != current.Length && BySource.TryGetValue(trimmed, out translated))
                {
                    translated = leadWs + translated + trailWs;
                    return true;
                }
                if (current.IndexOf('\r') >= 0)
                {
                    string normalized = current.Replace("\r\n", "\n").Replace("\r", "\n");
                    if (BySource.TryGetValue(normalized, out translated))
                    {
                        return true;
                    }
                    string normTrimmed = normalized.Trim();
                    if (normTrimmed.Length > 0 && normTrimmed.Length != normalized.Length && BySource.TryGetValue(normTrimmed, out translated))
                    {
                        int nIdx = normalized.IndexOf(normTrimmed, StringComparison.Ordinal);
                        if (nIdx >= 0)
                        {
                            translated = normalized.Substring(0, nIdx) + translated + normalized.Substring(nIdx + normTrimmed.Length);
                        }
                        return true;
                    }
                }
            }

            if (Templates != null)
            {
                for (int i = 0; i < Templates.Count; i++)
                {
                    if (Templates[i].TryApply(current, BySource, out translated))
                    {
                        return true;
                    }
                }
                if (trimmed.Length > 0 && trimmed.Length != current.Length)
                {
                    for (int i = 0; i < Templates.Count; i++)
                    {
                        string tTrans;
                        if (Templates[i].TryApply(trimmed, BySource, out tTrans))
                        {
                            translated = leadWs + tTrans + trailWs;
                            return true;
                        }
                    }
                }
            }

            return false;
        }

        private static bool ContainsXmlLikeTag(string text)
        {
            for (int i = 0; i < text.Length - 2; i++)
            {
                if (text[i] != '<')
                {
                    continue;
                }
                char next = text[i + 1];
                if (next != '/' && !((next >= 'A' && next <= 'Z') || (next >= 'a' && next <= 'z')))
                {
                    continue;
                }
                int close = text.IndexOf('>', i + 2);
                if (close > i + 1)
                {
                    int anotherOpen = text.IndexOf('<', i + 1);
                    if (anotherOpen < 0 || anotherOpen > close)
                    {
                        return true;
                    }
                }
            }
            return false;
        }

        private static bool IsSixHexAfterHash(string text, int hashIdx)
        {
            if (hashIdx + 6 >= text.Length)
            {
                return false;
            }
            for (int k = 1; k <= 6; k++)
            {
                if (!IsHexDigitChar(text[hashIdx + k]))
                {
                    return false;
                }
            }
            return true;
        }

        private static bool IsBackspaceAnchorChar(char ch)
        {
            return (ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') ||
                   ch == '.' || ch == ',' || ch == '!' || ch == '?' || ch == ';' || ch == ':';
        }

        private static bool EndsWithPlaceholderToken(StringBuilder sb)
        {
            int len = sb.Length;
            if (len < 3 || sb[len - 1] != '}')
            {
                return false;
            }
            int i = len - 2;
            int digits = 0;
            while (i >= 0 && sb[i] >= '0' && sb[i] <= '9')
            {
                digits++;
                i--;
            }
            return digits >= 1 && i >= 0 && sb[i] == '{';
        }

        internal static bool TryResolveTypingScriptKey(string text, out string resolved)
        {
            resolved = null;
            if (string.IsNullOrEmpty(text) || text.IndexOf('\n') >= 0 || text.IndexOf('\r') >= 0)
            {
                return false;
            }
            if (text.IndexOf('<') < 0 && text.IndexOf('#') < 0)
            {
                return false;
            }
            if (ContainsXmlLikeTag(text))
            {
                return false;
            }

            bool hasTrailingTilde = (text.Length >= 3 && text[text.Length - 1] == '~' && text[0] != '~');
            int pauseHits = 0;
            for (int i = 0; i < text.Length - 1; i++)
            {
                if (text[i] == '#' && text[i + 1] >= '0' && text[i + 1] <= '9' && !IsSixHexAfterHash(text, i))
                {
                    pauseHits++;
                }
            }
            bool hasPauses = (pauseHits >= 2) || (pauseHits >= 1 && (hasTrailingTilde || text.IndexOf("<<", StringComparison.Ordinal) >= 0));

            bool hasBackspace = false;
            if (hasTrailingTilde || pauseHits >= 2)
            {
                for (int i = 0; i < text.Length; i++)
                {
                    if (text[i] != '<')
                    {
                        continue;
                    }
                    if (i + 1 < text.Length && text[i + 1] == '3' && (i == 0 || char.IsWhiteSpace(text[i - 1])))
                    {
                        continue;
                    }
                    if (i > 0 && char.IsWhiteSpace(text[i - 1]) && i + 1 < text.Length && char.IsWhiteSpace(text[i + 1]))
                    {
                        continue;
                    }
                    hasBackspace = true;
                    break;
                }
            }
            else if (text.IndexOf(">>", StringComparison.Ordinal) < 0)
            {
                for (int i = 1; i < text.Length - 1; i++)
                {
                    if (text[i] == '<' && text[i + 1] == '<' && IsBackspaceAnchorChar(text[i - 1]))
                    {
                        hasBackspace = true;
                        break;
                    }
                }
            }

            if (!hasBackspace && !hasPauses)
            {
                return false;
            }

            int limit = hasTrailingTilde ? (text.Length - 1) : text.Length;
            StringBuilder outSb = new StringBuilder(limit);
            int pos = 0;
            while (pos < limit)
            {
                char ch = text[pos];
                if (hasPauses && ch == '#' && pos + 1 < limit && text[pos + 1] >= '0' && text[pos + 1] <= '9' && !IsSixHexAfterHash(text, pos))
                {
                    pos += 2;
                    continue;
                }
                if (hasBackspace && ch == '<')
                {
                    if (pos + 1 < limit && text[pos + 1] == '3' && (pos == 0 || char.IsWhiteSpace(text[pos - 1])))
                    {
                        outSb.Append(ch);
                        pos++;
                        continue;
                    }
                    if (outSb.Length > 0)
                    {
                        if (EndsWithPlaceholderToken(outSb))
                        {
                            return false;
                        }
                        outSb.Length--;
                    }
                    pos++;
                    continue;
                }
                outSb.Append(ch);
                pos++;
            }

            resolved = outSb.ToString();
            if (string.IsNullOrEmpty(resolved.Trim()) || string.Equals(resolved, text, StringComparison.Ordinal))
            {
                resolved = null;
                return false;
            }
            return true;
        }

        internal static void AugmentBySourceAliases(Dictionary<string, string> bySource)
        {
            if (bySource == null || bySource.Count == 0)
            {
                return;
            }
            List<string> keys = new List<string>(bySource.Keys);
            for (int i = 0; i < keys.Count; i++)
            {
                string key = keys[i];
                if (string.IsNullOrEmpty(key))
                {
                    continue;
                }
                string val = bySource[key];
                string cleanVal = (val != null) ? val.Trim('~') : null;
                if (string.IsNullOrEmpty(cleanVal))
                {
                    continue;
                }

                if (key.Length >= 3 && key[key.Length - 1] == '~' && key[0] != '~')
                {
                    string cleanKey = key.TrimEnd('~');
                    if (cleanKey.Length >= 2 && !bySource.ContainsKey(cleanKey))
                    {
                        bySource[cleanKey] = cleanVal;
                    }
                }

                string resolvedKey;
                if (TryResolveTypingScriptKey(key, out resolvedKey) && !bySource.ContainsKey(resolvedKey))
                {
                    bySource[resolvedKey] = cleanVal;
                }
            }
        }

        public bool TryTranslateRuntimeText(string current, out string translated)
        {
            translated = null;
            if (!HasOverrides || string.IsNullOrEmpty(current))
            {
                return false;
            }
            if (ContainsArabicPresentationForms(current))
            {
                if (current.IndexOf('\n') < 0)
                {
                    return false;
                }
                return TryTranslateMultilineComposite(current, out translated);
            }

            if (TryTranslateCore(current, 0, out translated))
            {
                return true;
            }

            RecordUnmatchedText(current);
            return false;
        }

        private bool TryTranslateCore(string text, int depth, out string translated)
        {
            translated = null;
            if (string.IsNullOrEmpty(text) || ContainsArabicPresentationForms(text))
            {
                return false;
            }

            if (TryLookupDirectOrTemplate(text, out translated))
            {
                return true;
            }

            if (depth >= 2)
            {
                return false;
            }

            if (text.Length >= 3 && text[text.Length - 1] == '|')
            {
                string cursorInner = text.Substring(0, text.Length - 1);
                string cursorInnerTrans;
                if (TryTranslateCore(cursorInner, depth + 1, out cursorInnerTrans))
                {
                    translated = cursorInnerTrans + "|";
                    return true;
                }
            }

            string openTag, tagInner, closeTag;
            if (TryExtractOuterTagPair(text, out openTag, out tagInner, out closeTag))
            {
                string tagInnerTrans;
                if (TryTranslateCore(tagInner, depth + 1, out tagInnerTrans))
                {
                    translated = openTag + tagInnerTrans + closeTag;
                    return true;
                }
            }

            if (TryTranslateRichTextSegments(text, depth + 1, out translated))
            {
                return true;
            }

            if (TryTranslateNumberedPrefix(text, depth + 1, out translated))
            {
                return true;
            }

            if (TryTranslateSpeakerPrefix(text, depth + 1, out translated))
            {
                return true;
            }

            if (TryTranslateDecorativeWrapped(text, out translated))
            {
                return true;
            }

            if (TryTranslateTokenPrefixSuffix(text, out translated))
            {
                return true;
            }

            if (depth == 0 && text.IndexOf('\n') >= 0 && TryTranslateMultilineComposite(text, out translated))
            {
                return true;
            }

            return false;
        }

        private static bool IsHexDigitChar(char ch)
        {
            return (ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f') || (ch >= 'A' && ch <= 'F');
        }

        internal static bool TryExtractOuterTagPair(
            string current,
            out string openTag,
            out string inner,
            out string closeTag
        )
        {
            openTag = null;
            inner = null;
            closeTag = null;
            if (string.IsNullOrEmpty(current))
            {
                return false;
            }

            // 1. XML-like rich-text outer tag: <tag...>INNER</tag>
            if (current.Length >= 7 && current[0] == '<' && current[current.Length - 1] == '>')
            {
                int closeOpen = current.IndexOf('>', 1);
                if (closeOpen > 1 && closeOpen < current.Length - 4)
                {
                    int nameEnd = 1;
                    while (nameEnd < closeOpen)
                    {
                        char c = current[nameEnd];
                        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '.' || c == '-')
                        {
                            nameEnd++;
                        }
                        else
                        {
                            break;
                        }
                    }
                    if (nameEnd > 1 && (nameEnd == closeOpen || current[nameEnd] == '=' || current[nameEnd] == ' '))
                    {
                        string tagName = current.Substring(1, nameEnd - 1);
                        string expectedClose = "</" + tagName + ">";
                        if (current.EndsWith(expectedClose, StringComparison.OrdinalIgnoreCase))
                        {
                            int innerLen = current.Length - (closeOpen + 1) - expectedClose.Length;
                            if (innerLen > 0)
                            {
                                string candidateInner = current.Substring(closeOpen + 1, innerLen);
                                if (candidateInner.IndexOf(expectedClose, StringComparison.OrdinalIgnoreCase) < 0)
                                {
                                    openTag = current.Substring(0, closeOpen + 1);
                                    inner = candidateInner;
                                    closeTag = current.Substring(current.Length - expectedClose.Length);
                                    return true;
                                }
                            }
                        }
                    }
                }
            }

            // 2. NGUI color outer tag: [RRGGBB]INNER[-] or [RRGGBBAA]INNER[-]
            if (current.Length >= 12 && current[0] == '[' && current.EndsWith("[-]", StringComparison.Ordinal))
            {
                int hexClose = -1;
                if (current[7] == ']')
                {
                    hexClose = 7;
                }
                else if (current.Length >= 14 && current[9] == ']')
                {
                    hexClose = 9;
                }
                if (hexClose > 1)
                {
                    bool allHex = true;
                    for (int k = 1; k < hexClose; k++)
                    {
                        if (!IsHexDigitChar(current[k]))
                        {
                            allHex = false;
                            break;
                        }
                    }
                    if (allHex)
                    {
                        int innerLen = current.Length - (hexClose + 1) - 3;
                        if (innerLen > 0)
                        {
                            string candidateInner = current.Substring(hexClose + 1, innerLen);
                            if (candidateInner.IndexOf("[-]", StringComparison.Ordinal) < 0)
                            {
                                openTag = current.Substring(0, hexClose + 1);
                                inner = candidateInner;
                                closeTag = "[-]";
                                return true;
                            }
                        }
                    }
                }
            }

            return false;
        }

        private static bool IsDecorativeWrapperChar(char ch)
        {
            if (char.IsWhiteSpace(ch))
            {
                return true;
            }
            switch (ch)
            {
                case '\u25B8': // ▸
                case '\u25C2': // ◂
                case '\u25BA': // ►
                case '\u25C4': // ◄
                case '\u25B6': // ▶
                case '\u25C0': // ◀
                case '\u2022': // •
                case '\u00B7': // ·
                case '\u2605': // ★
                case '\u2606': // ☆
                case '*':
                case '>':
                case '<':
                case '[':
                case ']':
                case '\u2014': // —
                case '\u2013': // –
                case '-':
                    return true;
                default:
                    return false;
            }
        }

        private bool TryTranslateRichTextSegments(string text, int nextDepth, out string translated)
        {
            translated = null;
            bool hasXml = (text.IndexOf('<') >= 0 && text.IndexOf("</", StringComparison.Ordinal) >= 0);
            bool hasNgui = (text.IndexOf('[') >= 0 && text.IndexOf("[-]", StringComparison.Ordinal) >= 0);
            if (!hasXml && !hasNgui)
            {
                return false;
            }

            StringBuilder sb = new StringBuilder(text.Length + 32);
            bool anyChanged = false;
            int pos = 0;
            int len = text.Length;

            while (pos < len)
            {
                char ch = text[pos];
                if (hasNgui && ch == '[' && pos + 10 < len)
                {
                    int hexClose = -1;
                    if (pos + 7 < len && text[pos + 7] == ']')
                    {
                        hexClose = pos + 7;
                    }
                    else if (pos + 9 < len && text[pos + 9] == ']')
                    {
                        hexClose = pos + 9;
                    }
                    if (hexClose > pos + 1)
                    {
                        bool allHex = true;
                        for (int k = pos + 1; k < hexClose; k++)
                        {
                            if (!IsHexDigitChar(text[k]))
                            {
                                allHex = false;
                                break;
                            }
                        }
                        if (allHex)
                        {
                            int closeEnd = text.IndexOf("[-]", hexClose + 1, StringComparison.Ordinal);
                            if (closeEnd >= hexClose + 1)
                            {
                                string seg = text.Substring(hexClose + 1, closeEnd - (hexClose + 1));
                                string segTrans;
                                if (seg.Length > 0 && !ContainsArabicPresentationForms(seg) && TryTranslateCore(seg, nextDepth, out segTrans))
                                {
                                    sb.Append(text, pos, hexClose + 1 - pos);
                                    sb.Append(segTrans);
                                    sb.Append("[-]");
                                    anyChanged = true;
                                }
                                else
                                {
                                    sb.Append(text, pos, closeEnd + 3 - pos);
                                }
                                pos = closeEnd + 3;
                                continue;
                            }
                        }
                    }
                }

                if (hasXml && ch == '<' && pos + 5 < len && text[pos + 1] != '/')
                {
                    int closeOpen = text.IndexOf('>', pos + 1);
                    if (closeOpen > pos + 1 && text[closeOpen - 1] != '/')
                    {
                        int nameEnd = pos + 1;
                        while (nameEnd < closeOpen)
                        {
                            char nc = text[nameEnd];
                            if ((nc >= 'a' && nc <= 'z') || (nc >= 'A' && nc <= 'Z') || (nc >= '0' && nc <= '9') || nc == '_' || nc == '.' || nc == '-')
                            {
                                nameEnd++;
                            }
                            else
                            {
                                break;
                            }
                        }
                        if (nameEnd > pos + 1 && (nameEnd == closeOpen || text[nameEnd] == '=' || text[nameEnd] == ' '))
                        {
                            string tagName = text.Substring(pos + 1, nameEnd - (pos + 1));
                            string expectedClose = "</" + tagName + ">";
                            int closePos = text.IndexOf(expectedClose, closeOpen + 1, StringComparison.OrdinalIgnoreCase);
                            if (closePos >= closeOpen + 1)
                            {
                                string seg = text.Substring(closeOpen + 1, closePos - (closeOpen + 1));
                                string segTrans;
                                if (seg.Length > 0 && !ContainsArabicPresentationForms(seg) && TryTranslateCore(seg, nextDepth, out segTrans))
                                {
                                    sb.Append(text, pos, closeOpen + 1 - pos);
                                    sb.Append(segTrans);
                                    sb.Append(text, closePos, expectedClose.Length);
                                    anyChanged = true;
                                }
                                else
                                {
                                    sb.Append(text, pos, closePos + expectedClose.Length - pos);
                                }
                                pos = closePos + expectedClose.Length;
                                continue;
                            }
                        }
                    }
                }

                sb.Append(ch);
                pos++;
            }

            if (anyChanged)
            {
                translated = sb.ToString();
                return true;
            }
            return false;
        }

        private bool TryTranslateNumberedPrefix(string text, int nextDepth, out string translated)
        {
            translated = null;
            if (text.Length < 5 || text[0] < '0' || text[0] > '9')
            {
                return false;
            }
            int idx = 1;
            if (idx < text.Length && text[idx] >= '0' && text[idx] <= '9')
            {
                idx++;
            }
            if (idx >= text.Length || (text[idx] != '.' && text[idx] != ')'))
            {
                return false;
            }
            idx++;
            int spaceStart = idx;
            while (idx < text.Length && text[idx] == ' ')
            {
                idx++;
            }
            if (idx == spaceStart || text.Length - idx < 2)
            {
                return false;
            }
            string prefix = text.Substring(0, idx);
            string body = text.Substring(idx);
            string bodyTrans;
            if (TryTranslateCore(body, nextDepth, out bodyTrans))
            {
                translated = prefix + bodyTrans;
                return true;
            }
            return false;
        }

        private bool TryTranslateSpeakerPrefix(string text, int nextDepth, out string translated)
        {
            translated = null;
            int colonIdx = text.IndexOf(": ", StringComparison.Ordinal);
            if (colonIdx < 1 || colonIdx > 28 || text.Length - (colonIdx + 2) < 2)
            {
                return false;
            }
            for (int i = 0; i < colonIdx; i++)
            {
                char c = text[i];
                if (char.IsWhiteSpace(c) || c == '<' || c == '>' || c == '[' || c == ']')
                {
                    return false;
                }
            }
            string body = text.Substring(colonIdx + 2);
            string bodyTrans;
            if (TryTranslateCore(body, nextDepth, out bodyTrans))
            {
                translated = text.Substring(0, colonIdx + 2) + bodyTrans;
                return true;
            }
            return false;
        }

        private bool TryTranslateTokenPrefixSuffix(string text, out string translated)
        {
            translated = null;
            if (BySource == null)
            {
                return false;
            }
            int spIdx = text.IndexOf(' ');
            if (spIdx < 1 || spIdx > 28)
            {
                return false;
            }
            for (int i = 0; i < spIdx; i++)
            {
                char c = text[i];
                if (c == '<' || c == '>' || c == '[' || c == ']' || c == '\r' || c == '\n')
                {
                    return false;
                }
            }
            string rest = text.Substring(spIdx + 1);
            string suffixTrans;
            if (rest.Length >= 3 && BySource.TryGetValue(" " + rest, out suffixTrans))
            {
                if (!string.IsNullOrEmpty(suffixTrans))
                {
                    translated = text.Substring(0, spIdx) + " " + suffixTrans.Trim();
                    return true;
                }
            }
            if (rest.Length >= 8 && rest.IndexOf(' ') > 0 && BySource.TryGetValue(rest, out suffixTrans))
            {
                if (!string.IsNullOrEmpty(suffixTrans))
                {
                    translated = text.Substring(0, spIdx) + " " + suffixTrans.Trim();
                    return true;
                }
            }
            return false;
        }

        private bool TryTranslateMultilineComposite(string text, out string translated)
        {
            translated = null;
            if (string.IsNullOrEmpty(text) || text.IndexOf('\n') < 0)
            {
                return false;
            }

            StringBuilder sb = new StringBuilder(text.Length + 32);
            bool anyChanged = false;
            int start = 0;
            int len = text.Length;
            while (start <= len)
            {
                int nl = (start < len) ? text.IndexOf('\n', start) : -1;
                string line;
                string sep;
                if (nl < 0)
                {
                    line = (start < len) ? text.Substring(start) : "";
                    sep = "";
                    start = len + 1;
                }
                else
                {
                    bool hasCr = (nl > start && text[nl - 1] == '\r');
                    int lineLen = hasCr ? (nl - 1 - start) : (nl - start);
                    line = text.Substring(start, lineLen);
                    sep = hasCr ? "\r\n" : "\n";
                    start = nl + 1;
                }

                if (line.Length > 0 && !ContainsArabicPresentationForms(line))
                {
                    string lineTrans;
                    if (TryTranslateCore(line, 1, out lineTrans))
                    {
                        sb.Append(lineTrans);
                        anyChanged = true;
                    }
                    else
                    {
                        sb.Append(line);
                    }
                }
                else
                {
                    sb.Append(line);
                }
                if (sep.Length > 0)
                {
                    sb.Append(sep);
                }
            }

            if (anyChanged)
            {
                translated = sb.ToString();
                return true;
            }
            return false;
        }

        private bool TryTranslateDecorativeWrapped(string current, out string translated)
        {
            translated = null;
            if (string.IsNullOrEmpty(current) || (BySource == null && Templates == null))
            {
                return false;
            }

            int start = 0;
            int end = current.Length - 1;
            while (start <= end && IsDecorativeWrapperChar(current[start]))
            {
                start++;
            }
            while (end >= start && IsDecorativeWrapperChar(current[end]))
            {
                end--;
            }
            int innerLen = end - start + 1;
            if (innerLen < 2 || (start == 0 && end == current.Length - 1))
            {
                return false;
            }
            string inner = current.Substring(start, innerLen);
            string innerTrans;
            if (TryLookupDirectOrTemplate(inner, out innerTrans))
            {
                string lead = current.Substring(0, start);
                string trail = current.Substring(end + 1);
                translated = lead + innerTrans + trail;
                return true;
            }
            return false;
        }
    }

    internal static class RtlLineWrapper
    {
        private enum TokenKind
        {
            Neutral = 0,
            Rtl = 1,
            Ltr = 2
        }

        private struct RtlToken
        {
            public string Text;
            public TokenKind Kind;

            public RtlToken(string text, TokenKind kind)
            {
                Text = text;
                Kind = kind;
            }
        }

        private struct InlineTag
        {
            public string Open;
            public string Close;
            public int Kind; // 0 = XML/TMP, 1 = NGUI color
            public string Name;

            public InlineTag(string open, string close, int kind, string name)
            {
                Open = open;
                Close = close;
                Kind = kind;
                Name = name;
            }
        }

        private sealed class WrapCacheEntry
        {
            public string Unwrapped;
            public string Wrapped;
            public int WidthBucket;
        }

        private static readonly object _cacheLock = new object();
        private static readonly Dictionary<long, WrapCacheEntry> _cache = new Dictionary<long, WrapCacheEntry>();

        public static bool WrapCached(
            long cacheKey,
            string curText,
            float maxWidth,
            Func<string, float> measureWidth,
            out string wrapped
        )
        {
            wrapped = curText;
            if (string.IsNullOrEmpty(curText) || maxWidth <= 4f || measureWidth == null)
            {
                return false;
            }
            if (!OverrideTranslationStore.ContainsArabicPresentationForms(curText))
            {
                return false;
            }

            int widthBucket = (int)Math.Round(maxWidth / 2f);
            string sourceText = curText;
            lock (_cacheLock)
            {
                WrapCacheEntry entry;
                if (_cache.TryGetValue(cacheKey, out entry))
                {
                    if (string.Equals(curText, entry.Wrapped, StringComparison.Ordinal))
                    {
                        if (entry.WidthBucket == widthBucket)
                        {
                            return false;
                        }
                        sourceText = entry.Unwrapped;
                    }
                }
            }

            string result = WrapText(sourceText, maxWidth, measureWidth);
            lock (_cacheLock)
            {
                if (_cache.Count >= 512)
                {
                    _cache.Clear();
                }
                WrapCacheEntry newEntry = new WrapCacheEntry();
                newEntry.Unwrapped = sourceText;
                newEntry.Wrapped = result;
                newEntry.WidthBucket = widthBucket;
                _cache[cacheKey] = newEntry;
            }

            if (!string.Equals(result, curText, StringComparison.Ordinal))
            {
                wrapped = result;
                return true;
            }
            return false;
        }

        private static bool TryFindNextLineOrPageBreak(string text, int start, out int breakIdx, out int breakLen)
        {
            breakIdx = -1;
            breakLen = 0;
            if (string.IsNullOrEmpty(text) || start >= text.Length)
            {
                return false;
            }
            int len = text.Length;
            for (int i = start; i < len; i++)
            {
                char c = text[i];
                if (c == '\r')
                {
                    breakIdx = i;
                    breakLen = (i + 1 < len && text[i + 1] == '\n') ? 2 : 1;
                    return true;
                }
                if (c == '\n')
                {
                    breakIdx = i;
                    breakLen = 1;
                    return true;
                }
                if (c == '<')
                {
                    int p = i + 1;
                    while (p < len && text[p] == ' ')
                    {
                        p++;
                    }
                    int nameStart = p;
                    while (p < len)
                    {
                        char nc = text[p];
                        if ((nc >= 'a' && nc <= 'z') || (nc >= 'A' && nc <= 'Z'))
                        {
                            p++;
                        }
                        else
                        {
                            break;
                        }
                    }
                    int nameLen = p - nameStart;
                    bool isBreakName =
                        (nameLen == 2 && string.Compare(text, nameStart, "br", 0, 2, StringComparison.OrdinalIgnoreCase) == 0) ||
                        (nameLen == 4 && string.Compare(text, nameStart, "page", 0, 4, StringComparison.OrdinalIgnoreCase) == 0) ||
                        (nameLen == 5 && string.Compare(text, nameStart, "hpage", 0, 5, StringComparison.OrdinalIgnoreCase) == 0);
                    if (isBreakName)
                    {
                        int q = p;
                        while (q < len && text[q] == ' ')
                        {
                            q++;
                        }
                        if (q < len && text[q] == '/')
                        {
                            q++;
                            while (q < len && text[q] == ' ')
                            {
                                q++;
                            }
                        }
                        if (q < len && text[q] == '>')
                        {
                            breakIdx = i;
                            breakLen = q - i + 1;
                            return true;
                        }
                    }
                }
            }
            return false;
        }

        public static string WrapText(string text, float maxWidth, Func<string, float> measureWidth)
        {
            if (string.IsNullOrEmpty(text) || maxWidth <= 4f || measureWidth == null)
            {
                return text;
            }
            if (!OverrideTranslationStore.ContainsArabicPresentationForms(text))
            {
                return text;
            }

            int firstBreakIdx;
            int firstBreakLen;
            if (!TryFindNextLineOrPageBreak(text, 0, out firstBreakIdx, out firstBreakLen))
            {
                return WrapParagraph(text, maxWidth, measureWidth);
            }

            StringBuilder sb = new StringBuilder(text.Length + 32);
            int start = 0;
            int len = text.Length;
            while (start <= len)
            {
                int brIdx;
                int brLen;
                if (start == 0)
                {
                    brIdx = firstBreakIdx;
                    brLen = firstBreakLen;
                }
                else if (!TryFindNextLineOrPageBreak(text, start, out brIdx, out brLen))
                {
                    brIdx = -1;
                    brLen = 0;
                }
                string para;
                string sep;
                if (brIdx < 0)
                {
                    para = (start < len) ? text.Substring(start) : string.Empty;
                    sep = string.Empty;
                    start = len + 1;
                }
                else
                {
                    para = text.Substring(start, brIdx - start);
                    sep = text.Substring(brIdx, brLen);
                    start = brIdx + brLen;
                }

                if (para.Length > 0 && OverrideTranslationStore.ContainsArabicPresentationForms(para))
                {
                    sb.Append(WrapParagraph(para, maxWidth, measureWidth));
                }
                else
                {
                    sb.Append(para);
                }
                if (sep.Length > 0)
                {
                    sb.Append(sep);
                }
            }
            return sb.ToString();
        }

        private static string WrapParagraph(string para, float maxWidth, Func<string, float> measureWidth)
        {
            if (string.IsNullOrEmpty(para) || !OverrideTranslationStore.ContainsArabicPresentationForms(para))
            {
                return para;
            }
            if (measureWidth(para) <= maxWidth)
            {
                return para;
            }

            string leadingLtrPrefix;
            string body;
            PeelLeadingLtrPrefix(para, out leadingLtrPrefix, out body);

            string bodyOpenTag;
            string bodyInner;
            string bodyCloseTag;
            if (!OverrideTranslationStore.TryExtractOuterTagPair(body, out bodyOpenTag, out bodyInner, out bodyCloseTag))
            {
                bodyOpenTag = string.Empty;
                bodyInner = body;
                bodyCloseTag = string.Empty;
            }

            List<RtlToken> visualTokens = TokenizeRtlLine(bodyInner);
            if (visualTokens.Count <= 1)
            {
                return para;
            }

            List<RtlToken> logicalTokens = FlipRunOrder(visualTokens);
            List<string> lines = new List<string>();
            List<RtlToken> curLine = new List<RtlToken>();
            bool isFirstLine = true;

            for (int i = 0; i < logicalTokens.Count; i++)
            {
                RtlToken tok = logicalTokens[i];
                if (curLine.Count == 0)
                {
                    curLine.Add(tok);
                    if (isFirstLine && !string.IsNullOrEmpty(leadingLtrPrefix))
                    {
                        string withPrefix = BuildVisualLine(leadingLtrPrefix, bodyOpenTag, curLine, bodyCloseTag);
                        if (measureWidth(withPrefix) > maxWidth)
                        {
                            string withoutPrefix = bodyOpenTag + tok.Text + bodyCloseTag;
                            if (measureWidth(withoutPrefix) <= maxWidth)
                            {
                                lines.Add(leadingLtrPrefix.TrimEnd());
                                isFirstLine = false;
                            }
                        }
                    }
                    continue;
                }

                curLine.Add(tok);
                string prefix = isFirstLine ? leadingLtrPrefix : string.Empty;
                string cand = BuildVisualLine(prefix, bodyOpenTag, curLine, bodyCloseTag);
                if (measureWidth(cand) <= maxWidth)
                {
                    continue;
                }

                curLine.RemoveAt(curLine.Count - 1);
                lines.Add(BuildVisualLine(prefix, bodyOpenTag, curLine, bodyCloseTag));
                isFirstLine = false;

                curLine.Clear();
                curLine.Add(tok);
            }

            if (curLine.Count > 0)
            {
                string prefix = isFirstLine ? leadingLtrPrefix : string.Empty;
                lines.Add(BuildVisualLine(prefix, bodyOpenTag, curLine, bodyCloseTag));
            }

            return string.Join("\n", lines.ToArray());
        }

        private static string BuildVisualLine(
            string prefix,
            string bodyOpenTag,
            List<RtlToken> logicalLineTokens,
            string bodyCloseTag
        )
        {
            List<RtlToken> visual = FlipRunOrder(logicalLineTokens);
            StringBuilder sb = new StringBuilder();
            if (!string.IsNullOrEmpty(prefix))
            {
                sb.Append(prefix);
            }
            if (!string.IsNullOrEmpty(bodyOpenTag))
            {
                sb.Append(bodyOpenTag);
            }
            for (int i = 0; i < visual.Count; i++)
            {
                if (i > 0)
                {
                    sb.Append(' ');
                }
                sb.Append(visual[i].Text);
            }
            if (!string.IsNullOrEmpty(bodyCloseTag))
            {
                sb.Append(bodyCloseTag);
            }
            return sb.ToString();
        }

        private static bool IsHexDigit(char ch)
        {
            return (ch >= '0' && ch <= '9') || (ch >= 'a' && ch <= 'f') || (ch >= 'A' && ch <= 'F');
        }

        private static int TryParseNguiHexTagEnd(string text, int startIdx)
        {
            if (startIdx < 0 || startIdx >= text.Length || text[startIdx] != '[')
            {
                return -1;
            }
            int hexClose = -1;
            if (startIdx + 7 < text.Length && text[startIdx + 7] == ']')
            {
                hexClose = startIdx + 7;
            }
            else if (startIdx + 9 < text.Length && text[startIdx + 9] == ']')
            {
                hexClose = startIdx + 9;
            }
            if (hexClose <= startIdx + 1)
            {
                return -1;
            }
            for (int k = startIdx + 1; k < hexClose; k++)
            {
                if (!IsHexDigit(text[k]))
                {
                    return -1;
                }
            }
            return hexClose;
        }

        private static void PeelLeadingLtrPrefix(string para, out string prefix, out string body)
        {
            prefix = string.Empty;
            body = para;
            if (string.IsNullOrEmpty(para))
            {
                return;
            }

            // 1. NGUI tag prefix + space: [RRGGBB]actor:[-] ...
            int nguiEnd = TryParseNguiHexTagEnd(para, 0);
            if (nguiEnd > 0)
            {
                int closeIdx = para.IndexOf("[-] ", nguiEnd + 1, StringComparison.Ordinal);
                if (closeIdx > nguiEnd)
                {
                    string inner = para.Substring(nguiEnd + 1, closeIdx - (nguiEnd + 1));
                    int splitPos = closeIdx + 4;
                    if (inner.IndexOf("[-]", StringComparison.Ordinal) < 0 &&
                        !OverrideTranslationStore.ContainsArabicPresentationForms(inner) &&
                        splitPos < para.Length)
                    {
                        string rest = para.Substring(splitPos);
                        if (OverrideTranslationStore.ContainsArabicPresentationForms(rest))
                        {
                            prefix = para.Substring(0, splitPos);
                            body = rest;
                            return;
                        }
                    }
                }
            }

            // 2. XML/TMP tag prefix + space: <tag...>actor:</tag> ...
            if (para.Length >= 8 && para[0] == '<' && para[1] != '/')
            {
                int closeOpen = para.IndexOf('>', 1);
                if (closeOpen > 1 && closeOpen + 4 < para.Length)
                {
                    int nameEnd = 1;
                    while (nameEnd < closeOpen)
                    {
                        char c = para[nameEnd];
                        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '.' || c == '-')
                        {
                            nameEnd++;
                        }
                        else
                        {
                            break;
                        }
                    }
                    if (nameEnd > 1 && (nameEnd == closeOpen || para[nameEnd] == '=' || para[nameEnd] == ' '))
                    {
                        string tagName = para.Substring(1, nameEnd - 1);
                        string closeTok = "</" + tagName + "> ";
                        int closeIdx = para.IndexOf(closeTok, closeOpen + 1, StringComparison.OrdinalIgnoreCase);
                        if (closeIdx > closeOpen)
                        {
                            string inner = para.Substring(closeOpen + 1, closeIdx - (closeOpen + 1));
                            int splitPos = closeIdx + closeTok.Length;
                            if (!OverrideTranslationStore.ContainsArabicPresentationForms(inner) && splitPos < para.Length)
                            {
                                string rest = para.Substring(splitPos);
                                if (OverrideTranslationStore.ContainsArabicPresentationForms(rest))
                                {
                                    prefix = para.Substring(0, splitPos);
                                    body = rest;
                                    return;
                                }
                            }
                        }
                    }
                }
            }

            // 3. Numbered prefix: 1. / 2)
            if (para.Length >= 4 && para[0] >= '0' && para[0] <= '9')
            {
                int idx = 1;
                if (idx < para.Length && para[idx] >= '0' && para[idx] <= '9')
                {
                    idx++;
                }
                if (idx < para.Length && (para[idx] == '.' || para[idx] == ')'))
                {
                    idx++;
                    int spStart = idx;
                    while (idx < para.Length && para[idx] == ' ')
                    {
                        idx++;
                    }
                    if (idx > spStart && idx < para.Length)
                    {
                        string rest = para.Substring(idx);
                        if (OverrideTranslationStore.ContainsArabicPresentationForms(rest))
                        {
                            prefix = para.Substring(0, idx);
                            body = rest;
                            return;
                        }
                    }
                }
            }

            // 4. Plain speaker prefix: Speaker: ...
            int colonIdx = para.IndexOf(": ", StringComparison.Ordinal);
            if (colonIdx >= 1 && colonIdx <= 28)
            {
                bool validSpeaker = true;
                for (int i = 0; i < colonIdx; i++)
                {
                    char c = para[i];
                    if (char.IsWhiteSpace(c) || c == '<' || c == '>' || c == '[' || c == ']')
                    {
                        validSpeaker = false;
                        break;
                    }
                }
                if (validSpeaker)
                {
                    int splitPos = colonIdx + 2;
                    while (splitPos < para.Length && para[splitPos] == ' ')
                    {
                        splitPos++;
                    }
                    if (splitPos < para.Length)
                    {
                        string spk = para.Substring(0, colonIdx);
                        string rest = para.Substring(splitPos);
                        if (!OverrideTranslationStore.ContainsArabicPresentationForms(spk) &&
                            OverrideTranslationStore.ContainsArabicPresentationForms(rest))
                        {
                            prefix = para.Substring(0, splitPos);
                            body = rest;
                        }
                    }
                }
            }
        }

        private static List<RtlToken> TokenizeRtlLine(string line)
        {
            List<RtlToken> result = new List<RtlToken>();
            if (string.IsNullOrEmpty(line))
            {
                return result;
            }

            List<InlineTag> openTags = new List<InlineTag>();
            StringBuilder tok = new StringBuilder();
            bool tokHasVisible = false;
            int pos = 0;
            int len = line.Length;

            while (pos < len)
            {
                char ch = line[pos];

                if (ch == ' ' || ch == '\t')
                {
                    if (tokHasVisible)
                    {
                        for (int k = openTags.Count - 1; k >= 0; k--)
                        {
                            tok.Append(openTags[k].Close);
                        }
                        string tokStr = tok.ToString();
                        result.Add(new RtlToken(tokStr, ClassifyToken(tokStr)));
                    }
                    tok.Length = 0;
                    tokHasVisible = false;
                    pos++;
                    continue;
                }

                // NGUI [-] close tag
                if (ch == '[' && pos + 2 < len && line[pos + 1] == '-' && line[pos + 2] == ']')
                {
                    for (int k = openTags.Count - 1; k >= 0; k--)
                    {
                        if (openTags[k].Kind == 1)
                        {
                            openTags.RemoveAt(k);
                            break;
                        }
                    }
                    if (tokHasVisible)
                    {
                        tok.Append("[-]");
                    }
                    pos += 3;
                    continue;
                }

                // NGUI [RRGGBB] or [RRGGBBAA] open tag
                if (ch == '[')
                {
                    int hexEnd = TryParseNguiHexTagEnd(line, pos);
                    if (hexEnd > pos)
                    {
                        if (tok.Length == 0 && openTags.Count > 0)
                        {
                            for (int k = 0; k < openTags.Count; k++)
                            {
                                tok.Append(openTags[k].Open);
                            }
                        }
                        string nguiOpen = line.Substring(pos, hexEnd - pos + 1);
                        openTags.Add(new InlineTag(nguiOpen, "[-]", 1, string.Empty));
                        tok.Append(nguiOpen);
                        pos = hexEnd + 1;
                        continue;
                    }
                }

                // XML/TMP tag
                if (ch == '<' && pos + 2 < len)
                {
                    char next = line[pos + 1];
                    bool looksTag = (next == '/') || (next >= 'A' && next <= 'Z') || (next >= 'a' && next <= 'z');
                    if (looksTag)
                    {
                        int closeIdx = line.IndexOf('>', pos + 2);
                        if (closeIdx > pos + 1)
                        {
                            int anotherOpen = line.IndexOf('<', pos + 1);
                            if (anotherOpen < 0 || anotherOpen > closeIdx)
                            {
                                string tagFull = line.Substring(pos, closeIdx - pos + 1);
                                if (next == '/')
                                {
                                    string closeName = line.Substring(pos + 2, closeIdx - (pos + 2)).Trim();
                                    for (int k = openTags.Count - 1; k >= 0; k--)
                                    {
                                        if (openTags[k].Kind == 0 && string.Equals(openTags[k].Name, closeName, StringComparison.OrdinalIgnoreCase))
                                        {
                                            openTags.RemoveAt(k);
                                            break;
                                        }
                                    }
                                    if (tokHasVisible)
                                    {
                                        tok.Append(tagFull);
                                    }
                                    pos = closeIdx + 1;
                                    continue;
                                }
                                else
                                {
                                    int nameEnd = pos + 1;
                                    while (nameEnd < closeIdx)
                                    {
                                        char nc = line[nameEnd];
                                        if ((nc >= 'a' && nc <= 'z') || (nc >= 'A' && nc <= 'Z') || (nc >= '0' && nc <= '9') || nc == '_' || nc == '.' || nc == '-')
                                        {
                                            nameEnd++;
                                        }
                                        else
                                        {
                                            break;
                                        }
                                    }
                                    string tagName = line.Substring(pos + 1, nameEnd - (pos + 1));
                                    bool isSelfClosing = (line[closeIdx - 1] == '/') ||
                                                         string.Equals(tagName, "br", StringComparison.OrdinalIgnoreCase) ||
                                                         string.Equals(tagName, "page", StringComparison.OrdinalIgnoreCase) ||
                                                         string.Equals(tagName, "hpage", StringComparison.OrdinalIgnoreCase) ||
                                                         string.Equals(tagName, "sprite", StringComparison.OrdinalIgnoreCase);
                                    if (tok.Length == 0 && openTags.Count > 0)
                                    {
                                        for (int k = 0; k < openTags.Count; k++)
                                        {
                                            tok.Append(openTags[k].Open);
                                        }
                                    }
                                    if (isSelfClosing)
                                    {
                                        tok.Append(tagFull);
                                        tokHasVisible = true;
                                    }
                                    else
                                    {
                                        openTags.Add(new InlineTag(tagFull, "</" + tagName + ">", 0, tagName));
                                        tok.Append(tagFull);
                                    }
                                    pos = closeIdx + 1;
                                    continue;
                                }
                            }
                        }
                    }
                }

                if (tok.Length == 0 && openTags.Count > 0)
                {
                    for (int k = 0; k < openTags.Count; k++)
                    {
                        tok.Append(openTags[k].Open);
                    }
                }
                tok.Append(ch);
                tokHasVisible = true;
                pos++;
            }

            if (tokHasVisible)
            {
                for (int k = openTags.Count - 1; k >= 0; k--)
                {
                    tok.Append(openTags[k].Close);
                }
                string lastStr = tok.ToString();
                result.Add(new RtlToken(lastStr, ClassifyToken(lastStr)));
            }

            return result;
        }

        private static TokenKind ClassifyToken(string token)
        {
            if (string.IsNullOrEmpty(token))
            {
                return TokenKind.Neutral;
            }
            bool hasLtr = false;
            int pos = 0;
            int len = token.Length;
            while (pos < len)
            {
                char ch = token[pos];
                if (ch == '[' && pos + 2 < len && token[pos + 1] == '-' && token[pos + 2] == ']')
                {
                    pos += 3;
                    continue;
                }
                if (ch == '[')
                {
                    int hexEnd = TryParseNguiHexTagEnd(token, pos);
                    if (hexEnd > pos)
                    {
                        pos = hexEnd + 1;
                        continue;
                    }
                }
                if (ch == '<' && pos + 2 < len)
                {
                    char next = token[pos + 1];
                    if (next == '/' || (next >= 'A' && next <= 'Z') || (next >= 'a' && next <= 'z'))
                    {
                        int closeIdx = token.IndexOf('>', pos + 2);
                        if (closeIdx > pos + 1)
                        {
                            int anotherOpen = token.IndexOf('<', pos + 1);
                            if (anotherOpen < 0 || anotherOpen > closeIdx)
                            {
                                pos = closeIdx + 1;
                                continue;
                            }
                        }
                    }
                }
                if ((ch >= '\uFE70' && ch <= '\uFEFF') || (ch >= '\u0600' && ch <= '\u06FF'))
                {
                    return TokenKind.Rtl;
                }
                if ((ch >= 'A' && ch <= 'Z') || (ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9'))
                {
                    hasLtr = true;
                }
                pos++;
            }
            return hasLtr ? TokenKind.Ltr : TokenKind.Neutral;
        }

        private static bool NextLtrBeforeRtl(List<RtlToken> tokens, int startIdx)
        {
            for (int i = startIdx; i < tokens.Count; i++)
            {
                if (tokens[i].Kind == TokenKind.Ltr)
                {
                    return true;
                }
                if (tokens[i].Kind == TokenKind.Rtl)
                {
                    return false;
                }
            }
            return false;
        }

        private static List<RtlToken> FlipRunOrder(List<RtlToken> tokens)
        {
            List<List<RtlToken>> runs = new List<List<RtlToken>>();
            int i = 0;
            while (i < tokens.Count)
            {
                if (tokens[i].Kind == TokenKind.Ltr)
                {
                    List<RtlToken> run = new List<RtlToken>();
                    run.Add(tokens[i]);
                    while (i + 1 < tokens.Count)
                    {
                        if (tokens[i + 1].Kind == TokenKind.Ltr)
                        {
                            run.Add(tokens[++i]);
                        }
                        else if (tokens[i + 1].Kind == TokenKind.Neutral && NextLtrBeforeRtl(tokens, i + 2))
                        {
                            run.Add(tokens[++i]);
                        }
                        else
                        {
                            break;
                        }
                    }
                    runs.Add(run);
                    i++;
                }
                else
                {
                    List<RtlToken> single = new List<RtlToken>(1);
                    single.Add(tokens[i]);
                    runs.Add(single);
                    i++;
                }
            }

            List<RtlToken> flipped = new List<RtlToken>(tokens.Count);
            for (int r = runs.Count - 1; r >= 0; r--)
            {
                List<RtlToken> run = runs[r];
                for (int j = 0; j < run.Count; j++)
                {
                    flipped.Add(run[j]);
                }
            }
            return flipped;
        }
    }

    internal static class RuntimeOverrideReflection
    {
        private static bool _layoutReflectInit;
        private static Type _csfType;
        private static Type _leType;
        private static Type _lgType;
        private static Type _canvasType;
        private static Type _scrollRectType;
        private static Type _maskType;
        private static Type _rectMask2DType;
        private static MethodInfo _compGetComponentMethod;
        private static MethodInfo _compGetComponentsMethod;

        private static void EnsureLayoutReflectInit(object sampleTransform)
        {
            if (!_layoutReflectInit)
            {
                _layoutReflectInit = true;
                _csfType = FindTypeInLoadedAssemblies("UnityEngine.UI.ContentSizeFitter");
                _leType = FindTypeInLoadedAssemblies("UnityEngine.UI.LayoutElement");
                _lgType = FindTypeInLoadedAssemblies("UnityEngine.UI.LayoutGroup");
                _canvasType = FindTypeInLoadedAssemblies("UnityEngine.Canvas");
                _scrollRectType = FindTypeInLoadedAssemblies("UnityEngine.UI.ScrollRect");
                _maskType = FindTypeInLoadedAssemblies("UnityEngine.UI.Mask");
                _rectMask2DType = FindTypeInLoadedAssemblies("UnityEngine.UI.RectMask2D");
                Type compType = FindTypeInLoadedAssemblies("UnityEngine.Component");
                if (compType != null)
                {
                    _compGetComponentMethod = compType.GetMethod("GetComponent", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(Type) }, null);
                    _compGetComponentsMethod = compType.GetMethod("GetComponents", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(Type) }, null);
                }
            }
            if ((_compGetComponentMethod == null || _compGetComponentsMethod == null) && sampleTransform != null)
            {
                Type st = sampleTransform.GetType();
                if (_compGetComponentMethod == null)
                {
                    _compGetComponentMethod = st.GetMethod("GetComponent", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(Type) }, null);
                }
                if (_compGetComponentsMethod == null)
                {
                    _compGetComponentsMethod = st.GetMethod("GetComponents", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(Type) }, null);
                }
            }
        }

        private static bool IsUnityAlive(object obj)
        {
            if (obj == null)
            {
                return false;
            }
            try
            {
                return !obj.Equals(null);
            }
            catch
            {
                return false;
            }
        }

        private static bool IsUnityBehaviourEnabled(object behObj)
        {
            if (!IsUnityAlive(behObj))
            {
                return false;
            }
            try
            {
                object en = GetMemberValue(behObj, "enabled");
                if (en is bool)
                {
                    return (bool)en;
                }
            }
            catch
            {
            }
            return true;
        }

        private static object InvokeGetComponent(object node, Type targetType)
        {
            if (!IsUnityAlive(node) || targetType == null)
            {
                return null;
            }
            try
            {
                MethodInfo m = _compGetComponentMethod;
                if (m == null || (m.DeclaringType != null && !m.DeclaringType.IsInstanceOfType(node)))
                {
                    m = node.GetType().GetMethod("GetComponent", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(Type) }, null);
                }
                if (m == null)
                {
                    return null;
                }
                object res = m.Invoke(node, new object[] { targetType });
                return IsUnityAlive(res) ? res : null;
            }
            catch
            {
                return null;
            }
        }

        private static object[] InvokeGetComponents(object node, Type targetType)
        {
            if (!IsUnityAlive(node) || targetType == null)
            {
                return null;
            }
            try
            {
                MethodInfo m = _compGetComponentsMethod;
                if (m == null || (m.DeclaringType != null && !m.DeclaringType.IsInstanceOfType(node)))
                {
                    m = node.GetType().GetMethod("GetComponents", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(Type) }, null);
                }
                if (m != null)
                {
                    Array arr = m.Invoke(node, new object[] { targetType }) as Array;
                    if (arr != null)
                    {
                        object[] list = new object[arr.Length];
                        for (int i = 0; i < arr.Length; i++)
                        {
                            list[i] = arr.GetValue(i);
                        }
                        return list;
                    }
                }
                object single = InvokeGetComponent(node, targetType);
                if (single != null)
                {
                    return new object[] { single };
                }
            }
            catch
            {
            }
            return null;
        }

        private static bool TryReadMaxWidthMember(object obj, out float maxW)
        {
            maxW = -1f;
            if (!IsUnityAlive(obj))
            {
                return false;
            }
            string[] names = new string[] { "maxWidth", "MaxWidth", "m_MaxWidth" };
            for (int i = 0; i < names.Length; i++)
            {
                object val = GetMemberValue(obj, names[i]);
                if (val is float)
                {
                    float fv = (float)val;
                    if (fv > 4f && fv < 100000f)
                    {
                        maxW = fv;
                        return true;
                    }
                }
            }
            return false;
        }

        private static bool IsHorizontallyStretched(object transformObj)
        {
            if (!IsUnityAlive(transformObj))
            {
                return false;
            }
            try
            {
                object amin = GetMemberValue(transformObj, "anchorMin");
                object amax = GetMemberValue(transformObj, "anchorMax");
                if (amin == null || amax == null)
                {
                    return false;
                }
                object minXObj = GetMemberValue(amin, "x");
                object maxXObj = GetMemberValue(amax, "x");
                if (minXObj is float && maxXObj is float)
                {
                    return (((float)maxXObj) - ((float)minXObj)) >= 0.5f;
                }
            }
            catch
            {
            }
            return false;
        }

        public static bool TryResolveAutoSizeWrapWidth(object comp, float rectWidth, out float targetWidth)
        {
            targetWidth = rectWidth;
            if (!IsUnityAlive(comp))
            {
                return true;
            }
            try
            {
                object cur = GetMemberValue(comp, "transform");
                if (!IsUnityAlive(cur))
                {
                    cur = comp;
                }
                EnsureLayoutReflectInit(cur);
                if (_csfType == null && _leType == null)
                {
                    return true;
                }

                bool foundPreferredHorizFitter = false;
                float explicitMaxWidth = -1f;
                float layoutElementPrefWidth = -1f;
                float accumulatedPadding = 0f;

                for (int depth = 0; depth < 6 && IsUnityAlive(cur); depth++)
                {
                    if (depth > 0)
                    {
                        if (InvokeGetComponent(cur, _canvasType) != null ||
                            InvokeGetComponent(cur, _scrollRectType) != null ||
                            InvokeGetComponent(cur, _maskType) != null ||
                            InvokeGetComponent(cur, _rectMask2DType) != null)
                        {
                            break;
                        }
                    }

                    object[] les = InvokeGetComponents(cur, _leType);
                    bool nodeIgnoresLayout = false;
                    if (les != null)
                    {
                        for (int i = 0; i < les.Length; i++)
                        {
                            object le = les[i];
                            if (!IsUnityBehaviourEnabled(le))
                            {
                                continue;
                            }
                            object ignObj = GetMemberValue(le, "ignoreLayout");
                            if (ignObj is bool && (bool)ignObj)
                            {
                                nodeIgnoresLayout = true;
                            }
                        }
                    }

                    bool canReadParentLayout = !(nodeIgnoresLayout && !IsHorizontallyStretched(cur));
                    if (depth > 0 && _lgType != null && canReadParentLayout)
                    {
                        object lg = InvokeGetComponent(cur, _lgType);
                        if (IsUnityBehaviourEnabled(lg))
                        {
                            object padObj = GetMemberValue(lg, "padding");
                            if (padObj != null)
                            {
                                object leftObj = GetMemberValue(padObj, "left");
                                object rightObj = GetMemberValue(padObj, "right");
                                int leftPad = (leftObj is int) ? Math.Max(0, (int)leftObj) : 0;
                                int rightPad = (rightObj is int) ? Math.Max(0, (int)rightObj) : 0;
                                accumulatedPadding += (float)(leftPad + rightPad);
                            }
                        }
                    }

                    if (les != null)
                    {
                        for (int i = 0; i < les.Length; i++)
                        {
                            object le = les[i];
                            if (!IsUnityBehaviourEnabled(le))
                            {
                                continue;
                            }
                            object ignObj = GetMemberValue(le, "ignoreLayout");
                            if (ignObj is bool && (bool)ignObj)
                            {
                                continue;
                            }

                            float mw;
                            if (TryReadMaxWidthMember(le, out mw))
                            {
                                float eff = mw - accumulatedPadding;
                                if (eff > 4f && (explicitMaxWidth <= 0f || eff < explicitMaxWidth))
                                {
                                    explicitMaxWidth = eff;
                                }
                            }

                            object pwObj = GetMemberValue(le, "preferredWidth");
                            if (pwObj is float)
                            {
                                float pw = (float)pwObj;
                                if (pw > 4f && pw < 100000f)
                                {
                                    float eff = pw - accumulatedPadding;
                                    if (eff > 4f && (layoutElementPrefWidth <= 0f || eff < layoutElementPrefWidth))
                                    {
                                        layoutElementPrefWidth = eff;
                                    }
                                }
                            }
                        }
                    }

                    if (_csfType != null)
                    {
                        object csf = InvokeGetComponent(cur, _csfType);
                        if (IsUnityBehaviourEnabled(csf))
                        {
                            object fitVal = GetMemberValue(csf, "horizontalFit");
                            if (fitVal != null && Convert.ToInt32(fitVal) == 2)
                            {
                                foundPreferredHorizFitter = true;
                                break;
                            }
                        }
                    }

                    if (!canReadParentLayout)
                    {
                        break;
                    }

                    cur = GetMemberValue(cur, "parent");
                }

                if (foundPreferredHorizFitter)
                {
                    float cap = -1f;
                    if (explicitMaxWidth > 4f && layoutElementPrefWidth > 4f)
                    {
                        cap = Math.Min(explicitMaxWidth, layoutElementPrefWidth);
                    }
                    else if (explicitMaxWidth > 4f)
                    {
                        cap = explicitMaxWidth;
                    }
                    else if (layoutElementPrefWidth > 4f)
                    {
                        cap = layoutElementPrefWidth;
                    }
                    if (cap > 4f)
                    {
                        targetWidth = cap;
                        return true;
                    }
                    return false;
                }

                if (explicitMaxWidth > 4f && (rectWidth <= 4f || rectWidth < explicitMaxWidth))
                {
                    targetWidth = explicitMaxWidth;
                }
                else
                {
                    targetWidth = rectWidth;
                }
                return true;
            }
            catch
            {
                targetWidth = rectWidth;
                return true;
            }
        }

        public static Type FindTypeInLoadedAssemblies(string fullName)
        {
            if (string.IsNullOrEmpty(fullName))
            {
                return null;
            }
            Assembly[] assemblies = AppDomain.CurrentDomain.GetAssemblies();
            for (int i = 0; i < assemblies.Length; i++)
            {
                try
                {
                    Type t = assemblies[i].GetType(fullName, false);
                    if (t != null)
                    {
                        return t;
                    }
                }
                catch
                {
                }
            }
            return null;
        }

        public static object GetMemberValue(object target, string memberName)
        {
            if (target == null || string.IsNullOrEmpty(memberName))
            {
                return null;
            }
            Type t = target.GetType();
            FieldInfo fi = t.GetField(memberName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (fi != null)
            {
                return fi.GetValue(target);
            }
            PropertyInfo pi = t.GetProperty(memberName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (pi != null && pi.CanRead && pi.GetIndexParameters().Length == 0)
            {
                return pi.GetValue(target, null);
            }
            return null;
        }

        public static object GetStaticMemberValue(Type targetType, string memberName)
        {
            if (targetType == null || string.IsNullOrEmpty(memberName))
            {
                return null;
            }
            PropertyInfo pi = targetType.GetProperty(memberName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
            if (pi != null && pi.CanRead && pi.GetIndexParameters().Length == 0)
            {
                return pi.GetValue(null, null);
            }
            FieldInfo fi = targetType.GetField(memberName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static);
            if (fi != null)
            {
                return fi.GetValue(null);
            }
            return null;
        }

        public static void SetMemberValue(object target, string memberName, object value)
        {
            if (target == null || string.IsNullOrEmpty(memberName))
            {
                return;
            }
            Type t = target.GetType();
            PropertyInfo pi = t.GetProperty(memberName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (pi != null && pi.CanWrite && pi.GetIndexParameters().Length == 0)
            {
                pi.SetValue(target, value, null);
                return;
            }
            FieldInfo fi = t.GetField(memberName, BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Instance);
            if (fi != null)
            {
                fi.SetValue(target, value);
            }
        }

        public static int GetCollectionCount(object col)
        {
            if (col == null)
            {
                return 0;
            }
            IList list = col as IList;
            if (list != null)
            {
                return list.Count;
            }
            PropertyInfo countProp = col.GetType().GetProperty("Count", BindingFlags.Public | BindingFlags.Instance);
            if (countProp != null && countProp.CanRead)
            {
                object val = countProp.GetValue(col, null);
                if (val is int) return (int)val;
            }
            PropertyInfo lenProp = col.GetType().GetProperty("Length", BindingFlags.Public | BindingFlags.Instance);
            if (lenProp != null && lenProp.CanRead)
            {
                object val = lenProp.GetValue(col, null);
                if (val is int) return (int)val;
            }
            return 0;
        }

        public static object GetCollectionItem(object col, int idx)
        {
            if (col == null)
            {
                return null;
            }
            IList list = col as IList;
            if (list != null)
            {
                return list[idx];
            }
            PropertyInfo itemProp = col.GetType().GetProperty("Item", BindingFlags.Public | BindingFlags.Instance);
            if (itemProp != null && itemProp.CanRead)
            {
                return itemProp.GetValue(col, new object[] { idx });
            }
            MethodInfo getItem = col.GetType().GetMethod("get_Item", BindingFlags.Public | BindingFlags.Instance);
            if (getItem != null)
            {
                return getItem.Invoke(col, new object[] { idx });
            }
            return null;
        }

        public static void SetCollectionItem(object col, int idx, object value)
        {
            if (col == null)
            {
                return;
            }
            IList list = col as IList;
            if (list != null)
            {
                list[idx] = value;
                return;
            }
            PropertyInfo itemProp = col.GetType().GetProperty("Item", BindingFlags.Public | BindingFlags.Instance);
            if (itemProp != null && itemProp.CanWrite)
            {
                itemProp.SetValue(col, value, new object[] { idx });
                return;
            }
            MethodInfo setItem = col.GetType().GetMethod("set_Item", BindingFlags.Public | BindingFlags.Instance);
            if (setItem != null)
            {
                setItem.Invoke(col, new object[] { idx, value });
            }
        }

        public static void ApplyI2LocalizationOverrides(
            OverrideTranslationStore store,
            ref Type cachedI2Type,
            ref bool searched,
            Action<string> log
        )
        {
            ApplyI2LocalizationOverrides(store, ref cachedI2Type, ref searched, null, log);
        }

        private static void AddUniqueSource(List<object> target, object src)
        {
            if (target == null || src == null)
            {
                return;
            }
            for (int i = 0; i < target.Count; i++)
            {
                if (object.ReferenceEquals(target[i], src))
                {
                    return;
                }
            }
            target.Add(src);
        }

        public static void ApplyI2LocalizationOverrides(
            OverrideTranslationStore store,
            ref Type cachedI2Type,
            ref bool searched,
            IList extraSources,
            Action<string> log
        )
        {
            if (store == null || !store.HasOverrides)
            {
                return;
            }
            try
            {
                if (!searched)
                {
                    cachedI2Type = FindTypeInLoadedAssemblies("I2.Loc.LocalizationManager");
                    if (cachedI2Type != null)
                    {
                        searched = true;
                    }
                }
                if (cachedI2Type == null && (extraSources == null || extraSources.Count == 0))
                {
                    return;
                }

                List<object> allSources = new List<object>();
                if (cachedI2Type != null)
                {
                    object sources = GetStaticMemberValue(cachedI2Type, "Sources");
                    int sourcesCount = GetCollectionCount(sources);
                    if (sources == null || sourcesCount == 0)
                    {
                        MethodInfo initMethod = cachedI2Type.GetMethod(
                            "InitializeIfNeeded",
                            BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
                            null,
                            Type.EmptyTypes,
                            null
                        );
                        if (initMethod != null)
                        {
                            try
                            {
                                initMethod.Invoke(null, null);
                                sources = GetStaticMemberValue(cachedI2Type, "Sources");
                                sourcesCount = GetCollectionCount(sources);
                            }
                            catch (Exception ex)
                            {
                                if (log != null)
                                {
                                    string detail = ex.InnerException != null ? ex.InnerException.Message : ex.Message;
                                    log("WARNING in I2.InitializeIfNeeded: " + detail);
                                }
                            }
                        }
                    }
                    if (sources != null && sourcesCount > 0)
                    {
                        for (int s = 0; s < sourcesCount; s++)
                        {
                            AddUniqueSource(allSources, GetCollectionItem(sources, s));
                        }
                    }
                }
                if (extraSources != null)
                {
                    for (int s = 0; s < extraSources.Count; s++)
                    {
                        AddUniqueSource(allSources, extraSources[s]);
                    }
                }
                if (allSources.Count == 0)
                {
                    return;
                }

                int totalUpdated = 0;
                for (int s = 0; s < allSources.Count; s++)
                {
                    object src = allSources[s];
                    if (src == null) continue;

                    object terms = GetMemberValue(src, "mTerms") ?? GetMemberValue(src, "m_Terms");
                    int termsCount = GetCollectionCount(terms);
                    if (terms == null || termsCount == 0) continue;

                    int arabicIdx = -1;
                    object langs = GetMemberValue(src, "mLanguages") ?? GetMemberValue(src, "m_Languages");
                    int langsCount = GetCollectionCount(langs);
                    for (int l = 0; l < langsCount; l++)
                    {
                        object langObj = GetCollectionItem(langs, l);
                        string lName = GetMemberValue(langObj, "Name") as string;
                        string lCode = GetMemberValue(langObj, "Code") as string;
                        if ((!string.IsNullOrEmpty(lName) && lName.IndexOf("Arabic", StringComparison.OrdinalIgnoreCase) >= 0) ||
                            (!string.IsNullOrEmpty(lCode) && string.Equals(lCode, "ar", StringComparison.OrdinalIgnoreCase)))
                        {
                            arabicIdx = l;
                            break;
                        }
                    }

                    bool sourceChanged = false;
                    for (int tIdx = 0; tIdx < termsCount; tIdx++)
                    {
                        object termData = GetCollectionItem(terms, tIdx);
                        if (termData == null) continue;

                        object termTypeObj = GetMemberValue(termData, "TermType");
                        if (termTypeObj != null)
                        {
                            try
                            {
                                if (Convert.ToInt32(termTypeObj) != 0)
                                {
                                    continue;
                                }
                            }
                            catch
                            {
                            }
                        }

                        string termKey = GetMemberValue(termData, "Term") as string;
                        object termLangs = GetMemberValue(termData, "Languages");
                        int termLangsCount = GetCollectionCount(termLangs);
                        if (termLangs == null || termLangsCount == 0) continue;

                        string translated = null;
                        bool found = false;
                        if (!string.IsNullOrEmpty(termKey) && store.ByKey != null)
                        {
                            found = store.ByKey.TryGetValue(termKey, out translated);
                            if (!found && termKey.IndexOf('/') >= 0)
                            {
                                found = store.ByKey.TryGetValue(termKey.Replace('/', '.'), out translated);
                                if (!found)
                                {
                                    int slashIdx = termKey.LastIndexOf('/');
                                    if (slashIdx >= 0 && slashIdx + 1 < termKey.Length)
                                    {
                                        found = store.ByKey.TryGetValue(termKey.Substring(slashIdx + 1), out translated);
                                    }
                                }
                            }
                        }

                        if (!found)
                        {
                            for (int vIdx = 0; vIdx < termLangsCount; vIdx++)
                            {
                                string rawVal = GetCollectionItem(termLangs, vIdx) as string;
                                if (store.TryTranslateRuntimeText(rawVal, out translated))
                                {
                                    found = true;
                                    break;
                                }
                            }
                        }

                        if (!found || string.IsNullOrEmpty(translated))
                        {
                            continue;
                        }

                        bool termUpdated = false;
                        for (int vIdx = 0; vIdx < termLangsCount; vIdx++)
                        {
                            string curVal = GetCollectionItem(termLangs, vIdx) as string;
                            string tmpCheck;
                            bool shouldReplace = (vIdx == arabicIdx) ||
                                                 (vIdx == 0 && !OverrideTranslationStore.ContainsArabicPresentationForms(curVal)) ||
                                                 store.TryTranslateRuntimeText(curVal, out tmpCheck);
                            if (shouldReplace && !string.Equals(curVal, translated, StringComparison.Ordinal))
                            {
                                SetCollectionItem(termLangs, vIdx, translated);
                                termUpdated = true;
                            }
                        }
                        if (termUpdated)
                        {
                            sourceChanged = true;
                            totalUpdated++;
                        }
                    }

                    if (sourceChanged)
                    {
                        try
                        {
                            MethodInfo updateWithBool = src.GetType().GetMethod("UpdateDictionary", new Type[] { typeof(bool) });
                            if (updateWithBool != null)
                            {
                                updateWithBool.Invoke(src, new object[] { true });
                            }
                            else
                            {
                                MethodInfo updateNoArg = src.GetType().GetMethod("UpdateDictionary", Type.EmptyTypes);
                                if (updateNoArg != null)
                                {
                                    updateNoArg.Invoke(src, null);
                                }
                            }
                        }
                        catch (Exception ex)
                        {
                            if (log != null)
                            {
                                string detail = ex.InnerException != null ? ex.InnerException.Message : ex.Message;
                                log("WARNING in I2.UpdateDictionary: " + detail);
                            }
                        }
                    }
                }

                if (totalUpdated > 0)
                {
                    if (cachedI2Type != null)
                    {
                        try
                        {
                            FieldInfo r2lField = cachedI2Type.GetField(
                                "IsRight2Left",
                                BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static
                            );
                            if (r2lField != null && r2lField.FieldType == typeof(bool))
                            {
                                r2lField.SetValue(null, false);
                            }
                            MethodInfo locAll = cachedI2Type.GetMethod(
                                "LocalizeAll",
                                BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static,
                                null,
                                new Type[] { typeof(bool) },
                                null
                            );
                            if (locAll != null)
                            {
                                locAll.Invoke(null, new object[] { true });
                            }
                        }
                        catch (Exception ex)
                        {
                            if (log != null)
                            {
                                string detail = ex.InnerException != null ? ex.InnerException.Message : ex.Message;
                                log("WARNING in I2.LocalizeAll: " + detail);
                            }
                        }
                    }
                    if (log != null)
                    {
                        log("Applied " + totalUpdated + " I2 Localization runtime overrides.");
                    }
                }
            }
            catch (Exception ex)
            {
                if (log != null)
                {
                    log("WARNING in ApplyI2LocalizationOverrides: " + ex.Message);
                }
            }
        }

        public static bool ApplyM2HLocalizationOverrides(
            OverrideTranslationStore store,
            ref Type cachedType,
            ref bool searched,
            ref object lastSheetsRef,
            ref string lastLang,
            ref int lastEntryTotal,
            Action<string> log
        )
        {
            if (store == null || !store.HasOverrides)
            {
                return false;
            }
            try
            {
                if (!searched || cachedType == null)
                {
                    cachedType = FindTypeInLoadedAssemblies("Language.Language");
                    if (cachedType != null)
                    {
                        searched = true;
                    }
                }
                if (cachedType == null)
                {
                    return false;
                }

                object sheetsObj = GetStaticMemberValue(cachedType, "currentEntrySheets");
                IDictionary sheets = sheetsObj as IDictionary;
                if (sheets == null || sheets.Count == 0)
                {
                    return false;
                }

                object curLangObj = GetStaticMemberValue(cachedType, "currentLanguage");
                string curLangStr = (curLangObj != null) ? curLangObj.ToString() : string.Empty;

                int totalEntries = 0;
                foreach (DictionaryEntry se in sheets)
                {
                    IDictionary d = se.Value as IDictionary;
                    if (d != null)
                    {
                        totalEntries += d.Count;
                    }
                }

                if (object.ReferenceEquals(sheetsObj, lastSheetsRef) &&
                    string.Equals(curLangStr, lastLang, StringComparison.Ordinal) &&
                    totalEntries == lastEntryTotal)
                {
                    return false;
                }

                int patchedEntries = 0;
                List<object> sheetKeys = new List<object>(sheets.Count);
                foreach (object sk in sheets.Keys)
                {
                    sheetKeys.Add(sk);
                }

                for (int s = 0; s < sheetKeys.Count; s++)
                {
                    string sheetTitle = sheetKeys[s] as string;
                    IDictionary entries = sheets[sheetKeys[s]] as IDictionary;
                    if (entries == null || entries.Count == 0)
                    {
                        continue;
                    }

                    List<object> entryKeys = new List<object>(entries.Count);
                    foreach (object ek in entries.Keys)
                    {
                        entryKeys.Add(ek);
                    }

                    for (int k = 0; k < entryKeys.Count; k++)
                    {
                        object keyObj = entryKeys[k];
                        string entryKey = keyObj as string;
                        string curVal = entries[keyObj] as string;
                        if (string.IsNullOrEmpty(curVal) || OverrideTranslationStore.ContainsArabicPresentationForms(curVal))
                        {
                            continue;
                        }

                        string translated = null;
                        bool found = false;
                        if (!string.IsNullOrEmpty(entryKey) && store.ByKey != null)
                        {
                            if (!string.IsNullOrEmpty(sheetTitle))
                            {
                                found = store.ByKey.TryGetValue("EN_" + sheetTitle + ".entry[" + entryKey + "]", out translated);
                                if (!found)
                                {
                                    found = store.ByKey.TryGetValue(sheetTitle + ".entry[" + entryKey + "]", out translated);
                                }
                            }
                            if (!found)
                            {
                                found = store.ByKey.TryGetValue("entry[" + entryKey + "]", out translated);
                            }
                            if (!found)
                            {
                                found = store.ByKey.TryGetValue(entryKey, out translated);
                            }
                        }

                        if (!found)
                        {
                            found = store.TryTranslateRuntimeText(curVal, out translated);
                        }

                        if (found && !string.IsNullOrEmpty(translated) && !string.Equals(curVal, translated, StringComparison.Ordinal))
                        {
                            entries[keyObj] = translated;
                            patchedEntries++;
                        }
                    }
                }

                lastSheetsRef = sheetsObj;
                lastLang = curLangStr;
                lastEntryTotal = totalEntries;

                if (patchedEntries > 0 && log != null)
                {
                    log("Patched M2H Language.currentEntrySheets (lang=" + curLangStr + ", sheets=" + sheets.Count + ", entries=" + patchedEntries + ").");
                }
                return patchedEntries > 0;
            }
            catch (Exception ex)
            {
                if (log != null)
                {
                    log("WARNING in ApplyM2HLocalizationOverrides: " + ex.Message);
                }
            }
            return false;
        }
    }

#if IL2CPP_BACKEND
    public static class Il2CppPluginBootstrap
    {
        public static void Initialize()
        {
            Il2CppRuntimeInjector.Initialize();
        }

        public static void OnUpdate()
        {
            Il2CppRuntimeInjector.OnUpdate();
        }
    }

#if BEPINEX6_UNITY_IL2CPP
    [BepInEx.BepInPlugin("com.lingoforge.arabicruntime", "LingoForge Arabic Runtime", "1.0.0")]
    public sealed class LingoForgeBepInExPlugin : BepInEx.Unity.IL2CPP.BasePlugin
    {
        public override void Load()
        {
            Il2CppPluginBootstrap.Initialize();
        }
    }
#elif BEPINEX6_LEGACY_IL2CPP
    [BepInEx.BepInPlugin("com.lingoforge.arabicruntime", "LingoForge Arabic Runtime", "1.0.0")]
    public sealed class LingoForgeBepInExPlugin : BepInEx.IL2CPP.BasePlugin
    {
        public override void Load()
        {
            Il2CppPluginBootstrap.Initialize();
        }
    }
#elif MELONLOADER_IL2CPP
    public sealed class LingoForgeMelonMod : MelonLoader.MelonMod
    {
        private int _lastUpdateTick;
        private bool _hasUpdateTick;

#if MELONLOADER_ON_INITIALIZE
        public override void OnInitializeMelon()
        {
            Il2CppPluginBootstrap.Initialize();
        }
#else
        public override void OnApplicationStart()
        {
            Il2CppPluginBootstrap.Initialize();
        }
#endif

        public override void OnUpdate()
        {
            int now = Environment.TickCount;
            if (_hasUpdateTick && unchecked((uint)now - (uint)_lastUpdateTick) < 1000u)
            {
                return;
            }
            _lastUpdateTick = now;
            _hasUpdateTick = true;
            Il2CppPluginBootstrap.OnUpdate();
        }
    }
#endif

    internal static class Il2CppRuntimeInjector
    {
        private static int _started;
        private static int _nativeProbeLogged;
        private static readonly OverrideTranslationStore _store = new OverrideTranslationStore();
        private static Type _i2LocManagerType;
        private static bool _i2Searched;
        private static object _interopArabicTmpFont;
        private static object _interopArabicOsFont;
        private static bool _tmpFallbackAttached;
        private static SynchronizationContext _capturedSyncContext;

        private static string GetBaseDir()
        {
            try
            {
                string baseDir = AppDomain.CurrentDomain.BaseDirectory;
                if (!string.IsNullOrEmpty(baseDir))
                {
                    return baseDir;
                }
            }
            catch
            {
            }
            return ".";
        }

        private static string GetLogPath()
        {
            try
            {
                return Path.Combine(GetBaseDir(), "arabic_font_log.txt");
            }
            catch
            {
                return "arabic_font_log.txt";
            }
        }

        private static void Log(string message)
        {
            try
            {
                File.AppendAllText(
                    GetLogPath(),
                    "[" + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "] [IL2CPP] " + message + Environment.NewLine
                );
            }
            catch
            {
            }
        }

        private static void EnsureOverridesLoaded()
        {
            if (_store.LoadAttempted)
            {
                return;
            }

            List<string> candidates = new List<string>();
            string baseDir = GetBaseDir();
            candidates.Add(baseDir);
            try
            {
                string cwd = Directory.GetCurrentDirectory();
                candidates.Add(cwd);
                DirectoryInfo parent = Directory.GetParent(baseDir);
                if (parent != null)
                {
                    candidates.Add(parent.FullName);
                    if (parent.Parent != null)
                    {
                        candidates.Add(parent.Parent.FullName);
                    }
                }
            }
            catch
            {
            }

            _store.EnsureLoaded(candidates.ToArray(), Log);
        }

        public static void Initialize()
        {
            if (Interlocked.Exchange(ref _started, 1) != 0)
            {
                return;
            }

            Log("Initializing IL2CPP Arabic runtime injector...");
            try
            {
                AppDomain.CurrentDomain.ProcessExit += OnProcessExit;
            }
            catch
            {
            }
            EnsureOverridesLoaded();

            Thread worker = new Thread(BackgroundLoop);
            worker.IsBackground = true;
            worker.Start();
        }

        private static void OnProcessExit(object sender, EventArgs e)
        {
            try
            {
                Il2CppNativeApi.BeginShutdown(false);
            }
            catch
            {
            }
        }

        private static void BackgroundLoop()
        {
            try
            {
                Thread.Sleep(1500);
                bool attached = false;
                bool bgDetached = false;
                for (int attempt = 0; attempt < 120; attempt++)
                {
                    if (Il2CppNativeApi.IsShuttingDown)
                    {
                        return;
                    }
                    if (!attached)
                    {
                        attached = Il2CppNativeApi.TryBindAndAttach(Log);
                        if (attached)
                        {
                            ProbeNativeIl2CppMetadata();
                        }
                    }

                    EnsureOverridesLoaded();
                    TryCaptureUnitySyncContext();
                    if (attached && _capturedSyncContext == null)
                    {
                        if (!Il2CppNativeApi.IsMainThreadHookInstalled)
                        {
                            Il2CppNativeApi.TryInstallMainThreadHook(OnNativeMainThreadTick, Log);
                            if (Il2CppNativeApi.IsMainThreadHookInstalled && !bgDetached)
                            {
                                Il2CppNativeApi.DetachCurrentThread();
                                bgDetached = true;
                            }
                        }
                        else if (!Il2CppNativeApi.MainThreadHookFired && Il2CppNativeApi.ShouldRetryMainThreadHook())
                        {
                            Il2CppNativeApi.EnsureCurrentThreadAttached();
                            Il2CppNativeApi.TryInstallMainThreadHook(OnNativeMainThreadTick, Log);
                            Il2CppNativeApi.DetachCurrentThread();
                            bgDetached = true;
                        }
                    }
                    if (!bgDetached)
                    {
                        DispatchManagedInteropTick();
                    }
                    Thread.Sleep(attached ? 1500 : 500);
                }

                while (!Il2CppNativeApi.IsShuttingDown)
                {
                    if (_capturedSyncContext == null)
                    {
                        if (Il2CppNativeApi.IsMainThreadHookInstalled && Il2CppNativeApi.MainThreadHookState == 2)
                        {
                            Il2CppNativeApi.TryInstallMainThreadHook(OnNativeMainThreadTick, Log);
                        }
                        else if (!Il2CppNativeApi.IsMainThreadHookInstalled || (!Il2CppNativeApi.MainThreadHookFired && Il2CppNativeApi.ShouldRetryMainThreadHook()))
                        {
                            Il2CppNativeApi.EnsureCurrentThreadAttached();
                            Il2CppNativeApi.TryInstallMainThreadHook(OnNativeMainThreadTick, Log);
                            Il2CppNativeApi.DetachCurrentThread();
                            bgDetached = true;
                        }
                    }
                    if (!bgDetached)
                    {
                        DispatchManagedInteropTick();
                    }
                    Thread.Sleep(2500);
                }
            }
            catch (Exception ex)
            {
                Log("WARNING in IL2CPP BackgroundLoop: " + ex.Message);
            }
            finally
            {
                Il2CppNativeApi.DetachCurrentThread();
            }
        }

        public static void OnUpdate()
        {
            if (Il2CppNativeApi.IsShuttingDown)
            {
                return;
            }
            EnsureOverridesLoaded();
            ApplyManagedInteropTick(true);
        }

        private static void OnNativeMainThreadTick()
        {
            if (Il2CppNativeApi.IsShuttingDown)
            {
                return;
            }
            try
            {
                EnsureOverridesLoaded();
                bool justAttachedFont = Il2CppNativeApi.EnsureNativeTmpFallbackFont(Log);
                Il2CppNativeApi.EnsureNativeFallbackOnLoadedFontAssets(Log);
                if (_store.HasOverrides)
                {
                    Il2CppNativeApi.ApplyNativeI2LocalizationOverrides(_store, Log);
                }
                Il2CppNativeApi.ApplyNativeIl2CppOverrides(_store, Log, justAttachedFont);
                if (justAttachedFont)
                {
                    Il2CppNativeApi.ForceAllNativeTmpMeshUpdates(Log);
                }
            }
            catch (Exception ex)
            {
                Log("WARNING in OnNativeMainThreadTick: " + ex.Message);
            }
        }

        private static void ProbeNativeIl2CppMetadata()
        {
            if (!Il2CppNativeApi.IsAttached || Interlocked.Exchange(ref _nativeProbeLogged, 1) != 0)
            {
                return;
            }
            try
            {
                IntPtr i2Class = Il2CppNativeApi.FindClass("I2.Loc", "LocalizationManager");
                IntPtr tmpSettingsClass = Il2CppNativeApi.FindClass("TMPro", "TMP_Settings");
                IntPtr tmpTextClass = Il2CppNativeApi.FindClass("TMPro", "TMP_Text");
                Log(
                    "Native IL2CPP class probe: I2.Loc.LocalizationManager=" + (i2Class != IntPtr.Zero) +
                    ", TMPro.TMP_Settings=" + (tmpSettingsClass != IntPtr.Zero) +
                    ", TMPro.TMP_Text=" + (tmpTextClass != IntPtr.Zero)
                );
            }
            catch (Exception ex)
            {
                Log("WARNING in ProbeNativeIl2CppMetadata: " + ex.Message);
            }
        }

        private static void TryCaptureUnitySyncContext()
        {
            if (_capturedSyncContext != null)
            {
                return;
            }
            try
            {
                Type syncType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.UnitySynchronizationContext");
                if (syncType == null)
                {
                    return;
                }
                object inst = RuntimeOverrideReflection.GetStaticMemberValue(syncType, "Current") ??
                              RuntimeOverrideReflection.GetStaticMemberValue(syncType, "Instance");
                SynchronizationContext ctx = inst as SynchronizationContext;
                if (ctx != null)
                {
                    _capturedSyncContext = ctx;
                }
            }
            catch
            {
            }
        }

        private static void DispatchManagedInteropTick()
        {
            if (_capturedSyncContext != null)
            {
                try
                {
                    _capturedSyncContext.Post(delegate(object state)
                    {
                        ApplyManagedInteropTick(true);
                    }, null);
                    return;
                }
                catch
                {
                }
            }
            ApplyManagedInteropTick(false);
        }

        private static void ApplyManagedInteropTick(bool isMainThread)
        {
            try
            {
                Type resType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.Resources") ??
                               RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.ResourcesAPIInternal");
                if (resType != null)
                {
                    EnsureTmpFallbackFontViaReflection();
                    if (_store.HasOverrides)
                    {
                        RuntimeOverrideReflection.ApplyI2LocalizationOverrides(
                            _store,
                            ref _i2LocManagerType,
                            ref _i2Searched,
                            Log
                        );
                    }
                    ApplyActiveUiTextOverridesViaReflection();
                }
                else if (Il2CppNativeApi.IsAttached && isMainThread)
                {
                    bool justAttachedFont = Il2CppNativeApi.EnsureNativeTmpFallbackFont(Log);
                    if (_store.HasOverrides)
                    {
                        Il2CppNativeApi.ApplyNativeI2LocalizationOverrides(_store, Log);
                    }
                    Il2CppNativeApi.ApplyNativeIl2CppOverrides(_store, Log, justAttachedFont);
                    if (justAttachedFont)
                    {
                        Il2CppNativeApi.ForceAllNativeTmpMeshUpdates(Log);
                    }
                }
            }
            catch (Exception ex)
            {
                Log("WARNING in ApplyManagedInteropTick: " + ex.Message);
            }
        }

        private static object GetOrCreateInteropOsFont(Type fontType, Type objectType, int size)
        {
            if (_interopArabicOsFont != null)
            {
                return _interopArabicOsFont;
            }
            try
            {
                MethodInfo createOsFont = fontType.GetMethod(
                    "CreateDynamicFontFromOSFont",
                    BindingFlags.Public | BindingFlags.Static,
                    null,
                    new Type[] { typeof(string[]), typeof(int) },
                    null
                );
                if (createOsFont != null)
                {
                    OverrideTranslationStore.FindAndRegisterBundledArabicFont(Log);
                    _interopArabicOsFont = createOsFont.Invoke(
                        null,
                        new object[] { OverrideTranslationStore.GetBundledArabicFontFamilies(true, false), size }
                    );
                    if (_interopArabicOsFont != null)
                    {
                        SetDontDestroyAndHideFlags(_interopArabicOsFont, objectType);
                    }
                }
            }
            catch
            {
            }
            return _interopArabicOsFont;
        }

        private static void SetDontDestroyAndHideFlags(object unityObj, Type objectType)
        {
            if (unityObj == null)
            {
                return;
            }
            try
            {
                Type hideFlagsType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.HideFlags");
                if (hideFlagsType != null && Enum.IsDefined(hideFlagsType, "DontSave"))
                {
                    object dontSaveVal = Enum.Parse(hideFlagsType, "DontSave");
                    RuntimeOverrideReflection.SetMemberValue(unityObj, "hideFlags", dontSaveVal);
                }
                if (objectType != null)
                {
                    MethodInfo dontDestroy = objectType.GetMethod(
                        "DontDestroyOnLoad",
                        BindingFlags.Public | BindingFlags.Static
                    );
                    if (dontDestroy != null)
                    {
                        dontDestroy.Invoke(null, new object[] { unityObj });
                    }
                }
            }
            catch
            {
            }
        }

        private static void EnsureTmpFallbackFontViaReflection()
        {
            if (_tmpFallbackAttached)
            {
                return;
            }
            Type tmpSettingsType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("TMPro.TMP_Settings");
            Type tmpFontAssetType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("TMPro.TMP_FontAsset");
            Type fontType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.Font");
            Type objectType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.Object");
            if (tmpSettingsType == null || tmpFontAssetType == null || fontType == null)
            {
                return;
            }

            try
            {
                object settings = RuntimeOverrideReflection.GetStaticMemberValue(tmpSettingsType, "instance");
                if (settings == null)
                {
                    return;
                }

                if (_interopArabicTmpFont == null)
                {
                    object osFont = GetOrCreateInteropOsFont(fontType, objectType, 48);
                    if (osFont == null)
                    {
                        return;
                    }

                    MethodInfo[] methods = tmpFontAssetType.GetMethods(BindingFlags.Public | BindingFlags.Static);
                    for (int i = 0; i < methods.Length; i++)
                    {
                        MethodInfo m = methods[i];
                        if (!string.Equals(m.Name, "CreateFontAsset", StringComparison.Ordinal))
                        {
                            continue;
                        }
                        ParameterInfo[] ps = m.GetParameters();
                        if (ps.Length == 1 && ps[0].ParameterType == fontType)
                        {
                            _interopArabicTmpFont = m.Invoke(null, new object[] { osFont });
                            break;
                        }
                        if (ps.Length == 8 && ps[0].ParameterType == fontType)
                        {
                            object renderMode = Enum.ToObject(ps[3].ParameterType, 4165);
                            object popMode = Enum.ToObject(ps[6].ParameterType, 1);
                            _interopArabicTmpFont = m.Invoke(
                                null,
                                new object[] { osFont, 48, 5, renderMode, 2048, 2048, popMode, false }
                            );
                            break;
                        }
                    }

                    if (_interopArabicTmpFont != null)
                    {
                        RuntimeOverrideReflection.SetMemberValue(_interopArabicTmpFont, "name", "ArabicFallbackSDF");
                        SetDontDestroyAndHideFlags(_interopArabicTmpFont, objectType);
                        List<uint> codepoints = OverrideTranslationStore.GetArabicTargetCodepoints();
                        MethodInfo addChars = _interopArabicTmpFont.GetType().GetMethod(
                            "TryAddCharacters",
                            BindingFlags.Public | BindingFlags.Instance,
                            null,
                            new Type[] { typeof(uint[]), typeof(uint[]).MakeByRefType(), typeof(bool) },
                            null
                        );
                        if (addChars != null)
                        {
                            object[] args = new object[] { codepoints.ToArray(), null, false };
                            addChars.Invoke(_interopArabicTmpFont, args);
                        }
                    }
                }

                if (_interopArabicTmpFont == null)
                {
                    return;
                }

                object fallbacks = RuntimeOverrideReflection.GetStaticMemberValue(tmpSettingsType, "fallbackFontAssets");
                if (fallbacks == null)
                {
                    return;
                }

                MethodInfo insertMethod = fallbacks.GetType().GetMethod("Insert", BindingFlags.Public | BindingFlags.Instance);
                MethodInfo containsMethod = fallbacks.GetType().GetMethod("Contains", BindingFlags.Public | BindingFlags.Instance);
                bool alreadyAdded = false;
                if (containsMethod != null)
                {
                    object res = containsMethod.Invoke(fallbacks, new object[] { _interopArabicTmpFont });
                    if (res is bool)
                    {
                        alreadyAdded = (bool)res;
                    }
                }
                if (!alreadyAdded)
                {
                    if (insertMethod != null)
                    {
                        insertMethod.Invoke(fallbacks, new object[] { 0, _interopArabicTmpFont });
                        _tmpFallbackAttached = true;
                        Log("Attached ArabicFallbackSDF to IL2CPP TMP_Settings.fallbackFontAssets via Interop.");
                    }
                    else
                    {
                        MethodInfo addMethod = fallbacks.GetType().GetMethod("Add", BindingFlags.Public | BindingFlags.Instance);
                        if (addMethod != null)
                        {
                            addMethod.Invoke(fallbacks, new object[] { _interopArabicTmpFont });
                            _tmpFallbackAttached = true;
                            Log("Appended ArabicFallbackSDF to IL2CPP TMP_Settings.fallbackFontAssets via Interop.");
                        }
                    }
                }
                else
                {
                    _tmpFallbackAttached = true;
                }
            }
            catch (Exception ex)
            {
                Log("WARNING in EnsureTmpFallbackFontViaReflection: " + ex.Message);
            }
        }

        private static MethodInfo FindStaticTypeMethod(Type ownerType, string methodName, bool includeNonPublic)
        {
            if (ownerType == null)
            {
                return null;
            }
            BindingFlags flags = BindingFlags.Public | BindingFlags.Static;
            if (includeNonPublic)
            {
                flags |= BindingFlags.NonPublic;
            }
            MethodInfo[] methods = ownerType.GetMethods(flags);
            for (int i = 0; i < methods.Length; i++)
            {
                if (string.Equals(methods[i].Name, methodName, StringComparison.Ordinal) && !methods[i].IsGenericMethod)
                {
                    ParameterInfo[] ps = methods[i].GetParameters();
                    if (ps.Length == 1 && ps[0].ParameterType == typeof(Type))
                    {
                        return methods[i];
                    }
                }
            }
            return null;
        }

        private static object FindInteropComponentCollection(Type compType)
        {
            if (compType == null)
            {
                return null;
            }
            string[] resTypeNames = new string[] { "UnityEngine.Resources", "UnityEngine.ResourcesAPIInternal" };
            for (int t = 0; t < resTypeNames.Length; t++)
            {
                Type resType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies(resTypeNames[t]);
                MethodInfo findMethod = FindStaticTypeMethod(resType, "FindObjectsOfTypeAll", t > 0);
                if (findMethod != null)
                {
                    try
                    {
                        object found = findMethod.Invoke(null, new object[] { compType });
                        if (found != null)
                        {
                            return found;
                        }
                    }
                    catch
                    {
                    }
                }
            }

            Type objectType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.Object");
            if (objectType != null)
            {
                MethodInfo[] objMethods = objectType.GetMethods(BindingFlags.Public | BindingFlags.Static);
                for (int i = 0; i < objMethods.Length; i++)
                {
                    if (!string.Equals(objMethods[i].Name, "FindObjectsByType", StringComparison.Ordinal) || objMethods[i].IsGenericMethod)
                    {
                        continue;
                    }
                    ParameterInfo[] ps = objMethods[i].GetParameters();
                    if (ps.Length == 3 && ps[0].ParameterType == typeof(Type) && ps[1].ParameterType.IsEnum && ps[2].ParameterType.IsEnum)
                    {
                        try
                        {
                            object inactiveArg = Enum.ToObject(ps[1].ParameterType, 1);
                            object sortArg = Enum.ToObject(ps[2].ParameterType, 0);
                            return objMethods[i].Invoke(null, new object[] { compType, inactiveArg, sortArg });
                        }
                        catch
                        {
                        }
                    }
                }
            }
            return null;
        }

        private static void ApplyActiveUiTextOverridesViaReflection()
        {
            Type tmpTextType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("TMPro.TMP_Text");
            if (tmpTextType != null)
            {
                UpdateUiComponentTexts(tmpTextType, true, null, null);
            }

            Type uguiTextType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.UI.Text");
            if (uguiTextType != null)
            {
                Type fontType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.Font");
                Type objectType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.Object");
                UpdateUiComponentTexts(uguiTextType, false, fontType, objectType);
            }
        }

        private static void UpdateUiComponentTexts(
            Type compType,
            bool isTmp,
            Type fontType,
            Type objectType
        )
        {
            try
            {
                object found = FindInteropComponentCollection(compType);
                int count = RuntimeOverrideReflection.GetCollectionCount(found);
                if (count == 0)
                {
                    return;
                }

                PropertyInfo textProp = compType.GetProperty("text", BindingFlags.Public | BindingFlags.Instance);
                PropertyInfo fontProp = isTmp ? null : compType.GetProperty("font", BindingFlags.Public | BindingFlags.Instance);
                MethodInfo forceMesh = isTmp
                    ? compType.GetMethod("ForceMeshUpdate", new Type[] { typeof(bool), typeof(bool) })
                    : null;
                MethodInfo setAllDirty = isTmp
                    ? compType.GetMethod("SetAllDirty", Type.EmptyTypes)
                    : null;

                for (int i = 0; i < count; i++)
                {
                    object comp = RuntimeOverrideReflection.GetCollectionItem(found, i);
                    if (comp == null) continue;
                    object go = RuntimeOverrideReflection.GetMemberValue(comp, "gameObject");
                    if (go == null) continue;
                    object activeObj = RuntimeOverrideReflection.GetMemberValue(go, "activeInHierarchy");
                    if (activeObj is bool && !((bool)activeObj))
                    {
                        continue;
                    }
                    if (textProp == null) continue;

                    string curText = textProp.GetValue(comp, null) as string;
                    string translated;
                    string effectiveText = curText;
                    bool textUpdated = false;
                    bool hasArabic = false;
                    if (_store.HasOverrides && _store.TryTranslateRuntimeText(curText, out translated))
                    {
                        effectiveText = translated;
                        textProp.SetValue(comp, translated, null);
                        hasArabic = true;
                        textUpdated = true;
                    }
                    else if (OverrideTranslationStore.ContainsArabicPresentationForms(curText))
                    {
                        hasArabic = true;
                    }

                    if (hasArabic && !isTmp && fontProp != null && fontType != null)
                    {
                        object arFont = GetOrCreateInteropOsFont(fontType, objectType, 24);
                        if (arFont != null)
                        {
                            object curFont = fontProp.GetValue(comp, null);
                            if (!object.ReferenceEquals(curFont, arFont))
                            {
                                fontProp.SetValue(comp, arFont, null);
                            }
                        }
                    }

                    if (hasArabic)
                    {
                        string wrapped;
                        if (TryWrapInteropUiText(comp, compType, isTmp, effectiveText, out wrapped))
                        {
                            textProp.SetValue(comp, wrapped, null);
                            textUpdated = true;
                        }
                    }

                    if (textUpdated && isTmp)
                    {
                        if (forceMesh != null) forceMesh.Invoke(comp, new object[] { true, true });
                        if (setAllDirty != null) setAllDirty.Invoke(comp, null);
                    }
                }
            }
            catch
            {
            }
        }

        private static bool HasInteropPreferredSizeFitter(object comp)
        {
            if (comp == null)
            {
                return false;
            }
            try
            {
                Type csfType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.UI.ContentSizeFitter");
                if (csfType == null)
                {
                    return false;
                }
                MethodInfo getComp = comp.GetType().GetMethod("GetComponent", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(Type) }, null);
                if (getComp == null)
                {
                    return false;
                }
                object csf = getComp.Invoke(comp, new object[] { csfType });
                if (csf == null)
                {
                    return false;
                }
                object fitVal = RuntimeOverrideReflection.GetMemberValue(csf, "horizontalFit");
                return fitVal != null && Convert.ToInt32(fitVal) == 2;
            }
            catch
            {
                return false;
            }
        }

        private static bool TryWrapInteropUiText(object comp, Type compType, bool isTmp, string text, out string wrapped)
        {
            wrapped = text;
            if (comp == null || compType == null || string.IsNullOrEmpty(text))
            {
                return false;
            }
            if (!OverrideTranslationStore.ContainsArabicPresentationForms(text) || HasInteropPreferredSizeFitter(comp))
            {
                return false;
            }
            try
            {
                long cacheKey = comp.GetHashCode();
                MethodInfo getInstId = compType.GetMethod("GetInstanceID", BindingFlags.Public | BindingFlags.Instance, null, Type.EmptyTypes, null);
                if (getInstId != null)
                {
                    object idObj = getInstId.Invoke(comp, null);
                    if (idObj is int)
                    {
                        cacheKey = (int)idObj;
                    }
                }

                if (isTmp)
                {
                    object wrapMode = RuntimeOverrideReflection.GetMemberValue(comp, "textWrappingMode");
                    if (wrapMode != null)
                    {
                        int mode = Convert.ToInt32(wrapMode);
                        if (mode != 1 && mode != 2)
                        {
                            return false;
                        }
                    }
                    else
                    {
                        object ewObj = RuntimeOverrideReflection.GetMemberValue(comp, "enableWordWrapping");
                        if (ewObj is bool && !((bool)ewObj))
                        {
                            return false;
                        }
                    }

                    object rt = RuntimeOverrideReflection.GetMemberValue(comp, "rectTransform");
                    object rect = RuntimeOverrideReflection.GetMemberValue(rt, "rect");
                    object wObj = RuntimeOverrideReflection.GetMemberValue(rect, "width");
                    if (!(wObj is float))
                    {
                        return false;
                    }
                    float resolvedW;
                    if (!RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(comp, (float)wObj, out resolvedW))
                    {
                        return false;
                    }
                    float availW = resolvedW - 2f;
                    object margin = RuntimeOverrideReflection.GetMemberValue(comp, "margin");
                    if (margin != null)
                    {
                        object mx = RuntimeOverrideReflection.GetMemberValue(margin, "x");
                        object mz = RuntimeOverrideReflection.GetMemberValue(margin, "z");
                        if (mx is float) availW -= (float)mx;
                        if (mz is float) availW -= (float)mz;
                    }
                    if (availW <= 4f || availW >= 100000f)
                    {
                        return false;
                    }

                    MethodInfo getPref = compType.GetMethod("GetPreferredValues", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string) }, null);
                    if (getPref == null)
                    {
                        return false;
                    }
                    Func<string, float> measure = delegate(string cand)
                    {
                        object v2 = getPref.Invoke(comp, new object[] { cand });
                        object xObj = RuntimeOverrideReflection.GetMemberValue(v2, "x");
                        return (xObj is float) ? (float)xObj : 0f;
                    };
                    return RtlLineWrapper.WrapCached(cacheKey, text, availW, measure, out wrapped);
                }
                else
                {
                    object hoObj = RuntimeOverrideReflection.GetMemberValue(comp, "horizontalOverflow");
                    if (hoObj == null || Convert.ToInt32(hoObj) != 0)
                    {
                        return false;
                    }
                    object rt = RuntimeOverrideReflection.GetMemberValue(comp, "rectTransform");
                    object rect = RuntimeOverrideReflection.GetMemberValue(rt, "rect");
                    object wObj = RuntimeOverrideReflection.GetMemberValue(rect, "width");
                    if (!(wObj is float))
                    {
                        return false;
                    }
                    float resolvedW;
                    if (!RuntimeOverrideReflection.TryResolveAutoSizeWrapWidth(comp, (float)wObj, out resolvedW))
                    {
                        return false;
                    }
                    float availW = resolvedW - 2f;
                    if (availW <= 4f || availW >= 100000f)
                    {
                        return false;
                    }

                    object gen = RuntimeOverrideReflection.GetMemberValue(comp, "cachedTextGeneratorForLayout");
                    if (gen == null)
                    {
                        return false;
                    }
                    float ppu = 1f;
                    object ppuObj = RuntimeOverrideReflection.GetMemberValue(comp, "pixelsPerUnit");
                    if (ppuObj is float && (float)ppuObj > 0.01f)
                    {
                        ppu = (float)ppuObj;
                    }

                    Type vec2Type = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.Vector2");
                    Type tgsType = RuntimeOverrideReflection.FindTypeInLoadedAssemblies("UnityEngine.TextGenerationSettings");
                    if (vec2Type == null || tgsType == null)
                    {
                        return false;
                    }
                    MethodInfo getGenSettings = compType.GetMethod("GetGenerationSettings", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { vec2Type }, null);
                    MethodInfo getPrefWidth = gen.GetType().GetMethod("GetPreferredWidth", BindingFlags.Public | BindingFlags.Instance, null, new Type[] { typeof(string), tgsType }, null);
                    FieldInfo hOvField = tgsType.GetField("horizontalOverflow", BindingFlags.Public | BindingFlags.Instance);
                    if (getGenSettings == null || getPrefWidth == null || hOvField == null)
                    {
                        return false;
                    }

                    object zeroVec = Activator.CreateInstance(vec2Type);
                    object settings = getGenSettings.Invoke(comp, new object[] { zeroVec });
                    if (settings == null)
                    {
                        return false;
                    }
                    hOvField.SetValue(settings, Enum.ToObject(hOvField.FieldType, 1));

                    Func<string, float> measure = delegate(string cand)
                    {
                        object pwObj = getPrefWidth.Invoke(gen, new object[] { cand, settings });
                        return (pwObj is float) ? ((float)pwObj / ppu) : 0f;
                    };
                    return RtlLineWrapper.WrapCached(cacheKey, text, availW, measure, out wrapped);
                }
            }
            catch
            {
                return false;
            }
        }
    }

    internal static class Il2CppNativeApi
    {
        [DllImport("kernel32.dll", EntryPoint = "GetModuleHandleA", CharSet = CharSet.Ansi)]
        private static extern IntPtr GetModuleHandleA(string lpModuleName);

        [DllImport("kernel32.dll", EntryPoint = "GetProcAddress", CharSet = CharSet.Ansi)]
        private static extern IntPtr GetProcAddress(IntPtr hModule, string lpProcName);

        [StructLayout(LayoutKind.Sequential)]
        private struct MEMORY_BASIC_INFORMATION
        {
            public IntPtr BaseAddress;
            public IntPtr AllocationBase;
            public uint AllocationProtect;
            public IntPtr RegionSize;
            public uint State;
            public uint Protect;
            public uint Type;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool VirtualProtect(IntPtr lpAddress, UIntPtr dwSize, uint flNewProtect, out uint lpflOldProtect);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern UIntPtr VirtualQuery(IntPtr lpAddress, out MEMORY_BASIC_INFORMATION lpBuffer, UIntPtr dwLength);

        [DllImport("kernel32.dll")]
        private static extern uint GetCurrentProcessId();

        [DllImport("user32.dll")]
        private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

        [DllImport("user32.dll")]
        private static extern bool IsWindowVisible(IntPtr hWnd);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern int GetClassNameW(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

        [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW")]
        private static extern IntPtr SetWindowLongPtr64(IntPtr hWnd, int nIndex, IntPtr dwNewLong);

        [DllImport("user32.dll", EntryPoint = "SetWindowLongW")]
        private static extern IntPtr SetWindowLong32(IntPtr hWnd, int nIndex, IntPtr dwNewLong);

        [DllImport("user32.dll")]
        private static extern IntPtr CallWindowProcW(IntPtr lpPrevWndFunc, IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern bool PostMessageW(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

        [UnmanagedFunctionPointer(CallingConvention.StdCall)]
        private delegate IntPtr WndProcDelegate(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate void Il2CppStaticVoidMethodDelegate(IntPtr methodInfo);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate void Il2CppStaticOneArgMethodDelegate(IntPtr arg0, IntPtr methodInfo);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppDomainGetDelegate();

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppThreadAttachDelegate(IntPtr domain);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate void Il2CppThreadDetachDelegate(IntPtr thread);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppThreadCurrentDelegate();

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppDomainGetAssembliesDelegate(IntPtr domain, out UIntPtr size);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppAssemblyGetImageDelegate(IntPtr assembly);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppImageGetNameDelegate(IntPtr image);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl, CharSet = CharSet.Ansi)]
        private delegate IntPtr Il2CppClassFromNameDelegate(IntPtr image, string namespaze, string name);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl, CharSet = CharSet.Ansi)]
        private delegate IntPtr Il2CppClassGetMethodFromNameDelegate(IntPtr klass, string name, int argsCount);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppClassGetMethodsDelegate(IntPtr klass, ref IntPtr iter);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppMethodGetNameDelegate(IntPtr method);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate uint Il2CppMethodGetParamCountDelegate(IntPtr method);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppMethodGetParamDelegate(IntPtr method, uint index);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl, CharSet = CharSet.Ansi)]
        private delegate IntPtr Il2CppClassGetFieldFromNameDelegate(IntPtr klass, string name);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppClassGetParentDelegate(IntPtr klass);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppClassGetTypeDelegate(IntPtr klass);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppClassFromIl2CppTypeDelegate(IntPtr type);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppClassGetNameDelegate(IntPtr klass);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppClassGetNamespaceDelegate(IntPtr klass);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppTypeGetNameDelegate(IntPtr type);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate void Il2CppFreeDelegate(IntPtr ptr);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppGcHandleNewDelegate(IntPtr obj, [MarshalAs(UnmanagedType.I1)] bool pinned);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate void Il2CppGcHandleFreeDelegate(IntPtr gchandle);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate void Il2CppGcWbarrierSetFieldDelegate(IntPtr obj, IntPtr targetAddress, IntPtr value);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppTypeGetObjectDelegate(IntPtr type);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate void Il2CppFieldGetValueDelegate(IntPtr obj, IntPtr field, IntPtr valuePtr);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate void Il2CppFieldSetValueDelegate(IntPtr obj, IntPtr field, IntPtr valuePtr);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate void Il2CppFieldStaticGetValueDelegate(IntPtr field, IntPtr valuePtr);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppRuntimeInvokeDelegate(IntPtr method, IntPtr obj, IntPtr paramsPtr, ref IntPtr exc);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate uint Il2CppArrayLengthDelegate(IntPtr array);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate int Il2CppArrayObjectHeaderSizeDelegate();

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppArrayNewDelegate(IntPtr elementTypeInfo, UIntPtr length);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppFieldGetTypeDelegate(IntPtr field);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl, CharSet = CharSet.Ansi)]
        private delegate IntPtr Il2CppStringNewDelegate(string text);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl, CharSet = CharSet.Unicode)]
        private delegate IntPtr Il2CppStringNewUtf16Delegate(string text, int len);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppStringCharsDelegate(IntPtr str);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate int Il2CppStringLengthDelegate(IntPtr str);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppObjectGetClassDelegate(IntPtr obj);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppObjectNewDelegate(IntPtr klass);

        [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
        private delegate IntPtr Il2CppObjectUnboxDelegate(IntPtr obj);

        private static bool _bound;
        public static bool IsAttached;
        private static IntPtr _domain;
        private static int _nativeOverrideAttempted;
        private static int _nativeErrorLogged;

        private static Action _mainThreadCallback;
        private static Action<string> _mainThreadLog;
        private static int _mainThreadHookState; // 0 = not installed, 1 = MethodInfo hook, 2 = WndProc hook
        private static int _mainThreadHookInstallAttempts;
        private static volatile bool _mainThreadHookFired;
        private static int _lastMainThreadTickMs;
        private static int _inMainThreadTick;
        private static IntPtr _hookedMethodInfo;
        private static IntPtr _origMethodPtr;
        private static Il2CppStaticVoidMethodDelegate _origStaticVoidDelegate;
        private static Il2CppStaticOneArgMethodDelegate _origStaticOneArgDelegate;
        private static Il2CppStaticVoidMethodDelegate _pinnedStaticVoidHook;
        private static Il2CppStaticOneArgMethodDelegate _pinnedStaticOneArgHook;
        private static IntPtr _gameWindowHwnd;
        private static IntPtr _origWndProc;
        private static WndProcDelegate _pinnedWndProcHook;
        private static bool _nativeTmpFallbackAttached;
        private static bool _nativeTmpFallbackAttempted;
        private static IntPtr _nativeArabicFontAsset;
        private static IntPtr _nativeArabicOsFont;
        private static IntPtr _nativeArabicFontAssetGcHandle;
        private static IntPtr _nativeArabicOsFontGcHandle;
        private static int _shuttingDown;
        private static IntPtr _quitHookedMethodInfo;
        private static IntPtr _quitOrigMethodPtr;
        private static Il2CppStaticVoidMethodDelegate _quitOrigDelegate;
        private static Il2CppStaticVoidMethodDelegate _pinnedQuitHook;
        private static IntPtr _isPlayingMethod;
        private static bool _isPlayingChecked;
        private static int _lastLoadedFontAssetCount;
        private const uint WM_ARABIC_MAIN_TICK = 0x8000 + 0x4152;

        public static bool IsShuttingDown
        {
            get { return Interlocked.CompareExchange(ref _shuttingDown, 0, 0) != 0; }
        }

        public static bool IsMainThreadHookInstalled
        {
            get { return _mainThreadHookState != 0; }
        }

        public static int MainThreadHookState
        {
            get { return _mainThreadHookState; }
        }

        public static bool MainThreadHookFired
        {
            get { return _mainThreadHookFired; }
        }

        public static bool ShouldRetryMainThreadHook()
        {
            return _mainThreadHookState == 1 && !_mainThreadHookFired;
        }

        private static Il2CppDomainGetDelegate _domainGet;
        private static Il2CppThreadAttachDelegate _threadAttach;
        private static Il2CppThreadDetachDelegate _threadDetach;
        private static Il2CppThreadCurrentDelegate _threadCurrent;
        private static Il2CppDomainGetAssembliesDelegate _domainGetAssemblies;
        private static Il2CppAssemblyGetImageDelegate _assemblyGetImage;
        private static Il2CppImageGetNameDelegate _imageGetName;
        private static Il2CppClassFromNameDelegate _classFromName;
        private static Il2CppClassGetMethodFromNameDelegate _classGetMethod;
        private static Il2CppClassGetMethodsDelegate _classGetMethods;
        private static Il2CppMethodGetNameDelegate _methodGetName;
        private static Il2CppMethodGetParamCountDelegate _methodGetParamCount;
        private static Il2CppMethodGetParamDelegate _methodGetParam;
        private static Il2CppClassGetFieldFromNameDelegate _classGetField;
        private static Il2CppClassGetParentDelegate _classGetParent;
        private static Il2CppClassGetTypeDelegate _classGetType;
        private static Il2CppClassFromIl2CppTypeDelegate _classFromType;
        private static Il2CppClassGetNameDelegate _classGetName;
        private static Il2CppClassGetNamespaceDelegate _classGetNamespace;
        private static Il2CppTypeGetNameDelegate _typeGetName;
        private static Il2CppFreeDelegate _il2cppFree;
        private static Il2CppGcHandleNewDelegate _gchandleNew;
        private static Il2CppGcHandleFreeDelegate _gchandleFree;
        private static Il2CppGcWbarrierSetFieldDelegate _gcWbarrierSetField;
        private static Il2CppTypeGetObjectDelegate _typeGetObject;
        private static Il2CppFieldGetValueDelegate _fieldGet;
        private static Il2CppFieldSetValueDelegate _fieldSet;
        private static Il2CppFieldStaticGetValueDelegate _fieldStaticGet;
        private static Il2CppRuntimeInvokeDelegate _runtimeInvoke;
        private static Il2CppArrayLengthDelegate _arrayLength;
        private static Il2CppArrayObjectHeaderSizeDelegate _arrayHeaderSize;
        private static Il2CppArrayNewDelegate _arrayNew;
        private static Il2CppFieldGetTypeDelegate _fieldGetType;
        private static Il2CppStringNewDelegate _stringNew;
        private static Il2CppStringNewUtf16Delegate _stringNewUtf16;
        private static Il2CppStringCharsDelegate _stringChars;
        private static Il2CppStringLengthDelegate _stringLength;
        private static Il2CppObjectGetClassDelegate _objectGetClass;
        private static Il2CppObjectNewDelegate _objectNew;
        private static Il2CppObjectUnboxDelegate _objectUnbox;

        private static Delegate BindExport(IntPtr module, string exportName, Type delegateType)
        {
            IntPtr proc = GetProcAddress(module, exportName);
            if (proc == IntPtr.Zero)
            {
                return null;
            }
            return Marshal.GetDelegateForFunctionPointer(proc, delegateType);
        }

        public static bool TryBindAndAttach(Action<string> log)
        {
            if (IsAttached)
            {
                return true;
            }
            IntPtr gameAsm = GetModuleHandleA("GameAssembly.dll");
            if (gameAsm == IntPtr.Zero)
            {
                return false;
            }

            if (!_bound)
            {
                _domainGet = BindExport(gameAsm, "il2cpp_domain_get", typeof(Il2CppDomainGetDelegate)) as Il2CppDomainGetDelegate;
                _threadAttach = BindExport(gameAsm, "il2cpp_thread_attach", typeof(Il2CppThreadAttachDelegate)) as Il2CppThreadAttachDelegate;
                _threadDetach = BindExport(gameAsm, "il2cpp_thread_detach", typeof(Il2CppThreadDetachDelegate)) as Il2CppThreadDetachDelegate;
                _threadCurrent = BindExport(gameAsm, "il2cpp_thread_current", typeof(Il2CppThreadCurrentDelegate)) as Il2CppThreadCurrentDelegate;
                _domainGetAssemblies = BindExport(gameAsm, "il2cpp_domain_get_assemblies", typeof(Il2CppDomainGetAssembliesDelegate)) as Il2CppDomainGetAssembliesDelegate;
                _assemblyGetImage = BindExport(gameAsm, "il2cpp_assembly_get_image", typeof(Il2CppAssemblyGetImageDelegate)) as Il2CppAssemblyGetImageDelegate;
                _imageGetName = BindExport(gameAsm, "il2cpp_image_get_name", typeof(Il2CppImageGetNameDelegate)) as Il2CppImageGetNameDelegate;
                _classFromName = BindExport(gameAsm, "il2cpp_class_from_name", typeof(Il2CppClassFromNameDelegate)) as Il2CppClassFromNameDelegate;
                _classGetMethod = BindExport(gameAsm, "il2cpp_class_get_method_from_name", typeof(Il2CppClassGetMethodFromNameDelegate)) as Il2CppClassGetMethodFromNameDelegate;
                _classGetMethods = BindExport(gameAsm, "il2cpp_class_get_methods", typeof(Il2CppClassGetMethodsDelegate)) as Il2CppClassGetMethodsDelegate;
                _methodGetName = BindExport(gameAsm, "il2cpp_method_get_name", typeof(Il2CppMethodGetNameDelegate)) as Il2CppMethodGetNameDelegate;
                _methodGetParamCount = BindExport(gameAsm, "il2cpp_method_get_param_count", typeof(Il2CppMethodGetParamCountDelegate)) as Il2CppMethodGetParamCountDelegate;
                _methodGetParam = BindExport(gameAsm, "il2cpp_method_get_param", typeof(Il2CppMethodGetParamDelegate)) as Il2CppMethodGetParamDelegate;
                _classGetField = BindExport(gameAsm, "il2cpp_class_get_field_from_name", typeof(Il2CppClassGetFieldFromNameDelegate)) as Il2CppClassGetFieldFromNameDelegate;
                _classGetParent = BindExport(gameAsm, "il2cpp_class_get_parent", typeof(Il2CppClassGetParentDelegate)) as Il2CppClassGetParentDelegate;
                _classGetType = BindExport(gameAsm, "il2cpp_class_get_type", typeof(Il2CppClassGetTypeDelegate)) as Il2CppClassGetTypeDelegate;
                _classFromType = (BindExport(gameAsm, "il2cpp_class_from_il2cpp_type", typeof(Il2CppClassFromIl2CppTypeDelegate))
                    ?? BindExport(gameAsm, "il2cpp_class_from_type", typeof(Il2CppClassFromIl2CppTypeDelegate))) as Il2CppClassFromIl2CppTypeDelegate;
                _classGetName = BindExport(gameAsm, "il2cpp_class_get_name", typeof(Il2CppClassGetNameDelegate)) as Il2CppClassGetNameDelegate;
                _classGetNamespace = BindExport(gameAsm, "il2cpp_class_get_namespace", typeof(Il2CppClassGetNamespaceDelegate)) as Il2CppClassGetNamespaceDelegate;
                _typeGetName = BindExport(gameAsm, "il2cpp_type_get_name", typeof(Il2CppTypeGetNameDelegate)) as Il2CppTypeGetNameDelegate;
                _il2cppFree = BindExport(gameAsm, "il2cpp_free", typeof(Il2CppFreeDelegate)) as Il2CppFreeDelegate;
                _gchandleNew = BindExport(gameAsm, "il2cpp_gchandle_new", typeof(Il2CppGcHandleNewDelegate)) as Il2CppGcHandleNewDelegate;
                _gchandleFree = BindExport(gameAsm, "il2cpp_gchandle_free", typeof(Il2CppGcHandleFreeDelegate)) as Il2CppGcHandleFreeDelegate;
                _gcWbarrierSetField = BindExport(gameAsm, "il2cpp_gc_wbarrier_set_field", typeof(Il2CppGcWbarrierSetFieldDelegate)) as Il2CppGcWbarrierSetFieldDelegate;
                _typeGetObject = BindExport(gameAsm, "il2cpp_type_get_object", typeof(Il2CppTypeGetObjectDelegate)) as Il2CppTypeGetObjectDelegate;
                _fieldGet = BindExport(gameAsm, "il2cpp_field_get_value", typeof(Il2CppFieldGetValueDelegate)) as Il2CppFieldGetValueDelegate;
                _fieldSet = BindExport(gameAsm, "il2cpp_field_set_value", typeof(Il2CppFieldSetValueDelegate)) as Il2CppFieldSetValueDelegate;
                _fieldStaticGet = BindExport(gameAsm, "il2cpp_field_static_get_value", typeof(Il2CppFieldStaticGetValueDelegate)) as Il2CppFieldStaticGetValueDelegate;
                _runtimeInvoke = BindExport(gameAsm, "il2cpp_runtime_invoke", typeof(Il2CppRuntimeInvokeDelegate)) as Il2CppRuntimeInvokeDelegate;
                _arrayLength = BindExport(gameAsm, "il2cpp_array_length", typeof(Il2CppArrayLengthDelegate)) as Il2CppArrayLengthDelegate;
                _arrayHeaderSize = BindExport(gameAsm, "il2cpp_array_object_header_size", typeof(Il2CppArrayObjectHeaderSizeDelegate)) as Il2CppArrayObjectHeaderSizeDelegate;
                _arrayNew = BindExport(gameAsm, "il2cpp_array_new", typeof(Il2CppArrayNewDelegate)) as Il2CppArrayNewDelegate;
                _fieldGetType = BindExport(gameAsm, "il2cpp_field_get_type", typeof(Il2CppFieldGetTypeDelegate)) as Il2CppFieldGetTypeDelegate;
                _stringNew = BindExport(gameAsm, "il2cpp_string_new", typeof(Il2CppStringNewDelegate)) as Il2CppStringNewDelegate;
                _stringNewUtf16 = BindExport(gameAsm, "il2cpp_string_new_utf16", typeof(Il2CppStringNewUtf16Delegate)) as Il2CppStringNewUtf16Delegate;
                _stringChars = BindExport(gameAsm, "il2cpp_string_chars", typeof(Il2CppStringCharsDelegate)) as Il2CppStringCharsDelegate;
                _stringLength = BindExport(gameAsm, "il2cpp_string_length", typeof(Il2CppStringLengthDelegate)) as Il2CppStringLengthDelegate;
                _objectGetClass = BindExport(gameAsm, "il2cpp_object_get_class", typeof(Il2CppObjectGetClassDelegate)) as Il2CppObjectGetClassDelegate;
                _objectNew = BindExport(gameAsm, "il2cpp_object_new", typeof(Il2CppObjectNewDelegate)) as Il2CppObjectNewDelegate;
                _objectUnbox = BindExport(gameAsm, "il2cpp_object_unbox", typeof(Il2CppObjectUnboxDelegate)) as Il2CppObjectUnboxDelegate;
                _bound = true;
            }

            if (_domainGet == null || _threadAttach == null)
            {
                return false;
            }

            IntPtr domain = _domainGet();
            if (domain == IntPtr.Zero)
            {
                return false;
            }

            _domain = domain;
            _threadAttach(domain);
            IsAttached = true;
            if (log != null)
            {
                log("Attached to GameAssembly.dll IL2CPP domain successfully.");
            }
            return true;
        }

        public static void EnsureCurrentThreadAttached()
        {
            if (!IsAttached || _domain == IntPtr.Zero || _threadAttach == null || IsShuttingDown)
            {
                return;
            }
            if (_threadCurrent != null)
            {
                if (_threadCurrent() != IntPtr.Zero)
                {
                    return;
                }
            }
            _threadAttach(_domain);
        }

        public static void DetachCurrentThread()
        {
            if (!IsAttached || _threadCurrent == null || _threadDetach == null || IsShuttingDown)
            {
                return;
            }
            try
            {
                IntPtr cur = _threadCurrent();
                if (cur != IntPtr.Zero)
                {
                    _threadDetach(cur);
                }
            }
            catch
            {
            }
        }

        private static string DescribeIl2CppException(IntPtr exc)
        {
            if (exc == IntPtr.Zero)
            {
                return null;
            }
            string clsName = "Exception";
            try
            {
                if (_objectGetClass != null && _classGetName != null)
                {
                    IntPtr cls = _objectGetClass(exc);
                    if (cls != IntPtr.Zero)
                    {
                        IntPtr nPtr = _classGetName(cls);
                        string n = nPtr != IntPtr.Zero ? Marshal.PtrToStringAnsi(nPtr) : null;
                        if (!string.IsNullOrEmpty(n))
                        {
                            string ns = null;
                            if (_classGetNamespace != null)
                            {
                                IntPtr nsPtr = _classGetNamespace(cls);
                                if (nsPtr != IntPtr.Zero) ns = Marshal.PtrToStringAnsi(nsPtr);
                            }
                            clsName = string.IsNullOrEmpty(ns) ? n : (ns + "." + n);
                        }
                        IntPtr msgMethod = FindMethodInHierarchy(cls, "get_Message", 0);
                        if (msgMethod != IntPtr.Zero)
                        {
                            IntPtr mExc;
                            IntPtr mStr = InvokeMethod(msgMethod, exc, null, out mExc);
                            if (mExc == IntPtr.Zero && mStr != IntPtr.Zero)
                            {
                                string msg = ReadIl2CppString(mStr);
                                if (!string.IsNullOrEmpty(msg))
                                {
                                    return clsName + ": " + msg;
                                }
                            }
                        }
                        IntPtr toStrMethod = FindMethodInHierarchy(cls, "ToString", 0);
                        if (toStrMethod != IntPtr.Zero)
                        {
                            IntPtr tExc;
                            IntPtr tStr = InvokeMethod(toStrMethod, exc, null, out tExc);
                            if (tExc == IntPtr.Zero && tStr != IntPtr.Zero)
                            {
                                string ts = ReadIl2CppString(tStr);
                                if (!string.IsNullOrEmpty(ts))
                                {
                                    return ts;
                                }
                            }
                        }
                    }
                }
            }
            catch
            {
            }
            return clsName;
        }

        public static IntPtr FindClass(string namespaze, string className)
        {
            if (!IsAttached || _domain == IntPtr.Zero || _domainGetAssemblies == null || _assemblyGetImage == null || _classFromName == null)
            {
                return IntPtr.Zero;
            }
            UIntPtr countVal;
            IntPtr assembliesPtr = _domainGetAssemblies(_domain, out countVal);
            int count = (int)(ulong)countVal;
            if (assembliesPtr == IntPtr.Zero || count <= 0)
            {
                return IntPtr.Zero;
            }
            for (int i = 0; i < count; i++)
            {
                IntPtr asm = Marshal.ReadIntPtr(assembliesPtr, i * IntPtr.Size);
                if (asm == IntPtr.Zero) continue;
                IntPtr img = _assemblyGetImage(asm);
                if (img == IntPtr.Zero) continue;
                IntPtr klass = _classFromName(img, namespaze, className);
                if (klass != IntPtr.Zero)
                {
                    return klass;
                }
            }
            return IntPtr.Zero;
        }

        public static IntPtr FindFieldInHierarchy(IntPtr klass, string fieldName)
        {
            if (_classGetField == null || string.IsNullOrEmpty(fieldName))
            {
                return IntPtr.Zero;
            }
            IntPtr cur = klass;
            while (cur != IntPtr.Zero)
            {
                IntPtr fld = _classGetField(cur, fieldName);
                if (fld != IntPtr.Zero)
                {
                    return fld;
                }
                cur = _classGetParent != null ? _classGetParent(cur) : IntPtr.Zero;
            }
            return IntPtr.Zero;
        }

        public static IntPtr FindMethodInHierarchy(IntPtr klass, string methodName, int argsCount)
        {
            if (_classGetMethod == null || string.IsNullOrEmpty(methodName))
            {
                return IntPtr.Zero;
            }
            IntPtr cur = klass;
            while (cur != IntPtr.Zero)
            {
                IntPtr m = _classGetMethod(cur, methodName, argsCount);
                if (m != IntPtr.Zero)
                {
                    return m;
                }
                cur = _classGetParent != null ? _classGetParent(cur) : IntPtr.Zero;
            }
            return IntPtr.Zero;
        }

        private static string GetIl2CppTypeFullName(IntPtr il2cppType)
        {
            if (il2cppType == IntPtr.Zero)
            {
                return null;
            }
            if (_classFromType != null && _classGetName != null)
            {
                IntPtr paramClass = _classFromType(il2cppType);
                if (paramClass != IntPtr.Zero)
                {
                    IntPtr namePtr = _classGetName(paramClass);
                    string clsName = namePtr != IntPtr.Zero ? Marshal.PtrToStringAnsi(namePtr) : null;
                    if (!string.IsNullOrEmpty(clsName))
                    {
                        string nsName = null;
                        if (_classGetNamespace != null)
                        {
                            IntPtr nsPtr = _classGetNamespace(paramClass);
                            if (nsPtr != IntPtr.Zero)
                            {
                                nsName = Marshal.PtrToStringAnsi(nsPtr);
                            }
                        }
                        return string.IsNullOrEmpty(nsName) ? clsName : (nsName + "." + clsName);
                    }
                }
            }
            if (_typeGetName != null)
            {
                IntPtr tPtr = _typeGetName(il2cppType);
                if (tPtr != IntPtr.Zero)
                {
                    string res = Marshal.PtrToStringAnsi(tPtr);
                    if (_il2cppFree != null)
                    {
                        _il2cppFree(tPtr);
                    }
                    return res;
                }
            }
            return null;
        }

        private static bool MatchesExpectedIl2CppType(string actual, string expected)
        {
            if (string.IsNullOrEmpty(expected))
            {
                return true;
            }
            if (string.IsNullOrEmpty(actual))
            {
                return false;
            }
            if (string.Equals(actual, expected, StringComparison.Ordinal))
            {
                return true;
            }
            // Reject array variants when an exact scalar/reference type is requested (e.g. System.String vs System.String[]).
            if (actual.IndexOf('[') >= 0 && expected.IndexOf('[') < 0)
            {
                return false;
            }
            return false;
        }

        private static IntPtr FindMethodByParamTypesInHierarchy(IntPtr klass, string methodName, string[] expectedParamTypes)
        {
            if (klass == IntPtr.Zero || string.IsNullOrEmpty(methodName) || expectedParamTypes == null)
            {
                return IntPtr.Zero;
            }
            if (_classGetMethods == null || _methodGetName == null || _methodGetParamCount == null || _methodGetParam == null)
            {
                return IntPtr.Zero;
            }

            uint expectedCount = (uint)expectedParamTypes.Length;
            IntPtr cur = klass;
            while (cur != IntPtr.Zero)
            {
                IntPtr iter = IntPtr.Zero;
                while (true)
                {
                    IntPtr m = _classGetMethods(cur, ref iter);
                    if (m == IntPtr.Zero)
                    {
                        break;
                    }
                    IntPtr mNamePtr = _methodGetName(m);
                    string mName = mNamePtr != IntPtr.Zero ? Marshal.PtrToStringAnsi(mNamePtr) : null;
                    if (!string.Equals(mName, methodName, StringComparison.Ordinal))
                    {
                        continue;
                    }
                    if (_methodGetParamCount(m) != expectedCount)
                    {
                        continue;
                    }
                    bool allMatch = true;
                    for (uint idx = 0; idx < expectedCount; idx++)
                    {
                        string expected = expectedParamTypes[idx];
                        if (string.IsNullOrEmpty(expected))
                        {
                            continue;
                        }
                        IntPtr paramType = _methodGetParam(m, idx);
                        string actual = GetIl2CppTypeFullName(paramType);
                        if (!MatchesExpectedIl2CppType(actual, expected))
                        {
                            allMatch = false;
                            break;
                        }
                    }
                    if (allMatch)
                    {
                        return m;
                    }
                }
                cur = _classGetParent != null ? _classGetParent(cur) : IntPtr.Zero;
            }
            return IntPtr.Zero;
        }

        private static void PinIl2CppObject(IntPtr obj, ref IntPtr handleSlot)
        {
            if (_gchandleNew == null)
            {
                return;
            }
            if (handleSlot != IntPtr.Zero)
            {
                if (_gchandleFree != null)
                {
                    _gchandleFree(handleSlot);
                }
                handleSlot = IntPtr.Zero;
            }
            if (obj != IntPtr.Zero)
            {
                handleSlot = _gchandleNew(obj, true);
            }
        }

        private static void WriteIl2CppManagedRef(IntPtr containerObj, IntPtr slotAddr, IntPtr value)
        {
            if (slotAddr == IntPtr.Zero)
            {
                return;
            }
            if (_gcWbarrierSetField != null && containerObj != IntPtr.Zero)
            {
                _gcWbarrierSetField(containerObj, slotAddr, value);
            }
            else
            {
                Marshal.WriteIntPtr(slotAddr, value);
            }
        }

        private static IntPtr InvokeMethod(IntPtr method, IntPtr obj, IntPtr[] args, out IntPtr exc)
        {
            exc = IntPtr.Zero;
            if (method == IntPtr.Zero || _runtimeInvoke == null)
            {
                return IntPtr.Zero;
            }
            IntPtr paramsPtr = IntPtr.Zero;
            try
            {
                if (args != null && args.Length > 0)
                {
                    paramsPtr = Marshal.AllocHGlobal(args.Length * IntPtr.Size);
                    for (int i = 0; i < args.Length; i++)
                    {
                        Marshal.WriteIntPtr(paramsPtr, i * IntPtr.Size, args[i]);
                    }
                }
                return _runtimeInvoke(method, obj, paramsPtr, ref exc);
            }
            finally
            {
                if (paramsPtr != IntPtr.Zero)
                {
                    Marshal.FreeHGlobal(paramsPtr);
                }
            }
        }

        public static string ReadIl2CppString(IntPtr strObj)
        {
            if (strObj == IntPtr.Zero || _stringChars == null || _stringLength == null)
            {
                return null;
            }
            int len = _stringLength(strObj);
            if (len <= 0)
            {
                return string.Empty;
            }
            IntPtr charsPtr = _stringChars(strObj);
            if (charsPtr == IntPtr.Zero)
            {
                return null;
            }
            return Marshal.PtrToStringUni(charsPtr, len);
        }

        public static IntPtr NewIl2CppString(string text)
        {
            if (text == null)
            {
                return IntPtr.Zero;
            }
            if (_stringNewUtf16 != null)
            {
                return _stringNewUtf16(text, text.Length);
            }
            if (_stringNew != null)
            {
                return _stringNew(text);
            }
            return IntPtr.Zero;
        }

        public static void ApplyNativeI2LocalizationOverrides(OverrideTranslationStore store, Action<string> log)
        {
            if (!IsAttached || store == null || !store.HasOverrides || _domain == IntPtr.Zero || _threadAttach == null)
            {
                return;
            }
            if (_fieldStaticGet == null || _fieldGet == null || _arrayLength == null || _arrayHeaderSize == null)
            {
                return;
            }

            try
            {
                EnsureCurrentThreadAttached();
                IntPtr locMgr = FindClass("I2.Loc", "LocalizationManager");
                if (locMgr == IntPtr.Zero)
                {
                    return;
                }

                IntPtr sourcesField = FindFieldInHierarchy(locMgr, "Sources");
                if (sourcesField == IntPtr.Zero)
                {
                    return;
                }

                IntPtr ptrBuf = Marshal.AllocHGlobal(IntPtr.Size);
                IntPtr intBuf = Marshal.AllocHGlobal(4);
                try
                {
                    Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                    _fieldStaticGet(sourcesField, ptrBuf);
                    IntPtr sourcesList = Marshal.ReadIntPtr(ptrBuf);
                    if (sourcesList == IntPtr.Zero)
                    {
                        return;
                    }

                    IntPtr sourcesListClass = (_objectGetClass != null ? _objectGetClass(sourcesList) : IntPtr.Zero);
                    if (sourcesListClass == IntPtr.Zero)
                    {
                        sourcesListClass = FindClass("System.Collections.Generic", "List`1");
                    }
                    IntPtr srcListItemsField = FindFieldInHierarchy(sourcesListClass, "_items");
                    IntPtr srcListSizeField = FindFieldInHierarchy(sourcesListClass, "_size");
                    if (srcListItemsField == IntPtr.Zero || srcListSizeField == IntPtr.Zero)
                    {
                        return;
                    }

                    Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                    _fieldGet(sourcesList, srcListItemsField, ptrBuf);
                    IntPtr sourcesArr = Marshal.ReadIntPtr(ptrBuf);
                    Marshal.WriteInt32(intBuf, 0);
                    _fieldGet(sourcesList, srcListSizeField, intBuf);
                    int srcCount = Marshal.ReadInt32(intBuf);
                    if (sourcesArr == IntPtr.Zero || srcCount <= 0)
                    {
                        return;
                    }

                    int headerSz = _arrayHeaderSize();
                    int applied = 0;
                    for (int s = 0; s < srcCount && s < (int)_arrayLength(sourcesArr); s++)
                    {
                        IntPtr srcObj = Marshal.ReadIntPtr(sourcesArr, headerSz + s * IntPtr.Size);
                        if (srcObj == IntPtr.Zero) continue;

                        IntPtr srcClass = (_objectGetClass != null ? _objectGetClass(srcObj) : IntPtr.Zero);
                        if (srcClass == IntPtr.Zero)
                        {
                            srcClass = FindClass("I2.Loc", "LanguageSourceData");
                        }
                        if (srcClass == IntPtr.Zero) continue;
                        IntPtr termsField = FindFieldInHierarchy(srcClass, "mTerms");
                        if (termsField == IntPtr.Zero) continue;

                        Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                        _fieldGet(srcObj, termsField, ptrBuf);
                        IntPtr termsList = Marshal.ReadIntPtr(ptrBuf);
                        if (termsList == IntPtr.Zero) continue;

                        IntPtr termsListClass = (_objectGetClass != null ? _objectGetClass(termsList) : IntPtr.Zero);
                        if (termsListClass == IntPtr.Zero)
                        {
                            termsListClass = sourcesListClass;
                        }
                        IntPtr termsItemsField = FindFieldInHierarchy(termsListClass, "_items");
                        IntPtr termsSizeField = FindFieldInHierarchy(termsListClass, "_size");
                        if (termsItemsField == IntPtr.Zero || termsSizeField == IntPtr.Zero) continue;

                        Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                        _fieldGet(termsList, termsItemsField, ptrBuf);
                        IntPtr termsArr = Marshal.ReadIntPtr(ptrBuf);
                        Marshal.WriteInt32(intBuf, 0);
                        _fieldGet(termsList, termsSizeField, intBuf);
                        int termCount = Marshal.ReadInt32(intBuf);
                        if (termsArr == IntPtr.Zero || termCount <= 0) continue;

                        IntPtr termDataClass = IntPtr.Zero;
                        IntPtr termStrField = IntPtr.Zero;
                        IntPtr termTypeField = IntPtr.Zero;
                        IntPtr langsField = IntPtr.Zero;

                        for (int t = 0; t < termCount && t < (int)_arrayLength(termsArr); t++)
                        {
                            IntPtr termObj = Marshal.ReadIntPtr(termsArr, headerSz + t * IntPtr.Size);
                            if (termObj == IntPtr.Zero) continue;

                            if (termDataClass == IntPtr.Zero)
                            {
                                termDataClass = (_objectGetClass != null ? _objectGetClass(termObj) : IntPtr.Zero);
                                if (termDataClass == IntPtr.Zero)
                                {
                                    termDataClass = FindClass("I2.Loc", "TermData");
                                }
                                if (termDataClass == IntPtr.Zero) break;
                                termStrField = FindFieldInHierarchy(termDataClass, "Term");
                                termTypeField = FindFieldInHierarchy(termDataClass, "TermType");
                                langsField = FindFieldInHierarchy(termDataClass, "Languages");
                                if (termStrField == IntPtr.Zero || langsField == IntPtr.Zero) break;
                            }

                            if (termTypeField != IntPtr.Zero)
                            {
                                Marshal.WriteInt32(intBuf, 0);
                                _fieldGet(termObj, termTypeField, intBuf);
                                if (Marshal.ReadInt32(intBuf) != 0) continue;
                            }

                            Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                            _fieldGet(termObj, termStrField, ptrBuf);
                            string termKey = ReadIl2CppString(Marshal.ReadIntPtr(ptrBuf));

                            Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                            _fieldGet(termObj, langsField, ptrBuf);
                            IntPtr langsArr = Marshal.ReadIntPtr(ptrBuf);
                            if (langsArr == IntPtr.Zero) continue;
                            int langLen = (int)_arrayLength(langsArr);
                            if (langLen <= 0) continue;

                            IntPtr firstValPtr = Marshal.ReadIntPtr(langsArr, headerSz);
                            string firstVal = ReadIl2CppString(firstValPtr);
                            string translated = null;
                            bool found = false;
                            if (!string.IsNullOrEmpty(termKey) && store.ByKey != null)
                            {
                                found = store.ByKey.TryGetValue(termKey, out translated);
                                if (!found)
                                {
                                    int slashIdx = termKey.LastIndexOf('/');
                                    if (slashIdx >= 0 && slashIdx + 1 < termKey.Length)
                                    {
                                        found = store.ByKey.TryGetValue(termKey.Substring(slashIdx + 1), out translated);
                                    }
                                }
                            }
                            if (!found)
                            {
                                found = store.TryTranslateRuntimeText(firstVal, out translated);
                            }
                            if (!found || string.IsNullOrEmpty(translated))
                            {
                                continue;
                            }
                            if (string.Equals(firstVal, translated, StringComparison.Ordinal))
                            {
                                bool allMatch = true;
                                for (int l = 1; l < langLen; l++)
                                {
                                    string otherVal = ReadIl2CppString(Marshal.ReadIntPtr(langsArr, headerSz + l * IntPtr.Size));
                                    if (!string.Equals(otherVal, translated, StringComparison.Ordinal))
                                    {
                                        allMatch = false;
                                        break;
                                    }
                                }
                                if (allMatch) continue;
                            }
                            IntPtr newPtr = NewIl2CppString(translated);
                            if (newPtr == IntPtr.Zero) continue;

                            for (int l = 0; l < langLen; l++)
                            {
                                IntPtr slotAddr = new IntPtr(langsArr.ToInt64() + headerSz + l * IntPtr.Size);
                                WriteIl2CppManagedRef(langsArr, slotAddr, newPtr);
                            }
                            applied++;
                        }
                    }

                    if (applied > 0 && Interlocked.Exchange(ref _nativeOverrideAttempted, 1) == 0 && log != null)
                    {
                        log("[IL2CPP] Native I2.Loc override pass updated " + applied + " terms.");
                    }
                }
                finally
                {
                    Marshal.FreeHGlobal(ptrBuf);
                    Marshal.FreeHGlobal(intBuf);
                }
            }
            catch (Exception ex)
            {
                if (Interlocked.Exchange(ref _nativeErrorLogged, 1) == 0 && log != null)
                {
                    log("WARNING in ApplyNativeI2LocalizationOverrides: " + ex.Message);
                }
            }
        }

        public static void TryInstallMainThreadHook(Action callback, Action<string> log)
        {
            if (!IsAttached || callback == null || IsShuttingDown)
            {
                return;
            }
            _mainThreadCallback = callback;
            _mainThreadLog = log;

            if (_quitHookedMethodInfo == IntPtr.Zero)
            {
                TryInstallApplicationQuitHook(log);
            }

            if (_mainThreadHookState == 2 && _gameWindowHwnd != IntPtr.Zero)
            {
                PostMessageW(_gameWindowHwnd, WM_ARABIC_MAIN_TICK, IntPtr.Zero, IntPtr.Zero);
                return;
            }

            if (_mainThreadHookState == 1)
            {
                if (_mainThreadHookFired)
                {
                    return;
                }
                if (Interlocked.Increment(ref _mainThreadHookInstallAttempts) < 3)
                {
                    return;
                }
                RestoreMethodInfoHook();
                if (TryInstallWndProcHook(log))
                {
                    PostMessageW(_gameWindowHwnd, WM_ARABIC_MAIN_TICK, IntPtr.Zero, IntPtr.Zero);
                }
                return;
            }

            if (TryInstallMethodInfoHook(log))
            {
                return;
            }

            if (TryInstallWndProcHook(log))
            {
                PostMessageW(_gameWindowHwnd, WM_ARABIC_MAIN_TICK, IntPtr.Zero, IntPtr.Zero);
            }
        }

        private static void TryInstallApplicationQuitHook(Action<string> log)
        {
            if (_quitHookedMethodInfo != IntPtr.Zero || IsShuttingDown)
            {
                return;
            }
            try
            {
                IntPtr appClass = FindClass("UnityEngine", "Application");
                if (appClass == IntPtr.Zero)
                {
                    return;
                }
                IntPtr methodInfo = FindMethodInHierarchy(appClass, "Internal_ApplicationQuit", 0);
                if (methodInfo == IntPtr.Zero)
                {
                    return;
                }
                IntPtr origPtr = Marshal.ReadIntPtr(methodInfo);
                if (!IsExecutableCodePointer(origPtr))
                {
                    return;
                }
                _quitOrigDelegate = Marshal.GetDelegateForFunctionPointer(
                    origPtr, typeof(Il2CppStaticVoidMethodDelegate)
                ) as Il2CppStaticVoidMethodDelegate;
                _pinnedQuitHook = new Il2CppStaticVoidMethodDelegate(HookedApplicationQuit);
                IntPtr hookPtr = Marshal.GetFunctionPointerForDelegate(_pinnedQuitHook);

                uint oldProt;
                if (!VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, 0x04u, out oldProt))
                {
                    return;
                }
                try
                {
                    Marshal.WriteIntPtr(methodInfo, hookPtr);
                }
                finally
                {
                    uint dummy;
                    VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, oldProt, out dummy);
                }
                _quitHookedMethodInfo = methodInfo;
                _quitOrigMethodPtr = origPtr;
                if (log != null)
                {
                    log("Installed IL2CPP shutdown hook on UnityEngine.Application.Internal_ApplicationQuit.");
                }
            }
            catch
            {
            }
        }

        private static void RestoreApplicationQuitHook()
        {
            IntPtr methodInfo = _quitHookedMethodInfo;
            IntPtr origPtr = _quitOrigMethodPtr;
            if (methodInfo == IntPtr.Zero || origPtr == IntPtr.Zero)
            {
                return;
            }
            _quitHookedMethodInfo = IntPtr.Zero;
            _quitOrigMethodPtr = IntPtr.Zero;
            uint oldProt;
            if (!VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, 0x04u, out oldProt))
            {
                return;
            }
            try
            {
                Marshal.WriteIntPtr(methodInfo, origPtr);
            }
            finally
            {
                uint dummy;
                VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, oldProt, out dummy);
            }
        }

        private static void HookedApplicationQuit(IntPtr methodInfo)
        {
            Il2CppStaticVoidMethodDelegate orig = _quitOrigDelegate;
            try
            {
                BeginShutdown(true);
            }
            catch
            {
            }
            try
            {
                if (orig != null)
                {
                    orig(methodInfo);
                }
            }
            catch
            {
            }
        }

        public static void BeginShutdown(bool il2cppStillAlive)
        {
            Interlocked.Exchange(ref _shuttingDown, 1);
            try
            {
                RestoreMethodInfoHook();
            }
            catch
            {
            }
            try
            {
                RestoreApplicationQuitHook();
            }
            catch
            {
            }
            if (il2cppStillAlive && _gchandleFree != null)
            {
                IntPtr hFont = Interlocked.Exchange(ref _nativeArabicFontAssetGcHandle, IntPtr.Zero);
                if (hFont != IntPtr.Zero)
                {
                    try { _gchandleFree(hFont); } catch { }
                }
                IntPtr hOs = Interlocked.Exchange(ref _nativeArabicOsFontGcHandle, IntPtr.Zero);
                if (hOs != IntPtr.Zero)
                {
                    try { _gchandleFree(hOs); } catch { }
                }
            }
        }

        private static void RestoreMethodInfoHook()
        {
            IntPtr methodInfo = _hookedMethodInfo;
            IntPtr origPtr = _origMethodPtr;
            if (methodInfo == IntPtr.Zero || origPtr == IntPtr.Zero)
            {
                return;
            }
            _hookedMethodInfo = IntPtr.Zero;
            _origMethodPtr = IntPtr.Zero;
            uint oldProt;
            if (!VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, 0x04u, out oldProt))
            {
                return;
            }
            try
            {
                Marshal.WriteIntPtr(methodInfo, origPtr);
            }
            finally
            {
                uint dummy;
                VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, oldProt, out dummy);
            }
        }

        private static bool IsExecutableCodePointer(IntPtr ptr)
        {
            if (ptr == IntPtr.Zero)
            {
                return false;
            }
            try
            {
                MEMORY_BASIC_INFORMATION mbi;
                UIntPtr queried = VirtualQuery(
                    ptr,
                    out mbi,
                    (UIntPtr)(uint)Marshal.SizeOf(typeof(MEMORY_BASIC_INFORMATION))
                );
                if (queried == UIntPtr.Zero)
                {
                    return false;
                }
                if (mbi.State != 0x1000u)
                {
                    return false;
                }
                if ((mbi.Protect & 0x101u) != 0u)
                {
                    return false;
                }
                return (mbi.Protect & 0xF0u) != 0u;
            }
            catch
            {
                return false;
            }
        }

        private static bool TryInstallMethodInfoHook(Action<string> log)
        {
            string[][] targets = new string[][]
            {
                new string[] { "UnityEngine", "Canvas", "SendWillRenderCanvases", "0" },
                new string[] { "UnityEngine", "Application", "InvokeOnBeforeRender", "0" },
                new string[] { "UnityEngine", "Camera", "FireOnPreRender", "1" }
            };

            for (int i = 0; i < targets.Length; i++)
            {
                string ns = targets[i][0];
                string cls = targets[i][1];
                string mName = targets[i][2];
                int argCount = targets[i][3] == "1" ? 1 : 0;

                IntPtr klass = FindClass(ns, cls);
                if (klass == IntPtr.Zero)
                {
                    continue;
                }
                IntPtr methodInfo = FindMethodInHierarchy(klass, mName, argCount);
                if (methodInfo == IntPtr.Zero)
                {
                    continue;
                }

                IntPtr origPtr = Marshal.ReadIntPtr(methodInfo);
                if (!IsExecutableCodePointer(origPtr))
                {
                    continue;
                }

                IntPtr hookPtr;
                if (argCount == 0)
                {
                    _origStaticVoidDelegate = Marshal.GetDelegateForFunctionPointer(
                        origPtr, typeof(Il2CppStaticVoidMethodDelegate)
                    ) as Il2CppStaticVoidMethodDelegate;
                    _pinnedStaticVoidHook = new Il2CppStaticVoidMethodDelegate(HookedStaticVoidMethod);
                    hookPtr = Marshal.GetFunctionPointerForDelegate(_pinnedStaticVoidHook);
                }
                else
                {
                    _origStaticOneArgDelegate = Marshal.GetDelegateForFunctionPointer(
                        origPtr, typeof(Il2CppStaticOneArgMethodDelegate)
                    ) as Il2CppStaticOneArgMethodDelegate;
                    _pinnedStaticOneArgHook = new Il2CppStaticOneArgMethodDelegate(HookedStaticOneArgMethod);
                    hookPtr = Marshal.GetFunctionPointerForDelegate(_pinnedStaticOneArgHook);
                }

                uint oldProt;
                if (!VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, 0x04u, out oldProt))
                {
                    continue;
                }
                try
                {
                    Marshal.WriteIntPtr(methodInfo, hookPtr);
                }
                finally
                {
                    uint dummy;
                    VirtualProtect(methodInfo, (UIntPtr)(uint)IntPtr.Size, oldProt, out dummy);
                }
                _hookedMethodInfo = methodInfo;
                _origMethodPtr = origPtr;
                _mainThreadHookState = 1;
                if (log != null)
                {
                    log("Installed Main-Thread MethodInfo hook on " + ns + "." + cls + "." + mName + ".");
                }
                return true;
            }
            return false;
        }

        private static void HookedStaticVoidMethod(IntPtr methodInfo)
        {
            try
            {
                if (_origStaticVoidDelegate != null)
                {
                    _origStaticVoidDelegate(methodInfo);
                }
            }
            catch
            {
            }
            if (IsShuttingDown)
            {
                return;
            }
            try
            {
                _mainThreadHookFired = true;
                InvokeThrottledMainThreadCallback();
            }
            catch
            {
            }
        }

        private static void HookedStaticOneArgMethod(IntPtr arg0, IntPtr methodInfo)
        {
            try
            {
                if (_origStaticOneArgDelegate != null)
                {
                    _origStaticOneArgDelegate(arg0, methodInfo);
                }
            }
            catch
            {
            }
            if (IsShuttingDown)
            {
                return;
            }
            try
            {
                _mainThreadHookFired = true;
                InvokeThrottledMainThreadCallback();
            }
            catch
            {
            }
        }

        private static bool TryInstallWndProcHook(Action<string> log)
        {
            IntPtr hwnd = FindUnityMainWindow();
            if (hwnd == IntPtr.Zero)
            {
                return false;
            }

            _pinnedWndProcHook = new WndProcDelegate(HookedWndProc);
            IntPtr hookPtr = Marshal.GetFunctionPointerForDelegate(_pinnedWndProcHook);
            _gameWindowHwnd = hwnd;
            IntPtr prev = IntPtr.Size == 8
                ? SetWindowLongPtr64(hwnd, -4, hookPtr)
                : SetWindowLong32(hwnd, -4, hookPtr);
            if (prev == IntPtr.Zero)
            {
                return false;
            }

            _origWndProc = prev;
            _mainThreadHookState = 2;
            if (log != null)
            {
                log("Installed Main-Thread WndProc hook on Unity game window.");
            }
            return true;
        }

        private static IntPtr FindUnityMainWindow()
        {
            uint pid = GetCurrentProcessId();
            IntPtr unityHwnd = IntPtr.Zero;
            IntPtr anyHwnd = IntPtr.Zero;
            EnumWindows(delegate(IntPtr hWnd, IntPtr lParam)
            {
                uint winPid;
                GetWindowThreadProcessId(hWnd, out winPid);
                if (winPid != pid || !IsWindowVisible(hWnd))
                {
                    return true;
                }
                StringBuilder sb = new StringBuilder(128);
                GetClassNameW(hWnd, sb, sb.Capacity);
                string cls = sb.ToString();
                if (string.Equals(cls, "UnityWndClass", StringComparison.Ordinal))
                {
                    unityHwnd = hWnd;
                    return false;
                }
                if (anyHwnd == IntPtr.Zero)
                {
                    anyHwnd = hWnd;
                }
                return true;
            }, IntPtr.Zero);
            return unityHwnd != IntPtr.Zero ? unityHwnd : anyHwnd;
        }

        private static IntPtr HookedWndProc(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam)
        {
            if (msg == 0x0010u || msg == 0x0002u) // WM_CLOSE / WM_DESTROY
            {
                try
                {
                    BeginShutdown(true);
                }
                catch
                {
                }
            }
            if (msg == WM_ARABIC_MAIN_TICK)
            {
                if (IsShuttingDown)
                {
                    return IntPtr.Zero;
                }
                try
                {
                    _mainThreadHookFired = true;
                    EnsureCurrentThreadAttached();
                    InvokeThrottledMainThreadCallback();
                }
                catch
                {
                }
                return IntPtr.Zero;
            }
            try
            {
                return CallWindowProcW(_origWndProc, hWnd, msg, wParam, lParam);
            }
            catch
            {
                return IntPtr.Zero;
            }
        }

        private static bool IsUnityApplicationPlaying()
        {
            if (!IsAttached || _domain == IntPtr.Zero || _runtimeInvoke == null)
            {
                return true;
            }
            try
            {
                if (!_isPlayingChecked)
                {
                    _isPlayingChecked = true;
                    IntPtr appClass = FindClass("UnityEngine", "Application");
                    if (appClass != IntPtr.Zero)
                    {
                        _isPlayingMethod = FindMethodInHierarchy(appClass, "get_isPlaying", 0);
                    }
                }
                if (_isPlayingMethod == IntPtr.Zero)
                {
                    return true;
                }
                IntPtr exc;
                IntPtr ret = InvokeMethod(_isPlayingMethod, IntPtr.Zero, null, out exc);
                if (exc == IntPtr.Zero && ret != IntPtr.Zero)
                {
                    return Marshal.ReadByte(UnboxNativeValue(ret), 0) != 0;
                }
            }
            catch
            {
            }
            return true;
        }

        private static void InvokeThrottledMainThreadCallback()
        {
            if (IsShuttingDown)
            {
                return;
            }
            int now = Environment.TickCount;
            int elapsed = unchecked(now - _lastMainThreadTickMs);
            if (_lastMainThreadTickMs != 0 && elapsed >= 0 && elapsed < 500)
            {
                return;
            }
            if (Interlocked.CompareExchange(ref _inMainThreadTick, 1, 0) != 0)
            {
                return;
            }
            try
            {
                if (IsShuttingDown)
                {
                    return;
                }
                if (!IsUnityApplicationPlaying())
                {
                    BeginShutdown(true);
                    return;
                }
                _lastMainThreadTickMs = now;
                Action cb = _mainThreadCallback;
                if (cb != null)
                {
                    cb();
                }
            }
            catch (Exception ex)
            {
                if (Interlocked.Exchange(ref _nativeErrorLogged, 1) == 0 && _mainThreadLog != null)
                {
                    _mainThreadLog("WARNING in Main-Thread callback: " + ex.Message);
                }
            }
            finally
            {
                Interlocked.Exchange(ref _inMainThreadTick, 0);
            }
        }

        private static IntPtr CreateNativeTmpFontAsset(IntPtr tmpFontAssetClass, IntPtr unityFontClass, Action<string> log)
        {
            string bundledFont = OverrideTranslationStore.FindAndRegisterBundledArabicFont(log);
            // 1) Try TMP_FontAsset.CreateFontAsset(string fontFilePath, int faceIndex, int samplingPointSize, int atlasPadding, GlyphRenderMode renderMode, int atlasWidth, int atlasHeight[, AtlasPopulationMode, bool])
            // Disambiguate strictly by parameter types so the (UnityEngine.Font, ...) overloads are never called with Il2CppString*.
            IntPtr create7Str = FindMethodByParamTypesInHierarchy(
                tmpFontAssetClass,
                "CreateFontAsset",
                new string[] { "System.String", "System.Int32", "System.Int32", "System.Int32", null, "System.Int32", "System.Int32" }
            );
            IntPtr create9Str = (create7Str == IntPtr.Zero)
                ? FindMethodByParamTypesInHierarchy(
                    tmpFontAssetClass,
                    "CreateFontAsset",
                    new string[] { "System.String", "System.Int32", "System.Int32", "System.Int32", null, "System.Int32", "System.Int32", null, "System.Boolean" }
                )
                : IntPtr.Zero;
            if (create7Str != IntPtr.Zero || create9Str != IntPtr.Zero)
            {
                string winFonts = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "Fonts");
                string[] ttfCandidates = new string[]
                {
                    bundledFont,
                    Path.Combine(winFonts, "arial.ttf"),
                    Path.Combine(winFonts, "tahoma.ttf"),
                    Path.Combine(winFonts, "segoeui.ttf")
                };
                IntPtr intBuf = Marshal.AllocHGlobal(32);
                try
                {
                    Marshal.WriteInt32(intBuf, 0, 0);      // faceIndex
                    Marshal.WriteInt32(intBuf, 4, 64);     // samplingPointSize
                    Marshal.WriteInt32(intBuf, 8, 6);      // atlasPadding
                    Marshal.WriteInt32(intBuf, 12, 4165);  // GlyphRenderMode.SDFAA
                    Marshal.WriteInt32(intBuf, 16, 1024);  // atlasWidth
                    Marshal.WriteInt32(intBuf, 20, 1024);  // atlasHeight
                    Marshal.WriteInt32(intBuf, 24, 1);     // AtlasPopulationMode.Dynamic
                    Marshal.WriteByte(intBuf, 28, 1);      // enableMultiAtlasSupport = true

                    for (int i = 0; i < ttfCandidates.Length; i++)
                    {
                        if (string.IsNullOrEmpty(ttfCandidates[i]) || !File.Exists(ttfCandidates[i])) continue;
                        IntPtr pathStr = NewIl2CppString(ttfCandidates[i]);
                        if (pathStr == IntPtr.Zero) continue;
                        IntPtr exc;
                        IntPtr fa;
                        if (create7Str != IntPtr.Zero)
                        {
                            fa = InvokeMethod(
                                create7Str,
                                IntPtr.Zero,
                                new IntPtr[]
                                {
                                    pathStr,
                                    intBuf,
                                    (IntPtr)((long)intBuf + 4),
                                    (IntPtr)((long)intBuf + 8),
                                    (IntPtr)((long)intBuf + 12),
                                    (IntPtr)((long)intBuf + 16),
                                    (IntPtr)((long)intBuf + 20)
                                },
                                out exc
                            );
                        }
                        else
                        {
                            fa = InvokeMethod(
                                create9Str,
                                IntPtr.Zero,
                                new IntPtr[]
                                {
                                    pathStr,
                                    intBuf,
                                    (IntPtr)((long)intBuf + 4),
                                    (IntPtr)((long)intBuf + 8),
                                    (IntPtr)((long)intBuf + 12),
                                    (IntPtr)((long)intBuf + 16),
                                    (IntPtr)((long)intBuf + 20),
                                    (IntPtr)((long)intBuf + 24),
                                    (IntPtr)((long)intBuf + 28)
                                },
                                out exc
                            );
                        }
                        if (exc == IntPtr.Zero && fa != IntPtr.Zero)
                        {
                            return fa;
                        }
                    }
                }
                finally
                {
                    Marshal.FreeHGlobal(intBuf);
                }
            }

            // 2) Try TMP_FontAsset.CreateFontAsset(string familyName, string styleName, int pointSize)
            IntPtr create3 = FindMethodByParamTypesInHierarchy(
                tmpFontAssetClass,
                "CreateFontAsset",
                new string[] { "System.String", "System.String", "System.Int32" }
            );
            if (create3 == IntPtr.Zero && _classGetMethods == null)
            {
                create3 = FindMethodInHierarchy(tmpFontAssetClass, "CreateFontAsset", 3);
            }
            if (create3 != IntPtr.Zero)
            {
                IntPtr sizePtr = Marshal.AllocHGlobal(4);
                Marshal.WriteInt32(sizePtr, 64);
                try
                {
                    string[] families = OverrideTranslationStore.GetBundledArabicFontFamilies(true, true);
                    IntPtr regularStr = NewIl2CppString("Regular");
                    for (int i = 0; i < families.Length; i++)
                    {
                        IntPtr famStr = NewIl2CppString(families[i]);
                        if (famStr == IntPtr.Zero) continue;
                        IntPtr exc;
                        IntPtr fa = InvokeMethod(create3, IntPtr.Zero, new IntPtr[] { famStr, regularStr, sizePtr }, out exc);
                        if (exc == IntPtr.Zero && fa != IntPtr.Zero)
                        {
                            return fa;
                        }
                    }
                }
                finally
                {
                    Marshal.FreeHGlobal(sizePtr);
                }
            }

            // 3) Try creating UnityEngine.Font + TMP_FontAsset.CreateFontAsset(Font) or CreateFontAsset(Font, ...) (7-arg or 8-arg)
            IntPtr create1 = FindMethodByParamTypesInHierarchy(
                tmpFontAssetClass,
                "CreateFontAsset",
                new string[] { "UnityEngine.Font" }
            );
            if (create1 == IntPtr.Zero && _classGetMethods == null)
            {
                create1 = FindMethodInHierarchy(tmpFontAssetClass, "CreateFontAsset", 1);
            }
            IntPtr create7Font = FindMethodByParamTypesInHierarchy(
                tmpFontAssetClass,
                "CreateFontAsset",
                new string[] { "UnityEngine.Font", "System.Int32", "System.Int32", null, "System.Int32", "System.Int32", null }
            );
            IntPtr create8Font = FindMethodByParamTypesInHierarchy(
                tmpFontAssetClass,
                "CreateFontAsset",
                new string[] { "UnityEngine.Font", "System.Int32", "System.Int32", null, "System.Int32", "System.Int32", null, "System.Boolean" }
            );
            if (create1 != IntPtr.Zero || create7Font != IntPtr.Zero || create8Font != IntPtr.Zero)
            {
                if (_nativeArabicOsFont == IntPtr.Zero)
                {
                    string[] fontNames = OverrideTranslationStore.GetBundledArabicFontFamilies(true, true);
                    IntPtr createOsFont = FindMethodByParamTypesInHierarchy(
                        unityFontClass,
                        "CreateDynamicFontFromOSFont",
                        new string[] { "System.String", "System.Int32" }
                    );
                    if (createOsFont == IntPtr.Zero && _classGetMethods == null)
                    {
                        createOsFont = FindMethodInHierarchy(unityFontClass, "CreateDynamicFontFromOSFont", 2);
                    }
                    if (createOsFont != IntPtr.Zero)
                    {
                        IntPtr sizePtr = Marshal.AllocHGlobal(4);
                        Marshal.WriteInt32(sizePtr, 32);
                        try
                        {
                            for (int i = 0; i < fontNames.Length; i++)
                            {
                                IntPtr fnStr = NewIl2CppString(fontNames[i]);
                                if (fnStr == IntPtr.Zero) continue;
                                IntPtr fExc;
                                IntPtr osFont = InvokeMethod(createOsFont, IntPtr.Zero, new IntPtr[] { fnStr, sizePtr }, out fExc);
                                if (fExc == IntPtr.Zero && osFont != IntPtr.Zero)
                                {
                                    _nativeArabicOsFont = osFont;
                                    PinIl2CppObject(_nativeArabicOsFont, ref _nativeArabicOsFontGcHandle);
                                    break;
                                }
                            }
                        }
                        finally
                        {
                            Marshal.FreeHGlobal(sizePtr);
                        }
                    }

                    if (_nativeArabicOsFont == IntPtr.Zero && _arrayNew != null && _arrayHeaderSize != null)
                    {
                        IntPtr createOsFontArr = FindMethodByParamTypesInHierarchy(
                            unityFontClass,
                            "CreateDynamicFontFromOSFont",
                            new string[] { "System.String[]", "System.Int32" }
                        );
                        IntPtr strClass = FindClass("System", "String");
                        if (createOsFontArr != IntPtr.Zero && strClass != IntPtr.Zero && fontNames.Length > 0)
                        {
                            IntPtr strArr = _arrayNew(strClass, (UIntPtr)(uint)fontNames.Length);
                            if (strArr != IntPtr.Zero)
                            {
                                int hSz = _arrayHeaderSize();
                                for (int i = 0; i < fontNames.Length; i++)
                                {
                                    IntPtr fnStr = NewIl2CppString(fontNames[i]);
                                    WriteIl2CppManagedRef(strArr, new IntPtr(strArr.ToInt64() + hSz + i * IntPtr.Size), fnStr);
                                }
                                IntPtr sizePtr = Marshal.AllocHGlobal(4);
                                Marshal.WriteInt32(sizePtr, 32);
                                try
                                {
                                    IntPtr fExc;
                                    IntPtr osFont = InvokeMethod(createOsFontArr, IntPtr.Zero, new IntPtr[] { strArr, sizePtr }, out fExc);
                                    if (fExc == IntPtr.Zero && osFont != IntPtr.Zero)
                                    {
                                        _nativeArabicOsFont = osFont;
                                        PinIl2CppObject(_nativeArabicOsFont, ref _nativeArabicOsFontGcHandle);
                                    }
                                }
                                finally
                                {
                                    Marshal.FreeHGlobal(sizePtr);
                                }
                            }
                        }
                    }

                    if (_nativeArabicOsFont == IntPtr.Zero && _objectNew != null)
                    {
                        IntPtr ctorStr = FindMethodByParamTypesInHierarchy(
                            unityFontClass,
                            ".ctor",
                            new string[] { "System.String" }
                        );
                        if (ctorStr == IntPtr.Zero && _classGetMethods == null)
                        {
                            ctorStr = FindMethodInHierarchy(unityFontClass, ".ctor", 1);
                        }
                        if (ctorStr != IntPtr.Zero)
                        {
                            for (int i = 0; i < fontNames.Length; i++)
                            {
                                IntPtr fontObj = _objectNew(unityFontClass);
                                if (fontObj == IntPtr.Zero) break;
                                IntPtr cExc;
                                InvokeMethod(ctorStr, fontObj, new IntPtr[] { NewIl2CppString(fontNames[i]) }, out cExc);
                                if (cExc == IntPtr.Zero)
                                {
                                    _nativeArabicOsFont = fontObj;
                                    PinIl2CppObject(_nativeArabicOsFont, ref _nativeArabicOsFontGcHandle);
                                    break;
                                }
                            }
                        }
                    }

                    if (_nativeArabicOsFont == IntPtr.Zero && _objectNew != null)
                    {
                        IntPtr ctor0 = FindMethodInHierarchy(unityFontClass, ".ctor", 0);
                        IntPtr fromPath2 = FindMethodInHierarchy(unityFontClass, "Internal_CreateFontFromPath", 2);
                        IntPtr fromPath1 = FindMethodInHierarchy(unityFontClass, "Internal_CreateFontFromPath", 1);
                        if (fromPath2 != IntPtr.Zero || fromPath1 != IntPtr.Zero)
                        {
                            string winFonts = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "Fonts");
                            string fallbackPath = (!string.IsNullOrEmpty(bundledFont) && File.Exists(bundledFont))
                                ? bundledFont
                                : Path.Combine(winFonts, "arial.ttf");
                            if (File.Exists(fallbackPath))
                            {
                                IntPtr fontObj = _objectNew(unityFontClass);
                                if (fontObj != IntPtr.Zero)
                                {
                                    if (ctor0 != IntPtr.Zero)
                                    {
                                        IntPtr c0Exc;
                                        InvokeMethod(ctor0, fontObj, null, out c0Exc);
                                    }
                                    IntPtr pExc;
                                    if (fromPath2 != IntPtr.Zero)
                                    {
                                        InvokeMethod(fromPath2, IntPtr.Zero, new IntPtr[] { fontObj, NewIl2CppString(fallbackPath) }, out pExc);
                                    }
                                    else
                                    {
                                        InvokeMethod(fromPath1, fontObj, new IntPtr[] { NewIl2CppString(fallbackPath) }, out pExc);
                                    }
                                    if (pExc == IntPtr.Zero)
                                    {
                                        _nativeArabicOsFont = fontObj;
                                        PinIl2CppObject(_nativeArabicOsFont, ref _nativeArabicOsFontGcHandle);
                                    }
                                }
                            }
                        }
                    }
                }

                if (_nativeArabicOsFont != IntPtr.Zero)
                {
                    if (create1 != IntPtr.Zero)
                    {
                        IntPtr faExc;
                        IntPtr fa = InvokeMethod(create1, IntPtr.Zero, new IntPtr[] { _nativeArabicOsFont }, out faExc);
                        if (faExc == IntPtr.Zero && fa != IntPtr.Zero)
                        {
                            return fa;
                        }
                    }
                    if (create7Font != IntPtr.Zero || create8Font != IntPtr.Zero)
                    {
                        IntPtr intBuf = Marshal.AllocHGlobal(24);
                        try
                        {
                            Marshal.WriteInt32(intBuf, 0, 64);     // samplingPointSize
                            Marshal.WriteInt32(intBuf, 4, 6);      // atlasPadding
                            Marshal.WriteInt32(intBuf, 8, 4165);   // GlyphRenderMode.SDFAA
                            Marshal.WriteInt32(intBuf, 12, 1024);  // atlasWidth/Height
                            Marshal.WriteInt32(intBuf, 16, 1);     // AtlasPopulationMode.Dynamic
                            Marshal.WriteByte(intBuf, 20, 1);      // enableMultiAtlasSupport = true
                            IntPtr faExc;
                            IntPtr faObj;
                            if (create7Font != IntPtr.Zero)
                            {
                                faObj = InvokeMethod(
                                    create7Font,
                                    IntPtr.Zero,
                                    new IntPtr[]
                                    {
                                        _nativeArabicOsFont,
                                        intBuf,
                                        (IntPtr)((long)intBuf + 4),
                                        (IntPtr)((long)intBuf + 8),
                                        (IntPtr)((long)intBuf + 12),
                                        (IntPtr)((long)intBuf + 12),
                                        (IntPtr)((long)intBuf + 16)
                                    },
                                    out faExc
                                );
                            }
                            else
                            {
                                faObj = InvokeMethod(
                                    create8Font,
                                    IntPtr.Zero,
                                    new IntPtr[]
                                    {
                                        _nativeArabicOsFont,
                                        intBuf,
                                        (IntPtr)((long)intBuf + 4),
                                        (IntPtr)((long)intBuf + 8),
                                        (IntPtr)((long)intBuf + 12),
                                        (IntPtr)((long)intBuf + 12),
                                        (IntPtr)((long)intBuf + 16),
                                        (IntPtr)((long)intBuf + 20)
                                    },
                                    out faExc
                                );
                            }
                            if (faExc == IntPtr.Zero && faObj != IntPtr.Zero)
                            {
                                return faObj;
                            }
                        }
                        finally
                        {
                            Marshal.FreeHGlobal(intBuf);
                        }
                    }
                }
            }

            // 4) Fallback when UnityEngine.Font constructors/OS loaders and TMP CreateFontAsset(string, ...) are stripped:
            // build a static SDF TMP_FontAsset directly via UnityEngine.TextCore.LowLevel.FontEngine + ScriptableObject.CreateInstance.
            IntPtr feFontAsset = CreateNativeTmpFontAssetViaFontEngine(tmpFontAssetClass, bundledFont, log);
            if (feFontAsset != IntPtr.Zero)
            {
                return feFontAsset;
            }

            if (log != null)
            {
                log("WARNING in CreateNativeTmpFontAsset: create7Str=" + (create7Str != IntPtr.Zero) + ", create9Str=" + (create9Str != IntPtr.Zero) + ", create7Font=" + (create7Font != IntPtr.Zero) + ", create8Font=" + (create8Font != IntPtr.Zero) + ", create3=" + (create3 != IntPtr.Zero) + ", create1=" + (create1 != IntPtr.Zero) + ", osFont=" + (_nativeArabicOsFont != IntPtr.Zero));
            }
            return IntPtr.Zero;
        }

        private static IntPtr GetOrCreateNativeListField(IntPtr ownerObj, IntPtr ownerClass, string fieldName, out IntPtr listClass)
        {
            listClass = IntPtr.Zero;
            if (ownerObj == IntPtr.Zero || ownerClass == IntPtr.Zero)
            {
                return IntPtr.Zero;
            }
            IntPtr fld = FindFieldInHierarchy(ownerClass, fieldName);
            if (fld == IntPtr.Zero)
            {
                return IntPtr.Zero;
            }
            IntPtr ptrBuf = Marshal.AllocHGlobal(IntPtr.Size);
            try
            {
                Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                if (_fieldGet != null)
                {
                    _fieldGet(ownerObj, fld, ptrBuf);
                }
                IntPtr existing = Marshal.ReadIntPtr(ptrBuf);
                if (existing != IntPtr.Zero)
                {
                    listClass = _objectGetClass != null ? _objectGetClass(existing) : IntPtr.Zero;
                    return existing;
                }
                if (_fieldGetType != null && _classFromType != null && _objectNew != null && _fieldSet != null)
                {
                    IntPtr ft = _fieldGetType(fld);
                    if (ft != IntPtr.Zero)
                    {
                        IntPtr lc = _classFromType(ft);
                        if (lc != IntPtr.Zero)
                        {
                            IntPtr created = _objectNew(lc);
                            if (created != IntPtr.Zero)
                            {
                                IntPtr ctor0 = FindMethodInHierarchy(lc, ".ctor", 0);
                                if (ctor0 != IntPtr.Zero)
                                {
                                    IntPtr cExc;
                                    InvokeMethod(ctor0, created, null, out cExc);
                                }
                                _fieldSet(ownerObj, fld, created);
                                listClass = lc;
                                return created;
                            }
                        }
                    }
                }
            }
            finally
            {
                Marshal.FreeHGlobal(ptrBuf);
            }
            return IntPtr.Zero;
        }

        private static void SetNativePropOrFieldObj(IntPtr obj, IntPtr klass, string setterName, string fieldName, IntPtr value)
        {
            if (obj == IntPtr.Zero || klass == IntPtr.Zero) return;
            if (!string.IsNullOrEmpty(setterName))
            {
                IntPtr setter = FindMethodInHierarchy(klass, setterName, 1);
                if (setter != IntPtr.Zero)
                {
                    IntPtr exc;
                    InvokeMethod(setter, obj, new IntPtr[] { value }, out exc);
                    if (exc == IntPtr.Zero) return;
                }
            }
            if (!string.IsNullOrEmpty(fieldName) && _fieldSet != null)
            {
                IntPtr fld = FindFieldInHierarchy(klass, fieldName);
                if (fld != IntPtr.Zero)
                {
                    _fieldSet(obj, fld, value);
                }
            }
        }

        private static void SetNativePropOrFieldInt(IntPtr obj, IntPtr klass, string setterName, string fieldName, int value)
        {
            if (obj == IntPtr.Zero || klass == IntPtr.Zero) return;
            IntPtr buf = Marshal.AllocHGlobal(4);
            Marshal.WriteInt32(buf, value);
            try
            {
                if (!string.IsNullOrEmpty(setterName))
                {
                    IntPtr setter = FindMethodInHierarchy(klass, setterName, 1);
                    if (setter != IntPtr.Zero)
                    {
                        IntPtr exc;
                        InvokeMethod(setter, obj, new IntPtr[] { buf }, out exc);
                        if (exc == IntPtr.Zero) return;
                    }
                }
                if (!string.IsNullOrEmpty(fieldName) && _fieldSet != null)
                {
                    IntPtr fld = FindFieldInHierarchy(klass, fieldName);
                    if (fld != IntPtr.Zero)
                    {
                        _fieldSet(obj, fld, buf);
                    }
                }
            }
            finally
            {
                Marshal.FreeHGlobal(buf);
            }
        }

        private static void SetNativePropOrFieldBool(IntPtr obj, IntPtr klass, string setterName, string fieldName, bool value)
        {
            if (obj == IntPtr.Zero || klass == IntPtr.Zero) return;
            IntPtr buf = Marshal.AllocHGlobal(1);
            Marshal.WriteByte(buf, value ? (byte)1 : (byte)0);
            try
            {
                if (!string.IsNullOrEmpty(setterName))
                {
                    IntPtr setter = FindMethodInHierarchy(klass, setterName, 1);
                    if (setter != IntPtr.Zero)
                    {
                        IntPtr exc;
                        InvokeMethod(setter, obj, new IntPtr[] { buf }, out exc);
                        if (exc == IntPtr.Zero) return;
                    }
                }
                if (!string.IsNullOrEmpty(fieldName) && _fieldSet != null)
                {
                    IntPtr fld = FindFieldInHierarchy(klass, fieldName);
                    if (fld != IntPtr.Zero)
                    {
                        _fieldSet(obj, fld, buf);
                    }
                }
            }
            finally
            {
                Marshal.FreeHGlobal(buf);
            }
        }

        private static IntPtr GetNativeMobileSdfShader(IntPtr tmpSettingsClass, IntPtr tmpFontAssetClass, Action<string> log)
        {
            IntPtr shaderUtilClass = FindClass("TMPro", "ShaderUtilities");
            if (shaderUtilClass != IntPtr.Zero)
            {
                IntPtr getRef = FindMethodInHierarchy(shaderUtilClass, "get_ShaderRef_MobileSDF", 0);
                if (getRef != IntPtr.Zero)
                {
                    IntPtr exc;
                    IntPtr s = InvokeMethod(getRef, IntPtr.Zero, null, out exc);
                    if (exc == IntPtr.Zero && s != IntPtr.Zero) return s;
                }
            }

            IntPtr shaderClass = FindClass("UnityEngine", "Shader");
            if (shaderClass != IntPtr.Zero)
            {
                IntPtr findMethod = FindMethodByParamTypesInHierarchy(shaderClass, "Find", new string[] { "System.String" });
                if (findMethod == IntPtr.Zero) findMethod = FindMethodInHierarchy(shaderClass, "Find", 1);
                if (findMethod != IntPtr.Zero)
                {
                    string[] names = new string[] { "TextMeshPro/Mobile/Distance Field", "TextMeshPro/Distance Field" };
                    for (int i = 0; i < names.Length; i++)
                    {
                        IntPtr exc;
                        IntPtr s = InvokeMethod(findMethod, IntPtr.Zero, new IntPtr[] { NewIl2CppString(names[i]) }, out exc);
                        if (exc == IntPtr.Zero && s != IntPtr.Zero) return s;
                    }
                }
            }

            IntPtr materialField = FindFieldInHierarchy(tmpFontAssetClass, "material");
            IntPtr getMatMethod = FindMethodInHierarchy(tmpFontAssetClass, "get_material", 0);
            IntPtr matClass = FindClass("UnityEngine", "Material");
            IntPtr getShaderMethod = matClass != IntPtr.Zero ? FindMethodInHierarchy(matClass, "get_shader", 0) : IntPtr.Zero;
            if (getShaderMethod == IntPtr.Zero)
            {
                return IntPtr.Zero;
            }

            IntPtr ptrBuf = Marshal.AllocHGlobal(IntPtr.Size);
            try
            {
                if (tmpSettingsClass != IntPtr.Zero)
                {
                    IntPtr getDefFont = FindMethodInHierarchy(tmpSettingsClass, "get_defaultFontAsset", 0);
                    if (getDefFont != IntPtr.Zero)
                    {
                        IntPtr dfExc;
                        IntPtr defFa = InvokeMethod(getDefFont, IntPtr.Zero, null, out dfExc);
                        if (dfExc == IntPtr.Zero && defFa != IntPtr.Zero)
                        {
                            IntPtr mat = IntPtr.Zero;
                            if (getMatMethod != IntPtr.Zero)
                            {
                                IntPtr mExc;
                                mat = InvokeMethod(getMatMethod, defFa, null, out mExc);
                                if (mExc != IntPtr.Zero) mat = IntPtr.Zero;
                            }
                            if (mat == IntPtr.Zero && materialField != IntPtr.Zero && _fieldGet != null)
                            {
                                Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                                _fieldGet(defFa, materialField, ptrBuf);
                                mat = Marshal.ReadIntPtr(ptrBuf);
                            }
                            if (mat != IntPtr.Zero)
                            {
                                IntPtr sExc;
                                IntPtr s = InvokeMethod(getShaderMethod, mat, null, out sExc);
                                if (sExc == IntPtr.Zero && s != IntPtr.Zero) return s;
                            }
                        }
                    }
                }

                IntPtr resClass = FindClass("UnityEngine", "Resources");
                IntPtr findAll = FindMethodInHierarchy(resClass, "FindObjectsOfTypeAll", 1);
                if (findAll == IntPtr.Zero)
                {
                    IntPtr apiClass = FindClass("UnityEngine", "ResourcesAPIInternal");
                    findAll = FindMethodInHierarchy(apiClass, "FindObjectsOfTypeAll", 1);
                }
                if (findAll != IntPtr.Zero && _classGetType != null && _typeGetObject != null && _arrayLength != null && _arrayHeaderSize != null)
                {
                    IntPtr faType = _classGetType(tmpFontAssetClass);
                    IntPtr faTypeObj = faType != IntPtr.Zero ? _typeGetObject(faType) : IntPtr.Zero;
                    if (faTypeObj != IntPtr.Zero)
                    {
                        IntPtr arrExc;
                        IntPtr arr = InvokeMethod(findAll, IntPtr.Zero, new IntPtr[] { faTypeObj }, out arrExc);
                        if (arrExc == IntPtr.Zero && arr != IntPtr.Zero)
                        {
                            int cnt = (int)_arrayLength(arr);
                            int hSz = _arrayHeaderSize();
                            for (int i = 0; i < cnt; i++)
                            {
                                IntPtr faObj = Marshal.ReadIntPtr(arr, hSz + i * IntPtr.Size);
                                if (faObj == IntPtr.Zero) continue;
                                IntPtr mat = IntPtr.Zero;
                                if (getMatMethod != IntPtr.Zero)
                                {
                                    IntPtr mExc;
                                    mat = InvokeMethod(getMatMethod, faObj, null, out mExc);
                                    if (mExc != IntPtr.Zero) mat = IntPtr.Zero;
                                }
                                if (mat == IntPtr.Zero && materialField != IntPtr.Zero && _fieldGet != null)
                                {
                                    Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                                    _fieldGet(faObj, materialField, ptrBuf);
                                    mat = Marshal.ReadIntPtr(ptrBuf);
                                }
                                if (mat != IntPtr.Zero)
                                {
                                    IntPtr sExc;
                                    IntPtr s = InvokeMethod(getShaderMethod, mat, null, out sExc);
                                    if (sExc == IntPtr.Zero && s != IntPtr.Zero) return s;
                                }
                            }
                        }
                    }
                }
            }
            finally
            {
                Marshal.FreeHGlobal(ptrBuf);
            }

            if (log != null) log("WARNING in GetNativeMobileSdfShader: No SDF shader found.");
            return IntPtr.Zero;
        }

        private static List<uint> BuildPrioritizedArabicCodepoints()
        {
            List<uint> ordered = new List<uint>();
            Dictionary<uint, bool> seen = new Dictionary<uint, bool>();

            // 1) Arabic Presentation Forms-B first (excluding U+FEFF BOM)
            for (uint cp = 0xFE70; cp <= 0xFEFE; cp++)
            {
                if (!seen.ContainsKey(cp))
                {
                    seen[cp] = true;
                    ordered.Add(cp);
                }
            }

            // 2) Core Arabic punctuation, letters, and Eastern digits
            uint[] corePunct = new uint[] { 0x060C, 0x061B, 0x061F, 0x0640 };
            for (int i = 0; i < corePunct.Length; i++)
            {
                uint cp = corePunct[i];
                if (!seen.ContainsKey(cp))
                {
                    seen[cp] = true;
                    ordered.Add(cp);
                }
            }
            for (uint cp = 0x0621; cp <= 0x064A; cp++)
            {
                if (!seen.ContainsKey(cp))
                {
                    seen[cp] = true;
                    ordered.Add(cp);
                }
            }
            for (uint cp = 0x0660; cp <= 0x0669; cp++)
            {
                if (!seen.ContainsKey(cp))
                {
                    seen[cp] = true;
                    ordered.Add(cp);
                }
            }

            // 3) Remaining codepoints from OverrideTranslationStore (skip U+061C & U+FEFF zero-width marks)
            List<uint> all = OverrideTranslationStore.GetArabicTargetCodepoints();
            for (int i = 0; i < all.Count; i++)
            {
                uint cp = all[i];
                if (cp == 0x061C || cp == 0xFEFF) continue;
                if (!seen.ContainsKey(cp))
                {
                    seen[cp] = true;
                    ordered.Add(cp);
                }
            }
            return ordered;
        }

        private static IntPtr GetNativeDictFromPropOrField(IntPtr obj, IntPtr klass, string getterName, string fieldName)
        {
            if (obj == IntPtr.Zero || klass == IntPtr.Zero) return IntPtr.Zero;
            if (!string.IsNullOrEmpty(getterName))
            {
                IntPtr getter = FindMethodInHierarchy(klass, getterName, 0);
                if (getter != IntPtr.Zero)
                {
                    IntPtr exc;
                    IntPtr val = InvokeMethod(getter, obj, null, out exc);
                    if (exc == IntPtr.Zero && val != IntPtr.Zero) return val;
                }
            }
            if (!string.IsNullOrEmpty(fieldName) && _fieldGet != null)
            {
                IntPtr fld = FindFieldInHierarchy(klass, fieldName);
                if (fld != IntPtr.Zero)
                {
                    IntPtr ptrBuf = Marshal.AllocHGlobal(IntPtr.Size);
                    try
                    {
                        Marshal.WriteIntPtr(ptrBuf, IntPtr.Zero);
                        _fieldGet(obj, fld, ptrBuf);
                        return Marshal.ReadIntPtr(ptrBuf);
                    }
                    finally
                    {
                        Marshal.FreeHGlobal(ptrBuf);
                    }
                }
            }
            return IntPtr.Zero;
        }

        private static int GetNativeDictCount(IntPtr dictObj)
        {
            if (dictObj == IntPtr.Zero || _objectGetClass == null) return -1;
            IntPtr dc = _objectGetClass(dictObj);
            if (dc == IntPtr.Zero) return -1;
            IntPtr getCount = FindMethodInHierarchy(dc, "get_Count", 0);
            if (getCount == IntPtr.Zero) return -1;
            IntPtr exc;
            IntPtr ret = InvokeMethod(getCount, dictObj, null, out exc);
            if (exc != IntPtr.Zero || ret == IntPtr.Zero) return -1;
            return Marshal.ReadInt32(UnboxNativeValue(ret), 0);
        }

        private static bool NativeDictContainsUIntKey(IntPtr dictObj, IntPtr containsMethod, IntPtr keyBuf, uint key)
        {
            if (dictObj == IntPtr.Zero || containsMethod == IntPtr.Zero) return false;
            Marshal.WriteInt32(keyBuf, 0, unchecked((int)key));
            IntPtr exc;
            IntPtr ret = InvokeMethod(containsMethod, dictObj, new IntPtr[] { keyBuf }, out exc);
            if (exc != IntPtr.Zero || ret == IntPtr.Zero) return false;
            return Marshal.ReadByte(UnboxNativeValue(ret), 0) != 0;
        }

        private static bool NativeDictAddUIntKey(IntPtr dictObj, IntPtr addMethod, IntPtr keyBuf, uint key, IntPtr valObj)
        {
            if (dictObj == IntPtr.Zero || addMethod == IntPtr.Zero || valObj == IntPtr.Zero) return false;
            Marshal.WriteInt32(keyBuf, 0, unchecked((int)key));
            IntPtr exc;
            InvokeMethod(addMethod, dictObj, new IntPtr[] { keyBuf, valObj }, out exc);
            return exc == IntPtr.Zero;
        }

        private static IntPtr CreateNativeTmpFontAssetViaFontEngine(IntPtr tmpFontAssetClass, string bundledFont, Action<string> log)
        {
            if (tmpFontAssetClass == IntPtr.Zero || _objectNew == null || _arrayNew == null || _arrayHeaderSize == null || _classGetType == null || _typeGetObject == null)
            {
                return IntPtr.Zero;
            }

            try
            {
                string fontPath = bundledFont;
                if (string.IsNullOrEmpty(fontPath) || !File.Exists(fontPath))
                {
                    string winFonts = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "Fonts");
                    string[] fallbacks = new string[]
                    {
                        Path.Combine(winFonts, "arial.ttf"),
                        Path.Combine(winFonts, "tahoma.ttf"),
                        Path.Combine(winFonts, "segoeui.ttf")
                    };
                    for (int i = 0; i < fallbacks.Length; i++)
                    {
                        if (File.Exists(fallbacks[i]))
                        {
                            fontPath = fallbacks[i];
                            break;
                        }
                    }
                }
                if (string.IsNullOrEmpty(fontPath) || !File.Exists(fontPath))
                {
                    return IntPtr.Zero;
                }

                IntPtr fontEngineClass = FindClass("UnityEngine.TextCore.LowLevel", "FontEngine");
                IntPtr scriptableObjClass = FindClass("UnityEngine", "ScriptableObject");
                IntPtr texClass = FindClass("UnityEngine", "Texture2D");
                IntPtr matClass = FindClass("UnityEngine", "Material");
                IntPtr glyphClass = FindClass("UnityEngine.TextCore", "Glyph");
                IntPtr glyphRectClass = FindClass("UnityEngine.TextCore", "GlyphRect");
                IntPtr tmpCharClass = FindClass("TMPro", "TMP_Character");
                IntPtr tmpSettingsClass = FindClass("TMPro", "TMP_Settings");
                if (fontEngineClass == IntPtr.Zero || scriptableObjClass == IntPtr.Zero || texClass == IntPtr.Zero ||
                    matClass == IntPtr.Zero || glyphClass == IntPtr.Zero || glyphRectClass == IntPtr.Zero || tmpCharClass == IntPtr.Zero)
                {
                    return IntPtr.Zero;
                }

                IntPtr initFeMethod = FindMethodInHierarchy(fontEngineClass, "InitializeFontEngine", 0);
                IntPtr loadFace3Method = FindMethodByParamTypesInHierarchy(fontEngineClass, "LoadFontFace", new string[] { "System.String", "System.Int32", "System.Int32" });
                IntPtr loadFace2Method = loadFace3Method == IntPtr.Zero
                    ? FindMethodByParamTypesInHierarchy(fontEngineClass, "LoadFontFace", new string[] { "System.String", "System.Int32" })
                    : IntPtr.Zero;
                IntPtr getFaceInfoMethod = FindMethodInHierarchy(fontEngineClass, "GetFaceInfo", 0);
                IntPtr getGlyphIdxMethod = FindMethodByParamTypesInHierarchy(fontEngineClass, "GetGlyphIndex", new string[] { "System.UInt32" });
                if (getGlyphIdxMethod == IntPtr.Zero) getGlyphIdxMethod = FindMethodInHierarchy(fontEngineClass, "GetGlyphIndex", 1);
                IntPtr tryAddGlyphMethod = FindMethodByParamTypesInHierarchy(
                    fontEngineClass,
                    "TryAddGlyphToTexture",
                    new string[] { "System.UInt32", "System.Int32", null, null, null, null, "UnityEngine.Texture2D", null }
                );
                IntPtr resetAtlasMethod = FindMethodInHierarchy(fontEngineClass, "ResetAtlasTexture", 1);

                IntPtr createInstanceMethod = FindMethodByParamTypesInHierarchy(scriptableObjClass, "CreateInstance", new string[] { "System.Type" });
                IntPtr texCtor4 = FindMethodByParamTypesInHierarchy(texClass, ".ctor", new string[] { "System.Int32", "System.Int32", "UnityEngine.TextureFormat", "System.Boolean" });
                IntPtr texApply2 = FindMethodByParamTypesInHierarchy(texClass, "Apply", new string[] { "System.Boolean", "System.Boolean" });
                IntPtr matCtorShader = FindMethodByParamTypesInHierarchy(matClass, ".ctor", new string[] { "UnityEngine.Shader" });
                IntPtr matSetTexStr = FindMethodByParamTypesInHierarchy(matClass, "SetTexture", new string[] { "System.String", "UnityEngine.Texture" });
                IntPtr matSetFloatStr = FindMethodByParamTypesInHierarchy(matClass, "SetFloat", new string[] { "System.String", "System.Single" });
                IntPtr glyphRectCtor4 = FindMethodByParamTypesInHierarchy(glyphRectClass, ".ctor", new string[] { "System.Int32", "System.Int32", "System.Int32", "System.Int32" });
                IntPtr charCtor3 = FindMethodByParamTypesInHierarchy(tmpCharClass, ".ctor", new string[] { "System.UInt32", "TMPro.TMP_FontAsset", "UnityEngine.TextCore.Glyph" });
                IntPtr charCtor2 = charCtor3 == IntPtr.Zero
                    ? FindMethodByParamTypesInHierarchy(tmpCharClass, ".ctor", new string[] { "System.UInt32", "UnityEngine.TextCore.Glyph" })
                    : IntPtr.Zero;

                if ((loadFace3Method == IntPtr.Zero && loadFace2Method == IntPtr.Zero) || getFaceInfoMethod == IntPtr.Zero ||
                    getGlyphIdxMethod == IntPtr.Zero || tryAddGlyphMethod == IntPtr.Zero || createInstanceMethod == IntPtr.Zero ||
                    texCtor4 == IntPtr.Zero || matCtorShader == IntPtr.Zero || glyphRectCtor4 == IntPtr.Zero ||
                    (charCtor3 == IntPtr.Zero && charCtor2 == IntPtr.Zero))
                {
                    if (log != null)
                    {
                        log("WARNING in CreateNativeTmpFontAssetViaFontEngine: missing FontEngine/TMP APIs (load=" + (loadFace3Method != IntPtr.Zero || loadFace2Method != IntPtr.Zero) + ", tryAdd=" + (tryAddGlyphMethod != IntPtr.Zero) + ", charCtor=" + (charCtor3 != IntPtr.Zero || charCtor2 != IntPtr.Zero) + ").");
                    }
                    return IntPtr.Zero;
                }

                IntPtr sdfShader = GetNativeMobileSdfShader(tmpSettingsClass, tmpFontAssetClass, log);
                if (sdfShader == IntPtr.Zero)
                {
                    return IntPtr.Zero;
                }

                const int pointSize = 48;
                const int padding = 5;
                const int atlasW = 2048;
                const int atlasH = 2048;
                const int glyphPackingBestShortSide = 0;
                const int glyphRenderModeSdfaa = 4165;
                const int textureFormatAlpha8 = 1;

                if (initFeMethod != IntPtr.Zero)
                {
                    IntPtr initExc;
                    InvokeMethod(initFeMethod, IntPtr.Zero, null, out initExc);
                }

                IntPtr workBuf = Marshal.AllocHGlobal(64);
                IntPtr tempFaPin = IntPtr.Zero;
                IntPtr tempTexPin = IntPtr.Zero;
                try
                {
                    // Load font face from TTF file
                    Marshal.WriteInt32(workBuf, 0, pointSize);
                    Marshal.WriteInt32(workBuf, 4, 0); // faceIndex
                    IntPtr pathStr = NewIl2CppString(fontPath);
                    IntPtr loadExc;
                    IntPtr loadRet = (loadFace3Method != IntPtr.Zero)
                        ? InvokeMethod(loadFace3Method, IntPtr.Zero, new IntPtr[] { pathStr, workBuf, (IntPtr)((long)workBuf + 4) }, out loadExc)
                        : InvokeMethod(loadFace2Method, IntPtr.Zero, new IntPtr[] { pathStr, workBuf }, out loadExc);
                    if (loadExc != IntPtr.Zero || loadRet == IntPtr.Zero)
                    {
                        if (log != null) log("WARNING in CreateNativeTmpFontAssetViaFontEngine: FontEngine.LoadFontFace threw exception.");
                        return IntPtr.Zero;
                    }
                    int loadErr = Marshal.ReadInt32(UnboxNativeValue(loadRet), 0);
                    if (loadErr != 0)
                    {
                        if (log != null) log("WARNING in CreateNativeTmpFontAssetViaFontEngine: FontEngine.LoadFontFace returned error " + loadErr);
                        return IntPtr.Zero;
                    }

                    IntPtr fiExc;
                    IntPtr boxedFaceInfo = InvokeMethod(getFaceInfoMethod, IntPtr.Zero, null, out fiExc);
                    if (fiExc != IntPtr.Zero || boxedFaceInfo == IntPtr.Zero)
                    {
                        return IntPtr.Zero;
                    }

                    // Create TMP_FontAsset via ScriptableObject.CreateInstance(typeof(TMP_FontAsset))
                    IntPtr faTypeObj = _typeGetObject(_classGetType(tmpFontAssetClass));
                    IntPtr ciExc;
                    IntPtr fa = InvokeMethod(createInstanceMethod, IntPtr.Zero, new IntPtr[] { faTypeObj }, out ciExc);
                    if (ciExc != IntPtr.Zero || fa == IntPtr.Zero)
                    {
                        return IntPtr.Zero;
                    }
                    PinIl2CppObject(fa, ref tempFaPin);

                    // Create Texture2D(atlasW, atlasH, Alpha8, false)
                    IntPtr tex = _objectNew(texClass);
                    if (tex == IntPtr.Zero) return IntPtr.Zero;
                    PinIl2CppObject(tex, ref tempTexPin);
                    Marshal.WriteInt32(workBuf, 0, atlasW);
                    Marshal.WriteInt32(workBuf, 4, atlasH);
                    Marshal.WriteInt32(workBuf, 8, textureFormatAlpha8);
                    Marshal.WriteByte(workBuf, 12, 0); // mipChain = false
                    IntPtr texExc;
                    InvokeMethod(texCtor4, tex, new IntPtr[] { workBuf, (IntPtr)((long)workBuf + 4), (IntPtr)((long)workBuf + 8), (IntPtr)((long)workBuf + 12) }, out texExc);
                    if (texExc != IntPtr.Zero) return IntPtr.Zero;

                    if (resetAtlasMethod != IntPtr.Zero)
                    {
                        IntPtr raExc;
                        InvokeMethod(resetAtlasMethod, IntPtr.Zero, new IntPtr[] { tex }, out raExc);
                    }

                    IntPtr freeListClass, usedListClass, glyphListClass, charListClass;
                    IntPtr freeRects = GetOrCreateNativeListField(fa, tmpFontAssetClass, "m_FreeGlyphRects", out freeListClass);
                    IntPtr usedRects = GetOrCreateNativeListField(fa, tmpFontAssetClass, "m_UsedGlyphRects", out usedListClass);
                    IntPtr glyphList = GetOrCreateNativeListField(fa, tmpFontAssetClass, "m_GlyphTable", out glyphListClass);
                    IntPtr charList = GetOrCreateNativeListField(fa, tmpFontAssetClass, "m_CharacterTable", out charListClass);
                    if (freeRects == IntPtr.Zero || usedRects == IntPtr.Zero || glyphList == IntPtr.Zero || charList == IntPtr.Zero ||
                        freeListClass == IntPtr.Zero || glyphListClass == IntPtr.Zero || charListClass == IntPtr.Zero)
                    {
                        if (log != null) log("WARNING in CreateNativeTmpFontAssetViaFontEngine: Failed to resolve TMP_FontAsset list fields.");
                        return IntPtr.Zero;
                    }

                    IntPtr freeAdd = FindMethodInHierarchy(freeListClass, "Add", 1);
                    IntPtr glyphAdd = FindMethodInHierarchy(glyphListClass, "Add", 1);
                    IntPtr charAdd = FindMethodInHierarchy(charListClass, "Add", 1);
                    if (freeAdd == IntPtr.Zero || glyphAdd == IntPtr.Zero || charAdd == IntPtr.Zero)
                    {
                        return IntPtr.Zero;
                    }

                    // Clear lists if needed and seed initial free rect (0, 0, atlasW - 1, atlasH - 1)
                    IntPtr freeClear = FindMethodInHierarchy(freeListClass, "Clear", 0);
                    if (freeClear != IntPtr.Zero) { IntPtr ce; InvokeMethod(freeClear, freeRects, null, out ce); }
                    IntPtr usedClear = usedListClass != IntPtr.Zero ? FindMethodInHierarchy(usedListClass, "Clear", 0) : IntPtr.Zero;
                    if (usedClear != IntPtr.Zero) { IntPtr ce; InvokeMethod(usedClear, usedRects, null, out ce); }
                    IntPtr glyphClear = FindMethodInHierarchy(glyphListClass, "Clear", 0);
                    if (glyphClear != IntPtr.Zero) { IntPtr ce; InvokeMethod(glyphClear, glyphList, null, out ce); }
                    IntPtr charClear = FindMethodInHierarchy(charListClass, "Clear", 0);
                    if (charClear != IntPtr.Zero) { IntPtr ce; InvokeMethod(charClear, charList, null, out ce); }

                    IntPtr boxedRect = _objectNew(glyphRectClass);
                    if (boxedRect == IntPtr.Zero) return IntPtr.Zero;
                    IntPtr rectPtr = UnboxNativeValue(boxedRect);
                    Marshal.WriteInt32(workBuf, 0, 0);
                    Marshal.WriteInt32(workBuf, 4, 0);
                    Marshal.WriteInt32(workBuf, 8, atlasW - 1);
                    Marshal.WriteInt32(workBuf, 12, atlasH - 1);
                    IntPtr rCtorExc;
                    InvokeMethod(glyphRectCtor4, rectPtr, new IntPtr[] { workBuf, (IntPtr)((long)workBuf + 4), (IntPtr)((long)workBuf + 8), (IntPtr)((long)workBuf + 12) }, out rCtorExc);
                    if (rCtorExc != IntPtr.Zero) return IntPtr.Zero;
                    IntPtr rAddExc;
                    InvokeMethod(freeAdd, freeRects, new IntPtr[] { rectPtr }, out rAddExc);
                    if (rAddExc != IntPtr.Zero) return IntPtr.Zero;

                    // Pack target Arabic codepoints (Presentation Forms-B first)
                    IntPtr setAtlasIndexMethod = FindMethodInHierarchy(glyphClass, "set_atlasIndex", 1);
                    IntPtr getGlyphIdProp = FindMethodInHierarchy(glyphClass, "get_index", 0);
                    IntPtr setTextAssetMethod = FindMethodInHierarchy(tmpCharClass, "set_textAsset", 1);
                    IntPtr setCharGlyphMethod = FindMethodInHierarchy(tmpCharClass, "set_glyph", 1);

                    List<uint> targetCps = BuildPrioritizedArabicCodepoints();
                    Dictionary<uint, IntPtr> glyphByIndex = new Dictionary<uint, IntPtr>();
                    List<uint> packedCps = new List<uint>();
                    List<IntPtr> packedChars = new List<IntPtr>();
                    List<IntPtr> packedGlyphs = new List<IntPtr>();
                    List<uint> packedGids = new List<uint>();

                    Marshal.WriteInt32(workBuf, 8, padding);
                    Marshal.WriteInt32(workBuf, 12, glyphPackingBestShortSide);
                    Marshal.WriteInt32(workBuf, 16, glyphRenderModeSdfaa);
                    Marshal.WriteInt32(workBuf, 20, 0); // zero int for atlasIndex

                    IntPtr outGlyphSlot = (IntPtr)((long)workBuf + 32);
                    int uniqueCount = 0;
                    int charCount = 0;
                    int giExcCount = 0, agExcCount = 0, gaExcCount = 0, chExcCount = 0, caExcCount = 0;

                    for (int i = 0; i < targetCps.Count; i++)
                    {
                        uint cp = targetCps[i];
                        Marshal.WriteInt32(workBuf, 0, unchecked((int)cp));
                        IntPtr giExc;
                        IntPtr giRet = InvokeMethod(getGlyphIdxMethod, IntPtr.Zero, new IntPtr[] { workBuf }, out giExc);
                        if (giExc != IntPtr.Zero || giRet == IntPtr.Zero)
                        {
                            if (giExc != IntPtr.Zero) giExcCount++;
                            continue;
                        }
                        uint glyphIndex = unchecked((uint)Marshal.ReadInt32(UnboxNativeValue(giRet), 0));
                        if (glyphIndex == 0) continue;

                        IntPtr glyphObj;
                        if (!glyphByIndex.TryGetValue(glyphIndex, out glyphObj))
                        {
                            Marshal.WriteInt32(workBuf, 4, unchecked((int)glyphIndex));
                            Marshal.WriteIntPtr(outGlyphSlot, IntPtr.Zero);
                            IntPtr agExc;
                            IntPtr agRet = InvokeMethod(
                                tryAddGlyphMethod,
                                IntPtr.Zero,
                                new IntPtr[]
                                {
                                    (IntPtr)((long)workBuf + 4),
                                    (IntPtr)((long)workBuf + 8),
                                    (IntPtr)((long)workBuf + 12),
                                    freeRects,
                                    usedRects,
                                    (IntPtr)((long)workBuf + 16),
                                    tex,
                                    outGlyphSlot
                                },
                                out agExc
                            );
                            if (agExc != IntPtr.Zero || agRet == IntPtr.Zero)
                            {
                                if (agExc != IntPtr.Zero) agExcCount++;
                                continue;
                            }
                            if (Marshal.ReadByte(UnboxNativeValue(agRet), 0) == 0) continue;
                            glyphObj = Marshal.ReadIntPtr(outGlyphSlot);
                            if (glyphObj == IntPtr.Zero) continue;

                            if (setAtlasIndexMethod != IntPtr.Zero)
                            {
                                IntPtr aiExc;
                                InvokeMethod(setAtlasIndexMethod, glyphObj, new IntPtr[] { (IntPtr)((long)workBuf + 20) }, out aiExc);
                            }
                            IntPtr gaExc;
                            InvokeMethod(glyphAdd, glyphList, new IntPtr[] { glyphObj }, out gaExc);
                            if (gaExc != IntPtr.Zero)
                            {
                                gaExcCount++;
                                continue;
                            }

                            uint actualGid = glyphIndex;
                            if (getGlyphIdProp != IntPtr.Zero)
                            {
                                IntPtr gidExc;
                                IntPtr gidRet = InvokeMethod(getGlyphIdProp, glyphObj, null, out gidExc);
                                if (gidExc == IntPtr.Zero && gidRet != IntPtr.Zero)
                                {
                                    actualGid = unchecked((uint)Marshal.ReadInt32(UnboxNativeValue(gidRet), 0));
                                }
                            }
                            glyphByIndex[glyphIndex] = glyphObj;
                            packedGlyphs.Add(glyphObj);
                            packedGids.Add(actualGid);
                            uniqueCount++;
                        }

                        IntPtr chObj = _objectNew(tmpCharClass);
                        if (chObj == IntPtr.Zero) continue;
                        IntPtr chExc;
                        if (charCtor3 != IntPtr.Zero)
                        {
                            InvokeMethod(charCtor3, chObj, new IntPtr[] { workBuf, fa, glyphObj }, out chExc);
                        }
                        else
                        {
                            InvokeMethod(charCtor2, chObj, new IntPtr[] { workBuf, glyphObj }, out chExc);
                        }
                        if (chExc != IntPtr.Zero)
                        {
                            chExcCount++;
                            continue;
                        }
                        if (setTextAssetMethod != IntPtr.Zero)
                        {
                            IntPtr taExc;
                            InvokeMethod(setTextAssetMethod, chObj, new IntPtr[] { fa }, out taExc);
                        }
                        if (setCharGlyphMethod != IntPtr.Zero)
                        {
                            IntPtr cgExc;
                            InvokeMethod(setCharGlyphMethod, chObj, new IntPtr[] { glyphObj }, out cgExc);
                        }

                        IntPtr caExc;
                        InvokeMethod(charAdd, charList, new IntPtr[] { chObj }, out caExc);
                        if (caExc == IntPtr.Zero)
                        {
                            packedCps.Add(cp);
                            packedChars.Add(chObj);
                            charCount++;
                        }
                        else
                        {
                            caExcCount++;
                        }
                    }

                    if (giExcCount > 0 || agExcCount > 0 || gaExcCount > 0 || chExcCount > 0 || caExcCount > 0)
                    {
                        if (log != null)
                        {
                            log("WARNING in CreateNativeTmpFontAssetViaFontEngine pack exceptions: gi=" + giExcCount + ", ag=" + agExcCount + ", ga=" + gaExcCount + ", ch=" + chExcCount + ", ca=" + caExcCount);
                        }
                    }

                    if (charCount == 0)
                    {
                        if (log != null) log("WARNING in CreateNativeTmpFontAssetViaFontEngine: 0 Arabic glyphs packed from " + fontPath);
                        return IntPtr.Zero;
                    }

                    if (texApply2 != IntPtr.Zero)
                    {
                        Marshal.WriteByte(workBuf, 0, 0);
                        Marshal.WriteByte(workBuf, 1, 0);
                        IntPtr apExc;
                        InvokeMethod(texApply2, tex, new IntPtr[] { workBuf, (IntPtr)((long)workBuf + 1) }, out apExc);
                    }

                    // Create SDF Material
                    IntPtr mat = _objectNew(matClass);
                    if (mat == IntPtr.Zero) return IntPtr.Zero;
                    IntPtr mCtorExc;
                    InvokeMethod(matCtorShader, mat, new IntPtr[] { sdfShader }, out mCtorExc);
                    if (mCtorExc != IntPtr.Zero) return IntPtr.Zero;

                    if (matSetTexStr != IntPtr.Zero)
                    {
                        IntPtr stExc;
                        InvokeMethod(matSetTexStr, mat, new IntPtr[] { NewIl2CppString("_MainTex"), tex }, out stExc);
                    }
                    if (matSetFloatStr != IntPtr.Zero)
                    {
                        float normalStyle = 0f;
                        float boldStyle = 0.75f;
                        IntPtr nsFld = FindFieldInHierarchy(tmpFontAssetClass, "normalStyle");
                        IntPtr bsFld = FindFieldInHierarchy(tmpFontAssetClass, "boldStyle");
                        if (nsFld != IntPtr.Zero && _fieldGet != null)
                        {
                            _fieldGet(fa, nsFld, workBuf);
                            normalStyle = ReadFloatAt(workBuf, 0);
                        }
                        if (bsFld != IntPtr.Zero && _fieldGet != null)
                        {
                            _fieldGet(fa, bsFld, workBuf);
                            boldStyle = ReadFloatAt(workBuf, 0);
                        }

                        string[] fNames = new string[] { "_TextureWidth", "_TextureHeight", "_GradientScale", "_WeightNormal", "_WeightBold" };
                        float[] fVals = new float[] { (float)atlasW, (float)atlasH, (float)(padding + 1), normalStyle, boldStyle };
                        for (int i = 0; i < fNames.Length; i++)
                        {
                            WriteFloatToPtr(workBuf, fVals[i]);
                            IntPtr sfExc;
                            InvokeMethod(matSetFloatStr, mat, new IntPtr[] { NewIl2CppString(fNames[i]), workBuf }, out sfExc);
                        }
                    }

                    // Populate TMP_FontAsset properties & fields
                    SetNativePropOrFieldObj(fa, tmpFontAssetClass, "set_version", "m_Version", NewIl2CppString("1.1.0"));
                    IntPtr fiPtr = UnboxNativeValue(boxedFaceInfo);
                    IntPtr setFaceInfoMethod = FindMethodInHierarchy(tmpFontAssetClass, "set_faceInfo", 1);
                    if (setFaceInfoMethod != IntPtr.Zero)
                    {
                        IntPtr sfiExc;
                        InvokeMethod(setFaceInfoMethod, fa, new IntPtr[] { fiPtr }, out sfiExc);
                    }
                    else if (_fieldSet != null)
                    {
                        IntPtr fiFld = FindFieldInHierarchy(tmpFontAssetClass, "m_FaceInfo");
                        if (fiFld != IntPtr.Zero) _fieldSet(fa, fiFld, fiPtr);
                    }
                    NormalizeNativeTmpFaceInfo(fa, tmpFontAssetClass, log);

                    SetNativePropOrFieldInt(fa, tmpFontAssetClass, "set_atlasPopulationMode", "m_AtlasPopulationMode", 0); // Static
                    SetNativePropOrFieldInt(fa, tmpFontAssetClass, "set_atlasWidth", "m_AtlasWidth", atlasW);
                    SetNativePropOrFieldInt(fa, tmpFontAssetClass, "set_atlasHeight", "m_AtlasHeight", atlasH);
                    SetNativePropOrFieldInt(fa, tmpFontAssetClass, "set_atlasPadding", "m_AtlasPadding", padding);
                    SetNativePropOrFieldInt(fa, tmpFontAssetClass, "set_atlasRenderMode", "m_AtlasRenderMode", glyphRenderModeSdfaa);
                    SetNativePropOrFieldBool(fa, tmpFontAssetClass, "set_isMultiAtlasTexturesEnabled", "m_IsMultiAtlasTexturesEnabled", false);

                    IntPtr texArr = _arrayNew(texClass, (UIntPtr)1);
                    if (texArr != IntPtr.Zero)
                    {
                        WriteIl2CppManagedRef(texArr, new IntPtr(texArr.ToInt64() + _arrayHeaderSize()), tex);
                        SetNativePropOrFieldObj(fa, tmpFontAssetClass, "set_atlasTextures", "m_AtlasTextures", texArr);
                    }
                    SetNativePropOrFieldObj(fa, tmpFontAssetClass, null, "m_AtlasTexture", tex);
                    SetNativePropOrFieldObj(fa, tmpFontAssetClass, null, "atlas", tex);
                    SetNativePropOrFieldObj(fa, tmpFontAssetClass, "set_material", "material", mat);
                    SetNativePropOrFieldObj(fa, tmpFontAssetClass, null, "m_Material", mat);

                    SetNativePropOrFieldObj(fa, tmpFontAssetClass, "set_freeGlyphRects", "m_FreeGlyphRects", freeRects);
                    SetNativePropOrFieldObj(fa, tmpFontAssetClass, "set_usedGlyphRects", "m_UsedGlyphRects", usedRects);
                    SetNativePropOrFieldObj(fa, tmpFontAssetClass, "set_glyphTable", "m_GlyphTable", glyphList);
                    SetNativePropOrFieldObj(fa, tmpFontAssetClass, "set_characterTable", "m_CharacterTable", charList);

                    IntPtr readDefMethod = FindMethodInHierarchy(tmpFontAssetClass, "ReadFontAssetDefinition", 0);
                    if (readDefMethod != IntPtr.Zero)
                    {
                        IntPtr rdExc;
                        InvokeMethod(readDefMethod, fa, null, out rdExc);
                        if (rdExc != IntPtr.Zero)
                        {
                            if (log != null)
                            {
                                log("WARNING in CreateNativeTmpFontAssetViaFontEngine: ReadFontAssetDefinition threw: " + DescribeIl2CppException(rdExc));
                            }
                            IntPtr initGlyphDict = FindMethodInHierarchy(tmpFontAssetClass, "InitializeGlyphLookupDictionary", 0);
                            if (initGlyphDict != IntPtr.Zero)
                            {
                                IntPtr igExc;
                                InvokeMethod(initGlyphDict, fa, null, out igExc);
                                if (igExc != IntPtr.Zero && log != null)
                                {
                                    log("WARNING in InitializeGlyphLookupDictionary: " + DescribeIl2CppException(igExc));
                                }
                            }
                            IntPtr initCharDict = FindMethodInHierarchy(tmpFontAssetClass, "InitializeCharacterLookupDictionary", 0);
                            if (initCharDict != IntPtr.Zero)
                            {
                                IntPtr icExc;
                                InvokeMethod(initCharDict, fa, null, out icExc);
                                if (icExc != IntPtr.Zero && log != null)
                                {
                                    log("WARNING in InitializeCharacterLookupDictionary: " + DescribeIl2CppException(icExc));
                                }
                            }
                        }
                    }

                    // Verify and unconditionally backfill glyph & character lookup dictionaries
                    IntPtr glyphDict = GetNativeDictFromPropOrField(fa, tmpFontAssetClass, "get_glyphLookupTable", "m_GlyphLookupDictionary");
                    IntPtr charDict = GetNativeDictFromPropOrField(fa, tmpFontAssetClass, "get_characterLookupTable", "m_CharacterLookupDictionary");
                    int initialCharDictCount = GetNativeDictCount(charDict);
                    int initialGlyphDictCount = GetNativeDictCount(glyphDict);

                    if (glyphDict != IntPtr.Zero && _objectGetClass != null)
                    {
                        IntPtr gdc = _objectGetClass(glyphDict);
                        IntPtr gContains = gdc != IntPtr.Zero ? FindMethodInHierarchy(gdc, "ContainsKey", 1) : IntPtr.Zero;
                        IntPtr gAdd = gdc != IntPtr.Zero ? FindMethodInHierarchy(gdc, "Add", 2) : IntPtr.Zero;
                        if (gContains != IntPtr.Zero && gAdd != IntPtr.Zero)
                        {
                            for (int i = 0; i < packedGids.Count; i++)
                            {
                                uint gid = packedGids[i];
                                if (gid == 0) continue;
                                if (!NativeDictContainsUIntKey(glyphDict, gContains, workBuf, gid))
                                {
                                    NativeDictAddUIntKey(glyphDict, gAdd, workBuf, gid, packedGlyphs[i]);
                                }
                            }
                        }
                    }

                    int backfilledChars = 0;
                    IntPtr addCacheMethod = FindMethodInHierarchy(tmpFontAssetClass, "AddCharacterToLookupCache", 2);
                    IntPtr cdc = (charDict != IntPtr.Zero && _objectGetClass != null) ? _objectGetClass(charDict) : IntPtr.Zero;
                    IntPtr cContains = cdc != IntPtr.Zero ? FindMethodInHierarchy(cdc, "ContainsKey", 1) : IntPtr.Zero;
                    IntPtr cAdd = cdc != IntPtr.Zero ? FindMethodInHierarchy(cdc, "Add", 2) : IntPtr.Zero;

                    if (charDict != IntPtr.Zero && cContains != IntPtr.Zero)
                    {
                        for (int i = 0; i < packedCps.Count; i++)
                        {
                            uint cp = packedCps[i];
                            if (!NativeDictContainsUIntKey(charDict, cContains, workBuf, cp))
                            {
                                bool fixedEntry = false;
                                if (addCacheMethod != IntPtr.Zero)
                                {
                                    Marshal.WriteInt32(workBuf, 0, unchecked((int)cp));
                                    IntPtr acExc;
                                    InvokeMethod(addCacheMethod, fa, new IntPtr[] { workBuf, packedChars[i] }, out acExc);
                                    if (acExc == IntPtr.Zero && NativeDictContainsUIntKey(charDict, cContains, workBuf, cp))
                                    {
                                        fixedEntry = true;
                                    }
                                }
                                if (!fixedEntry && cAdd != IntPtr.Zero)
                                {
                                    fixedEntry = NativeDictAddUIntKey(charDict, cAdd, workBuf, cp, packedChars[i]);
                                }
                                if (fixedEntry)
                                {
                                    backfilledChars++;
                                }
                            }
                        }
                    }

                    int finalCharDictCount = GetNativeDictCount(charDict);
                    int finalGlyphDictCount = GetNativeDictCount(glyphDict);
                    if (log != null)
                    {
                        string probeInfo = string.Empty;
                        if (charDict != IntPtr.Zero && cContains != IntPtr.Zero)
                        {
                            probeInfo =
                                ", probes[FE8D=" + NativeDictContainsUIntKey(charDict, cContains, workBuf, 0xFE8Du) +
                                ", FEB8=" + NativeDictContainsUIntKey(charDict, cContains, workBuf, 0xFEB8u) +
                                ", FEBA=" + NativeDictContainsUIntKey(charDict, cContains, workBuf, 0xFEBAu) +
                                ", FEDF=" + NativeDictContainsUIntKey(charDict, cContains, workBuf, 0xFEDFu) +
                                ", FEE1=" + NativeDictContainsUIntKey(charDict, cContains, workBuf, 0xFEE1u) +
                                ", FEF4=" + NativeDictContainsUIntKey(charDict, cContains, workBuf, 0xFEF4u) + "]";
                        }
                        log(
                            "TMP_FontAsset lookup stats: glyphTable=" + uniqueCount +
                            ", charTable=" + charCount +
                            ", glyphDict=" + initialGlyphDictCount + "->" + finalGlyphDictCount +
                            ", charDict=" + initialCharDictCount + "->" + finalCharDictCount +
                            ", backfilled=" + backfilledChars +
                            probeInfo
                        );
                    }

                    IntPtr unityObjClass = FindClass("UnityEngine", "Object");
                    if (unityObjClass != IntPtr.Zero)
                    {
                        IntPtr setName = FindMethodInHierarchy(unityObjClass, "set_name", 1);
                        IntPtr setHide = FindMethodInHierarchy(unityObjClass, "set_hideFlags", 1);
                        IntPtr ddol = FindMethodInHierarchy(unityObjClass, "DontDestroyOnLoad", 1);
                        if (setName != IntPtr.Zero)
                        {
                            IntPtr e;
                            InvokeMethod(setName, tex, new IntPtr[] { NewIl2CppString("ArabicFallbackSDF Atlas") }, out e);
                            InvokeMethod(setName, mat, new IntPtr[] { NewIl2CppString("ArabicFallbackSDF Material") }, out e);
                            InvokeMethod(setName, fa, new IntPtr[] { NewIl2CppString("ArabicFallbackSDF") }, out e);
                        }
                        if (setHide != IntPtr.Zero)
                        {
                            Marshal.WriteInt32(workBuf, 0, 52); // HideFlags.DontSave
                            IntPtr e;
                            InvokeMethod(setHide, tex, new IntPtr[] { workBuf }, out e);
                            InvokeMethod(setHide, mat, new IntPtr[] { workBuf }, out e);
                            InvokeMethod(setHide, fa, new IntPtr[] { workBuf }, out e);
                        }
                        if (ddol != IntPtr.Zero)
                        {
                            IntPtr e;
                            InvokeMethod(ddol, IntPtr.Zero, new IntPtr[] { tex }, out e);
                            InvokeMethod(ddol, IntPtr.Zero, new IntPtr[] { mat }, out e);
                            InvokeMethod(ddol, IntPtr.Zero, new IntPtr[] { fa }, out e);
                        }
                    }

                    if (log != null)
                    {
                        log("Created native ArabicFallbackSDF via FontEngine (glyphs=" + uniqueCount + ", chars=" + charCount + ").");
                    }
                    return fa;
                }
                finally
                {
                    if (_gchandleFree != null)
                    {
                        if (tempTexPin != IntPtr.Zero)
                        {
                            try { _gchandleFree(tempTexPin); } catch { }
                        }
                        if (tempFaPin != IntPtr.Zero)
                        {
                            try { _gchandleFree(tempFaPin); } catch { }
                        }
                    }
                    Marshal.FreeHGlobal(workBuf);
                }
            }
            catch (Exception ex)
            {
                if (log != null)
                {
                    log("WARNING in CreateNativeTmpFontAssetViaFontEngine: " + ex.Message);
                }
                return IntPtr.Zero;
            }
        }

        private static void WriteFloatToPtr(IntPtr buf, float val)
        {
            byte[] bytes = BitConverter.GetBytes(val);
            Marshal.Copy(bytes, 0, buf, 4);
        }

        private static bool TryInvokeNativeFloatGetter(IntPtr obj, IntPtr klass, string methodName, out float value)
        {
            value = 0f;
            IntPtr getter = FindMethodInHierarchy(klass, methodName, 0);
            if (getter == IntPtr.Zero)
            {
                return false;
            }
            IntPtr exc;
            IntPtr boxed = InvokeMethod(getter, obj, null, out exc);
            if (exc != IntPtr.Zero || boxed == IntPtr.Zero)
            {
                return false;
            }
            value = ReadFloatAt(UnboxNativeValue(boxed), 0);
            return true;
        }

        private static bool TryInvokeNativeFloatSetter(IntPtr obj, IntPtr klass, string methodName, IntPtr floatBuf, float value)
        {
            IntPtr setter = FindMethodInHierarchy(klass, methodName, 1);
            if (setter == IntPtr.Zero)
            {
                return false;
            }
            WriteFloatToPtr(floatBuf, value);
            IntPtr exc;
            InvokeMethod(setter, obj, new IntPtr[] { floatBuf }, out exc);
            return exc == IntPtr.Zero;
        }

        private static void NormalizeNativeTmpFaceInfo(IntPtr fontAsset, IntPtr tmpFontAssetClass, Action<string> log)
        {
            if (fontAsset == IntPtr.Zero || tmpFontAssetClass == IntPtr.Zero || _objectGetClass == null)
            {
                return;
            }
            try
            {
                IntPtr getFaceInfo = FindMethodInHierarchy(tmpFontAssetClass, "get_faceInfo", 0);
                IntPtr setFaceInfo = FindMethodInHierarchy(tmpFontAssetClass, "set_faceInfo", 1);
                if (getFaceInfo == IntPtr.Zero || setFaceInfo == IntPtr.Zero)
                {
                    return;
                }

                IntPtr fiExc;
                IntPtr boxedFi = InvokeMethod(getFaceInfo, fontAsset, null, out fiExc);
                if (fiExc != IntPtr.Zero || boxedFi == IntPtr.Zero)
                {
                    return;
                }

                IntPtr fiPtr = UnboxNativeValue(boxedFi);
                IntPtr fiClass = _objectGetClass(boxedFi);
                if (fiPtr == IntPtr.Zero || fiClass == IntPtr.Zero)
                {
                    return;
                }

                float ps = 64f;
                IntPtr getPointSize = FindMethodInHierarchy(fiClass, "get_pointSize", 0);
                if (getPointSize != IntPtr.Zero)
                {
                    IntPtr psExc;
                    IntPtr boxedPs = InvokeMethod(getPointSize, fiPtr, null, out psExc);
                    if (psExc == IntPtr.Zero && boxedPs != IntPtr.Zero)
                    {
                        int rawPs = Marshal.ReadInt32(UnboxNativeValue(boxedPs), 0);
                        if (rawPs > 0)
                        {
                            ps = (float)rawPs;
                        }
                    }
                }

                float ascent, descent, lineHeight;
                if (!TryInvokeNativeFloatGetter(fiPtr, fiClass, "get_ascentLine", out ascent) ||
                    !TryInvokeNativeFloatGetter(fiPtr, fiClass, "get_descentLine", out descent) ||
                    !TryInvokeNativeFloatGetter(fiPtr, fiClass, "get_lineHeight", out lineHeight))
                {
                    return;
                }

                float maxAscent = ps * 0.95f;
                float minDescent = -ps * 0.30f;
                float maxLineHeight = ps * 1.30f;

                float origAscent = ascent;
                float origDescent = descent;
                float origLineHeight = lineHeight;
                bool changed = false;

                if (ascent > maxAscent)
                {
                    ascent = maxAscent;
                    changed = true;
                }
                if (descent < minDescent)
                {
                    descent = minDescent;
                    changed = true;
                }
                float clampedSpan = ascent - descent;
                if (lineHeight > maxLineHeight)
                {
                    lineHeight = (clampedSpan > maxLineHeight) ? clampedSpan : maxLineHeight;
                    changed = true;
                }

                float capLine = 0f;
                bool hasCap = TryInvokeNativeFloatGetter(fiPtr, fiClass, "get_capLine", out capLine);
                if (hasCap && capLine > ascent)
                {
                    capLine = ascent * 0.85f;
                    changed = true;
                }

                if (!changed)
                {
                    return;
                }

                IntPtr floatBuf = Marshal.AllocHGlobal(4);
                try
                {
                    TryInvokeNativeFloatSetter(fiPtr, fiClass, "set_ascentLine", floatBuf, ascent);
                    TryInvokeNativeFloatSetter(fiPtr, fiClass, "set_descentLine", floatBuf, descent);
                    TryInvokeNativeFloatSetter(fiPtr, fiClass, "set_lineHeight", floatBuf, lineHeight);
                    if (hasCap)
                    {
                        TryInvokeNativeFloatSetter(fiPtr, fiClass, "set_capLine", floatBuf, capLine);
                    }
                }
                finally
                {
                    Marshal.FreeHGlobal(floatBuf);
                }

                IntPtr setExc;
                InvokeMethod(setFaceInfo, fontAsset, new IntPtr[] { fiPtr }, out setExc);
                if (setExc == IntPtr.Zero && log != null)
                {
                    log(
                        "Normalized native ArabicFallbackSDF FaceInfo (ps=" + ps.ToString("F0") +
                        "): ascent " + origAscent.ToString("F1") + "->" + ascent.ToString("F1") +
                        ", descent " + origDescent.ToString("F1") + "->" + descent.ToString("F1") +
                        ", lineHeight " + origLineHeight.ToString("F1") + "->" + lineHeight.ToString("F1")
                    );
                }
            }
            catch
            {
            }
        }

        private static void AttachNativeFallbackToLoadedFontAssets(IntPtr tmpFontAssetClass, IntPtr arabicFontAsset, Action<string> log)
        {
            if (tmpFontAssetClass == IntPtr.Zero || arabicFontAsset == IntPtr.Zero ||
                _classGetType == null || _typeGetObject == null || _arrayLength == null || _arrayHeaderSize == null)
            {
                return;
            }
            try
            {
                IntPtr resClass = FindClass("UnityEngine", "Resources");
                IntPtr findMethod = FindMethodInHierarchy(resClass, "FindObjectsOfTypeAll", 1);
                if (findMethod == IntPtr.Zero)
                {
                    IntPtr apiClass = FindClass("UnityEngine", "ResourcesAPIInternal");
                    findMethod = FindMethodInHierarchy(apiClass, "FindObjectsOfTypeAll", 1);
                }
                if (findMethod == IntPtr.Zero) return;

                IntPtr faType = _classGetType(tmpFontAssetClass);
                IntPtr faTypeObj = faType != IntPtr.Zero ? _typeGetObject(faType) : IntPtr.Zero;
                if (faTypeObj == IntPtr.Zero) return;

                IntPtr exc;
                IntPtr arr = InvokeMethod(findMethod, IntPtr.Zero, new IntPtr[] { faTypeObj }, out exc);
                if (exc != IntPtr.Zero || arr == IntPtr.Zero) return;

                int count = (int)_arrayLength(arr);
                int headerSz = _arrayHeaderSize();
                _lastLoadedFontAssetCount = count;
                if (count <= 0 || headerSz <= 0) return;

                IntPtr getFbTable = FindMethodInHierarchy(tmpFontAssetClass, "get_fallbackFontAssetTable", 0);
                if (getFbTable == IntPtr.Zero) return;

                IntPtr idxBuf = Marshal.AllocHGlobal(4);
                Marshal.WriteInt32(idxBuf, 0);
                int attachedCount = 0;
                try
                {
                    for (int i = 0; i < count; i++)
                    {
                        IntPtr faObj = Marshal.ReadIntPtr(arr, headerSz + i * IntPtr.Size);
                        if (faObj == IntPtr.Zero || faObj == arabicFontAsset) continue;

                        IntPtr tblExc;
                        IntPtr tbl = InvokeMethod(getFbTable, faObj, null, out tblExc);
                        if (tblExc != IntPtr.Zero || tbl == IntPtr.Zero) continue;

                        IntPtr tblClass = _objectGetClass != null ? _objectGetClass(tbl) : IntPtr.Zero;
                        if (tblClass == IntPtr.Zero) continue;

                        IntPtr containsMethod = FindMethodInHierarchy(tblClass, "Contains", 1);
                        if (containsMethod != IntPtr.Zero)
                        {
                            IntPtr cExc;
                            IntPtr cRet = InvokeMethod(containsMethod, tbl, new IntPtr[] { arabicFontAsset }, out cExc);
                            if (cExc == IntPtr.Zero && cRet != IntPtr.Zero && Marshal.ReadByte(UnboxNativeValue(cRet), 0) != 0)
                            {
                                continue;
                            }
                        }

                        IntPtr insertMethod = FindMethodInHierarchy(tblClass, "Insert", 2);
                        if (insertMethod != IntPtr.Zero)
                        {
                            IntPtr insExc;
                            InvokeMethod(insertMethod, tbl, new IntPtr[] { idxBuf, arabicFontAsset }, out insExc);
                            if (insExc == IntPtr.Zero)
                            {
                                attachedCount++;
                                continue;
                            }
                        }
                        IntPtr addMethod = FindMethodInHierarchy(tblClass, "Add", 1);
                        if (addMethod != IntPtr.Zero)
                        {
                            IntPtr addExc;
                            InvokeMethod(addMethod, tbl, new IntPtr[] { arabicFontAsset }, out addExc);
                            if (addExc == IntPtr.Zero) attachedCount++;
                        }
                    }
                }
                finally
                {
                    Marshal.FreeHGlobal(idxBuf);
                }
                if (attachedCount > 0 && log != null)
                {
                    log("Attached ArabicFallbackSDF to fallbackFontAssetTable on " + attachedCount + " loaded TMP_FontAsset(s).");
                }
            }
            catch
            {
            }
        }

        public static void EnsureNativeFallbackOnLoadedFontAssets(Action<string> log)
        {
            if (!_nativeTmpFallbackAttached || _nativeArabicFontAsset == IntPtr.Zero || IsShuttingDown)
            {
                return;
            }
            if (!IsAttached || _domain == IntPtr.Zero || _classGetType == null || _typeGetObject == null || _arrayLength == null || _arrayHeaderSize == null)
            {
                return;
            }
            try
            {
                EnsureCurrentThreadAttached();
                IntPtr tmpFontAssetClass = FindClass("TMPro", "TMP_FontAsset");
                if (tmpFontAssetClass == IntPtr.Zero) return;

                IntPtr resClass = FindClass("UnityEngine", "Resources");
                IntPtr findMethod = FindMethodInHierarchy(resClass, "FindObjectsOfTypeAll", 1);
                if (findMethod == IntPtr.Zero)
                {
                    IntPtr apiClass = FindClass("UnityEngine", "ResourcesAPIInternal");
                    findMethod = FindMethodInHierarchy(apiClass, "FindObjectsOfTypeAll", 1);
                }
                if (findMethod == IntPtr.Zero) return;

                IntPtr faType = _classGetType(tmpFontAssetClass);
                IntPtr faTypeObj = faType != IntPtr.Zero ? _typeGetObject(faType) : IntPtr.Zero;
                if (faTypeObj == IntPtr.Zero) return;

                IntPtr exc;
                IntPtr arr = InvokeMethod(findMethod, IntPtr.Zero, new IntPtr[] { faTypeObj }, out exc);
                if (exc != IntPtr.Zero || arr == IntPtr.Zero) return;

                int count = (int)_arrayLength(arr);
                if (count > 0 && count != _lastLoadedFontAssetCount)
                {
                    AttachNativeFallbackToLoadedFontAssets(tmpFontAssetClass, _nativeArabicFontAsset, log);
                }
            }
            catch
            {
            }
        }

        public static bool EnsureNativeTmpFallbackFont(Action<string> log)
        {
            if (_nativeTmpFallbackAttached || _nativeTmpFallbackAttempted || IsShuttingDown)
            {
                return false;
            }
            if (!IsAttached || _domain == IntPtr.Zero || _threadAttach == null || _runtimeInvoke == null)
            {
                return false;
            }

            try
            {
                EnsureCurrentThreadAttached();
                IntPtr tmpSettingsClass = FindClass("TMPro", "TMP_Settings");
                IntPtr tmpFontAssetClass = FindClass("TMPro", "TMP_FontAsset");
                IntPtr unityFontClass = FindClass("UnityEngine", "Font");
                if (tmpSettingsClass == IntPtr.Zero || tmpFontAssetClass == IntPtr.Zero)
                {
                    return false;
                }

                IntPtr getInstanceMethod = FindMethodInHierarchy(tmpSettingsClass, "get_instance", 0);
                if (getInstanceMethod != IntPtr.Zero)
                {
                    IntPtr instExc;
                    InvokeMethod(getInstanceMethod, IntPtr.Zero, null, out instExc);
                }

                IntPtr getFallbackListMethod = FindMethodInHierarchy(tmpSettingsClass, "get_fallbackFontAssets", 0);
                if (getFallbackListMethod == IntPtr.Zero)
                {
                    _nativeTmpFallbackAttempted = true;
                    if (log != null) log("WARNING in EnsureNativeTmpFallbackFont: TMP_Settings.get_fallbackFontAssets not found.");
                    return false;
                }
                IntPtr listExc;
                IntPtr fallbackList = InvokeMethod(getFallbackListMethod, IntPtr.Zero, null, out listExc);
                if (listExc != IntPtr.Zero || fallbackList == IntPtr.Zero)
                {
                    if (log != null) log("WARNING in EnsureNativeTmpFallbackFont: fallbackFontAssets list is null or raised exception.");
                    return false;
                }

                if (_nativeArabicFontAsset == IntPtr.Zero)
                {
                    IntPtr fontAsset = CreateNativeTmpFontAsset(tmpFontAssetClass, unityFontClass, log);
                    if (fontAsset == IntPtr.Zero)
                    {
                        _nativeTmpFallbackAttempted = true;
                        if (log != null) log("WARNING in EnsureNativeTmpFallbackFont: Failed to create TMP_FontAsset from OS font.");
                        return false;
                    }
                    _nativeArabicFontAsset = fontAsset;
                    PinIl2CppObject(_nativeArabicFontAsset, ref _nativeArabicFontAssetGcHandle);
                    NormalizeNativeTmpFaceInfo(fontAsset, tmpFontAssetClass, log);

                    IntPtr unityObjClass = FindClass("UnityEngine", "Object");
                    if (unityObjClass != IntPtr.Zero)
                    {
                        IntPtr setNameMethod = FindMethodInHierarchy(unityObjClass, "set_name", 1);
                        if (setNameMethod != IntPtr.Zero)
                        {
                            IntPtr nExc;
                            InvokeMethod(setNameMethod, fontAsset, new IntPtr[] { NewIl2CppString("ArabicFallbackSDF") }, out nExc);
                        }
                        IntPtr ddolMethod = FindMethodInHierarchy(unityObjClass, "DontDestroyOnLoad", 1);
                        if (ddolMethod != IntPtr.Zero)
                        {
                            IntPtr dExc;
                            InvokeMethod(ddolMethod, IntPtr.Zero, new IntPtr[] { fontAsset }, out dExc);
                        }
                    }
                }

                IntPtr listClass = _objectGetClass != null ? _objectGetClass(fallbackList) : IntPtr.Zero;
                if (listClass == IntPtr.Zero)
                {
                    return false;
                }

                IntPtr insertMethod = FindMethodInHierarchy(listClass, "Insert", 2);
                IntPtr addMethod = FindMethodInHierarchy(listClass, "Add", 1);
                bool added = false;
                if (insertMethod != IntPtr.Zero)
                {
                    IntPtr idxPtr = Marshal.AllocHGlobal(4);
                    Marshal.WriteInt32(idxPtr, 0);
                    try
                    {
                        IntPtr insExc;
                        InvokeMethod(insertMethod, fallbackList, new IntPtr[] { idxPtr, _nativeArabicFontAsset }, out insExc);
                        added = (insExc == IntPtr.Zero);
                    }
                    finally
                    {
                        Marshal.FreeHGlobal(idxPtr);
                    }
                }
                if (!added && addMethod != IntPtr.Zero)
                {
                    IntPtr addExc;
                    InvokeMethod(addMethod, fallbackList, new IntPtr[] { _nativeArabicFontAsset }, out addExc);
                    added = (addExc == IntPtr.Zero);
                }

                if (added)
                {
                    _nativeTmpFallbackAttached = true;
                    AttachNativeFallbackToLoadedFontAssets(tmpFontAssetClass, _nativeArabicFontAsset, log);
                    if (log != null)
                    {
                        log("Created and attached native ArabicFallbackSDF to TMP_Settings.fallbackFontAssets.");
                    }
                    return true;
                }
            }
            catch (Exception ex)
            {
                _nativeTmpFallbackAttempted = true;
                if (log != null)
                {
                    log("WARNING in EnsureNativeTmpFallbackFont: " + ex.Message);
                }
            }
            return false;
        }

        public static void ForceAllNativeTmpMeshUpdates(Action<string> log)
        {
            if (!IsAttached || _domain == IntPtr.Zero || _threadAttach == null || _classGetType == null || _typeGetObject == null || IsShuttingDown)
            {
                return;
            }
            try
            {
                EnsureCurrentThreadAttached();
                IntPtr resClass = FindClass("UnityEngine", "Resources");
                IntPtr findMethod = FindMethodInHierarchy(resClass, "FindObjectsOfTypeAll", 1);
                if (findMethod == IntPtr.Zero)
                {
                    IntPtr apiClass = FindClass("UnityEngine", "ResourcesAPIInternal");
                    findMethod = FindMethodInHierarchy(apiClass, "FindObjectsOfTypeAll", 1);
                }
                IntPtr compClass = FindClass("TMPro", "TMP_Text");
                if (findMethod == IntPtr.Zero || compClass == IntPtr.Zero)
                {
                    return;
                }
                IntPtr compType = _classGetType(compClass);
                IntPtr typeObj = compType != IntPtr.Zero ? _typeGetObject(compType) : IntPtr.Zero;
                if (typeObj == IntPtr.Zero)
                {
                    return;
                }
                IntPtr exc;
                IntPtr arr = InvokeMethod(findMethod, IntPtr.Zero, new IntPtr[] { typeObj }, out exc);
                if (exc != IntPtr.Zero || arr == IntPtr.Zero)
                {
                    return;
                }
                int count = (int)_arrayLength(arr);
                int headerSz = _arrayHeaderSize();
                IntPtr forceMeshMethod = FindMethodInHierarchy(compClass, "ForceMeshUpdate", 2);
                bool twoArgs = (forceMeshMethod != IntPtr.Zero);
                if (!twoArgs)
                {
                    forceMeshMethod = FindMethodInHierarchy(compClass, "ForceMeshUpdate", 0);
                }
                if (forceMeshMethod == IntPtr.Zero || count <= 0 || headerSz <= 0)
                {
                    return;
                }
                IntPtr truePtr = twoArgs ? Marshal.AllocHGlobal(1) : IntPtr.Zero;
                if (truePtr != IntPtr.Zero)
                {
                    Marshal.WriteByte(truePtr, 1);
                }
                try
                {
                    for (int i = 0; i < count; i++)
                    {
                        IntPtr obj = Marshal.ReadIntPtr(arr, headerSz + i * IntPtr.Size);
                        if (obj == IntPtr.Zero) continue;
                        IntPtr fmExc;
                        InvokeMethod(forceMeshMethod, obj, twoArgs ? new IntPtr[] { truePtr, truePtr } : null, out fmExc);
                    }
                }
                finally
                {
                    if (truePtr != IntPtr.Zero)
                    {
                        Marshal.FreeHGlobal(truePtr);
                    }
                }
            }
            catch (Exception ex)
            {
                if (log != null)
                {
                    log("WARNING in ForceAllNativeTmpMeshUpdates: " + ex.Message);
                }
            }
        }

        public static void ApplyNativeIl2CppOverrides(OverrideTranslationStore store, Action<string> log)
        {
            ApplyNativeIl2CppOverrides(store, log, false);
        }

        public static void ApplyNativeIl2CppOverrides(OverrideTranslationStore store, Action<string> log, bool forceRefreshTmpMesh)
        {
            if (!IsAttached || _domain == IntPtr.Zero || _threadAttach == null || IsShuttingDown)
            {
                return;
            }
            if (_classGetType == null || _typeGetObject == null || _runtimeInvoke == null || _arrayLength == null || _arrayHeaderSize == null)
            {
                return;
            }

            try
            {
                EnsureCurrentThreadAttached();
                IntPtr resClass = FindClass("UnityEngine", "Resources");
                IntPtr findMethod = FindMethodInHierarchy(resClass, "FindObjectsOfTypeAll", 1);
                if (findMethod == IntPtr.Zero)
                {
                    IntPtr apiClass = FindClass("UnityEngine", "ResourcesAPIInternal");
                    findMethod = FindMethodInHierarchy(apiClass, "FindObjectsOfTypeAll", 1);
                }
                if (findMethod == IntPtr.Zero)
                {
                    return;
                }

                int totalReplaced = 0;
                totalReplaced += UpdateNativeComponentClass(store, findMethod, "TMPro", "TMP_Text", true, forceRefreshTmpMesh, log);
                totalReplaced += UpdateNativeComponentClass(store, findMethod, "UnityEngine.UI", "Text", false, false, log);
                totalReplaced += UpdateNativeComponentClass(store, findMethod, "UnityEngine", "TextMesh", false, false, log);
                if (totalReplaced > 0 && Interlocked.Exchange(ref _nativeOverrideAttempted, 1) == 0 && log != null)
                {
                    log("Native IL2CPP text override pass applied " + totalReplaced + " entries.");
                }
            }
            catch (Exception ex)
            {
                if (Interlocked.Exchange(ref _nativeErrorLogged, 1) == 0 && log != null)
                {
                    log("WARNING in ApplyNativeIl2CppOverrides: " + ex.Message);
                }
            }
        }

        private static int UpdateNativeComponentClass(
            OverrideTranslationStore store,
            IntPtr findMethod,
            string ns,
            string clsName,
            bool isTmp,
            bool forceRefreshAll,
            Action<string> log
        )
        {
            IntPtr compClass = FindClass(ns, clsName);
            if (compClass == IntPtr.Zero)
            {
                return 0;
            }
            IntPtr compType = _classGetType(compClass);
            IntPtr typeObj = compType != IntPtr.Zero ? _typeGetObject(compType) : IntPtr.Zero;
            if (typeObj == IntPtr.Zero)
            {
                return 0;
            }

            IntPtr exc;
            IntPtr arr = InvokeMethod(findMethod, IntPtr.Zero, new IntPtr[] { typeObj }, out exc);
            if (exc != IntPtr.Zero || arr == IntPtr.Zero)
            {
                if (exc != IntPtr.Zero && Interlocked.Exchange(ref _nativeErrorLogged, 1) == 0 && log != null)
                {
                    log("WARNING in native FindObjectsOfTypeAll(" + clsName + "): IL2CPP exception raised (likely background thread restriction).");
                }
                return 0;
            }

            int count = (int)_arrayLength(arr);
            int headerSz = _arrayHeaderSize();
            if (count <= 0 || headerSz <= 0)
            {
                return 0;
            }

            IntPtr getTextMethod = FindMethodInHierarchy(compClass, "get_text", 0);
            IntPtr setTextMethod = FindMethodInHierarchy(compClass, "set_text", 1);
            IntPtr mTextField = FindFieldInHierarchy(compClass, "m_text");
            IntPtr forceMeshMethod = isTmp ? FindMethodInHierarchy(compClass, "ForceMeshUpdate", 0) : IntPtr.Zero;

            int replaced = 0;
            IntPtr fieldValBuf = Marshal.AllocHGlobal(IntPtr.Size);
            try
            {
                for (int i = 0; i < count; i++)
                {
                    IntPtr obj = Marshal.ReadIntPtr(arr, headerSz + i * IntPtr.Size);
                    if (obj == IntPtr.Zero)
                    {
                        continue;
                    }

                    IntPtr curStrPtr = IntPtr.Zero;
                    if (getTextMethod != IntPtr.Zero)
                    {
                        IntPtr getExc;
                        curStrPtr = InvokeMethod(getTextMethod, obj, null, out getExc);
                        if (getExc != IntPtr.Zero) curStrPtr = IntPtr.Zero;
                    }
                    if (curStrPtr == IntPtr.Zero && mTextField != IntPtr.Zero && _fieldGet != null)
                    {
                        Marshal.WriteIntPtr(fieldValBuf, IntPtr.Zero);
                        _fieldGet(obj, mTextField, fieldValBuf);
                        curStrPtr = Marshal.ReadIntPtr(fieldValBuf);
                    }

                    string curText = ReadIl2CppString(curStrPtr);
                    string translated;
                    string effectiveText = curText;
                    bool textUpdated = false;
                    if (store != null && store.HasOverrides && store.TryTranslateRuntimeText(curText, out translated))
                    {
                        effectiveText = translated;
                        textUpdated = true;
                    }
                    else if (!OverrideTranslationStore.ContainsArabicPresentationForms(curText))
                    {
                        if (forceRefreshAll && forceMeshMethod != IntPtr.Zero)
                        {
                            IntPtr rfExc;
                            InvokeMethod(forceMeshMethod, obj, null, out rfExc);
                        }
                        continue;
                    }

                    if (isTmp && OverrideTranslationStore.ContainsArabicPresentationForms(effectiveText))
                    {
                        string wrapped;
                        if (TryWrapNativeTmpText(obj, compClass, effectiveText, out wrapped))
                        {
                            effectiveText = wrapped;
                            textUpdated = true;
                        }
                    }

                    if (!textUpdated)
                    {
                        if (forceRefreshAll && forceMeshMethod != IntPtr.Zero)
                        {
                            IntPtr rfExc;
                            InvokeMethod(forceMeshMethod, obj, null, out rfExc);
                        }
                        continue;
                    }

                    IntPtr newStrPtr = NewIl2CppString(effectiveText);
                    if (newStrPtr == IntPtr.Zero)
                    {
                        continue;
                    }

                    if (setTextMethod != IntPtr.Zero)
                    {
                        IntPtr setExc;
                        InvokeMethod(setTextMethod, obj, new IntPtr[] { newStrPtr }, out setExc);
                        if (setExc == IntPtr.Zero)
                        {
                            replaced++;
                        }
                    }
                    else if (mTextField != IntPtr.Zero && _fieldSet != null)
                    {
                        _fieldSet(obj, mTextField, newStrPtr);
                        replaced++;
                    }

                    if (forceMeshMethod != IntPtr.Zero)
                    {
                        IntPtr fmExc;
                        InvokeMethod(forceMeshMethod, obj, null, out fmExc);
                    }
                }
            }
            finally
            {
                Marshal.FreeHGlobal(fieldValBuf);
            }
            return replaced;
        }

        private static IntPtr UnboxNativeValue(IntPtr boxedObj)
        {
            if (boxedObj == IntPtr.Zero)
            {
                return IntPtr.Zero;
            }
            if (_objectUnbox != null)
            {
                return _objectUnbox(boxedObj);
            }
            return new IntPtr(boxedObj.ToInt64() + (long)(2 * IntPtr.Size));
        }

        private static float ReadFloatAt(IntPtr basePtr, int byteOffset)
        {
            int raw = Marshal.ReadInt32(basePtr, byteOffset);
            return BitConverter.ToSingle(BitConverter.GetBytes(raw), 0);
        }

        private static bool HasNativeComponentByType(IntPtr compObj, IntPtr getCompMethod, IntPtr targetClass)
        {
            if (compObj == IntPtr.Zero || getCompMethod == IntPtr.Zero || targetClass == IntPtr.Zero ||
                _classGetType == null || _typeGetObject == null)
            {
                return false;
            }
            IntPtr t = _classGetType(targetClass);
            IntPtr tObj = t != IntPtr.Zero ? _typeGetObject(t) : IntPtr.Zero;
            if (tObj == IntPtr.Zero) return false;
            IntPtr exc;
            IntPtr c = InvokeMethod(getCompMethod, compObj, new IntPtr[] { tObj }, out exc);
            return (exc == IntPtr.Zero && c != IntPtr.Zero);
        }

        private static bool HasNativeHorizontalPreferredFitter(IntPtr compObj, IntPtr compClass)
        {
            if (compObj == IntPtr.Zero || compClass == IntPtr.Zero || _classGetType == null || _typeGetObject == null)
            {
                return false;
            }
            try
            {
                IntPtr getTransform = FindMethodInHierarchy(compClass, "get_transform", 0);
                IntPtr getComp = FindMethodByParamTypesInHierarchy(compClass, "GetComponent", new string[] { "System.Type" });
                if (getTransform == IntPtr.Zero || getComp == IntPtr.Zero)
                {
                    return false;
                }
                IntPtr csfClass = FindClass("UnityEngine.UI", "ContentSizeFitter");
                if (csfClass == IntPtr.Zero)
                {
                    return false;
                }
                IntPtr csfType = _classGetType(csfClass);
                IntPtr csfTypeObj = csfType != IntPtr.Zero ? _typeGetObject(csfType) : IntPtr.Zero;
                if (csfTypeObj == IntPtr.Zero)
                {
                    return false;
                }
                IntPtr getHorizFit = FindMethodInHierarchy(csfClass, "get_horizontalFit", 0);
                IntPtr getActiveEnabled = FindMethodInHierarchy(csfClass, "get_isActiveAndEnabled", 0);
                if (getHorizFit == IntPtr.Zero)
                {
                    return false;
                }

                IntPtr canvasClass = FindClass("UnityEngine", "Canvas");
                IntPtr scrollRectClass = FindClass("UnityEngine.UI", "ScrollRect");
                IntPtr maskClass = FindClass("UnityEngine.UI", "Mask");
                IntPtr rectMaskClass = FindClass("UnityEngine.UI", "RectMask2D");

                IntPtr tExc;
                IntPtr cur = InvokeMethod(getTransform, compObj, null, out tExc);
                if (tExc != IntPtr.Zero || cur == IntPtr.Zero)
                {
                    return false;
                }

                for (int depth = 0; depth < 6 && cur != IntPtr.Zero; depth++)
                {
                    if (depth > 0)
                    {
                        if (HasNativeComponentByType(cur, getComp, canvasClass) ||
                            HasNativeComponentByType(cur, getComp, scrollRectClass) ||
                            HasNativeComponentByType(cur, getComp, maskClass) ||
                            HasNativeComponentByType(cur, getComp, rectMaskClass))
                        {
                            break;
                        }
                    }

                    IntPtr cExc;
                    IntPtr csf = InvokeMethod(getComp, cur, new IntPtr[] { csfTypeObj }, out cExc);
                    if (cExc == IntPtr.Zero && csf != IntPtr.Zero)
                    {
                        bool enabled = true;
                        if (getActiveEnabled != IntPtr.Zero)
                        {
                            IntPtr eExc;
                            IntPtr eRet = InvokeMethod(getActiveEnabled, csf, null, out eExc);
                            if (eExc == IntPtr.Zero && eRet != IntPtr.Zero)
                            {
                                enabled = Marshal.ReadByte(UnboxNativeValue(eRet), 0) != 0;
                            }
                        }
                        if (enabled)
                        {
                            IntPtr hExc;
                            IntPtr hRet = InvokeMethod(getHorizFit, csf, null, out hExc);
                            if (hExc == IntPtr.Zero && hRet != IntPtr.Zero && Marshal.ReadInt32(UnboxNativeValue(hRet), 0) == 2)
                            {
                                return true;
                            }
                        }
                    }

                    IntPtr curClass = _objectGetClass != null ? _objectGetClass(cur) : IntPtr.Zero;
                    IntPtr getParent = curClass != IntPtr.Zero ? FindMethodInHierarchy(curClass, "get_parent", 0) : IntPtr.Zero;
                    if (getParent == IntPtr.Zero) break;
                    IntPtr pExc;
                    cur = InvokeMethod(getParent, cur, null, out pExc);
                    if (pExc != IntPtr.Zero) break;
                }
            }
            catch
            {
            }
            return false;
        }

        private static void FitNativeSingleLineTmpText(IntPtr obj, IntPtr compClass, float availW, float prefW)
        {
            if (obj == IntPtr.Zero || compClass == IntPtr.Zero || availW <= 4f || prefW <= availW)
            {
                return;
            }
            try
            {
                // Disable wrapping so neither RtlLineWrapper nor TMP splits a 1-line button into overlapping rows.
                IntPtr setWrapMode = FindMethodInHierarchy(compClass, "set_textWrappingMode", 1);
                if (setWrapMode != IntPtr.Zero)
                {
                    IntPtr modeBuf = Marshal.AllocHGlobal(4);
                    Marshal.WriteInt32(modeBuf, 0); // TextWrappingModes.NoWrap
                    try
                    {
                        IntPtr e;
                        InvokeMethod(setWrapMode, obj, new IntPtr[] { modeBuf }, out e);
                    }
                    finally
                    {
                        Marshal.FreeHGlobal(modeBuf);
                    }
                }
                IntPtr setEw = FindMethodInHierarchy(compClass, "set_enableWordWrapping", 1);
                if (setEw != IntPtr.Zero)
                {
                    IntPtr bBuf = Marshal.AllocHGlobal(1);
                    Marshal.WriteByte(bBuf, 0);
                    try
                    {
                        IntPtr e;
                        InvokeMethod(setEw, obj, new IntPtr[] { bBuf }, out e);
                    }
                    finally
                    {
                        Marshal.FreeHGlobal(bBuf);
                    }
                }

                float curFontSize = 0f;
                TryInvokeNativeFloatGetter(obj, compClass, "get_fontSize", out curFontSize);
                if (curFontSize > 10f)
                {
                    float minSize = (float)Math.Max(10.0, curFontSize * 0.45);
                    float fittedSize = (float)Math.Max(minSize, curFontSize * (availW / prefW) * 0.96);

                    IntPtr floatBuf = Marshal.AllocHGlobal(4);
                    try
                    {
                        TryInvokeNativeFloatSetter(obj, compClass, "set_fontSizeMax", floatBuf, curFontSize);
                        TryInvokeNativeFloatSetter(obj, compClass, "set_fontSizeMin", floatBuf, minSize);
                        TryInvokeNativeFloatSetter(obj, compClass, "set_fontSize", floatBuf, fittedSize);
                    }
                    finally
                    {
                        Marshal.FreeHGlobal(floatBuf);
                    }

                    IntPtr setAuto = FindMethodInHierarchy(compClass, "set_enableAutoSizing", 1);
                    if (setAuto != IntPtr.Zero)
                    {
                        IntPtr bBuf = Marshal.AllocHGlobal(1);
                        Marshal.WriteByte(bBuf, 1);
                        try
                        {
                            IntPtr e;
                            InvokeMethod(setAuto, obj, new IntPtr[] { bBuf }, out e);
                        }
                        finally
                        {
                            Marshal.FreeHGlobal(bBuf);
                        }
                    }
                }

                IntPtr forceMesh = FindMethodInHierarchy(compClass, "ForceMeshUpdate", 0);
                if (forceMesh != IntPtr.Zero)
                {
                    IntPtr fmExc;
                    InvokeMethod(forceMesh, obj, null, out fmExc);
                }
            }
            catch
            {
            }
        }

        private static bool TryWrapNativeTmpText(IntPtr obj, IntPtr compClass, string text, out string wrapped)
        {
            wrapped = text;
            if (obj == IntPtr.Zero || compClass == IntPtr.Zero || string.IsNullOrEmpty(text))
            {
                return false;
            }
            if (!OverrideTranslationStore.ContainsArabicPresentationForms(text))
            {
                return false;
            }

            try
            {
                IntPtr wrapModeMethod = FindMethodInHierarchy(compClass, "get_textWrappingMode", 0);
                if (wrapModeMethod != IntPtr.Zero)
                {
                    IntPtr wmExc;
                    IntPtr wmBoxed = InvokeMethod(wrapModeMethod, obj, null, out wmExc);
                    if (wmExc == IntPtr.Zero && wmBoxed != IntPtr.Zero)
                    {
                        int mode = Marshal.ReadInt32(UnboxNativeValue(wmBoxed), 0);
                        if (mode != 1 && mode != 2)
                        {
                            return false;
                        }
                    }
                }
                else
                {
                    IntPtr ewMethod = FindMethodInHierarchy(compClass, "get_enableWordWrapping", 0);
                    if (ewMethod != IntPtr.Zero)
                    {
                        IntPtr ewExc;
                        IntPtr ewBoxed = InvokeMethod(ewMethod, obj, null, out ewExc);
                        if (ewExc == IntPtr.Zero && ewBoxed != IntPtr.Zero)
                        {
                            if (Marshal.ReadByte(UnboxNativeValue(ewBoxed), 0) == 0)
                            {
                                return false;
                            }
                        }
                    }
                }

                IntPtr getRtMethod = FindMethodInHierarchy(compClass, "get_rectTransform", 0);
                IntPtr getPrefMethod = FindMethodInHierarchy(compClass, "GetPreferredValues", 1);
                if (getRtMethod == IntPtr.Zero || getPrefMethod == IntPtr.Zero)
                {
                    return false;
                }

                IntPtr rtExc;
                IntPtr rtObj = InvokeMethod(getRtMethod, obj, null, out rtExc);
                if (rtExc != IntPtr.Zero || rtObj == IntPtr.Zero)
                {
                    return false;
                }
                IntPtr rtClass = _objectGetClass != null ? _objectGetClass(rtObj) : IntPtr.Zero;
                IntPtr getRectMethod = (rtClass != IntPtr.Zero) ? FindMethodInHierarchy(rtClass, "get_rect", 0) : IntPtr.Zero;
                if (getRectMethod == IntPtr.Zero)
                {
                    return false;
                }

                IntPtr rectExc;
                IntPtr rectBoxed = InvokeMethod(getRectMethod, rtObj, null, out rectExc);
                if (rectExc != IntPtr.Zero || rectBoxed == IntPtr.Zero)
                {
                    return false;
                }
                IntPtr rectPtr = UnboxNativeValue(rectBoxed);
                float availW = ReadFloatAt(rectPtr, 8) - 2f;
                float availH = ReadFloatAt(rectPtr, 12);

                IntPtr getMarginMethod = FindMethodInHierarchy(compClass, "get_margin", 0);
                if (getMarginMethod != IntPtr.Zero)
                {
                    IntPtr mExc;
                    IntPtr mBoxed = InvokeMethod(getMarginMethod, obj, null, out mExc);
                    if (mExc == IntPtr.Zero && mBoxed != IntPtr.Zero)
                    {
                        IntPtr mPtr = UnboxNativeValue(mBoxed);
                        availW -= ReadFloatAt(mPtr, 0);
                        availW -= ReadFloatAt(mPtr, 8);
                        availH -= ReadFloatAt(mPtr, 4);
                        availH -= ReadFloatAt(mPtr, 12);
                    }
                }

                if (availW <= 4f || availW >= 100000f || availH <= 4f)
                {
                    return false;
                }

                if (HasNativeHorizontalPreferredFitter(obj, compClass))
                {
                    return false;
                }

                // Measure single-line preferred dimensions before deciding whether to wrap or auto-fit
                bool hasExplicitBreak =
                    text.IndexOf('\n') >= 0 ||
                    text.IndexOf('\r') >= 0 ||
                    text.IndexOf("<br", StringComparison.OrdinalIgnoreCase) >= 0 ||
                    text.IndexOf("<page", StringComparison.OrdinalIgnoreCase) >= 0 ||
                    text.IndexOf("<hpage", StringComparison.OrdinalIgnoreCase) >= 0;

                if (!hasExplicitBreak)
                {
                    IntPtr origStrPtr = NewIl2CppString(text);
                    if (origStrPtr != IntPtr.Zero)
                    {
                        IntPtr pvExc;
                        IntPtr pvBoxed = InvokeMethod(getPrefMethod, obj, new IntPtr[] { origStrPtr }, out pvExc);
                        if (pvExc == IntPtr.Zero && pvBoxed != IntPtr.Zero)
                        {
                            IntPtr pvPtr = UnboxNativeValue(pvBoxed);
                            float prefW = ReadFloatAt(pvPtr, 0);
                            float prefH = ReadFloatAt(pvPtr, 4);
                            if (prefW <= availW)
                            {
                                return false;
                            }
                            if (prefH > 4f && availH < prefH * 1.80f)
                            {
                                FitNativeSingleLineTmpText(obj, compClass, availW, prefW);
                                return false;
                            }
                        }
                    }
                }

                long cacheKey = obj.ToInt64();
                IntPtr getInstId = FindMethodInHierarchy(compClass, "GetInstanceID", 0);
                if (getInstId != IntPtr.Zero)
                {
                    IntPtr idExc;
                    IntPtr idBoxed = InvokeMethod(getInstId, obj, null, out idExc);
                    if (idExc == IntPtr.Zero && idBoxed != IntPtr.Zero)
                    {
                        cacheKey = Marshal.ReadInt32(UnboxNativeValue(idBoxed), 0);
                    }
                }

                Func<string, float> measure = delegate(string cand)
                {
                    IntPtr sPtr = NewIl2CppString(cand);
                    if (sPtr == IntPtr.Zero) return 0f;
                    IntPtr pvExc;
                    IntPtr pvBoxed = InvokeMethod(getPrefMethod, obj, new IntPtr[] { sPtr }, out pvExc);
                    if (pvExc != IntPtr.Zero || pvBoxed == IntPtr.Zero) return 0f;
                    return ReadFloatAt(UnboxNativeValue(pvBoxed), 0);
                };

                return RtlLineWrapper.WrapCached(cacheKey, text, availW, measure, out wrapped);
            }
            catch
            {
                return false;
            }
        }
    }
#endif

    internal sealed class ParameterizedOverrideTemplate
    {
        public string[] Segments;
        public string[] Tokens;
        public string TargetValue;
        public int LiteralLength;

        public static ParameterizedOverrideTemplate TryCreate(string sourceKey, string targetVal)
        {
            if (string.IsNullOrEmpty(sourceKey) || string.IsNullOrEmpty(targetVal))
            {
                return null;
            }
            if (sourceKey.IndexOf('{') < 0 && sourceKey.IndexOf('%') < 0)
            {
                return null;
            }

            List<string> segments = new List<string>();
            List<string> tokens = new List<string>();
            int lastPos = 0;
            int i = 0;
            int literalLen = 0;

            while (i < sourceKey.Length)
            {
                string tok = null;
                int tokLen = 0;
                char ch = sourceKey[i];
                if (ch == '{')
                {
                    int close = sourceKey.IndexOf('}', i + 1);
                    int innerLen = close - i - 1;
                    if (close > i + 1 && innerLen >= 1 && innerLen <= 32)
                    {
                        char first = sourceKey[i + 1];
                        bool validStart = (first >= 'A' && first <= 'Z') || (first >= 'a' && first <= 'z') || (first >= '0' && first <= '9') || first == '_';
                        if (validStart)
                        {
                            bool allValid = true;
                            for (int p = i + 2; p < close; p++)
                            {
                                char pc = sourceKey[p];
                                if (!((pc >= 'A' && pc <= 'Z') || (pc >= 'a' && pc <= 'z') || (pc >= '0' && pc <= '9') || pc == '_' || pc == '.'))
                                {
                                    allValid = false;
                                    break;
                                }
                            }
                            if (allValid)
                            {
                                string candTok = sourceKey.Substring(i, close - i + 1);
                                if (targetVal.IndexOf(candTok, StringComparison.Ordinal) >= 0)
                                {
                                    tok = candTok;
                                    tokLen = tok.Length;
                                }
                            }
                        }
                    }
                }
                else if (ch == '%' && i + 1 < sourceKey.Length)
                {
                    char nxt = sourceKey[i + 1];
                    if (nxt == 's' || nxt == 'd' || nxt == 'f' || nxt == 'i')
                    {
                        string candTok = sourceKey.Substring(i, 2);
                        if (targetVal.IndexOf(candTok, StringComparison.Ordinal) >= 0)
                        {
                            tok = candTok;
                            tokLen = 2;
                        }
                    }
                }

                if (tok != null)
                {
                    string seg = sourceKey.Substring(lastPos, i - lastPos);
                    if (segments.Count > 0 && seg.Length == 0)
                    {
                        return null;
                    }
                    segments.Add(seg);
                    literalLen += seg.Length;
                    tokens.Add(tok);
                    i += tokLen;
                    lastPos = i;
                }
                else
                {
                    i++;
                }
            }

            if (tokens.Count == 0 || tokens.Count > 4)
            {
                return null;
            }

            string tailSeg = sourceKey.Substring(lastPos);
            segments.Add(tailSeg);
            literalLen += tailSeg.Length;
            if (literalLen < 3)
            {
                return null;
            }

            ParameterizedOverrideTemplate tpl = new ParameterizedOverrideTemplate();
            tpl.Segments = segments.ToArray();
            tpl.Tokens = tokens.ToArray();
            tpl.TargetValue = targetVal;
            tpl.LiteralLength = literalLen;
            return tpl;
        }

        public bool TryApply(string input, out string result)
        {
            return TryApply(input, null, out result);
        }

        public bool TryApply(string input, Dictionary<string, string> bySource, out string result)
        {
            result = null;
            if (string.IsNullOrEmpty(input))
            {
                return false;
            }
            if (!input.StartsWith(Segments[0], StringComparison.Ordinal))
            {
                return false;
            }

            int cursor = Segments[0].Length;
            int n = Tokens.Length;
            string[] captured = new string[n];

            for (int i = 0; i < n; i++)
            {
                string nextSeg = Segments[i + 1];
                int endIdx;
                if (i == n - 1)
                {
                    if (nextSeg.Length == 0)
                    {
                        endIdx = input.Length;
                    }
                    else
                    {
                        if (!input.EndsWith(nextSeg, StringComparison.Ordinal))
                        {
                            return false;
                        }
                        endIdx = input.Length - nextSeg.Length;
                        if (endIdx < cursor)
                        {
                            return false;
                        }
                    }
                }
                else
                {
                    endIdx = input.IndexOf(nextSeg, cursor, StringComparison.Ordinal);
                    if (endIdx < 0)
                    {
                        return false;
                    }
                }

                string cap = input.Substring(cursor, endIdx - cursor);
                if (cap.Length == 0 || cap.Length > 120 || cap.IndexOf('\n') >= 0)
                {
                    return false;
                }
                captured[i] = cap;
                cursor = endIdx + nextSeg.Length;
            }

            if (cursor != input.Length)
            {
                return false;
            }

            // استبدال المتغيرات بمسح يساري أحادي المرور لتفادي تداخل القيم المستخرجة وترجمة الجزء الملتقط إن أمكن
            StringBuilder sb = new StringBuilder(TargetValue.Length + 32);
            int pos = 0;
            while (pos < TargetValue.Length)
            {
                int matchedToken = -1;
                for (int t = 0; t < n; t++)
                {
                    if (string.CompareOrdinal(TargetValue, pos, Tokens[t], 0, Tokens[t].Length) == 0)
                    {
                        matchedToken = t;
                        break;
                    }
                }
                if (matchedToken >= 0)
                {
                    string repVal = captured[matchedToken];
                    if (bySource != null && !OverrideTranslationStore.ContainsArabicPresentationForms(repVal))
                    {
                        string capTrans;
                        if (bySource.TryGetValue(repVal, out capTrans) && !string.IsNullOrEmpty(capTrans))
                        {
                            repVal = capTrans;
                        }
                        else
                        {
                            string trimmedCap = repVal.Trim();
                            if (trimmedCap.Length >= 2 && trimmedCap.Length != repVal.Length &&
                                bySource.TryGetValue(trimmedCap, out capTrans) && !string.IsNullOrEmpty(capTrans))
                            {
                                int sIdx = repVal.IndexOf(trimmedCap, StringComparison.Ordinal);
                                if (sIdx >= 0)
                                {
                                    string cLead = repVal.Substring(0, sIdx);
                                    string cTrail = repVal.Substring(sIdx + trimmedCap.Length);
                                    repVal = OverrideTranslationStore.ContainsArabicPresentationForms(capTrans)
                                        ? (cTrail + capTrans + cLead)
                                        : (cLead + capTrans + cTrail);
                                }
                                else
                                {
                                    repVal = capTrans;
                                }
                            }
                        }
                    }
                    sb.Append(repVal);
                    pos += Tokens[matchedToken].Length;
                }
                else
                {
                    sb.Append(TargetValue[pos]);
                    pos++;
                }
            }

            result = sb.ToString();
            return true;
        }
    }

    internal static class SimpleOverrideJsonParser
    {
        public static void Parse(
            string json,
            out Dictionary<string, string> byKey,
            out Dictionary<string, string> bySource
        )
        {
            byKey = new Dictionary<string, string>(StringComparer.Ordinal);
            bySource = new Dictionary<string, string>(StringComparer.Ordinal);
            if (string.IsNullOrEmpty(json))
            {
                return;
            }

            int pos = 0;
            SkipWhitespace(json, ref pos);
            if (pos >= json.Length || json[pos] != '{')
            {
                return;
            }
            pos++;

            while (pos < json.Length)
            {
                SkipWhitespace(json, ref pos);
                if (pos >= json.Length || json[pos] == '}')
                {
                    break;
                }
                if (json[pos] == ',')
                {
                    pos++;
                    continue;
                }
                if (json[pos] != '"')
                {
                    break;
                }
                string key = ReadString(json, ref pos);
                SkipWhitespace(json, ref pos);
                if (pos < json.Length && json[pos] == ':')
                {
                    pos++;
                }
                SkipWhitespace(json, ref pos);

                if (pos < json.Length && json[pos] == '{' && string.Equals(key, "by_key", StringComparison.Ordinal))
                {
                    ParseFlatStringObject(json, ref pos, byKey);
                }
                else if (pos < json.Length && json[pos] == '{' && string.Equals(key, "by_source", StringComparison.Ordinal))
                {
                    ParseFlatStringObject(json, ref pos, bySource);
                }
                else
                {
                    SkipValue(json, ref pos);
                }
            }
        }

        private static void ParseFlatStringObject(string json, ref int pos, Dictionary<string, string> target)
        {
            if (pos >= json.Length || json[pos] != '{')
            {
                return;
            }
            pos++;
            while (pos < json.Length)
            {
                SkipWhitespace(json, ref pos);
                if (pos >= json.Length)
                {
                    break;
                }
                if (json[pos] == '}')
                {
                    pos++;
                    break;
                }
                if (json[pos] == ',')
                {
                    pos++;
                    continue;
                }
                if (json[pos] != '"')
                {
                    break;
                }
                string key = ReadString(json, ref pos);
                SkipWhitespace(json, ref pos);
                if (pos < json.Length && json[pos] == ':')
                {
                    pos++;
                }
                SkipWhitespace(json, ref pos);
                if (pos < json.Length && json[pos] == '"')
                {
                    string val = ReadString(json, ref pos);
                    target[key] = val;
                }
                else
                {
                    SkipValue(json, ref pos);
                }
            }
        }

        private static void SkipWhitespace(string json, ref int pos)
        {
            while (pos < json.Length)
            {
                char c = json[pos];
                if (c == ' ' || c == '\t' || c == '\r' || c == '\n' || c == '\uFEFF')
                {
                    pos++;
                }
                else
                {
                    break;
                }
            }
        }

        private static string ReadString(string json, ref int pos)
        {
            if (pos >= json.Length || json[pos] != '"')
            {
                return string.Empty;
            }
            pos++;
            StringBuilder sb = new StringBuilder();
            while (pos < json.Length)
            {
                char ch = json[pos++];
                if (ch == '"')
                {
                    break;
                }
                if (ch == '\\' && pos < json.Length)
                {
                    char esc = json[pos++];
                    switch (esc)
                    {
                        case '"': sb.Append('"'); break;
                        case '\\': sb.Append('\\'); break;
                        case '/': sb.Append('/'); break;
                        case 'b': sb.Append('\b'); break;
                        case 'f': sb.Append('\f'); break;
                        case 'n': sb.Append('\n'); break;
                        case 'r': sb.Append('\r'); break;
                        case 't': sb.Append('\t'); break;
                        case 'u':
                            if (pos + 4 <= json.Length)
                            {
                                string hex = json.Substring(pos, 4);
                                try
                                {
                                    int code = Convert.ToInt32(hex, 16);
                                    sb.Append((char)code);
                                    pos += 4;
                                }
                                catch
                                {
                                    sb.Append("\\u");
                                }
                            }
                            break;
                        default:
                            sb.Append(esc);
                            break;
                    }
                }
                else
                {
                    sb.Append(ch);
                }
            }
            return sb.ToString();
        }

        private static void SkipValue(string json, ref int pos)
        {
            SkipWhitespace(json, ref pos);
            if (pos >= json.Length)
            {
                return;
            }
            char c = json[pos];
            if (c == '"')
            {
                ReadString(json, ref pos);
                return;
            }
            if (c == '{' || c == '[')
            {
                int depth = 0;
                while (pos < json.Length)
                {
                    char ch = json[pos];
                    if (ch == '"')
                    {
                        ReadString(json, ref pos);
                        continue;
                    }
                    if (ch == '{' || ch == '[')
                    {
                        depth++;
                    }
                    else if (ch == '}' || ch == ']')
                    {
                        depth--;
                        pos++;
                        if (depth <= 0)
                        {
                            break;
                        }
                        continue;
                    }
                    pos++;
                }
                return;
            }
            while (pos < json.Length)
            {
                char ch = json[pos];
                if (ch == ',' || ch == '}' || ch == ']' || ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n')
                {
                    break;
                }
                pos++;
            }
        }
    }
}
