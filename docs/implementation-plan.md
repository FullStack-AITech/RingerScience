# Implementation plan

How I would take the application from the current prototype to production. The target system
is described in [design.md](design.md).

## 1. Where it stands today

The prototype is a single working endpoint over the provided dataset, held in memory.

| Carries over to production unchanged | Replaced |
| --- | --- |
| The `POST /v1/drafts` request and response contract | In-memory records, by PostgreSQL |
| The error envelope and request ids | Hand-written BM25, by hybrid retrieval behind the same `Retriever` interface |
| `DraftService`, including citation verification | The mock LLM, by provider adapters behind the same `LLMClient` interface |
| The separation of API, service, retrieval and LLM | Workbook loading at start-up, by the ingestion pipeline |
| Record ids derived from source links | |
| The test structure | |

## 2. What I would build first, and why

**A thin slice through the whole system for one client, with measurement, before any breadth.**
Concretely: ingest the AbbVie file into PostgreSQL, retrieve from it, generate with a real
model, and score the results with a first evaluation set.

Three reasons for this order:

1. **Quality is the main risk, and it cannot be judged without real output.** Whether drafts
   sound like the client and stay faithful to sources is unknowable until a real model runs on
   real retrieved content. Everything else in the plan is well-understood engineering.
2. **Evaluation has to exist before tuning starts.** Without a baseline, every change to a
   prompt or to retrieval is a matter of opinion. With one, it is a number.
3. **Ingestion comes before retrieval because retrieval quality depends on data quality.** The
   sample file showed blank rows, truncated text and inconsistent labels. Those need handling
   before anything is built on top.

One thing I would not defer: **`tenant_id` and row-level security are in the schema from the
first migration**, even while there is only one tenant. Adding a column later is easy.
Retrofitting isolation onto queries written without it is where leaks come from.

## 3. Phases and milestones

The timeline assumes two engineers and scales roughly with team size. Each phase ends with
something that can be demonstrated.

### Phase 1: persistent, repeatable ingestion (weeks 1 to 2)

- Repository, CI pipeline running the existing tests, local environment with PostgreSQL in a
  container.
- Schema and migrations, including `tenant_id` and row-level security.
- Ingestion pipeline for the workbook format: column mapping, validation, rejects table,
  upsert on natural key, content hashing, run summary.
- Topic and audience normalisation tables, seeded from the sample.
- Integration tests for ingestion.

**Milestone:** the AbbVie file is ingested twice in CI and the second run reports zero
inserted, zero updated. A file with a deliberately broken row reports that row as rejected,
with a reason, and loads the rest.

### Phase 2: real retrieval and generation (weeks 3 to 4)

- Chunking and embedding as a queue stage; keyword and vector indexes.
- Hybrid retrieval implementing `Retriever`.
- First provider adapter implementing `LLMClient`, with structured output, timeouts and retries.
- Prompts, version 1, for both content types.
- Per-request checks: citations, format, figures and names.
- Drafts and references stored.
- Evaluation set, version 0: held-out reconstruction cases and retrieval metrics using the
  analyst topic labels.

**Milestone:** grounded drafts for AbbVie, end to end, in the development environment. A
recorded evaluation baseline for retrieval recall, groundedness and citation precision. A
review session with Ringer on thirty sample drafts.

### Phase 3: multiple clients and security (weeks 5 to 6)

- Sign-in, token verification, roles.
- Tenant onboarding: creates the tenant, its partitions, its S3 prefix and its settings.
- Tenant isolation test suite.
- Per-tenant rate limits and quotas; audit log for platform-staff access.
- Ingestion API: upload URLs and run status.

**Milestone:** two tenants in staging with different data. The isolation suite passes on every
build. A security review of the isolation design with whoever owns security at Ringer.

### Phase 4: production readiness (weeks 7 to 8)

- Infrastructure as code for staging and production; deployment pipeline with automatic
  rollback.
- Fallback provider, circuit breaker, concurrency limits.
- Dashboards and alarms for service, LLM, quality and ingestion metrics.
- Sampled LLM-judged evaluation running in the background.
- Load tests: 100 concurrent users; a synthetic million-record ingestion and retrieval against
  it.
- Runbooks for the alarms that can fire.

**Milestone:** staging holds the agreed latency and error-rate targets under the 100-user load
test, with a million-record tenant present. A provider outage is simulated and requests
continue on the fallback.

### Phase 5: pilot and iteration (weeks 9 to 10)

- A small group of real users on AbbVie content.
- Feedback capture: ratings and final published text.
- Prompt and retrieval iteration driven by evaluation scores and pilot feedback, using the
  release process for prompt and model changes.
- Go or no-go review against exit criteria agreed with Ringer at the start of the pilot.

**Milestone:** pilot exit criteria met; general release decision.

### After release

In priority order: background jobs for press releases, response caching with corpus-version
invalidation, retrieval across content types, additional content types.

## 4. Testing approach

Tests are written with each feature, not in a phase of their own. The layers are set out in
[design.md, section 10](design.md#10-testing-and-deployment). What gates what:

| Gate | Must pass |
| --- | --- |
| Every pull request | Unit, integration (real PostgreSQL), API and tenant isolation tests |
| A pull request that changes a prompt, model, chunking or retrieval | The above, plus the offline evaluation suite with no regression beyond threshold |
| Promotion to production | The above, plus a smoke test in staging |
| Each phase milestone | The demonstration described for that phase |
| Before the pilot | Load tests and the simulated provider outage |

Two principles behind this:

- **Deterministic behaviour gets exact tests; model behaviour gets thresholds.** Ingestion,
  validation, isolation and citation checking either work or do not, and are asserted exactly.
  Draft quality is measured across a set of cases against a baseline, because a single output
  proves little.
- **Tests never call a live model in the main run.** Provider adapters are tested against
  recorded responses. Live calls happen only in the evaluation suite, where they are the point.

## 5. Key risks

| Risk | Why it matters | Mitigation |
| --- | --- | --- |
| A draft states something the sources do not support | For a pharmaceutical client, an invented efficacy figure or approval claim is a regulatory problem, not just an embarrassment | Grounding rule in the prompt; figure and name check on every request; groundedness scoring; human review stays mandatory; curated "must never" cases in the evaluation set |
| Drafts do not sound like the client | Brand voice is the product, and it is subjective | Early review session in phase 2; real examples as style sources; held-out reconstruction scoring; the client's own reviewers in the pilot |
| Client data is messier than the sample | The sample already has truncated text, blank rows and inconsistent labels; other clients will differ in other ways | Per-source column mapping; validation with a reject report the client can act on; reject-rate threshold; agreeing a delivery format with each client |
| Retrieval is slow or inaccurate at a million records | This is the assumption I cannot verify on paper | Synthetic million-record test in phase 4, pulled earlier if phase 2 results look marginal; the `Retriever` interface allows moving to a search service without touching the rest |
| One client's data reaches another | The most damaging failure a multi-tenant product can have | Row-level security from the first migration; isolation suite on every build; build fails if a tenant table lacks a policy; external security review |
| LLM provider outage, rate limiting or price change | The product stops, or costs move, for reasons outside our control | Fallback provider; circuit breaker; per-tenant quotas and budget alarms; pinned model versions |
| A provider retires or silently changes a model | Quality shifts with no change on our side | Pinned versions; nightly evaluation against production configuration; the prompt and model release process |
| Instructions hidden in a prompt or in ingested content | The model could be steered away from the grounding rules | Sources and user input delimited as data; structured output; output checks that do not depend on the model behaving |
| The plan slips because requirements are unclear | Several design choices depend on answers below | Open questions raised in week 1; the phase 2 review session as an early checkpoint |

## 6. Open questions for Ringer

**Data**

1. How will client data arrive in production: files like this one, an export from a social
   listening platform, or a feed from Ringer's own warehouse? Is each delivery a full snapshot
   or only what changed?
2. How are deleted or corrected posts signalled?
3. Is the link a reliable unique identifier for every source, or is there a platform id I
   should use instead?
4. Eleven press releases in the sample are cut off at Excel's cell limit. Can the full text be
   supplied in another format?
5. Are topics and audience meant to be a fixed list? If so, who owns it, and should users be
   able to filter or steer drafts by them?

**Product**

6. Who are the users: Ringer's analysts, or the client's own communications team? This decides
   how sign-in works and how much of the interface needs to exist.
7. What happens to a draft after it is generated? Is there a review and approval step the
   application should support or hand over to?
8. Should a draft in one format be able to draw on another, for example a tweet announcing a
   press release?
9. Should high-engagement posts be preferred as examples, or is every post equally "on brand"?
10. Is replying to other accounts in scope? I excluded replies from the style corpus.
11. Which content types come next?

**Constraints**

12. Which LLM providers are approved, and do clients need to approve them individually? Are
    there data residency or retention requirements?
13. What response time is acceptable for a press release? This decides whether background jobs
    move into the first release.
14. How many clients are expected in the first year, and is there a target cost per draft?
15. Can prompts and drafts be retained and used for evaluation, and for how long?
16. Does Ringer already have an identity provider, a cloud environment and deployment
    standards that this should fit into?
