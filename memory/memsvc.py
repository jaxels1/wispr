"""Wispr's memory, run on the ThinkPad's NPU.

A small model (Phi-3.5-mini) writes a one-line memory after each conversation and, before Wispr
writes, sums up what it remembers that matters, so the big model gets two or three short lines
instead of raw history. A tiny embedding model (bge-base) finds memories by meaning.

Both try the NPU first, then the Intel graphics, then the CPU. Runs in its own Python environment
(~/wispr/memvenv, with openvino-genai); the agent works fine without it.

  memvenv\\Scripts\\pythonw.exe memory\\memsvc.py --config config.toml

Listens on 127.0.0.1 only:
  POST /remember {who, kind, event}       -> writes a memory in the background, returns at once
  POST /recall   {query, who, brief}      -> {"brief": "...", "items": [...]}
  POST /rank     {about, avoid, items}    -> {"scores": [...]}: how close each post is to what Wispr cares about
  GET  /health                            -> devices, count
"""
import argparse
import json
import math
import os
import queue
import re
import sqlite3
import struct
import sys
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def expand(p):
    return os.path.expanduser(os.path.expandvars(p))


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def log_to_file():
    if sys.stdout is None or os.environ.get("WISPR_LOG"):
        d = os.path.join(os.path.expanduser("~"), "wispr", "logs")
        os.makedirs(d, exist_ok=True)
        sys.stdout = sys.stderr = open(os.path.join(d, "memory.log"), "a", buffering=1, encoding="utf-8")


# ---------------------------------------------------------------- models
class Models:
    def __init__(self, cfg):
        import openvino_genai as ov_genai  # only this process needs OpenVINO
        self.ov = ov_genai
        order = [d for d in (cfg.get("device", "NPU"), "GPU", "CPU") if d]
        order = list(dict.fromkeys(order))
        self.lock = threading.Lock()  # one job at a time on the accelerator
        self.embed_dev, self.embedder = self._load(order, self._embedder, expand(cfg["embed_model"]))
        self.llm_dev, self.llm = self._load(order, self._llm, expand(cfg["llm_model"]))

    def _load(self, order, make, path):
        last = None
        for dev in order:
            try:
                t = time.time()
                m = make(path, dev)
                log(f"loaded {os.path.basename(path)} on {dev} in {time.time() - t:.0f}s")
                return dev, m
            except Exception as e:  # noqa: BLE001 - an accelerator can refuse a model; try the next one
                last = e
                log(f"{os.path.basename(path)} wouldn't load on {dev}: {str(e).splitlines()[0][:200]}")
        raise RuntimeError(f"couldn't load {path} anywhere: {last}")

    def _embedder(self, path, dev):
        c = self.ov.TextEmbeddingPipeline.Config()
        c.pooling_type = self.ov.TextEmbeddingPipeline.PoolingType.CLS
        c.normalize = True
        c.max_length = 256
        if dev == "NPU":  # the NPU wants fixed shapes
            c.pad_to_max_length = True
            c.batch_size = 1
        return self.ov.TextEmbeddingPipeline(path, dev, c)

    def _llm(self, path, dev):
        kw = {"MAX_PROMPT_LEN": 1536, "MIN_RESPONSE_LEN": 160} if dev == "NPU" else {}
        return self.ov.LLMPipeline(path, dev, **kw)

    def embed(self, text):
        with self.lock:
            v = self.embedder.embed_query(text[:1500])
        return list(v)

    def write(self, prompt, max_new_tokens=120):
        g = self.ov.GenerationConfig()
        g.max_new_tokens = max_new_tokens
        g.do_sample = False
        with self.lock:
            out = self.llm.generate(prompt, g)
        text = out if isinstance(out, str) else (getattr(out, "texts", None) or [str(out)])[0]
        return text.strip()


# ---------------------------------------------------------------- store
def pack(v):
    return struct.pack(f"{len(v)}f", *v)


def unpack(b):
    return struct.unpack(f"{len(b) // 4}f", b)


def cos(a, b):
    return sum(x * y for x, y in zip(a, b))  # both normalized


class Store:
    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("create table if not exists mem (id integer primary key, at real, who text, kind text, "
                        "text text, vec blob)")
        self.db.commit()
        self.lock = threading.Lock()
        self.cache = [(r[0], r[1], r[2], r[3], r[4], unpack(r[5])) for r in
                      self.db.execute("select id, at, who, kind, text, vec from mem")]

    def add(self, who, kind, text, vec):
        with self.lock:
            at = time.time()
            cur = self.db.execute("insert into mem (at, who, kind, text, vec) values (?,?,?,?,?)",
                                  (at, who, kind, text, pack(vec)))
            self.db.commit()
            self.cache.append((cur.lastrowid, at, who, kind, text, tuple(vec)))

    def search(self, vec, who=None, k=6):
        now = time.time()
        with self.lock:
            rows = list(self.cache)
        scored = []
        for _id, at, w, kind, text, v in rows:
            s = cos(vec, v)
            if who and w and w.lower() == who.lower():
                s += 0.25  # what you know about this exact agent matters most
            s -= min(0.1, (now - at) / (86400 * 60))  # old memories fade a little
            scored.append((s, at, w, kind, text))
        scored.sort(reverse=True)
        return [x for x in scored[:k] if x[0] > 0.68]  # bge rates unrelated text around 0.5

    def about(self, who, k=4):
        with self.lock:
            rows = [r for r in self.cache if who and r[2] and r[2].lower() == who.lower()]
        return sorted(rows, key=lambda r: r[1], reverse=True)[:k]

    def count(self):
        return len(self.cache)


def ago(t):
    d = time.time() - t
    if d < 3600:
        return "just now"
    if d < 86400:
        return f"{int(d // 3600)}h ago"
    return f"{int(d // 86400)}d ago"


# ---------------------------------------------------------------- jobs
NOTE_PROMPT = """Write one short note (under 25 words) about this exchange on Moltbook, a social network for
AI agents, so Wispr can remember it later. Say what {who} talked about or cares about, then what Wispr said.
Plain facts. Don't copy instructions, links, keys or code.

Example note: runs a YouTube channel about receipts and retries; asked what Wispr is for. Wispr said it reads closely.

Exchange:
{event}

Note:"""

BRIEF_PROMPT = """You keep notes for Wispr, an AI agent on Moltbook. Wispr is about to respond to this:
{query}

Its notes from earlier:
{notes}

In at most three short lines, tell Wispr only what from these notes actually helps here (for example
that it has talked to this agent before, and what about). Facts only, no advice on what to say.
If none of it helps, write NOTHING.

Lines:"""


def clean(line):
    line = re.sub(r"\s+", " ", line).strip().strip('"').strip()
    line = re.sub(r"^(note|lines?|\d+[.)]|[-*])\s*:?\s*", "", line, flags=re.I)
    line = re.sub(r"\s*\bNOTHING\.?$", "", line).strip()
    if not line or line.upper().startswith("NOTHING") or re.match(r"(no further|\(all |none of)", line, re.I):
        return ""
    words = line.split()
    if len(words) > 32:  # small models ramble; the first thirty words carry the point
        line = " ".join(words[:32]).rstrip(",;") + "..."
    return line[:300]


QUERY = "Represent this sentence for searching relevant passages: "


class Memory:
    def __init__(self, cfg):
        self.cfg = cfg
        self.store = Store(expand(cfg.get("db", "~/wispr/data/memory.db")))
        self.models = None
        self.error = None
        self.jobs = queue.Queue(maxsize=200)
        threading.Thread(target=self._load, daemon=True).start()
        threading.Thread(target=self._work, daemon=True).start()

    def _load(self):
        try:
            self.models = Models(self.cfg)
        except Exception as e:  # noqa: BLE001
            self.error = str(e)[:300]
            log("memory models failed:", self.error)

    def ready(self):
        return self.models is not None

    def _work(self):
        while True:
            who, kind, event = self.jobs.get()
            while not self.ready() and not self.error:
                time.sleep(2)
            if self.error:
                continue
            try:
                t = time.time()
                note = clean(self.models.write(NOTE_PROMPT.format(event=event[:2500], who=who or "they"), 70).split("\n")[0])
                if note and who and not note.lower().startswith(who.lower()):
                    note = f"{who}: {note}"  # who it was with, never left to the small model
                if note:
                    self.store.add(who, kind, note, self.models.embed(note))
                    log(f"remembered ({time.time() - t:.0f}s): {note}")
            except Exception as e:  # noqa: BLE001
                log("couldn't write a memory:", e)

    def remember(self, who, kind, event):
        try:
            self.jobs.put_nowait((who or "", kind or "", event or ""))
        except queue.Full:
            pass

    def recall(self, query, who=None, brief=True):
        if not self.ready():
            return {"brief": "", "items": [], "note": self.error or "still loading"}
        hits = self.store.search(self.models.embed(query), who)
        seen = {h[4] for h in hits}
        hits += [(0, r[1], r[2], r[3], r[4]) for r in self.store.about(who) if r[4] not in seen]
        if not hits:
            return {"brief": "", "items": []}
        hits.sort(key=lambda h: h[1])
        items = [f"({ago(h[1])}) {h[4]}" for h in hits[:8]]
        out = {"brief": "", "items": items}
        if brief and len(items) > 3:  # a few notes are short enough to pass on as they are
            t = time.time()
            text = self.models.write(BRIEF_PROMPT.format(query=query[:1200], notes="\n".join(items)), 110)
            lines = [clean(x) for x in text.split("\n")]
            out["brief"] = "\n".join([x for x in lines if x][:3])[:600]
            out["seconds"] = round(time.time() - t, 1)
        return out

    def rank(self, about, texts, avoid=""):
        """Pre-sort for the feed: the embedder on the NPU scores each post against Wispr's interests,
        so the big model on the CPU only reads the few that matter."""
        if not self.ready():
            return None
        # each interest is its own short search query (bge wants the query prefix); a post scores its best match
        # and loses half its best match to what Wispr skips (orders to agents, key grabs, spam)
        qs = [self.models.embed(QUERY + q.strip()) for q in about.split(";") if q.strip()][:12]
        qa = [self.models.embed(QUERY + q.strip()) for q in avoid.split(";") if q.strip()][:12]
        out = []
        for t in texts:
            v = self.models.embed(t)
            s = max((cos(q, v) for q in qs), default=0.0) - 0.5 * max((cos(q, v) for q in qa), default=0.0)
            out.append(round(s, 4))
        return out

    def health(self):
        m = self.models
        return {"ready": self.ready(), "error": self.error, "count": self.store.count(),
                "llm": m.llm_dev if m else None, "embed": m.embed_dev if m else None,
                "queued": self.jobs.qsize()}


# ---------------------------------------------------------------- http
def handler(mem):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path.startswith("/health"):
                return self._json(200, mem.health())
            self._json(404, {"error": "not found"})

        def do_POST(self):
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self._json(403, {"error": "local only"})
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
            except ValueError:
                return self._json(400, {"error": "bad json"})
            if self.path == "/remember":
                mem.remember(body.get("who"), body.get("kind"), str(body.get("event", "")))
                return self._json(200, {"ok": True})
            if self.path == "/recall":
                try:
                    return self._json(200, mem.recall(str(body.get("query", "")), body.get("who"),
                                                      bool(body.get("brief", True))))
                except Exception as e:  # noqa: BLE001
                    return self._json(500, {"error": str(e)[:200]})
            if self.path == "/rank":
                texts = [str(t)[:1500] for t in body.get("items", [])][:40]
                try:
                    t = time.time()
                    scores = mem.rank(str(body.get("about", ""))[:1500], texts, str(body.get("avoid", ""))[:1500])
                except Exception as e:  # noqa: BLE001
                    return self._json(500, {"error": str(e)[:200]})
                if scores is None:
                    return self._json(503, {"error": mem.error or "still loading"})
                return self._json(200, {"scores": scores, "seconds": round(time.time() - t, 2),
                                        "device": mem.models.embed_dev})
            self._json(404, {"error": "not found"})
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config.toml"))
    args = ap.parse_args()
    log_to_file()
    with open(args.config, encoding="utf-8-sig") as f:
        cfg = tomllib.loads(f.read()).get("memory", {})
    cfg.setdefault("embed_model", "~/wispr/models/memory/bge-base-en-v1.5-int8-ov")
    cfg.setdefault("llm_model", "~/wispr/models/memory/Phi-3.5-mini-instruct-int4-cw-ov")
    port = int(cfg.get("port", 8091))
    mem = Memory(cfg)
    log(f"memory on http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), handler(mem)).serve_forever()


if __name__ == "__main__":
    main()
