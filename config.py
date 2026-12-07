import os
from datetime import datetime, timezone, timedelta

WIB = timezone(timedelta(hours=7))

GARINC_BASE_URL = os.getenv("GARINC_BASE_URL", "https://garinc.my.id/v1").rstrip("/")
GARINC_API_KEY = os.getenv("GARINC_API_KEY", "").strip()
AI_MODEL = os.getenv("AI_MODEL", "gpt-6.1-luna").strip()

STATE_FILE = os.getenv("STATE_FILE", "state.json").strip()
DEFAULT_PRIVACY = os.getenv("DEFAULT_PRIVACY", "private").strip()
MIN_CLIP_SEC = int(os.getenv("MIN_CLIP_SEC", "60"))
MAX_CLIP_SEC = int(os.getenv("MAX_CLIP_SEC", "90"))

# OAuth2 / Session Cookie dari GitHub Secrets (bukan username/password sosmed)
YT_CLIENT_ID = os.getenv("YT_CLIENT_ID", "").strip()
YT_CLIENT_SECRET = os.getenv("YT_CLIENT_SECRET", "").strip()
YT_REFRESH_TOKEN = os.getenv("YT_REFRESH_TOKEN", "").strip()
TIKTOK_SESSION_ID = os.getenv("TIKTOK_SESSION_ID", "").strip()


def now_wib_iso() -> str:
    return datetime.now(WIB).isoformat(timespec="seconds")
