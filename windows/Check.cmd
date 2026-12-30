@echo off
powershell.exe -NoProfile -Command "try { $r=Invoke-RestMethod -Uri http://127.0.0.1:8000/health -TimeoutSec 5; Write-Host $r.status } catch { Write-Host 'Server unavailable. Check data\logs\server.log' }"
pause
