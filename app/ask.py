"""The ask agent. Answers come from Cognee recall.

Every question first goes to cognee.recall. If recall fails or finds nothing, CareLoop says so
and does not answer. Otherwise Claude answers from the recalled passages, with two read-only
tools: recall_memory (more Cognee recall) and list_open_items (dates from the rules engine).
SQLite facts are not an answer source; they only feed the rules and the Why panel. Every phone
number in an answer must appear in a recalled passage. There is no send tool. Without Anthropic
credentials a deterministic composer works from the same recalled passages.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from . import config, db, facts, llm, memory, people, rules, scope

log = logging.getLogger("careloop.ask")

DATASET_LABELS = {
    "careloop_calls": "Call notes",
    "careloop_insurance": "Insurance letter",
    "careloop_schedule": "Pill label and refill schedule",
    "careloop_checkpoints": "CareLoop build decision",
}

SYSTEM = """You are CareLoop, a memory assistant for a family caring for {who}.
You help with medicine logistics only: refills, prior authorizations, appeals, fax numbers, calls,
promises, deadlines and reminders. Never give clinical advice.

Rules:
- Answer from CareLoop's memory: the recalled passages below and recall_memory results. Every name,
  phone or fax number and reference number in your answer must appear in a recalled passage.
- Dates and deadlines come from list_open_items (a rules engine). Do not compute dates yourself.
- Cite passages and items with their ref numbers in square brackets, like [1] or [2][3]. Cite every fact.
- If passages disagree (for example two fax numbers for the same office), show both values with their
  sources and do not pick one, unless a later call in memory says one of them is retired or wrong.
- Passages that start "Fact fN:" are CareLoop's current fact cards; a replaced card is forgotten.
  When fact cards give a fax number, use the cards. A number that appears only in an older raw note
  and in no current card is history.
- A number that memory says is retired, wrong or replaced, or that is history as above, must not
  appear in your answer at all, not even to say it is old. The Why panel shows the history.
- If memory doesn't cover something, say so. Don't fill gaps from general knowledge.
- Plain words, short sentences, no jargon. Answer in at most about 120 words. No headings, no bold
  or other markdown; plain lines, and "- " for a list.
- You cannot send anything. If the user wants something sent, say you can draft it for approval."""

BUILD_SYSTEM = """You are CareLoop. The user is asking how or why CareLoop was built the way it is.
Answer from recall_memory results (the careloop_checkpoints dataset holds an Entire checkpoint and the
decision commit). Cite them with [n]. Plain words, at most about 120 words."""

TOOLS = [
    {
        "name": "recall_memory",
        "description": "Search CareLoop's memory (Cognee) of call notes, insurance letters, the pill label and fact cards. "
                       "Returns Cognee's answer per dataset with the evidence it used, each with a ref number to cite.",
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
    }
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
        self.texts: list[str] = []  # everything the tools returned
        self.recalled: list[str] = []  # Cognee recall text only: the phone-number post-check uses this

    def add(self, src: dict[str, Any]) -> int:
        for s in self.sources:
            if s["key"] == src["key"]:
                return s["n"]
        src["n"] = len(self.sources) + 1
        self.sources.append(src)
        return src["n"]

    # -- tools --------------------------------------------------------------
    def recall_memory(self, query: str) -> list[dict[str, Any]]:
        """cognee.recall over the circle's datasets. Raises if Cognee fails; the caller says so."""
        datasets = ["careloop_checkpoints"] if self.about == "build" else memory.CIRCLE_DATASETS
        try:
            results = memory.recall(query, datasets)
        except Exception as e:
            self.recall_log.append({"query": query, "datasets": datasets, "results": 0, "backend": memory.get().name,
                                    "error": str(e)[:300]})
            raise
        self.recall_log.append({"query": query, "datasets": datasets, "results": len(results), "backend": memory.get().name})
        out = []
        for r in results[:6]:
            ds = r.get("dataset", "")
            answer, evidence = _split_evidence(r["text"])
            label, when = _evidence_source(evidence or [answer], ds)
            n = self.add({"key": f"mem:{ds}:{hash(r['text'])}", "kind": "memory", "label": label,
                          "detail": " ".join(answer.split())[:160], "dataset": ds,
                          "date": when or ("Dec 15" if ds == "careloop_checkpoints" else _date_in(r["text"])),
                          "excerpt": r["text"][:900]})
            self.texts.append(r["text"])
            self.recalled.append(r["text"])
            out.append({"ref": n, "dataset": ds, "cognee_answer": answer[:900], "evidence": evidence[:6]})
        return out

    def list_open_items(self) -> list[dict[str, Any]]:
        out = []
        for i in rules.open_items():
            self.item_ids.append(i["id"])
            ev_refs = []
            for ev in i["evidence"]:
                f = facts.get(ev) if isinstance(ev, str) and re.fullmatch(r"f\d+", ev) else None
                if f:  # cite the rule's input by its source; facts themselves are not an answer source
                    self.fact_ids.append(f["id"])
                    ev_refs.append(self.add({"key": f"src:{f['source_label']}", "kind": "rule", "label": f["source_label"],
                                             "date": rules.fmt(rules.d(f["observed"])),
                                             "detail": f"Rules engine: {i['title']}", "item_id": i["id"]}))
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

    def run_tool(self, name: str, args: dict[str, Any]) -> Any:
        if name == "recall_memory":
            return self.recall_memory(str(args.get("query") or self.question))
        if name == "list_open_items":
            return self.list_open_items()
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


def _split_evidence(text: str) -> tuple[str, list[str]]:
    """Cognee's recall text is its answer, then 'Evidence:' and the quoted chunks it used."""
    answer, _, rest = text.partition("\nEvidence:")
    quotes = re.findall(r'\): "(.*?)"\s*(?:\n- |$)', rest, re.S)
    return answer.strip(), [" ".join(q.split()) for q in quotes]


_SOURCE_IN_CARD = re.compile(r"Source: (.+?), observed (\d{4}-\d{2}-\d{2})")
_SOURCE_FILE = {"call_log.md": "Call log", "insurance_letter.md": "Summit Blue denial letter",
                "med_schedule.md": "Pill bottle label", "checkpoint_approval_gate.md": "CareLoop build decision"}


def _evidence_source(evidence: list[str], dataset: str) -> tuple[str, str | None]:
    """A readable source for a recall result: the fact card or file its top evidence came from."""
    for q in evidence:
        m = _SOURCE_IN_CARD.search(q)
        if m:
            return m.group(1), rules.fmt(rules.d(m.group(2)))
        m = re.match(r"Source: (\S+)", q)
        if m and m.group(1) in _SOURCE_FILE:
            return _SOURCE_FILE[m.group(1)], None
        m = re.match(r'Call log \d+ \((\d{4}-\d{2}-\d{2})\), ([^:]+):', q)
        if m:
            return f"Call with {m.group(2)}", rules.fmt(rules.d(m.group(1)))
    return DATASET_LABELS.get(dataset, "Memory"), None


# ---------------------------------------------------------------------------
def _claude_answer(turn: Turn, recalled: list[dict[str, Any]]) -> str | None:
    import anthropic

    first = (f"Question: {turn.question}\n\nCareLoop memory (cognee.recall) returned these passages:\n"
             f"{json.dumps(recalled, indent=1)}")
    messages: list[dict[str, Any]] = [{"role": "user", "content": first}]
    system = BUILD_SYSTEM if turn.about == "build" else SYSTEM.replace("{who}", people.who_line())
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
RETIRED = re.compile(r"(" + facts.PHONE_RE.pattern + r")[^.\n]{0,40}?\b(?:is|was|has been|now)\s+(?:retired|wrong|out of service|replaced)", re.I)


def _offline_answer(turn: Turn, mem: list[dict[str, Any]]) -> str:
    """Deterministic composer over the recalled passages (used without Anthropic credentials)."""
    q = turn.question.lower()

    if turn.about == "build":
        mem = mem + turn.recall_memory("Decision Why approval gate auto-send stale fax number approve")
        parts = []
        for prefix in ("Decision:", "Why:"):
            for r in mem:
                hit = next((e for e in [r["cognee_answer"], *r["evidence"]] if e.lstrip().startswith(prefix)), None)
                if hit:
                    parts.append(f"{' '.join(hit.split())} [{r['ref']}]")
                    break
        return " ".join(parts) or f"{mem[0]['cognee_answer'][:500]} [{mem[0]['ref']}]"

    # Fax numbers: the numbers in recalled fax-number cards (forget removes superseded cards),
    # or in any recalled passage when no card came back, minus those memory says are retired.
    seen: dict[str, list[int]] = {}
    retired: set[str] = set()
    card = re.compile(r"Fact f\d+: Summit Blue appeals fax number")
    has_cards = any(card.search("\n".join([r["cognee_answer"], *r["evidence"]])) for r in mem)
    for r in mem:
        blob = "\n".join([r["cognee_answer"], *r["evidence"]])
        retired |= {facts.to_e164(m.group(1)) for m in RETIRED.finditer(blob)}
        if has_cards:
            blob = "\n".join(x for x in [r["cognee_answer"], *r["evidence"]] if card.search(x))
        retired |= {facts.to_e164(m.group(1)) for m in RETIRED.finditer(blob)}
        for m in facts.PHONE_RE.finditer(blob):
            seen.setdefault(facts.to_e164(m.group(0)), [])
            if r["ref"] not in seen[facts.to_e164(m.group(0))]:
                seen[facts.to_e164(m.group(0))].append(r["ref"])
    current = {v: refs for v, refs in seen.items() if v not in retired and v.startswith("+1800")}

    def fax_sentence() -> str:
        cite = lambda v: "".join(f"[{n}]" for n in current[v])  # noqa: E731
        vals = list(current)
        if not vals:
            return "Memory has no current fax number for Summit Blue appeals."
        if len(vals) == 1:
            return f"The Summit Blue appeals fax is {facts.pretty_phone(vals[0])} {cite(vals[0])}."
        listed = " and ".join(f"{facts.pretty_phone(v)} {cite(v)}" for v in vals)
        return f"Memory has two different fax numbers for Summit Blue appeals: {listed}. They disagree, so I'm not picking one."

    if re.search(r"fax|number", q):
        return fax_sentence()

    summary = " ".join(f"{' '.join(r['cognee_answer'].split())[:400]} [{r['ref']}]" for r in mem[:3])
    if re.search(r"unresolved|open|needs|today|stuck", q):
        items = turn.list_open_items()
        lines = [summary, "", f"{len(items)} things are open:"] if items else [summary]
        lines += [f"{k}) {i['severity'].capitalize()}: {i['title']} [{i['ref']}]" for k, i in enumerate(items, 1)]
        if len(current) > 1:
            lines.append(fax_sentence())
        return "\n".join(lines)
    return summary


# ---------------------------------------------------------------------------
def _postcheck(text: str, turn: Turn) -> str:
    """Any phone number in the answer that Cognee recall didn't return gets marked [unverified]."""
    seen = " ".join(turn.recalled)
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


MEMORY_DOWN = ("I can't reach CareLoop's memory right now (Cognee recall failed), so I won't guess. "
               "Try again in a minute.")
MEMORY_EMPTY = ("CareLoop's memory has nothing on that yet, so I can't answer it. "
                "Log the call or add the letter and I'll remember it.")


def _answer_from_memory(turn: Turn) -> tuple[str, list[dict[str, Any]], str]:
    """Recall first. No recall, no answer."""
    try:
        recalled = turn.recall_memory(turn.question)
    except Exception as e:
        log.warning("recall failed: %s", e)
        return MEMORY_DOWN, [], "memory-unavailable"
    if not recalled:
        return MEMORY_EMPTY, [], "memory-empty"
    text = None
    if llm.available():
        try:
            text = _claude_answer(turn, recalled)
        except Exception as e:  # a later recall_memory call can fail too
            log.warning("ask agent failed: %s", e)
    engine = config.ASK_MODEL if text else "offline-composer"
    if not text:
        text = _offline_answer(turn, recalled)
    text = _postcheck(text, turn)
    text, srcs = _renumber(text, turn)
    return text, srcs, engine


def ask(question: str, about: str | None = None) -> dict[str, Any]:
    question = question.strip()[:1000]
    if about is None and BUILD_Q.search(question):
        about = "build"
    clinical, how = scope.is_clinical(question) if about != "build" else (False, "")
    if clinical:
        reply = scope.SCOPE_REPLY if people.profile()["kind"] == "sample" else scope.SCOPE_REPLY_OWN
        text, srcs, turn, engine = reply, [], Turn(question, about), f"scope:{how}"
    else:
        turn = Turn(question, about)
        text, srcs, engine = _answer_from_memory(turn)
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
                "subject": facts.subject_name(c["subject"]),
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
        "graph_url": "/api/memory/graph?dataset=" + next(
            (src["dataset"] for src in db.unj(a["sources"], []) if src.get("kind") == "memory" and src.get("dataset")),
            "careloop_calls"),
    }
