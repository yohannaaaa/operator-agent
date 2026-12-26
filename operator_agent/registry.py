"""The registries.

`load` reads the entries in registry/ and checks each against its schema and references.
`RunRegistry` is what one run sees: it starts from those files, and the market's brief, the owner's
changes and the rules people tell us are added as new versions with their source. Nothing is edited
in place, and a floor rule cannot be replaced (rules.FLOOR)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import jsonschema
import yaml

from . import config, lessons
from .db import Database
from .log import now_iso
from .rules import FLOOR

# kind -> where its entries live, relative to registry/
KINDS = {"owner": "owner.yaml", "product": "products/*.yaml", "rule": "rules/*.yaml",
         "agent": "agents/*.yaml", "discovery": "discovery/*.yaml", "template": "templates/*.yaml",
         "binding": "world/bindings/*.yaml", "event": "world/events/*.yaml", "lesson": "lessons/*.yaml"}
# A change to one of these makes an approval stale.
APPROVED_AGAINST = ("owner", "product", "rule")


class RegistryError(Exception):
    pass


class FloorRuleError(RegistryError):
    """Someone tried to replace a floor rule."""


@dataclass
class Registry:
    owner: dict[str, dict] = field(default_factory=dict)
    product: dict[str, dict] = field(default_factory=dict)
    rule: dict[str, dict] = field(default_factory=dict)
    agent: dict[str, dict] = field(default_factory=dict)
    discovery: dict[str, dict] = field(default_factory=dict)
    template: dict[str, dict] = field(default_factory=dict)
    binding: dict[str, dict] = field(default_factory=dict)
    event: dict[str, dict] = field(default_factory=dict)
    lesson: dict[str, dict] = field(default_factory=dict)


def schema(kind: str, root: Path | None = None) -> dict:
    root = root or config.ROOT / "registry"
    return yaml.safe_load((root / "schemas" / f"{kind}.schema.yaml").read_text())


def check(kind: str, entry, root: Path | None = None) -> list[str]:
    validator = jsonschema.Draft202012Validator(schema(kind, root))
    return [f"{e.json_path}: {e.message}" for e in validator.iter_errors(entry)]


def references(reg: Registry) -> list[str]:
    """Entries that point at something that is not there, and lessons that say what no lesson may say."""
    errors = [f"lesson {x['id']}: {p}" for x in reg.lesson.values() for p in lessons.problems(x["text"])]
    for kind in ("product", "rule"):
        for entry in getattr(reg, kind).values():
            if entry["owner"] not in reg.owner:
                errors.append(f"{kind} {entry['id']}: unknown owner {entry['owner']}")
    for r in reg.rule.values():
        if r["scope"]["type"] == "product" and r["scope"]["id"] not in reg.product:
            errors.append(f"rule {r['id']}: unknown product {r['scope']['id']}")
    return errors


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
    errors += references(reg)
    if errors:
        raise RegistryError("\n".join(errors))
    return reg


class RunRegistry:
    def __init__(self, db: Database, run_id: str, root: Path | None = None):
        self.db, self.run_id, self.root = db, run_id, root

    def open(self) -> None:
        """Copy the files in as this run's first versions. A repeat changes nothing."""
        reg = load(self.root)
        with self.db.tx() as con:
            if con.execute("SELECT 1 FROM registry_versions WHERE run_id=?", (self.run_id,)).fetchone():
                return
            for kind in KINDS:
                for entry in getattr(reg, kind).values():
                    self._insert(con, kind, entry, "repo")

    def adopt_bindings(self) -> int:
        """Take in bindings that were written or changed after this run opened. Only these: they say
        how to reach the world's tools, never what may be done."""
        reg, new = load(self.root), 0
        with self.db.tx() as con:
            now = self._read(con)
            for kind in ("binding", "event"):
                for entry in getattr(reg, kind).values():
                    if entry["version"] > getattr(now, kind).get(entry["id"], {"version": 0})["version"]:
                        self._insert(con, kind, entry, "repo")
                        new += 1
        return new

    def add(self, kind: str, entry: dict, source: str) -> dict:
        """Add a new version of an entry, or a new entry. Returns it with its version and lineage."""
        if kind == "rule" and entry["id"] in FLOOR:
            raise FloorRuleError(f"{entry['id']} is a floor rule and cannot be changed ({source})")
        with self.db.tx() as con:
            newest = con.execute("SELECT MAX(version) FROM registry_versions WHERE run_id=? AND kind=? AND entry_id=?",
                                 (self.run_id, kind, entry["id"])).fetchone()[0]
            lineage = {"changed_by": source, "changed_at": now_iso()[:10], "reason": f"from {source}",
                       "source": source, "run_id": self.run_id}
            entry = {**entry, "version": (newest or 0) + 1, "lineage": lineage}
            reg = self._read(con)
            getattr(reg, kind)[entry["id"]] = entry
            errors = check(kind, entry, self.root) + references(reg)
            if errors:
                raise RegistryError("; ".join(errors))
            self._insert(con, kind, entry, source)
        return entry

    def approve_template(self, template_id: str, text: str, approval_id: str) -> None:
        """The owner said yes to a message built on this template: later messages on this text need no
        new yes for the template. `text` is the fingerprint of what the owner saw. Every other check still runs on each of them."""
        self.add("template", {**self.current().template[template_id], "approved_text": text}, f"approval:{approval_id}")

    def current(self) -> Registry:
        with self.db.tx() as con:
            return self._read(con)

    def fingerprint(self, con=None) -> str:
        """Changes whenever anything an owner approves against changes. `con`: read inside that transaction."""
        reg = self._read(con) if con else self.current()
        versions = [[k, i, e["version"]] for k in APPROVED_AGAINST for i, e in sorted(getattr(reg, k).items())]
        return hashlib.sha256(json.dumps(versions).encode()).hexdigest()[:16]

    def _insert(self, con, kind: str, entry: dict, source: str) -> None:
        con.execute("INSERT INTO registry_versions VALUES (?,?,?,?,?,?,?)",
                    (self.run_id, kind, entry["id"], entry["version"], json.dumps(entry), source, now_iso()))

    def _read(self, con) -> Registry:
        reg = Registry()
        for row in con.execute("SELECT kind, entry_id, body_json FROM registry_versions WHERE run_id=?"
                               " ORDER BY version", (self.run_id,)):
            getattr(reg, row["kind"])[row["entry_id"]] = json.loads(row["body_json"])
        return reg
