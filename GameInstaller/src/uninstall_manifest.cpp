#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include "inflate.h"
#include "uninstall_manifest.h"

#include <cstring>
#include <cwctype>
#include <unordered_set>

namespace abinst {

namespace {

#pragma pack(push, 1)
struct AbunFooter {
    char magic[8];        // "AB1STUN1"
    uint32_t version;     // 1
    uint32_t payloadSize; // UTF-8 manifest byte size
    uint32_t payloadCrc;  // IEEE CRC32 of UTF-8 manifest
    uint32_t reserved;    // 0
};
#pragma pack(pop)

static_assert(sizeof(AbunFooter) == 24, "AbunFooter must be 24 bytes");

constexpr char kAbunMagic[8] = {'A', 'B', '1', 'S', 'T', 'U', 'N', '1'};
constexpr uint32_t kMaxManifestBytes = 16 * 1024 * 1024;

bool SeekAbs(HANDLE h, uint64_t offset) {
    LARGE_INTEGER li = {};
    li.QuadPart = static_cast<LONGLONG>(offset);
    return SetFilePointerEx(h, li, nullptr, FILE_BEGIN) != FALSE;
}

bool ReadExact(HANDLE h, void* buf, size_t len) {
    uint8_t* p = static_cast<uint8_t*>(buf);
    while (len > 0) {
        DWORD chunk = (len > 4 * 1024 * 1024) ? (4 * 1024 * 1024) : static_cast<DWORD>(len);
        DWORD got = 0;
        if (!ReadFile(h, p, chunk, &got, nullptr) || got == 0) {
            return false;
        }
        p += got;
        len -= got;
    }
    return true;
}

bool WriteExact(HANDLE h, const void* buf, size_t len) {
    const uint8_t* p = static_cast<const uint8_t*>(buf);
    while (len > 0) {
        DWORD chunk = (len > 4 * 1024 * 1024) ? (4 * 1024 * 1024) : static_cast<DWORD>(len);
        DWORD written = 0;
        if (!WriteFile(h, p, chunk, &written, nullptr) || written == 0) {
            return false;
        }
        p += written;
        len -= written;
    }
    return true;
}

std::wstring ToLowerWide(const std::wstring& s) {
    std::wstring out = s;
    for (wchar_t& c : out) {
        c = static_cast<wchar_t>(std::towlower(c));
    }
    return out;
}

std::wstring NormalizeRelPath(const std::wstring& raw) {
    std::wstring s = raw;
    for (wchar_t& c : s) {
        if (c == L'/') c = L'\\';
    }
    while (!s.empty() && s.front() == L'\\') {
        s.erase(s.begin());
    }
    while (!s.empty() && s.back() == L'\\') {
        s.pop_back();
    }
    return s;
}

bool IsSafeRelativePath(const std::wstring& rel) {
    if (rel.empty()) return false;
    if (rel[0] == L'\\' || rel[0] == L'/') return false;
    if (rel.find(L':') != std::wstring::npos) return false;
    if (rel.find(L"..") != std::wstring::npos) return false;
    if (rel.find(L'|') != std::wstring::npos) return false;
    if (rel.find(L'\r') != std::wstring::npos || rel.find(L'\n') != std::wstring::npos) return false;
    return true;
}

std::wstring NormalizeDirForCompare(const std::wstring& dir) {
    std::wstring s = dir;
    for (wchar_t& c : s) {
        if (c == L'/') c = L'\\';
    }
    while (s.size() > 3 && s.back() == L'\\') {
        s.pop_back();
    }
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

bool ReadExistingTrailerBounds(HANDLE h, uint64_t fileSize, uint64_t& outBaseEnd, std::string* outPayload) {
    if (fileSize < sizeof(AbunFooter)) return false;

    AbunFooter footer = {};
    if (!SeekAbs(h, fileSize - sizeof(AbunFooter)) || !ReadExact(h, &footer, sizeof(footer))) {
        return false;
    }
    if (std::memcmp(footer.magic, kAbunMagic, sizeof(kAbunMagic)) != 0 || footer.version != 1) {
        return false;
    }
    if (footer.payloadSize == 0 || footer.payloadSize > kMaxManifestBytes) {
        return false;
    }
    if (static_cast<uint64_t>(footer.payloadSize) + sizeof(AbunFooter) > fileSize) {
        return false;
    }

    uint64_t payloadOffset = fileSize - sizeof(AbunFooter) - footer.payloadSize;
    std::string buf(footer.payloadSize, '\0');
    if (!SeekAbs(h, payloadOffset) || !ReadExact(h, &buf[0], buf.size())) {
        return false;
    }
    uint32_t actualCrc = Crc32Bytes(reinterpret_cast<const uint8_t*>(buf.data()), buf.size());
    if (actualCrc != footer.payloadCrc) {
        return false;
    }

    outBaseEnd = payloadOffset;
    if (outPayload) {
        *outPayload = std::move(buf);
    }
    return true;
}

std::string SerializeManifestUtf8(const UninstallManifest& manifest) {
    std::string out = "# AB1ST_CHS_UNINSTALL_MANIFEST v1\n";

    std::unordered_set<std::wstring> seenFiles;
    for (const std::wstring& f : manifest.files) {
        std::wstring norm = NormalizeRelPath(f);
        if (!IsSafeRelativePath(norm)) continue;
        if (_wcsicmp(norm.c_str(), kUninstallerExeName) == 0) continue;
        if (seenFiles.insert(ToLowerWide(norm)).second) {
            out += "FILE|" + ManifestWideToUtf8(norm) + "\n";
        }
    }

    std::unordered_set<std::wstring> seenBackups;
    for (const BackupPair& b : manifest.backups) {
        std::wstring orig = NormalizeRelPath(b.relOrigPath);
        std::wstring bak = NormalizeRelPath(b.relBackupPath);
        if (!IsSafeRelativePath(orig) || !IsSafeRelativePath(bak)) continue;
        std::wstring key = ToLowerWide(orig) + L"|" + ToLowerWide(bak);
        if (seenBackups.insert(key).second) {
            out += "BACKUP|" + ManifestWideToUtf8(orig) + "|" + ManifestWideToUtf8(bak) + "\n";
        }
    }

    std::unordered_set<std::wstring> seenShortcuts;
    for (const std::wstring& sc : manifest.shortcuts) {
        if (sc.empty() || sc.find(L'|') != std::wstring::npos) continue;
        if (seenShortcuts.insert(ToLowerWide(sc)).second) {
            out += "SHORTCUT|" + ManifestWideToUtf8(sc) + "\n";
        }
    }

    std::unordered_set<std::wstring> seenDirs;
    for (const std::wstring& d : manifest.shortcutDirs) {
        if (d.empty() || d.find(L'|') != std::wstring::npos) continue;
        if (seenDirs.insert(ToLowerWide(d)).second) {
            out += "SHORTCUT_DIR|" + ManifestWideToUtf8(d) + "\n";
        }
    }

    return out;
}

bool ParseManifestUtf8(const std::string& utf8, UninstallManifest& outManifest) {
    outManifest = UninstallManifest{};

    std::unordered_set<std::wstring> seenFiles;
    std::unordered_set<std::wstring> seenBackups;
    std::unordered_set<std::wstring> seenShortcuts;
    std::unordered_set<std::wstring> seenDirs;

    size_t pos = 0;
    while (pos < utf8.size()) {
        size_t end = utf8.find('\n', pos);
        if (end == std::string::npos) end = utf8.size();
        std::string line = utf8.substr(pos, end - pos);
        pos = (end < utf8.size()) ? end + 1 : end;

        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty() || line[0] == '#') continue;

        size_t p1 = line.find('|');
        if (p1 == std::string::npos) continue;
        std::string tag = line.substr(0, p1);
        std::string rest = line.substr(p1 + 1);

        if (tag == "FILE") {
            std::wstring rel = NormalizeRelPath(ManifestUtf8ToWide(rest));
            if (IsSafeRelativePath(rel) && _wcsicmp(rel.c_str(), kUninstallerExeName) != 0) {
                if (seenFiles.insert(ToLowerWide(rel)).second) {
                    outManifest.files.push_back(std::move(rel));
                }
            }
        } else if (tag == "BACKUP") {
            size_t p2 = rest.find('|');
            if (p2 != std::string::npos) {
                std::wstring orig = NormalizeRelPath(ManifestUtf8ToWide(rest.substr(0, p2)));
                std::wstring bak = NormalizeRelPath(ManifestUtf8ToWide(rest.substr(p2 + 1)));
                if (IsSafeRelativePath(orig) && IsSafeRelativePath(bak)) {
                    std::wstring key = ToLowerWide(orig) + L"|" + ToLowerWide(bak);
                    if (seenBackups.insert(key).second) {
                        outManifest.backups.push_back(BackupPair{std::move(orig), std::move(bak)});
                    }
                }
            }
        } else if (tag == "SHORTCUT") {
            std::wstring sc = ManifestUtf8ToWide(rest);
            if (!sc.empty() && seenShortcuts.insert(ToLowerWide(sc)).second) {
                outManifest.shortcuts.push_back(std::move(sc));
            }
        } else if (tag == "SHORTCUT_DIR") {
            std::wstring d = ManifestUtf8ToWide(rest);
            if (!d.empty() && seenDirs.insert(ToLowerWide(d)).second) {
                outManifest.shortcutDirs.push_back(std::move(d));
            }
        }
    }

    return !outManifest.files.empty();
}

bool WriteRegSz(HKEY hk, const wchar_t* name, const std::wstring& value) {
    DWORD bytes = static_cast<DWORD>((value.size() + 1) * sizeof(wchar_t));
    return RegSetValueExW(hk, name, 0, REG_SZ,
                          reinterpret_cast<const BYTE*>(value.c_str()), bytes) == ERROR_SUCCESS;
}

bool WriteRegDword(HKEY hk, const wchar_t* name, DWORD value) {
    return RegSetValueExW(hk, name, 0, REG_DWORD,
                          reinterpret_cast<const BYTE*>(&value), sizeof(value)) == ERROR_SUCCESS;
}

} // namespace

std::wstring ManifestUtf8ToWide(const std::string& utf8) {
    if (utf8.empty()) return std::wstring();
    int n = MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), nullptr, 0);
    if (n <= 0) return std::wstring();
    std::wstring out(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), &out[0], n);
    return out;
}

std::string ManifestWideToUtf8(const std::wstring& wide) {
    if (wide.empty()) return std::string();
    int n = WideCharToMultiByte(CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()), nullptr, 0, nullptr, nullptr);
    if (n <= 0) return std::string();
    std::string out(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()), &out[0], n, nullptr, nullptr);
    return out;
}

bool WriteUninstallManifestToExe(const std::wstring& uninstallerExePath,
                                 const UninstallManifest& manifest,
                                 std::wstring& outError) {
    DWORD attrs = GetFileAttributesW(uninstallerExePath.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES) {
        outError = L"找不到卸载程序文件：" + uninstallerExePath;
        return false;
    }
    if (attrs & (FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)) {
        SetFileAttributesW(uninstallerExePath.c_str(), FILE_ATTRIBUTE_NORMAL);
    }

    HANDLE h = CreateFileW(uninstallerExePath.c_str(), GENERIC_READ | GENERIC_WRITE, 0, nullptr,
                           OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        outError = L"无法打开卸载程序以写入安装清单（错误代码 " + std::to_wstring(GetLastError()) + L"）。";
        return false;
    }

    LARGE_INTEGER fileSizeLi = {};
    if (!GetFileSizeEx(h, &fileSizeLi) || fileSizeLi.QuadPart <= 0) {
        CloseHandle(h);
        outError = L"无法获取卸载程序文件大小。";
        return false;
    }
    uint64_t fileSize = static_cast<uint64_t>(fileSizeLi.QuadPart);

    uint64_t writePos = fileSize;
    uint64_t existingBase = 0;
    if (ReadExistingTrailerBounds(h, fileSize, existingBase, nullptr)) {
        writePos = existingBase;
    }

    std::string payload = SerializeManifestUtf8(manifest);
    if (payload.size() > kMaxManifestBytes) {
        CloseHandle(h);
        outError = L"卸载清单内容过大。";
        return false;
    }

    AbunFooter footer = {};
    std::memcpy(footer.magic, kAbunMagic, sizeof(kAbunMagic));
    footer.version = 1;
    footer.payloadSize = static_cast<uint32_t>(payload.size());
    footer.payloadCrc = Crc32Bytes(reinterpret_cast<const uint8_t*>(payload.data()), payload.size());
    footer.reserved = 0;

    if (!SeekAbs(h, writePos) ||
        !WriteExact(h, payload.data(), payload.size()) ||
        !WriteExact(h, &footer, sizeof(footer)) ||
        !SetEndOfFile(h)) {
        DWORD err = GetLastError();
        CloseHandle(h);
        outError = L"写入卸载清单到卸载程序失败（错误代码 " + std::to_wstring(err) + L"）。";
        return false;
    }

    CloseHandle(h);
    return true;
}

bool ReadUninstallManifestFromExe(const std::wstring& uninstallerExePath,
                                  UninstallManifest& outManifest,
                                  std::wstring& outError) {
    HANDLE h = CreateFileW(uninstallerExePath.c_str(), GENERIC_READ,
                           FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        outError = L"无法打开卸载程序自身读取卸载清单（错误代码 " + std::to_wstring(GetLastError()) + L"）。";
        return false;
    }

    LARGE_INTEGER fileSizeLi = {};
    if (!GetFileSizeEx(h, &fileSizeLi) || fileSizeLi.QuadPart < static_cast<LONGLONG>(sizeof(AbunFooter))) {
        CloseHandle(h);
        outError = L"卸载程序未包含有效的汉化补丁安装清单。";
        return false;
    }

    uint64_t baseEnd = 0;
    std::string payload;
    bool hasTrailer = ReadExistingTrailerBounds(h, static_cast<uint64_t>(fileSizeLi.QuadPart), baseEnd, &payload);
    CloseHandle(h);

    if (!hasTrailer) {
        outError = L"未检测到有效的汉化补丁卸载清单（程序可能未通过安装程序正确安装，或文件已损坏）。";
        return false;
    }

    if (!ParseManifestUtf8(payload, outManifest)) {
        outError = L"卸载清单内容为空或格式无效。";
        return false;
    }
    return true;
}

bool RegisterPatchUninstallerInRegistry(const std::wstring& installRootDir,
                                        const std::wstring& uninstallerExePath,
                                        uint64_t estimatedSizeBytes) {
    HKEY hk = nullptr;
    if (RegCreateKeyExW(HKEY_LOCAL_MACHINE, kUninstallRegSubKey, 0, nullptr,
                        REG_OPTION_NON_VOLATILE, KEY_WRITE, nullptr, &hk, nullptr) != ERROR_SUCCESS) {
        return false;
    }

    std::wstring cleanRoot = installRootDir;
    while (cleanRoot.size() > 3 && (cleanRoot.back() == L'\\' || cleanRoot.back() == L'/')) {
        cleanRoot.pop_back();
    }

    DWORD sizeKb = static_cast<DWORD>(estimatedSizeBytes / 1024ULL);
    if (sizeKb == 0) sizeKb = 1;

    WriteRegSz(hk, L"DisplayName", L"《Angel Beats! -1st beat-》简体中文汉化补丁");
    WriteRegSz(hk, L"UninstallString", L"\"" + uninstallerExePath + L"\"");
    WriteRegSz(hk, L"DisplayIcon", uninstallerExePath + L",0");
    WriteRegSz(hk, L"InstallLocation", cleanRoot);
    WriteRegSz(hk, L"Publisher", L"死了没法儿忍汉化组");
    WriteRegSz(hk, L"DisplayVersion", L"1.0.0");
    WriteRegDword(hk, L"EstimatedSize", sizeKb);
    WriteRegDword(hk, L"NoModify", 1);
    WriteRegDword(hk, L"NoRepair", 1);

    RegCloseKey(hk);
    return true;
}

bool UnregisterPatchUninstallerInRegistry(const std::wstring& expectedInstallRootDir) {
    HKEY hk = nullptr;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, kUninstallRegSubKey, 0, KEY_READ, &hk) != ERROR_SUCCESS) {
        return false;
    }

    DWORD type = 0;
    DWORD bytes = 0;
    std::wstring regLoc;
    if (RegQueryValueExW(hk, L"InstallLocation", nullptr, &type, nullptr, &bytes) == ERROR_SUCCESS &&
        (type == REG_SZ || type == REG_EXPAND_SZ) && bytes >= sizeof(wchar_t)) {
        std::vector<wchar_t> buf(bytes / sizeof(wchar_t) + 2, L'\0');
        if (RegQueryValueExW(hk, L"InstallLocation", nullptr, &type,
                             reinterpret_cast<LPBYTE>(buf.data()), &bytes) == ERROR_SUCCESS) {
            regLoc = buf.data();
        }
    }
    RegCloseKey(hk);

    if (!regLoc.empty() && !expectedInstallRootDir.empty()) {
        if (NormalizeDirForCompare(regLoc) != NormalizeDirForCompare(expectedInstallRootDir)) {
            return false;
        }
    }

    return RegDeleteKeyW(HKEY_LOCAL_MACHINE, kUninstallRegSubKey) == ERROR_SUCCESS;
}

} // namespace abinst
