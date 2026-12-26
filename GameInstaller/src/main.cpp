#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <commctrl.h>
#include <objbase.h>
#include <shellapi.h>
#include <shlobj.h>
#include <shobjidl.h>
#include <wingdi.h>

#include "archive.h"
#include "resource.h"
#include "scanner.h"
#include "shortcut.h"
#include "uninstall_manifest.h"

#include <atomic>
#include <cmath>
#include <cstdio>
#include <cwchar>
#include <memory>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#pragma comment(lib, "comctl32.lib")
#pragma comment(lib, "msimg32.lib")

namespace {

using namespace abinst;

constexpr wchar_t kWndClass[] = L"AB1stBeatChsInstallerWnd";
constexpr wchar_t kAppTitle[] = L"《Angel Beats! -1st beat-》简体中文汉化补丁 安装程序";

constexpr int kClientW = 660;
constexpr int kClientH = 472;
constexpr int kHeaderH = 68;
constexpr int kFooterH = 54;
constexpr int kSidebarW = 190;

// Custom window messages
constexpr UINT WM_APP_SCAN_FOUND = WM_APP + 1;
constexpr UINT WM_APP_SCAN_PROGRESS = WM_APP + 2;
constexpr UINT WM_APP_SCAN_DONE = WM_APP + 3;
constexpr UINT WM_APP_EXTRACT_PROGRESS = WM_APP + 4;
constexpr UINT WM_APP_EXTRACT_DONE = WM_APP + 5;
constexpr UINT WM_APP_EXTRACT_RETRY = WM_APP + 6;

constexpr UINT_PTR kTimerManualDebounce = 1001;

// Control IDs
enum CtrlId {
    IDC_BTN_BACK = 1001,
    IDC_BTN_NEXT = 1002,
    IDC_BTN_CANCEL = 1003,
    IDC_STEP_LABEL = 1004,

    // Page 0: Welcome
    IDC_WEL_TITLE = 2001,
    IDC_WEL_BODY = 2002,
    IDC_WEL_HINT = 2003,

    // Page 1: License
    IDC_LIC_DESC = 2101,
    IDC_LIC_EDIT = 2102,
    IDC_LIC_AGREE = 2103,

    // Page 2: Select Dir
    IDC_DIR_RADIO_AUTO = 2201,
    IDC_DIR_RADIO_MANUAL = 2202,
    IDC_DIR_AUTO_WARN = 2203,
    IDC_DIR_AUTO_BTN = 2204,
    IDC_DIR_AUTO_STATUS = 2205,
    IDC_DIR_AUTO_PROG = 2206,
    IDC_DIR_AUTO_LIST = 2207,
    IDC_DIR_AUTO_SELECTED = 2208,

    IDC_DIR_MAN_DESC = 2221,
    IDC_DIR_MAN_EDIT = 2222,
    IDC_DIR_MAN_BROWSE = 2223,
    IDC_DIR_MAN_ADJUST = 2225,
    IDC_DIR_MAN_VERIFY = 2226,

    // Page 3: Installing
    IDC_INST_TARGET = 2301,
    IDC_INST_CURRENT = 2302,
    IDC_INST_PROG = 2303,
    IDC_INST_STATS = 2304,
    IDC_INST_LOG = 2305,

    // Page 4: Shortcuts
    IDC_SC_DESC = 2401,
    IDC_SC_DESKTOP = 2402,
    IDC_SC_STARTMENU = 2403,
    IDC_SC_TARGET_INFO = 2404,

    // Page 5: Finish
    IDC_FIN_TITLE = 2501,
    IDC_FIN_BODY = 2502,
    IDC_FIN_LAUNCH = 2503,
    IDC_FIN_HINT = 2504,
};

enum PageIndex {
    PAGE_WELCOME = 0,
    PAGE_LICENSE = 1,
    PAGE_SELECT_DIR = 2,
    PAGE_INSTALLING = 3,
    PAGE_SHORTCUTS = 4,
    PAGE_FINISH = 5,
    PAGE_COUNT = 6,
};

struct ScanProgressMsg {
    uint64_t scannedDirs = 0;
    std::wstring currentDir;
};

struct RetryRequest {
    std::wstring targetPath;
    uint32_t winErr = 0;
};

enum class VerifyTone {
    Neutral,
    Ok,
    Warn,
    Error,
};

struct AppState {
    HINSTANCE hInst = nullptr;
    HWND hWnd = nullptr;
    int dpi = 96;

    AbpkArchive archive;
    ResourceManifest manifest;

    // GDI resources
    HFONT fontTitle = nullptr;
    HFONT fontHeaderTitle = nullptr;
    HFONT fontNormal = nullptr;
    HFONT fontBold = nullptr;
    HFONT fontSmall = nullptr;
    HFONT fontMono = nullptr;
    HBRUSH brushWhite = nullptr;
    HBRUSH brushBg = nullptr;
    HBRUSH brushFooter = nullptr;
    HICON iconLarge = nullptr;
    HICON iconSmall = nullptr;
    HICON iconBanner = nullptr;

    // Wizard state
    PageIndex page = PAGE_WELCOME;
    bool licenseAgreed = false;
    bool modeAutoSearch = true;

    // Auto search state
    std::thread scanThread;
    std::atomic<bool> scanCancel{false};
    bool scanRunning = false;
    bool scanCompletedOnce = false;
    std::vector<std::wstring> autoFoundDirs;
    std::wstring autoSelectedDir;

    // Manual select state
    std::wstring manualDir;
    bool manualAdjustedFromInner = false;
    bool suppressEditChange = false;
    VerifyResult manualVerify;
    bool manualKeyOk = false;
    VerifyTone manualVerifyTone = VerifyTone::Neutral;

    // Installation state
    std::wstring finalTargetDir;
    std::thread extractThread;
    bool extractRunning = false;
    bool extractSuccess = false;
    bool debuggerFound = false;
    bool debuggerBackedUp = false;
    std::vector<BackupPair> debuggerBackups;
    std::vector<BackupPair> priorBackups;
    std::vector<std::wstring> priorShortcuts;
    std::vector<std::wstring> priorShortcutDirs;
    std::vector<std::wstring> createdShortcuts;
    std::vector<std::wstring> createdShortcutDirs;
    bool uninstallerReady = false;

    // Shortcut / Finish state
    bool desktopShortcutCreated = false;
    bool startMenuShortcutCreated = false;
    std::wstring shortcutNotes;

    // Persistent controls
    HWND hBtnBack = nullptr;
    HWND hBtnNext = nullptr;
    HWND hBtnCancel = nullptr;
    HWND hStepLabel = nullptr;

    // Page control groups
    std::vector<HWND> pageCtrls[PAGE_COUNT];

    // Individual control handles
    HWND hLicEdit = nullptr;
    HWND hLicAgree = nullptr;

    HWND hRadioAuto = nullptr;
    HWND hRadioManual = nullptr;
    HWND hAutoWarn = nullptr;
    HWND hAutoBtn = nullptr;
    HWND hAutoStatus = nullptr;
    HWND hAutoProg = nullptr;
    HWND hAutoList = nullptr;
    HWND hAutoSelected = nullptr;

    HWND hManDesc = nullptr;
    HWND hManEdit = nullptr;
    HWND hManBrowse = nullptr;
    HWND hManAdjust = nullptr;
    HWND hManVerify = nullptr;

    HWND hInstTarget = nullptr;
    HWND hInstCurrent = nullptr;
    HWND hInstProg = nullptr;
    HWND hInstStats = nullptr;
    HWND hInstLog = nullptr;

    HWND hScDesktop = nullptr;
    HWND hScStartMenu = nullptr;
    HWND hScTargetInfo = nullptr;

    HWND hFinBody = nullptr;
    HWND hFinLaunch = nullptr;

    int S(int px) const { return MulDiv(px, dpi, 96); }
};

AppState g_app;

int QuerySystemDpi(HWND hwnd) {
    using GetDpiForWindowFn = UINT(WINAPI*)(HWND);
    HMODULE user32 = GetModuleHandleW(L"user32.dll");
    if (user32 && hwnd) {
        auto fn = reinterpret_cast<GetDpiForWindowFn>(GetProcAddress(user32, "GetDpiForWindow"));
        if (fn) {
            UINT d = fn(hwnd);
            if (d >= 96) return static_cast<int>(d);
        }
    }
    HDC hdc = GetDC(nullptr);
    int d = hdc ? GetDeviceCaps(hdc, LOGPIXELSX) : 96;
    if (hdc) ReleaseDC(nullptr, hdc);
    return (d >= 96) ? d : 96;
}

HFONT CreateUiFont(int ptSize, int weight, const wchar_t* face) {
    int height = -MulDiv(ptSize, g_app.dpi, 72);
    return CreateFontW(height, 0, 0, 0, weight, FALSE, FALSE, FALSE,
                       DEFAULT_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                       CLEARTYPE_QUALITY, DEFAULT_PITCH | FF_DONTCARE, face);
}

std::wstring FormatMB(uint64_t bytes) {
    double mb = static_cast<double>(bytes) / (1024.0 * 1024.0);
    wchar_t buf[64];
    swprintf_s(buf, L"%.1f MB", mb);
    return buf;
}

std::wstring LoadLicenseTextFromResource(HINSTANCE hInst) {
    std::wstring header =
        L"《Angel Beats! -1st beat-》简体中文重编译汉化补丁\r\n"
        L"【在安装汉化补丁前，请确保您已经通过合法方式取得原版游戏本体！】\r\n"
        L"本项目自身原创的程序与文本基于 MIT + NO CLAUDE License（MITNC-1.0）协议发布。\r\n除协议第二条定义的受排除方外，您可在遵循该许可证的前提下自由使用、修改与二次分发。\r\n（https://github.com/the-shop/mitnc）\r\n"
        L"\r\n"
        L"【第三方组件声明：FFmpeg / GNU LGPLv3】\r\n"
        L"本补丁的 1st_beat\\SiglusMovieFF.dll 动态链接并随包分发未修改的 FFmpeg win32 共享库\r\n"
        L"（avcodec-61.dll / avformat-61.dll / avutil-59.dll / swscale-8.dll / swresample-5.dll），\r\n"
        L"FFmpeg Copyright (c) 2000-2025 the FFmpeg developers.\r\n\r\n"
        L"上述组件独立遵循 GNU LGPLv3 协议（不受 MITNC-1.0 附加条款限制）。对应源码获取方式与编译配置详见安装后的 THIRD_PARTY_NOTICES.md，完整协议见 licenses 下的 LGPL-3.0.txt 与 GPL-3.0.txt。\r\n"
        L"------------------------------------------------------------------------\r\n\r\n";

    HRSRC hr = FindResourceW(hInst, MAKEINTRESOURCEW(IDR_LICENSE_TEXT), RT_RCDATA);
    if (!hr) {
        return header + L"(无法加载内置 LICENSE 资源，请查阅项目根目录的 LICENSE 文件。)";
    }
    HGLOBAL hg = LoadResource(hInst, hr);
    DWORD sz = SizeofResource(hInst, hr);
    const char* raw = hg ? static_cast<const char*>(LockResource(hg)) : nullptr;
    if (!raw || sz == 0) {
        return header;
    }

    std::string utf8(raw, sz);
    std::wstring body = Utf8ToWide(utf8);
    // Normalize LF -> CRLF for Win32 multiline Edit control.
    std::wstring crlf;
    crlf.reserve(body.size() + body.size() / 16);
    for (size_t i = 0; i < body.size(); ++i) {
        if (body[i] == L'\r') {
            if (i + 1 < body.size() && body[i + 1] == L'\n') {
                ++i;
            }
            crlf += L"\r\n";
        } else if (body[i] == L'\n') {
            crlf += L"\r\n";
        } else {
            crlf.push_back(body[i]);
        }
    }
    return header + crlf;
}

void AppendInstallLog(const std::wstring& line) {
    if (!g_app.hInstLog) return;
    int len = GetWindowTextLengthW(g_app.hInstLog);
    SendMessageW(g_app.hInstLog, EM_SETSEL, len, len);
    std::wstring text = (len > 0 ? L"\r\n" : L"") + line;
    SendMessageW(g_app.hInstLog, EM_REPLACESEL, FALSE, reinterpret_cast<LPARAM>(text.c_str()));
}

void UpdateNavigationButtons();
void SwitchPage(PageIndex newPage);
void StopAutoScanSync();

void RefreshManualDirStatus(bool applyFoolproofRewrite) {
    wchar_t buf[1024] = {};
    GetWindowTextW(g_app.hManEdit, buf, _countof(buf));
    std::wstring raw = buf;

    bool adjusted = false;
    std::wstring norm = NormalizeSelectedGameDir(raw, &adjusted);

    if (applyFoolproofRewrite) {
        g_app.manualAdjustedFromInner = adjusted;
        if (adjusted && norm != raw) {
            g_app.suppressEditChange = true;
            SetWindowTextW(g_app.hManEdit, norm.c_str());
            g_app.suppressEditChange = false;
        }
    } else if (adjusted) {
        g_app.manualAdjustedFromInner = true;
    } else {
        g_app.manualAdjustedFromInner = false;
    }

    g_app.manualDir = norm;

    if (g_app.manualAdjustedFromInner) {
        std::wstring msg = L"提示：检测到您选择了内层 1st_beat 文件夹，已自动调整为外层游戏目录：\r\n" + norm;
        SetWindowTextW(g_app.hManAdjust, msg.c_str());
    } else {
        SetWindowTextW(g_app.hManAdjust, L"");
    }

    if (norm.empty()) {
        g_app.manualVerify = VerifyResult{};
        g_app.manualKeyOk = false;
        g_app.manualVerifyTone = VerifyTone::Neutral;
        SetWindowTextW(g_app.hManVerify, L"请点击“浏览...”选择原版游戏所在的文件夹。");
    } else {
        g_app.manualVerify = VerifyGameDir(norm, g_app.manifest);
        g_app.manualKeyOk = false;
        if (!g_app.manualVerify.dirExists) {
            g_app.manualVerifyTone = VerifyTone::Error;
            SetWindowTextW(g_app.hManVerify, L"× 指定的文件夹不存在，请重新选择。");
        } else if (g_app.manualVerify.isComplete()) {
            std::wstring keyErr;
            if (g_app.archive.checkKeyForGameDir(norm, keyErr)) {
                g_app.manualKeyOk = true;
                g_app.manualVerifyTone = VerifyTone::Ok;
                std::wstring okText = L"✓ 已验证为完整的原版游戏目录（全部 " +
                                      std::to_wstring(g_app.manualVerify.totalExpected) +
                                      L" 项原版资源完整，核心文件校验通过）。";
                SetWindowTextW(g_app.hManVerify, okText.c_str());
            } else {
                g_app.manualVerifyTone = VerifyTone::Error;
                SetWindowTextW(g_app.hManVerify, (L"× " + keyErr).c_str());
            }
        } else if (!g_app.manualVerify.has1stBeatDir) {
            g_app.manualVerifyTone = VerifyTone::Error;
            SetWindowTextW(g_app.hManVerify,
                           L"× 该目录下未找到 1st_beat 子文件夹，不是完整的原版游戏目录，无法安装。");
        } else {
            g_app.manualVerifyTone = VerifyTone::Error;
            std::wstring errText = L"× 该目录缺少 " +
                                   std::to_wstring(g_app.manualVerify.missingCount) + L" / " +
                                   std::to_wstring(g_app.manualVerify.totalExpected) +
                                   L" 个原版游戏资源文件，不是完整的原版游戏目录，无法安装。";
            SetWindowTextW(g_app.hManVerify, errText.c_str());
        }
    }

    InvalidateRect(g_app.hManAdjust, nullptr, TRUE);
    InvalidateRect(g_app.hManVerify, nullptr, TRUE);
    UpdateNavigationButtons();
}

void UpdateSelectDirModeVisibility() {
    bool isSelectPage = (g_app.page == PAGE_SELECT_DIR);
    bool showAuto = isSelectPage && g_app.modeAutoSearch;
    bool showMan = isSelectPage && !g_app.modeAutoSearch;

    HWND autoCtrls[] = {
        g_app.hAutoWarn, g_app.hAutoBtn, g_app.hAutoStatus,
        g_app.hAutoProg, g_app.hAutoList, g_app.hAutoSelected
    };
    for (HWND h : autoCtrls) {
        ShowWindow(h, showAuto ? SW_SHOW : SW_HIDE);
    }

    HWND manCtrls[] = {
        g_app.hManDesc, g_app.hManEdit, g_app.hManBrowse,
        g_app.hManAdjust, g_app.hManVerify
    };
    for (HWND h : manCtrls) {
        ShowWindow(h, showMan ? SW_SHOW : SW_HIDE);
    }

    if (showAuto) {
        ShowWindow(g_app.hAutoProg, g_app.scanRunning ? SW_SHOW : SW_HIDE);
    }
    UpdateNavigationButtons();
}

void StartAutoScan() {
    if (g_app.scanRunning) return;
    if (g_app.scanThread.joinable()) g_app.scanThread.join();

    g_app.autoFoundDirs.clear();
    g_app.autoSelectedDir.clear();
    SendMessageW(g_app.hAutoList, LB_RESETCONTENT, 0, 0);
    SetWindowTextW(g_app.hAutoSelected, L"当前已选安装目录：（尚未选择）");
    SetWindowTextW(g_app.hAutoStatus, L"正在扫描注册表与本地磁盘，请耐心等待...");
    SetWindowTextW(g_app.hAutoBtn, L"停止搜索");

    g_app.scanCancel.store(false);
    g_app.scanRunning = true;
    g_app.scanCompletedOnce = false;

    ShowWindow(g_app.hAutoProg, SW_SHOW);
    SendMessageW(g_app.hAutoProg, PBM_SETMARQUEE, TRUE, 30);
    EnableWindow(g_app.hRadioAuto, FALSE);
    EnableWindow(g_app.hRadioManual, FALSE);
    UpdateNavigationButtons();

    HWND hwnd = g_app.hWnd;
    g_app.scanThread = std::thread([hwnd]() {
        ScanForGameDirs(
            g_app.manifest,
            g_app.scanCancel,
            [hwnd](const std::wstring& foundDir) {
                std::wstring keyErr;
                if (!g_app.archive.checkKeyForGameDir(foundDir, keyErr)) {
                    return;
                }
                auto* payload = new std::wstring(foundDir);
                PostMessageW(hwnd, WM_APP_SCAN_FOUND, 0, reinterpret_cast<LPARAM>(payload));
            },
            [hwnd](uint64_t scannedDirs, const std::wstring& curDir) {
                auto* payload = new ScanProgressMsg{scannedDirs, curDir};
                PostMessageW(hwnd, WM_APP_SCAN_PROGRESS, 0, reinterpret_cast<LPARAM>(payload));
            });
        PostMessageW(hwnd, WM_APP_SCAN_DONE, 0, 0);
    });
}

void StopAutoScanAsync() {
    if (!g_app.scanRunning) return;
    g_app.scanCancel.store(true);
    SetWindowTextW(g_app.hAutoStatus, L"正在停止搜索...");
    EnableWindow(g_app.hAutoBtn, FALSE);
}

void StopAutoScanSync() {
    g_app.scanCancel.store(true);
    if (g_app.scanThread.joinable()) {
        g_app.scanThread.join();
    }
    g_app.scanRunning = false;
}

bool BrowseForFolderModern(HWND owner, const std::wstring& initialDir, std::wstring& outPath) {
    IFileOpenDialog* dlg = nullptr;
    HRESULT hr = CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER,
                                  IID_IFileOpenDialog, reinterpret_cast<void**>(&dlg));
    if (SUCCEEDED(hr) && dlg) {
        DWORD opts = 0;
        dlg->GetOptions(&opts);
        dlg->SetOptions(opts | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST);
        dlg->SetTitle(L"选择《Angel Beats! -1st beat-》原版游戏文件夹");

        if (!initialDir.empty()) {
            IShellItem* initItem = nullptr;
            if (SUCCEEDED(SHCreateItemFromParsingName(initialDir.c_str(), nullptr, IID_IShellItem,
                                                      reinterpret_cast<void**>(&initItem))) && initItem) {
                dlg->SetFolder(initItem);
                initItem->Release();
            }
        }

        hr = dlg->Show(owner);
        bool ok = false;
        if (SUCCEEDED(hr)) {
            IShellItem* item = nullptr;
            if (SUCCEEDED(dlg->GetResult(&item)) && item) {
                PWSTR path = nullptr;
                if (SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH, &path)) && path) {
                    outPath = path;
                    CoTaskMemFree(path);
                    ok = true;
                }
                item->Release();
            }
        }
        dlg->Release();
        return ok;
    }

    // Legacy fallback if IFileOpenDialog is unavailable.
    BROWSEINFOW bi = {};
    bi.hwndOwner = owner;
    bi.lpszTitle = L"请选择《Angel Beats! -1st beat-》原版游戏文件夹";
    bi.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE;
    PIDLIST_ABSOLUTE pidl = SHBrowseForFolderW(&bi);
    if (!pidl) return false;
    wchar_t path[MAX_PATH] = {};
    bool ok = SHGetPathFromIDListW(pidl, path) != FALSE;
    CoTaskMemFree(pidl);
    if (ok) outPath = path;
    return ok;
}

std::wstring MakeRelativeToBase(const std::wstring& baseDir, const std::wstring& fullPath) {
    std::wstring base = baseDir;
    while (base.size() > 3 && (base.back() == L'\\' || base.back() == L'/')) {
        base.pop_back();
    }
    std::wstring sep = (!base.empty() && base.back() == L'\\') ? L"" : L"\\";
    std::wstring prefix = base + sep;
    if (fullPath.size() > prefix.size() && _wcsnicmp(fullPath.c_str(), prefix.c_str(), prefix.size()) == 0) {
        return fullPath.substr(prefix.size());
    }
    return fullPath;
}

std::wstring GetUninstallerExePath(const std::wstring& targetDir) {
    std::wstring base = targetDir;
    while (base.size() > 3 && (base.back() == L'\\' || base.back() == L'/')) {
        base.pop_back();
    }
    std::wstring sep = (!base.empty() && base.back() == L'\\') ? L"" : L"\\";
    return base + sep + kUninstallerExeName;
}

bool SaveUninstallManifestForTarget(const std::wstring& targetDir,
                                    const std::vector<BackupPair>& priorBackups,
                                    const std::vector<BackupPair>& newBackups,
                                    const std::vector<std::wstring>& priorShortcuts,
                                    const std::vector<std::wstring>& newShortcuts,
                                    const std::vector<std::wstring>& priorShortcutDirs,
                                    const std::vector<std::wstring>& newShortcutDirs,
                                    std::wstring& outError) {
    UninstallManifest um;
    um.files.reserve(g_app.archive.entries().size() + 2);
    for (const AbpkEntry& e : g_app.archive.entries()) {
        if (_wcsicmp(e.relPathWide.c_str(), kUninstallerExeName) == 0) continue;
        um.files.push_back(e.relPathWide);
    }
    // Include GameLauncher runtime config file so uninstall removes it cleanly.
    um.files.push_back(L"glconfig.ini");
    um.files.push_back(L"1st_beat\\SiglusMovieFF.log");

    std::wstring base = targetDir;
    while (base.size() > 3 && (base.back() == L'\\' || base.back() == L'/')) {
        base.pop_back();
    }
    std::wstring sep = (!base.empty() && base.back() == L'\\') ? L"" : L"\\";

    for (const BackupPair& bp : priorBackups) {
        std::wstring bakFull = base + sep + bp.relBackupPath;
        std::wstring origFull = base + sep + bp.relOrigPath;
        DWORD bakAttr = GetFileAttributesW(bakFull.c_str());
        DWORD origAttr = GetFileAttributesW(origFull.c_str());
        if (bakAttr != INVALID_FILE_ATTRIBUTES && (bakAttr & FILE_ATTRIBUTE_DIRECTORY) == 0 &&
            origAttr == INVALID_FILE_ATTRIBUTES) {
            um.backups.push_back(bp);
        }
    }
    for (const BackupPair& bp : newBackups) {
        um.backups.push_back(bp);
    }

    for (const std::wstring& sc : priorShortcuts) {
        if (GetFileAttributesW(sc.c_str()) != INVALID_FILE_ATTRIBUTES) {
            um.shortcuts.push_back(sc);
        }
    }
    for (const std::wstring& sc : newShortcuts) {
        um.shortcuts.push_back(sc);
    }
    for (const std::wstring& d : priorShortcutDirs) {
        um.shortcutDirs.push_back(d);
    }
    for (const std::wstring& d : newShortcutDirs) {
        um.shortcutDirs.push_back(d);
    }

    return WriteUninstallManifestToExe(GetUninstallerExePath(targetDir), um, outError);
}

void StartExtraction() {
    if (g_app.extractRunning) return;
    if (g_app.extractThread.joinable()) g_app.extractThread.join();

    VerifyResult preCheck = VerifyGameDir(g_app.finalTargetDir, g_app.manifest);
    std::wstring keyErr;
    if (!preCheck.isComplete() || !g_app.archive.verifyAndSetKeyFromGameDir(g_app.finalTargetDir, keyErr)) {
        std::wstring msg = !preCheck.isComplete()
            ? L"所选目录不包含完整的原版《Angel Beats! -1st beat-》游戏文件，已阻止释放汉化补丁。"
            : (keyErr + L"\n\n已阻止释放汉化补丁。");
        MessageBoxW(g_app.hWnd, msg.c_str(), kAppTitle, MB_OK | MB_ICONERROR);
        SwitchPage(PAGE_SELECT_DIR);
        return;
    }

    g_app.extractRunning = true;
    g_app.extractSuccess = false;
    g_app.debuggerFound = false;
    g_app.debuggerBackedUp = false;
    g_app.debuggerBackups.clear();
    g_app.priorBackups.clear();
    g_app.priorShortcuts.clear();
    g_app.priorShortcutDirs.clear();
    g_app.createdShortcuts.clear();
    g_app.createdShortcutDirs.clear();
    g_app.uninstallerReady = false;

    // If re-installing over an existing patch, preserve prior backup/shortcut records.
    {
        UninstallManifest prevManifest;
        std::wstring prevErr;
        if (ReadUninstallManifestFromExe(GetUninstallerExePath(g_app.finalTargetDir), prevManifest, prevErr)) {
            g_app.priorBackups = std::move(prevManifest.backups);
            g_app.priorShortcuts = std::move(prevManifest.shortcuts);
            g_app.priorShortcutDirs = std::move(prevManifest.shortcutDirs);
        }
    }

    SetWindowTextW(g_app.hInstTarget, (L"安装目录：" + g_app.finalTargetDir).c_str());
    SetWindowTextW(g_app.hInstCurrent, L"正在准备释放汉化补丁文件...");
    SetWindowTextW(g_app.hInstStats, L"0.0%");
    SendMessageW(g_app.hInstProg, PBM_SETRANGE32, 0, 1000);
    SendMessageW(g_app.hInstProg, PBM_SETPOS, 0, 0);
    SetWindowTextW(g_app.hInstLog, L"");

    AppendInstallLog(L"目标游戏目录：" + g_app.finalTargetDir);
    AppendInstallLog(L"即将释放 " + std::to_wstring(g_app.archive.entries().size()) +
                     L" 个补丁文件（总计 " + FormatMB(g_app.archive.totalRawBytes()) + L"）...");

    UpdateNavigationButtons();

    HWND hwnd = g_app.hWnd;
    std::wstring targetDir = g_app.finalTargetDir;

    g_app.extractThread = std::thread([hwnd, targetDir]() {
        std::wstring err;
        bool ok = g_app.archive.extractAll(
            targetDir,
            [hwnd](const ExtractProgress& p) -> bool {
                auto* copy = new ExtractProgress(p);
                PostMessageW(hwnd, WM_APP_EXTRACT_PROGRESS, 0, reinterpret_cast<LPARAM>(copy));
                return true;
            },
            [hwnd](const std::wstring& path, uint32_t winErr) -> bool {
                RetryRequest req{path, winErr};
                LRESULT res = SendMessageW(hwnd, WM_APP_EXTRACT_RETRY, 0, reinterpret_cast<LPARAM>(&req));
                return res == IDRETRY;
            },
            err);

        auto* errCopy = ok ? nullptr : new std::wstring(err);
        PostMessageW(hwnd, WM_APP_EXTRACT_DONE, ok ? 1 : 0, reinterpret_cast<LPARAM>(errCopy));
    });
}

void UpdateFinishSummary() {
    std::wstring summary = L"《Angel Beats! -1st beat-》简体中文汉化补丁已成功安装！\r\n\r\n";
    summary += L"安装位置：\r\n" + g_app.finalTargetDir + L"\r\n\r\n";

    summary += L"快捷方式：";
    if (g_app.desktopShortcutCreated && g_app.startMenuShortcutCreated) {
        summary += L"已创建桌面快捷方式和开始菜单快捷方式。\r\n";
    } else if (g_app.desktopShortcutCreated) {
        summary += L"已创建桌面快捷方式。\r\n";
    } else if (g_app.startMenuShortcutCreated) {
        summary += L"已创建开始菜单快捷方式。\r\n";
    } else {
        summary += L"未创建快捷方式。\r\n";
    }

    if (g_app.debuggerFound) {
        summary += g_app.debuggerBackedUp
            ? L"调试文件处理：已将可能冲突的 SiglusDebugger3.dll 备份并重命名为 .bak 文件。\r\n"
            : L"调试文件处理：已保留原目录中的 SiglusDebugger3.dll。\r\n";
    }

    summary += L"\r\n您可以通过桌面的快捷方式或游戏目录内的 GameLauncher.exe 启动汉化版游戏。";
    if (g_app.uninstallerReady) {
        summary += L"\r\n如需卸载汉化补丁，可运行游戏目录内的 Uninstall_CHS.exe。";
    }
    SetWindowTextW(g_app.hFinBody, summary.c_str());
}

void UpdateNavigationButtons() {
    wchar_t stepBuf[64];
    swprintf_s(stepBuf, L"步骤 %d / %d", static_cast<int>(g_app.page) + 1, static_cast<int>(PAGE_COUNT));
    SetWindowTextW(g_app.hStepLabel, stepBuf);

    switch (g_app.page) {
    case PAGE_WELCOME:
        EnableWindow(g_app.hBtnBack, FALSE);
        SetWindowTextW(g_app.hBtnNext, L"下一步 >");
        EnableWindow(g_app.hBtnNext, TRUE);
        EnableWindow(g_app.hBtnCancel, TRUE);
        break;
    case PAGE_LICENSE:
        EnableWindow(g_app.hBtnBack, TRUE);
        SetWindowTextW(g_app.hBtnNext, L"下一步 >");
        EnableWindow(g_app.hBtnNext, g_app.licenseAgreed ? TRUE : FALSE);
        EnableWindow(g_app.hBtnCancel, TRUE);
        break;
    case PAGE_SELECT_DIR: {
        EnableWindow(g_app.hBtnBack, g_app.scanRunning ? FALSE : TRUE);
        SetWindowTextW(g_app.hBtnNext, L"开始安装 >");
        bool canNext = false;
        if (!g_app.scanRunning) {
            if (g_app.modeAutoSearch) {
                canNext = !g_app.autoSelectedDir.empty();
            } else {
                canNext = !g_app.manualDir.empty() && g_app.manualVerify.isComplete() && g_app.manualKeyOk;
            }
        }
        EnableWindow(g_app.hBtnNext, canNext ? TRUE : FALSE);
        EnableWindow(g_app.hBtnCancel, TRUE);
        break;
    }
    case PAGE_INSTALLING:
        EnableWindow(g_app.hBtnBack, FALSE);
        SetWindowTextW(g_app.hBtnNext, L"下一步 >");
        EnableWindow(g_app.hBtnNext, FALSE);
        EnableWindow(g_app.hBtnCancel, FALSE);
        break;
    case PAGE_SHORTCUTS:
        EnableWindow(g_app.hBtnBack, FALSE);
        SetWindowTextW(g_app.hBtnNext, L"下一步 >");
        EnableWindow(g_app.hBtnNext, TRUE);
        EnableWindow(g_app.hBtnCancel, FALSE);
        break;
    case PAGE_FINISH:
        EnableWindow(g_app.hBtnBack, FALSE);
        SetWindowTextW(g_app.hBtnNext, L"完成");
        EnableWindow(g_app.hBtnNext, TRUE);
        EnableWindow(g_app.hBtnCancel, FALSE);
        break;
    default:
        break;
    }
}

void SwitchPage(PageIndex newPage) {
    g_app.page = newPage;
    for (int p = 0; p < PAGE_COUNT; ++p) {
        int cmd = (p == static_cast<int>(newPage)) ? SW_SHOW : SW_HIDE;
        for (HWND h : g_app.pageCtrls[p]) {
            ShowWindow(h, cmd);
        }
    }

    if (newPage == PAGE_SELECT_DIR) {
        UpdateSelectDirModeVisibility();
    } else if (newPage == PAGE_SHORTCUTS) {
        std::wstring info = L"快捷方式指向程序：" + g_app.finalTargetDir + L"\\GameLauncher.exe";
        SetWindowTextW(g_app.hScTargetInfo, info.c_str());
    } else if (newPage == PAGE_FINISH) {
        UpdateFinishSummary();
    }

    UpdateNavigationButtons();
    InvalidateRect(g_app.hWnd, nullptr, TRUE);
}

void HandleNextClick() {
    switch (g_app.page) {
    case PAGE_WELCOME:
        SwitchPage(PAGE_LICENSE);
        break;

    case PAGE_LICENSE:
        if (!g_app.licenseAgreed) return;
        SwitchPage(PAGE_SELECT_DIR);
        break;

    case PAGE_SELECT_DIR: {
        if (g_app.scanRunning) return;
        std::wstring chosen;
        VerifyResult verifyRes;
        if (g_app.modeAutoSearch) {
            chosen = g_app.autoSelectedDir;
            if (chosen.empty()) {
                MessageBoxW(g_app.hWnd, L"请先在搜索结果列表中选择一个原版游戏目录。", kAppTitle,
                            MB_OK | MB_ICONINFORMATION);
                return;
            }
            verifyRes = VerifyGameDir(chosen, g_app.manifest);
        } else {
            // Re-apply fool-proof check right before installing.
            RefreshManualDirStatus(true);
            chosen = g_app.manualDir;
            verifyRes = g_app.manualVerify;
            if (chosen.empty() || !verifyRes.dirExists) {
                MessageBoxW(g_app.hWnd, L"所选目录无效或不存在，请重新选择原版游戏文件夹。", kAppTitle,
                            MB_OK | MB_ICONWARNING);
                return;
            }
        }

        if (!verifyRes.isComplete()) {
            std::wstring msg = L"检测到所选目录：\n" + chosen + L"\n\n";
            if (!verifyRes.dirExists) {
                msg += L"该目录不存在或已无法访问。\n";
            } else if (!verifyRes.has1stBeatDir) {
                msg += L"该目录下未发现 1st_beat 文件夹，不是原版《Angel Beats! -1st beat-》游戏目录。\n";
            } else {
                msg += L"该目录缺少 " + std::to_wstring(verifyRes.missingCount) + L" / " +
                       std::to_wstring(verifyRes.totalExpected) +
                       L" 个原版游戏资源文件。\n";
            }
            msg += L"\n必须选择包含完整原版游戏的文件夹，否则无法释放汉化补丁文件。请重新选择正确的原版游戏目录。";
            MessageBoxW(g_app.hWnd, msg.c_str(), L"原版游戏目录校验失败",
                        MB_OK | MB_ICONERROR);
            return;
        }

        std::wstring keyErr;
        if (!g_app.archive.verifyAndSetKeyFromGameDir(chosen, keyErr)) {
            std::wstring msg = L"检测到所选目录：\n" + chosen + L"\n\n" + keyErr +
                               L"\n\n请确认选择的是完整、未损坏的原版《Angel Beats! -1st beat-》游戏目录。";
            MessageBoxW(g_app.hWnd, msg.c_str(), L"原版游戏核心文件校验失败",
                        MB_OK | MB_ICONERROR);
            return;
        }

        g_app.finalTargetDir = chosen;
        SwitchPage(PAGE_INSTALLING);
        StartExtraction();
        break;
    }

    case PAGE_SHORTCUTS: {
        bool makeDesktop = (SendMessageW(g_app.hScDesktop, BM_GETCHECK, 0, 0) == BST_CHECKED);
        bool makeStartMenu = (SendMessageW(g_app.hScStartMenu, BM_GETCHECK, 0, 0) == BST_CHECKED);

        g_app.desktopShortcutCreated = false;
        g_app.startMenuShortcutCreated = false;
        g_app.createdShortcuts.clear();
        g_app.createdShortcutDirs.clear();
        std::wstring errors;

        if (makeDesktop) {
            std::wstring created, err;
            if (CreateDesktopGameShortcut(g_app.finalTargetDir, created, err)) {
                g_app.desktopShortcutCreated = true;
                g_app.createdShortcuts.push_back(created);
            } else {
                errors += L"创建桌面快捷方式失败：" + err + L"\n";
            }
        }
        if (makeStartMenu) {
            std::wstring created, err;
            if (CreateStartMenuGameShortcut(g_app.finalTargetDir, created, err)) {
                g_app.startMenuShortcutCreated = true;
                g_app.createdShortcuts.push_back(created);
                size_t slash = created.find_last_of(L"\\/");
                if (slash != std::wstring::npos) {
                    g_app.createdShortcutDirs.push_back(created.substr(0, slash));
                }
            } else {
                errors += L"创建开始菜单快捷方式失败：" + err + L"\n";
            }

            if (g_app.uninstallerReady) {
                std::wstring uninstLnk, uninstFolder, uninstErr;
                if (CreateStartMenuUninstallShortcut(g_app.finalTargetDir, uninstLnk, uninstFolder, uninstErr)) {
                    g_app.createdShortcuts.push_back(uninstLnk);
                    g_app.createdShortcutDirs.push_back(uninstFolder);
                } else {
                    errors += L"创建开始菜单卸载快捷方式失败：" + uninstErr + L"\n";
                }
            }
        }

        if (g_app.uninstallerReady && !g_app.createdShortcuts.empty()) {
            std::wstring manifestErr;
            SaveUninstallManifestForTarget(
                g_app.finalTargetDir,
                g_app.priorBackups,
                g_app.debuggerBackups,
                g_app.priorShortcuts,
                g_app.createdShortcuts,
                g_app.priorShortcutDirs,
                g_app.createdShortcutDirs,
                manifestErr);
        }

        if (!errors.empty()) {
            MessageBoxW(g_app.hWnd, errors.c_str(), L"快捷方式创建提示", MB_OK | MB_ICONWARNING);
        }
        SwitchPage(PAGE_FINISH);
        break;
    }

    case PAGE_FINISH: {
        bool launchNow = (SendMessageW(g_app.hFinLaunch, BM_GETCHECK, 0, 0) == BST_CHECKED);
        if (launchNow && !g_app.finalTargetDir.empty()) {
            std::wstring launcher = g_app.finalTargetDir + L"\\GameLauncher.exe";
            ShellExecuteW(nullptr, L"open", launcher.c_str(), nullptr,
                          g_app.finalTargetDir.c_str(), SW_SHOWNORMAL);
        }
        DestroyWindow(g_app.hWnd);
        break;
    }

    default:
        break;
    }
}

void HandleBackClick() {
    if (g_app.page == PAGE_LICENSE) {
        SwitchPage(PAGE_WELCOME);
    } else if (g_app.page == PAGE_SELECT_DIR && !g_app.scanRunning) {
        SwitchPage(PAGE_LICENSE);
    }
}

void HandleCancelClick() {
    if (g_app.extractRunning) return;
    if (g_app.page == PAGE_FINISH) {
        DestroyWindow(g_app.hWnd);
        return;
    }
    int ans = MessageBoxW(g_app.hWnd, L"确定要退出汉化补丁安装向导吗？", kAppTitle,
                          MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2);
    if (ans == IDYES) {
        StopAutoScanSync();
        DestroyWindow(g_app.hWnd);
    }
}

HWND AddCtrl(PageIndex page, const wchar_t* cls, const wchar_t* text,
             DWORD style, DWORD exStyle, int x, int y, int w, int h,
             int id, HFONT font) {
    HWND ctrl = CreateWindowExW(exStyle, cls, text, style | WS_CHILD,
                                g_app.S(x), g_app.S(y), g_app.S(w), g_app.S(h),
                                g_app.hWnd, reinterpret_cast<HMENU>(static_cast<INT_PTR>(id)),
                                g_app.hInst, nullptr);
    if (ctrl && font) {
        SendMessageW(ctrl, WM_SETFONT, reinterpret_cast<WPARAM>(font), FALSE);
    }
    if (page < PAGE_COUNT && ctrl) {
        g_app.pageCtrls[page].push_back(ctrl);
    }
    return ctrl;
}

void CreateAllControls() {
    // Persistent footer buttons
    g_app.hStepLabel = CreateWindowExW(0, L"STATIC", L"步骤 1 / 6",
                                       WS_CHILD | WS_VISIBLE | SS_LEFT,
                                       g_app.S(20), g_app.S(kClientH - 35), g_app.S(140), g_app.S(22),
                                       g_app.hWnd, reinterpret_cast<HMENU>(IDC_STEP_LABEL), g_app.hInst, nullptr);
    SendMessageW(g_app.hStepLabel, WM_SETFONT, reinterpret_cast<WPARAM>(g_app.fontSmall), FALSE);

    g_app.hBtnBack = CreateWindowExW(0, L"BUTTON", L"< 上一步",
                                     WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
                                     g_app.S(342), g_app.S(kClientH - 41), g_app.S(94), g_app.S(30),
                                     g_app.hWnd, reinterpret_cast<HMENU>(IDC_BTN_BACK), g_app.hInst, nullptr);
    SendMessageW(g_app.hBtnBack, WM_SETFONT, reinterpret_cast<WPARAM>(g_app.fontNormal), FALSE);

    g_app.hBtnNext = CreateWindowExW(0, L"BUTTON", L"下一步 >",
                                     WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON,
                                     g_app.S(446), g_app.S(kClientH - 41), g_app.S(102), g_app.S(30),
                                     g_app.hWnd, reinterpret_cast<HMENU>(IDC_BTN_NEXT), g_app.hInst, nullptr);
    SendMessageW(g_app.hBtnNext, WM_SETFONT, reinterpret_cast<WPARAM>(g_app.fontNormal), FALSE);

    g_app.hBtnCancel = CreateWindowExW(0, L"BUTTON", L"取消",
                                       WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
                                       g_app.S(558), g_app.S(kClientH - 41), g_app.S(82), g_app.S(30),
                                       g_app.hWnd, reinterpret_cast<HMENU>(IDC_BTN_CANCEL), g_app.hInst, nullptr);
    SendMessageW(g_app.hBtnCancel, WM_SETFONT, reinterpret_cast<WPARAM>(g_app.fontNormal), FALSE);

    // -------------------- Page 0: Welcome --------------------
    AddCtrl(PAGE_WELCOME, L"STATIC",
            L"欢迎使用《Angel Beats! -1st beat-》\r\n简体中文汉化补丁安装向导",
            SS_LEFT, 0, kSidebarW + 24, 28, kClientW - kSidebarW - 44, 56,
            IDC_WEL_TITLE, g_app.fontTitle);

    AddCtrl(PAGE_WELCOME, L"STATIC",
            L"本安装程序将把《Angel Beats! -1st beat-》重编译简体中文汉化补丁安装至您的原版游戏目录。\r\n\r\n"
            L"安装前注意事项：\r\n"
            L"  1. 请确认电脑中已安装完整的原版《Angel Beats! -1st beat-》游戏。\r\n"
            L"  2. 若当前正在运行游戏或启动器，请先关闭后再进行安装。",
            SS_LEFT, 0, kSidebarW + 24, 102, kClientW - kSidebarW - 44, 240,
            IDC_WEL_BODY, g_app.fontNormal);

    AddCtrl(PAGE_WELCOME, L"STATIC",
            L"点击“下一步”继续安装，或点击“取消”退出安装向导。",
            SS_LEFT, 0, kSidebarW + 24, 372, kClientW - kSidebarW - 44, 24,
            IDC_WEL_HINT, g_app.fontSmall);

    // -------------------- Page 1: License --------------------
    AddCtrl(PAGE_LICENSE, L"STATIC",
            L"请仔细阅读以下 MITNC-1.0 许可协议条款及第三方组件（FFmpeg LGPLv3）声明：",
            SS_LEFT, 0, 22, kHeaderH + 12, kClientW - 44, 20,
            IDC_LIC_DESC, g_app.fontNormal);

    g_app.hLicEdit = AddCtrl(PAGE_LICENSE, L"EDIT", L"",
                             WS_VSCROLL | WS_BORDER | WS_TABSTOP | ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL,
                             0, 22, kHeaderH + 38, kClientW - 44, 254,
                             IDC_LIC_EDIT, g_app.fontMono);
    SendMessageW(g_app.hLicEdit, EM_SETLIMITTEXT, 256 * 1024, 0);
    std::wstring licText = LoadLicenseTextFromResource(g_app.hInst);
    SetWindowTextW(g_app.hLicEdit, licText.c_str());

    g_app.hLicAgree = AddCtrl(PAGE_LICENSE, L"BUTTON",
                              L"我已阅读并接受上述 MITNC-1.0 许可协议中的全部条款(&A)",
                              WS_TABSTOP | BS_AUTOCHECKBOX, 0, 22, kHeaderH + 302, kClientW - 44, 26,
                              IDC_LIC_AGREE, g_app.fontBold);

    // -------------------- Page 2: Select Dir --------------------
    g_app.hRadioAuto = AddCtrl(PAGE_SELECT_DIR, L"BUTTON",
                               L"自动搜索原版游戏文件夹（提示：全盘搜索耗时较长）",
                               WS_GROUP | WS_TABSTOP | BS_AUTORADIOBUTTON,
                               0, 22, kHeaderH + 12, kClientW - 44, 24,
                               IDC_DIR_RADIO_AUTO, g_app.fontBold);
    g_app.hRadioManual = AddCtrl(PAGE_SELECT_DIR, L"BUTTON",
                                 L"手动选择原版游戏文件夹",
                                 WS_TABSTOP | BS_AUTORADIOBUTTON,
                                 0, 22, kHeaderH + 40, kClientW - 44, 24,
                                 IDC_DIR_RADIO_MANUAL, g_app.fontBold);
    SendMessageW(g_app.hRadioAuto, BM_SETCHECK, BST_CHECKED, 0);

    // Auto branch controls
    g_app.hAutoWarn = AddCtrl(PAGE_SELECT_DIR, L"STATIC",
                              L"⚠ 提示：自动搜索将在本机磁盘中查找并逐一核验全部原版资源文件，搜索耗时可能较长，请耐心等待。若您已知游戏位置，可直接切换到“手动选择”。",
                              SS_LEFT, 0, 24, kHeaderH + 72, kClientW - 48, 36,
                              IDC_DIR_AUTO_WARN, g_app.fontSmall);

    g_app.hAutoBtn = AddCtrl(PAGE_SELECT_DIR, L"BUTTON", L"开始自动搜索",
                             WS_TABSTOP | BS_PUSHBUTTON, 0, 24, kHeaderH + 114, 120, 28,
                             IDC_DIR_AUTO_BTN, g_app.fontNormal);

    g_app.hAutoStatus = AddCtrl(PAGE_SELECT_DIR, L"STATIC",
                                L"点击左侧“开始自动搜索”查找电脑内资源完整的原版游戏目录。",
                                SS_LEFT | SS_PATHELLIPSIS, 0, 156, kHeaderH + 120, kClientW - 180, 20,
                                IDC_DIR_AUTO_STATUS, g_app.fontSmall);

    g_app.hAutoProg = AddCtrl(PAGE_SELECT_DIR, PROGRESS_CLASSW, L"",
                              PBS_MARQUEE, 0, 24, kHeaderH + 148, kClientW - 48, 12,
                              IDC_DIR_AUTO_PROG, nullptr);

    g_app.hAutoList = AddCtrl(PAGE_SELECT_DIR, L"LISTBOX", L"",
                              WS_BORDER | WS_VSCROLL | WS_HSCROLL | WS_TABSTOP | LBS_NOTIFY | LBS_NOINTEGRALHEIGHT,
                              0, 24, kHeaderH + 168, kClientW - 48, 124,
                              IDC_DIR_AUTO_LIST, g_app.fontNormal);

    g_app.hAutoSelected = AddCtrl(PAGE_SELECT_DIR, L"STATIC",
                                  L"当前已选安装目录：（请在上方搜索结果列表中选择）",
                                  SS_LEFT | SS_PATHELLIPSIS, 0, 24, kHeaderH + 300, kClientW - 48, 22,
                                  IDC_DIR_AUTO_SELECTED, g_app.fontBold);

    // Manual branch controls
    g_app.hManDesc = AddCtrl(PAGE_SELECT_DIR, L"STATIC",
                             L"请选择已安装完整原版《Angel Beats! -1st beat-》的游戏目录：",
                             SS_LEFT, 0, 24, kHeaderH + 82, kClientW - 48, 22,
                             IDC_DIR_MAN_DESC, g_app.fontNormal);

    g_app.hManEdit = AddCtrl(PAGE_SELECT_DIR, L"EDIT", L"",
                             WS_BORDER | WS_TABSTOP | ES_AUTOHSCROLL,
                             0, 24, kHeaderH + 110, kClientW - 150, 28,
                             IDC_DIR_MAN_EDIT, g_app.fontNormal);

    g_app.hManBrowse = AddCtrl(PAGE_SELECT_DIR, L"BUTTON", L"浏览(&B)...",
                               WS_TABSTOP | BS_PUSHBUTTON, 0, kClientW - 118, kHeaderH + 110, 94, 28,
                               IDC_DIR_MAN_BROWSE, g_app.fontNormal);

    g_app.hManAdjust = AddCtrl(PAGE_SELECT_DIR, L"STATIC", L"",
                               SS_LEFT, 0, 24, kHeaderH + 150, kClientW - 48, 42,
                               IDC_DIR_MAN_ADJUST, g_app.fontSmall);

    g_app.hManVerify = AddCtrl(PAGE_SELECT_DIR, L"STATIC",
                               L"请点击“浏览...”选择原版游戏所在的文件夹。",
                               SS_LEFT, 0, 24, kHeaderH + 202, kClientW - 48, 48,
                               IDC_DIR_MAN_VERIFY, g_app.fontBold);

    // -------------------- Page 3: Installing --------------------
    g_app.hInstTarget = AddCtrl(PAGE_INSTALLING, L"STATIC", L"安装目录：",
                                SS_LEFT | SS_PATHELLIPSIS, 0, 22, kHeaderH + 16, kClientW - 44, 22,
                                IDC_INST_TARGET, g_app.fontBold);

    g_app.hInstCurrent = AddCtrl(PAGE_INSTALLING, L"STATIC", L"准备释放文件...",
                                 SS_LEFT | SS_PATHELLIPSIS, 0, 22, kHeaderH + 46, kClientW - 44, 20,
                                 IDC_INST_CURRENT, g_app.fontNormal);

    g_app.hInstProg = AddCtrl(PAGE_INSTALLING, PROGRESS_CLASSW, L"",
                              PBS_SMOOTH, 0, 22, kHeaderH + 74, kClientW - 44, 24,
                              IDC_INST_PROG, nullptr);

    g_app.hInstStats = AddCtrl(PAGE_INSTALLING, L"STATIC", L"0.0%",
                               SS_RIGHT, 0, 22, kHeaderH + 104, kClientW - 44, 20,
                               IDC_INST_STATS, g_app.fontSmall);

    g_app.hInstLog = AddCtrl(PAGE_INSTALLING, L"EDIT", L"",
                             WS_BORDER | WS_VSCROLL | ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL,
                             0, 22, kHeaderH + 132, kClientW - 44, 194,
                             IDC_INST_LOG, g_app.fontMono);

    // -------------------- Page 4: Shortcuts --------------------
    AddCtrl(PAGE_SHORTCUTS, L"STATIC",
            L"汉化补丁文件已全部释放至游戏目录。\r\n\r\n"
            L"本汉化补丁对应的游戏启动程序为 GameLauncher.exe。\r\n"
            L"请选择是否为您创建启动快捷方式：",
            SS_LEFT, 0, 24, kHeaderH + 22, kClientW - 48, 72,
            IDC_SC_DESC, g_app.fontNormal);

    g_app.hScDesktop = AddCtrl(PAGE_SHORTCUTS, L"BUTTON",
                               L"创建桌面快捷方式（Angel Beats! -1st beat- 简体中文版）",
                               WS_TABSTOP | BS_AUTOCHECKBOX, 0, 36, kHeaderH + 112, kClientW - 72, 28,
                               IDC_SC_DESKTOP, g_app.fontBold);
    SendMessageW(g_app.hScDesktop, BM_SETCHECK, BST_CHECKED, 0);

    g_app.hScStartMenu = AddCtrl(PAGE_SHORTCUTS, L"BUTTON",
                                 L"创建开始菜单快捷方式（开始菜单 → Angel Beats! -1st beat-）",
                                 WS_TABSTOP | BS_AUTOCHECKBOX, 0, 36, kHeaderH + 152, kClientW - 72, 28,
                                 IDC_SC_STARTMENU, g_app.fontBold);
    SendMessageW(g_app.hScStartMenu, BM_SETCHECK, BST_CHECKED, 0);

    g_app.hScTargetInfo = AddCtrl(PAGE_SHORTCUTS, L"STATIC", L"",
                                  SS_LEFT | SS_PATHELLIPSIS, 0, 24, kHeaderH + 216, kClientW - 48, 36,
                                  IDC_SC_TARGET_INFO, g_app.fontSmall);

    // -------------------- Page 5: Finish --------------------
    AddCtrl(PAGE_FINISH, L"STATIC", L"安装已完成",
            SS_LEFT, 0, kSidebarW + 24, 30, kClientW - kSidebarW - 44, 34,
            IDC_FIN_TITLE, g_app.fontTitle);

    g_app.hFinBody = AddCtrl(PAGE_FINISH, L"STATIC", L"",
                             SS_LEFT, 0, kSidebarW + 24, 78, kClientW - kSidebarW - 44, 210,
                             IDC_FIN_BODY, g_app.fontNormal);

    g_app.hFinLaunch = AddCtrl(PAGE_FINISH, L"BUTTON",
                               L"立即启动游戏启动器（GameLauncher.exe）",
                               WS_TABSTOP | BS_AUTOCHECKBOX, 0, kSidebarW + 24, 306, kClientW - kSidebarW - 44, 26,
                               IDC_FIN_LAUNCH, g_app.fontBold);
    SendMessageW(g_app.hFinLaunch, BM_SETCHECK, BST_CHECKED, 0);

    AddCtrl(PAGE_FINISH, L"STATIC", L"点击“完成”关闭安装向导。",
            SS_LEFT, 0, kSidebarW + 24, 372, kClientW - kSidebarW - 44, 24,
            IDC_FIN_HINT, g_app.fontSmall);
}

void PaintSidebar(HDC hdc, int contentH) {
    int sw = g_app.S(kSidebarW);

    TRIVERTEX v[2] = {};
    v[0].x = 0;
    v[0].y = 0;
    v[0].Red = 0x1600;
    v[0].Green = 0x3D00;
    v[0].Blue = 0x7300;
    v[0].Alpha = 0;

    v[1].x = sw;
    v[1].y = contentH;
    v[1].Red = 0x3800;
    v[1].Green = 0x7C00;
    v[1].Blue = 0xC400;
    v[1].Alpha = 0;

    GRADIENT_RECT gr = {0, 1};
    GradientFill(hdc, v, 2, &gr, 1, GRADIENT_FILL_RECT_V);

    // Draw large installer icon centered near top
    int iconSz = g_app.S(96);
    if (g_app.iconLarge) {
        DrawIconEx(hdc, (sw - iconSz) / 2, g_app.S(46), g_app.iconLarge,
                   iconSz, iconSz, 0, nullptr, DI_NORMAL);
    }

    // Subtle divider line
    HPEN pen = CreatePen(PS_SOLID, 1, RGB(140, 190, 240));
    HGDIOBJ oldPen = SelectObject(hdc, pen);
    MoveToEx(hdc, g_app.S(28), g_app.S(164), nullptr);
    LineTo(hdc, sw - g_app.S(28), g_app.S(164));
    SelectObject(hdc, oldPen);
    DeleteObject(pen);

    SetBkMode(hdc, TRANSPARENT);
    SetTextColor(hdc, RGB(255, 255, 255));

    HGDIOBJ oldFont = SelectObject(hdc, g_app.fontHeaderTitle);
    RECT rcTitle = {g_app.S(12), g_app.S(182), sw - g_app.S(12), g_app.S(244)};
    DrawTextW(hdc, L"Angel Beats!\n-1st beat-", -1, &rcTitle, DT_CENTER | DT_WORDBREAK);

    SelectObject(hdc, g_app.fontSmall);
    SetTextColor(hdc, RGB(220, 238, 255));
    RECT rcSub = {g_app.S(12), g_app.S(248), sw - g_app.S(12), g_app.S(310)};
    DrawTextW(hdc, L"简体中文重编译汉化补丁\n安装向导程序", -1, &rcSub, DT_CENTER | DT_WORDBREAK);

    RECT rcFoot = {g_app.S(12), contentH - g_app.S(46), sw - g_app.S(12), contentH - g_app.S(14)};
    SetTextColor(hdc, RGB(195, 222, 250));
    DrawTextW(hdc, L"基于 MITNC-1.0 协议发布", -1, &rcFoot, DT_CENTER | DT_SINGLELINE);

    SelectObject(hdc, oldFont);
}

void PaintHeaderBanner(HDC hdc, int cw, const wchar_t* title, const wchar_t* subtitle) {
    int hh = g_app.S(kHeaderH);
    RECT rc = {0, 0, cw, hh};
    FillRect(hdc, &rc, g_app.brushWhite);

    // Bottom separator line
    HPEN pen = CreatePen(PS_SOLID, 1, RGB(214, 220, 228));
    HGDIOBJ oldPen = SelectObject(hdc, pen);
    MoveToEx(hdc, 0, hh - 1, nullptr);
    LineTo(hdc, cw, hh - 1);
    SelectObject(hdc, oldPen);
    DeleteObject(pen);

    // Right banner icon
    int iconSz = g_app.S(44);
    if (g_app.iconBanner) {
        DrawIconEx(hdc, cw - iconSz - g_app.S(18), (hh - iconSz) / 2, g_app.iconBanner,
                   iconSz, iconSz, 0, nullptr, DI_NORMAL);
    }

    SetBkMode(hdc, TRANSPARENT);
    HGDIOBJ oldFont = SelectObject(hdc, g_app.fontHeaderTitle);
    SetTextColor(hdc, RGB(22, 34, 52));
    RECT rcT = {g_app.S(22), g_app.S(12), cw - iconSz - g_app.S(32), g_app.S(38)};
    DrawTextW(hdc, title, -1, &rcT, DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS);

    SelectObject(hdc, g_app.fontSmall);
    SetTextColor(hdc, RGB(96, 108, 124));
    RECT rcS = {g_app.S(22), g_app.S(39), cw - iconSz - g_app.S(32), g_app.S(60)};
    DrawTextW(hdc, subtitle, -1, &rcS, DT_LEFT | DT_SINGLELINE | DT_END_ELLIPSIS);

    SelectObject(hdc, oldFont);
}

void OnPaint(HWND hwnd) {
    PAINTSTRUCT ps;
    HDC hdc = BeginPaint(hwnd, &ps);

    RECT cr;
    GetClientRect(hwnd, &cr);
    int cw = cr.right;
    int ch = cr.bottom;
    int footerTop = ch - g_app.S(kFooterH);

    // Footer bar background + top separator
    RECT rcFooter = {0, footerTop, cw, ch};
    FillRect(hdc, &rcFooter, g_app.brushFooter);
    HPEN sepPen = CreatePen(PS_SOLID, 1, RGB(214, 220, 228));
    HGDIOBJ oldPen = SelectObject(hdc, sepPen);
    MoveToEx(hdc, 0, footerTop, nullptr);
    LineTo(hdc, cw, footerTop);
    SelectObject(hdc, oldPen);
    DeleteObject(sepPen);

    if (g_app.page == PAGE_WELCOME || g_app.page == PAGE_FINISH) {
        RECT rcRight = {g_app.S(kSidebarW), 0, cw, footerTop};
        FillRect(hdc, &rcRight, g_app.brushWhite);
        PaintSidebar(hdc, footerTop);
    } else {
        RECT rcBody = {0, g_app.S(kHeaderH), cw, footerTop};
        FillRect(hdc, &rcBody, g_app.brushBg);

        switch (g_app.page) {
        case PAGE_LICENSE:
            PaintHeaderBanner(hdc, cw, L"许可协议（MITNC-1.0）",
                              L"请阅读并接受本汉化补丁的许可协议及第三方组件声明后再继续安装。");
            break;
        case PAGE_SELECT_DIR:
            PaintHeaderBanner(hdc, cw, L"选择原版游戏文件夹",
                              L"您可以通过自动搜索或手动选择定位原版《Angel Beats! -1st beat-》游戏目录。");
            break;
        case PAGE_INSTALLING:
            PaintHeaderBanner(hdc, cw, L"正在安装汉化补丁",
                              L"正在将汉化补丁文件释放到原版游戏目录，请稍候...");
            break;
        case PAGE_SHORTCUTS:
            PaintHeaderBanner(hdc, cw, L"创建快捷方式",
                              L"汉化补丁释放完成，请选择是否创建桌面与开始菜单快捷方式。");
            break;
        default:
            break;
        }
    }

    EndPaint(hwnd, &ps);
}

LRESULT CALLBACK WizardWndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    switch (msg) {
    case WM_PAINT:
        OnPaint(hwnd);
        return 0;

    case WM_CTLCOLORSTATIC: {
        HDC hdc = reinterpret_cast<HDC>(wParam);
        HWND ctrl = reinterpret_cast<HWND>(lParam);
        int id = GetDlgCtrlID(ctrl);
        SetBkMode(hdc, TRANSPARENT);

        if (id == IDC_STEP_LABEL) {
            SetTextColor(hdc, RGB(110, 120, 134));
            return reinterpret_cast<LRESULT>(g_app.brushFooter);
        }

        if (g_app.page == PAGE_WELCOME || g_app.page == PAGE_FINISH) {
            if (id == IDC_WEL_TITLE || id == IDC_FIN_TITLE) {
                SetTextColor(hdc, RGB(24, 62, 114));
            } else if (id == IDC_WEL_HINT || id == IDC_FIN_HINT) {
                SetTextColor(hdc, RGB(105, 115, 130));
            } else {
                SetTextColor(hdc, RGB(34, 42, 54));
            }
            return reinterpret_cast<LRESULT>(g_app.brushWhite);
        }

        if (id == IDC_DIR_AUTO_WARN) {
            SetTextColor(hdc, RGB(178, 76, 0));
        } else if (id == IDC_DIR_MAN_ADJUST) {
            SetTextColor(hdc, RGB(18, 92, 176));
        } else if (id == IDC_DIR_MAN_VERIFY) {
            switch (g_app.manualVerifyTone) {
            case VerifyTone::Ok:
                SetTextColor(hdc, RGB(18, 128, 56));
                break;
            case VerifyTone::Warn:
                SetTextColor(hdc, RGB(192, 86, 0));
                break;
            case VerifyTone::Error:
                SetTextColor(hdc, RGB(196, 36, 36));
                break;
            default:
                SetTextColor(hdc, RGB(88, 98, 112));
                break;
            }
        } else if (id == IDC_DIR_AUTO_STATUS || id == IDC_SC_TARGET_INFO || id == IDC_INST_STATS) {
            SetTextColor(hdc, RGB(90, 102, 118));
        } else {
            SetTextColor(hdc, RGB(30, 38, 48));
        }

        // Readonly EDIT controls also send WM_CTLCOLORSTATIC; keep their white background.
        if (id == IDC_LIC_EDIT || id == IDC_INST_LOG) {
            SetBkMode(hdc, OPAQUE);
            SetBkColor(hdc, RGB(255, 255, 255));
            SetTextColor(hdc, RGB(32, 38, 46));
            return reinterpret_cast<LRESULT>(g_app.brushWhite);
        }
        return reinterpret_cast<LRESULT>(g_app.brushBg);
    }

    case WM_CTLCOLORBTN: {
        HDC hdc = reinterpret_cast<HDC>(wParam);
        SetBkMode(hdc, TRANSPARENT);
        if (g_app.page == PAGE_WELCOME || g_app.page == PAGE_FINISH) {
            return reinterpret_cast<LRESULT>(g_app.brushWhite);
        }
        return reinterpret_cast<LRESULT>(g_app.brushBg);
    }

    case WM_COMMAND: {
        int id = LOWORD(wParam);
        int code = HIWORD(wParam);

        switch (id) {
        case IDC_BTN_NEXT:
            if (code == BN_CLICKED) HandleNextClick();
            return 0;
        case IDC_BTN_BACK:
            if (code == BN_CLICKED) HandleBackClick();
            return 0;
        case IDC_BTN_CANCEL:
            if (code == BN_CLICKED) HandleCancelClick();
            return 0;

        case IDC_LIC_AGREE:
            if (code == BN_CLICKED) {
                g_app.licenseAgreed = (SendMessageW(g_app.hLicAgree, BM_GETCHECK, 0, 0) == BST_CHECKED);
                UpdateNavigationButtons();
            }
            return 0;

        case IDC_DIR_RADIO_AUTO:
            if (code == BN_CLICKED) {
                g_app.modeAutoSearch = true;
                UpdateSelectDirModeVisibility();
            }
            return 0;

        case IDC_DIR_RADIO_MANUAL:
            if (code == BN_CLICKED) {
                g_app.modeAutoSearch = false;
                UpdateSelectDirModeVisibility();
                RefreshManualDirStatus(false);
            }
            return 0;

        case IDC_DIR_AUTO_BTN:
            if (code == BN_CLICKED) {
                if (g_app.scanRunning) {
                    StopAutoScanAsync();
                } else {
                    StartAutoScan();
                }
            }
            return 0;

        case IDC_DIR_AUTO_LIST:
            if (code == LBN_SELCHANGE) {
                LRESULT idx = SendMessageW(g_app.hAutoList, LB_GETCURSEL, 0, 0);
                if (idx != LB_ERR && static_cast<size_t>(idx) < g_app.autoFoundDirs.size()) {
                    g_app.autoSelectedDir = g_app.autoFoundDirs[static_cast<size_t>(idx)];
                    SetWindowTextW(g_app.hAutoSelected,
                                   (L"当前已选安装目录：" + g_app.autoSelectedDir).c_str());
                } else {
                    g_app.autoSelectedDir.clear();
                    SetWindowTextW(g_app.hAutoSelected, L"当前已选安装目录：（尚未选择）");
                }
                UpdateNavigationButtons();
            }
            return 0;

        case IDC_DIR_MAN_BROWSE:
            if (code == BN_CLICKED) {
                std::wstring picked;
                if (BrowseForFolderModern(hwnd, g_app.manualDir, picked)) {
                    g_app.suppressEditChange = true;
                    SetWindowTextW(g_app.hManEdit, picked.c_str());
                    g_app.suppressEditChange = false;
                    RefreshManualDirStatus(true);
                }
            }
            return 0;

        case IDC_DIR_MAN_EDIT:
            if (code == EN_CHANGE && !g_app.suppressEditChange) {
                SetTimer(hwnd, kTimerManualDebounce, 300, nullptr);
            } else if (code == EN_KILLFOCUS) {
                KillTimer(hwnd, kTimerManualDebounce);
                RefreshManualDirStatus(true);
            }
            return 0;

        default:
            break;
        }
        break;
    }

    case WM_TIMER:
        if (wParam == kTimerManualDebounce) {
            KillTimer(hwnd, kTimerManualDebounce);
            RefreshManualDirStatus(false);
            return 0;
        }
        break;

    case WM_APP_SCAN_FOUND: {
        std::unique_ptr<std::wstring> found(reinterpret_cast<std::wstring*>(lParam));
        if (found) {
            g_app.autoFoundDirs.push_back(*found);
            LRESULT idx = SendMessageW(g_app.hAutoList, LB_ADDSTRING, 0,
                                       reinterpret_cast<LPARAM>(found->c_str()));
            if (g_app.autoFoundDirs.size() == 1 && idx != LB_ERR) {
                SendMessageW(g_app.hAutoList, LB_SETCURSEL, idx, 0);
                g_app.autoSelectedDir = *found;
                SetWindowTextW(g_app.hAutoSelected,
                               (L"当前已选安装目录：" + g_app.autoSelectedDir).c_str());
            }
            UpdateNavigationButtons();
        }
        return 0;
    }

    case WM_APP_SCAN_PROGRESS: {
        std::unique_ptr<ScanProgressMsg> p(reinterpret_cast<ScanProgressMsg*>(lParam));
        if (p && g_app.scanRunning) {
            std::wstring status = L"正在搜索（已扫描 " + std::to_wstring(p->scannedDirs) +
                                  L" 个目录，已发现 " + std::to_wstring(g_app.autoFoundDirs.size()) +
                                  L" 个完整游戏）：" + p->currentDir;
            SetWindowTextW(g_app.hAutoStatus, status.c_str());
        }
        return 0;
    }

    case WM_APP_SCAN_DONE: {
        if (g_app.scanThread.joinable()) g_app.scanThread.join();
        g_app.scanRunning = false;
        g_app.scanCompletedOnce = true;

        SendMessageW(g_app.hAutoProg, PBM_SETMARQUEE, FALSE, 0);
        ShowWindow(g_app.hAutoProg, SW_HIDE);
        EnableWindow(g_app.hAutoBtn, TRUE);
        SetWindowTextW(g_app.hAutoBtn, L"重新搜索");
        EnableWindow(g_app.hRadioAuto, TRUE);
        EnableWindow(g_app.hRadioManual, TRUE);

        if (g_app.autoFoundDirs.empty()) {
            SetWindowTextW(g_app.hAutoStatus,
                           g_app.scanCancel.load()
                               ? L"搜索已停止，未发现完整的原版游戏目录。您可重新搜索或改用“手动选择”。"
                               : L"搜索完成，未找到资源完整的原版游戏目录。请检查原版游戏或改用“手动选择”。");
        } else {
            std::wstring msg = (g_app.scanCancel.load() ? L"搜索已停止：已找到 " : L"搜索完成：共找到 ") +
                               std::to_wstring(g_app.autoFoundDirs.size()) +
                               L" 个完整的原版游戏目录，请在下方选择其中一个作为安装目录。";
            SetWindowTextW(g_app.hAutoStatus, msg.c_str());
        }
        UpdateNavigationButtons();
        return 0;
    }

    case WM_APP_EXTRACT_PROGRESS: {
        std::unique_ptr<ExtractProgress> p(reinterpret_cast<ExtractProgress*>(lParam));
        if (p) {
            int permille = 0;
            double pct = 0.0;
            if (p->totalBytes > 0) {
                pct = 100.0 * static_cast<double>(p->bytesDone) / static_cast<double>(p->totalBytes);
                if (pct > 100.0) pct = 100.0;
                permille = static_cast<int>(pct * 10.0 + 0.5);
            }
            SendMessageW(g_app.hInstProg, PBM_SETPOS, permille, 0);

            if (!p->currentFile.empty()) {
                std::wstring cur = L"正在释放 ( " + std::to_wstring(p->currentIndex + 1) + L" / " +
                                   std::to_wstring(p->totalFiles) + L" )：" + p->currentFile;
                SetWindowTextW(g_app.hInstCurrent, cur.c_str());
            } else {
                SetWindowTextW(g_app.hInstCurrent, L"全部补丁文件释放完成！");
            }

            wchar_t statBuf[128];
            swprintf_s(statBuf, L"%.1f%%   (%ls / %ls)",
                       pct, FormatMB(p->bytesDone).c_str(), FormatMB(p->totalBytes).c_str());
            SetWindowTextW(g_app.hInstStats, statBuf);
        }
        return 0;
    }

    case WM_APP_EXTRACT_RETRY: {
        auto* req = reinterpret_cast<RetryRequest*>(lParam);
        std::wstring reason;
        std::wstring action;
        if (req->winErr == ERROR_ACCESS_DENIED) {
            reason = L"无法写入以下文件（拒绝访问：可能权限不足、处于受限/沙箱目录或被安全软件拦截）：";
            action = L"请检查安全软件拦截，或将安装程序复制到桌面等常规目录并以管理员身份运行后再试。";
        } else if (req->winErr == ERROR_SHARING_VIOLATION || req->winErr == ERROR_LOCK_VIOLATION) {
            reason = L"无法写入以下文件（文件正被其他程序占用，可能是运行中的游戏或启动器）：";
            action = L"请先关闭正在运行的游戏或启动器，然后点击“重试”。";
        } else if (req->winErr == ERROR_DISK_FULL || req->winErr == ERROR_HANDLE_DISK_FULL) {
            reason = L"无法写入以下文件（目标磁盘剩余空间不足）：";
            action = L"请清理目标磁盘空间后点击“重试”。";
        } else {
            reason = L"无法写入以下文件：";
            action = L"请排除故障后点击“重试”，或点击“取消”中止安装。";
        }
        std::wstring msg = reason + L"\n\n" + req->targetPath +
                           L"\n\n错误代码：" + std::to_wstring(req->winErr) +
                           L"\n\n" + action;
        return MessageBoxW(hwnd, msg.c_str(), L"文件写入受阻",
                           MB_RETRYCANCEL | MB_ICONWARNING | MB_SETFOREGROUND);
    }

    case WM_APP_EXTRACT_DONE: {
        if (g_app.extractThread.joinable()) g_app.extractThread.join();
        g_app.extractRunning = false;
        g_app.extractSuccess = (wParam != 0);
        std::unique_ptr<std::wstring> err(reinterpret_cast<std::wstring*>(lParam));

        if (!g_app.extractSuccess) {
            std::wstring errText = err ? *err : L"释放汉化补丁文件时发生未知错误。";
            AppendInstallLog(L"[错误] " + errText);
            MessageBoxW(hwnd, (L"汉化补丁安装失败：\n\n" + errText).c_str(),
                        kAppTitle, MB_OK | MB_ICONERROR);
            // Allow returning to directory selection to retry.
            SwitchPage(PAGE_SELECT_DIR);
            return 0;
        }

        SendMessageW(g_app.hInstProg, PBM_SETPOS, 1000, 0);
        SetWindowTextW(g_app.hInstCurrent, L"补丁文件已全部释放完成，正在检查环境...");
        AppendInstallLog(L"全部 " + std::to_wstring(g_app.archive.entries().size()) + L" 个文件已成功释放并校验通过。");

        // Check for SiglusDebugger3.dll and offer to back up & remove (rename) it.
        std::vector<std::wstring> dbgFiles = FindSiglusDebuggerFiles(g_app.finalTargetDir);
        if (!dbgFiles.empty()) {
            g_app.debuggerFound = true;
            AppendInstallLog(L"检测到调试文件：SiglusDebugger3.dll");
            int ans = MessageBoxW(
                hwnd,
                L"当前原版游戏文件夹内存在可能影响游戏启动的调试文件（SiglusDebugger3.dll）。\n\n"
                L"是否将其备份并删除（重命名为 SiglusDebugger3.dll.bak）？",
                kAppTitle,
                MB_YESNO | MB_ICONWARNING | MB_SETFOREGROUND);
            if (ans == IDYES) {
                bool allBackedUp = true;
                for (const std::wstring& p : dbgFiles) {
                    std::wstring backupPath;
                    uint32_t moveErr = 0;
                    if (BackupAndRemoveFile(p, backupPath, &moveErr)) {
                        AppendInstallLog(L"已备份并移除：" + p + L" -> " + backupPath);
                        g_app.debuggerBackups.push_back(BackupPair{
                            MakeRelativeToBase(g_app.finalTargetDir, p),
                            MakeRelativeToBase(g_app.finalTargetDir, backupPath)
                        });
                    } else {
                        allBackedUp = false;
                        AppendInstallLog(L"备份并重命名失败（错误 " + std::to_wstring(moveErr) + L"）：" + p);
                        MessageBoxW(hwnd,
                                    (L"未能备份并重命名文件：\n" + p + L"\n请稍后手动将其重命名或移出目录。").c_str(),
                                    kAppTitle, MB_OK | MB_ICONWARNING);
                    }
                }
                g_app.debuggerBackedUp = allBackedUp;
            } else {
                AppendInstallLog(L"用户选择保留 SiglusDebugger3.dll。");
            }
        } else {
            AppendInstallLog(L"未发现冲突的 SiglusDebugger3.dll，环境检测正常。");
        }

        // Write uninstall manifest into Uninstall_CHS.exe and register uninstaller.
        {
            std::wstring manifestErr;
            if (SaveUninstallManifestForTarget(
                    g_app.finalTargetDir,
                    g_app.priorBackups,
                    g_app.debuggerBackups,
                    g_app.priorShortcuts,
                    g_app.createdShortcuts,
                    g_app.priorShortcutDirs,
                    g_app.createdShortcutDirs,
                    manifestErr)) {
                g_app.uninstallerReady = true;
                std::wstring uninstExe = GetUninstallerExePath(g_app.finalTargetDir);
                RegisterPatchUninstallerInRegistry(g_app.finalTargetDir, uninstExe, g_app.archive.totalRawBytes());
                AppendInstallLog(L"已配置汉化补丁卸载程序：" + uninstExe);
            } else {
                AppendInstallLog(L"[警告] 写入卸载程序清单失败：" + manifestErr);
            }
        }

        SwitchPage(PAGE_SHORTCUTS);
        return 0;
    }

    case WM_CLOSE:
        HandleCancelClick();
        return 0;

    case WM_DESTROY:
        StopAutoScanSync();
        if (g_app.extractThread.joinable()) g_app.extractThread.join();
        PostQuitMessage(0);
        return 0;

    default:
        break;
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

// Optional headless self-test mode for automated build verification.
// Never triggers during normal double-click execution (0 args).
int TryRunSelfTest(const std::wstring& exePath, int argc, wchar_t** argv) {
    if (argc < 2) return -1;

    std::wstring mode = argv[1];
    if (mode != L"--self-test-scan" && mode != L"--self-test-extract") {
        return -1;
    }

    std::wstring err;
    if (!g_app.archive.open(exePath, err)) {
        return 2;
    }

    std::string manifestBytes;
    if (!g_app.archive.readEntryToMemory("1st_beat/SiglusMovieFF.resources.txt", manifestBytes, err)) {
        return 3;
    }
    if (!ParseResourceManifest(manifestBytes, g_app.manifest, err)) {
        return 4;
    }

    if (mode == L"--self-test-scan") {
        std::vector<std::wstring> found;
        std::atomic<bool> cancel{false};
        ScanForGameDirs(
            g_app.manifest,
            cancel,
            [&](const std::wstring& dir) {
                std::wstring keyErr;
                if (g_app.archive.checkKeyForGameDir(dir, keyErr)) {
                    found.push_back(dir);
                }
            },
            nullptr);

        if (argc >= 3) {
            HANDLE h = CreateFileW(argv[2], GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
            if (h != INVALID_HANDLE_VALUE) {
                for (const auto& d : found) {
                    std::string line = WideToUtf8(d) + "\r\n";
                    DWORD w = 0;
                    WriteFile(h, line.data(), static_cast<DWORD>(line.size()), &w, nullptr);
                }
                CloseHandle(h);
            }
        }
        return 0;
    }

    if (mode == L"--self-test-extract" && argc >= 3) {
        std::wstring target = NormalizeSelectedGameDir(argv[2]);
        VerifyResult vr = VerifyGameDir(target, g_app.manifest);
        if (!vr.isComplete()) {
            return 8;
        }
        if (!g_app.archive.verifyAndSetKeyFromGameDir(target, err)) {
            return 9;
        }
        bool backupDebugger = false;
        for (int i = 3; i < argc; ++i) {
            if (wcscmp(argv[i], L"--backup-debugger") == 0) {
                backupDebugger = true;
            }
        }

        UninstallManifest prevManifest;
        std::wstring prevErr;
        std::vector<BackupPair> priorBackups;
        if (ReadUninstallManifestFromExe(GetUninstallerExePath(target), prevManifest, prevErr)) {
            priorBackups = std::move(prevManifest.backups);
        }

        if (!g_app.archive.extractAll(target, nullptr, nullptr, err)) {
            return 5;
        }

        std::vector<BackupPair> newBackups;
        if (backupDebugger) {
            std::vector<std::wstring> dbgFiles = FindSiglusDebuggerFiles(target);
            for (const std::wstring& p : dbgFiles) {
                std::wstring bakPath;
                if (BackupAndRemoveFile(p, bakPath)) {
                    newBackups.push_back(BackupPair{
                        MakeRelativeToBase(target, p),
                        MakeRelativeToBase(target, bakPath)
                    });
                }
            }
        }

        std::wstring manifestErr;
        if (!SaveUninstallManifestForTarget(target, priorBackups, newBackups, {}, {}, {}, {}, manifestErr)) {
            return 7;
        }
        return 0;
    }
    return 6;
}

} // namespace

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE, PWSTR, int nCmdShow) {
    wchar_t exePathBuf[MAX_PATH * 4] = {};
    GetModuleFileNameW(nullptr, exePathBuf, _countof(exePathBuf));
    std::wstring exePath = exePathBuf;

    int argc = 0;
    wchar_t** argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (argv) {
        int testRc = TryRunSelfTest(exePath, argc, argv);
        LocalFree(argv);
        if (testRc >= 0) {
            return testRc;
        }
    }

    HRESULT hrCom = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);

    INITCOMMONCONTROLSEX icc = {sizeof(icc), ICC_PROGRESS_CLASS | ICC_STANDARD_CLASSES};
    InitCommonControlsEx(&icc);

    std::wstring openErr;
    if (!g_app.archive.open(exePath, openErr)) {
        MessageBoxW(nullptr, openErr.c_str(), kAppTitle, MB_OK | MB_ICONERROR);
        if (SUCCEEDED(hrCom)) CoUninitialize();
        return 1;
    }

    std::string manifestBytes;
    if (!g_app.archive.readEntryToMemory("1st_beat/SiglusMovieFF.resources.txt", manifestBytes, openErr) ||
        !ParseResourceManifest(manifestBytes, g_app.manifest, openErr)) {
        MessageBoxW(nullptr,
                    (L"无法加载内置原版游戏资源清单：\n" + openErr).c_str(),
                    kAppTitle, MB_OK | MB_ICONERROR);
        if (SUCCEEDED(hrCom)) CoUninitialize();
        return 1;
    }

    g_app.hInst = hInst;
    g_app.dpi = QuerySystemDpi(nullptr);

    g_app.fontTitle = CreateUiFont(14, FW_BOLD, L"Microsoft YaHei UI");
    g_app.fontHeaderTitle = CreateUiFont(11, FW_BOLD, L"Microsoft YaHei UI");
    g_app.fontNormal = CreateUiFont(9, FW_NORMAL, L"Microsoft YaHei UI");
    g_app.fontBold = CreateUiFont(9, FW_SEMIBOLD, L"Microsoft YaHei UI");
    g_app.fontSmall = CreateUiFont(8, FW_NORMAL, L"Microsoft YaHei UI");
    g_app.fontMono = CreateUiFont(9, FW_NORMAL, L"Consolas");

    g_app.brushWhite = CreateSolidBrush(RGB(255, 255, 255));
    g_app.brushBg = CreateSolidBrush(RGB(245, 247, 250));
    g_app.brushFooter = CreateSolidBrush(RGB(240, 242, 246));

    g_app.iconLarge = static_cast<HICON>(LoadImageW(hInst, MAKEINTRESOURCEW(IDI_INSTALLER_ICON),
                                                    IMAGE_ICON, g_app.S(96), g_app.S(96), LR_DEFAULTCOLOR));
    g_app.iconBanner = static_cast<HICON>(LoadImageW(hInst, MAKEINTRESOURCEW(IDI_INSTALLER_ICON),
                                                     IMAGE_ICON, g_app.S(44), g_app.S(44), LR_DEFAULTCOLOR));
    g_app.iconSmall = static_cast<HICON>(LoadImageW(hInst, MAKEINTRESOURCEW(IDI_INSTALLER_ICON),
                                                    IMAGE_ICON, GetSystemMetrics(SM_CXSMICON),
                                                    GetSystemMetrics(SM_CYSMICON), LR_DEFAULTCOLOR));

    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.style = CS_HREDRAW | CS_VREDRAW;
    wc.lpfnWndProc = WizardWndProc;
    wc.hInstance = hInst;
    wc.hIcon = g_app.iconBanner ? g_app.iconBanner : LoadIconW(nullptr, IDI_APPLICATION);
    wc.hIconSm = g_app.iconSmall ? g_app.iconSmall : wc.hIcon;
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.hbrBackground = g_app.brushBg;
    wc.lpszClassName = kWndClass;
    if (!RegisterClassExW(&wc)) {
        if (SUCCEEDED(hrCom)) CoUninitialize();
        return 1;
    }

    DWORD style = WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX | WS_CLIPCHILDREN;
    RECT rc = {0, 0, g_app.S(kClientW), g_app.S(kClientH)};
    AdjustWindowRectEx(&rc, style, FALSE, 0);
    int winW = rc.right - rc.left;
    int winH = rc.bottom - rc.top;

    RECT wa = {};
    SystemParametersInfoW(SPI_GETWORKAREA, 0, &wa, 0);
    int posX = wa.left + ((wa.right - wa.left) - winW) / 2;
    int posY = wa.top + ((wa.bottom - wa.top) - winH) / 2;

    g_app.hWnd = CreateWindowExW(0, kWndClass, kAppTitle, style,
                                 posX, posY, winW, winH,
                                 nullptr, nullptr, hInst, nullptr);
    if (!g_app.hWnd) {
        if (SUCCEEDED(hrCom)) CoUninitialize();
        return 1;
    }

    CreateAllControls();
    SwitchPage(PAGE_WELCOME);

    ShowWindow(g_app.hWnd, nCmdShow);
    UpdateWindow(g_app.hWnd);

    MSG msg;
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        if (!IsDialogMessageW(g_app.hWnd, &msg)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }

    // Cleanup GDI objects
    if (g_app.fontTitle) DeleteObject(g_app.fontTitle);
    if (g_app.fontHeaderTitle) DeleteObject(g_app.fontHeaderTitle);
    if (g_app.fontNormal) DeleteObject(g_app.fontNormal);
    if (g_app.fontBold) DeleteObject(g_app.fontBold);
    if (g_app.fontSmall) DeleteObject(g_app.fontSmall);
    if (g_app.fontMono) DeleteObject(g_app.fontMono);
    if (g_app.brushWhite) DeleteObject(g_app.brushWhite);
    if (g_app.brushBg) DeleteObject(g_app.brushBg);
    if (g_app.brushFooter) DeleteObject(g_app.brushFooter);
    if (g_app.iconLarge) DestroyIcon(g_app.iconLarge);
    if (g_app.iconBanner) DestroyIcon(g_app.iconBanner);
    if (g_app.iconSmall) DestroyIcon(g_app.iconSmall);

    g_app.archive.close();
    if (SUCCEEDED(hrCom)) CoUninitialize();
    return 0;
}
