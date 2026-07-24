@echo off
setlocal

cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Install Python 3.11 or newer from https://www.python.org/downloads/windows/
  pause
  exit /b 1
)

if exist ".venv-build" (
  echo Removing previous build environment...
  rmdir /s /q ".venv-build"
)

if exist "build" rmdir /s /q "build"
if exist "dist" rmdir /s /q "dist"
if exist "Payroll Converter.spec" del "Payroll Converter.spec"

py -3 -m venv .venv-build
if errorlevel 1 (
  echo Failed to create the build virtual environment.
  pause
  exit /b 1
)

call .venv-build\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m pip install pyinstaller

python -m pytest
if errorlevel 1 (
  echo Tests failed. The executable was not built.
  pause
  exit /b 1
)

pyinstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --name "Payroll Converter" ^
  --add-data "app.py;." ^
  --add-data "views;views" ^
  --add-data "config;config" ^
  --add-data "payroll_converter;payroll_converter" ^
  --collect-all streamlit ^
  --collect-all altair ^
  --collect-all pyarrow ^
  --collect-all pandas ^
  --hidden-import openpyxl.cell._writer ^
  launcher.py

if errorlevel 1 (
  echo Build failed.
  pause
  exit /b 1
)

echo.
echo Build complete:
echo dist\Payroll Converter.exe
echo.
echo Copy the EXE to the payroll admin's Windows laptop and run it.
pause
