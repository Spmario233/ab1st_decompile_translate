#define WIN32_LEAN_AND_MEAN
#include <windows.h>

#include "archive.h"
#include "crypto.h"
#include "inflate.h"

#include <algorithm>
#include <cstring>

namespace abinst {

namespace {

#pragma pack(push, 1)
struct AbpkFooter {
    char magic[8];           // "AB1STPK2"
    uint32_t version;        // 2
    uint32_t fileCount;
    uint64_t payloadOffset;
    uint64_t indexOffset;
    uint64_t indexSize;
    uint64_t totalRawBytes;
    uint32_t indexCrc32;
    uint32_t flags;          // bit 0: encrypted payload
    uint8_t keyVerify[16];   // SHA256("ABPK2-KEY-VERIFY\0" || masterKey)[0..15]
};

struct AbpkIndexRecord {
    uint64_t dataOffset;
    uint64_t compSize;
    uint64_t rawSize;
    uint32_t crc32;
    uint16_t method;
    uint16_t pathLen;
};
#pragma pack(pop)

static_assert(sizeof(AbpkFooter) == 72, "AbpkFooter must be 72 bytes");
static_assert(sizeof(AbpkIndexRecord) == 32, "AbpkIndexRecord must be 32 bytes");

constexpr char kAbpkMagic[8] = {'A', 'B', '1', 'S', 'T', 'P', 'K', '2'};
constexpr wchar_t kKeyRelPath[] = L"1st_beat\\bgm\\Treasure.ogg";

bool SeekAbs(HANDLE h, uint64_t offset) {
    LARGE_INTEGER li;
    li.QuadPart = static_cast<LONGLONG>(offset);
    return SetFilePointerEx(h, li, nullptr, FILE_BEGIN) != FALSE;
}

bool ReadExact(HANDLE h, void* buf, size_t len) {
    uint8_t* p = static_cast<uint8_t*>(buf);
    while (len > 0) {
        DWORD chunk = (len > 16 * 1024 * 1024) ? (16 * 1024 * 1024) : static_cast<DWORD>(len);
        DWORD got = 0;
        if (!ReadFile(h, p, chunk, &got, nullptr) || got == 0) {
            return false;
        }
        p += got;
        len -= got;
    }
    return true;
}

bool WriteExact(HANDLE h, const void* buf, size_t len, DWORD& outErr) {
    const uint8_t* p = static_cast<const uint8_t*>(buf);
    while (len > 0) {
        DWORD chunk = (len > 16 * 1024 * 1024) ? (16 * 1024 * 1024) : static_cast<DWORD>(len);
        DWORD written = 0;
        if (!WriteFile(h, p, chunk, &written, nullptr) || written == 0) {
            outErr = GetLastError();
            return false;
        }
        p += written;
        len -= written;
    }
    return true;
}

bool EnsureDirectoryRecursive(const std::wstring& dirPath) {
    if (dirPath.empty()) return false;
    DWORD attrs = GetFileAttributesW(dirPath.c_str());
    if (attrs != INVALID_FILE_ATTRIBUTES) {
        return (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0;
    }
    size_t pos = dirPath.find_last_of(L"\\/");
    if (pos != std::wstring::npos && pos > 0) {
        std::wstring parent = dirPath.substr(0, pos);
        // Stop before drive root like "C:"
        if (!(parent.size() == 2 && parent[1] == L':')) {
            if (!EnsureDirectoryRecursive(parent)) return false;
        }
    }
    if (CreateDirectoryW(dirPath.c_str(), nullptr)) return true;
    DWORD err = GetLastError();
    return err == ERROR_ALREADY_EXISTS;
}

std::wstring FormatWinError(DWORD err) {
    wchar_t* buf = nullptr;
    DWORD flags = FORMAT_MESSAGE_ALLOCATE_BUFFER | FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS;
    DWORD n = FormatMessageW(flags, nullptr, err, 0, reinterpret_cast<LPWSTR>(&buf), 0, nullptr);
    std::wstring res;
    if (n > 0 && buf) {
        res.assign(buf, n);
        while (!res.empty() && (res.back() == L'\r' || res.back() == L'\n' || res.back() == L' ')) {
            res.pop_back();
        }
    }
    if (buf) LocalFree(buf);
    if (res.empty()) {
        res = L"错误代码 " + std::to_wstring(err);
    }
    return res;
}

bool EqualsIgnoreCaseAscii(const std::string& a, const std::string& b) {
    if (a.size() != b.size()) return false;
    for (size_t i = 0; i < a.size(); ++i) {
        char ca = a[i];
        char cb = b[i];
        if (ca >= 'A' && ca <= 'Z') ca = static_cast<char>(ca - 'A' + 'a');
        if (cb >= 'A' && cb <= 'Z') cb = static_cast<char>(cb - 'A' + 'a');
        if (ca == '\\') ca = '/';
        if (cb == '\\') cb = '/';
        if (ca != cb) return false;
    }
    return true;
}

std::wstring JoinPath(const std::wstring& rootDir, const wchar_t* relPath) {
    std::wstring base = rootDir;
    while (base.size() > 3 && (base.back() == L'\\' || base.back() == L'/')) {
        base.pop_back();
    }
    if (base.empty()) return relPath;
    if (base.back() == L'\\' || base.back() == L'/') {
        return base + relPath;
    }
    return base + L"\\" + relPath;
}

} // namespace

std::wstring Utf8ToWide(const std::string& utf8) {
    if (utf8.empty()) return std::wstring();
    int n = MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), nullptr, 0);
    if (n <= 0) return std::wstring();
    std::wstring out(static_cast<size_t>(n), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), &out[0], n);
    return out;
}

std::string WideToUtf8(const std::wstring& wide) {
    if (wide.empty()) return std::string();
    int n = WideCharToMultiByte(CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()), nullptr, 0, nullptr, nullptr);
    if (n <= 0) return std::string();
    std::string out(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()), &out[0], n, nullptr, nullptr);
    return out;
}

AbpkArchive::~AbpkArchive() {
    close();
}

void AbpkArchive::close() {
    if (m_fileHandle) {
        CloseHandle(static_cast<HANDLE>(m_fileHandle));
        m_fileHandle = nullptr;
    }
    m_isOpen = false;
    m_payloadOffset = 0;
    m_totalRawBytes = 0;
    m_flags = 0;
    SecureZeroMemory(m_keyVerify, sizeof(m_keyVerify));
    m_hasMasterKey = false;
    SecureZeroMemory(m_masterKey, sizeof(m_masterKey));
    m_entries.clear();
}

bool AbpkArchive::open(const std::wstring& exePath, std::wstring& outError) {
    close();

    HANDLE h = CreateFileW(exePath.c_str(), GENERIC_READ,
                           FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                           nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        outError = L"无法打开安装程序自身以读取封包数据：" + FormatWinError(GetLastError());
        return false;
    }

    LARGE_INTEGER fileSizeLi = {};
    if (!GetFileSizeEx(h, &fileSizeLi) || fileSizeLi.QuadPart < static_cast<LONGLONG>(sizeof(AbpkFooter))) {
        CloseHandle(h);
        outError = L"安装包文件损坏或未包含汉化补丁封包数据。";
        return false;
    }
    uint64_t fileSize = static_cast<uint64_t>(fileSizeLi.QuadPart);

    AbpkFooter footer = {};
    if (!SeekAbs(h, fileSize - sizeof(AbpkFooter)) || !ReadExact(h, &footer, sizeof(footer))) {
        CloseHandle(h);
        outError = L"读取安装包尾标失败。";
        return false;
    }

    if (std::memcmp(footer.magic, kAbpkMagic, sizeof(kAbpkMagic)) != 0 || footer.version != 2) {
        CloseHandle(h);
        outError = L"当前可执行文件未封装有效的 ABPK v2 汉化补丁数据（请使用 compile_installer.bat 生成完整安装包）。";
        return false;
    }

    if (footer.payloadOffset >= fileSize ||
        footer.indexOffset < footer.payloadOffset ||
        footer.indexOffset + footer.indexSize > fileSize - sizeof(AbpkFooter) ||
        footer.indexSize > 64 * 1024 * 1024) {
        CloseHandle(h);
        outError = L"安装包索引区域校验失败，文件可能下载不完整。";
        return false;
    }

    std::vector<uint8_t> indexBuf(static_cast<size_t>(footer.indexSize));
    if (!SeekAbs(h, footer.indexOffset) ||
        (!indexBuf.empty() && !ReadExact(h, indexBuf.data(), indexBuf.size()))) {
        CloseHandle(h);
        outError = L"读取安装包文件索引失败。";
        return false;
    }

    uint32_t actualCrc = Crc32Bytes(indexBuf.data(), indexBuf.size());
    if (actualCrc != footer.indexCrc32) {
        CloseHandle(h);
        outError = L"安装包文件索引 CRC 校验失败，请重新下载安装包。";
        return false;
    }

    std::vector<AbpkEntry> entries;
    entries.reserve(footer.fileCount);
    size_t pos = 0;
    for (uint32_t i = 0; i < footer.fileCount; ++i) {
        if (pos + sizeof(AbpkIndexRecord) > indexBuf.size()) {
            CloseHandle(h);
            outError = L"安装包文件索引结构截断。";
            return false;
        }
        AbpkIndexRecord rec = {};
        std::memcpy(&rec, indexBuf.data() + pos, sizeof(rec));
        pos += sizeof(rec);

        if (rec.pathLen == 0 || pos + rec.pathLen > indexBuf.size()) {
            CloseHandle(h);
            outError = L"安装包文件索引路径项损坏。";
            return false;
        }
        std::string relUtf8(reinterpret_cast<const char*>(indexBuf.data() + pos), rec.pathLen);
        pos += rec.pathLen;

        if (footer.payloadOffset + rec.dataOffset + rec.compSize > footer.indexOffset) {
            CloseHandle(h);
            outError = L"安装包数据块偏移越界。";
            return false;
        }
        uint16_t compMethod = rec.method & kMethodMask;
        if (compMethod != kMethodStore && compMethod != kMethodDeflate) {
            CloseHandle(h);
            outError = L"安装包包含不支持的压缩方式。";
            return false;
        }

        // Guard against path traversal.
        if (relUtf8.find("..") != std::string::npos || relUtf8[0] == '/' || relUtf8[0] == '\\') {
            CloseHandle(h);
            outError = L"安装包包含非法相对路径。";
            return false;
        }

        AbpkEntry entry;
        entry.relPathUtf8 = std::move(relUtf8);
        entry.relPathWide = Utf8ToWide(entry.relPathUtf8);
        for (wchar_t& c : entry.relPathWide) {
            if (c == L'/') c = L'\\';
        }
        entry.dataOffset = rec.dataOffset;
        entry.compSize = rec.compSize;
        entry.rawSize = rec.rawSize;
        entry.crc32 = rec.crc32;
        entry.method = rec.method;
        entries.push_back(std::move(entry));
    }

    m_fileHandle = h;
    m_isOpen = true;
    m_payloadOffset = footer.payloadOffset;
    m_totalRawBytes = footer.totalRawBytes;
    m_flags = footer.flags;
    std::memcpy(m_keyVerify, footer.keyVerify, sizeof(m_keyVerify));
    m_hasMasterKey = false;
    SecureZeroMemory(m_masterKey, sizeof(m_masterKey));
    m_entries = std::move(entries);
    return true;
}

bool AbpkArchive::deriveAndCheckKeyFromGameDir(const std::wstring& rootDir,
                                               uint8_t outMasterKey[32],
                                               std::wstring& outError) const {
    if (!isEncrypted()) {
        std::memset(outMasterKey, 0, 32);
        return true;
    }

    std::wstring keyFilePath = JoinPath(rootDir, kKeyRelPath);
    DWORD attrs = GetFileAttributesW(keyFilePath.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES || (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0) {
        outError = L"未找到原版游戏校验文件 1st_beat\\bgm\\Treasure.ogg，无法解锁汉化补丁。";
        return false;
    }

    std::wstring hashErr;
    if (!ComputeFileSha256(keyFilePath, outMasterKey, hashErr)) {
        outError = hashErr;
        return false;
    }

    uint8_t actualTag[kKeyVerifySize] = {};
    if (!DeriveKeyVerifyTag(outMasterKey, actualTag)) {
        outError = L"计算原版游戏密钥校验摘要失败。";
        return false;
    }

    if (std::memcmp(actualTag, m_keyVerify, kKeyVerifySize) != 0) {
        SecureZeroMemory(outMasterKey, 32);
        outError = L"原版游戏文件 1st_beat\\bgm\\Treasure.ogg 内容校验失败（文件损坏或非原版文件），无法解锁汉化补丁。";
        return false;
    }

    return true;
}

bool AbpkArchive::checkKeyForGameDir(const std::wstring& rootDir, std::wstring& outError) const {
    uint8_t key[32] = {};
    bool ok = deriveAndCheckKeyFromGameDir(rootDir, key, outError);
    SecureZeroMemory(key, sizeof(key));
    return ok;
}

bool AbpkArchive::verifyAndSetKeyFromGameDir(const std::wstring& rootDir, std::wstring& outError) {
    uint8_t key[32] = {};
    if (!deriveAndCheckKeyFromGameDir(rootDir, key, outError)) {
        m_hasMasterKey = false;
        SecureZeroMemory(m_masterKey, sizeof(m_masterKey));
        return false;
    }
    std::memcpy(m_masterKey, key, sizeof(m_masterKey));
    SecureZeroMemory(key, sizeof(key));
    m_hasMasterKey = true;
    return true;
}

bool AbpkArchive::readEntryToMemory(const std::string& relPathUtf8,
                                    std::string& outBytes,
                                    std::wstring& outError) const {
    if (!m_isOpen || !m_fileHandle) {
        outError = L"安装包尚未打开。";
        return false;
    }
    const AbpkEntry* found = nullptr;
    size_t foundIdx = 0;
    for (size_t i = 0; i < m_entries.size(); ++i) {
        if (EqualsIgnoreCaseAscii(m_entries[i].relPathUtf8, relPathUtf8)) {
            found = &m_entries[i];
            foundIdx = i;
            break;
        }
    }
    if (!found) {
        outError = L"安装包内缺少条目：" + Utf8ToWide(relPathUtf8);
        return false;
    }

    bool encrypted = (found->method & kMethodFlagEncrypted) != 0;
    uint16_t compMethod = found->method & kMethodMask;

    Aes256CtrStream cipher;
    if (encrypted) {
        if (!m_hasMasterKey) {
            outError = L"尚未通过原版游戏校验，无法解密条目：" + found->relPathWide;
            return false;
        }
        uint8_t iv[kAesBlockSize] = {};
        if (!DeriveEntryCtrIv(m_masterKey, static_cast<uint32_t>(foundIdx), found->relPathUtf8, iv) ||
            !cipher.init(m_masterKey, iv, outError)) {
            return false;
        }
    }

    HANDLE h = static_cast<HANDLE>(m_fileHandle);
    if (!SeekAbs(h, m_payloadOffset + found->dataOffset)) {
        outError = L"定位安装包内部文件失败。";
        return false;
    }

    outBytes.clear();
    outBytes.reserve(static_cast<size_t>(found->rawSize));

    if (compMethod == kMethodStore) {
        outBytes.resize(static_cast<size_t>(found->rawSize));
        if (found->rawSize > 0 && !ReadExact(h, &outBytes[0], static_cast<size_t>(found->rawSize))) {
            outError = L"读取安装包内部文件失败。";
            return false;
        }
        if (encrypted && !outBytes.empty()) {
            if (!cipher.process(reinterpret_cast<uint8_t*>(&outBytes[0]), outBytes.size(), outError)) {
                return false;
            }
        }
        uint32_t crc = Crc32Bytes(reinterpret_cast<const uint8_t*>(outBytes.data()), outBytes.size());
        if (crc != found->crc32) {
            outError = L"内部文件 CRC 校验失败：" + found->relPathWide;
            return false;
        }
        return true;
    }

    uint64_t remaining = found->compSize;
    std::wstring cryptoErr;
    auto readFn = [&](uint8_t* dst, size_t maxLen) -> int {
        if (remaining == 0) return 0;
        size_t toRead = (remaining < maxLen) ? static_cast<size_t>(remaining) : maxLen;
        DWORD got = 0;
        if (!ReadFile(h, dst, static_cast<DWORD>(toRead), &got, nullptr)) return -1;
        remaining -= got;
        if (encrypted && got > 0) {
            if (!cipher.process(dst, got, cryptoErr)) return -1;
        }
        return static_cast<int>(got);
    };
    auto writeFn = [&](const uint8_t* src, size_t len) -> bool {
        outBytes.append(reinterpret_cast<const char*>(src), len);
        return true;
    };

    uint64_t written = 0;
    uint32_t crc = 0;
    std::string infErr;
    if (!InflateRawStream(readFn, writeFn, &written, &crc, &infErr)) {
        if (!cryptoErr.empty()) {
            outError = cryptoErr;
        } else {
            outError = L"解压内部文件失败：" + found->relPathWide + L" (" + Utf8ToWide(infErr) + L")";
        }
        return false;
    }
    if (written != found->rawSize || crc != found->crc32) {
        outError = L"内部文件校验失败：" + found->relPathWide;
        return false;
    }
    return true;
}

bool AbpkArchive::extractEntryToFile(const AbpkEntry& entry,
                                     const std::wstring& fullTargetPath,
                                     uint64_t& runningBytesDone,
                                     size_t entryIdx,
                                     const ProgressFn& progressFn,
                                     uint32_t& outWinErr,
                                     std::wstring& outError) const {
    outWinErr = 0;

    bool encrypted = (entry.method & kMethodFlagEncrypted) != 0;
    uint16_t compMethod = entry.method & kMethodMask;

    Aes256CtrStream cipher;
    if (encrypted) {
        if (!m_hasMasterKey) {
            outError = L"尚未通过原版游戏校验，无法解密补丁文件：" + entry.relPathWide;
            return false;
        }
        uint8_t iv[kAesBlockSize] = {};
        if (!DeriveEntryCtrIv(m_masterKey, static_cast<uint32_t>(entryIdx), entry.relPathUtf8, iv) ||
            !cipher.init(m_masterKey, iv, outError)) {
            return false;
        }
    }

    size_t slash = fullTargetPath.find_last_of(L"\\/");
    if (slash != std::wstring::npos) {
        std::wstring parentDir = fullTargetPath.substr(0, slash);
        if (!EnsureDirectoryRecursive(parentDir)) {
            outWinErr = static_cast<uint32_t>(GetLastError());
            outError = L"无法创建目标目录：" + parentDir + L"\n原因：" + FormatWinError(outWinErr);
            return false;
        }
    }

    // Clear read-only / hidden attributes before overwriting.
    DWORD existingAttrs = GetFileAttributesW(fullTargetPath.c_str());
    if (existingAttrs != INVALID_FILE_ATTRIBUTES && (existingAttrs & FILE_ATTRIBUTE_DIRECTORY) == 0) {
        if (existingAttrs & (FILE_ATTRIBUTE_READONLY | FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)) {
            SetFileAttributesW(fullTargetPath.c_str(), FILE_ATTRIBUTE_NORMAL);
        }
    }

    HANDLE outH = CreateFileW(fullTargetPath.c_str(), GENERIC_WRITE, 0, nullptr,
                              CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (outH == INVALID_HANDLE_VALUE) {
        outWinErr = static_cast<uint32_t>(GetLastError());
        outError = L"无法写入文件：" + fullTargetPath + L"\n原因：" + FormatWinError(outWinErr);
        return false;
    }

    HANDLE inH = static_cast<HANDLE>(m_fileHandle);
    if (!SeekAbs(inH, m_payloadOffset + entry.dataOffset)) {
        outWinErr = static_cast<uint32_t>(GetLastError());
        CloseHandle(outH);
        outError = L"读取安装包数据偏移失败：" + entry.relPathWide;
        return false;
    }

    uint64_t entryWritten = 0;
    uint32_t crc = 0;
    uint64_t lastReportedBytes = runningBytesDone;

    auto reportProgress = [&]() {
        if (!progressFn) return;
        // Report frequently enough for smooth UI without flooding messages.
        if (runningBytesDone - lastReportedBytes >= 256 * 1024 || entryWritten == entry.rawSize) {
            lastReportedBytes = runningBytesDone;
            ExtractProgress p;
            p.currentIndex = entryIdx;
            p.totalFiles = m_entries.size();
            p.bytesDone = runningBytesDone;
            p.totalBytes = m_totalRawBytes;
            p.currentFile = entry.relPathWide;
            progressFn(p);
        }
    };

    bool ok = true;
    if (compMethod == kMethodStore) {
        std::vector<uint8_t> buf(256 * 1024);
        uint64_t rem = entry.rawSize;
        while (rem > 0) {
            size_t chunk = (rem < buf.size()) ? static_cast<size_t>(rem) : buf.size();
            DWORD got = 0;
            if (!ReadFile(inH, buf.data(), static_cast<DWORD>(chunk), &got, nullptr) || got == 0) {
                outWinErr = static_cast<uint32_t>(GetLastError());
                outError = L"读取安装包文件流失败：" + entry.relPathWide;
                ok = false;
                break;
            }
            if (encrypted) {
                if (!cipher.process(buf.data(), got, outError)) {
                    ok = false;
                    break;
                }
            }
            DWORD writeErr = 0;
            if (!WriteExact(outH, buf.data(), got, writeErr)) {
                outWinErr = static_cast<uint32_t>(writeErr);
                outError = L"写入目标文件失败：" + fullTargetPath + L"\n原因：" + FormatWinError(outWinErr);
                ok = false;
                break;
            }
            crc = Crc32Update(crc, buf.data(), got);
            rem -= got;
            entryWritten += got;
            runningBytesDone += got;
            reportProgress();
        }
    } else {
        uint64_t compRem = entry.compSize;
        DWORD writeErr = 0;
        std::wstring cryptoErr;
        auto readFn = [&](uint8_t* dst, size_t maxLen) -> int {
            if (compRem == 0) return 0;
            size_t toRead = (compRem < maxLen) ? static_cast<size_t>(compRem) : maxLen;
            DWORD got = 0;
            if (!ReadFile(inH, dst, static_cast<DWORD>(toRead), &got, nullptr)) return -1;
            compRem -= got;
            if (encrypted && got > 0) {
                if (!cipher.process(dst, got, cryptoErr)) return -1;
            }
            return static_cast<int>(got);
        };
        auto writeFn = [&](const uint8_t* src, size_t len) -> bool {
            if (!WriteExact(outH, src, len, writeErr)) return false;
            entryWritten += len;
            runningBytesDone += len;
            reportProgress();
            return true;
        };
        uint64_t infWritten = 0;
        uint32_t infCrc = 0;
        std::string infErr;
        if (!InflateRawStream(readFn, writeFn, &infWritten, &infCrc, &infErr)) {
            outWinErr = writeErr;
            if (writeErr != 0) {
                outError = L"写入目标文件失败：" + fullTargetPath + L"\n原因：" + FormatWinError(writeErr);
            } else if (!cryptoErr.empty()) {
                outError = cryptoErr;
            } else {
                outError = L"解压文件失败：" + entry.relPathWide + L" (" + Utf8ToWide(infErr) + L")";
            }
            ok = false;
        } else {
            crc = infCrc;
            entryWritten = infWritten;
        }
    }

    CloseHandle(outH);

    if (!ok) {
        return false;
    }

    if (entryWritten != entry.rawSize || crc != entry.crc32) {
        outError = L"文件释放后完整性校验失败（CRC 不匹配）：" + entry.relPathWide;
        return false;
    }
    return true;
}

bool AbpkArchive::extractAll(const std::wstring& targetRootDir,
                             const ProgressFn& progressFn,
                             const RetryPromptFn& retryFn,
                             std::wstring& outError) const {
    if (!m_isOpen || !m_fileHandle) {
        outError = L"安装包尚未打开。";
        return false;
    }
    if (isEncrypted() && !m_hasMasterKey) {
        outError = L"尚未验证原版游戏密钥文件（1st_beat\\bgm\\Treasure.ogg），无法释放汉化补丁。";
        return false;
    }

    std::wstring base = targetRootDir;
    while (base.size() > 3 && (base.back() == L'\\' || base.back() == L'/')) {
        base.pop_back();
    }

    uint64_t bytesDone = 0;
    for (size_t i = 0; i < m_entries.size(); ++i) {
        const AbpkEntry& entry = m_entries[i];
        std::wstring fullPath = base + L"\\" + entry.relPathWide;

        if (progressFn) {
            ExtractProgress p;
            p.currentIndex = i;
            p.totalFiles = m_entries.size();
            p.bytesDone = bytesDone;
            p.totalBytes = m_totalRawBytes;
            p.currentFile = entry.relPathWide;
            progressFn(p);
        }

        for (;;) {
            uint64_t attemptBytes = bytesDone;
            uint32_t winErr = 0;
            std::wstring err;
            if (extractEntryToFile(entry, fullPath, attemptBytes, i, progressFn, winErr, err)) {
                bytesDone = attemptBytes;
                break;
            }
            if (winErr != 0 && retryFn && retryFn(fullPath, winErr)) {
                continue;
            }
            outError = err;
            return false;
        }
    }

    if (progressFn) {
        ExtractProgress p;
        p.currentIndex = m_entries.size();
        p.totalFiles = m_entries.size();
        p.bytesDone = m_totalRawBytes;
        p.totalBytes = m_totalRawBytes;
        p.currentFile = L"";
        progressFn(p);
    }

    return true;
}

} // namespace abinst
