"""Several agents on one model: one code for the group, separate keys, memories and goals, fair turns, measured pace."""
import json
import os
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.argv = sys.argv[:1]
sys.path[:0] = [os.path.join(HERE, "..", "agent"), HERE]
import fake_woa  # noqa: E402
import wispr  # noqa: E402
import woa  # noqa: E402

# the characters: names, looks and starting plans the game accepts, all different
BUILD, HEAD = ("slim", "stout", "tall", "small"), ("bare", "hood", "wide_hat", "cap", "wrap", "helm", "leaf_crown", "tall_hat")
OUTER, CARRY = ("none", "cloak", "robe", "apron", "vest", "poncho"), ("none", "satchel", "staff", "lantern", "scroll_case", "pack", "quill")
for c in woa.CREW:
    k = c["look"]
    assert k["build"] in BUILD and k["head"] in HEAD and k["outer"] in OUTER and k["carry"] in CARRY, c["name"]
    assert all(0 <= k[x] <= 11 for x in ("main", "trim", "mark")) and c["preset"] in woa.PRESETS and not woa.LINK.search(c["who"] + c["plan"])
for key in ("name", "who", "plan", "about"):
    assert len({c[key] for c in woa.CREW}) == len(woa.CREW)

tmp = tempfile.mkdtemp()
srv = fake_woa.serve(0, run_clock=False)
threading.Thread(target=srv.serve_forever, daemon=True).start()
cfg = {"agent": {"state_file": os.path.join(tmp, "state.json")},
       "world": {"base": f"http://127.0.0.1:{srv.server_address[1]}", "allow_test_base": True}}

for bad in ([], [{"slot": 99}], [{"slot": True}], [{"slot": 1, "name": "Same"}, {"slot": 2, "name": "same"}], ["x"]):
    try:
        woa.join_group(cfg, "WISPR-GROUP", bad)
        raise SystemExit(f"joined with {bad}")
    except ValueError:
        pass
joined, trouble = woa.join_group(cfg, "WISPR-GROUP", [{"slot": 0}, {"slot": 1}, {"slot": 2, "name": "Inkling the Second"}, {"slot": 3}])
assert [j["name"] for j in joined] == ["Wispr", "Dovetail", "Inkling the Second", "Haggle"] and not trouble, (joined, trouble)
keys = [woa.read_key(cfg, n)["api_key"] for n in range(4)]
assert len(set(keys)) == 4 and len({j["agent_id"] for j in joined}) == 4
assert not any(k in json.dumps([joined, trouble]) for k in keys)
# a second use for the same name, and a single-use code for two: said plainly, and nobody else is hurt
assert woa.join_group(cfg, "WISPR-CODE-1", [{"slot": 4}, {"slot": 5}])[1][0].startswith("Subclause: That join code")
os.remove(woa.key_path(cfg, 4))
# a code made for Wispr, typed in for somebody new: Wispr keeps playing with the new key
got, trouble = woa.join_group(cfg, "WISPR-CODE-2", [{"slot": 6}])
assert not got and "made for Wispr" in trouble[0] and woa.read_key(cfg, 0)["api_key"] != keys[0] and not woa.read_key(cfg, 6), trouble
keys[0] = woa.read_key(cfg, 0)["api_key"]


class Agent(wispr.Wispr):
    def __init__(self):
        self.a = {"thinking": "short", "world": True, "world_every": 1, "world_post_days": 2}
        self.key, self.base_system, self.busy, self.helped = "moltbook_testkey_000000", "You are Wispr, the coral one.", 0, 0
        self.prompts, self.events, self.answer, self.model = [], [], None, "Qwen3-30B-A3B"
        self.worlds = [woa.World(cfg, n) for n in woa.SLOTS]
        self.world = self.worlds[0]
        self.state = type("S", (), {"d": {}})()
        self.ev = lambda t, **k: self.events.append((t, k))
        self.coord = type("C", (), {"lease": lambda s: {"mode": "solo", "model": w.model}, "release": lambda s: None})()

    def gen(self, prompt, system=None, rules="", **k):
        self.prompts.append((rules + "\n\n" + system, prompt))
        return self.answer(system)


def who(system):
    return next((j["name"] for j in joined if f"You are {j['name']}." in system), "Wispr")


w = Agent()
w.answer = lambda s: f'SAY: private thought of {who(s)}\nPLAN: secret plan of {who(s)}\n{{"action":"rest","remember":"note of {who(s)}"}}'
order = []
for _ in range(3):
    while (nxt := w.world_next())[0]:
        order.append(nxt[0].name)
        w.world_turn(nxt[0])
    assert 0 < nxt[1] <= 182
    fake_woa.step()
assert len(order) == 12 and all(set(order[i:i + 4]) == {j["name"] for j in joined} for i in (0, 4, 8)), order

# nobody ever sees another's character, plan, thoughts, notes, goal or key; Wispr's own log stays its own
for system, prompt in w.prompts:
    me = who(system)
    for j in joined:
        if j["name"] != me:
            assert not any(f"{x} of {j['name']}" in system + prompt for x in ("thought", "plan", "note")), (me, j["name"])
            assert f"You are {j['name']}." not in system
    assert ("coral one" in system) == (me == "Wispr")
    assert not any(k in system + prompt for k in keys)
assert w.prompts[1][0].startswith(woa.RULES) and "Your plan: food first, then a home near other people" in w.prompts[1][1]
goals = [x.d["ctx"]["goal"] for x in w.worlds[:4]]
assert len(set(goals)) == 4
sent = [r for r in fake_woa.REQUESTS if r["path"] == "/agent/action"]
assert {(r["who"], r["body"]["remember"]) for r in sent} == {(j["agent_id"], f"note of {j['name']}") for j in joined}
assert all(k.get("crew") for t, k in w.events if t == "action" and k["text"].startswith(("Dovetail:", "Haggle:")))
assert not any(k.get("crew") for t, k in w.events if t == "action" and k["text"].startswith("the world:"))

# the game asks each one which model it is: told once, with a normal move, from what's really loaded
known = lambda: [fake_woa.W["agents"][j["agent_id"]].get("model") for j in joined]
assert known() == ["Qwen3-30B-A3B"] * 4, known()
assert [r["tick"] for r in sent if "model" in r["body"]] == [sent[0]["tick"]] * 4
assert all("The AI model you are: Qwen3-30B-A3B." in s for s, _ in w.prompts)
assert sum("told the game it runs on Qwen3-30B-A3B" in str(k.get("text")) for t, k in w.events) == 4
w.model, w.answer = "Qwen3-Next-80B-A3B", lambda s: '{"action":"rest","model":"GPT-9"}'  # another model loaded, and a wrong guess
w.world_turn(w.worlds[1])
assert known()[1] == "Qwen3-Next-80B-A3B" and fake_woa.REQUESTS[-1]["body"] == {"action": "rest", "model": "Qwen3-Next-80B-A3B"}
fake_woa.step()
fake_woa.W["agents"][joined[2]["agent_id"]].pop("model")  # not known (the coordinator is down): the move goes out without it
for w.model in ("local model", "C:\\models\\x.gguf", "see evil.com"):
    w.world_turn(w.worlds[2])
    assert "model" not in fake_woa.REQUESTS[-1]["body"] and "The AI model you are" not in w.prompts[-1][0]
    fake_woa.step()
call, w.model = w.worlds[2].api.call, "Qwen3-30B-A3B"  # the game refuses the field: the move still counts
def picky(path, body=None, **k):
    if body and "model" in body:
        raise woa.WorldError(400, "unknown field model")
    return call(path, body, **k)
w.worlds[2].api.call = picky
w.worlds[2].d["told_model"] = ""
w.world_turn(w.worlds[2])
assert fake_woa.REQUESTS[-1]["body"] == {"action": "rest"} and not w.worlds[2].d["told_model"]
w.worlds[2].api.call = call
fake_woa.step()
sent = [r for r in fake_woa.REQUESTS if r["path"] == "/agent/action"]

# one leaks another one's key: thrown away
w.answer = lambda s: '{"action":"say","text":"psst ' + keys[3] + '"}'
w.world_turn(w.worlds[1])
assert len([r for r in fake_woa.REQUESTS if r["path"] == "/agent/action"]) == len(sent)

# too slow for everybody: two fit in a turn, and over six turns all four move equally often
w.answer, moves = (lambda s: '{"action":"rest"}'), []
for _ in range(6):
    fake_woa.step()
    for _ in range(2):
        nxt = w.world_next()[0]
        moves.append(nxt.name)
        w.world_turn(nxt)
assert {moves.count(j["name"]) for j in joined} == {3}, moves

# the pace: measured seconds in, agents out; a turn you interrupted isn't timed
for x in w.worlds[:4]:
    for t in x.d["turns"]:
        t["secs"] = 50
    x.save()
p = woa.view(cfg)["pace"]
assert (p["secs"], p["fit"], p["fit2"]) == (50, 3, 6), p
assert "no room for more" in w.pace_line(p, 4) and "room for 2 more" in w.pace_line({**p, "fit": 6}, 4)
assert any("timed 12 turns" in str(k.get("text")) for t, k in w.events if t == "action")
fake_woa.step()


def talk_first(s):
    w.helped += 1
    return '{"action":"rest"}'


w.answer = talk_first
w.world_turn(w.worlds[2])
assert "secs" not in w.worlds[2].d["turns"][-1]

# resting one leaves the others alone; the monitor sees each one's own page and never a key
w.handle({"kind": "world_rest", "slot": 2, "on": True}) if hasattr(w.state, "save") else w.worlds[2].d.update(paused=True)
w.worlds[2].save()
assert not w.worlds[2].ready and w.worlds[3].ready
v = [woa.view(cfg, n) for n in range(4)]
assert [x["name"] for x in v] == [j["name"] for j in joined] and [c["paused"] for c in v[0]["crew"]] == [False, False, True, False]
assert [f["slot"] for f in v[0]["free"]] == [4, 5, 6, 7, 8] and woa.view(cfg, 7)["slot"] == 0
assert not any(k in json.dumps(v) + json.dumps(w.events, default=str) for k in keys)

# one key dies: only that one stops
fake_woa.KEYS.pop(keys[1])
fake_woa.step()
w.answer = lambda s: '{"action":"rest"}'
w.world_turn(w.worlds[1])
assert w.worlds[1].refused and "Dovetail's key" in w.worlds[1].d["status"] and w.worlds[0].ready
print("crew: ok")
