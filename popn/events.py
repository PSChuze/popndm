"""events.jsonl: one JSON line per connection event, shared by every session.

Rotated at MAX_BYTES (events.jsonl.1 is the newest old file, KEEP of them stay). A line that
cannot be written (full disk, no file descriptors) is lost, never raised: a log must not cost
a player the connection.
"""
import json
import os
import threading

MAX_BYTES = 50 << 20
KEEP = 3
_lock = threading.Lock()


def write(path, rec):
    line = json.dumps(rec) + "\n"
    with _lock:
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
                size = fh.tell()
            if size > MAX_BYTES:
                for n in range(KEEP, 0, -1):
                    old = path if n == 1 else f"{path}.{n - 1}"
                    if os.path.exists(old):
                        os.replace(old, f"{path}.{n}")
        except OSError:
            pass


def tail(path, size):
    """The last `size` bytes as whole lines, reaching into the newest rotated file."""
    raw = b""
    for p in (path, path + ".1"):
        try:
            with open(p, "rb") as fh:
                end = fh.seek(0, 2)
                start = max(0, end - (size - len(raw)))
                fh.seek(start)
                part = fh.read()
        except OSError:
            continue
        if start:
            part = part.partition(b"\n")[2]      # the first line is cut
        raw = part + raw
        if start:
            break
    return raw.split(b"\n")
