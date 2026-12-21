#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <commctrl.h>
#include <shellapi.h>
#include <wingdi.h>

#include "resource.h"
#include "uninstall_manifest.h"

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cwchar>
#include <cwctype>
#include <functional>
#include <memory>
#include <string>
#include <thread>
#include <unordered_set>
#include <vector>

#pragma comment(lib, "comctl32.lib")
#pragma comment(lib, "msimg32.lib")

namespace {

using namespace abinst;

constexpr wchar_t kWndClass[] = L"AB1stBeatChsUninstallerWnd";
constexpr wchar_t kAppTitle[] = L"《Angel Beats! -1st beat-》简体中文汉化补丁 卸载程序";

constexpr int kClientW = 660;
constexpr int kClientH = 472;
constexpr int kHeaderH = 68;
constexpr int kFooterH = 54;
constexpr int kSidebarW = 190;

// Custom window messages
constexpr UINT WM_APP_UNINST_PROGRESS = WM_APP + 1;
constexpr UINT WM_APP_UNINST_LOG = WM_APP + 2;
constexpr UINT WM_APP_UNINST_RETRY = WM_APP + 3;
constexpr UINT WM_APP_UNINST_DONE = WM_APP + 4;

enum CtrlId {
    IDC_BTN_NEXT = 1002,
    IDC_BTN_CANCEL = 1003,
    IDC_STEP_LABEL = 1004,

    // Page 0: Confirm
    IDC_CONF_TITLE = 2001,
    IDC_CONF_BODY = 2002,
    IDC_CONF_DEL_SAVE = 2003,
    IDC_CONF_SAVE_HINT = 2004,
    IDC_CONF_HINT = 2005,

    // Page 1: Uninstalling
    IDC_UN_TARGET = 2101,
    IDC_UN_CURRENT = 2102,
    IDC_UN_PROG = 2103,
    IDC_UN_STATS = 2104,
    IDC_UN_LOG = 2105,

    // Page 2: Finish
    IDC_FIN_TITLE = 2201,
    IDC_FIN_BODY = 2202,
    IDC_FIN_HINT = 2203,
};

enum PageIndex {
    PAGE_CONFIRM = 0,
    PAGE_UNINSTALLING = 1,
    PAGE_FINISH = 2,
    PAGE_COUNT = 3,
};

struct ProgressMsg {
    size_t doneItems = 0;
    size_t totalItems = 0;
    std::wstring currentItem;
};

struct RetryRequest {
    std::wstring targetPath;
    uint32_t winErr = 0;
};

struct UninstallResult {
    bool aborted = false;
    size_t deletedFiles = 0;
    size_t skippedMissing = 0;
    size_t failedFiles = 0;
    size_t removedEmptyDirs = 0;
    bool saveDeleteRequested = false;
    bool saveDirExisted = false;
    bool saveDirDeleted = false;
    size_t saveFilesDeleted = 0;
    size_t restoredBackups = 0;
    size_t removedShortcuts = 0;
    bool registryCleaned = false;
};

struct AppState {
    HINSTANCE hInst = nullptr;
    HWND hWnd = nullptr;
    int dpi = 96;

    std::wstring selfExePath;
    std::wstring targetDir;
    UninstallManifest manifest;
    bool saveDirDetectedAtStart = false;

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
    PageIndex page = PAGE_CONFIRM;
    bool deleteSaveData = false;
    std::thread workThread;
    bool running = false;
    bool completed = false;
    bool scheduleSelfDelete = false;
    UninstallResult result;

    // Controls
    HWND hBtnNext = nullptr;
    HWND hBtnCancel = nullptr;
    HWND hStepLabel = nullptr;

    std::vector<HWND> pageCtrls[PAGE_COUNT];

    HWND hConfBody = nullptr;
    HWND hConfDelSave = nullptr;
    HWND hConfSaveHint = nullptr;

    HWND hUnTarget = nullptr;
    HWND hUnCurrent = nullptr;
    HWND hUnProg = nullptr;
    HWND hUnStats = nullptr;
    HWND hUnLog = nullptr;

    HWND hFinTitle = nullptr;
    HWND hFinBody = nullptr;
    HWND hFinHint = nullptr;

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

std::wstring ToLowerWide(const std::wstring& s) {
    std::wstring out = s;
    for (wchar_t& c : out) {
        c = static_cast<wchar_t>(std::towlower(c));
    }
    return out;
}

std::wstring TrimTrailingSlash(std::wstring s) {
    while (s.size() > 3 && (s.back() == L'\\' || s.back() == L'/')) {
        s.pop_back();
    }
    return s;
}

std::wstring JoinPath(const std::wstring& base, const std::wstring& rel) {
    std::wstring b = TrimTrailingSlash(base);
    if (b.empty()) return rel;
    if (b.back() == L'\\') return b + rel;
    return b + L"\\" + rel;
}

bool PathExists(const std::wstring& path) {
    return GetFileAttributesW(path.c_str()) != INVALID_FILE_ATTRIBUTES;
}

bool IsDirectoryPath(const std::wstring& path) {
    DWORD attrs = GetFileAttributesW(path.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

bool IsRegularFilePath(const std::wstring& path) {
    DWORD attrs = GetFileAttributesW(path.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY) == 0;
}

bool DeleteFileForceLocal(const std::wstring& path, uint32_t* outWinErr) {
    DWORD attrs = GetFileAttributesW(path.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES) {
        DWORD err = GetLastError();
        if (err == ERROR_FILE_NOT_FOUND || err == ERROR_PATH_NOT_FOUND) {
            if (outWinErr) *outWinErr = 0;
            return true;
        }
        if (outWinErr) *outWinErr = static_cast<uint32_t>(err);
        return false;
    }
    if (attrs & (FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)) {
        SetFileAttributesW(path.c_str(), FILE_ATTRIBUTE_NORMAL);
    }
    if (DeleteFileW(path.c_str())) {
        if (outWinErr) *outWinErr = 0;
        return true;
    }
    DWORD err = GetLastError();
    if (err == ERROR_FILE_NOT_FOUND || err == ERROR_PATH_NOT_FOUND) {
        if (outWinErr) *outWinErr = 0;
        return true;
    }
    if (outWinErr) *outWinErr = static_cast<uint32_t>(err);
    return false;
}

bool RemoveDirForceEmpty(const std::wstring& path) {
    DWORD attrs = GetFileAttributesW(path.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES) return false;
    if ((attrs & FILE_ATTRIBUTE_DIRECTORY) == 0) return false;
    if (attrs & (FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)) {
        SetFileAttributesW(path.c_str(), FILE_ATTRIBUTE_DIRECTORY);
    }
    return RemoveDirectoryW(path.c_str()) != FALSE;
}

void AppendLogText(const std::wstring& line) {
    if (!g_app.hUnLog) return;
    int len = GetWindowTextLengthW(g_app.hUnLog);
    SendMessageW(g_app.hUnLog, EM_SETSEL, len, len);
    std::wstring text = (len > 0 ? L"\r\n" : L"") + line;
    SendMessageW(g_app.hUnLog, EM_REPLACESEL, FALSE, reinterpret_cast<LPARAM>(text.c_str()));
}

using LogFn = std::function<void(const std::wstring&)>;
using ProgFn = std::function<void(size_t done, size_t total, const std::wstring& current)>;
// Returns IDRETRY, IDIGNORE, or IDABORT.
using RetryFn = std::function<int(const std::wstring& targetPath, uint32_t winErr)>;

bool DeleteDirectoryRecursive(const std::wstring& dirPath,
                              const LogFn& logFn,
                              const RetryFn& retryFn,
                              size_t& deletedFiles,
                              size_t& failedItems,
                              bool& aborted) {
    DWORD attrs = GetFileAttributesW(dirPath.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES) return true;
    if ((attrs & FILE_ATTRIBUTE_DIRECTORY) == 0) return false;

    // Never follow directory reparse points / symlinks.
    if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) {
        return RemoveDirForceEmpty(dirPath);
    }

    std::wstring pattern = JoinPath(dirPath, L"*");
    WIN32_FIND_DATAW fd = {};
    HANDLE hFind = FindFirstFileW(pattern.c_str(), &fd);
    bool allOk = true;

    if (hFind != INVALID_HANDLE_VALUE) {
        do {
            if (aborted) break;
            const wchar_t* name = fd.cFileName;
            if (name[0] == L'.' && (name[1] == L'\0' || (name[1] == L'.' && name[2] == L'\0'))) {
                continue;
            }
            std::wstring child = JoinPath(dirPath, name);
            if (fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
                if (!DeleteDirectoryRecursive(child, logFn, retryFn, deletedFiles, failedItems, aborted)) {
                    allOk = false;
                }
            } else {
                for (;;) {
                    uint32_t winErr = 0;
                    if (DeleteFileForceLocal(child, &winErr)) {
                        deletedFiles++;
                        break;
                    }
                    if (retryFn) {
                        int action = retryFn(child, winErr);
                        if (action == IDRETRY) continue;
                        if (action == IDABORT) {
                            aborted = true;
                            allOk = false;
                            break;
                        }
                    }
                    failedItems++;
                    allOk = false;
                    if (logFn) {
                        logFn(L"[失败] 无法删除存档文件（错误 " + std::to_wstring(winErr) + L"）：" + child);
                    }
                    break;
                }
            }
        } while (FindNextFileW(hFind, &fd));
        FindClose(hFind);
    }

    if (aborted) return false;

    if (!RemoveDirForceEmpty(dirPath)) {
        DWORD err = GetLastError();
        if (err != ERROR_FILE_NOT_FOUND && err != ERROR_PATH_NOT_FOUND) {
            allOk = false;
            if (logFn) {
                logFn(L"[警告] 未能移除目录（错误 " + std::to_wstring(err) + L"）：" + dirPath);
            }
        }
    }
    return allOk;
}

UninstallResult ExecuteUninstallCore(const std::wstring& targetDir,
                                     const UninstallManifest& manifest,
                                     bool deleteSaveData,
                                     bool cleanRegistry,
                                     const ProgFn& progFn,
                                     const LogFn& logFn,
                                     const RetryFn& retryFn) {
    UninstallResult res;
    res.saveDeleteRequested = deleteSaveData;

    std::wstring cleanTarget = TrimTrailingSlash(targetDir);
    std::wstring beatDirLower = ToLowerWide(JoinPath(cleanTarget, L"1st_beat"));
    std::wstring targetLower = ToLowerWide(cleanTarget);

    size_t totalSteps = manifest.files.size() + 1; // +1 for post-cleanup stage
    size_t doneSteps = 0;

    if (logFn) {
        logFn(L"目标游戏目录：" + cleanTarget);
        logFn(L"准备移除安装记录中的 " + std::to_wstring(manifest.files.size()) + L" 个汉化补丁文件...");
    }

    std::vector<std::wstring> candidateDirs;
    std::unordered_set<std::wstring> candidateDirKeys;

    auto recordParentDirs = [&](const std::wstring& fullFilePath) {
        std::wstring cur = fullFilePath;
        for (;;) {
            size_t slash = cur.find_last_of(L'\\');
            if (slash == std::wstring::npos || slash <= cleanTarget.size()) break;
            cur = cur.substr(0, slash);
            std::wstring key = ToLowerWide(cur);
            if (key == targetLower || key == beatDirLower) break;
            if (candidateDirKeys.insert(key).second) {
                candidateDirs.push_back(cur);
            }
        }
    };

    for (size_t i = 0; i < manifest.files.size(); ++i) {
        const std::wstring& rel = manifest.files[i];
        if (progFn) {
            progFn(doneSteps, totalSteps, rel);
        }

        std::wstring fullPath = JoinPath(cleanTarget, rel);
        if (!PathExists(fullPath)) {
            res.skippedMissing++;
            doneSteps++;
            continue;
        }

        if (IsDirectoryPath(fullPath)) {
            // Manifest entries are files; never blindly remove directories here.
            doneSteps++;
            continue;
        }

        for (;;) {
            uint32_t winErr = 0;
            if (DeleteFileForceLocal(fullPath, &winErr)) {
                res.deletedFiles++;
                recordParentDirs(fullPath);
                break;
            }
            if (retryFn) {
                int action = retryFn(fullPath, winErr);
                if (action == IDRETRY) continue;
                if (action == IDABORT) {
                    res.aborted = true;
                    if (logFn) logFn(L"[中止] 用户中止了卸载流程。");
                    return res;
                }
            }
            res.failedFiles++;
            if (logFn) {
                logFn(L"[跳过] 无法删除（错误 " + std::to_wstring(winErr) + L"）：" + rel);
            }
            break;
        }

        doneSteps++;
    }

    if (logFn) {
        std::wstring msg = L"补丁文件移除完成：已删除 " + std::to_wstring(res.deletedFiles) + L" 个";
        if (res.skippedMissing > 0) {
            msg += L"，原本不存在已跳过 " + std::to_wstring(res.skippedMissing) + L" 个";
        }
        if (res.failedFiles > 0) {
            msg += L"，失败 " + std::to_wstring(res.failedFiles) + L" 个";
        }
        msg += L"。";
        logFn(msg);
    }

    if (progFn) {
        progFn(doneSteps, totalSteps, L"正在清理补丁空目录与附加项...");
    }

    // Remove empty patch-only subdirectories (deepest first; never targetDir or 1st_beat).
    std::sort(candidateDirs.begin(), candidateDirs.end(),
              [](const std::wstring& a, const std::wstring& b) {
                  return a.size() > b.size();
              });
    for (const std::wstring& d : candidateDirs) {
        if (RemoveDirForceEmpty(d)) {
            res.removedEmptyDirs++;
            if (logFn) {
                logFn(L"已清理空目录：" + d);
            }
        }
    }

    // Optional: delete recompile save data under 1st_beat\savedata_recompile
    std::wstring saveDir = JoinPath(cleanTarget, L"1st_beat\\savedata_recompile");
    res.saveDirExisted = IsDirectoryPath(saveDir);
    if (deleteSaveData) {
        if (res.saveDirExisted) {
            if (progFn) {
                progFn(doneSteps, totalSteps, L"正在删除汉化版存档（1st_beat\\savedata_recompile）...");
            }
            if (logFn) {
                logFn(L"正在删除汉化版存档目录：" + saveDir);
            }
            size_t saveFailed = 0;
            bool ok = DeleteDirectoryRecursive(saveDir, logFn, retryFn, res.saveFilesDeleted, saveFailed, res.aborted);
            res.failedFiles += saveFailed;
            if (res.aborted) {
                if (logFn) logFn(L"[中止] 用户中止了卸载流程。");
                return res;
            }
            res.saveDirDeleted = ok && !IsDirectoryPath(saveDir);
            if (logFn) {
                if (res.saveDirDeleted) {
                    logFn(L"已删除汉化版存档目录（共移除 " + std::to_wstring(res.saveFilesDeleted) + L" 个存档文件）。");
                } else {
                    logFn(L"[警告] 汉化版存档目录未能完全删除：" + saveDir);
                }
            }
        } else {
            if (logFn) {
                logFn(L"未发现汉化版存档目录（1st_beat\\savedata_recompile），已跳过。");
            }
        }
    } else {
        if (logFn) {
            logFn(L"已按选择保留汉化版存档目录（1st_beat\\savedata_recompile）。");
        }
    }

    // Restore any SiglusDebugger3.dll backups created by the installer.
    for (const BackupPair& bp : manifest.backups) {
        std::wstring origFull = JoinPath(cleanTarget, bp.relOrigPath);
        std::wstring bakFull = JoinPath(cleanTarget, bp.relBackupPath);
        if (IsRegularFilePath(bakFull) && !PathExists(origFull)) {
            DWORD attrs = GetFileAttributesW(bakFull.c_str());
            if (attrs != INVALID_FILE_ATTRIBUTES &&
                (attrs & (FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM))) {
                SetFileAttributesW(bakFull.c_str(), FILE_ATTRIBUTE_NORMAL);
            }
            if (MoveFileExW(bakFull.c_str(), origFull.c_str(), MOVEFILE_WRITE_THROUGH)) {
                res.restoredBackups++;
                if (logFn) {
                    logFn(L"已恢复备份文件：" + bp.relBackupPath + L" -> " + bp.relOrigPath);
                }
            } else {
                if (logFn) {
                    logFn(L"[警告] 未能恢复备份文件：" + bp.relBackupPath);
                }
            }
        }
    }

    // Remove created shortcuts.
    for (const std::wstring& sc : manifest.shortcuts) {
        if (IsRegularFilePath(sc)) {
            uint32_t scErr = 0;
            if (DeleteFileForceLocal(sc, &scErr)) {
                res.removedShortcuts++;
                if (logFn) {
                    logFn(L"已移除快捷方式：" + sc);
                }
            }
        }
    }
    for (const std::wstring& sd : manifest.shortcutDirs) {
        RemoveDirForceEmpty(sd);
    }

    // Remove Windows Add/Remove Programs registration if it points to this directory.
    if (cleanRegistry) {
        res.registryCleaned = UnregisterPatchUninstallerInRegistry(cleanTarget);
    }

    if (progFn) {
        progFn(totalSteps, totalSteps, L"");
    }
    return res;
}

void LaunchDelayedSelfDelete(const std::wstring& exePath) {
    if (exePath.empty()) return;

    wchar_t comspecBuf[MAX_PATH] = {};
    DWORD n = GetEnvironmentVariableW(L"ComSpec", comspecBuf, _countof(comspecBuf));
    std::wstring comspec = (n > 0 && n < _countof(comspecBuf))
                               ? std::wstring(comspecBuf, n)
                               : L"C:\\Windows\\System32\\cmd.exe";

    wchar_t tempDirBuf[MAX_PATH * 2] = {};
    DWORD tn = GetTempPathW(_countof(tempDirBuf), tempDirBuf);
    const wchar_t* workDir = (tn > 0 && tn < _countof(tempDirBuf)) ? tempDirBuf : nullptr;

    // Pass path via environment variable to safely handle spaces, '!', '&', and Chinese characters.
    SetEnvironmentVariableW(L"AB1ST_UNINST_SELF", exePath.c_str());

    std::wstring cmdLine =
        L"\"" + comspec +
        L"\" /d /c \"for /L %i in (1,1,15) do (del /f /q \"%AB1ST_UNINST_SELF%\" >nul 2>&1 & if not exist \"%AB1ST_UNINST_SELF%\" exit 0 & ping -n 2 127.0.0.1 >nul)\"";

    std::vector<wchar_t> cmdBuf(cmdLine.begin(), cmdLine.end());
    cmdBuf.push_back(L'\0');

    STARTUPINFOW si = {};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESHOWWINDOW;
    si.wShowWindow = SW_HIDE;

    PROCESS_INFORMATION pi = {};
    if (CreateProcessW(comspec.c_str(), cmdBuf.data(), nullptr, nullptr, FALSE,
                       CREATE_NO_WINDOW, nullptr, workDir, &si, &pi)) {
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
    } else {
        // Fallback: delete on next reboot if cmd.exe could not be launched.
        MoveFileExW(exePath.c_str(), nullptr, MOVEFILE_DELAY_UNTIL_REBOOT);
    }
}

void UpdateNavigationButtons();
void SwitchPage(PageIndex newPage);

void UpdateConfirmText() {
    std::wstring body =
        L"即将从以下游戏目录卸载《Angel Beats! -1st beat-》简体中文汉化补丁：\r\n" +
        g_app.targetDir + L"\r\n\r\n"
        L"卸载说明：\r\n"
        L"  1. 仅移除汉化补丁安装过程中释放的文件（共 " +
        std::to_wstring(g_app.manifest.files.size()) + L" 个文件）及补丁创建的快捷方式。\r\n"
        L"  2. 原版《Angel Beats! -1st beat-》游戏文件及原版存档不会被删除。\r\n"
        L"  3. 开始卸载前，请先关闭正在运行的游戏与启动器。";
    SetWindowTextW(g_app.hConfBody, body.c_str());

    if (g_app.saveDirDetectedAtStart) {
        SetWindowTextW(
            g_app.hConfSaveHint,
            L"⚠ 检测到汉化版存档目录（1st_beat\\savedata_recompile），勾选上方选项后将永久删除其中的全部存档。");
    } else {
        SetWindowTextW(
            g_app.hConfSaveHint,
            L"提示：当前未检测到 1st_beat\\savedata_recompile 目录（若卸载前存在则一并删除）。");
    }
}

void UpdateFinishSummary() {
    const UninstallResult& r = g_app.result;

    if (r.aborted) {
        SetWindowTextW(g_app.hFinTitle, L"卸载已中止");
    } else if (r.failedFiles > 0) {
        SetWindowTextW(g_app.hFinTitle, L"卸载已完成（存在未删除项）");
    } else {
        SetWindowTextW(g_app.hFinTitle, L"卸载已完成");
    }

    std::wstring summary;
    if (r.aborted) {
        summary = L"汉化补丁卸载流程已被中止，部分文件可能仍保留在游戏目录中。\r\n\r\n";
    } else {
        summary = L"《Angel Beats! -1st beat-》简体中文汉化补丁已从以下目录卸载：\r\n" +
                  g_app.targetDir + L"\r\n\r\n";
    }

    summary += L"补丁文件清理：已移除 " + std::to_wstring(r.deletedFiles) + L" 个补丁文件";
    if (r.skippedMissing > 0) {
        summary += L"（" + std::to_wstring(r.skippedMissing) + L" 个文件原已不存在）";
    }
    if (r.failedFiles > 0) {
        summary += L"，另有 " + std::to_wstring(r.failedFiles) + L" 项未能删除";
    }
    summary += L"。\r\n";

    if (r.saveDeleteRequested) {
        if (!r.saveDirExisted) {
            summary += L"汉化版存档：未发现 1st_beat\\savedata_recompile 目录，无需删除。\r\n";
        } else if (r.saveDirDeleted) {
            summary += L"汉化版存档：已删除 1st_beat\\savedata_recompile 目录（共 " +
                       std::to_wstring(r.saveFilesDeleted) + L" 个文件）。\r\n";
        } else {
            summary += L"汉化版存档：1st_beat\\savedata_recompile 目录未能完全删除，请稍后手动清理。\r\n";
        }
    } else {
        summary += L"汉化版存档：已保留 1st_beat\\savedata_recompile 下的存档文件。\r\n";
    }

    if (r.restoredBackups > 0) {
        summary += L"调试文件恢复：已将安装时备份的 SiglusDebugger3.dll.bak 恢复为原文件名。\r\n";
    }
    if (r.removedShortcuts > 0) {
        summary += L"快捷方式清理：已移除 " + std::to_wstring(r.removedShortcuts) + L" 个汉化补丁快捷方式。\r\n";
    }

    summary += L"\r\n原版《Angel Beats! -1st beat-》游戏文件未受影响。";
    SetWindowTextW(g_app.hFinBody, summary.c_str());

    if (!r.aborted) {
        SetWindowTextW(g_app.hFinHint, L"点击“完成”关闭窗口，随后将自动清理卸载程序自身。");
    } else {
        SetWindowTextW(g_app.hFinHint, L"点击“完成”关闭卸载程序。");
    }
}

void SetProgressPosImmediate(HWND hProg, int permille) {
    if (!hProg) return;
    if (permille <= 0) {
        SendMessageW(hProg, PBM_SETPOS, 0, 0);
    } else if (permille >= 1000) {
        SendMessageW(hProg, PBM_SETRANGE32, 0, 1001);
        SendMessageW(hProg, PBM_SETPOS, 1001, 0);
        SendMessageW(hProg, PBM_SETPOS, 1000, 0);
        SendMessageW(hProg, PBM_SETRANGE32, 0, 1000);
        SendMessageW(hProg, PBM_SETPOS, 1000, 0);
    } else {
        SendMessageW(hProg, PBM_SETPOS, permille + 1, 0);
        SendMessageW(hProg, PBM_SETPOS, permille, 0);
    }
}

void StartUninstall() {
    if (g_app.running) return;
    if (g_app.workThread.joinable()) g_app.workThread.join();

    g_app.running = true;
    g_app.completed = false;
    g_app.scheduleSelfDelete = false;
    g_app.result = UninstallResult{};

    SetWindowTextW(g_app.hUnTarget, (L"目标目录：" + g_app.targetDir).c_str());
    SetWindowTextW(g_app.hUnCurrent, L"正在准备移除汉化补丁文件...");
    SetWindowTextW(g_app.hUnStats, L"0.0%");
    SendMessageW(g_app.hUnProg, PBM_SETRANGE32, 0, 1000);
    SendMessageW(g_app.hUnProg, PBM_SETPOS, 0, 0);
    SetWindowTextW(g_app.hUnLog, L"");

    // Switch page and synchronously repaint the header/background/controls
    // before spawning the worker thread so queued progress messages cannot
    // starve the initial WM_PAINT transition from the sidebar page.
    SwitchPage(PAGE_UNINSTALLING);

    HWND hwnd = g_app.hWnd;
    std::wstring targetDir = g_app.targetDir;
    UninstallManifest manifest = g_app.manifest;
    bool delSave = g_app.deleteSaveData;

    g_app.workThread = std::thread([hwnd, targetDir, manifest, delSave]() {
        ULONGLONG lastProgTick = 0;
        const size_t fileCount = manifest.files.size();
        UninstallResult res = ExecuteUninstallCore(
            targetDir,
            manifest,
            delSave,
            true,
            [hwnd, &lastProgTick, fileCount](size_t done, size_t total, const std::wstring& cur) {
                ULONGLONG now = GetTickCount64();
                bool forcePost = (done == 0 || done >= fileCount || done >= total || cur.empty());
                if (!forcePost && lastProgTick != 0 && (now - lastProgTick) < 33) {
                    return;
                }
                lastProgTick = now;
                auto* msg = new ProgressMsg{done, total, cur};
                PostMessageW(hwnd, WM_APP_UNINST_PROGRESS, 0, reinterpret_cast<LPARAM>(msg));
            },
            [hwnd](const std::wstring& line) {
                auto* copy = new std::wstring(line);
                PostMessageW(hwnd, WM_APP_UNINST_LOG, 0, reinterpret_cast<LPARAM>(copy));
            },
            [hwnd](const std::wstring& path, uint32_t winErr) -> int {
                RetryRequest req{path, winErr};
                return static_cast<int>(SendMessageW(hwnd, WM_APP_UNINST_RETRY, 0, reinterpret_cast<LPARAM>(&req)));
            });

        auto* resCopy = new UninstallResult(res);
        PostMessageW(hwnd, WM_APP_UNINST_DONE, 0, reinterpret_cast<LPARAM>(resCopy));
    });
}

void UpdateNavigationButtons() {
    wchar_t stepBuf[64];
    swprintf_s(stepBuf, L"步骤 %d / %d", static_cast<int>(g_app.page) + 1, static_cast<int>(PAGE_COUNT));
    SetWindowTextW(g_app.hStepLabel, stepBuf);

    switch (g_app.page) {
    case PAGE_CONFIRM:
        SetWindowTextW(g_app.hBtnNext, L"开始卸载 >");
        EnableWindow(g_app.hBtnNext, TRUE);
        EnableWindow(g_app.hBtnCancel, TRUE);
        break;
    case PAGE_UNINSTALLING:
        SetWindowTextW(g_app.hBtnNext, L"下一步 >");
        EnableWindow(g_app.hBtnNext, FALSE);
        EnableWindow(g_app.hBtnCancel, FALSE);
        break;
    case PAGE_FINISH:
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

    if (newPage == PAGE_CONFIRM) {
        UpdateConfirmText();
    } else if (newPage == PAGE_FINISH) {
        UpdateFinishSummary();
    }

    UpdateNavigationButtons();
    RedrawWindow(g_app.hWnd, nullptr, nullptr,
                 RDW_INVALIDATE | RDW_ERASE | RDW_UPDATENOW | RDW_ALLCHILDREN);
}

void HandleNextClick() {
    if (g_app.page == PAGE_CONFIRM) {
        bool delSave = (SendMessageW(g_app.hConfDelSave, BM_GETCHECK, 0, 0) == BST_CHECKED);
        std::wstring confirmMsg = L"您确定要卸载《Angel Beats! -1st beat-》简体中文汉化补丁吗？";
        if (delSave) {
            confirmMsg +=
                L"\n\n注意：您已勾选“同时删除存档”，卸载时将永久删除 1st_beat\\savedata_recompile 目录下的全部汉化版存档，此操作不可恢复。";
        }
        UINT flags = MB_YESNO | MB_DEFBUTTON2 | (delSave ? MB_ICONWARNING : MB_ICONQUESTION);
        int ans = MessageBoxW(g_app.hWnd, confirmMsg.c_str(), kAppTitle, flags);
        if (ans != IDYES) {
            return;
        }

        g_app.deleteSaveData = delSave;
        StartUninstall();
    } else if (g_app.page == PAGE_FINISH) {
        DestroyWindow(g_app.hWnd);
    }
}

void HandleCancelClick() {
    if (g_app.running) return;
    if (g_app.page == PAGE_FINISH) {
        DestroyWindow(g_app.hWnd);
        return;
    }
    int ans = MessageBoxW(g_app.hWnd, L"确定要取消并退出汉化补丁卸载程序吗？", kAppTitle,
                          MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2);
    if (ans == IDYES) {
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
    // Persistent footer
    g_app.hStepLabel = CreateWindowExW(0, L"STATIC", L"步骤 1 / 3",
                                       WS_CHILD | WS_VISIBLE | SS_LEFT,
                                       g_app.S(20), g_app.S(kClientH - 35), g_app.S(140), g_app.S(22),
                                       g_app.hWnd, reinterpret_cast<HMENU>(IDC_STEP_LABEL), g_app.hInst, nullptr);
    SendMessageW(g_app.hStepLabel, WM_SETFONT, reinterpret_cast<WPARAM>(g_app.fontSmall), FALSE);

    g_app.hBtnNext = CreateWindowExW(0, L"BUTTON", L"开始卸载 >",
                                     WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_DEFPUSHBUTTON,
                                     g_app.S(446), g_app.S(kClientH - 41), g_app.S(102), g_app.S(30),
                                     g_app.hWnd, reinterpret_cast<HMENU>(IDC_BTN_NEXT), g_app.hInst, nullptr);
    SendMessageW(g_app.hBtnNext, WM_SETFONT, reinterpret_cast<WPARAM>(g_app.fontNormal), FALSE);

    g_app.hBtnCancel = CreateWindowExW(0, L"BUTTON", L"取消",
                                       WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
                                       g_app.S(558), g_app.S(kClientH - 41), g_app.S(82), g_app.S(30),
                                       g_app.hWnd, reinterpret_cast<HMENU>(IDC_BTN_CANCEL), g_app.hInst, nullptr);
    SendMessageW(g_app.hBtnCancel, WM_SETFONT, reinterpret_cast<WPARAM>(g_app.fontNormal), FALSE);

    // -------------------- Page 0: Confirm --------------------
    AddCtrl(PAGE_CONFIRM, L"STATIC",
            L"确认卸载《Angel Beats! -1st beat-》\r\n简体中文汉化补丁",
            SS_LEFT, 0, kSidebarW + 24, 28, kClientW - kSidebarW - 44, 56,
            IDC_CONF_TITLE, g_app.fontTitle);

    g_app.hConfBody = AddCtrl(PAGE_CONFIRM, L"STATIC", L"",
                              SS_LEFT, 0, kSidebarW + 24, 96, kClientW - kSidebarW - 44, 168,
                              IDC_CONF_BODY, g_app.fontNormal);

    g_app.hConfDelSave = AddCtrl(PAGE_CONFIRM, L"BUTTON",
                                 L"同时删除存档（一并删除 1st_beat\\savedata_recompile）",
                                 WS_TABSTOP | BS_AUTOCHECKBOX, 0,
                                 kSidebarW + 24, 274, kClientW - kSidebarW - 44, 26,
                                 IDC_CONF_DEL_SAVE, g_app.fontBold);
    SendMessageW(g_app.hConfDelSave, BM_SETCHECK, BST_UNCHECKED, 0);

    g_app.hConfSaveHint = AddCtrl(PAGE_CONFIRM, L"STATIC", L"",
                                  SS_LEFT, 0, kSidebarW + 42, 304, kClientW - kSidebarW - 62, 42,
                                  IDC_CONF_SAVE_HINT, g_app.fontSmall);

    AddCtrl(PAGE_CONFIRM, L"STATIC",
            L"点击“开始卸载”执行卸载流程，或点击“取消”退出卸载程序。",
            SS_LEFT, 0, kSidebarW + 24, 372, kClientW - kSidebarW - 44, 24,
            IDC_CONF_HINT, g_app.fontSmall);

    // -------------------- Page 1: Uninstalling --------------------
    g_app.hUnTarget = AddCtrl(PAGE_UNINSTALLING, L"STATIC", L"目标目录：",
                              SS_LEFT | SS_PATHELLIPSIS, 0, 22, kHeaderH + 16, kClientW - 44, 22,
                              IDC_UN_TARGET, g_app.fontBold);

    g_app.hUnCurrent = AddCtrl(PAGE_UNINSTALLING, L"STATIC", L"准备移除补丁文件...",
                               SS_LEFT | SS_PATHELLIPSIS, 0, 22, kHeaderH + 46, kClientW - 44, 20,
                               IDC_UN_CURRENT, g_app.fontNormal);

    g_app.hUnProg = AddCtrl(PAGE_UNINSTALLING, PROGRESS_CLASSW, L"",
                            PBS_SMOOTH, 0, 22, kHeaderH + 74, kClientW - 44, 24,
                            IDC_UN_PROG, nullptr);

    g_app.hUnStats = AddCtrl(PAGE_UNINSTALLING, L"STATIC", L"0.0%",
                             SS_RIGHT, 0, 22, kHeaderH + 104, kClientW - 44, 20,
                             IDC_UN_STATS, g_app.fontSmall);

    g_app.hUnLog = AddCtrl(PAGE_UNINSTALLING, L"EDIT", L"",
                           WS_BORDER | WS_VSCROLL | ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL,
                           0, 22, kHeaderH + 132, kClientW - 44, 194,
                           IDC_UN_LOG, g_app.fontMono);

    // -------------------- Page 2: Finish --------------------
    g_app.hFinTitle = AddCtrl(PAGE_FINISH, L"STATIC", L"卸载已完成",
                              SS_LEFT, 0, kSidebarW + 24, 30, kClientW - kSidebarW - 44, 34,
                              IDC_FIN_TITLE, g_app.fontTitle);

    g_app.hFinBody = AddCtrl(PAGE_FINISH, L"STATIC", L"",
                             SS_LEFT, 0, kSidebarW + 24, 78, kClientW - kSidebarW - 44, 260,
                             IDC_FIN_BODY, g_app.fontNormal);

    g_app.hFinHint = AddCtrl(PAGE_FINISH, L"STATIC", L"点击“完成”关闭卸载程序。",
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

    int iconSz = g_app.S(96);
    if (g_app.iconLarge) {
        int pad = g_app.S(10);
        int bx = (sw - iconSz) / 2 - pad;
        int by = g_app.S(46) - pad;
        int br = g_app.S(16);
        HBRUSH cardBrush = CreateSolidBrush(RGB(255, 255, 255));
        HPEN cardPen = CreatePen(PS_SOLID, 1, RGB(210, 228, 248));
        HGDIOBJ oldB = SelectObject(hdc, cardBrush);
        HGDIOBJ oldP = SelectObject(hdc, cardPen);
        RoundRect(hdc, bx, by, bx + iconSz + pad * 2, by + iconSz + pad * 2, br, br);
        SelectObject(hdc, oldB);
        SelectObject(hdc, oldP);
        DeleteObject(cardBrush);
        DeleteObject(cardPen);

        DrawIconEx(hdc, (sw - iconSz) / 2, g_app.S(46), g_app.iconLarge,
                   iconSz, iconSz, 0, nullptr, DI_NORMAL);
    }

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
    DrawTextW(hdc, L"简体中文重编译汉化补丁\n卸载程序", -1, &rcSub, DT_CENTER | DT_WORDBREAK);

    RECT rcFoot = {g_app.S(12), contentH - g_app.S(46), sw - g_app.S(12), contentH - g_app.S(14)};
    SetTextColor(hdc, RGB(195, 222, 250));
    DrawTextW(hdc, L"基于 MITNC-1.0 协议发布", -1, &rcFoot, DT_CENTER | DT_SINGLELINE);

    SelectObject(hdc, oldFont);
}

void PaintHeaderBanner(HDC hdc, int cw, const wchar_t* title, const wchar_t* subtitle) {
    int hh = g_app.S(kHeaderH);
    RECT rc = {0, 0, cw, hh};
    FillRect(hdc, &rc, g_app.brushWhite);

    HPEN pen = CreatePen(PS_SOLID, 1, RGB(214, 220, 228));
    HGDIOBJ oldPen = SelectObject(hdc, pen);
    MoveToEx(hdc, 0, hh - 1, nullptr);
    LineTo(hdc, cw, hh - 1);
    SelectObject(hdc, oldPen);
    DeleteObject(pen);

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
    if (cw <= 0 || ch <= 0) {
        EndPaint(hwnd, &ps);
        return;
    }

    HDC memDc = CreateCompatibleDC(hdc);
    HBITMAP memBmp = memDc ? CreateCompatibleBitmap(hdc, cw, ch) : nullptr;
    HGDIOBJ oldBmp = (memDc && memBmp) ? SelectObject(memDc, memBmp) : nullptr;
    HDC drawDc = (memDc && memBmp) ? memDc : hdc;

    int footerTop = ch - g_app.S(kFooterH);

    RECT rcFooter = {0, footerTop, cw, ch};
    FillRect(drawDc, &rcFooter, g_app.brushFooter);
    HPEN sepPen = CreatePen(PS_SOLID, 1, RGB(214, 220, 228));
    HGDIOBJ oldPen = SelectObject(drawDc, sepPen);
    MoveToEx(drawDc, 0, footerTop, nullptr);
    LineTo(drawDc, cw, footerTop);
    SelectObject(drawDc, oldPen);
    DeleteObject(sepPen);

    if (g_app.page == PAGE_CONFIRM || g_app.page == PAGE_FINISH) {
        RECT rcRight = {g_app.S(kSidebarW), 0, cw, footerTop};
        FillRect(drawDc, &rcRight, g_app.brushWhite);
        PaintSidebar(drawDc, footerTop);
    } else {
        RECT rcBody = {0, g_app.S(kHeaderH), cw, footerTop};
        FillRect(drawDc, &rcBody, g_app.brushBg);
        PaintHeaderBanner(drawDc, cw, L"正在卸载汉化补丁",
                          L"正在移除汉化补丁安装过程中释放的文件，请稍候...");
    }

    if (memDc && memBmp) {
        BitBlt(hdc, 0, 0, cw, ch, memDc, 0, 0, SRCCOPY);
        SelectObject(memDc, oldBmp);
        DeleteObject(memBmp);
        DeleteDC(memDc);
    } else {
        if (memBmp) DeleteObject(memBmp);
        if (memDc) DeleteDC(memDc);
    }

    EndPaint(hwnd, &ps);
}

LRESULT CALLBACK UninstallerWndProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    switch (msg) {
    case WM_ERASEBKGND:
        return 1;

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

        if (g_app.page == PAGE_CONFIRM || g_app.page == PAGE_FINISH) {
            if (id == IDC_CONF_TITLE || id == IDC_FIN_TITLE) {
                SetTextColor(hdc, RGB(24, 62, 114));
            } else if (id == IDC_CONF_SAVE_HINT) {
                SetTextColor(hdc, g_app.saveDirDetectedAtStart ? RGB(178, 76, 0) : RGB(105, 115, 130));
            } else if (id == IDC_CONF_HINT || id == IDC_FIN_HINT) {
                SetTextColor(hdc, RGB(105, 115, 130));
            } else {
                SetTextColor(hdc, RGB(34, 42, 54));
            }
            return reinterpret_cast<LRESULT>(g_app.brushWhite);
        }

        if (id == IDC_UN_LOG) {
            SetBkMode(hdc, OPAQUE);
            SetBkColor(hdc, RGB(255, 255, 255));
            SetTextColor(hdc, RGB(32, 38, 46));
            return reinterpret_cast<LRESULT>(g_app.brushWhite);
        }

        if (id == IDC_UN_STATS) {
            SetTextColor(hdc, RGB(90, 102, 118));
        } else {
            SetTextColor(hdc, RGB(30, 38, 48));
        }
        return reinterpret_cast<LRESULT>(g_app.brushBg);
    }

    case WM_CTLCOLORBTN: {
        HDC hdc = reinterpret_cast<HDC>(wParam);
        SetBkMode(hdc, TRANSPARENT);
        if (g_app.page == PAGE_CONFIRM || g_app.page == PAGE_FINISH) {
            return reinterpret_cast<LRESULT>(g_app.brushWhite);
        }
        return reinterpret_cast<LRESULT>(g_app.brushBg);
    }

    case WM_COMMAND: {
        int id = LOWORD(wParam);
        int code = HIWORD(wParam);
        if (id == IDC_BTN_NEXT && code == BN_CLICKED) {
            HandleNextClick();
            return 0;
        }
        if (id == IDC_BTN_CANCEL && code == BN_CLICKED) {
            HandleCancelClick();
            return 0;
        }
        break;
    }

    case WM_APP_UNINST_PROGRESS: {
        std::unique_ptr<ProgressMsg> p(reinterpret_cast<ProgressMsg*>(lParam));
        if (p && g_app.page == PAGE_UNINSTALLING) {
            int permille = 0;
            double pct = 0.0;
            if (p->totalItems > 0) {
                pct = 100.0 * static_cast<double>(p->doneItems) / static_cast<double>(p->totalItems);
                if (pct > 100.0) pct = 100.0;
                permille = static_cast<int>(pct * 10.0 + 0.5);
            }
            SetProgressPosImmediate(g_app.hUnProg, permille);

            if (!p->currentItem.empty()) {
                size_t dispIdx = (p->doneItems < p->totalItems) ? (p->doneItems + 1) : p->totalItems;
                std::wstring cur = L"正在移除 ( " + std::to_wstring(dispIdx) + L" / " +
                                   std::to_wstring(p->totalItems) + L" )：" + p->currentItem;
                SetWindowTextW(g_app.hUnCurrent, cur.c_str());
            } else {
                SetWindowTextW(g_app.hUnCurrent, L"汉化补丁清理流程已完成！");
            }

            wchar_t statBuf[128];
            swprintf_s(statBuf, L"%.1f%%   (%zu / %zu)", pct, p->doneItems, p->totalItems);
            SetWindowTextW(g_app.hUnStats, statBuf);
        }
        return 0;
    }

    case WM_APP_UNINST_LOG: {
        std::unique_ptr<std::wstring> line(reinterpret_cast<std::wstring*>(lParam));
        if (line) {
            AppendLogText(*line);
        }
        return 0;
    }

    case WM_APP_UNINST_RETRY: {
        auto* req = reinterpret_cast<RetryRequest*>(lParam);
        std::wstring reason;
        if (req->winErr == ERROR_SHARING_VIOLATION || req->winErr == ERROR_LOCK_VIOLATION) {
            reason = L"无法删除以下文件（文件正被其他程序占用，可能是运行中的游戏或启动器）：";
        } else if (req->winErr == ERROR_ACCESS_DENIED) {
            reason = L"无法删除以下文件（拒绝访问：可能权限不足或被安全软件锁定）：";
        } else {
            reason = L"无法删除以下文件：";
        }
        std::wstring msg = reason + L"\n\n" + req->targetPath +
                           L"\n\n错误代码：" + std::to_wstring(req->winErr) +
                           L"\n\n请先关闭正在运行的游戏或启动器，然后点击“重试”，或点击“忽略”跳过该文件。";
        return MessageBoxW(hwnd, msg.c_str(), L"文件删除受阻",
                           MB_ABORTRETRYIGNORE | MB_ICONWARNING | MB_SETFOREGROUND);
    }

    case WM_APP_UNINST_DONE: {
        if (g_app.workThread.joinable()) g_app.workThread.join();
        g_app.running = false;
        g_app.completed = true;
        std::unique_ptr<UninstallResult> r(reinterpret_cast<UninstallResult*>(lParam));
        if (r) {
            g_app.result = *r;
        }
        g_app.scheduleSelfDelete = !g_app.result.aborted;
        SetProgressPosImmediate(g_app.hUnProg, 1000);
        SwitchPage(PAGE_FINISH);
        return 0;
    }

    case WM_CLOSE:
        HandleCancelClick();
        return 0;

    case WM_DESTROY:
        if (g_app.workThread.joinable()) g_app.workThread.join();
        PostQuitMessage(0);
        return 0;

    default:
        break;
    }
    return DefWindowProcW(hwnd, msg, wParam, lParam);
}

int TryRunSelfTest(const std::wstring& exePath, const std::wstring& targetDir, int argc, wchar_t** argv) {
    if (argc < 2) return -1;
    std::wstring mode = argv[1];
    if (mode != L"--self-test-uninstall") return -1;

    bool deleteSave = false;
    bool selfDelete = false;
    for (int i = 2; i < argc; ++i) {
        if (wcscmp(argv[i], L"--delete-save") == 0) {
            deleteSave = true;
        } else if (wcscmp(argv[i], L"--self-delete") == 0) {
            selfDelete = true;
        }
    }

    UninstallManifest manifest;
    std::wstring err;
    if (!ReadUninstallManifestFromExe(exePath, manifest, err)) {
        return 2;
    }

    UninstallResult res = ExecuteUninstallCore(
        targetDir, manifest, deleteSave, false, nullptr, nullptr, nullptr);
    if (res.aborted || res.failedFiles > 0) {
        return 3;
    }
    if (selfDelete) {
        LaunchDelayedSelfDelete(exePath);
    }
    return 0;
}

} // namespace

int WINAPI wWinMain(HINSTANCE hInst, HINSTANCE, PWSTR, int nCmdShow) {
    wchar_t exePathBuf[MAX_PATH * 4] = {};
    DWORD exeLen = GetModuleFileNameW(nullptr, exePathBuf, _countof(exePathBuf));
    if (exeLen == 0 || exeLen >= _countof(exePathBuf)) {
        MessageBoxW(nullptr, L"无法获取卸载程序路径。", kAppTitle, MB_OK | MB_ICONERROR);
        return 1;
    }

    std::wstring exePath(exePathBuf, exeLen);
    size_t slash = exePath.find_last_of(L"\\/");
    std::wstring targetDir = (slash != std::wstring::npos) ? exePath.substr(0, slash) : L"";
    if (targetDir.size() == 2 && targetDir[1] == L':') {
        targetDir.push_back(L'\\');
    }

    int argc = 0;
    wchar_t** argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (argv) {
        int testRc = TryRunSelfTest(exePath, targetDir, argc, argv);
        LocalFree(argv);
        if (testRc >= 0) {
            return testRc;
        }
    }

    INITCOMMONCONTROLSEX icc = {sizeof(icc), ICC_PROGRESS_CLASS | ICC_STANDARD_CLASSES};
    InitCommonControlsEx(&icc);

    std::wstring manifestErr;
    if (!ReadUninstallManifestFromExe(exePath, g_app.manifest, manifestErr)) {
        MessageBoxW(
            nullptr,
            (manifestErr + L"\n\n为避免误删原版游戏文件，卸载程序已中止。").c_str(),
            kAppTitle, MB_OK | MB_ICONERROR);
        return 1;
    }

    g_app.hInst = hInst;
    g_app.selfExePath = exePath;
    g_app.targetDir = targetDir;
    g_app.saveDirDetectedAtStart = IsDirectoryPath(JoinPath(targetDir, L"1st_beat\\savedata_recompile"));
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

    g_app.iconLarge = static_cast<HICON>(LoadImageW(hInst, MAKEINTRESOURCEW(IDI_UNINSTALLER_ICON),
                                                    IMAGE_ICON, g_app.S(96), g_app.S(96), LR_DEFAULTCOLOR));
    g_app.iconBanner = static_cast<HICON>(LoadImageW(hInst, MAKEINTRESOURCEW(IDI_UNINSTALLER_ICON),
                                                     IMAGE_ICON, g_app.S(44), g_app.S(44), LR_DEFAULTCOLOR));
    g_app.iconSmall = static_cast<HICON>(LoadImageW(hInst, MAKEINTRESOURCEW(IDI_UNINSTALLER_ICON),
                                                    IMAGE_ICON, GetSystemMetrics(SM_CXSMICON),
                                                    GetSystemMetrics(SM_CYSMICON), LR_DEFAULTCOLOR));

    WNDCLASSEXW wc = {};
    wc.cbSize = sizeof(wc);
    wc.style = CS_HREDRAW | CS_VREDRAW;
    wc.lpfnWndProc = UninstallerWndProc;
    wc.hInstance = hInst;
    wc.hIcon = g_app.iconBanner ? g_app.iconBanner : LoadIconW(nullptr, IDI_APPLICATION);
    wc.hIconSm = g_app.iconSmall ? g_app.iconSmall : wc.hIcon;
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.hbrBackground = g_app.brushBg;
    wc.lpszClassName = kWndClass;
    if (!RegisterClassExW(&wc)) {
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
        return 1;
    }

    CreateAllControls();
    SwitchPage(PAGE_CONFIRM);

    ShowWindow(g_app.hWnd, nCmdShow);
    UpdateWindow(g_app.hWnd);

    MSG msg;
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        if (!IsDialogMessageW(g_app.hWnd, &msg)) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }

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

    if (g_app.scheduleSelfDelete) {
        LaunchDelayedSelfDelete(g_app.selfExePath);
    }

    return 0;
}
