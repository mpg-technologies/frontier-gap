import re
import shutil
import subprocess

import fg
from fg import evidence
from fg.eval import scorer
from fg.harness import images


def test_tag_is_stable():
    assert images.image_tag("keyproxy") == images.image_tag("keyproxy")
    assert re.fullmatch(rf"localhost/fg-keyproxy:{re.escape(scorer.IMAGE_SERIES)}-[0-9a-f]{{12}}",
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
    for pin in ("@anthropic-ai/claude-code@2.1.347", "@earendil-works/pi-coding-agent@1.12.0", "@openai/codex@0.177.4"):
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
    matches one of the template's forwarding locations; everything else answers 403."""
    import posixpath
    template = (images.IMAGES["keyproxy"] / "default.conf.template").read_text()
    regexes = [r.replace("(?<", "(?P<") for r in re.findall(r'location ~ "?([^\s"]+)"? \{', template)]
    uri = posixpath.normpath(path.split("?", 1)[0])
    return any(re.search(r, uri) for r in regexes)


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
    assert f"SCORER={scorer.scorer_image()}" in argv and images.image_tag("evidence") in argv


def test_evidence_tag_follows_its_files_and_the_scorer(tmp_path, monkeypatch):
    before = images.image_tag("evidence")
    monkeypatch.setattr(scorer, "scorer_image", lambda: "localhost/fg-scorer:other")
    other_scorer = images.image_tag("evidence")
    shutil.copytree(images.EVIDENCE_DIR, tmp_path / "evidence")
    with open(tmp_path / "evidence/Containerfile", "a") as f:
        f.write("RUN true\n")
    monkeypatch.setattr(images, "EVIDENCE_DIR", tmp_path / "evidence")
    assert len({before, other_scorer, images.image_tag("evidence")}) == 3


def test_keyproxy_pin_route_forwards_only_model_calls():
    template = (images.IMAGES["keyproxy"] / "default.conf.template").read_text()
    _regex, pin = re.findall(r'location ~ "?([^\s"]+)"? \{', template)
    pin = pin.replace("(?<", "(?P<")
    for path, want in {"/pin/deepinfra/fp8/api/v1/messages": "deepinfra/fp8",
                       "/pin/mistral/zdr/api/v1/messages": "mistral/zdr",
                       "/pin/openai/api/v1/responses": "openai"}.items():
        assert re.search(pin, path)["pin"] == want
    for path in ("/pin/api/v1/messages", "/pin/deepinfra/fp8/api/v1/key", "/pin/deepinfra/fp8/api/v1/keys",
                 '/pin/a"b/api/v1/messages', "/pin/deepinfra/fp8/api/v1/messages/x",
                 "/pin/openai/api/v1/responses/x"):
        assert not re.search(pin, path)


def test_scorer_and_agent_images_share_a_base():
    """A submission is scored on the system it was written on: another Debian release lacked time zones it used."""
    froms = [[ln.split()[1] for ln in path.read_text().splitlines() if ln.startswith("FROM ")][-1]
             for path in (images.IMAGES["agent"] / "Containerfile", scorer.CONTAINERFILE)]
    assert froms[0] == froms[1] and "@sha256:" in froms[0]
