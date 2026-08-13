# Remove apenas a tarefa agendada. Código, configuração, SQLite e logs são
# preservados para permitir reinstalação ou auditoria posterior.
param(
    [string]$TaskName = "TaxLink NFS-e Collector"
)

$ErrorActionPreference = "Stop"
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Output "Tarefa '$TaskName' nao encontrada."
    exit 0
}

# Interrompe primeiro para não deixar o executável ativo após a remoção.
Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Output "Tarefa '$TaskName' removida."
