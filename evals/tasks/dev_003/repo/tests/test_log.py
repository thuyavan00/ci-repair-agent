from eventlog import EventLog


def test_tags_are_per_log():
    a = EventLog("a")
    b = EventLog("b")
    a.add_tag("prod")
    assert a.tags == ["prod"]
    assert b.tags == []


def test_explicit_tags_kept():
    log = EventLog("x", tags=["blue"])
    log.add_tag("green")
    assert log.tags == ["blue", "green"]


def test_record_and_filter():
    log = EventLog("svc")
    log.record("start", {"user": "u1"})
    log.record("stop", {"user": "u1"})
    assert [e.name for e in log.events()] == ["start", "stop"]
    assert [e.seq for e in log.events("stop")] == [2]
    assert len(log) == 2
