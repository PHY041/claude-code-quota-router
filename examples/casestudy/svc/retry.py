"""HTTP client with retry/backoff."""
import time

from .config import MAX_RETRIES, REQUEST_TIMEOUT_S


def fetch_with_retry(client, url):
    last_exc = None
    for attempt in range(MAX_RETRIES):
        try:
            return client.get(url, timeout=REQUEST_TIMEOUT_S)
        except TimeoutError as exc:
            last_exc = exc
            time.sleep(2 ** attempt)
    raise last_exc


def parse_config(raw):
    out = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip()
    return out
