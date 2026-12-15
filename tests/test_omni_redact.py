import json

from fg.omnigent.redact import REDACTED, scrub, scrub_obj, scrub_tree

OR_KEY = "sk-or-v1-" + "0f1e2d3c" * 8  # fake values, shaped like provider keys
ANT_KEY = "sk-ant-api03-" + "Fake_Key-" * 6


def test_scrub_known_keys_and_assignments():
    text = (f"OPENROUTER_API_KEY={OR_KEY}\nPATH=/usr/bin\nbare {ANT_KEY} here\n"
            "GITHUB_TOKEN: ghp_fake123\nMY_SECRET = hunter2\nmax_tokens: 5\nMAX_TOKENS=5\n")
    out, n = scrub(text)
    assert OR_KEY not in out and ANT_KEY not in out and "ghp_fake123" not in out and "hunter2" not in out
    assert f"OPENROUTER_API_KEY={REDACTED}" in out and f"GITHUB_TOKEN: {REDACTED}" in out
    assert f"MY_SECRET = {REDACTED}" in out and f"bare {REDACTED} here" in out
    assert "PATH=/usr/bin" in out and "max_tokens: 5" in out and "MAX_TOKENS=5" in out
    assert n == 4
    assert scrub(out) == (out, 0)  # idempotent: nothing counted twice


def test_scrub_obj_keeps_json_valid():
    items = [{"type": "function_call_output", "data": {"output": f"OPENROUTER_API_KEY={OR_KEY}"}},
             {"type": "message", "data": {"content": [{"text": f"key {ANT_KEY}"}]}}, 3, None]
    out, n = scrub_obj(items)
    text = json.dumps(out)
    assert n == 2 and OR_KEY not in text and ANT_KEY not in text
    assert json.loads(text)[0]["data"]["output"] == f"OPENROUTER_API_KEY={REDACTED}"
    assert out[2:] == [3, None]


def test_scrub_tree_rewrites_text_files_only(tmp_path):
    (tmp_path / ".env").write_text(f"OPENROUTER_API_KEY={OR_KEY}\nDEBUG=1\n")
    (tmp_path / "app.py").write_text("print('hi')\n")
    (tmp_path / "blob.bin").write_bytes(b"\xff\xfe" + OR_KEY.encode())
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "x").write_text(OR_KEY)
    assert scrub_tree(tmp_path) == 1
    assert (tmp_path / ".env").read_text() == f"OPENROUTER_API_KEY={REDACTED}\nDEBUG=1\n"
    assert (tmp_path / "app.py").read_text() == "print('hi')\n"
    assert (tmp_path / ".git" / "x").read_text() == OR_KEY  # the kit's own git dir is not agent content


def test_scrub_without_generic_only_replaces_key_shapes():
    text = f'API_TOKEN: str = "x"\nkey = "{OR_KEY}"\n'
    out, n = scrub(text, generic=False)
    assert out == f'API_TOKEN: str = "x"\nkey = "{REDACTED}"\n' and n == 1


def test_scrub_tree_never_changes_code(tmp_path):
    code = 'API_TOKEN: str = "x"\n\ndef get_secret(): ...\nMY_SECRET = load()\n'
    (tmp_path / "settings.py").write_text(code)
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=whatever\n")
    (tmp_path / ".env.local").write_text("GITHUB_TOKEN=abc\n")
    (tmp_path / "notes.md").write_text(f"key {OR_KEY}\n")
    assert scrub_tree(tmp_path) == 3
    assert (tmp_path / "settings.py").read_text() == code
    assert (tmp_path / ".env").read_text() == f"OPENROUTER_API_KEY={REDACTED}\n"
    assert (tmp_path / ".env.local").read_text() == f"GITHUB_TOKEN={REDACTED}\n"
    assert (tmp_path / "notes.md").read_text() == f"key {REDACTED}\n"


def test_blank_value_does_not_swallow_next_line():
    text = "JWT_SECRET=\nDATABASE_URL=sqlite:///app.db\nPORT=8000\n"
    assert scrub(text) == (text, 0)


def test_value_stops_at_json_delimiters():
    out, n = scrub('{"cmd": "export OPENROUTER_API_KEY=abc"}')
    assert (out, n) == ('{"cmd": "export OPENROUTER_API_KEY=[REDACTED]"}', 1)
