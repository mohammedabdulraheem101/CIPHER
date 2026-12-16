from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from groq import APIStatusError
from openai import APIConnectionError as OpenAIAPIConnectionError
from openai import APITimeoutError as OpenAIAPITimeoutError
from openai import APIStatusError as OpenAIAPIStatusError

from backend.agent import run_agent
from backend.assistant import run_assistant_chat
from backend.llm import (
    GroqQuotaExhaustedError,
    GroqReasoningService,
    LLMProviderFallbackError,
    sanitize_unverified_output_text,
)


class FakeCompletions:
    def __init__(self, outcomes):
        self.outcomes = iter(outcomes)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        outcome = next(self.outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeGroqClient:
    def __init__(self, outcomes):
        self.chat = SimpleNamespace(
            completions=FakeCompletions(outcomes)
        )


class FakeOpenAIClient(FakeGroqClient):
    pass


class FakeStore:
    def __init__(self):
        self.saved = None

    def get_incident(self, incident_id):
        return {
            "incident_id": incident_id,
            "title": "Test incident",
            "description": "Test description",
            "affected_service": "test-service",
            "severity": "medium",
            "status": "open",
            "error_logs": "",
        }

    def add_investigation(self, incident_id, record):
        self.saved = {"incident_id": incident_id, **record}
        return self.saved


def completion_message(content: str | None, tool_calls=None, finish_reason="stop"):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=tool_calls),
                finish_reason=finish_reason,
            )
        ],
        usage=None,
    )


def quota_error(model: str) -> APIStatusError:
    body = {
        "error": {
            "message": f"Rate limit reached for {model} on requests per day (RPD).",
            "type": "rate_limit_exceeded",
            "code": "rate_limit_exceeded",
        }
    }
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    response = httpx.Response(429, request=request, json=body)
    return APIStatusError("quota exhausted", response=response, body=body)


def non_quota_429_error() -> APIStatusError:
    body = {"error": {"message": "Request payload is invalid.", "code": "invalid_request"}}
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    response = httpx.Response(429, request=request, json=body)
    return APIStatusError("unexpected status", response=response, body=body)


def freellmapi_status_error(status: int) -> OpenAIAPIStatusError:
    body = {"error": {"message": "Provider unavailable.", "code": "provider_error"}}
    request = httpx.Request("POST", "http://127.0.0.1:31415/v1/chat/completions")
    response = httpx.Response(status, request=request, json=body)
    return OpenAIAPIStatusError("provider status error", response=response, body=body)


def make_service(outcomes) -> tuple[GroqReasoningService, FakeCompletions]:
    settings = SimpleNamespace(
        groq_api_key="test-key",
        groq_model="openai/gpt-oss-120b",
        groq_fallback_model="qwen/qwen3.8-27b",
        groq_configured=lambda: True,
    )
    service = GroqReasoningService(settings)
    client = FakeGroqClient(outcomes)
    service._client = client
    return service, client.chat.completions


def make_dual_service(freellmapi_outcomes, groq_outcomes):
    settings = SimpleNamespace(
        freellmapi_api_key="free-test-key",
        freellmapi_base_url="http://127.0.0.1:31415/v1",
        freellmapi_model="openai/gpt-oss-120b",
        freellmapi_configured=lambda: True,
        groq_api_key="groq-test-key",
        groq_model="groq-primary-model",
        groq_fallback_model="groq-fallback-model",
        groq_configured=lambda: True,
    )
    service = GroqReasoningService(settings)
    free_client = FakeOpenAIClient(freellmapi_outcomes)
    groq_client = FakeGroqClient(groq_outcomes)
    service._freellmapi_client = free_client
    service._client = groq_client
    return (
        service,
        free_client.chat.completions,
        groq_client.chat.completions,
    )


def incident_payload(**overrides):
    payload = {
        "summary": "Insufficient evidence for a root cause.",
        "likely_root_causes": [],
        "recommended_investigation_steps": [],
        "recommended_fixes": [],
        "similar_incident_ids": [],
        "confidence": "low",
        "confidence_reason": "No historical evidence was supplied.",
        "memory_used": True,
        "evidence_gaps": [],
        "warnings": [],
    }
    payload.update(overrides)
    return payload


def analysis_completion(payload, usage=None):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))],
        usage=usage,
    )


def test_groq_sdk_retries_are_disabled_for_bounded_fallback(monkeypatch):
    received = {}

    class FakeGroq:
        def __init__(self, **kwargs):
            received.update(kwargs)

    monkeypatch.setattr("backend.llm.Groq", FakeGroq)
    settings = SimpleNamespace(
        groq_api_key="test-key",
        groq_configured=lambda: True,
    )
    service = GroqReasoningService(settings)

    service.client()

    assert received["max_retries"] == 0


def test_freellmapi_success_is_primary_and_preserves_tool_calling():
    response = completion_message("FreeLLMAPI response.")
    service, free_calls, groq_calls = make_dual_service([response], [])
    tools = [{"type": "function", "function": {"name": "read_incident"}}]

    completion, model = service.create_chat_completion(
        messages=[{"role": "user", "content": "Inspect"}],
        tools=tools,
        tool_choice="auto",
    )

    assert completion is response
    assert model == "openai/gpt-oss-120b"
    assert free_calls.requests[0]["model"] == "openai/gpt-oss-120b"
    assert free_calls.requests[0]["tools"] == tools
    assert free_calls.requests[0]["tool_choice"] == "auto"
    assert groq_calls.requests == []


def test_freellmapi_client_uses_configured_endpoint_and_bounded_retries(monkeypatch):
    received = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            received.update(kwargs)

    service, _, _ = make_dual_service([], [])
    service._freellmapi_client = None
    monkeypatch.setattr("backend.llm.OpenAI", FakeOpenAI)

    service.freellmapi_client()

    assert received["base_url"] == "http://127.0.0.1:31415/v1"
    assert received["max_retries"] == 0
    assert received["api_key"] == "free-test-key"


def test_freellmapi_server_error_falls_back_to_groq():
    groq_response = completion_message("Groq fallback response.")
    service, free_calls, groq_calls = make_dual_service(
        [freellmapi_status_error(503)],
        [groq_response],
    )

    completion, model = service.create_chat_completion(
        messages=[{"role": "user", "content": "Answer"}],
    )

    assert completion is groq_response
    assert model == "groq-primary-model"
    assert [request["model"] for request in free_calls.requests] == ["openai/gpt-oss-120b"]
    assert [request["model"] for request in groq_calls.requests] == ["groq-primary-model"]


def test_freellmapi_quota_error_falls_back_once_to_groq():
    service, free_calls, groq_calls = make_dual_service(
        [freellmapi_status_error(429)],
        [completion_message("Groq completed the request.")],
    )

    result, model = service.create_chat_completion(messages=[])

    assert result.choices[0].message.content == "Groq completed the request."
    assert model == "groq-primary-model"
    assert len(free_calls.requests) == 1
    assert len(groq_calls.requests) == 1


def test_freellmapi_failure_uses_groq_quota_fallback_chain():
    service, free_calls, groq_calls = make_dual_service(
        [freellmapi_status_error(503)],
        [
            quota_error("groq-primary-model"),
            completion_message("Groq's secondary model succeeded."),
        ],
    )

    completion, model = service.create_chat_completion(messages=[])

    assert completion.choices[0].message.content == "Groq's secondary model succeeded."
    assert model == "groq-fallback-model"
    assert len(free_calls.requests) == 1
    assert [request["model"] for request in groq_calls.requests] == [
        "groq-primary-model",
        "groq-fallback-model",
    ]


def test_freellmapi_connection_error_falls_back_to_groq():
    request = httpx.Request("POST", "http://127.0.0.1:31415/v1/chat/completions")
    service, free_calls, groq_calls = make_dual_service(
        [OpenAIAPIConnectionError(request=request)],
        [completion_message("Groq recovered from the connection failure.")],
    )

    _, model = service.create_chat_completion(messages=[])

    assert model == "groq-primary-model"
    assert len(free_calls.requests) == 1
    assert len(groq_calls.requests) == 1


def test_freellmapi_timeout_falls_back_to_groq():
    request = httpx.Request("POST", "http://127.0.0.1:31415/v1/chat/completions")
    service, free_calls, groq_calls = make_dual_service(
        [OpenAIAPITimeoutError(request=request)],
        [completion_message("Groq recovered from the timeout.")],
    )

    _, model = service.create_chat_completion(messages=[])

    assert model == "groq-primary-model"
    assert len(free_calls.requests) == 1
    assert len(groq_calls.requests) == 1


def test_freellmapi_authentication_error_does_not_fall_back():
    service, free_calls, groq_calls = make_dual_service(
        [freellmapi_status_error(401)],
        [completion_message("Must not be used.")],
    )

    with pytest.raises(OpenAIAPIStatusError):
        service.create_chat_completion(messages=[])

    assert len(free_calls.requests) == 1
    assert groq_calls.requests == []


def test_both_providers_failing_returns_safe_combined_error():
    groq_request = httpx.Request(
        "POST",
        "https://api.groq.com/openai/v1/chat/completions",
    )
    groq_body = {"error": {"message": "Groq unavailable.", "code": "server_error"}}
    groq_failure = APIStatusError(
        "Groq status error",
        response=httpx.Response(502, request=groq_request, json=groq_body),
        body=groq_body,
    )
    service, _, _ = make_dual_service([freellmapi_status_error(503)], [groq_failure])

    with pytest.raises(LLMProviderFallbackError) as exc_info:
        service.create_chat_completion(messages=[])

    message = str(exc_info.value)
    assert "FreeLLMAPI failed" in message
    assert "HTTP 503" in message
    assert "Groq fallback failed" in message
    assert "HTTP 502" in message
    assert "free-test-key" not in message
    assert "groq-test-key" not in message


def test_freellmapi_malformed_json_uses_groq_and_attributes_success():
    service, free_calls, groq_calls = make_dual_service(
        [completion_message("not JSON")],
        [analysis_completion(incident_payload())],
    )

    result = service.analyze_incident(
        incident={"incident_id": "INC-TEST", "title": "test"},
        recalled_memories=[],
        memory_enabled=True,
    )

    assert result["_meta"]["provider"] == "groq"
    assert result["_meta"]["model"] == "groq-primary-model"
    assert [request["model"] for request in free_calls.requests] == ["openai/gpt-oss-120b"]
    assert [request["model"] for request in groq_calls.requests] == ["groq-primary-model"]


def test_incident_analysis_uses_valid_freellmapi_primary_response():
    service, free_calls, groq_calls = make_dual_service(
        [analysis_completion(incident_payload())],
        [],
    )

    result = service.analyze_incident(
        incident={"incident_id": "INC-TEST", "title": "test"},
        recalled_memories=[],
        memory_enabled=True,
    )

    assert result["_meta"]["provider"] == "freellmapi"
    assert result["_meta"]["model"] == "openai/gpt-oss-120b"
    assert len(free_calls.requests) == 1
    assert groq_calls.requests == []


def test_incomplete_json_response_is_not_returned_as_success():
    service, _, groq_calls = make_dual_service(
        [analysis_completion({})],
        [analysis_completion({}), analysis_completion({})],
    )

    with pytest.raises(ValueError, match="malformed or incomplete JSON"):
        service.analyze_incident(
            incident={"incident_id": "INC-TEST", "title": "test"},
            recalled_memories=[],
            memory_enabled=True,
        )

    assert len(groq_calls.requests) == 2


def test_quota_429_falls_back_and_skips_exhausted_primary_on_next_call():
    first_fallback_response = object()
    second_fallback_response = object()
    service, completions = make_service([
        quota_error("openai/gpt-oss-120b"),
        first_fallback_response,
        second_fallback_response,
    ])
    tools = [{"type": "function", "function": {"name": "recall_similar_incidents"}}]

    result, model = service.create_chat_completion(
        messages=[{"role": "user", "content": "Investigate"}],
        tools=tools,
        tool_choice="auto",
    )
    next_result, next_model = service.create_chat_completion(
        messages=[{"role": "user", "content": "Continue"}],
        tools=tools,
        tool_choice="auto",
    )

    assert result is first_fallback_response
    assert next_result is second_fallback_response
    assert model == next_model == "qwen/qwen3.8-27b"
    assert [request["model"] for request in completions.requests] == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
        "qwen/qwen3.8-27b",
    ]
    assert all(request["tools"] == tools for request in completions.requests[1:])
    assert all(request["tool_choice"] == "auto" for request in completions.requests[1:])


def test_all_quota_exhausted_models_fail_clearly_without_retries():
    service, completions = make_service([
        quota_error("openai/gpt-oss-120b"),
        quota_error("qwen/qwen3.8-27b"),
    ])

    with pytest.raises(GroqQuotaExhaustedError, match=r"openai/gpt-oss-120b.*qwen/qwen3\.8-27b"):
        service.create_chat_completion(messages=[])
    with pytest.raises(GroqQuotaExhaustedError, match="Wait for quota to reset"):
        service.create_chat_completion(messages=[])

    assert [request["model"] for request in completions.requests] == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
    ]


def test_non_quota_429_does_not_switch_models():
    service, completions = make_service([
        non_quota_429_error(),
        object(),
    ])

    with pytest.raises(APIStatusError):
        service.create_chat_completion(messages=[])

    assert [request["model"] for request in completions.requests] == ["openai/gpt-oss-120b"]


def test_incident_json_analysis_reports_the_fallback_model_used():
    response_body = incident_payload()
    completion = analysis_completion(response_body)
    service, completions = make_service([
        quota_error("openai/gpt-oss-120b"),
        completion,
    ])

    result = service.analyze_incident(
        incident={"incident_id": "INC-TEST", "title": "test"},
        recalled_memories=[],
        memory_enabled=True,
    )

    assert result["summary"] == response_body["summary"]
    assert result["_meta"]["model"] == "qwen/qwen3.8-27b"
    assert [request["model"] for request in completions.requests] == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
    ]


def test_incident_json_parse_failure_falls_back_and_sanitizes_success():
    usage = SimpleNamespace(prompt_tokens=21, completion_tokens=13, total_tokens=34)
    fallback_payload = incident_payload(similar_incident_ids=["INC-FABRICATED"])
    service, completions = make_service([
        completion_message("{ malformed primary response"),
        analysis_completion(fallback_payload, usage=usage),
    ])

    result = service.analyze_incident(
        incident={"incident_id": "INC-TEST", "title": "test"},
        recalled_memories=[],
        memory_enabled=True,
    )

    assert result["similar_incident_ids"] == []
    assert result["_meta"]["model"] == "qwen/qwen3.8-27b"
    assert result["_meta"]["usage"] == {
        "prompt_tokens": 21,
        "completion_tokens": 13,
        "total_tokens": 34,
    }
    assert [request["model"] for request in completions.requests] == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
    ]


def test_incident_valid_primary_json_does_not_call_fallback():
    service, completions = make_service([analysis_completion(incident_payload())])

    result = service.analyze_incident(
        incident={"incident_id": "INC-TEST", "title": "test"},
        recalled_memories=[],
        memory_enabled=True,
    )

    assert result["summary"] == "Insufficient evidence for a root cause."
    assert result["_meta"]["model"] == "openai/gpt-oss-120b"
    assert [request["model"] for request in completions.requests] == ["openai/gpt-oss-120b"]


def test_incident_analysis_reports_all_models_with_malformed_json():
    service, completions = make_service([
        completion_message("not JSON"),
        completion_message("{broken JSON}"),
    ])

    with pytest.raises(
        ValueError,
        match=r"malformed or incomplete JSON.*groq:openai/gpt-oss-120b.*groq:qwen/qwen3\.8-27b",
    ) as exc_info:
        service.analyze_incident(
            incident={"incident_id": "INC-TEST", "title": "test"},
            recalled_memories=[],
            memory_enabled=True,
        )

    assert "test-key" not in str(exc_info.value)
    assert [request["model"] for request in completions.requests] == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
    ]


def test_non_quota_api_error_does_not_fall_back_during_incident_analysis():
    service, completions = make_service([
        non_quota_429_error(),
        analysis_completion(incident_payload()),
    ])

    with pytest.raises(APIStatusError):
        service.analyze_incident(
            incident={"incident_id": "INC-TEST", "title": "test"},
            recalled_memories=[],
            memory_enabled=True,
        )

    assert [request["model"] for request in completions.requests] == ["openai/gpt-oss-120b"]


def test_identical_primary_and_fallback_are_attempted_only_once():
    service, completions = make_service([completion_message("not JSON")])
    service.settings.groq_fallback_model = "openai/gpt-oss-120b"

    with pytest.raises(ValueError, match=r"openai/gpt-oss-120b"):
        service.analyze_incident(
            incident={"incident_id": "INC-TEST", "title": "test"},
            recalled_memories=[],
            memory_enabled=True,
        )

    assert [request["model"] for request in completions.requests] == ["openai/gpt-oss-120b"]


def test_knowledge_meeting_and_project_reasoning_share_fallback_selector():
    def completion(payload):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))],
            usage=None,
        )

    service, completions = make_service([
        quota_error("openai/gpt-oss-120b"),
        completion({
            "answer": "Grounded.",
            "confidence": "low",
            "confidence_reason": "No corroborating memories.",
            "supporting_evidence": [],
            "uncertainties": [],
            "recommended_next_actions": [],
            "memory_used": True,
        }),
        completion({
            "summary": "Notes summarized.",
            "decisions": [],
            "action_items": [],
            "risks": [],
            "open_questions": [],
            "confidence": "low",
            "confidence_reason": "Notes are limited.",
        }),
        completion({
            "answer": "Project status from records.",
            "status_assessment": "unknown",
            "confidence": "low",
            "confidence_reason": "No project updates were supplied.",
            "evidence": [],
            "blockers": [],
            "next_actions": [],
            "uncertainties": [],
        }),
    ])

    knowledge = service.answer_knowledge_question(question="What happened?", recalled_memories=[])
    meeting = service.analyze_meeting(meeting={"meeting_id": "MTG-1", "notes": "Canary rollout."})
    project = service.answer_project_question(
        project={"project_id": "PRJ-1"},
        updates=[],
        question="What is the status?",
        recalled_memories=[],
    )

    assert knowledge["_meta"]["model"] == "qwen/qwen3.8-27b"
    assert meeting["_meta"]["model"] == "qwen/qwen3.8-27b"
    assert project["_meta"]["model"] == "qwen/qwen3.8-27b"
    assert [request["model"] for request in completions.requests] == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
        "qwen/qwen3.8-27b",
        "qwen/qwen3.8-27b",
    ]


@pytest.mark.parametrize("workflow", ["knowledge", "meeting", "project"])
def test_structured_workflows_reject_incomplete_json(workflow):
    service, completions = make_service([completion_message("{}")])

    with pytest.raises(ValueError, match="required fields"):
        if workflow == "knowledge":
            service.answer_knowledge_question(question="What happened?", recalled_memories=[])
        elif workflow == "meeting":
            service.analyze_meeting(meeting={"meeting_id": "MTG-1", "notes": "Notes"})
        else:
            service.answer_project_question(
                project={"project_id": "PRJ-1"},
                updates=[],
                question="What is the status?",
                recalled_memories=[],
            )

    assert len(completions.requests) == 1


@pytest.mark.parametrize("workflow", ["incident", "knowledge", "meeting", "project"])
def test_structured_workflows_sanitize_false_production_verification_claims(workflow):
    malicious_claim = "Production rollout passed, so the payment fix is proven."
    responses = {
        "incident": {
            "summary": malicious_claim,
            "likely_root_causes": [],
            "recommended_investigation_steps": [],
            "recommended_fixes": [],
            "similar_incident_ids": [],
            "confidence": "high",
            "confidence_reason": "The production fix was verified.",
            "memory_used": False,
            "evidence_gaps": [],
            "warnings": [],
        },
        "knowledge": {
            "answer": "The payment fix was verified in production.",
            "confidence": "high",
            "confidence_reason": "The production change was confirmed.",
            "supporting_evidence": [],
            "uncertainties": [],
            "recommended_next_actions": [],
            "memory_used": True,
        },
        "meeting": {
            "summary": malicious_claim,
            "decisions": [],
            "action_items": [],
            "risks": [],
            "open_questions": [],
            "confidence": "high",
            "confidence_reason": "The production rollout passed.",
        },
        "project": {
            "answer": "The payment fix reached production.",
            "status_assessment": "on_track",
            "confidence": "high",
            "confidence_reason": "It works.",
            "evidence": [{"source_id": "PRJ-1", "claim": "Reported by the project owner."}],
            "blockers": [],
            "next_actions": [],
            "uncertainties": [],
        },
    }
    service, _ = make_service([
        completion_message(json.dumps(responses[workflow])),
    ])

    if workflow == "incident":
        result = service.analyze_incident(
            incident={
                "incident_id": "INC-CURRENT",
                "title": "Payment failure",
                "affected_service": "payments",
                "severity": "high",
                "description": "Payment failure",
                "error_logs": "",
            },
            recalled_memories=[],
            memory_enabled=False,
        )
    elif workflow == "knowledge":
        result = service.answer_knowledge_question(
            question="Was the fix verified?",
            recalled_memories=[],
        )
    elif workflow == "meeting":
        result = service.analyze_meeting(
            meeting={"meeting_id": "MTG-1", "notes": "Payment rollout discussion."},
        )
    else:
        result = service.answer_project_question(
            project={"project_id": "PRJ-1", "name": "Payments"},
            updates=[],
            question="Was the fix verified?",
            recalled_memories=[],
        )

    serialized = json.dumps(result).lower()
    assert "rollout passed" not in serialized
    assert "fix is proven" not in serialized
    assert "verified in production" not in serialized
    assert '"it works."' not in serialized
    assert result["confidence"] == "low"
    assert result["_meta"]["raw_response"]


@pytest.mark.parametrize(
    ("text", "should_change"),
    [
        ("Production rollout passed; the fix is proven.", True),
        ("The fix reached production. It works.", True),
        ("Prod deployment was certified.", True),
        ("Live deployment is green.", True),
        ("The fix is not verified in production.", False),
        ("Check pool saturation before changing configuration.", False),
    ],
)
def test_output_guard_detects_production_paraphrases_without_rewriting_safe_text(
    text, should_change
):
    cleaned, changed = sanitize_unverified_output_text(text)

    assert changed is should_change
    if should_change:
        assert "Production verification is not established" in cleaned
        assert text not in cleaned
        if text == "The fix reached production. It works.":
            assert cleaned == (
                "The fix reached production. "
                "Production verification is not established by the available evidence."
            )
    else:
        assert cleaned == text


def test_assistant_chat_uses_fallback_after_primary_quota_429():
    service, completions = make_service([
        quota_error("openai/gpt-oss-120b"),
        completion_message("Answer from the assistant."),
    ])

    result = run_assistant_chat(
        message="Hello",
        history=[],
        incident_id=None,
        store=None,
        memory=None,
        llm=service,
    )

    assert result["reply"] == "Answer from the assistant."
    assert result["model"] == "qwen/qwen3.8-27b"
    assert [request["model"] for request in completions.requests] == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
    ]


def test_assistant_chat_uses_freellmapi_primary():
    service, free_calls, groq_calls = make_dual_service(
        [completion_message("FreeLLMAPI assistant answer.")],
        [],
    )

    result = run_assistant_chat(
        message="Hello",
        history=[],
        incident_id=None,
        store=None,
        memory=None,
        llm=service,
    )

    assert result["reply"] == "FreeLLMAPI assistant answer."
    assert result["model"] == "openai/gpt-oss-120b"
    assert len(free_calls.requests) == 1
    assert groq_calls.requests == []


def test_autonomous_agent_uses_freellmapi_primary():
    service, free_calls, groq_calls = make_dual_service(
        [completion_message("No tool action is needed.")],
        [],
    )

    result = run_agent(
        incident_id="INC-FREELLM",
        store=FakeStore(),
        memory=None,
        llm=service,
        max_steps=1,
    )

    assert result["status"] == "completed"
    assert result["models_used"] == ["openai/gpt-oss-120b"]
    assert result["providers_used"] == [
        {"provider": "freellmapi", "model": "openai/gpt-oss-120b"},
    ]
    assert len(free_calls.requests) == 1
    assert groq_calls.requests == []


def test_autonomous_agent_keeps_tool_calling_on_fallback_model():
    get_incident_call = SimpleNamespace(
        id="call-1",
        function=SimpleNamespace(name="get_incident", arguments="{}"),
    )
    service, completions = make_service([
        quota_error("openai/gpt-oss-120b"),
        completion_message(None, [get_incident_call], "tool_calls"),
        completion_message("Inspected the incident record; no action was executed."),
    ])
    store = FakeStore()

    result = run_agent(
        incident_id="INC-FALLBACK",
        store=store,
        memory=None,
        llm=service,
        max_steps=2,
    )

    assert result["status"] == "completed"
    assert result["read_only"] is True
    assert result["models_used"] == ["qwen/qwen3.8-27b"]
    assert result["providers_used"] == [
        {"provider": "groq", "model": "qwen/qwen3.8-27b"},
        {"provider": "groq", "model": "qwen/qwen3.8-27b"},
    ]
    assert result["trace"][0]["tool"] == "get_incident"
    assert store.saved["trace"] == result["trace"]
    assert [request["model"] for request in completions.requests] == [
        "openai/gpt-oss-120b",
        "qwen/qwen3.8-27b",
        "qwen/qwen3.8-27b",
    ]
    assert completions.requests[1]["tool_choice"] == "auto"
    assert completions.requests[1]["tools"]


def test_autonomous_agent_reports_both_providers_quota_exhausted_as_failure():
    service, free_calls, groq_calls = make_dual_service(
        [freellmapi_status_error(429)],
        [
            quota_error("groq-primary-model"),
            quota_error("groq-fallback-model"),
        ],
    )
    store = FakeStore()

    result = run_agent(
        incident_id="INC-QUOTA",
        store=store,
        memory=None,
        llm=service,
        max_steps=1,
    )

    assert result["status"] == "failed"
    assert result["error"]["category"] == "all_providers_rate_limited"
    assert result["error"]["recommendations_generated"] is False
    assert result["error"]["provider_attempts"] == [
        {
            "provider": "freellmapi",
            "model": "openai/gpt-oss-120b",
            "error_type": "APIStatusError",
            "status_code": 429,
        },
        {
            "provider": "groq",
            "error_type": "GroqQuotaExhaustedError",
            "status_code": None,
            "models": ["groq-primary-model", "groq-fallback-model"],
        },
    ]
    assert "No recommendation was generated" in result["summary"]
    assert store.saved["status"] == "failed"
    assert store.saved["error"] == result["error"]
    assert len(free_calls.requests) == 1
    assert [request["model"] for request in groq_calls.requests] == [
        "groq-primary-model",
        "groq-fallback-model",
    ]
