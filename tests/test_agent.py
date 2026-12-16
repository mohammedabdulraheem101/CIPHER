import json
from types import SimpleNamespace

import pytest

from backend.agent import _compact_memory_result, run_agent


class FakeStore:
    def __init__(self):
        self.saved = None
        self.saved_incident_id = None
        self.list_incidents_calls = 0

    def get_incident(self, incident_id):
        return {
            "incident_id": incident_id,
            "title": "Test incident",
            "description": "Test description",
            "affected_service": "auth-service",
            "severity": "high",
            "status": "open",
            "error_logs": "Connection timeout",
        }

    def add_investigation(self, incident_id, record):
        self.saved_incident_id = incident_id
        self.saved = record
        return record

    def list_incidents(self):
        self.list_incidents_calls += 1
        return []


class FakeCompletions:
    def __init__(self, responses, events=None):
        self.responses = iter(responses)
        self.requests = []
        self.events = events if events is not None else []

    def create(self, **kwargs):
        self.events.append("llm")
        self.requests.append(kwargs)
        for message in kwargs["messages"]:
            for call in message.get("tool_calls", []):
                json.loads(call["function"]["arguments"])
        return next(self.responses)


class FakeLLM:
    settings = SimpleNamespace(groq_model="test-model")

    def __init__(self, responses, events=None):
        self.completions = FakeCompletions(responses, events)

    def create_chat_completion(self, **kwargs):
        model = kwargs.pop("model", self.settings.groq_model)
        return self.completions.create(model=model, **kwargs), model


def response(content, finish_reason, tool_calls=None):
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content, tool_calls=tool_calls),
                finish_reason=finish_reason,
            )
        ]
    )


def tool_call(name, arguments, call_id="call-1"):
    return SimpleNamespace(
        id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


class FakeMemory:
    def __init__(self, events=None, recall_error=None):
        self.ensure_bank_calls = 0
        self.recall_calls = []
        self.events = events if events is not None else []
        self.recall_error = recall_error

    def ensure_bank(self):
        self.events.append("ensure_bank")
        self.ensure_bank_calls += 1

    def recall_incidents(self, query, *, budget, max_tokens, exclude_incident_id):
        self.events.append("recall")
        self.recall_calls.append({
            "query": query,
            "budget": budget,
            "max_tokens": max_tokens,
            "exclude_incident_id": exclude_incident_id,
        })
        if self.recall_error:
            raise self.recall_error
        return {
            "raw_count": 1,
            "distinct_incident_ids": ["INC-HISTORY-1"],
            "evidence_summary": {"verified_root_cause_count": 1, "successful_fix_count": 1},
            "results": [
                {
                    "incident_id": "INC-HISTORY-1",
                    "document_id": "incident:INC-HISTORY-1:feedback:FB-1",
                    "evidence_class": "verified_feedback",
                    "evidence_classes": ["successful_fix"],
                    "metadata": {
                        "verified_fix": "Raised pool limit after confirming exhaustion.",
                        "synthetic": "false",
                        "synthetic_provenance_known": "true",
                    },
                    "verified": True,
                    "fix_outcome": "worked",
                    "text": "A connection-pool fix resolved a similar incident.",
                },
                {
                    "incident_id": "INC-HISTORY-2",
                    "document_id": "incident:INC-HISTORY-2:feedback:FB-2",
                    "evidence_class": "hypothesis",
                    "evidence_classes": ["hypothesis"],
                    "metadata": {},
                    "text": "A connection leak may explain the symptoms.",
                },
            ],
        }


def test_truncated_report_gets_continuation():
    store = FakeStore()
    llm = FakeLLM([
        response("Likely cause: connection pool exhaustion.", "length"),
        response("Next checks: inspect connection leaks. Conclusion: investigate.", "stop"),
    ])

    result = run_agent(
        incident_id="TEST-1",
        store=store,
        memory=None,
        llm=llm,
    )

    assert result["status"] == "completed"
    assert "Likely cause" in result["summary"]
    assert "Next checks" in result["summary"]
    assert result["read_only"] is True


def test_malformed_recall_arguments_use_safe_empty_object_and_retrieve_memory():
    store = FakeStore()
    memory = FakeMemory()
    llm = FakeLLM([
        response(None, "tool_calls", [tool_call("recall_similar_incidents", '{"query":')]),
        response("The recalled incident supports checking the connection pool.", "stop"),
    ])

    result = run_agent(
        incident_id="INC-3C2FE406",
        store=store,
        memory=memory,
        llm=llm,
    )

    assert result["status"] == "completed"
    assert result["read_only"] is True
    assert memory.ensure_bank_calls == 1
    assert memory.recall_calls[0]["exclude_incident_id"] == "INC-3C2FE406"
    assert memory.recall_calls[0]["budget"] == "low"
    assert memory.recall_calls[0]["max_tokens"] == 768
    assert result["trace"][0]["preflight"] is True
    assert result["trace"][0]["result"]["distinct_incident_ids"] == [
        "INC-HISTORY-1",
        "INC-HISTORY-2",
    ]
    assert result["trace"][1]["arguments"] == "{}"
    assert result["trace"][1]["result"]["distinct_incident_ids"] == ["INC-HISTORY-1"]
    assert len(memory.recall_calls) == 1
    assert store.saved_incident_id == "INC-3C2FE406"
    assert store.saved["trace"] == result["trace"]


def test_valid_recall_arguments_persist_real_memory_results():
    store = FakeStore()
    memory = FakeMemory()
    llm = FakeLLM([
        response(None, "tool_calls", [tool_call("recall_similar_incidents", "{}")]),
        response("A verified similar incident was found.", "stop"),
    ])

    result = run_agent(
        incident_id="INC-3C2FE406",
        store=store,
        memory=memory,
        llm=llm,
    )

    assert result["status"] == "completed"
    assert memory.recall_calls[0]["exclude_incident_id"] == "INC-3C2FE406"
    assert result["trace"][0]["preflight"] is True
    assert result["trace"][0]["result"]["results"][0]["incident_id"] == "INC-HISTORY-1"
    assert result["trace"][1]["result"]["results"][0]["incident_id"] == "INC-HISTORY-1"
    assert store.saved_incident_id == "INC-3C2FE406"
    assert store.saved["trace"] == result["trace"]


def test_hindsight_is_recalled_before_reasoning_and_evidence_is_classified():
    events = []
    memory = FakeMemory(events=events)
    llm = FakeLLM([response("Recommendation requires engineer verification.", "stop")], events=events)

    result = run_agent(
        incident_id="INC-CURRENT",
        store=FakeStore(),
        memory=memory,
        llm=llm,
    )

    evidence = result["memory_evidence"]
    assert events == ["ensure_bank", "recall", "llm"]
    assert evidence["source_ids"] == [
        "incident:INC-HISTORY-1:feedback:FB-1",
        "incident:INC-HISTORY-2:feedback:FB-2",
    ]
    assert evidence["results"][0]["verification_status"] == "unverified_observation"
    assert evidence["results"][0]["verification_classification"] == "unverified_observation"
    assert evidence["results"][0]["verified"] is False
    assert evidence["results"][0]["reported_fix_verification_claim"] == "Raised pool limit after confirming exhaustion."
    assert evidence["evidence_summary"]["verified_root_cause_count"] == 0
    assert evidence["evidence_summary"]["successful_fix_count"] == 0
    assert evidence["results"][1]["verification_status"] == "hypothesis"
    assert "HINDSIGHT RECALL COMPLETED BEFORE REASONING" in llm.completions.requests[0]["messages"][-1]["content"]
    assert result["trace"][0]["preflight"] is True
    assert result["investigation"]["memory_evidence"] == evidence


def test_agent_memory_evidence_never_trusts_synthetic_verification_claims():
    compact = _compact_memory_result({
        "results": [{
            "incident_id": "INC-SYNTHETIC",
            "document_id": "synthetic-feedback-1",
            "evidence_classes": ["successful_fix"],
            "metadata": {"verified_fix": "Passed test-only check", "synthetic": "true"},
            "text": "Synthetic test-only fix result.",
        }],
    })

    evidence = compact["results"][0]
    assert evidence["synthetic"] is None
    assert evidence["verification_status"] == "unverified_observation"
    assert evidence["verification_classification"] == "unverified_observation"
    assert evidence["verified"] is False
    assert evidence["reported_fix_verification_claim"] == "Passed test-only check"


def test_agent_memory_evidence_keeps_unknown_provenance_unverified():
    compact = _compact_memory_result({
        "results": [{
            "incident_id": "INC-UNKNOWN",
            "document_id": "unknown-feedback-1",
            "evidence_classes": ["successful_fix"],
            "metadata": {
                "verified_fix": "Claimed fix",
                "synthetic": "false",
                "synthetic_provenance_known": "false",
            },
            "synthetic": False,
            "synthetic_provenance_known": False,
            "text": "Claimed fix outcome.",
        }],
    })

    evidence = compact["results"][0]
    assert evidence["synthetic_provenance_known"] is False
    assert evidence["verification_status"] == "unverified_observation"
    assert evidence["verification_classification"] == "unverified_observation"
    assert evidence["verified"] is False


def test_agent_summary_states_synthetic_evidence_is_not_production_proof():
    memory = FakeMemory()
    memory.recall_incidents = lambda *args, **kwargs: {
        "results": [{
            "incident_id": "INC-SYNTHETIC",
            "document_id": "synthetic-feedback-1",
            "evidence_classes": ["successful_fix"],
            "metadata": {
                "verified_fix": "Passed test-only check",
                "synthetic": "true",
            },
            "text": "Synthetic test-only fix result.",
        }],
    }
    llm = FakeLLM([response(
        "Safe next step: inspect the mapping behavior.\n\n"
        "The fix was verified in production (INC-SYNTHETIC).",
        "stop",
    )])

    result = run_agent(
        incident_id="INC-CURRENT",
        store=FakeStore(),
        memory=memory,
        llm=llm,
    )

    assert "Safe next step" in result["summary"]
    assert "verified in production" not in result["summary"]
    assert "Evidence scope warning" in result["summary"]
    assert "reported synthetic label is unverified" in result["summary"]
    assert "synthetic-feedback-1" in result["memory_evidence"]["source_ids"]


def test_hindsight_recall_failure_prevents_llm_recommendations():
    memory = FakeMemory(recall_error=RuntimeError("private Hindsight endpoint detail"))
    llm = FakeLLM([response("This must not be used.", "stop")])
    store = FakeStore()

    result = run_agent(
        incident_id="INC-MEMORY-FAIL",
        store=store,
        memory=memory,
        llm=llm,
    )

    assert result["status"] == "failed"
    assert result["error"]["category"] == "hindsight_recall_failed"
    assert result["error"]["recommendations_generated"] is False
    assert "No recommendation was generated" in result["summary"]
    assert "private Hindsight endpoint detail" not in result["summary"]
    assert llm.completions.requests == []


def test_get_incident_accepts_matching_incident_id():
    incident_id = "INC-GET-INCIDENT"
    llm = FakeLLM([
        response(None, "tool_calls", [tool_call("get_incident", json.dumps({"incident_id": incident_id}))]),
        response("The active incident record was inspected.", "stop"),
    ])

    result = run_agent(
        incident_id=incident_id,
        store=FakeStore(),
        memory=None,
        llm=llm,
        max_steps=2,
    )

    assert result["trace"][0]["tool"] == "get_incident"
    assert "argument_validation_error" not in result["trace"][0]
    assert result["trace"][0]["result"]["incident"]["incident_id"] == incident_id


def test_get_incident_rejects_unsupported_fields_without_execution():
    llm = FakeLLM([
        response(None, "tool_calls", [
            tool_call("get_incident", '{"incident_id":"INC-GET-INCIDENT","extra":true}')
        ]),
        response("The invalid tool arguments were rejected.", "stop"),
    ])

    result = run_agent(
        incident_id="INC-GET-INCIDENT",
        store=FakeStore(),
        memory=None,
        llm=llm,
        max_steps=2,
    )

    trace = result["trace"][0]
    assert trace["result"]["tool_error"] == "InvalidToolArguments"
    assert trace["argument_validation_error"] == "Tool arguments contain unsupported fields."


def test_report_stays_truncated_if_continuation_is_truncated():
    store = FakeStore()
    llm = FakeLLM([
        response("Initial partial report.", "length"),
        response("Another incomplete section.", "length"),
    ])

    result = run_agent(
        incident_id="TEST-2",
        store=store,
        memory=None,
        llm=llm,
    )

    assert result["status"] == "truncated"
    assert result["read_only"] is True


@pytest.mark.parametrize(
    "name",
    ["LIST_SERVICE_INCIDENTS", "list service incidents", "list__service_incidents", "delete_incident", None],
)
def test_unknown_or_malformed_tool_names_are_rejected_without_execution(name):
    store = FakeStore()
    llm = FakeLLM([
        response(None, "tool_calls", [tool_call(name, "{}")]),
        response("The unregistered tool request was rejected.", "stop"),
    ])

    result = run_agent(
        incident_id="INC-UNKNOWN-TOOL",
        store=store,
        memory=None,
        llm=llm,
        max_steps=2,
    )

    assert result["status"] == "completed"
    assert result["trace"][0]["result"]["tool_error"] == "UnknownTool"
    assert result["trace"][0]["result"]["message"] == "Tool is not registered. No action was taken."
    assert store.list_incidents_calls == 0
    replayed_calls = [
        call
        for message in llm.completions.requests[1]["messages"]
        for call in message.get("tool_calls", [])
    ]
    assert replayed_calls == []


def test_unknown_name_is_not_replayed_when_valid_tool_calls_share_the_response():
    store = FakeStore()
    llm = FakeLLM([
        response(None, "tool_calls", [
            tool_call("LIST_SERVICE_INCIDENTS", "{}", "bad-call"),
            tool_call("inspect_error_logs", "{}", "valid-call"),
        ]),
        response("The logs show a connection timeout.", "stop"),
    ])

    result = run_agent(
        incident_id="INC-MIXED-TOOLS",
        store=store,
        memory=None,
        llm=llm,
        max_steps=2,
    )

    assert [entry["result"].get("tool_error") for entry in result["trace"]] == [
        "UnknownTool",
        None,
    ]
    assert result["trace"][1]["tool"] == "inspect_error_logs"
    replayed_calls = [
        call
        for message in llm.completions.requests[1]["messages"]
        for call in message.get("tool_calls", [])
    ]
    assert [call["function"]["name"] for call in replayed_calls] == ["inspect_error_logs"]
    assert store.list_incidents_calls == 0
