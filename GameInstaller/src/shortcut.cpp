#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shlobj.h>
#include <shobjidl.h>
#include <propsys.h>
#include <objbase.h>

#include <cstring>

#include "shortcut.h"

namespace abinst {

namespace {

constexpr wchar_t kShortcutDisplayName[] = L"Angel Beats! -1st beat- 简体中文版";
constexpr wchar_t kUninstallShortcutDisplayName[] = L"移除 Angel Beats! -1st beat- 简体中文汉化补丁";
constexpr wchar_t kLegacyUninstallShortcutDisplayName[] = L"卸载 Angel Beats! -1st beat- 简体中文汉化补丁";
constexpr wchar_t kStartMenuFolderName[] = L"Angel Beats! -1st beat-";
constexpr wchar_t kShortcutDescription[] = L"启动《Angel Beats! -1st beat-》简体中文汉化版（GameLauncher）";
constexpr wchar_t kUninstallShortcutDescription[] = L"移除《Angel Beats! -1st beat-》简体中文汉化补丁";
constexpr wchar_t kLauncherAumid[] = L"AB1stBeat.CHS.GameLauncher";
constexpr wchar_t kRemoverAumid[] = L"AB1stBeat.CHS.RemovePatch";

// {9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}, 5  (System.AppUserModel.ID)
constexpr PROPERTYKEY kPkeyAppUserModelId = {
    {0x9F4C2855, 0x9F79, 0x4B39, {0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3}},
    5
};
// {9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}, 23 (System.AppUserModel.ExcludedFromLauncher)
constexpr PROPERTYKEY kPkeyAppUserModelExcludedFromLauncher = {
    {0x9F4C2855, 0x9F79, 0x4B39, {0xA8, 0xD0, 0xE1, 0xD4, 0x2D, 0xE1, 0xD5, 0xF3}},
    23
};

std::wstring GetKnownFolder(REFKNOWNFOLDERID id) {
    PWSTR raw = nullptr;
    if (SUCCEEDED(SHGetKnownFolderPath(id, 0, nullptr, &raw)) && raw) {
        std::wstring s(raw);
        CoTaskMemFree(raw);
        return s;
    }
    return std::wstring();
}

std::wstring TrimTrailingSlash(std::wstring s) {
    while (s.size() > 3 && (s.back() == L'\\' || s.back() == L'/')) {
        s.pop_back();
    }
    return s;
}

} // namespace

bool CreateShellShortcut(const std::wstring& lnkPath,
                         const std::wstring& targetExe,
                         const std::wstring& workingDir,
                         const std::wstring& description,
                         const std::wstring& iconPath,
                         int iconIndex,
                         std::wstring& outError,
                         const std::wstring& appUserModelId,
                         bool forceIncludeInLauncher) {
    IShellLinkW* psl = nullptr;
    HRESULT hr = CoCreateInstance(CLSID_ShellLink, nullptr, CLSCTX_INPROC_SERVER,
                                  IID_IShellLinkW, reinterpret_cast<void**>(&psl));
    if (FAILED(hr) || !psl) {
        outError = L"初始化快捷方式组件失败 (IShellLinkW)。";
        return false;
    }

    psl->SetPath(targetExe.c_str());
    psl->SetWorkingDirectory(workingDir.c_str());
    if (!description.empty()) {
        psl->SetDescription(description.c_str());
    }
    if (!iconPath.empty()) {
        psl->SetIconLocation(iconPath.c_str(), iconIndex);
    }

    if (!appUserModelId.empty() || forceIncludeInLauncher) {
        IPropertyStore* pps = nullptr;
        if (SUCCEEDED(psl->QueryInterface(IID_IPropertyStore, reinterpret_cast<void**>(&pps))) && pps) {
            if (!appUserModelId.empty()) {
                size_t bytes = (appUserModelId.size() + 1) * sizeof(wchar_t);
                LPWSTR copy = static_cast<LPWSTR>(CoTaskMemAlloc(bytes));
                if (copy) {
                    std::memcpy(copy, appUserModelId.c_str(), bytes);
                    PROPVARIANT pv;
                    PropVariantInit(&pv);
                    pv.vt = VT_LPWSTR;
                    pv.pwszVal = copy;
                    pps->SetValue(kPkeyAppUserModelId, pv);
                    PropVariantClear(&pv);
                }
            }
            if (forceIncludeInLauncher) {
                PROPVARIANT pv;
                PropVariantInit(&pv);
                pv.vt = VT_UI4;
                pv.ulVal = 0;
                pps->SetValue(kPkeyAppUserModelExcludedFromLauncher, pv);
                PropVariantClear(&pv);
            }
            pps->Commit();
            pps->Release();
        }
    }

    IPersistFile* ppf = nullptr;
    hr = psl->QueryInterface(IID_IPersistFile, reinterpret_cast<void**>(&ppf));
    if (FAILED(hr) || !ppf) {
        psl->Release();
        outError = L"获取快捷方式保存接口失败 (IPersistFile)。";
        return false;
    }

    hr = ppf->Save(lnkPath.c_str(), TRUE);
    ppf->Release();
    psl->Release();

    if (FAILED(hr)) {
        outError = L"写入快捷方式文件失败：" + lnkPath;
        return false;
    }
    return true;
}

bool CreateDesktopGameShortcut(const std::wstring& installRootDir,
                               std::wstring& outCreatedPath,
                               std::wstring& outError) {
    std::wstring desktop = GetKnownFolder(FOLDERID_Desktop);
    if (desktop.empty()) {
        desktop = GetKnownFolder(FOLDERID_PublicDesktop);
    }
    if (desktop.empty()) {
        outError = L"无法获取桌面目录路径。";
        return false;
    }

    std::wstring root = TrimTrailingSlash(installRootDir);
    std::wstring exe = root + L"\\GameLauncher.exe";
    std::wstring lnk = desktop + L"\\" + kShortcutDisplayName + L".lnk";

    if (!CreateShellShortcut(lnk, exe, root, kShortcutDescription, exe, 0, outError)) {
        return false;
    }
    outCreatedPath = lnk;
    return true;
}

bool CreateStartMenuGameShortcut(const std::wstring& installRootDir,
                                 std::wstring& outCreatedPath,
                                 std::wstring& outError) {
    std::wstring programs = GetKnownFolder(FOLDERID_Programs);
    if (programs.empty()) {
        programs = GetKnownFolder(FOLDERID_CommonPrograms);
    }
    if (programs.empty()) {
        outError = L"无法获取开始菜单程序目录路径。";
        return false;
    }

    std::wstring folder = programs + L"\\" + kStartMenuFolderName;
    CreateDirectoryW(folder.c_str(), nullptr);

    std::wstring root = TrimTrailingSlash(installRootDir);
    std::wstring exe = root + L"\\GameLauncher.exe";
    std::wstring lnk = folder + L"\\" + kShortcutDisplayName + L".lnk";

    if (!CreateShellShortcut(lnk, exe, root, kShortcutDescription, exe, 0, outError, kLauncherAumid, false)) {
        return false;
    }
    outCreatedPath = lnk;
    return true;
}

bool CreateStartMenuUninstallShortcut(const std::wstring& installRootDir,
                                      std::wstring& outCreatedPath,
                                      std::wstring& outFolderPath,
                                      std::wstring& outError) {
    std::wstring programs = GetKnownFolder(FOLDERID_Programs);
    if (programs.empty()) {
        programs = GetKnownFolder(FOLDERID_CommonPrograms);
    }
    if (programs.empty()) {
        outError = L"无法获取开始菜单程序目录路径。";
        return false;
    }

    std::wstring folder = programs + L"\\" + kStartMenuFolderName;
    CreateDirectoryW(folder.c_str(), nullptr);

    // Clean up legacy "卸载 ..." shortcut if present so Windows Start Menu doesn't keep a hidden ghost entry.
    std::wstring legacyLnk = folder + L"\\" + kLegacyUninstallShortcutDisplayName + L".lnk";
    DeleteFileW(legacyLnk.c_str());

    std::wstring root = TrimTrailingSlash(installRootDir);
    std::wstring exe = root + L"\\Uninstall_CHS.exe";
    std::wstring lnk = folder + L"\\" + kUninstallShortcutDisplayName + L".lnk";

    if (!CreateShellShortcut(lnk, exe, root, kUninstallShortcutDescription, exe, 0, outError, kRemoverAumid, true)) {
        return false;
    }
    outCreatedPath = lnk;
    outFolderPath = folder;
    return true;
}

} // namespace abinst
