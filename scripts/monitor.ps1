# Painel somente leitura para acompanhamento operacional do TxLink.
# Ele consulta o comando `status`, o diretório do SAAM e a tarefa agendada; não
# importa XMLs, não altera o SQLite e não envia nada ao MySQL.
param(
    [string]$Config = "",
    [string]$XmlDirectory = "C:\SAAM\XML\XML NFSE",
    [ValidateRange(2, 3600)]
    [int]$RefreshSeconds = 30,
    [string]$TaskName = "TaxLink NFS-e Collector",
    [switch]$Once
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Config) {
    $Config = Join-Path $projectRoot "config.toml"
}

function Get-TaxLinkStatus {
    # Prioridade: executável compilado, Python da .venv e Python do sistema.
    # Isso permite usar o mesmo painel no desenvolvimento e na produção.
    $executable = Join-Path $projectRoot "dist\taxlink-nfse.exe"
    $venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"

    if (Test-Path -LiteralPath $executable -PathType Leaf) {
        $output = & $executable --config $Config status 2>&1
    }
    elseif (Test-Path -LiteralPath $venvPython -PathType Leaf) {
        # PYTHONPATH é restaurado no finally para não modificar a sessão do
        # operador depois que o painel terminar.
        $previousPythonPath = $env:PYTHONPATH
        try {
            $env:PYTHONPATH = Join-Path $projectRoot "src"
            $output = & $venvPython -m taxlink_nfse --config $Config status 2>&1
        }
        finally {
            $env:PYTHONPATH = $previousPythonPath
        }
    }
    else {
        $systemPython = Get-Command python -ErrorAction SilentlyContinue
        if (-not $systemPython) {
            throw "Executavel, ambiente .venv e Python nao encontrados. Instale ou compile o TxLink."
        }
        $previousPythonPath = $env:PYTHONPATH
        try {
            $env:PYTHONPATH = Join-Path $projectRoot "src"
            $output = & $systemPython.Source -m taxlink_nfse --config $Config status 2>&1
        }
        finally {
            $env:PYTHONPATH = $previousPythonPath
        }
    }

    if ($LASTEXITCODE -ne 0) {
        throw ($output -join [Environment]::NewLine)
    }
    return ($output -join [Environment]::NewLine) | ConvertFrom-Json
}

function Format-TaxLinkDate([object]$Value) {
    # O Python grava horários operacionais em UTC. A tela converte para o fuso
    # configurado no Windows, evitando apresentar três horas a mais no Brasil.
    if (-not $Value) {
        return "Ainda nao registrado"
    }
    try {
        $utcDate = [datetime]::SpecifyKind(
            [datetime]::Parse([string]$Value),
            [System.DateTimeKind]::Utc
        )
        return $utcDate.ToLocalTime().ToString("dd/MM/yyyy HH:mm:ss")
    }
    catch {
        return [string]$Value
    }
}

while ($true) {
    try {
        # O arquivo mais recente informa quando outro programa atualizou a
        # origem. Essa data é independente da última sincronização com MySQL.
        $status = Get-TaxLinkStatus
        $directoryAvailable = Test-Path -LiteralPath $XmlDirectory -PathType Container
        $latestXml = $null
        if ($directoryAvailable) {
            $latestXml = Get-ChildItem -LiteralPath $XmlDirectory -Filter "*.xml" `
                -File -Recurse -ErrorAction Stop |
                Sort-Object LastWriteTime -Descending |
                Select-Object -First 1
        }
        # Consultar a tarefa não a inicia nem altera sua configuração.
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue

        Clear-Host
        Write-Host "============================================================" -ForegroundColor Cyan
        Write-Host "                     TAXLINK - MONITOR" -ForegroundColor Cyan
        Write-Host "============================================================" -ForegroundColor Cyan
        Write-Host ("Atualizado em........: {0}" -f (Get-Date -Format "dd/MM/yyyy HH:mm:ss"))
        Write-Host ("Tarefa agendada......: {0}" -f $(if ($task) { $task.State } else { "Nao instalada" }))
        Write-Host ""
        Write-Host "DIRETORIO DE XML" -ForegroundColor Yellow
        Write-Host ("Caminho...............: {0}" -f $XmlDirectory)
        Write-Host ("Disponivel............: {0}" -f $(if ($directoryAvailable) { "SIM" } else { "NAO" }))
        Write-Host ("Ultimo XML alterado...: {0}" -f $(if ($latestXml) { $latestXml.LastWriteTime.ToString("dd/MM/yyyy HH:mm:ss") } else { "Nenhum XML encontrado" }))
        Write-Host ("Arquivo mais recente..: {0}" -f $(if ($latestXml) { $latestXml.FullName } else { "-" }))
        Write-Host ""
        Write-Host "SQLITE / MYSQL" -ForegroundColor Yellow
        Write-Host ("Banco SQLite..........: {0}" -f $status.database_path)
        Write-Host ("Notas no SQLite.......: {0}" -f $status.total)
        Write-Host ("Pendentes MySQL.......: {0}" -f $status.pendentes)
        Write-Host ("Enviadas ao MySQL.....: {0}" -f $status.enviados)
        Write-Host ("Ultimo envio MySQL....: {0}" -f (Format-TaxLinkDate $status.ultimo_envio_mysql))
        Write-Host ""
        Write-Host "Pressione Ctrl+C para fechar. Atualizacao automatica." -ForegroundColor DarkGray
    }
    catch {
        # Falhas de leitura são mostradas na própria tela e não fecham o painel.
        Clear-Host
        Write-Host "TAXLINK - MONITOR" -ForegroundColor Cyan
        Write-Host ("Falha ao consultar o estado: {0}" -f $_.Exception.Message) -ForegroundColor Red
        Write-Host ("Nova tentativa em {0} segundos. Ctrl+C para fechar." -f $RefreshSeconds)
    }
    if ($Once) {
        # Usado por testes e diagnósticos que precisam de uma única atualização.
        break
    }
    Start-Sleep -Seconds $RefreshSeconds
}
