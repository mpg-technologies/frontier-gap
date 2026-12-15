"""HTTP client for an Omnigent server: OAuth client-credentials, token refresh, retry while unreachable."""
from __future__ import annotations

import io
import logging
import re
import tarfile
import time
from pathlib import Path
from urllib.parse import quote

import httpx

from fg import ROOT

log = logging.getLogger(__name__)

DEFAULT_URL = "http://127.0.0.1:3003"
WORKSPACE_ROOT = "/sandbox/workspace/"
FS = "resources/environments/default/filesystem"
RETRY_STATUSES = {502, 503, 504}
POST_SAFE_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout)  # request never reached the server
UNBOUND = "not bound to a runner"  # 409 while a new managed session's runner is still binding (refused, so safe)
MAX_BACKOFF_S = 30.0
REFRESH_AT = 0.9  # refresh once 90% of the token lifetime has passed


class OmnigentUnavailable(Exception):
    """The server could not be reached for the whole retry window."""


class OmnigentError(Exception):
    """A non-success HTTP response. Carries status and body, never request headers."""

    def __init__(self, status: int, body: str, where: str = ""):
        self.status, self.body, self.where = status, body, where
        super().__init__(f"{where} -> HTTP {status}: {body[:1000]}".strip())


ITEM_ENVELOPE = frozenset({"id", "object", "type", "status", "response_id", "created_at", "created_by"})


def _nest(item: dict) -> dict:
    """/items returns an item flat (role, content, ... beside the envelope); the kit reads them under "data",
    as include_items returns them."""
    if "data" in item:
        return item
    return {**{k: v for k, v in item.items() if k in ITEM_ENVELOPE},
            "data": {k: v for k, v in item.items() if k not in ITEM_ENVELOPE}}


def encode_path(path: str) -> str:
    return "/".join(quote(seg, safe="") for seg in path.strip("/").split("/")) if path.strip("/") else ""


def read_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.removeprefix("export ").split("=", 1)
        env[k.strip()] = v.strip().strip("'\"")
    return env


class OmnigentClient:
    def __init__(self, base_url: str, client_id: str, client_secret: str, http: httpx.Client | None = None,
                 retry_for_s: float = 300, sleep=time.sleep, now=time.time):
        self.base_url = base_url.rstrip("/")
        self.client_id = client_id
        self._secret = client_secret
        self.http = http or httpx.Client(timeout=60)
        self.retry_for_s = retry_for_s
        self.sleep, self.now = sleep, now
        self._token: str | None = None
        self._refresh_after = 0.0

    def __repr__(self):
        return f"OmnigentClient({self.base_url!r}, client_id={self.client_id!r})"

    @classmethod
    def from_env(cls, env_file: Path = ROOT / ".env", **kw) -> OmnigentClient:
        env = read_env(env_file)
        missing = [k for k in ("FG_OMNIGENT_CLIENT_ID", "FG_OMNIGENT_CLIENT_SECRET") if not env.get(k)]
        if missing:
            raise ValueError(f"{env_file}: missing {', '.join(missing)}")
        return cls(env.get("FG_OMNIGENT_URL") or DEFAULT_URL, env["FG_OMNIGENT_CLIENT_ID"],
                   env["FG_OMNIGENT_CLIENT_SECRET"], **kw)

    # -- transport -------------------------------------------------------------------------------------------

    def _scrub(self, text: str) -> str:
        text = re.sub(r"(?i)bearer\s+\S+", "[redacted]", text)
        for s in (self._secret, self._token):
            if s:
                text = text.replace(s, "[redacted]")
        return text

    def _send(self, method: str, path: str, idempotent: bool | None = None, **kw) -> httpx.Response:
        """One request, retried with backoff while the server is unreachable.

        Non-idempotent requests (POST, unless told otherwise) retry only errors that prove the request never
        left; any other transport error raises OmnigentUnavailable marked "outcome unknown", so callers must
        not re-send.
        """
        url = self.base_url + path
        headers = {"Origin": self.base_url, **kw.pop("headers", {})}
        if idempotent is None:
            idempotent = method != "POST"
        retryable = httpx.TransportError if idempotent else POST_SAFE_ERRORS
        start, delay = None, 1.0
        while True:
            try:
                r = self.http.request(method, url, headers=headers, **kw)
                log.debug("%s %s -> %s", method, path, r.status_code)
                unbound = r.status_code == 409 and UNBOUND in r.text
                if r.status_code not in RETRY_STATUSES and not unbound:
                    return r
                reason = "no runner bound yet" if unbound else f"HTTP {r.status_code}"
            except retryable as e:
                reason = type(e).__name__
            except httpx.TransportError as e:
                raise OmnigentUnavailable(f"{method} {path}: {type(e).__name__}; outcome unknown, "
                                          "do not re-send") from None
            t = self.now()
            start = t if start is None else start
            remaining = self.retry_for_s - (t - start)
            if remaining <= 0:
                raise OmnigentUnavailable(f"{method} {path}: unreachable for {self.retry_for_s:.0f}s ({reason})")
            log.warning("%s %s: %s; retrying in %.0fs", method, path, reason, min(delay, remaining))
            self.sleep(min(delay, remaining))
            delay = min(delay * 2, MAX_BACKOFF_S)

    def _error(self, r: httpx.Response, where: str) -> OmnigentError:
        return OmnigentError(r.status_code, self._scrub(r.text), where)

    def _fetch_token(self) -> str:
        t0 = self.now()
        r = self._send("POST", "/oauth/token", idempotent=True, data={"grant_type": "client_credentials"},
                       auth=(self.client_id, self._secret))
        if r.status_code != 200:
            raise self._error(r, "POST /oauth/token")
        body = r.json()
        self._token = body["access_token"]
        self._refresh_after = t0 + float(body.get("expires_in", 3600)) * REFRESH_AT
        return self._token

    def _auth(self) -> str:
        if self._token is None or self.now() >= self._refresh_after:
            return self._fetch_token()
        return self._token

    def _api(self, method: str, path: str, ok=(200, 201, 202, 204), **kw) -> httpx.Response:
        r = self._send(method, path, headers={"Authorization": f"Bearer {self._auth()}"}, **kw)
        if r.status_code == 401:  # revoked or expired early: refresh and retry once
            self._token = None
            r = self._send(method, path, headers={"Authorization": f"Bearer {self._auth()}"}, **kw)
        if r.status_code not in ok:
            raise self._error(r, f"{method} {path}")
        return r

    def _pages(self, path: str, params: dict) -> list[dict]:
        out, after = [], None
        while True:
            body = self._api("GET", path, params={**params, **({"after": after} if after else {})}).json()
            out += body.get("data", [])
            if not body.get("has_more") or not body.get("last_id"):
                return out
            after = body["last_id"]

    # -- agents ----------------------------------------------------------------------------------------------

    def install_agent(self, config_yaml: str) -> str:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            data = config_yaml.encode()
            info = tarfile.TarInfo("config.yaml")
            info.size, info.mtime, info.mode = len(data), int(time.time()), 0o644
            tar.addfile(info, io.BytesIO(data))
        r = self._api("POST", "/v1/agents", files={"bundle": ("bundle.tar.gz", buf.getvalue(), "application/gzip")})
        return r.json()["id"]

    def delete_agent(self, agent_id: str, force: bool = False) -> None:
        self._api("DELETE", f"/v1/agents/{quote(agent_id, safe='')}", params={"force": "true"} if force else None)

    def list_agents(self) -> list[dict]:
        return self._api("GET", "/v1/agents").json().get("data", [])

    # -- sessions --------------------------------------------------------------------------------------------

    def _s(self, session_id: str) -> str:
        return f"/v1/sessions/{quote(session_id, safe='')}"

    def create_session(self, agent_id: str, title: str, reasoning_effort: str | None = None) -> str:
        """Create a managed session and return its id at once. Record the id, then call ``wait_runner``: the
        runner binds asynchronously (minutes, live), and an id lost in that wait is a leaked sandbox."""
        body = {"agent_id": agent_id, "host_type": "managed", "title": title}
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort
        r = self._api("POST", "/v1/sessions", json=body)
        return r.json()["id"]

    def wait_runner(self, session_id: str) -> None:
        """Managed sessions get their runner asynchronously; file calls 409 until it is bound."""
        start, delay = self.now(), 1.0
        while not self.get_session(session_id).get("runner_online", True):
            remaining = self.retry_for_s - (self.now() - start)
            if remaining <= 0:
                raise OmnigentUnavailable(f"session {session_id}: no runner bound after {self.retry_for_s:.0f}s")
            self.sleep(min(delay, remaining))
            delay = min(delay * 2, MAX_BACKOFF_S)

    def send_message(self, session_id: str, text: str) -> None:
        self._api("POST", f"{self._s(session_id)}/events", json={
            "type": "message", "data": {"role": "user", "content": [{"type": "input_text", "text": text}]}})

    def interrupt(self, session_id: str) -> None:
        self._api("POST", f"{self._s(session_id)}/events", json={"type": "interrupt"})

    def decline_elicitation(self, session_id: str, elicitation_id: str) -> None:
        """Decline a pending elicitation (e.g. claude-sdk's AskUserQuestion); live, this cancels the blocked turn."""
        self._api("POST", f"{self._s(session_id)}/elicitations/{encode_path(elicitation_id)}/resolve",
                  json={"action": "decline"})

    def get_session(self, session_id: str) -> dict:
        """The session with its full item history. include_items returns only the newest 100 items on the live
        server, so the items come from the paginated /items endpoint instead."""
        body = self._api("GET", self._s(session_id), params={"include_items": "false"}).json()
        body["items"] = [_nest(i) for i in self._pages(f"{self._s(session_id)}/items", {"limit": 500, "order": "asc"})]
        return body

    def delete_session(self, session_id: str) -> None:
        self._api("DELETE", self._s(session_id))

    def list_sessions(self) -> list[dict]:
        return self._pages("/v1/sessions", {"visibility": "mine"})

    # -- workspace files -------------------------------------------------------------------------------------

    def _fs(self, session_id: str, path: str) -> str:
        return f"{self._s(session_id)}/{FS}/{encode_path(path)}"

    def write_file(self, session_id: str, path: str, text: str) -> None:
        self._api("PUT", self._fs(session_id, path), json={"content": text})

    def read_file(self, session_id: str, path: str) -> bytes:
        return self._api("GET", self._fs(session_id, path), params={"download": "true"}).content

    def list_dir(self, session_id: str, path: str = "") -> list[dict]:
        entries = self._pages(self._fs(session_id, path), {"limit": 100})
        for e in entries:  # normalise to workspace-relative paths
            e["path"] = e["path"].removeprefix(WORKSPACE_ROOT).lstrip("/")
        return entries

    def health(self) -> bool:
        try:
            return self.http.get(self.base_url + "/health", headers={"Origin": self.base_url}).status_code == 200
        except httpx.TransportError:
            return False
