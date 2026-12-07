@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
where py >nul 2>nul && (
  py -3 "%SCRIPT_DIR%statusline.py"
  exit /b 0
)
where python >nul 2>nul && (
  python "%SCRIPT_DIR%statusline.py"
  exit /b 0
)
python3 "%SCRIPT_DIR%statusline.py"
exit /b 0
