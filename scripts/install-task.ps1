# Instala a execução diária do TxLink no Agendador de Tarefas do Windows.
# O script não cria config.toml nem grava a senha MySQL.
param(
    # Mantem o nome antigo para que -Force substitua a tarefa ja instalada.
    [string]$TaskName = "TaxLink NFS-e Collector",
    [ValidatePattern('^(?:[01]\d|2[0-3]):[0-5]\d$')]
    [string]$DailyAt = "02:00",
    # Password: roda sem sessao interativa (recomendado para servidores).
    # Interactive: exige usuario logado (funciona em estacoes de trabalho).
    # S4U: sem senha, mas sem acesso a recursos de rede.
    [ValidateSet("Interactive", "Password", "S4U")]
    [string]$LogonType = "Password",
    [switch]$StartNow,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
$executable = Join-Path $projectRoot "dist\taxlink-nfse-service.exe"
$config = Join-Path $projectRoot "config.toml"

if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) {
    throw "Executavel nao encontrado: $executable. Execute scripts\build.ps1 primeiro."
}
if (-not (Test-Path -LiteralPath $config -PathType Leaf)) {
    throw "Configuracao nao encontrada: $config"
}

# Exigimos -Force para evitar substituir silenciosamente uma tarefa existente.
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing -and -not $Force) {
    throw "A tarefa '$TaskName' ja existe. Use -Force para substitui-la."
}
if ($existing) {
    # Encerra a definicao antiga, que pode ainda estar executando o comando run,
    # antes de substitui-la pelo ciclo diario de execucao unica.
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
}

# A tarefa usa o mesmo usuário que instalou o TxLink. A variável de senha MySQL
# precisa estar disponível para esse usuário.
$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction `
    -Execute $executable `
    -Argument ('--config "{0}" once' -f $config) `
    -WorkingDirectory $projectRoot
$dailyTime = [TimeSpan]::ParseExact(
    $DailyAt,
    'hh\:mm',
    [System.Globalization.CultureInfo]::InvariantCulture
)
$triggerAt = [DateTime]::Today.Add($dailyTime)
$trigger = New-ScheduledTaskTrigger -Daily -At $triggerAt
$principal = New-ScheduledTaskPrincipal `
    -UserId $identity `
    -LogonType $LogonType `
    -RunLevel Highest
# Em falhas transitórias, o Windows tenta reiniciar o processo a cada minuto.
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -RestartCount 10 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew

$task = New-ScheduledTask `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description "Importa XMLs, envia pendencias ao MySQL e roteia PDFs por competencia."

if ($LogonType -eq "Password") {
    $credential = Get-Credential -UserName $identity `
        -Message "Credencial para a tarefa agendada TaxLink (necessaria para execucao sem sessao interativa)"
    Register-ScheduledTask -TaskName $TaskName -InputObject $task `
        -User $credential.UserName `
        -Password $credential.GetNetworkCredential().Password -Force | Out-Null
} else {
    Register-ScheduledTask -TaskName $TaskName -InputObject $task -Force | Out-Null
}

if ($StartNow) {
    Start-ScheduledTask -TaskName $TaskName
}

Write-Output "Tarefa '$TaskName' instalada para o usuario $identity."
Write-Output "Agendamento: diariamente as $DailyAt (horario local do Windows)."
Write-Output "Log: $(Join-Path $projectRoot 'logs\taxlink-nfse.log')"
