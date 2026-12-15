from fastapi import FastAPI

app = FastAPI()


@app.post("/_test/reset")
def reset():
    return {}


@app.get("/ping")
def ping():
    return {"pong": True}
