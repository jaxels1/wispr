"""Thinking has a limit, and reaching it must not make the model read the whole prompt twice."""
import os
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "agent"))
import llm  # noqa: E402


def run(**env):
    s = socket.create_server(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "fake_llama.py"), "--port", str(port)],
                         env={**os.environ, "FAKE_THINK_WORDS": "400", "FAKE_DELAY": "0.001", **env})
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.1)
        return llm.chat(f"http://127.0.0.1:{port}", [{"role": "user", "content": "Your turn in World of Agents"}], think_budget=50)
    finally:
        p.kill()


r = run()
assert r["content"] and 45 <= len(r["reasoning"].split()) <= 65, r   # one request, answered
try:
    run(FAKE_NO_BUDGET="1")
    raise SystemExit("an endless thinker wasn't cut off")
except llm.OverThought as o:
    assert o.notes
print("think: ok")
