from __future__ import annotations

import importlib
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.assistant import (
    ASSISTANT_TOOL_SPECS,
    AssistantToolValidationError,
    canonicalize_assistant_tool_name,
)


def _completion(content: str | None = None, tool_calls: list | None = None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls or [])
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _tool_call(name: str, arguments: str, call_id: str = "call-1"):
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


class FakeChatLLM:
    configured = True

    def __init__(self):
        self.responses = []
        self.requests = []

    def create_chat_completion(self, **kwargs):
        self.requests.append({
            "messages": deepcopy(kwargs["messages"]),
            "tools": deepcopy(kwargs.get("tools")),
        })
        if not self.responses:
            raise AssertionError("Unexpected Groq completion request")
        return self.responses.pop(0), "test-model"


class FakeMemory:
    configured = True

    def __init__(self):
        self.queries = []

    def ensure_bank(self):
        return {"status": "ok"}

    def recall_memory(self, query, budget, max_tokens):
        self.queries.append(query)
        return {
            "results": [
                {
                    "document_id": "memory-1",
                    "incident_id": "INC-HISTORIC",
                    "record_type": "verified_lesson",
                    "outcome": "failed",
                    "service": "checkout",
                    "text": "Increasing retries worsened the database saturation.",
                }
            ]
        }


class FakeStore:
    def platform_summary(self):
        return {"incident_count": 0}

    def analytics(self):
        return {"open_count": 0}


@pytest.fixture
def assistant_api(tmp_path, monkeypatch):
    monkeypatch.setenv("CIPHER_DATA_FILE", str(tmp_path / "assistant-tests.sqlite"))
    monkeypatch.setenv("HINDSIGHT_API_URL", "https://example.hindsight.test")
    monkeypatch.setenv("HINDSIGHT_API_KEY", "test-key")
    monkeypatch.setenv("HINDSIGHT_BANK_ID", "test-bank")
    monkeypatch.setenv("FREELLMAPI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_PRIMARY_MODEL", "llama-3.3-70b-versatile")
    monkeypatch.setenv("GROQ_FALLBACK_MODEL", "qwen/qwen3.8-27b")

    import backend.config as config
    import backend.store as store_module
    import backend.main as main

    importlib.reload(config)
    importlib.reload(store_module)
    importlib.reload(main)

    llm = FakeChatLLM()
    memory = FakeMemory()
    main.llm = llm
    main.memory = memory
    main.store = store_module.IncidentStore(str(tmp_path / "assistant-tests.sqlite"))
    with TestClient(main.app, client=("127.0.0.1", 50000)) as client:
        yield client, llm, memory


def test_normal_short_conversation_uses_recent_history(assistant_api):
    client, llm, _ = assistant_api
    llm.responses = [_completion("A concise answer.")]

    response = client.post("/api/assistant/chat", json={
        "message": "What happened next?",
        "history": [{"role": "user", "content": "Summarize the incident."}],
    })

    assert response.status_code == 200
    sent = llm.requests[0]["messages"]
    assert sent[-2:] == [
        {"role": "user", "content": "Summarize the incident."},
        {"role": "user", "content": "What happened next?"},
    ]


def test_long_assistant_response_survives_consecutive_followups(assistant_api):
    client, llm, _ = assistant_api
    long_reply = (
        ("Earlier diagnostic observations describe the service behavior. " * 140)
        + "\nConclusion: verified root cause INC-ABC123; the previous retry fix failed."
    )
    assert len(long_reply) > 4000
    llm.responses = [
        _completion(long_reply),
        _completion("Follow-up one answer."),
        _completion("Follow-up two answer."),
    ]

    first = client.post("/api/assistant/chat", json={"message": "Investigate the failure."})
    assert first.status_code == 200
    returned_reply = first.json()["reply"]

    second = client.post("/api/assistant/chat", json={
        "message": "What should we check?",
        "history": [
            {"role": "user", "content": "Investigate the failure."},
            {"role": "assistant", "content": returned_reply},
        ],
    })
    assert second.status_code == 200

    newest_message = "N" * 4000
    third = client.post("/api/assistant/chat", json={
        "message": newest_message,
        "history": [
            {"role": "user", "content": "Investigate the failure."},
            {"role": "assistant", "content": returned_reply},
            {"role": "user", "content": "What should we check?"},
            {"role": "assistant", "content": second.json()["reply"]},
        ],
    })
    assert third.status_code == 200
    third_messages = llm.requests[2]["messages"]
    shortened_reply = next(
        item["content"] for item in third_messages
        if item["role"] == "assistant"
    )
    assert len(shortened_reply) <= 4000
    assert "Conclusion:" in shortened_reply
    assert "INC-ABC123" in shortened_reply
    assert "previous retry fix failed" in shortened_reply
    assert third_messages[-1]["content"] == newest_message


def test_long_incident_context_and_repeated_context_are_normalized(assistant_api):
    client, llm, _ = assistant_api
    incident_id = "INC-" + ("A" * 60)
    assert len(incident_id) == 64
    context = f"[Active incident context: {incident_id}]\n"
    llm.responses = [_completion("Context acknowledged.")]

    response = client.post("/api/assistant/chat", json={
        "message": "M" * 4000,
        "incident_id": incident_id,
        "history": [{
            "role": "user",
            "content": context + context + "Previously supplied incident context.",
        }],
    })

    assert response.status_code == 200
    messages = llm.requests[0]["messages"]
    assert messages[-2]["content"] == "Previously supplied incident context."
    assert messages[-1]["content"].count(context) == 1
    assert messages[-1]["content"].endswith("M" * 4000)
    assert all(
        len(turn["content"]) <= 4000
        for turn in messages
        if turn["role"] in {"user", "assistant"} and turn is not messages[-1]
    )


@pytest.mark.parametrize(
    "model_name",
    [
        "RECALL_ORGANIZATIONAL_MEMORY",
        "recall organizational memory",
        "recall__organizational_memory",
        "recall_organizational Memory",
    ],
)
def test_registered_tool_name_variants_canonicalize_to_registry_name(model_name):
    assert canonicalize_assistant_tool_name(model_name, ASSISTANT_TOOL_SPECS) == (
        "recall_organizational_memory"
    )


def test_tool_name_must_be_present_in_the_request_tools():
    supplied_tools = [
        spec for spec in ASSISTANT_TOOL_SPECS
        if spec["function"]["name"] != "recall_organizational_memory"
    ]
    with pytest.raises(AssistantToolValidationError, match="unknown tool name"):
        canonicalize_assistant_tool_name("recall_organizational_memory", supplied_tools)


def test_hindsight_recall_is_canonicalized_then_assistant_responds(assistant_api):
    client, llm, memory = assistant_api
    llm.responses = [
        _completion(tool_calls=[
            _tool_call("recall_organizational Memory", '{"query":"database saturation"}'),
        ]),
        _completion("A previous retry increase worsened saturation."),
    ]

    response = client.post("/api/assistant/chat", json={
        "message": "What does memory say about database saturation?",
    })

    assert response.status_code == 200
    assert response.json()["reply"].startswith("A previous retry increase worsened saturation.")
    assert "unknown or unverified provenance" in response.json()["reply"]
    assert response.json()["hindsight_used"] is True
    assert memory.queries == ["database saturation"]
    assert response.json()["tool_calls"] == [{
        "step": 1,
        "tool": "recall_organizational_memory",
        "ok": True,
        "requested_tool": "recall_organizational Memory",
    }]
    followup_messages = llm.requests[1]["messages"]
    replayed_call = next(item for item in followup_messages if item.get("tool_calls"))
    assert replayed_call["tool_calls"][0]["function"]["name"] == "recall_organizational_memory"
    assert any(item["role"] == "tool" and "INC-HISTORIC" in item["content"] for item in followup_messages)


@pytest.mark.parametrize(
    ("synthetic", "known", "incident_id", "warning"),
    [
        (True, True, "INC-SYNTH", "reported synthetic label is unverified"),
        (False, False, "INC-UNKNOWN", "unknown or unverified provenance"),
    ],
)
def test_assistant_blocks_misleading_production_verification_claims(
    assistant_api, synthetic, known, incident_id, warning
):
    client, llm, memory = assistant_api

    def recall_memory(query, budget, max_tokens):
        memory.queries.append(query)
        return {
            "results": [{
                "document_id": f"incident:{incident_id}:feedback:FB-SCOPE",
                "incident_id": incident_id,
                "feedback_id": "FB-SCOPE",
                "record_type": "feedback",
                "outcome": "worked",
                "synthetic": synthetic,
                "synthetic_provenance_known": known,
                "evidence_class": "successful_fix",
                "evidence_classes": ["successful_fix"],
                "metadata": {
                    "verified_fix": "Test-only pool adjustment",
                    "synthetic": str(synthetic).lower(),
                    "synthetic_provenance_known": str(known).lower(),
                },
                "text": "Test-only pool adjustment.",
            }],
        }

    memory.recall_memory = recall_memory
    llm.responses = [
        _completion(tool_calls=[
            _tool_call("recall_organizational_memory", '{"query":"pool adjustment"}'),
        ]),
        _completion(
            "Safe useful detail: inspect pool saturation before any change.\n\n"
            f"The fix was verified in production ({incident_id})."
        ),
    ]

    response = client.post("/api/assistant/chat", json={
        "message": "What does memory say about the fix?",
    })

    assert response.status_code == 200
    reply = response.json()["reply"]
    assert "Safe useful detail" in reply
    assert "verified in production" not in reply
    assert warning in reply


def test_assistant_sanitizes_paraphrased_production_success_claim(assistant_api):
    client, llm, _ = assistant_api
    llm.responses = [_completion(
        "Check pool saturation before changing configuration. "
        "Production rollout passed, so the payment fix is proven."
    )]

    response = client.post("/api/assistant/chat", json={"message": "Was the fix proven?"})

    assert response.status_code == 200
    reply = response.json()["reply"]
    assert "Check pool saturation" in reply
    assert "rollout passed" not in reply
    assert "fix is proven" not in reply
    assert "Production verification is not established" in reply


def test_unknown_tool_name_returns_explicit_error_without_partial_execution(assistant_api):
    client, llm, memory = assistant_api
    llm.responses = [_completion(tool_calls=[
        _tool_call("recall_organizational_memory", '{"query":"should not execute"}', "valid-call"),
        _tool_call("delete_everything", "{}", "unknown-call"),
    ])]

    response = client.post("/api/assistant/chat", json={"message": "Recall a lesson."})

    assert response.status_code == 502
    assert response.json()["detail"]["error"] == "Groq returned an invalid assistant tool call"
    assert "delete_everything" in response.json()["detail"]["message"]
    assert memory.queries == []
    assert len(llm.requests) == 1


def test_multiple_registered_tool_calls_are_replayed_with_canonical_names(assistant_api):
    client, llm, memory = assistant_api
    llm.responses = [
        _completion(tool_calls=[
            _tool_call("get_platform_overview", "{}", "overview"),
            _tool_call("recall organizational memory", '{"query":"database saturation"}', "recall"),
        ]),
        _completion("The platform has no incidents; memory records a failed retry change."),
    ]

    response = client.post("/api/assistant/chat", json={"message": "Check platform and memory."})

    assert response.status_code == 200
    assert [item["tool"] for item in response.json()["tool_calls"]] == [
        "get_platform_overview",
        "recall_organizational_memory",
    ]
    assert memory.queries == ["database saturation"]
    replayed_call = next(item for item in llm.requests[1]["messages"] if item.get("tool_calls"))
    assert [item["function"]["name"] for item in replayed_call["tool_calls"]] == [
        "get_platform_overview",
        "recall_organizational_memory",
    ]


def test_malformed_tool_arguments_are_returned_as_tool_error(assistant_api):
    client, llm, memory = assistant_api
    llm.responses = [
        _completion(tool_calls=[
            _tool_call("recall_organizational_memory", "{not-json"),
        ]),
        _completion("The memory query could not be completed because its arguments were invalid."),
    ]

    response = client.post("/api/assistant/chat", json={"message": "Recall a lesson."})

    assert response.status_code == 200
    assert memory.queries == []
    tool_result = next(item for item in llm.requests[1]["messages"] if item["role"] == "tool")
    assert "JSONDecodeError" in tool_result["content"]
