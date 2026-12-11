<#
.SYNOPSIS
  Installs llama-swap v280 for SMTrading's local models (news reading, podcast) and starts it hidden at logon.

.DESCRIPTION
  1. llama-swap.exe in D:\llm\llama-swap: kept when it is already the official v280 binary (SHA-256 checked),
     otherwise downloaded from the official GitHub release and checked twice (pinned SHA-256 of the zip and the
     release's checksums file) before it is unpacked.
  2. Prepares config.yaml (the copy next to this script) for the engine chosen with -Motore:
       vulkan (default, the Radeon RX 580): the 4B model on the Vulkan build; the models that need the 16 GB NVIDIA
              card (block «solo cuda») are left out;
       cuda   (the NVIDIA RTX 5060 Ti 16 GB): every model on the CUDA build, the 4B one included. Checks first that
              the NVIDIA driver is installed (nvidia-smi).
     The CUDA build is ONE folder, -CudaDir: default D:\llm\llama.cpp-b13132-cuda (b13132, 09/12); the fallback is
     -CudaDir D:\llm\llama.cpp-b13082-cuda (b13082, 08/12).
     With -Motore cuda also whisper.cpp's server (transcription, served by llama-swap too): the official release b5907,
     CUDA 12.4 build, in -WhisperDir (default D:\llm\whisper.cpp-b5907-cuda): kept when whisper-server.exe is there,
     otherwise downloaded and checked (pinned SHA-256 of the zip, the one GitHub shows for the asset). The first time
     (or with -RiscaldaWhisper) it starts it once and transcribes a second of silence: that build has no Blackwell
     code, the driver compiles it on that first start (minutes) and keeps it in the CUDA cache.
  3. Checks that every llama-server.exe and model file the config names is there (every part of a split model), and
     that each known model file has its full size (a download still running or broken is refused); with -VerificaSha also its SHA-256 (slow: about
     a minute for 18 GB). With -Scarica, a missing file that has a source below (the vision model, the whisper
     models) is downloaded first from Hugging Face at a fixed revision, and its size and SHA-256 are checked.
  4. Writes D:\llm\llama-swap\config.yaml and validates it (llama-swap -validate).
  5. Registers the scheduled task «SMTrading llama-swap»: at logon of the current user, hidden, listening only on
     127.0.0.1:8091 (SMTrading's containers reach it as host.docker.internal:8091). Restarts if it stops.

  Run it from an ordinary PowerShell (no administrator needed): powershell -ExecutionPolicy Bypass -File install.ps1
  The day the NVIDIA card is in: powershell -ExecutionPolicy Bypass -File install.ps1 -Motore cuda -StartNow
  It starts nothing unless -StartNow is given (then it restarts the task, so a new config is read). Run it again to
  update the config; it is idempotent.
#>
[CmdletBinding()]
param(
    [ValidateSet("vulkan", "cuda")]
    [string]$Motore = "vulkan",
    [string]$CudaDir = "D:\llm\llama.cpp-b13132-cuda",   # the CUDA build; fallback D:\llm\llama.cpp-b13082-cuda
    [string]$WhisperDir = "D:\llm\whisper.cpp-b5907-cuda",   # whisper.cpp's server (transcription), -Motore cuda
    [string]$Dir = "D:\llm\llama-swap",
    [string]$LlamaServer = "",   # the 4B model's llama-server.exe; empty: the one of -Motore
    [string]$Model = "D:\llm\models\qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf",
    [string]$Listen = "127.0.0.1:8091",
    [switch]$VerificaSha,
    [switch]$Scarica,
    [switch]$RiscaldaWhisper,
    [switch]$StartNow
)
$ErrorActionPreference = "Stop"

$Version = "280"
$Asset = "llama-swap_${Version}_windows_amd64.zip"
$BaseUrl = "https://github.com/mostlygeek/llama-swap/releases/download/v$Version"
$ZipSha256 = "1ae52ba9677996de6397e32adafaaf4eaad7e114730f461bf06997ab2cef8b2c"  # the release's zip
$ExeSha256 = "72e4db880619e19aa99936d2883ccefb1756494b46dd5ab8f222100bef95d546"  # llama-swap.exe inside it
$TaskName = "SMTrading llama-swap"
$CudaServer = Join-Path $CudaDir "llama-server.exe"         # official win-cuda-13.5-x64 build + cudart
$WhisperServer = Join-Path $WhisperDir "whisper-server.exe"
$WhisperAsset = "whisper-bin-win-cuda-12.4.0-x64.zip"        # the newest Windows x64 CUDA build of whisper.cpp
$WhisperUrl = "https://github.com/ggml-org/whisper.cpp/releases/download/b5907/$WhisperAsset"
$WhisperZipSha256 = "34f872ce724ca1ff0a4afca481853e5ee74250f8cb22153e499f953562846039"
$Engines = @{
    vulkan = "D:\llm\llama.cpp-b13082\llama-server.exe"        # official b13082 win-vulkan-x64 (08/12)
    cuda   = $CudaServer
}
# The model files from Hugging Face (size in bytes, SHA-256 of the LFS object): a shorter file is a download not
# finished.
$KnownModels = @{
    "qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf" = @(2497281120, "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597")
    "Qwen3.5-9B-Q4_K_M.gguf" = @(5680522464, "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8")
    "gemma-4-12b-it-Q4_K_M.gguf" = @(7121861440, "0a270ec9fe6b34f4a0d33992b6135117b484ebc4766ab76b51d4ae8c457e4c42")
    "Qwen3-14B-Q4_K_M.gguf" = @(9001753984, "5eaa0870bd81ed3b58a630a271234cfa604e43ffb3a19cd68e54a80dd9d52a66")
    "gpt-oss-20b-F16.gguf" = @(13792639168, "4e4f9cd88d6456e4f389e7262eca4a8d565211e2b22ece9ca7a8556168ff3c66")
    "gemma-4-26B-A4B-it-UD-IQ4_XS.gguf" = @(13597177568, "babd1e389d386352f71600765d37390f7dc993fbfad6725caccf996ffe34aecf")
    "LFM2.5-24B-A2B-UD-Q4_K_XL.gguf" = @(14876901632, "a235d23638cc5549cb1ff61da7522c8a7e97f056f27093462a1e56f35aba91d8")
    "Qwen3-30B-A3B-Instruct-2507-Q4_K_M.gguf" = @(18556686752, "6c997b8af17debdfb01d890214400ccbab00db6acc0ba8da5de1cc906c4774d0")
    "Qwen3.6-35B-A3B-UD-IQ4_XS.gguf" = @(17730509792, "649d7508507b84638732c4f52c24c8b15843c6dca2f3ff793ae07c14a67ebbb3")
    "Qwen3.8-27B-UD-IQ4_XS.gguf" = @(14352911264, "4b194b34ecec99fdfb74caef84445ccd01c987de87d96ae8ca50dc434b4b0a38")
    "Qwen3.5-27B-IQ4_XS.gguf" = @(14977484704, "fb829c84491b30cda875b7366e29ce3e4cede19b40daf5b824003936bfc4dbbb")
    "Qwen4-35B-A3B-UD-IQ3_XXS-00001-of-00002.gguf" = @(17214963808, "baf836c679dd4613b4a91948a70e9aa7ca7ce4f5195083f9e46b60b6c0cd9f30")
    "Qwen4-35B-A3B-UD-IQ3_XXS-00002-of-00002.gguf" = @(11520258240, "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4")
    "Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf" = @(23664328800, "d37d19099ff3c2eebc58c0bea9e0919fb4a1a4697d61e6081660762489b5f433")
    "Qwen4-35B-A3B-UD-Q4_K_M-00002-of-00002.gguf" = @(11520258240, "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4")
    "Qwen3-Coder-30B-A3B-Instruct-Q4_K_M.gguf" = @(18556689568, "fadc3e5f8d42bf7e894a785b05082e47daee4df26680389817e2093056f088ad")
    "Qwen3-Coder-Next-UD-IQ4_XS.gguf" = @(38429272064, "abf56d7fe8a0a99c15d220c13de4aa57b69cfba6ef4c2a007b56e34d7b40cd11")
    "Qwen3-Embedding-4B-Q8_0.gguf" = @(4279660224, "b60ae5ce2dd6a0b77f82cadf21def1f310a3e10cde380ad0081b07a9d416949d")
    "embeddinggemma-2-UD-Q6_K_XL.gguf" = @(248812032, "dc84f042bc3ffbe6122b3b38b2fb299d66f5f37b276c9d458db85d4a4f1e6ba3")
    "Qwen3VL-8B-Instruct-Q8_0.gguf" = @(8709519456, "0d264b3941185d00a74f75c4245521dae088ff1efc90ab8d1754e83f5844adb0")
    "mmproj-Qwen3VL-8B-Instruct-F16.gguf" = @(1159029824, "ca524100ebf825c9a870db1c580d03879e0da0ab2541697e2458e64891cf9d38")
    "ggml-large-v3-turbo.bin" = @(1624555275, "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69")
    "ggml-large-v3.bin" = @(3095033483, "64d182b440b98d5203c4f9bd541544d84c605196c4f7b845dfa11fb23594d1e2")
}
# Where -Scarica takes a missing file from: Hugging Face at a fixed commit (the files above came from these repos).
$Sources = @{
    "Qwen3VL-8B-Instruct-Q8_0.gguf" = "https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/f982a07559d4a2f6c8744d840bf6fccab30eea96/Qwen3VL-8B-Instruct-Q8_0.gguf"
    "mmproj-Qwen3VL-8B-Instruct-F16.gguf" = "https://huggingface.co/Qwen/Qwen3-VL-8B-Instruct-GGUF/resolve/f982a07559d4a2f6c8744d840bf6fccab30eea96/mmproj-Qwen3VL-8B-Instruct-F16.gguf"
    "ggml-large-v3-turbo.bin" = "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-large-v3-turbo.bin"
    "ggml-large-v3.bin" = "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-large-v3.bin"
}
if (-not $LlamaServer) { $LlamaServer = $Engines[$Motore] }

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

# 2. the config for the engine
if ($Motore -eq "cuda" -and -not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
    throw "-Motore cuda: nvidia-smi non trovato. Installa prima il driver NVIDIA (e riavvia), poi riprova."
}
$WhisperNew = $false
if ($Motore -eq "cuda" -and -not (Test-Path -LiteralPath $WhisperServer)) {
    $Tmp = Join-Path $env:TEMP "whisper.cpp-b5907"
    New-Item -ItemType Directory -Force -Path $Tmp | Out-Null
    $Zip = Join-Path $Tmp $WhisperAsset
    Write-Host "Scarico whisper.cpp b5907 ($WhisperAsset, 735 MB) dalla release ufficiale…"
    & curl.exe -L --fail --retry 3 -o $Zip $WhisperUrl
    if ($LASTEXITCODE -ne 0) { throw "Download di whisper.cpp non riuscito (curl $LASTEXITCODE)." }
    $got = Get-Sha256 $Zip
    if ($got -ne $WhisperZipSha256) { throw "SHA-256 dello zip di whisper.cpp sbagliato: $got (atteso $WhisperZipSha256). Non installo." }
    $Out = Join-Path $Tmp "x"
    Expand-Archive -LiteralPath $Zip -DestinationPath $Out -Force
    $Rel = Join-Path $Out "Release"
    if (-not (Test-Path -LiteralPath (Join-Path $Rel "whisper-server.exe"))) { throw "whisper-server.exe non trovato nello zip." }
    New-Item -ItemType Directory -Force -Path $WhisperDir | Out-Null
    Copy-Item -Path (Join-Path $Rel "*") -Destination $WhisperDir -Recurse -Force
    Remove-Item -Recurse -Force -LiteralPath $Tmp
    Write-Host "whisper.cpp b5907 (CUDA 12.4) installato: $WhisperDir"
    $WhisperNew = $true
}
$Source = Join-Path $PSScriptRoot "config.yaml"
$text = Get-Content -Raw -Encoding UTF8 -LiteralPath $Source
$text = $text.Replace("motore: D:/llm/llama.cpp-b13082/llama-server.exe", "motore: " + ($LlamaServer -replace '\\', '/'))
$text = $text.Replace("D:/llm/models/qwen3-4b-instruct-2507-q4_k_m-unsloth.gguf", ($Model -replace '\\', '/'))
$text = $text.Replace("cuda: D:/llm/llama.cpp-b13132-cuda/llama-server.exe", "cuda: " + ($CudaServer -replace '\\', '/'))
$text = $text.Replace("whisper: D:/llm/whisper.cpp-b5907-cuda/whisper-server.exe", "whisper: " + ($WhisperServer -replace '\\', '/'))
$cudaBlock = '(?s)\r?\n[ \t]*# --- solo cuda: inizio.*?# --- solo cuda: fine[^\r\n]*'
if (-not [regex]::IsMatch($text, $cudaBlock)) { throw "config.yaml: blocco «solo cuda» non trovato." }
if ($Motore -eq "vulkan") {
    $text = [regex]::Replace($text, $cudaBlock, "")
    $text = $text -replace '(?m)^[ \t]*(cuda|whisper): .*\r?\n', ''   # the macros no model uses any more
}

# 3. every file the config names: the engines must be there; a model whose file is missing or not yet complete
#    (a download still running) is left out of the config with a warning, except the 4B one of today
function Get-Files([string]$Code) {
    [regex]::Matches(($Code -split "\r?\n" | Where-Object { $_ -notmatch '^\s*#' }) -join "`n",
                     '[A-Za-z]:/[^\s"'']+\.(exe|gguf|bin)') | ForEach-Object {
        $f = $_.Value
        $split = [regex]::Match($f, '-00001-of-(\d{5})\.gguf$')   # a split model: -m names the first part
        if ($split.Success) {
            $n = [int]$split.Groups[1].Value
            1..$n | ForEach-Object { $f.Replace("-00001-of-", ("-{0:D5}-of-" -f $_)) }
        } else { $f }
    } | Sort-Object -Unique
}
function Get-ModelFile([string]$Path) {   # -Scarica: a missing file with a source, downloaded and checked
    $name = Split-Path -Leaf $Path
    $known = $KnownModels[$name]
    if (-not $Sources[$name] -or -not $known) { return }
    $part = "$Path.part"   # curl -C - resumes a download stopped halfway
    Write-Host "Scarico $name ($([math]::Round($known[0] / 1GB, 1)) GB) da Hugging Face…"
    & curl.exe -L --fail --retry 3 -C - -o $part $Sources[$name]
    if ($LASTEXITCODE -ne 0) { Write-Warning "Download di $name non riuscito (curl $LASTEXITCODE): rilanciare."; return }
    if ((Get-Item -LiteralPath $part).Length -ne $known[0] -or (Get-Sha256 $part) -ne $known[1]) {
        Remove-Item -LiteralPath $part -Force
        Write-Warning "$name scaricato ma diverso da quello atteso (dimensione o SHA-256): cancellato."
        return
    }
    Move-Item -LiteralPath $part -Destination $Path -Force
    Write-Host "ok: $name scaricato e verificato"
}
function Test-ModelFile([string]$File) {   # $null when fine, else why not
    $p = $File -replace '/', '\'
    if ($Scarica -and -not (Test-Path -LiteralPath $p)) { Get-ModelFile $p }
    if (-not (Test-Path -LiteralPath $p)) { return "manca $p" }
    $known = $KnownModels[(Split-Path -Leaf $p)]
    if ($known) {
        $size = (Get-Item -LiteralPath $p).Length
        if ($size -ne $known[0]) { return "$p è di $size byte invece di $($known[0]) (download non finito?)" }
        if ($VerificaSha) {
            Write-Host "Controllo SHA-256 di $p…"
            if ((Get-Sha256 $p) -ne $known[1]) { return "$p ha un SHA-256 diverso da quello di Hugging Face" }
        }
    }
    return $null
}
foreach ($f in (Get-Files $text | Where-Object { $_ -like "*.exe" })) {
    if (-not (Test-Path -LiteralPath ($f -replace '/', '\'))) { throw "Manca $f (motore $Motore, -CudaDir $CudaDir)." }
    Write-Host "ok: $f"
}
$block = '(?ms)^  ([A-Za-z0-9._-]+):\r?\n    cmd: >-\r?\n.*?^    ttl: \d+[^\r\n]*\r?\n'
$skipped = @()
foreach ($m in [regex]::Matches($text, $block)) {
    $why = @(Get-Files $m.Value | Where-Object { $_ -like "*.gguf" } | ForEach-Object { Test-ModelFile $_ } |
        Where-Object { $_ })
    if (-not $why) { Write-Host "ok: modello $($m.Groups[1].Value)"; continue }
    if ($m.Groups[1].Value -eq "qwen3-4b-instruct-2507") { throw "Modello di oggi non utilizzabile: $($why -join '; '). Non installo." }
    Write-Warning "Modello $($m.Groups[1].Value) lasciato fuori: $($why -join '; ')"
    $skipped += $m.Value
}
foreach ($v in $skipped) { $text = $text.Replace($v, "") }
if ($skipped) { Write-Warning "$($skipped.Count) modelli lasciati fuori: rilanciare lo script quando i file sono completi." }

# 4. the config, written and validated
[System.IO.File]::WriteAllText($Config, $text, (New-Object System.Text.UTF8Encoding($false)))
& $Exe -config $Config -validate
if ($LASTEXITCODE -ne 0) { throw "config.yaml non valido (llama-swap -validate)." }
Write-Host "Config scritto e valido (motore $Motore): $Config"

# 5. the scheduled task: hidden at logon (conhost --headless: no console window; the task's -Hidden only hides it in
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

# 4b. whisper.cpp warmed once: started alone on a spare port, a second of silence transcribed (the CUDA kernels
#     compiled by the driver and kept in its cache), then stopped
if ($Motore -eq "cuda" -and ($WhisperNew -or $RiscaldaWhisper)) {
    $wm = "D:\llm\models\ggml-large-v3-turbo.bin"
    if (-not (Test-Path -LiteralPath $wm)) { Write-Warning "Manca ${wm}: whisper.cpp non riscaldato." } else {
        $env:CUDA_CACHE_MAXSIZE = "4294967296"
        $wav = Join-Path $env:TEMP "smt-silenzio.wav"
        $ms = New-Object System.IO.MemoryStream; $bw = New-Object System.IO.BinaryWriter($ms)
        $bw.Write([Text.Encoding]::ASCII.GetBytes("RIFF")); $bw.Write([int](36 + 32000)); $bw.Write([Text.Encoding]::ASCII.GetBytes("WAVEfmt "))
        $bw.Write([int]16); $bw.Write([int16]1); $bw.Write([int16]1); $bw.Write([int]16000); $bw.Write([int]32000)
        $bw.Write([int16]2); $bw.Write([int16]16); $bw.Write([Text.Encoding]::ASCII.GetBytes("data")); $bw.Write([int]32000)
        $bw.Write((New-Object byte[] 32000)); $bw.Flush(); [IO.File]::WriteAllBytes($wav, $ms.ToArray())
        Write-Host "Riscaldo whisper.cpp sulla scheda (la prima volta il driver compila: fino a 20 minuti)…"
        $wp = Start-Process -FilePath $WhisperServer -ArgumentList "--host 127.0.0.1 --port 8099 -m `"$wm`" -l it" `
            -WindowStyle Hidden -PassThru
        $ok = $false
        foreach ($i in 1..240) {
            Start-Sleep -Seconds 5
            if ($wp.HasExited) { break }
            try { if ((Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8099/health" -TimeoutSec 5).StatusCode -eq 200) { $ok = $true; break } } catch {}
        }
        if ($ok) {
            & curl.exe -s --fail --max-time 1200 -F "file=@$wav" -F "response_format=json" http://127.0.0.1:8099/inference | Out-Null
            if ($LASTEXITCODE -eq 0) { Write-Host "whisper.cpp pronto sulla scheda." } else { $ok = $false }
        }
        if (-not $wp.HasExited) { Stop-Process -Id $wp.Id -Force }
        Remove-Item -LiteralPath $wav -Force -ErrorAction SilentlyContinue
        if (-not $ok) { Write-Warning "whisper.cpp non ha risposto: rilanciare con -RiscaldaWhisper; se ancora no, dirlo a Claude." }
    }
}

if ($StartNow) {  # stopped first: a running llama-swap would keep the old config (and the old engine)
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Get-Process -Name llama-server, whisper-server, llama-swap -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Start-ScheduledTask -TaskName $TaskName
    Start-Sleep -Seconds 3
    try {
        $h = Invoke-WebRequest -UseBasicParsing -Uri "http://$Listen/health" -TimeoutSec 5
        Write-Host "llama-swap risponde: $($h.Content)"
    } catch { Write-Warning "llama-swap non risponde ancora su http://$Listen/health: $($_.Exception.Message)" }
}
