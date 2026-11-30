// Video output into the window the game engine hands us via the MCI
// "window <alias> handle <hwnd>" command.
//
// Primary backend is an IDirect3D9Ex/IDirect3D9 present chain on that window
// (GPU scaled blit, no tearing); the fallback is a plain GDI StretchDIBits
// blit, which always works even when no D3D device can be created.
#pragma once
#include "common.h"

class SmfVideoOut {
public:
    SmfVideoOut();
    ~SmfVideoOut();

    // Creates the backend.  hwnd must be a valid window.  srcW/srcH is the video
    // size, outW/outH the destination size (<= 0 means "use the client area").
    bool create(HWND hwnd, int srcW, int srcH, int outW, int outH);
    void destroy();
    bool isReady() const { return m_hwnd != nullptr; }

    HWND window() const { return m_hwnd; }

    // dstW/dstH = the region inside the client area the engine wants the movie
    // drawn into (from "put <alias> destination at x y w h").
    void setDestination(int x, int y, int w, int h);

    // Presents a decoded frame.  pix is BGRA (or BGRX), top-down, tightly packed,
    // stride = srcW*4.  Returns false if the frame could not be presented.
    bool present(const void* pix, int stride);

    // Re-presents the most recently presented frame with the current fade overlay.
    // Used during fade-out after the video stream reaches its final frame.
    bool presentLastFrame();

    // Solid color overlay drawn on top of the video frame (alpha 0.0 = clear,
    // 1.0 = opaque RGB).  Thread-safe: may be updated from any thread.
    void  setFadeOverlay(float alpha, uint8_t r = 0, uint8_t g = 0, uint8_t b = 0);
    float fadeAlpha() const { return m_fadeAlpha.load(); }
    float lastPresentedFadeAlpha() const { return m_lastPresentedAlpha.load(); }

    // When true, WM_WINDOWPOSCHANGING strips SWP_HIDEWINDOW so SiglusEngine's
    // pre-close ShowWindow(SW_HIDE) cannot flash the window away before fade-out.
    void setDeferHide(bool defer) { m_deferHide.store(defer); }
    bool deferHide() const { return m_deferHide.load(); }

    // Places a short-lived solid-color child window over the parent client area
    // BEFORE tearing down the movie D3D9 device / movie window so the game's
    // stale pre-movie backbuffer cannot flash for 1 frame before bg_kuro renders.
    static void showPostFadeCover(HWND movieHwnd, uint8_t r, uint8_t g, uint8_t b, UINT holdMs = 180);
    static void dismissPostFadeCover();

    const char* backendName() const { return m_useD3D ? "D3D9" : "GDI"; }
    bool usingD3D() const { return m_useD3D; }

private:
    bool createD3D();
    bool createGDI();
    void drawLetterbox(RECT* dst);
    bool presentInternal(const void* pix, int stride);

    HWND    m_hwnd = nullptr;
    int     m_srcW = 0, m_srcH = 0;
    int     m_dstX = 0, m_dstY = 0, m_dstW = 0, m_dstH = 0;
    bool    m_useD3D = false;
    bool    m_hasFrame = false;

    std::atomic<float>    m_fadeAlpha{ 0.0f };
    std::atomic<float>    m_lastPresentedAlpha{ 0.0f };
    std::atomic<uint32_t> m_fadeRgb{ 0 };
    std::atomic<bool>     m_deferHide{ false };

    // --- D3D9 ---
    struct Impl;
    Impl*   m_impl = nullptr;

    // --- GDI ---
    HDC                  m_memDC = nullptr;
    HBITMAP              m_bmp = nullptr;
    void*                m_bits = nullptr;
    HGDIOBJ              m_oldBmp = nullptr;
    int                  m_bmpW = 0, m_bmpH = 0;
    std::vector<uint8_t> m_gdiLastFrame;
};
