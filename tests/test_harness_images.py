import re
import shutil
import subprocess

import fg
from fg import evidence
from fg.eval import scorer
from fg.harness import images


def test_tag_is_stable():
    assert images.image_tag("keyproxy") == images.image_tag("keyproxy")
    assert re.fullmatch(rf"localhost/fg-keyproxy:{re.escape(fg.__version__)}-[0-9a-f]{{12}}",
                        images.image_tag("keyproxy"))


def test_tag_changes_with_any_file(tmp_path, monkeypatch):
    copy = tmp_path / "keyproxy"
    shutil.copytree(images.IMAGES["keyproxy"], copy)
    monkeypatch.setitem(images.IMAGES, "keyproxy", copy)
    before = images.image_tag("keyproxy")
    target = copy / "default.conf.template"
    target.write_bytes(target.read_bytes() + b"#")
    assert images.image_tag("keyproxy") != before


def test_agent_containerfile_pins():
    text = (images.IMAGES["agent"] / "Containerfile").read_text()
    for pin in ("@anthropic-ai/claude-code@2.1.347", "@mariozechner/pi-coding-agent@0.73.1", "@openai/codex@0.177.4"):
        assert pin in text
    froms = [line for line in text.splitlines() if line.startswith("FROM ")]
    assert froms and all("@sha256:" in line for line in froms)


def test_other_containerfiles_pin_base_digests():
    for name in ("keyproxy", "egress"):
        froms = [ln for ln in (images.IMAGES[name] / "Containerfile").read_text().splitlines() if ln.startswith("FROM ")]
        assert froms and all("@sha256:" in ln for ln in froms)


def test_keyproxy_template_has_no_literal_key():
    text = (images.IMAGES["keyproxy"] / "default.conf.template").read_text()
    assert "${OPENROUTER_API_KEY}" in text
    assert "sk-or-" not in text


def test_build_argv_uses_connection():
    argv = images.build_argv("egress", "harness")
    assert argv[:3] == ["podman", "--connection", "harness"]
    assert images.image_tag("egress") in argv


def test_missing_images_lists_unbuilt():
    present = {images.image_tag("agent")}

    def runner(argv, **kw):
        return subprocess.CompletedProcess(argv, 0 if argv[-1] in present else 1)

    assert images.missing_images(None, runner) == ["keyproxy", "egress", "scorer", "evidence"]


def _keyproxy_allows(path: str) -> bool:
    """Whether the key proxy forwards ``path``: nginx normalises the URI (dot segments, query dropped) and then
    matches the template's one forwarding location; everything else answers 403."""
    import posixpath
    template = (images.IMAGES["keyproxy"] / "default.conf.template").read_text()
    (regex,) = re.findall(r"location ~ (\S+) \{", template)
    uri = posixpath.normpath(path.split("?", 1)[0])
    return re.search(regex, uri) is not None


def test_keyproxy_forwards_only_the_harness_endpoints():
    allowed = ["/api/v1/messages", "/api/v1/messages?beta=true", "/api/v1/chat/completions",
               "/openrouter.ai/api/v1/chat/completions", "/api/v1/responses", "/api/v1/key", "/openrouter.ai/api/v1/key",
               "/api/v1/messages/count_tokens", "/api/v1/models", "/openrouter.ai/api/v1/models"]
    denied = ["/api/v1/keys", "/openrouter.ai/api/v1/keys", "/api/v1/keys/abc", "/api/v1/credits",
              "/api/v1/generation", "/api/v1/generation?id=gen-1", "/api/v1/models/x",
              "/api/v1/messages/count_tokens/x", "/api/v1/models/../keys", "/api/v1/generations", "/api/v1/models/x/endpoints",
              "/api/v1/key/../keys", "/api/v1/messagesX", "/api/v1/responses/abc", "/openrouter.ai/other", "/other",
              "/x/api/v1/key", "/api/v1/auth/keys"]
    assert [p for p in allowed if not _keyproxy_allows(p)] == []
    assert [p for p in denied if _keyproxy_allows(p)] == []


def test_evidence_image_builds_on_the_scorer_image():
    argv = images.build_argv("evidence", "box")
    assert argv[:3] == ["podman", "--connection", "box"] and "build" in argv
    assert f"SCORER={scorer.scorer_image()}" in argv and evidence.IMAGE in argv
