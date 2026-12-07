@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
where py >nul 2>nul && (
  py -3 "%SCRIPT_DIR%usage_dashboard.py" %*
  exit /b %ERRORLEVEL%
)
where python >nul 2>nul && (
  python "%SCRIPT_DIR%usage_dashboard.py" %*
  exit /b %ERRORLEVEL%
)
python3 "%SCRIPT_DIR%usage_dashboard.py" %*
