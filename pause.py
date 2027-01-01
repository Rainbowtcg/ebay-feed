"""Short breaks for the finder. pause.txt holds lines like
    shops | 2027-01-03T11:30+11:00 | why
Until that time the named job makes no requests; afterwards it starts again by itself. Delete a line to start sooner."""
import os
from datetime import datetime, timezone


def paused(what, path=None):
    """The end of the break as a datetime, or None when the job may run."""
    try:
        lines = open(path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "pause.txt"), encoding="utf-8").read().splitlines()
    except OSError:
        return None
    for l in lines:
        f = [x.strip() for x in l.split("#", 1)[0].split("|")]
        if len(f) >= 2 and f[0] == what:
            try:
                t = datetime.fromisoformat(f[1])
            except ValueError:
                continue
            if t.tzinfo and t > datetime.now(timezone.utc):
                return t
    return None
