# Instalacja i uruchomienie Second Brain jednym poleceniem (Windows / PowerShell).
#
#   .\start.ps1              – instaluje (jeśli trzeba) i startuje na porcie 8765
#   .\start.ps1 -Port 9000   – inny port
#   .\start.ps1 -Test        – tylko uruchomienie testów
#
# Jeśli PowerShell zablokuje skrypt, uruchom raz:
#   Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass

param(
    [int]$Port = 8765,
    [switch]$Test
)

$ErrorActionPreference = "Stop"

$ProjectDir = $PSScriptRoot
$RootDir    = Split-Path $ProjectDir -Parent
$Venv       = Join-Path $RootDir ".venv"
$VenvPython = Join-Path $Venv "Scripts\python.exe"
$VenvPip    = Join-Path $Venv "Scripts\pip.exe"
$Stamp      = Join-Path $Venv ".second-brain-deps"

function Info($msg) { Write-Host "> $msg" -ForegroundColor Cyan }
function Ok($msg)   { Write-Host "OK $msg" -ForegroundColor Green }
function Fail($msg) { Write-Host "!! $msg" -ForegroundColor Red; exit 1 }

# --------------------------------------------------------------- 1. Python
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { $python = Get-Command py -ErrorAction SilentlyContinue }
if (-not $python) { Fail "Potrzebny Python 3.10+ (https://python.org). Zaznacz 'Add to PATH' przy instalacji." }

$version = & $python.Source -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$version -lt [version]"3.10") { Fail "Wykryto Python $version, wymagany 3.10+" }
Ok "Python $version"

# ------------------------------------------------------ 2. venv + zależności
if (-not (Test-Path $Venv)) {
    Info "Tworzę środowisko wirtualne w $Venv"
    & $python.Source -m venv $Venv
}

$requirements = Join-Path $ProjectDir "requirements.txt"
$needsInstall = -not (Test-Path $Stamp) -or
                ((Get-Item $requirements).LastWriteTime -gt (Get-Item $Stamp).LastWriteTime)

if ($needsInstall) {
    Info "Instaluję zależności…"
    & $VenvPip install --quiet --upgrade pip
    & $VenvPip install --quiet -r $requirements
    if ($LASTEXITCODE -ne 0) { Fail "Instalacja zależności nie powiodła się" }
    New-Item -ItemType File -Path $Stamp -Force | Out-Null
    Ok "Zależności zainstalowane"
} else {
    Ok "Zależności aktualne"
}

# ------------------------------------------------------------------ 3. testy
if ($Test) {
    Info "Uruchamiam testy…"
    & $VenvPython -m pytest (Join-Path $ProjectDir "tests") -q
    exit $LASTEXITCODE
}

# --------------------------------------------------------------- 4. wolny port
$busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($busy) { Fail "Port $Port jest zajęty. Uruchom: .\start.ps1 -Port 8766" }

# ------------------------------------------------------------- 5. uruchomienie
$url = "http://127.0.0.1:$Port"
Info "Startuję Second Brain na $url  (Ctrl+C kończy)"

Start-Job -ScriptBlock {
    param($url)
    for ($i = 0; $i -lt 40; $i++) {
        try {
            Invoke-WebRequest -Uri "$url/api/health" -UseBasicParsing -TimeoutSec 2 | Out-Null
            Start-Process $url
            break
        } catch { Start-Sleep -Milliseconds 500 }
    }
} -ArgumentList $url | Out-Null

Push-Location $ProjectDir
$env:SECOND_BRAIN_PORT = $Port
& $VenvPython -m backend.app
Pop-Location
