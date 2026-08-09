@echo off
chcp 65001 >nul
title Local JMreader WebUI
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0JMComic-WebUI\start-windows.ps1"
if errorlevel 1 (
  echo.
  echo Startup failed. Review the message above.
  pause
)
