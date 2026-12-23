"""Changing the model against a fake Hugging Face: download, dropped connection, switch, and back again if it won't start."""
import json
import os
import re
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.argv = sys.argv[:1]
sys.path[:0] = [os.path.join(HERE, "..", "coordinator"), os.path.join(HERE, "..", "agent")]
import coordinator  # noqa: E402
import llm  # noqa: E402
import models  # noqa: E402

tmp = tempfile.mkdtemp()
models.MODELS = os.path.join(tmp, "models")
DATA, DROP, ASKED = b"g" * 3_000_000, [True], []


class HF(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if "/api/models/" in self.path:
            b = json.dumps({"siblings": [{"rfilename": models.PICK["file"], "size": len(DATA)}]}).encode()
            self.send_response(200)
        else:
            at = int((re.findall(r"\d+", self.headers.get("Range") or "") or [0])[0])
            ASKED.append(at)
            b = DATA[at:]
            self.send_response(206 if at else 200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b[:1_500_000] if "/api/" not in self.path and DROP.pop() else b)
        DROP.append(False) if not DROP else None

    def do_POST(self):  # stands in for llama-server: keeps what it was sent
        SENT.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n')


SENT = []
srv = ThreadingHTTPServer(("127.0.0.1", 0), HF)
threading.Thread(target=srv.serve_forever, daemon=True).start()
models.HF = f"http://127.0.0.1:{srv.server_address[1]}"

for file, name in (("Qwen3.6-35B-A3B-UD-IQ4_XS.gguf", "Qwen3.6-35B-A3B"), ("Qwen3-30B-A3B-Q4_K_M.gguf", "Qwen3-30B-A3B"),
                   ("big-Q4_K_M-00001-of-00002.gguf", "big"), ("plain.gguf", "plain")):
    assert models.nice_name(file) == name, models.nice_name(file)
assert models.pick("~/wispr/models/Qwen3-30B-A3B-Q4_K_M.gguf")["have"] is False
assert models.pick("~/wispr/models/" + models.PICK["file"]) is None


def wait(dl):
    for _ in range(100):
        if dl.status()["state"] != "downloading":
            return dl.status()
        time.sleep(0.05)


used, dl = [], models.Downloader(lambda e: None)
dl.start(models.PICK["repo"], models.PICK["file"], then=used.append)
st = wait(dl)
assert st["state"] == "failed" and "dropped" in st["error"] and not used, st  # half a file never becomes the model
dest = os.path.join(models.MODELS, models.PICK["file"])
assert not os.path.exists(dest) and os.path.getsize(dest + ".part") == 1_500_000
dl.start(models.PICK["repo"], models.PICK["file"], then=used.append)
assert wait(dl)["state"] == "done" and used == [models.PICK["file"]] and ASKED == [0, 1_500_000]
assert open(dest, "rb").read() == DATA and models.pick("other.gguf")["have"] is True
dl.start(models.PICK["repo"], models.PICK["file"], then=used.append)  # already here: just switch
assert wait(dl)["state"] == "done" and len(used) == 2 and len(ASKED) == 2


# switching: the new one takes over; one that won't start gives way to the one from before
class Hub:
    said = []

    def publish(self, e):
        self.said.append(e.get("text") or "")


r = coordinator.Runner({"solo": {"model": "old.gguf", "name": "Old"}, "llama": {}, "agent": {"state_file": os.path.join(tmp, "s.json")}}, Hub())
tried, back = [], []
r.on_back = lambda *a: back.append(a)
r.start = lambda mode, engine=None: tried.append(r.cfg["solo"]["name"]) or r.cfg["solo"]["name"] != "Broken"
r.switch("new.gguf", "New")
assert r.start_solo_safely() and tried == ["New"] and not back and r.before is None
r.switch("broken.gguf", "Broken")
assert r.start_solo_safely() and tried[1:] == ["Broken", "New"] and back == [("new.gguf", "New")]
assert r.cfg["solo"]["model"] == "new.gguf" and any("Broken didn't start" in t for t in Hub.said)

# thinking is switched off the way every Qwen understands; Qwen3.6 would read "/no_think" as part of the message
llm.chat(models.HF, [{"role": "user", "content": "hello"}], think=False)
assert SENT[0]["messages"][-1]["content"] == "hello" and SENT[0]["chat_template_kwargs"] == {"enable_thinking": False}
assert llm.garbage("hi " + "/" * 50) and llm.garbage("0" * 60) and not llm.garbage("-" * 60) and not llm.garbage("a normal answer " * 5)

# big mode: linking a PC, then loading it for real (with stand-ins), and refusing it when it talks nonsense
import control  # noqa: E402
import socket  # noqa: E402
import tomllib  # noqa: E402
conf = os.path.join(tmp, "config.toml")
with open(os.path.join(HERE, "..", "config.example.toml"), encoding="utf-8") as f:
    example = f.read()
old = re.sub(r"\[big\].*?\n(?=\[memory\])", '[big]  # old\nenabled = false\nrpc_ports = [50052, 50053]\ntensor_split = "10,12"  # x\n\n', example, flags=re.S)
for text in (example, old):
    with open(conf, "w", encoding="utf-8") as f:
        f.write(text)
    control.link_pc(conf, "10.0.0.5")
    c = tomllib.load(open(conf, "rb"))
    assert c["pc"]["host"] == "10.0.0.5" and c["big"]["enabled"] and c["big"]["rpc_ports"] == [47052] and not c["big"]["tensor_split"]
    assert c["solo"]["name"] == "Qwen3.6-35B-A3B"
for bad in ("1.2.3.4; rm", "", "a b"):
    try:
        control.link_pc(conf, bad)
        raise SystemExit("took a bad address")
    except ValueError:
        pass
assert models.big_offer(c["big"]) == models.BIG and models.big_offer({"enabled": False}) is None
rpc = socket.create_server(("127.0.0.1", 0), backlog=1)   # like llama.cpp: one connection, one in the queue
free = socket.create_server(("127.0.0.1", 0)); port = free.getsockname()[1]; free.close()
c["pc"]["host"], c["big"]["rpc_ports"], c["big"]["model"] = "127.0.0.1", [rpc.getsockname()[1]], dest
c["llama"].update(server=os.path.join(HERE, "fake_llama.py"), port=port, log=os.path.join(tmp, "llama.log"))
c["agent"]["state_file"] = os.path.join(tmp, "s.json")


def drain():   # what the real helper does with a finished check
    rpc.settimeout(0.2)
    while True:
        try:
            rpc.accept()[0].close()
        except OSError:
            return


for sky, mode in (("/" * 80, "solo"), ("Blue.", "big")):
    drain()
    os.environ["FAKE_SKY"] = sky
    r = coordinator.Runner(c, Hub())
    r.pc = {"state": "idle", "note": "idle", "lending": True, "gpu": 0, "ram": 0, "at": time.time() + 60}
    cmd = r.command("big")
    assert cmd[cmd.index("-ngl") + 1] == "9" and "per_layer_token_embd=CPU" in cmd and "--tensor-split" not in cmd
    got = r.ensure()
    assert got["mode"] == mode, got
    assert (r.big_blocked_until > time.time() + 5 * 3600) == (mode == "solo")
    if mode == "big":   # big mode holds the PC's only connection, so checks are refused: that must not end it
        extra = []
        for _ in range(3):
            try:
                extra.append(socket.create_connection(rpc.getsockname(), timeout=3))
            except OSError:
                break
        assert len(extra) < 3 or sys.platform != "win32"
        assert r.big_possible()[0] and r.ensure()["mode"] == "big"
        for x in extra:
            x.close()
        drain()
    if mode == "big":   # the PC now lends more: load again with that, but only once nobody is using the model
        r.pc["layers"], first = 10, r.proc
        r.ensure()
        assert r.proc is first
        r.leases = 0
        r.ensure()
        assert r.proc is not first and r.loaded_layers == 10 and r.mode == "big"
        for left, least, most in ((time.time(), 20, 40), (0, 800, 1000)):   # the PC withdrew: short wait; a real fault: long
            r.big_blocked_until = 0
            r.ensure()
            r.pc_left = left
            assert r.ensure(failed=True)["mode"] == "solo" and least < r.big_blocked_until - time.time() < most
    r.stop()
assert any("nonsense" in t for t in Hub.said)
print("models: ok")
