#!/usr/bin/env bash
# Urban Flood Intelligence - Linux/macOS launcher (databases in Docker, Python locally).
set -euo pipefail
cd "$(dirname "$0")"
[ -f .env ] || { cp .env.example .env; echo "Created .env - edit DATA_ROOT and passwords, then re-run."; exit 1; }
command -v docker >/dev/null || { echo "docker not found"; exit 1; }
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
docker compose up -d postgres mongodb influxdb neo4j
echo "Waiting for databases..."; sleep 25
python scripts/discover_datasets.py
python scripts/initialize_databases.py
uvicorn backend.main:app --port 8000 &
sleep 4
API_BASE_URL=http://localhost:8000 streamlit run frontend/dashboard.py
