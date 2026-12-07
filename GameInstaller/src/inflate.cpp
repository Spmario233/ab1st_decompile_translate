#include "inflate.h"

#include <algorithm>
#include <array>
#include <cstring>
#include <vector>

namespace abinst {

namespace {

struct Crc32Table {
    uint32_t table[256];
    Crc32Table() {
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t c = i;
            for (int k = 0; k < 8; ++k) {
                c = (c & 1u) ? (0xEDB88320u ^ (c >> 1)) : (c >> 1);
            }
            table[i] = c;
        }
    }
};

const Crc32Table& GetCrc32Table() {
    static const Crc32Table kTable;
    return kTable;
}

constexpr int kMaxBits = 15;
constexpr int kFastBits = 10;
constexpr int kFastMask = (1 << kFastBits) - 1;
constexpr size_t kWindowSize = 32768;
constexpr size_t kWindowMask = kWindowSize - 1;
constexpr size_t kInBufSize = 65536;

struct HuffTable {
    // Fast lookup table for codes up to kFastBits:
    // entry > 0 => (symbol << 5) | codeLen
    // entry == 0 => invalid or code longer than kFastBits
    uint32_t fast[1 << kFastBits];
    uint16_t count[kMaxBits + 1];
    uint16_t symbols[288];
    int maxLen = 0;

    bool build(const uint8_t* lengths, int numSymbols) {
        std::memset(fast, 0, sizeof(fast));
        std::memset(count, 0, sizeof(count));
        maxLen = 0;

        for (int i = 0; i < numSymbols; ++i) {
            if (lengths[i] > kMaxBits) return false;
            count[lengths[i]]++;
            if (lengths[i] > maxLen) maxLen = lengths[i];
        }

        if (maxLen == 0) {
            // Empty tree (valid for distance tree when there are no back-references).
            return true;
        }

        // Check for over-subscribed tree.
        int left = 1;
        for (int len = 1; len <= kMaxBits; ++len) {
            left <<= 1;
            left -= count[len];
            if (left < 0) return false;
        }

        uint16_t offsets[kMaxBits + 1];
        offsets[1] = 0;
        for (int len = 1; len < kMaxBits; ++len) {
            offsets[len + 1] = static_cast<uint16_t>(offsets[len] + count[len]);
        }

        for (int sym = 0; sym < numSymbols; ++sym) {
            if (lengths[sym] != 0) {
                symbols[offsets[lengths[sym]]++] = static_cast<uint16_t>(sym);
            }
        }

        // Populate bit-reversed fast lookup table for codes <= kFastBits.
        uint32_t code = 0;
        int symIdx = 0;
        for (int len = 1; len <= maxLen; ++len) {
            int n = count[len];
            for (int i = 0; i < n; ++i) {
                uint16_t sym = symbols[symIdx++];
                if (len <= kFastBits) {
                    uint32_t rev = 0;
                    uint32_t c = code;
                    for (int b = 0; b < len; ++b) {
                        rev = (rev << 1) | (c & 1u);
                        c >>= 1;
                    }
                    uint32_t entry = (static_cast<uint32_t>(sym) << 5) | static_cast<uint32_t>(len);
                    uint32_t step = 1u << len;
                    for (uint32_t idx = rev; idx < (1u << kFastBits); idx += step) {
                        fast[idx] = entry;
                    }
                }
                code++;
            }
            code <<= 1;
        }
        return true;
    }
};

class BitReader {
public:
    explicit BitReader(const std::function<int(uint8_t*, size_t)>& readFn)
        : m_readFn(readFn), m_buf(kInBufSize) {}

    bool ensureBits(int n) {
        while (m_bitCount < n) {
            if (m_pos == m_end) {
                if (!refill()) return false;
            }
            m_bitBuf |= static_cast<uint64_t>(m_buf[m_pos++]) << m_bitCount;
            m_bitCount += 8;
        }
        return true;
    }

    // Best-effort fill for Huffman decoding (doesn't fail if fewer than n bits remain at EOF).
    void fillUpTo(int n) {
        while (m_bitCount < n) {
            if (m_pos == m_end) {
                if (!refill()) break;
            }
            m_bitBuf |= static_cast<uint64_t>(m_buf[m_pos++]) << m_bitCount;
            m_bitCount += 8;
        }
    }

    uint32_t peekBits(int n) const {
        return static_cast<uint32_t>(m_bitBuf & ((1ULL << n) - 1ULL));
    }

    void dropBits(int n) {
        m_bitBuf >>= n;
        m_bitCount -= n;
    }

    bool readBits(int n, uint32_t& out) {
        if (n == 0) {
            out = 0;
            return true;
        }
        if (!ensureBits(n)) return false;
        out = peekBits(n);
        dropBits(n);
        return true;
    }

    void alignToByte() {
        int rem = m_bitCount & 7;
        if (rem) dropBits(rem);
    }

    bool readExactBytes(uint8_t* dst, size_t len) {
        // First drain whole bytes already buffered in m_bitBuf.
        while (len > 0 && m_bitCount >= 8) {
            *dst++ = static_cast<uint8_t>(m_bitBuf & 0xFFu);
            m_bitBuf >>= 8;
            m_bitCount -= 8;
            --len;
        }
        while (len > 0) {
            if (m_pos == m_end) {
                if (!refill()) return false;
            }
            size_t avail = m_end - m_pos;
            size_t take = (avail < len) ? avail : len;
            std::memcpy(dst, m_buf.data() + m_pos, take);
            m_pos += take;
            dst += take;
            len -= take;
        }
        return true;
    }

    bool decodeSymbol(const HuffTable& h, int& outSym) {
        if (h.maxLen == 0) return false;
        fillUpTo(h.maxLen);
        if (m_bitCount <= 0) return false;

        uint32_t fastEntry = h.fast[m_bitBuf & kFastMask];
        if (fastEntry != 0) {
            int len = static_cast<int>(fastEntry & 31u);
            if (len <= m_bitCount) {
                outSym = static_cast<int>(fastEntry >> 5);
                dropBits(len);
                return true;
            }
            return false;
        }

        // Slow path for codes longer than kFastBits.
        uint32_t code = 0;
        uint32_t first = 0;
        int index = 0;
        for (int len = 1; len <= h.maxLen; ++len) {
            if (len > m_bitCount) return false;
            uint32_t bit = static_cast<uint32_t>((m_bitBuf >> (len - 1)) & 1ULL);
            code = (code << 1) | bit;
            uint32_t cnt = h.count[len];
            if (code >= first && code - first < cnt) {
                outSym = h.symbols[index + static_cast<int>(code - first)];
                dropBits(len);
                return true;
            }
            index += static_cast<int>(cnt);
            first = (first + cnt) << 1;
        }
        return false;
    }

    bool hadReadError() const { return m_error; }

private:
    bool refill() {
        if (m_eof || m_error) return false;
        int n = m_readFn(m_buf.data(), m_buf.size());
        if (n < 0) {
            m_error = true;
            return false;
        }
        if (n == 0) {
            m_eof = true;
            return false;
        }
        m_pos = 0;
        m_end = static_cast<size_t>(n);
        return true;
    }

    const std::function<int(uint8_t*, size_t)>& m_readFn;
    std::vector<uint8_t> m_buf;
    size_t m_pos = 0;
    size_t m_end = 0;
    uint64_t m_bitBuf = 0;
    int m_bitCount = 0;
    bool m_eof = false;
    bool m_error = false;
};

class OutputWindow {
public:
    explicit OutputWindow(const std::function<bool(const uint8_t*, size_t)>& writeFn)
        : m_writeFn(writeFn), m_window(kWindowSize, 0) {}

    bool putByte(uint8_t b) {
        m_window[m_pos++] = b;
        if (m_pos == kWindowSize) {
            return flush();
        }
        return true;
    }

    bool copyStored(BitReader& br, size_t len) {
        while (len > 0) {
            size_t space = kWindowSize - m_pos;
            size_t chunk = (len < space) ? len : space;
            if (!br.readExactBytes(m_window.data() + m_pos, chunk)) return false;
            m_pos += chunk;
            len -= chunk;
            if (m_pos == kWindowSize) {
                if (!flush()) return false;
            }
        }
        return true;
    }

    bool copyMatch(size_t dist, size_t len) {
        if (dist == 0 || dist > kWindowSize) return false;
        if (!m_wrapped && dist > m_pos) return false;

        size_t src = (m_pos - dist) & kWindowMask;
        for (size_t i = 0; i < len; ++i) {
            uint8_t b = m_window[src];
            src = (src + 1) & kWindowMask;
            m_window[m_pos++] = b;
            if (m_pos == kWindowSize) {
                if (!flush()) return false;
            }
        }
        return true;
    }

    bool flush() {
        if (m_pos == 0) return true;
        if (!m_writeFn(m_window.data(), m_pos)) return false;
        m_crc = Crc32Update(m_crc, m_window.data(), m_pos);
        m_total += m_pos;
        if (m_pos == kWindowSize) m_wrapped = true;
        m_pos = 0;
        return true;
    }

    uint64_t totalWritten() const { return m_total; }
    uint32_t crc32() const { return m_crc; }

private:
    const std::function<bool(const uint8_t*, size_t)>& m_writeFn;
    std::vector<uint8_t> m_window;
    size_t m_pos = 0;
    bool m_wrapped = false;
    uint64_t m_total = 0;
    uint32_t m_crc = 0;
};

void BuildFixedTables(HuffTable& litLen, HuffTable& dist) {
    uint8_t litLengths[288];
    for (int i = 0; i <= 143; ++i) litLengths[i] = 8;
    for (int i = 144; i <= 255; ++i) litLengths[i] = 9;
    for (int i = 256; i <= 279; ++i) litLengths[i] = 7;
    for (int i = 280; i <= 287; ++i) litLengths[i] = 8;
    litLen.build(litLengths, 288);

    uint8_t distLengths[32];
    for (int i = 0; i < 32; ++i) distLengths[i] = 5;
    dist.build(distLengths, 32);
}

bool BuildDynamicTables(BitReader& br, HuffTable& litLen, HuffTable& dist) {
    uint32_t hlitRaw = 0, hdistRaw = 0, hclenRaw = 0;
    if (!br.readBits(5, hlitRaw) || !br.readBits(5, hdistRaw) || !br.readBits(4, hclenRaw)) {
        return false;
    }
    int hlit = static_cast<int>(hlitRaw) + 257;
    int hdist = static_cast<int>(hdistRaw) + 1;
    int hclen = static_cast<int>(hclenRaw) + 4;
    if (hlit > 286 || hdist > 30) return false;

    static constexpr int kOrder[19] = {
        16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15
    };
    uint8_t clLengths[19] = {};
    for (int i = 0; i < hclen; ++i) {
        uint32_t v = 0;
        if (!br.readBits(3, v)) return false;
        clLengths[kOrder[i]] = static_cast<uint8_t>(v);
    }

    HuffTable clTable;
    if (!clTable.build(clLengths, 19)) return false;

    uint8_t lengths[286 + 32] = {};
    int total = hlit + hdist;
    int idx = 0;
    while (idx < total) {
        int sym = 0;
        if (!br.decodeSymbol(clTable, sym)) return false;
        if (sym < 16) {
            lengths[idx++] = static_cast<uint8_t>(sym);
        } else if (sym == 16) {
            if (idx == 0) return false;
            uint32_t extra = 0;
            if (!br.readBits(2, extra)) return false;
            int rep = 3 + static_cast<int>(extra);
            if (idx + rep > total) return false;
            uint8_t prev = lengths[idx - 1];
            for (int r = 0; r < rep; ++r) lengths[idx++] = prev;
        } else if (sym == 17) {
            uint32_t extra = 0;
            if (!br.readBits(3, extra)) return false;
            int rep = 3 + static_cast<int>(extra);
            if (idx + rep > total) return false;
            for (int r = 0; r < rep; ++r) lengths[idx++] = 0;
        } else if (sym == 18) {
            uint32_t extra = 0;
            if (!br.readBits(7, extra)) return false;
            int rep = 11 + static_cast<int>(extra);
            if (idx + rep > total) return false;
            for (int r = 0; r < rep; ++r) lengths[idx++] = 0;
        } else {
            return false;
        }
    }

    // End-of-block symbol (256) must have a non-zero code length.
    if (lengths[256] == 0) return false;
    if (!litLen.build(lengths, hlit)) return false;
    if (!dist.build(lengths + hlit, hdist)) return false;
    return true;
}

} // namespace

uint32_t Crc32Update(uint32_t crc, const uint8_t* data, size_t len) {
    const auto& tbl = GetCrc32Table().table;
    uint32_t c = crc ^ 0xFFFFFFFFu;
    for (size_t i = 0; i < len; ++i) {
        c = tbl[(c ^ data[i]) & 0xFFu] ^ (c >> 8);
    }
    return c ^ 0xFFFFFFFFu;
}

uint32_t Crc32Bytes(const uint8_t* data, size_t len) {
    return Crc32Update(0, data, len);
}

bool InflateRawStream(
    const std::function<int(uint8_t*, size_t)>& readFn,
    const std::function<bool(const uint8_t*, size_t)>& writeFn,
    uint64_t* outTotalWritten,
    uint32_t* outCrc32,
    std::string* outError) {

    static constexpr uint16_t kLenBase[29] = {
        3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31,
        35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258
    };
    static constexpr uint8_t kLenExtra[29] = {
        0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2,
        3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0
    };
    static constexpr uint16_t kDistBase[30] = {
        1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193,
        257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145,
        8193, 12289, 16385, 24577
    };
    static constexpr uint8_t kDistExtra[30] = {
        0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6,
        7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13
    };

    BitReader br(readFn);
    OutputWindow out(writeFn);

    HuffTable fixedLitLen;
    HuffTable fixedDist;
    bool fixedBuilt = false;

    HuffTable dynLitLen;
    HuffTable dynDist;

    uint32_t bfinal = 0;
    do {
        uint32_t btype = 0;
        if (!br.readBits(1, bfinal) || !br.readBits(2, btype)) {
            if (outError) *outError = br.hadReadError() ? "Input read error" : "Unexpected EOF in deflate header";
            return false;
        }

        if (btype == 0) {
            br.alignToByte();
            uint8_t hdr[4];
            if (!br.readExactBytes(hdr, 4)) {
                if (outError) *outError = "Unexpected EOF in stored block header";
                return false;
            }
            uint16_t len = static_cast<uint16_t>(hdr[0] | (hdr[1] << 8));
            uint16_t nlen = static_cast<uint16_t>(hdr[2] | (hdr[3] << 8));
            if (static_cast<uint16_t>(len ^ 0xFFFFu) != nlen) {
                if (outError) *outError = "Corrupt stored block length";
                return false;
            }
            if (!out.copyStored(br, len)) {
                if (outError) *outError = "Failed copying stored block";
                return false;
            }
        } else if (btype == 1 || btype == 2) {
            const HuffTable* litTbl = nullptr;
            const HuffTable* distTbl = nullptr;
            if (btype == 1) {
                if (!fixedBuilt) {
                    BuildFixedTables(fixedLitLen, fixedDist);
                    fixedBuilt = true;
                }
                litTbl = &fixedLitLen;
                distTbl = &fixedDist;
            } else {
                if (!BuildDynamicTables(br, dynLitLen, dynDist)) {
                    if (outError) *outError = "Invalid dynamic Huffman tables";
                    return false;
                }
                litTbl = &dynLitLen;
                distTbl = &dynDist;
            }

            for (;;) {
                int sym = 0;
                if (!br.decodeSymbol(*litTbl, sym)) {
                    if (outError) *outError = "Failed decoding literal/length symbol";
                    return false;
                }
                if (sym < 256) {
                    if (!out.putByte(static_cast<uint8_t>(sym))) {
                        if (outError) *outError = "Output write failed";
                        return false;
                    }
                } else if (sym == 256) {
                    break;
                } else if (sym <= 285) {
                    int li = sym - 257;
                    uint32_t extra = 0;
                    if (!br.readBits(kLenExtra[li], extra)) {
                        if (outError) *outError = "Unexpected EOF in length extra bits";
                        return false;
                    }
                    size_t matchLen = static_cast<size_t>(kLenBase[li]) + extra;

                    int dsym = 0;
                    if (!br.decodeSymbol(*distTbl, dsym) || dsym >= 30) {
                        if (outError) *outError = "Invalid distance symbol";
                        return false;
                    }
                    uint32_t dextra = 0;
                    if (!br.readBits(kDistExtra[dsym], dextra)) {
                        if (outError) *outError = "Unexpected EOF in distance extra bits";
                        return false;
                    }
                    size_t matchDist = static_cast<size_t>(kDistBase[dsym]) + dextra;
                    if (!out.copyMatch(matchDist, matchLen)) {
                        if (outError) *outError = "Invalid back-reference or write failure";
                        return false;
                    }
                } else {
                    if (outError) *outError = "Invalid literal/length code (>285)";
                    return false;
                }
            }
        } else {
            if (outError) *outError = "Invalid deflate block type (3)";
            return false;
        }
    } while (!bfinal);

    if (!out.flush()) {
        if (outError) *outError = "Final output flush failed";
        return false;
    }
    if (outTotalWritten) *outTotalWritten = out.totalWritten();
    if (outCrc32) *outCrc32 = out.crc32();
    return true;
}

} // namespace abinst
