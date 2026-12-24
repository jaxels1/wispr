"""Runs the whole big model on this PC, straight from its SSD, and lends it to the ThinkPad.

llama.cpp keeps the model file on the drive, the shared weights and the most used experts on the graphics card, and
reads the rest when it's needed. The server listens on this PC only. The app opens the connections to the ThinkPad
(which asks for work over them), so nothing here has to accept connections from the network.
"""
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

NAME = "Qwen4-35B-A3B"
FILE = "Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
LEND = (4, 5, 6)                       # graphics memory it may use, in GB
FIXED = 3760                           # MiB of that for everything but the cache of the most used experts
MOST = 1100                            # MiB of that cache. More is hardly faster, and leaves no room for what you open later
SPARE = 600                            # MiB to leave free. If it doesn't all fit on the card, reading takes 3 times as long
SPILLED = 1000                         # MiB of it outside the card: another program pushed it out. Normal is about 300
BLOCKS = str(256 << 20)                # on a crowded card Windows puts a big block in slow memory, but finds room for small ones
NO_LIMIT = str(2**64 - 1)              # lets llama.cpp use its reading memory as extra cache while it writes
SLOTS = 5                              # answers it writes at the same time
LINES = 8                              # connections kept open to the ThinkPad


def pump(a, b):
    """Copy a -> b until a ends, then tell b."""
    try:
        while True:
            d = a.recv(65536)
            if not d:
                break
            b.sendall(d)
    except OSError:
        pass
    try:
        b.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def join(outside, inside):
    """Connect two sockets: whichever side ends first ends both. outside asks, inside answers."""
    for s in (outside, inside):
        s.settimeout(None)
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):
            s.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 10000, 3000))   # notice a dead network within half a minute

    def ask():
        pump(outside, inside)
        try:
            inside.shutdown(socket.SHUT_RDWR)   # the asker left: stop the answer too
        except OSError:
            pass
    t = threading.Thread(target=ask, daemon=True)
    t.start()
    pump(inside, outside)
    try:
        outside.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    t.join(5)
    outside.close()
    inside.close()


def limit_memory(proc, gb):
    """Hard cap on the RAM it holds. The model file stays in Windows' cache, which other programs can take back."""
    if sys.platform != "win32":
        return
    k = ctypes.WinDLL("kernel32")
    k.SetProcessWorkingSetSizeEx.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_ulong]
    if not k.SetProcessWorkingSetSizeEx(int(proc._handle), 200 << 20, int(gb * 2**30), 0x4 | 0x2):
        print(time.ctime(), "couldn't limit the model's memory", flush=True)


class Whole:
    """The model server. Call want() every few seconds; .ready says whether the ThinkPad may use it."""

    def __init__(self, cfg, folder, tie, expand):
        self.cfg, self.folder, self.tie, self.expand = cfg, folder, tie, expand
        self.proc, self.gb, self.ready, self.note, self.retry_at, self.fails = None, None, False, "", 0, 0
        self.busy, self.others, self.out_since, self.moved_at = 0, 0, None, -9999   # others: MiB of the card other programs use
        self.pause, self.tight = 900, False   # seconds between tries; small blocks
        self.lock = threading.Lock()

    def model(self):
        return self.expand(self.cfg.get("model") or os.path.join(self.folder, "models", FILE))

    def available(self):
        m = self.model()
        return os.path.exists(m) and os.path.exists(m.replace("-00001-of-", "-00002-of-"))

    @property
    def port(self):
        return self.cfg.get("model_port", 47060)

    def room(self, gb):
        """MiB for the most used experts: what's allowed, or less if other programs already use the card."""
        return max(300, min(gb * 1024 - FIXED, self.card() - self.others - SPARE - FIXED, 700 if self.tight else MOST))

    def card(self):
        """MiB on the graphics card. (Its "free" number doesn't count other programs.)"""
        exe = os.path.join(self.expand(self.cfg["llama_dir"]), "llama-server.exe")
        try:
            out = subprocess.run([exe, "--list-devices"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                                 creationflags=0x08000000 if sys.platform == "win32" else 0)
            return int(re.search(re.escape(self.device()) + r":.*\((\d+) MiB,", out.stdout + out.stderr)[1])
        except (OSError, subprocess.TimeoutExpired, TypeError):
            return 8176

    def pushed_out(self, shared):
        """Another program took the card, and Windows moved part of the model off it. Windows doesn't move it back when that
        program is done, and it stays several times slower. True when it's time to load it again: there's room for it now,
        and it's not answering (or it has been this slow for 3 minutes). If that didn't help,
        it's loaded a little smaller and in small blocks right away, and after that it waits longer each time."""
        now = time.monotonic()
        if not self.ready or shared < SPILLED:
            self.out_since = None
            if self.ready and now - self.moved_at > 900:
                self.pause = 900   # it stayed on the card
            return False
        self.out_since = self.out_since or now
        slow = now - self.out_since
        if slow < 30 or (self.busy and slow < 180):
            return False
        soon = now - self.moved_at < self.pause
        if soon and self.tight:
            return False
        if self.card() - self.others - SPARE - FIXED < 300:
            return False
        if soon:
            self.tight = True
        elif now - self.moved_at < 2 * self.pause:
            self.pause = min(2 * self.pause, 3600)   # pushed out again right after the last time
        self.moved_at, self.out_since = now, None
        return True

    def device(self):
        return self.cfg["servers"][0].get("device") or "Vulkan0"

    def command(self, cache):
        exe = os.path.join(self.expand(self.cfg["llama_dir"]), self.cfg.get("server_exe", "llama-server.exe"))
        return [*([sys.executable] if exe.endswith(".py") else []), exe, "-m", self.model(), "--host", "127.0.0.1",
                "--port", str(self.port), "-c", "20480", "-np", str(SLOTS), "--kv-unified", "--jinja", "--reasoning-format", "deepseek",
                "-dev", self.device(), "-ngl", "99", "-cmoe", "-ctk", "q8_0", "-ctv", "q8_0",
                "--moe-cache-mib", str(cache), "-b", "4096", "-ub", "2048",
                "--load-mode", "mmap", "--lazy-mode", "on", "-ot", "per_layer_token_embd=CPU", "--no-repack", "--no-warmup",
                "--cache-ram", "1536", "--ctx-checkpoints", "8"]   # each agent's rules stay read between its turns

    def pids(self):
        return {self.proc.pid} if self.proc and self.proc.poll() is None else set()

    def want(self, on, gb, shared=0, others=0):
        """Start, stop or restart it as needed. Returns a few words when it's not ready, or "".
        shared = MiB of it that isn't on the card; others = MiB of the card that other programs use."""
        self.others = others
        if self.proc and self.proc.poll() is not None:
            self.fails += 1
            self.retry_at = time.time() + min(30 * 2**self.fails, 1800)
            print(time.ctime(), f"{NAME} stopped by itself (code {self.proc.returncode}); see model.log", flush=True)
            self.stop()
        if not on or (self.proc and self.gb != gb):
            self.stop()
        if not on:
            self.tight = False
            return ""
        if self.proc and self.pushed_out(shared):
            print(time.ctime(), f"part of {NAME} isn't on the graphics card; loading it again" + (" in small blocks" if self.tight else ""), flush=True)
            self.stop()
        if not self.proc:
            if time.time() < self.retry_at:
                return self.note or f"{NAME} failed, trying again soon"
            cmd = self.command(self.room(gb))
            path = os.path.join(self.folder, "model.log")
            log = open(path, "wb" if os.path.exists(path) and os.path.getsize(path) > 5_000_000 else "ab")
            log.write(f"\n==== {time.ctime()} {' '.join(cmd)}\n".encode())
            log.flush()
            env = {**os.environ, **{f"GGML_VK_{k}": BLOCKS if self.tight else NO_LIMIT for k in ("FORCE_MAX_ALLOCATION_SIZE", "FORCE_MAX_BUFFER_SIZE", "SUBALLOCATION_BLOCK_SIZE")}}
            self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env,
                                         creationflags=0x08000000 | 0x4000 if sys.platform == "win32" else 0)   # no window, low priority
            log.close()
            self.tie(self.proc)
            limit_memory(self.proc, self.cfg.get("model_ram_gb", 3))
            self.gb, self.note = gb, ""
            threading.Thread(target=self.check, args=(self.proc,), daemon=True).start()
        if self.out_since and time.monotonic() - self.out_since > 30:
            return "slow, another program took the graphics card"
        return "" if self.ready else f"loading {NAME}"

    def stop(self):
        self.ready, self.out_since = False, None
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.kill()
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                pass

    def check(self, proc):
        """Wait until it's loaded, then ask it something simple: some graphics drivers make this model talk nonsense."""
        base, end = f"http://127.0.0.1:{self.port}", time.time() + 600
        while proc is self.proc and proc.poll() is None and time.time() < end:
            try:
                urllib.request.urlopen(base + "/health", timeout=3).close()
                break
            except OSError:
                time.sleep(1)
        said = ""
        try:
            body = {"messages": [{"role": "user", "content": "The sky is usually blue. " * 60 + "What color is the sky, usually? One word."}],
                    "max_tokens": 40, "temperature": 0.1, "chat_template_kwargs": {"enable_thinking": False}}
            req = urllib.request.Request(base + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=300) as r:
                said = json.load(r)["choices"][0]["message"]["content"] or ""
        except (OSError, ValueError, KeyError) as e:
            print(time.ctime(), f"{NAME} didn't answer: {e!r}", flush=True)
        if proc is not self.proc:
            return   # stopped meanwhile
        if "blue" in said.lower():
            self.ready, self.fails = True, 0
            print(time.ctime(), f"{NAME} is ready", flush=True)
        else:
            self.fails += 1
            self.retry_at = time.time() + (6 * 3600 if said else min(60 * 2**self.fails, 1800))
            self.note = f"{NAME} answered nonsense" if said else f"{NAME} didn't answer"
            print(time.ctime(), self.note, repr(said[:80]), flush=True)
            self.stop()

    # ---- the lines to the ThinkPad
    def keep_lines(self):
        for _ in range(LINES):
            threading.Thread(target=self._line, daemon=True).start()

    def _line(self):
        while True:
            if not self.ready:
                time.sleep(0.5)
                continue
            try:
                worked = self._serve_one()
            except OSError:
                worked = False
            if not worked:
                time.sleep(5)   # the ThinkPad is off, or its Wispr is older than this

    def _serve_one(self):
        """Offer one connection, wait for the ThinkPad to use it, then join it to the model. True if it was fine."""
        u = urllib.parse.urlsplit(self.cfg["coordinator"])
        s = socket.create_connection((u.hostname, u.port or 8090), timeout=5)
        try:
            s.sendall(f"POST /pc/line HTTP/1.1\r\nHost: {u.hostname}\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{{}}".encode())
            head = b""
            while b"\r\n\r\n" not in head:
                d = s.recv(1)   # one at a time, so nothing after the header is swallowed
                if not d or len(head) > 4000:
                    return False
                head += d
            if b" 101 " not in head.split(b"\r\n", 1)[0]:
                return False
            s.settimeout(1)
            end = time.time() + 60   # then a fresh one, in case the network forgot this one
            while time.time() < end and self.ready:
                try:
                    if s.recv(1) != b"G":
                        return True
                except TimeoutError:
                    continue
                inside = socket.create_connection(("127.0.0.1", self.port), timeout=5)
                s.sendall(b"K")
                with self.lock:
                    self.busy += 1
                try:
                    join(s, inside)
                finally:
                    with self.lock:
                        self.busy -= 1
                return True
            return True
        finally:
            s.close()
