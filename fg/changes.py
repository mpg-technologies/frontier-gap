"""The change requests, in the order they are made. Every part of the kit uses this one list.

They belong to the tests in use: their set.yaml names them. Without one, they are the five that come with the repo."""
import re

import yaml

from fg import PRIVATE

DEFAULT = {"task_version": 2, "scores": [1, 2], "changes": ["CR1", "CR2", "CR3", "CR4", "CR5"], "hard": []}


class SetError(ValueError):
    pass


def read_set(folder) -> dict:
    """``task_version``: of the task these tests belong to. ``scores``: every version whose saved runs they can score.
    ``changes``: in order. ``hard``: those with their own reference under stages/, which must also open a database written
    by the version before them."""
    path = folder / "set.yaml"
    if not path.is_file():
        return DEFAULT
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or set(data) - set(DEFAULT) or not {"task_version", "changes"} <= set(data):
        raise SetError(f"{path}: needs task_version and changes, and may have scores and hard")
    data = {"scores": [data["task_version"]], "hard": [], **data}
    changes, hard = data["changes"], data["hard"]
    if not changes or len(set(changes)) != len(changes) or not all(re.fullmatch(r"CR[1-9][0-9]*", str(c)) for c in changes):
        raise SetError(f"{path}: changes must be different names like CR1")
    if set(hard) - set(changes[1:]):
        raise SetError(f"{path}: hard must name changes, and not the first one")
    if data["task_version"] not in data["scores"]:
        raise SetError(f"{path}: scores must include task_version")
    return data


SET = read_set(PRIVATE)
CRS, HARD = SET["changes"], frozenset(SET["hard"])


def stages() -> list[list[str]]:
    """The changes made so far at each stage: none for the build, then one more each time."""
    return [CRS[:n] for n in range(len(CRS) + 1)]


def needs_previous(crs: list[str]) -> bool:
    """Whether the checks at this stage include opening a database written by the version before the last change."""
    return bool(crs) and crs[-1] in HARD
