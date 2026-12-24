"""Qwen4 running on the PC, used by the ThinkPad over connections the PC opened. Real coordinator, stand-in model."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
for d in ("agent", "coordinator", "pc"):
    sys.path.insert(0, os.path.join(HERE, "..", d))
import control  # noqa: E402
import llm  # noqa: E402
import whole  # noqa: E402

tmp = tempfile.mkdtemp(prefix="wispr line ")
PORT, SOLO, MODEL = 18190, 18180, 18160
for f in ("solo.gguf", "big-00001-of-00002.gguf", "big-00002-of-00002.gguf"):
    open(os.path.join(tmp, f), "w").close()
conf = os.path.join(tmp, "config.toml")
with open(os.path.join(HERE, "..", "config.example.toml"), encoding="utf-8") as f:
    text = f.read()
for sec, k, v in (("coordinator", "port", PORT), ("coordinator", "host", "127.0.0.1"), ("llama", "port", SOLO), ("solo", "model", os.path.join(tmp, "solo.gguf").replace("\\", "/")),
                  ("solo", "engine", "cpu"), ("big", "enabled", True), ("pc", "host", "127.0.0.1"),
                  ("llama", "server", os.path.join(HERE, "fake_llama.py").replace("\\", "/"))):
    text = control.set_value(text, sec, k, v)
with open(conf, "w", encoding="utf-8") as f:
    f.write(text)
tomllib.loads(text)
URL = f"http://127.0.0.1:{PORT}"


def post(path, body):
    r = urllib.request.Request(URL + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=60) as x:
        return json.load(x)


def wait(check, what, secs=30):
    end = time.time() + secs
    while time.time() < end:
        try:
            if check():
                return
        except OSError:
            pass
        time.sleep(0.2)
    raise SystemExit(f"never happened: {what}")


log = open(os.path.join(tmp, "out.log"), "w")
env = {**os.environ, "FAKE_DELAY": "0.1", "PYTHONUNBUFFERED": "1", "USERPROFILE": tmp}   # its logs go in there too
os.environ["FAKE_DELAY"] = "0.1"
think = subprocess.Popen([sys.executable, os.path.join(HERE, "..", "coordinator", "coordinator.py"), "--config", conf, "--preload"],
                         stdout=log, stderr=log, env=env, cwd=tmp)
procs = []
w = whole.Whole({"coordinator": URL, "llama_dir": HERE, "server_exe": "fake_llama.py", "model": os.path.join(tmp, "big-00001-of-00002.gguf"),
                 "model_port": MODEL, "servers": [{}]}, tmp, procs.append, lambda p: p)
say = [{"role": "user", "content": "Someone replied on your post"}]
try:
    wait(lambda: urllib.request.urlopen(URL + "/health", timeout=2).status == 200, "coordinator up")

    def tell(on=True):
        post("/pc", {"state": "idle" if on else "busy", "note": "", "lending": on and w.ready, "whole": whole.NAME, "slots": whole.SLOTS, "gpu": 0, "ram": 0})

    assert w.available()
    w.keep_lines()
    assert w.want(True, 5) == f"loading {whole.NAME}"
    tell()
    a = post("/lease", {})
    assert a["mode"] == "solo", a                 # still loading: the usual model works meanwhile
    post("/release", {})
    wait(lambda: w.ready, "model checked and ready")
    tell()
    a = post("/lease", {})
    assert a["mode"] == "big" and a["model"] == whole.NAME and a["where"] == "pc" and a["slots"] == whole.SLOTS, a
    r = llm.chat(a["base_url"], say)
    assert "(big)" in r["content"] and r["reasoning"], r
    for _ in range(8):                            # more turns than there are open lines
        assert "(big)" in llm.chat(a["base_url"], say, think=False)["content"]
    # another program pushes it off the card: it loads again, but only once there's room, and not in the middle of an answer
    first = w.pids()
    w.want(True, 5, 300, 900)
    assert w.out_since is None                    # a little outside the card is normal
    for others, busy, since, moves in ((900, 0, 5, False), (5000, 0, 999, False), (900, 1, 60, False), (900, 1, 200, True)):
        w.busy, w.out_since = busy, time.monotonic() - since
        said = w.want(True, 5, 2700, others)
        assert (w.pids() != first) is moves and ("slow" in said) is (since > 30 and not moves), (others, busy, since, said)
    w.busy = 0
    wait(lambda: w.ready, "loaded again")
    first, w.out_since = w.pids(), time.monotonic() - 999
    w.want(True, 5, 2700, 900)
    assert w.pids() != first and w.tight and w.room(6) == 700   # it didn't stay: a little smaller, right away
    wait(lambda: w.ready, "loaded smaller")
    first = w.pids()
    for ago, pause, moves in ((60, 900, False), (1000, 900, True), (1000, 1800, False), (2000, 1800, True)):   # then not over and over
        w.pause, w.moved_at, w.out_since = pause, time.monotonic() - ago, time.monotonic() - 999
        w.want(True, 5, 2700, 900)
        assert (w.pids() != first) is moves, (ago, pause)
        assert w.pause == (2 * pause if moves else pause)
        wait(lambda: w.ready, "loaded again")
        first = w.pids()
    w.moved_at = time.monotonic() - 1000
    w.want(True, 5)
    assert w.pause == 900 and w.tight             # it stayed on the card
    w.tight = False
    w.others = 3500
    assert w.room(6) == 316 and w.room(4) == 316
    w.others = 900
    assert w.room(6) == whole.MOST
    tell()
    assert "(big)" in llm.chat(a["base_url"], say, think=False)["content"]
    out = []                                      # you talk to it: the running answer is dropped, the next one works
    stop = threading.Event()
    threading.Timer(0.6, stop.set).start()
    try:
        llm.chat(a["base_url"], say, stop=stop.is_set)
        raise SystemExit("wasn't interrupted")
    except llm.Interrupted:
        pass
    assert "(big)" in llm.chat(a["base_url"], say, think=False)["content"]
    # Stop on the PC in the middle of an answer: no half answer gets through, and the usual model takes over at once
    threading.Timer(0.8, lambda: (w.want(False, 5), tell(False))).start()
    try:
        r = llm.chat(a["base_url"], say)
        raise SystemExit(f"half an answer got through: {r}")
    except llm.LLMError as e:
        print("  cut off:", e)
    assert not w.pids()
    t = time.time()
    a = post("/lease", {"failed": True})
    assert a["mode"] == "solo" and time.time() - t < 12, (a, time.time() - t)
    with urllib.request.urlopen(URL + "/health") as r:
        assert json.load(r)["leases"] == 1        # the one that broke was handed back
    assert "(solo)" in llm.chat(a["base_url"], say, think=False)["content"]
    post("/release", {})
    os.environ["FAKE_SKY"] = "//////"             # a driver that makes it talk nonsense: never used
    w.want(True, 5)
    wait(lambda: "nonsense" in w.note, "noticing nonsense")
    assert not w.ready and "nonsense" in w.want(True, 5) and not w.pids()
finally:
    w.stop()
    think.terminate()
    think.wait(10)
    for p in procs:
        p.poll() is None and p.kill()
    subprocess.run(["powershell", "-NoProfile", "-Command", f"Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | Where-Object {{ $_.CommandLine -like '*fake_llama.py*--port {SOLO}*' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}"])
    log.close()
print("line: ok")
