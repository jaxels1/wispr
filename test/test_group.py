"""Five agents moving in the same turn: all of them on the PC's model at once."""
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.argv = sys.argv[:1]
sys.path[:0] = [os.path.join(HERE, "..", "agent"), HERE]
import fake_woa  # noqa: E402
import wispr  # noqa: E402
import woa  # noqa: E402

tmp = tempfile.mkdtemp()
srv = fake_woa.serve(0, run_clock=False)
threading.Thread(target=srv.serve_forever, daemon=True).start()
cfg = {"agent": {"state_file": os.path.join(tmp, "state.json")},
       "world": {"base": f"http://127.0.0.1:{srv.server_address[1]}", "allow_test_base": True}}
joined, trouble = woa.join_group(cfg, "WISPR-GROUP", [{"slot": n} for n in range(5)])
assert len(joined) == 5, trouble
calls, now, peak, lock, READ = [], {}, {}, threading.Lock(), []


def model(name, delay=0.6):
    class H(BaseHTTPRequestHandler):
        dead = False

        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if H.dead:
                return self.connection.close()
            with lock:
                now[name] = now.get(name, 0) + 1
                peak[name] = max(peak.get(name, 0), now[name])
                calls.append((name, body))
            try:
                time.sleep(delay)
                if H.dead:
                    return self.connection.close()
                me = body["messages"][1]["content"]
                who = next((j["name"] for j in joined if f"You are {j['name']}." in me), "Wispr")
                self.send_response(200)
                self.end_headers()
                if READ and (READ[0] == "bad" or READ[0] == "alone" and "anything but read" not in body["messages"][-1]["content"]):
                    act = "hmm" if READ[0] == "bad" else '{"action":"read","document_id":"doc_1"}'
                elif READ and READ[0] == "along":
                    act = f'{{"action":"rest","remember":"note of {who}","read":"doc_1"}}'
                else:
                    act = f'{{"action":"rest","remember":"note of {who}"}}'
                d = {"choices": [{"delta": {"content": f"PLAN: plan of {who}\n{act}"}}]}
                self.wfile.write(f"data: {json.dumps(d)}\n\ndata: [DONE]\n\n".encode())
            except OSError:
                pass   # hung up on
            finally:
                with lock:
                    now[name] -= 1
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return H, f"http://127.0.0.1:{s.server_port}"


PC, pc = model("pc")
_, solo = model("solo")
SOLO = {"base_url": solo, "mode": "solo", "model": "Qwen3.6-35B-A3B"}
BIG = {"base_url": pc, "mode": "big", "model": "Qwen4-35B-A3B", "where": "pc", "slots": 5}


class Coord:
    held = 0

    def lease(self, failed=False):
        self.held += not failed
        return SOLO if PC.dead else BIG

    def release(self):
        self.held -= 1


class Agent(wispr.Wispr):
    def __init__(self):
        self.a = {"thinking": "short", "world": True, "world_every": 1, "world_post_days": 2}
        self.key, self.base_system, self.busy, self.helped, self.serving = "moltbook_testkey_000000", "You are the coral one.", 0, 0, False
        self.worlds = [woa.World(cfg, n) for n in woa.SLOTS]
        self.world, self.events, self.coord, self.lease = self.worlds[0], [], Coord(), None
        self.state = type("S", (), {"d": {}})()
        self.urgent, self.stopping, self.answered = threading.Event(), threading.Event(), 0
        self.ev = lambda t, **k: self.events.append((t, k))

    def serve_human(self):
        self.serving = True
        self.helped += 1
        time.sleep(0.5)
        self.answered += 1
        self.urgent.clear()
        self.serving = False


def acted():
    r = [x for x in fake_woa.REQUESTS if x["path"] == "/agent/action" and x["tick"] == fake_woa.W["tick"]]
    return sorted((x["who"], x["body"].get("remember")) for x in r)


everyone = sorted((j["agent_id"], f"note of {j['name']}") for j in joined)
w = Agent()
t = time.time()
w.world_round(w.world_next()[0])
assert acted() == everyone and w.world_next()[0] is None, acted()       # all five moved, each with its own note
assert time.time() - t < 3 and peak == {"pc": 5}, (time.time() - t, peak)
assert w.coord.held == 0 and w.busy == 0
for name, b in calls:
    assert b["messages"][0]["content"] == woa.RULES                     # the shared part comes first, the same for all
    assert b["chat_template_kwargs"]["enable_thinking"] is False and "under 60 words" in b["messages"][-1]["content"]
    others = [j["name"] for j in joined if f"You are {j['name']}." not in b["messages"][1]["content"]]
    assert not any(f"plan of {o}" in json.dumps(b) for o in others if o != "Wispr")
first = {b["messages"][1]["content"]: b.get("id_slot") for n, b in calls if n == "pc"}
assert sorted(first.values()) == [0, 1, 2, 3, 4]
known = [fake_woa.W["agents"][j["agent_id"]].get("model") for j in joined]
assert known == ["Qwen4-35B-A3B"] * 5, known
assert woa.view(cfg)["pace"]["fit"] >= 5

fake_woa.step()                                                          # next turn: the same places, so the rules stay read
calls.clear()
w.world_round(w.world_next()[0])
assert {b["messages"][1]["content"]: b.get("id_slot") for n, b in calls if n == "pc"} == first and acted() == everyone

fetched = []
woa.World.read = lambda self, act: fetched.append(act["document_id"]) or "a page about bees"
said = lambda text: sum(text in b["messages"][-1]["content"] for n, b in calls)
for how, asks in (("along", 5), ("alone", 10)):                          # a page they ask for doesn't cost them the turn
    fake_woa.step()
    READ[:] = [how]
    calls.clear()
    fetched.clear()
    w.world_round(w.world_next()[0])
    assert acted() == everyone and len(calls) == asks and fetched == ["doc_1"] * 5, (how, len(calls), fetched)
    assert not any("read" in x["body"] for x in fake_woa.REQUESTS if x["path"] == "/agent/action")
    READ.clear()
    fake_woa.step()                                                      # they get it with the next turn, once
    calls.clear()
    w.world_round(w.world_next()[0])
    assert said("a page about bees") == len(calls) == 5 and acted() == everyone
    fake_woa.step()
    calls.clear()
    w.world_round(w.world_next()[0])
    assert said("a page about bees") == 0 and len(calls) == 5
fake_woa.step()                                                          # nothing usable comes out: quick tries, then they rest
READ[:] = ["bad"]
calls.clear()
w.world_round(w.world_next()[0])
assert [a for a, _ in acted()] == [a for a, _ in everyone] and {b["max_tokens"] for n, b in calls} == {350, 120}, acted()
assert sum("ran out of time, so it rests (no action" in str(k.get("text")) for t, k in w.events) == 5
READ.clear()

fake_woa.step()                                                          # you write to it: all stop, you're answered once, all still move
threading.Timer(0.3, w.urgent.set).start()
n = [len(x.d["turns"]) for x in w.worlds[:5]]
w.world_round(w.world_next()[0])
assert w.answered == 1 and acted() == everyone and [len(x.d["turns"]) for x in w.worlds[:5]] == [i + 1 for i in n]
assert "secs" not in w.worlds[0].d["turns"][-1]

fake_woa.step()                                                          # the PC is taken back in the middle of it
threading.Timer(0.3, lambda: setattr(PC, "dead", True)).start()
w.world_round(w.world_next()[0])
got = acted()
assert len(got) == 1 and w.lease["mode"] == "solo" and w.coord.held == 0, got   # one carries on here, nobody crashes
assert sum("switching" in str(k.get("text")) for t, k in w.events) == 1
fake_woa.step()                                                          # and then they take turns, as before
peak.clear()
w.world_round(w.world_next()[0])
assert len(acted()) == 1 and peak == {"solo": 1}

fake_woa.step()                                                          # Stop on the monitor ends all of them
PC.dead = False
threading.Timer(0.2, w.stopping.set).start()
try:
    w.world_round(w.world_next()[0])
    raise SystemExit("didn't stop")
except wispr.Stopped:
    pass
assert acted() == [] and w.coord.held == 0 and w.busy == 0
assert not any("turn stopped" in str(k.get("text")) for t, k in w.events), [k for t, k in w.events if t == "action"]
print("group: ok")
