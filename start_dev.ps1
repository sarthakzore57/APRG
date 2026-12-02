$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$AlembicExe = Join-Path $BackendDir ".venv\Scripts\alembic.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Error "Backend virtual environment not found at $VenvPython. Create it with: cd backend && py -3.12 -m venv .venv && .venv\Scripts\python.exe -m pip install -r requirements.txt"
}

if (-not (Test-Path (Join-Path $BackendDir ".env")) -and (Test-Path (Join-Path $BackendDir ".env.example"))) {
    Copy-Item (Join-Path $BackendDir ".env.example") (Join-Path $BackendDir ".env")
    Write-Host "Created backend\.env from backend\.env.example"
}

if (-not (Test-Path (Join-Path $FrontendDir ".env")) -and (Test-Path (Join-Path $FrontendDir ".env.example"))) {
    Copy-Item (Join-Path $FrontendDir ".env.example") (Join-Path $FrontendDir ".env")
    Write-Host "Created frontend\.env from frontend\.env.example"
}

Write-Host "Running database migrations..."
Push-Location $BackendDir
try {
    & $AlembicExe upgrade head
} finally {
    Pop-Location
}

$backendProc = $null
$frontendProc = $null

try {
    $backendUp = $false
    try {
        $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
        if ($resp.StatusCode -eq 200) { $backendUp = $true }
    } catch {}

    if (-not $backendUp) {
        Write-Host "Starting FastAPI backend on http://127.0.0.1:8000 ..."
        $backendProc = Start-Process -FilePath $VenvPython `
            -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000" `
            -WorkingDirectory $BackendDir `
            -PassThru `
            -NoNewWindow
    } else {
        Write-Host "Backend already running on http://127.0.0.1:8000"
    }

    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
            if ($resp.StatusCode -eq 200) {
                $ready = $true
                break
            }
        } catch {}
        Start-Sleep -Milliseconds 500
    }

    if (-not $ready) {
        Write-Error "Backend failed to respond on http://127.0.0.1:8000/health within 15 seconds."
    }

    Write-Host "Backend is ONLINE at http://127.0.0.1:8000"
    Write-Host "Starting Vite frontend on http://localhost:5173 ..."

    $npmCmd = (Get-Command npm.cmd -ErrorAction SilentlyContinue)?.Source
    if (-not $npmCmd) { $npmCmd = "npm" }

    $frontendProc = Start-Process -FilePath $npmCmd `
        -ArgumentList "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173" `
        -WorkingDirectory $FrontendDir `
        -PassThru `
        -NoNewWindow

    Write-Host ""
    Write-Host "Draftly is ready!"
    Write-Host "  Frontend: http://localhost:5173"
    Write-Host "  Backend:  http://localhost:8000"
    Write-Host "Press Ctrl+C to stop both servers."
    Write-Host ""

    while ($true) {
        if ($backendProc -and $backendProc.HasExited) {
            Write-Warning "Backend process exited with code $($backendProc.ExitCode)."
            break
        }
        if ($frontendProc -and $frontendProc.HasExited) {
            Write-Warning "Frontend process exited with code $($frontendProc.ExitCode)."
            break
        }
        Start-Sleep -Seconds 1
    }
} finally {
    if ($frontendProc -and -not $frontendProc.HasExited) {
        Stop-Process -Id $frontendProc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($backendProc -and -not $backendProc.HasExited) {
        Stop-Process -Id $backendProc.Id -Force -ErrorAction SilentlyContinue
    }
}
