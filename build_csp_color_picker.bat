@echo off
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_csp_color_picker.ps1"
exit /b %errorlevel%
