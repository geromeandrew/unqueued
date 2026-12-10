# Deploy separately for each Client

Each Unqueued installation serves one Client and has its own PostgreSQL database, Gmail mailbox, and credentials. A new Client forks the repository and uses the same application code with its own identity, knowledge, and support rules in PostgreSQL. An Operator can update that setup through a validated import while preserving the installation's support history.
