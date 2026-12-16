from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    seq: int
    name: str
    meta: dict


class EventLog:
    """An in-memory, append-only event log."""

    def __init__(self, source: str, tags=[]):
        self.source = source
        self.tags = tags
        self._events: list[Event] = []

    def add_tag(self, tag: str) -> None:
        if tag not in self.tags:
            self.tags.append(tag)

    def record(self, name: str, meta={}) -> Event:
        meta.setdefault("source", self.source)
        meta.setdefault("seq", len(self._events) + 1)
        event = Event(seq=meta["seq"], name=name, meta=meta)
        self._events.append(event)
        return event

    def events(self, name: str | None = None) -> list[Event]:
        return [e for e in self._events if name is None or e.name == name]

    def __len__(self) -> int:
        return len(self._events)
