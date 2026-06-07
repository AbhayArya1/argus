"""One-time DB initialisation script. Run before starting the server."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.db import init_db

if __name__ == "__main__":
    init_db()
    print("DB initialised successfully.")
