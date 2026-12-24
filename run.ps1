# Start APKverse on this PC: http://localhost:8799
# NOTE: keep this file pure ASCII - Windows PowerShell 5.1 misreads UTF-8.
$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "First run - setting up (.venv + dependencies)..." -ForegroundColor Cyan
    & .\setup.ps1
}
& .\.venv\Scripts\python.exe -c "import fastapi, uvicorn" 2>$null
if ($LASTEXITCODE -ne 0) { & .\.venv\Scripts\python.exe -m pip install -r requirements.txt }

$url = "http://localhost:8799"
Write-Host ""
Write-Host "APKverse (private) -> $url" -ForegroundColor Green
Write-Host "Press Ctrl+C to stop."
Write-Host ""
Start-Job -ScriptBlock { Start-Sleep -Seconds 2; Start-Process $args[0] } -ArgumentList $url | Out-Null
& .\.venv\Scripts\python.exe -m uvicorn apkverse.main:app --host 127.0.0.1 --port 8799
