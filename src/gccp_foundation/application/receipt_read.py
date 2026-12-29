"""Wait only for one already-dispatched command's receipt; never execute any operation."""
import json
import time


def read_result(path, deadline):
    delay = 0.015
    while True:
        try:
            text = path.read_text(encoding='utf-8')
        except (FileNotFoundError, PermissionError) as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Original result unavailable; no repeat') from exc
            time.sleep(min(delay, remaining))
            delay = min(delay*1.5, .2)
            continue
        return json.loads(text)
