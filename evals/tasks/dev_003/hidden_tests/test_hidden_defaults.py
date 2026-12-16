from eventlog import EventLog


def test_record_without_meta_gets_fresh_sequence():
    log = EventLog("svc")
    first = log.record("a")
    second = log.record("b")
    assert (first.seq, second.seq) == (1, 2)
    assert first.meta["seq"] == 1 and second.meta["seq"] == 2


def test_default_meta_not_shared_between_logs():
    one = EventLog("one")
    two = EventLog("two")
    one.record("x")
    event = two.record("y")
    assert event.meta == {"source": "two", "seq": 1}


def test_many_logs_have_independent_tags():
    logs = [EventLog(str(i)) for i in range(3)]
    for i, log in enumerate(logs):
        log.add_tag(f"t{i}")
    assert [log.tags for log in logs] == [["t0"], ["t1"], ["t2"]]
