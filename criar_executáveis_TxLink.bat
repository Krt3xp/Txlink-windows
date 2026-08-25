@echo off
setlocal EnableExtensions

rem Sempre trabalha a partir da pasta onde este arquivo esta salvo.
set "PROJECT_ROOT=%~dp0"
set "DIST_DIR=%PROJECT_ROOT%dist"
set "OLD_DIR=%DIST_DIR%\old"

if not exist "%DIST_DIR%" mkdir "%DIST_DIR%"
if errorlevel 1 goto :directory_error

if not exist "%OLD_DIR%" mkdir "%OLD_DIR%"
if errorlevel 1 goto :directory_error

rem Prefere o ambiente virtual do projeto e usa o Python do PATH como alternativa.
if exist "%PROJECT_ROOT%.venv\Scripts\python.exe" (
    set "PYTHON_EXE=%PROJECT_ROOT%.venv\Scripts\python.exe"
) else (
    where python.exe >nul 2>&1
    if errorlevel 1 goto :python_error
    set "PYTHON_EXE=python.exe"
)

rem Prepara o ambiente antes de mover os executaveis atuais. Assim, uma falha
rem de dependencia nao deixa a pasta dist sem uma versao utilizavel.
"%PYTHON_EXE%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo PyInstaller nao encontrado. Instalando dependencias de build...
    "%PYTHON_EXE%" -m pip install -r "%PROJECT_ROOT%requirements.txt"
    if errorlevel 1 goto :dependency_error
)

"%PYTHON_EXE%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 goto :dependency_error

rem Usa um formato independente das configuracoes regionais do Windows.
for /f "usebackq delims=" %%I in (`powershell.exe -NoProfile -Command "Get-Date -Format 'yyyyMMdd_HHmmss'"`) do set "BUILD_TIMESTAMP=%%I"
if not defined BUILD_TIMESTAMP goto :timestamp_error

call :archive_executable "taxlink-nfse.exe"
if errorlevel 1 goto :archive_error

call :archive_executable "taxlink-nfse-service.exe"
if errorlevel 1 goto :archive_error

echo.
echo Gerando os novos executaveis...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%PROJECT_ROOT%scripts\build.ps1" -Python "%PYTHON_EXE%"
if errorlevel 1 goto :build_error

if not exist "%DIST_DIR%\taxlink-nfse.exe" goto :output_error
if not exist "%DIST_DIR%\taxlink-nfse-service.exe" goto :output_error

echo.
echo Processo concluido com sucesso.
echo Novos executaveis:
echo   "%DIST_DIR%\taxlink-nfse.exe"
echo   "%DIST_DIR%\taxlink-nfse-service.exe"
echo Versoes anteriores, quando existentes:
echo   "%OLD_DIR%"
exit /b 0

:archive_executable
set "SOURCE_FILE=%DIST_DIR%\%~1"
if not exist "%SOURCE_FILE%" exit /b 0

set "BASE_NAME=%~n1"
set "ARCHIVE_FILE=%OLD_DIR%\%BASE_NAME%_%BUILD_TIMESTAMP%%~x1"
if exist "%ARCHIVE_FILE%" (
    echo ERRO: O arquivo de destino ja existe: "%ARCHIVE_FILE%"
    exit /b 1
)

echo Arquivando "%SOURCE_FILE%"
echo         em "%ARCHIVE_FILE%"
move "%SOURCE_FILE%" "%ARCHIVE_FILE%" >nul
exit /b %ERRORLEVEL%

:directory_error
echo ERRO: Nao foi possivel criar as pastas dist e dist\old.
exit /b 1

:timestamp_error
echo ERRO: Nao foi possivel obter a data e hora atuais.
exit /b 1

:archive_error
echo ERRO: Nao foi possivel arquivar os executaveis existentes.
exit /b 1

:python_error
echo ERRO: Python nao encontrado na pasta .venv nem no PATH.
exit /b 1

:dependency_error
echo ERRO: Nao foi possivel instalar ou carregar o PyInstaller.
echo Verifique o acesso a internet e execute:
echo   "%PYTHON_EXE%" -m pip install -r "%PROJECT_ROOT%requirements.txt"
exit /b 1

:build_error
echo ERRO: A geracao dos executaveis falhou.
echo Os executaveis anteriores permanecem em "%OLD_DIR%".
exit /b 1

:output_error
echo ERRO: A compilacao terminou sem gerar os dois executaveis esperados.
echo Verifique a saida acima. As versoes anteriores estao em "%OLD_DIR%".
exit /b 1
