#pragma once

#include <string>

namespace abinst {

// Create a Windows .lnk shortcut pointing to targetExe.
bool CreateShellShortcut(const std::wstring& lnkPath,
                         const std::wstring& targetExe,
                         const std::wstring& workingDir,
                         const std::wstring& description,
                         const std::wstring& iconPath,
                         int iconIndex,
                         std::wstring& outError,
                         const std::wstring& appUserModelId = L"",
                         bool forceIncludeInLauncher = false);

// Helper to create the Desktop shortcut for GameLauncher.exe.
bool CreateDesktopGameShortcut(const std::wstring& installRootDir,
                               std::wstring& outCreatedPath,
                               std::wstring& outError);

// Helper to create the Start Menu shortcut for GameLauncher.exe.
bool CreateStartMenuGameShortcut(const std::wstring& installRootDir,
                                 std::wstring& outCreatedPath,
                                 std::wstring& outError);

// Helper to create the Start Menu shortcut for Uninstall_CHS.exe.
bool CreateStartMenuUninstallShortcut(const std::wstring& installRootDir,
                                      std::wstring& outCreatedPath,
                                      std::wstring& outFolderPath,
                                      std::wstring& outError);

} // namespace abinst
