"""Shared helpers: token estimation, output metering, workspace paths."""
import hashlib
import json
import math
import os
import sys
import time

WORKDIR_NAME = ".mailbatch"

# Running count of characters this CLI has surfaced to the model (stdout).
# Used by `mb savings` to report how little the model actually had to read.
_EMITTED_CHARS = 0


def est_tokens(text) -> int:
    """Cheap token estimate (~4 chars/token). Good enough for budgeting."""
    if text is None:
        return 0
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    return int(math.ceil(len(text) / 4.0))


def emit(text="", store=None):
    """Print to stdout and meter it as 'tokens shown to the model'."""
    global _EMITTED_CHARS
    s = str(text)
    sys.stdout.write(s + "\n")
    _EMITTED_CHARS += len(s) + 1
    if store is not None:
        try:
            store.add_meter(len(s) + 1)
        except Exception:  # metering must never break a command
            pass


def short_id(email: str) -> str:
    return hashlib.sha1(email.strip().lower().encode()).hexdigest()[:8]


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def today_utc() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def resolve_dir(arg=None) -> str:
    d = arg or os.environ.get("MB_DIR") or os.path.join(os.getcwd(), WORKDIR_NAME)
    return os.path.abspath(d)


def load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)
