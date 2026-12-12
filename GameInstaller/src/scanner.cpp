#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include "archive.h"
#include "scanner.h"

#include <algorithm>
#include <chrono>
#include <cwctype>
#include <mutex>
#include <thread>
#include <unordered_set>

namespace abinst {

namespace {

bool IsDirectory(const std::wstring& path) {
    DWORD attrs = GetFileAttributesW(path.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

bool IsRegularFile(const std::wstring& path) {
    DWORD attrs = GetFileAttributesW(path.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES && (attrs & FILE_ATTRIBUTE_DIRECTORY) == 0;
}

std::wstring ToLowerWide(const std::wstring& s) {
    std::wstring out = s;
    for (wchar_t& c : out) {
        c = static_cast<wchar_t>(std::towlower(c));
    }
    return out;
}

std::wstring TrimPath(const std::wstring& raw) {
    size_t start = 0;
    size_t end = raw.size();
    while (start < end && (raw[start] == L' ' || raw[start] == L'\t' || raw[start] == L'\r' || raw[start] == L'\n' || raw[start] == L'"')) {
        ++start;
    }
    while (end > start && (raw[end - 1] == L' ' || raw[end - 1] == L'\t' || raw[end - 1] == L'\r' || raw[end - 1] == L'\n' || raw[end - 1] == L'"')) {
        --end;
    }
    std::wstring s = raw.substr(start, end - start);
    for (wchar_t& c : s) {
        if (c == L'/') c = L'\\';
    }
    // Strip trailing slashes except for drive root like "C:\"
    while (s.size() > 3 && s.back() == L'\\') {
        s.pop_back();
    }
    return s;
}

std::wstring CanonicalKey(const std::wstring& path) {
    std::wstring s = TrimPath(path);
    // Resolve canonical full path if possible.
    wchar_t buf[MAX_PATH * 4] = {};
    DWORD n = GetFullPathNameW(s.c_str(), _countof(buf), buf, nullptr);
    if (n > 0 && n < _countof(buf)) {
        s.assign(buf, n);
        while (s.size() > 3 && s.back() == L'\\') {
            s.pop_back();
        }
    }
    return ToLowerWide(s);
}

bool QuickCheckBeatDir(const std::wstring& beatDir) {
    // Fast 3-file Angel Beats! -1st beat- signature pre-check before verifying all 3178 files.
    return IsRegularFile(beatDir + L"\\dat\\ab1stcg.dbs") &&
           IsRegularFile(beatDir + L"\\bgm\\HeartilySong.ogg") &&
           IsRegularFile(beatDir + L"\\g00\\achievement_popup_bg01.g00");
}

bool ShouldSkipRootDir(const wchar_t* name) {
    static const wchar_t* const kSkipRoot[] = {
        L"windows",
        L"$recycle.bin",
        L"system volume information",
        L"recovery",
        L"perflogs",
        L"msocache",
        L"config.msi",
        L"$windows.~bt",
        L"$winreagent",
        L"windows.old",
        L"onedrivetemp",
        L"boot",
        L"efi",
    };
    for (const wchar_t* skip : kSkipRoot) {
        if (_wcsicmp(name, skip) == 0) return true;
    }
    return false;
}

bool ShouldSkipAnyDir(const wchar_t* name) {
    static const wchar_t* const kSkipAny[] = {
        L".git",
        L".svn",
        L".hg",
        L"node_modules",
        L"__pycache__",
        L".venv",
        L"winsxs",
        L"package cache",
        L"assembly",
        L"servicing",
        L"installer",
        L"$recycle.bin",
        L"system volume information",
    };
    for (const wchar_t* skip : kSkipAny) {
        if (_wcsicmp(name, skip) == 0) return true;
    }
    return false;
}

std::wstring ReadRegString(HKEY root, const wchar_t* subKey, const wchar_t* valueName, REGSAM viewFlag) {
    HKEY hk = nullptr;
    if (RegOpenKeyExW(root, subKey, 0, KEY_READ | viewFlag, &hk) != ERROR_SUCCESS) {
        return std::wstring();
    }
    DWORD type = 0;
    DWORD bytes = 0;
    std::wstring result;
    if (RegQueryValueExW(hk, valueName, nullptr, &type, nullptr, &bytes) == ERROR_SUCCESS &&
        (type == REG_SZ || type == REG_EXPAND_SZ) && bytes >= sizeof(wchar_t)) {
        std::vector<wchar_t> buf(bytes / sizeof(wchar_t) + 2, L'\0');
        if (RegQueryValueExW(hk, valueName, nullptr, &type, reinterpret_cast<LPBYTE>(buf.data()), &bytes) == ERROR_SUCCESS) {
            result = buf.data();
        }
    }
    RegCloseKey(hk);
    return result;
}

std::vector<std::wstring> GatherPriorityCandidates() {
    std::vector<std::wstring> out;
    const REGSAM views[2] = { KEY_WOW64_32KEY, KEY_WOW64_64KEY };
    const HKEY roots[2] = { HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER };
    const wchar_t* keys[2] = {
        L"SOFTWARE\\Key\\AngelBeats!",
        L"SOFTWARE\\VisualArt's\\AngelBeats!"
    };
    const wchar_t* values[3] = { L"exe_dir", L"dat_dir", L"InstallLocation" };

    for (HKEY root : roots) {
        for (REGSAM view : views) {
            for (const wchar_t* key : keys) {
                for (const wchar_t* val : values) {
                    std::wstring p = ReadRegString(root, key, val, view);
                    if (!p.empty()) {
                        out.push_back(NormalizeSelectedGameDir(p));
                    }
                }
            }
        }
    }

    // Also check current installer directory and its parent.
    wchar_t exePath[MAX_PATH * 2] = {};
    DWORD n = GetModuleFileNameW(nullptr, exePath, _countof(exePath));
    if (n > 0 && n < _countof(exePath)) {
        std::wstring s(exePath, n);
        size_t pos = s.find_last_of(L"\\/");
        if (pos != std::wstring::npos) {
            std::wstring exeDir = s.substr(0, pos);
            out.push_back(exeDir);
            size_t pos2 = exeDir.find_last_of(L"\\/");
            if (pos2 != std::wstring::npos) {
                out.push_back(exeDir.substr(0, pos2));
            }
        }
    }
    return out;
}

} // namespace

bool ParseResourceManifest(const std::string& utf8Content,
                           ResourceManifest& outManifest,
                           std::wstring& outError) {
    outManifest.files.clear();

    size_t pos = 0;
    if (utf8Content.size() >= 3 &&
        static_cast<unsigned char>(utf8Content[0]) == 0xEF &&
        static_cast<unsigned char>(utf8Content[1]) == 0xBB &&
        static_cast<unsigned char>(utf8Content[2]) == 0xBF) {
        pos = 3;
    }

    size_t expectedCount = 0;
    bool hasExpected = false;

    while (pos < utf8Content.size()) {
        size_t end = utf8Content.find('\n', pos);
        if (end == std::string::npos) end = utf8Content.size();
        std::string line = utf8Content.substr(pos, end - pos);
        pos = (end < utf8Content.size()) ? end + 1 : end;

        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty()) continue;

        if (line[0] == '#') {
            const char* p = line.c_str() + 1;
            while (*p == ' ' || *p == '\t') ++p;
            if (_strnicmp(p, "count=", 6) == 0) {
                char* endp = nullptr;
                unsigned long v = strtoul(p + 6, &endp, 10);
                if (endp && endp != p + 6 && v > 0 && v < 1000000) {
                    expectedCount = static_cast<size_t>(v);
                    hasExpected = true;
                }
            }
            continue;
        }

        std::wstring rel = Utf8ToWide(line);
        for (wchar_t& c : rel) {
            if (c == L'/') c = L'\\';
        }
        if (!rel.empty()) {
            outManifest.files.push_back(std::move(rel));
        }
    }

    if (outManifest.files.empty()) {
        outError = L"内置原版游戏资源清单为空。";
        return false;
    }
    if (hasExpected && outManifest.files.size() != expectedCount) {
        outError = L"内置原版游戏资源清单条目数不匹配。";
        return false;
    }
    return true;
}

std::wstring NormalizeSelectedGameDir(const std::wstring& inputPath,
                                      bool* outAdjustedFromInner) {
    if (outAdjustedFromInner) *outAdjustedFromInner = false;

    std::wstring s = TrimPath(inputPath);
    if (s.empty()) return s;

    // Resolve relative paths cleanly if the path looks valid.
    wchar_t fullBuf[MAX_PATH * 4] = {};
    DWORD n = GetFullPathNameW(s.c_str(), _countof(fullBuf), fullBuf, nullptr);
    if (n > 0 && n < _countof(fullBuf)) {
        s.assign(fullBuf, n);
        while (s.size() > 3 && s.back() == L'\\') {
            s.pop_back();
        }
    }

    // Check if the final segment is "1st_beat" (case-insensitive).
    size_t slash = s.find_last_of(L'\\');
    if (slash != std::wstring::npos && slash + 1 < s.size()) {
        std::wstring leaf = s.substr(slash + 1);
        if (_wcsicmp(leaf.c_str(), L"1st_beat") == 0) {
            std::wstring parent = s.substr(0, slash);
            // Handle drive root like "E:" -> "E:\"
            if (parent.size() == 2 && parent[1] == L':') {
                parent.push_back(L'\\');
            }
            if (!parent.empty()) {
                if (outAdjustedFromInner) *outAdjustedFromInner = true;
                return parent;
            }
        }
    }

    return s;
}

VerifyResult VerifyGameDir(const std::wstring& rootDir, const ResourceManifest& manifest) {
    VerifyResult res;
    res.totalExpected = manifest.files.size();

    std::wstring base = TrimPath(rootDir);
    if (base.empty() || !IsDirectory(base)) {
        res.dirExists = false;
        res.missingCount = res.totalExpected;
        return res;
    }
    res.dirExists = true;

    std::wstring beatDir = (base.back() == L'\\') ? (base + L"1st_beat") : (base + L"\\1st_beat");
    if (!IsDirectory(beatDir)) {
        res.has1stBeatDir = false;
        res.missingCount = res.totalExpected;
        return res;
    }
    res.has1stBeatDir = true;

    for (const std::wstring& rel : manifest.files) {
        if (!IsRegularFile(beatDir + L"\\" + rel)) {
            res.missingCount++;
            if (res.sampleMissing.size() < 8) {
                res.sampleMissing.push_back(rel);
            }
        }
    }
    return res;
}

void ScanForGameDirs(
    const ResourceManifest& manifest,
    const std::atomic<bool>& cancelFlag,
    const std::function<void(const std::wstring& foundRootDir)>& onFound,
    const std::function<void(uint64_t scannedDirs, const std::wstring& currentDir)>& onProgress) {

    std::mutex foundMtx;
    std::unordered_set<std::wstring> foundKeys;

    auto tryReportRoot = [&](const std::wstring& rootDir) {
        if (rootDir.empty()) return;
        std::wstring key = CanonicalKey(rootDir);
        {
            std::lock_guard<std::mutex> lk(foundMtx);
            if (foundKeys.count(key)) return;
        }
        std::wstring base = TrimPath(rootDir);
        std::wstring beatDir = (base.back() == L'\\') ? (base + L"1st_beat") : (base + L"\\1st_beat");
        if (!QuickCheckBeatDir(beatDir)) return;

        VerifyResult vr = VerifyGameDir(base, manifest);
        if (!vr.isComplete()) return;

        bool inserted = false;
        {
            std::lock_guard<std::mutex> lk(foundMtx);
            inserted = foundKeys.insert(key).second;
        }
        if (inserted && onFound) {
            onFound(base);
        }
    };

    // Phase 1: fast registry & local candidates.
    for (const std::wstring& cand : GatherPriorityCandidates()) {
        if (cancelFlag.load()) return;
        tryReportRoot(cand);
    }

    // Phase 2: parallel drive scan across all fixed and removable drives.
    wchar_t driveBuf[512] = {};
    DWORD len = GetLogicalDriveStringsW(_countof(driveBuf) - 1, driveBuf);
    std::vector<std::wstring> drives;
    for (const wchar_t* p = driveBuf; p < driveBuf + len && *p; p += wcslen(p) + 1) {
        UINT dtype = GetDriveTypeW(p);
        if (dtype == DRIVE_FIXED || dtype == DRIVE_REMOVABLE) {
            std::wstring d = p;
            if (!d.empty() && d.back() == L'\\') d.pop_back();
            drives.push_back(d);
        }
    }

    std::atomic<uint64_t> scannedDirs{0};
    std::mutex progMtx;
    auto lastProgTime = std::chrono::steady_clock::now();

    auto maybeReportProgress = [&](const std::wstring& dir) {
        if (!onProgress) return;
        auto now = std::chrono::steady_clock::now();
        std::unique_lock<std::mutex> lk(progMtx, std::try_to_lock);
        if (!lk.owns_lock()) return;
        if (std::chrono::duration_cast<std::chrono::milliseconds>(now - lastProgTime).count() >= 80) {
            lastProgTime = now;
            uint64_t count = scannedDirs.load(std::memory_order_relaxed);
            lk.unlock();
            onProgress(count, dir);
        }
    };

    auto scanDrive = [&](const std::wstring& driveRoot) {
        // Explicit stack of (directoryPath, depth)
        std::vector<std::pair<std::wstring, int>> stack;
        stack.reserve(256);
        stack.emplace_back(driveRoot, 0);

        while (!stack.empty() && !cancelFlag.load(std::memory_order_relaxed)) {
            auto current = std::move(stack.back());
            stack.pop_back();

            const std::wstring& dir = current.first;
            int depth = current.second;
            if (depth > 20) continue; // Guard against unusually deep paths

            scannedDirs.fetch_add(1, std::memory_order_relaxed);
            maybeReportProgress(dir);

            std::wstring pattern = dir + L"\\*";
            WIN32_FIND_DATAW fd = {};
            HANDLE hFind = FindFirstFileExW(
                pattern.c_str(),
                FindExInfoBasic,
                &fd,
                FindExSearchLimitToDirectories,
                nullptr,
                FIND_FIRST_EX_LARGE_FETCH);
            if (hFind == INVALID_HANDLE_VALUE) {
                continue;
            }

            do {
                if (cancelFlag.load(std::memory_order_relaxed)) break;
                if ((fd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) == 0) continue;
                if (fd.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) continue;

                const wchar_t* name = fd.cFileName;
                if (name[0] == L'.' && (name[1] == L'\0' || (name[1] == L'.' && name[2] == L'\0'))) {
                    continue;
                }

                if (_wcsicmp(name, L"1st_beat") == 0) {
                    // Candidate found: verify parent dir and do not descend into 1st_beat\.
                    tryReportRoot(dir);
                    continue;
                }

                if (depth == 0 && ShouldSkipRootDir(name)) continue;
                if (ShouldSkipAnyDir(name)) continue;

                stack.emplace_back(dir + L"\\" + name, depth + 1);
            } while (FindNextFileW(hFind, &fd));

            FindClose(hFind);
        }
    };

    std::vector<std::thread> workers;
    workers.reserve(drives.size());
    for (const std::wstring& d : drives) {
        workers.emplace_back(scanDrive, d);
    }
    for (auto& t : workers) {
        if (t.joinable()) t.join();
    }

    if (onProgress) {
        onProgress(scannedDirs.load(), L"");
    }
}

std::vector<std::wstring> FindSiglusDebuggerFiles(const std::wstring& targetRootDir) {
    std::vector<std::wstring> found;
    std::wstring base = TrimPath(targetRootDir);
    if (base.empty()) return found;

    std::wstring sep = (base.back() == L'\\') ? L"" : L"\\";
    std::wstring candidates[2] = {
        base + sep + L"SiglusDebugger3.dll",
        base + sep + L"1st_beat\\SiglusDebugger3.dll"
    };
    for (const std::wstring& p : candidates) {
        if (IsRegularFile(p)) {
            found.push_back(p);
        }
    }
    return found;
}

bool BackupAndRemoveFile(const std::wstring& path,
                         std::wstring& outBackupPath,
                         uint32_t* outWinErr) {
    outBackupPath.clear();

    DWORD attrs = GetFileAttributesW(path.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES) {
        if (outWinErr) *outWinErr = static_cast<uint32_t>(GetLastError());
        return false;
    }
    if (attrs & (FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)) {
        SetFileAttributesW(path.c_str(), FILE_ATTRIBUTE_NORMAL);
    }

    std::wstring candidate = path + L".bak";
    if (GetFileAttributesW(candidate.c_str()) != INVALID_FILE_ATTRIBUTES) {
        bool foundSlot = false;
        for (int i = 1; i <= 999; ++i) {
            std::wstring alt = path + L".bak." + std::to_wstring(i);
            if (GetFileAttributesW(alt.c_str()) == INVALID_FILE_ATTRIBUTES) {
                candidate = std::move(alt);
                foundSlot = true;
                break;
            }
        }
        if (!foundSlot) {
            if (outWinErr) *outWinErr = ERROR_FILE_EXISTS;
            return false;
        }
    }

    if (MoveFileExW(path.c_str(), candidate.c_str(), MOVEFILE_WRITE_THROUGH)) {
        outBackupPath = candidate;
        if (outWinErr) *outWinErr = 0;
        return true;
    }
    if (outWinErr) *outWinErr = static_cast<uint32_t>(GetLastError());
    return false;
}

bool DeleteFileForce(const std::wstring& path, uint32_t* outWinErr) {
    DWORD attrs = GetFileAttributesW(path.c_str());
    if (attrs != INVALID_FILE_ATTRIBUTES) {
        if (attrs & (FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)) {
            SetFileAttributesW(path.c_str(), FILE_ATTRIBUTE_NORMAL);
        }
    }
    if (DeleteFileW(path.c_str())) {
        if (outWinErr) *outWinErr = 0;
        return true;
    }
    if (outWinErr) *outWinErr = static_cast<uint32_t>(GetLastError());
    return false;
}

} // namespace abinst
