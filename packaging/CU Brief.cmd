@echo off
setlocal
cd /d "%~dp0"
where uv.exe >nul 2>nul || (
  echo Install uv, then reopen CU Brief. See README.md.
  pause
  exit /b 1
)
uv sync --frozen --python 3.13 || (pause & exit /b 1)
set "CU_BRIEF_CLI=%CD%\.venv\Scripts\cu-brief.exe"
set "CU_BRIEF_DESKTOP=%CD%\cu-brief-desktop.exe"
"%CU_BRIEF_DESKTOP%" %*
exit /b %errorlevel%
