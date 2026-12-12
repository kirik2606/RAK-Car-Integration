"""Shared build-time provider identity; not a confidential runtime vault."""
import json
from pathlib import Path
import re

CONFIG_PATH = Path(__file__).with_name("rak_provider_config.json")


def load_provider_config():
    """Fail closed on missing/malformed configuration; never return it in diagnostics."""
    try:
        if CONFIG_PATH.stat().st_size > 16384:
            return {}
        value = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            return {}
        result = {}
        for name in ("STARLINE_APP_ID", "STARLINE_APP_SECRET", "ZONT_CLIENT_EMAIL"):
            item = value.get(name)
            if isinstance(item, str) and 0 < len(item) <= 1024 and all(33 <= ord(c) <= 126 for c in item):
                result[name] = item
        email = result.get("ZONT_CLIENT_EMAIL", "")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            result.pop("ZONT_CLIENT_EMAIL", None)
        return result
    except (OSError, ValueError, UnicodeError):
        return {}
