"""Offline contracts for the public text, tool and multimodal requests."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from tenacity import stop_after_attempt, wait_none

from app.config import LLMSettings
from app.exceptions import TokenLimitExceeded
from app.llm import LLM
from app.schema import Message


@pytest.fixture
def model(monkeypatch):
    monkeypatch.setattr(LLM, "_instances", {})
    settings = LLMSettings(model="gpt-4o", api_key="fixture", base_url="https://model.invalid",
                           api_type="", api_version="", max_tokens=512, temperature=0.5)
    model = LLM(llm_config={"default": settings})
    model.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock())))
    return model


def completion(content):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=8, completion_tokens=3),
    )


@pytest.mark.parametrize("method,kwargs", [
    ("ask", {"stream": False}), ("ask_tool", {}), ("ask_with_images", {"images": []}),
])
def test_input_budget_exits_before_retry_or_provider(model, method, kwargs):
    model.max_input_tokens = 1
    # Keep a regression fast even if a deterministic rejection accidentally becomes retryable.
    call = getattr(LLM, method).retry_with(wait=wait_none(), stop=stop_after_attempt(2))
    with pytest.raises(TokenLimitExceeded, match="input token limit"):
        asyncio.run(call(model, [Message.user_message("find a venue")], **kwargs))
    model.client.chat.completions.create.assert_not_awaited()


def test_tool_history_keeps_only_results_matching_an_assistant_call(model):
    reply = completion(None)
    reply.choices[0].message.tool_calls = [{"id": "next"}]
    model.client.chat.completions.create.return_value = reply
    history = [
        Message.user_message("find a venue"),
        Message.from_tool_calls([{"id": "lookup", "function": {"name": "geocode", "arguments": "{}"}}]),
        Message.tool_message("outdated", "geocode", "absent"),
        Message.tool_message("Beijing", "geocode", "lookup"),
    ]
    result = asyncio.run(model.ask_tool(history, system_msgs=[Message.system_message("use tools")],
                                        tools=[{"type": "function", "function": {"name": "geocode"}}]))
    sent = model.client.chat.completions.create.await_args.kwargs
    assert [m["role"] for m in sent["messages"]] == ["system", "user", "assistant", "tool"]
    assert sent["messages"][-1]["tool_call_id"] == "lookup"
    assert result.tool_calls == [{"id": "next"}]
    assert (model.total_input_tokens, model.total_completion_tokens) == (8, 3)


@pytest.mark.parametrize("method", ["ask", "ask_with_images"])
def test_streaming_assembles_text_and_counts_tokens(model, method):
    async def chunks():
        for content in ("First ", None, "place"):
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content))])

    model.client.chat.completions.create.return_value = chunks()
    kwargs = {"images": ["https://images.invalid/place"]} if method == "ask_with_images" else {}
    result = asyncio.run(getattr(model, method)([Message.user_message("Describe it")], stream=True, **kwargs))
    assert result == "First place"
    assert model.total_input_tokens > 0
    assert model.total_completion_tokens == model.count_tokens(result)


def test_multimodal_request_preserves_caller_owned_message_on_reuse(model):
    model.client.chat.completions.create.return_value = completion("a station")
    message = {"role": "user", "content": [{"type": "text", "text": "Where?"}]}
    image = {"url": "https://images.invalid/station"}
    for _ in range(2):
        assert asyncio.run(model.ask_with_images([message], [image])) == "a station"
        sent = model.client.chat.completions.create.await_args.kwargs["messages"]
        assert sent[-1]["content"] == [
            {"type": "text", "text": "Where?"}, {"type": "image_url", "image_url": image},
        ]
    assert message == {"role": "user", "content": [{"type": "text", "text": "Where?"}]}
