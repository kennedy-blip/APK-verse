@echo off
rem Stop APKverse: ask the emulator to quit gracefully, then stop the hub.
rem (The hub normally keeps running hidden when started via APKverse.vbs.)
powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-RestMethod -Method Post -Uri http://localhost:8799/api/emulator/stop -TimeoutSec 5 | Out-Null } catch {}"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = (Get-NetTCPConnection -LocalPort 8799 -State Listen -ErrorAction SilentlyContinue).OwningProcess | Select-Object -Unique; foreach ($id in $p) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }"
echo APKverse stopped.
pause
