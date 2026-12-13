# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
import os
import secrets
from pathlib import Path

DATA_DIR = Path(os.getenv("APP_DATA_DIR", "./data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "dpa.sqlite3"
VERSION = "0.4.0"


def _load_secret() -> str:
    """Use APP_SECRET_KEY when set; otherwise create a random key once and keep it in the
    data volume, so a fresh install works without editing any file."""
    env = os.getenv("APP_SECRET_KEY", "").strip()
    if env and env != "replace-with-a-long-random-secret":
        return env
    key_file = DATA_DIR / "secret.key"
    if key_file.exists():
        return key_file.read_text(encoding="utf-8").strip()
    key = secrets.token_urlsafe(48)
    key_file.write_text(key, encoding="utf-8")
    try:
        key_file.chmod(0o600)
    except OSError:
        pass
    return key


SECRET_KEY = _load_secret()
CORS_ORIGINS = [x.strip() for x in os.getenv("APP_CORS_ORIGINS", "http://localhost:5173").split(",") if x.strip()]

# Collection defaults (each server can override its interval in the UI).
DEFAULT_COLLECT_INTERVAL_SEC = int(os.getenv("APP_COLLECT_INTERVAL_SEC", "60"))
SCHEMA_REFRESH_HOURS = float(os.getenv("APP_SCHEMA_REFRESH_HOURS", "6"))
AUTO_ADVISE_HOURS = float(os.getenv("APP_AUTO_ADVISE_HOURS", "24"))
DEFAULT_RETENTION_DAYS = int(os.getenv("APP_RETENTION_DAYS", "14"))
SCHEDULER_ENABLED = os.getenv("APP_SCHEDULER", "on").lower() not in ("0", "off", "false", "no")

# Deployment: "standard" (download / Docker), "aws-ami" (AWS Marketplace EC2 image) or
# "aws-container" (AWS Marketplace container on ECS/EKS). The AWS builds set this themselves.
DEPLOYMENT = os.getenv("DPA_DEPLOYMENT", "standard").strip().lower()
# First-run protection: the first administrator must enter this code. Set APP_SETUP_CODE to
# choose one, or APP_REQUIRE_SETUP_CODE=1 to have one generated and printed in the log. AWS
# images always require one (the EC2 instance ID on AMIs, a logged code in containers).
SETUP_CODE = os.getenv("APP_SETUP_CODE", "").strip()
REQUIRE_SETUP_CODE = os.getenv("APP_REQUIRE_SETUP_CODE", "").lower() in ("1", "true", "yes", "on") or DEPLOYMENT.startswith("aws")
# AWS Marketplace paid container products: product code and public key version for RegisterUsage.
AWS_PRODUCT_CODE = os.getenv("AWS_MARKETPLACE_PRODUCT_CODE", "").strip()
AWS_PUBLIC_KEY_VERSION = int(os.getenv("AWS_MARKETPLACE_PUBLIC_KEY_VERSION", "1"))

# Optional AI defaults. Users normally enter their own key in Settings; these environment
# values are used only when nothing has been saved there.
AI_API_KEY = os.getenv("OPENAI_API_KEY", "")
AI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
AI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
