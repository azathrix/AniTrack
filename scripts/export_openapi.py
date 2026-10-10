"""Generate the schema without starting a server or touching a user database."""
import json
from pathlib import Path

from app.main import app

target = Path(__file__).resolve().parent.parent / "backend" / "openapi.json"
target.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(target)
