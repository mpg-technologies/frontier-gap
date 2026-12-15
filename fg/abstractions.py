"""Find abstractions (ABCs, Protocols, abstract methods) that have at most one implementation."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field


@dataclass
class ClassInfo:
    name: str
    bases: set[str]
    methods: set[str] = field(default_factory=set)
    abstract_methods: bool = False

    @property
    def is_protocol(self) -> bool:
        return "Protocol" in self.bases

    @property
    def is_abstract(self) -> bool:
        return self.is_protocol or "ABC" in self.bases or self.abstract_methods


def _name(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _name(node.value)
    return getattr(node, "id", "")


def classes(code: dict[str, str]) -> list[ClassInfo]:
    found = []
    for text in code.values():
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            info = ClassInfo(node.name, {_name(b) for b in node.bases})
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    info.methods.add(item.name)
                    if any(_name(d) == "abstractmethod" for d in item.decorator_list):
                        info.abstract_methods = True
            found.append(info)
    return found


def single_use_abstractions(code: dict[str, str]) -> int:
    """Count abstract classes/protocols implemented by fewer than two concrete classes."""
    infos = classes(code)
    count = 0
    for abstract in (c for c in infos if c.is_abstract):
        required = abstract.methods - {"__init__"}
        impls = [c for c in infos if c is not abstract and not c.is_protocol and (
            abstract.name in c.bases or (abstract.is_protocol and required and required <= c.methods))]
        count += len(impls) <= 1
    return count
