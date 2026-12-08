@echo off
setlocal
set "CI_MODE="
if /I "%~1"=="--ci" set "CI_MODE=1"
pushd "%~dp0.." || goto :directory_error

for %%F in ("windows\MAX_Bridge.pyw" "windows\max_forwarder.py" "icons\AppIcon.ico") do (
    if not exist "%%~F" (
        echo Missing project file %%~F
        goto :failed
    )
)

set "BUILD_DIR=%CD%\build\.windows-build"
set "BUILD_PYTHON=%BUILD_DIR%\venv\Scripts\python.exe"
if not exist "%BUILD_PYTHON%" (
    echo Preparing the Python build environment...
    python -c "import venv" >nul 2>&1
    if errorlevel 1 (
        py -m venv "%BUILD_DIR%\venv" || goto :failed
    ) else (
        python -m venv "%BUILD_DIR%\venv" || goto :failed
    )
)

echo Installing PyInstaller...
"%BUILD_PYTHON%" -m pip --disable-pip-version-check install "pyinstaller>=6.16,<7" || goto :failed

echo Building MAX_Bridge...
"%BUILD_PYTHON%" -m PyInstaller --noconfirm --onefile --windowed --noupx ^
    --name "MAX_Bridge" --icon "%CD%\icons\AppIcon.ico" --add-data "%CD%\icons\AppIcon.ico:." ^
    --workpath "%BUILD_DIR%\work" --specpath "%BUILD_DIR%" --distpath "%CD%\build\dist" ^
    "%CD%\windows\MAX_Bridge.pyw" || goto :failed

echo.
echo Ready: "%CD%\build\dist\MAX_Bridge.exe"
popd
if not defined CI_MODE pause
exit /b 0

:failed
echo.
echo Build failed. See the error above.
popd
if not defined CI_MODE pause
exit /b 1

:directory_error
echo Could not open the project folder.
if not defined CI_MODE pause
exit /b 1
