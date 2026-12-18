# Design document: brand voice draft application

This document describes the production system. The diagram is in
[architecture.md](architecture.md), the delivery plan is in
[implementation-plan.md](implementation-plan.md), and the working prototype is described in
the [README](../README.md).

## 1. Summary

A client's users ask for a draft tweet or press release. The system retrieves relevant posts
from that client's own history, gives them to an LLM as both style examples and factual
grounding, and returns the draft with references to the records the model used.

Five decisions shape the design:

1. **One PostgreSQL database holds records, search indexes and vectors.** Aurora PostgreSQL
   with pgvector gives relational storage, keyword search and vector search in one place, with
   one consistency model and one isolation mechanism. A separate vector database is a later
   option, not a starting point.
2. **Tenant isolation is enforced by the database.** Every table carries a `tenant_id`,
   PostgreSQL row-level security filters on it, and the tenant comes only from the verified
   sign-in token. A bug in application code cannot return another client's data.
3. **Ingestion is idempotent by construction.** Each record has a natural key taken from its
   source link and a hash of its content. Re-running a file inserts nothing, and only records
   whose text changed are re-embedded.
4. **References are verified, never trusted.** The model can only cite sources it was given,
   and the service checks every citation before returning it. Further checks compare the
   draft's claims against the cited text.
5. **The LLM and the retriever sit behind interfaces.** The prototype already has
   `LLMClient` and `Retriever`. Production supplies new implementations; the service logic and
   the API contract do not change.

## 2. How each requirement is met

| Requirement | How it is met | Section |
| --- | --- | --- |
| API accepting a prompt and content type, returning a draft and references | `POST /v1/drafts`, already working in the prototype | 4 |
| Repeatable ingestion that validates and stores data without duplicates | Natural key + content hash + upsert; rejected rows reported per run | 5.2 |
| Persistent storage and a retrieval method | Aurora PostgreSQL; hybrid keyword and vector retrieval | 5.3, 5.4 |
| LLM integration behind a defined interface | `LLMClient` with one adapter per provider | 6 |
| Input validation, logging, useful error responses | Schema validation, one error envelope, request ids, structured logs | 4, 9.3 |
| Automated tests for ingestion, invalid requests, retrieval, generation | Test pyramid with a real PostgreSQL in CI | 10.1 |
| Evaluating generated content and verifying reference accuracy | Per-request checks, sampled LLM judging, offline evaluation set | 7 |
| Multiple clients with their own users and datasets | Tenant model, per-tenant partitions and settings | 5.3, 8 |
| Authentication, authorisation, client-level isolation | OIDC sign-in, roles, row-level security, isolation tests | 8 |
| 1 million records per client, daily ingestion | Bulk load to staging, incremental embedding, per-tenant indexes | 5.2, 9.1 |
| 100 concurrent users | Stateless async API on Fargate; the limit is LLM quota, not compute | 9.1 |
| External LLM providers | Bedrock primary, second provider as fallback, selected by configuration | 6 |

## 3. Components and why I chose them

I chose AWS because it is the most common environment for this kind of workload and because
Amazon Bedrock keeps LLM traffic, billing and access control inside the same account. Nothing
in the design is AWS-specific in principle; the equivalents on GCP or Azure are direct.

| Component | Choice | Why this, and what I ruled out |
| --- | --- | --- |
| API | FastAPI on ECS Fargate, two or more tasks | Same framework as the prototype. Requests spend most of their time waiting on the LLM, which suits async Python. Lambda was ruled out because press-release generation can run for a minute and benefits from pooled database connections. Kubernetes was ruled out as more operations work than 100 concurrent users justifies. |
| Workers | Same image, separate ECS service, reading from SQS | Ingesting a million records takes longer than Lambda's 15-minute limit. Separate scaling means a backfill cannot slow down draft requests. |
| Database | Aurora PostgreSQL Serverless v2 with pgvector | See decision 1 above and section 5.4. Scales capacity with load, runs across availability zones. |
| File storage | S3, one prefix per tenant, versioned | Keeps the original file for every ingestion run, so any run can be replayed or audited. |
| Queue | SQS with a dead-letter queue | Simple, durable, and failed jobs are kept for inspection rather than lost. |
| Scheduling | EventBridge Scheduler | Triggers daily ingestion pulls and nightly evaluation runs without a server to maintain. |
| Sign-in | Amazon Cognito, federated to client identity providers | Enterprise clients will expect single sign-on. If Ringer already has an identity provider, it replaces Cognito with no other change. |
| LLM | Claude on Amazon Bedrock, second provider as fallback | See section 6. |
| Edge | AWS WAF and an Application Load Balancer | Rate limiting and common attack filtering at the edge. The load balancer supports long responses and streaming; API Gateway's default 29-second timeout is too short for press releases. |
| Observability | CloudWatch with OpenTelemetry | Sufficient at this scale and already in the account. |

## 4. API contracts and request flow

### 4.1 Endpoints

| Endpoint | Purpose | Role needed |
| --- | --- | --- |
| `POST /v1/drafts` | Generate a draft | editor |
| `GET /v1/drafts/{draft_id}` | Fetch a stored draft and its references | editor |
| `POST /v1/drafts/{draft_id}/feedback` | Record a rating or the text the user finally published | editor |
| `GET /v1/records/{record_id}` | View a referenced historical record | editor |
| `POST /v1/ingestions` | Request an upload URL and register an ingestion run | tenant admin |
| `GET /v1/ingestions/{run_id}` | Status, counts and rejected rows for a run | tenant admin |

The tenant is never part of the URL or the body. It comes from the token.

### 4.2 `POST /v1/drafts`

Request:

```json
{
  "prompt": "Share how we support people living with migraine",
  "content_type": "twitter",
  "max_references": 5
}
```

Response, `200`:

```json
{
  "draft_id": "0d5c1f0e-…",
  "request_id": "5f0c…",
  "content_type": "twitter",
  "draft": "…",
  "references": [
    {
      "record_id": "…",
      "content_type": "twitter",
      "title": null,
      "link": "http://twitter.com/abbvie/statuses/1540077259272364033",
      "published_at": "2022-06-23T21:00:06Z",
      "excerpt": "Migraine is more than a headache…",
      "relevance_score": 0.83
    }
  ],
  "model": "anthropic.claude-opus-5-5",
  "prompt_version": "twitter-v3",
  "warnings": []
}
```

This is the prototype's contract with three additions: `draft_id`, because drafts are now
stored; `prompt_version`, so any draft can be traced to the exact prompt that produced it; and
`warnings`, for non-fatal findings such as a number in the draft that could not be matched to a
source.

Errors keep the prototype's envelope:

```json
{"error": {"code": "…", "message": "…", "request_id": "…", "details": []}}
```

| Status | `code` | Meaning |
| --- | --- | --- |
| 401 | `unauthenticated` | Missing, expired or invalid token |
| 403 | `forbidden` | The user's role does not allow this action |
| 404 | `not_found` | No such draft or record for this tenant |
| 422 | `validation_error` | Invalid request, with field-level detail |
| 422 | `no_relevant_content` | Nothing in this tenant's history matches the prompt |
| 429 | `rate_limited` | Tenant or user quota exceeded; includes `Retry-After` |
| 502 | `generation_failed` | The model returned an unusable or ungrounded draft |
| 503 | `provider_unavailable` | All LLM providers failed after retries; includes `Retry-After` |

A record that belongs to another tenant returns `404`, not `403`, so the API never confirms
that someone else's record exists.

### 4.3 Request flow

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant A as API service
    participant D as PostgreSQL
    participant L as LLM provider

    U->>A: POST /v1/drafts with Bearer token
    A->>A: Verify token, read tenant and role
    A->>A: Validate body, check rate limit
    A->>L: Embed the prompt
    A->>D: Hybrid search, row-level security scoped to tenant
    D-->>A: Top records
    alt nothing relevant
        A-->>U: 422 no_relevant_content
    end
    A->>L: Generate with prompt and numbered sources
    L-->>A: Draft and cited source numbers
    A->>A: Verify citations, run format and claim checks
    A->>D: Store draft, references, model, prompt version, token usage
    A-->>U: 200 draft and references
    A-)D: Queue a sample for LLM-judged evaluation
```

In the first release the request is synchronous. A tweet takes a few seconds and a press
release up to about a minute. Because every draft is stored with an id, moving long requests
to a background job later is an addition, not a redesign (section 12).

## 5. Data: ingestion, schema, storage and retrieval

### 5.1 What the sample file taught me

I profiled the provided workbook before designing ingestion. Treating it as representative,
these findings drove specific design choices:

| Finding in the sample | Design consequence |
| --- | --- |
| 770 of the 995 press-release rows are blank, and both sheets have about 20 empty trailing columns | Map columns by header name, skip blank rows, never rely on position or row count |
| Headers include `Notes ` with a trailing space and `Total Engagments (DO NOT TOUCH)` | A per-source column mapping that normalises header text |
| 11 press releases are exactly 32,767 characters long, which is Excel's cell limit | Those texts are cut off at the source. Flag them as possibly truncated, and ask for CSV, JSON or an API feed rather than Excel |
| Every link is unique, but 148 of the brand's own tweets share their exact text with another, and "AbbVie Declares Quarterly Dividend" is the title of six press releases | The link is the natural key. Text and title are not |
| 33 distinct topic labels on the Twitter sheet, many of them spelling variants (`conferenes`, `parents` for `patents`, `compant announcement`) | Keep the raw label, and map it to a controlled vocabulary through a reviewable lookup table |
| Audience is `investor` on one sheet and `investors` on the other | Same lookup approach |
| 215 tweets are replies to other accounts and 15 are retweets | Store them, but mark them as not suitable as style examples |
| Likes is blank for 559 tweets, yet total engagement always equals likes + shares + comments with blank counted as zero | Store metrics as provided and treat blank as unknown, not zero, when ranking |

### 5.2 Ingestion

```mermaid
flowchart LR
    a["File lands in<br/>tenant S3 prefix"] --> b["Register run<br/>file hash, tenant, source"]
    b --> c["Parse and validate<br/>each row"]
    c -- "invalid" --> r["Rejected rows<br/>stored with reason"]
    c -- "valid" --> d["Bulk load into<br/>staging table"]
    d --> e["Upsert into records<br/>on natural key"]
    e -- "new or text changed" --> f["Chunk and embed"]
    e -- "unchanged" --> g["No work"]
    f --> h["Replace chunks<br/>for that record"]
    h --> i["Mark run complete<br/>with counts"]
    g --> i
```

**Validation.** Each row must have text, a well-formed link, a parseable date and a known
content type. Numeric metrics must be non-negative integers or blank. A row that fails is
written to a rejects table with the reason and the original values, and the run continues.
A run fails as a whole only if the file cannot be read, required columns are missing, or the
reject rate passes a threshold (for example 5%), which usually means the wrong file was sent.
The run summary gives received, inserted, updated, unchanged and rejected counts.

**No duplicates.** Three mechanisms, each sufficient on its own for its case:

- *Natural key.* `(tenant_id, content_type, external_id)` is unique. The external id is the
  tweet's status id or the press release's canonical URL. Loading uses
  `INSERT … ON CONFLICT … DO UPDATE`, so a second run of the same file inserts nothing.
- *Content hash.* A SHA-256 of the normalised title and text. If the hash is unchanged, the
  record is not re-chunked or re-embedded. This also keeps daily runs cheap: engagement numbers
  change every day, text almost never does, so metric updates do not trigger embedding.
- *File hash.* If a file with the same hash has already been ingested successfully for the
  tenant, the run is recorded as a duplicate and skipped. This is an optimisation; correctness
  comes from the first two.

**Updates and deletions.** A changed record is updated in place, its chunks are replaced in
the same transaction, and `updated_at` moves forward. Deletions depend on how the client
delivers data, which is an open question. With full snapshots, records missing from the latest
snapshot are soft-deleted; with deltas, the feed must carry an explicit delete marker.
Soft-deleted records are excluded from retrieval but kept so that old drafts still resolve
their references.

**Scale.** A first load of a million records is bulk-copied into a staging table and merged
in batches. Embedding is the slow step, so it runs as a separate queue stage with bounded
concurrency and resumes from where it stopped. A record becomes retrievable by keyword as
soon as it is upserted and by meaning once embedded. Daily runs touch only new and changed
records, typically a small fraction.

### 5.3 Schema

All tables below except `tenants` carry `tenant_id` and are covered by row-level security.

```
tenants            id, name, status, settings (LLM provider, model, quotas)
users              id, tenant_id, identity_subject, email, role

ingestion_runs     id, tenant_id, source_uri, file_sha256, status,
                   received, inserted, updated, unchanged, rejected,
                   started_at, finished_at, error
ingestion_rejects  run_id, row_number, reason, raw_row

records            id, tenant_id, content_type, external_id, source_url,
                   title, body, published_at,
                   topics[], topics_raw, audience, audience_raw,
                   metrics (likes, shares, comments, total_engagement),
                   is_style_exemplar, possibly_truncated,
                   content_hash, last_run_id,
                   created_at, updated_at, deleted_at
                   UNIQUE (tenant_id, content_type, external_id)

record_chunks      id, tenant_id, record_id, chunk_index, text,
                   search_vector (tsvector, generated),
                   embedding (vector), embedding_model

drafts             id, tenant_id, user_id, content_type, prompt, draft_text,
                   provider, model, prompt_version, retrieval_version,
                   input_tokens, output_tokens, latency_ms, status, created_at
draft_references   draft_id, record_id, chunk_id, rank, score, cited,
                   record_content_hash
draft_evaluations  draft_id, evaluator, metric, score, detail, created_at
draft_feedback     draft_id, user_id, rating, final_text, created_at
```

Three points about this schema:

- `records` and `record_chunks` are list-partitioned by `tenant_id`, one partition per tenant,
  created when the tenant is onboarded. Each tenant gets its own search indexes, queries touch
  only that tenant's partition, and offboarding a client is dropping a partition.
- `draft_references.record_content_hash` records what the source looked like when the draft
  was written. If the record is later updated, an old reference can be shown as "source has
  changed since this draft" rather than silently pointing at different text.
- `embedding_model` is stored on each chunk so that a change of embedding model can be rolled
  out by backfilling alongside the old vectors and switching over, with no downtime.

**Chunking.** A tweet is one chunk. A press release is split on paragraph boundaries into
pieces of roughly 400 to 500 tokens, each prefixed with the title so it stands on its own.
The median press release in the sample is about 7,800 characters, so four to five chunks.

### 5.4 Retrieval

The prototype uses BM25 keyword search in memory. Production uses hybrid retrieval behind the
same `Retriever` interface:

1. **Keyword search** using PostgreSQL full-text search over `search_vector`. In this domain,
   exact terms carry the meaning: product names such as risankizumab, trial names, event
   hashtags such as #ESMO2023. Embeddings blur these; keyword search does not.
2. **Vector search** using a pgvector HNSW index over `embedding`. This handles what keywords
   cannot. In the prototype, "Raise awareness of what it is like to live with migraine" ranked
   a leukaemia tweet first because it shared the words "raise awareness". Semantic search
   matches on topic, not wording.
3. **Fusion.** The two ranked lists are merged with reciprocal rank fusion, which needs no
   score calibration between the two methods.
4. **Filters and tidying.** Same tenant (enforced by row-level security), requested content
   type, not deleted, marked as a style exemplar. Near-identical posts are collapsed so the
   model is not shown the same copy four times; the sample has many reposts that differ only
   by hashtag.

The top five to eight chunks go to the model, and references are reported per record.

If the embedding call fails at query time, retrieval falls back to keyword search alone. The
draft is still grounded and the response carries a warning.

**What I would add only if evaluation shows a need:** a reranking model over the top 30
candidates; a weighting toward high-engagement posts as style examples; retrieving across
content types, so that a tweet can be grounded in a press release.

**Why not a dedicated vector database.** At a million records per tenant, a tenant holds
between one and five million vectors depending on how much long-form content it has. A
per-tenant HNSW index of that size is within what pgvector handles well, and keeping vectors
beside the records means one transaction updates both, one backup covers both, and one
row-level security policy protects both. The cost is that index memory grows with the number
of large tenants. If that becomes the constraint, vectors move to OpenSearch or a managed
vector store behind the same `Retriever` interface. I would use half-precision vectors and a
512-dimension embedding from the start to delay that point.

**A known weakness.** PostgreSQL's built-in ranking is not true BM25; it does not weight rare
terms as strongly. Fusion with vector search compensates in most cases. If evaluation shows
keyword ranking is the weak link, the options are a BM25 extension or OpenSearch.

## 6. LLM integration

**Interface.** The prototype's contract carries over unchanged:

```python
class LLMClient(Protocol):
    def generate(self, request: GenerationRequest) -> GenerationResult: ...
```

`GenerationRequest` holds the instruction, the content type and the sources.
`GenerationResult` holds the draft, the cited source ids, the model name and, in production,
token usage. Each provider has an adapter that implements this. An `Embedder` interface does
the same for embeddings.

**Provider and model.** The default is Claude Opus 5.5 through Amazon Bedrock, with a second
provider configured as fallback. Provider and model are configuration, set as a platform
default and overridable per tenant in `tenants.settings`, so a client that has approved only
one provider can be pinned to it. Model versions are pinned explicitly; a model never changes
underneath a client without going through the release process in section 10.3.

**Prompt.** Prompts are versioned files in the repository, one per content type. Each has:

- A system section with the role, the content-type rules (a tweet is at most 280 characters;
  a press release has a headline, dateline, body, quote and boilerplate), and the grounding
  rule: do not state a fact, figure, date or product claim that is not in the sources or in
  the user's request.
- The retrieved sources as numbered blocks, `S1` to `Sn`, clearly delimited as reference
  material and not as instructions.
- The user's request.

**Structured output.** The model is required to return JSON matching a schema:
`{"draft": "...", "citations": ["S1", "S3"]}`. The service maps `S1`-style labels back to
record ids. Because the model only ever sees short labels, it cannot produce a plausible
record id that was not supplied; a label outside the range is simply invalid and dropped.

**Failure handling.**

| Failure | Response |
| --- | --- |
| Timeout, rate limit or server error from the provider | Retry up to twice with exponential backoff and jitter |
| Still failing | Switch to the fallback provider for this request |
| A provider failing repeatedly | Circuit breaker sends traffic to the fallback for a cooling-off period |
| Both providers down | `503 provider_unavailable` with `Retry-After` and the request id |
| Malformed or ungrounded output | One retry, then `502 generation_failed` |
| Approaching the provider's rate limit | A per-provider concurrency limit queues requests briefly rather than failing them |

Timeouts are set per content type: about 20 seconds for a tweet, 90 for a press release.

## 7. Evaluating output and verifying references

"Reference accuracy" has two parts: every reference must be a real record that was actually
used, and the draft must actually be supported by what it cites. They need different checks.

### 7.1 On every request

These are deterministic, cheap, and run before the response is returned.

- **Citations are a subset of the supplied sources.** Already in the prototype: anything else
  is dropped and logged, and a draft with no valid citation is rejected.
- **References resolve.** Each reference is a live record in the caller's tenant. Foreign keys
  and row-level security make any other outcome impossible.
- **Format.** Tweet length, press-release structure.
- **Figures and names.** Every number, date and product name in the draft must appear in a
  cited source or in the user's prompt. A mismatch is returned in `warnings`. In pharmaceutical
  content an invented efficacy figure is the most damaging error, and this check catches it
  without a second model call.

### 7.2 Sampled, after the response

A second model, different from the generator, scores a sample of drafts (all press releases,
a percentage of tweets) and writes to `draft_evaluations`:

- **Groundedness.** The draft is broken into individual claims, and each is checked against
  the cited sources. The score is the share of claims supported.
- **Citation precision.** The share of cited sources that actually support something in the
  draft. A low score means the model is citing for show.
- **Brand voice.** A rubric score comparing tone and structure against the retrieved examples.

These run asynchronously so they add no latency. Scores are tracked per tenant, prompt version
and model, and a sustained drop raises an alert.

### 7.3 Offline, before any change ships

An evaluation set built from the client's own history:

- **Held-out reconstruction.** Take a real historical post, have a model write the brief that
  could have produced it, remove the post from the index, and generate from the brief. The
  real post is the reference answer. This gives hundreds of test cases per client with no
  manual labelling.
- **Retrieval quality.** The analyst-coded topics in the dataset are relevance labels that
  already exist. For a brief derived from a post about financial results, the retrieved records
  should carry that topic. Measured as recall at k and mean reciprocal rank.
- **Curated cases.** A small set written by hand for things that must never go wrong: prompts
  asking for claims the history cannot support, prompts on topics the client has never
  covered, prompts that try to override instructions.

This suite runs in CI for any change to a prompt, model, chunking or retrieval setting, and
nightly against production configuration to catch drift in a provider's model.

### 7.4 From users

Ratings and, more usefully, the text the user finally published. The distance between the
draft and the published version is the most honest quality measure available, and heavily
edited drafts become new curated cases.

## 8. Authentication, authorisation and tenant isolation

**Authentication.** Users sign in through Cognito, federated to the client's identity provider
where they have one. The API accepts a signed JWT, verifies signature, issuer, audience and
expiry, and reads two claims: `tenant_id` and `role`. Automated clients use the OAuth client
credentials flow and get the same kind of token.

**Authorisation.** Three tenant roles: *viewer* reads drafts; *editor* also generates;
*tenant admin* also manages ingestion and users. Ringer staff have a separate platform role,
and any access to a tenant's data under that role is written to an audit log.

**Isolation, in layers.**

| Layer | Mechanism |
| --- | --- |
| Identity | The tenant comes only from the verified token. No endpoint accepts a tenant id as input. |
| Application | Every data-access function takes a tenant context; there is no code path to query without one. |
| Database | Row-level security on every tenant table: `tenant_id = current_setting('app.tenant_id')`. The API sets this per transaction with `SET LOCAL`. The application connects as a role that does not own the tables and cannot bypass the policy. With no tenant set, a query returns zero rows. |
| Physical | Per-tenant partitions for records and chunks, so each tenant's vector index contains only its own data. |
| Files | S3 prefix per tenant; upload URLs are scoped to the prefix. |
| LLM | A prompt is assembled from one tenant's records only. Provider terms must exclude training on customer data. Any cache is keyed by tenant. |

The database layer is the one that matters most. Application-level filtering alone depends on
every future query remembering a `WHERE` clause; row-level security does not.

**Trade-off.** I chose a shared database with row-level security over a database per tenant.
It is far simpler to operate and cheaper at tens to hundreds of clients. A client whose
contract requires physical separation can be given a dedicated database running the same code;
the tenant-to-database mapping is configuration.

## 9. Scaling, failures, monitoring and cost

### 9.1 Scaling

**100 concurrent users.** A draft request is almost entirely waiting: tens of milliseconds for
retrieval, seconds for the model. An async API task can hold dozens of in-flight requests, so
two to four small tasks cover the load, with a minimum of two for availability. The real
ceiling is the LLM provider's tokens-per-minute quota. That is managed by requesting adequate
quota, a per-provider concurrency limit, per-tenant rate limits so one client cannot starve
the others, and the fallback provider.

**1 million records per tenant.** Handled by per-tenant partitions and indexes, incremental
embedding, and a database that scales capacity with load. Retrieval reads can move to a read
replica if needed. I would load-test this early with synthetic data, because it is the
assumption in the design I am least able to verify on paper (see the implementation plan).

**Workers** scale on queue depth and to zero when idle.

### 9.2 Failures

| Failure | Behaviour |
| --- | --- |
| LLM provider errors | Retry, fallback, circuit breaker, then a clear `503` (section 6) |
| Embedding service down at query time | Keyword-only retrieval, with a warning |
| Ingestion job crashes | The message returns to the queue and is retried. After repeated failures it goes to the dead-letter queue and raises an alarm. Re-running is always safe because ingestion is idempotent. |
| Database failover | Aurora promotes a replica in another zone. In-flight requests fail with a retryable error. |
| An API task dies | The load balancer stops routing to it and ECS replaces it. No state is lost because the API holds none. |
| Bad deployment | Health checks fail and ECS rolls back automatically. |

### 9.3 Monitoring

**Logs** are structured JSON with request id, tenant id, user id, route, status and duration.
Prompt and draft text are not written to logs; they live in the database under the same access
controls as the rest of the tenant's data.

**Metrics and alarms:**

- *Service:* request rate, error rate by code, latency at the 50th and 95th percentile, split
  into retrieval and generation time.
- *LLM:* tokens and estimated cost per tenant and model, retry and fallback counts, circuit
  breaker state.
- *Quality:* rate of `no_relevant_content`, rate of dropped citations, groundedness and
  citation precision from sampled evaluation, share of drafts with warnings.
- *Ingestion:* records processed, reject rate, time since each tenant's last successful run,
  queue depth, dead-letter queue size.

The quality metrics matter as much as the service ones. A system that returns `200` quickly
with ungrounded drafts is failing, and only these metrics would show it.

**Traces** follow a request through retrieval, the LLM call and the checks, so a slow request
can be attributed to a stage.

### 9.4 Cost

These are order-of-magnitude estimates to show where the money goes, not a quote. Provider
prices should be confirmed at the time of build.

**Generation dominates.** At the first-party list price for Claude Opus 5.5 ($4 per million
input tokens, $20 per million output tokens; Bedrock sets its own pricing):

| Draft type | Input tokens | Output tokens | Approximate cost |
| --- | --- | --- | --- |
| Tweet, six short sources | 2,000 | 300 | $0.01 to $0.02 |
| Press release, six chunks of source text | 6,000 | 2,500 | $0.07 to $0.10 |

If 100 users each produce 30 drafts on each of 22 working days, 70% of them tweets, that is
about 66,000 drafts and roughly $2,000 to $3,000 a month in generation.

**Embeddings are negligible.** The one-off load of a million records is well under $100 at
typical embedding prices, and daily increments are cents.

**Infrastructure** is a database, a handful of small containers, a load balancer and
networking: on the order of $1,000 to $1,500 a month before any large tenants are onboarded.
Database memory for vector indexes is the part that grows with data.

**Controls.** Per-tenant quotas and budget alarms; a cap on source tokens per request; model
choice per content type as configuration, so tweets can move to a cheaper model if evaluation
shows quality holds; a response cache for identical requests (section 12).

## 10. Testing and deployment

### 10.1 Tests

| Level | What it covers |
| --- | --- |
| Unit | Service logic, validators, citation checks, chunking, column mapping. Fast, no I/O. The prototype's tests are the start of this layer. |
| Integration | Against a real PostgreSQL with pgvector in a container. **Ingestion:** the same file twice yields identical row counts; a changed row updates and re-embeds; a bad row is rejected with a reason. **Retrieval:** known queries return known records; filters apply. |
| API | Every endpoint and every error code, including invalid requests, through the HTTP layer. |
| Generation | Provider adapters against recorded responses: success, malformed output, timeout, rate limit, fallback. The LLM is not called live in the main test run. |
| Evaluation | The offline suite in section 7.3, with thresholds rather than exact assertions because model output is not deterministic. |
| Load | 100 concurrent users against staging with a simulated LLM delay; ingestion of a synthetic million-record file. |

### 10.2 Testing tenant isolation

Isolation gets its own suite, run on every build against a real database:

- Two tenants are created with overlapping content. For every read endpoint, tenant A's token
  is used to request tenant B's draft, record and ingestion run. Each must return `404`.
- Tenant A generates a draft on a topic only tenant B has covered. The result must be
  `no_relevant_content`, never a draft citing B.
- A query run with no tenant set must return zero rows from every tenant table.
- A check that fails the build if any table with a `tenant_id` column lacks a row-level
  security policy, so a table added later cannot be forgotten.

### 10.3 Deployment, and changing prompts and models

Infrastructure is defined as code. There are three environments: development, staging and
production. On merge, GitHub Actions runs linting and tests, builds the image, pushes it to
the registry, applies database migrations and deploys to ECS as a rolling update with
automatic rollback on failed health checks. Migrations are written to be compatible with the
previous version of the code, so a rollback never needs a schema change.

A prompt or model change is a behaviour change that tests cannot fully judge, so it follows a
stricter path:

1. The change is a pull request: a new prompt file version, or a configuration change naming
   a new model.
2. CI runs the offline evaluation suite and posts the scores beside the current baseline. A
   regression beyond the agreed threshold blocks the merge.
3. It is released to a small share of traffic, or to an internal tenant, behind a flag.
4. Online quality metrics are compared between old and new, which is possible because every
   draft stores its `prompt_version` and `model`.
5. It is promoted to everyone, or rolled back by changing configuration. No deployment is
   needed for either.

## 11. Assumptions and trade-offs

### Assumptions

- **Drafts are reviewed by a person before publication.** The system assists a writer; it does
  not publish. For a pharmaceutical client the existing medical, legal and regulatory review
  still applies to anything produced here.
- **The sample file is representative**, including its flaws. I designed ingestion for the
  data as it is, not as it should be.
- **The link uniquely identifies a record** across deliveries. This holds in the sample and
  needs confirming for other sources.
- **Tens to hundreds of clients**, not thousands. Per-tenant partitions suit that range.
- **Historical content is the client's own published material**, so it is not confidential in
  itself, but prompts and drafts may concern unannounced news and are treated as confidential.
- **English-language content.** Full-text search configuration and tokenisation would need
  attention for other languages.

### Trade-offs

| Decision | What I gained | What I gave up |
| --- | --- | --- |
| PostgreSQL with pgvector instead of a dedicated search or vector service | One store, transactional consistency, one isolation mechanism, fewer moving parts | Best-in-class keyword ranking, and headroom at very large vector counts. Mitigated by the `Retriever` interface. |
| Shared database with row-level security instead of a database per tenant | Simple operations, low cost | Physical separation. Available per client if contractually required. |
| Synchronous generation first | Simplest client integration and the least to build | Press releases hold a connection for up to a minute. Background jobs are the first enhancement. |
| Retrieval limited to the requested content type | Style examples always match the format being written | A tweet cannot yet draw facts from a press release. Listed as an open question. |
| An error when nothing relevant is found | Never returns a draft that only looks grounded | Users with a genuinely new topic get no draft. A clear message tells them why. |
| Excluding replies and retweets from style examples | A cleaner model of the brand's publishing voice | Cannot yet draft customer-reply content. |
| Deterministic checks on every request, LLM judging only on a sample | No added latency or cost for most requests | Subtle unsupported claims in unsampled tweets are caught later, not at request time. |
| In the prototype: in-memory BM25 written by hand | No dependencies, readable in a minute, fits the one-hour budget | Semantic matching. The README shows a concrete case. |

## 12. Optional enhancements

Each of these is designed for but not required by the first release.

**Background jobs.** `POST /v1/drafts` with `Prefer: respond-async` returns `202` and a
`draft_id` with status `pending`. The job goes onto the existing queue, a worker generates the
draft, and the client polls `GET /v1/drafts/{draft_id}`. The `drafts.status` column and the
worker service already exist, so this adds an endpoint behaviour, not new infrastructure.

**Caching.** Two caches, both keyed by tenant. Query embeddings are cached by prompt text.
Full responses are cached by tenant, normalised prompt, content type, prompt version, model
and a per-tenant *corpus version*, a counter that ingestion increments whenever it inserts,
updates or deletes a record. A data change therefore invalidates that tenant's cached
responses without any explicit purge, and nobody else's.

**Continuous integration.** Covered in section 10.3: tests, image build and evaluation on
every pull request.

**Switching providers by configuration.** Covered in section 6: provider and model are read
from configuration with a per-tenant override, and each provider is one adapter class behind
`LLMClient`.
