from fastapi import FastAPI

app = FastAPI(title="Unqueued")

@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
