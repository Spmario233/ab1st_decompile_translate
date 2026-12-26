#pragma once

#include <cstddef>
#include <cstdint>
#include <string>

namespace abinst {

constexpr size_t kSha256Size = 32;
constexpr size_t kKeyVerifySize = 16;
constexpr size_t kAesBlockSize = 16;

// Compute SHA-256 of an in-memory buffer using Windows CNG (bcrypt.dll).
bool ComputeBytesSha256(const void* data, size_t len, uint8_t outHash[kSha256Size]);

// Compute SHA-256 of a file on disk using streaming reads.
bool ComputeFileSha256(const std::wstring& filePath,
                       uint8_t outHash[kSha256Size],
                       std::wstring& outError);

// Derive 16-byte key verification tag: SHA256("ABPK2-KEY-VERIFY\0" || masterKey)[0..15]
bool DeriveKeyVerifyTag(const uint8_t masterKey[kSha256Size],
                        uint8_t outTag[kKeyVerifySize]);

// Derive per-entry 16-byte initial CTR IV:
// SHA256("ABPK2-ENTRY-IV\0" || masterKey || uint32_le(entryIndex) || relPathUtf8)[0..15]
bool DeriveEntryCtrIv(const uint8_t masterKey[kSha256Size],
                      uint32_t entryIndex,
                      const std::string& relPathUtf8,
                      uint8_t outIv[kAesBlockSize]);

// Streaming AES-256-CTR cipher backed by Windows CNG (AES-256-ECB keystream generation).
// Counter layout: iv[0..7] fixed nonce + iv[8..15] little-endian uint64 counter incremented per block.
class Aes256CtrStream {
public:
    Aes256CtrStream() = default;
    ~Aes256CtrStream();

    Aes256CtrStream(const Aes256CtrStream&) = delete;
    Aes256CtrStream& operator=(const Aes256CtrStream&) = delete;

    bool init(const uint8_t key[kSha256Size],
              const uint8_t iv[kAesBlockSize],
              std::wstring& outError);
    void reset();

    // Encrypt or decrypt buffer in place (CTR mode is symmetric).
    bool process(uint8_t* data, size_t len, std::wstring& outError);

private:
    void* m_algHandle = nullptr; // BCRYPT_ALG_HANDLE
    void* m_keyHandle = nullptr; // BCRYPT_KEY_HANDLE
    uint8_t* m_keyObject = nullptr;
    uint32_t m_keyObjectSize = 0;

    uint8_t m_nonce[8] = {};
    uint64_t m_counter = 0;
    uint8_t m_ksBuf[kAesBlockSize] = {};
    size_t m_ksPos = kAesBlockSize;
};

} // namespace abinst
