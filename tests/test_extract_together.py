"""Several reports read at once, stored one by one."""

from __future__ import annotations

import threading
import time

import pytest
from test_extraction import engine_for, included  # noqa: F401  (fixture)

from slr_studio.ai.base import RateLimitError, ResponseFormatError
from slr_studio.ai.mock import MockProvider


class Slow(MockProvider):
    """The mock, answering as slowly as a service does, and counting."""

    sends_data_off_device = True

    def __init__(self, fail_on=None, error=None, wait=0.15):
        super().__init__()
        self.now = self.most = self.asked = 0
        self.lock = threading.Lock()
        self.fail_on, self.error, self.wait = fail_on, error, wait

    def complete(self, **kwargs):
        reading = "Which direction" not in kwargs["user"] and "own_answers" not in kwargs["user"]
        with self.lock:
            self.now += 1
            self.most = max(self.most, self.now)
            self.asked += reading
        try:
            time.sleep(self.wait)
            if self.fail_on and self.fail_on in kwargs["user"]:
                raise self.error
            return super().complete(**kwargs)
        finally:
            with self.lock:
                self.now -= 1


def stored(project):
    return [tuple(r) for r in project.db.query(
        "SELECT record_id, position, predictor_label, outcome_label, direction, quote "
        "FROM relationship ORDER BY record_id, position")]


def test_the_result_is_the_same_and_every_answer_is_logged(included):  # noqa: F811
    provider = Slow()
    engine = engine_for(included, provider, at_once=3)
    n = len(engine.pending_records())
    outcome = engine.run(actor="human:test")
    assert provider.most > 1
    assert outcome.n_done == n and outcome.status == "finished"
    together = stored(included)
    logged = included.db.scalar("SELECT COUNT(*) FROM ai_call WHERE task = 'extract:report'")
    assert logged == n

    from slr_studio.extraction import start_again

    start_again(included, actor="human:test")
    included.db.execute("DELETE FROM ai_cache")
    engine_for(included, MockProvider(), at_once=1).run(actor="human:test")
    assert stored(included) == together


def test_a_model_on_this_computer_is_asked_one_at_a_time(included):  # noqa: F811
    provider = Slow(wait=0.01)
    provider.sends_data_off_device = False
    engine_for(included, provider, at_once=3).run(actor="human:test")
    assert provider.most == 1


def test_a_spending_limit_means_one_at_a_time(included):  # noqa: F811
    provider = Slow(wait=0.01)
    engine_for(included, provider, at_once=3, budget_usd=50.0).run(actor="human:test")
    assert provider.most == 1


def test_stopping_keeps_what_was_being_read(included):  # noqa: F811
    copy_first(included, 2)
    engine = engine_for(included, Slow(), at_once=2)
    n = len(engine.pending_records())
    assert n > 2
    calls = iter([False] + [True] * 50)
    outcome = engine.run(actor="human:test", should_stop=lambda: next(calls))
    assert outcome.status == "paused" and outcome.n_done == 2
    assert len(engine.pending_records()) == n - 2


def copy_first(project, times):
    """More reports to read: the first one again, under new titles."""
    db = project.db
    first = db.scalar("SELECT MIN(record_id) FROM fulltext_status WHERE decision = 'include'")
    for n in range(times):
        row = dict(db.query_one("SELECT * FROM record WHERE id = ?", (first,)))
        row.pop("id")
        for unique in ("uid", "doi", "dedup_key", "fingerprint"):
            if row.get(unique):
                row[unique] = f"{row[unique]}-{n}"
        new = db.insert("record", row | {"title": f"Copied study {n}"})
        for table in ("report", "report_page", "fulltext_status"):
            for old in [dict(r) for r in db.query(
                    f"SELECT * FROM {table} WHERE record_id = ?", (first,))]:
                old.pop("id", None)
                db.insert(table, old | {"record_id": new})


def fails(project, error):
    engine = engine_for(project)
    first = engine.pending_records()[0]
    provider = Slow(fail_on=first["title"], error=error, wait=0.02)
    engine = engine_for(project, provider, at_once=3)
    engine.client._sleep = lambda _s: None
    return engine, first["id"]


def test_one_unusable_answer_does_not_end_the_run(included):  # noqa: F811
    engine, bad = fails(included, ResponseFormatError("not JSON"))
    n = len(engine.pending_records())
    outcome = engine.run(actor="human:test")
    assert outcome.n_done == n - 1
    assert [r["id"] for r in engine.pending_records()] == [bad]
    assert "no usable answer" in " ".join(outcome.messages)


def test_a_limit_stops_the_run_and_keeps_finished_answers(included):  # noqa: F811
    engine, _ = fails(included, RateLimitError("slow down"))
    n = len(engine.pending_records())
    with pytest.raises(RateLimitError):
        engine.run(actor="human:test")
    assert len(engine.pending_records()) == n - 1
