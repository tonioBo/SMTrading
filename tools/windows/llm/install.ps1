<#
.SYNOPSIS
  Installs llama-swap v280 for SMTrading's local model (news reading) and starts it hidden at logon.

.DESCRIPTION
  1. llama-swap.exe in D:\llm\llama-swap: kept when it is already the official v280 binary (SHA-256 checked),
     otherwise downloaded from the official GitHub release and checked twice (pinned SHA-256 of the zip and the
     release's checksums file) before it is unpacked.
  2. Checks that llama-server.exe and the model file are where config.yaml expects them.
  3. Writes D:\llm\llama-swap\config.yaml (the copy next to this script) and validates it (llama-swap -validate).
  4. Registers the scheduled task «SMTrading llama-swap»: at logon of the current user, hidden, listening only on
     127.0.0.1:8091 (SMTrading's containers reach it as host.docker.internal:8091). Restarts if it stops.

  Run it once from an ordinary PowerShell (no administrator needed): powershell -ExecutionPolicy Bypass -File install.ps1
  It starts nothing unless -StartNow is given. Run it again to update the config; it is idempotent.
#>
[CmdletBinding()]
param(
    [string]$Dir = "D:\llm\llama-swap",
    [string]$LlamaServer = "D:\llm\llama.cpp-b13082\llama-server.exe",
    [string]$Model = "D:\llm\models\qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf",
    [string]$Listen = "127.0.0.1:8091",
    [switch]$StartNow
)
$ErrorActionPreference = "Stop"

$Version = "280"
$Asset = "llama-swap_${Version}_windows_amd64.zip"
$BaseUrl = "https://github.com/mostlygeek/llama-swap/releases/download/v$Version"
$ZipSha256 = "1ae52ba9677996de6397e32adafaaf4eaad7e114730f461bf06997ab2cef8b2c"  # the release's zip
$ExeSha256 = "72e4db880619e19aa99936d2883ccefb1756494b46dd5ab8f222100bef95d546"  # llama-swap.exe inside it
$TaskName = "SMTrading llama-swap"

$Exe = Join-Path $Dir "llama-swap.exe"
$Config = Join-Path $Dir "config.yaml"

function Get-Sha256([string]$Path) { (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash.ToLowerInvariant() }

# 1. the binary
New-Item -ItemType Directory -Force -Path $Dir | Out-Null
if ((Test-Path -LiteralPath $Exe) -and ((Get-Sha256 $Exe) -eq $ExeSha256)) {
    Write-Host "llama-swap v$Version già presente e verificato: $Exe"
} else {
    if (Test-Path -LiteralPath $Exe) {
        throw "$Exe esiste ma non è llama-swap v$Version ufficiale (SHA-256 diverso): spostalo o cancellalo e riprova."
    }
    $Tmp = Join-Path $env:TEMP "llama-swap-v$Version"
    New-Item -ItemType Directory -Force -Path $Tmp | Out-Null
    $Zip = Join-Path $Tmp $Asset
    $Sums = Join-Path $Tmp "llama-swap_${Version}_checksums.txt"
    Write-Host "Scarico $Asset dalla release ufficiale…"
    Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/$Asset" -OutFile $Zip
    Invoke-WebRequest -UseBasicParsing -Uri "$BaseUrl/llama-swap_${Version}_checksums.txt" -OutFile $Sums
    $got = Get-Sha256 $Zip
    if ($got -ne $ZipSha256) { throw "SHA-256 dello zip sbagliato: $got (atteso $ZipSha256). Non installo." }
    $line = Select-String -LiteralPath $Sums -SimpleMatch $Asset | Select-Object -First 1
    if (-not $line -or ($line.Line -split '\s+')[0].ToLowerInvariant() -ne $got) {
        throw "Lo zip non corrisponde al file dei checksum della release. Non installo."
    }
    $Out = Join-Path $Tmp "x"
    Expand-Archive -LiteralPath $Zip -DestinationPath $Out -Force
    $NewExe = Join-Path $Out "llama-swap.exe"
    if ((Get-Sha256 $NewExe) -ne $ExeSha256) { throw "llama-swap.exe nello zip ha un SHA-256 inatteso. Non installo." }
    Copy-Item -LiteralPath $NewExe -Destination $Exe -Force
    Remove-Item -Recurse -Force -LiteralPath $Tmp
    Write-Host "llama-swap v$Version installato: $Exe"
}

# 2. llama.cpp and the model
foreach ($p in @($LlamaServer, $Model)) {
    if (-not (Test-Path -LiteralPath $p)) { throw "Manca $p (lo usa config.yaml)." }
}

# 3. the config
$Source = Join-Path $PSScriptRoot "config.yaml"
$text = Get-Content -Raw -LiteralPath $Source
$text = $text.Replace("D:/llm/llama.cpp-b13082/llama-server.exe", ($LlamaServer -replace '\\', '/'))
$text = $text.Replace("D:/llm/models/qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf", ($Model -replace '\\', '/'))
[System.IO.File]::WriteAllText($Config, $text, (New-Object System.Text.UTF8Encoding($false)))
& $Exe -config $Config -validate
if ($LASTEXITCODE -ne 0) { throw "config.yaml non valido (llama-swap -validate)." }
Write-Host "Config scritto e valido: $Config"

# 4. the scheduled task: hidden at logon (conhost --headless: no console window; the task's -Hidden only hides it in
#    the Task Scheduler list), restarted if it stops
$conhost = Join-Path $env:SystemRoot "System32\conhost.exe"
$action = New-ScheduledTaskAction -Execute $conhost -Argument "--headless `"$Exe`" -config `"$Config`" -listen $Listen" `
    -WorkingDirectory $Dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description "llama-swap v$Version per SMTrading (modello locale delle notizie), solo $Listen" `
    -Force | Out-Null
Write-Host "Attività pianificata «$TaskName» registrata (all'accesso, nascosta)."

if ($StartNow) {
    Start-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 3
    try {
        $h = Invoke-WebRequest -UseBasicParsing -Uri "http://$Listen/health" -TimeoutSec 5
        Write-Host "llama-swap risponde: $($h.Content)"
    } catch { Write-Warning "llama-swap non risponde ancora su http://$Listen/health: $($_.Exception.Message)" }
}
