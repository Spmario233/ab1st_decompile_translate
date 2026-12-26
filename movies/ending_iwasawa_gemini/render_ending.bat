@echo off
rem ===========================================================================
rem  render_ending.bat  --  One-click single-pass renderer -> cn_ef_sr_iw00.mp4
rem
rem  Directly renders sky + staffroll + Maeda Jun particle dissolve +
rem  1500ms pixel-dissolve lyrics + Hajimari.ogg BGM -> HQ H.264 4:4:4 MP4
rem  in ONE SINGLE FLOAT32 PASS (no giant intermediate MKV!).
rem
rem  How to use:
rem    Option A: Place staffroll-translated-*x.png in this folder and double-click.
rem    Option B: Drag & drop ANY staffroll PNG (2x / 4x / 6x / 8x) onto this .bat.
rem ===========================================================================
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "PY=C:\Users\spmar\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
set "SCRIPT=%~dp0_work\03_render.py"
set "OUT=%~dp0cn_ef_sr_iw00.mp4"
set "BGM=%~dp0Hajimari.ogg"
set "LYRICS=%~dp0_work\cn_ef_sr_iw00_orig.ass"

rem ------------------------- QUALITY & TIMING CONFIG -------------------------
set "FPS=60"
set "CRF=13"
set "PRESET=slow"
set "PIX_FMT=yuv444p"
set "GOP=0"
set "AUDIO_BITRATE=256k"

rem Lyrics timing parameters (milliseconds, edit as needed):
rem   LYRICS_FADE_IN_MODE : Fade-in mode: particle (default) / ease-out / linear / ltr
rem   LYRICS_FADE_IN_MS   : Particle gather / fade-in duration (default 1200)
rem   LYRICS_LEAD_IN_MS   : Max forward lead-in extension before lyric start (default 750)
rem   LYRICS_EXTEND_MS    : Max backward end-time extension after lyric end (default 1200)
rem   LYRICS_DISSOLVE_MS  : Pixel-dissolve fade-out duration (default 1500)
set "LYRICS_FADE_IN_MODE=particle"
set "LYRICS_FADE_IN_MS=1200"
set "LYRICS_LEAD_IN_MS=750"
set "LYRICS_EXTEND_MS=1200"
set "LYRICS_DISSOLVE_MS=1500"
rem ---------------------------------------------------------------------------

rem Determine staffroll PNG: dragged argument > local staffroll*.png > ..\ending_iwasawa\
set "IMG="
if not "%~1"=="" (
    if exist "%~1" set "IMG=%~f1"
)
if not defined IMG (
    for %%F in ("%~dp0staffroll-translated-6x.png" "%~dp0staffroll-translated-4x.png" "%~dp0staffroll-translated-8x.png" "%~dp0staffroll-translated-2x.png") do (
        if not defined IMG if exist "%%~F" set "IMG=%%~fF"
    )
)
if not defined IMG (
    for /f "delims=" %%F in ('dir /b /o-d "%~dp0staffroll*.png" 2^>nul') do (
        if not defined IMG set "IMG=%~dp0%%F"
    )
)
if not defined IMG (
    if exist "%~dp0..\ending_iwasawa\staffroll-translated-4x.png" (
        set "IMG=%~dp0..\ending_iwasawa\staffroll-translated-4x.png"
    )
)

if not exist "%PY%" (
    echo [ERROR] Python not found: %PY%
    pause
    exit /b 1
)
if not defined IMG (
    echo [ERROR] staffroll-translated-*x.png not found in:
    echo         %~dp0
    echo         Please export PNG from staffroll_editor.html or drag-and-drop it onto this .bat file.
    pause
    exit /b 1
)

set "BGM_ARG="
if exist "%BGM%" set "BGM_ARG=--bgm "%BGM%""

set "LYRICS_ARG="
if exist "%LYRICS%" set "LYRICS_ARG=--lyrics-ass "%LYRICS%" --lyrics-fade-in-mode %LYRICS_FADE_IN_MODE% --lyrics-fade-in-ms %LYRICS_FADE_IN_MS% --lyrics-lead-in-ms %LYRICS_LEAD_IN_MS% --lyrics-extend-ms %LYRICS_EXTEND_MS% --lyrics-dissolve-ms %LYRICS_DISSOLVE_MS%"

echo.
echo ===========================================================================
echo  ending_iwasawa_gemini -- Single-Pass Direct HQ MP4 + BGM Render (60 fps)
echo ===========================================================================
echo  Staffroll : %IMG%
echo  BGM Audio : %BGM%
echo  Lyrics    : %LYRICS%
echo              mode=%LYRICS_FADE_IN_MODE%, fade-in=%LYRICS_FADE_IN_MS% ms (lead=%LYRICS_LEAD_IN_MS% ms), dissolve=%LYRICS_DISSOLVE_MS% ms (ext=%LYRICS_EXTEND_MS% ms)
echo  Output    : %OUT%  (libx264 %PIX_FMT%, CRF=%CRF%, preset=%PRESET%, %FPS% fps)
echo.

"%PY%" "%SCRIPT%" --image "%IMG%" --out "%OUT%" --codec h264 --fps %FPS% --crf %CRF% --preset %PRESET% --pix-fmt %PIX_FMT% --gop %GOP% --audio-bitrate %AUDIO_BITRATE% %BGM_ARG% %LYRICS_ARG% --travel original --start 733 --end 7454 --end-row 360 --tail-1x 360 --maeda-dissolve --maeda-y-band 1270,1410 --maeda-trigger-y 140
if errorlevel 1 (
    echo.
    echo [FAILED] Rendering failed -- see the error message above.
    pause
    exit /b 1
)

echo.
echo "[DONE] Direct HQ MP4 with BGM & dissolve effects ready:" %OUT%
echo.
pause
endlocal
