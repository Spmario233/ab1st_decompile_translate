#pragma once

#include <cstdint>
#include <functional>
#include <string>
#include <vector>

namespace abinst {

constexpr uint16_t kMethodStore = 0;
constexpr uint16_t kMethodDeflate = 1;

struct AbpkEntry {
    std::string relPathUtf8;  // Forward-slash relative path inside binary/
    std::wstring relPathWide; // Backslash relative path for Win32
    uint64_t dataOffset = 0;  // Offset relative to payloadOffset
    uint64_t compSize = 0;
    uint64_t rawSize = 0;
    uint32_t crc32 = 0;
    uint16_t method = 0;
};

struct ExtractProgress {
    size_t currentIndex = 0;
    size_t totalFiles = 0;
    uint64_t bytesDone = 0;
    uint64_t totalBytes = 0;
    std::wstring currentFile;
};

// Returns false from ProgressFn to request abort (not normally used during extraction).
using ProgressFn = std::function<bool(const ExtractProgress&)>;

// Callback invoked when writing a target file fails (e.g. locked by running game).
// Return true to retry the same file, false to abort installation.
using RetryPromptFn = std::function<bool(const std::wstring& targetPath, uint32_t winErr)>;

class AbpkArchive {
public:
    AbpkArchive() = default;
    ~AbpkArchive();

    AbpkArchive(const AbpkArchive&) = delete;
    AbpkArchive& operator=(const AbpkArchive&) = delete;

    bool open(const std::wstring& exePath, std::wstring& outError);
    void close();

    bool isOpen() const { return m_entries.size() > 0 || m_isOpen; }
    const std::vector<AbpkEntry>& entries() const { return m_entries; }
    uint64_t totalRawBytes() const { return m_totalRawBytes; }

    // Read a single entry directly into memory (e.g., 1st_beat/SiglusMovieFF.resources.txt).
    bool readEntryToMemory(const std::string& relPathUtf8,
                           std::string& outBytes,
                           std::wstring& outError) const;

    // Extract all entries to targetRootDir, overwriting any existing files.
    bool extractAll(const std::wstring& targetRootDir,
                    const ProgressFn& progressFn,
                    const RetryPromptFn& retryFn,
                    std::wstring& outError) const;

private:
    bool extractEntryToFile(const AbpkEntry& entry,
                            const std::wstring& fullTargetPath,
                            uint64_t& runningBytesDone,
                            size_t entryIdx,
                            const ProgressFn& progressFn,
                            uint32_t& outWinErr,
                            std::wstring& outError) const;

    void* m_fileHandle = nullptr; // HANDLE (avoid pulling windows.h into header)
    bool m_isOpen = false;
    uint64_t m_payloadOffset = 0;
    uint64_t m_totalRawBytes = 0;
    std::vector<AbpkEntry> m_entries;
};

std::wstring Utf8ToWide(const std::string& utf8);
std::string WideToUtf8(const std::wstring& wide);

} // namespace abinst
