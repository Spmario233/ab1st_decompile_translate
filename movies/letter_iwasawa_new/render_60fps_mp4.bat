@echo off
rem ===========================================================================
rem  render_60fps_mp4.bat  --  Native 60 fps H.264 + AAC MP4 for letter_iwasawa_new
rem
rem  Features:
rem    - Uses the newly rebuilt 8px-deblocked full-height float32 sky master
rem      (_gemini\sky_master_yuv.npy) + DeepSeek's verified 4 filtered plates
rem    - True native 60 fps interpolation (7556 frames, exact 125.933 s):
rem      smooth sky pan, smooth 60 Hz illustration zoom/pan/rotate/dissolve,
rem      and smooth 60 Hz 5px floating ASS subtitles!
rem    - Encodes H.264 High 4:4:4 (yuv444p, CRF=13, BT.709 limited) + AAC 256k
rem      padded/trimmed to match exact video duration (125.933 s)
rem
rem  Usage:
rem    - Double-click to render cn_ef_iw_letter00.mp4
rem    - Drag & drop an .ass or .ogg/.wav audio file onto this .bat to override
rem ===========================================================================
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "PY=C:\Python314\python.exe"
set "FF=E:\Videos\ffmpeg\ffmpeg71\ffmpeg.exe"
set "SCRIPT=%~dp0_gemini\02_render_60fps_mp4.py"

rem ------------------------- CONFIG ------------------------------------------
set "FPS=60"
set "CRF=13"
set "PRESET=slow"
set "PIX_FMT=yuv444p"
set "AUDIO_BITRATE=256k"
set "ASS=%~dp0ef_iw_letter00_notext_lossless.ass"
set "OUT=%~dp0cn_ef_iw_letter00.mp4"
rem Default audio: auto-detect se_letter.ogg (local first, else ..\letter_iwasawa\se_letter.ogg)
set "BGM1="
if exist "%~dp0se_letter.ogg" (
    set "BGM1=%~dp0se_letter.ogg"
) else if exist "%~dp0..\letter_iwasawa\se_letter.ogg" (
    set "BGM1=%~dp0..\letter_iwasawa\se_letter.ogg"
)
set "BGM2="
rem ---------------------------------------------------------------------------

set "USER_AUDIO="
for %%A in (%*) do (
    if /i "%%~xA"==".ass" (
        set "ASS=%%~fA"
    ) else if /i "%%~xA"==".ogg" (
        if not defined USER_AUDIO (set "BGM1=%%~fA"& set "BGM2="& set "USER_AUDIO=1") else set "BGM2=%%~fA"
    ) else if /i "%%~xA"==".wav" (
        if not defined USER_AUDIO (set "BGM1=%%~fA"& set "BGM2="& set "USER_AUDIO=1") else set "BGM2=%%~fA"
    ) else if /i "%%~xA"==".flac" (
        if not defined USER_AUDIO (set "BGM1=%%~fA"& set "BGM2="& set "USER_AUDIO=1") else set "BGM2=%%~fA"
    )
)

set "BGM_ARGS="
if defined BGM1 set "BGM_ARGS=!BGM_ARGS! --bgm "!BGM1!""
if defined BGM2 set "BGM_ARGS=!BGM_ARGS! --bgm "!BGM2!""

echo.
echo ===========================================================================
echo  letter_iwasawa_new -- Native 60 fps H.264/AAC MP4 Renderer
echo ===========================================================================
echo  ASS    : %ASS%
echo  Audio  : %BGM1% %BGM2%
echo  Output : %OUT%  (%FPS% fps, %PIX_FMT%, CRF=%CRF%)
echo.

"%PY%" "%SCRIPT%" --fps %FPS% --ass "%ASS%" %BGM_ARGS% --crf %CRF% --preset %PRESET% --pix-fmt %PIX_FMT% --audio-bitrate %AUDIO_BITRATE% -o "%OUT%" --ffmpeg "%FF%"
if errorlevel 1 (
    echo.
    echo [FAILED] Rendering failed -- see error above.
    pause
    exit /b 1
)

echo.
pause
endlocal
