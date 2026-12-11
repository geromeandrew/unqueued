# Use Supabase Auth for the Operator dashboard

The dashboard shows Customer support records, so Supabase Auth manages Operator sign-in and sessions, and FastAPI verifies each access token and checks the user's ID against the installation's Operator allowlist. FastAPI provides the only browser-facing API for support data, so the installation keeps direct PostgreSQL access on the server and disables the Supabase Data API for Unqueued's tables. Operators are provisioned explicitly, with self-signup disabled.
