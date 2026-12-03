// SiglusMovieFF - font settings window high-DPI repair.
//
// SiglusEngine declares Per-Monitor DPI awareness (True/PM), so at >100%
// scaling Windows renders the "font settings" window (cfg_wnd_solo_font) at
// native DPI with a scaled DEFAULT_GUI_FONT (e.g. 24 px at 200%).  However,
// C_cfg_wnd_func_font creates all child controls, the initial client size
// (480x410), the minimum resize bounds, and the sample preview font
// (CreateFontW height = +24) using hard-coded 96-DPI pixel constants.
//
// We intercept CreateWindowExW to subclass the font settings dialog as soon as
// its first child is created, then:
//   1. On first show (after the engine has created all controls and optionally
//      restored window.ini's saved window_rect), scale the window size when no
//      saved size is present (or if the saved size is smaller than the DPI
//      minimum), and enforce DPI-scaled minimum track size via WM_GETMINMAXINFO.
//   2. Subclass the sample preview Static control (WS_EX_STATICEDGE /
//      SS_CENTERIMAGE) and scale every HFONT sent via WM_SETFONT by dpi/96
//      so the preview text ("「天使的心跳！Ab1」") scales properly with Windows.
//   3. Take over WM_SIZE synchronously using BeginDeferWindowPos /
//      EndDeferWindowPos + WS_CLIPCHILDREN without letting the engine's 96-DPI
//      WM_SIZE handler jump controls back and forth or erasing the entire
//      dialog background on every drag frame.
#include "common.h"
#include "fontdlg.h"

#include <algorithm>
#include <set>
#include <cwctype>

namespace {

using CreateWindowExWFn = HWND (WINAPI*)(DWORD, LPCWSTR, LPCWSTR, DWORD, int, int,
                                         int, int, HWND, HMENU, HINSTANCE, LPVOID);
using EnumFontFamiliesExWFn = int (WINAPI*)(HDC, LPLOGFONTW, FONTENUMPROCW, LPARAM, DWORD);
CreateWindowExWFn     g_origCreateWindowExW = nullptr;
EnumFontFamiliesExWFn g_origEnumFontFamiliesExW = nullptr;

const UINT kMsgSnapshot = WM_APP + 0x51;
#ifndef WM_DPICHANGED
#define WM_DPICHANGED 0x02E0
#endif

HWND    g_dlg = nullptr;
WNDPROC g_origDlgProc = nullptr;
bool    g_snapped = false;
bool    g_active = false;
bool    g_inLayout = false;
int     g_lastListItemH = 0;
int     g_minWinW = 0;
int     g_minWinH = 0;
HWND    g_statusHwnd = nullptr;

HWND     g_sampleHwnd = nullptr;
WNDPROC  g_origSampleProc = nullptr;
HFONT    g_sampleScaledFont = nullptr;
LOGFONTW g_sampleOrigLf = {};
bool     g_hasSampleOrigLf = false;
bool     g_sampleOrigWasStock = false;

struct Item {
    HWND         hwnd = nullptr;
    DWORD        style = 0;
    DWORD        exStyle = 0;
    std::wstring cls;
    std::wstring text;
    bool         push = false;
    bool         check = false;
    bool         radio = false;
    bool         group = false;
    bool         stat = false;
    bool         sample = false;
    bool         list = false;
    bool         status = false;
};

struct Orig { int x = 0, y = 0, w = 0, h = 0; };

std::vector<Item> g_items;
std::vector<Orig> g_orig;

int ScalePx(int px96, int dpi) {
    return MulDiv(px96, dpi, 96);
}

int GetDpiFor(HWND hwnd) {
    typedef UINT (WINAPI* GetDpiForWindowFn)(HWND);
    static GetDpiForWindowFn fn = nullptr;
    static bool resolved = false;
    if (!resolved) {
        resolved = true;
        HMODULE user32 = GetModuleHandleW(L"user32.dll");
        if (!user32) user32 = LoadLibraryW(L"user32.dll");
        if (user32) fn = (GetDpiForWindowFn)GetProcAddress(user32, "GetDpiForWindow");
    }
    if (fn) {
        UINT dpi = fn(hwnd);
        if (dpi >= 96 && dpi <= 960) return (int)dpi;
    }
    HDC dc = GetDC(hwnd);
    int dpi = dc ? GetDeviceCaps(dc, LOGPIXELSY) : 96;
    if (dc) ReleaseDC(hwnd, dc);
    return dpi > 0 ? dpi : 96;
}

HFONT CtrlFont(HWND hwnd) {
    return (HFONT)(uintptr_t)SendMessageW(hwnd, WM_GETFONT, 0, 0);
}

int FontHeight(HWND hwnd, int fallback) {
    HFONT font = CtrlFont(hwnd);
    if (!font) return fallback;
    LOGFONTW lf = {};
    if (!GetObjectW(font, sizeof(lf), &lf)) return fallback;
    int h = lf.lfHeight < 0 ? -lf.lfHeight : lf.lfHeight;
    return h > 0 ? h : fallback;
}

int TextWidth(HWND hwnd, const std::wstring& text) {
    if (text.empty()) return 0;
    HDC dc = GetDC(hwnd);
    if (!dc) return 0;
    HFONT font = CtrlFont(hwnd);
    HGDIOBJ old = font ? SelectObject(dc, font) : nullptr;
    SIZE sz = {};
    GetTextExtentPoint32W(dc, text.c_str(), (int)text.size(), &sz);
    if (old) SelectObject(dc, old);
    ReleaseDC(hwnd, dc);
    return sz.cx;
}

bool IsFontDialog(HWND hwnd) {
    wchar_t cls[64] = {};
    if (!hwnd || !GetClassNameW(hwnd, cls, _countof(cls))) return false;
    if (_wcsicmp(cls, L"#32770") != 0) return false;
    wchar_t title[160] = {};
    GetWindowTextW(hwnd, title, _countof(title));
    return wcsstr(title, L"字体") || wcsstr(title, L"フォント") ||
           wcsstr(title, L"Font") || wcsstr(title, L"font");
}

HFONT CreateScaledSampleFont(const LOGFONTW& srcLf, bool wasStockGuiFont, int dpi) {
    if (dpi < 108) return nullptr;
    LOGFONTW lf = srcLf;
    if (wasStockGuiFont) {
        // Fallback before frame() sets the selected font: match the engine's
        // 96-DPI +24 px preview font scaled to current DPI.
        lf.lfHeight = ScalePx(24, dpi);
    } else if (lf.lfHeight != 0) {
        // Engine calls CreateFontW(24, ...) in 96-DPI pixels.
        lf.lfHeight = ScalePx(lf.lfHeight, dpi);
    } else {
        lf.lfHeight = ScalePx(24, dpi);
    }
    lf.lfWidth = 0;
    return CreateFontIndirectW(&lf);
}

void ApplyScaledSampleFontForDpi(int dpi) {
    if (!g_sampleHwnd || !IsWindow(g_sampleHwnd) || !g_hasSampleOrigLf) return;
    if (dpi < 108) return;
    HFONT scaled = CreateScaledSampleFont(g_sampleOrigLf, g_sampleOrigWasStock, dpi);
    if (!scaled) return;
    WNDPROC proc = g_origSampleProc;
    if (proc) {
        CallWindowProcW(proc, g_sampleHwnd, WM_SETFONT, (WPARAM)scaled, TRUE);
    } else {
        SendMessageW(g_sampleHwnd, WM_SETFONT, (WPARAM)scaled, TRUE);
    }
    if (g_sampleScaledFont) DeleteObject(g_sampleScaledFont);
    g_sampleScaledFont = scaled;
}

LRESULT CALLBACK SampleProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    if (hwnd == g_sampleHwnd && msg == WM_SETFONT) {
        HFONT incoming = (HFONT)wParam;
        if (incoming && incoming != g_sampleScaledFont) {
            LOGFONTW lf = {};
            if (GetObjectW(incoming, sizeof(lf), &lf)) {
                g_sampleOrigLf = lf;
                g_hasSampleOrigLf = true;
                g_sampleOrigWasStock = (incoming == (HFONT)GetStockObject(DEFAULT_GUI_FONT));

                int dpi = GetDpiFor(g_dlg ? g_dlg : hwnd);
                if (dpi >= 108) {
                    HFONT scaled = CreateScaledSampleFont(lf, g_sampleOrigWasStock, dpi);
                    if (scaled) {
                        LRESULT r = g_origSampleProc
                            ? CallWindowProcW(g_origSampleProc, hwnd, msg, (WPARAM)scaled, lParam)
                            : DefWindowProcW(hwnd, msg, (WPARAM)scaled, lParam);
                        if (g_sampleScaledFont) DeleteObject(g_sampleScaledFont);
                        g_sampleScaledFont = scaled;
                        return r;
                    }
                }
            }
        }
    }

    WNDPROC orig = g_origSampleProc;
    LRESULT result = orig
        ? CallWindowProcW(orig, hwnd, msg, wParam, lParam)
        : DefWindowProcW(hwnd, msg, wParam, lParam);

    if (hwnd == g_sampleHwnd && msg == WM_NCDESTROY) {
        if (g_sampleScaledFont) {
            DeleteObject(g_sampleScaledFont);
            g_sampleScaledFont = nullptr;
        }
        g_sampleHwnd = nullptr;
        g_origSampleProc = nullptr;
        g_hasSampleOrigLf = false;
        g_sampleOrigWasStock = false;
    }
    return result;
}

void ResetDialogState() {
    if (g_sampleScaledFont) {
        DeleteObject(g_sampleScaledFont);
        g_sampleScaledFont = nullptr;
    }
    g_sampleHwnd = nullptr;
    g_origSampleProc = nullptr;
    g_hasSampleOrigLf = false;
    g_sampleOrigWasStock = false;

    g_dlg = nullptr;
    g_origDlgProc = nullptr;
    g_snapped = false;
    g_active = false;
    g_inLayout = false;
    g_lastListItemH = 0;
    g_minWinW = 0;
    g_minWinH = 0;
    g_statusHwnd = nullptr;
    g_items.clear();
    g_orig.clear();
}

BOOL CALLBACK SnapshotProc(HWND child, LPARAM) {
    // Only consider direct children of the dialog.
    if (GetParent(child) != g_dlg) return TRUE;

    Item it;
    it.hwnd = child;
    it.style = (DWORD)GetWindowLongW(child, GWL_STYLE);
    it.exStyle = (DWORD)GetWindowLongW(child, GWL_EXSTYLE);
    wchar_t buf[256] = {};
    GetClassNameW(child, buf, _countof(buf));
    it.cls = buf;
    buf[0] = 0;
    GetWindowTextW(child, buf, _countof(buf));
    it.text = buf;

    const DWORD type = it.style & 0x0F;
    if (_wcsicmp(it.cls.c_str(), L"Button") == 0) {
        if (type == BS_PUSHBUTTON || type == BS_DEFPUSHBUTTON) it.push = true;
        else if (type == BS_CHECKBOX || type == BS_AUTOCHECKBOX) it.check = true;
        else if (type == BS_RADIOBUTTON || type == BS_AUTORADIOBUTTON) it.radio = true;
        else if (type == BS_GROUPBOX) it.group = true;
    } else if (_wcsicmp(it.cls.c_str(), L"Static") == 0) {
        it.stat = true;
        if ((it.exStyle & WS_EX_STATICEDGE) != 0 || (it.style & SS_CENTERIMAGE) != 0) {
            it.sample = true;
        }
    } else if (_wcsicmp(it.cls.c_str(), L"ListBox") == 0) {
        it.list = true;
    } else if (_wcsicmp(it.cls.c_str(), L"msctls_statusbar32") == 0) {
        it.status = true;
        g_statusHwnd = child;
    }
    g_items.push_back(it);

    RECT r = {};
    GetWindowRect(child, &r);
    POINT tl = { r.left, r.top };
    ScreenToClient(g_dlg, &tl);
    Orig o;
    o.x = tl.x;
    o.y = tl.y;
    o.w = r.right - r.left;
    o.h = r.bottom - r.top;
    g_orig.push_back(o);
    return TRUE;
}

struct Row {
    int top = 0;
    bool isSample = false;
    std::vector<size_t> idx;
};

struct LayoutMetrics {
    int dpi = 96;
    int fontH = 12;
    int sampleFontH = 24;
    int listItemH = 15;
    int rowH = 16;
    int sampleH = 32;
    int btnH = 24;
    int pad = 12;
    int gap = 6;
    int tightGap = 2;
    int listBottomGap = 12;
    int btnTopGap = 12;
    int btnBottomGap = 8;
    int btnGap = 8;
    int checkExtra = 22;
    int btnExtra = 24;
    int statusH = 0;

    size_t listIdx = (size_t)-1;
    size_t statusIdx = (size_t)-1;
    std::vector<Row> rows;
    std::vector<int> rowHeights;
    std::vector<int> rowGapsAfter;
    std::vector<size_t> pushes;

    int belowListH = 0;
    int minClientW = 480;
    int minClientH = 410;
    int defClientW = 480;
    int defClientH = 410;
};

bool BuildMetrics(HWND dlg, int dpi, LayoutMetrics& m) {
    m.dpi = dpi;
    for (size_t i = 0; i < g_items.size(); ++i) {
        if (g_items[i].list) m.listIdx = i;
        else if (g_items[i].status) m.statusIdx = i;
    }
    if (m.listIdx == (size_t)-1) return false;

    m.fontH = FontHeight(g_items[m.listIdx].hwnd, ScalePx(12, dpi));
    m.sampleFontH = ScalePx(24, dpi);
    m.listItemH = m.fontH + ScalePx(3, dpi);
    m.rowH = std::max(ScalePx(16, dpi), m.fontH + ScalePx(4, dpi));
    m.sampleH = std::max(ScalePx(32, dpi), m.sampleFontH + ScalePx(8, dpi));
    m.btnH = std::max(ScalePx(24, dpi), m.fontH + ScalePx(10, dpi));
    m.pad = ScalePx(12, dpi);
    m.gap = ScalePx(6, dpi);
    m.tightGap = ScalePx(2, dpi);
    m.listBottomGap = ScalePx(12, dpi);
    m.btnTopGap = ScalePx(12, dpi);
    m.btnBottomGap = ScalePx(8, dpi);
    m.btnGap = ScalePx(8, dpi);
    m.checkExtra = ScalePx(22, dpi);
    m.btnExtra = ScalePx(24, dpi);

    // Check the status bar's own WS_VISIBLE style rather than IsWindowVisible():
    // SnapshotAndInit runs inside WM_SHOWWINDOW(TRUE) before Windows sets
    // WS_VISIBLE on the parent dialog, where IsWindowVisible() would return FALSE
    // and make statusH jump from 0 to ~44px on the next WM_SIZE (e.g. reset click).
    if (m.statusIdx != (size_t)-1 &&
        (GetWindowLongW(g_items[m.statusIdx].hwnd, GWL_STYLE) & WS_VISIBLE) != 0) {
        RECT sr = {};
        GetWindowRect(g_items[m.statusIdx].hwnd, &sr);
        m.statusH = std::max(0, (int)(sr.bottom - sr.top));
    }

    for (size_t i = 0; i < g_items.size(); ++i) {
        const Item& it = g_items[i];
        if (it.list || it.status || it.group) continue;
        if (it.push) { m.pushes.push_back(i); continue; }
        if (!it.check && !it.radio && !it.stat) continue;

        bool placed = false;
        for (Row& r : m.rows) {
            if (abs(r.top - g_orig[i].y) <= 2) {
                r.idx.push_back(i);
                if (it.sample) r.isSample = true;
                placed = true;
                break;
            }
        }
        if (!placed) {
            Row r;
            r.top = g_orig[i].y;
            r.isSample = it.sample;
            r.idx.push_back(i);
            m.rows.push_back(r);
        }
    }

    std::sort(m.rows.begin(), m.rows.end(),
              [](const Row& a, const Row& b) { return a.top < b.top; });
    for (Row& r : m.rows) {
        std::sort(r.idx.begin(), r.idx.end(),
                  [](size_t a, size_t b) { return g_orig[a].x < g_orig[b].x; });
    }
    std::sort(m.pushes.begin(), m.pushes.end(),
              [](size_t a, size_t b) { return g_orig[a].x > g_orig[b].x; });

    m.rowHeights.resize(m.rows.size(), m.rowH);
    m.rowGapsAfter.resize(m.rows.size(), m.gap);

    int maxRowW = 0;
    for (size_t r = 0; r < m.rows.size(); ++r) {
        const Row& row = m.rows[r];
        if (row.isSample) {
            m.rowHeights[r] = m.sampleH;
        }
        // Keep the warning static visually paired with the checkbox above it
        // (matching the engine's 0 px gap between checkbox1 and warning static).
        if (r + 1 < m.rows.size() && row.idx.size() == 1 && g_items[row.idx[0]].check &&
            m.rows[r + 1].idx.size() == 1 && g_items[m.rows[r + 1].idx[0]].stat &&
            !m.rows[r + 1].isSample) {
            m.rowGapsAfter[r] = m.tightGap;
        }
        if (r + 1 == m.rows.size()) {
            m.rowGapsAfter[r] = m.btnTopGap;
        }

        int rowW = 0;
        if (row.idx.size() >= 2) {
            for (size_t k = 0; k < row.idx.size(); ++k) {
                size_t i = row.idx[k];
                int w = TextWidth(g_items[i].hwnd, g_items[i].text) + m.checkExtra;
                rowW += w;
                if (k + 1 < row.idx.size()) rowW += m.gap;
            }
        } else if (row.idx.size() == 1) {
            size_t i = row.idx[0];
            if (g_items[i].sample) {
                rowW = ScalePx(280, dpi);
            } else if (g_items[i].check || g_items[i].radio) {
                rowW = TextWidth(g_items[i].hwnd, g_items[i].text) + m.checkExtra;
            } else {
                rowW = TextWidth(g_items[i].hwnd, g_items[i].text) + ScalePx(8, dpi);
            }
        }
        if (rowW > maxRowW) maxRowW = rowW;
    }

    int pushRowW = 0;
    for (size_t k = 0; k < m.pushes.size(); ++k) {
        size_t i = m.pushes[k];
        int w = std::max(ScalePx(g_orig[i].w, dpi),
                         TextWidth(g_items[i].hwnd, g_items[i].text) + m.btnExtra);
        pushRowW += w;
        if (k + 1 < m.pushes.size()) pushRowW += m.btnGap;
    }
    if (pushRowW > maxRowW) maxRowW = pushRowW;

    m.belowListH = m.listBottomGap;
    for (size_t r = 0; r < m.rows.size(); ++r) {
        m.belowListH += m.rowHeights[r] + m.rowGapsAfter[r];
    }
    m.belowListH += m.btnH + m.btnBottomGap;

    const int requiredClientW = maxRowW + 2 * m.pad;
    const int scaledDefaultW = ScalePx(480, dpi);
    const int scaledDefaultH = ScalePx(410, dpi);
    const int minListH = 5 * m.listItemH + ScalePx(8, dpi);

    m.minClientW = std::max(scaledDefaultW, requiredClientW);
    m.minClientH = m.pad + minListH + m.belowListH + m.statusH;
    m.defClientW = m.minClientW;
    m.defClientH = std::max(scaledDefaultH, m.minClientH);
    return true;
}

void UpdateMinTrackAndInitialSize(HWND dlg, bool adjustInitialSize) {
    const int dpi = GetDpiFor(dlg);
    if (dpi < 108) {
        g_active = false;
        g_minWinW = 0;
        g_minWinH = 0;
        return;
    }

    LayoutMetrics m;
    if (!BuildMetrics(dlg, dpi, m)) return;
    g_active = true;

    RECT wr = {}, cr = {};
    GetWindowRect(dlg, &wr);
    GetClientRect(dlg, &cr);
    const int curWinW = (int)(wr.right - wr.left);
    const int curWinH = (int)(wr.bottom - wr.top);
    const int ncW = std::max(0, curWinW - (int)(cr.right - cr.left));
    const int ncH = std::max(0, curWinH - (int)(cr.bottom - cr.top));

    RECT rcWork = { 0, 0, GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN) };
    HMONITOR mon = MonitorFromWindow(dlg, MONITOR_DEFAULTTONEAREST);
    if (mon) {
        MONITORINFO mi = {};
        mi.cbSize = sizeof(mi);
        if (GetMonitorInfoW(mon, &mi)) rcWork = mi.rcWork;
    }
    const int workW = std::max(320, (int)(rcWork.right - rcWork.left));
    const int workH = std::max(240, (int)(rcWork.bottom - rcWork.top));

    g_minWinW = std::min(m.minClientW + ncW, workW);
    g_minWinH = std::min(m.minClientH + ncH, workH);

    if (!adjustInitialSize) return;

    const int defWinW = std::min(m.defClientW + ncW, workW);
    const int defWinH = std::min(m.defClientH + ncH, workH);

    // Without a remembered window_rect in window.ini, C_cfg_wnd_func_font sets
    // the client area to 480x410 (unscaled 96-DPI default).  Expand to the full
    // DPI-scaled default size; if a saved window_rect is already larger than
    // the minimum, preserve the user's remembered dimensions.
    const bool isUnscaledDefault = (cr.right <= 500 && cr.bottom <= 430);
    int targetW = isUnscaledDefault ? std::max(curWinW, defWinW)
                                    : std::max(curWinW, g_minWinW);
    int targetH = isUnscaledDefault ? std::max(curWinH, defWinH)
                                    : std::max(curWinH, g_minWinH);
    targetW = std::min(targetW, workW);
    targetH = std::min(targetH, workH);

    if (targetW != curWinW || targetH != curWinH) {
        int nx = wr.left;
        int ny = wr.top;
        if (nx + targetW > rcWork.right) nx = rcWork.right - targetW;
        if (ny + targetH > rcWork.bottom) ny = rcWork.bottom - targetH;
        if (nx < rcWork.left) nx = rcWork.left;
        if (ny < rcWork.top) ny = rcWork.top;

        g_inLayout = true;
        SetWindowPos(dlg, nullptr, nx, ny, targetW, targetH,
                     SWP_NOZORDER | SWP_NOACTIVATE);
        g_inLayout = false;

        SMF_INFO("font dialog %p resized: %dx%d -> %dx%d (dpi=%d unscaled_default=%d)",
                 (void*)dlg, curWinW, curWinH, targetW, targetH, dpi,
                 isUnscaledDefault ? 1 : 0);
    }
}

void Reflow(HWND dlg, bool initialRedraw) {
    const int dpi = GetDpiFor(dlg);
    if (dpi < 108) return;

    LayoutMetrics m;
    if (!BuildMetrics(dlg, dpi, m)) return;

    RECT cr = {};
    GetClientRect(dlg, &cr);
    if (cr.right <= 0 || cr.bottom <= 0) return;

    if (m.listItemH != g_lastListItemH) {
        SendMessageW(g_items[m.listIdx].hwnd, LB_SETITEMHEIGHT, 0, (LPARAM)m.listItemH);
        g_lastListItemH = m.listItemH;
    }

    const int bottomLimit = cr.bottom - m.statusH;
    const int listTop = m.pad;
    const int minListH = 3 * m.listItemH;
    int listH = bottomLimit - m.belowListH - listTop;
    if (listH < minListH) listH = minListH;
    const int fullW = std::max(ScalePx(100, dpi), (int)cr.right - 2 * m.pad);

    struct MoveOp {
        HWND hwnd;
        int x, y, w, h;
        bool isSample;
    };
    std::vector<MoveOp> ops;
    ops.reserve(g_items.size());

    ops.push_back({ g_items[m.listIdx].hwnd, m.pad, listTop, fullW, listH, false });

    int y = listTop + listH + m.listBottomGap;
    for (size_t r = 0; r < m.rows.size(); ++r) {
        const Row& row = m.rows[r];
        const int h = m.rowHeights[r];

        if (row.idx.size() >= 2) {
            int x = m.pad;
            for (size_t i : row.idx) {
                int w = TextWidth(g_items[i].hwnd, g_items[i].text) + m.checkExtra;
                ops.push_back({ g_items[i].hwnd, x, y, w, h, false });
                x += w + m.gap;
            }
        } else if (row.idx.size() == 1) {
            size_t i = row.idx[0];
            ops.push_back({ g_items[i].hwnd, m.pad, y, fullW, h, g_items[i].sample });
        }
        y += h + m.rowGapsAfter[r];
    }

    int bx = cr.right - m.pad;
    int by = bottomLimit - m.btnBottomGap - m.btnH;
    if (by < y) by = y;
    for (size_t i : m.pushes) {
        int w = std::max(ScalePx(g_orig[i].w, dpi),
                         TextWidth(g_items[i].hwnd, g_items[i].text) + m.btnExtra);
        bx -= w;
        ops.push_back({ g_items[i].hwnd, bx, by, w, m.btnH, false });
        bx -= m.btnGap;
    }

    bool sampleResized = false;
    HDWP hdwp = BeginDeferWindowPos((int)ops.size());
    for (const MoveOp& op : ops) {
        if (!op.hwnd || !IsWindow(op.hwnd)) continue;

        RECT cur = {};
        GetWindowRect(op.hwnd, &cur);
        MapWindowPoints(nullptr, dlg, (LPPOINT)&cur, 2);
        const int curW = cur.right - cur.left;
        const int curH = cur.bottom - cur.top;
        if (cur.left == op.x && cur.top == op.y && curW == op.w && curH == op.h) {
            continue;
        }
        if (op.isSample && (curW != op.w || curH != op.h)) {
            sampleResized = true;
        }

        const UINT flags = SWP_NOZORDER | SWP_NOACTIVATE;
        if (hdwp) {
            hdwp = DeferWindowPos(hdwp, op.hwnd, nullptr, op.x, op.y, op.w, op.h, flags);
        } else {
            SetWindowPos(op.hwnd, nullptr, op.x, op.y, op.w, op.h, flags);
        }
    }
    if (hdwp) EndDeferWindowPos(hdwp);

    if (initialRedraw) {
        RedrawWindow(dlg, nullptr, nullptr,
                     RDW_INVALIDATE | RDW_ERASE | RDW_ALLCHILDREN | RDW_UPDATENOW);
        SMF_INFO("font dialog %p fixed: dpi=%d client=%dx%d font=%dpx sample=%dpx rows=%d",
                 (void*)dlg, dpi, (int)cr.right, (int)cr.bottom,
                 m.fontH, m.sampleFontH, (int)m.rows.size());
    } else if (sampleResized && g_sampleHwnd && IsWindow(g_sampleHwnd)) {
        // Refresh the 1px WS_EX_STATICEDGE border and centered preview text
        // without erasing the parent dialog.
        RedrawWindow(g_sampleHwnd, nullptr, nullptr, RDW_INVALIDATE | RDW_FRAME);
    }
}

void Layout(HWND dlg, bool initialRedraw) {
    if (g_inLayout || g_items.empty()) return;
    g_inLayout = true;
    Reflow(dlg, initialRedraw);
    g_inLayout = false;
}

void SnapshotAndInit(HWND dlg) {
    if (g_snapped) return;
    g_items.clear();
    g_orig.clear();
    g_statusHwnd = nullptr;
    EnumChildWindows(dlg, SnapshotProc, 0);
    g_snapped = true;

    bool hasGroup = false;
    for (const Item& it : g_items) {
        if (it.group) hasGroup = true;
        if (it.sample && !g_sampleHwnd) {
            g_sampleHwnd = it.hwnd;
            g_origSampleProc = (WNDPROC)SetWindowLongPtrW(
                g_sampleHwnd, GWLP_WNDPROC, (LONG_PTR)SampleProc);
        }
    }

    const int dpi = GetDpiFor(dlg);
    SMF_INFO("font dialog %p: snapshot of %d child controls (dpi=%d sample=%p)",
             (void*)dlg, (int)g_items.size(), dpi, (void*)g_sampleHwnd);

    if (dpi >= 108) {
        if (!hasGroup) {
            LONG style = GetWindowLongW(dlg, GWL_STYLE);
            if ((style & WS_CLIPCHILDREN) == 0) {
                SetWindowLongW(dlg, GWL_STYLE, style | WS_CLIPCHILDREN);
            }
        }
        if (g_sampleHwnd) {
            HFONT cur = CtrlFont(g_sampleHwnd);
            if (cur && cur != g_sampleScaledFont) {
                SendMessageW(g_sampleHwnd, WM_SETFONT, (WPARAM)cur, TRUE);
            }
        }
        UpdateMinTrackAndInitialSize(dlg, /*adjustInitialSize=*/true);
        if (g_statusHwnd && IsWindow(g_statusHwnd)) {
            RECT cr = {};
            GetClientRect(dlg, &cr);
            SendMessageW(g_statusHwnd, WM_SIZE, SIZE_RESTORED,
                         MAKELPARAM(cr.right, cr.bottom));
        }
        Layout(dlg, /*initialRedraw=*/true);
    }
}

LRESULT CALLBACK DlgProc(HWND hwnd, UINT msg, WPARAM wParam, LPARAM lParam) {
    if (hwnd == g_dlg) {
        if (msg == kMsgSnapshot) {
            SnapshotAndInit(hwnd);
            return 0;
        }
        if (msg == WM_SHOWWINDOW && wParam == TRUE && !g_snapped) {
            // Runs synchronously inside ShowWindow(SW_SHOW) right after the
            // engine creates all controls and restores window.ini's rect, so
            // the window appears already sized and laid out on the first frame.
            SnapshotAndInit(hwnd);
        }
        if (msg == WM_GETMINMAXINFO && g_snapped && g_active &&
            g_minWinW > 0 && g_minWinH > 0) {
            LRESULT r = g_origDlgProc
                ? CallWindowProcW(g_origDlgProc, hwnd, msg, wParam, lParam)
                : DefWindowProcW(hwnd, msg, wParam, lParam);
            MINMAXINFO* mmi = (MINMAXINFO*)lParam;
            if (mmi) {
                if (mmi->ptMinTrackSize.x < g_minWinW) mmi->ptMinTrackSize.x = g_minWinW;
                if (mmi->ptMinTrackSize.y < g_minWinH) mmi->ptMinTrackSize.y = g_minWinH;
            }
            return r;
        }
        if (msg == WM_SIZE && g_snapped && g_active) {
            if (!g_inLayout && wParam != SIZE_MINIMIZED) {
                if (g_statusHwnd && IsWindow(g_statusHwnd)) {
                    SendMessageW(g_statusHwnd, WM_SIZE, wParam, lParam);
                }
                Layout(hwnd, /*initialRedraw=*/false);
            }
            // Do not pass WM_SIZE to g_origDlgProc: the engine's C_window_base
            // on_size would move every control back to 96-DPI positions and
            // invalidate them, causing severe flicker during live resize.
            return 0;
        }
        if (msg == WM_DPICHANGED && g_snapped) {
            int newDpi = HIWORD(wParam);
            if (newDpi < 96 || newDpi > 960) newDpi = GetDpiFor(hwnd);
            ApplyScaledSampleFontForDpi(newDpi);
            UpdateMinTrackAndInitialSize(hwnd, /*adjustInitialSize=*/false);
            if (const RECT* suggested = (const RECT*)lParam) {
                int w = std::max((int)(suggested->right - suggested->left), g_minWinW);
                int h = std::max((int)(suggested->bottom - suggested->top), g_minWinH);
                g_inLayout = true;
                SetWindowPos(hwnd, nullptr, suggested->left, suggested->top, w, h,
                             SWP_NOZORDER | SWP_NOACTIVATE);
                g_inLayout = false;
            }
            if (g_statusHwnd && IsWindow(g_statusHwnd)) {
                RECT cr = {};
                GetClientRect(hwnd, &cr);
                SendMessageW(g_statusHwnd, WM_SIZE, SIZE_RESTORED,
                             MAKELPARAM(cr.right, cr.bottom));
            }
            Layout(hwnd, /*initialRedraw=*/true);
            return 0;
        }
    }

    WNDPROC orig = g_origDlgProc;
    LRESULT result = orig
        ? CallWindowProcW(orig, hwnd, msg, wParam, lParam)
        : DefWindowProcW(hwnd, msg, wParam, lParam);

    if (hwnd == g_dlg && msg == WM_NCDESTROY) {
        ResetDialogState();
    }
    return result;
}

struct FontEnumKey {
    std::wstring faceLower;
    BYTE         charset = 0;
    bool         isTT = false;

    bool operator<(const FontEnumKey& o) const {
        if (charset != o.charset) return charset < o.charset;
        if (isTT != o.isTT) return isTT < o.isTT;
        return faceLower < o.faceLower;
    }
};

struct FontEnumDedupCtx {
    FONTENUMPROCW         origProc = nullptr;
    LPARAM                origParam = 0;
    std::set<FontEnumKey> seen;
    int                   dropped = 0;
};

int CALLBACK Smf_FontEnumDedupProc(const LOGFONTW* lf, const TEXTMETRICW* tm,
                                   DWORD fontType, LPARAM lParam) {
    FontEnumDedupCtx* ctx = reinterpret_cast<FontEnumDedupCtx*>(lParam);
    if (!ctx || !ctx->origProc) return 0;
    if (lf) {
        FontEnumKey key;
        key.charset = lf->lfCharSet;
        key.isTT = (fontType & TRUETYPE_FONTTYPE) != 0;
        key.faceLower.reserve(LF_FACESIZE);
        for (int i = 0; i < LF_FACESIZE && lf->lfFaceName[i]; ++i) {
            key.faceLower.push_back((wchar_t)towlower(lf->lfFaceName[i]));
        }
        if (!ctx->seen.insert(std::move(key)).second) {
            ++ctx->dropped;
            return 1;  // skip duplicate (face, charset), continue enumeration
        }
    }
    return ctx->origProc(lf, tm, fontType, ctx->origParam);
}

int WINAPI Smf_EnumFontFamiliesExW(HDC hdc, LPLOGFONTW lpLogfont,
                                   FONTENUMPROCW lpProc, LPARAM lParam,
                                   DWORD dwFlags) {
    if (!g_origEnumFontFamiliesExW) {
        HMODULE gdi = GetModuleHandleW(L"gdi32.dll");
        if (!gdi) gdi = LoadLibraryW(L"gdi32.dll");
        if (gdi) g_origEnumFontFamiliesExW =
            (EnumFontFamiliesExWFn)GetProcAddress(gdi, "EnumFontFamiliesExW");
    }
    if (!g_origEnumFontFamiliesExW) return 0;

    // Only deduplicate full family-list enumerations (empty lfFaceName).
    if (!lpProc || (lpLogfont && lpLogfont->lfFaceName[0] != L'\0')) {
        return g_origEnumFontFamiliesExW(hdc, lpLogfont, lpProc, lParam, dwFlags);
    }

    FontEnumDedupCtx ctx;
    ctx.origProc = lpProc;
    ctx.origParam = lParam;
    int ret = g_origEnumFontFamiliesExW(hdc, lpLogfont, Smf_FontEnumDedupProc,
                                        reinterpret_cast<LPARAM>(&ctx), dwFlags);
    if (ctx.dropped > 0) {
        SMF_INFO("EnumFontFamiliesExW: deduplicated %d duplicate font entries", ctx.dropped);
    }
    return ret;
}

HWND WINAPI Smf_CreateWindowExW(DWORD exStyle, LPCWSTR className, LPCWSTR windowName,
                                DWORD style, int x, int y, int w, int h,
                                HWND parent, HMENU menu, HINSTANCE inst, LPVOID param) {
    if (!g_origCreateWindowExW) {
        HMODULE user32 = GetModuleHandleW(L"user32.dll");
        if (!user32) user32 = LoadLibraryW(L"user32.dll");
        if (user32) g_origCreateWindowExW =
            (CreateWindowExWFn)GetProcAddress(user32, "CreateWindowExW");
    }
    HWND result = g_origCreateWindowExW
        ? g_origCreateWindowExW(exStyle, className, windowName, style, x, y, w, h,
                                parent, menu, inst, param)
        : nullptr;

    if (result && parent && parent != g_dlg && !g_dlg && IsFontDialog(parent)) {
        g_dlg = parent;
        g_origDlgProc = (WNDPROC)SetWindowLongPtrW(parent, GWLP_WNDPROC,
                                                   (LONG_PTR)DlgProc);
        SMF_INFO("font dialog %p detected, subclassed", (void*)parent);
        PostMessageW(parent, kMsgSnapshot, 0, 0);
    }
    return result;
}

}  // namespace

void SmfFontDialogInit() {
    if (SmfPatchHostIat("user32.dll", "CreateWindowExW", (void*)&Smf_CreateWindowExW)) {
        SMF_INFO("CreateWindowExW hook installed (font dialog layout repair)");
    } else {
        SMF_WARN("CreateWindowExW hook: user32!CreateWindowExW IAT slot not found");
    }
    if (SmfPatchHostIat("gdi32.dll", "EnumFontFamiliesExW", (void*)&Smf_EnumFontFamiliesExW)) {
        SMF_INFO("EnumFontFamiliesExW hook installed (font list deduplication)");
    } else {
        SMF_WARN("EnumFontFamiliesExW hook: gdi32!EnumFontFamiliesExW IAT slot not found");
    }
}
