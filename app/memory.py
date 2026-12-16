"""Memory: Cognee. remember / recall / forget / improve / visualize_graph.

Two backends share one interface:
- CogneeMemory: the real thing (Cognee 1.6 SDK in-process, data on disk in the repo).
- LocalMemory: an offline stand-in used only when no LLM key is configured for Cognee's
  cognify step. It keeps the same datasets, data ids and cards on disk so the app and its
  tests run anywhere. /healthz reports which one is live.
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
import threading
import uuid
from typing import Any

from . import config, db

DATASETS = ["careloop_calls", "careloop_insurance", "careloop_schedule", "careloop_checkpoints"]
CIRCLE_DATASETS = ["careloop_calls", "careloop_insurance", "careloop_schedule"]


def _log(op: str, dataset: str | None, detail: Any) -> None:
    with db.tx() as c:
        c.execute("INSERT INTO memory_log (op, dataset, detail, created_at) VALUES (?,?,?,?)",
                  [op, dataset, json.dumps(detail, default=str)[:4000], db.now()])


# ---------------------------------------------------------------------------
# Cognee runs on its own event loop thread, so sync FastAPI handlers can call it.
_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


def _run(coro):
    global _loop
    with _loop_lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, daemon=True, name="cognee-loop").start()
    return asyncio.run_coroutine_threadsafe(coro, _loop).result()


class CogneeMemory:
    name = "cognee"

    def __init__(self) -> None:
        import os
        import pathlib

        for var in ("DATA_ROOT_DIRECTORY", "SYSTEM_ROOT_DIRECTORY"):
            if os.environ.get(var):
                pathlib.Path(os.environ[var]).mkdir(parents=True, exist_ok=True)
        import cognee  # noqa: F401  (imported lazily: heavy, and reads env at import)
        from cognee.modules.engine.operations.setup import setup

        self.cognee = cognee
        _run(setup())  # creates the relational tables on a fresh folder; a no-op otherwise

    async def _dataset_id(self, dataset: str):
        for ds in await self.cognee.datasets.list_datasets():
            if getattr(ds, "name", None) == dataset:
                return ds.id
        return None

    async def _find_data_id(self, dataset: str, text: str) -> str | None:
        ds_id = await self._dataset_id(dataset)
        if not ds_id:
            return None
        digest = hashlib.md5(text.encode()).hexdigest()
        items = await self.cognee.datasets.list_data(ds_id)
        for item in items:
            if getattr(item, "content_hash", None) == digest:
                return str(item.id)
        # fall back to the newest item (remember returns after the item is stored)
        if items:
            newest = max(items, key=lambda i: str(getattr(i, "created_at", "")))
            return str(newest.id)
        return None

    def remember(self, text: str, dataset: str) -> str | None:
        async def go():
            await self.cognee.remember(text, dataset_name=dataset, self_improvement=False)
            return await self._find_data_id(dataset, text)

        data_id = _run(go())
        _log("remember", dataset, {"data_id": data_id, "text": text[:200]})
        return data_id

    def recall(self, question: str, datasets: list[str]) -> list[dict[str, Any]]:
        async def go():
            # Cognee raises DatasetNotFoundError for a name that was never created (a fresh start with,
            # say, no insurance data yet), so recall only over datasets that exist.
            have = {ds.name for ds in await self.cognee.datasets.list_datasets()}
            names = [d for d in datasets if d in have]
            if not names:
                return []
            return await self.cognee.recall(question, datasets=names, include_references=True)

        results = _run(go())
        out, dropped = [], 0
        for r in results or []:
            data = r.model_dump() if hasattr(r, "model_dump") else (r if isinstance(r, dict) else {"text": str(r)})
            text = data.get("answer") or data.get("text") or data.get("content") or json.dumps(data, default=str)[:1500]
            evidence = (data.get("metadata") or {}).get("evidence") or []
            if not evidence:  # Cognee answered from nothing ("the context doesn't mention..."): not a hit
                dropped += 1
                continue
            out.append({"text": str(text)[:2500], "dataset": data.get("dataset_name") or ",".join(datasets),
                        "references": [e.get("data_id") for e in evidence]})
        _log("recall", ",".join(datasets), {"question": question, "results": len(out), "no_evidence": dropped})
        return out

    def forget(self, data_id: str, dataset: str) -> bool:
        async def go():
            ds_id = await self._dataset_id(dataset)
            return await self.cognee.forget(data_id=uuid.UUID(data_id), dataset_id=ds_id)

        try:
            _run(go())
            _log("forget", dataset, {"data_id": data_id})
            return True
        except Exception as e:  # forget by data id failed: caller rebuilds the dataset
            _log("forget_failed", dataset, {"data_id": data_id, "error": str(e)})
            return False

    def empty(self, dataset: str) -> None:
        async def go():
            ds_id = await self._dataset_id(dataset)
            if ds_id:
                await self.cognee.datasets.empty_dataset(ds_id)

        try:
            _run(go())
        except Exception as e:
            # Cognee deletes a dataset once it is empty. If it went away between the lookup and the
            # empty (another empty got there first), it is as empty as it gets.
            if type(e).__name__ != "DatasetNotFoundError":
                raise
            _log("empty_dataset", dataset, {"note": "already gone"})
            return
        _log("empty_dataset", dataset, {})

    def improve(self, dataset: str) -> dict[str, Any]:
        result = _run(self.cognee.improve(dataset))
        _log("improve", dataset, {"result": str(result)[:500]})
        return {"dataset": dataset, "result": str(result)[:500]}

    def graph_html(self, dataset: str) -> str:
        # Backend access control is on, so each dataset has its own graph and
        # visualize_graph needs a dataset name (dataset=None is a 422).
        path = config.OUT_DIR / f"graph_{dataset}.html"
        config.OUT_DIR.mkdir(exist_ok=True)
        _run(self.cognee.visualize_graph(str(path), dataset=dataset))
        return path.read_text(encoding="utf-8")

    def stats(self) -> dict[str, Any]:
        async def go():
            return [{"name": ds.name, "id": str(ds.id)} for ds in await self.cognee.datasets.list_datasets()]

        return {"datasets": _run(go())}


# ---------------------------------------------------------------------------
class LocalMemory:
    """Offline stand-in for Cognee with the same interface. Cards on disk, lexical recall."""

    name = "local"

    def __init__(self) -> None:
        self.dir = config.ROOT / ".memory_local"
        self.dir.mkdir(exist_ok=True)
        self.path = self.dir / "store.json"
        self.lock = threading.Lock()

    def _load(self) -> dict[str, list[dict[str, Any]]]:
        if self.path.exists():
            return json.loads(self.path.read_text())
        return {}

    def _save(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(self.path)

    def remember(self, text: str, dataset: str) -> str:
        with self.lock:
            data = self._load()
            items = data.setdefault(dataset, [])
            digest = hashlib.md5(text.encode()).hexdigest()
            for it in items:
                if it["hash"] == digest:  # Cognee de-duplicates identical text by content hash
                    return it["id"]
            item = {"id": str(uuid.uuid4()), "hash": digest, "text": text, "created_at": db.now()}
            items.append(item)
            self._save(data)
        _log("remember", dataset, {"data_id": item["id"], "text": text[:200]})
        return item["id"]

    @staticmethod
    def _tokens(s: str) -> set[str]:
        words = re.findall(r"[a-z0-9]+", s.lower())
        stop = {"the", "a", "an", "is", "to", "of", "and", "for", "what", "whats", "s", "at", "on", "in", "by", "it", "do", "does", "you", "why"}
        return {w for w in words if w not in stop}

    # Lexical recall can't infer that "unresolved" means deadlines and pending decisions,
    # which Cognee's graph completion does. A few expansions keep the offline mode usable.
    EXPAND = {"unresolved": "appeal deadline decision prior auth runs out", "open": "appeal deadline decision",
              "mom": "ruth", "today": "deadline runs out", "stuck": "prior auth denied appeal"}

    def recall(self, question: str, datasets: list[str]) -> list[dict[str, Any]]:
        q = self._tokens(question)
        q |= self._tokens(" ".join(self.EXPAND.get(w, "") for w in q))
        data = self._load()
        scored = []
        for ds in datasets:
            for it in data.get(ds, []):
                # score per paragraph so long sources return the relevant part
                for para in re.split(r"\n\s*\n", it["text"]):
                    t = self._tokens(para)
                    score = len(q & t)
                    if score:
                        scored.append((score, {"text": para.strip()[:1200], "dataset": ds, "data_id": it["id"]}))
        scored.sort(key=lambda x: -x[0])
        out = [s for _, s in scored[:8]]
        _log("recall", ",".join(datasets), {"question": question, "results": len(out)})
        return out

    def forget(self, data_id: str, dataset: str) -> bool:
        with self.lock:
            data = self._load()
            before = len(data.get(dataset, []))
            data[dataset] = [i for i in data.get(dataset, []) if i["id"] != data_id]
            self._save(data)
        ok = len(data[dataset]) < before
        _log("forget" if ok else "forget_failed", dataset, {"data_id": data_id})
        return ok

    def empty(self, dataset: str) -> None:
        with self.lock:
            data = self._load()
            data[dataset] = []
            self._save(data)
        _log("empty_dataset", dataset, {})

    def improve(self, dataset: str) -> dict[str, Any]:
        _log("improve", dataset, {"note": "local backend: nothing to re-index"})
        return {"dataset": dataset, "result": "local backend: cards already current"}

    def graph_html(self, dataset: str) -> str:
        return render_fact_graph()

    def stats(self) -> dict[str, Any]:
        data = self._load()
        return {"datasets": [{"name": k, "items": len(v)} for k, v in data.items()]}


def render_fact_graph() -> str:
    """A small self-contained HTML graph of the facts (fallback when Cognee's
    visualize_graph isn't available). Superseded facts are dashed."""
    from . import facts as F

    rows = F.all_facts()
    subjects = sorted({r["subject"] for r in rows})
    values = sorted({r["value"] for r in rows})
    sources = sorted({r["source_label"] for r in rows})
    W, H = 900, 120 + 90 * max(len(values), len(sources), len(subjects))
    pos: dict[str, tuple[int, int]] = {}
    for i, s in enumerate(sources):
        pos["src:" + s] = (140, 80 + i * 90)
    for i, s in enumerate(subjects):
        pos["sub:" + s] = (450, 80 + i * 90 + 60)
    for i, v in enumerate(values):
        pos["val:" + v] = (760, 80 + i * 90)
    conflict_vals = {f["value"] for c in F.conflicts() for f in c["facts"]}
    parts = [f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" font-family="system-ui" font-size="13">']
    for r in rows:
        x1, y1 = pos["src:" + r["source_label"]]
        xs, ys = pos["sub:" + r["subject"]]
        x2, y2 = pos["val:" + r["value"]]
        dash = ' stroke-dasharray="6 5"' if r["status"] != "current" else ""
        color = "#b91c1c" if r["value"] in conflict_vals and r["status"] == "current" else "#71717a"
        parts.append(f'<line x1="{x1}" y1="{y1}" x2="{xs}" y2="{ys}" stroke="#d4d4d8"/>')
        parts.append(f'<line x1="{xs}" y1="{ys}" x2="{x2}" y2="{y2}" stroke="{color}" stroke-width="2"{dash}/>')
        mx, my = (xs + x2) / 2, (ys + y2) / 2 - 6
        parts.append(f'<text x="{mx}" y="{my}" text-anchor="middle" fill="#3f3f46">{html.escape(r["predicate"])}</text>')
    for key, (x, y) in pos.items():
        kind, label = key.split(":", 1)
        fill = {"src": "#eef2ff", "sub": "#18181b", "val": "#fff"}[kind]
        text = {"src": "#3730a3", "sub": "#fff", "val": "#18181b"}[kind]
        stroke = "#b91c1c" if kind == "val" and label in conflict_vals else "#d4d4d8"
        shown = F.subject_name(label) if kind == "sub" else (F.pretty_phone(label) if label.startswith("+") else label)
        w = max(120, 7.4 * len(shown) + 24)
        parts.append(f'<rect x="{x - w / 2}" y="{y - 18}" width="{w}" height="36" rx="18" fill="{fill}" stroke="{stroke}" stroke-width="2"/>')
        parts.append(f'<text x="{x}" y="{y + 4}" text-anchor="middle" fill="{text}">{html.escape(shown)}</text>')
    parts.append("</svg>")
    return ("<!doctype html><meta charset=utf-8><title>CareLoop memory graph</title>"
            "<body style='margin:0;background:#faf9f7'>" + "".join(parts) + "</body>")


_memory: CogneeMemory | LocalMemory | None = None


def scoped(dataset: str) -> str:
    """Each person's memory lives in their own datasets: careloop_calls for the first person (as before),
    careloop_calls__p2 for the second, and so on. The build checkpoint is shared."""
    from . import persons

    pid = persons.current_id()
    if dataset == "careloop_checkpoints" or pid == persons.FIRST or "__" in dataset:
        return dataset
    return f"{dataset}__{pid}"


def unscoped(dataset: str) -> str:
    return dataset.split("__")[0]


class Scoped:
    """The memory backend, seen from one person: dataset names in and out are the plain ones."""

    def __init__(self, inner: CogneeMemory | LocalMemory) -> None:
        self.inner = inner
        self.name = inner.name

    def remember(self, text: str, dataset: str) -> str | None:
        return self.inner.remember(text, scoped(dataset))

    def recall(self, question: str, datasets: list[str]) -> list[dict[str, Any]]:
        out = self.inner.recall(question, [scoped(d) for d in datasets])
        for r in out:
            r["dataset"] = ",".join(unscoped(d) for d in str(r.get("dataset", "")).split(","))
        return out

    def forget(self, data_id: str, dataset: str) -> bool:
        return self.inner.forget(data_id, scoped(dataset))

    def empty(self, dataset: str) -> None:
        self.inner.empty(scoped(dataset))

    def improve(self, dataset: str) -> dict[str, Any]:
        return self.inner.improve(scoped(dataset))

    def graph_html(self, dataset: str) -> str:
        return self.inner.graph_html(scoped(dataset))

    def stats(self) -> dict[str, Any]:
        return self.inner.stats()

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def get() -> Scoped:
    global _memory
    if _memory is None:
        _memory = CogneeMemory() if config.cognee_configured() else LocalMemory()
    return Scoped(_memory)


# ---------------------------------------------------------------------------
# The functions the rest of the app calls (names from proposal 13).

def add_source(path, dataset: str) -> str | None:
    text = path.read_text()
    return get().remember(f"Source: {path.name}\n\n{text}", dataset)


def add_fact_card(fact: dict[str, Any]) -> str | None:
    from . import facts as F

    data_id = get().remember(fact["card_text"], fact["dataset"])
    F.set_data_id(fact["id"], data_id)
    return data_id


def drop_fact_card(fact: dict[str, Any]) -> bool:
    if not fact.get("cognee_data_id"):
        return False
    return get().forget(fact["cognee_data_id"], fact["dataset"])


def rebuild_dataset(dataset: str) -> None:
    """Fallback when forget by data id fails: empty the dataset and re-remember
    its sources plus the current fact cards. Slower, but always correct."""
    from . import facts as F

    m = get()
    m.empty(dataset)
    for path, ds in SOURCE_FILES.items():
        if ds == dataset:
            add_source(config.SAMPLE_DIR / path, ds)
    for call in db.rows("SELECT * FROM calls WHERE status='confirmed'"):
        if dataset == "careloop_calls":
            m.remember(call_card(call), dataset)
    for f in F.current():
        if f["dataset"] == dataset:
            add_fact_card(f)


def call_card(call: dict[str, Any]) -> str:
    return f"Call log {call['id']} ({call['created_at'][:10]}), {call['contact']}: \"{call['text']}\""


def recall(question: str, datasets: list[str] | None = None) -> list[dict[str, Any]]:
    return get().recall(question, datasets or CIRCLE_DATASETS)


def improve(datasets: list[str] | None = None) -> list[dict[str, Any]]:
    return [get().improve(ds) for ds in (datasets or CIRCLE_DATASETS)]


def graph_html(dataset: str = "careloop_calls") -> str:
    if dataset not in DATASETS:
        raise ValueError(f"Unknown dataset {dataset!r}")
    try:
        return get().graph_html(dataset)
    except Exception as e:  # say so in the panel; don't pass off a different graph as Cognee's
        _log("graph_failed", dataset, {"error": str(e)})
        return ("<!doctype html><meta charset=utf-8><body style=\"font:15px system-ui;padding:24px;color:#3f3f46\">"
                f"<p>Cognee couldn't draw the graph for <b>{html.escape(dataset)}</b>.</p>"
                f"<p style=\"color:#71717a\">{html.escape(str(e))[:300]}</p></body>")


SOURCE_FILES = {
    "call_log.md": "careloop_calls",
    "insurance_letter.md": "careloop_insurance",
    "med_schedule.md": "careloop_schedule",
}
