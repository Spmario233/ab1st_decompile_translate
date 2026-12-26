#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <bcrypt.h>

#include "crypto.h"

#include <cstring>
#include <vector>

namespace abinst {

namespace {

inline bool NtSuccess(NTSTATUS status) {
    return status >= 0;
}

std::wstring FormatNtStatus(NTSTATUS status) {
    wchar_t buf[32] = {};
    wsprintfW(buf, L"0x%08X", static_cast<unsigned int>(status));
    return std::wstring(buf);
}

inline void StoreU64LE(uint8_t dst[8], uint64_t v) {
    for (int i = 0; i < 8; ++i) {
        dst[i] = static_cast<uint8_t>((v >> (i * 8)) & 0xFFu);
    }
}

inline uint64_t LoadU64LE(const uint8_t src[8]) {
    uint64_t v = 0;
    for (int i = 0; i < 8; ++i) {
        v |= static_cast<uint64_t>(src[i]) << (i * 8);
    }
    return v;
}

} // namespace

bool ComputeBytesSha256(const void* data, size_t len, uint8_t outHash[kSha256Size]) {
    BCRYPT_ALG_HANDLE hAlg = nullptr;
    BCRYPT_HASH_HANDLE hHash = nullptr;
    NTSTATUS st = BCryptOpenAlgorithmProvider(&hAlg, BCRYPT_SHA256_ALGORITHM, nullptr, 0);
    if (!NtSuccess(st)) return false;

    DWORD objLen = 0;
    DWORD cbData = 0;
    st = BCryptGetProperty(hAlg, BCRYPT_OBJECT_LENGTH, reinterpret_cast<PUCHAR>(&objLen),
                           sizeof(objLen), &cbData, 0);
    if (!NtSuccess(st) || objLen == 0) {
        BCryptCloseAlgorithmProvider(hAlg, 0);
        return false;
    }

    std::vector<uint8_t> hashObj(objLen);
    st = BCryptCreateHash(hAlg, &hHash, hashObj.data(), objLen, nullptr, 0, 0);
    if (!NtSuccess(st)) {
        BCryptCloseAlgorithmProvider(hAlg, 0);
        return false;
    }

    bool ok = true;
    const uint8_t* p = static_cast<const uint8_t*>(data);
    size_t rem = len;
    while (rem > 0) {
        ULONG chunk = (rem > 16 * 1024 * 1024) ? (16 * 1024 * 1024) : static_cast<ULONG>(rem);
        st = BCryptHashData(hHash, const_cast<PUCHAR>(p), chunk, 0);
        if (!NtSuccess(st)) {
            ok = false;
            break;
        }
        p += chunk;
        rem -= chunk;
    }

    if (ok) {
        st = BCryptFinishHash(hHash, outHash, kSha256Size, 0);
        ok = NtSuccess(st);
    }

    BCryptDestroyHash(hHash);
    BCryptCloseAlgorithmProvider(hAlg, 0);
    return ok;
}

bool ComputeFileSha256(const std::wstring& filePath,
                       uint8_t outHash[kSha256Size],
                       std::wstring& outError) {
    HANDLE hFile = CreateFileW(filePath.c_str(), GENERIC_READ,
                               FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                               nullptr, OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, nullptr);
    if (hFile == INVALID_HANDLE_VALUE) {
        outError = L"无法打开原版校验文件：" + filePath +
                   L"（错误代码 " + std::to_wstring(GetLastError()) + L"）";
        return false;
    }

    BCRYPT_ALG_HANDLE hAlg = nullptr;
    BCRYPT_HASH_HANDLE hHash = nullptr;
    NTSTATUS st = BCryptOpenAlgorithmProvider(&hAlg, BCRYPT_SHA256_ALGORITHM, nullptr, 0);
    if (!NtSuccess(st)) {
        CloseHandle(hFile);
        outError = L"初始化 SHA-256 算法失败：" + FormatNtStatus(st);
        return false;
    }

    DWORD objLen = 0;
    DWORD cbData = 0;
    st = BCryptGetProperty(hAlg, BCRYPT_OBJECT_LENGTH, reinterpret_cast<PUCHAR>(&objLen),
                           sizeof(objLen), &cbData, 0);
    if (!NtSuccess(st) || objLen == 0) {
        BCryptCloseAlgorithmProvider(hAlg, 0);
        CloseHandle(hFile);
        outError = L"查询 SHA-256 对象大小失败：" + FormatNtStatus(st);
        return false;
    }

    std::vector<uint8_t> hashObj(objLen);
    st = BCryptCreateHash(hAlg, &hHash, hashObj.data(), objLen, nullptr, 0, 0);
    if (!NtSuccess(st)) {
        BCryptCloseAlgorithmProvider(hAlg, 0);
        CloseHandle(hFile);
        outError = L"创建 SHA-256 哈希上下文失败：" + FormatNtStatus(st);
        return false;
    }

    std::vector<uint8_t> buf(256 * 1024);
    bool ok = true;
    for (;;) {
        DWORD got = 0;
        if (!ReadFile(hFile, buf.data(), static_cast<DWORD>(buf.size()), &got, nullptr)) {
            outError = L"读取原版校验文件失败：" + filePath +
                       L"（错误代码 " + std::to_wstring(GetLastError()) + L"）";
            ok = false;
            break;
        }
        if (got == 0) break;
        st = BCryptHashData(hHash, buf.data(), got, 0);
        if (!NtSuccess(st)) {
            outError = L"计算 SHA-256 失败：" + FormatNtStatus(st);
            ok = false;
            break;
        }
    }

    if (ok) {
        st = BCryptFinishHash(hHash, outHash, kSha256Size, 0);
        if (!NtSuccess(st)) {
            outError = L"完成 SHA-256 计算失败：" + FormatNtStatus(st);
            ok = false;
        }
    }

    BCryptDestroyHash(hHash);
    BCryptCloseAlgorithmProvider(hAlg, 0);
    CloseHandle(hFile);
    return ok;
}

bool DeriveKeyVerifyTag(const uint8_t masterKey[kSha256Size],
                        uint8_t outTag[kKeyVerifySize]) {
    static constexpr char kPrefix[] = "ABPK2-KEY-VERIFY"; // 16 chars + '\0' = 17 bytes
    uint8_t buf[sizeof(kPrefix) + kSha256Size] = {};
    std::memcpy(buf, kPrefix, sizeof(kPrefix));
    std::memcpy(buf + sizeof(kPrefix), masterKey, kSha256Size);

    uint8_t full[kSha256Size] = {};
    if (!ComputeBytesSha256(buf, sizeof(buf), full)) return false;
    std::memcpy(outTag, full, kKeyVerifySize);
    return true;
}

bool DeriveEntryCtrIv(const uint8_t masterKey[kSha256Size],
                      uint32_t entryIndex,
                      const std::string& relPathUtf8,
                      uint8_t outIv[kAesBlockSize]) {
    static constexpr char kPrefix[] = "ABPK2-ENTRY-IV"; // 14 chars + '\0' = 15 bytes
    std::vector<uint8_t> buf;
    buf.reserve(sizeof(kPrefix) + kSha256Size + 4 + relPathUtf8.size());
    buf.insert(buf.end(), reinterpret_cast<const uint8_t*>(kPrefix),
               reinterpret_cast<const uint8_t*>(kPrefix) + sizeof(kPrefix));
    buf.insert(buf.end(), masterKey, masterKey + kSha256Size);
    buf.push_back(static_cast<uint8_t>(entryIndex & 0xFFu));
    buf.push_back(static_cast<uint8_t>((entryIndex >> 8) & 0xFFu));
    buf.push_back(static_cast<uint8_t>((entryIndex >> 16) & 0xFFu));
    buf.push_back(static_cast<uint8_t>((entryIndex >> 24) & 0xFFu));
    buf.insert(buf.end(), reinterpret_cast<const uint8_t*>(relPathUtf8.data()),
               reinterpret_cast<const uint8_t*>(relPathUtf8.data()) + relPathUtf8.size());

    uint8_t full[kSha256Size] = {};
    if (!ComputeBytesSha256(buf.data(), buf.size(), full)) return false;
    std::memcpy(outIv, full, kAesBlockSize);
    return true;
}

Aes256CtrStream::~Aes256CtrStream() {
    reset();
}

void Aes256CtrStream::reset() {
    if (m_keyHandle) {
        BCryptDestroyKey(static_cast<BCRYPT_KEY_HANDLE>(m_keyHandle));
        m_keyHandle = nullptr;
    }
    if (m_algHandle) {
        BCryptCloseAlgorithmProvider(static_cast<BCRYPT_ALG_HANDLE>(m_algHandle), 0);
        m_algHandle = nullptr;
    }
    if (m_keyObject) {
        SecureZeroMemory(m_keyObject, m_keyObjectSize);
        delete[] m_keyObject;
        m_keyObject = nullptr;
        m_keyObjectSize = 0;
    }
    SecureZeroMemory(m_nonce, sizeof(m_nonce));
    SecureZeroMemory(m_ksBuf, sizeof(m_ksBuf));
    m_counter = 0;
    m_ksPos = kAesBlockSize;
}

bool Aes256CtrStream::init(const uint8_t key[kSha256Size],
                           const uint8_t iv[kAesBlockSize],
                           std::wstring& outError) {
    reset();

    BCRYPT_ALG_HANDLE hAlg = nullptr;
    NTSTATUS st = BCryptOpenAlgorithmProvider(&hAlg, BCRYPT_AES_ALGORITHM, nullptr, 0);
    if (!NtSuccess(st)) {
        outError = L"初始化 AES 算法提供程序失败：" + FormatNtStatus(st);
        return false;
    }

    st = BCryptSetProperty(
        hAlg,
        BCRYPT_CHAINING_MODE,
        reinterpret_cast<PUCHAR>(const_cast<wchar_t*>(BCRYPT_CHAIN_MODE_ECB)),
        static_cast<ULONG>(sizeof(BCRYPT_CHAIN_MODE_ECB)),
        0);
    if (!NtSuccess(st)) {
        BCryptCloseAlgorithmProvider(hAlg, 0);
        outError = L"设置 AES 模式失败：" + FormatNtStatus(st);
        return false;
    }

    DWORD keyObjSize = 0;
    DWORD cbData = 0;
    st = BCryptGetProperty(hAlg, BCRYPT_OBJECT_LENGTH, reinterpret_cast<PUCHAR>(&keyObjSize),
                           sizeof(keyObjSize), &cbData, 0);
    if (!NtSuccess(st) || keyObjSize == 0) {
        BCryptCloseAlgorithmProvider(hAlg, 0);
        outError = L"获取 AES 密钥对象大小失败：" + FormatNtStatus(st);
        return false;
    }

    uint8_t* keyObj = new uint8_t[keyObjSize];
    BCRYPT_KEY_HANDLE hKey = nullptr;
    st = BCryptGenerateSymmetricKey(
        hAlg,
        &hKey,
        keyObj,
        keyObjSize,
        const_cast<PUCHAR>(key),
        static_cast<ULONG>(kSha256Size),
        0);
    if (!NtSuccess(st)) {
        SecureZeroMemory(keyObj, keyObjSize);
        delete[] keyObj;
        BCryptCloseAlgorithmProvider(hAlg, 0);
        outError = L"生成 AES-256 密钥失败：" + FormatNtStatus(st);
        return false;
    }

    m_algHandle = hAlg;
    m_keyHandle = hKey;
    m_keyObject = keyObj;
    m_keyObjectSize = keyObjSize;
    std::memcpy(m_nonce, iv, 8);
    m_counter = LoadU64LE(iv + 8);
    m_ksPos = kAesBlockSize;
    return true;
}

bool Aes256CtrStream::process(uint8_t* data, size_t len, std::wstring& outError) {
    if (len == 0) return true;
    if (!m_keyHandle) {
        outError = L"AES-256-CTR 流未初始化。";
        return false;
    }

    BCRYPT_KEY_HANDLE hKey = static_cast<BCRYPT_KEY_HANDLE>(m_keyHandle);
    size_t offset = 0;

    // Consume leftover keystream bytes from previous partial block.
    while (offset < len && m_ksPos < kAesBlockSize) {
        data[offset++] ^= m_ksBuf[m_ksPos++];
    }

    // Batch-generate full blocks of keystream (up to 256 blocks = 4096 bytes per CNG call).
    constexpr size_t kBatchBlocks = 256;
    uint8_t ctrBatch[kBatchBlocks * kAesBlockSize];
    uint8_t ksBatch[kBatchBlocks * kAesBlockSize];

    while (len - offset >= kAesBlockSize) {
        size_t blocks = (len - offset) / kAesBlockSize;
        if (blocks > kBatchBlocks) blocks = kBatchBlocks;
        size_t batchBytes = blocks * kAesBlockSize;

        for (size_t b = 0; b < blocks; ++b) {
            uint8_t* dst = ctrBatch + b * kAesBlockSize;
            std::memcpy(dst, m_nonce, 8);
            StoreU64LE(dst + 8, m_counter);
            ++m_counter;
        }

        ULONG cbResult = 0;
        NTSTATUS st = BCryptEncrypt(
            hKey,
            ctrBatch,
            static_cast<ULONG>(batchBytes),
            nullptr,
            nullptr,
            0,
            ksBatch,
            static_cast<ULONG>(batchBytes),
            &cbResult,
            0);
        if (!NtSuccess(st) || cbResult != batchBytes) {
            outError = L"AES-256-CTR 解密失败：" + FormatNtStatus(st);
            return false;
        }

        for (size_t i = 0; i < batchBytes; ++i) {
            data[offset + i] ^= ksBatch[i];
        }
        offset += batchBytes;
    }

    // Handle trailing partial block (< 16 bytes).
    if (offset < len) {
        uint8_t ctrBlock[kAesBlockSize];
        std::memcpy(ctrBlock, m_nonce, 8);
        StoreU64LE(ctrBlock + 8, m_counter);
        ++m_counter;

        ULONG cbResult = 0;
        NTSTATUS st = BCryptEncrypt(
            hKey,
            ctrBlock,
            static_cast<ULONG>(kAesBlockSize),
            nullptr,
            nullptr,
            0,
            m_ksBuf,
            static_cast<ULONG>(kAesBlockSize),
            &cbResult,
            0);
        if (!NtSuccess(st) || cbResult != kAesBlockSize) {
            outError = L"AES-256-CTR 尾部解密失败：" + FormatNtStatus(st);
            return false;
        }

        m_ksPos = 0;
        while (offset < len) {
            data[offset++] ^= m_ksBuf[m_ksPos++];
        }
    }

    return true;
}

} // namespace abinst
