"""The PC app: when it lends, its settings, and a real run with stand-ins for the ThinkPad and llama.cpp. Windows only."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

if sys.platform != "win32":
    sys.exit("pc: skipped (Windows only)")
HERE = os.path.dirname(os.path.abspath(__file__))
PC = os.path.join(HERE, "..", "pc")
sys.path.insert(0, PC)
import watcher as w  # noqa: E402

base = {**w.DEFAULTS}
for change, idle, game, gpu, now, paused, want in (
        ({}, 700, None, False, "12:00", False, ("idle", True)), ({}, 5, None, False, "12:00", False, ("busy", False)),
        ({"while_using": True}, 5, None, False, "12:00", False, ("idle", True)),
        ({"while_using": True}, 5, "cs2.exe", False, "12:00", False, ("gaming", False)),
        ({"while_using": True}, 5, None, True, "12:00", False, ("busy", False)),
        ({"lend": False}, 700, None, False, "12:00", False, ("idle", False)), ({}, 700, None, False, "12:00", True, ("idle", False)),
        ({"hours_from": "22:00", "hours_to": "07:00"}, 700, None, False, "12:00", False, ("idle", False)),
        ({"hours_from": "22:00", "hours_to": "07:00"}, 700, None, False, "23:30", False, ("idle", True)),
        ({"hours_from": "22:00", "hours_to": "07:00"}, 700, None, False, "03:00", False, ("idle", True)),
        ({"hours_from": "09:00", "hours_to": "17:00"}, 700, None, False, "17:00", False, ("idle", False)),
        ({"hours_from": "09:00"}, 700, None, False, "03:00", False, ("idle", True))):
    s, note, lend = w.decide({**base, **change}, idle, game, gpu, now, paused)
    assert (s, lend) == want, (change, idle, note)
off = {**base, "lend": False, "hours_from": "22:00", "hours_to": "07:00"}
assert w.decide(off, 5, None, True, "12:00", True, True)[::2] == ("idle", True)          # full power beats everything
assert w.decide(off, 5, "cs2.exe", False, "12:00", False, True)[::2] == ("idle", True)     # games too
for bad in ({"lend": 1}, {"idle_minutes": 0}, {"idle_minutes": True}, {"lend_gb": 8}, {"hours_from": "25:00"}, {"games": ["a/b.exe"]},
            {"games": ["x"]}, {"thinkpad": "a b"}, {"llama_dir": "C:/"}, {"rpc_exe": "x.exe"}, {"coordinator": "http://x"}):
    try:
        w.clean(bad)
        raise SystemExit(f"took {bad}")
    except ValueError:
        pass

tmp = tempfile.mkdtemp(prefix="wispr pc ")
note, toml = os.path.join(tmp, "full-power.txt"), os.path.join(tmp, "a.toml")   # ...but not after the PC was off
with open(toml, "w") as f:
    f.write('coordinator = "http://127.0.0.1:1"\n')
for boot, want in ((w.boot_time(), True), (w.boot_time() - 9000, False), ("junk", False)):
    with open(note, "w") as f:
        f.write(str(boot))
    assert w.App(toml).full is want
w.App(toml).forget_full()   # what the tray calls when Windows shuts down
assert not os.path.exists(note) and not w.App(toml).full


class Fake(BaseHTTPRequestHandler):   # the router gave the ThinkPad a new address
    said = {"mode": "solo", "loading": False, "leases": 0, "pc": {}}

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(self.said).encode())

    def log_message(self, *a):
        pass


one = ThreadingHTTPServer(("127.0.0.5", 0), Fake)
threading.Thread(target=one.serve_forever, daemon=True).start()
old = f"http://127.0.0.9:{one.server_port}"
assert w.find(old) == "127.0.0.5"
assert w.find(f"http://thinkpad.local:{one.server_port}") == "" and w.find(f"http://203.0.113.9:{one.server_port}") == ""
with open(toml, "w") as f:
    f.write(f'coordinator = "{old}"\nservers = []\n')
moved = w.App(toml)
moved.search(True)
assert moved.search_at > time.monotonic() + 50 and not moved.searching   # not at the first missed answer
moved.search(False)
assert moved.search_at is None
moved.problem = "no answer"
w.clean, real_clean = (lambda c: {"coordinator": f"http://{c['thinkpad']}:{one.server_port}"}), w.clean
moved._search(old)
w.clean = real_clean
assert moved.cfg["coordinator"] == f"http://127.0.0.5:{one.server_port}" and "127.0.0.5" in open(toml).read()
Fake.said = {"ok": True}
assert w.find(old) == ""   # something else on that port
Fake.said = ["mode"]
assert w.find(old) == ""
one.shutdown()
one.server_close()
seen, refuse = [], []


class Think(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(403 if refuse else 200)
        self.end_headers()


think = HTTPServer(("127.0.0.1", 0), Think)
threading.Thread(target=think.serve_forever, daemon=True).start()
with open(os.path.join(tmp, "fake_rpc.py"), "w") as f:
    f.write("import time\ntime.sleep(120)\n")
startup = os.path.join(tmp, "startup")
os.mkdir(startup)
open(os.path.join(startup, "Wispr watcher.lnk"), "w").close()
with open(os.path.join(PC, "watcher.example.toml"), encoding="utf-8") as f:
    cfg = tomllib.loads(f.read())
cfg.update(coordinator=f"http://127.0.0.1:{think.server_port}", llama_dir=tmp, log_dir=tmp, rpc_exe="fake_rpc.py", app_port=47155,
           interval_seconds=1, while_using=True, gpu_busy_percent=100, games=[], hours_from="", hours_to="",
           not_games=[p for p in w.processes()])
path = os.path.join(tmp, "watcher.toml")
with open(path, "w", encoding="utf-8") as f:
    f.write(w.to_toml(cfg))
assert tomllib.loads(w.to_toml(cfg)) == cfg
URL = "http://127.0.0.1:47155"


def call(p, body=None, **head):
    h = {"X-Wispr": "1", **head}
    r = urllib.request.Request(URL + p, data=None if body is None else json.dumps(body).encode(), headers=h)
    try:
        with urllib.request.urlopen(r, timeout=10) as x:
            return x.status, json.load(x)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def until(check, what, wait=25):
    end = time.time() + wait
    while time.time() < end:
        try:
            v = call("/state")[1]
            if check(v):
                return v
        except OSError:
            pass
        time.sleep(0.4)
    raise SystemExit(f"never happened: {what}; {v}")


def helpers():
    out = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_Process -Filter \"Name like 'python%'\").CommandLine"],
                         capture_output=True, text=True).stdout
    return sum(os.path.basename(tmp) in x and "fake_rpc.py" in x for x in out.splitlines())


env = {**os.environ, "WISPR_STARTUP": startup}
cmd = [sys.executable, os.path.join(PC, "watcher.py"), path]
log = open(os.path.join(tmp, "out.log"), "w")
app = subprocess.Popen(cmd, env=env, stdout=log, stderr=log)
try:
    v = until(lambda v: v["lending"] and v["problem"] == "", "helping")
    assert helpers() == 1 and seen[-1]["layers"] == 9 and seen[-1]["lending"], seen[-1]
    assert subprocess.run(cmd, env=env, timeout=30).returncode == 0   # a second copy steps aside
    assert call("/set", {"lend": False}, **{"X-Wispr": "0"})[0] == 403 and call("/set", {"lend": False}, Host="evil.example")[0] == 403
    assert call("/set", {"idle_minutes": 0})[0] == 400
    call("/pause", {"on": True})
    until(lambda v: not v["lending"] and v["paused_s"] > 3500, "pausing")
    assert helpers() == 0
    refuse.append(1)
    until(lambda v: "link-pc" in (v["problem"] or ""), "showing that the ThinkPad refuses")
    refuse.clear()
    call("/pause", {"on": False})
    until(lambda v: v["lending"], "resuming")
    call("/set", {"lend_gb": 4, "games": ["Foo Bar.exe"]})
    with open(path, encoding="utf-8") as f:
        saved = tomllib.loads(f.read())
    assert saved["lend_gb"] == 4 and saved["games"] == ["foo bar.exe"] and saved["servers"] == cfg["servers"]
    assert w.clean({"thinkpad": "10.0.0.7"}) == {"coordinator": "http://10.0.0.7:8090"}
    assert call("/login", {"on": False})[1]["login"] is False and os.path.exists(os.path.join(tmp, "Wispr watcher.lnk"))
    assert call("/login", {"on": True})[1]["login"] is True and not os.path.exists(os.path.join(tmp, "Wispr watcher.lnk"))
    call("/set", {"lend": False})
    until(lambda v: not v["lending"], "turning off")
    call("/full", {"on": True})
    until(lambda v: v["lending"] and v["full"], "full power")
    for _ in range(30):
        if seen[-1]["layers"] == 10:
            break
        time.sleep(0.3)
    assert seen[-1]["layers"] == 10 and helpers() == 1
    app.kill()   # it carries on after the app restarts...
    app.wait()
    app = subprocess.Popen(cmd, env=env, stdout=log, stderr=log)
    until(lambda v: v["lending"] and v["full"], "full power after a restart")
    call("/full", {"on": False})
    until(lambda v: not v["lending"] and not v["full"], "stopping full power")
    assert helpers() == 0
    call("/set", {"lend": True})
    until(lambda v: v["lending"], "turning on")
    app.kill()   # a crash: Windows must take the helper down with it
    app.wait()
    time.sleep(1.5)
    assert helpers() == 0, "a helper outlived the app"
    app = subprocess.Popen(cmd, env=env, stdout=log, stderr=log)
    until(lambda v: v["lending"], "starting again")
    call("/quit", {})
    assert app.wait(25) == 0 and helpers() == 0
finally:
    if app.poll() is None:
        app.kill()
log.close()
out = open(os.path.join(tmp, "out.log")).read()
assert "tray icon added" in out and "error" not in out.lower(), out
print("pc: ok")
