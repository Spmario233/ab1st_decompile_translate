// SiglusMovieFF - text layout fixes for the Chinese build.
//
// Two engine behaviours are wrong for this build:
//
// 1. Line breaking at the end of a run of punctuation.
//    When the next glyph would overrun the line, the engine asks "is this glyph
//    one that must not start a line?" and, if so, keeps it on the current line.
//    But that allowance is hard-capped at one character, so "。」" at the end of
//    a line leaves "」" alone on the next line.
//    Fix: keep the engine's rule (at most one glyph may sit past the right edge)
//    but let closing brackets / quotes hang without that limit, so a closing mark
//    never starts a line on its own.
//
// 2. Character width of Japanese-only symbols (・ ♪ ...).
//    The engine builds a 64K "is this glyph half width" table once inside its
//    getter (RVA 0x163140) by converting each code unit with wctomb_s under the
//    active ANSI code page and storing 2 for a 2-byte result, 1 otherwise.
//    On a Chinese system (CP936) characters that exist in Shift-JIS but not in
//    GBK - ・, ♪, ∀, ㍉ and so on - fail to convert and end up half width, so
//    they are drawn squeezed and the line is measured too short.  (And on a
//    non-CJK or UTF-8 system code page, Chinese characters themselves suffer
//    the same fate.)
//    Fix: hook the getter's one-time initialization right before it calls
//    __Init_thread_footer to publish the table, and promote every code unit
//    that encodes to 2 bytes in CP932 or CP936 from 1 to 2.  Hooking the
//    getter's own init covers all 15 callers (main dialogue, save/load screen
//    C_elm_object::create_string, str.left_len/cnt, backlog, TextOutW, etc.)
//    regardless of call order and adds zero steady-state overhead.
#include "common.h"
#include "textfix.h"

#include <atomic>
#include <vector>

namespace {

// RVAs inside SiglusEngine.  Every patch is guarded by a byte signature so a
// different engine build is left alone.
const uintptr_t kRvaLimitA          = 0x1ee6fd;  // mov eax,[esi+0x18] / add eax,edx
const uintptr_t kRvaLimitB          = 0x1ee720;  // mov [ebp-0x444],eax
const uintptr_t kRvaBreak           = 0x1ee744;  // "start a new line"
const uintptr_t kRvaContinue        = 0x1ee781;  // "keep the glyph on this line"
const uintptr_t kRvaKinsoku         = 0x1ee73b;  // call <is-kinsoku character>

// Inside the 64K width-table getter (RVA 0x163140):
const uintptr_t kRvaWidthTableMov   = 0x163168;  // mov eax, <width_table>
const uintptr_t kRvaWidthTableStore = 0x1631af;  // mov [esi+<width_table>], al
const uintptr_t kRvaWidthLoopEnd    = 0x1631b5;  // inc esi; cmp esi,0x10000; jl; pop esi; push <guard>
const uintptr_t kRvaWidthFooterCall = 0x1631c4;  // call __Init_thread_footer; add esp,4; jmp

const int32_t kNewXSlot = -0x444;  // [ebp-0x444]: pen position after this glyph

// Closing marks from the engine's own kinsoku table.  These are allowed to hang
// past the two-character allowance: a closing quote must not start a line.
const uint16_t kClosing[] = {
    0x300D, 0x300F, 0x3009, 0x300B, 0x3011, 0x3015, 0x301F,  // 」，』〉》】〕〟
    0xFF09, 0xFF3D, 0xFF5D, 0xFF63,                          // ）］｝｣
    0x201D, 0x2019,                                          // ” ’
    0x0029, 0x005D, 0x007D, 0x003E, 0x0022, 0x0027,          // ) ] } > " '
};

using InitThreadFooterFn = void (__cdecl*)(void*);

uintptr_t g_exeBase = 0;
BYTE* g_cave = nullptr;      // next free byte in the cave
BYTE* g_caveBase = nullptr;  // start of the cave

InitThreadFooterFn g_initThreadFooter = nullptr;
unsigned char* g_widthTable = nullptr;
int32_t* g_widthGuard = nullptr;
std::atomic<bool> g_logReady{false};
std::atomic<int> g_promotedCount{0};
volatile LONG g_applied = 0;  // 0=not yet, 1=in progress, 2=done
volatile LONG g_logged = 0;

bool g_patchedA = false;
bool g_patchedB = false;
bool g_patchedWidth = false;

bool verifyBytes(uintptr_t address, const unsigned char* expect, size_t len) {
    return memcmp((const void*)address, expect, len) == 0;
}

bool writeBytes(uintptr_t address, const unsigned char* bytes, size_t len) {
    DWORD old = 0;
    if (!VirtualProtect((void*)address, len, PAGE_EXECUTE_READWRITE, &old)) {
        return false;
    }
    memcpy((void*)address, bytes, len);
    DWORD ignored = 0;
    VirtualProtect((void*)address, len, old, &ignored);
    FlushInstructionCache(GetCurrentProcess(), (void*)address, len);
    return true;
}

void putRel32(BYTE* field, const void* target) {
    const intptr_t rel = (const BYTE*)target - (field + 4);
    memcpy(field, &rel, 4);
}

// Emits one "right edge + one character (or a closing mark)" test into the code
// cave and returns its entry point.  storeNewX is needed for the second layout
// mode, where the engine has not stored the pen position yet.
BYTE* buildLimitThunk(bool storeNewX) {
    BYTE* start = g_cave;
    BYTE* p = g_cave;

    enum { kLabelOverflow = 0, kLabelBreak = 1, kLabelContinue = 2 };
    BYTE* labels[3] = {};
    struct Fix { BYTE* field; int label; };
    std::vector<Fix> fixes;

    auto jmpLabel = [&](int label) {
        *p++ = 0xE9;
        fixes.push_back({p, label});
        p += 4;
    };
    auto jccLabel = [&](BYTE code, int label) {
        *p++ = 0x0F;
        *p++ = code;
        fixes.push_back({p, label});
        p += 4;
    };
    auto jmpEngine = [&](uintptr_t target) {
        *p++ = 0xE9;
        putRel32(p, (const void*)target);
        p += 4;
    };

    if (storeNewX) {
        *p++ = 0x89; *p++ = 0x85;                 // mov [ebp-0x444],eax
        memcpy(p, &kNewXSlot, 4); p += 4;
    }
    *p++ = 0x8B; *p++ = 0x46; *p++ = 0x18;        // mov eax,[esi+0x18]
    *p++ = 0x03; *p++ = 0xC2;                     // add eax,edx  -> right edge + 1 char
    *p++ = 0x39; *p++ = 0x85;                     // cmp [ebp-0x444],eax
    memcpy(p, &kNewXSlot, 4); p += 4;
    jccLabel(0x8F, kLabelOverflow);               // jg overflow
    *p++ = 0x39; *p++ = 0x95;                     // cmp [ebp-0x444],edx
    memcpy(p, &kNewXSlot, 4); p += 4;
    jccLabel(0x8E, kLabelContinue);               // jle continue
    jmpEngine(g_exeBase + kRvaKinsoku);           // kinsoku test decides

    labels[kLabelOverflow] = p;
    for (uint16_t ch : kClosing) {
        *p++ = 0x66; *p++ = 0x81; *p++ = 0xF9;    // cmp cx, imm16
        memcpy(p, &ch, 2); p += 2;
        jccLabel(0x84, kLabelContinue);           // je continue (hang the mark)
    }
    jmpLabel(kLabelBreak);

    labels[kLabelBreak] = p;
    jmpEngine(g_exeBase + kRvaBreak);
    labels[kLabelContinue] = p;
    jmpEngine(g_exeBase + kRvaContinue);

    for (const Fix& fix : fixes) {
        const intptr_t rel = labels[fix.label] - (fix.field + 4);
        memcpy(fix.field, &rel, 4);
    }
    g_cave = p;
    return start;
}

void logPromotionIfReady() {
    if (g_logReady.load(std::memory_order_acquire) &&
        InterlockedCompareExchange(&g_applied, 2, 2) == 2 &&
        InterlockedCompareExchange(&g_logged, 1, 0) == 0) {
        SMF_INFO("textfix: width table %p, %d glyph(s) promoted to full width",
                 (void*)g_widthTable,
                 g_promotedCount.load(std::memory_order_relaxed));
    }
}

void applyWidthTablePromotion(unsigned char* bytes) {
    if (!bytes) return;
    if (InterlockedCompareExchange(&g_applied, 1, 0) != 0) return;

    // Characters encoded as 2 bytes in CP932 (Shift-JIS) or CP936 (GBK) are
    // full width.  Querying both code pages directly fixes Japanese-only
    // fullwidth symbols on Chinese systems (・, ♪, ∀, ㍉, ...) and also keeps
    // Chinese/Japanese fullwidth characters intact on non-CJK / UTF-8 locales.
    int changed = 0;
    for (unsigned cp = 0x80; cp < 0x10000; ++cp) {
        if (cp >= 0xD800 && cp <= 0xDFFF) continue;
        if (bytes[cp] != 1) continue;
        const wchar_t ch = (wchar_t)cp;
        char mb[8] = {};
        if (WideCharToMultiByte(932, 0, &ch, 1, mb, (int)sizeof(mb),
                                nullptr, nullptr) == 2 ||
            WideCharToMultiByte(936, 0, &ch, 1, mb, (int)sizeof(mb),
                                nullptr, nullptr) == 2) {
            bytes[cp] = 2;
            ++changed;
        }
    }
    g_promotedCount.store(changed, std::memory_order_relaxed);
    InterlockedExchange(&g_applied, 2);
    logPromotionIfReady();
}

// Intercepts __Init_thread_footer(guard) inside the width-table getter
// (RVA 0x163140), immediately after the 64K table build loop finishes and
// while the engine's magic-static initialization lock is still held.
void __cdecl WidthInitHook(void* guard) {
    applyWidthTablePromotion(g_widthTable);
    if (g_initThreadFooter) {
        g_initThreadFooter(guard);
    }
}

bool rel32Fits(const void* from, const void* to) {
    const intptr_t d = (const BYTE*)to - ((const BYTE*)from + 5);
    return d > -0x70000000LL && d < 0x70000000LL;
}

BYTE* buildAbsoluteJumpBridge(const void* target) {
    BYTE* start = g_cave;
    BYTE* p = g_cave;
    const uintptr_t addr = (uintptr_t)target;
    *p++ = 0xB8;                  // mov eax, imm32
    memcpy(p, &addr, 4); p += 4;
    *p++ = 0xFF; *p++ = 0xE0;     // jmp eax
    g_cave = p;
    return start;
}

}  // namespace

void SmfTextFixPatch() {
    HMODULE host = GetModuleHandleW(nullptr);
    if (!host) return;
    g_exeBase = (uintptr_t)host;

    // Code cave for the two limit checks and the width-table init bridge.
    // Kept near the executable so 32-bit relative jumps are guaranteed to reach.
    void* cave = VirtualAlloc((void*)0x10000000, 4096, MEM_COMMIT | MEM_RESERVE,
                              PAGE_EXECUTE_READWRITE);
    if (!cave) {
        cave = VirtualAlloc(nullptr, 4096, MEM_COMMIT | MEM_RESERVE,
                            PAGE_EXECUTE_READWRITE);
    }
    if (!cave) {
        SMF_WARN("textfix: cannot allocate code cave (%lu)", GetLastError());
        return;
    }
    g_caveBase = (BYTE*)cave;
    g_cave = g_caveBase;

    // Mode A: "mov eax,[esi+0x18]; add eax,edx" right before the limit compare.
    {
        static const unsigned char kGuard[5] = {0x8B, 0x46, 0x18, 0x03, 0xC2};
        const uintptr_t site = g_exeBase + kRvaLimitA;
        if (verifyBytes(site, kGuard, 5)) {
            BYTE* thunk = buildLimitThunk(false);
            if (rel32Fits((const void*)site, thunk)) {
                unsigned char patch[5] = {0xE9, 0, 0, 0, 0};
                const intptr_t rel = (intptr_t)thunk - (intptr_t)(site + 5);
                memcpy(patch + 1, &rel, 4);
                g_patchedA = writeBytes(site, patch, 5);
            }
        }
    }
    // Mode B: the same test, one instruction earlier (the pen position is still
    // in eax there).
    {
        static const unsigned char kGuard[6] = {0x89, 0x85, 0xBC, 0xFB, 0xFF, 0xFF};
        const uintptr_t site = g_exeBase + kRvaLimitB;
        if (verifyBytes(site, kGuard, 6)) {
            BYTE* thunk = buildLimitThunk(true);
            if (rel32Fits((const void*)site, thunk)) {
                unsigned char patch[6] = {0xE9, 0, 0, 0, 0, 0x90};
                const intptr_t rel = (intptr_t)thunk - (intptr_t)(site + 5);
                memcpy(patch + 1, &rel, 4);
                g_patchedB = writeBytes(site, patch, 6);
            }
        }
    }

    // Width table: hook __Init_thread_footer inside the getter (RVA 0x163140)
    // so the 64K table is corrected once before being published to any caller
    // (main dialogue, save/load screen create_string, str.left_len, etc.).
    {
        static const unsigned char kGuardMov[1] = {0xB8};
        static const unsigned char kGuardStore[2] = {0x88, 0x86};
        static const unsigned char kGuardLoopEnd[11] = {
            0x46,                                // inc esi
            0x81, 0xFE, 0x00, 0x00, 0x01, 0x00,  // cmp esi, 0x10000
            0x7C, 0xD5,                          // jl  -0x2b
            0x5E,                                // pop esi
            0x68,                                // push <guard>
        };
        static const unsigned char kGuardFooter[10] = {
            0xE8, 0xD8, 0xC6, 0x1F, 0x00,        // call __Init_thread_footer
            0x83, 0xC4, 0x04,                    // add esp, 4
            0xEB, 0x97,                          // jmp return_table
        };

        const uintptr_t movSite = g_exeBase + kRvaWidthTableMov;
        const uintptr_t storeSite = g_exeBase + kRvaWidthTableStore;
        const uintptr_t loopEndSite = g_exeBase + kRvaWidthLoopEnd;
        const uintptr_t footerSite = g_exeBase + kRvaWidthFooterCall;

        if (verifyBytes(movSite, kGuardMov, sizeof(kGuardMov)) &&
            verifyBytes(storeSite, kGuardStore, sizeof(kGuardStore)) &&
            verifyBytes(loopEndSite, kGuardLoopEnd, sizeof(kGuardLoopEnd)) &&
            verifyBytes(footerSite, kGuardFooter, sizeof(kGuardFooter))) {
            unsigned char* tableA = nullptr;
            unsigned char* tableB = nullptr;
            int32_t* guardPtr = nullptr;
            int32_t origRel = 0;
            memcpy(&tableA, (const void*)(movSite + 1), 4);
            memcpy(&tableB, (const void*)(storeSite + 2), 4);
            memcpy(&guardPtr, (const void*)(loopEndSite + 11), 4);
            memcpy(&origRel, (const void*)(footerSite + 1), 4);

            if (tableA && tableA == tableB) {
                g_widthTable = tableA;
                g_widthGuard = guardPtr;
                g_initThreadFooter = (InitThreadFooterFn)(footerSite + 5 + origRel);

                BYTE* bridge = buildAbsoluteJumpBridge((const void*)&WidthInitHook);
                if (rel32Fits((const void*)footerSite, bridge)) {
                    unsigned char repl[5] = {0xE8, 0, 0, 0, 0};
                    const intptr_t rel = (intptr_t)bridge - (intptr_t)(footerSite + 5);
                    memcpy(repl + 1, &rel, 4);
                    g_patchedWidth = writeBytes(footerSite, repl, 5);
                }
            }
        }
    }

    FlushInstructionCache(GetCurrentProcess(), g_caveBase, 1024);
}

void SmfTextFixInit() {
    g_logReady.store(true, std::memory_order_release);

    SMF_INFO("textfix: wrap limit A=%d B=%d, width init hook=%d (table=%p)",
             g_patchedA ? 1 : 0, g_patchedB ? 1 : 0, g_patchedWidth ? 1 : 0,
             (void*)g_widthTable);
    if (!g_patchedA && !g_patchedB) {
        SMF_WARN("textfix: line-break patch sites not found (engine build changed?)");
    }
    if (!g_patchedWidth) {
        SMF_WARN("textfix: width table init site not found (engine build changed?)");
    }

    // Fallback when the DLL is injected after the width table was already built
    // (MSVC magic-static epoch becomes < 0 and != -1 once __Init_thread_footer
    // has run).
    if (g_patchedWidth && g_widthTable && g_widthGuard &&
        InterlockedCompareExchange(&g_applied, 0, 0) == 0) {
        const int32_t guardVal = *g_widthGuard;
        if (guardVal < 0 && guardVal != -1) {
            applyWidthTablePromotion(g_widthTable);
        }
    }

    logPromotionIfReady();
}