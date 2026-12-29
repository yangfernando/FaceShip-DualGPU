@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if "%~1"=="" echo FaceShip-mGPU native dual-GPU renderer - loading default play profile. Please wait for startup and shader compilation.
python -B -X utf8 "tools\p61\run.py" --profile %*
set "mgpu_status=%errorlevel%"
if not "%mgpu_status%"=="0" (
    echo FaceShip-mGPU stopped with exit code %mgpu_status%. See README.md and runs for details.
    if "%~1"=="" pause
)
popd
exit /b %mgpu_status%
