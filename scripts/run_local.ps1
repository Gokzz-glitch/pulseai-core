<#
 Run PULSEAI on Windows 11 without Docker (WSL2 users can use scripts/run_local.sh instead).
   powershell -ExecutionPolicy Bypass -File scripts\run_local.ps1 [-Check] [-Smoke] [-ApiPort 8000] [-UiPort 8080] [-Mode development]
 Same layout as run_local.sh: .venv-local, throwaway user "demo" (password in .local-run\credentials.txt),
 dashboard built with npm into .local-run\dist, one uvicorn worker, static dashboard server, both on
 127.0.0.1. Ctrl-C stops both. NOT verified on Windows when it was written (no PowerShell available).
#>
param([switch]$Check, [switch]$Smoke, [string]$Mode = "development", [int]$ApiPort = 8000, [int]$UiPort = 8080,
      [string]$StateDir = "", [int]$TimeoutSeconds = 90)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
if (-not $StateDir) { $StateDir = Join-Path $Root ".local-run" }
if ($Mode -notin @("development", "production")) { throw "-Mode must be development or production" }

function Find-Python {
  foreach ($c in @("py -3.12", "py -3.11", "py -3.10", "python3", "python")) {
    $parts = $c.Split(" ")
    if (Get-Command $parts[0] -ErrorAction SilentlyContinue) {
      & $parts[0] $parts[1..($parts.Length)] -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" 2>$null
      if ($LASTEXITCODE -eq 0) { return $c }
    }
  }
  throw "Python 3.10 or newer not found"
}
function Free-Port([int]$start, [int]$skip = 0) {
  for ($p = $start; $p -lt $start + 100; $p++) {
    if ($p -eq $skip) { continue }
    $l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $p)
    try { $l.Start(); $l.Stop(); return $p } catch { }
  }
  throw "no free port near $start"
}
$py = Find-Python
$ApiPort = Free-Port $ApiPort; $UiPort = Free-Port $UiPort $ApiPort
$ApiUrl = "http://127.0.0.1:$ApiPort"; $UiUrl = "http://127.0.0.1:$UiPort"
$Venv = Join-Path $Root ".venv-local"; $Dist = Join-Path $StateDir "dist"
if ($Check) {
  "run_local.ps1 -Check (dry run, nothing is created)`n  python  $py`n  backend $ApiUrl`n  dashboard $UiUrl (built into $Dist)`n  state   $StateDir`nOK"
  exit 0
}
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw "node/npm not found (install Node 20.19 or newer)" }
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
$vpy = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $vpy)) { $p = $py.Split(" "); & $p[0] $p[1..($p.Length)] -m venv $Venv }
& $vpy -m pip install -q -r (Join-Path $Root "backend\requirements.txt")
function New-Secret { & $vpy -c "import secrets; print(secrets.token_urlsafe(48))" }
$tokenFile = Join-Path $StateDir "token_secret"; if (-not (Test-Path $tokenFile)) { New-Secret | Set-Content -NoNewline $tokenFile }
$idFile = Join-Path $StateDir "id_key"; if (-not (Test-Path $idFile)) { New-Secret | Set-Content -NoNewline $idFile }
$users = Join-Path $StateDir "users.json"; $cred = Join-Path $StateDir "credentials.txt"
if (-not (Test-Path $users)) {
  $pw = (& $vpy -c "import secrets; print(secrets.token_urlsafe(12))").Trim()
  $pw | & $vpy (Join-Path $Root "scripts\pulseai_users.py") --file $users add demo --role operator --password-stdin | Out-Null
  "username=demo`npassword=$pw" | Set-Content $cred
  icacls $cred /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
}
Push-Location (Join-Path $Root "frontend")
try {
  if (-not (Test-Path "node_modules")) { npm ci --no-audit --no-fund }
  $env:VITE_BACKEND_URL = $ApiUrl
  npm run build -- --outDir $Dist --emptyOutDir
} finally { Pop-Location }
$env:PULSEAI_DEPLOYMENT_ENV = $Mode; $env:PULSEAI_USERS_FILE = $users
$env:PULSEAI_TOKEN_SECRET = (Get-Content $tokenFile -Raw); $env:PULSEAI_ID_KEY = (Get-Content $idFile -Raw)
$env:CORS_ALLOW_ORIGINS = "$UiUrl,http://localhost:$UiPort"
$env:PULSEAI_AUDIT_LOG_PATH = Join-Path $StateDir "audit\pulseai_audit.log"
$env:PULSEAI_CONSENT_LEDGER_PATH = Join-Path $StateDir "consent\consent_ledger.jsonl"
$backend = Start-Process -PassThru -NoNewWindow -WorkingDirectory (Join-Path $Root "backend") -FilePath $vpy `
  -ArgumentList @("-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", $ApiPort, "--workers", "1", "--no-server-header") `
  -RedirectStandardOutput (Join-Path $StateDir "backend.log") -RedirectStandardError (Join-Path $StateDir "backend.err.log")
$static = Start-Process -PassThru -NoNewWindow -FilePath $vpy `
  -ArgumentList @((Join-Path $Root "scripts\demo\static_server.py"), "--root", $Dist, "--port", $UiPort) `
  -RedirectStandardOutput (Join-Path $StateDir "dashboard.log") -RedirectStandardError (Join-Path $StateDir "dashboard.err.log")
try {
  foreach ($url in @("$ApiUrl/health", "$UiUrl/")) {
    $ok = $false
    for ($i = 0; $i -lt $TimeoutSeconds -and -not $ok; $i++) {
      try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 $url | Out-Null; $ok = $true } catch { Start-Sleep 1 }
    }
    if (-not $ok) { throw "$url not healthy after $TimeoutSeconds s (see $StateDir\backend.err.log)" }
  }
  "PULSEAI ($Mode) is up: dashboard $UiUrl  backend $ApiUrl`nsign in with the user and password in $cred"
  if ($Smoke) { "smoke test passed; stopping"; return }
  "Ctrl-C stops both."
  while (-not $backend.HasExited -and -not $static.HasExited) { Start-Sleep 2 }
} finally {
  foreach ($p in @($backend, $static)) { if ($p -and -not $p.HasExited) { Stop-Process -Id $p.Id -Force } }
}
