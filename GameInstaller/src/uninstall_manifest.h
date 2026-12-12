#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace abinst {

constexpr wchar_t kUninstallerExeName[] = L"Uninstall_CHS.exe";
constexpr wchar_t kUninstallRegSubKey[] =
    L"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\AngelBeats_1st_beat_CHS_Patch";

struct BackupPair {
    std::wstring relOrigPath;   // Relative to game root (backslash-normalized)
    std::wstring relBackupPath; // Relative to game root (backslash-normalized)
};

struct UninstallManifest {
    std::vector<std::wstring> files;        // Relative paths of patch files extracted during install
    std::vector<BackupPair> backups;        // Original -> Backup relative paths (e.g. SiglusDebugger3.dll)
    std::vector<std::wstring> shortcuts;    // Full paths of created .lnk shortcuts
    std::vector<std::wstring> shortcutDirs; // Full paths of created Start Menu folders
};

// Write (or replace existing) embedded manifest trailer at the end of uninstallerExePath.
bool WriteUninstallManifestToExe(const std::wstring& uninstallerExePath,
                                 const UninstallManifest& manifest,
                                 std::wstring& outError);

// Read embedded manifest trailer from the end of uninstallerExePath.
bool ReadUninstallManifestFromExe(const std::wstring& uninstallerExePath,
                                  UninstallManifest& outManifest,
                                  std::wstring& outError);

// Register / unregister Windows Add/Remove Programs entry for the Chinese patch.
bool RegisterPatchUninstallerInRegistry(const std::wstring& installRootDir,
                                        const std::wstring& uninstallerExePath,
                                        uint64_t estimatedSizeBytes);
bool UnregisterPatchUninstallerInRegistry(const std::wstring& expectedInstallRootDir);

// Standalone UTF-8 <-> UTF-16 helpers for manifest & uninstaller.
std::wstring ManifestUtf8ToWide(const std::string& utf8);
std::string ManifestWideToUtf8(const std::wstring& wide);

} // namespace abinst
