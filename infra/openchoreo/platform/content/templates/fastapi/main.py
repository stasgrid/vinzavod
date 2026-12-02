"""Small local HTTP starter. Run: uvicorn main:app --host 0.0.0.0 --port 8080."""
from fastapi import FastAPI, Query

app = FastAPI(title="AI Forge starter", version="1.0.0")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/hello")
def hello(name: str = Query(default="разработчик", min_length=1, max_length=100)):
    return {"message": f"Привет, {name}!", "service": "starter-api"}
