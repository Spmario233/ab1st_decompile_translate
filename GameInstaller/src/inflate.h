#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <string>

namespace abinst {

// Standard IEEE 802.3 CRC32 (matches Python zlib.crc32).
uint32_t Crc32Update(uint32_t crc, const uint8_t* data, size_t len);
uint32_t Crc32Bytes(const uint8_t* data, size_t len);

// Streaming RFC 1951 raw DEFLATE decompressor.
// readFn(buf, maxLen) returns number of bytes read, 0 on EOF, or -1 on error.
// writeFn(buf, len) returns true on success, false to abort.
bool InflateRawStream(
    const std::function<int(uint8_t*, size_t)>& readFn,
    const std::function<bool(const uint8_t*, size_t)>& writeFn,
    uint64_t* outTotalWritten,
    uint32_t* outCrc32,
    std::string* outError);

} // namespace abinst
