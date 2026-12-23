#!/usr/bin/env python3
"""Wispr coordinator. Runs on the ThinkPad. Standard library only.

- Runs llama-server in one of two modes:
    solo: the small MoE on the ThinkPad alone
    big:  the big MoE split between the ThinkPad and the main PC's rpc-servers
  The agent asks for a model with POST /lease; the coordinator picks the mode then. Big mode
  only when the PC watcher says the PC is idle and its rpc-servers answer.
- Serves the monitor page on / and streams events to it on /events (server-sent events).
- Takes events from the agent on POST /emit (local only) and PC status on POST /pc (from the PC only).
"""
import argparse
import json
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import control  # noqa: E402  settings page and buttons
import models  # noqa: E402  model switcher
import pcline  # noqa: E402  the model on the main PC
import netcheck  # noqa: E402  the "diagnose network" button
sys.path.insert(1, os.path.join(HERE, "..", "agent"))
import llm  # noqa: E402  to try out big mode's model
import woa  # noqa: E402  the world tab


def expand(p):
    return os.path.expanduser(os.path.expandvars(p))


# ---------------------------------------------------------------- event hub
class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.clients = []
        self.snap = {"mode": None, "machines": None, "state": None, "whoami": None, "notes": None, "looking": None}
        self.chat = []         # last messages between you and Wispr
        self.actions = []      # last few, oldest first
        self.writing = []      # begin + think/say since the last begin

    def publish(self, e):
        t = e.get("t")
        with self.lock:
            if t in self.snap:
                self.snap[t] = e
            elif t == "chat":
                self.chat = (self.chat + [e])[-30:]
            elif t == "action":
                self.actions = (self.actions + [e])[-8:]
            elif t == "begin":
                self.writing = [e]
            elif t in ("think", "say"):
                self.writing = (self.writing + [e])[-1500:]
            data = ("data: " + json.dumps(e) + "\n\n").encode()
            for q in list(self.clients):
                q.append(data)

    def replay(self):
        with self.lock:
            evs = [self.snap["mode"], self.snap["machines"], self.snap["whoami"], self.snap["notes"],
                   self.snap["looking"], *self.actions,
                   *self.chat, self.snap["state"], *self.writing]
            return [("data: " + json.dumps(e) + "\n\n").encode() for e in evs if e]


# ---------------------------------------------------------------- inbox (monitor -> agent)
class Inbox:
    def __init__(self):
        self.cv = threading.Condition()
        self.items = []

    def put(self, item):
        with self.cv:
            self.items.append(item)
            del self.items[:-20]
            self.cv.notify_all()

    def take(self, wait):
        with self.cv:
            if not self.items:
                self.cv.wait(timeout=wait)
            out, self.items = self.items, []
            return out


# ---------------------------------------------------------------- read-only Moltbook for the monitor's feed view
class Reader:
    """Reads Moltbook for the monitor with Wispr's key. GET only; anything that writes goes through the agent."""

    def __init__(self, cfg):
        self.cfg, self.mb, self.cache = cfg, None, {}

    def client(self):
        if self.mb is None:
            sys.path.insert(0, os.path.join(HERE, "..", "agent"))
            from moltbook import Moltbook
            m = self.cfg.get("moltbook", {})
            with open(expand(m.get("key_file", "~/wispr/data/moltbook.key")), encoding="utf-8-sig") as f:
                key = f.read().strip()
            self.mb = Moltbook(key, m.get("base", "https://www.moltbook.com/api/v1"),
                               allow_other_base=m.get("allow_test_base", False))
        return self.mb

    def get(self, what, arg=None):
        k = (what, arg)
        hit = self.cache.get(k)
        if hit and time.time() - hit[0] < 30:
            return hit[1]
        mb = self.client()
        if what == "feed":
            r = mb.feed(sort=arg if arg in ("new", "hot", "top") else "new", limit=25)
        elif what == "post":
            r = mb.post(arg)
        elif what == "comments":
            r = mb.comments(arg, sort="best", limit=40)
        else:
            raise ValueError(what)
        self.cache[k] = (time.time(), r)
        if len(self.cache) > 200:
            self.cache.clear()
        return r


# ---------------------------------------------------------------- model runner
ENGINE_LABEL = {"cpu": "CPU only", "igpu": "iGPU + CPU"}
# about 1,000 tokens of plain prose: long enough to time reading, the same text every run
BENCH_PROMPT = " ".join(
    f"Note {i}: the laptop reads a page of posts, picks a few worth answering, and writes a short reply to each one. "
    f"It keeps its own notes, checks how many comments it has left today, and waits out the cooldown between them."
    for i in range(1, 26)) + "\n\nSummary:"


# ways to run the iGPU engine, least squeezed first. 16k context needs a 1.5 GB cache, and some Intel drivers
# refuse a single 1 GB block; an 8-bit cache halves it, and keeping it in RAM leaves only weights on the iGPU.
IGPU_FIT = [
    ("the full cache on the iGPU", []),
    ("an 8-bit cache on the iGPU", ["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0"]),
    ("the cache in normal RAM", ["-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0", "-nkvo"]),
]


def load_json(path):
    try:
        with open(expand(path), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_json(path, obj):
    try:
        os.makedirs(os.path.dirname(expand(path)), exist_ok=True)
        with open(expand(path), "w", encoding="utf-8") as f:
            json.dump(obj, f)
    except OSError:
        pass


class Runner:
    def __init__(self, cfg, hub):
        self.cfg, self.hub = cfg, hub
        self.proc, self.mode = None, None
        self.lock = threading.Lock()
        self.leases = 0
        self.remote, self.remote_blocked_until = None, 0   # the PC's own model while Wispr uses it: its name
        self.lines = pcline.Lines()
        self.pc_left = 0   # when the PC last said it isn't lending
        self.big_blocked_until = 0
        self.tps = 0
        self.pc = {"state": "off", "note": "not heard from yet", "gpu": 0, "ram": 0, "at": 0}
        self.loading = None
        self.before = None           # (model, name) from before a switch, until the new one has started once
        self.on_back = None          # called with (model, name) when a new model won't start and the old one returns
        self.reload_wanted = False   # a new solo model was picked; swap it in when nobody's using the model
        self.engine = None           # what the running solo model uses: "cpu" or "igpu"
        self.igpu_failed = None      # why the iGPU engine didn't start; cleared when you pick it again
        # benchmark results live next to Wispr's other data (wispr\data on the ThinkPad)
        self.bench_file = os.path.join(os.path.dirname(expand(cfg.get("agent", {}).get("state_file", "~/wispr/data/state.json"))),
                                       "bench.json")
        self.bench = load_json(self.bench_file) or {"state": "none", "results": {}}
        # how hard the iGPU engine has to squeeze to fit in the graphics memory (see IGPU_FIT); remembered
        self.fit_file = os.path.join(os.path.dirname(self.bench_file), "igpu.json")
        self.igpu_fit = int((load_json(self.fit_file) or {}).get("fit", 1))

    # ---- PC status
    def pc_status(self):
        if time.time() - self.pc["at"] > 30:
            return {"state": "off", "note": "off or asleep", "gpu": 0, "ram": 0}
        return self.pc

    def remote_possible(self):
        """The name of the model running whole on the PC, if Wispr may use it now, or None. The usual model stays
        loaded here meanwhile, so changing over takes no time either way."""
        pc = self.pc_status()
        if (self.cfg.get("big", {}).get("enabled") and pc.get("whole") and pc.get("lending") and pc["state"] == "idle"
                and time.time() >= self.remote_blocked_until):
            try:
                with urllib.request.urlopen(self.lines.url + "/health", timeout=12) as r:
                    return pc["whole"] if r.status == 200 else None
            except OSError:
                return None
        return None

    def big_possible(self):
        b = self.cfg.get("big", {})
        if self.pc_status().get("whole"):
            return False, "the PC runs the model by itself"
        if not b.get("enabled") or not os.path.exists(expand(b.get("model", ""))):
            return False, "big model not set up"
        if time.time() < self.big_blocked_until:
            return False, "big mode failed recently"
        pc = self.pc_status()
        if pc["state"] != "idle" or not pc.get("lending"):
            return False, f"PC {pc['note']}"
        if self.mode == "big" and self.proc and self.proc.poll() is None:
            return True, "PC idle"   # its helper takes one connection at a time and big mode holds it: a check would be refused
        host = self.cfg["pc"]["host"]
        for port in b.get("rpc_ports", [47052]):
            try:
                socket.create_connection((host, port), timeout=3).close()
            except OSError:
                return False, f"PC rpc-server on {port} not answering"
        return True, "PC idle"

    # ---- llama-server
    def vulkan_server(self):
        return self.cfg["llama"].get("server_vulkan", "~/wispr/llama-vulkan/llama-server.exe")

    def igpu_ready(self):
        return os.path.exists(expand(self.vulkan_server()))

    def want_engine(self):
        e = self.cfg["solo"].get("engine", "cpu")
        return "igpu" if e == "igpu" and self.igpu_ready() and not self.igpu_failed else "cpu"

    def command(self, mode, engine="cpu", fit=None):
        L, m = self.cfg["llama"], self.cfg[mode]
        exe = self.vulkan_server() if mode == "solo" and engine == "igpu" else L["server"]
        server = [sys.executable, expand(exe)] if exe.endswith(".py") else [expand(exe)]  # .py: test stand-in
        cmd = [*server, "-m", expand(m["model"]), "--host", "127.0.0.1", "--port", str(L.get("port", 8080)),
               "-c", str(m.get("ctx", L.get("ctx", 16384))), "-t", str(L.get("threads", 10)), "--jinja",
               "--reasoning-format", "deepseek"]
        if mode == "big":
            host = self.cfg["pc"]["host"]
            cmd += ["--rpc", ",".join(f"{host}:{p}" for p in m.get("rpc_ports", [47052]))]
            cmd += ["-ngl", str(self.big_layers())]
            # saved prompts may take 8 GB by default, and the ThinkPad's memory is nearly full with this model
            cmd += ["--cache-ram", "1536", "--ctx-checkpoints", "8"]
            if m.get("tensor_split"):
                cmd += ["--tensor-split", str(m["tensor_split"])]
        elif engine == "igpu":
            # MoE split: attention and the shared weights on the iGPU, the experts (most of the model) on the CPU
            cmd += ["-ngl", "99", "--n-cpu-moe", str(m.get("cpu_moe", 99))]
            cmd += IGPU_FIT[min(fit if fit is not None else self.igpu_fit, len(IGPU_FIT) - 1)][1]
        cmd += shlex.split(L.get("extra_args", "")) + shlex.split(m.get("extra_args", ""))
        return cmd

    def big_layers(self):
        return self.pc.get("layers") or self.cfg["big"].get("gpu_layers", 9)

    def healthy(self):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.cfg['llama'].get('port', 8080)}/health", timeout=3) as r:
                return r.status == 200
        except OSError:
            return False

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(20)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc, self.mode = None, None

    def start(self, mode, engine=None):
        engine = engine or (self.want_engine() if mode == "solo" else "cpu")
        if not (mode == "solo" and engine == "igpu"):
            return self._start(mode, engine)
        # Intel graphics share RAM but each driver caps how much it hands out: start from what worked last
        # time and squeeze harder (smaller cache, then cache in normal RAM) until it fits
        for fit in range(self.igpu_fit, len(IGPU_FIT)):
            if self._start(mode, engine, fit):
                if fit != self.igpu_fit:
                    self.igpu_fit = fit
                    save_json(self.fit_file, {"fit": fit, "how": IGPU_FIT[fit][0]})
                    self.hub.publish({"t": "action", "text": f"the iGPU engine fits with {IGPU_FIT[fit][0]}",
                                      "at": int(time.time() * 1000)})
                return True
            if fit + 1 < len(IGPU_FIT):
                self.hub.publish({"t": "action", "text": f"the iGPU ran out of memory; trying {IGPU_FIT[fit + 1][0]}",
                                  "at": int(time.time() * 1000)})
        return False

    def _start(self, mode, engine, fit=None):
        self.stop()
        log_path = expand(self.cfg["llama"].get("log", "~/wispr/logs/llama.log"))
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        log = open(log_path, "ab")
        how = f", {IGPU_FIT[fit][0]}" if fit is not None else ""
        log.write(f"\n==== {time.ctime()} starting {mode} ({engine}{how})\n".encode())
        cmd = self.command(mode, engine, fit)
        log.write((" ".join(shlex.quote(c) for c in cmd) + "\n").encode())
        log.flush()
        self.loading = mode
        self.announce(mode)
        env = dict(os.environ)
        libdir = os.path.dirname(expand(cmd[1] if cmd[0] == sys.executable else cmd[0]))  # llama.cpp release builds keep their .so files next to the binary
        env["LD_LIBRARY_PATH"] = libdir + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
        self.mode, self.engine = mode, (engine if mode == "solo" else "cpu")
        self.loaded_layers = self.big_layers() if mode == "big" else None
        deadline = time.time() + self.cfg[mode].get("load_timeout_s", 1800 if mode == "big" else 600)
        while time.time() < deadline:
            if self.proc.poll() is not None:
                break
            if self.healthy():
                self.loading = None
                self.announce(mode)
                return True
            time.sleep(2)
        self.loading = None
        self.stop()
        return False

    def announce(self, mode):
        if self.remote and not self.loading:
            self.hub.publish({"t": "mode", "mode": "big", "model": self.remote, "tps": self.tps, "where": "pc"})
            return
        name = self.cfg[mode].get("name", mode)
        if mode == "solo" and self.engine == "igpu":
            name += " · iGPU+CPU"
        if self.loading:
            name += " (loading)"
        self.hub.publish({"t": "mode", "mode": mode, "model": name, "tps": self.tps})

    def ensure(self, failed=False):
        """Make sure a model is up. Returns the lease answer."""
        with self.lock:
            if failed:
                self.leases = max(0, self.leases - 1)   # it hands back the one that broke
            if failed and self.remote:
                self.remote_blocked_until = time.time() + (15 if time.time() - self.pc_left < 60 else 120)
            elif failed and self.mode == "big":
                # the PC took its card back or restarted its helper: no fault, so be ready for its return
                self.big_blocked_until = time.time() + (30 if time.time() - self.pc_left < 60 else 15 * 60)
                self.stop()
            was, self.remote = self.remote, self.remote_possible()
            if self.remote:
                if not was:
                    print(time.strftime("%H:%M:%S"), f"using {self.remote} on the PC", flush=True)
                self.leases += 1
                self.announce("big")
                return {"base_url": self.lines.url, "mode": "big", "model": self.remote, "where": "pc",
                        "slots": self.pc_status().get("slots") or 1,
                        "pc": self.pc_status().get("state", "off")}
            ok, why = self.big_possible()
            want = "big" if ok else "solo"
            running = self.proc and self.proc.poll() is None and self.healthy()
            if running and self.reload_wanted and self.mode == "solo" and not self.leases:
                self.reload_wanted, running = False, False
            if running and want == self.mode == "big" and self.loaded_layers != self.big_layers() and not self.leases:
                running, why = False, "the PC lends a different amount now"
            if not (running and self.mode == want):
                print(time.strftime("%H:%M:%S"), f"loading {want} mode ({why})", flush=True)
                if want == "big":
                    why = "it didn't start (see the llama log)" if not self.start("big") else self.big_nonsense()
                    if why:
                        self.stop()
                        self.big_blocked_until = time.time() + (6 * 3600 if "nonsense" in why else 15 * 60)
                        self.hub.publish({"t": "action", "text": f"big mode: {why}; back to the usual model", "at": int(time.time() * 1000)})
                        want = "solo"
                if want == "solo" and not self.start_solo_safely():
                    raise RuntimeError("solo model failed to start; see llama.log")
            if was:
                self.announce(self.mode)
            self.leases += 1
            return {"base_url": f"http://127.0.0.1:{self.cfg['llama'].get('port', 8080)}", "mode": self.mode,
                    "model": self.cfg[self.mode].get("name", self.mode), "pc": self.pc_status().get("state", "off")}

    def big_nonsense(self):
        """Some graphics drivers make this model print "//////": try it before anyone relies on it. "" if it's fine."""
        try:
            said = llm.chat(f"http://127.0.0.1:{self.cfg['llama'].get('port', 8080)}",
                            [{"role": "user", "content": "The sky is usually blue. " * 60 + "What color is the sky, usually? One word."}],
                            think=False, max_tokens=60, temperature=0.1, timeout=300)["content"]
        except llm.LLMError as e:
            return "it answered nonsense" if "repeating" in str(e) else f"it dropped out ({str(e)[:80]})"
        return "" if "blue" in said.lower() else "it answered nonsense"

    def start_solo_safely(self):
        """Solo; if the model just picked won't start, the one from before (call with the lock held)."""
        if self._start_solo_any():
            self.before = None
            return True
        if not self.before:
            return False
        bad, (self.cfg["solo"]["model"], self.cfg["solo"]["name"]) = self.cfg["solo"]["name"], self.before
        self.before = self.igpu_failed = None  # it was the model, not the engine
        self.hub.publish({"t": "action", "text": f"{bad} didn't start (see the llama log); back to {self.cfg['solo']['name']}",
                          "at": int(time.time() * 1000)})
        if self.on_back:
            self.on_back(self.cfg["solo"]["model"], self.cfg["solo"]["name"])
        return self._start_solo_any()

    def _start_solo_any(self):
        """The engine that's picked, and if the iGPU one won't start, the plain CPU."""
        if self.start("solo"):
            return True
        if self.want_engine() == "igpu":
            self.igpu_failed = "it didn't start (see the llama log)"
            self.hub.publish({"t": "action", "text": "the iGPU engine didn't start; back on the CPU",
                              "at": int(time.time() * 1000)})
            return self.start("solo", "cpu")
        return False

    def set_engine(self, engine):
        with self.lock:
            self.cfg["solo"]["engine"] = engine
            self.igpu_failed = None
            self.reload_wanted = True
        print(time.strftime("%H:%M:%S"), f"solo engine -> {engine}", flush=True)

    # ---- benchmark: the same prompt through each engine, timed by llama-server itself
    def benchmark(self):
        if self.bench.get("state") in ("waiting", "running"):
            raise ValueError("a benchmark is already running")
        self.bench = {"state": "waiting", "results": {}, "note": "waiting for Wispr to finish what it's doing"}
        self.hub.publish({"t": "bench", **self.bench})
        threading.Thread(target=self._bench, daemon=True).start()

    def _bench_pub(self, **k):
        self.bench.update(k)
        self.hub.publish({"t": "bench", **self.bench})

    def _bench(self):
        engines = ["cpu"] + (["igpu"] if self.igpu_ready() else [])
        end = time.time() + 20 * 60
        while self.leases and time.time() < end:
            time.sleep(2)
        try:
            with self.lock:  # nobody gets the model until this is done
                if self.leases:
                    return self._bench_pub(state="error", note="Wispr stayed busy for 20 minutes; try again later")
                for e in engines:
                    label = ENGINE_LABEL[e]
                    self._bench_pub(state="running", note=f"loading the model on {label}")
                    t0 = time.time()
                    if not self.start("solo", e):
                        self.bench["results"][e] = {"error": "didn't start; see the llama log"}
                        continue
                    load = round(time.time() - t0)
                    self._bench_pub(note=f"measuring {label}")
                    try:
                        self._complete("Say hi.", 8)  # warm-up
                        t = self._complete(BENCH_PROMPT, 128).get("timings", {})
                        self.bench["results"][e] = {"read": round(t.get("prompt_per_second", 0), 1),
                                                    "write": round(t.get("predicted_per_second", 0), 1),
                                                    "load": load}
                    except (OSError, ValueError) as ex:
                        self.bench["results"][e] = {"error": str(ex)[:120]}
                self._bench_pub(note="loading the model back on the engine you picked")
                self.start_solo_safely()
            r = self.bench["results"]
            ok = {e: v for e, v in r.items() if "write" in v}
            best = max(ok, key=lambda e: ok[e]["write"] + ok[e]["read"] / 50) if ok else None
            note = (f"fastest here: {ENGINE_LABEL[best]}" if best else "neither engine ran") + \
                   ("" if self.igpu_ready() else ". The iGPU build isn't downloaded yet: press Update Wispr.")
            self._bench_pub(state="done", note=note, best=best, at=int(time.time()))
        except Exception as ex:  # noqa: BLE001
            self._bench_pub(state="error", note=f"benchmark failed: {str(ex)[:160]}")
        save_json(self.bench_file, self.bench)

    def _complete(self, prompt, n):
        body = json.dumps({"prompt": prompt, "n_predict": n, "cache_prompt": False, "ignore_eos": True,
                           "temperature": 0}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.cfg['llama'].get('port', 8080)}/completion", data=body,
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=600) as r:
            return json.loads(r.read())

    def release(self):
        with self.lock:
            self.leases = max(0, self.leases - 1)

    def switch(self, path, name):
        """Use another model for solo mode from the next time the model is idle."""
        with self.lock:
            self.before = self.before or (self.cfg["solo"]["model"], self.cfg["solo"]["name"])
            self.cfg["solo"]["model"], self.cfg["solo"]["name"] = path, name
            self.reload_wanted = True
        print(time.strftime("%H:%M:%S"), f"switching solo model to {name}", flush=True)

    def watch(self):
        """When the PC is taken back while big mode is loaded and nobody's using the model, drop to solo."""
        while True:
            time.sleep(5)
            if self.reload_wanted and not self.leases and not self.loading:
                with self.lock:
                    if self.reload_wanted and not self.leases:
                        self.reload_wanted = False
                        if self.mode == "solo" or self.proc is None:
                            threading.Thread(target=self._reload_solo, daemon=True).start()
            pc = self.pc_status()
            if self.remote and not self.leases and not (pc.get("lending") and pc["state"] == "idle"):
                self.remote = None   # the PC took it back; the usual model is still loaded here
                if self.mode:
                    self.announce(self.mode)
            if self.mode == "big" and not self.leases and not self.loading:
                ok, why = self.big_possible()
                if not ok:
                    with self.lock:
                        if self.mode == "big" and not self.leases:
                            print(time.strftime("%H:%M:%S"), f"leaving big mode ({why})", flush=True)
                            self.start("solo")


    def _reload_solo(self):
        with self.lock:
            if self.mode == "solo" and self.proc:
                print(time.strftime("%H:%M:%S"), "loading the new solo model", flush=True)
                self.start_solo_safely()


# ---------------------------------------------------------------- machine stats
class Stats:
    """ThinkPad CPU % and RAM in use. Windows (ctypes) or Linux (/proc)."""

    def __init__(self):
        self.prev = None

    def _times(self):
        if os.name == "nt":
            import ctypes
            ft = [ctypes.c_ulonglong() for _ in range(3)]  # idle, kernel (includes idle), user
            ctypes.windll.kernel32.GetSystemTimes(*[ctypes.byref(x) for x in ft])
            idle, kern, user = (x.value for x in ft)
            return idle, kern + user
        with open("/proc/stat") as f:
            v = [int(x) for x in f.readline().split()[1:]]
        return v[3] + v[4], sum(v)

    def cpu(self):
        try:
            idle, total = self._times()
        except (OSError, AttributeError, ValueError):
            return 0
        if not self.prev:
            self.prev = (idle, total)
            return 0
        di, dt = idle - self.prev[0], total - self.prev[1]
        self.prev = (idle, total)
        return max(0, min(100, round(100 * (1 - di / dt)))) if dt else 0

    @staticmethod
    def ram_gb():
        try:
            if os.name == "nt":
                import ctypes

                class MS(ctypes.Structure):
                    _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                                ("avail", ctypes.c_ulonglong), ("pt", ctypes.c_ulonglong), ("pa", ctypes.c_ulonglong),
                                ("vt", ctypes.c_ulonglong), ("va", ctypes.c_ulonglong), ("ve", ctypes.c_ulonglong)]
                m = MS(len=ctypes.sizeof(MS))
                ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
                return round((m.total - m.avail) / 2**30, 1)
            m = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":")
                    m[k] = int(v.split()[0])
            return round((m["MemTotal"] - m["MemAvailable"]) / 1048576, 1)
        except (OSError, KeyError, ValueError, AttributeError):
            return 0.0


def memory_status(url):
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/health", timeout=1) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


def machines_loop(hub, runner):
    st = Stats()
    mem_url = runner.cfg.get("memory", {}).get("url", "http://127.0.0.1:8091")
    while True:
        tp_note = ("loading " + runner.loading + " mode") if runner.loading else ("working" if runner.leases else "waiting")
        pc = runner.pc_status()
        hub.publish({"t": "machines", "tp": {"cpu": st.cpu(), "ram": st.ram_gb(), "note": tp_note},
                     "pc": {"state": pc["state"], "note": pc["note"], "gpu": pc.get("gpu", 0), "ram": pc.get("ram", 0)},
                     "mem": memory_status(mem_url)})
        time.sleep(2)


# ---------------------------------------------------------------- http
def make_handler(cfg, hub, runner, inbox, reader, config_path, dl):
    watch = woa.Watch(cfg)

    monitor = os.path.join(HERE, "..", "monitor", "index.html")
    port = int(cfg.get("coordinator", {}).get("port", 8090))
    page_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    page_origins = {f"http://{h}" for h in page_hosts}
    pc_ips = {"t": 0, "ips": set()}

    def from_pc(ip):
        if time.time() - pc_ips["t"] > 60:
            try:
                pc_ips["ips"] = {a[4][0] for a in socket.getaddrinfo(cfg["pc"]["host"], None)}
            except OSError:
                pc_ips["ips"] = set()
            pc_ips["t"] = time.time()
        return ip in pc_ips["ips"] or ip in cfg["pc"].get("extra_ips", [])

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _json(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                raise ValueError("too big")
            return json.loads(self.rfile.read(n) or b"{}")

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                with open(monitor, "rb") as f:
                    b = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(b)
            elif path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q = hub.replay()
                with hub.lock:
                    hub.clients.append(q)
                try:
                    last = time.time()
                    while True:
                        if q:
                            chunk = b"".join(q[:200])
                            del q[:200]
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            last = time.time()
                        elif time.time() - last > 15:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                            last = time.time()
                        else:
                            time.sleep(0.05)
                except OSError:
                    pass
                finally:
                    with hub.lock:
                        if q in hub.clients:
                            hub.clients.remove(q)
            elif path == "/inbox" and self._local():
                q = dict(x.split("=", 1) for x in (self.path.split("?", 1) + [""])[1].split("&") if "=" in x)
                self._json(200, {"items": inbox.take(min(float(q.get("wait", 20)), 25))})
            elif path.startswith("/ui/") and self._page():
                self._ui_get(path)
            elif path.startswith("/mb/") and self._page():
                q = dict(x.split("=", 1) for x in (self.path.split("?", 1) + [""])[1].split("&") if "=" in x)
                try:
                    self._json(200, reader.get(path[4:], q.get("id") or q.get("sort")))
                except Exception as e:  # noqa: BLE001 - report any failure to the page
                    self._json(502, {"error": str(e)[:200]})
            elif path == "/health":
                self._json(200, {"mode": "big" if runner.remote else runner.mode, "loading": runner.loading, "leases": runner.leases,
                                 "pc": runner.pc_status()})
            else:
                self._json(404, {"error": "not found"})

        def _local(self):
            return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

        def _page(self, post=False):
            """Only the monitor page on this machine. Other websites open in a browser here can send requests
            to 127.0.0.1 too; they fail the Host/Origin checks, and can't add the X-Wispr header without
            a CORS preflight this server never approves."""
            if not self._local() or self.headers.get("Host", "") not in page_hosts:
                return False
            origin = self.headers.get("Origin")
            if origin and origin not in page_origins:
                return False
            return not post or self.headers.get("X-Wispr") == "1"

        def _query(self):
            raw = (self.path.split("?", 1) + [""])[1]
            return {k: urllib.parse.unquote_plus(v) for k, v in (x.split("=", 1) for x in raw.split("&") if "=" in x)}

        def _ui_get(self, path):
            q = self._query()
            try:
                if path == "/ui/settings":
                    return self._json(200, control.read_settings(config_path))
                if path == "/ui/drafts":
                    return self._json(200, {"drafts": control.drafts(cfg)})
                if path == "/ui/logs":
                    return self._json(200, {"text": control.tail(q.get("name", "agent"))})
                if path == "/ui/models":
                    return self._json(200, {"local": models.local(cfg.get("solo", {}).get("model")),
                                            "current": cfg.get("solo", {}).get("name"), "download": dl.status(),
                                            "big": models.big_offer(cfg.get("big", {})),
                                            "big_file": os.path.basename(cfg.get("big", {}).get("model", "")),
                                            "pick": models.pick(cfg.get("solo", {}).get("model")),
                                            "switching": runner.reload_wanted})
                if path == "/ui/engine":
                    return self._json(200, {"picked": cfg["solo"].get("engine", "cpu"), "running": runner.engine,
                                            "igpu_ready": runner.igpu_ready(), "igpu_failed": runner.igpu_failed,
                                            "bench": runner.bench})
                if path == "/ui/models/search":
                    return self._json(200, {"results": models.search(q.get("q", ""))})
                if path == "/ui/models/files":
                    return self._json(200, {"files": models.files(q.get("repo", ""))})
                if path == "/ui/world":  # one agent's turns and plan, the group, plus the public map and news
                    out = woa.view(cfg, int(q.get("who", 0)))
                    try:
                        out["map"], out["news"] = watch.snapshot(), watch.news()
                    except woa.WorldError as e:
                        out["error"] = str(e)
                    return self._json(200, out)
                if path == "/ui/world/past":
                    return self._json(200, watch.snapshot(max(0, int(q.get("tick", 0)))))
                if path == "/ui/netcheck":
                    try:
                        client = reader.client()
                    except Exception:  # noqa: BLE001  no key yet: still check the network
                        client = None
                    return self._json(200, netcheck.diagnose(client))
                if path == "/ui/status":
                    st = {"version": control.version(), "mode": "big" if runner.remote else runner.mode, "loading": runner.loading,
                          "memory": memory_status(cfg.get("memory", {}).get("url", "http://127.0.0.1:8091"))}
                    if q.get("moltbook"):
                        try:
                            me = reader.client().me() or {}
                            a = me.get("agent", me)
                            st["moltbook"] = f"connected as {a.get('name', '?')}, karma {a.get('karma', '?')}"
                        except Exception as e:  # noqa: BLE001
                            st["moltbook"] = f"problem: {str(e)[:160]}"
                    return self._json(200, st)
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"error": str(e)[:300]})
            self._json(404, {"error": "not found"})

        def do_POST(self):
            path, ip = self.path.split("?")[0], self.client_address[0]
            local = self._local()
            try:
                body = self._body()
            except ValueError:
                return self._json(400, {"error": "bad json"})
            if path == "/emit" and local:
                for e in body if isinstance(body, list) else [body]:
                    if not isinstance(e, dict):
                        continue
                    if e.get("t") == "tps":
                        runner.tps = e.get("tps", 0)
                        if runner.mode or runner.remote:
                            runner.announce(runner.mode)
                    elif e.get("t") == "mode":
                        continue  # the coordinator owns mode events
                    else:
                        hub.publish(e)
                self._json(200, {"ok": True})
            elif path == "/lease" and local:
                try:
                    self._json(200, runner.ensure(failed=bool(body.get("failed"))))
                except RuntimeError as e:
                    self._json(503, {"error": str(e)})
            elif path == "/ui/settings" and self._page(post=True):
                try:
                    changed = control.write_settings(config_path, body if isinstance(body, dict) else {})
                except (ValueError, OSError, tomllib.TOMLDecodeError) as e:
                    return self._json(400, {"error": str(e)[:300]})
                inbox.put({"kind": "reload", "changed": changed})
                if "solo.engine" in changed:
                    runner.set_engine(changed["solo.engine"])
                    hub.publish({"t": "action", "text": f"switching to {ENGINE_LABEL[changed['solo.engine']]} when it's free",
                                 "at": int(time.time() * 1000)})
                if "big.enabled" in changed:
                    cfg.setdefault("big", {})["enabled"] = changed["big.enabled"]
                self._json(200, {"ok": True, "changed": changed})
            elif path.startswith("/ui/models/") and self._page(post=True):
                try:
                    if path == "/ui/models/download":
                        dl.start(str(body.get("repo", "")), str(body.get("file", "")))
                        return self._json(200, {"ok": True})
                    if path == "/ui/models/pick":  # download the suggested model if needed, then switch to it
                        dl.start(models.PICK["repo"], models.PICK["file"], then=dl.use)
                        return self._json(200, {"ok": True})
                    if path == "/ui/models/big":
                        dl.start(models.BIG["repo"], models.BIG["file"])
                        return self._json(200, {"ok": True})
                    if path == "/ui/models/cancel":
                        dl.cancel()
                        return self._json(200, {"ok": True})
                    if path == "/ui/models/use":
                        f = str(body.get("file", ""))
                        if f not in {m["file"] for m in models.local(None)}:
                            raise ValueError("that model isn't downloaded")
                        return self._json(200, {"ok": True, "name": dl.use(f)})
                except (ValueError, OSError) as e:
                    return self._json(400, {"error": str(e)[:300]})
                self._json(404, {"error": "not found"})
            elif path == "/ui/world/open" and self._page(post=True):  # the kiosk can't open other sites itself
                who = body.get("who")
                url = woa.page(cfg, str(body.get("page", "")), who if type(who) is int and who in woa.SLOTS else 0)
                if not url:
                    return self._json(400, {"error": "unknown page"})
                webbrowser.open(url)
                self._json(200, {"ok": True})
            elif path == "/ui/world/join" and self._page(post=True):
                try:
                    joined, trouble = woa.join_group(cfg, body.get("code"), body.get("members"))
                except (ValueError, OSError) as e:
                    return self._json(400, {"error": str(e)[:300]})
                inbox.put({"kind": "world"})  # even after trouble: a code can renew the key of somebody already here
                if not joined:
                    return self._json(400, {"error": "; ".join(trouble)[:300]})
                self._json(200, {"ok": True, "joined": joined, "trouble": trouble})
            elif path == "/ui/world/rest" and self._page(post=True):
                who = body.get("who")
                if type(who) is not int or who not in woa.SLOTS:
                    return self._json(400, {"error": "unknown agent"})
                inbox.put({"kind": "world_rest", "slot": who, "on": bool(body.get("on"))})
                self._json(200, {"ok": True})
            elif path == "/ui/action" and self._page(post=True):
                act = body.get("do")
                try:
                    if act == "bench":
                        runner.benchmark()
                        msg = "Benchmark started. Wispr pauses for a few minutes while it runs."
                    elif act == "check":
                        inbox.put({"kind": "check"})
                        msg = "Wispr will look at Moltbook now."
                    else:
                        msg = control.run(act)
                except (ValueError, RuntimeError, OSError) as e:
                    return self._json(400, {"error": str(e)[:300]})
                hub.publish({"t": "action", "text": f"you pressed {act}", "at": int(time.time() * 1000)})
                self._json(200, {"ok": True, "message": msg})
            elif path == "/chat" and self._page(post=True):  # only from the ThinkPad's own screen
                text = str(body.get("text", "")).strip()[:1000]
                if text:
                    hub.publish({"t": "chat", "who": "you", "text": text, "at": int(time.time() * 1000)})
                    inbox.put({"kind": "chat", "text": text})
                self._json(200, {"ok": True})
            elif path == "/do" and self._page(post=True):     # buttons in the feed view
                kind, pid = body.get("kind"), str(body.get("post_id", ""))[:80]
                if kind in ("reply", "upvote", "check", "post", "forget_notes", "stop") and (pid or kind not in ("reply", "upvote")):
                    inbox.put({"kind": kind, "post_id": pid, "title": str(body.get("title", ""))[:200]})
                    self._json(200, {"ok": True})
                else:
                    self._json(400, {"error": "unknown request"})
            elif path == "/release" and local:
                runner.release()
                self._json(200, {"ok": True})
            elif path == "/pc/line" and (from_pc(ip) or local):
                self.connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: wispr\r\n\r\n")
                self.close_connection = True
                runner.lines.offer(self.connection)
            elif path == "/pc" and (from_pc(ip) or local):
                s = {k: body.get(k) for k in ("state", "note", "gpu", "ram", "lending")}
                s["state"] = s["state"] if s["state"] in ("idle", "busy", "gaming") else "busy"
                s["note"] = str(s["note"] or s["state"])[:60]
                s["gpu"], s["ram"] = float(s["gpu"] or 0), float(s["ram"] or 0)
                n = body.get("layers")   # how much of its graphics card the PC lends (its settings window)
                s["layers"] = n if type(n) is int and 1 <= n <= 40 else None
                w = body.get("whole")    # it runs the whole model itself
                s["whole"] = w[:60] if isinstance(w, str) else None
                n = body.get("slots")    # how many answers it can write at the same time
                s["slots"] = n if type(n) is int and 1 <= n <= 8 else 1
                s["at"] = time.time()
                runner.pc = s
                if not s["lending"]:
                    runner.pc_left = time.time()
                self._json(200, {"ok": True, "mode": "big" if runner.remote else runner.mode})
            else:
                self._json(403, {"error": "not allowed"})

    return H


def log_to_file(name):
    """Under pythonw (no console) print() would fail; write to a log file instead."""
    if sys.stdout is None or os.environ.get("WISPR_LOG"):
        d = os.path.join(os.path.expanduser("~"), "wispr", "logs")
        os.makedirs(d, exist_ok=True)
        sys.stdout = sys.stderr = open(os.path.join(d, name + ".log"), "a", buffering=1, encoding="utf-8")


def main():
    log_to_file("coordinator")
    ap = argparse.ArgumentParser(description="Wispr coordinator")
    ap.add_argument("--config", default=os.path.join(HERE, "..", "config.toml"))
    ap.add_argument("--preload", action="store_true", help="load the solo model at start")
    args = ap.parse_args()
    with open(args.config, encoding="utf-8-sig") as f:  # tolerate the BOM Windows PowerShell adds
        cfg = tomllib.loads(f.read())
    c = cfg.setdefault("coordinator", {})
    hub = Hub()
    runner = Runner(cfg, hub)
    inbox, reader = Inbox(), Reader(cfg)
    threading.Thread(target=machines_loop, args=(hub, runner), daemon=True).start()
    threading.Thread(target=runner.watch, daemon=True).start()
    if args.preload:
        threading.Thread(target=lambda: (runner.ensure(), runner.release()), daemon=True).start()
    host, port = c.get("host", "0.0.0.0"), int(c.get("port", 8090))
    dl = models.Downloader(hub.publish)
    runner.on_back = lambda path, name: control.set_solo_model(args.config, path, name)

    def use_model(file):
        rel, name = "~/wispr/models/" + file, models.nice_name(file)
        control.set_solo_model(args.config, rel, name)
        runner.switch(rel, name)
        hub.publish({"t": "action", "text": f"switching to {name} when it's free", "at": int(time.time() * 1000)})
        return name

    dl.use = use_model
    srv = ThreadingHTTPServer((host, port), make_handler(cfg, hub, runner, inbox, reader, os.path.abspath(args.config), dl))
    srv.daemon_threads = True
    print(f"coordinator on http://{host}:{port}", flush=True)
    try:
        srv.serve_forever()
    finally:
        runner.stop()


if __name__ == "__main__":
    sys.exit(main())
