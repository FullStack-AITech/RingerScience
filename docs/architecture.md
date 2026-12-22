# Architecture diagram

The production system on AWS. The reasoning behind each component is in
[design.md](design.md).

![Production architecture on AWS](architecture.png)

The image is also available as [architecture.svg](architecture.svg). The same system as a
Mermaid diagram, which GitHub renders directly:

```mermaid
flowchart LR
    user["Client users<br/>web UI or API client"]
    feed["Client data feed<br/>file drop or scheduled pull"]
    cicd["GitHub Actions<br/>test, build, deploy"]

    subgraph aws["AWS, one account per environment, VPC across two availability zones"]
        direction LR
        cognito["Amazon Cognito<br/>sign-in, SSO federation,<br/>JWT with tenant and role"]
        waf["AWS WAF +<br/>Application Load Balancer"]

        subgraph ecs["ECS Fargate, one container image, two services"]
            api["API service<br/>FastAPI, stateless,<br/>2+ tasks, autoscaled"]
            worker["Worker service<br/>ingestion, embedding, evaluation,<br/>scaled on queue depth"]
        end

        s3[("S3<br/>raw files,<br/>one prefix per tenant")]
        sqs[["SQS queue<br/>+ dead-letter queue"]]
        scheduler["EventBridge Scheduler<br/>daily ingestion,<br/>nightly evaluation"]
        db[("Aurora PostgreSQL + pgvector<br/>records, chunks, drafts, references<br/>row-level security,<br/>one partition per tenant")]
        ops["CloudWatch + OpenTelemetry<br/>logs, metrics, traces, alarms"]
        secrets["Secrets Manager + KMS"]
        ecr["ECR image registry"]
    end

    subgraph llm["External LLM providers, behind LLMClient and Embedder interfaces"]
        bedrock["Amazon Bedrock<br/>generation + embeddings<br/>(primary)"]
        fallback["Second provider<br/>(fallback)"]
    end

    user -- "(1) sign in" --> cognito
    user -- "(2) POST /v1/drafts<br/>Bearer JWT" --> waf --> api
    api -- "(4) hybrid retrieval,<br/>scoped to tenant" --> db
    api -- "(3) embed prompt,<br/>(5) generate draft" --> bedrock
    api -. "on failure" .-> fallback
    api -- "(6) store draft<br/>+ references" --> db

    feed -- "(A) upload" --> s3
    s3 -- "(B) object created" --> sqs
    scheduler -- "scheduled jobs" --> sqs
    sqs -- "(C) job" --> worker
    worker -- "(D) read file" --> s3
    worker -- "(F) embed new and<br/>changed records" --> bedrock
    worker -- "(E) idempotent upsert" --> db

    cicd --> ecr --> ecs
    api -.-> ops
    worker -.-> ops
    api -.-> secrets
    worker -.-> secrets
```

## Reading the diagram

**Draft request, steps 1 to 6.** A user signs in through Cognito and receives a token that
names their tenant and role. The API validates the token and the request, embeds the prompt,
retrieves relevant records for that tenant only, generates the draft, checks the citations the
model returned against the records it was given, stores the draft, and responds.

**Ingestion, steps A to F.** A file arrives in the tenant's S3 prefix. That puts a job on the
queue. A worker validates the file, upserts the records, and embeds only the ones that are new
or whose text changed. Running the same file again changes nothing.

**Three boundaries worth pointing out.**

- The API and the worker are the same codebase and container image with different start
  commands. They scale independently, so a large ingestion never slows down draft requests.
- Tenant isolation is enforced in the database, not only in application code. See
  [design.md, section 8](design.md#8-authentication-authorisation-and-tenant-isolation).
- Everything that calls an LLM provider goes through an interface, so switching or adding a
  provider is a configuration change and one adapter class.
