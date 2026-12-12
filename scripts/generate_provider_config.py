"""Generate distribution-approved provider configuration without logging values."""
import argparse
import json
import os
from pathlib import Path
import re

parser = argparse.ArgumentParser()
parser.add_argument("output", type=Path)
args = parser.parse_args()
names = ("STARLINE_APP_ID", "STARLINE_APP_SECRET", "ZONT_CLIENT_EMAIL")
values = {name: os.environ.get(name, "") for name in names}
for name, value in values.items():
    if not (0 < len(value) <= 1024 and all(33 <= ord(c) <= 126 for c in value)):
        raise SystemExit("Missing or invalid build configuration: " + name)
if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", values["ZONT_CLIENT_EMAIL"]):
    raise SystemExit("Invalid ZONT_CLIENT_EMAIL")
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(values, ensure_ascii=True) + "\n", encoding="utf-8")
print("Provider configuration generated (values withheld)")
