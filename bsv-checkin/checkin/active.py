"""The "current BDK": which meeting the check-in and the website webhook use.

Stored in a small JSON file shared with the webhook, so that one click on the
setup page switches both services without editing config.env or restarting.
If the file is missing or broken, the values from config.env are used.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_PATH = Path("/var/lib/bsv/aktuelle-bdk.json")


@dataclass(frozen=True)
class ActiveMeeting:
    meeting_id: int
    group_delegates: int
    group_guests: int
    name: str = ""
    from_file: bool = False


def read_active(path: Path | None, fallback: ActiveMeeting) -> ActiveMeeting:
    if not path:
        return fallback
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return ActiveMeeting(
            meeting_id=int(d["meeting_id"]),
            group_delegates=int(d["group_delegates"]),
            group_guests=int(d["group_guests"]),
            name=str(d.get("name") or ""),
            from_file=True,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return fallback


def write_active(path: Path, meeting_id: int, group_delegates: int, group_guests: int, name: str) -> None:
    data = {
        "meeting_id": meeting_id,
        "name": name,
        "group_delegates": group_delegates,
        "group_guests": group_guests,
        "set_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    # atomic replace so the webhook never reads a half-written file
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".aktuelle-bdk-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
