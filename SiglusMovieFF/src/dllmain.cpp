// SiglusMovieFF - IAT proxy for SiglusEngine's WINMM MCI imports, plus a
// CreateFontW face redirect for the engine's editbox controls.
//
// The module is loaded into the game process.  At attach time it walks the main
// module's import table and rewrites the IAT slots for the entry points it
// implements so that every engine call reaches us instead of the system DLL.
#include "common.h"
#include "mci.h"
#include "fontdlg.h"
#include "textfix.h"
#include <intrin.h>
#include <tlhelp32.h>

#pragma comment(lib, "winmm.lib")
#pragma comment(lib, "gdi32.lib")

namespace {

HMODULE      g_self = nullptr;
std::wstring g_moduleDir;
std::wstring g_modulePath;
volatile LONG g_hooked = 0;


// Names we take over, and the address of our replacement.
struct HookEntry {
    const char* name;
    void*       replacement;
};

extern "C" MCIERROR WINAPI Smf_mciSendStringW(const wchar_t*, wchar_t*, UINT, HWND);
extern "C" BOOL     WINAPI Smf_mciGetErrorStringW(MCIERROR, wchar_t*, UINT);

const HookEntry kHooks[] = {
    { "mciSendStringW",      (void*)&Smf_mciSendStringW },
    { "mciGetErrorStringW",  (void*)&Smf_mciGetErrorStringW },
};

// ---------------------------------------------------------------------------
// Editbox font redirection.
//
// The engine's editbox creates its HFONT with a hard-coded Japanese face name
// ("ＭＳ ゴシック") and then sends WM_SETFONT to the standard EDIT control.
// Gameexe's #CONFIG.FONT.NAME (KaiGenSP in this build) is only used by the
// engine's own text renderer, so the save-comment box ends up in MS Gothic.
// Intercept CreateFontW and swap that one face name for the bundled font.
// ---------------------------------------------------------------------------
using CreateFontWFn = HFONT (WINAPI*)(int, int, int, int, int,
                                      DWORD, DWORD, DWORD, DWORD,
                                      DWORD, DWORD, DWORD, DWORD,
                                      LPCWSTR);

CreateFontWFn g_origCreateFontW = nullptr;
uintptr_t g_hostBase = 0;
volatile LONG g_fontSubstitutions = 0;

bool isEditboxFace(const wchar_t* face) {
    if (!face) return false;
    // Full-width Japanese name used by the engine; also accept the ASCII
    // spelling in case another build passes it.
    return wcscmp(face, L"ＭＳ ゴシック") == 0 ||
           _wcsicmp(face, L"MS Gothic") == 0;
}

const char* faceTag(const wchar_t* face) {
    if (!face) return "null";
    if (isEditboxFace(face)) return "MS Gothic";
    if (_wcsicmp(face, L"KaiGenSP") == 0) return "KaiGenSP";
    if (_wcsicmp(face, L"SimSun") == 0) return "SimSun";
    if (_wcsicmp(face, L"SimHei") == 0) return "SimHei";
    return "other";
}

HFONT WINAPI Smf_CreateFontW(int cHeight, int cWidth, int cEscapement,
                             int cOrientation, int cWeight, DWORD bItalic,
                             DWORD bUnderline, DWORD bStrikeOut, DWORD iCharSet,
                             DWORD iOutPrecision, DWORD iClipPrecision,
                             DWORD iQuality, DWORD iPitchAndFamily,
                             LPCWSTR pszFaceName) {
    LPCWSTR face = pszFaceName;
    if (isEditboxFace(face)) {
        face = L"KaiGenSP";
        LONG n = InterlockedIncrement(&g_fontSubstitutions);
        void* caller = _ReturnAddress();
        unsigned long rva = (unsigned long)((uintptr_t)caller - g_hostBase);
        // Startup pre-creates #EDITBOX.CNT editboxes with height 0; log only the
        // first few of those.  A real create() has a non-zero height and is always
        // logged so the save-comment box is easy to spot in the log.
        if (cHeight != 0 || n <= 4) {
            SMF_INFO("CreateFontW: editbox face -> KaiGenSP (height=%d weight=%d charset=%lu caller=%p rva=0x%lX)",
                     cHeight, cWeight, (unsigned long)iCharSet, caller, rva);
        } else {
            SMF_DBG("CreateFontW: editbox face -> KaiGenSP (#%ld height=%d caller=%p rva=0x%lX)",
                    n, cHeight, caller, rva);
        }
    }
    if (!g_origCreateFontW) {
        // installHooks() resolves this before patching the IAT; keep a fallback
        // so an unexpectedly early call still works.
        HMODULE gdi = GetModuleHandleW(L"gdi32.dll");
        if (!gdi) gdi = LoadLibraryW(L"gdi32.dll");
        g_origCreateFontW = gdi
            ? (CreateFontWFn)GetProcAddress(gdi, "CreateFontW") : nullptr;
    }
    if (!g_origCreateFontW) return nullptr;
    return g_origCreateFontW(cHeight, cWidth, cEscapement, cOrientation, cWeight,
                             bItalic, bUnderline, bStrikeOut, iCharSet,
                             iOutPrecision, iClipPrecision, iQuality,
                             iPitchAndFamily, face);
}

// ---------------------------------------------------------------------------
// WM_SETFONT fallback/observer.
//
// The editbox sends WM_SETFONT after creating its HFONT.  If the font did not
// come through our CreateFontW hook (created before the hook was installed, via
// CreateFontIndirect, or from another module), this catches it at the last
// moment.  It also logs the actual face/height the EDIT control receives, which
// is the quickest way to tell whether the visible editbox really is KaiGenSP.
// ---------------------------------------------------------------------------
using SendMessageWFn = LRESULT (WINAPI*)(HWND, UINT, WPARAM, LPARAM);
SendMessageWFn g_origSendMessageW = nullptr;

LRESULT WINAPI Smf_SendMessageW(HWND hWnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    if (msg == WM_SETFONT && wParam && hWnd) {
        HFONT hf = (HFONT)wParam;
        LOGFONTW lf = {};
        if (GetObjectW(hf, sizeof(lf), &lf)) {
            wchar_t cls[64] = {};
            GetClassNameW(hWnd, cls, _countof(cls));
            if (_wcsicmp(cls, L"Edit") == 0) {
                SMF_INFO("WM_SETFONT Edit: face=%s height=%ld weight=%ld",
                         faceTag(lf.lfFaceName), lf.lfHeight, lf.lfWeight);
            }
            if (isEditboxFace(lf.lfFaceName)) {
                wcsncpy_s(lf.lfFaceName, LF_FACESIZE, L"KaiGenSP", _TRUNCATE);
                HFONT nf = CreateFontIndirectW(&lf);
                if (nf) {
                    SMF_INFO("WM_SETFONT: MS Gothic -> KaiGenSP (class=%ls height=%ld)",
                             cls, lf.lfHeight);
                    wParam = (WPARAM)nf;
                }
            }
        }
    }
    if (!g_origSendMessageW) {
        HMODULE user32 = GetModuleHandleW(L"user32.dll");
        if (!user32) user32 = LoadLibraryW(L"user32.dll");
        g_origSendMessageW = user32
            ? (SendMessageWFn)GetProcAddress(user32, "SendMessageW") : nullptr;
    }
    if (!g_origSendMessageW) return 0;
    return g_origSendMessageW(hWnd, msg, wParam, lParam);
}

// Describes what was replaced, for the log.
struct HookReport {
    int  iatPatched = 0;
    int  eatPatched = 0;
};

// Patch the real winmm exports (affects GetProcAddress users and our own
// fallbacks).  This is done with VirtualProtect + a relative jump.
void* patchExport(HMODULE mod, const char* name, void* replacement) {
    if (!mod) return nullptr;
    BYTE* fn = (BYTE*)GetProcAddress(mod, name);
    if (!fn) return nullptr;

    // Build: mov eax, imm32 ; jmp eax   (7 bytes)
    BYTE patch[7];
    patch[0] = 0xB8;                                    // mov eax, imm32
    *(DWORD*)(patch + 1) = (DWORD)(uintptr_t)replacement;
    patch[5] = 0xFF; patch[6] = 0xE0;                   // jmp eax

    DWORD old = 0;
    if (!VirtualProtect(fn, sizeof(patch), PAGE_EXECUTE_READWRITE, &old)) {
        SMF_WARN("patchExport(%s): VirtualProtect failed (%lu)", name, GetLastError());
        return nullptr;
    }
    BYTE* tramp = (BYTE*)VirtualAlloc(nullptr, 16, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE);
    if (tramp) {
        memcpy(tramp, fn, sizeof(patch));
        // jump back to the original code right after our patch
        tramp[7] = 0xE9;
        *(DWORD*)(tramp + 8) = (DWORD)((fn + sizeof(patch)) - (tramp + 12));
    }
    memcpy(fn, patch, sizeof(patch));
    VirtualProtect(fn, sizeof(patch), old, &old);
    FlushInstructionCache(GetCurrentProcess(), fn, sizeof(patch));
    SMF_INFO("patched winmm export '%s' at %p (trampoline %p)", name, fn, tramp);
    return tramp;
}

// Rewrite one IAT slot.  Slots may still point at the import-by-name thunk or
// already at the resolved function (we are usually loaded after the loader has
// resolved imports), so we accept either.
bool patchIatSlot(HMODULE target, const char* moduleName, const char* name, void* replacement) {
    if (!target) return false;
    BYTE* base = (BYTE*)target;
    IMAGE_DOS_HEADER* dos = (IMAGE_DOS_HEADER*)base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return false;
    IMAGE_NT_HEADERS* nt = (IMAGE_NT_HEADERS*)(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) return false;

    IMAGE_DATA_DIRECTORY& dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dir.VirtualAddress) return false;

    bool patched = false;
    IMAGE_IMPORT_DESCRIPTOR* imp = (IMAGE_IMPORT_DESCRIPTOR*)(base + dir.VirtualAddress);
    for (; imp->Name; ++imp) {
        const char* dll = (const char*)(base + imp->Name);
        if (_stricmp(dll, moduleName) != 0) continue;

        IMAGE_THUNK_DATA* oft = imp->OriginalFirstThunk
            ? (IMAGE_THUNK_DATA*)(base + imp->OriginalFirstThunk) : nullptr;
        IMAGE_THUNK_DATA* ft = (IMAGE_THUNK_DATA*)(base + imp->FirstThunk);
        for (; ft->u1.Function; ++ft, oft ? ++oft : oft) {
            bool match = false;
            if (oft && !IMAGE_SNAP_BY_ORDINAL(oft->u1.Ordinal)) {
                IMAGE_IMPORT_BY_NAME* ibn = (IMAGE_IMPORT_BY_NAME*)(base + oft->u1.AddressOfData);
                if (strcmp((const char*)ibn->Name, name) == 0) match = true;
            }
            if (!match) continue;

            DWORD old = 0;
            if (VirtualProtect(&ft->u1.Function, sizeof(void*), PAGE_EXECUTE_READWRITE, &old)) {
                void* before = (void*)(uintptr_t)ft->u1.Function;
                ft->u1.Function = (uintptr_t)replacement;
                VirtualProtect(&ft->u1.Function, sizeof(void*), old, &old);
                SMF_INFO("IAT %s!%s: %p -> %p", dll, name, before, replacement);
                patched = true;
            } else {
                SMF_WARN("IAT %s!%s: VirtualProtect failed (%lu)", dll, name, GetLastError());
            }
        }
    }
    return patched;
}

// Force full-screen movie playback onto the MCI path (which we intercept) even
// when savedata/system.ini sets #MOVIE_TYPE = 1 (Windows Media Player).
//
// In C_mov::open (RVA 0x1DA095), the engine copies #MOVIE_TYPE from the global
// system-config struct into C_mov::movie_type ([edi+0xA0]):
//   8B 40 10           mov eax, dword ptr [eax + 0x10]
//   89 87 A0 00 00 00  mov dword ptr [edi + 0xA0], eax
// Replacing the load with "31 C0 90" (xor eax, eax; nop) keeps C_mov::movie_type
// consistently 0 (MCI) across open, resize, status, volume, pause and close.
void patchForceMciMode(HMODULE target) {
    if (!target) return;
    BYTE* base = (BYTE*)target;
    IMAGE_DOS_HEADER* dos = (IMAGE_DOS_HEADER*)base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return;
    IMAGE_NT_HEADERS* nt = (IMAGE_NT_HEADERS*)(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) return;

    const uintptr_t kRvaMovieTypeLoad = 0x1da095;
    static const BYTE kExpect[9]  = { 0x8B, 0x40, 0x10, 0x89, 0x87, 0xA0, 0x00, 0x00, 0x00 };
    static const BYTE kPatched[9] = { 0x31, 0xC0, 0x90, 0x89, 0x87, 0xA0, 0x00, 0x00, 0x00 };

    if (nt->OptionalHeader.SizeOfImage <= kRvaMovieTypeLoad + sizeof(kExpect)) return;
    BYTE* site = base + kRvaMovieTypeLoad;

    if (memcmp(site, kPatched, sizeof(kPatched)) == 0) {
        SMF_INFO("force-mci: already patched at %p (rva=0x%lX)", site, (unsigned long)kRvaMovieTypeLoad);
        return;
    }
    if (memcmp(site, kExpect, sizeof(kExpect)) != 0) {
        SMF_WARN("force-mci: signature mismatch at %p (rva=0x%lX), skipped", site, (unsigned long)kRvaMovieTypeLoad);
        return;
    }

    DWORD old = 0;
    if (!VirtualProtect(site, 3, PAGE_EXECUTE_READWRITE, &old)) {
        SMF_WARN("force-mci: VirtualProtect failed (%lu)", GetLastError());
        return;
    }
    memcpy(site, kPatched, 3);
    DWORD ignored = 0;
    VirtualProtect(site, 3, old, &ignored);
    FlushInstructionCache(GetCurrentProcess(), site, 3);
    SMF_INFO("force-mci: patched C_mov #MOVIE_TYPE load at %p (rva=0x%lX)", site, (unsigned long)kRvaMovieTypeLoad);
}

void installHooks() {
    HMODULE winmm = GetModuleHandleW(L"winmm.dll");
    if (!winmm) winmm = LoadLibraryW(L"winmm.dll");

    HMODULE target = GetModuleHandleW(nullptr);
    char exe[MAX_PATH] = { 0 };
    GetModuleFileNameA(nullptr, exe, MAX_PATH);
    g_hostBase = (uintptr_t)target;
    SMF_INFO("host module: %s (base %p)", exe, (void*)target);

    for (const HookEntry& h : kHooks) {
        patchIatSlot(target, "winmm.dll", h.name, h.replacement);
    }
    // Also take over the real exports so anything that resolves them later
    // (including our own mciGetErrorStringW fallback) reaches us.
    for (const HookEntry& h : kHooks) {
        patchExport(winmm, h.name, h.replacement);
    }

    // Ensure full-screen movies always enter the hooked MCI path regardless of
    // system.ini's #MOVIE_TYPE setting (0=MCI, 1=WMP).
    patchForceMciMode(target);

    // Editbox font: the engine imports GDI32!CreateFontW directly.  Resolve the
    // real function first, then redirect the host IAT slot to our wrapper.
    HMODULE gdi = GetModuleHandleW(L"gdi32.dll");
    if (!gdi) gdi = LoadLibraryW(L"gdi32.dll");
    g_origCreateFontW = gdi
        ? (CreateFontWFn)GetProcAddress(gdi, "CreateFontW") : nullptr;
    if (!g_origCreateFontW) {
        SMF_WARN("CreateFontW hook: cannot resolve gdi32!CreateFontW (%lu)",
                 GetLastError());
    } else if (patchIatSlot(target, "gdi32.dll", "CreateFontW",
                            (void*)&Smf_CreateFontW)) {
        SMF_INFO("CreateFontW hook installed (editbox face -> KaiGenSP)");
    } else {
        SMF_WARN("CreateFontW hook: gdi32!CreateFontW IAT slot not found");
    }

    // Last-resort WM_SETFONT hook: observes the exact face/height the EDIT
    // control receives, and substitutes KaiGenSP if the HFONT did not go through
    // CreateFontW (e.g. created by CreateFontIndirect or before hook install).
    HMODULE user32 = GetModuleHandleW(L"user32.dll");
    if (!user32) user32 = LoadLibraryW(L"user32.dll");
    g_origSendMessageW = user32
        ? (SendMessageWFn)GetProcAddress(user32, "SendMessageW") : nullptr;
    if (!g_origSendMessageW) {
        SMF_WARN("SendMessageW hook: cannot resolve user32!SendMessageW (%lu)",
                 GetLastError());
    } else if (patchIatSlot(target, "user32.dll", "SendMessageW",
                            (void*)&Smf_SendMessageW)) {
        SMF_INFO("SendMessageW hook installed (WM_SETFONT observer/fallback)");
    } else {
        SMF_WARN("SendMessageW hook: user32!SendMessageW IAT slot not found");
    }

    // High-DPI layout repair for the engine's font settings window.
    SmfFontDialogInit();
    // Line-break / glyph-width fixes for the Chinese build.
    SmfTextFixInit();
}

DWORD WINAPI initThread(LPVOID) {
    // When this module is pulled in by the executable's import table, DllMain runs
    // inside the loader lock, before the host's CRT (and ours) has finished coming
    // up.  This thread waits for the loader to let go and the process to be up
    // before touching anything.
    Sleep(800);

    SmfLogInit(g_moduleDir.c_str());
    SMF_INFO("==== SiglusMovieFF %ls loaded ====", SMF_VERSION);
    SMF_INFO("module: %ls", g_modulePath.c_str());
    if (FILE* f = _wfopen((g_moduleDir + L"\\SiglusMovieFF.debug").c_str(), L"rb")) {
        fclose(f);
        SmfLogSetLevel(SMF_LOG_DEBUG);
        SMF_INFO("debug logging enabled");
    }
    wchar_t host[MAX_PATH] = { 0 };
    GetModuleFileNameW(nullptr, host, MAX_PATH);
    SMF_INFO("host module: %ls (base %p)", host, (void*)GetModuleHandleW(nullptr));
    installHooks();
    SMF_INFO("hook installation finished");
    return 0;
}

// ---------------------------------------------------------------------------
// Game resource completeness check.
//
// The translation patch can be dropped into a folder that only contains the
// patched files (Scene.pck.recompile / Gameexe.dat.recompile / exe / DLLs) but
// not the original game resources.  The engine's own missing-file handling then
// shows an endless, non-closable message loop.  Check the manifest before the
// host's entry point runs, so a missing resource produces exactly one clear
// error box and terminates the process.
// ---------------------------------------------------------------------------
static bool IsRegularFile(const std::wstring& path) {
    DWORD attrs = GetFileAttributesW(path.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES &&
           (attrs & FILE_ATTRIBUTE_DIRECTORY) == 0;
}

static std::wstring GetHostDirectory() {
    wchar_t path[MAX_PATH] = { 0 };
    DWORD n = GetModuleFileNameW(nullptr, path, _countof(path));
    std::wstring s(path, n);
    size_t p = s.find_last_of(L"\\/");
    if (p != std::wstring::npos) s.resize(p);
    return s;
}

static bool IsSiglusHost() {
    wchar_t path[MAX_PATH] = { 0 };
    DWORD n = GetModuleFileNameW(nullptr, path, _countof(path));
    const wchar_t* base = path;
    for (DWORD i = 0; i < n; ++i) {
        if (path[i] == L'\\' || path[i] == L'/') base = path + i + 1;
    }
    return _wcsnicmp(base, L"SiglusEngine", 12) == 0;
}

static void FatalResourceError(const std::wstring& message) {
    MessageBoxW(nullptr, message.c_str(), L"SiglusMovieFF - 游戏资源检查失败",
                MB_OK | MB_ICONERROR | MB_TOPMOST | MB_SETFOREGROUND);
    TerminateProcess(GetCurrentProcess(), 1);
}

static bool ReadAllBytes(const std::wstring& path, std::string& out) {
    HANDLE h = CreateFileW(path.c_str(), GENERIC_READ,
                           FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                           OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) return false;
    LARGE_INTEGER size = {};
    if (!GetFileSizeEx(h, &size) || size.QuadPart <= 0 ||
        size.QuadPart > 16 * 1024 * 1024) {
        CloseHandle(h);
        return false;
    }
    out.resize(static_cast<size_t>(size.QuadPart));
    DWORD read = 0;
    BOOL ok = ReadFile(h, out.data(), static_cast<DWORD>(out.size()), &read, nullptr);
    CloseHandle(h);
    return ok && read == out.size();
}

static std::wstring Utf8ToWide(const char* text, int length) {
    if (!text || length <= 0) return std::wstring();
    int n = MultiByteToWideChar(CP_UTF8, 0, text, length, nullptr, 0);
    if (n <= 0) return std::wstring();
    std::wstring w(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, text, length, w.data(), n);
    return w;
}

static bool CheckGameResources(const std::wstring& gameDir) {
    std::wstring manifest = gameDir + L"\\SiglusMovieFF.resources.txt";
    if (!IsRegularFile(manifest)) {
        std::wstring alt = g_moduleDir + L"\\SiglusMovieFF.resources.txt";
        if (IsRegularFile(alt)) {
            manifest = alt;
        } else {
            FatalResourceError(L"找不到游戏资源清单文件：\n" + manifest +
                               L"\n\n请确认补丁文件完整。");
            return false;
        }
    }

    std::string bytes;
    if (!ReadAllBytes(manifest, bytes)) {
        FatalResourceError(L"无法读取游戏资源清单：\n" + manifest +
                           L"\n\n请确认文件未被占用且补丁完整。");
        return false;
    }

    size_t pos = 0;
    if (bytes.size() >= 3 &&
        static_cast<unsigned char>(bytes[0]) == 0xEF &&
        static_cast<unsigned char>(bytes[1]) == 0xBB &&
        static_cast<unsigned char>(bytes[2]) == 0xBF) {
        pos = 3;
    }

    std::vector<std::wstring> entries;
    size_t expected = 0;
    bool hasExpected = false;

    while (pos < bytes.size()) {
        size_t end = bytes.find('\n', pos);
        if (end == std::string::npos) end = bytes.size();
        std::string line = bytes.substr(pos, end - pos);
        pos = (end < bytes.size()) ? end + 1 : end;

        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;
        if (line[0] == '#') {
            const char* p = line.c_str() + 1;
            while (*p == ' ' || *p == '\t') ++p;
            if (_strnicmp(p, "count=", 6) == 0) {
                char* endp = nullptr;
                unsigned long v = strtoul(p + 6, &endp, 10);
                if (endp && endp != p + 6 && v > 0 && v < 1000000) {
                    expected = static_cast<size_t>(v);
                    hasExpected = true;
                }
            }
            continue;
        }

        std::wstring entry = Utf8ToWide(line.data(), static_cast<int>(line.size()));
        if (!entry.empty()) entries.push_back(entry);
    }

    if (entries.empty()) {
        FatalResourceError(L"游戏资源清单为空：\n" + manifest +
                           L"\n\n请重新生成清单。");
        return false;
    }
    if (hasExpected && entries.size() != expected) {
        FatalResourceError(L"游戏资源清单文件损坏：清单声明 " +
                           std::to_wstring(expected) + L" 个文件，实际读取 " +
                           std::to_wstring(entries.size()) +
                           L" 个。\n\n请重新生成清单。");
        return false;
    }

    std::vector<std::wstring> missing;
    for (const std::wstring& rel : entries) {
        std::wstring p = rel;
        for (wchar_t& c : p) {
            if (c == L'/') c = L'\\';
        }
        if (p.empty() || p[0] == L'\\' || (p.size() >= 2 && p[1] == L':')) {
            missing.push_back(rel);
            continue;
        }
        if (!IsRegularFile(gameDir + L"\\" + p)) {
            missing.push_back(rel);
        }
    }

    if (!missing.empty()) {
        std::wstring msg = L"游戏资源文件不完整，无法启动。\n\n缺少以下文件（共 " +
                           std::to_wstring(missing.size()) + L" 个）：\n";
        size_t show = missing.size() < 12 ? missing.size() : 12;
        for (size_t i = 0; i < show; ++i) {
            msg += L"  ";
            msg += missing[i];
            msg += L"\n";
        }
        if (missing.size() > show) msg += L"  ...\n";
        msg += L"\n请将汉化补丁复制到完整的原版游戏文件夹内并重试。";
        FatalResourceError(msg);
        return false;
    }

    OutputDebugStringW(L"SiglusMovieFF: resource check passed\n");
    return true;
}

static bool CheckResourcesIfGame() {
    if (!IsSiglusHost()) return true;
    std::wstring gameDir = GetHostDirectory();
    if (gameDir.empty()) return true;
    return CheckGameResources(gameDir);
}

// ---------------------------------------------------------------------------
// Startup check for running Anthropic products (Claude App, Claude Code, etc.).
//
// Per the translation patch's MITNC-1.0 license terms, refuse to launch the
// game if an Anthropic product is currently running on the machine.
// Runs in DllMain before the host entry point so the game never starts.
// ---------------------------------------------------------------------------
static std::wstring ToLowerNormalizedPath(const std::wstring& s) {
    std::wstring out;
    out.reserve(s.size());
    for (wchar_t c : s) {
        if (c == L'/') c = L'\\';
        else if (c >= L'A' && c <= L'Z') c = static_cast<wchar_t>(c - L'A' + L'a');
        out.push_back(c);
    }
    return out;
}

static bool StartsWith(const std::wstring& s, const wchar_t* prefix) {
    size_t n = wcslen(prefix);
    return s.size() >= n && s.compare(0, n, prefix) == 0;
}

static bool IsAnthropicExeName(const wchar_t* exeName) {
    if (!exeName || !exeName[0]) return false;
    std::wstring name = ToLowerNormalizedPath(exeName);
    if (name == L"claude.exe" ||
        name == L"claudedesktop.exe" ||
        name == L"claude-desktop.exe" ||
        name == L"claude-code.exe" ||
        name == L"claude_code.exe" ||
        name == L"claude-cowork.exe" ||
        name == L"claude_cowork.exe" ||
        name == L"anthropic.exe") {
        return true;
    }
    if (StartsWith(name, L"claude-") ||
        StartsWith(name, L"claude_") ||
        StartsWith(name, L"anthropic-") ||
        StartsWith(name, L"anthropic_")) {
        return true;
    }
    return false;
}

static bool IsAnthropicImagePath(const std::wstring& fullPath) {
    if (fullPath.empty()) return false;
    std::wstring p = ToLowerNormalizedPath(fullPath);
    return p.find(L"\\anthropicclaude\\") != std::wstring::npos ||
           p.find(L"\\windowsapps\\claude_") != std::wstring::npos ||
           p.find(L"\\anthropic\\") != std::wstring::npos ||
           p.find(L"\\.claude\\") != std::wstring::npos ||
           p.find(L"\\anthropic.claude-code") != std::wstring::npos ||
           p.find(L"\\@anthropic-ai\\") != std::wstring::npos;
}

static bool IsScriptRuntimeHost(const wchar_t* exeName) {
    if (!exeName || !exeName[0]) return false;
    return _wcsicmp(exeName, L"node.exe") == 0 ||
           _wcsicmp(exeName, L"bun.exe") == 0 ||
           _wcsicmp(exeName, L"deno.exe") == 0 ||
           _wcsicmp(exeName, L"electron.exe") == 0;
}

struct SmfPbi32 {
    ULONG ExitStatus;
    ULONG PebBaseAddress;
    ULONG AffinityMask;
    ULONG BasePriority;
    ULONG UniqueProcessId;
    ULONG InheritedFromUniqueProcessId;
};

struct SmfPbi64 {
    ULONGLONG ExitStatus;
    ULONGLONG PebBaseAddress;
    ULONGLONG AffinityMask;
    ULONGLONG BasePriority;
    ULONGLONG UniqueProcessId;
    ULONGLONG InheritedFromUniqueProcessId;
};

struct SmfUnicodeString32 {
    USHORT Length;
    USHORT MaximumLength;
    ULONG  Buffer;
};

struct SmfUnicodeString64 {
    USHORT    Length;
    USHORT    MaximumLength;
    ULONG     Padding;
    ULONGLONG Buffer;
};

using NtQueryInformationProcessFn = LONG (NTAPI*)(HANDLE, ULONG, PVOID, ULONG, PULONG);
using NtWow64QueryInformationProcess64Fn = LONG (NTAPI*)(HANDLE, ULONG, PVOID, ULONG, PULONG);
using NtWow64ReadVirtualMemory64Fn = LONG (NTAPI*)(HANDLE, ULONGLONG, PVOID, ULONGLONG, PULONGLONG);

static bool ReadProcessCommandLine(DWORD pid, std::wstring& out) {
    out.clear();
    HANDLE hProc = OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, FALSE, pid);
    if (!hProc) return false;

    BOOL selfWow64 = FALSE;
    BOOL targetWow64 = FALSE;
    IsWow64Process(GetCurrentProcess(), &selfWow64);
    if (selfWow64) {
        if (!IsWow64Process(hProc, &targetWow64)) {
            CloseHandle(hProc);
            return false;
        }
    }

    HMODULE ntdll = GetModuleHandleW(L"ntdll.dll");
    if (!ntdll) {
        CloseHandle(hProc);
        return false;
    }

    bool ok = false;
    if (selfWow64 && !targetWow64) {
        // 32-bit WOW64 caller inspecting a native 64-bit process.
        auto query64 = (NtWow64QueryInformationProcess64Fn)GetProcAddress(
            ntdll, "NtWow64QueryInformationProcess64");
        auto read64 = (NtWow64ReadVirtualMemory64Fn)GetProcAddress(
            ntdll, "NtWow64ReadVirtualMemory64");
        if (query64 && read64) {
            SmfPbi64 pbi = {};
            ULONG retLen = 0;
            if (query64(hProc, 0 /* ProcessBasicInformation */, &pbi, sizeof(pbi), &retLen) >= 0 &&
                pbi.PebBaseAddress != 0) {
                ULONGLONG procParams = 0;
                ULONGLONG bytesRead = 0;
                if (read64(hProc, pbi.PebBaseAddress + 0x20, &procParams, sizeof(procParams), &bytesRead) >= 0 &&
                    procParams != 0) {
                    SmfUnicodeString64 cmd = {};
                    if (read64(hProc, procParams + 0x70, &cmd, sizeof(cmd), &bytesRead) >= 0 &&
                        cmd.Length >= 2 && cmd.Buffer != 0) {
                        USHORT capped = cmd.Length > 8192 ? 8192 : cmd.Length;
                        size_t chars = capped / sizeof(wchar_t);
                        out.resize(chars);
                        if (read64(hProc, cmd.Buffer, out.data(), chars * sizeof(wchar_t), &bytesRead) >= 0) {
                            ok = true;
                        } else {
                            out.clear();
                        }
                    }
                }
            }
        }
    } else {
        // 32-bit target process (either on 32-bit OS or WOW64 on 64-bit OS).
        auto query32 = (NtQueryInformationProcessFn)GetProcAddress(
            ntdll, "NtQueryInformationProcess");
        if (query32) {
            SmfPbi32 pbi = {};
            ULONG retLen = 0;
            if (query32(hProc, 0 /* ProcessBasicInformation */, &pbi, sizeof(pbi), &retLen) >= 0 &&
                pbi.PebBaseAddress != 0) {
                ULONG procParams = 0;
                SIZE_T bytesRead = 0;
                if (ReadProcessMemory(hProc, (LPCVOID)(uintptr_t)(pbi.PebBaseAddress + 0x10),
                                      &procParams, sizeof(procParams), &bytesRead) &&
                    procParams != 0) {
                    SmfUnicodeString32 cmd = {};
                    if (ReadProcessMemory(hProc, (LPCVOID)(uintptr_t)(procParams + 0x40),
                                          &cmd, sizeof(cmd), &bytesRead) &&
                        cmd.Length >= 2 && cmd.Buffer != 0) {
                        USHORT capped = cmd.Length > 8192 ? 8192 : cmd.Length;
                        size_t chars = capped / sizeof(wchar_t);
                        out.resize(chars);
                        if (ReadProcessMemory(hProc, (LPCVOID)(uintptr_t)cmd.Buffer,
                                              out.data(), chars * sizeof(wchar_t), &bytesRead)) {
                            ok = true;
                        } else {
                            out.clear();
                        }
                    }
                }
            }
        }
    }

    CloseHandle(hProc);
    return ok && !out.empty();
}

static bool IsAnthropicCommandLine(const std::wstring& cmdLine) {
    if (cmdLine.empty()) return false;
    std::wstring c = ToLowerNormalizedPath(cmdLine);
    return c.find(L"@anthropic-ai\\") != std::wstring::npos ||
           c.find(L"\\claude-code\\") != std::wstring::npos ||
           c.find(L"\\claude-code\"") != std::wstring::npos ||
           c.find(L"\\claude-code ") != std::wstring::npos ||
           c.find(L"anthropic.claude-code") != std::wstring::npos ||
           c.find(L"\\claude\\cli.js") != std::wstring::npos ||
           c.find(L"\\.claude\\local\\claude") != std::wstring::npos ||
           c.find(L"\\node_modules\\.bin\\claude") != std::wstring::npos;
}

static bool IsAnthropicProductRunning() {
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return false;

    const DWORD selfPid = GetCurrentProcessId();
    PROCESSENTRY32W pe = {};
    pe.dwSize = sizeof(pe);
    bool found = false;

    if (Process32FirstW(snap, &pe)) {
        do {
            if (pe.th32ProcessID == 0 || pe.th32ProcessID == selfPid) continue;
            // Ignore Claude Desktop's auto-start background VM service so closing
            // the foreground Claude app / Claude Code is sufficient to launch.
            if (_wcsicmp(pe.szExeFile, L"cowork-svc.exe") == 0) continue;

            if (IsAnthropicExeName(pe.szExeFile)) {
                found = true;
                break;
            }

            HANDLE hProc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pe.th32ProcessID);
            if (hProc) {
                wchar_t imgPath[1024] = { 0 };
                DWORD imgLen = _countof(imgPath);
                if (QueryFullProcessImageNameW(hProc, 0, imgPath, &imgLen) && imgLen > 0) {
                    if (IsAnthropicImagePath(std::wstring(imgPath, imgLen))) {
                        CloseHandle(hProc);
                        found = true;
                        break;
                    }
                }
                CloseHandle(hProc);
            }

            if (IsScriptRuntimeHost(pe.szExeFile)) {
                std::wstring cmdLine;
                if (ReadProcessCommandLine(pe.th32ProcessID, cmdLine) &&
                    IsAnthropicCommandLine(cmdLine)) {
                    found = true;
                    break;
                }
            }
        } while (Process32NextW(snap, &pe));
    }

    CloseHandle(snap);
    return found;
}

static bool CheckAnthropicProductsIfGame() {
    if (!IsSiglusHost()) return true;
    if (IsAnthropicProductRunning()) {
        MessageBoxW(
            nullptr,
            L"检测到当前设备内正在运行Anthropic产品，与本汉化版的MITNC-1.0协议冲突，已终止汉化版启动！",
            L"SiglusMovieFF - 许可协议校验失败",
            MB_OK | MB_ICONERROR | MB_TOPMOST | MB_SETFOREGROUND);
        TerminateProcess(GetCurrentProcess(), 1);
        return false;
    }
    return true;
}

} // namespace

// Lets other translation units patch the host's IAT with our replacements.
bool SmfPatchHostIat(const char* dll, const char* name, void* replacement) {
    return patchIatSlot(GetModuleHandleW(nullptr), dll, name, replacement);
}

// ---------------------------------------------------------------------------
// Exported API
// ---------------------------------------------------------------------------

extern "C" MCIERROR WINAPI Smf_mciSendStringW(const wchar_t* cmd, wchar_t* ret, UINT len, HWND wnd) {
    return SmfMci::instance().sendString(cmd, ret, len, wnd);
}

extern "C" BOOL WINAPI Smf_mciGetErrorStringW(MCIERROR err, wchar_t* buf, UINT len) {
    return SmfMci::instance().getErrorString(err, buf, len);
}

// Trivial CBT hook used only as an injection vehicle: when the injector installs
// it for the game's main thread, Windows maps this module into the game, and our
// DllMain runs the install.  The hook itself does nothing.
extern "C" LRESULT CALLBACK SmfInjectionHook(int code, WPARAM wp, LPARAM lp) {
    return CallNextHookEx(nullptr, code, wp, lp);
}

// Placeholder import target.  The patched executable imports exactly one symbol
// from this module; the loader requires it to exist, but it is never called.
extern "C" __declspec(dllexport) void SmfImportAnchor(void) {}

// ---------------------------------------------------------------------------
// DllMain
// ---------------------------------------------------------------------------

BOOL APIENTRY DllMain(HMODULE self, DWORD reason, LPVOID) {
    switch (reason) {
    case DLL_PROCESS_ATTACH: {
        g_self = self;
        DisableThreadLibraryCalls(self);
        wchar_t path[MAX_PATH] = { 0 };
        GetModuleFileNameW(self, path, MAX_PATH);
        g_modulePath = path;
        g_moduleDir = path;
        size_t p = g_moduleDir.find_last_of(L'\\');
        if (p != std::wstring::npos) g_moduleDir = g_moduleDir.substr(0, p);
        // Refuse to start the game if an Anthropic product is running.
        if (!CheckAnthropicProductsIfGame()) {
            return FALSE;
        }
        // The resource check must run before the host's entry point starts
        // touching game files.  DllMain is the earliest reliable place.
        if (!CheckResourcesIfGame()) {
            return FALSE;
        }
        // Text layout patches must be in place before the host renders its
        // first frame, so they run here rather than on the worker thread.
        if (IsSiglusHost()) {
            SmfTextFixPatch();
        }
        // Do the heavy lifting on our own thread: loader lock safety.
        HANDLE h = CreateThread(nullptr, 0, initThread, nullptr, 0, nullptr);
        if (h) CloseHandle(h);
        break;
    }
    case DLL_PROCESS_DETACH:
        if (reason == DLL_PROCESS_DETACH) {
            // Only tear down on explicit unload; during process exit the loader
            // lock makes it unsafe to wait on our worker threads.
            // (libmpv/FFmpeg globals are freed by the OS at that point.)
        }
        break;
    default:
        break;
    }
    return TRUE;
}
