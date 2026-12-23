@echo off
rem ===========================================================================
rem  render_ending.bat  --  One-click single-pass renderer -> cn_ef_sr_iw00.mkv
rem
rem  How to update staffroll-translated-4x.png and re-render:
rem    Option A: Update staffroll-translated-4x.png (either in this folder OR
rem              in ..\ending_iwasawa\) and double-click this .bat file.
rem    Option B: Drag & drop ANY staffroll PNG (2x / 4x / 8x / 10x) onto this
rem              .bat file.
rem
rem  Features:
rem    - Single-pass float32 rendering directly from the reconstructed sky master
rem      (zero intermediate 8-bit loss!)
rem    - Smooth constant-velocity camera pan (no 16-frame jitter)
rem    - Premultiplied-alpha sub-pixel resampling (clean text & blue outline edges)
rem    - Auto-recalculates scroll speed if the staffroll PNG height or scale changes
rem    - Outputs FFV1 lossless MKV (1280x720, yuv444p, 30 fps, 7830 frames)
rem ===========================================================================
setlocal EnableDelayedExpansion
cd /d "%~dp0"

set "PY=C:\Users\spmar\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
set "SCRIPT=%~dp0_work\03_render.py"
set "OUT=%~dp0cn_ef_sr_iw00.mkv"
set "FPS=60"

rem Determine staffroll PNG: dragged argument > local folder > ..\ending_iwasawa\
set "IMG="
if not "%~1"=="" (
    if exist "%~1" set "IMG=%~f1"
)
if not defined IMG (
    if exist "%~dp0staffroll-translated-6x.png" (
        set "IMG=%~dp0staffroll-translated-6x.png"
    ) else if exist "%~dp0staffroll-translated-4x.png" (
        set "IMG=%~dp0staffroll-translated-4x.png"
    ) else if exist "%~dp0..\ending_iwasawa\staffroll-translated-4x.png" (
        set "IMG=%~dp0..\ending_iwasawa\staffroll-translated-4x.png"
    )
)

if not exist "%PY%" (
    echo [ERROR] Python not found: %PY%
    pause
    exit /b 1
)
if not defined IMG (
    echo [ERROR] staffroll-translated-4x.png not found in:
    echo         %~dp0
    echo         or ..\ending_iwasawa\
    echo         Please place the PNG here or drag-and-drop it onto this .bat file.
    pause
    exit /b 1
)

echo.
echo ===========================================================================
echo  ending_iwasawa_gemini -- Single-Pass Lossless Render
echo ===========================================================================
echo  Staffroll : %IMG%
echo  Output    : %OUT%
echo.

"%PY%" "%SCRIPT%" --image "%IMG%" --out "%OUT%" --fps %FPS% --travel original --start 733 --end 7454 --end-row 360 --tail-1x 360 --maeda-dissolve --maeda-y-band 1270,1410 --maeda-trigger-y 140
if errorlevel 1 (
    echo.
    echo [FAILED] Rendering failed -- see the error message above.
    pause
    exit /b 1
)

echo.
echo [DONE] Next step: run encode_ogv.bat to burn ASS lyrics and encode Siglus OGV.
echo.
pause
endlocal
