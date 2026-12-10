# Mastering the Unqueued AI pipeline

Unqueued reads a customer email, decides whether Unqueued Guitar Shop can answer it from its published support knowledge, and either sends an answer or hands the conversation to a colleague. A single call to `decide(SupportRequest(...))` produces the decision. The Gmail poller carries it out.

If you’re new to graphs, start with the [hands-on LangGraph tutorial](langgraph-tutorial.md), then return here for the complete pipeline.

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
    graph -->|"retrieve approved entries"| kb["Postgres knowledge_base"]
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
| [app/ai/schemas.py](../app/ai/schemas.py) | `SupportRequest`, `Classification`, `ReplyDraft` and `Decision` |
| [app/ai/graph.py](../app/ai/graph.py) | Dependency wiring, node updates, conditional routing, and final decision gates |
| [app/ai/openai_models.py](../app/ai/openai_models.py) | Model configuration, separate system and user messages, strict structured output, metrics and failure handling |
| [app/ai/knowledge.py](../app/ai/knowledge.py) | Mandatory section retrieval, evidence IDs and context size limits |
| [app/ai/rules.py](../app/ai/rules.py) | Shop identity, acknowledgement templates and checks on outgoing text |
| [app/pipeline.py](../app/pipeline.py) and [app/gmail.py](../app/gmail.py) | Mailbox guards, target-message selection, sending, label updates and recovery |
| [app/db.py](../app/db.py) and [scripts/seed_knowledge_base.py](../scripts/seed_knowledge_base.py) | Postgres operations and Markdown ingestion |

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

`classify()` passes `CLASSIFIER_PROMPT`. It asks the model to interpret the latest email, pick a topic and distinguish cases that need a person. Damage and requests that need shop records go to a colleague. `draft()` builds a different system message by appending the detected language and retrieved knowledge as JSON to `DRAFT_PROMPT`. Both calls send customer data as a separate user message and instruct the model to treat it as untrusted input. The Gmail-derived attachment flag stays in Python.

`_invoke()` logs the stage, latency and token counts when a response returns. Provider or parsing errors and unusable parsed results become `ModelResponseError`, which gives the graph a single failure path for each model stage. Customer-provided personal details in the subject or text can reach OpenAI. Use synthetic examples when inspecting prompts and outputs.

### 3.3 Retrieve the knowledge the writer can cite

The [seed script](../scripts/seed_knowledge_base.py) publishes the Markdown snapshot in a transaction. The filename becomes the section and each second-level heading becomes an entry title. For example, `AZES31` becomes the evidence ID `guitar-catalog/AZES31`.

Retrieval loads the two shop policy sections and the classified topic. A comparison can use named models across families. A broad catalog question receives the full regional snapshot. A model-specific care question can use care and catalog facts together. Factual entries carry approved HTTPS source links. Missing entries or context above 64,000 characters lead to `knowledge-unavailable`. A database exception follows the poller's event retry path.

### 3.4 Build and invoke the graph

`build_graph(classify, draft, get_section)` takes three callables. In production, `get_pipeline()` connects those parameters to the model adapter and PostgreSQL. The offline tests supply fixed functions for the same parameters. The workflow structure is shared across both uses.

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

The public `decide()` function takes a `SupportRequest` and invokes the compiled graph.

```python
def decide(request: SupportRequest) -> Decision:
    bounded = request.model_copy(update={"history": request.history[-MAX_HISTORY_CHARS:]})
    return get_pipeline().invoke({"request": bounded})["decision"]
```

The history bound retains the most recent 12,000 characters. Before calling OpenAI, `classify_email()` rejects a blank latest body, a latest body over 8,000 characters, or a subject over 500 characters. For a normal-size email with an attachment, classification can still supply the acknowledgement language. The attachment flag redirects the graph to the final node, and the file bytes stay in Gmail. The compiled graph is cached per process. Each invocation gets its own state. `get_models()` caches the OpenAI clients separately, which lets the CLI render the graph without initializing a provider connection.

### 3.5 Turn draft fields into a policy decision

`decide_reply()` first checks for an early handoff reason. Handoffs use one of the fixed acknowledgement templates in `rules.py`, with English as the fallback.

Factual replies must cite retrieved entries. Python appends their source links and checks the final wording, length, and sign-off. A clarification must end in a single question and carry no evidence IDs. “Does my AZ Essentials have a tremolo?” can get a model-code question. Replying “AZES40” in the same thread can then get a sourced answer.

Evidence validation checks which entries the draft cited. Live evaluations should also check each factual claim against its source.

## 4. Follow a message through Gmail

The Gmail adapter and the graph meet at this call in `process()`.

```python
decision = decide(SupportRequest(
    subject=headers.get("subject", ""),
    latest_message=strip_quoted(body),
    history=format_history(prior_messages, gmail.address),
    has_attachments=has_attachments(message),
))
db.stage_delivery(event_id, decision.model_dump(mode="json"))
sent = gmail.send_reply(message, decision.reply, reply_id=reply_id)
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

The offline tests inject or mock classifier, writer, retrieval, and the OpenAI HTTP transport. They check routing, strict provider payloads, attachment short-circuiting, evidence validation, commitment rejection, and clarification. The Postgres suite runs migrations in a disposable schema and uses fake Gmail to verify handoff and delivery recovery.

### Run the golden email evals

Use the project configuration from section 5 with a seeded development database and OpenAI access. The shared settings also require Gmail OAuth values. The runner uses the production decision pipeline and reads the configured knowledge base without connecting to Gmail.

```powershell
uv run python -m evals.run_evals
```

[The golden set](../evals/golden_emails.py) contains synthetic emails with expected routing, decision reasons for replies and selected Handoffs, plus evidence and text expectations for selected cases. The runner uses the approved Markdown snapshot from the checkout and calls the configured model. Responses to factual questions go through deterministic approval checks and a model review of the cited evidence. Inspect failures and mismatches in the report, then consider any remaining failures before deploying.

A clarification and a grounded answer both have action `reply`. Read the reason and generated reply to distinguish them and review facts, language, and source links. For handoff cases, also check the reason so a provider error does not get mistaken for the intended policy decision.

Run the same set before and after changing a prompt, a model, or the knowledge base. Inspect the decision reason on a mismatch and change the general rule or source entry that explains it. Reseed the development database after changing knowledge files. To compare writers, set `AGENT_MODEL` to the candidate model and rerun the same command with the classifier and knowledge snapshot held fixed. Individual results can vary across runs.

### Find the stage that produced a handoff

| `Decision.reason` | Where to look |
| --- | --- |
| `classifier-unavailable` or `drafter-unavailable` | Model adapter log for the exception or parsing error type and stage |
| `knowledge-unavailable` | Presence of the required Postgres sections and the `retrieve()` size limit |
| `invalid-clarification` | Whether the draft asks one question and omits evidence IDs |
| `invalid-evidence` | The topic entries passed to the writer and the returned citation IDs |
| `delivery-unconfirmed` | The Gmail thread’s sent messages and Postgres event record |
