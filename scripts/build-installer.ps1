# Gera os binários da aplicação e o instalador autocontido.
param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot

& (Join-Path $PSScriptRoot "build.ps1") -Python $Python
if ($LASTEXITCODE -ne 0) {
    throw "Falha ao gerar os executáveis da aplicação."
}

Push-Location $projectRoot
try {
    & $Python -m PyInstaller --clean --noconfirm packaging/txlink-installer.spec
    if ($LASTEXITCODE -ne 0) {
        throw "Falha ao gerar o instalador do TxLink."
    }
}
finally {
    Pop-Location
}

Write-Output "Instalador gerado: dist\TxLink-NFSe-Setup.exe"
