@echo off
cd /d "%~dp0"

echo ========================================================
echo  1151 SE Project - Service Launcher (Pure Python Full-Stack)
echo ========================================================

:: 1. Check .env file
if not exist ".env" (
    echo   [WARNING] .env file not found!
    echo             Please configure DATABASE_URL in .env before continuing.
    pause
    exit /b 1
)

:: 2. Check PostgreSQL service (skip when using Neon / remote PostgreSQL)
echo [1/3] Checking database mode...
findstr /I "127.0.0.1 localhost" ".env" | findstr /I "DATABASE_URL" >nul
if %ERRORLEVEL% equ 0 (
    echo   [INFO] Local PostgreSQL detected. Checking postgresql-x64-17 service...
    sc query postgresql-x64-17 2>nul | find "RUNNING" >nul
    if %ERRORLEVEL% equ 0 (
        echo   [OK] PostgreSQL service postgresql-x64-17 is running.
    ) else (
        echo   [INFO] Trying to start postgresql-x64-17 service...
        net start postgresql-x64-17 2>nul
        if %ERRORLEVEL% neq 0 (
            echo   [NOTE] If PostgreSQL runs under another service name, please ensure it is running.
        )
    )
) else (
    echo   [OK] Remote PostgreSQL (Neon) configured in .env; skipping local service check.
)

:: Locate Python command
set "PYTHON_CMD=python"
if exist ".venv\Scripts\python.exe" (
    set "PYTHON_CMD=%~dp0.venv\Scripts\python.exe"
)

:: 3. Initialize database tables and migrations
echo [2/3] Initializing database tables and seed data...
"%PYTHON_CMD%" api/manage.py init

:: 4. Start FastAPI Full-Stack SSR Application on port 8000
echo [3/3] Starting FastAPI Full-Stack Application on port 8000...
start "1151 SE Full-Stack App" cmd /k ""%PYTHON_CMD%" -m uvicorn app.main:app --app-dir api --host 127.0.0.1 --port 8000 --reload"

echo ========================================================
echo  FastAPI Application is running!
echo  - Web Application: http://127.0.0.1:8000
echo  - API Documentation: http://127.0.0.1:8000/docs
echo ========================================================
pause
