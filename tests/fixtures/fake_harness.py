"""Stands in for a harness inside a container: replays a JSONL script of steps.

Usage: python fake_harness.py <script.jsonl> <work dir>
Steps: {"line": obj} prints obj as one JSON line; {"raw": text} prints text as is; {"stderr": text} writes a line
to stderr; {"write": rel, "text": ...} writes a file under the work dir; {"sleep": s}; {"exit": code}.
"""
import json
import sys
import time
from pathlib import Path


def main(script: str, work: str) -> int:
    for raw in Path(script).read_text().splitlines():
        step = json.loads(raw)
        if "line" in step:
            print(json.dumps(step["line"]), flush=True)
        elif "raw" in step:
            print(step["raw"], flush=True)
        elif "stderr" in step:
            print(step["stderr"], file=sys.stderr, flush=True)
        elif "write" in step:
            path = Path(work) / step["write"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(step["text"])
        elif "sleep" in step:
            time.sleep(step["sleep"])
        elif "exit" in step:
            return step["exit"]
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
