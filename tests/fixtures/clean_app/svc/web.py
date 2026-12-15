from fastapi import FastAPI

from svc.rules import valid_length

app = FastAPI()


@app.get("/check/{minutes}")
def check(minutes: int) -> dict:
    return {"ok": valid_length(minutes)}
