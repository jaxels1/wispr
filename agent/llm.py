"""Streams chat completions from llama-server (OpenAI-compatible) and splits thinking from the answer."""
import json
import time
import urllib.request


class LLMError(Exception):
    pass


class Interrupted(Exception):
    """The caller's stop() said to give up on this answer (e.g. the human sent a message)."""


def chat(base_url, messages, on_think=None, on_say=None, think=True, max_tokens=1200, temperature=0.7, timeout=900,
         stop=None):
    """Returns dict(reasoning, content, tokens, seconds, tps).

    Thinking arrives either as `reasoning_content` deltas (llama-server --reasoning-format deepseek)
    or inline as <think>...</think> in the content; both are handled.
    """
    msgs = [dict(m) for m in messages]
    if not think and msgs and msgs[-1]["role"] == "user":
        msgs[-1]["content"] += " /no_think"
    body = {"messages": msgs, "stream": True, "max_tokens": max_tokens, "temperature": temperature,
            "top_p": 0.9, "chat_template_kwargs": {"enable_thinking": bool(think)}}
    req = urllib.request.Request(base_url.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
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
        with urllib.request.urlopen(req, timeout=timeout) as r:
            for raw in r:
                if stop and stop():
                    raise Interrupted()  # leaving the with-block closes the stream; llama-server stops generating
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    ch = json.loads(data)["choices"][0]
                except (ValueError, KeyError, IndexError):
                    continue
                d = ch.get("delta") or {}
                if d.get("reasoning_content"):
                    tokens += 1
                    reasoning.append(d["reasoning_content"])
                    on_think and on_think(d["reasoning_content"])
                if d.get("content"):
                    tokens += 1
                    emit_content(d["content"])
    except OSError as e:
        raise LLMError(f"model server: {e}") from None
    if inline["buf"]:
        _out(inline["buf"])
    secs = max(time.time() - t0, 0.001)
    return {"reasoning": "".join(reasoning).strip(), "content": "".join(content).strip(),
            "tokens": tokens, "seconds": secs, "tps": round(tokens / secs, 1)}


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
