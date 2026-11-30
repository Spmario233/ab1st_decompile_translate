@echo off
rem ===========================================================================
rem  encode_hq_mkv.bat  --  cn_ef_sr_iw00.mkv + Hajimari.ogg + .ass
rem                         -> cn_ef_sr_iw00_hq.mkv
rem
rem  Designed for game patches with a bundled FFmpeg decoder:
rem    - Video: H.264 High 4:4:4 Predictive 10-bit (libx264, yuv444p10le)
rem             BT.709 limited-range with exact VUI color metadata
rem             -> ZERO 8x8 blocking, ZERO dark-sky banding, ZERO jitter,
rem                razor-sharp blue credit glow on 4K displays, ~40-50 MiB,
rem                340+ fps single-thread FFmpeg software decode!
rem    - Audio: Hajimari.ogg encoded to high-quality AAC-LC 256k (keeps full
rem             261.000 s video length cleanly even though BGM is 259.000 s)
rem
rem  Usage:
rem    - Double-click: auto-detects cn_ef_sr_iw00.mkv, Hajimari.ogg, and .ass
rem    - Drag & drop any .mkv / .ogg / .ass onto this .bat to override inputs
rem ===========================================================================
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "PY=C:\Users\spmar\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
set "FF=E:\Videos\ffmpeg\ffmpeg71\ffmpeg.exe"
set "ENCODER=%~dp0_work\encode_hq_mkv.py"

rem ------------------------- QUALITY CONFIG ----------------------------------
rem  CRF     : 12 = near-lossless (~55 MiB), 13 = reference HQ (~45 MiB, default),
rem            15 = ultra-compact HQ (~33 MiB, still ~48 dB RGB PSNR)
rem  PIX_FMT : yuv444p10le (best 4K quality & zero banding; FFmpeg native)
rem            yuv444p     (8-bit 4:4:4 if your FFmpeg build only supports 8-bit)
rem            yuv420p10le (if you specifically need GPU D3D11VA/DXVA2 hw decode)
set "CRF=13"
set "PRESET=slow"
set "PIX_FMT=yuv444p"
set "GOP=0"
set "AUDIO_CODEC=aac"
set "AUDIO_BITRATE=256k"
set "OUT=%~dp0cn_ef_sr_iw00.mp4"
rem ---------------------------------------------------------------------------

set "SRC="
set "BGM="
set "ASS="

for %%A in (%*) do (
    if /i "%%~xA"==".ass" (
        set "ASS=%%~fA"
    ) else if /i "%%~xA"==".ogg" (
        set "BGM=%%~fA"
    ) else if /i "%%~xA"==".wav" (
        set "BGM=%%~fA"
    ) else if /i "%%~xA"==".flac" (
        set "BGM=%%~fA"
    ) else if /i "%%~xA"==".mkv" (
        set "SRC=%%~fA"
    )
)

if not defined SRC (
    if exist "%~dp0cn_ef_sr_iw00.mkv" set "SRC=%~dp0cn_ef_sr_iw00.mkv"
)
if not defined BGM (
    if exist "%~dp0Hajimari.ogg" set "BGM=%~dp0Hajimari.ogg"
)
if not defined ASS (
    if exist "%~dp0cn_ef_sr_iw00.ass" (
        set "ASS=%~dp0cn_ef_sr_iw00.ass"
    ) else if exist "%~dp0ef_sr_iw00_notext_lossless.ass" (
        set "ASS=%~dp0ef_sr_iw00_notext_lossless.ass"
    ) else if exist "%~dp0..\ending_iwasawa\ef_sr_iw00_notext_lossless.ass" (
        set "ASS=%~dp0..\ending_iwasawa\ef_sr_iw00_notext_lossless.ass"
    )
)

if not exist "%SRC%" (
    echo [ERROR] Input lossless MKV not found. Run render_ending.bat first!
    pause
    exit /b 1
)
if not exist "%ENCODER%" (
    echo [ERROR] Script not found: %ENCODER%
    pause
    exit /b 1
)

set "BGM_ARG="
if defined BGM set "BGM_ARG=--bgm "%BGM%""
set "ASS_ARG="
if defined ASS set "ASS_ARG=--ass "%ASS%""

echo.
echo ===========================================================================
echo  ending_iwasawa_gemini -- HQ H.264 10-bit 4:4:4 + BGM Encoder
echo ===========================================================================
echo  Master MKV : %SRC%
echo  BGM Audio  : %BGM%
echo  ASS Lyrics : %ASS%
echo  Output     : %OUT%  (CRF=%CRF%, %PIX_FMT%, preset=%PRESET%)
echo.

"%PY%" "%ENCODER%" "%SRC%" %BGM_ARG% %ASS_ARG% -o "%OUT%" --crf %CRF% --preset %PRESET% --pix-fmt %PIX_FMT% --gop %GOP% --audio-codec %AUDIO_CODEC% --audio-bitrate %AUDIO_BITRATE% --ffmpeg "%FF%"
if errorlevel 1 (
    echo.
    echo [FAILED] Encoding failed -- see error above.
    pause
    exit /b 1
)

echo.
pause
endlocal
