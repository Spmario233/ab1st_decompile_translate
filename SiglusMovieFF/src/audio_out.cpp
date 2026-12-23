// Audio output.
//
// Backend is DirectSound (the same API SiglusEngine itself uses): a small
// circular secondary buffer is kept topped up by a feeder thread, and the
// buffer's play cursor provides the audio clock used for A/V synchronisation.
//
// waveOut was tried first and rejected: in this environment it routes through
// wdmaud, and driving waveOutWrite/waveOutUnprepareHeader from a feeder thread
// corrupted memory intermittently (the fault landed in the CRT's memcpy).
#include "audio_out.h"
#include <cmath>

#define DIRECTSOUND_VERSION 0x0800
#define INITGUID
#include <dsound.h>

#pragma comment(lib, "dsound.lib")
#pragma comment(lib, "ole32.lib")

namespace {

const DWORD kRingBytes  = 48000 * 4;       // 1.0 s of 48 kHz stereo PCM16
const DWORD kChunkBytes = 4800 * 4;        // 100 ms per refill

int64_t bytesToFrames(int64_t bytes, int blockAlign) {
    return blockAlign ? bytes / blockAlign : 0;
}

LONG linearToDsDb(float gain) {
    if (gain <= 0.0001f) return DSBVOLUME_MIN;
    if (gain >= 0.9999f) return DSBVOLUME_MAX;
    double db = 2000.0 * std::log10((double)gain);
    if (db < (double)DSBVOLUME_MIN) return DSBVOLUME_MIN;
    if (db > (double)DSBVOLUME_MAX) return DSBVOLUME_MAX;
    return (LONG)db;
}

} // namespace

SmfAudioOut::SmfAudioOut() {}

SmfAudioOut::~SmfAudioOut() { close(); }

bool SmfAudioOut::open(int sampleRate, int channels, int bytesPerSample) {
    if (m_ds) return true;
    if (channels != 2 || bytesPerSample != 2) {
        SMF_WARN("audio: only 16-bit stereo is supported (asked %d ch / %d bytes)",
                 channels, bytesPerSample);
    }

    m_rate = sampleRate;
    m_channels = channels;
    m_blockAlign = channels * bytesPerSample;

    HMODULE hds = LoadLibraryW(L"dsound.dll");
    if (!hds) { SMF_ERR("audio: dsound.dll not available (%lu)", GetLastError()); return false; }

    // NOTE: DirectSoundCreate8 takes exactly three parameters:
    //   HRESULT DirectSoundCreate8(LPCGUID pcGuidDevice, LPDIRECTSOUND8 *ppDS8, LPUNKNOWN pUnkOuter)
    // Declaring it with an extra parameter makes the __stdcall argument layout
    // wrong, so ppDS8 picks up garbage and the callee writes through it.
    typedef HRESULT(WINAPI* PFN_DS8)(LPCGUID, IDirectSound8**, LPUNKNOWN);
    PFN_DS8 pCreate8 = (PFN_DS8)GetProcAddress(hds, "DirectSoundCreate8");
    if (!pCreate8) pCreate8 = (PFN_DS8)GetProcAddress(hds, (LPCSTR)11);   // ordinal fallback

    HRESULT hr = S_OK;
    if (pCreate8) {
        hr = pCreate8(nullptr, &m_ds, nullptr);
    } else {
        typedef HRESULT(WINAPI* PFN_DS)(LPCGUID, IDirectSound**, LPUNKNOWN);
        PFN_DS pCreate = (PFN_DS)GetProcAddress(hds, "DirectSoundCreate");
        IDirectSound* ds1 = nullptr;
        if (pCreate) hr = pCreate(nullptr, &ds1, nullptr);
        if (SUCCEEDED(hr) && ds1) {
            hr = ds1->QueryInterface(IID_IDirectSound8, (void**)&m_ds);
            ds1->Release();
        }
    }
    if (FAILED(hr) || !m_ds) {
        SMF_ERR("audio: DirectSoundCreate8 failed hr=0x%08lX", (unsigned long)hr);
        m_ds = nullptr;
        return false;
    }

    // DirectSound requires SetCooperativeLevel() to succeed before Play() will
    // work; otherwise Play() fails with DSERR_PRIOLEVELNEEDED.  Try the
    // foreground window first, then fall back to GetDesktopWindow()+DSSCL_NORMAL
    // (which always succeeds, even when backgrounded or under a test harness).
    HWND coop = GetForegroundWindow();
    HRESULT hrCoop = E_FAIL;
    if (coop) {
        hrCoop = m_ds->SetCooperativeLevel(coop, DSSCL_PRIORITY);
    }
    if (FAILED(hrCoop)) {
        hrCoop = m_ds->SetCooperativeLevel(GetDesktopWindow(), DSSCL_NORMAL);
        if (FAILED(hrCoop))
            SMF_WARN("audio: SetCooperativeLevel failed hr=0x%08lX", (unsigned long)hrCoop);
    }

    WAVEFORMATEX wf = { 0 };
    wf.wFormatTag      = WAVE_FORMAT_PCM;
    wf.nChannels       = (WORD)m_channels;
    wf.nSamplesPerSec  = (DWORD)m_rate;
    wf.wBitsPerSample  = 16;
    wf.nBlockAlign     = (WORD)m_blockAlign;
    wf.nAvgBytesPerSec = wf.nSamplesPerSec * wf.nBlockAlign;

    m_bufBytes = kRingBytes - (kRingBytes % (DWORD)m_blockAlign);
    DSBUFFERDESC desc = { 0 };
    desc.dwSize        = sizeof(desc);
    desc.dwFlags       = DSBCAPS_GETCURRENTPOSITION2 | DSBCAPS_GLOBALFOCUS | DSBCAPS_CTRLVOLUME;
    desc.dwBufferBytes = m_bufBytes;
    desc.lpwfxFormat   = &wf;

    hr = m_ds->CreateSoundBuffer(&desc, &m_buf, nullptr);
    if (FAILED(hr) || !m_buf) {
        SMF_ERR("audio: CreateSoundBuffer failed hr=0x%08lX", (unsigned long)hr);
        m_buf = nullptr;
        m_ds->Release(); m_ds = nullptr;
        return false;
    }

    // Silence the ring so nothing stale is ever played.
    void* p1 = nullptr; void* p2 = nullptr;
    DWORD n1 = 0, n2 = 0;
    if (SUCCEEDED(m_buf->Lock(0, m_bufBytes, &p1, &n1, &p2, &n2, DSBLOCK_ENTIREBUFFER))) {
        if (p1 && n1) memset(p1, 0, n1);
        if (p2 && n2) memset(p2, 0, n2);
        m_buf->Unlock(p1, n1, p2, n2);
    }

    m_writePos = 0;
    m_lastPlayPos = 0;
    m_playing = false;
    m_lastDsVol = DSBVOLUME_MAX;
    m_fadeGain = 1.0f;
    m_writtenBytes = 0;
    m_playedBytes = 0;
    m_playedFrames = 0;
    {
        std::lock_guard<std::mutex> plk(m_posMtx);
        m_posFrames = 0;
        m_posQpc = 0;
    }
    m_paused = true;     // wait until SmfPlayer::play() unpauses and audio is primed
    m_clearReq = 0;

    // Apply initial volume before starting the feeder thread.
    applyDsVolume();

    // The secondary buffer is started from the feeder thread (below), which is
    // the only thread that ever calls into DirectSound from then on.  Calling
    // Play/Stop/Lock from several threads is what corrupts the device state.
    m_run = true;
    m_thread = std::thread(&SmfAudioOut::feederLoop, this);

    SMF_INFO("audio: DirectSound ok, %d Hz %d ch, ring %lu bytes",
             m_rate, m_channels, (unsigned long)m_bufBytes);
    return true;
}

void SmfAudioOut::close() {
    if (!m_ds && !m_thread.joinable()) return;
    m_run = false;
    m_cv.notify_all();
    if (m_thread.joinable()) m_thread.join();

    if (m_buf) { m_buf->Stop(); m_buf->Release(); m_buf = nullptr; }
    if (m_ds)  { m_ds->Release(); m_ds = nullptr; }
    {
        std::lock_guard<std::mutex> lk(m_mtx);
        m_queue.clear();
    }
    SMF_INFO("audio: closed");
}

void SmfAudioOut::clear() {
    if (!m_buf) return;
    {
        std::lock_guard<std::mutex> lk(m_mtx);
        m_queue.clear();
    }
    // Hand the work to the feeder thread; DirectSound is only ever touched there.
    m_clearReq = 1;
    m_cv.notify_all();
}

bool SmfAudioOut::push(const void* data, size_t bytes) {
    if (!m_buf || !data || !bytes) return false;

    std::lock_guard<std::mutex> lk(m_mtx);
    if (m_queue.size() > (size_t)m_rate * m_blockAlign) return false;   // 1 s backlog

    const char* p = (const char*)data;
    m_queue.insert(m_queue.end(), p, p + bytes);
    m_cv.notify_all();
    return true;
}

void SmfAudioOut::applyDsVolume() {
    if (!m_buf) return;
    float gain = m_volume.load() * m_fadeGain.load();
    LONG dsVol = linearToDsDb(gain);
    if (dsVol != m_lastDsVol) {
        if (SUCCEEDED(m_buf->SetVolume(dsVol))) {
            m_lastDsVol = dsVol;
        }
    }
}

size_t SmfAudioOut::bufferedBytes() const {
    std::lock_guard<std::mutex> lk(m_mtx);
    return m_queue.size();
}

bool SmfAudioOut::isDrained() const {
    if (!m_buf) return true;
    std::lock_guard<std::mutex> lk(m_mtx);
    if (!m_queue.empty()) return false;
    return m_playedBytes.load() >= m_writtenBytes.load();
}

bool SmfAudioOut::pump() {
    if (!m_buf) return false;

    // Keep hardware buffer attenuation tightly synced with MCI volume and fade.
    applyDsVolume();

    const bool paused = m_paused.load();
    if (paused) {
        if (m_playing) {
            m_buf->Stop();
            m_playing = false;
        }
        return true;
    }

    // 1. Advance the monotonic audio play clock by observing DirectSound's play
    //    cursor delta since the previous tick.  Because feederLoop() runs every
    //    ~5 ms while the ring is 1000 ms long, a single wrap-around is exact.
    if (m_playing) {
        DWORD play = 0, write = 0;
        if (SUCCEEDED(m_buf->GetCurrentPosition(&play, &write))) {
            LARGE_INTEGER qpcNow;
            QueryPerformanceCounter(&qpcNow);
            DWORD adv = (play + m_bufBytes - m_lastPlayPos) % m_bufBytes;
            m_lastPlayPos = play;
            int64_t played = m_playedBytes.load() + (int64_t)adv;
            int64_t written = m_writtenBytes.load();
            if (played > written) {
                // Underrun: play cursor caught up to writePos; snap writePos
                // ahead of the safe write cursor and avoid repeating stale PCM.
                played = written;
                m_writePos = write - (write % (DWORD)m_blockAlign);
            }
            m_playedBytes.store(played);
            int64_t frames = bytesToFrames(played, m_blockAlign);
            m_playedFrames.store(frames);
            if (adv > 0) {
                std::lock_guard<std::mutex> plk(m_posMtx);
                m_posFrames = frames;
                m_posQpc = qpcNow.QuadPart;
            }
        }
    }

    // 2. Compute actual free space in the ring from (written - played).
    int64_t inRing = m_writtenBytes.load() - m_playedBytes.load();
    if (inRing < 0) inRing = 0;

    // Keep a small safety guard so m_writePos never overtakes the play cursor.
    const DWORD guard = (DWORD)m_blockAlign * 128;
    DWORD freeBytes = 0;
    if ((int64_t)m_bufBytes > inRing + (int64_t)guard) {
        freeBytes = (DWORD)((int64_t)m_bufBytes - inRing - (int64_t)guard);
    }

    // 3. Pull queued PCM and write it at m_writePos.
    if (freeBytes >= (DWORD)m_blockAlign) {
        DWORD want = freeBytes;
        if (want > kChunkBytes * 2) want = kChunkBytes * 2;
        want -= want % (DWORD)m_blockAlign;

        std::vector<char> chunk;
        {
            std::lock_guard<std::mutex> lk(m_mtx);
            if (!m_queue.empty()) {
                size_t take = (want < m_queue.size()) ? want : m_queue.size();
                take -= take % (size_t)m_blockAlign;
                if (take > 0) {
                    chunk.assign(m_queue.begin(), m_queue.begin() + take);
                    m_queue.erase(m_queue.begin(), m_queue.begin() + take);
                }
            }
        }

        if (!chunk.empty()) {
            DWORD pos = m_writePos;
            size_t remaining = chunk.size();
            size_t offset = 0;
            while (remaining) {
                DWORD part = (DWORD)remaining;
                if (pos + part > m_bufBytes) part = m_bufBytes - pos;

                void* p1 = nullptr; void* p2 = nullptr;
                DWORD n1 = 0, n2 = 0;
                if (FAILED(m_buf->Lock(pos, part, &p1, &n1, &p2, &n2, 0))) {
                    SMF_WARN("audio: buffer lock failed at %lu+%lu",
                             (unsigned long)pos, (unsigned long)part);
                    break;
                }
                if (p1 && n1) SMF_MEMCPY(p1, chunk.data() + offset, n1, SMF_CPY_AUDIO_FEEDER);
                if (p2 && n2) SMF_MEMCPY(p2, chunk.data() + offset + n1, n2, SMF_CPY_AUDIO_FEEDER);
                m_buf->Unlock(p1, n1, p2, n2);

                offset += part;
                remaining -= part;
                pos = (pos + part) % m_bufBytes;
            }

            m_writePos = pos;
            m_writtenBytes.fetch_add((int64_t)chunk.size());
            inRing += (int64_t)chunk.size();
        }
    }

    // 4. Start playback once audio is primed, or stop on complete drain so
    //    DirectSound never loops stale samples from the ring buffer.
    if (!m_playing && inRing > 0) {
        if (SUCCEEDED(m_buf->Play(0, 0, DSBPLAY_LOOPING))) {
            m_playing = true;
        } else {
            SMF_WARN("audio: Play failed");
        }
    } else if (m_playing && inRing == 0) {
        m_buf->Stop();
        m_playing = false;
    }
    return true;
}

void SmfAudioOut::feederLoop() {
    SetThreadDescription(GetCurrentThread(), L"SmfAudioFeeder");

    while (m_run) {
        if (m_clearReq.exchange(0)) {
            if (m_buf) {
                m_buf->Stop();
                m_playing = false;
                m_buf->SetCurrentPosition(0);
                void* p1 = nullptr; void* p2 = nullptr;
                DWORD n1 = 0, n2 = 0;
                if (SUCCEEDED(m_buf->Lock(0, m_bufBytes, &p1, &n1, &p2, &n2,
                                          DSBLOCK_ENTIREBUFFER))) {
                    if (p1 && n1) memset(p1, 0, n1);
                    if (p2 && n2) memset(p2, 0, n2);
                    m_buf->Unlock(p1, n1, p2, n2);
                }
                m_writePos = 0;
                m_lastPlayPos = 0;
                m_writtenBytes = 0;
                m_playedBytes = 0;
                m_playedFrames = 0;
                {
                    std::lock_guard<std::mutex> plk(m_posMtx);
                    m_posFrames = 0;
                    m_posQpc = 0;
                }
            }
        }
        pump();
        std::unique_lock<std::mutex> lk(m_mtx);
        m_cv.wait_for(lk, std::chrono::milliseconds(5));
    }

    if (m_buf && m_playing) {
        m_buf->Stop();
        m_playing = false;
    }
}

int64_t SmfAudioOut::playedFrames() const {
    return m_playedFrames.load();
}

int64_t SmfAudioOut::playedFramesWithQpc(int64_t* qpcOut) const {
    std::lock_guard<std::mutex> plk(m_posMtx);
    if (qpcOut) *qpcOut = m_posQpc;
    return m_posFrames;
}

void SmfAudioOut::setVolume(float v) {
    if (v < 0.f) v = 0.f;
    if (v > 1.f) v = 1.f;
    m_volume = v;
    m_cv.notify_all();
}

void SmfAudioOut::setFadeGain(float g) {
    if (g < 0.f) g = 0.f;
    if (g > 1.f) g = 1.f;
    m_fadeGain = g;
    m_cv.notify_all();
}

void SmfAudioOut::setPaused(bool paused) {
    m_paused = paused;
    m_cv.notify_all();
}
