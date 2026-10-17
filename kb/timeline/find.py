"""Find an event by id (the latest version), for corrections."""
from kb.schema.models import Event
from kb.store import events as events_mod


def event_by_id(kp, event_id: str) -> Event | None:
    for y in reversed(events_mod.years(kp)):
        for ev in events_mod.read_year(kp, y):
            if ev.id == event_id:
                return ev
    return None
