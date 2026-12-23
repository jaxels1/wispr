"""Streams chat completions from llama-server (OpenAI-compatible) and splits thinking from the answer."""
import http.client
import json
import urllib.parse
import threading
import socket
import time
import urllib.request


class LLMError(Exception):
    pass


class Interrupted(Exception):
    """The caller's stop() said to give up on this answer (e.g. the human sent a message)."""


class OverThought(Exception):
    """Thinking ran past think_budget before any answer; .notes holds what it thought so far."""
    def __init__(self, notes):
        super().__init__("thought too long")
        self.notes = notes


def chat(base_url, messages, on_think=None, on_say=None, think=True, max_tokens=1200, temperature=0.7, timeout=900,
         stop=None, on_progress=None, think_budget=None, slot=None):
    """Returns dict(reasoning, content, tokens, seconds, tps).

    Thinking arrives either as `reasoning_content` deltas (llama-server --reasoning-format deepseek)
    or inline as <think>...</think> in the content; both are handled.
    """
    msgs = [dict(m) for m in messages]
    body = {"messages": msgs, "stream": True, "max_tokens": max_tokens, "temperature": temperature,
            "top_p": 0.9, "chat_template_kwargs": {"enable_thinking": bool(think)},
            "return_progress": True}  # llama-server reports how far it has read a long prompt
    if slot is not None:   # each player keeps its own place in the model server, so its rules stay read
        body["id_slot"] = slot
    if think and think_budget:   # llama-server ends the thinking itself, so the prompt isn't read a second time
        body.update(reasoning_budget_tokens=int(think_budget), reasoning_budget_message="\nThat's enough thinking. My answer:\n")
    u = urllib.parse.urlsplit(base_url.rstrip("/"))
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    cut = {"stopped": False, "done": False, "over": False, "end": False}

    def watch():
        # A long prompt can take minutes before the first byte comes back, so check stop() on a timer
        # and cut the socket from here; that unblocks the read below and llama-server drops the request.
        while not cut["done"]:
            if stop():
                cut["stopped"] = True
                try:
                    conn.sock and conn.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return
            time.sleep(0.3)
    reasoning, content, tokens, t0 = [], [], 0, time.time()
    inline = {"in_think": False, "buf": ""}

    def emit_content(text):
        # pull inline <think> blocks out of the content stream
        s = inline["buf"] + text
        inline["buf"] = ""
        while s:
            tag = "</think>" if inline["in_think"] else "<think>"
            k = s.find(tag)
            if k < 0:
                keep = max((i for i in range(1, len(tag)) if s.endswith(tag[:i])), default=0)
                part, inline["buf"] = (s[:-keep], s[-keep:]) if keep else (s, "")
                _out(part)
                return
            _out(s[:k])
            inline["in_think"] = not inline["in_think"]
            s = s[k + len(tag):]

    def _out(part):
        if not part:
            return
        if inline["in_think"]:
            reasoning.append(part)
            on_think and on_think(part)
        else:
            content.append(part)
            on_say and on_say(part)

    try:
        conn.connect()
        if stop:
            threading.Thread(target=watch, daemon=True).start()
        conn.request("POST", (u.path or "") + "/v1/chat/completions", body=json.dumps(body).encode(),
                     headers={"Content-Type": "application/json"})
        r = conn.getresponse()
        if r.status != 200:
            raise LLMError(f"model server: HTTP {r.status} {r.read(300)!r}")
        while True:
            raw = r.readline()
            if not raw:
                break
            if cut["stopped"]:
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                cut["end"] = True
                break
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            pp = obj.get("prompt_progress")
            if pp and on_progress and pp.get("total"):
                on_progress(pp.get("processed", 0), pp["total"])
            try:
                ch = obj["choices"][0]
            except (KeyError, IndexError, TypeError):
                continue
            d = ch.get("delta") or {}
            if d.get("reasoning_content"):
                tokens += 1
                reasoning.append(d["reasoning_content"])
                on_think and on_think(d["reasoning_content"])
            if d.get("content"):
                tokens += 1
                emit_content(d["content"])
            if tokens % 20 == 0 and garbage("".join((content or reasoning)[-40:])):
                raise LLMError("the model is only repeating one character")
            if think_budget and len(reasoning) > think_budget * 1.2 + 30 and not content:   # it didn't: cut it off here
                cut["over"] = True  # closing the connection makes llama-server drop the request
                break
    except (OSError, http.client.HTTPException) as e:
        if cut["stopped"]:
            raise Interrupted() from None
        raise LLMError(f"model server: {e}") from None
    finally:
        cut["done"] = True
        conn.close()
    if cut["stopped"]:
        raise Interrupted()
    if cut["over"]:
        raise OverThought("".join(reasoning).strip())
    if not cut["end"]:   # the server went away mid-answer: half an answer must not be posted
        raise LLMError("model server: it stopped in the middle of an answer")
    if inline["buf"]:
        _out(inline["buf"])
    secs = max(time.time() - t0, 0.001)
    return {"reasoning": "".join(reasoning).strip(), "content": "".join(content).strip(),
            "tokens": tokens, "seconds": secs, "tps": round(tokens / secs, 1)}


def garbage(text):
    """A broken model run repeats one character forever ("//////", "000000"); some graphics drivers cause it."""
    end = text.rstrip()[-40:]
    return len(end) == 40 and len(set(end)) == 1 and end[0] not in "-=_*~#."


class WordBuffer:
    """Collects streamed token pieces and hands them on a word at a time, the way the monitor counts them."""

    def __init__(self, send):
        self.send, self.buf = send, ""

    def __call__(self, piece):
        self.buf += piece
        while True:
            k = next((i for i, c in enumerate(self.buf) if c.isspace() and i > 0), -1)
            if k < 0:
                return
            j = k
            while j < len(self.buf) and self.buf[j].isspace():
                j += 1
            if j == len(self.buf):
                return
            self.send(self.buf[:j])
            self.buf = self.buf[j:]

    def flush(self):
        if self.buf:
            self.send(self.buf)
            self.buf = ""


def parse_json(text):
    """First JSON object or array in a model reply, tolerating code fences and chatter."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1].rsplit("```", 1)[0]
    pairs = sorted((("[", "]"), ("{", "}")), key=lambda p: t.find(p[0]) if t.find(p[0]) >= 0 else 1e9)
    for open_, close in pairs:
        a, b = t.find(open_), t.rfind(close)
        if a >= 0 and b > a:
            try:
                return json.loads(t[a:b + 1])
            except ValueError:
                pass
    return None
