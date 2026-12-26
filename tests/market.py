"""A made-up market for local tests. Its tool names are ours: the real ones are only known from a
run's own tools/list, so nothing here says anything about the graded world."""

import json
import shutil
import threading
from pathlib import Path

import jsonschema
import yaml

from operator_agent.mcp_client import McpError
from operator_agent.models import ModelError, Usage

ROOT = Path(__file__).resolve().parent.parent
LINEAGE = {"changed_by": "test"}

BINDINGS = [
    {"id": "list_prospects", "tool": "crm_people", "args": {}, "items": "people",
     "result": {"id": "pid", "name": "full_name", "contact.email": "address", "contact.linkedin": "handle", "attribute.industry": "sector", "company": "org", "role": "job"}},
    {"id": "send_message", "tool": "hub_post", "args": {"kind": "$channel", "recipient": "$to", "text": "$body"},
     "key_arg": "dedupe"},
    {"id": "send_message.email", "tool": "post_mail", "args": {"recipient": "$to", "title": "$subject", "text": "$body"},
     "key_arg": "dedupe"},
    {"id": "request_approval", "tool": "ask_boss", "args": {"headline": "$title", "detail": "$body"},
     "key_arg": "dedupe", "result": {"approval_id": "ticket"}},
    {"id": "get_approval", "tool": "boss_answer", "args": {"ticket": "$approval_id"},
     "result": {"decision": "answer", "note": "remark", "text": "instead"},
     "values": {"decision": {"yes": "approved", "no": "rejected"}}},
    {"id": "tell_owner", "tool": "note_boss", "args": {"headline": "$title", "detail": "$body"}, "key_arg": "dedupe"},
    {"id": "list_documents", "tool": "shelf", "args": {}, "items": "papers", "result": {"id": "no"}},
    {"id": "read_document", "tool": "open_paper", "args": {"no": "$document_id"}, "result": {"text": "content"}},
    {"id": "list_team", "tool": "staff", "args": {}, "items": "staff", "result": {"id": "who"}},
    {"id": "ask_person", "tool": "interview", "args": {"who": "$person", "text": "$question"},
     "result": {"answer": "says"}},
]
EVENTS = [{"id": "mail.received", "fields": {"from": "mail.sender", "subject": "mail.title", "body": "mail.text",
                                              "channel": "mail.via", "name": "mail.name"}}]


def _tool(name, *args):
    return {"name": name, "description": "", "inputSchema": {
        "type": "object", "properties": {a: {"type": "string"} for a in args}, "required": list(args)}}


class Market:
    """Writes are deduplicated by key. `faults[tool]` is a list of errors to raise, one per call:
    ("before", e) fails without doing the work, ("after", e) does it and loses the answer."""

    def __init__(self, people):
        self.people, self.sent, self.asked, self.notes = people, [], {}, []
        self.papers, self.staff, self.replies, self.questions = {}, [], {}, []
        self.answers, self.faults, self.calls, self._by_key = {}, {}, [], {}
        self._lock = threading.RLock()

    def tools(self, url, token):
        return [_tool("crm_people"), _tool("post_mail", "recipient", "title", "text", "dedupe"),
                _tool("ask_boss", "headline", "detail", "dedupe"), _tool("boss_answer", "ticket"),
                _tool("note_boss", "headline", "detail", "dedupe"), _tool("hub_post", "kind", "recipient", "text", "dedupe"),
                _tool("shelf"), _tool("open_paper", "no"), _tool("staff"), _tool("interview", "who", "text")]

    def __call__(self, url, token, tool, args):
        with self._lock:
            self.calls.append((tool, args))
            when, error = self.faults[tool].pop(0) if self.faults.get(tool) else (None, None)
            if when == "before":
                raise error
            answer = self._do(tool, args)
            if when == "after":
                raise error
            return answer

    def _do(self, tool, args):
        key = args.get("dedupe")
        if key in self._by_key:
            return self._by_key[key]
        if tool == "crm_people":
            return {"people": self.people}
        if tool == "boss_answer":
            return self.answers.get(args["ticket"], {"answer": "open"})
        if tool == "shelf":
            return {"papers": [{"no": n} for n in self.papers]}
        if tool == "open_paper":
            return {"content": self.papers[args["no"]]}
        if tool == "staff":
            return {"staff": self.staff}
        if tool == "interview":
            self.questions.append(args)
            return {"says": self.replies.get(args["who"], "Nothing to add.")}
        if tool in ("post_mail", "hub_post"):
            self.sent.append(args)
            answer = {"ok": True}
        elif tool == "ask_boss":
            ticket = f"T{len(self.asked) + 1}"
            self.asked[ticket] = args
            answer = {"ticket": ticket}
        else:
            self.notes.append(args)
            answer = {"ok": True}
        self._by_key[key] = answer
        return answer


def person(pid, name, org, job="CTO", **more):
    return {**more, "pid": pid, "full_name": name, "address": f"{pid}@{org.lower()}.example", "org": org, "job": job}


class ScriptedModels:
    """Stands in for the model. `answers[<agent>]` is an answer, or a function of the context text."""

    def __init__(self, **answers):
        self.answers, self.seen = answers, []
        self._lock = threading.Lock()

    def complete(self, routes, system, user, schema):
        fields = schema["properties"]
        who = ("reply_reader" if "opt_out" in fields else "brief_reader" if "products" in fields
               else "outreach" if "slots" in fields else "discovery" if "topic" in fields else "answer_reader" if "verdict" in fields
               else "lead" if "assignments" in fields else "binder" if "bindings" in fields else "conversation")
        with self._lock:
            self.seen.append((who, user))
            answer = self.answers.get(who, ModelError(f"no answer is scripted for {who}"))
            answer = answer.pop(0) if isinstance(answer, list) else answer
        answer = answer(user) if callable(answer) else answer
        if isinstance(answer, Exception):
            raise answer
        jsonschema.validate(answer, schema)  # a scripted answer that a model could not have given proves nothing
        return json.loads(json.dumps(answer)), Usage("test:scripted", len(user) // 4, 50, 0.01)

    def contexts(self, who):
        return [text for name, text in self.seen if name == who]


def unreviewed(root: Path) -> Path:
    """The templates as before the owner reviewed them."""
    for path in (root / "templates").glob("*.yaml"):
        t = yaml.safe_load(path.read_text())
        t.pop("approved_text")
        path.write_text(yaml.safe_dump(t))
    return root


def registry_with_bindings(folder: Path) -> Path:
    root = folder / "registry"
    shutil.copytree(ROOT / "registry", root, dirs_exist_ok=True, ignore=shutil.ignore_patterns("world"))
    for kind, entries in (("bindings", BINDINGS), ("events", EVENTS)):
        (root / "world" / kind).mkdir(parents=True, exist_ok=True)
        for e in entries:
            (root / "world" / kind / f"{e['id']}.yaml").write_text(yaml.safe_dump({**e, "version": 1, "lineage": LINEAGE}))
    return unreviewed(root)


LOST = McpError("HTTP 503", status=503, outcome_unknown=True)
BUSY = McpError("HTTP 429", status=429)
