@echo off
rem Atalho para abrir o painel e manter a janela disponível até o operador sair.
setlocal
powershell.exe -NoExit -ExecutionPolicy Bypass -File "%~dp0scripts\monitor.ps1"
