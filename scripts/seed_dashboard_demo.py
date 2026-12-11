"""Insert synthetic dashboard records in an empty disposable database."""

import os

import psycopg


def main() -> None:
    database_url = os.environ["UNQUEUED_DASHBOARD_DEMO_DATABASE_URL"]
    with psycopg.connect(database_url) as connection:
        if any(connection.execute(f"SELECT EXISTS (SELECT 1 FROM {table})").fetchone()[0]
               for table in ("tickets", "messages", "events")):
            raise SystemExit("Use an empty disposable database for the dashboard demo.")

        ticket_id, = connection.execute(
            """INSERT INTO tickets (gmail_thread_id, customer_email, subject, status, proposed_action, updated_at)
               VALUES ('demo-handoff', 'casey@example.com', 'Return request', 'escalated',
                       'exchange', now() - interval '1 day')
               RETURNING id"""
        ).fetchone()
        connection.execute(
            """INSERT INTO messages (ticket_id, gmail_message_id, direction, from_address, body)
               VALUES (%s, 'demo-in', 'in', 'casey@example.com', 'Can I return this order?'),
                      (%s, 'demo-out', 'out', 'help@example.com', 'A colleague will follow up.')""",
            (ticket_id, ticket_id),
        )
        connection.execute(
            """INSERT INTO tickets (gmail_thread_id, customer_email, subject, status)
               SELECT 'demo-reply-' || id, 'customer@example.com', 'Order question ' || id, 'answered'
               FROM generate_series(1, 26) AS id"""
        )
        connection.execute(
            """INSERT INTO messages (ticket_id, gmail_message_id, direction, from_address, body)
               SELECT id, 'demo-reply-in', 'in', 'customer@example.com', 'How long does shipping take?'
               FROM tickets WHERE gmail_thread_id = 'demo-reply-1'
               UNION ALL
               SELECT id, 'demo-reply-out', 'out', 'help@example.com', 'Shipping takes three business days.'
               FROM tickets WHERE gmail_thread_id = 'demo-reply-1'"""
        )
        connection.execute(
            """INSERT INTO events (gmail_message_id, status, attempts, result, error)
               VALUES ('demo-in', 'processed', 1, '{"action":"escalate"}', NULL),
                      ('demo-skip', 'skipped', 1, '{"reason":"auto-submitted: auto-generated"}', NULL),
                      ('demo-failure', 'failed', 2, NULL, 'Synthetic diagnostic for worker logs'),
                      ('demo-reply-in', 'processed', 1, '{"action":"reply"}', NULL)"""
        )


if __name__ == "__main__":
    main()
