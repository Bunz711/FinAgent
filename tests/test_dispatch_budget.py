"""Check reservation accounting with real competing PostgreSQL transactions."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import text

from src.storage.dispatch import TaskQueue
from src.storage.model_limits import ModelBudget, QuotaExceeded
from src.storage.task_trace import task_trace
from tests import test_postgres as fixtures
from tests.test_dispatch import REQUEST, expire

cluster, pg, members = fixtures.cluster, fixtures.pg, fixtures.members


def policy(pg, rpm):
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET rpm=:rpm"), {"rpm": rpm})


def spend(budget, count):
    for _ in range(count):
        call = budget.reserve("fixture")
        assert call is not None
        budget.finish(call, "ok")


def test_reserved_capacity_and_window(pg, members):
    _, (alice, bob) = members
    q = TaskQueue(pg)
    policy(pg, 12)
    for i in range(6):
        q.submit(alice.id if i < 4 else bob.id, str(i), REQUEST)
    with ThreadPoolExecutor(6) as pool:
        claimed = list(filter(None, pool.map(lambda n: q.claim(str(n)), range(6))))
    assert len(claimed) == 2 and {c.owner for c in claimed} == {alice.id, bob.id}
    for c in claimed:
        assert q.heartbeat(c, start=True)
    first, second = [ModelBudget(pg, c.owner, c) for c in claimed]
    with pytest.raises(QuotaExceeded, match="每分钟"):
        ModelBudget(pg, alice.id).reserve("legacy")
    spend(first, 6)
    with pytest.raises(QuotaExceeded, match="每分钟"):
        first.reserve("extra")
    spend(second, 6)
    for c in claimed:
        assert q.finish(c, "failed")
    assert q.claim("blocked") is None
    with pg.begin() as db:
        assert db.scalar(text("SELECT count(*) FROM attempts")) == 2
        assert db.scalar(text("SELECT count(*) FROM model_calls")) == 12
        db.execute(text("UPDATE model_calls SET started_at=now()-interval '61 seconds'"))
    assert q.claim("next") is not None


def test_cancel_releases_only_unused(pg, members):
    _, (alice, bob) = members
    policy(pg, 8)
    q = TaskQueue(pg)
    task = q.submit(alice.id, "one", REQUEST)
    other = q.submit(bob.id, "two", REQUEST)
    c = q.claim("one")
    assert q.heartbeat(c, start=True)
    budget = ModelBudget(pg, alice.id, c)
    spend(budget, 2)
    assert q.claim("waiting") is None
    assert q.cancel(alice.id, task) == "cancelling"
    with pytest.raises(QuotaExceeded, match="取消"):
        budget.reserve("late")
    assert q.claim("replacement").task == other
    assert q.finish(c, "failed")
    trace = task_trace(pg, alice.id, task)
    assert trace["attempts"][0]["unused_at_close"] == 4
    assert trace["summary"]["admitted"] == 2
    with pytest.raises(QuotaExceeded, match="每分钟"):
        ModelBudget(pg, bob.id).reserve("legacy")


def test_expiry_and_cooldown(pg, members):
    _, (alice, _) = members
    policy(pg, 6)
    q = TaskQueue(pg)
    task = q.submit(alice.id, "one", REQUEST)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET blocked_until=now()+interval '1 minute'"))
    assert q.claim("cooldown") is None
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET blocked_until=NULL"))
    lost = q.claim("lost")
    expire(pg)
    retry = q.claim("retry")
    assert retry.task == task and retry.attempt == 2
    assert not q.heartbeat(lost, start=True)
    assert q.heartbeat(retry, start=True)
    expire(pg)
    assert q.claim("reclaim") is None
    assert q.read(alice.id, task)["status"] == "timed_out"
    spend(ModelBudget(pg, alice.id), 6)


@pytest.mark.parametrize("fair", [False, True])
def test_backlogged_owners_rotate_and_preserve_fifo(pg, members, fair):
    _, (alice, bob) = members
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET fair_dispatch=:fair"), {"fair": fair})
    q = TaskQueue(pg)
    a = [q.submit(alice.id, str(i), REQUEST) for i in range(8)]
    b = [q.submit(bob.id, str(i), REQUEST) for i in range(2)]
    actual = []
    for _ in range(10):
        claim = q.claim("worker")
        actual.append(claim.task)
        assert q.finish(claim, "failed")
    expected = [a[0], b[0], a[1], b[1], *a[2:]] if fair else a+b
    assert actual == expected


def test_retry_uses_uncommitted_headroom(pg, members):
    _, (alice, _) = members
    policy(pg, 13)
    q = TaskQueue(pg)
    for i in range(2):
        q.submit(alice.id, str(i), REQUEST)
    a, b = q.claim("a"), q.claim("b")
    assert q.heartbeat(a, start=True) and q.heartbeat(b, start=True)
    spend(ModelBudget(pg, alice.id, a), 7)
    spend(ModelBudget(pg, alice.id, b), 6)
    assert q.finish(a, "failed") and q.finish(b, "failed")
    assert task_trace(pg, alice.id, a.task)["attempts"][0]["unused_at_close"] == 0


def test_early_completion_and_mode_change(pg, members):
    _, (alice, _) = members
    q = TaskQueue(pg)
    policy(pg, 6)
    for i in range(2):
        q.submit(alice.id, str(i), REQUEST)
    c = q.claim("first")
    assert q.heartbeat(c, start=True)
    with pg.begin() as db:
        db.execute(text("UPDATE model_policy SET reserve_calls=0"))
    with pytest.raises(QuotaExceeded):
        ModelBudget(pg, alice.id).reserve("legacy")
    assert q.finish(c, "failed")
    spend(ModelBudget(pg, alice.id), 6)
    assert q.claim("legacy") is not None


def test_legacy_and_queue_race_for_last_slot(pg, members):
    _, (alice, bob) = members
    policy(pg, 6)
    q = TaskQueue(pg)
    q.submit(alice.id, "one", REQUEST)
    barrier = Barrier(2, timeout=10)

    def compete():
        barrier.wait()
        try:
            spend(ModelBudget(pg, bob.id), 1)
            return True
        except QuotaExceeded as exc:
            assert "每分钟" in str(exc)
            return False

    with ThreadPoolExecutor(1) as pool:
        legacy = pool.submit(compete)
        barrier.wait()
        claim = q.claim("worker")
        assert (claim is not None) != legacy.result()
    with pg.begin() as db:
        assert db.scalar(text("SELECT count(*) FROM attempts")) == int(bool(claim))
        assert db.scalar(text("SELECT count(*) FROM model_calls")) == int(not claim)


def test_window_rolls_without_recreating_spent_reservations(pg, members):
    _, (alice, bob) = members
    policy(pg, 6)
    q = TaskQueue(pg)
    q.submit(alice.id, "one", REQUEST)
    c = q.claim("worker")
    assert q.heartbeat(c, start=True)
    budget = ModelBudget(pg, alice.id, c)
    spend(budget, 2)
    with pg.begin() as db:
        db.execute(text("UPDATE model_calls SET started_at=now()-interval '61 seconds'"))
    legacy = ModelBudget(pg, bob.id)
    spend(legacy, 2)
    with pytest.raises(QuotaExceeded, match="每分钟"):
        legacy.reserve("third")
    spend(budget, 4)
