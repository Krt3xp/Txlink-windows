@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\Activate.ps1" (
    echo ERRO: Ambiente virtual .venv nao encontrado.
    pause
    exit /b 1
)

powershell.exe -NoExit -ExecutionPolicy Bypass -Command "& '.\.venv\Scripts\Activate.ps1'"