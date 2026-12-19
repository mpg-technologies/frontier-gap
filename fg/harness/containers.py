"""Container layer: per-run internal networks, the key proxy and egress proxy, and agent containers (Podman)."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Protocol

from fg.eval import scorer
from fg.eval.config import Backend, config_hash, read_env
from fg.harness import images
from fg.harness.types import ContainerSpec

_PROXY = "http://egress:8888"
AGENT_ENV_BUILD = {
    "HTTP_PROXY": _PROXY, "HTTPS_PROXY": _PROXY, "NO_PROXY": "keyproxy",
    "http_proxy": _PROXY, "https_proxy": _PROXY, "no_proxy": "keyproxy",
}
DEFAULT_NETWORK = "podman"
UNAVAILABLE_CODES = {125, 126, 127}


class PodmanUnavailable(Exception):
    """Podman is not runnable (or exited 125-127): infrastructure, the run is resumable."""


class Containers(Protocol):
    def ensure_run(self, run_id: str) -> None: ...
    def start(self, spec: ContainerSpec) -> None: ...
    def exec(self, name: str, argv: list[str]) -> subprocess.Popen: ...
    def remove(self, name: str) -> None: ...
    def teardown_run(self, run_id: str) -> None: ...
    def list_fg(self) -> list[str]: ...


def build_network(run_id: str) -> str:
    return f"fg-{run_id}-build"


def judge_network(run_id: str) -> str:
    return f"fg-{run_id}-judge"


def score_network(run_id: str) -> str:
    """The scorer's network: internal, with only the egress proxy (PyPI). Agent code runs there, so no key proxy."""
    return f"fg-{run_id}-score"


def run_networks(run_id: str) -> tuple[str, str, str]:
    return build_network(run_id), judge_network(run_id), score_network(run_id)


def keyproxy_name(run_id: str) -> str:
    return f"fg-{run_id}-keyproxy"


def egress_name(run_id: str) -> str:
    return f"fg-{run_id}-egress"


class Podman:
    def __init__(self, connection: str | None, env_file: Path, runner=subprocess.run, popen=subprocess.Popen,
                 backends: dict[str, Backend] | None = None):
        self.connection, self.env_file, self.runner, self.popen = connection, env_file, runner, popen
        self.backends = backends or {}

    # -- plumbing --------------------------------------------------------------------------------------------

    def _argv(self, *args: str) -> list[str]:
        return [*scorer._podman(self.connection), *args]

    def _run(self, *args: str, env: dict[str, str] | None = None, check: bool = True):
        """Run a podman command. Raises PodmanUnavailable when podman is missing or exits 125-127; with check,
        any other failure raises CalledProcessError. The caller's env (the key) goes only to this one call."""
        kw = {"env": {**os.environ, **env}} if env else {}
        try:
            res = self.runner(self._argv(*args), capture_output=True, text=True, **kw)
        except OSError as e:
            raise PodmanUnavailable(f"podman not runnable: {e}") from e
        if res.returncode in UNAVAILABLE_CODES:
            raise PodmanUnavailable(f"podman exited {res.returncode}: {(res.stderr or '').strip()[:500]}")
        if check and res.returncode != 0:
            raise subprocess.CalledProcessError(res.returncode, self._argv(*args), res.stdout, res.stderr)
        return res

    def _exists(self, kind: str, name: str) -> bool:
        return self._run(kind, "exists", name, check=False).returncode == 0

    # -- run lifecycle ---------------------------------------------------------------------------------------

    def ensure_run(self, run_id: str) -> None:
        settings = read_env(self.env_file)
        key = settings.get("OPENROUTER_API_KEY")
        if not key:
            raise ValueError(f"{self.env_file}: missing OPENROUTER_API_KEY")
        extra_env = backend_proxy_env(self.backends, settings)
        proxy_env = {"OPENROUTER_API_KEY": key, **extra_env}
        routes = extra_env.get("FG_BACKEND_ROUTES")
        route_hash = config_hash(routes) if routes else None
        labels = ["--label", f"fg.backend-routes={route_hash}"] if route_hash else []
        build, judge, score = run_networks(run_id)
        for net in (build, judge, score):
            if not self._exists("network", net):
                self._run("network", "create", "--internal", net)
        kp, eg = keyproxy_name(run_id), egress_name(run_id)
        if not self._reuse(kp, images.image_tag("keyproxy"), {build, judge, DEFAULT_NETWORK}, route_hash):
            self._run("run", "-d", "--name", kp,
                      "--network", f"{build}:alias=keyproxy", "--network", f"{judge}:alias=keyproxy",
                      "--network", DEFAULT_NETWORK, *labels,
                      *(arg for name in proxy_env for arg in ("-e", name)), images.image_tag("keyproxy"),
                      env=proxy_env)
        if not self._reuse(eg, images.image_tag("egress"), {build, score, DEFAULT_NETWORK}):
            self._run("run", "-d", "--name", eg, "--network", f"{build}:alias=egress",
                      "--network", f"{score}:alias=egress", "--network", DEFAULT_NETWORK, images.image_tag("egress"))

    def _reuse(self, name: str, image: str, networks: set[str], route_hash: str | None = None) -> bool:
        """Start an existing proxy container built from ``image`` and on ``networks``; remove any other (an older
        build of the proxy, or one from before a network was added, must not serve a resumed run). False when the
        caller must create it."""
        if not self._exists("container", name):
            return False
        fmt = ('{{.ImageName}}|{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}'
               '|{{with index .Config.Labels "fg.backend-routes"}}{{.}}{{end}}')
        out = self._run("container", "inspect", "--format", fmt, name, check=False).stdout.strip()
        current, _, tail = out.partition("|")
        nets, _, recorded_hash = tail.partition("|")
        if current == image and networks <= set(nets.split()) and recorded_hash == (route_hash or ""):
            self._run("start", name)
            return True
        self.remove(name)
        return False

    def start(self, spec: ContainerSpec) -> None:
        self.remove(spec.name)
        nets: list[str] = []
        for n in spec.networks:
            nets += ["--network", n + (":" + ",".join(f"alias={a}" for a in spec.aliases) if spec.aliases else "")]
        mounts = [x for host, dest in spec.mounts.items() for x in ("-v", f"{host}:{dest}")]
        envs = [x for k, v in spec.env.items() for x in ("-e", f"{k}={v}")]
        self._run("run", "-d", "--name", spec.name, *nets, "--userns", "keep-id:uid=1000,gid=1000",
                  "--memory", "4g", "--cpus", "2", *mounts, *envs, spec.image)

    def exec(self, name: str, argv: list[str]) -> subprocess.Popen:
        try:
            return self.popen(self._argv("exec", name, *argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, text=True)
        except OSError as e:
            raise PodmanUnavailable(f"podman not runnable: {e}") from e

    def remove(self, name: str) -> None:
        self._run("rm", "-f", "--ignore", name, check=False)

    def teardown_run(self, run_id: str) -> None:
        prefix = f"fg-{run_id}-"
        names = [n for n in self.list_fg() if n.startswith(prefix)]
        nets = set(run_networks(run_id))
        for n in names:
            if n not in nets:
                self.remove(n)
        for n in nets & set(names):
            self._run("network", "rm", "-f", n, check=False)

    def list_fg(self) -> list[str]:
        out: list[str] = []
        for args in (("ps", "-a", "--format", "{{.Names}}"), ("network", "ls", "--format", "{{.Name}}")):
            out += [n for n in self._run(*args).stdout.split() if n.startswith("fg-")]
        return out


def backend_proxy_env(backends: dict[str, Backend], settings: dict[str, str]) -> dict[str, str]:
    """Render only fixed API paths to configured upstreams. Credentials are substituted inside the proxy."""
    env: dict[str, str] = {}
    locations = []
    for i, (name, backend) in enumerate(sorted(backends.items())):
        url = settings.get(backend.base_url_env, "").rstrip("/")
        if not re.fullmatch(r"https?://[A-Za-z0-9.-]+(?::[0-9]+)?(?:/[A-Za-z0-9_~.-]+)*", url):
            raise ValueError(f"backend {name}: set {backend.base_url_env} to an HTTP(S) API base URL in .env")
        authorization = '""'
        if backend.api_key_env:
            key = settings.get(backend.api_key_env, "")
            if not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", key):
                raise ValueError(f"backend {name}: {backend.api_key_env} needs a bearer token in .env")
            variable = f"FG_BACKEND_KEY_{i}"
            env[variable] = key
            authorization = '"Bearer ${' + variable + '}"'
        paths = {"models", *backend.apis}
        if "messages" in paths:
            paths.add("messages/count_tokens")
        for path in sorted(paths):
            locations.append(f"""
location = /backends/{name}/v1/{path} {{
    proxy_pass {url}/{path};
    proxy_http_version 1.1;
    proxy_set_header Authorization {authorization};
    proxy_set_header x-api-key "";
    proxy_ssl_server_name on;
    proxy_ssl_verify on;
    proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;
    proxy_buffering off;
    proxy_read_timeout 900s;
}}
""")
    if locations:
        env["FG_BACKEND_ROUTES"] = "".join(locations)
    return env
