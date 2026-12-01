@echo off
chcp 65001 >nul
setlocal

echo ============================================================
echo   Travel RAG - One-click startup
echo ============================================================
echo.

echo [1/3] Starting dependency containers (Milvus / MinIO / MongoDB / etcd / Attu) ...
cd /d G:\docker_container\shopkeeper_brain\server
if errorlevel 1 (
  echo [ERROR] Cannot enter compose directory. Please check the path.
  pause
  exit /b 1
)
docker compose up -d
if errorlevel 1 (
  echo [ERROR] Container startup failed. Is Docker Desktop running?
  pause
  exit /b 1
)

echo.
echo [2/3] Waiting for containers to become ready (~20s) ...
timeout /t 20 /nobreak >nul
docker compose ps

echo.
echo [3/3] Starting backend service ...
cd /d G:\coder\git\project\rag-training\RAG-Training-Project\travel\project
if errorlevel 1 (
  echo [ERROR] Cannot enter project directory. Please check the path.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\activate.bat" (
  echo [ERROR] Missing virtualenv: .venv\Scripts\activate.bat
  pause
  exit /b 1
)
call .venv\Scripts\activate.bat

echo.
echo ============================================================
echo   Backend starting. Open in browser:
echo     http://localhost:8000/front/    Web console
echo     http://localhost:8000/docs      API docs
echo   Close this window to stop the backend.
echo ============================================================
echo.

python -m uvicorn main:app --host 0.0.0.0 --port 8000

endlocal
pause
