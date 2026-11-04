"""Step 4: Sen1Floods11 flood-extent extraction + evaluation + PostGIS integration."""
import _bootstrap  # noqa: F401
import json

from backend.services.pipeline import satellite

r = satellite()
print(json.dumps({k: v for k, v in r.items() if k != "evaluation"}, indent=2, default=str))
print("Evaluation report: results/models/sen1floods11/evaluation.json")
