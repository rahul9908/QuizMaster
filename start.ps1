# The Quizmaster: one command to run it on Windows (needs only Docker Desktop).
#   .\start.ps1          build and start, then open the app
#   .\start.ps1 stop     stop it (your quizzes are kept)
#   .\start.ps1 reset    stop it and delete all data
#   .\start.ps1 logs     follow the logs
#   .\start.ps1 test     run the test suite in Docker
param([string]$Command = "start")
# "Continue", not "Stop": Windows PowerShell 5.1 treats any warning a native command writes to stderr (Docker
# often prints some) as a fatal error under "Stop". Failures are caught by the $LASTEXITCODE checks instead.
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot

function Fail($msg) { Write-Host "Error: $msg" -ForegroundColor Red; exit 1 }

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Fail "Docker is not installed. Get Docker Desktop from https://docs.docker.com/get-docker/" }
docker info *> $null
if ($LASTEXITCODE -ne 0) { Fail "Docker is installed but not running. Start Docker Desktop, wait until it says 'running', then run this again." }
docker compose version *> $null
if ($LASTEXITCODE -ne 0) { Fail "Docker Compose v2 is missing. Update Docker Desktop (Compose v2.24 or newer)." }

switch ($Command) {
  "stop"  { docker compose down; Write-Host "Stopped. Your quizzes are kept."; exit 0 }
  "reset" { docker compose down -v; Write-Host "Stopped and all data deleted."; exit 0 }
  "logs"  { docker compose logs -f; exit $LASTEXITCODE }
  "test"  { docker compose build backend; if ($LASTEXITCODE -eq 0) { docker compose run --rm --no-deps backend python -m pytest -q }; exit $LASTEXITCODE }
  "start" { }
  default { Fail "unknown command '$Command' (use: start, stop, reset, logs, test)" }
}

if (-not (Test-Path ".env")) {
  Copy-Item ".env.example" ".env"
  Write-Host "Created .env from .env.example (no keys yet: demo mode). Add your keys there any time, then run .\start.ps1 again."
}

$port = "8080"
$line = Select-String -Path ".env" -Pattern '^PORT=(.+)$' | Select-Object -Last 1
if ($line) { $port = $line.Matches[0].Groups[1].Value.Trim().Trim('"') }
$env:PORT = $port
$url = "http://localhost:$port"

Write-Host "Building and starting The Quizmaster (the first time takes a few minutes)..."
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { Fail "docker compose could not start the app. See the messages above." }

Write-Host "Waiting for the app to be ready..."
$ready = $false
for ($i = 0; $i -lt 90; $i++) {
  try { Invoke-WebRequest -Uri "$url/api/health" -UseBasicParsing -TimeoutSec 3 | Out-Null; $ready = $true; break } catch { Start-Sleep -Seconds 2 }
}
if (-not $ready) { docker compose ps; Fail "the app did not become ready in 3 minutes. See: .\start.ps1 logs" }

Write-Host ""
Write-Host "The Quizmaster is running at $url" -ForegroundColor Green
Write-Host "Stop it with: .\start.ps1 stop"
Start-Process $url
