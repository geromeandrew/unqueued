# Unqueued

Unqueued is a Gmail support worker for one Client per installation. The fictional Unqueued Guitar Shop is the included example. The worker answers questions from the Client's approved knowledge and hands sensitive or unsupported requests to a person.

The worker uses LangGraph to coordinate classification, retrieval, drafting and policy checks, OpenAI through LangChain for structured model calls, and PostgreSQL for Client setup and support records. Python validates decisions before delivery.

## Getting started

You need Python 3.13, [uv](https://docs.astral.sh/uv/), PostgreSQL, OpenAI API access and Gmail OAuth credentials. From the project directory:

```powershell
uv sync --locked
Copy-Item .env.example .env
```

Fill in `.env` with the database URL, Gmail OAuth values and OpenAI API key. To install or update the guitar shop example, migrate its database and publish its setup. Use the existing installation's database to retain its support history.

```powershell
uv run alembic upgrade head
uv run python -m scripts.seed_knowledge_base
```

### Set up another Client

Fork the repository and provision a PostgreSQL database and dedicated Gmail support mailbox for the new installation. Set its database URL and credentials in deployment configuration, then run `uv run alembic upgrade head`. Copy the [service business example](examples/service-client.json) to `client.json` and replace its identity, policies, knowledge, and example source URLs with the Client's approved information.

```powershell
uv run python -m scripts.client_setup validate client.json
uv run python -m scripts.client_setup publish client.json
uv run python -m scripts.client_setup show
```

Publishing replaces the entire active setup. Each newly processed request reads the current setup, and existing support records are retained. To revise a setup, save the output of `show` as JSON, edit it, then publish it again.

### Run the worker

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

Run the golden email evals with the configured OpenAI models and the bundled guitar shop setup:

```powershell
uv run python -m evals.run_evals
```

The report compares the section and action for 18 synthetic emails. The runner calls the decision pipeline directly and never connects to Gmail.

- [Engineering guide](ENGINEERING.md): architecture, operations, implementation and database migrations.
- [AI pipeline walkthrough](docs/ai-pipeline.md): graph, model contracts, safeguards and evaluation.
- [LangGraph tutorial](docs/langgraph-tutorial.md): build up the workflow step by step.
- [Glossary](GLOSSARY.md): project terminology.
