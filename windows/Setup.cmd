@echo off
setlocal
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  py -3.13 -m venv .venv || goto fail
)
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
".venv\Scripts\python.exe" -X utf8 windows\initialize.py || goto fail
".venv\Scripts\python.exe" -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(channel='chrome',headless=True,chromium_sandbox=True); print('Chrome OK',b.version); b.close(); p.stop()" || goto fail
echo Setup OK. Run Start.cmd or register the startup task.
pause
exit /b 0
:fail
echo Setup failed. Check Python 3.13, Chrome and network.
pause
exit /b 1
