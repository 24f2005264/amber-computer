import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

RUNTIME_DIR = ROOT / "runtime"
SEED_PATH = ROOT / "data" / "seed_world.json"
DB_PATH = RUNTIME_DIR / "amber.db"

MODEL = os.getenv("AMBER_MODEL", "claude-opus-5-5")
EFFORT = os.getenv("AMBER_EFFORT", "medium")            # orchestrator reasoning depth
SPECIALIST_EFFORT = os.getenv("AMBER_SPECIALIST_EFFORT", "low")
MAX_STEPS_PER_RUN = int(os.getenv("AMBER_MAX_STEPS", "20"))
USE_FALLBACKS = os.getenv("AMBER_USE_FALLBACKS", "1") == "1"

RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
