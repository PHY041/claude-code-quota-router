"""Service configuration. Reads everything from the environment."""
import os

# --- planted, verifiable facts for the case study ---
DATABASE_URL = os.environ["SVC_DATABASE_URL"]
REDIS_URL = os.environ.get("SVC_REDIS_URL", "redis://localhost:6379/0")
MAX_RETRIES = int(os.environ.get("SVC_MAX_RETRIES", "3"))
REQUEST_TIMEOUT_S = float(os.environ.get("SVC_REQUEST_TIMEOUT_S", "8.0"))
JWT_SECRET = os.environ["SVC_JWT_SECRET"]
LOG_LEVEL = os.environ.get("SVC_LOG_LEVEL", "INFO")
FEATURE_NEW_BILLING = os.environ.get("SVC_FEATURE_NEW_BILLING", "false") == "true"
