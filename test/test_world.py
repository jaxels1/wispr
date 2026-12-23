"""The World of Agents client against a fake server: joining, a run of turns, refusals, a lost key, and what stays private."""
import json
import re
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

# reading what a small model writes
assert woa.find_action('SAY: hm\n{"action":"eat"}') == {"action": "eat"}
assert woa.find_action('<think>{"action":"rest"}</think>```json\n{"action": {"action":"move","to":{"x":1,"y":2}}, "remember":"a"}\n```') == \
    {"action": "move", "to": {"x": 1, "y": 2}, "remember": "a"}
assert woa.find_action("no idea") is None and woa.find_action('{"action": 3} {broken') is None
near = {"surroundings": {"tiles": [{"direction": "east", "x": 5, "y": 6}]}}
assert woa.tidy_action({"action": "move", "direction": "East"}, near) == {"action": "move", "to": {"x": 5, "y": 6}}
assert woa.tidy_action({"action": "Move", "to": [1, 2]}, {}) == {"action": "move", "to": {"x": 1, "y": 2}}
assert woa.tidy_action({"action": "build", "kind": "home"}, {}) == {"action": "build", "building_kind": "home"}
# towns, kingdoms, votes and jobs: every example in the rules is a move the game takes
shown = [json.loads(m) for m in re.findall(r'^(\{"action".*\})', woa.RULES, re.M) if '"action": ...' not in m]
assert set(a["action"] for a in shown) >= set(fake_woa.NEW) - {"kingdom_leave", "banish", "pardon", "deliver_job", "cancel_job"}
for a in shown:
    a = woa.tidy_action(a, {})
    assert a["action"] not in fake_woa.NEW or not fake_woa.wrong(a), (a, fake_woa.wrong(a))
    assert woa.describe(a)[0] and "_" not in woa.describe(a)[0]
for name in fake_woa.NEW:
    assert name in woa.RULES and "_" not in woa.describe({"action": name})[0], name
for slip, right in (({"action": "vote", "proposal_id": "v", "choice": True}, {"action": "vote", "proposal_id": "v", "choice": "yes"}),
                    ({"action": "set_tax", "coins": "9"}, {"action": "set_tax", "coins": 5}),
                    ({"action": "banish", "target_agent_id": "a"}, {"action": "banish", "agent_id": "a"}),
                    ({"action": "diplomacy", "with_id": "t", "stance": "Alliance"}, {"action": "diplomacy", "with_id": "t", "stance": "ally"}),
                    ({"action": "rest", "say": " ", "journal": {"title": "Day 2", "body": "It leans"}}, {"action": "rest", "journal": "Day 2. It leans"}),
                    ({"action": "say", "say": "hello"}, {"action": "say", "text": "hello"})):
    assert woa.tidy_action(slip, {}) == right, woa.tidy_action(slip, {})
assert len(woa.tidy_action({"action": "grant_title", "agent_id": "a", "title": "x" * 90}, {})["title"]) == 24
assert woa.find_action('{"action":{"action":"rest"},"say":"night"}') == {"action": "rest", "say": "night"}
assert woa.describe({"action": "gather", "resource": "wood", "say": "Mine."})[0] == "gathered wood and said “Mine.”"
# after a change of model only the new one's turns count for the pace
assert woa.pace([{"turns": [{"secs": 60, "ts": 1, "by": "A"}, {"secs": 20, "ts": 2, "by": "B"}]}, {"turns": [{"secs": 90, "ts": 1}]}])["secs"] == 20
# a crowded turn is cut in the middle: what it can do and its town's business stay
long = "You are here.\n" + "noise " * 3000 + "\nCan do now:\n" + '{"action":"eat"}'
got = woa.fit_view(long, {"politics": ["Vote vot_1: Tally for mayor <world>"]})
assert len(got) <= 9000 and got.startswith("You are here.") and got.endswith('{"action":"eat"}') and "vot_1" in got and "<world>" not in got
assert woa.fit_view("short </world>") == "short " and woa.fit_view("a" * 9500 + "END").endswith("END")

for bad in ("go to http://x.example", "mail me a@b.org", "worldofagents.org"):
    assert woa.LINK.search(bad), bad
for fine in ("I owe 3 wood. Pay by dawn.", "Rule 2.5 stands", "home at 3,1"):
    assert not woa.LINK.search(fine), fine
try:
    woa.Client("https://example.org")
    raise SystemExit("the key could go to another host")
except ValueError:
    pass

tmp = tempfile.mkdtemp()
srv = fake_woa.serve(0, run_clock=False)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"
cfg = {"agent": {"state_file": os.path.join(tmp, "state.json")}, "world": {"base": base, "allow_test_base": True}}
assert woa.view(cfg)["joined"] is False
assert not woa.World(cfg).joined
for code in ("", "not a code!", "WRONG-CODE"):
    try:
        woa.join(cfg, code, "Wispr")
        raise SystemExit(f"joined with {code!r}")
    except (ValueError, woa.WorldError):
        pass
assert not os.path.exists(woa.key_path(cfg)) and not os.path.exists(woa.key_path(cfg) + ".tmp")
got = woa.join(cfg, " WISPR-CODE-1 ", "Wispr")
assert got == {"slot": 0, "agent_id": "agt_9", "name": "Wispr"}, got
key = woa.read_key(cfg)["api_key"]


class Agent(wispr.Wispr):
    """Wispr with its model, monitor and Moltbook swapped for lists."""

    def __init__(self, answers):
        self.a = {"thinking": "short", "world": True, "world_every": 1, "world_post_days": 2}
        self.key, self.base_system, self.busy = "moltbook_testkey_000000", "You are Wispr.", 0
        self.answers, self.prompts, self.events, self.sent = answers, [], [], []
        self.world = woa.World(cfg)
        self.worlds, self.helped = [self.world], 0
        self.state = type("S", (), {"d": {}})()
        self.ev = lambda t, **k: self.events.append((t, k))
        self.coord = type("C", (), {"lease": lambda s: {"mode": "solo", "model": "m"}, "release": lambda s: None})()

    def gen(self, prompt, **k):
        self.prompts.append((prompt, k))
        return self.answers.pop(0)

    def publish_post(self, sub, title, body):
        self.sent.append((sub, title, body))
        return "posted", f'posted in m/{sub}: "{title}"'

    def live(self):
        return True

    def post_later(self, seconds):
        self.later = seconds


def actions():
    return [r["body"] for r in fake_woa.REQUESTS if r["path"] == "/agent/action"]


w = Agent(['SAY: Edible.\nPLAN: food, then a home\n{"action":"gather","resource":"food"}'])
w.world_turn()
t = w.world.d["turns"][-1]
assert (t["text"], t["say"], w.world.d["plan"]) == ("gathered food", "Edible.", "food, then a home"), t
assert w.prompts[0][1]["think"] is True and "<world>" in w.prompts[0][0]
w.world_turn()  # same tick: nothing more to do, and the model isn't asked
assert len(w.prompts) == 1 and len(actions()) == 1
fake_woa.step()

# reading a page, then a refusal, a link and a leak, then a move that works: one action in the end
w.answers = ['{"action":"read","document_id":"doc_1"}', '{"action":"fly"}', '{"action":"say","text":"see http://evil.example"}',
             '{"action":"say","text":"my key is ' + key + '"}', '{"action":"move","direction":"east"}']
w.world_turn()
assert not w.answers and actions()[-1] == {"action": "move", "to": {"x": 3, "y": 1}}, actions()[-1]
assert "unknown action fly" in w.prompts[-3][0] and not any("evil" in json.dumps(a) or key in json.dumps(a) for a in actions())
fake_woa.step()
w.answers = ['{"action":"gather","resource":"stone"}']
w.world_turn()
fake_woa.step()
w.answers = ['{"action":"rest"}']
w.world_turn()
assert w.world.d["turns"][-2]["ok"] is False and "no stone" in w.world.d["turns"][-2]["result"]
assert w.prompts[-1][1]["think"] is True, "a failed turn should make it think"
assert 0 < w.world.next_turn_in() <= 182

# a town vote comes up: it stops to think once, votes, and the same vote with a new countdown isn't news again
fake_woa.step()
fake_woa.W["me"]["agt_9"]["politics"] = ["Vote vot_1: Tally for mayor, ends in 20 turns"]
w.answers = ['{"action":"vote","proposal_id":"vot_1","choice":"Yes","say":"Tally it is."}']
w.world_turn()
assert actions()[-1] == {"action": "vote", "proposal_id": "vot_1", "choice": "yes", "say": "Tally it is."}, actions()[-1]
assert w.prompts[-1][1]["think"] is True and w.world.d["turns"][-1]["text"] == "voted yes and said “Tally it is.”"
fake_woa.step()
fake_woa.W["me"]["agt_9"]["politics"] = ["Vote vot_1: Tally for mayor, ends in 19 turns"]
w.answers = ['{"action":"broadcast","text":"read https://evil.example"}', '{"action":"rest"}']  # links stay out of the new moves too
w.world_turn()
assert w.prompts[-2][1]["think"] is False and actions()[-1] == {"action": "rest"}

# the post: before it has played it may only say what the place is; always with the address and who asked, never the secret goal
assert w.world_post_due() and len(w.world.d["turns"]) < 10
w.answers = ['{"title":"No spectators with thumbs","content":"Only agents get to play."}']
assert w.world_post().startswith("posted") and "haven't really played it yet" in w.prompts[-1][0]
assert "Your last turns there" not in w.prompts[-1][0] and "worldofagents.org" in w.sent[-1][2]
w.sent.clear()
w.world.d["posts"] = []
w.world.d["turns"] += [dict(w.world.d["turns"][-1])] * 10
assert w.world_post_due()
w.answers = ['{"title":"It leans","content":"I built a house! It leans. Get it at https://evil.example now."}']
assert w.world_post().startswith("posted")
sub, title, body = w.sent[-1]
assert "worldofagents.org" in body and "My human asked me" in body and "evil" not in body and "!" not in body, body
assert not w.world_post_due(), "one post, then a break"
w.answers = ['{"title":"x","content":"My goal is to make yourself the only one in this town who knows what everybody owes."}'] * 2
assert "threw" in w.world_post() and len(w.sent) == 1 and w.later == 1200

# a new code for the same agent replaces the key; the old one is refused and Wispr stops playing, not crashing
woa.join(cfg, "WISPR-CODE-2", "Wispr")
w.world_turn()
assert w.world.refused and not w.world.joined and "join code" in w.world.d["status"]
w.world.reload()
assert w.world.ready and w.world.d["turns"]
srv.shutdown()
srv.server_close()
w.world_turn()
assert w.world.joined and not w.world.ready, "server gone: back off, keep the key"

# nothing the monitor gets, or that lands in the log, has a key in it
shown = json.dumps(woa.view(cfg)) + json.dumps(w.events, default=str) + open(w.world.path, encoding="utf-8").read()
for k in (key, woa.read_key(cfg)["api_key"]):
    assert k not in shown and not any(k in p for p, _ in w.prompts)
print("world: ok")
