#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <string>
#include <vector>

namespace abinst {

struct ResourceManifest {
    std::vector<std::wstring> files; // Backslash-normalized relative paths under 1st_beat
};

struct VerifyResult {
    bool dirExists = false;
    bool has1stBeatDir = false;
    size_t totalExpected = 0;
    size_t missingCount = 0;
    std::vector<std::wstring> sampleMissing;

    bool isComplete() const {
        return dirExists && has1stBeatDir && totalExpected > 0 && missingCount == 0;
    }
};

// Parse SiglusMovieFF.resources.txt (UTF-8 text) into a ResourceManifest.
bool ParseResourceManifest(const std::string& utf8Content,
                           ResourceManifest& outManifest,
                           std::wstring& outError);

// Normalize a manually chosen or typed directory path.
// Fool-proof rule: if the final path segment is "1st_beat" (case-insensitive),
// automatically move up to its parent directory and set outAdjustedFromInner = true.
std::wstring NormalizeSelectedGameDir(const std::wstring& inputPath,
                                      bool* outAdjustedFromInner = nullptr);

// Verify whether rootDir (the outer directory containing 1st_beat\) has all original resources.
VerifyResult VerifyGameDir(const std::wstring& rootDir, const ResourceManifest& manifest);

// Scan registry + all local fixed/removable drives in parallel to find all
// complete original Angel Beats! -1st beat- directories.
void ScanForGameDirs(
    const ResourceManifest& manifest,
    const std::atomic<bool>& cancelFlag,
    const std::function<void(const std::wstring& foundRootDir)>& onFound,
    const std::function<void(uint64_t scannedDirs, const std::wstring& currentDir)>& onProgress);

// Locate SiglusDebugger3.dll inside the target game directory (both root and 1st_beat).
std::vector<std::wstring> FindSiglusDebuggerFiles(const std::wstring& targetRootDir);

// Backup and remove a file by renaming it to "<path>.bak" (or ".bak.1", ".bak.2", ... if occupied).
bool BackupAndRemoveFile(const std::wstring& path,
                         std::wstring& outBackupPath,
                         uint32_t* outWinErr = nullptr);

// Remove a file, clearing read-only/hidden attributes first if needed.
bool DeleteFileForce(const std::wstring& path, uint32_t* outWinErr = nullptr);

} // namespace abinst
