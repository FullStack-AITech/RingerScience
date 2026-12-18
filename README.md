# Brand voice draft API

Take-home submission for the Ringer Sciences AI Engineer technical interview.

A client sends a prompt and a content type (`twitter` or `press_release`). The API finds
relevant posts in the client's historical content, passes them to an LLM, and returns a draft
together with references to the historical records it was grounded in.

| Deliverable | Where |
| --- | --- |
| 1. Practical implementation | `app/`, `tests/`, this README |
| 2. Architecture diagram | [docs/architecture.md](docs/architecture.md) |
| 3. Design document | [docs/design.md](docs/design.md) |
| 4. Assumptions and trade-offs | [docs/design.md, section 11](docs/design.md#11-assumptions-and-trade-offs) |
| 5. Implementation plan | [docs/implementation-plan.md](docs/implementation-plan.md) |

## Run it

Requires Python 3.10 or newer. The dataset is not included in this repository. Copy the
provided workbook (`Data Engineer-AbbVie AI Data Collection.xlsx`) into the project root, or
set `DATASET_PATH` to its location.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

uvicorn app.main:app --reload
```

The API is then at <http://127.0.0.1:8000>, with interactive docs at
<http://127.0.0.1:8000/docs>.

```bash
curl -s -X POST http://127.0.0.1:8000/v1/drafts \
  -H 'content-type: application/json' \
  -d '{"prompt": "Share how we support people living with migraine", "content_type": "twitter", "max_references": 3}'
```

```json
{
  "request_id": "5f0c…",
  "content_type": "twitter",
  "draft": "[MOCK DRAFT] Share how we support people living with migraine #migraine #MigraineAwarenessWeek",
  "references": [
    {
      "record_id": "tw-1540077259272364033",
      "content_type": "twitter",
      "title": null,
      "link": "http://twitter.com/abbvie/statuses/1540077259272364033",
      "published_at": "2022-06-23T21:00:06",
      "excerpt": "Migraine is more than a headache. Hear the stories of people living with migraine and how we’re committed to finding new options.",
      "relevance_score": 10.3664
    }
  ],
  "model": "mock-llm-v1"
}
```

This is the real output for that request, with the request id shortened and the second and
third references omitted.

## Run the tests

```bash
pytest
```

Sixteen tests, about a second. They cover a successful request, invalid requests,
retrieval, citation checking, and loading the provided workbook. The API, service and
retrieval tests use a five-record fixture, so they do not depend on the workbook.

## The endpoint

`POST /v1/drafts`

| Field | Type | Rules |
| --- | --- | --- |
| `prompt` | string | Required, 3 to 2,000 characters after trimming |
| `content_type` | string | Required, `twitter` or `press_release` |
| `max_references` | integer | Optional, 1 to 10, default 5 |

Unknown fields are rejected, so a misspelt field name is reported instead of ignored.

Every error uses one envelope, and every response carries an `x-request-id` header that
matches the log lines for that request:

```json
{
  "error": {
    "code": "validation_error",
    "message": "The request is invalid.",
    "request_id": "3b7d…",
    "details": [
      {"field": "content_type", "message": "Input should be 'twitter' or 'press_release'"}
    ]
  }
}
```

| Status | `code` | When |
| --- | --- | --- |
| 422 | `validation_error` | A field is missing, malformed or out of range, or the body is not JSON |
| 422 | `no_relevant_content` | Nothing in the historical content matches the prompt |
| 502 | `generation_failed` | The LLM failed, or returned a draft with no valid citations |
| 500 | `internal_error` | Anything unexpected |

## How it is put together

```
app/
  main.py       HTTP only: routing, error envelope, request id, request logging
  schemas.py    Request and response contracts (Pydantic)
  service.py    Application logic: retrieve, generate, verify references
  retrieval.py  Retriever interface and an in-memory BM25 implementation
  llm.py        LLMClient interface and the mock implementation
  dataset.py    Reads the workbook into records
  models.py     Shared domain types
```

`DraftService` depends on two interfaces, `Retriever` and `LLMClient`, and knows nothing about
HTTP. Moving to production means supplying different implementations of those two interfaces;
the service and the API contract stay as they are.

Four decisions worth knowing about:

- **References are verified, not assumed.** The LLM returns the ids of the records it used.
  The service only returns an id as a reference if it was among the records actually supplied
  to the model. Anything else is dropped and logged, and a draft with no valid citations is an
  error.
- **No match is an error, not an ungrounded draft.** The product promise is content grounded
  in the client's history, so quietly returning a draft based on nothing would mislead the user.
- **Record ids come from the source link.** A tweet's id is its status id and a press
  release's id is a hash of its URL, so loading the same file twice yields the same ids. This
  is the property the production ingestion process relies on to avoid duplicates.
- **Replies and retweets are left out.** 215 of the 1,244 tweets are replies to other accounts
  and 15 are retweets. Neither is an example of the brand's own publishing voice.

## Left out on purpose

The brief says a database, frontend, authentication, live LLM and cloud deployment are not
needed for this part. Records are held in memory and the index is rebuilt at start-up, which
takes well under a second for this file. The design document covers how each of these is
handled in production.

## Known limitation

Retrieval is keyword-based. It handles product names and event hashtags well, but it cannot
tell the topic of a prompt from its wording: before I widened the stopword
list, "Raise awareness of what it is like to live with migraine" ranked a leukaemia tweet first
because that tweet also said "raise awareness". The production design uses hybrid keyword and
semantic retrieval for this reason; see [docs/design.md, section 5.4](docs/design.md#54-retrieval).
