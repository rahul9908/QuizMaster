@echo off
rem The Quizmaster on Windows: double-click this file, or run "start.cmd stop|reset|logs|test".
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
if errorlevel 1 pause
