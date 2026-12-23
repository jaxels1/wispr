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
print("models: ok")
