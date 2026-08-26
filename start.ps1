$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$pythonPath = Join-Path $projectRoot ".venv\Scripts\python.exe"
$launcherPath = Join-Path $projectRoot "scripts\start_web.py"

if (-not (Test-Path -LiteralPath $pythonPath)) {
    Write-Host "[ERROR] Virtual environment Python was not found:" -ForegroundColor Red
    Write-Host "        $pythonPath"
    Write-Host "Create the environment and install requirements first."
    Read-Host "Press Enter to close"
    exit 1
}

if (-not (Test-Path -LiteralPath $launcherPath)) {
    Write-Host "[ERROR] Web launcher was not found:" -ForegroundColor Red
    Write-Host "        $launcherPath"
    Read-Host "Press Enter to close"
    exit 1
}

Set-Location -LiteralPath $projectRoot

try {
    & $pythonPath $launcherPath @args
    $exitCode = $LASTEXITCODE
}
catch {
    Write-Host "[ERROR] Failed to start the web server." -ForegroundColor Red
    Write-Host $_.Exception.Message
    Read-Host "Press Enter to close"
    exit 1
}

if ($exitCode -ne 0) {
    Write-Host ""
    Write-Host "[ERROR] The web server stopped with exit code $exitCode." -ForegroundColor Red
    Write-Host "Check the messages above."
    Read-Host "Press Enter to close"
}

exit $exitCode
