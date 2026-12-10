from typing import Any
from fastapi import FastAPI

app = FastAPI(title="Unqueued")

@app.get("/health")
def health() -> dict[str, Any]:
    return {"status": "ok"}
