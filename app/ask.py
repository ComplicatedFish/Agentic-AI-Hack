"""The ask agent: Claude with three read-only tools (recall_memory, list_open_items, get_facts).

There is no send tool. Every number in an answer must come from a tool result. When two facts
disagree, the answer shows both and never picks one. Without Anthropic credentials the same tools
feed a deterministic composer, so the app still answers from memory.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from . import config, db, facts, llm, memory, rules, scope

log = logging.getLogger("careloop.ask")

DATASET_LABELS = {
    "careloop_calls": "Call notes",
    "careloop_insurance": "Insurance letter",
    "careloop_schedule": "Pill label and refill schedule",
    "careloop_checkpoints": "CareLoop build decision",
}

SYSTEM = """You are CareLoop, a memory assistant for a family caring for Ruth Alvarez (78, "Mom").
You help with medicine logistics only: refills, prior authorizations, appeals, fax numbers, calls,
promises, deadlines and reminders. Never give clinical advice.

Rules:
- Use the tools. Every number, date, name and fax number in your answer must appear in a tool result.
- Cite tool results with their ref numbers in square brackets, like [1] or [2][3]. Cite every fact.
- If two facts disagree, say so, show both values with their sources, and never pick one.
- Retired or superseded facts are history: leave them out of the answer (the Why panel shows them).
- Dates and deadlines come from list_open_items (a rules engine). Do not compute dates yourself.
- Plain words, short sentences, no jargon. Answer in at most about 120 words. No headings.
- You cannot send anything. If the user wants something sent, say you can draft it for approval."""

BUILD_SYSTEM = """You are CareLoop. The user is asking how or why CareLoop was built the way it is.
Answer from recall_memory results (the careloop_checkpoints dataset holds an Entire checkpoint and the
decision commit). Cite them with [n]. Plain words, at most about 120 words."""

TOOLS = [
    {
        "name": "recall_memory",
        "description": "Search CareLoop's memory (Cognee) of call notes, insurance letters, the pill label and fact cards. "
                       "Returns passages with ref numbers to cite.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "What to look for, in plain words."}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_open_items",
        "description": "Open items computed by CareLoop's rules engine (deadlines, runout dates, conflicts, overdue promises), "
                       "with their rule inputs. Returns items with ref numbers to cite.",
        "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_facts",
        "description": "Structured facts (fax numbers and where the prior auth was sent), each with its source and date. "
                       "Set include_history to also get retired facts.",
        "input_schema": {
            "type": "object",
            "properties": {
                "predicate": {"type": "string", "enum": ["fax_number", "pa_submitted_to_fax", "any"]},
                "include_history": {"type": "boolean"},
            },
            "required": ["predicate", "include_history"],
            "additionalProperties": False,
        },
    },
]


class Turn:
    """Collects the sources a single answer used, numbered as tool results return them."""

    def __init__(self, question: str, about: str | None):
        self.question = question
        self.about = about
        self.sources: list[dict[str, Any]] = []
        self.recall_log: list[dict[str, Any]] = []
        self.item_ids: list[int] = []
        self.fact_ids: list[str] = []
        self.texts: list[str] = []  # everything the tools returned, for the numeric post-check

    def add(self, src: dict[str, Any]) -> int:
        for s in self.sources:
            if s["key"] == src["key"]:
                return s["n"]
        src["n"] = len(self.sources) + 1
        self.sources.append(src)
        return src["n"]

    # -- tools --------------------------------------------------------------
    def recall_memory(self, query: str) -> list[dict[str, Any]]:
        datasets = ["careloop_checkpoints"] if self.about == "build" else memory.CIRCLE_DATASETS
        results = memory.recall(query, datasets)
        self.recall_log.append({"query": query, "datasets": datasets, "results": len(results), "backend": memory.get().name})
        out = []
        for r in results[:6]:
            ds = r.get("dataset", "")
            label = DATASET_LABELS.get(ds, "Memory")
            first = r["text"].strip().splitlines()[0][:80] if r["text"].strip() else ""
            n = self.add({"key": f"mem:{hash(r['text'])}", "kind": "memory", "label": label, "detail": first,
                          "dataset": ds, "date": "Dec 15" if ds == "careloop_checkpoints" else _date_in(r["text"]),
                          "excerpt": r["text"][:600]})
            self.texts.append(r["text"])
            out.append({"ref": n, "dataset": ds, "text": r["text"][:900]})
        return out

    def list_open_items(self) -> list[dict[str, Any]]:
        out = []
        for i in rules.open_items():
            self.item_ids.append(i["id"])
            ev_refs = []
            for ev in i["evidence"]:
                f = facts.get(ev) if isinstance(ev, str) and re.fullmatch(r"f\d+", ev) else None
                if f:
                    ev_refs.append(self._fact_ref(f))
                elif isinstance(ev, str):
                    label, when = source_label(ev)
                    ev_refs.append(self.add({"key": f"src:{label}", "kind": "rule", "label": label, "date": when,
                                             "detail": f"Rules engine: {i['title']}", "item_id": i["id"]}))
            n = ev_refs[0] if ev_refs else self.add({"key": f"item:{i['id']}", "kind": "rule", "label": "CareLoop rules engine",
                                                     "detail": i["title"], "date": rules.fmt(config.TODAY), "item_id": i["id"]})
            entry = {"ref": n, "kind": i["kind"], "severity": i["severity"], "title": i["title"], "due": i["due"],
                     "rule_inputs": i["rule_inputs"], "evidence_refs": ev_refs}
            self.texts.append(json.dumps(entry))
            out.append(entry)
        return out

    def _fact_ref(self, f: dict[str, Any]) -> int:
        self.fact_ids.append(f["id"])
        return self.add({"key": f"fact:{f['id']}", "kind": "fact", "label": f["source_label"], "detail": facts.describe(f),
                         "date": rules.fmt(rules.d(f["observed"])), "fact_id": f["id"], "status": f["status"],
                         "dataset": f["dataset"]})

    def get_facts(self, predicate: str = "any", include_history: bool = False) -> list[dict[str, Any]]:
        rows = facts.all_facts() if include_history else facts.current()
        if predicate and predicate != "any":
            rows = [f for f in rows if f["predicate"] == predicate]
        out = []
        for f in rows:
            n = self._fact_ref(f)
            entry = {"ref": n, "statement": facts.describe(f), "value": facts.pretty_phone(f["value"]),
                     "source": f["source_label"], "observed": f["observed"], "status": f["status"],
                     "origin": f["origin"]}
            self.texts.append(json.dumps(entry))
            out.append(entry)
        conflicts = [c for c in facts.conflicts() if not predicate or predicate == "any" or c["predicate"] == predicate]
        if conflicts:
            out.append({"note": "CONFLICT: these facts disagree. Show both values and do not pick one.",
                        "conflicts": [{"subject": c["subject"], "predicate": c["predicate"],
                                       "values": [facts.pretty_phone(f["value"]) for f in c["facts"]]} for c in conflicts]})
        return out

    def run_tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "recall_memory":
            return self.recall_memory(str(args.get("query") or self.question))
        if name == "list_open_items":
            return self.list_open_items()
        if name == "get_facts":
            return self.get_facts(str(args.get("predicate") or "any"), bool(args.get("include_history")))
        raise ValueError(f"unknown tool {name}")


SOURCE_LABELS = {
    "med_schedule.md": ("Pill bottle label", "Thu Nov 19"),
    "insurance_letter.md p1": ("Summit Blue denial letter, page 1", "Thu Dec 3"),
    "insurance_letter.md p2": ("Summit Blue denial letter, page 2", "Thu Dec 3"),
    "call_log.md#1": ("Call with Dana, Express Scripts (ref A-4471)", "Sat Nov 28"),
    "call_log.md#2": ("Call with Priya, Dr. Lee's office", "Tue Dec 1"),
}


def source_label(ev: str) -> tuple[str, str | None]:
    if ev in SOURCE_LABELS:
        return SOURCE_LABELS[ev]
    if ev.startswith("action "):
        return ("Your approval in CareLoop", None)
    if ev.startswith("call "):
        call = db.one("SELECT contact, created_at FROM calls WHERE id=?", [ev.split()[1]])
        return (f"Call with {call['contact']}" if call else "Logged call", None)
    return (ev, None)


def _date_in(text: str) -> str | None:
    m = re.search(r"\b(Nov|Dec) \d{1,2}\b", text)
    return m.group(0) if m else None


# ---------------------------------------------------------------------------
def _claude_answer(turn: Turn) -> str | None:
    import anthropic

    messages: list[dict[str, Any]] = [{"role": "user", "content": turn.question}]
    system = BUILD_SYSTEM if turn.about == "build" else SYSTEM
    tools = TOOLS[:1] if turn.about == "build" else TOOLS
    c = llm.client()
    for _ in range(6):
        try:
            resp = c.messages.create(
                model=config.ASK_MODEL,
                max_tokens=4000,
                system=system,
                tools=tools,
                messages=messages,
                output_config={"effort": "low"},
            )
        except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
            log.warning("ask agent failed, using the offline composer: %s", e)
            return None
        if resp.stop_reason == "refusal":
            return None
        if resp.stop_reason == "tool_use":
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for b in resp.content:
                if b.type != "tool_use":
                    continue
                try:
                    out = turn.run_tool(b.name, dict(b.input or {}))
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(out, default=str)})
                except Exception as e:  # report tool errors to the model instead of dropping them
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": str(e), "is_error": True})
            messages.append({"role": "user", "content": results})
            continue
        if resp.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": resp.content})
            continue
        return "".join(b.text for b in resp.content if b.type == "text").strip()
    return None


# ---------------------------------------------------------------------------
def _offline_answer(turn: Turn) -> str:
    """Deterministic composer over the same tools. Used without Anthropic credentials."""
    q = turn.question.lower()
    mem = turn.recall_memory(turn.question)

    if turn.about == "build":
        mem += turn.recall_memory("Decision Why approval gate auto-send stale fax number approve")
        if not mem:
            return "I don't have the build decision in memory yet."
        def para(prefix: str) -> dict | None:
            return next((r for r in mem if r["text"].lstrip().startswith(prefix)), None)
        parts = [p for p in (para("Decision:"), para("Why:")) if p]
        if not parts:
            return f"{mem[0]['text'][:500]} [{mem[0]['ref']}]"
        return " ".join(f"{' '.join(p['text'].split())} [{p['ref']}]" for p in parts)

    fact_rows = turn.get_facts("any", include_history=True)
    fs = [f for f in fact_rows if "ref" in f]
    current_fax = [f for f in fs if f["status"] == "current" and "fax number" in f["statement"] and "faxed to" not in f["statement"]]
    conflict = any("conflicts" in f for f in fact_rows)

    def fax_sentence() -> str:
        if conflict:
            a = next((f for f in current_fax if f["origin"] == "call_note"), None)
            b = next((f for f in current_fax if f["origin"] != "call_note"), None)
            sent = next((f for f in fs if "faxed to" in f["statement"] and f["status"] == "current"), None)
            s = ""
            if a and b:
                s = (f"Two fax numbers disagree for Summit Blue appeals: {a['value']} ({a['source']}, {rules.fmt(rules.d(a['observed']))}) [{a['ref']}] "
                     f"and {b['value']} ({b['source']}, {rules.fmt(rules.d(b['observed']))}) [{b['ref']}]. I'm not picking one.")
            if sent:
                s += f" The prior auth was faxed to {sent['value']} [{sent['ref']}]."
            return s
        vals = sorted({f["value"] for f in current_fax})
        refs = "".join(f"[{f['ref']}]" for f in current_fax)
        return f"The Summit Blue appeals fax is {', '.join(vals)} {refs}."  # retired numbers live in the Why panel

    if re.search(r"fax|number", q):
        return fax_sentence()

    items = turn.list_open_items()
    if re.search(r"promise|dana", q):
        p = [i for i in items if i["kind"] == "promise_overdue"]
        return " ".join(f"{i['title']} [{i['ref']}]" for i in p) or "No open promises are overdue."

    if re.search(r"stuck|why|refill|prior auth|run out|runs out", q):
        keep = [i for i in items if i["kind"] in ("refill_blocked_by_pa", "deadline_collision", "appeal_deadline")]
        s = " ".join(f"{i['title']} [{i['ref']}]." for i in keep)
        return (s + " " + fax_sentence()).strip()

    # default: what's unresolved
    if not items:
        return "Nothing is open right now."
    lines = [f"{len(items)} things are open:"]
    for k, i in enumerate(items, 1):
        lines.append(f"{k}) {i['severity'].capitalize()}: {i['title']} [{i['ref']}]")
    if conflict:
        lines.append(fax_sentence())
    return "\n".join(lines)


# ---------------------------------------------------------------------------
def _postcheck(text: str, turn: Turn) -> str:
    """Any phone number in the answer that no tool returned gets marked [unverified]."""
    seen = " ".join(turn.texts)
    seen_digits = re.sub(r"\D", "", seen)

    def mark(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        return m.group(0) if digits[-10:] in seen_digits else m.group(0) + " [unverified]"

    return facts.PHONE_RE.sub(mark, text)


def _renumber(text: str, turn: Turn) -> tuple[str, list[dict[str, Any]]]:
    """Keep only cited sources and number them 1..k in order of first citation."""
    order: list[int] = []
    for m in re.finditer(r"\[(\d+)\]", text):
        n = int(m.group(1))
        if n not in order and any(s["n"] == n for s in turn.sources):
            order.append(n)
    if not order:  # nothing cited: show what was used
        order = [s["n"] for s in turn.sources[:5]]
    # sources with the same label and date share one number
    remap: dict[int, int] = {}
    seen: dict[tuple, int] = {}
    for old in order:
        s = next(x for x in turn.sources if x["n"] == old)
        key = (s["label"], s.get("date"))
        if key not in seen:
            seen[key] = len(seen) + 1
        remap[old] = seen[key]
    text = re.sub(r"\[(\d+)\]", lambda m: f"[{remap[int(m.group(1))]}]" if int(m.group(1)) in remap else "", text)
    text = re.sub(r"(\[\d+\])(\1)+", r"\1", text)  # [2][2] -> [2]
    srcs: list[dict[str, Any]] = []
    for old in order:
        if any(x["n"] == remap[old] for x in srcs):
            continue
        s = dict(next(x for x in turn.sources if x["n"] == old))
        s["n"] = remap[old]
        s.pop("key", None)
        srcs.append(s)
    return text, srcs


BUILD_Q = re.compile(r"\b(why (do|does) (you|careloop)|how (were|was) (you|careloop) built|approval gate|require approval|need approval)\b", re.I)


def ask(question: str, about: str | None = None) -> dict[str, Any]:
    question = question.strip()[:1000]
    if about is None and BUILD_Q.search(question):
        about = "build"
    clinical, how = scope.is_clinical(question) if about != "build" else (False, "")
    if clinical:
        text, srcs, turn, engine = scope.SCOPE_REPLY, [], Turn(question, about), f"scope:{how}"
    else:
        turn = Turn(question, about)
        text = _claude_answer(turn) if llm.available() else None
        engine = config.ASK_MODEL if text else "offline-composer"
        if not text:
            text = _offline_answer(turn)
        text = _postcheck(text, turn)
        text, srcs = _renumber(text, turn)
    with db.tx() as c:
        cur = c.execute(
            "INSERT INTO answers (circle_id, question, about, text, sources, items, facts, recall_log, engine, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            [config.CIRCLE_ID, question, about, text, db.j(srcs), db.j(sorted(set(turn.item_ids))),
             db.j(sorted(set(turn.fact_ids))), db.j(turn.recall_log), engine, db.now()],
        )
        answer_id = cur.lastrowid
    log.info("answer %s engine=%s recall=%s", answer_id, engine, turn.recall_log)
    return {"id": answer_id, "question": question, "text": text, "sources": srcs, "engine": engine,
            "scope": clinical, "recall": turn.recall_log}


def why(answer_id: int) -> dict[str, Any]:
    a = db.one("SELECT * FROM answers WHERE id=?", [answer_id])
    if not a:
        raise KeyError(answer_id)
    fact_ids = set(db.unj(a["facts"], []))
    item_ids = set(db.unj(a["items"], []))
    cited_facts = [facts.get(f) for f in fact_ids]
    subjects = {f["subject"] for f in cited_facts if f}
    conflicts = []
    for c in facts.conflicts():
        if not subjects or c["subject"] in subjects:
            conflicts.append({
                "subject": facts.SUBJECT_NAMES.get(c["subject"], c["subject"]),
                "predicate": facts.PREDICATE_NAMES.get(c["predicate"], c["predicate"]),
                "values": [{"value": facts.pretty_phone(f["value"]), "source": f["source_label"],
                            "date": rules.fmt(rules.d(f["observed"])), "fact_id": f["id"]} for f in c["facts"]],
            })
    history = [{"statement": facts.describe(f), "source": f["source_label"], "date": rules.fmt(rules.d(f["observed"])),
                "replaced_by": f["superseded_by"]}
               for f in facts.all_facts() if f["status"] != "current" and (not subjects or f["subject"] in subjects)]
    items = [i for i in rules.open_items() if i["id"] in item_ids]
    return {
        "answer_id": answer_id,
        "question": a["question"],
        "sources": db.unj(a["sources"], []),
        "conflicts": conflicts,
        "history": history,
        "rule_inputs": [{"title": i["title"], "kind": i["kind"], "inputs": i["rule_inputs"]} for i in items],
        "recall": db.unj(a["recall_log"], []),
        "engine": a["engine"],
        "graph_url": "/api/memory/graph",
    }
