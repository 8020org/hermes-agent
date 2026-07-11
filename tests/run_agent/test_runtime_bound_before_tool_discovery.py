"""Regression coverage for runtime-dependent tool requirement checks."""

from unittest.mock import MagicMock, patch

from run_agent import AIAgent


def test_resolved_runtime_is_bound_before_tool_discovery():
    calls = []

    def record_runtime(provider, model, **kwargs):
        calls.append(("runtime", provider, model, kwargs))

    def discover_tools(**_kwargs):
        calls.append(("tools",))
        return []

    with (
        patch("agent.auxiliary_client.set_runtime_main", side_effect=record_runtime),
        patch("run_agent.get_tool_definitions", side_effect=discover_tools),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("run_agent.OpenAI", return_value=MagicMock()),
    ):
        agent = AIAgent(
            api_key="test-key-12345678",
            base_url="https://example.invalid/v1",
            provider="custom",
            model="vision-capable-model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )

    runtime_index = next(i for i, item in enumerate(calls) if item[0] == "runtime")
    tools_index = next(i for i, item in enumerate(calls) if item[0] == "tools")
    assert runtime_index < tools_index
    _, provider, model, kwargs = calls[runtime_index]
    assert provider == agent.provider == "custom"
    assert model == agent.model == "vision-capable-model"
    assert kwargs["base_url"] == agent.base_url
    assert kwargs["api_key"] == agent.api_key
    assert kwargs["api_mode"] == agent.api_mode
