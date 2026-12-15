"""In-process fake Omnigent server for tests (wire shapes as observed in the stage 2 spike).

Scripting: ``fake.script(agent_name, [turn, ...])``; each turn is ``turn(session: FakeSession, user_text: str)``
and runs when a user message arrives. Inside a turn use ``s.say``, ``s.call``, ``s.write``, ``s.usage``,
``s.fail``, ``s.stay_running``, ``s.running_for`` or ``s.resource_event``. When a turn returns, the session goes
``idle`` unless the turn failed it or kept it running. Messages beyond the scripted turns end the turn with no reply.

Like a live session, a new session starts with two ``resource_event`` items (its terminal created, then deleted)
before any message, and reports ``pending_inputs`` (set it non-empty to model a message queued while idle).
"""
from __future__ import annotations

import base64
import email.parser
import email.policy
import io
import itertools
import json
import secrets
import tarfile
import time
import warnings
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qs

import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
with warnings.catch_warnings():  # starlette nudges towards httpx2; the client under test uses httpx
    warnings.simplefilter("ignore")
    from starlette.testclient import TestClient

Turn = Callable[["FakeSession", str], None]


def _err(status: int, code: str, message: str = "") -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message or code}}, status_code=status)


ITEMS_WINDOW = 100  # live include_items cap (checked 2026-12-14)


@dataclass
class FakeSession:
    id: str
    agent_id: str
    agent_name: str
    title: str
    status: str = "idle"
    items: list[dict] = field(default_factory=list)
    files: dict[str, bytes] = field(default_factory=dict)
    usage_by_model: dict[str, dict] | None = None
    last_task_error: dict | None = None
    llm_model: str | None = None
    created_at: float = field(default_factory=time.time)
    unbound: int = 0  # requests left before a runner binds (live servers bind managed sessions asynchronously)
    pending_inputs: list = field(default_factory=list)
    pending_elicitations: list = field(default_factory=list)
    _hold: int | None = None  # None: end turn; -1: run forever; n: report running for n more polls

    # -- scripting helpers -----------------------------------------------------------------------------------

    def say(self, text: str) -> None:
        self.items.append({"type": "message", "data": {"role": "assistant",
                                                       "content": [{"type": "output_text", "text": text}]}})

    def call(self, name: str, arguments: dict | str, output: str | None = None) -> None:
        args = arguments if isinstance(arguments, str) else json.dumps(arguments)
        self.items.append({"type": "function_call", "data": {"name": name, "arguments": args}})
        if output is not None:
            self.items.append({"type": "function_call_output", "data": {"output": output}})

    def write(self, path: str, content: str | bytes) -> None:
        self.files[path.strip("/")] = content.encode() if isinstance(content, str) else content

    def usage(self, model: str, input_tokens: int = 0, output_tokens: int = 0, cache_read: int = 0,
              cache_write: int = 0, cost: float | None = None) -> None:
        self.usage_by_model = self.usage_by_model or {}
        u = self.usage_by_model.setdefault(model, {"input_tokens": 0, "output_tokens": 0,
                                                   "cache_read_input_tokens": 0,
                                                   "cache_creation_input_tokens": 0, "total_cost_usd": None})
        u["input_tokens"] += input_tokens
        u["output_tokens"] += output_tokens
        u["cache_read_input_tokens"] += cache_read
        u["cache_creation_input_tokens"] += cache_write
        if cost is not None:
            u["total_cost_usd"] = (u["total_cost_usd"] or 0.0) + cost
        self.llm_model = self.llm_model or model

    def resource_event(self, event_type: str = "session.resource.created") -> None:
        """A non-conversational item, shaped as live (runs/pi-deepseek/1/transcript.json)."""
        created = event_type.endswith(".created")
        self.items.append({
            "id": secrets.token_hex(16), "type": "resource_event", "status": "completed", "response_id": self.id,
            "created_at": int(time.time()), "created_by": None,
            "data": {"event_type": event_type, "resource_id": "terminal_tui_main", "resource_type": "terminal",
                     "resource": {"id": "terminal_tui_main", "object": "session.resource", "type": "terminal",
                                  "session_id": self.id, "name": "tui:main",
                                  "metadata": {"terminal_name": "tui", "session_key": "main", "running": True},
                                  "environment": "env_terminal_tui_main"} if created else None}})

    def ask_tool(self, message: str) -> None:
        """Call claude-sdk's AskUserQuestion: the turn blocks on an elicitation until it is resolved."""
        self.call("AskUserQuestion", {"questions": [{"question": message}]})
        self.pending_elicitations.append({"elicitation_id": f"elicit_{secrets.token_hex(4)}",
                                          "params": {"mode": "form", "message": message}})
        self._hold = -1

    def fail(self, code: str = "task_failed", message: str = "task failed") -> None:
        err = {"code": code, "message": message}
        self.items.append({"type": "error", "data": dict(err)})
        self.last_task_error = err
        self.status = "failed"

    def stay_running(self) -> None:
        """Never end this turn (until interrupted)."""
        self._hold = -1

    def running_for(self, polls: int) -> None:
        """Report ``running`` for the next ``polls`` session reads, then ``idle``."""
        self._hold = polls

    # -- wire ------------------------------------------------------------------------------------------------

    @property
    def total_cost_usd(self) -> float | None:
        costs = [u["total_cost_usd"] for u in (self.usage_by_model or {}).values() if u["total_cost_usd"] is not None]
        return sum(costs) if costs else None

    def summary(self) -> dict:
        return {"id": self.id, "object": "session", "title": self.title, "agent_id": self.agent_id,
                "agent_name": self.agent_name, "status": self.status, "host_type": "managed",
                "created_at": self.created_at, "runner_online": self.unbound == 0}

    def poll(self) -> dict:
        if self.status == "running" and self._hold is not None and self._hold >= 0:
            if self._hold == 0:
                self.status, self._hold = "idle", None
            else:
                self._hold -= 1
        return {**self.summary(), "total_cost_usd": self.total_cost_usd, "usage_by_model": self.usage_by_model,
                "last_task_error": self.last_task_error, "llm_model": self.llm_model,
                "pending_inputs": list(self.pending_inputs), "failed_inputs": [],
                "pending_elicitations": [dict(e) for e in self.pending_elicitations]}


class FakeOmnigent:
    def __init__(self, client_id: str = "fg-test", client_secret: str = "fg-secret", token_ttl: float = 3600):
        self.client_id, self.client_secret, self.token_ttl = client_id, client_secret, token_ttl
        self.now: Callable[[], float] = time.time
        self.tokens: dict[str, float] = {}  # token -> expiry
        self.tokens_issued = 0
        self.always_401 = False
        self.echo_auth_in_errors = False  # 404 bodies echo the Authorization header (tests scrubbing)
        self.page_size = 100
        self.created_efforts: list[tuple[str, str | None]] = []  # (title, reasoning_effort) per create
        self.created_agents: list[tuple[str, str]] = []  # (title, agent name) per create
        self.bind_after = 0  # new sessions answer this many requests unbound (runner_online false, fs 409)
        # path -> HTTP status for the next download of that file; 404 also deletes it (gone between list and read)
        self.read_errors: dict[str, int] = {}
        self.agents: dict[str, dict] = {}
        self.sessions: dict[str, FakeSession] = {}
        self.scripts: dict[str, list[Turn]] = {}
        self.events: list[tuple[str, dict]] = []  # (session_id, body) for every POST .../events
        self.headers: list[dict] = []  # lower-cased request headers of every /v1 request
        self.raw_paths: list[str] = []  # raw (still-encoded) request paths
        self._ids = itertools.count(1)
        self.app = self._build()

    # -- test API --------------------------------------------------------------------------------------------

    def client(self) -> TestClient:
        return TestClient(self.app)

    def script(self, agent_name: str, turns: list[Turn]) -> None:
        self.scripts[agent_name] = list(turns)

    def revoke_tokens(self) -> None:
        self.tokens.clear()

    def session(self, session_id: str) -> FakeSession:
        return self.sessions[session_id]

    def by_title(self, title: str) -> FakeSession:
        return next(s for s in self.sessions.values() if s.title == title)

    # -- internals -------------------------------------------------------------------------------------------

    def _id(self, prefix: str) -> str:
        return f"{prefix}_{next(self._ids):06d}"

    def _page(self, rows: list[dict], request: Request) -> dict:
        after = request.query_params.get("after")
        limit = min(int(request.query_params.get("limit", self.page_size)), self.page_size)
        start = next((i + 1 for i, r in enumerate(rows) if r["id"] == after), 0) if after else 0
        page = rows[start:start + limit]
        return {"object": "list", "data": page, "has_more": start + limit < len(rows),
                "last_id": page[-1]["id"] if page else None}

    def _turn(self, s: FakeSession, text: str) -> None:
        s.items.append({"type": "message", "data": {"role": "user",
                                                    "content": [{"type": "input_text", "text": text}]}})
        s.status, s._hold, s.last_task_error = "running", None, None
        turns = self.scripts.get(s.agent_name, [])
        if turns:
            turns.pop(0)(s, text)
        if s.status == "running" and s._hold is None:
            s.status = "idle"

    def _build(self) -> FastAPI:
        app = FastAPI()
        fs = "/v1/sessions/{sid}/resources/environments/default/filesystem/{path:path}"

        @app.middleware("http")
        async def auth(request: Request, call_next):
            self.raw_paths.append(request.scope.get("raw_path", b"").decode())
            if not request.url.path.startswith("/v1/"):
                return await call_next(request)
            self.headers.append({k.lower(): v for k, v in request.headers.items()})
            if "origin" not in request.headers:
                return _err(403, "origin_required")
            token = request.headers.get("authorization", "").removeprefix("Bearer ")
            exp = self.tokens.get(token)
            if self.always_401 or exp is None or self.now() >= exp:
                return _err(401, "unauthorized", "invalid or expired token")
            request.state.auth = request.headers["authorization"]
            return await call_next(request)

        @app.get("/health")
        def health():
            return {"status": "ok"}

        @app.post("/oauth/token")
        async def token(request: Request):
            form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
            basic = request.headers.get("authorization", "")
            try:
                cid, _, secret = base64.b64decode(basic.removeprefix("Basic ")).decode().partition(":")
            except ValueError:
                cid = secret = ""
            if form.get("grant_type") != "client_credentials":
                return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
            if (cid, secret) != (self.client_id, self.client_secret):
                return JSONResponse({"error": "invalid_client"}, status_code=401)
            tok = secrets.token_urlsafe(16)
            self.tokens[tok] = self.now() + self.token_ttl
            self.tokens_issued += 1
            return {"access_token": tok, "token_type": "Bearer", "expires_in": int(self.token_ttl) or 1,
                    "scope": "sessions"}

        @app.post("/v1/agents")
        async def install(request: Request):
            raw = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + await request.body()
            msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(raw)
            bundle = next((p.get_payload(decode=True) for p in msg.iter_parts()
                           if p.get_param("name", header="content-disposition") == "bundle"), None)
            if bundle is None:
                return _err(400, "missing_bundle")
            with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as tar:
                config = yaml.safe_load(tar.extractfile("config.yaml").read())
            name = config["name"]
            agent = next((a for a in self.agents.values() if a["name"] == name), None)
            if agent:
                agent["version"] += 1
                agent["config"] = config
            else:
                agent = {"id": self._id("agent"), "object": "agent", "name": name, "version": 1, "config": config}
                self.agents[agent["id"]] = agent
            return {"id": agent["id"], "name": name, "version": agent["version"]}

        @app.get("/v1/agents")
        def agents():
            return {"object": "list", "data": [{k: v for k, v in a.items() if k != "config"}
                                               for a in self.agents.values()]}

        @app.delete("/v1/agents/{aid}")
        def delete_agent(aid: str, force: bool = False):
            if aid not in self.agents:
                return _err(404, "not_found")
            if not force and any(s.agent_id == aid for s in self.sessions.values()):
                return _err(409, "agent_in_use", "agent has sessions")
            del self.agents[aid]
            return {"id": aid, "deleted": True}

        @app.post("/v1/sessions")
        async def create_session(request: Request):
            body = await request.json()
            agent = self.agents.get(body.get("agent_id"))
            if agent is None:
                return _err(404, "not_found", "agent not found")
            s = FakeSession(self._id("sess"), agent["id"], agent["name"], body.get("title", ""),
                            unbound=self.bind_after)
            self.created_efforts.append((s.title, body.get("reasoning_effort")))
            self.created_agents.append((s.title, agent["name"]))
            s.resource_event("session.resource.created")
            s.resource_event("session.resource.deleted")
            self.sessions[s.id] = s
            return JSONResponse(s.summary(), status_code=201)

        @app.get("/v1/sessions")
        def list_sessions(request: Request):
            return self._page([s.summary() for s in self.sessions.values()], request)

        def find(request: Request, sid: str):
            s = self.sessions.get(sid)
            if s is None:
                msg = f"no session (auth {request.state.auth})" if self.echo_auth_in_errors else "no session"
                return None, _err(404, "not_found", msg)
            return s, None

        @app.get("/v1/sessions/{sid}")
        def get_session(sid: str, request: Request, include_items: bool = False):
            s, e = find(request, sid)
            if e:
                return e
            body = s.poll()
            s.unbound = max(0, s.unbound - 1)
            if include_items:  # the live server returns only the newest ITEMS_WINDOW items here
                body["items"] = list(s.items[-ITEMS_WINDOW:])
            return body

        @app.get("/v1/sessions/{sid}/items")
        def list_items(sid: str, request: Request, limit: int = 100, order: str = "asc", after: str | None = None):
            s, e = find(request, sid)
            if e:
                return e
            start = int(after.removeprefix("pos_")) + 1 if after else 0  # positional cursor; items unchanged
            page = s.items[start:start + min(limit, self.page_size)]
            end = start + len(page)
            # the live /items endpoint returns items flat: data's fields sit beside the envelope (checked 2026-12-14)
            flat = [{**{k: v for k, v in i.items() if k != "data"}, **(i.get("data") or {})} for i in page]
            return {"object": "list", "data": flat, "first_id": f"pos_{start}" if page else None,
                    "last_id": f"pos_{end - 1}" if page else None, "has_more": end < len(s.items)}

        @app.delete("/v1/sessions/{sid}")
        def delete_session(sid: str, request: Request):
            s, e = find(request, sid)
            if e:
                return e
            del self.sessions[sid]
            return {"id": sid, "deleted": True}

        @app.post("/v1/sessions/{sid}/events")
        async def events(sid: str, request: Request):
            s, e = find(request, sid)
            if e:
                return e
            body = await request.json()
            self.events.append((sid, body))
            if body.get("type") == "interrupt":
                if s.status == "running":
                    s.status, s._hold = "idle", None
            elif body.get("type") == "message":
                text = "".join(c.get("text", "") for c in body["data"]["content"])
                self._turn(s, text)
            else:
                return _err(400, "bad_event")
            return JSONResponse({"accepted": True}, status_code=202)

        @app.post("/v1/sessions/{sid}/elicitations/{eid}/resolve")
        async def resolve(sid: str, eid: str, request: Request):
            s, e = find(request, sid)
            if e:
                return e
            if not any(x["elicitation_id"] == eid for x in s.pending_elicitations):
                return _err(404, "not_found")
            body = await request.json()
            self.events.append((sid, {"type": "resolve", "elicitation_id": eid, **body}))
            s.pending_elicitations = [x for x in s.pending_elicitations if x["elicitation_id"] != eid]
            if not s.pending_elicitations:  # live: declining cancels the blocked turn
                s.status, s._hold = "idle", None
            return {"resolved": True}

        @app.put(fs)
        async def write(sid: str, path: str, request: Request):
            s, e = find(request, sid)
            if e:
                return e
            if s.unbound:
                s.unbound -= 1
                return _err(409, "conflict", f"conversation '{sid}' is not bound to a runner; resume the session "
                                             "to bind a registered runner")
            data = (await request.json())["content"].encode()
            s.files[path.strip("/")] = data
            return {"object": "session.environment.filesystem.write_result", "path": path.strip("/"),
                    "bytes_written": len(data)}

        @app.get(fs)
        def read(sid: str, path: str, request: Request, download: bool = False):
            s, e = find(request, sid)
            if e:
                return e
            if s.unbound:
                s.unbound -= 1
                return _err(409, "conflict", f"conversation '{sid}' is not bound to a runner; resume the session "
                                             "to bind a registered runner")
            path = path.strip("/")
            if download and path in s.files and path in self.read_errors:
                status = self.read_errors.pop(path)
                if status == 404:
                    del s.files[path]
                return _err(status, "not_found" if status == 404 else "read_failed")
            if path in s.files:
                if download:
                    return Response(s.files[path], media_type="application/octet-stream")
                return {"id": path, "name": path.rsplit("/", 1)[-1], "path": path, "type": "file",
                        "bytes": len(s.files[path])}
            prefix = path + "/" if path else ""
            children: dict[str, dict] = {}
            for f, data in s.files.items():
                if not f.startswith(prefix):
                    continue
                head, sep, _ = f[len(prefix):].partition("/")
                p = prefix + head
                children[p] = {"id": p, "name": head, "path": p, "type": "directory" if sep else "file",
                               "bytes": 0 if sep else len(data)}
            if not children and path:
                return _err(404, "not_found", "no such file or directory")
            return self._page([children[k] for k in sorted(children)], request)

        return app
