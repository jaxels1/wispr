"""Wispr PC watcher. Runs on the main (Windows) PC in your login session. Standard library only.

Lends this PC to Wispr only while you're away:
- idle:   no keyboard/mouse for `idle_minutes`, no game running, the GPU not busy with anything else
          -> starts the rpc-servers so the ThinkPad can run the big model across both machines
- busy / gaming: the moment you touch the PC or a game starts -> kills the rpc-servers at once
Reports what it's doing to the coordinator on the ThinkPad every few seconds.
"""
import csv
import ctypes
import ctypes.wintypes as wt
import io
import json
import os
import subprocess
import sys
import time
import tomllib
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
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
    """(True, exe) if the foreground window covers its whole monitor, the usual sign of a game."""
    u = ctypes.windll.user32
    hwnd = u.GetForegroundWindow()
    if not hwnd:
        return False, ""
    r = wt.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(r))
    mi = MONITORINFO(cbSize=ctypes.sizeof(MONITORINFO))
    u.GetMonitorInfoW(u.MonitorFromWindow(hwnd, 2), ctypes.byref(mi))
    m = mi.rcMonitor
    full = r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom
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
    """(3D utilization % per pid, dedicated GPU memory bytes per pid)."""
    out = subprocess.run(["typeperf", r"\GPU Engine(*engtype_3D)\Utilization Percentage",
                          r"\GPU Process Memory(*)\Dedicated Usage", "-sc", "1"],
                         capture_output=True, text=True, creationflags=NO_WINDOW, errors="replace").stdout
    rows = [r for r in csv.reader(io.StringIO(out)) if len(r) > 1]
    util, mem = {}, {}
    if len(rows) < 2:
        return util, mem
    head, vals = rows[0], rows[1]
    for name, v in zip(head[1:], vals[1:]):
        try:
            x = float(v)
        except ValueError:
            continue
        pid = name.split("pid_")[1].split("_")[0] if "pid_" in name else None
        if not pid:
            continue
        pid = int(pid)
        if "Utilization" in name:
            util[pid] = util.get(pid, 0) + x
        elif "Dedicated" in name:
            mem[pid] = mem.get(pid, 0) + x
    return util, mem


# ---------------------------------------------------------------- the rpc-servers
class Lender:
    def __init__(self, cfg):
        self.cfg = cfg
        self.procs = []

    def running(self):
        self.procs = [p for p in self.procs if p.poll() is None]
        return bool(self.procs)

    def pids(self):
        return {p.pid for p in self.procs if p.poll() is None}

    def start(self):
        exe = os.path.join(expand(self.cfg["llama_dir"]), self.cfg.get("rpc_exe", "ggml-rpc-server.exe"))
        log = open(os.path.join(expand(self.cfg.get("log_dir", HERE)), "rpc-server.log"), "ab")
        for s in self.cfg["servers"]:
            cmd = [exe, "-H", self.cfg.get("bind", "0.0.0.0"), "-p", str(s["port"])]
            if s.get("device"):
                cmd += ["-d", s["device"]]
            if self.cfg.get("cache", True):
                cmd += ["-c"]
            cmd += s.get("extra_args", [])
            log.write(f"\n==== {time.ctime()} {' '.join(cmd)}\n".encode())
            log.flush()
            self.procs.append(subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                               creationflags=NO_WINDOW, cwd=expand(self.cfg["llama_dir"])))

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
    try:
        req = urllib.request.Request(url.rstrip("/") + "/pc", data=json.dumps(status).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=4).close()
        return True
    except OSError:
        return False


def keep_awake(on):
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "watcher.toml")
    with open(path, encoding="utf-8-sig") as f:  # tolerate the BOM Windows PowerShell adds
        cfg = tomllib.loads(f.read())
    games = {g.lower() for g in cfg.get("games", [])}
    never_games = {g.lower() for g in cfg.get("not_games", ["explorer.exe", "searchhost.exe", "lockapp.exe",
                                                             "shellexperiencehost.exe", "applicationframehost.exe"])}
    idle_need = cfg.get("idle_minutes", 10) * 60
    gpu_busy = cfg.get("gpu_busy_percent", 35)
    lender = Lender(cfg)
    if cfg.get("lend", True) is False:
        print("lending is off in watcher.toml")
    last_heavy = 0
    while True:
        idle = idle_seconds()
        procs = processes()
        mine = lender.pids()
        util, gmem = gpu_counters()
        others_gpu = sum(v for pid, v in util.items() if pid not in mine)
        full, fg = foreground_fullscreen()
        game = next((g for g in games if g in procs), None)
        if not game and full and fg and fg not in never_games and idle < idle_need:
            game = fg
        if others_gpu >= gpu_busy:
            last_heavy = time.time()

        if game:
            state, note = "gaming", f"{os.path.splitext(game)[0]}, left alone"
        elif idle < idle_need:
            state, note = "busy", "in use, left alone"
        elif time.time() - last_heavy < 60:
            state, note = "busy", "GPU busy, left alone"
        else:
            state, note = "idle", f"idle {int(idle // 60)} min"

        lend = state == "idle" and cfg.get("lend", True)
        ram = sum(m for lst in procs.values() for pid, m in lst if pid in mine) / 2**20
        if ram > cfg.get("ram_limit_gb", 2.5):
            lender.stop()  # started again on the next round
            lend, note = False, "restarting its helper"
        if lend and not lender.running():
            lender.start()
        elif not lend and lender.running():
            lender.stop()
        if cfg.get("keep_awake_while_lending", False):
            keep_awake(lend)

        mine = lender.pids()
        if lend:
            note += ", helping"
        status = {"state": state, "note": note, "lending": bool(mine),
                  "gpu": round(sum(v for pid, v in gmem.items() if pid in mine) / 2**30, 1),
                  "ram": round(sum(m for exe, lst in procs.items() for pid, m in lst if pid in mine) / 2**20, 1)}
        report(cfg["coordinator"], status)
        if "--verbose" in sys.argv:
            print(time.strftime("%H:%M:%S"), json.dumps(status), f"idle={idle:.0f}s other_gpu={others_gpu:.0f}%", flush=True)
        time.sleep(cfg.get("interval_seconds", 3))


if __name__ == "__main__":
    main()
