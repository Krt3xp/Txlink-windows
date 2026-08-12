@echo off
setlocal
powershell.exe -NoExit -ExecutionPolicy Bypass -File "%~dp0scripts\monitor.ps1"
