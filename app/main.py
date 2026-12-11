from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from app.dashboard import router

app = FastAPI(title="Unqueued")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.middleware("http")
async def prevent_dashboard_caching(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/dashboard/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(router)

dashboard = Path(__file__).resolve().parents[1] / "dashboard" / "dist"
if (dashboard / "index.html").is_file():
    app.mount("/", StaticFiles(directory=dashboard, html=True), name="dashboard")
