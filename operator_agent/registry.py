"""Loads the registries and checks every entry against its schema.

An entry that fails its schema, or points at an owner or product that does not exist, stops the
load: no agent ever reads it. Agent and discovery entries arrive in step 2; their schemas are here."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import jsonschema
import yaml

from . import config

# kind -> where its entries live, relative to registry/
KINDS = {"owner": "owner.yaml", "product": "products/*.yaml", "rule": "rules/*.yaml",
         "agent": "agents/*.yaml", "discovery": "discovery/*.yaml"}


class RegistryError(Exception):
    pass


@dataclass
class Registry:
    owner: dict[str, dict] = field(default_factory=dict)
    product: dict[str, dict] = field(default_factory=dict)
    rule: dict[str, dict] = field(default_factory=dict)
    agent: dict[str, dict] = field(default_factory=dict)
    discovery: dict[str, dict] = field(default_factory=dict)


def schema(kind: str, root: Path | None = None) -> dict:
    root = root or config.ROOT / "registry"
    return yaml.safe_load((root / "schemas" / f"{kind}.schema.yaml").read_text())


def check(kind: str, entry, root: Path | None = None) -> list[str]:
    validator = jsonschema.Draft202012Validator(schema(kind, root))
    return [f"{e.json_path}: {e.message}" for e in validator.iter_errors(entry)]


def load(root: Path | None = None) -> Registry:
    root = root or config.ROOT / "registry"
    reg, errors = Registry(), []
    for kind, pattern in KINDS.items():
        entries = getattr(reg, kind)
        for path in sorted(root.glob(pattern)):
            entry, where = yaml.safe_load(path.read_text()), path.relative_to(root)
            problems = check(kind, entry, root)
            if not problems and entry["id"] in entries:
                problems = [f"duplicate id {entry['id']}"]
            if problems:
                errors += [f"{where}: {p}" for p in problems]
            else:
                entries[entry["id"]] = entry
    for kind in ("product", "rule"):
        for entry in getattr(reg, kind).values():
            if entry["owner"] not in reg.owner:
                errors.append(f"{kind} {entry['id']}: unknown owner {entry['owner']}")
    for r in reg.rule.values():
        if r["scope"]["type"] == "product" and r["scope"]["id"] not in reg.product:
            errors.append(f"rule {r['id']}: unknown product {r['scope']['id']}")
    if errors:
        raise RegistryError("\n".join(errors))
    return reg
