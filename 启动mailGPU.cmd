@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
title MAIL-GPU
pushd "%~dp0" || goto :failed
if not exist "server.py" goto :incomplete
if not exist "static\index.html" goto :incomplete
if not exist "requirements.txt" goto :incomplete

echo 正在打开 MAIL-GPU 正式版 ...
set "PYEXE=.venv\Scripts\python.exe"
set "PYOPT="
if exist "%PYEXE%" goto :check
set "PYEXE=python.exe"
"%PYEXE%" -B -c "import sys;sys.exit(sys.version_info < (3,10))" >nul 2>&1
if not errorlevel 1 goto :check
set "PYEXE=py.exe"
set "PYOPT=-3"
"%PYEXE%" %PYOPT% -B -c "import sys;sys.exit(sys.version_info < (3,10))" >nul 2>&1
if not errorlevel 1 goto :check
set "PYOPT="
for %%P in ("%USERPROFILE%\anaconda3\python.exe" "%USERPROFILE%\miniconda3\python.exe" "%~d0\Anaconda3\python.exe" "D:\Anaconda3\python.exe") do if exist "%%~fP" set "PYEXE=%%~fP"

:check
"%PYEXE%" %PYOPT% -B -c "import sys;sys.exit(sys.version_info < (3,10))" >nul 2>&1
if errorlevel 1 goto :noPython
"%PYEXE%" %PYOPT% -B -c "import fastapi,uvicorn;from pydantic import BaseModel;assert hasattr(BaseModel,'model_validate')" >nul 2>&1
if not errorlevel 1 goto :run

echo 首次运行需要安装依赖，将使用本项目的 .venv 环境。
if exist ".venv\Scripts\python.exe" goto :install
"%PYEXE%" %PYOPT% -m venv .venv
if errorlevel 1 goto :failed
:install
set "PYEXE=.venv\Scripts\python.exe"
set "PYOPT="
"%PYEXE%" -m pip install -r requirements.txt
if errorlevel 1 goto :failed

:run
"%PYEXE%" %PYOPT% -B server.py --open
if errorlevel 1 goto :failed
popd
exit /b 0

:noPython
echo 未找到可用的 Python 3.10 或更高版本。请安装 Python 并加入 PATH。
goto :failed
:incomplete
echo 请先解压整个 mailGPU.zip，再从包含 server.py 的目录双击本文件。
:failed
echo 启动失败，请查看上面的提示和 README.md。
pause
exit /b 1
