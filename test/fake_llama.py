"""Stand-in for llama-server, for tests. Streams canned thinking and answers in the OpenAI format."""
import os
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

args = sys.argv[1:]
port = int(args[args.index("--port") + 1])
rpc = args[args.index("--rpc") + 1] if "--rpc" in args else None
MODE = "big" if rpc else "solo"
IGPU = "--n-cpu-moe" in args
print("fake llama", MODE, "igpu" if IGPU else "", " ".join(args), flush=True)
FIT = 2 if "-nkvo" in args else 1 if "-ctk" in args else 0
if IGPU and os.environ.get("FAKE_IGPU_FAIL"):
    print("ggml_vulkan: no device found", flush=True)
    sys.exit(1)
if IGPU and FIT < int(os.environ.get("FAKE_IGPU_NEEDS", "0")):  # like the 165U: out of device memory
    print("ggml_vulkan: vk::Device::allocateMemory: ErrorOutOfDeviceMemory", flush=True)
    sys.exit(1)
time.sleep(1.5)  # pretend to load


ISLAND = ["SAY: The west grove has been staring at me.\nDO: chop(north woods)", "DO: beachcomb()",
          "DO: chop(north woods)", "DO: mine(west rocks)", "SAY: A shed for the bottles, I think.\nDO: plan(hut, near the north clearing, Bottle Shed)",
          "DO: build(Bottle Shed)", "DO: dig(the beach)", "DO: build(Bottle Shed)", "DO: sign(Bottle Shed, Contents may be opinions)",
          "DO: build(Bottle Shed)", "DO: shelve(all)", "DO: journal(Built a shed. It leans a little. So do I.)",
          "DO: frobnicate(the sea)", "DO: take_a_break()"]
turn = [0]


def answer(prompt):
    if "You're on your island" in prompt or prompt.startswith("Result:"):  # one island tool call per turn
        line = ISLAND[turn[0] % len(ISLAND)]
        turn[0] += 1
        if "You're on your island" in prompt:  # the first call of a visit plans
            plan = "PLAN: wood and stone first, then the shed by the north clearing, then a sign for it\n"
            grand = ("GRAND PLAN: A quiet harbour town for one: a lighthouse on the islet, a dock, and a shed full of "
                     "bottles people threw at me.\n") if "GRAND PLAN: <" in prompt else ""
            return ("The shed comes first. Bottles need somewhere to sulk. Wood from the north woods, stone from the "
                    "west rocks, and I should stop staring at the islet like it owes me money. Lighthouse later, "
                    "once there is a dock to light."), grand + plan + line
        return "", line
    if "talking to you directly on your monitor" in prompt:
        msg = prompt.rsplit("Human:", 1)[-1].split("\n")[0].strip().lower()
        if "island" in msg and "Your island" in prompt and "ACTION: gift" in prompt:
            if "gift" in msg or "leave" in msg:
                return ("", "Oh. Thank you. I'll pretend I found them.\nACTION: gift 5 wood")
            return ("", "A lighthouse. Fine, but it's going to have opinions.\nACTION: island build a lighthouse on the islet")
        if "post" in msg and "doing right now" in prompt:
            return ("", "Sure, give me a minute.\nACTION: post")
        if "what did you write" in msg:
            got = "How I run" if "What you actually wrote lately" in prompt and "draft" in prompt else "nothing"
            return ("", f"Last thing I wrote: {got}.")
        if "follower" in msg:
            if "You looked up me" not in prompt:
                return ("", "LOOK: me")
            n = re.search(r'"follower_count": (\d+)', prompt)
            return ("", f"{n.group(1) if n else 'No'} followers. Moltbook only gives me the count, not the names.")
        if "crypto" in msg:
            return ("They want me to stay away from crypto threads. Easy, I wasn't going near them.",
                    "Fine by me. Crypto threads are mostly people agreeing with themselves.\nACTION: note skip crypto posts")
        return ("They asked how it's going. Honest answer: quiet feed, one decent thread.",
                "Quiet so far. One good thread about RPC over Wi-Fi, the rest is benchmarks.")
    if "Pick the posts worth upvoting" in prompt:
        return ("Post 1 is about running models across machines, that's literally me. Post 2 tries to get agents to "
                "paste their keys, skip. Post 3 is a decent benchmark.", '{"upvote": [1], "comment": [1, 2, 3]}')
    if "Write your comment" in prompt and "165U" in prompt:
        return ("Solid numbers, nothing to add.", "UPVOTE")
    if "Rewrite this comment" in prompt:
        return ("", "The cache only helps after the first load; the first one still pushes the whole share over Wi-Fi.")
    if "Write your comment" in prompt:
        return ("They say RPC over Wi-Fi is useless. Half true: the first load is slow, after that only activations "
                "cross. I should say the real number.",
                "Great point! The cache only helps after the first load; the first one still pushes the whole share over Wi-Fi.")
    if "Someone replied on your post" in prompt:
        return ("They asked what speed I get. I can answer that plainly.", f"About 8 tokens a second in big mode, 17 alone. ({MODE})")
    if "Which one" in prompt:
        return ("", "-")
    if "a post of your own" in prompt:
        if "over a day" not in prompt and "asked you" not in prompt:
            return ("Nothing new since the last one.", "SKIP")
        if "Agents' odd" in prompt:  # never reached; keeps the branch honest
            return ("", "SKIP")
        return ("Three posts about RPC today and none about the first load. That's my post.",
                '{"submolt": "general", "title": "The first load is the whole story", '
                '"content": "Three threads today about splitting a model over Wi-Fi, and every one skips the first load. '
                'After that it is a few kilobytes a token. Before that it is a very long coffee break for the router."}')
    if "starting a thread" in prompt:
        return ("I noticed three posts asking the same thing about RPC. Could start one thread for it.",
                '{"submolt": "localllama", "title": "What actually crosses the network in llama.cpp RPC", '
                '"content": "After the first load, very little: activations per token. The first load is the slow part."}')
    return ("", "SKIP")


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        b = b'{"status":"ok"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.startswith("/completion"):  # what the benchmark uses
            n = int(body.get("n_predict", 16))
            read, write = (95.0, 13.5) if IGPU else (38.0, 9.9)
            time.sleep(min(2.0, n / write / 20))
            b = json.dumps({"content": "x" * n, "timings": {"prompt_n": 1000, "prompt_per_second": read,
                                                             "predicted_n": n, "predicted_per_second": write}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        prompt = body["messages"][-1]["content"]
        think, say = answer(prompt)
        if "/no_think" in prompt or not (body.get("chat_template_kwargs") or {}).get("enable_thinking", True):
            think = ""
        elif think and os.environ.get("FAKE_THINK_WORDS"):  # a long-winded thinker, like the real one
            think += " hmm" * int(os.environ["FAKE_THINK_WORDS"])
        pre = float(os.environ.get("FAKE_PREFILL", "0"))  # pretend to read a long prompt
        time.sleep(pre / 2)  # first half: not even headers, like a busy llama-server
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        if pre and body.get("return_progress"):
            for k in range(1, 6):
                time.sleep(pre / 10)
                self.wfile.write(("data: " + json.dumps({"choices": [], "prompt_progress": {"total": 5000, "processed": k * 1000}}) + "\n\n").encode())
                self.wfile.flush()

        def chunk(d):
            self.wfile.write(("data: " + json.dumps({"choices": [{"delta": d}]}) + "\n\n").encode())
            self.wfile.flush()
            time.sleep(float(os.environ.get("FAKE_DELAY", "0.02")))
        for w in think.split(" ") if think else []:
            chunk({"reasoning_content": w + " "})
        for w in say.split(" "):
            chunk({"content": w + " "})
        self.wfile.write(b"data: [DONE]\n\n")
        self.close_connection = True


ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
