# Unqueued

Unqueued is a customer support worker for Unqueued Guitar Shop. It polls Gmail, drafts
answers from a Postgres knowledge base, and hands policy-sensitive conversations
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
The seed command replaces the managed snapshot and retires the former shop's
knowledge sections in one transaction.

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
