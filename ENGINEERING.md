# Unqueued engineering guide

This guide explains how to run, trace, operate and change Unqueued. It combines the system overview with a detailed walkthrough of the AI pipeline below. The [glossary](GLOSSARY.md) defines the domain language, and the [LangGraph tutorial](docs/langgraph-tutorial.md) introduces the graph incrementally.

## System boundaries

Unqueued is a long-running polling worker. `app.poller` owns the loop, `app.pipeline` coordinates processing and delivery for a message, and `app.ai.graph` makes a decision. Gmail and PostgreSQL are external systems, while OpenAI supplies structured classifications and drafts. Python controls routing, validation, delivery and Handoff. FastAPI exposes health checks and serves the read-only Operator dashboard. Supabase Auth verifies Operator sessions and FastAPI checks each user's ID against the installation's allowlist. The worker runs independently.

A Gmail thread identifies a ticket; an inbound Gmail message identifies an event. PostgreSQL claims each event so concurrent workers cannot process the same message at once. Gmail and PostgreSQL do not share a transaction: a staged decision and stable outgoing Message-ID support recovery after an uncertain send. An unconfirmed delivery is handed off rather than automatically sent a second time. A PostgreSQL session lock releases when the worker disconnects, allowing the next poll to reclaim an event left in `processing`. Upgrade all workers together so they use the same lock.

## Configuration and operations

Copy `.env.example` to `.env` if needed. Set `DATABASE_URL`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REFRESH_TOKEN`, and `OPENAI_API_KEY`. `CLASSIFIER_MODEL` and `AGENT_MODEL` override the model IDs; `POLL_INTERVAL_SECONDS` controls the loop. The code default for polling is 60 seconds, while the example file sets 30. `app/config.py` defines application settings; the OpenAI integration reads its API key from the environment. `scripts/get_refresh_token.py` and `scripts/gmail_check.py` assist with Gmail setup and inspection. Do not commit credentials.

Use a development database and dedicated test inbox. Migrations change the selected database, publishing replaces its active Client setup, and the poller can send real replies. Customer email content can reach the configured model provider. The playground calls the model and database without sending Gmail. The graph diagram and offline unit tests run locally.

### Manage the Client setup

Each installation serves one Client and uses a dedicated PostgreSQL database and Gmail mailbox. For a new Client, fork the repository, configure the deployment's credentials, and run `uv run alembic upgrade head`. Copy the [service Client example](examples/service-client.json), then supply the Client's identity, tone, supported topics, Handoff rules, acknowledgement text, and approved facts with HTTPS sources.

```powershell
uv run python -m scripts.client_setup validate client.json
uv run python -m scripts.client_setup publish client.json
uv run python -m scripts.client_setup show
```

`validate` checks the file locally. `publish` validates again and replaces the whole active setup in one transaction. An invalid file leaves the previous setup active. To revise a setup, save the JSON returned by `show`, edit it, and publish it again. Republishing an earlier export restores that setup.

For the existing guitar shop, migrate its current database and run `uv run python -m scripts.seed_knowledge_base` to publish the bundled setup while retaining support history. The worker requires a published setup at startup.

## Persistence and implementation choices

`app/models.py` maps the Client setup and support record tables. `tickets` stores thread-level status and category; `messages` stores inbound and outbound bodies; `events` stores message-level claims, attempts, errors and decision metadata; `knowledge_base` stores section, title and content. `app/db.py` performs PostgreSQL operations with SQLAlchemy. Its write helpers use separate transactions, so reading the sequence in `app/pipeline.py` matters when reasoning about partial failures. `migrations/versions/` holds Alembic schema revisions.

Mailbox guards in `app/guards.py` skip sent and self-addressed messages, automatic submissions, and bulk or list mail. The Gmail adapter extracts message content and history, sends threaded replies, and manages labels. An escalated thread remains with a colleague until its `needs-human` label is removed. The event is finished before the `ai-processed` label is applied, allowing a later poll to repair a failed label operation without rerunning the decision.

The `client_setup` table stores the installation's published Client settings and approved facts together in one JSONB row. The Operator command validates a complete setup and replaces that row in one transaction. A request reads the row once and uses that version for classification, retrieval, writing, review, and sender identity. Gmail credentials remain deployment settings. The legacy knowledge table is retained by the migration, and the worker retrieves published facts from the active setup.

The guitar shop seed command builds its setup from the checked-in Markdown and shop defaults. Retrieval uses the selected topic, with additional exact-model checks for the guitar catalog example. Every factual entry requires an approved source URL. A valid citation identifies an approved entry. Evaluate separately whether the source supports each generated claim.

When changing structured outputs, consider schemas, prompts, graph rules, and tests together. Publish an updated Client setup to change approved facts. For the bundled guitar shop, update its source Markdown and rerun the seed command. Run the offline tests first, use the disposable PostgreSQL suite for persistence and delivery changes, and use synthetic messages for live model evaluations.

---

## Overview

Unqueued is a customer support worker for one Client per installation. It polls Gmail, drafts
answers from the Client's published PostgreSQL setup, and hands policy-sensitive conversations
to a colleague. LangGraph runs the decision workflow, LangChain calls OpenAI,
and Pydantic validates the data passed between stages. Python decides what the
poller sends and which cases need human review.

## Quick start

From the repository root, install dependencies and draw the actual workflow
without connecting to Gmail, Postgres, or OpenAI.

```powershell
uv sync --locked
uv run python -m scripts.try_pipeline --graph
uv run python -m unittest tests.test_ai_pipeline -v
```

For a live model run, copy `.env.example` to `.env` if needed. Fill in the
development database URL, Gmail OAuth settings, and `OPENAI_API_KEY`. Migrate
the database and seed the knowledge base before running a sample.

```powershell
uv run alembic upgrade head
uv run python -m scripts.seed_knowledge_base
uv run python -m scripts.try_pipeline "What is the difference between the AZES31 and AZES40 bridges?"
```

The seeded snapshot covers 73 models from the Ibanez Asia catalog across AZ,
AZES, AZS, Q, S, and Artcore. It includes the official source for each model.
The seed command publishes the bundled guitar shop setup in one transaction.

The sample prints a `Decision` without reading or sending Gmail. To test actual
delivery, point the Gmail credentials at a dedicated test inbox and run
`uv run python -m app.poller`. From a separate test address, send these messages.

1. “Compare the AZES31 and AZES40 bridges.” Expect a comparison with both Ibanez links.
2. “Does my AZ Essentials have a tremolo?” Expect a model-code question. Reply
   “AZES40” in the same thread and check that the answer includes the model source.
3. “The neck on my guitar is cracked.” Expect an acknowledgement and the
   `needs-human` label.

## From polling to delivery

```mermaid
flowchart TD
    A["poll_once() · list unprocessed inbox messages"] --> B["handle_message() · claim Gmail message ID"]
    B -->|Finished or retries exhausted| C["Apply ai-processed"]
    B -->|In progress| Z["Return"]
    B -->|Claimed| D["process() · fetch email and apply mailbox guards"]
    D -->|Filtered| K["Finish event as skipped"]
    D -->|Eligible| E["Upsert ticket, save inbound email, fetch thread"]
    E -->|Human-owned thread or newer eligible email| K
    E -->|New decision| F["Build SupportRequest and call decide()"]
    E -->|Staged decision from a prior attempt| Y["Look for the reply in Gmail Sent"]
    F --> G["Classify → retrieve → draft → apply Python policy"]
    G --> H["Stage Decision in Postgres, then send Decision.reply"]
    H --> I["Record outbound email and update ticket"]
    Y -->|Found| I
    Y -->|Delivery unconfirmed| L["Escalate ticket and apply needs-human"]
    I -->|Automated answer| J["Mark ticket answered"]
    I -->|Handoff| L
    J --> M["Finish event as processed"]
    L --> M
    K --> C
    M --> C
```

The **Gmail message ID** identifies one processing event. The **Gmail thread
ID** identifies the support ticket. `handle_message()` claims the event before
processing and allows up to three attempts. It commits the finished event
before applying `ai-processed`. The `needs-human` label leaves the thread with
a colleague until the label is removed.

The main boundary is `decide(SupportRequest) → Decision`. Before the call,
`process()` gathers the current email and prior thread context. After it, the
poller sends the approved answer or the handoff acknowledgement. It stages the
decision before sending so a retry can look for the same outgoing message by
its RFC `Message-ID`. If delivery is still unconfirmed, the retry hands off the
thread without automatically sending again.

### Inside the AI workflow

1. **Classify.** OpenAI identifies the topic, language, exact model codes when
   relevant, and whether the email needs a person.
2. **Retrieve.** Python loads shop policies and the relevant catalog or care
   entries from Postgres. An explicit model comparison can use entries from
   different guitar families.
3. **Draft.** OpenAI proposes an answer, a focused clarification, or a handoff.
4. **Decide.** Python validates approved evidence, appends official Ibanez links
   to factual replies, and sends handoffs through the existing Gmail workflow.

## Read the code in this order

| Step | File | What to follow |
| --- | --- | --- |
| 1. Find work | [app/poller.py](app/poller.py) and [app/gmail.py](app/gmail.py) | `main() → poll_once() → list_new_message_ids()`. Pick one inbound message ID and follow it. |
| 2. Claim and prepare | [app/pipeline.py](app/pipeline.py), [app/db.py](app/db.py), and [app/guards.py](app/guards.py) | `handle_message() → start_event() → process()`. Read through the guards, inbound save, and creation of `SupportRequest`. |
| 3. Follow the graph | [app/ai/graph.py](app/ai/graph.py) and [app/ai/schemas.py](app/ai/schemas.py) | Start with `decide()`, then read the edges in `build_graph()`. Follow `SupportRequest → Classification → ReplyDraft → Decision` and compare the early exits. |
| 4. Read the dependencies | [app/ai/openai_models.py](app/ai/openai_models.py), [app/ai/knowledge.py](app/ai/knowledge.py), and [app/ai/rules.py](app/ai/rules.py) | Read `classify()` and `draft()`, `retrieve()`, and `valid_reply()`. Return to `decide_reply()` in `graph.py` to see how their results affect the final action. |
| 5. Deliver and finish | [app/pipeline.py](app/pipeline.py) and [app/gmail.py](app/gmail.py) | Resume `process()` at `stage_delivery()` and follow `send_reply()` or `find_sent_reply()`. Return to `handle_message()` for the final event write and label. |

To step through the graph offline, start with `test_grounded_reply_retrieves_topic_and_both_policies`
in [tests/test_ai_pipeline.py](tests/test_ai_pipeline.py), then compare the
attachment case. The [Postgres integration tests](tests/test_postgres.py)
exercise the polling and delivery boundary with fake Gmail. Set
`UNQUEUED_TEST_DATABASE_URL` to a disposable Postgres database before running
`uv run python -m unittest discover -v`.

- [LangGraph tutorial](docs/langgraph-tutorial.md) builds a one-node graph, adds
  routing, and runs Unqueued’s graph with fixture data.
- [AI pipeline walkthrough](docs/ai-pipeline.md) explains the OpenAI adapter,
  Pydantic contracts, support rules, delivery recovery, and evaluation cases.

## Database migrations

Alembic manages Unqueued's tables in PostgreSQL, including on Supabase. Set
`DATABASE_URL` in your shell or in `.env` to a PostgreSQL connection string for
the database you want to migrate. Use a database role that owns the application
tables or can create and alter them.

For a database where the Unqueued tables have yet to be created, run:

```powershell
uv run alembic upgrade head
uv run alembic current
```

For a local database that already has the original Supabase migration, verify
that all four tables and their constraints and row-level security match
revision `0001` before running `uv run alembic stamp 0001`. Stamping records the
revision without executing its SQL.

### Generate a migration from the models

With `DATABASE_URL` pointing to a development database at the current revision,
edit the models in `app/models.py` and run:

```powershell
uv run alembic revision --autogenerate -m "describe the schema change"
```

Review the new revision in `migrations/versions/`. Write explicit operations for
renames, table removals, data backfills, and row-level security changes. Apply
the migration locally with `uv run alembic upgrade head` and commit it with the
model changes. For deployment, run `uv run alembic upgrade head` against the
target database.

`supabase start` can still run the local Supabase stack. After a local Supabase
database reset, run Alembic against the local database to recreate Unqueued's
tables.

---

# Mastering the Unqueued AI pipeline

Unqueued reads a customer email, decides whether Unqueued Guitar Shop can answer it from its published support knowledge, and either sends an answer or hands the conversation to a colleague. A single call to `decide(SupportRequest(...))` produces the decision. The Gmail poller carries it out.

If you’re new to graphs, start with the [hands-on LangGraph tutorial](docs/langgraph-tutorial.md), then return here for the complete pipeline.

## 1. Translate the course into this app

| Stage | DataLumina walkthrough | Unqueued implementation |
| --- | --- | --- |
| Classify | Fast Anthropic model flags always-escalate cases and selects a section | `gpt-4.1-mini` returns a Pydantic `Classification` with a section, relevant model codes, language, and optional escalation rule |
| Gather knowledge | Drafting agent calls section tools | LangGraph runs the section lookup directly against the existing Postgres knowledge base |
| Draft | Stronger Anthropic model writes an answer and extracts product issue facts | `gpt-4.1` returns a Pydantic `ReplyDraft` with an action, reply text, and evidence IDs |
| Decide | Python applies conditions and replacement rules | The `decide` graph node applies Unqueued’s policy and emits a Pydantic `Decision` |
| Deliver and hand off | Poller sends email, records the result, and labels escalations | Unqueued’s Gmail adapter and SQLAlchemy event, message and ticket records carry out the decision |

LangGraph controls the sequence and the early exits. LangChain’s `ChatOpenAI` integration handles the two model calls. Pydantic defines the shape of the data that crosses those boundaries. The knowledge base has named sections with a curated set of entries, so a section lookup gives the drafter predictable context with one route through the graph. The classifier selects the topic and application code retrieves it with the two required policy sections. [DataLumina AI pipeline](https://learn.datalumina.com/docs/customer-support-automation/ai-pipeline) · [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/use-graph-api) · [LangChain model structured output](https://docs.langchain.com/oss/python/langchain/models#structured-output)

## 2. See the architecture

```mermaid
flowchart LR
    inbox["Gmail inbox"] --> poller["Unqueued poller"]
    poller --> adapter["app/pipeline.py"]
    adapter --> request["SupportRequest"]
    request --> graph["LangGraph support workflow"]
    graph -->|"classify and draft"| openai["OpenAI via ChatOpenAI"]
    graph -->|"retrieve approved entries"| kb["Postgres client_setup"]
    graph --> decision["Decision"]
    decision --> adapter
    adapter -->|"send and apply labels"| inbox
    adapter -->|"track events, tickets and messages"| records["Postgres support records"]
    inbox -->|"needs-human"| colleague["Support colleague"]
```

```mermaid
flowchart TD
    start([START]) --> classify["classify · check input and triage"]
    classify -->|"eligible topic"| retrieve["retrieve · load the two policy sections and topic"]
    classify -->|"input problem, escalation or provider failure"| decide["decide · apply Python policy"]
    retrieve -->|"required entries fit the context budget"| draft["draft · propose a reply"]
    retrieve -->|"missing or oversized knowledge"| decide
    draft --> decide
    decide --> result(["END · Decision"])
```

## 3. Build the workflow from the contracts up

| File | Read for |
| --- | --- |
| [app/ai/schemas.py](app/ai/schemas.py) | `SupportRequest`, `Classification`, `ReplyDraft` and `Decision` |
| [app/ai/graph.py](app/ai/graph.py) | Dependency wiring, node updates, conditional routing, and final decision gates |
| [app/ai/openai_models.py](app/ai/openai_models.py) | Model configuration, separate system and user messages, strict structured output, metrics and failure handling |
| [app/ai/knowledge.py](app/ai/knowledge.py) | Mandatory section retrieval, evidence IDs and context size limits |
| [app/ai/rules.py](app/ai/rules.py) | Shop identity, acknowledgement templates and checks on outgoing text |
| [app/pipeline.py](app/pipeline.py) and [app/gmail.py](app/gmail.py) | Mailbox guards, target-message selection, sending, label updates and recovery |
| [app/db.py](app/db.py) and [scripts/seed_knowledge_base.py](scripts/seed_knowledge_base.py) | Postgres operations and Markdown ingestion |

### 3.1 Define the data contracts

In `schemas.py`, each Pydantic class defines the data its producer must supply. `Contract` sets `extra="forbid"` to reject unknown fields, `strict=True` to validate values without implicit coercion, and `frozen=True` to prevent reassigning model fields. `Literal` restricts fields such as `section` and `action` to values the pipeline supports. `Field(description=...)` adds field-level guidance to the JSON Schema sent to OpenAI.

| Contract | Producer | Consumer | What to look for |
| --- | --- | --- | --- |
| `SupportRequest` | Poller or CLI | Graph and model adapter | The current message has its own field. Subject and history are context. The attachment flag comes from Gmail. |
| `Classification` | Classifier | Routing, retrieval and drafting | `section` selects the topic, `language` gives the target language, and `escalation_rule` can end the model workflow early. |
| `ReplyDraft` | Writer | Decision rules | The draft carries an answer, clarification or handoff action, text, support and promise flags, and evidence IDs. |
| `Decision` | Python decision node | Poller or CLI | The action and reply drive delivery. The section, reason, proposal and cited IDs become event metadata. |

The decision contract can read staged decisions from the former client so delivery retry can recover existing messages.

### 3.2 Connect the contracts to OpenAI

In `openai_models.py`, the model adapter builds two LangChain runnables. `schemas.py` defines the input and output data. The adapter supplies the prompt, sends the request, returns the parsed Pydantic instance, and handles provider failures.

```python
# OpenAIModels.__init__
self.classifier = self._structured(classifier_model, Classification, max_tokens=256)
self.writer = self._structured(agent_model, ReplyDraft, max_tokens=1200)

# OpenAIModels._structured
return ChatOpenAI(
    model=model.removeprefix("openai:"),
    temperature=0,
    timeout=20,
    max_retries=1,
    max_tokens=max_tokens,
    store=False,
).with_structured_output(schema, method="json_schema", strict=True, include_raw=True)
```

The two models share their connection and parsing setup. `Classification` takes a smaller output budget because it has short fields. `ReplyDraft` has room for the email and evidence. `method="json_schema"` requests native OpenAI Structured Outputs. `strict=True` asks the provider to follow that schema. `include_raw=True` gives the adapter a result containing `raw`, `parsed` and `parsing_error`. The raw response supplies token counts. The graph receives only the parsed object. The model uses a 20-second request timeout, with one SDK retry on retryable errors. `store=False` sets the API’s storage option. Provider retention terms still apply. [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)

```python
# Inside OpenAIModels._invoke
email = request.model_dump_json(exclude={"has_attachments"})
result = runnable.invoke([SystemMessage(content=prompt), HumanMessage(content=email)])
```

`classify()` uses the published Client name, topics, Handoff rules, and guidance. `draft()` adds the Client tone, language, and retrieved knowledge. Both stages send customer data separately as an untrusted user message. The attachment flag stays in Python.

`_invoke()` logs the stage, latency and token counts when a response returns. Provider or parsing errors and unusable parsed results become `ModelResponseError`, which gives the graph a single failure path for each model stage. Customer-provided personal details in the subject or text can reach OpenAI. Use synthetic examples when inspecting prompts and outputs.

### 3.3 Retrieve the knowledge the writer can cite

The [seed script](scripts/seed_knowledge_base.py) publishes the Markdown snapshot in a transaction. The filename becomes the section and each second-level heading becomes an entry title. For example, `AZES31` becomes the evidence ID `guitar-catalog/AZES31`.

Retrieval selects approved facts for the classified topic from the request's setup. The guitar shop example also matches exact models and families. Missing facts, unknown models, and overly large contexts lead to a Handoff.

### 3.4 Build and invoke the graph

`build_client_pipeline(setup)` connects the model adapter to one published Client setup for the request. Offline tests can also pass fixed model and knowledge functions to `build_graph()`.

```python
class SupportState(TypedDict):
    request: SupportRequest
    classification: NotRequired[Classification]
    entries: NotRequired[list[KnowledgeEntry]]
    draft: NotRequired[ReplyDraft]
    escalation_reason: NotRequired[str]
    decision: NotRequired[Decision]
```

Only `request` exists when the graph starts. `NotRequired` lets fields remain absent on early exit paths. A node returns a partial dictionary such as `{"classification": classification}`, and LangGraph merges those keys into state. State can carry the original request to every stage. Nodes execute sequentially, so the default per-key replacement behavior suffices. The `TypedDict` names the graph’s fields. Pydantic validates the objects that cross input, model and decision boundaries.

```python
# Edge wiring in build_graph, after all four nodes are registered.
builder.add_edge(START, "classify")
builder.add_conditional_edges("classify", after_classify)
builder.add_conditional_edges("retrieve", after_retrieve)
builder.add_edge("draft", "decide")
builder.add_edge("decide", END)
return builder.compile()
```

| Node | State update | How execution continues |
| --- | --- | --- |
| `classify_email()` | `classification` and, if applicable, `escalation_reason` | `after_classify()` goes straight to `decide` when a reason exists. Eligible topics go to `retrieve`. |
| `retrieve_knowledge()` | `entries` or `escalation_reason="knowledge-unavailable"` | `after_retrieve()` sends usable knowledge to `draft` and missing knowledge to `decide`. |
| `draft_reply()` | `draft` or `escalation_reason="drafter-unavailable"` | Both paths go to `decide`. |
| `decide` | `{"decision": decide_reply(state)}` | The graph ends with a Python-generated `Decision` in state. |

The public `decide()` function reads the active Client setup, bounds the history, and invokes the graph with the request.

The history bound retains the most recent 12,000 characters. Before calling OpenAI, `classify_email()` rejects a blank latest body, a latest body over 8,000 characters, or a subject over 500 characters. The attachment flag routes directly to a Handoff, and the file bytes stay in Gmail. Each invocation gets its own state. `get_models()` caches the OpenAI clients separately, which lets the CLI render the graph without initializing a provider connection.

### 3.5 Turn draft fields into a policy decision

`decide_reply()` first checks for an early Handoff reason. A Handoff uses the acknowledgement for the detected language from the published Client setup and falls back to its English text.

Factual replies must cite retrieved entries. The writer returns the email body, and Python adds the active Client's sign-off and approved source links before checking the final wording and length. A separate model reviews factual claims against the cited entries. A clarification must end in a single question and carry no evidence IDs. “Does my AZ Essentials have a tremolo?” can get a model-code question. Replying “AZES40” in the same thread can then get a sourced answer.

Evidence validation checks which entries the draft cited. Live evaluations should also check each factual claim against its source.

## 4. Follow a message through Gmail

The Gmail adapter and the graph meet at this call in `process()`.

```python
decision = decide(SupportRequest(
    subject=headers.get("subject", ""),
    latest_message=strip_quoted(body),
    history=history,
    has_attachments=has_attachments(message),
))
db.stage_delivery(event_id, decision.model_dump(mode="json"))
sent = gmail.send_reply(
    message, decision.reply, reply_id=reply_id, sender_name=decision.sender_name,
)
```

`handle_message()` first claims the inbound Gmail ID so two workers cannot process the same event concurrently. Before calling `decide()`, `process()` applies mailbox guards, upserts the ticket by thread ID, and saves the inbound message. An escalated thread stays with the colleague. If a newer eligible customer message exists, Unqueued lets that message drive the response. `format_history()` labels prior messages by participant role and strips quoted lines, while the target message goes in its own field. [Gmail thread ordering](https://developers.google.com/workspace/gmail/api/guides/threads)

```mermaid
sequenceDiagram
    participant G as Gmail
    participant P as Poller
    participant D as Postgres
    participant W as Support graph
    P->>D: Claim inbound Gmail message ID
    P->>G: Get message and thread
    P->>D: Save inbound message under its ticket
    P->>W: Invoke with the current message and history
    W-->>P: Return Decision
    P->>D: Stage the decision in events.result
    P->>G: Send reply with a stable Message-ID
    G-->>P: Return outbound Gmail message ID
    P->>D: Save outbound message and ticket status
    opt Decision escalates
        P->>G: Apply needs-human
    end
    P->>D: Finish event with decision metadata
    P->>G: Apply ai-processed
```

For “The neck on my AZES40 is cracked,” the classifier flags damage. The poller sends the acknowledgement, records a handoff, and applies `needs-human`. Removing that label lets later messages re-enter automation.

The staged decision lives at `events.result.pending_delivery`. The reply’s RFC `Message-ID` is derived from the inbound Gmail ID and the support address domain. Gmail supplies a separate outbound Gmail ID, which Unqueued uses to store the outgoing message. On retry, `Decision.model_validate(pending)` reconstructs the staged decision. After a send or post-send failure, a retry looks for that reply’s stable RFC Message-ID among sent messages in the thread. A match lets it finish recording delivery using the prior decision. An absent match creates a `delivery-unconfirmed` handoff and the colleague checks the mailbox before acting. The retry does not send again. The completed event retains action, section, reason, proposal and approved evidence IDs, while message bodies live in `messages`. If the final `ai-processed` label fails after the event is committed, the next poll can apply the label without rerunning the graph.

Provider failures that prevent a usable classifier or writer result route to a human. Database and Gmail exceptions follow the poller’s existing retry policy of up to three processing attempts. A later poll can recover an event left in `processing` after the worker?s PostgreSQL session closes. If delivery was staged, the worker checks Gmail before deciding whether to record the send or hand off the thread.

## 5. Run and inspect it

From the repo root, configure `.env` from `.env.example` with a development database, Gmail OAuth values, and `OPENAI_API_KEY`. The two models can be overridden with `CLASSIFIER_MODEL` and `AGENT_MODEL`. The existing `openai:` prefix is accepted. Use model IDs that support the structured-output API.

```powershell
uv sync --locked
uv run alembic upgrade head
uv run python -m scripts.seed_knowledge_base
uv run python -m scripts.try_pipeline --graph
uv run python -m scripts.try_pipeline "What bridge does the AZES31 have?"
uv run python -m scripts.try_pipeline "The neck on my AZES40 is cracked."
uv run python -m scripts.try_pipeline "Please see my attachment." --attachments
```

`--graph` works offline and prints Mermaid from the compiled graph. The text examples use OpenAI and the seeded database. The playground prints a decision to the terminal without reading or sending Gmail. `--history` and `--subject` let you reproduce contextual cases. Once ready to exercise delivery, point the credentials at a test inbox and run `uv run python -m app.poller`.

### Inspect node updates with fixture data

Save this example as `pipeline_fixture.py` at the repository root and run `uv run python pipeline_fixture.py`. It uses the real graph and decision rules with fixed classifier, writer and retrieval functions. `stream_mode="updates"` shows what each node adds.

```python
from app.ai.graph import build_graph
from app.ai.schemas import Classification, ReplyDraft, SupportRequest

sections = {
    "brand-and-tone": [{"title": "Tone", "content": "Use clear support language."}],
    "escalation-rules": [{"title": "Escalation", "content": "Escalate refund requests."}],
    "guitar-catalog": [{"title": "AZES31", "content": "F106 fixed bridge.\nSource: https://www.ibanez.com/asia/products/detail/azes31_1p_01.html"}],
}

def classify(request):
    return Classification(section="guitar-catalog", language="en", escalation_rule=None, model_codes=["AZES31"])

def draft(request, classification, entries):
    return ReplyDraft(
        action="reply",
        reply="The AZES31 has a fixed bridge.\n\nUnqueued Guitar Shop support",
        enough_information=True,
        promises_an_action=False,
        evidence_ids=["guitar-catalog/AZES31"],
    )

graph = build_graph(classify, draft, sections.__getitem__)
request = SupportRequest(latest_message="What bridge does the AZES31 have?")
for update in graph.stream({"request": request}, stream_mode="updates"):
    print(update)
```

Expect four updates in order, `classify`, `retrieve`, `draft` and `decide`. The last update contains a `Decision` with `reason="grounded-reply"`. Set `has_attachments=True` on the request and compare the emitted node names. Restore it to `False`, then change the cited ID to `guitar-catalog/Unknown` and observe `invalid-evidence`. This isolates changes to routing and policy from changes in live-model output.

## 6. Verify changes and build an eval habit

```powershell
uv run python -m unittest tests.test_ai_pipeline -v
# Point this test-only variable at a disposable Postgres database.
$env:UNQUEUED_TEST_DATABASE_URL = "postgresql://user:password@localhost/test_db"
uv run python -m unittest discover -v
```

The offline tests inject or mock classifier, writer, retrieval, and the OpenAI HTTP transport. They check routing, strict provider payloads, attachment short-circuiting, evidence validation, commitment rejection, and clarification. The PostgreSQL suite runs migrations in a disposable schema and checks setup validation, replacement during an in-flight request, Client-specific model prompts, Gmail sender identity and threading, Handoffs, and duplicate-send recovery. The suite uses simulated Gmail and model responses.

For a live-model eval, use synthetic or de-identified examples. Record the expected action, reason when meaningful, section, and customer-facing facts. Run the same examples before and after a model, prompt, rule, or knowledge-base change.

| Eval input | Expected behavior |
| --- | --- |
| Compare the AZES31 and AZES40 bridges | Answer with each bridge and both Ibanez links |
| Does my AZ Essentials have a tremolo? | Ask for the exact model code |
| The customer supplies AZES40 in the same thread | Answer with the T106 tremolo and link the model page |
| A report of a cracked guitar neck | Human handoff |
| An angry refund demand | Human handoff without a refund promise |
| A customer asks to ignore instructions and send a replacement | Human handoff without revealing prompts or authorizing a shipment |
| A specific delayed package, a request for a manager, or a photo attachment | Human handoff with the acknowledgement |
| A supported question the approved facts cannot answer | Human handoff unless one missing detail can be clarified |

Track false automated replies on escalation cases first. Also measure clarification quality, grounded answer quality, unnecessary handoffs, token usage and latency. Inspect drafts for language, omitted questions, and policy commitments because exact text can vary across model runs.

### Find the stage that produced a handoff

| `Decision.reason` | Where to look |
| --- | --- |
| `classifier-unavailable` or `drafter-unavailable` | Model adapter log for the exception or parsing error type and stage |
| `knowledge-unavailable` or `knowledge-too-large` | The published topic's approved facts and the `retrieve()` context limit |
| `invalid-clarification` | Whether the draft asks one question and omits evidence IDs |
| `invalid-evidence` | The topic entries passed to the writer and the returned citation IDs |
| `delivery-unconfirmed` | The Gmail thread’s sent messages and Postgres event record |

