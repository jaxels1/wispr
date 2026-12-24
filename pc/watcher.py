"""Wispr PC watcher. Runs on the main (Windows) PC in your login session. Standard library only.

Lends this PC to Wispr only while you're away:
- idle:   no keyboard/mouse for `idle_minutes`, no game running, the GPU not busy with anything else
          -> starts the rpc-servers so the ThinkPad can run the big model across both machines
- busy / gaming: the moment you touch the PC or a game starts -> kills the rpc-servers at once
Reports what it's doing to the coordinator on the ThinkPad every few seconds.

It lives in the tray. Its settings window is a page on 127.0.0.1 only, and changes land in watcher.toml.
    pythonw watcher.py watcher.toml          start quietly (at sign-in)
    pythonw watcher.py watcher.toml --open   start, or if it's already running just show the window
"""
import csv
import ctypes
import ctypes.wintypes as wt
import http.client
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tray  # noqa: E402
import whole  # noqa: E402

NO_WINDOW = 0x08000000


def expand(p):
    return os.path.expanduser(os.path.expandvars(p))


# ---------------------------------------------------------------- what is the user doing
class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def idle_seconds():
    li = LASTINPUTINFO(cbSize=ctypes.sizeof(LASTINPUTINFO))
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li))
    return ((ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]


def foreground_fullscreen():
    """(True, exe) if the foreground window covers its whole monitor, the usual sign of a game. An ordinary app that's
    just maximized doesn't count (with the taskbar hidden it covers everything too)."""
    u = ctypes.windll.user32
    hwnd = u.GetForegroundWindow()
    if not hwnd:
        return False, ""
    r = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    u.GetMonitorInfoW(u.MonitorFromWindow(hwnd, 2), ctypes.byref(mi))
    m = mi.rcMonitor
    full = not u.IsZoomed(hwnd) and r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
    pid = wt.DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return full, exe_of(pid.value)


def exe_of(pid):
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(520), wt.DWORD(520)
        if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        k.CloseHandle(h)


def processes():
    """{exe name: [(pid, mem_kb)]}"""
    out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True,
                         creationflags=NO_WINDOW, errors="replace").stdout
    procs = {}
    for row in csv.reader(io.StringIO(out)):
        if len(row) >= 5:
            mem = int("".join(c for c in row[4] if c.isdigit()) or 0)
            procs.setdefault(row[0].lower(), []).append((int(row[1]), mem))
    return procs


def gpu_counters():
    """(3D utilization % per pid, dedicated GPU memory bytes per pid, shared ones per pid, bytes of the card in use).
    Some programs report far more than they have, so only the card's own total says how full it is."""
    out = subprocess.run(["typeperf", r"\GPU Engine(*engtype_3D)\Utilization Percentage",
                          r"\GPU Process Memory(*)\Dedicated Usage", r"\GPU Process Memory(*)\Shared Usage",
                          r"\GPU Adapter Memory(*)\Dedicated Usage", "-sc", "1"],
                         capture_output=True, text=True, creationflags=NO_WINDOW, errors="replace").stdout
    rows = [r for r in csv.reader(io.StringIO(out)) if len(r) > 1]
    util, mem, shared, used = {}, {}, {}, 0
    if len(rows) < 2:
        return util, mem, shared, used
    head, vals = rows[0], rows[1]
    for name, v in zip(head[1:], vals[1:]):
        try:
            x = float(v)
        except ValueError:
            continue
        pid = name.split("pid_")[1].split("_")[0] if "pid_" in name else None
        if not pid:
            if "Adapter" in name:
                used = max(used, x)
            continue
        pid = int(pid)
        if "Utilization" in name:
            util[pid] = util.get(pid, 0) + x
        elif "Dedicated" in name:
            mem[pid] = mem.get(pid, 0) + x
        elif "Shared" in name:
            shared[pid] = shared.get(pid, 0) + x
    return util, mem, shared, used


# ---------------------------------------------------------------- the rpc-servers
def tie_to_us():
    """A Windows job that ends the rpc-servers with this app, even if it crashes, so none keeps the graphics card."""
    k = ctypes.WinDLL("kernel32")
    k.CreateJobObjectW.restype = wt.HANDLE
    k.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD]
    k.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    job = k.CreateJobObjectW(None, None)
    info = (ctypes.c_byte * 144)()                      # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, 64-bit
    ctypes.c_uint32.from_buffer(info, 16).value = 0x2000  # LimitFlags = KILL_ON_JOB_CLOSE
    k.SetInformationJobObject(job, 9, info, 144)
    return lambda p: k.AssignProcessToJobObject(job, int(p._handle))


class Lender:
    def __init__(self, cfg):
        self.cfg = cfg
        self.procs = []
        self.tie = tie_to_us()

    def running(self):
        self.procs = [p for p in self.procs if p.poll() is None]
        return bool(self.procs)

    def pids(self):
        return {p.pid for p in self.procs if p.poll() is None}

    def start(self):
        exe = os.path.join(expand(self.cfg["llama_dir"]), self.cfg.get("rpc_exe", "ggml-rpc-server.exe"))
        log = open(os.path.join(expand(self.cfg.get("log_dir", HERE)), "rpc-server.log"), "ab")
        for s in self.cfg["servers"]:
            cmd = [*([sys.executable] if exe.endswith(".py") else []), exe, "-H", self.cfg.get("bind", "0.0.0.0"), "-p", str(s["port"])]
            if s.get("device"):
                cmd += ["-d", s["device"]]
            if self.cfg.get("cache", True):
                cmd += ["-c"]
            cmd += s.get("extra_args", [])
            log.write(f"\n==== {time.ctime()} {' '.join(cmd)}\n".encode())
            log.flush()
            self.procs.append(subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                               creationflags=NO_WINDOW, cwd=expand(self.cfg["llama_dir"])))
            self.tie(self.procs[-1])

    def stop(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()  # immediate: the game gets the GPU back now
        for p in self.procs:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                pass
        self.procs = []


def report(url, status):
    """Tell the ThinkPad. Returns "" or what went wrong."""
    try:
        req = urllib.request.Request(url.rstrip("/") + "/pc", data=json.dumps(status).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=4).close()
        return ""
    except urllib.error.HTTPError as e:
        return "it doesn't accept this PC; run link-pc.ps1 there with this PC's address" if e.code == 403 else f"error {e.code}"
    except OSError:
        return "no answer; is it on, and on the same Wi-Fi?"


def find(url):
    """The router may give the ThinkPad a new address. Look for Wispr on the home network the old one was on.
    Returns its address, or "" if it isn't there, there's more than one, or this PC is on another network."""
    u = urllib.parse.urlsplit(url)
    host, port = u.hostname or "", u.port or 8090
    if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
        return ""
    net = host.rsplit(".", 1)[0] + "."
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((host, port))   # sends nothing, only picks the network
            if not s.getsockname()[0].startswith(net):
                return ""
    except OSError:
        return ""

    def wispr(ip):
        try:
            socket.create_connection((ip, port), timeout=1.5).close()
            with urllib.request.urlopen(f"http://{ip}:{port}/health", timeout=4) as r:
                d = json.loads(r.read(20000))
            return isinstance(d, dict) and {"mode", "loading", "leases", "pc"} <= d.keys()
        except (OSError, ValueError, http.client.HTTPException):
            return False
    ips = [f"{net}{i}" for i in range(1, 255)]
    with ThreadPoolExecutor(64) as pool:
        found = [ip for ip, yes in zip(ips, pool.map(wispr, ips)) if yes]
    return found[0] if len(found) == 1 else ""


def keep_awake(on):
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


# ---------------------------------------------------------------- settings
DEFAULTS = {"lend": True, "while_using": False, "idle_minutes": 10, "hours_from": "", "hours_to": "", "lend_gb": 5,
            "gpu_busy_percent": 35, "keep_awake_while_lending": False, "games": []}
LAYERS = {3: 5, 4: 7, 5: 9, 6: 10}   # graphics memory to lend (GB) -> how many of the model's 40 layers fit in it


def clean(changes):
    """Settings from the window, checked. Raises ValueError with something you can read."""
    out = {}
    for key, v in changes.items():
        if key in ("lend", "while_using", "keep_awake_while_lending"):
            if not isinstance(v, bool):
                raise ValueError("that should be on or off")
        elif key in ("idle_minutes", "gpu_busy_percent"):
            low, high = (1, 240) if key == "idle_minutes" else (5, 100)
            if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
                raise ValueError(f"pick a whole number from {low} to {high}")
        elif key == "lend_gb":
            if v not in whole.LEND:
                raise ValueError("pick 4, 5 or 6 GB")
        elif key in ("hours_from", "hours_to"):
            if not isinstance(v, str) or not re.fullmatch(r"(([01]\d|2[0-3]):[0-5]\d)?", v):
                raise ValueError("use a time like 22:00")
        elif key == "games":
            if not isinstance(v, list) or len(v) > 200:
                raise ValueError("that isn't a list of games")
            v = sorted({str(g).strip().lower() for g in v})
            if not all(re.fullmatch(r"[^\\/:*?\"<>|\x00-\x1f]{1,80}\.exe", g) for g in v):
                raise ValueError("use the program's file name, like cs2.exe")
        elif key == "thinkpad":
            if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}", v.strip()):
                raise ValueError("that doesn't look like an address")
            key, v = "coordinator", f"http://{v.strip()}:8090"
        else:
            raise ValueError(f"unknown setting {key}")
        out[key] = v
    return out


def to_toml(cfg):
    def val(v):
        return json.dumps(v, ensure_ascii=False).replace("\x7f", "\\u007f")   # same spelling as TOML for these types
    lines = ["# Wispr on this PC. The app's settings window writes this file."]
    lines += [f"{k} = {val(v)}" for k, v in cfg.items() if k != "servers"]
    for s in cfg["servers"]:
        lines += ["", "[[servers]]"] + [f"{k} = {val(v)}" for k, v in s.items()]
    return "\n".join(lines) + "\n"


def in_hours(now, start, end):
    """now, start, end as "HH:MM"; the window may run past midnight. Empty = any time."""
    if not start or not end or start == end:
        return True
    return start <= now < end if start < end else now >= start or now < end


def decide(cfg, idle, game, gpu_busy, now, paused, full=False):
    """(state, note, lend) for the ThinkPad and the window. full = the Full power button: nothing here stops it."""
    need = cfg["idle_minutes"] * 60
    if full:
        return "idle", "full power", True
    if game:
        return "gaming", f"{os.path.splitext(game)[0]}, left alone", False
    away = idle >= need
    if gpu_busy:
        return "busy", "GPU busy, left alone", False
    if not away and not cfg["while_using"]:
        return "busy", "in use, left alone", False
    state, note = "idle", f"idle {int(idle // 60)} min" if away else "in use, sharing"
    if not cfg["lend"]:
        return state, note + ", helping is off", False
    if paused:
        return state, note + ", paused", False
    if not in_hours(now, cfg["hours_from"], cfg["hours_to"]):
        return state, note + ", outside its hours", False
    return state, note, True


def boot_time():
    k = ctypes.WinDLL("kernel32")
    k.GetTickCount64.restype = ctypes.c_uint64
    return time.time() - k.GetTickCount64() / 1000


def startup_folder():
    if os.environ.get("WISPR_STARTUP"):   # tests
        return os.environ["WISPR_STARTUP"]
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 7, None, 0, buf)
    return buf.value


class App:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        with open(path, encoding="utf-8-sig") as f:  # tolerate the BOM Windows PowerShell adds
            self.cfg = {**DEFAULTS, **tomllib.loads(f.read())}
        self.port = self.cfg.get("app_port", 47055)
        self.wake, self.quitting = threading.Event(), False
        # Full power lasts until Stop, Quit or the PC turning off. A note on disk carries it over a restart of this app;
        # the note goes at shutdown, and the boot time in it catches a power cut.
        self.full_note = os.path.join(os.path.dirname(path), "full-power.txt")
        self.pause_until, self.full = 0, False
        try:
            with open(self.full_note) as f:
                self.full = abs(float(f.read()) - boot_time()) < 120
        except (OSError, ValueError):
            pass
        self.status = {"state": "busy", "note": "starting", "lending": False, "gpu": 0, "ram": 0}
        self.problem, self.programs, self.idle = None, [], 0   # problem: None = not tried yet, "" = connected
        self.search_at, self.searching = None, False

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}/"

    def change(self, changes):
        new = clean(changes)
        with self.lock:
            cfg = {**self.cfg, **new}
            text = to_toml(cfg)
            tomllib.loads(text)
            with open(self.path + ".tmp", "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
            os.replace(self.path + ".tmp", self.path)
            self.cfg.update(new)   # the same dict the lender reads
        self.wake.set()

    def pause(self, minutes):
        self.pause_until = time.time() + minutes * 60 if minutes else 0
        self.wake.set()

    def full_power(self, on):
        self.full, self.pause_until = on, 0
        self.forget_full()
        if on:
            with open(self.full_note, "w") as f:
                f.write(str(boot_time()))
        self.wake.set()

    def forget_full(self):
        try:
            os.remove(self.full_note)
        except OSError:
            pass

    def quit(self):
        self.quitting = True
        self.forget_full()
        self.wake.set()

    # start at sign-in = our shortcut sits in the Startup folder; off = it waits next to this file
    def login_files(self):
        return os.path.join(startup_folder(), "Wispr watcher.lnk"), os.path.join(os.path.dirname(self.path), "Wispr watcher.lnk")

    def set_login(self, on):
        there, here = self.login_files()
        src, dst = (here, there) if on else (there, here)
        if os.path.exists(dst):
            return
        if not os.path.exists(src):
            raise ValueError("the shortcut is missing; run setup-pc.ps1 again")
        os.replace(src, dst)

    def view(self):
        c = self.cfg
        return {"app": "wispr-pc", **{k: c[k] for k in DEFAULTS}, "lend_gb": max(4, c["lend_gb"]), **self.status,
                "idle_s": int(self.idle), "whole": bool(getattr(self, "whole", None) and self.whole.available()),
                "problem": self.problem, "paused_s": max(0, int(self.pause_until - time.time())),
                "thinkpad": re.sub(r"^https?://|:\d+/?$", "", c["coordinator"]),
                "full": self.full, "login": os.path.exists(self.login_files()[0]), "programs": self.programs}

    def show(self):
        for base in ("ProgramFiles(x86)", "ProgramFiles"):
            edge = os.path.join(os.environ.get(base, ""), r"Microsoft\Edge\Application\msedge.exe")
            if os.path.exists(edge):   # a plain window of its own, no tabs or address bar
                subprocess.Popen([edge, f"--app={self.url}", "--window-size=560,900", "--no-first-run",
                                  f"--user-data-dir={os.path.join(os.path.dirname(self.path), 'window')}"])
                return
        webbrowser.open(self.url)

    def menu(self):
        paused = self.pause_until > time.time()
        return [("Settings", self.show),
                ("Stop full power", lambda: self.full_power(False)) if self.full else ("Full power", lambda: self.full_power(True)),
                ("Resume helping", lambda: self.pause(0)) if paused else ("Pause for 1 hour", lambda: self.pause(60)),
                ("Quit", self.quit)]

    def watch(self):
        cfg, lender, last_heavy = self.cfg, Lender(self.cfg), 0
        self.whole = whole.Whole(cfg, os.path.dirname(self.path), lender.tie, expand)
        self.whole.keep_lines()
        never_games = {"explorer.exe", "searchhost.exe", "lockapp.exe", "shellexperiencehost.exe",
                       "applicationframehost.exe", "msedge.exe", "claude.exe", *cfg.get("not_games", [])}
        try:
            while not self.quitting:
                self.wake.clear()
                try:
                    last_heavy = self.look(cfg, lender, last_heavy, never_games)
                except Exception as e:  # noqa: BLE001  one bad look must not end the app
                    print(time.ctime(), "error:", repr(e), flush=True)
                    if not self.full:
                        lender.stop()
                        self.whole.stop()
                self.wake.wait(cfg.get("interval_seconds", 3))
        finally:
            lender.stop()
            self.whole.stop()
            keep_awake(False)
            report(cfg["coordinator"], {"state": "busy", "note": "app closed", "lending": False, "gpu": 0, "ram": 0})

    def look(self, cfg, lender, last_heavy, never_games):
        idle = self.idle = idle_seconds()
        procs = processes()
        mine = lender.pids() | self.whole.pids()
        util, gmem, shared, used = gpu_counters()
        full, fg = foreground_fullscreen()
        game = next((g for g in cfg["games"] if g in procs), None)
        power = self.full
        if not game and not power and full and fg and fg not in never_games and idle < cfg["idle_minutes"] * 60:
            game = fg
        if sum(v for pid, v in util.items() if pid not in mine) >= cfg["gpu_busy_percent"]:
            last_heavy = time.time()
        state, note, lend = decide(cfg, idle, game, time.time() - last_heavy < 60, time.strftime("%H:%M"),
                                   self.pause_until > time.time(), power)
        ram = sum(m for lst in procs.values() for pid, m in lst if pid in mine) / 2**20
        alone = self.whole.available()   # the model is on this PC: run all of it here; otherwise lend the card
        if ram > cfg.get("ram_limit_gb", 2.5) and not alone:
            lender.stop()  # started again on the next round
            lend, note = False, "restarting its helper"
        waiting = self.whole.want(alone and lend and not self.quitting, max(LAYERS) if power else cfg["lend_gb"],
                                  sum(v for pid, v in shared.items() if pid in mine) / 2**20,
                                  max(0, used - sum(v for pid, v in gmem.items() if pid in mine)) / 2**20)
        if alone:
            if lender.running():
                lender.stop()
        elif lend and not self.quitting and not lender.running():
            lender.start()
        elif not lend and lender.running():
            lender.stop()
        keep_awake(lend and (power or cfg["keep_awake_while_lending"]))
        mine = lender.pids() | self.whole.pids()
        lending = self.whole.ready if alone else bool(mine)
        self.status = {"state": state, "note": note + (", " + waiting if waiting else ", helping" if lend else ""), "lending": lending,
                       "gpu": round(sum(v for pid, v in gmem.items() if pid in mine) / 2**30, 1),
                       "ram": round(ram, 1)}
        self.programs = sorted(p for p in procs if p.endswith(".exe"))
        problem = report(cfg["coordinator"], {**self.status, "whole": whole.NAME if alone else None, "slots": whole.SLOTS,
                                              "layers": LAYERS[max(LAYERS)] if power else LAYERS.get(cfg["lend_gb"], 9)})
        if problem != self.problem:
            print(time.ctime(), "ThinkPad:", problem or "connected", flush=True)
        self.problem = problem
        self.search(problem.startswith("no answer"))
        return last_heavy

    def search(self, lost):
        """After a minute without an answer, and then every 5 minutes, see if the ThinkPad has a new address."""
        now = time.monotonic()
        if not lost:
            self.search_at = None
        elif self.search_at is None:
            self.search_at = now + 60
        elif now >= self.search_at and not self.searching:
            self.search_at, self.searching = now + 300, True
            threading.Thread(target=self._search, args=(self.cfg["coordinator"],), daemon=True).start()

    def _search(self, old):
        try:
            ip = find(old)
            if ip and self.problem and self.cfg["coordinator"] == old and ip != urllib.parse.urlsplit(old).hostname:
                self.change({"thinkpad": ip})
                print(time.ctime(), "ThinkPad: it has a new address, using that", flush=True)
        except Exception as e:  # noqa: BLE001  a failed search must not stop later ones
            print(time.ctime(), "couldn't look for the ThinkPad:", repr(e), flush=True)
        finally:
            self.searching = False


def handler(app):
    hosts = {f"127.0.0.1:{app.port}", f"localhost:{app.port}"}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, kind="application/json"):
            body = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") not in hosts:
                return self.send(403, {"error": "not allowed"})
            if self.path == "/state":
                return self.send(200, app.view())
            name, kind = {"/": ("app.html", "text/html; charset=utf-8"), "/favicon.ico": ("wispr.ico", "image/x-icon")}.get(self.path, (None, None))
            if not name:
                return self.send(404, {"error": "not found"})
            with open(os.path.join(HERE, name), "rb") as f:
                self.send(200, f.read(), kind)

        def do_POST(self):
            # the X-Wispr header can't be sent by other websites, so only our own page can change things
            if self.headers.get("Host") not in hosts or self.headers.get("X-Wispr") != "1":
                return self.send(403, {"error": "not allowed"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 65536)) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected an object")
                if self.path == "/set":
                    app.change(body)
                elif self.path == "/pause":
                    app.pause(60 if body.get("on") else 0)
                elif self.path == "/full":
                    app.full_power(bool(body.get("on")))
                elif self.path == "/login":
                    app.set_login(bool(body.get("on")))
                elif self.path == "/quit":
                    app.quit()
                else:
                    return self.send(404, {"error": "not found"})
            except (ValueError, OSError) as e:
                return self.send(400, {"error": str(e)})
            self.send(200, app.view())

    return H


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False   # on Windows, reuse would let two copies run at once


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    path = os.path.abspath(args[0] if args else os.path.join(HERE, "watcher.toml"))
    if sys.stdout is None:   # pythonw has no console
        log = os.path.join(os.path.dirname(path), "watcher.log")
        big = os.path.exists(log) and os.path.getsize(log) > 1_000_000
        sys.stdout = sys.stderr = open(log, "w" if big else "a", buffering=1, encoding="utf-8")
    app = App(path)
    try:
        server = Server(("127.0.0.1", app.port), handler(app))
    except OSError as e:
        try:
            with urllib.request.urlopen(app.url + "state", timeout=5) as r:
                running = json.load(r).get("app") == "wispr-pc"
        except (OSError, ValueError):
            running = False
        if running:
            if "--open" in sys.argv:
                app.show()
            return
        sys.exit(f"port {app.port} is taken by something else ({e}); set app_port in {path}")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    icon = tray.Tray(os.path.join(HERE, "wispr.ico"), app.menu, app.show, app.forget_full)
    threading.Thread(target=icon.run, daemon=True).start()
    if "--open" in sys.argv:
        app.show()

    def tips():
        while True:
            icon.tip("Wispr: " + app.status["note"])
            time.sleep(2)
    threading.Thread(target=tips, daemon=True).start()
    try:
        app.watch()
    finally:
        icon.remove()


if __name__ == "__main__":
    main()
