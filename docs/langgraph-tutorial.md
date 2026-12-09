# Learn LangGraph by building Unqueued’s support workflow

By the end, you’ll be able to build a graph, predict its route, inspect each node’s output, and follow the same patterns in Unqueued. Run the Python examples from the repository root with `uv run python <filename>` after `uv sync --locked`. Save the first two examples in separate scratch files there. These examples run offline. The [AI pipeline walkthrough](ai-pipeline.md) covers prompts, business rules and Gmail delivery in more detail.

## 1. Build a graph with one node

A **state** holds the data for one run. A **node** reads the state and returns updates. An **edge** tells LangGraph where execution goes next. `START` and `END` mark the entry and exit.

```python
from typing import NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph


class State(TypedDict):
    message: str
    cleaned: NotRequired[str]


def clean(state: State) -> dict:
    return {"cleaned": state["message"].strip()}


builder = StateGraph(State)
builder.add_node("clean", clean)
builder.add_edge(START, "clean")
builder.add_edge("clean", END)
graph = builder.compile()

result = graph.invoke({"message": "  My order arrived damaged.  "})
assert result["cleaned"] == "My order arrived damaged."
print(result)
```

Read it from the bottom. `invoke()` starts one run with only `message`. The first edge runs `clean`. Its return value updates `cleaned`, and the original `message` stays in the state. The edge to `END` finishes the run. `NotRequired` tells you that `cleaned` can be absent, which is true before the node runs. `compile()` turns the builder into the executable graph.

**Try it.** Change the input and predict both fields before running. Then call `invoke()` a second time with a different message. Each call starts with its own input.

## 2. Add a decision between two paths

In Unqueued, Gmail supplies an attachment flag. The classify node can record an escalation reason, and a router can skip the expensive work. This smaller graph uses the same pattern without a model.

```python
from typing import Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph


class State(TypedDict):
    has_attachments: bool
    escalation_reason: NotRequired[str]
    context: NotRequired[str]
    action: NotRequired[Literal["reply", "escalate"]]


def classify(state: State) -> dict:
    if state["has_attachments"]:
        return {"escalation_reason": "attachments"}
    return {}


def after_classify(state: State) -> Literal["retrieve", "decide"]:
    return "decide" if "escalation_reason" in state else "retrieve"


def retrieve(state: State) -> dict:
    return {"context": "Find tracking in Your Orders."}


def decide(state: State) -> dict:
    if "escalation_reason" in state:
        return {"action": "escalate"}
    return {"action": "reply"}


builder = StateGraph(State)
builder.add_node("classify", classify)
builder.add_node("retrieve", retrieve)
builder.add_node("decide", decide)
builder.add_edge(START, "classify")
builder.add_conditional_edges("classify", after_classify)
builder.add_edge("retrieve", "decide")
builder.add_edge("decide", END)
graph = builder.compile()

for has_attachments in (False, True):
    for update in graph.stream({"has_attachments": has_attachments}, stream_mode="updates"):
        print(update)
```

`after_classify()` reads state **after** the classify update is merged. It returns the registered name of the next node. Its `Literal` return type lists the possible destinations, which LangGraph can use when drawing the graph. `stream(..., stream_mode="updates")` shows each node’s contribution. With an attachment, you’ll see `classify → decide` and the escalation update. Without one, you’ll see `classify → retrieve → decide` and a reply update.

**Try it.** Predict whether `context` exists on the attachment path. Then replace the stream loop with `print(graph.invoke({"has_attachments": True}))` to inspect the merged final state. A node that reads a field created on only one branch must check that it exists or run only on that branch.

## 3. Find those building blocks in Unqueued

Open [app/ai/graph.py](../app/ai/graph.py) and locate `SupportState`, then `build_graph()`. The production graph adds a writer and a second conditional edge.

```mermaid
flowchart TD
    S([START]) --> C[classify]
    C -->|eligible topic| R[retrieve]
    C -->|escalation reason| F[decide]
    R -->|approved context available| W[draft]
    R -->|knowledge unavailable| F
    W --> F
    F --> E([END])
```

| Find in the code | What to read |
| --- | --- |
| `SupportState` | The only required input is `request`. Classification, knowledge entries, draft and decision are added along the route. Pydantic defines the objects inside state in [schemas.py](../app/ai/schemas.py). |
| `classify_email()` and `after_classify()` | The node records the classification and any reason to escalate. The router decides whether retrieval should run. |
| `retrieve_knowledge()` and `after_retrieve()` | The node adds entries for the selected topic and required policies, or records `knowledge-unavailable`. The router reads the result. |
| `draft_reply()` | Calls the writer with the request, classification and entries. It adds either a draft or `drafter-unavailable`. Its next edge always leads to `decide`. |
| `decide_reply()` | Checks an early escalation reason before reading `state["draft"]`. Python applies policy and returns the final `Decision`. |
| `get_pipeline()` and `decide()` | The first wires real dependencies and caches the compiled graph. The second bounds history, invokes the graph and returns `result["decision"]`. |

The graph holds state for a single email run. Gmail and Postgres hold the conversation and delivery records. The poller reads a decision and carries it out. LangGraph’s job here is to run the decision workflow.

## 4. Run the real graph with fake dependencies

`build_graph()` accepts three functions. That lets you use the production routes and policy with predictable inputs. Save this example as a third scratch file at the repository root and run it like the earlier examples.

```python
from app.ai.graph import build_graph
from app.ai.schemas import Classification, ReplyDraft, SupportRequest


def classify(request):
    return Classification(section="guitar-catalog", language="en", escalation_rule=None, model_codes=["AZES31"])


def get_section(section):
    if section == "guitar-catalog":
        return [{"title": "AZES31", "content": "F106 fixed bridge.\nSource: https://www.ibanez.com/asia/products/detail/azes31_1p_01.html"}]
    return [{"title": "Policy", "content": "Use clear support language."}]


def draft(request, classification, entries):
    return ReplyDraft(
        action="reply",
        reply="The AZES31 has a fixed bridge.\n\nUnqueued Guitar Shop support",
        enough_information=True,
        promises_an_action=False,
        evidence_ids=["guitar-catalog/AZES31"],
    )


graph = build_graph(classify, draft, get_section)
for attachments in (False, True):
    request = SupportRequest(latest_message="What bridge does the AZES31 have?", has_attachments=attachments)
    updates = list(graph.stream({"request": request}, stream_mode="updates"))
    print([node for update in updates for node in update])
    decision = updates[-1]["decide"]["decision"]
    print(decision.action, decision.reason)
```

Expected result.

```text
['classify', 'retrieve', 'draft', 'decide']
reply grounded-reply
['classify', 'decide']
escalate attachments
```

**Try it.** In `get_section()`, return `[]` for `guitar-catalog`. The first run should now take `classify → retrieve → decide` and end with `knowledge-unavailable`. Restore the fixture and change the draft’s evidence ID to `guitar-catalog/Unknown`. All four nodes run, and Python ends with `invalid-evidence`. Those two outcomes show why routers and final decision rules serve distinct purposes.

## 5. Debug and make your first change

- Run `uv run python -m scripts.try_pipeline --graph` to print Mermaid from the compiled production graph. It works without OpenAI or database credentials.
- Read [tests/test_ai_pipeline.py](../tests/test_ai_pipeline.py) to see how the repository injects classifier, writer and retrieval results and asserts decisions. Run it with `uv run python -m unittest tests.test_ai_pipeline -v`.
- As an exercise, extend the scratch fixture with a classifier that returns `escalation_rule="refund-or-chargeback"` when the message says “refund”. Add a request for a refund and assert the node list is `["classify", "decide"]` and the decision reason is `"refund-or-chargeback"`. This is a fixture rule for learning to exercise a branch. In production the classifier model identifies that category.
- When changing the real graph, write down the state key a node produces, which later nodes read it, and which routes can bypass it. Then test the path that produces the key and the path where it is absent.
