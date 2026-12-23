"""Model switcher for the settings page: list the GGUF files on the ThinkPad, search Hugging Face,
download one (resumable), and pick which one Wispr runs on.

Downloads are plain model files saved under ~/wispr/models; nothing downloaded is ever run as code.
"""
import json
import os
import re
import shutil
import threading
import time
import urllib.parse
import urllib.request

MODELS = os.path.join(os.path.expanduser("~"), "wispr", "models")
HF = "https://huggingface.co"
REPO_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,95}/[\w.-]{1,95}$")
FILE_RE = re.compile(r"^[\w.-]+(/[\w.-]+)*\.gguf$")
SPLIT_RE = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$")
QUANT_RE = re.compile(r"-(UD-)?(I?Q\d\w*|MXFP4\w*|BF16|F16|F32)$", re.I)
# what Settings > Model offers with one button: newer and stronger than Qwen3-30B-A3B, and a bit smaller
PICK = {"name": "Qwen3.6-35B-A3B", "repo": "unsloth/Qwen3.6-35B-A3B-GGUF", "file": "Qwen3.6-35B-A3B-UD-IQ4_XS.gguf", "gb": 17.73}
# big mode's smarter model. The second part is a lookup table that stays on the SSD, so only the first needs memory.
BIG = {"name": "Qwen4-35B-A3B", "repo": "unsloth/Qwen4-35B-A3B-GGUF", "gb": 35.18,
       "file": "UD-Q4_K_M/Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"}
RAM_GB = 32
FITS_GB = 24  # leaves room for Windows, the context and the memory models


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "wispr-model-switcher"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def gb(n):
    return round(n / 1e9, 2)


def nice_name(file):
    """Qwen3.6-35B-A3B-UD-IQ4_XS.gguf -> Qwen3.6-35B-A3B"""
    return QUANT_RE.sub("", SPLIT_RE.sub("", file).removesuffix(".gguf"))


def pick(current_path):
    """The model to offer, or None if it's the one in use."""
    if os.path.basename(current_path or "") == PICK["file"]:
        return None
    return {**PICK, "have": os.path.exists(os.path.join(MODELS, PICK["file"]))}


def big_offer(big):
    """Big mode's model for the settings page while it's still missing, or None."""
    if not big.get("enabled") or os.path.exists(os.path.expanduser(big.get("model", ""))):
        return None
    return BIG if os.path.basename(big.get("model", "")) == os.path.basename(BIG["file"]) else None


def local(current_path):
    if not os.path.isdir(MODELS):
        return []
    cur = os.path.normcase(os.path.abspath(os.path.expanduser(current_path or "")))
    out = []
    for f in sorted(os.listdir(MODELS)):
        p = os.path.join(MODELS, f)
        if not f.lower().endswith(".gguf") or not os.path.isfile(p) or "mmproj" in f.lower():
            continue
        m = SPLIT_RE.search(f)
        if m and m.group(1) != "00001":
            continue  # llama.cpp opens a split model from its first part
        size = os.path.getsize(p)
        if m:
            size = sum(os.path.getsize(os.path.join(MODELS, x)) for x in os.listdir(MODELS)
                       if SPLIT_RE.sub("", x) == SPLIT_RE.sub("", f))
        out.append({"file": f, "gb": gb(size), "current": os.path.normcase(os.path.abspath(p)) == cur,
                    "fits": size / 1e9 <= FITS_GB})
    return out


def search(q):
    q = q.strip()[:80]
    url = (f"{HF}/api/models?search={urllib.parse.quote(q)}&filter=gguf&sort=downloads&direction=-1&limit=20")
    return [{"repo": m["id"], "downloads": m.get("downloads", 0), "likes": m.get("likes", 0)}
            for m in _get(url) if REPO_RE.match(m.get("id", ""))]


def files(repo):
    if not REPO_RE.match(repo):
        raise ValueError("bad repo name")
    d = _get(f"{HF}/api/models/{repo}?blobs=true")
    if d.get("gated"):
        raise ValueError("this model needs a Hugging Face login; pick another")
    out, splits = [], {}
    for s in d.get("siblings", []):
        f, size = s.get("rfilename", ""), s.get("size") or 0
        if not FILE_RE.match(f) or "mmproj" in f.lower():
            continue
        m = SPLIT_RE.search(f)
        if m:  # show a split model once, as its total size
            key = SPLIT_RE.sub("", f)
            splits.setdefault(key, []).append((f, size))
            continue
        out.append({"file": f, "gb": gb(size), "fits": size / 1e9 <= FITS_GB})
    for key, parts in splits.items():
        total = sum(sz for _, sz in parts)
        first = sorted(parts)[0][0]
        out.append({"file": first, "gb": gb(total), "fits": total / 1e9 <= FITS_GB, "parts": len(parts)})
    out.sort(key=lambda x: x["gb"])
    return out


class Downloader:
    """One download at a time, resumable, progress published to the monitor."""

    def __init__(self, publish):
        self.publish = publish
        self.state = {"state": "idle"}
        self.stop = threading.Event()
        self.lock = threading.Lock()

    def status(self):
        return dict(self.state)

    def start(self, repo, file, then=None):
        """then: called with the file name once it's all here (used to switch to it)."""
        if not REPO_RE.match(repo) or not FILE_RE.match(file) or ".." in file:
            raise ValueError("bad model name")
        with self.lock:
            if self.state.get("state") == "downloading":
                raise ValueError("already downloading something; wait or cancel it")
            listed = {f["file"]: f for f in files(repo)}
            if file not in listed:
                raise ValueError("that file isn't in the repo")
            parts = [file]
            m = SPLIT_RE.search(file)
            if m:
                n = int(m.group(2))
                parts = [SPLIT_RE.sub(f"-{i:05d}-of-{n:05d}.gguf", file) for i in range(1, n + 1)]
            need = listed[file]["gb"] * 1e9
            os.makedirs(MODELS, exist_ok=True)
            here = [os.path.join(MODELS, os.path.basename(f)) for f in parts]
            left = need - sum(os.path.getsize(p) for f in here for p in (f, f + ".part") if os.path.exists(p))
            free = shutil.disk_usage(MODELS).free
            if left > 0 and free < left + 2e9:
                raise ValueError(f"not enough disk space: needs {gb(left)} GB and a little room, {gb(free)} GB free")
            self.stop.clear()
            self.state = {"state": "downloading", "repo": repo, "file": os.path.basename(file),
                          "done": 0, "total": int(need), "started": time.time(), "switch": bool(then)}
            threading.Thread(target=self._run, args=(repo, parts, then), daemon=True).start()

    def cancel(self):
        self.stop.set()

    def _emit(self):
        self.publish({"t": "download", **self.state})

    def _run(self, repo, parts, then=None):
        done_before = 0
        try:
            for f in parts:
                dest = os.path.join(MODELS, os.path.basename(f))
                if os.path.exists(dest):
                    done_before += os.path.getsize(dest)
                    continue
                part = dest + ".part"
                have = os.path.getsize(part) if os.path.exists(part) else 0
                url = f"{HF}/{repo}/resolve/main/{urllib.parse.quote(f)}"
                req = urllib.request.Request(url, headers={"User-Agent": "wispr-model-switcher",
                                                           **({"Range": f"bytes={have}-"} if have else {})})
                with urllib.request.urlopen(req, timeout=60) as r:
                    if have and r.status != 206:
                        have = 0  # server ignored the range: start over
                    size = have + int(r.headers.get("Content-Length") or 0)
                    with open(part, "ab" if have else "wb") as out:
                        last = 0
                        while True:
                            if self.stop.is_set():
                                raise InterruptedError("cancelled")
                            chunk = r.read(1 << 20)
                            if not chunk:
                                break
                            out.write(chunk)
                            have += len(chunk)
                            self.state["done"] = done_before + have
                            if time.time() - last > 1:
                                last = time.time()
                                el = max(1, time.time() - self.state["started"])
                                self.state["mbps"] = round(self.state["done"] / el / 1e6, 1)
                                self._emit()
                if size and have != size:  # a dropped connection just looks like the end of the file
                    raise OSError(f"the connection dropped at {gb(have)} of {gb(size)} GB")
                os.replace(part, dest)
                done_before += have
            if then:
                then(os.path.basename(parts[0]))
            self.state.update(state="done", done=self.state["total"])
        except InterruptedError:
            self.state.update(state="cancelled")
        except Exception as e:  # noqa: BLE001 - report it; the .part file stays so it can resume
            self.state.update(state="failed", error=str(e)[:200])
        self._emit()
