from fastapi.testclient import TestClient

from app.llm import LLMError
from app.main import create_app
from app.service import DraftService


def test_successful_request_returns_draft_and_references(client):
    response = client.post(
        "/v1/drafts",
        json={"prompt": "Raise awareness of living with migraine", "content_type": "twitter"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["content_type"] == "twitter"
    assert body["draft"] and len(body["draft"]) <= 280
    assert body["model"] == "mock-llm-v1"
    assert body["request_id"] == response.headers["x-request-id"]

    references = body["references"]
    assert references[0]["record_id"] == "tw-1"
    assert references[0]["link"].startswith("http://twitter.com/abbvie/statuses/")
    assert all(reference["content_type"] == "twitter" for reference in references)


def test_content_type_selects_which_records_are_referenced(client):
    response = client.post(
        "/v1/drafts",
        json={"prompt": "Announce migraine study results", "content_type": "press_release"},
    )

    assert response.status_code == 200
    assert [reference["record_id"] for reference in response.json()["references"]] == ["pr-1"]


def test_invalid_content_type_is_rejected_with_field_level_detail(client):
    response = client.post(
        "/v1/drafts", json={"prompt": "Raise awareness of migraine", "content_type": "linkedin"}
    )

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["request_id"]
    assert [detail["field"] for detail in error["details"]] == ["content_type"]
    assert "twitter" in error["details"][0]["message"]


def test_missing_and_blank_fields_are_rejected(client):
    response = client.post("/v1/drafts", json={"prompt": "   "})

    assert response.status_code == 422
    fields = {detail["field"] for detail in response.json()["error"]["details"]}
    assert fields == {"prompt", "content_type"}


def test_prompt_with_no_matching_history_is_a_clear_error(client):
    response = client.post(
        "/v1/drafts", json={"prompt": "Quantum computing roadmap", "content_type": "twitter"}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "no_relevant_content"


def test_llm_failure_is_reported_as_bad_gateway(retriever):
    class FailingLLM:
        def generate(self, request):
            raise LLMError("provider timed out")

    with TestClient(create_app(DraftService(retriever, FailingLLM()))) as failing_client:
        response = failing_client.post(
            "/v1/drafts", json={"prompt": "Raise awareness of migraine", "content_type": "twitter"}
        )

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "generation_failed"


def test_malformed_json_is_rejected(client):
    response = client.post(
        "/v1/drafts", content="{not json", headers={"content-type": "application/json"}
    )

    assert response.status_code == 422
    assert response.json()["error"]["details"] == [
        {"field": "body", "message": "The request body is not valid JSON."}
    ]
