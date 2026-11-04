@echo off
REM Urban Flood Intelligence - Windows local launcher.
REM Databases run in Docker; Python API + dashboard run locally in a virtual environment.
setlocal
cd /d %~dp0
if not exist .env (
  copy .env.example .env >nul
  echo Created .env from .env.example. Edit DATA_ROOT and passwords, then re-run start.bat
  exit /b 1
)
where docker >nul 2>nul || (echo Docker Desktop not found. Install it or run the four databases yourself. & exit /b 1)
if not exist .venv (
  py -3.12 -m venv .venv || python -m venv .venv
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip >nul
pip install -r requirements.txt || exit /b 1
docker compose up -d postgres mongodb influxdb neo4j || exit /b 1
echo Waiting for databases to become healthy...
timeout /t 25 /nobreak >nul
python scripts\discover_datasets.py
python scripts\initialize_databases.py
start "UFI API" cmd /k ".venv\Scripts\activate.bat && uvicorn backend.main:app --port 8000"
timeout /t 5 /nobreak >nul
start "UFI Dashboard" cmd /k ".venv\Scripts\activate.bat && set API_BASE_URL=http://localhost:8000 && streamlit run frontend\dashboard.py"
echo.
echo API:        http://localhost:8000/docs
echo Dashboard:  http://localhost:8501
echo Run the pipeline from the dashboard (System Administration) or: python scripts\ingest_all.py
endlocal
