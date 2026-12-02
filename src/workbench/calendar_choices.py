"""Which projects and learning paths go on the calendar, kept on this computer.

Stored in ~/.workbench/calendar.json rather than the data repo, so the data format is unchanged.
Entries that exist the first time the file is written start off; ones that appear later start with
the "Save to calendar" default of that moment. A choice, once made, never follows the default.
`remove` lists entries just switched off, whose upcoming agent-made events are still to be removed.

`properties` holds each entry's calendar details (time, days, location, description). `dirty` lists
entries whose details were changed here and are still to be written to their upcoming events; the
others take their details from the calendar (see calendar_sync.py).
"""

from __future__ import annotations

import datetime
import json
import re
import threading
from collections.abc import Iterable
from pathlib import Path

# How far from today a date may be (the web UI allows the same: YEARS_AHEAD in CalendarProperties)
MAX_YEARS_AHEAD = 5
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TIME_RE = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
# Lines the sync reads: never let a typed description carry them
RESERVED_LINE = re.compile(r"^\s*workbench(-created-by)?:", re.IGNORECASE)


def clean_properties(raw: object, new: bool = True) -> dict | None:
    """Valid details, or None. The start and end time are required; the date defaults to today and the
    rest is optional. `new` also limits how far from today the date may be: details already saved
    are not held to that, or a date that has since passed would lose its time."""
    if not isinstance(raw, dict):
        return None
    start, end = raw.get("start"), raw.get("end")
    if not (isinstance(start, str) and isinstance(end, str)):
        return None
    if not (TIME_RE.fullmatch(start) and TIME_RE.fullmatch(end)) or end <= start:
        return None
    date = raw.get("date") or datetime.date.today().isoformat()  # the day it starts: today if unset
    today = datetime.date.today()
    try:
        day = datetime.date.fromisoformat(str(date))
    except ValueError:
        return None
    # Not long past (a saved date stays valid for a while) and not absurdly far ahead
    low = today - datetime.timedelta(days=366)
    if new and not low <= day <= today + datetime.timedelta(days=366 * MAX_YEARS_AHEAD):
        return None
    date = day.isoformat()
    days = raw.get("days", [])
    if not isinstance(days, list) or any(d not in DAYS for d in days):
        return None
    location, description = raw.get("location", ""), raw.get("description", "")
    if not isinstance(location, str) or not isinstance(description, str):
        return None
    lines = [x for x in description.splitlines() if not RESERVED_LINE.match(x)]
    return {
        "date": date,
        "start": start,
        "end": end,
        "days": [d for d in DAYS if d in days],
        "location": " ".join(location.split())[:200],
        "description": "\n".join(lines).strip()[:1000],
    }


class CalendarChoices:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _load(self) -> dict | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return {
                "entries": {k: v is True for k, v in data["entries"].items()},
                "remove": set(data["remove"]),
                "properties": {
                    k: p
                    for k, v in data.get("properties", {}).items()
                    if (p := clean_properties(v, new=False))
                },
                "dirty": set(data.get("dirty", [])),
            }
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # Unreadable: start over with everything off, which changes no calendar event
            return None

    def _save(self, state: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        data = {
            "entries": state["entries"],
            "remove": sorted(state["remove"]),
            "properties": state["properties"],
            "dirty": sorted(state["dirty"]),
        }
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _empty() -> dict:
        return {"entries": {}, "remove": set(), "properties": {}, "dirty": set()}

    def reconcile(self, ids: Iterable[str], default: bool) -> dict[str, bool]:
        """Give every id a choice and return them all."""
        with self._lock:
            loaded = self._load()
            state = loaded or self._empty()
            new = [i for i in ids if i not in state["entries"]]
            for entry_id in new:
                state["entries"][entry_id] = default if loaded else False
            if new or not loaded:
                self._save(state)
            return dict(state["entries"])

    def set(self, entry_id: str, on: bool) -> None:
        with self._lock:
            state = self._load() or self._empty()
            if on:
                state["remove"].discard(entry_id)
            elif state["entries"].get(entry_id):
                state["remove"].add(entry_id)
            state["entries"][entry_id] = on
            self._save(state)

    def pending(self) -> tuple[set[str], set[str]]:
        """(entries switched on, entries whose upcoming events are to be removed)."""
        with self._lock:
            state = self._load() or self._empty()
            return {i for i, on in state["entries"].items() if on}, state["remove"]

    def removed(self, ids: Iterable[str]) -> None:
        with self._lock:
            state = self._load()
            if state:
                state["remove"] -= set(ids)
                self._save(state)

    def properties(self) -> dict[str, dict]:
        with self._lock:
            return dict((self._load() or self._empty())["properties"])

    def set_properties(self, entry_id: str, props: dict) -> None:
        """Details changed here: they go to the entry's upcoming events at the next sync."""
        with self._lock:
            state = self._load() or self._empty()
            state["properties"][entry_id] = props
            state["dirty"].add(entry_id)
            self._save(state)

    def dirty(self) -> set[str]:
        with self._lock:
            return set((self._load() or self._empty())["dirty"])

    def synced(self, written: dict[str, dict], observed: dict[str, dict]) -> None:
        """After a sync: the `written` details (entry id to details) reached the calendar, and
        `observed` ones came from it. Details changed while the sync ran stay waiting."""
        with self._lock:
            state = self._load()
            if not state:
                return
            for entry_id, props in written.items():
                if state["properties"].get(entry_id) == props:
                    state["dirty"].discard(entry_id)
            for entry_id, props in observed.items():
                if entry_id not in state["dirty"] and (p := clean_properties(props, new=False)):
                    state["properties"][entry_id] = p
            self._save(state)


def entry_ids(snapshot: dict) -> list[str]:
    return [e["id"] for e in [*snapshot.get("projects", []), *snapshot.get("learning", [])]]
