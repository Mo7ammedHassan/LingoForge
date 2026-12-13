#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <stdint.h>
#include <stddef.h>

#ifndef PROXY_EXPORTS_INC
#ifdef PROXY_UNIT_TEST
#define PROXY_DLL_NAME L"version.dll"
#define PROXY_EXPORT_COUNT 1u
struct ProxyExportMeta {
    const char* name;
    uint16_t ordinal;
};
static const ProxyExportMeta kProxyExports[PROXY_EXPORT_COUNT] = {
    { nullptr, 0u },
};
#else
#error "PROXY_EXPORTS_INC must be defined (e.g. \"dwmapi_exports.inc\")"
#endif
#else
struct ProxyExportMeta {
    const char* name;
    uint16_t ordinal;
};

#include PROXY_EXPORTS_INC
#endif

extern "C" void* g_real_procs[PROXY_EXPORT_COUNT] = {};

static const size_t kLongPathCap = 4096;

static INIT_ONCE g_real_dll_once = INIT_ONCE_STATIC_INIT;
static HMODULE g_real_dll = nullptr;

static BOOL CALLBACK InitRealDllCallback(PINIT_ONCE, PVOID, PVOID*) {
    wchar_t* sys_dir = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kLongPathCap * sizeof(wchar_t));
    wchar_t* full_path = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kLongPathCap * sizeof(wchar_t));
    if (!sys_dir || !full_path) {
        if (sys_dir) HeapFree(GetProcessHeap(), 0, sys_dir);
        if (full_path) HeapFree(GetProcessHeap(), 0, full_path);
        return TRUE;
    }
    UINT n = GetSystemDirectoryW(sys_dir, (UINT)kLongPathCap);
    if (n > 0 && n < kLongPathCap - 64) {
        size_t i = 0;
        while (i < n && i + 2 < kLongPathCap) {
            full_path[i] = sys_dir[i];
            ++i;
        }
        if (i > 0 && full_path[i - 1] != L'\\') {
            full_path[i++] = L'\\';
        }
        const wchar_t* dll_name = PROXY_DLL_NAME;
        while (*dll_name && i + 1 < kLongPathCap) {
            full_path[i++] = *dll_name++;
        }
        full_path[i] = L'\0';

        HMODULE h = GetModuleHandleW(full_path);
        if (!h) {
            h = LoadLibraryExW(full_path, nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
        }
        if (!h) {
            h = LoadLibraryW(full_path);
        }
        g_real_dll = h;
    }
    HeapFree(GetProcessHeap(), 0, sys_dir);
    HeapFree(GetProcessHeap(), 0, full_path);
    return TRUE;
}

extern "C" void* ResolveRealProc(uint32_t idx) {
    if (idx >= PROXY_EXPORT_COUNT) {
        return nullptr;
    }
    void* existing = InterlockedCompareExchangePointer(&g_real_procs[idx], nullptr, nullptr);
    if (existing != nullptr) {
        return existing;
    }
    InitOnceExecuteOnce(&g_real_dll_once, InitRealDllCallback, nullptr, nullptr);
    if (g_real_dll == nullptr) {
        return nullptr;
    }
    const ProxyExportMeta& meta = kProxyExports[idx];
    FARPROC proc = nullptr;
    if (meta.name != nullptr && meta.name[0] != '\0') {
        proc = GetProcAddress(g_real_dll, meta.name);
    }
    if (proc == nullptr && meta.ordinal != 0) {
        proc = GetProcAddress(g_real_dll, MAKEINTRESOURCEA(meta.ordinal));
    }
    if (proc != nullptr) {
        InterlockedExchangePointer(&g_real_procs[idx], (void*)proc);
    }
    return (void*)proc;
}

// ---------------------------------------------------------------------------
// Minimal Pure-Win32 String / Memory / Hex Helpers (zero extra DLL imports)
// ---------------------------------------------------------------------------

static size_t StrLenA(const char* s) {
    size_t n = 0;
    while (s && s[n]) ++n;
    return n;
}

static size_t StrLenW(const wchar_t* s) {
    size_t n = 0;
    while (s && s[n]) ++n;
    return n;
}

static char ToLowerA(char c) {
    return (c >= 'A' && c <= 'Z') ? (char)(c + ('a' - 'A')) : c;
}

static wchar_t ToLowerW(wchar_t c) {
    return (c >= L'A' && c <= L'Z') ? (wchar_t)(c + (L'a' - L'A')) : c;
}

static bool EqualsIgnoreCaseA(const char* a, const char* b) {
    if (!a || !b) return false;
    while (*a && *b) {
        if (ToLowerA(*a) != ToLowerA(*b)) return false;
        ++a;
        ++b;
    }
    return *a == '\0' && *b == '\0';
}

static bool EqualsIgnoreCaseW(const wchar_t* a, const wchar_t* b) {
    if (!a || !b) return false;
    while (*a && *b) {
        if (ToLowerW(*a) != ToLowerW(*b)) return false;
        ++a;
        ++b;
    }
    return *a == L'\0' && *b == L'\0';
}

static bool ContainsIgnoreCaseW(const wchar_t* haystack, const wchar_t* needle) {
    if (!haystack || !needle || !*needle) return false;
    size_t nlen = StrLenW(needle);
    for (size_t i = 0; haystack[i]; ++i) {
        size_t j = 0;
        while (j < nlen && haystack[i + j] && ToLowerW(haystack[i + j]) == ToLowerW(needle[j])) {
            ++j;
        }
        if (j == nlen) return true;
    }
    return false;
}

static void CopyW(wchar_t* dst, size_t dst_cap, const wchar_t* src) {
    if (!dst || dst_cap == 0) return;
    size_t i = 0;
    if (src) {
        while (src[i] && i + 1 < dst_cap) {
            dst[i] = src[i];
            ++i;
        }
    }
    dst[i] = L'\0';
}

static const wchar_t* BaseNameW(const wchar_t* path) {
    if (!path) return L"";
    const wchar_t* last = path;
    for (const wchar_t* p = path; *p; ++p) {
        if (*p == L'\\' || *p == L'/') {
            last = p + 1;
        }
    }
    return last;
}

static void DirNameW(const wchar_t* path, wchar_t* out_dir, size_t cap) {
    CopyW(out_dir, cap, path);
    size_t n = StrLenW(out_dir);
    while (n > 0 && out_dir[n - 1] != L'\\' && out_dir[n - 1] != L'/') {
        --n;
    }
    if (n > 0) {
        out_dir[n - 1] = L'\0';
    } else if (cap > 0) {
        out_dir[0] = L'.';
        if (cap > 1) out_dir[1] = L'\0';
    }
}

static bool HasLongPathPrefixW(const wchar_t* p) {
    return p && p[0] == L'\\' && p[1] == L'\\' && p[2] == L'?' && p[3] == L'\\';
}

static bool IsUncPathW(const wchar_t* p) {
    return p && p[0] == L'\\' && p[1] == L'\\' && p[2] != L'?' && p[2] != L'.';
}

static void CanonicalizeLongPathW(const wchar_t* input, wchar_t* out, size_t cap) {
    if (!out || cap == 0) return;
    out[0] = L'\0';
    if (!input || !input[0]) return;

    wchar_t* norm = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, cap * sizeof(wchar_t));
    if (!norm) {
        CopyW(out, cap, input);
        return;
    }
    CopyW(norm, cap, input);
    for (size_t i = 0; norm[i]; ++i) {
        if (norm[i] == L'/') norm[i] = L'\\';
    }

    if (HasLongPathPrefixW(norm)) {
        CopyW(out, cap, norm);
        HeapFree(GetProcessHeap(), 0, norm);
        return;
    }

    wchar_t* full = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, cap * sizeof(wchar_t));
    if (!full) {
        CopyW(out, cap, norm);
        HeapFree(GetProcessHeap(), 0, norm);
        return;
    }

    DWORD flen = GetFullPathNameW(norm, (DWORD)cap, full, nullptr);
    const wchar_t* resolved = (flen > 0 && flen < cap) ? full : norm;
    size_t rlen = StrLenW(resolved);

    if (rlen >= 248 && !HasLongPathPrefixW(resolved)) {
        if (IsUncPathW(resolved) && rlen + 7 < cap) {
            CopyW(out, cap, L"\\\\?\\UNC\\");
            CopyW(out + 8, cap - 8, resolved + 2);
        } else if (((resolved[0] >= L'A' && resolved[0] <= L'Z') ||
                    (resolved[0] >= L'a' && resolved[0] <= L'z')) &&
                   resolved[1] == L':' && rlen + 5 < cap) {
            CopyW(out, cap, L"\\\\?\\");
            CopyW(out + 4, cap - 4, resolved);
        } else {
            CopyW(out, cap, resolved);
        }
    } else {
        CopyW(out, cap, resolved);
    }

    HeapFree(GetProcessHeap(), 0, full);
    HeapFree(GetProcessHeap(), 0, norm);
}

static bool IsAbsolutePathW(const wchar_t* p) {
    if (!p || !p[0]) return false;
    if (p[0] == L'\\' && p[1] == L'\\') return true;
    if (((p[0] >= L'A' && p[0] <= L'Z') || (p[0] >= L'a' && p[0] <= L'z')) && p[1] == L':') {
        return true;
    }
    return false;
}

static void JoinPathW(const wchar_t* base_dir, const wchar_t* rel_or_abs, wchar_t* out, size_t cap) {
    if (!out || cap == 0) return;
    if (!rel_or_abs || !rel_or_abs[0]) {
        out[0] = L'\0';
        return;
    }
    wchar_t* joined = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, cap * sizeof(wchar_t));
    if (!joined) {
        out[0] = L'\0';
        return;
    }
    if (IsAbsolutePathW(rel_or_abs)) {
        CopyW(joined, cap, rel_or_abs);
    } else {
        size_t pos = 0;
        if (base_dir) {
            while (base_dir[pos] && pos + 2 < cap) {
                joined[pos] = base_dir[pos];
                ++pos;
            }
        }
        if (pos > 0 && joined[pos - 1] != L'\\' && joined[pos - 1] != L'/' && pos + 1 < cap) {
            joined[pos++] = L'\\';
        }
        size_t j = 0;
        while (rel_or_abs[j] && pos + 1 < cap) {
            wchar_t ch = rel_or_abs[j++];
            if (ch == L'/') ch = L'\\';
            joined[pos++] = ch;
        }
        joined[pos] = L'\0';
    }
    CanonicalizeLongPathW(joined, out, cap);
    HeapFree(GetProcessHeap(), 0, joined);
}

static bool ParseUInt32(const char* s, uint32_t* out) {
    if (!s || !*s || !out) return false;
    while (*s == ' ' || *s == '\t') ++s;
    if (!*s) return false;
    int base = 10;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        base = 16;
        s += 2;
    }
    if (!*s) return false;
    uint64_t val = 0;
    bool any = false;
    while (*s) {
        char c = *s;
        int d = -1;
        if (c >= '0' && c <= '9') d = c - '0';
        else if (base == 16 && c >= 'a' && c <= 'f') d = 10 + (c - 'a');
        else if (base == 16 && c >= 'A' && c <= 'F') d = 10 + (c - 'A');
        else if (c == ' ' || c == '\t') break;
        else return false;
        val = val * (uint64_t)base + (uint64_t)d;
        if (val > 0xFFFFFFFFULL) return false;
        any = true;
        ++s;
    }
    if (!any) return false;
    *out = (uint32_t)val;
    return true;
}

static void ZeroMem(void* p, size_t n) {
    uint8_t* b = (uint8_t*)p;
    for (size_t i = 0; i < n; ++i) b[i] = 0;
}

static void CopyMem(void* dst, const void* src, size_t n) {
    uint8_t* d = (uint8_t*)dst;
    const uint8_t* s = (const uint8_t*)src;
    for (size_t i = 0; i < n; ++i) d[i] = s[i];
}

// ---------------------------------------------------------------------------
// Thread-Safe Diagnostic Logger
// ---------------------------------------------------------------------------

static SRWLOCK g_log_lock = SRWLOCK_INIT;
static wchar_t g_log_path[kLongPathCap] = L"";
static LONG g_log_lines = 0;
static const LONG kMaxLogLines = 256;

static void InitLogFile(const wchar_t* path) {
    if (!path || !path[0]) return;
    AcquireSRWLockExclusive(&g_log_lock);
    CanonicalizeLongPathW(path, g_log_path, kLongPathCap);
    HANDLE h = CreateFileW(g_log_path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                           nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h != INVALID_HANDLE_VALUE) {
        CloseHandle(h);
    }
    ReleaseSRWLockExclusive(&g_log_lock);
}

static void WriteLogLine(const char* line) {
    if (!g_log_path[0] || !line) return;
    if (InterlockedIncrement(&g_log_lines) > kMaxLogLines) return;
    AcquireSRWLockExclusive(&g_log_lock);
    HANDLE h = CreateFileW(g_log_path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE,
                           nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h != INVALID_HANDLE_VALUE) {
        DWORD written = 0;
        DWORD len = (DWORD)StrLenA(line);
        if (len > 0) WriteFile(h, line, len, &written, nullptr);
        WriteFile(h, "\r\n", 2, &written, nullptr);
        CloseHandle(h);
    }
    ReleaseSRWLockExclusive(&g_log_lock);
}

static char* AppendStr(char* dst, char* end, const char* src) {
    while (dst < end && src && *src) *dst++ = *src++;
    return dst;
}

static char* AppendHex(char* dst, char* end, uint64_t v) {
    dst = AppendStr(dst, end, "0x");
    char buf[20];
    int n = 0;
    if (v == 0) {
        buf[n++] = '0';
    } else {
        while (v > 0 && n < 16) {
            uint8_t nib = (uint8_t)(v & 0xF);
            buf[n++] = (char)(nib < 10 ? ('0' + nib) : ('a' + (nib - 10)));
            v >>= 4;
        }
    }
    while (n > 0 && dst < end) *dst++ = buf[--n];
    return dst;
}

static char* AppendUInt(char* dst, char* end, uint64_t v) {
    char buf[24];
    int n = 0;
    if (v == 0) {
        buf[n++] = '0';
    } else {
        while (v > 0 && n < 22) {
            buf[n++] = (char)('0' + (v % 10));
            v /= 10;
        }
    }
    while (n > 0 && dst < end) *dst++ = buf[--n];
    return dst;
}

// ---------------------------------------------------------------------------
// Configuration & Font Buffers
// ---------------------------------------------------------------------------

struct FontBuffer {
    const uint8_t* data;
    uint32_t size;
};

struct ProxyConfig {
    bool enabled;
    wchar_t target_exe[256];
    wchar_t regular_font[kLongPathCap];
    wchar_t bold_font[kLongPathCap];
    wchar_t light_font[kLongPathCap];
    wchar_t log_file[kLongPathCap];
    bool has_pe_meta;
    uint32_t pe_timestamp;
    uint32_t pe_size_of_image;
    uint32_t hook_target_rva;
    uint32_t hook_call_sites[32];
    uint32_t hook_call_site_count;
};

static FontBuffer g_font_regular = { nullptr, 0 };
static FontBuffer g_font_bold = { nullptr, 0 };
static FontBuffer g_font_light = { nullptr, 0 };

static bool ReadWholeFile(const wchar_t* path, uint32_t max_bytes, uint8_t** out_buf, uint32_t* out_len) {
    *out_buf = nullptr;
    *out_len = 0;
    if (!path || !path[0]) return false;
    wchar_t* open_path = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kLongPathCap * sizeof(wchar_t));
    if (!open_path) return false;
    CanonicalizeLongPathW(path, open_path, kLongPathCap);
    HANDLE h = CreateFileW(open_path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    HeapFree(GetProcessHeap(), 0, open_path);
    if (h == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER li;
    if (!GetFileSizeEx(h, &li) || li.QuadPart <= 0 || li.QuadPart > (LONGLONG)max_bytes) {
        CloseHandle(h);
        return false;
    }
    uint32_t sz = (uint32_t)li.QuadPart;
    uint8_t* buf = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, sz + 1);
    if (!buf) {
        CloseHandle(h);
        return false;
    }
    DWORD total = 0;
    while (total < sz) {
        DWORD chunk = 0;
        if (!ReadFile(h, buf + total, sz - total, &chunk, nullptr) || chunk == 0) {
            HeapFree(GetProcessHeap(), 0, buf);
            CloseHandle(h);
            return false;
        }
        total += chunk;
    }
    buf[sz] = 0;
    CloseHandle(h);
    *out_buf = buf;
    *out_len = sz;
    return true;
}

static void Utf8ToWide(const char* src, wchar_t* dst, size_t dst_cap) {
    if (!dst || dst_cap == 0) return;
    dst[0] = L'\0';
    if (!src || !*src) return;
    int r = MultiByteToWideChar(CP_UTF8, 0, src, -1, dst, (int)dst_cap);
    if (r <= 0) {
        // Fallback byte-by-byte ASCII widening
        size_t i = 0;
        while (src[i] && i + 1 < dst_cap) {
            dst[i] = (wchar_t)(unsigned char)src[i];
            ++i;
        }
        dst[i] = L'\0';
    }
}

static void ParseIniFile(const wchar_t* dll_dir, const wchar_t* ini_path, ProxyConfig* cfg) {
    ZeroMem(cfg, sizeof(*cfg));
    cfg->enabled = false;

    uint8_t* raw = nullptr;
    uint32_t len = 0;
    if (!ReadWholeFile(ini_path, 256 * 1024, &raw, &len)) {
        return;
    }

    cfg->enabled = true;
    CopyW(cfg->log_file, kLongPathCap, L"arabic_ue_font.log");

    char* val = (char*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, 4096);
    wchar_t* tmp_w = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kLongPathCap * sizeof(wchar_t));
    if (!val || !tmp_w) {
        if (val) HeapFree(GetProcessHeap(), 0, val);
        if (tmp_w) HeapFree(GetProcessHeap(), 0, tmp_w);
        HeapFree(GetProcessHeap(), 0, raw);
        cfg->enabled = false;
        return;
    }

    size_t pos = 0;
    if (len >= 3 && raw[0] == 0xEF && raw[1] == 0xBB && raw[2] == 0xBF) {
        pos = 3;
    }

    char* text = (char*)raw;
    while (pos < len) {
        size_t line_start = pos;
        while (pos < len && text[pos] != '\n' && text[pos] != '\r') ++pos;
        size_t line_end = pos;
        while (pos < len && (text[pos] == '\n' || text[pos] == '\r')) ++pos;

        while (line_start < line_end && (text[line_start] == ' ' || text[line_start] == '\t')) ++line_start;
        while (line_end > line_start && (text[line_end - 1] == ' ' || text[line_end - 1] == '\t')) --line_end;
        if (line_start >= line_end) continue;

        char first = text[line_start];
        if (first == ';' || first == '#' || first == '[') continue;

        size_t eq = line_start;
        while (eq < line_end && text[eq] != '=') ++eq;
        if (eq >= line_end) continue;

        size_t k_end = eq;
        while (k_end > line_start && (text[k_end - 1] == ' ' || text[k_end - 1] == '\t')) --k_end;
        size_t v_start = eq + 1;
        while (v_start < line_end && (text[v_start] == ' ' || text[v_start] == '\t')) ++v_start;

        char key[64];
        size_t klen = k_end - line_start;
        if (klen == 0 || klen >= sizeof(key)) continue;
        CopyMem(key, text + line_start, klen);
        key[klen] = '\0';

        size_t vlen = line_end - v_start;
        if (vlen >= 4096) vlen = 4095;
        CopyMem(val, text + v_start, vlen);
        val[vlen] = '\0';

        if (EqualsIgnoreCaseA(key, "Enabled")) {
            cfg->enabled = !(EqualsIgnoreCaseA(val, "0") || EqualsIgnoreCaseA(val, "false") || EqualsIgnoreCaseA(val, "no"));
        } else if (EqualsIgnoreCaseA(key, "TargetExe")) {
            Utf8ToWide(val, cfg->target_exe, sizeof(cfg->target_exe) / sizeof(wchar_t));
        } else if (EqualsIgnoreCaseA(key, "RegularFont")) {
            Utf8ToWide(val, tmp_w, kLongPathCap);
            JoinPathW(dll_dir, tmp_w, cfg->regular_font, kLongPathCap);
        } else if (EqualsIgnoreCaseA(key, "BoldFont")) {
            Utf8ToWide(val, tmp_w, kLongPathCap);
            JoinPathW(dll_dir, tmp_w, cfg->bold_font, kLongPathCap);
        } else if (EqualsIgnoreCaseA(key, "LightFont")) {
            Utf8ToWide(val, tmp_w, kLongPathCap);
            JoinPathW(dll_dir, tmp_w, cfg->light_font, kLongPathCap);
        } else if (EqualsIgnoreCaseA(key, "LogFile")) {
            Utf8ToWide(val, tmp_w, kLongPathCap);
            JoinPathW(dll_dir, tmp_w, cfg->log_file, kLongPathCap);
        } else if (EqualsIgnoreCaseA(key, "PeTimeDateStamp")) {
            uint32_t v = 0;
            if (ParseUInt32(val, &v)) {
                cfg->pe_timestamp = v;
                cfg->has_pe_meta = true;
            }
        } else if (EqualsIgnoreCaseA(key, "PeSizeOfImage")) {
            uint32_t v = 0;
            if (ParseUInt32(val, &v)) {
                cfg->pe_size_of_image = v;
                cfg->has_pe_meta = true;
            }
        } else if (EqualsIgnoreCaseA(key, "HookTargetRva")) {
            uint32_t v = 0;
            if (ParseUInt32(val, &v)) {
                cfg->hook_target_rva = v;
            }
        } else if (EqualsIgnoreCaseA(key, "HookCallSites")) {
            char* p = val;
            while (*p && cfg->hook_call_site_count < 32) {
                while (*p == ' ' || *p == '\t' || *p == ',') ++p;
                if (!*p) break;
                char* start = p;
                while (*p && *p != ',') ++p;
                char saved = *p;
                *p = '\0';
                uint32_t rva = 0;
                if (ParseUInt32(start, &rva) && rva != 0) {
                    cfg->hook_call_sites[cfg->hook_call_site_count++] = rva;
                }
                if (saved == '\0') break;
                ++p;
            }
        }
    }

    HeapFree(GetProcessHeap(), 0, raw);

    // Ensure default log path is joined to dll_dir if LogFile wasn't specified in INI
    if (!IsAbsolutePathW(cfg->log_file)) {
        JoinPathW(dll_dir, cfg->log_file, tmp_w, kLongPathCap);
        CopyW(cfg->log_file, kLongPathCap, tmp_w);
    }

    HeapFree(GetProcessHeap(), 0, tmp_w);
    HeapFree(GetProcessHeap(), 0, val);
}

// ---------------------------------------------------------------------------
// TTF / OTF cmap & OS/2 Weight Parser
// ---------------------------------------------------------------------------

static inline uint16_t ReadU16BE(const uint8_t* p) {
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static inline int16_t ReadI16BE(const uint8_t* p) {
    return (int16_t)ReadU16BE(p);
}

static inline uint32_t ReadU32BE(const uint8_t* p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static inline void WriteU16BE(uint8_t* p, uint16_t v) {
    p[0] = (uint8_t)((v >> 8) & 0xFFu);
    p[1] = (uint8_t)(v & 0xFFu);
}

static inline void WriteU32BE(uint8_t* p, uint32_t v) {
    p[0] = (uint8_t)((v >> 24) & 0xFFu);
    p[1] = (uint8_t)((v >> 16) & 0xFFu);
    p[2] = (uint8_t)((v >> 8) & 0xFFu);
    p[3] = (uint8_t)(v & 0xFFu);
}

static uint32_t CmapGetGlyphId(const uint8_t* data, uint32_t len, uint32_t sub_off, uint32_t cp) {
    if (sub_off + 6 > len) return 0;
    uint16_t fmt = ReadU16BE(data + sub_off);
    if (fmt == 4) {
        if (cp > 0xFFFFu || sub_off + 16 > len) return 0;
        uint16_t seg_count_x2 = ReadU16BE(data + sub_off + 6);
        uint32_t seg_count = seg_count_x2 / 2;
        uint32_t end_arr = sub_off + 14;
        uint32_t start_arr = end_arr + seg_count_x2 + 2;
        uint32_t delta_arr = start_arr + seg_count_x2;
        uint32_t range_arr = delta_arr + seg_count_x2;
        if (range_arr + seg_count_x2 > len) return 0;

        int32_t lo = 0, hi = (int32_t)seg_count - 1;
        while (lo <= hi) {
            int32_t mid = (lo + hi) / 2;
            uint16_t end_c = ReadU16BE(data + end_arr + (uint32_t)mid * 2);
            if (cp > end_c) {
                lo = mid + 1;
                continue;
            }
            uint16_t start_c = ReadU16BE(data + start_arr + (uint32_t)mid * 2);
            if (cp < start_c) {
                hi = mid - 1;
                continue;
            }
            if (start_c == 0xFFFFu && end_c == 0xFFFFu) return 0;
            int16_t id_delta = ReadI16BE(data + delta_arr + (uint32_t)mid * 2);
            uint32_t id_range_pos = range_arr + (uint32_t)mid * 2;
            uint16_t id_range_off = ReadU16BE(data + id_range_pos);
            if (id_range_off == 0) {
                return (((uint32_t)cp + (uint32_t)(int32_t)id_delta) & 0xFFFFu);
            }
            uint32_t glyph_ptr = id_range_pos + id_range_off + 2 * (cp - start_c);
            if (glyph_ptr + 2 > len) return 0;
            uint16_t gid = ReadU16BE(data + glyph_ptr);
            return (gid != 0) ? (((uint32_t)gid + (uint32_t)(int32_t)id_delta) & 0xFFFFu) : 0;
        }
        return 0;
    }
    if (fmt == 12) {
        if (sub_off + 16 > len) return 0;
        uint32_t num_groups = ReadU32BE(data + sub_off + 12);
        uint32_t groups_off = sub_off + 16;
        uint32_t max_groups = (len - groups_off) / 12;
        if (num_groups > max_groups) num_groups = max_groups;
        int32_t lo = 0, hi = (int32_t)num_groups - 1;
        while (lo <= hi) {
            int32_t mid = (lo + hi) / 2;
            uint32_t g_off = groups_off + (uint32_t)mid * 12;
            uint32_t sc = ReadU32BE(data + g_off);
            uint32_t ec = ReadU32BE(data + g_off + 4);
            uint32_t sg = ReadU32BE(data + g_off + 8);
            if (cp < sc) hi = mid - 1;
            else if (cp > ec) lo = mid + 1;
            else return sg + (cp - sc);
        }
        return 0;
    }
    return 0;
}

static bool CmapHasCodepoint(const uint8_t* data, uint32_t len, uint32_t sub_off, uint32_t cp) {
    return CmapGetGlyphId(data, len, sub_off, cp) != 0;
}

struct TtfInspectResult {
    bool valid_sfnt;
    bool has_latin;
    bool has_arabic;
    bool is_icon_or_cjk;
    uint16_t weight;
    uint16_t units_per_em;
    uint32_t line_height_milli;
    uint32_t latin_adv_milli;
};

static TtfInspectResult InspectTtfBytes(const uint8_t* data, uint32_t len) {
    TtfInspectResult res = { false, false, false, false, 400, 0, 0, 0 };
    if (!data || len < 16) return res;

    uint32_t magic = ReadU32BE(data);
    if (magic != 0x00010000u && magic != 0x4F54544Fu /*OTTO*/ &&
        magic != 0x74727565u /*true*/ && magic != 0x74797031u /*typ1*/) {
        return res;
    }

    uint16_t num_tables = ReadU16BE(data + 4);
    if (12u + (uint32_t)num_tables * 16u > len) return res;

    uint32_t cmap_off = 0;
    bool has_cmap = false;
    uint32_t head_off = 0;
    uint32_t head_len = 0;
    uint32_t os2_off = 0;
    uint32_t os2_len = 0;
    uint32_t hhea_off = 0;
    uint32_t hhea_len = 0;
    uint32_t hmtx_off = 0;
    uint32_t hmtx_len = 0;
    for (uint16_t i = 0; i < num_tables; ++i) {
        uint32_t rec = 12u + (uint32_t)i * 16u;
        uint32_t tag = ReadU32BE(data + rec);
        uint32_t t_off = ReadU32BE(data + rec + 8);
        uint32_t t_len = ReadU32BE(data + rec + 12);
        if (tag == 0x636D6170u /*cmap*/) {
            cmap_off = t_off;
            has_cmap = true;
        } else if (tag == 0x68656164u /*head*/) {
            head_off = t_off;
            head_len = t_len;
        } else if (tag == 0x4F532F32u /*OS/2*/) {
            os2_off = t_off;
            os2_len = t_len;
        } else if (tag == 0x68686561u /*hhea*/) {
            hhea_off = t_off;
            hhea_len = t_len;
        } else if (tag == 0x686D7478u /*hmtx*/) {
            hmtx_off = t_off;
            hmtx_len = t_len;
        }
    }

    res.valid_sfnt = true;
    if (os2_off != 0 && os2_len >= 6 && os2_off + 6 <= len) {
        uint16_t w = ReadU16BE(data + os2_off + 4);
        if (w >= 100 && w <= 1000) res.weight = w;
    }

    if (head_off != 0 && head_len >= 54 && head_off + 54 <= len) {
        uint16_t upm = ReadU16BE(data + head_off + 18);
        if (upm >= 16 && upm <= 16384) {
            res.units_per_em = upm;
            int32_t lh_units = 0;
            if (hhea_off != 0 && hhea_len >= 36 && hhea_off + 36 <= len) {
                int32_t h_asc = ReadI16BE(data + hhea_off + 4);
                int32_t h_desc = ReadI16BE(data + hhea_off + 6);
                int32_t h_lg = ReadI16BE(data + hhea_off + 8);
                int32_t cand = h_asc - h_desc + (h_lg > 0 ? h_lg : 0);
                if (cand > 0) lh_units = cand;
            }
            if (lh_units <= 0 && os2_off != 0 && os2_len >= 78 && os2_off + 78 <= len) {
                int32_t t_asc = ReadI16BE(data + os2_off + 68);
                int32_t t_desc = ReadI16BE(data + os2_off + 70);
                int32_t t_lg = ReadI16BE(data + os2_off + 72);
                if (t_asc - t_desc > 0) {
                    lh_units = t_asc - t_desc + (t_lg > 0 ? t_lg : 0);
                } else {
                    uint32_t w_asc = ReadU16BE(data + os2_off + 74);
                    uint32_t w_desc = ReadU16BE(data + os2_off + 76);
                    if (w_asc + w_desc > 0) lh_units = (int32_t)(w_asc + w_desc);
                }
            }
            if (lh_units > 0) {
                uint32_t lhm = (uint32_t)(((uint64_t)(uint32_t)lh_units * 1000u) / upm);
                if (lhm >= 400u && lhm <= 3000u) {
                    res.line_height_milli = lhm;
                }
            }
        }
    }

    if (!has_cmap || cmap_off + 4 > len) return res;
    uint16_t num_sub = ReadU16BE(data + cmap_off + 2);
    if (cmap_off + 4u + (uint32_t)num_sub * 8u > len) return res;

    static const uint32_t kLatinProbe[3] = { 'A', 'a', '0' };
    static const uint32_t kArabicProbe[4] = { 0x0627u, 0x0628u, 0x0644u, 0x064Au };

    for (uint16_t i = 0; i < num_sub; ++i) {
        uint32_t hdr = cmap_off + 4u + (uint32_t)i * 8u;
        uint16_t plat = ReadU16BE(data + hdr);
        uint16_t enc = ReadU16BE(data + hdr + 2);
        uint32_t rel = ReadU32BE(data + hdr + 4);
        if (rel > len - cmap_off) continue;
        uint32_t sub_abs = cmap_off + rel;
        if (sub_abs + 4 > len) continue;

        bool supported =
            (plat == 3 && (enc == 10 || enc == 1)) ||
            (plat == 0 && (enc == 4 || enc == 6 || enc == 3 || enc == 2 || enc == 1 || enc == 0));
        if (!supported) continue;

        if (!res.has_latin) {
            bool ok = true;
            for (int k = 0; k < 3; ++k) {
                if (!CmapHasCodepoint(data, len, sub_abs, kLatinProbe[k])) {
                    ok = false;
                    break;
                }
            }
            if (ok) res.has_latin = true;
        }
        if (!res.has_arabic) {
            bool ok = true;
            for (int k = 0; k < 4; ++k) {
                if (!CmapHasCodepoint(data, len, sub_abs, kArabicProbe[k])) {
                    ok = false;
                    break;
                }
            }
            if (ok) res.has_arabic = true;
        }
        if (res.has_latin && res.has_arabic) break;
    }

    if (!res.has_arabic) {
        static const uint32_t kCjkProbe[6] = { 0x4E00u, 0x4E2Du, 0x65E5u, 0x672Cu, 0x3042u, 0xAC00u };
        static const uint32_t kPuaProbe[7] = { 0xE000u, 0xE001u, 0xE100u, 0xE800u, 0xF000u, 0xF100u, 0xF200u };
        uint32_t cjk_hits = 0;
        uint32_t pua_hits = 0;
        for (int p = 0; p < 6; ++p) {
            for (uint16_t i = 0; i < num_sub; ++i) {
                uint32_t hdr = cmap_off + 4u + (uint32_t)i * 8u;
                uint16_t plat = ReadU16BE(data + hdr);
                uint16_t enc = ReadU16BE(data + hdr + 2);
                uint32_t rel = ReadU32BE(data + hdr + 4);
                if (rel > len - cmap_off) continue;
                uint32_t sub_abs = cmap_off + rel;
                if (sub_abs + 4 > len) continue;
                bool supported =
                    (plat == 3 && (enc == 10 || enc == 1)) ||
                    (plat == 0 && (enc == 4 || enc == 6 || enc == 3 || enc == 2 || enc == 1 || enc == 0));
                if (!supported) continue;
                if (CmapHasCodepoint(data, len, sub_abs, kCjkProbe[p])) {
                    ++cjk_hits;
                    break;
                }
            }
        }
        for (int p = 0; p < 7; ++p) {
            for (uint16_t i = 0; i < num_sub; ++i) {
                uint32_t hdr = cmap_off + 4u + (uint32_t)i * 8u;
                uint16_t plat = ReadU16BE(data + hdr);
                uint16_t enc = ReadU16BE(data + hdr + 2);
                uint32_t rel = ReadU32BE(data + hdr + 4);
                if (rel > len - cmap_off) continue;
                uint32_t sub_abs = cmap_off + rel;
                if (sub_abs + 4 > len) continue;
                bool supported =
                    (plat == 3 && (enc == 10 || enc == 1)) ||
                    (plat == 0 && (enc == 4 || enc == 6 || enc == 3 || enc == 2 || enc == 1 || enc == 0));
                if (!supported) continue;
                if (CmapHasCodepoint(data, len, sub_abs, kPuaProbe[p])) {
                    ++pua_hits;
                    break;
                }
            }
        }
        if ((!res.has_latin && pua_hits >= 1) || pua_hits >= 4 || cjk_hits >= 3) {
            res.is_icon_or_cjk = true;
        }
    }

    if (res.units_per_em != 0 && hhea_len >= 36 && hmtx_len >= 4 &&
        hhea_off <= len && hhea_len <= len - hhea_off &&
        hmtx_off <= len && hmtx_len <= len - hmtx_off) {
        uint16_t num_hmetrics = ReadU16BE(data + hhea_off + 34);
        if (num_hmetrics > 0 && (uint32_t)num_hmetrics * 4u <= hmtx_len) {
            static const char kLowerProbe[13] = "etaoinshrdlu";
            static const char kUpperProbe[13] = "ETAOINSHRDLU";
            auto probe_adv = [&](const char* chars, uint32_t* out_hits, uint32_t* out_mean_milli) {
                uint64_t sum_milli = 0;
                uint32_t hits = 0;
                for (int c = 0; c < 12; ++c) {
                    uint32_t cp = (uint32_t)(uint8_t)chars[c];
                    for (uint16_t i = 0; i < num_sub; ++i) {
                        uint32_t hdr = cmap_off + 4u + (uint32_t)i * 8u;
                        uint16_t plat = ReadU16BE(data + hdr);
                        uint16_t enc = ReadU16BE(data + hdr + 2);
                        uint32_t rel = ReadU32BE(data + hdr + 4);
                        if (rel > len - cmap_off) continue;
                        uint32_t sub_abs = cmap_off + rel;
                        if (sub_abs + 4 > len) continue;
                        bool supported =
                            (plat == 3 && (enc == 10 || enc == 1)) ||
                            (plat == 0 && (enc == 4 || enc == 6 || enc == 3 || enc == 2 || enc == 1 || enc == 0));
                        if (!supported) continue;
                        uint32_t gid = CmapGetGlyphId(data, len, sub_abs, cp);
                        if (gid != 0) {
                            uint32_t idx = (gid < num_hmetrics) ? gid : (uint32_t)(num_hmetrics - 1);
                            uint16_t adv = ReadU16BE(data + hmtx_off + idx * 4u);
                            if (adv > 0 && adv <= 3u * (uint32_t)res.units_per_em) {
                                sum_milli += ((uint64_t)adv * 1000u) / res.units_per_em;
                                ++hits;
                            }
                            break;
                        }
                    }
                }
                *out_hits = hits;
                *out_mean_milli = (hits > 0) ? (uint32_t)(sum_milli / hits) : 0u;
            };

            uint32_t hits = 0, mean_milli = 0;
            probe_adv(kLowerProbe, &hits, &mean_milli);
            if (hits < 6) {
                uint32_t uhits = 0, umean = 0;
                probe_adv(kUpperProbe, &uhits, &umean);
                if (uhits > hits) {
                    hits = uhits;
                    mean_milli = umean;
                }
            }
            if (hits >= 4 && mean_milli >= 150u && mean_milli <= 1500u) {
                res.latin_adv_milli = mean_milli;
            }
        }
    }

    if (res.has_arabic && hhea_len >= 36 && hmtx_len >= 4 &&
        hhea_off <= len && hhea_len <= len - hhea_off &&
        hmtx_off <= len && hmtx_len <= len - hmtx_off) {
        bool has_fathatan = false;
        bool has_shadda = false;
        for (uint16_t i = 0; i < num_sub; ++i) {
            uint32_t hdr = cmap_off + 4u + (uint32_t)i * 8u;
            uint16_t plat = ReadU16BE(data + hdr);
            uint16_t enc = ReadU16BE(data + hdr + 2);
            uint32_t rel = ReadU32BE(data + hdr + 4);
            if (rel > len - cmap_off) continue;
            uint32_t sub_abs = cmap_off + rel;
            if (sub_abs + 4 > len) continue;
            bool supported =
                (plat == 3 && (enc == 10 || enc == 1)) ||
                (plat == 0 && (enc == 4 || enc == 6 || enc == 3 || enc == 2 || enc == 1 || enc == 0));
            if (!supported) continue;
            if (!has_fathatan && CmapHasCodepoint(data, len, sub_abs, 0x064Bu)) has_fathatan = true;
            if (!has_shadda && CmapHasCodepoint(data, len, sub_abs, 0x0651u)) has_shadda = true;
            if (has_fathatan && has_shadda) break;
        }
        if (!has_fathatan || !has_shadda) {
            res.has_arabic = false;
        } else {
            uint16_t num_hmetrics = ReadU16BE(data + hhea_off + 34);
            if (num_hmetrics > 0 && (uint32_t)num_hmetrics * 4u <= hmtx_len) {
                uint16_t adv_alef = 0;
                uint16_t adv_seen = 0;
                for (uint16_t i = 0; i < num_sub; ++i) {
                    uint32_t hdr = cmap_off + 4u + (uint32_t)i * 8u;
                    uint16_t plat = ReadU16BE(data + hdr);
                    uint16_t enc = ReadU16BE(data + hdr + 2);
                    uint32_t rel = ReadU32BE(data + hdr + 4);
                    if (rel > len - cmap_off) continue;
                    uint32_t sub_abs = cmap_off + rel;
                    if (sub_abs + 4 > len) continue;
                    bool supported =
                        (plat == 3 && (enc == 10 || enc == 1)) ||
                        (plat == 0 && (enc == 4 || enc == 6 || enc == 3 || enc == 2 || enc == 1 || enc == 0));
                    if (!supported) continue;
                    if (adv_alef == 0) {
                        uint32_t gid = CmapGetGlyphId(data, len, sub_abs, 0x0627u);
                        if (gid != 0) {
                            uint32_t idx = (gid < num_hmetrics) ? gid : (uint32_t)(num_hmetrics - 1);
                            adv_alef = ReadU16BE(data + hmtx_off + idx * 4u);
                        }
                    }
                    if (adv_seen == 0) {
                        uint32_t gid = CmapGetGlyphId(data, len, sub_abs, 0x0633u);
                        if (gid != 0) {
                            uint32_t idx = (gid < num_hmetrics) ? gid : (uint32_t)(num_hmetrics - 1);
                            adv_seen = ReadU16BE(data + hmtx_off + idx * 4u);
                        }
                    }
                    if (adv_alef != 0 && adv_seen != 0) break;
                }
                if (adv_alef > 0 && adv_seen > 0) {
                    uint32_t diff = (adv_seen > adv_alef) ? (adv_seen - adv_alef) : (adv_alef - adv_seen);
                    uint32_t max_adv = (adv_seen > adv_alef) ? adv_seen : adv_alef;
                    if (diff * 10u <= max_adv) {
                        res.has_arabic = false;
                    }
                }
            }
        }
    }

    return res;
}

static TtfInspectResult g_font_regular_meta = { false, false, false, false, 400, 0, 0, 0 };
static TtfInspectResult g_font_bold_meta = { false, false, false, false, 700, 0, 0, 0 };
static TtfInspectResult g_font_light_meta = { false, false, false, false, 300, 0, 0, 0 };

struct CalibratedFontEntry {
    const uint8_t* base_ptr;
    uint16_t target_upm;
    FontBuffer buf;
};

static const uint32_t kCalCacheCap = 64u;
static SRWLOCK g_cal_lock = SRWLOCK_INIT;
static CalibratedFontEntry g_cal_cache[kCalCacheCap] = {};
static uint32_t g_cal_cache_count = 0;

static const FontBuffer* SelectArabicFontForWeight(
    uint16_t weight,
    const char** out_tag,
    const TtfInspectResult** out_meta)
{
    if (weight >= 600 && g_font_bold.data && g_font_bold.size >= 64) {
        *out_tag = "Bold";
        if (out_meta) *out_meta = &g_font_bold_meta;
        return &g_font_bold;
    }
    if (weight <= 350 && g_font_light.data && g_font_light.size >= 64) {
        *out_tag = "Light";
        if (out_meta) *out_meta = &g_font_light_meta;
        return &g_font_light;
    }
    *out_tag = "Regular";
    if (out_meta) *out_meta = &g_font_regular_meta;
    return &g_font_regular;
}

static uint32_t CalcSfntChecksum(const uint8_t* buf, uint32_t len) {
    uint32_t total = 0;
    uint32_t full_words = len / 4u;
    for (uint32_t i = 0; i < full_words; ++i) {
        total += ReadU32BE(buf + i * 4u);
    }
    uint32_t rem = len & 3u;
    if (rem != 0) {
        uint8_t tail[4] = { 0, 0, 0, 0 };
        for (uint32_t j = 0; j < rem; ++j) {
            tail[j] = buf[full_words * 4u + j];
        }
        total += ReadU32BE(tail);
    }
    return total;
}

static uint8_t* PatchSfntUnitsPerEm(const uint8_t* src, uint32_t len, uint16_t new_upm) {
    if (!src || len < 16 || new_upm < 16 || new_upm > 16384) return nullptr;
    uint32_t magic = ReadU32BE(src);
    if (magic == 0x4F54544Fu /*OTTO*/) {
        // OpenType CFF relies on CFF FontMatrix; modifying head.unitsPerEm alone breaks scaling
        return nullptr;
    }
    uint16_t num_tables = ReadU16BE(src + 4);
    if (12u + (uint32_t)num_tables * 16u > len) return nullptr;

    uint32_t head_rec = 0;
    uint32_t head_off = 0;
    uint32_t head_len = 0;
    bool found_head = false;
    for (uint16_t i = 0; i < num_tables; ++i) {
        uint32_t rec = 12u + (uint32_t)i * 16u;
        if (ReadU32BE(src + rec) == 0x68656164u /*head*/) {
            head_rec = rec;
            head_off = ReadU32BE(src + rec + 8);
            head_len = ReadU32BE(src + rec + 12);
            found_head = true;
            break;
        }
    }
    if (!found_head || head_len < 54 || head_off > len || head_len > len - head_off) {
        return nullptr;
    }

    uint8_t* copy = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, len);
    if (!copy) return nullptr;
    CopyMem(copy, src, len);

    WriteU16BE(copy + head_off + 18, new_upm);
    WriteU32BE(copy + head_off + 8, 0u);
    uint32_t head_csum = CalcSfntChecksum(copy + head_off, head_len);
    WriteU32BE(copy + head_rec + 4, head_csum);
    uint32_t whole_csum = CalcSfntChecksum(copy, len);
    WriteU32BE(copy + head_off + 8, 0xB1B0AFBAu - whole_csum);
    return copy;
}

static FontBuffer GetCalibratedArabicFont(
    const FontBuffer* base,
    const TtfInspectResult* base_meta,
    const TtfInspectResult& orig_meta,
    uint16_t* out_upm)
{
    if (!base || !base->data || base->size < 64) {
        if (out_upm) *out_upm = 0;
        return { nullptr, 0 };
    }
    uint16_t base_upm = (base_meta && base_meta->units_per_em != 0) ? base_meta->units_per_em : 1000u;
    if (out_upm) *out_upm = base_upm;

    if (!base_meta || base_meta->units_per_em == 0 || base_meta->line_height_milli == 0) {
        return *base;
    }

    uint32_t scale_milli = 1000u;
    if (orig_meta.line_height_milli > 0) {
        uint32_t r_v = (uint32_t)(((uint64_t)base_meta->line_height_milli * 1000u) / orig_meta.line_height_milli);
        if (r_v > scale_milli) scale_milli = r_v;
    }
    if (orig_meta.latin_adv_milli > 150u && base_meta->latin_adv_milli > 150u) {
        uint32_t r_h = (uint32_t)(((uint64_t)base_meta->latin_adv_milli * 1000u) / orig_meta.latin_adv_milli);
        if (r_h > scale_milli) scale_milli = r_h;
    }
    if (scale_milli > 1450u) scale_milli = 1450u;
    if (scale_milli < 1030u) {
        return *base;
    }

    // Quantize to 25-milli buckets (<= 17 buckets per weight) so cache stays bounded without leaks
    uint32_t bucket_milli = ((scale_milli + 12u) / 25u) * 25u;
    if (bucket_milli < 1050u) bucket_milli = 1050u;
    if (bucket_milli > 1450u) bucket_milli = 1450u;

    uint32_t raw_upm = (uint32_t)(((uint64_t)base_meta->units_per_em * (uint64_t)bucket_milli + 500u) / 1000u);
    if (raw_upm > 16384u) raw_upm = 16384u;
    uint16_t target_upm = (uint16_t)raw_upm;
    if (target_upm <= base_meta->units_per_em) {
        return *base;
    }

    AcquireSRWLockExclusive(&g_cal_lock);
    const CalibratedFontEntry* closest = nullptr;
    uint32_t best_diff = 0xFFFFFFFFu;
    for (uint32_t i = 0; i < g_cal_cache_count; ++i) {
        if (g_cal_cache[i].base_ptr == base->data) {
            if (g_cal_cache[i].target_upm == target_upm) {
                FontBuffer hit = g_cal_cache[i].buf;
                ReleaseSRWLockExclusive(&g_cal_lock);
                if (out_upm) *out_upm = target_upm;
                return hit;
            }
            uint32_t d = (g_cal_cache[i].target_upm > target_upm)
                             ? (g_cal_cache[i].target_upm - target_upm)
                             : (target_upm - g_cal_cache[i].target_upm);
            if (d < best_diff) {
                best_diff = d;
                closest = &g_cal_cache[i];
            }
        }
    }

    if (g_cal_cache_count >= kCalCacheCap) {
        if (closest != nullptr) {
            FontBuffer hit = closest->buf;
            uint16_t hit_upm = closest->target_upm;
            ReleaseSRWLockExclusive(&g_cal_lock);
            if (out_upm) *out_upm = hit_upm;
            return hit;
        }
        ReleaseSRWLockExclusive(&g_cal_lock);
        return *base;
    }

    FontBuffer result = *base;
    uint8_t* patched = PatchSfntUnitsPerEm(base->data, base->size, target_upm);
    if (patched) {
        result.data = patched;
        result.size = base->size;
        if (out_upm) *out_upm = target_upm;
        g_cal_cache[g_cal_cache_count].base_ptr = base->data;
        g_cal_cache[g_cal_cache_count].target_upm = target_upm;
        g_cal_cache[g_cal_cache_count].buf = result;
        ++g_cal_cache_count;
    }
    ReleaseSRWLockExclusive(&g_cal_lock);
    return result;
}

// ---------------------------------------------------------------------------
// FreeType Win64 ABI Structs & Detour
// ---------------------------------------------------------------------------

#pragma pack(push, 8)
struct FT_StreamRec_Win64 {
    const uint8_t* base;
    uint32_t size;
    uint32_t pos;
    uint64_t descriptor;
    uint64_t pathname;
    uint32_t (*read)(FT_StreamRec_Win64* stream, uint32_t offset, uint8_t* buffer, uint32_t count);
    void (*close)(FT_StreamRec_Win64* stream);
};

struct FT_Open_Args_Win64 {
    uint32_t flags;
    uint32_t _pad0;
    const uint8_t* memory_base;
    int32_t memory_size;
    int32_t _pad1;
    const char* pathname;
    FT_StreamRec_Win64* stream;
    void* driver;
    int32_t num_params;
    int32_t _pad2;
    void* params;
};
#pragma pack(pop)

static_assert(sizeof(FT_StreamRec_Win64) == 0x30, "FT_StreamRec_Win64 must be 0x30 bytes");
static_assert(offsetof(FT_StreamRec_Win64, read) == 0x20, "stream.read offset mismatch");
static_assert(offsetof(FT_StreamRec_Win64, close) == 0x28, "stream.close offset mismatch");
static_assert(sizeof(FT_Open_Args_Win64) == 0x40, "FT_Open_Args_Win64 must be 0x40 bytes");
static_assert(offsetof(FT_Open_Args_Win64, memory_base) == 0x08, "memory_base offset mismatch");
static_assert(offsetof(FT_Open_Args_Win64, memory_size) == 0x10, "memory_size offset mismatch");
static_assert(offsetof(FT_Open_Args_Win64, stream) == 0x20, "stream offset mismatch");
static_assert(offsetof(FT_Open_Args_Win64, driver) == 0x28, "driver offset mismatch");
static_assert(offsetof(FT_Open_Args_Win64, num_params) == 0x30, "num_params offset mismatch");
static_assert(offsetof(FT_Open_Args_Win64, params) == 0x38, "params offset mismatch");

typedef int(__cdecl* FtOpenFaceFn)(
    void* library,
    const FT_Open_Args_Win64* args,
    int32_t face_index,
    void** aface,
    uint64_t arg5);

static FtOpenFaceFn g_orig_ft_open_face = nullptr;
static const uint32_t FT_OPEN_MEMORY = 0x01u;
static const uint32_t FT_OPEN_STREAM = 0x02u;
static const uint32_t FT_OPEN_PATHNAME = 0x04u;
static const uint32_t FT_OPEN_DRIVER = 0x08u;
static const uint32_t FT_OPEN_PARAMS = 0x10u;
static const uint32_t FT_OPEN_VALID_MASK = 0x1Fu;

static void LogFontSwap(
    const char* mode,
    uint32_t orig_size,
    uint16_t weight,
    const char* chosen_tag,
    uint32_t new_size,
    uint16_t upm)
{
    char buf[256];
    char* p = buf;
    char* end = buf + sizeof(buf) - 1;
    p = AppendStr(p, end, "[swap] mode=");
    p = AppendStr(p, end, mode);
    p = AppendStr(p, end, " orig_size=");
    p = AppendUInt(p, end, orig_size);
    p = AppendStr(p, end, " weight=");
    p = AppendUInt(p, end, weight);
    p = AppendStr(p, end, " -> ");
    p = AppendStr(p, end, chosen_tag);
    p = AppendStr(p, end, " upm=");
    p = AppendUInt(p, end, upm);
    p = AppendStr(p, end, " (");
    p = AppendUInt(p, end, new_size);
    p = AppendStr(p, end, " bytes)");
    *p = '\0';
    WriteLogLine(buf);
}

struct OpenArgsInspectOutcome {
    bool should_swap;
    bool is_stream;
    bool is_stream_io;
    bool seh_fault;
    uint32_t orig_size;
    uint32_t orig_pos;
    FT_StreamRec_Win64* stream_ptr;
    const char* mode_tag;
    FT_Open_Args_Win64 args_copy;
    TtfInspectResult info;
};

__declspec(noinline)
static bool SafeInspectOpenArgs(
    const FT_Open_Args_Win64* args,
    OpenArgsInspectOutcome* out)
{
    ZeroMem(out, sizeof(*out));
    if ((uintptr_t)args < 0x10000ULL) {
        return false;
    }

    __try {
        FT_Open_Args_Win64 local_args = *args;
        if ((local_args.flags & ~FT_OPEN_VALID_MASK) != 0) {
            return false;
        }
        out->args_copy = local_args;

        if ((local_args.flags & FT_OPEN_MEMORY) &&
            local_args.memory_base != nullptr &&
            local_args.memory_size >= 64 &&
            local_args.memory_size <= (int32_t)(64u * 1024u * 1024u)) {
            uint32_t msz = (uint32_t)local_args.memory_size;
            TtfInspectResult info = InspectTtfBytes(local_args.memory_base, msz);
            if (info.valid_sfnt && info.has_latin && !info.has_arabic && !info.is_icon_or_cjk) {
                out->should_swap = true;
                out->orig_size = msz;
                out->mode_tag = "memory";
                out->info = info;
                return true;
            }
            return false;
        }

        if ((local_args.flags & FT_OPEN_STREAM) && (uintptr_t)local_args.stream >= 0x10000ULL) {
            FT_StreamRec_Win64* st = local_args.stream;
            if (st->base != nullptr && st->size >= 64 && st->size <= 64u * 1024u * 1024u) {
                TtfInspectResult info = InspectTtfBytes(st->base, st->size);
                if (info.valid_sfnt && info.has_latin && !info.has_arabic && !info.is_icon_or_cjk) {
                    out->should_swap = true;
                    out->is_stream = true;
                    out->stream_ptr = st;
                    out->orig_size = st->size;
                    out->mode_tag = "stream-mem";
                    out->info = info;
                    return true;
                }
                return false;
            }
            if (st->read != nullptr && st->size >= 64 && st->size <= 32u * 1024u * 1024u) {
                uint32_t orig_pos = st->pos;
                uint8_t* tmp = (uint8_t*)HeapAlloc(GetProcessHeap(), 0, st->size);
                if (tmp) {
                    uint32_t got = st->read(st, 0, tmp, st->size);
                    TtfInspectResult info = { false, false, false, false, 400, 0, 0, 0 };
                    if (got == st->size) {
                        info = InspectTtfBytes(tmp, st->size);
                    }
                    HeapFree(GetProcessHeap(), 0, tmp);

                    if (info.valid_sfnt && info.has_latin && !info.has_arabic && !info.is_icon_or_cjk) {
                        out->should_swap = true;
                        out->is_stream = true;
                        out->is_stream_io = true;
                        out->orig_pos = orig_pos;
                        out->stream_ptr = st;
                        out->orig_size = st->size;
                        out->mode_tag = "stream-io";
                        out->info = info;
                        return true;
                    }

                    // Restore original stream offset before letting FreeType read it
                    uint8_t dummy = 0;
                    st->read(st, orig_pos, &dummy, 0);
                    st->pos = orig_pos;
                }
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        out->seh_fault = true;
        out->should_swap = false;
        return false;
    }

    return false;
}

__declspec(noinline)
static void SafeRestoreStreamPos(FT_StreamRec_Win64* st, uint32_t orig_pos) {
    if ((uintptr_t)st < 0x10000ULL) return;
    __try {
        if (st->read != nullptr) {
            uint8_t dummy = 0;
            st->read(st, orig_pos, &dummy, 0);
        }
        st->pos = orig_pos;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

__declspec(noinline)
static void SafeCloseStream(FT_StreamRec_Win64* st) {
    if ((uintptr_t)st < 0x10000ULL) return;
    __try {
        if (st->close != nullptr) {
            void (*close_fn)(FT_StreamRec_Win64*) = st->close;
            st->close = nullptr;
            close_fn(st);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

static int __cdecl Detour_FT_Open_Face_Internal(
    void* library,
    const FT_Open_Args_Win64* args,
    int32_t face_index,
    void** aface,
    uint64_t arg5)
{
    if (!g_orig_ft_open_face) {
        return 6; // FT_Err_Invalid_Argument
    }

    if (args && g_font_regular.data && g_font_regular.size >= 64) {
        OpenArgsInspectOutcome insp;
        bool do_swap = SafeInspectOpenArgs(args, &insp);
        if (insp.seh_fault) {
            WriteLogLine("[warn] SEH caught while inspecting FT_Open_Args; passing through.");
        } else if (do_swap && insp.should_swap) {
            const char* tag = "Regular";
            const TtfInspectResult* base_meta = &g_font_regular_meta;
            const FontBuffer* chosen_base = SelectArabicFontForWeight(insp.info.weight, &tag, &base_meta);
            uint16_t cal_upm = 0;
            FontBuffer cal = GetCalibratedArabicFont(chosen_base, base_meta, insp.info, &cal_upm);
            if (cal.data && cal.size >= 64) {
                FT_Open_Args_Win64 patched = {};
                // Clear FT_OPEN_STREAM/PATHNAME/DRIVER so FreeType auto-selects TrueType driver; preserve params only
                patched.flags = FT_OPEN_MEMORY | (insp.args_copy.flags & FT_OPEN_PARAMS);
                patched.memory_base = cal.data;
                patched.memory_size = (int32_t)cal.size;
                patched.driver = nullptr;
                if (insp.args_copy.flags & FT_OPEN_PARAMS) {
                    patched.num_params = insp.args_copy.num_params;
                    patched.params = insp.args_copy.params;
                }

                // Normalize Variable Font / TTC face_index (>0) to single-face 0; preserve negative queries as -1
                int32_t swapped_face_index = (face_index < 0) ? -1 : 0;

                int rc = g_orig_ft_open_face(library, &patched, swapped_face_index, aface, arg5);
                if (rc == 0) {
                    if (insp.is_stream && insp.stream_ptr != nullptr) {
                        SafeCloseStream(insp.stream_ptr);
                    }
                    LogFontSwap(insp.mode_tag, insp.orig_size, insp.info.weight, tag, cal.size, cal_upm);
                    return rc;
                }

                if (insp.is_stream_io && insp.stream_ptr != nullptr) {
                    SafeRestoreStreamPos(insp.stream_ptr, insp.orig_pos);
                }
            }
        }
    }

    return g_orig_ft_open_face(library, args, face_index, aface, arg5);
}

// ---------------------------------------------------------------------------
// PE Runtime Scanner & Near-Relay E8/E9 Patcher
// ---------------------------------------------------------------------------

struct RuntimeFuncEntry {
    uint32_t begin;
    uint32_t end;
    uint32_t unwind;
};

static const RuntimeFuncEntry* FindPdataFuncIndex(
    const RuntimeFuncEntry* funcs,
    uint32_t count,
    uint32_t rva,
    uint32_t* out_idx)
{
    int32_t lo = 0;
    int32_t hi = (int32_t)count - 1;
    while (lo <= hi) {
        int32_t mid = (lo + hi) / 2;
        if (rva < funcs[mid].begin) hi = mid - 1;
        else if (rva >= funcs[mid].end) lo = mid + 1;
        else {
            if (out_idx) *out_idx = (uint32_t)mid;
            return &funcs[mid];
        }
    }
    return nullptr;
}

static uint32_t EffectivePdataSpan(
    const RuntimeFuncEntry* funcs,
    uint32_t count,
    uint32_t idx,
    uint32_t size_of_image)
{
    if (idx >= count) return 0;
    uint32_t begin = funcs[idx].begin;
    uint32_t end = funcs[idx].end;
    if (begin == 0 || end <= begin || end > size_of_image) return 0;
    uint32_t steps = 0;
    while (steps < 8 && idx + 1 < count && funcs[idx + 1].begin == end &&
           funcs[idx + 1].end > end && funcs[idx + 1].end <= size_of_image &&
           (funcs[idx + 1].end - begin) <= 16000u) {
        ++idx;
        end = funcs[idx].end;
        ++steps;
    }
    return end - begin;
}

static bool BytesContain(const uint8_t* hay, uint32_t hay_len, const uint8_t* pat, uint32_t pat_len) {
    if (hay_len < pat_len) return false;
    for (uint32_t i = 0; i <= hay_len - pat_len; ++i) {
        bool match = true;
        for (uint32_t j = 0; j < pat_len; ++j) {
            if (hay[i + j] != pat[j]) {
                match = false;
                break;
            }
        }
        if (match) return true;
    }
    return false;
}

static bool HasRdxNullCheck(const uint8_t* code, uint32_t sz) {
    static const uint8_t kTestRdx[3] = { 0x48, 0x85, 0xD2 };
    static const uint8_t kCmpRdx0[4] = { 0x48, 0x83, 0xFA, 0x00 };
    if (BytesContain(code, sz, kTestRdx, 3) || BytesContain(code, sz, kCmpRdx0, 4)) {
        return true;
    }
    // Clang / MSVC register-moved rdx: 48/49 89 D0..D7 or 8B D0..D7 followed by test/cmp r64, r64/0
    for (uint32_t i = 0; i + 3 <= sz; ++i) {
        if ((code[i] == 0x48 || code[i] == 0x49) && code[i + 1] == 0x89 &&
            code[i + 2] >= 0xD0 && code[i + 2] <= 0xD7) {
            uint8_t reg = code[i + 2] & 0x07;
            bool hi = (code[i] == 0x49);
            uint8_t rex_test = hi ? 0x4D : 0x48;
            uint8_t rex_cmp = hi ? 0x49 : 0x48;
            uint8_t modrm_test = (uint8_t)(0xC0u | (reg << 3) | reg);
            uint8_t modrm_cmp = (uint8_t)(0xF8u | reg);
            for (uint32_t j = i + 3; j + 4 <= sz && j <= i + 24; ++j) {
                if (code[j] == rex_test && code[j + 1] == 0x85 && code[j + 2] == modrm_test) return true;
                if (code[j] == rex_cmp && code[j + 1] == 0x83 && code[j + 2] == modrm_cmp && code[j + 3] == 0x00) return true;
            }
        }
    }
    return false;
}

static bool HasFtInvalidArg6(const uint8_t* code, uint32_t sz) {
    // lea r32, [reg + 6] (8D 40..47 06), mov r32, 6 (B8..BF 06 00 00 00), push 6; pop rax (6A 06 58)
    for (uint32_t i = 0; i + 3 <= sz; ++i) {
        if (code[i] == 0x8D && code[i + 1] >= 0x40 && code[i + 1] <= 0x47 && code[i + 2] == 0x06) {
            return true;
        }
        if (code[i] == 0x6A && code[i + 1] == 0x06 && code[i + 2] == 0x58) {
            return true;
        }
        if (i + 5 <= sz && code[i] >= 0xB8 && code[i] <= 0xBF &&
            code[i + 1] == 0x06 && code[i + 2] == 0x00 && code[i + 3] == 0x00 && code[i + 4] == 0x00) {
            return true;
        }
    }
    return false;
}

static bool HasFtOpenMemory1(const uint8_t* code, uint32_t sz) {
    static const uint8_t kStoreOne[4] = { 0x01, 0x00, 0x00, 0x00 };
    if (BytesContain(code, sz, kStoreOne, 4)) return true;
    for (uint32_t i = 0; i + 4 <= sz; ++i) {
        if (code[i] == 0xC6) {
            // C6 04 24 01 (mov byte ptr [rsp], 1)
            if (code[i + 1] == 0x04 && code[i + 2] == 0x24 && code[i + 3] == 0x01) return true;
            // C6 45 disp8 01 (mov byte ptr [rbp+disp8], 1)
            if (code[i + 1] == 0x45 && code[i + 3] == 0x01) return true;
            // C6 44 24 disp8 01 (mov byte ptr [rsp+disp8], 1)
            if (i + 5 <= sz && code[i + 1] == 0x44 && code[i + 2] == 0x24 && code[i + 4] == 0x01) return true;
        }
    }
    return false;
}

static uint32_t ResolvePdataTargetSpan(
    const uint8_t* exe_base,
    uint32_t size_of_image,
    const RuntimeFuncEntry* funcs,
    uint32_t func_count,
    uint32_t target_rva,
    uint32_t* out_direct_site,
    bool* out_is_two_hop)
{
    uint32_t tf_idx = 0;
    const RuntimeFuncEntry* tf = FindPdataFuncIndex(funcs, func_count, target_rva, &tf_idx);
    if (!tf || tf->begin != target_rva) return 0;
    uint32_t tspan = EffectivePdataSpan(funcs, func_count, tf_idx, size_of_image);
    if (tspan >= 400u && tspan <= 12000u) {
        if (out_is_two_hop) *out_is_two_hop = false;
        return tspan;
    }
    // 2-hop resolution: thin FT_Open_Face wrapper (12..64B) -> ft_open_face_internal (400..12000B)
    uint32_t direct_sz = tf->end - tf->begin;
    if (direct_sz >= 12u && direct_sz <= 64u && tf->end <= size_of_image) {
        const uint8_t* tcode = exe_base + tf->begin;
        uint32_t inner_hits = 0;
        uint32_t inner_target = 0;
        uint32_t inner_site = 0;
        uint32_t inner_span = 0;
        for (uint32_t k = 0; k + 5 <= direct_sz; ++k) {
            if (tcode[k] == 0xE8 || tcode[k] == 0xE9) {
                int32_t disp = *(const int32_t*)(tcode + k + 1);
                int64_t t64 = (int64_t)(tf->begin + k + 5) + (int64_t)disp;
                if (t64 <= 0 || t64 >= (int64_t)size_of_image) continue;
                uint32_t itf_idx = 0;
                const RuntimeFuncEntry* itf = FindPdataFuncIndex(funcs, func_count, (uint32_t)t64, &itf_idx);
                if (itf && itf->begin == (uint32_t)t64) {
                    uint32_t ispan = EffectivePdataSpan(funcs, func_count, itf_idx, size_of_image);
                    if (ispan >= 400u && ispan <= 12000u) {
                        ++inner_hits;
                        inner_target = itf->begin;
                        inner_site = tf->begin + k;
                        inner_span = ispan;
                    }
                }
            }
        }
        if (inner_hits == 1) {
            if (out_direct_site) *out_direct_site = inner_site;
            if (out_is_two_hop) *out_is_two_hop = true;
            (void)inner_target;
            return inner_span;
        }
    }
    return 0;
}

static bool MatchFtNewMemoryFaceCandidate(
    const uint8_t* exe_base,
    uint32_t size_of_image,
    const RuntimeFuncEntry* funcs,
    uint32_t func_count,
    uint32_t b,
    uint32_t e,
    uint32_t* out_site,
    uint32_t* out_target)
{
    uint32_t sz = e - b;
    if (sz < 32u || sz > 240u) return false;
    const uint8_t* code = exe_base + b;
    if (!HasRdxNullCheck(code, sz)) return false;
    if (!HasFtInvalidArg6(code, sz)) return false;
    if (!HasFtOpenMemory1(code, sz)) return false;

    uint32_t cand_calls = 0;
    uint32_t cand_target = 0;
    uint32_t cand_site = 0;
    for (uint32_t k = 0; k + 5 <= sz; ++k) {
        if (code[k] == 0xE8 || code[k] == 0xE9) {
            int32_t disp = *(const int32_t*)(code + k + 1);
            int64_t t64 = (int64_t)(b + k + 5) + (int64_t)disp;
            if (t64 <= 0 || t64 >= (int64_t)size_of_image) continue;
            uint32_t two_hop_site = 0;
            bool is_two_hop = false;
            uint32_t tspan = ResolvePdataTargetSpan(
                exe_base, size_of_image, funcs, func_count, (uint32_t)t64, &two_hop_site, &is_two_hop);
            if (tspan != 0) {
                ++cand_calls;
                if (is_two_hop) {
                    const uint8_t* tcode = exe_base + two_hop_site;
                    int32_t idisp = *(const int32_t*)(tcode + 1);
                    cand_target = (uint32_t)((int64_t)(two_hop_site + 5) + (int64_t)idisp);
                    cand_site = two_hop_site;
                } else {
                    cand_target = (uint32_t)t64;
                    cand_site = b + k;
                }
            }
        }
    }
    if (cand_calls == 1) {
        *out_site = cand_site;
        *out_target = cand_target;
        return true;
    }
    return false;
}

static void CollectThinWrapperSites(
    const uint8_t* exe_base,
    uint32_t size_of_image,
    const RuntimeFuncEntry* funcs,
    uint32_t func_count,
    uint32_t unique_target,
    uint32_t* sites,
    uint32_t* site_count)
{
    for (uint32_t i = 0; i < func_count; ++i) {
        uint32_t b = funcs[i].begin;
        uint32_t e = funcs[i].end;
        if (b == 0 || e <= b || e > size_of_image) continue;
        uint32_t sz = e - b;
        if (sz < 12u || sz > 64u) continue;
        const uint8_t* code = exe_base + b;
        for (uint32_t k = 0; k + 5 <= sz; ++k) {
            if (code[k] == 0xE8 || code[k] == 0xE9) {
                int32_t disp = *(const int32_t*)(code + k + 1);
                int64_t t64 = (int64_t)(b + k + 5) + (int64_t)disp;
                if ((uint64_t)t64 == (uint64_t)unique_target) {
                    uint32_t s = b + k;
                    bool dup = false;
                    for (uint32_t x = 0; x < *site_count; ++x) {
                        if (sites[x] == s) { dup = true; break; }
                    }
                    if (!dup && *site_count < 32u) {
                        sites[(*site_count)++] = s;
                    }
                }
            }
        }
    }
}

static bool ScanFreeTypeHooksInMemory(
    const uint8_t* exe_base,
    uint32_t size_of_image,
    const IMAGE_NT_HEADERS64* nt,
    uint32_t* out_target_rva,
    uint32_t* out_sites,
    uint32_t* out_site_count)
{
    *out_target_rva = 0;
    *out_site_count = 0;

    const IMAGE_DATA_DIRECTORY& exc_dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_EXCEPTION];
    if (exc_dir.VirtualAddress == 0 || exc_dir.Size < sizeof(RuntimeFuncEntry) ||
        exc_dir.VirtualAddress + exc_dir.Size > size_of_image) {
        return false;
    }

    const RuntimeFuncEntry* funcs = (const RuntimeFuncEntry*)(exe_base + exc_dir.VirtualAddress);
    uint32_t func_count = exc_dir.Size / sizeof(RuntimeFuncEntry);

    struct MatchPair { uint32_t site; uint32_t target; };
    MatchPair matches[64];
    uint32_t match_count = 0;
    uint32_t distinct_targets[16];
    uint32_t distinct_count = 0;

    for (uint32_t i = 0; i < func_count; ++i) {
        uint32_t b = funcs[i].begin;
        uint32_t e = funcs[i].end;
        if (b == 0 || e <= b || e > size_of_image) continue;
        uint32_t c_site = 0, c_target = 0;
        if (MatchFtNewMemoryFaceCandidate(exe_base, size_of_image, funcs, func_count, b, e, &c_site, &c_target)) {
            if (match_count < 64u) {
                matches[match_count].site = c_site;
                matches[match_count].target = c_target;
                ++match_count;
            }
            bool seen_t = false;
            for (uint32_t u = 0; u < distinct_count; ++u) {
                if (distinct_targets[u] == c_target) { seen_t = true; break; }
            }
            if (!seen_t && distinct_count < 16u) {
                distinct_targets[distinct_count++] = c_target;
            }
        }
    }

    if (distinct_count == 0 || match_count == 0) {
        return false;
    }

    uint32_t unique_target = 0;
    if (distinct_count == 1) {
        unique_target = distinct_targets[0];
    } else {
        // Strategy C: Log-independent structural disambiguator (works in NO_LOGGING=1 builds)
        int32_t best_score = -1;
        int32_t second_score = -1;
        uint32_t best_target = 0;
        for (uint32_t u = 0; u < distinct_count; ++u) {
            uint32_t t = distinct_targets[u];
            int32_t score = 0;

            uint32_t wrapper_sites[32];
            uint32_t wrapper_count = 0;
            CollectThinWrapperSites(exe_base, size_of_image, funcs, func_count, t, wrapper_sites, &wrapper_count);
            for (uint32_t w = 0; w < wrapper_count; ++w) {
                bool in_matches = false;
                for (uint32_t m = 0; m < match_count; ++m) {
                    if (matches[m].site == wrapper_sites[w]) { in_matches = true; break; }
                }
                if (!in_matches) score += 3;
            }

            for (uint32_t m = 0; m < match_count; ++m) {
                if (matches[m].target != t) continue;
                const RuntimeFuncEntry* cf = FindPdataFuncIndex(funcs, func_count, matches[m].site, nullptr);
                if (cf && cf->end <= size_of_image) {
                    static const uint8_t kLeaRsp[4] = { 0x48, 0x8D, 0x54, 0x24 };
                    static const uint8_t kLeaRbp[3] = { 0x48, 0x8D, 0x55 };
                    const uint8_t* ccode = exe_base + cf->begin;
                    uint32_t csz = cf->end - cf->begin;
                    if (BytesContain(ccode, csz, kLeaRsp, 4) || BytesContain(ccode, csz, kLeaRbp, 3)) {
                        score += 2;
                    }
                }
            }

            uint32_t tf_idx = 0;
            const RuntimeFuncEntry* tf = FindPdataFuncIndex(funcs, func_count, t, &tf_idx);
            if (tf) {
                uint32_t tspan = EffectivePdataSpan(funcs, func_count, tf_idx, size_of_image);
                if (tspan > 0 && tf->begin + tspan <= size_of_image) {
                    static const uint8_t kTestAl1[2] = { 0xA8, 0x01 };
                    static const uint8_t kTestAl2[2] = { 0xA8, 0x02 };
                    static const uint8_t kBt1[3] = { 0xF6, 0x02, 0x01 };
                    static const uint8_t kBt2[3] = { 0xF6, 0x02, 0x02 };
                    const uint8_t* tcode = exe_base + tf->begin;
                    if (BytesContain(tcode, tspan, kTestAl1, 2) || BytesContain(tcode, tspan, kBt1, 3) ||
                        BytesContain(tcode, tspan, kTestAl2, 2) || BytesContain(tcode, tspan, kBt2, 3)) {
                        score += 2;
                    }
                }
            }

            if (score > best_score) {
                second_score = best_score;
                best_score = score;
                best_target = t;
            } else if (score > second_score) {
                second_score = score;
            }
        }
        if (best_score < 3 || (best_score - second_score) < 2) {
            return false;
        }
        unique_target = best_target;
    }

    uint32_t sites[32];
    uint32_t site_count = 0;
    for (uint32_t m = 0; m < match_count; ++m) {
        if (matches[m].target != unique_target) continue;
        bool dup = false;
        for (uint32_t x = 0; x < site_count; ++x) {
            if (sites[x] == matches[m].site) { dup = true; break; }
        }
        if (!dup && site_count < 32u) {
            sites[site_count++] = matches[m].site;
        }
    }
    CollectThinWrapperSites(exe_base, size_of_image, funcs, func_count, unique_target, sites, &site_count);
    if (site_count == 0) return false;

    *out_target_rva = unique_target;
    *out_site_count = site_count;
    for (uint32_t i = 0; i < site_count; ++i) out_sites[i] = sites[i];
    return true;
}

static uintptr_t ComputeDownwardRelayCandidate(
    uintptr_t probe,
    uintptr_t reg_start,
    uintptr_t reg_end,
    uintptr_t gran)
{
    if (gran == 0 || reg_end <= reg_start || reg_end < 4096) return 0;
    uintptr_t min_aligned = (reg_start + gran - 1) & ~(gran - 1);
    if (min_aligned < reg_start) return 0;
    uintptr_t max_addr = reg_end - 4096;
    uintptr_t upper = (probe < max_addr) ? probe : max_addr;
    uintptr_t aligned = upper & ~(gran - 1);
    if (aligned >= min_aligned && aligned + 4096 <= reg_end) {
        return aligned;
    }
    if (min_aligned + 4096 <= reg_end) {
        return min_aligned;
    }
    return 0;
}

static void* AllocNearRelayPage(const uint8_t* exe_base, uint32_t size_of_image, const uint32_t* sites, uint32_t site_count) {
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    uintptr_t gran = si.dwAllocationGranularity ? (uintptr_t)si.dwAllocationGranularity : 0x10000u;

    uintptr_t min_site = (uintptr_t)-1;
    uintptr_t max_site = 0;
    for (uint32_t i = 0; i < site_count; ++i) {
        uintptr_t next_ip = (uintptr_t)(exe_base + sites[i] + 5);
        if (next_ip < min_site) min_site = next_ip;
        if (next_ip > max_site) max_site = next_ip;
    }

    auto InRel32Range = [&](uintptr_t addr) -> bool {
        int64_t d1 = (int64_t)addr - (int64_t)min_site;
        int64_t d2 = (int64_t)addr - (int64_t)max_site;
        const int64_t kLimit = 0x7FFF0000LL;
        return d1 >= -kLimit && d1 <= kLimit && d2 >= -kLimit && d2 <= kLimit;
    };

    uintptr_t base_u = (uintptr_t)exe_base;
    uintptr_t min_search = (base_u > 0x60000000ULL) ? (base_u - 0x60000000ULL) : 0x10000ULL;
    uintptr_t max_search = base_u + (uintptr_t)size_of_image + 0x60000000ULL;

    // 1. Search upward from end of exe image
    uintptr_t probe = (base_u + (uintptr_t)size_of_image + gran - 1) & ~(gran - 1);
    while (probe < max_search) {
        MEMORY_BASIC_INFORMATION mbi;
        if (VirtualQuery((LPCVOID)probe, &mbi, sizeof(mbi)) == 0) break;
        uintptr_t reg_start = (uintptr_t)mbi.BaseAddress;
        uintptr_t reg_end = reg_start + mbi.RegionSize;
        if (mbi.State == MEM_FREE) {
            uintptr_t aligned = (reg_start + gran - 1) & ~(gran - 1);
            if (aligned + 4096 <= reg_end && InRel32Range(aligned)) {
                void* p = VirtualAlloc((LPVOID)aligned, 4096, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
                if (p) return p;
            }
        }
        if (reg_end <= probe) break;
        probe = reg_end;
    }

    // 2. Search downward below exe image
    probe = (base_u > gran) ? (base_u - gran) & ~(gran - 1) : 0;
    while (probe >= min_search) {
        MEMORY_BASIC_INFORMATION mbi;
        if (VirtualQuery((LPCVOID)probe, &mbi, sizeof(mbi)) == 0) break;
        uintptr_t reg_start = (uintptr_t)mbi.BaseAddress;
        uintptr_t reg_end = reg_start + mbi.RegionSize;
        if (mbi.State == MEM_FREE) {
            uintptr_t aligned = ComputeDownwardRelayCandidate(probe, reg_start, reg_end, gran);
            if (aligned != 0 && InRel32Range(aligned)) {
                void* p = VirtualAlloc((LPVOID)aligned, 4096, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
                if (p) return p;
                if (aligned >= reg_start + gran && aligned > min_search + gran) {
                    probe = aligned - gran;
                    continue;
                }
            }
            uintptr_t min_aligned = (reg_start + gran - 1) & ~(gran - 1);
            if (min_aligned != aligned && min_aligned >= reg_start && min_aligned + 4096 <= reg_end && InRel32Range(min_aligned)) {
                void* p = VirtualAlloc((LPVOID)min_aligned, 4096, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
                if (p) return p;
            }
        }
        if (reg_start <= min_search || reg_start <= gran) break;
        probe = reg_start - gran;
    }

    return nullptr;
}

static bool VerifySitesAgainstTarget(
    const uint8_t* exe_base,
    uint32_t size_of_image,
    uint32_t target_rva,
    const uint32_t* sites,
    uint32_t site_count)
{
    if (target_rva == 0 || site_count == 0) return false;
    for (uint32_t i = 0; i < site_count; ++i) {
        uint32_t s = sites[i];
        if (s + 5 > size_of_image) return false;
        uint8_t op = exe_base[s];
        if (op != 0xE8 && op != 0xE9) return false;
        int32_t rel = *(const int32_t*)(exe_base + s + 1);
        int64_t t = (int64_t)(s + 5) + (int64_t)rel;
        if ((uint64_t)t != (uint64_t)target_rva) return false;
    }
    return true;
}

static void PatchRel32AtomicSafe(uint8_t* patch_loc, int32_t new_rel) {
    uintptr_t addr = reinterpret_cast<uintptr_t>(patch_loc);
    if ((addr & 3u) == 0u) {
        InterlockedExchange(reinterpret_cast<volatile LONG*>(patch_loc), static_cast<LONG>(new_rel));
        return;
    }
    uintptr_t offset_in_qword = addr & 7u;
    if (offset_in_qword <= 4u) {
        volatile LONG64* qword_ptr = reinterpret_cast<volatile LONG64*>(addr & ~7ULL);
        uint32_t shift = static_cast<uint32_t>(offset_in_qword * 8u);
        uint64_t mask = 0xFFFFFFFFULL << shift;
        uint64_t val = static_cast<uint64_t>(static_cast<uint32_t>(new_rel)) << shift;
        for (;;) {
            LONG64 old_q = *qword_ptr;
            LONG64 new_q = static_cast<LONG64>((static_cast<uint64_t>(old_q) & ~mask) | val);
            if (InterlockedCompareExchange64(qword_ptr, new_q, old_q) == old_q) {
                return;
            }
        }
    }
    *(volatile int32_t*)patch_loc = new_rel;
    MemoryBarrier();
}

static void InitializeArabicFontHook(HMODULE hSelf) {
    wchar_t* exe_path = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kLongPathCap * sizeof(wchar_t));
    wchar_t* dll_path = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kLongPathCap * sizeof(wchar_t));
    wchar_t* dll_dir = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kLongPathCap * sizeof(wchar_t));
    wchar_t* ini_path = (wchar_t*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, kLongPathCap * sizeof(wchar_t));
    ProxyConfig* cfg = (ProxyConfig*)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(ProxyConfig));
    auto free_scratch = [&]() {
        if (exe_path) HeapFree(GetProcessHeap(), 0, exe_path);
        if (dll_path) HeapFree(GetProcessHeap(), 0, dll_path);
        if (dll_dir) HeapFree(GetProcessHeap(), 0, dll_dir);
        if (ini_path) HeapFree(GetProcessHeap(), 0, ini_path);
        if (cfg) HeapFree(GetProcessHeap(), 0, cfg);
    };

    if (!exe_path || !dll_path || !dll_dir || !ini_path || !cfg) {
        free_scratch();
        return;
    }

    DWORD exe_len = GetModuleFileNameW(nullptr, exe_path, (DWORD)kLongPathCap);
    if (exe_len == 0 || exe_len >= kLongPathCap) {
        free_scratch();
        return;
    }
    const wchar_t* exe_base_name = BaseNameW(exe_path);

    // Skip Unreal helper & prerequisite installer processes
    if (ContainsIgnoreCaseW(exe_base_name, L"CrashReport") ||
        ContainsIgnoreCaseW(exe_base_name, L"UnrealCEFSubProcess") ||
        ContainsIgnoreCaseW(exe_base_name, L"UE4Prereq") ||
        ContainsIgnoreCaseW(exe_base_name, L"UEPrereq") ||
        ContainsIgnoreCaseW(exe_base_name, L"PrereqSetup")) {
        free_scratch();
        return;
    }

    DWORD dll_len = GetModuleFileNameW(hSelf, dll_path, (DWORD)kLongPathCap);
    if (dll_len == 0 || dll_len >= kLongPathCap) {
        free_scratch();
        return;
    }
    DirNameW(dll_path, dll_dir, kLongPathCap);
    JoinPathW(dll_dir, L"arabic_ue_font.ini", ini_path, kLongPathCap);

    ParseIniFile(dll_dir, ini_path, cfg);
    if (!cfg->enabled) {
        free_scratch();
        return;
    }

    if (cfg->target_exe[0] != L'\0' && !EqualsIgnoreCaseW(exe_base_name, cfg->target_exe)) {
        free_scratch();
        return;
    }

    InitLogFile(cfg->log_file);

    if (!cfg->regular_font[0]) {
        WriteLogLine("[skip] RegularFont not configured in arabic_ue_font.ini.");
        free_scratch();
        return;
    }

    uint8_t* reg_buf = nullptr;
    uint32_t reg_len = 0;
    if (!ReadWholeFile(cfg->regular_font, 32u * 1024u * 1024u, &reg_buf, &reg_len) || reg_len < 64) {
        WriteLogLine("[error] Failed to read RegularFont TTF.");
        free_scratch();
        return;
    }
    g_font_regular.data = reg_buf;
    g_font_regular.size = reg_len;
    g_font_regular_meta = InspectTtfBytes(reg_buf, reg_len);

    if (cfg->bold_font[0]) {
        uint8_t* b = nullptr;
        uint32_t l = 0;
        if (ReadWholeFile(cfg->bold_font, 32u * 1024u * 1024u, &b, &l) && l >= 64) {
            g_font_bold.data = b;
            g_font_bold.size = l;
            g_font_bold_meta = InspectTtfBytes(b, l);
        }
    }
    if (cfg->light_font[0]) {
        uint8_t* b = nullptr;
        uint32_t l = 0;
        if (ReadWholeFile(cfg->light_font, 32u * 1024u * 1024u, &b, &l) && l >= 64) {
            g_font_light.data = b;
            g_font_light.size = l;
            g_font_light_meta = InspectTtfBytes(b, l);
        }
    }

    const uint8_t* exe_base = (const uint8_t*)GetModuleHandleW(nullptr);
    if (!exe_base) {
        WriteLogLine("[error] GetModuleHandleW(NULL) failed.");
        free_scratch();
        return;
    }
    const IMAGE_DOS_HEADER* dos = (const IMAGE_DOS_HEADER*)exe_base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) {
        WriteLogLine("[error] Invalid DOS signature.");
        free_scratch();
        return;
    }
    const IMAGE_NT_HEADERS64* nt = (const IMAGE_NT_HEADERS64*)(exe_base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE || nt->OptionalHeader.Magic != IMAGE_NT_OPTIONAL_HDR64_MAGIC) {
        WriteLogLine("[skip] Process is not x64 PE.");
        free_scratch();
        return;
    }

    uint32_t ts = nt->FileHeader.TimeDateStamp;
    uint32_t img_sz = nt->OptionalHeader.SizeOfImage;

    uint32_t target_rva = 0;
    uint32_t sites[32];
    uint32_t site_count = 0;
    const char* mode_tag = "cached";

    bool found = false;
    static const DWORD kRetryDelaysMs[8] = { 0, 50, 100, 150, 200, 250, 300, 350 };
    for (int attempt = 0; attempt < 8; ++attempt) {
        if (kRetryDelaysMs[attempt] > 0) {
            Sleep(kRetryDelaysMs[attempt]);
        }
        bool cache_ok = cfg->has_pe_meta &&
                        cfg->pe_timestamp == ts &&
                        cfg->pe_size_of_image == img_sz &&
                        VerifySitesAgainstTarget(exe_base, img_sz, cfg->hook_target_rva, cfg->hook_call_sites, cfg->hook_call_site_count);
        if (cache_ok) {
            mode_tag = "cached";
            target_rva = cfg->hook_target_rva;
            site_count = cfg->hook_call_site_count;
            for (uint32_t i = 0; i < site_count; ++i) sites[i] = cfg->hook_call_sites[i];
            found = true;
            break;
        }
        if (ScanFreeTypeHooksInMemory(exe_base, img_sz, nt, &target_rva, sites, &site_count)) {
            mode_tag = "self-scan";
            found = true;
            break;
        }
    }

    free_scratch();

    if (!found) {
        WriteLogLine("[skip] Could not uniquely locate FreeType open-face target in memory.");
        return;
    }

    uint8_t* relay = (uint8_t*)AllocNearRelayPage(exe_base, img_sz, sites, site_count);
    if (!relay) {
        WriteLogLine("[error] Failed to allocate near-rel32 relay page.");
        return;
    }

    // Write absolute jump stub in RW memory, then flip strictly to RX (W^X compliance)
    relay[0] = 0xFF;
    relay[1] = 0x25;
    relay[2] = 0x00;
    relay[3] = 0x00;
    relay[4] = 0x00;
    relay[5] = 0x00;
    uint64_t detour_addr = (uint64_t)(uintptr_t)&Detour_FT_Open_Face_Internal;
    CopyMem(relay + 6, &detour_addr, sizeof(detour_addr));
    DWORD relay_old_prot = 0;
    if (!VirtualProtect(relay, 4096, PAGE_EXECUTE_READ, &relay_old_prot)) {
        VirtualFree(relay, 0, MEM_RELEASE);
        WriteLogLine("[error] Failed to set RX protection on relay page.");
        return;
    }
    FlushInstructionCache(GetCurrentProcess(), relay, 14);

    g_orig_ft_open_face = (FtOpenFaceFn)(exe_base + target_rva);

    uint32_t patched_count = 0;
    for (uint32_t i = 0; i < site_count; ++i) {
        uint8_t* patch_loc = (uint8_t*)(exe_base + sites[i] + 1);
        int32_t new_rel = (int32_t)((intptr_t)relay - (intptr_t)(exe_base + sites[i] + 5));
        DWORD old_prot = 0;
        if (VirtualProtect(patch_loc, 4, PAGE_EXECUTE_READWRITE, &old_prot)) {
            PatchRel32AtomicSafe(patch_loc, new_rel);
            DWORD dummy = 0;
            VirtualProtect(patch_loc, 4, old_prot, &dummy);
            FlushInstructionCache(GetCurrentProcess(), patch_loc, 4);
            ++patched_count;
        }
    }

    char msg[256];
    char* p = msg;
    char* end = msg + sizeof(msg) - 1;
    p = AppendStr(p, end, "[ok] mode=");
    p = AppendStr(p, end, mode_tag);
    p = AppendStr(p, end, " target=");
    p = AppendHex(p, end, target_rva);
    p = AppendStr(p, end, " patched=");
    p = AppendUInt(p, end, patched_count);
    p = AppendStr(p, end, "/");
    p = AppendUInt(p, end, site_count);
    p = AppendStr(p, end, " relay=");
    p = AppendHex(p, end, (uint64_t)(uintptr_t)relay);
    *p = '\0';
    WriteLogLine(msg);
}

#ifndef PROXY_UNIT_TEST
static DWORD WINAPI DeferredInitThreadProc(LPVOID param) {
    SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST);
    HMODULE hSelf = (HMODULE)param;
    InitOnceExecuteOnce(&g_real_dll_once, InitRealDllCallback, nullptr, nullptr);
    InitializeArabicFontHook(hSelf);
    FreeLibraryAndExitThread(hSelf, 0);
}

BOOL APIENTRY DllMain(HMODULE hModule, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(hModule);
        HMODULE hRef = nullptr;
        if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS, (LPCWSTR)hModule, &hRef) && hRef != nullptr) {
            HANDLE hThread = CreateThread(nullptr, 0, DeferredInitThreadProc, hRef, 0, nullptr);
            if (hThread != nullptr) {
                CloseHandle(hThread);
            } else {
                FreeLibrary(hRef);
            }
        }
    }
    return TRUE;
}
#endif
