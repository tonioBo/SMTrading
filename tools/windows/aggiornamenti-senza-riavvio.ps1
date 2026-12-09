# SMTrading: Windows Update non riavvia il PC da solo finché un utente è collegato (Matteo, 09/12/2026).
# Ieri notte (09/12 00:29) un riavvio automatico ha fermato SMTrading fino alle 07:05.
# Da lanciare UNA volta in PowerShell come amministratore:
#   powershell -ExecutionPolicy Bypass -File D:\Projects\SMTrading\tools\windows\aggiornamenti-senza-riavvio.ps1
# Cosa cambia (solo criteri di Windows Update, nient'altro):
#   NoAutoRebootWithLoggedOnUsers = 1     con un utente collegato niente riavvio automatico: Windows avvisa e aspetta
#   AlwaysAutoRebootAtScheduledTime = 0   nessun riavvio forzato all'ora pianificata
# Gli aggiornamenti continuano a scaricarsi e installarsi; il riavvio lo fai tu quando vuoi.
# Per annullare: Remove-ItemProperty -Path $k -Name NoAutoRebootWithLoggedOnUsers,AlwaysAutoRebootAtScheduledTime

$ErrorActionPreference = 'Stop'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host 'Serve PowerShell come amministratore (tasto destro > Esegui come amministratore).' -ForegroundColor Red; exit 1 }

$k = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU'
if (-not (Test-Path $k)) { New-Item -Path $k -Force | Out-Null }
New-ItemProperty -Path $k -Name NoAutoRebootWithLoggedOnUsers -PropertyType DWord -Value 1 -Force | Out-Null
New-ItemProperty -Path $k -Name AlwaysAutoRebootAtScheduledTime -PropertyType DWord -Value 0 -Force | Out-Null

Get-ItemProperty -Path $k | Select-Object NoAutoRebootWithLoggedOnUsers, AlwaysAutoRebootAtScheduledTime, AUOptions | Format-List
Write-Host 'Fatto. Ora il secondo passo: si apre la pagina Opzioni di accesso.' -ForegroundColor Green
Write-Host 'Attiva: «Usa le mie informazioni di accesso per completare automaticamente la configurazione dopo un aggiornamento».'
Start-Process 'ms-settings:signinoptions'
