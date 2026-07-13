"""Tests for the store-level CAS fire claim (Phase 4C).

`claim_job_for_fire` gives multi-machine at-most-once semantics when an external
scheduler (Chronos) fires a job: across N gateway replicas, exactly ONE wins the
claim for a given fire. Single-machine deployments always win (unaffected).

These exercise the real store against a temp HERMES_HOME (no mocks) per the
E2E-over-mocks discipline for file-touching code.
"""
import pytest


@pytest.fixture
def temp_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME so jobs.json doesn't touch the real store."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    # cron.jobs caches no home at import; get_hermes_home() reads the env live.
    yield tmp_path


def test_claim_succeeds_once_then_blocks(temp_home):
    """First claim for a fire wins; a second claim for the same fire loses, and
    next_run_at is advanced (a re-delivery for the old time can't re-fire)."""
    from cron.jobs import create_job, claim_job_for_fire, get_job

    job = create_job(prompt="x", schedule="every 5m", name="t")
    jid = job["id"]
    before = get_job(jid)["next_run_at"]

    assert claim_job_for_fire(jid) is True
    assert claim_job_for_fire(jid) is False
    assert get_job(jid)["next_run_at"] != before
    assert get_job(jid).get("run_claim") is not None


def test_manual_claim_blocks_builtin_dispatch_claim(temp_home, monkeypatch):
    """A manual recurring run and the built-in ticker share one fire claim."""
    from datetime import datetime, timedelta, timezone
    from cron.jobs import create_job, claim_job_for_fire, get_due_jobs, update_job

    now = datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("cron.jobs._hermes_now", lambda: now)
    job = create_job(prompt="x", schedule="every 5m", name="manual-first")
    update_job(job["id"], {"next_run_at": (now - timedelta(seconds=1)).isoformat()})

    assert claim_job_for_fire(job["id"]) is True
    assert claim_job_for_fire(job["id"]) is False


def test_builtin_dispatch_claim_blocks_manual_run(temp_home, monkeypatch):
    """The ticker's post-scan claim prevents a concurrent manual run."""
    from datetime import datetime, timedelta, timezone
    from cron.jobs import create_job, claim_job_for_fire, get_due_jobs, update_job

    now = datetime(2026, 7, 13, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("cron.jobs._hermes_now", lambda: now)
    job = create_job(prompt="x", schedule="every 5m", name="ticker-first")
    update_job(job["id"], {"next_run_at": (now - timedelta(seconds=1)).isoformat()})

    due = get_due_jobs()
    due_job = next(item for item in due if item["id"] == job["id"])
    assert claim_job_for_fire(due_job["id"]) is True
    assert claim_job_for_fire(job["id"]) is False


def test_tick_skips_recurring_job_claimed_by_manual_run(temp_home, monkeypatch):
    """The built-in ticker does not execute a normalized recurring snapshot
    when a manual runner already owns its native fire claim."""
    import cron.scheduler as scheduler

    job = {
        "id": "manual-owner",
        "name": "manual-owner",
        "schedule": {"kind": "interval", "interval_seconds": 300},
    }
    executed = []
    monkeypatch.setattr(scheduler, "get_due_jobs", lambda: [job])
    monkeypatch.setattr(scheduler, "claim_job_for_fire", lambda _jid: False)
    monkeypatch.setattr(scheduler, "run_one_job", lambda item, **_kw: executed.append(item))

    assert scheduler.tick(verbose=False) == 0
    assert executed == []


def test_claim_oneshot_cannot_be_double_claimed(temp_home):
    """A one-shot can't be double-claimed (the fresh claim blocks the retry)."""
    from cron.jobs import create_job, claim_job_for_fire

    job = create_job(prompt="x", schedule="30m", name="o")
    assert claim_job_for_fire(job["id"]) is True
    assert claim_job_for_fire(job["id"]) is False


def test_claim_unknown_job_returns_false(temp_home):
    from cron.jobs import claim_job_for_fire

    assert claim_job_for_fire("nope-does-not-exist") is False


def test_claim_paused_job_returns_false(temp_home):
    """A paused job can't be claimed."""
    from cron.jobs import create_job, claim_job_for_fire, pause_job

    job = create_job(prompt="x", schedule="every 5m", name="p")
    pause_job(job["id"])
    assert claim_job_for_fire(job["id"]) is False


def test_stale_claim_is_reclaimable(temp_home, monkeypatch):
    """A claim older than the TTL is overwritten — the fire isn't stuck forever
    if the winning machine crashed before mark_job_run cleared the claim."""
    from cron.jobs import create_job, claim_job_for_fire

    job = create_job(prompt="x", schedule="every 5m", name="s")
    jid = job["id"]
    assert claim_job_for_fire(jid) is True
    # With a 0s TTL, the existing claim is always considered stale.
    assert claim_job_for_fire(jid, claim_ttl_seconds=0) is True


def test_mark_job_run_clears_claim(temp_home):
    """After a recurring job completes, its claim is cleared so the next fire
    can be claimed again."""
    from cron.jobs import create_job, claim_job_for_fire, mark_job_run, get_job

    job = create_job(prompt="x", schedule="every 5m", name="c")
    jid = job["id"]
    assert claim_job_for_fire(jid) is True
    assert get_job(jid).get("fire_claim") is not None

    mark_job_run(jid, success=True)
    assert get_job(jid).get("fire_claim") is None
    # …and the re-armed recurring job is claimable again.
    assert claim_job_for_fire(jid) is True
