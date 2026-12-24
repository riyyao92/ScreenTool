@echo off
setlocal
cd /d "%~dp0"

echo ==== Step 1: install dependencies ====
python -m pip install --upgrade pip
python -m pip install mss opencv-python numpy soundcard imageio-ffmpeg pyinstaller
if errorlevel 1 goto fail

echo ==== Step 2: check imports ====
python -c "import mss, cv2, numpy, soundcard, imageio_ffmpeg; print('imports OK')"
if errorlevel 1 goto fail

echo ==== Step 3: remove old build files ====
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist
if exist ScreenTool.spec del /q ScreenTool.spec

echo ==== Step 4: build exe ====
python -m PyInstaller -F -w --noconfirm --name ScreenTool --collect-all soundcard --collect-all imageio_ffmpeg --hidden-import _cffi_backend screen_tool_v2.py
if errorlevel 1 goto fail

echo.
echo Build finished. Output: dist\ScreenTool.exe
pause
exit /b 0

:fail
echo.
echo [ERROR] A step failed. Copy the messages above and send them to the developer.
echo If the error says "another process is using the file", close all Python
echo windows and any running ScreenTool.exe, then run build.bat again.
pause
exit /b 1
