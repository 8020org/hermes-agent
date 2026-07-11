from gateway.session_context import clear_session_vars, set_session_vars


def test_cron_tool_origin_can_be_actor_only():
    from tools.cronjob_tools import _origin_from_env

    tokens = set_session_vars(
        platform="", chat_id="", thread_id="", user_id="nc:georg"
    )
    try:
        assert _origin_from_env() == {"user_id": "nc:georg"}
    finally:
        clear_session_vars(tokens)


def test_suggestion_and_blueprint_origins_retain_actor():
    from hermes_cli.blueprint_cmd import _resolve_origin as blueprint_origin
    from hermes_cli.suggestions_cmd import _resolve_origin as suggestion_origin

    tokens = set_session_vars(
        platform="telegram",
        chat_id="123456",
        chat_name="owner",
        thread_id="77",
        user_id="nc:georg",
    )
    try:
        assert suggestion_origin()["user_id"] == "nc:georg"
        assert blueprint_origin(None)["user_id"] == "nc:georg"
    finally:
        clear_session_vars(tokens)
