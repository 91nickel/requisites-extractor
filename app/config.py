"""Filesystem locations and process-wide service settings."""

import os
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROMPT_DIR = PACKAGE_DIR / "prompts"
STATIC_DIR = PACKAGE_DIR / "static"

TOKEN = os.environ.get("CONTRACT_SERVICE_TOKEN", "")
SANDBOX_MODE = os.environ.get("SANDBOX_MODE") == "1"
