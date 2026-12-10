# Unqueued

Unqueued is a customer support email worker for the fictional Unqueued Guitar Shop. It polls Gmail, answers supported guitar questions using an approved knowledge base, and hands sensitive or unsupported requests to a person.

The worker uses LangGraph to coordinate classification, retrieval, drafting and policy checks, OpenAI through LangChain for structured model calls, and PostgreSQL for knowledge and support records. Python validates decisions before delivery. Damage, order, stock, price, return, warranty claim and attachment cases are handed off.

## Getting started

You need Python 3.13, [uv](https://docs.astral.sh/uv/), PostgreSQL, OpenAI API access and Gmail OAuth credentials. From the project directory:

```powershell
uv sync --locked
Copy-Item .env.example .env
```

Fill in `.env` with the database URL, Gmail OAuth values and OpenAI API key. Migrate the database and seed the knowledge base:

```powershell
uv run alembic upgrade head
uv run python -m scripts.seed_knowledge_base
```

Try a decision without reading or sending Gmail:

```powershell
uv run python -m scripts.try_pipeline "What is the difference between the AZES31 and AZES40 bridges?"
```

To process email, configure a dedicated test inbox and start the worker:

```powershell
uv run python -m app.poller
```

The worker can send real replies. The FastAPI app provides a health endpoint and does not need to run for the poller.

## Tests and documentation

Run the offline AI pipeline tests with:

```powershell
uv run python -m unittest tests.test_ai_pipeline -v
```

The full suite also requires `UNQUEUED_TEST_DATABASE_URL` pointing to a disposable PostgreSQL database; run it with `uv run python -m unittest discover -v`.

Run the golden email evals with the configured OpenAI models and a seeded development database:

```powershell
uv run python -m evals.run_evals
```

The report compares the section and action for 18 synthetic emails. The runner calls the decision pipeline directly and never connects to Gmail.

- [Engineering guide](ENGINEERING.md): architecture, operations, implementation and database migrations.
- [AI pipeline walkthrough](docs/ai-pipeline.md): graph, model contracts, safeguards and evaluation.
- [LangGraph tutorial](docs/langgraph-tutorial.md): build up the workflow step by step.
- [Glossary](GLOSSARY.md): project terminology.
