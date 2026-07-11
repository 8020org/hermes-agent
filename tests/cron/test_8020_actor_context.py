from unittest.mock import MagicMock, patch

from gateway.session_context import get_session_env


def test_cron_propagates_only_actor_and_keeps_memory_disabled(tmp_path, monkeypatch):
    import cron.scheduler as scheduler

    (tmp_path / "config.yaml").write_text(
        "model:\n  default: test-model\n", encoding="utf-8"
    )
    monkeypatch.setattr(scheduler, "_hermes_home", tmp_path)

    observed = {}

    class FakeAgent:
        def __init__(self, **kwargs):
            observed["kwargs"] = kwargs

        def run_conversation(self, _prompt):
            observed["context"] = {
                "platform": get_session_env("HERMES_SESSION_PLATFORM"),
                "chat_id": get_session_env("HERMES_SESSION_CHAT_ID"),
                "chat_name": get_session_env("HERMES_SESSION_CHAT_NAME"),
                "thread_id": get_session_env("HERMES_SESSION_THREAD_ID"),
                "user_id": get_session_env("HERMES_SESSION_USER_ID"),
            }
            return {"final_response": "ok", "messages": [], "completed": True}

        def close(self):
            pass

    runtime = {
        "provider": "openrouter",
        "api_mode": "chat_completions",
        "base_url": "https://openrouter.ai/api/v1",
        "api_key": "test-key",
    }
    job = {
        "id": "actor-job",
        "name": "actor job",
        "prompt": "Reconcile",
        "schedule": {"kind": "cron", "expression": "*/15 * * * *"},
        "origin": {
            "platform": "telegram",
            "chat_id": "123456",
            "chat_name": "owner",
            "thread_id": "77",
            "user_id": "nc:georg",
        },
    }

    fake_db = MagicMock()
    with patch("run_agent.AIAgent", FakeAgent), patch(
        "hermes_state.SessionDB", return_value=fake_db
    ), patch(
        "hermes_cli.runtime_provider.resolve_runtime_provider", return_value=runtime
    ), patch("tools.mcp_tool.discover_mcp_tools", return_value=[]):
        success, _doc, final, error = scheduler.run_job(job)

    assert success is True
    assert final == "ok"
    assert error is None
    assert observed["context"] == {
        "platform": "",
        "chat_id": "",
        "chat_name": "",
        "thread_id": "",
        "user_id": "nc:georg",
    }
    assert observed["kwargs"]["user_id"] == "nc:georg"
    assert observed["kwargs"]["skip_memory"] is True
    assert get_session_env("HERMES_SESSION_USER_ID") == ""
    assert get_session_env("HERMES_SESSION_PLATFORM") == ""

