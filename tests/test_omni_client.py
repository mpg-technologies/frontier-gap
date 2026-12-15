import httpx
import pytest

from fg.omnigent.client import OmnigentClient, OmnigentError, OmnigentUnavailable
from tests.fake_omnigent import FakeOmnigent

CID, SECRET = "fg-test-client", "s3cret-value-xyz"
BUILDER = "name: fg-build-x\nharness: claude-sdk\n"


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept: list[float] = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def make(fake=None, clock=None, **kw):
    fake = fake or FakeOmnigent(client_id=CID, client_secret=SECRET)
    clock = clock or Clock()
    fake.now = clock
    client = OmnigentClient("http://omni.test", CID, kw.pop("secret", SECRET), http=fake.client(),
                            sleep=clock.sleep, now=clock, **kw)
    return fake, client, clock


def test_install_and_session_roundtrip():
    fake, c, _ = make()
    assert c.health()
    aid = c.install_agent(BUILDER)
    assert c.install_agent(BUILDER) == aid  # reinstall bumps version, same id
    assert fake.agents[aid]["version"] == 2
    assert [a["name"] for a in c.list_agents()] == ["fg-build-x"]

    fake.script("fg-build-x", [lambda s, text: s.say(f"echo {text}")])
    fake.page_size = 2
    sids = [c.create_session(aid, f"fg:x:1:{step}") for step in ("build", "CR1", "CR2")]
    s = c.get_session(sids[0])
    assert s["status"] == "idle" and [i["type"] for i in s["items"]] == ["resource_event"] * 2
    assert {x["title"] for x in c.list_sessions()} == {"fg:x:1:build", "fg:x:1:CR1", "fg:x:1:CR2"}

    c.send_message(sids[0], "hi")
    s = c.get_session(sids[0])
    assert s["status"] == "idle"
    assert s["items"][-1] == {"type": "message", "data": {"role": "assistant",
                                                         "content": [{"type": "output_text", "text": "echo hi"}]}}

    with pytest.raises(OmnigentError) as e:
        c.delete_agent(aid)
    assert e.value.status == 409
    c.delete_session(sids[0])
    with pytest.raises(OmnigentError) as e:
        c.delete_session(sids[0])
    assert e.value.status == 404
    c.delete_agent(aid, force=True)
    assert c.list_agents() == []


def test_message_shape():
    fake, c, _ = make()
    aid = c.install_agent(BUILDER)
    sid = c.create_session(aid, "fg:x:1:build")

    def turn(s, text):
        s.call("bash", {"cmd": "ls"}, output="README.md")
        s.write("notes.txt", "n")
        s.usage("m/x", input_tokens=10, output_tokens=5, cost=0.25)
        s.stay_running()

    fake.script("fg-build-x", [turn, lambda s, t: s.fail("boom", "sandbox died")])
    c.send_message(sid, "build it")
    assert fake.events[-1] == (sid, {"type": "message", "data": {
        "role": "user", "content": [{"type": "input_text", "text": "build it"}]}})
    assert fake.headers[-1]["origin"] == "http://omni.test"
    s = c.get_session(sid)
    assert s["status"] == "running"
    types = [i["type"] for i in s["items"]]
    assert types == ["resource_event", "resource_event", "message", "function_call", "function_call_output"]
    assert s["items"][3]["data"]["name"] == "bash"
    assert s["usage_by_model"]["m/x"]["output_tokens"] == 5
    assert s["total_cost_usd"] == 0.25
    c.interrupt(sid)
    assert fake.events[-1] == (sid, {"type": "interrupt"})
    assert c.get_session(sid)["status"] == "idle"
    c.send_message(sid, "again")
    s = c.get_session(sid)
    assert s["status"] == "failed"
    assert s["items"][-1] == {"type": "error", "data": {"code": "boom", "message": "sandbox died"}}
    assert s["last_task_error"]["code"] == "boom"


def test_running_for_polls():
    fake, c, _ = make()
    sid = c.create_session(c.install_agent(BUILDER), "t")
    fake.script("fg-build-x", [lambda s, t: (s.say("done"), s.running_for(2))])
    c.send_message(sid, "go")
    assert [c.get_session(sid)["status"] for _ in range(3)] == ["running", "running", "idle"]


def test_file_write_read_list():
    fake, c, _ = make()
    sid = c.create_session(c.install_agent(BUILDER), "t")
    c.write_file(sid, "src/pkg/mod.py", "x = 1\n")
    c.write_file(sid, "src/a.py", "a")
    c.write_file(sid, "src/b.py", "bb")
    c.write_file(sid, "top.txt", "t")
    fake.page_size = 1
    assert c.read_file(sid, "src/pkg/mod.py") == b"x = 1\n"
    root = c.list_dir(sid)
    assert [(e["path"], e["type"]) for e in root] == [("src", "directory"), ("top.txt", "file")]
    src = c.list_dir(sid, "src")
    assert [(e["path"], e["type"], e["bytes"]) for e in src] == [
        ("src/a.py", "file", 1), ("src/b.py", "file", 2), ("src/pkg", "directory", 0)]
    assert [e["path"] for e in c.list_dir(sid, "src/pkg")] == ["src/pkg/mod.py"]


def test_scripted_file_and_binary_read():
    fake, c, _ = make()
    sid = c.create_session(c.install_agent(BUILDER), "t")
    fake.script("fg-build-x", [lambda s, t: s.write("bin/x.bin", b"\x00\xff")])
    c.send_message(sid, "go")
    assert c.read_file(sid, "bin/x.bin") == b"\x00\xff"


def test_paths_are_encoded():
    fake, c, _ = make()
    sid = c.create_session(c.install_agent(BUILDER), "t")
    c.write_file(sid, "a b/é.txt", "héllo")
    assert c.read_file(sid, "a b/é.txt") == "héllo".encode()
    assert [e["path"] for e in c.list_dir(sid, "a b")] == ["a b/é.txt"]
    assert any("a%20b/%C3%A9.txt" in p for p in fake.raw_paths)


def test_refreshes_expired_token():
    fake = FakeOmnigent(client_id=CID, client_secret=SECRET, token_ttl=1)
    fake, c, clock = make(fake)
    c.list_agents()
    assert fake.tokens_issued == 1
    clock.t += 5
    assert c.list_agents() == []
    assert fake.tokens_issued == 2


def test_retries_401_once():
    fake, c, _ = make()
    c.list_agents()
    fake.revoke_tokens()
    assert c.list_agents() == []
    assert fake.tokens_issued == 2
    fake.always_401 = True
    with pytest.raises(OmnigentError) as e:
        c.list_agents()
    assert e.value.status == 401
    assert fake.tokens_issued == 3  # refreshed once, not looped


def test_unreachable_raises_after_retry_window():
    def boom(request):
        raise httpx.ConnectError("refused", request=request)

    clock = Clock()
    c = OmnigentClient("http://omni.test", CID, SECRET, http=httpx.Client(transport=httpx.MockTransport(boom)),
                       sleep=clock.sleep, now=clock)
    start = clock.t
    with pytest.raises(OmnigentUnavailable):
        c.list_agents()
    assert clock.t - start == pytest.approx(300)
    assert clock.slept[0] < clock.slept[3]  # backoff grows
    assert all(a <= b for a, b in zip(clock.slept[:-2], clock.slept[1:-1]))
    assert not c.health()


def test_error_has_no_secret():
    fake = FakeOmnigent(client_id=CID, client_secret=SECRET)
    fake, bad, _ = make(fake, secret=SECRET + "-wrong")
    with pytest.raises(OmnigentError) as e:
        bad.list_agents()
    assert e.value.status == 401
    for s in (str(e.value), repr(e.value)):
        assert SECRET not in s and "Bearer" not in s

    fake, c, _ = make()
    c.list_agents()
    fake.echo_auth_in_errors = True
    with pytest.raises(OmnigentError) as e:
        c.delete_session("nope")
    assert e.value.status == 404
    assert SECRET not in str(e.value) and "Bearer" not in str(e.value)
    assert c._token not in str(e.value)


def test_from_env(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# creds\nFG_OMNIGENT_CLIENT_ID=abc\nFG_OMNIGENT_CLIENT_SECRET='xyz'\n")
    c = OmnigentClient.from_env(env)
    assert (c.base_url, c.client_id) == ("http://127.0.0.1:3003", "abc")
    env.write_text("FG_OMNIGENT_URL=http://h:1/\n")
    with pytest.raises(ValueError, match="FG_OMNIGENT_CLIENT_ID"):
        OmnigentClient.from_env(env)


def test_post_transport_error_is_typed_and_not_resent():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/oauth/token":
            if calls.count("/oauth/token") == 1:
                raise httpx.ReadTimeout("slow", request=request)  # token POST is idempotent: retried
            return httpx.Response(200, json={"access_token": "t", "token_type": "Bearer", "expires_in": 3600})
        raise httpx.ReadTimeout("slow", request=request)

    clock = Clock()
    c = OmnigentClient("http://omni.test", CID, SECRET, http=httpx.Client(transport=httpx.MockTransport(handler)),
                       sleep=clock.sleep, now=clock)
    with pytest.raises(OmnigentUnavailable, match="outcome unknown"):
        c.send_message("sess_1", "hi")
    assert calls.count("/v1/sessions/sess_1/events") == 1  # never re-sent
    assert calls.count("/oauth/token") == 2


def test_create_session_returns_before_runner_binds():
    fake, c, clock = make()
    fake.bind_after = 3
    sid = c.create_session(c.install_agent(BUILDER), "fg:t:1:build")
    assert sid in fake.sessions and not clock.slept  # the caller gets the id at once, to record it
    c.wait_runner(sid)
    c.write_file(sid, "brief.md", "hi")  # would 409 if the runner were not bound yet
    assert fake.sessions[sid].files["brief.md"] == b"hi"
    assert clock.slept  # it waited


def test_wait_runner_never_binds():
    fake, c, clock = make()
    fake.bind_after = 10**6
    sid = c.create_session(c.install_agent(BUILDER), "fg:t:1:build")
    start = clock.t
    with pytest.raises(OmnigentUnavailable, match="runner"):
        c.wait_runner(sid)
    assert clock.t - start == pytest.approx(300)


def test_unbound_file_calls_are_retried():
    fake, c, _ = make()
    sid = c.create_session(c.install_agent(BUILDER), "fg:t:1:build")
    fake.sessions[sid].unbound = 2
    c.write_file(sid, "a.txt", "x")
    fake.sessions[sid].unbound = 2
    assert c.read_file(sid, "a.txt") == b"x"


def test_get_session_returns_full_history_past_the_window():
    fake, c, _ = make()
    fake.page_size = 40  # several pages
    sid = c.create_session(c.install_agent(BUILDER), "fg:t:1:build")
    for n in range(150):
        fake.sessions[sid].say(f"line {n}")
    items = c.get_session(sid)["items"]
    assert len(items) == len(fake.sessions[sid].items) > 100
    assert items[-1]["data"]["content"][0]["text"] == "line 149"
    assert items[2]["data"]["content"][0]["text"] == "line 0"  # after the two creation resource_events
