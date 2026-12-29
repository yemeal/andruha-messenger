"""Вычисляет p75 по обезличенным записям Caddy в потоке JSON Lines."""

import json
import re
import sys
from collections import defaultdict
from math import ceil

SAMPLE = re.compile(
    r"([a-zA-Z0-9_-]{8})/(mobile|desktop)/(home|auth|app)"
    r"((?:/(?:-|[0-9]{1,6})){5})"
)
NAMES = ("TTFB", "LCP", "CLS", "INP", "CHATS")


def summarize(lines):
    """Сгруппировать только успешные образцы. Пропуски не равны нулю."""
    groups = defaultdict(list)
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("status") != 204:
            continue
        raw = event.get("vitals")
        match = SAMPLE.fullmatch(raw) if isinstance(raw, str) else None
        if not match:
            continue
        build, device, page, fields = match.groups()
        for name, value in zip(NAMES, fields[1:].split("/"), strict=True):
            if value != "-":
                groups[build, device, page, name].append(int(value))

    for (build, device, page, name), values in sorted(groups.items()):
        rank = ceil(0.75 * len(values)) - 1
        value = sorted(values)[rank]
        yield {
            "build": build,
            "device": device,
            "page": page,
            "metric": name,
            "n": len(values),
            "p75": value / 1000 if name == "CLS" else value,
        }


if __name__ == "__main__":
    for row in summarize(sys.stdin):
        print(json.dumps(row))
