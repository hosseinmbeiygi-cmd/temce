@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" scripts\run_ingestion_manager.py %*
) else (
  py -3 scripts\run_ingestion_manager.py %*
)
exit /b %errorlevel%
