<#
.SYNOPSIS
  Installs SMTrading's forecasting service (Chronos-Bolt, Chronos-2, TimesFM 2.5 on the NVIDIA card) and starts it
  hidden at logon.

.DESCRIPTION
  1. Python 3.12 (`py -3.12`, the python.org launcher; or -Python C:\path\python.exe): a venv in D:\llm\previsione\venv.
  2. torch 2.15.0 for CUDA 13.2 (the Blackwell kernels of the RTX 5060 Ti), the wheel pinned by URL and SHA-256, from
     PyTorch's own index; then requirements.txt (chronos-forecasting, timesfm, fastapi, uvicorn). Checks that torch sees
     the card (a warning, not a stop: without it the service runs on the processor, slowly).
  3. servizio.py copied to D:\llm\previsione; unless -SenzaScaricare, the model weights downloaded from Hugging Face at
     a fixed revision (about 2.4 GB in D:\llm\previsione\modelli), size and SHA-256 checked. With -Prova, each model
     loaded once and asked a forecast.
  4. The scheduled task «SMTrading previsione»: at logon of the current user, hidden, listening only on 127.0.0.1:8093
     (SMTrading's containers reach it as http://host.docker.internal:8093). Restarts if it stops. Log:
     D:\llm\previsione\servizio.log.

  Run it from an ordinary PowerShell (no administrator), in this folder:
    powershell -ExecutionPolicy Bypass -File .\install.ps1 -StartNow
  It starts nothing unless -StartNow is given. Run it again to update; it is idempotent.
#>
[CmdletBinding()]
param(
    [string]$Dir = "D:\llm\previsione",
    [string]$Python = "",            # a python.exe 3.12; empty: `py -3.12`
    [string]$Listen = "127.0.0.1:8093",
    [switch]$SenzaScaricare,
    [switch]$Prova,
    [switch]$StartNow
)
$ErrorActionPreference = "Stop"

$TaskName = "SMTrading previsione"
$TorchWheel = "https://download.pytorch.org/whl/cu132/torch-2.15.0%2Bcu132-cp312-cp312-win_amd64.whl#sha256=14424b1514fc10a8a2352710234869c9af86a9223b582c3767b7512ec038f979"
$Venv = Join-Path $Dir "venv"
$VenvPy = Join-Path $Venv "Scripts\python.exe"
$Port = [int]($Listen -split ':')[-1]

function Invoke-Checked([string]$What, [scriptblock]$Block) {
    & $Block
    if ($LASTEXITCODE -ne 0) { throw "$What non riuscito (codice $LASTEXITCODE)." }
}

# 1. Python 3.12 and the venv
New-Item -ItemType Directory -Force -Path $Dir | Out-Null
if (-not (Test-Path -LiteralPath $VenvPy)) {
    if (-not $Python) {
        if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
            throw "Python 3.12 non trovato: installarlo da python.org (Windows installer 64-bit, con «py launcher») e riprovare."
        }
        $Python = (& py -3.12 -c "import sys; print(sys.executable)")
        if ($LASTEXITCODE -ne 0 -or -not $Python) { throw "py -3.12 non trovato: installare Python 3.12 da python.org e riprovare." }
    }
    $ver = (& $Python -c "import sys; print('%d.%d' % sys.version_info[:2])")
    if ($ver -ne "3.12") { throw "$Python è Python ${ver}: serve 3.12 (la ruota di torch è per cp312)." }
    Invoke-Checked "Creazione del venv" { & $Python -m venv $Venv }
    Write-Host "venv creato: $Venv"
}

# 2. torch (pinned wheel, checked by pip against the SHA-256 in the URL), then the rest
Invoke-Checked "Aggiornamento di pip" { & $VenvPy -m pip install --disable-pip-version-check --upgrade pip }
Write-Host "Installo torch 2.15.0 per CUDA 13.2 (circa 3 GB)…"
Invoke-Checked "Installazione di torch" { & $VenvPy -m pip install --disable-pip-version-check $TorchWheel }
Invoke-Checked "Installazione dei requisiti" {
    & $VenvPy -m pip install --disable-pip-version-check -r (Join-Path $PSScriptRoot "requirements.txt")
}
$cuda = (& $VenvPy -c "import torch; print(torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NO')")
if ($cuda -eq "NO") {
    Write-Warning "torch non vede la scheda NVIDIA (driver? nvidia-smi?): il servizio girerà sul processore, lento."
} else { Write-Host "torch vede la scheda: $cuda" }

# 3. the service and its models
Copy-Item -LiteralPath (Join-Path $PSScriptRoot "servizio.py") -Destination (Join-Path $Dir "servizio.py") -Force
$Svc = Join-Path $Dir "servizio.py"
if (-not $SenzaScaricare) {
    Write-Host "Scarico e verifico i modelli (circa 2,4 GB, solo la prima volta)…"
    Invoke-Checked "Download dei modelli" { & $VenvPy $Svc --scarica }
}
if ($Prova) { Invoke-Checked "Prova dei modelli" { & $VenvPy $Svc --prova } }

# 4. the scheduled task: hidden at logon (conhost --headless), restarted if it stops
$conhost = Join-Path $env:SystemRoot "System32\conhost.exe"
$action = New-ScheduledTaskAction -Execute $conhost -Argument "--headless `"$VenvPy`" `"$Svc`" --servi --porta $Port" `
    -WorkingDirectory $Dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "Servizio di previsione per SMTrading (Chronos, TimesFM), solo $Listen" `
    -Force | Out-Null
Write-Host "Attività pianificata «$TaskName» registrata (all'accesso, nascosta)."

if ($StartNow) {  # stopped first: a running service would keep the old code
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Get-Process -Name python -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$Venv*" } |
        Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Start-ScheduledTask -TaskName $TaskName
    $ok = $false
    foreach ($i in 1..20) {
        Start-Sleep -Seconds 3
        try {
            $h = Invoke-WebRequest -UseBasicParsing -Uri "http://$Listen/salute" -TimeoutSec 20
            Write-Host "Il servizio di previsione risponde: $($h.Content)"; $ok = $true; break
        } catch {}
    }
    if (-not $ok) { Write-Warning "Il servizio non risponde ancora su http://$Listen/salute: guardare $Dir\servizio.log." }
}
