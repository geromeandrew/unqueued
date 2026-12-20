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

The worker can send real replies. FastAPI provides the Operator dashboard and a health endpoint. The worker can run on its own.

### Run the Operator dashboard locally

Use Node.js 22 and a hosted Supabase project. In the root `.env`, set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` to the project's URL and publishable key or legacy anon key. The backend reads these values at startup, and Vite reads them when it starts or builds the dashboard. Restart both after changing them. Do not put a server-side key in frontend settings.

Every permanent user in the project's Supabase Auth can access the Operator dashboard after signing in. Create accounts for Operators through the Supabase Auth Admin API or under **Authentication > Users**. Disable self-signup, anonymous sign-ins, and the Supabase Data API for Unqueued's tables in the hosted project. Set `DATABASE_URL` to the database whose support records you want to inspect.

From the repository root, apply migrations and start FastAPI:

```powershell
uv run alembic upgrade head
uv run uvicorn app.main:app --host 127.0.0.1 --port 8010
```

In a second terminal, run the following from the repository root and open the URL printed by Vite:

```powershell
cd dashboard
npm ci
npm run dev
```

To verify the built dashboard, run `npm run build` from the dashboard directory, restart FastAPI, and open `http://127.0.0.1:8010`.

Set `VITE_GMAIL_MAILBOX` in `dashboard/.env` before building to direct Ticket links to the Client's Gmail account. Use the full mailbox email address.

For synthetic support history, create an empty disposable PostgreSQL database, set `DATABASE_URL` to it, apply migrations, and run:

```powershell
$env:UNQUEUED_DASHBOARD_DEMO_DATABASE_URL = $env:DATABASE_URL
uv run python -m scripts.seed_dashboard_demo
```

Point FastAPI at that database for both walkthroughs. Sign in, find **Return request** on the second page or by Customer email, and inspect its messages and proposed action. In Events, inspect the skipped and failed records, then use **Open Ticket** on the processed Event. Use **Refresh** after changing a fixture record. The fixture walkthrough runs without starting the Gmail worker.

For the authorization checks, request a dashboard data endpoint after signing out and expect HTTP 401. Sign in with a provisioned Supabase Auth account and expect HTTP 200. Verify that the Supabase Data API cannot return the fixture records. To exercise session refresh, let an access token expire while the browser session is active, then refresh the view and verify that it can still read records.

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
