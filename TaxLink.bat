@echo off
setlocal EnableExtensions

rem Localiza os arquivos a partir da pasta deste atalho, mesmo quando ele e
rem iniciado por duplo clique ou por outro diretorio de trabalho.
set "PROJECT_ROOT=%~dp0"
set "TAXLINK_EXE=%PROJECT_ROOT%dist\taxlink-nfse.exe"
set "TAXLINK_CONFIG=%PROJECT_ROOT%config.toml"

if not exist "%TAXLINK_EXE%" (
    echo ERRO: Executavel nao encontrado:
    echo   "%TAXLINK_EXE%"
    echo.
    echo Execute o script de geracao para criar os executaveis.
    pause
    exit /b 1
)

if not exist "%TAXLINK_CONFIG%" (
    echo ERRO: Arquivo de configuracao nao encontrado:
    echo   "%TAXLINK_CONFIG%"
    pause
    exit /b 1
)

title TxLink - Processamento continuo
echo Iniciando o TxLink em modo continuo...
echo Para encerrar o processamento, pressione Ctrl+C.
echo.

rem -NoExit mantem a janela do PowerShell aberta depois que o TxLink for parado,
rem permitindo que o operador leia a ultima mensagem exibida.
powershell.exe -NoLogo -NoProfile -NoExit -ExecutionPolicy Bypass -Command "& '%TAXLINK_EXE%' --config '%TAXLINK_CONFIG%' run-daily"

endlocal
