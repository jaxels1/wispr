"""What the monitor's settings page can see and do, so nobody has to paste commands.

Only the monitor page on the ThinkPad itself can reach these (see coordinator.page_ok).
"""
import json
import os
import re
import subprocess
import sys
import time
import tomllib

import models

W = os.path.join(os.path.expanduser("~"), "wispr")

# what the settings page may change: (section, key) -> (type, min, max)
SETTINGS = {
    ("agent", "live"): (bool, None, None),
    ("agent", "lurk"): (bool, None, None),
    ("agent", "lurk_minutes"): (float, 1, 120),
    ("agent", "checkin_minutes"): (int, 5, 600),
    ("agent", "max_comments_per_day"): (int, 0, 50),
    ("agent", "max_upvotes_per_day"): (int, 0, 200),
    ("agent", "posts_per_day"): (int, 0, 10),
    ("agent", "max_replies"): (int, 0, 10),
    ("agent", "max_comments"): (int, 0, 10),
    ("agent", "max_upvotes"): (int, 0, 30),
    ("agent", "feed_size"): (int, 5, 25),
    ("big", "enabled"): (bool, None, None),
    ("agent", "presort"): (bool, None, None),
    ("agent", "max_per_thread_per_day"): (int, 1, 10),
    ("agent", "max_per_agent_per_day"): (int, 1, 10),
    ("agent", "presort_keep"): (int, 2, 10),
    ("solo", "engine"): (("cpu", "igpu"), None, None),
    ("agent", "thinking"): (("off", "short", "full"), None, None),
    ("agent", "world"): (bool, None, None),
    ("agent", "world_every"): (int, 1, 40),
    ("agent", "world_post_days"): (int, 0, 30),
    ("agent", "world_mine"): (bool, None, None),
    ("agent", "moltbook_every_minutes"): (int, 5, 600),
}
LOGS = ("agent", "coordinator", "llama", "memory", "update", "memsetup")


def expand(p):
    return os.path.expanduser(os.path.expandvars(p))


# ---------------------------------------------------------------- settings
def read_settings(config_path):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent"))
    from wispr import load_config  # same defaults the agent uses
    cfg = load_config(config_path)
    out = {}
    for (sec, key), _ in SETTINGS.items():
        out[f"{sec}.{key}"] = cfg.get(sec, {}).get(key)
    out["solo.engine"] = out["solo.engine"] or "cpu"
    out["agent.thinking"] = out["agent.thinking"] or "short"
    return out


def _fmt(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return repr(round(v, 2))
    if isinstance(v, str):
        return json.dumps(v)  # a TOML basic string
    return str(v)


def set_value(text, sec, key, value):
    """Change one value in TOML text, keeping comments and layout."""
    lines = text.split("\n")
    start = next((i for i, l in enumerate(lines) if re.match(rf"^\s*\[{re.escape(sec)}\]\s*(#.*)?$", l)), None)
    if start is None:
        return text.rstrip("\n") + f"\n\n[{sec}]\n{key} = {_fmt(value)}\n"
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^\s*\[", lines[i])), len(lines))
    pat = re.compile(rf"^(\s*{re.escape(key)}\s*=\s*)([^#]*?)(\s*#.*)?$")
    for i in range(start + 1, end):
        m = pat.match(lines[i])
        if m:
            lines[i] = m.group(1) + _fmt(value) + (m.group(3) or "")
            return "\n".join(lines)
    lines.insert(start + 1, f"{key} = {_fmt(value)}")
    return "\n".join(lines)


def write_settings(config_path, changes):
    """changes: {"agent.live": true, ...}. Validates everything before touching the file."""
    clean = {}
    for name, v in changes.items():
        sec, _, key = name.partition(".")
        spec = SETTINGS.get((sec, key))
        if not spec:
            raise ValueError(f"{name} can't be changed here")
        typ, lo, hi = spec
        if typ is bool:
            if not isinstance(v, bool):
                raise ValueError(f"{name} must be on or off")
        elif isinstance(typ, tuple):  # one of a few words
            if v not in typ:
                raise ValueError(f"{name} must be one of: {', '.join(typ)}")
        else:
            try:
                v = typ(v)
            except (TypeError, ValueError):
                raise ValueError(f"{name} must be a number") from None
            if not (lo <= v <= hi):
                raise ValueError(f"{name} must be between {lo} and {hi}")
        clean[(sec, key)] = v
    with open(config_path, encoding="utf-8-sig") as f:
        text = f.read()
    for (sec, key), v in clean.items():
        text = set_value(text, sec, key, v)
    tomllib.loads(text)  # never write a config that doesn't parse
    tmp = config_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:  # no byte-order mark
        f.write(text)
    os.replace(tmp, config_path)
    return {f"{s}.{k}": v for (s, k), v in clean.items()}


def set_solo_model(config_path, model_path, name):
    with open(config_path, encoding="utf-8-sig") as f:
        text = f.read()
    text = set_value(set_value(text, "solo", "model", model_path), "solo", "name", name)
    tomllib.loads(text)
    tmp = config_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, config_path)


def link_pc(config_path, host):
    """Turn big mode on with this PC (thinkpad/link-pc.ps1): the smarter model, its last layers on the PC's graphics card."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}", host):
        raise ValueError("that doesn't look like a PC name or address")
    with open(config_path, encoding="utf-8-sig") as f:
        text = f.read()
    text = set_value(text, "pc", "host", host)
    for k, v in (("enabled", True), ("name", models.BIG["name"]),
                 ("model", "~/wispr/models/" + os.path.basename(models.BIG["file"])), ("rpc_ports", [47052]),
                 ("gpu_layers", 9), ("tensor_split", ""),
                 ("extra_args", "-np 1 --lazy-mode on -ot per_layer_token_embd=CPU")):
        text = set_value(text, "big", k, v)
    tomllib.loads(text)
    tmp = config_path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    os.replace(tmp, config_path)


# ---------------------------------------------------------------- reading
def drafts(cfg, limit=60):
    p = expand(cfg.get("agent", {}).get("drafts_file", "~/wispr/data/drafts.jsonl"))
    try:
        with open(p, encoding="utf-8") as f:
            lines = f.readlines()[-limit:]
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def tail(name, lines=80):
    if name not in LOGS:
        raise ValueError("unknown log")
    # the updater moves to its own process when started from here, so "update" is three files
    files = ["update", "update-run", "update-run.err"] if name == "update" else [name]
    parts = []
    for n in files:
        p = os.path.join(W, "logs", n + ".log")
        try:
            with open(p, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 64_000))
                text = f.read().decode("utf-8-sig", "replace").replace("\ufeff", "").strip()
        except OSError:
            continue
        if text:
            parts.append((f"--- {n}.log\n" if len(files) > 1 else "") + "\n".join(text.splitlines()[-lines:]))
    return "\n\n".join(parts) or "(no log yet)"


def version():
    try:
        with open(os.path.join(W, "data", "version.txt"), encoding="utf-8-sig") as f:
            return f.read().strip()
    except OSError:
        return "unknown"


# ---------------------------------------------------------------- actions
NO_WINDOW = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP


def _ps(script, log=None):
    """Run PowerShell detached, so it survives the coordinator being restarted by it."""
    if log:
        script = f"& {{ {script} }} *>&1 | Out-File -Encoding utf8 -FilePath '{os.path.join(W, 'logs', log + '.log')}'"
    if os.name != "nt":
        raise RuntimeError("only works on Windows")
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
                      "-Command", script], creationflags=NO_WINDOW, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run(action):
    if action == "update":
        _ps(f"& '{W}\\update.ps1' -FromGitHub", log="update")
        return "Updating. The monitor closes and comes back by itself in a minute or two."
    if action == "restart":
        _ps(f"& '{W}\\update.ps1' -Restart", log="update")
        return "Restarting Wispr. The monitor comes back in a few seconds."
    if action == "memory":
        if not os.path.exists(os.path.join(W, "setup-memory.ps1")):
            raise RuntimeError("setup-memory.ps1 isn't installed yet; press Update first")
        _ps(f"& '{W}\\setup-memory.ps1'", log="memsetup")
        return "Setting up memory (about 2 GB). Watch the memsetup log below."
    if action == "close":
        _ps("Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | Where-Object { $_.CommandLine -like "
            "'*127.0.0.1:8090*' -or $_.CommandLine -like '*wispr\\data\\browser*' } | "
            "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
        return "Closing. Double-click Wispr on the desktop to open it again."
    raise ValueError("unknown action")


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] == "link":
    link_pc(sys.argv[2], sys.argv[3])
    print("big mode is on in the config")
