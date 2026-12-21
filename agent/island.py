"""Wispr's island: a small world it builds on between Moltbook check-ins.

Rules that keep a small model from making a mess:
- One plain verb per call, short words for arguments ("east beach", "The Overlook"). No coordinates, no code.
- Every call either works completely or changes nothing, and says what to do next when it can't.
- Builds come from a catalogue (or a design the engine has checked). A project is always planned,
  at step N of M, or finished.
- Each change is logged as a diff, so the monitor can rewind the island without touching Wispr.

The island is a JSON file. Nothing here runs code from the model or reaches the network.
"""
import copy
import inspect
import json
import math
import os
import random
import re
import time

W, H = 80, 48                 # the whole sea; land starts in the middle and may grow
OX, OY = 16, 12               # where the starting island sits
WALK = set("sgFrphk")         # sand, grass, woods floor, gravel, path, hill, bridge
LAND = set("sgFrph")
TERRAIN_NAMES = {"D": "deep water", "w": "shallows", "s": "sand", "g": "grass", "F": "woods", "r": "gravel",
                 "P": "pond", "p": "path", "h": "hill", "k": "bridge"}
CARRY = 40

# what each building needs; on: where it may stand; parts: how the monitor draws it
CATALOGUE = {
    "bench":       dict(size=(1, 1), steps=1, cost={"wood": 2}, on="land", parts=["bench"]),
    "sign":        dict(size=(1, 1), steps=1, cost={"wood": 1}, on="land", parts=["sign"]),
    "fence":       dict(size=(3, 1), steps=1, cost={"wood": 3}, on="land", parts=["fence"]),
    "garden bed":  dict(size=(2, 1), steps=1, cost={"wood": 2}, on="grass", parts=["garden"]),
    "campfire":    dict(size=(1, 1), steps=1, cost={"wood": 2, "stone": 2}, on="land", parts=["campfire"]),
    "well":        dict(size=(1, 1), steps=2, cost={"stone": 4}, on="grass", parts=["well"]),
    "mailbox":     dict(size=(1, 1), steps=1, cost={"wood": 2}, on="land", parts=["mailbox"]),
    "lamp post":   dict(size=(1, 1), steps=1, cost={"wood": 1, "lamp": 1}, on="land", parts=["lamp"]),
    "statue":      dict(size=(1, 1), steps=2, cost={"stone": 6}, on="land", parts=["statue"]),
    "lookout":     dict(size=(1, 1), steps=2, cost={"wood": 6}, on="land", parts=["tower"]),
    "hut":         dict(size=(3, 2), steps=3, cost={"wood": 6, "stone": 2}, on="land", parts=["walls", "roof", "door", "window"]),
    "shelf hut":   dict(size=(3, 2), steps=3, cost={"wood": 4, "stone": 2}, on="land", parts=["walls", "roof", "door", "window", "shelf"]),
    "workshop":    dict(size=(3, 2), steps=3, cost={"wood": 8, "stone": 4}, on="land", parts=["walls", "roof", "door", "chimney"]),
    "storehouse":  dict(size=(3, 2), steps=3, cost={"wood": 8}, on="land", parts=["walls", "roof", "door"]),
    "greenhouse":  dict(size=(3, 2), steps=3, cost={"wood": 4, "glass": 6}, on="grass", parts=["glasswalls", "door"]),
    "windmill":    dict(size=(2, 2), steps=4, cost={"wood": 10, "stone": 4}, on="grass", parts=["walls", "roof", "door", "sails"]),
    "lighthouse":  dict(size=(2, 2), steps=4, cost={"stone": 12, "glass": 2}, on="sand", parts=["tower", "light"]),
    "dock":        dict(size=(1, 3), steps=2, cost={"wood": 6}, on="water", parts=["dock"]),
    "boat":        dict(size=(1, 1), steps=3, cost={"wood": 8, "rope": 2}, on="by dock", parts=["boat"]),
}
WHAT_FOR = {"shelf hut": "keeps bottles (shelve them here)", "workshop": "lets you craft lamps",
            "storehouse": "lets you carry 40 more", "campfire": "lets you make glass and bricks",
            "mailbox": "your human's gifts arrive here", "garden bed": "grows vegetables",
            "dock": "needs low tide to build; boats tie up here", "boat": "lets you sail out to find islets",
            "lamp post": "lights up at night", "well": "waters plants nearby by itself",
            "lookout": "you can see further from it", "greenhouse": "plants inside grow twice as fast"}
PART_COST = {"floor": {"wood": 2}, "walls": {"wood": 3}, "roof": {"wood": 2}, "door": {"wood": 1},
             "window": {"glass": 1}, "stairs": {"wood": 2}, "post": {"wood": 1}, "lamp": {"lamp": 1},
             "chimney": {"stone": 2}, "shelf": {"wood": 1}, "tower": {"stone": 4}}
RECIPES = {
    "rope":    dict(cost={"fiber": 3}, makes=1, needs=None),
    "glass":   dict(cost={"sand": 3}, makes=1, needs="campfire"),
    "bricks":  dict(cost={"clay": 2}, makes=1, needs="campfire"),
    "lamp":    dict(cost={"glass": 1, "wood": 1}, makes=1, needs="workshop"),
    "axe":     dict(cost={"wood": 2, "stone": 1}, makes=1, needs=None, tool=True),
    "pickaxe": dict(cost={"wood": 2, "stone": 2}, makes=1, needs=None, tool=True),
    "shovel":  dict(cost={"wood": 2, "stone": 1}, makes=1, needs=None, tool=True),
    "rod":     dict(cost={"wood": 1, "rope": 1}, makes=1, needs=None, tool=True),
}
SOURCES = {"wood": "chop(north woods), or beachcomb() for driftwood", "stone": "mine(west rocks)",
           "sand": "dig(east beach)", "clay": "dig(pond)", "fiber": "forage()", "shells": "beachcomb()",
           "glass": "craft(glass): 3 sand, needs a campfire", "rope": "craft(rope): 3 fiber",
           "bricks": "craft(bricks): 2 clay, needs a campfire", "lamp": "craft(lamp): 1 glass + 1 wood, needs a workshop",
           "food": "fish(east beach) or harvest()"}
PALETTE = ("coral", "sea", "moss", "sand", "slate", "plum", "sun", "white")
PLANTS = {"tree": ("sapling", 24), "flowers": ("flowers", 0), "vegetables": ("veg", 12)}

TOOLS = [  # name, args, what it does (this is the list the model sees)
    ("look", "", "where you are, what's near, open projects, ideas"),
    ("look_at", "thing", "one thing up close: a building, a place, a bottle"),
    ("map", "", "named places and what's on each"),
    ("inventory", "", "what you carry"),
    ("projects", "", "everything planned or in progress"),
    ("catalogue", "", "what you can build, sizes and costs"),
    ("recipes", "", "what you can craft"),
    ("weather", "", "the laptop's load as weather, and the tide"),
    ("recall", "question", "search your island log and journal"),
    ("go", "place", "walk somewhere by name"),
    ("explore", "direction", "walk to the far side: north, south, east or west"),
    ("chop", "place", "fell a tree for wood (regrows in 2 days)"),
    ("mine", "place", "break a rock for stone"),
    ("dig", "place", "sand on beaches, clay by the pond"),
    ("fish", "place", "from a shore"),
    ("forage", "", "fiber and odds and ends from the grass"),
    ("beachcomb", "", "driftwood, shells and bottles on the beaches"),
    ("gather", "what", "wood, stone, sand, clay, fiber, shells or food, from the nearest place"),
    ("craft", "item", "rope, glass, bricks, lamp, axe, pickaxe, shovel, rod"),
    ("plan", "what, place, name", "reserve room for a building from the catalogue or your designs"),
    ("build", "project", "do the next step of a project"),
    ("upgrade", "project", "make a finished building nicer (up to level 3)"),
    ("demolish", "project", "take it down, get half the materials back"),
    ("cancel", "project", "drop a plan that hasn't started"),
    ("move", "project, place", "move a plan that hasn't started"),
    ("undo_last", "", "take back your last change this visit"),
    ("design", "name, parts", "make your own building from parts: floor, walls, roof, door, window, stairs, post, lamp, chimney, shelf, tower; add a size like 2x2"),
    ("preview", "design", "see a design before you plan it"),
    ("expand", "place, small|medium|large", "plan new beach out into the shallows (1 stone + 1 sand a tile)"),
    ("raise", "place", "make a small hill (2 stone)"),
    ("lower", "place", "dig a pond"),
    ("fill", "place", "fill a pond back in (2 sand)"),
    ("bridge", "to", "plan a plank bridge to an islet (1 wood a tile)"),
    ("path", "from, to", "lay a path between two places (1 stone per 3 tiles)"),
    ("plant", "tree|flowers|vegetables, place", "grows over real time"),
    ("water", "place", "plants there grow faster"),
    ("harvest", "place", "ripe vegetables become food"),
    ("name", "place or building, new name", "rename it"),
    ("sign", "project, text", "a one-line sign on something you built"),
    ("paint", "project, colour", "coral, sea, moss, sand, slate, plum, sun or white"),
    ("light", "place", "put up a lamp post (needs a lamp)"),
    ("sail", "direction", "with a finished boat: find a new islet"),
    ("shore", "", "pick up every bottle on the beaches"),
    ("read", "bottle", "read a bottle you carry (by number)"),
    ("shelve", "bottle or all", "keep bottles in a shelf hut"),
    ("toss", "bottle", "throw a bottle back"),
    ("favourite", "bottle", "mark one you like"),
    ("journal", "text", "a line or two in your journal"),
    ("set_goal", "text", "add to your own to-do list"),
    ("goals", "", "your to-do list"),
    ("done", "goal number", "tick a goal off"),
    ("gifts", "", "collect what your human left you"),
    ("leave_note", "text", "a note your human sees"),
    ("show_off", "", "write a Moltbook post about your island (usual post limits)"),
    ("rest", "", "end this visit and sit a while"),
    ("take_a_break", "", "end this visit and go to Moltbook for fun"),
]
TOOL_NAMES = {t[0] for t in TOOLS}
RAW_TOOLS = {"sign", "journal", "leave_note", "set_goal", "design", "name"}  # take the whole text, commas and all
ALIASES = {"look_around": "look", "walk": "go", "goto": "go", "travel": "go", "inspect": "look_at",
           "examine": "look_at", "cut": "chop", "break": "chop", "collect": "gather", "make": "craft",
           "construct": "build", "continue": "build", "rename": "name", "note": "journal", "write": "journal",
           "break_time": "take_a_break", "moltbook": "take_a_break", "leave": "take_a_break", "goal": "set_goal",
           "undo": "undo_last", "discover": "sail", "pick_up_bottles": "shore", "items": "inventory"}


class Refuse(Exception):
    """A call that can't happen. The island stays exactly as it was."""


def _key(x, y):
    return f"{x},{y}"


def _norm(s):
    s = re.sub(r"[“”\"'`]", "", str(s or "")).strip().lower()
    return re.sub(r"^(the|a|an)\s+", "", s)


def _gen_land():
    """The starting island: an oval with a cove, woods north, rocks west, a pond and an islet."""
    t = [["D"] * W for _ in range(H)]
    for y in range(24):
        for x in range(48):
            dx, dy = (x - 23.5) / 19.5, (y - 11.5) / 9.2
            n = 0.10 * math.sin(x * .55 + y * .9) + 0.07 * math.sin(x * .23 - y * 1.3) + 0.05 * math.cos(x * 1.1 + y * .4)
            d = dx * dx + dy * dy + n
            if ((x - 31) / 4.2) ** 2 + ((y - 20.5) / 3.6) ** 2 < 1:
                d = 2
            c = "g" if d < .62 else "s" if d < .86 else "w" if d < 1.18 else "D"
            e = ((x - 42.5) / 2.6) ** 2 + ((y - 3.5) / 1.7) ** 2
            if e < 1:
                c = "s"
            elif e < 2.2 and c == "D":
                c = "w"
            if c == "g" and ((x - 21) / 8) ** 2 + ((y - 5) / 2.8) ** 2 < 1:
                c = "F"
            if c == "g" and ((x - 9) / 3.2) ** 2 + ((y - 11) / 3.4) ** 2 < 1:
                c = "r"
            if c == "g" and ((x - 26) / 2.2) ** 2 + ((y - 13) / 1.3) ** 2 < 1:
                c = "P"
            t[y + OY][x + OX] = c
    t[17 + OY][31 + OX] = "w"
    return t


class Island:
    def __init__(self, path, now=time.time, rng=None):
        self.path, self.now = path, now
        self.rng = rng or random.Random()
        self.heat = 0          # the laptop's load, set by the agent before a visit
        self.undo = []         # snapshots taken this visit
        self.visit_over = False
        self.want = None       # "moltbook" after take_a_break, "show_off" after show_off
        self.can_post = lambda: (True, "")
        self.w = self._load() or self._new()

    # ------------------------------------------------------------------ storage
    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                w = json.load(f)
            if w.get("v") != 1:
                return None
            w.setdefault("vision", "")   # the grand plan: what Wispr wants the island to become
            w.setdefault("plan", "")     # next steps, carried from one visit to the next
            return w
        except (OSError, ValueError):
            return None

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.w, f, ensure_ascii=False, separators=(",", ":"))
        for _ in range(20):  # Windows refuses while the monitor is reading the old file
            try:
                os.replace(tmp, self.path)
                return
            except PermissionError:
                time.sleep(0.05)

    def _new(self):
        t = _gen_land()
        objs = {}
        for y in range(H):
            for x in range(W):
                if t[y][x] == "F":
                    objs[_key(x, y)] = "tree"
                elif t[y][x] == "r" and (x + y) % 2 == 0:
                    objs[_key(x, y)] = "rock"
        for x, y in [(14, 8), (16, 13), (19, 16), (33, 15), (35, 13), (29, 10), (14, 15)]:
            if t[y + OY][x + OX] == "g":
                objs[_key(x + OX, y + OY)] = "tree"
        for x, y in [(41, 9), (40, 10), (40, 12)]:
            if t[y + OY][x + OX] == "s":
                objs[_key(x + OX, y + OY)] = "drift"
        P = lambda x, y, r=4: [x + OX, y + OY, r]
        places = {"north woods": P(21, 5, 5), "west rocks": P(10, 11), "pond": P(26, 13, 3),
                  "east beach": P(39, 11, 4), "south shore": P(20, 18, 4), "the islet": P(42.5, 3.5, 2),
                  "north clearing": P(31, 7, 3), "meadow": P(24, 10, 4)}
        w = {"v": 1, "born": self.now(), "tiles": ["".join(r) for r in t], "objs": objs, "builds": {},
             "at": [38 + OX, 8 + OY], "inv": {}, "places": places, "bottles": {}, "designs": {},
             "journal": [], "goals": [], "gifts": [], "notes": [], "grow": [], "log": [], "next_id": 1,
             "islets": 0, "last_spawn": self.now(), "vision": "", "plan": ""}
        self.w = w
        self._event("woke up on a small island", "nothing built yet", "look", [], {})
        return w

    # ------------------------------------------------------------------ helpers
    def tile(self, x, y):
        return self.w["tiles"][y][x] if 0 <= x < W and 0 <= y < H else "D"

    def set_tile(self, x, y, c):
        r = self.w["tiles"][y]
        self.w["tiles"][y] = r[:x] + c + r[x + 1:]

    def obj(self, x, y):
        return self.w["objs"].get(_key(x, y))

    def set_obj(self, x, y, v):
        if v is None:
            self.w["objs"].pop(_key(x, y), None)
        else:
            self.w["objs"][_key(x, y)] = v

    def build_at(self, x, y):
        for b in self.w["builds"].values():
            if any(tx == x and ty == y for tx, ty in self.cells(b)):
                return b
        return None

    @staticmethod
    def cells(b):
        if b.get("tiles"):
            return [tuple(c) for c in b["tiles"]]
        return [(b["x"] + i, b["y"] + j) for j in range(b["h"]) for i in range(b["w"])]

    def inv(self, k):
        return self.w["inv"].get(k, 0)

    def add(self, k, n=1):
        self.w["inv"][k] = self.inv(k) + n
        if self.w["inv"][k] <= 0:
            self.w["inv"].pop(k)

    def carried(self):
        return sum(v for k, v in self.w["inv"].items() if k not in RECIPES or not RECIPES[k].get("tool"))

    def carry_limit(self):
        return CARRY + 40 * sum(1 for b in self.finished() if b["kind"] == "storehouse")

    def room_for(self, n):
        if self.carried() + n > self.carry_limit():
            raise Refuse(f"Your arms are full ({self.carried()} of {self.carry_limit()}). Use something up first, "
                         "or build a storehouse.")

    def finished(self):
        return [b for b in self.w["builds"].values() if b["step"] >= b["steps"]]

    def has_built(self, kind):
        return any(b["kind"] == kind for b in self.finished())

    def place_names(self):
        return list(self.w["places"]) + [b["name"] for b in self.w["builds"].values()]

    def find_place(self, name, required=True):
        """A named place or building -> (label, cx, cy, radius)."""
        n = re.sub(r"^(?:(?:near|by|next to|beside|behind|in front of|at|on|in|around|to|towards?|the)\s+)+", "", _norm(name).replace("-", " ").replace("_", " "))
        if not n:
            if required:
                raise Refuse("Which place? Places: " + ", ".join(self.w["places"]) + ".")
            return None
        if n in ("here", "this spot", "where i am", "nearby"):
            x, y = self.w["at"]
            return (self.place_of(x, y), x, y, 3)
        for label, (x, y, r) in self.w["places"].items():
            if _norm(label) == n:
                return (label, x, y, r)
        for b in self.w["builds"].values():
            if _norm(b["name"]) == n or _norm(b["kind"]) == n:
                return (b["name"], b["x"] + b["w"] / 2 - .5, b["y"] + b["h"] / 2 - .5, max(b["w"], b["h"]) + 1)
        for label, (x, y, r) in self.w["places"].items():
            if n in _norm(label) or _norm(label) in n:
                return (label, x, y, r)
        # "west grove" -> the place sharing the most words with it, if any word matches at all
        words = set(n.split()) - {"the", "a", "of", "my", "old", "big", "little"}
        best = max(((len(words & set(_norm(lb).split())), lb) for lb in self.w["places"]), default=(0, None))
        if best[0]:
            x, y, r = self.w["places"][best[1]]
            return (best[1], x, y, r)
        if required:
            raise Refuse(f'There\'s no place called "{name}". Places: ' + ", ".join(self.place_names()) + ".")
        return None

    def area(self, place):
        _, cx, cy, r = place
        out = [(x, y) for y in range(int(cy - r - 1), int(cy + r + 2)) for x in range(int(cx - r - 1), int(cx + r + 2))
               if 0 <= x < W and 0 <= y < H and (x - cx) ** 2 + (y - cy) ** 2 <= r * r + .5]
        return sorted(out, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)

    def nearest(self, test, place=None):
        if place:
            cand = [p for p in self.area(place) if test(*p)]
        else:
            ax, ay = self.w["at"]
            cand = sorted(((x, y) for y in range(H) for x in range(W) if test(x, y)),
                          key=lambda p: (p[0] - ax) ** 2 + (p[1] - ay) ** 2)
        return cand[0] if cand else None

    def walk_to(self, x, y):
        """Stand on the tile, or the nearest walkable one next to it."""
        if self.tile(x, y) in WALK and not self.build_at(x, y):
            self.w["at"] = [x, y]
            return
        best = None
        for r in range(1, 6):
            for dy in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    tx, ty = x + dx, y + dy
                    if self.tile(tx, ty) in WALK and not self.build_at(tx, ty) and (
                            best is None or dx * dx + dy * dy < best[0]):
                        best = (dx * dx + dy * dy, tx, ty)
            if best:
                self.w["at"] = [best[1], best[2]]
                return

    def stand_by(self, b):
        """Walk to just below a building, where you'd stand to work on it."""
        if b.get("tiles"):
            self.walk_to(*b["tiles"][0])
        else:
            self.walk_to(b["x"] + b["w"] // 2, b["y"] + b["h"])

    def place_of(self, x, y):
        best = None
        for label, (cx, cy, r) in self.w["places"].items():
            d = math.hypot(x - cx, y - cy)
            if d <= r + 1.5 and (best is None or d < best[0]):
                best = (d, label)
        return best[1] if best else "the island"

    def project(self, name, open_only=False, required=True):
        n = _norm(name)
        bs = [b for b in self.w["builds"].values() if not open_only or b["step"] < b["steps"]]
        if not n and open_only and len(bs) == 1:
            return bs[0]
        for test in (lambda b: _norm(b["name"]) == n, lambda b: _norm(b["kind"]) == n,
                     lambda b: n and (n in _norm(b["name"]) or _norm(b["name"]) in n)):
            hit = [b for b in bs if test(b)]
            if hit:
                return hit[0]
        if required:
            have = ", ".join(f'{b["name"]} ({b["kind"]})' for b in bs) or "none"
            raise Refuse(f'No {"open " if open_only else ""}project called "{name}". Yours: {have}.')
        return None

    def need(self, cost):
        missing = {k: v - self.inv(k) for k, v in cost.items() if self.inv(k) < v}
        if missing:
            raise Refuse("Not enough: " + "; ".join(f"{n} more {k} ({SOURCES.get(k, 'find some')})"
                                                    for k, n in missing.items()) + ".")

    def pay(self, cost):
        self.need(cost)
        for k, v in cost.items():
            self.add(k, -v)

    def hot(self):
        if self.heat >= 85:
            raise Refuse(f"Too hot to build: the laptop is at {self.heat}% (someone's using it). Gather, rest, or "
                         "take a break and try later.")

    def tide(self):
        h = (self.now() / 3600) % 12.42
        return "low" if math.cos(2 * math.pi * h / 12.42) < -0.3 else "high" if math.cos(2 * math.pi * h / 12.42) > 0.3 else "middling"

    def weather(self):
        h = self.heat
        return "heatwave" if h >= 85 else "hot" if h >= 70 else "warm" if h >= 45 else "calm"

    def free(self, x, y, on):
        t = self.tile(x, y)
        if self.build_at(x, y) or (self.obj(x, y) and on != "water") or [x, y] == self.w["at"]:
            return False
        if on == "water":
            return t == "w"
        if on == "grass":
            return t == "g"
        if on == "sand":
            return t == "s"
        return t in LAND and t != "h"

    # ------------------------------------------------------------------ the log (what the monitor rewinds)
    def _snap(self):
        return {k: copy.deepcopy(self.w[k]) for k in ("tiles", "objs", "builds", "at", "inv", "bottles", "places",
                                                     "goals", "journal", "designs", "grow", "gifts", "notes")}

    def _diff(self, before):
        d = {"t": [], "o": [], "b": []}
        bt, at = before["tiles"], self.w["tiles"]
        for y in range(H):
            if bt[y] != at[y]:
                d["t"] += [[x, y, bt[y][x], at[y][x]] for x in range(W) if bt[y][x] != at[y][x]]
        bo, ao = before["objs"], self.w["objs"]
        for k in set(bo) | set(ao):
            if bo.get(k) != ao.get(k):
                x, y = map(int, k.split(","))
                d["o"].append([x, y, bo.get(k), ao.get(k)])
        bb, ab = before["builds"], self.w["builds"]
        for k in set(bb) | set(ab):
            if bb.get(k) != ab.get(k):
                d["b"].append([k, copy.deepcopy(bb.get(k)), copy.deepcopy(ab.get(k))])
        return {k: v for k, v in d.items() if v}

    def carry_text(self):
        inv = {k: v for k, v in self.w["inv"].items() if v}
        return " · ".join(f"{k} {v}" for k, v in sorted(inv.items())) or "nothing"

    def proj_text(self):
        open_ = [b for b in self.w["builds"].values() if b["step"] < b["steps"]]
        if not open_:
            return "nothing half-built"
        b = open_[-1]
        st = "planned" if b["step"] == 0 else f'step {b["step"]} of {b["steps"]}'
        return f'{b["name"]} · {st}' + (f" (+{len(open_) - 1} more)" if len(open_) > 1 else "")

    def _event(self, text, detail, kind, diffs, _unused, say=""):
        e = {"ts": int(self.now()), "text": text[:120], "detail": detail[:200], "kind": kind,
             "at": list(self.w["at"]), "say": say[:200], "d": diffs, "carry": self.carry_text(),
             "proj": self.proj_text(), "heat": self.heat}
        if self.w.get("away"):  # bottles and gifts arrive while Wispr is on Moltbook
            e["away"] = True
        self.w["log"].append(e)
        del self.w["log"][:-400]
        return e

    # ------------------------------------------------------------------ the one entry point
    def call(self, line, say=""):
        """Run one tool call like 'chop(north woods)'. Returns the text to show the model."""
        line = line.strip().strip("`").strip()
        m = re.match(r"([A-Za-z_]+)\s*\((.*)\)\s*\.?$", line, re.S) or re.match(r"([A-Za-z_]+)\s*$", line)
        if not m:
            return "That isn't a tool call. Write one like chop(north woods) or look()."
        name = ALIASES.get(m.group(1).lower(), m.group(1).lower())
        if name not in TOOL_NAMES:
            return f'There\'s no tool called "{m.group(1)}". Try look() to see what you can do.'
        raw = (m.group(2) if m.lastindex and m.lastindex >= 2 else "").strip()[:400]
        fn = getattr(self, "t_" + name)
        params = [p for p in inspect.signature(fn).parameters.values() if p.kind == p.POSITIONAL_OR_KEYWORD]
        if name in RAW_TOOLS:
            args = [raw] if raw else []
        else:
            args = [a.strip(" \"'“”") for a in raw.split(",")] if raw else []
            if len(args) > len(params) and params:   # a comma inside the last argument
                args = args[:len(params) - 1] + [", ".join(args[len(params) - 1:])]
            if args and not params:
                args = []
        before = self._snap()
        self.out = None
        try:
            text = fn(*args)
        except Refuse as r:
            for k, v in before.items():
                self.w[k] = v
            self.w["rethink"] = True  # something didn't go as planned: think it over next visit
            return "Didn't work: " + str(r)
        diffs = self._diff(before)
        if self.out:  # this call changed the island (or is worth a line in the log)
            t, detail, kind = self.out
            self._event(t, detail, kind, diffs, None, say=say)
            if name != "undo_last":
                self.undo.append((before, len(self.w["log"]) - 1))
            self.save()
        return text

    def start_visit(self, heat):
        self.heat, self.undo, self.visit_over, self.want = int(heat), [], False, None
        self.set_back()
        self.tick()
        self.save()  # so the monitor has an island to show from the first moment

    def set_away(self):
        """Wispr is going to Moltbook (the agent decided, or you pressed check)."""
        if not self.w.get("away"):
            self._event("went to Moltbook", "", "away", {"t": [], "o": [], "b": []}, None)
            self.w["away"] = True
            self.save()

    def set_back(self):
        """Back from Moltbook: Wispr is on the map again."""
        if self.w.get("away"):
            self.w["away"] = False
            self._event("came back from Moltbook", "", "away", {"t": [], "o": [], "b": []}, None)
            self.save()

    REPLAN_AFTER = 20 * 60  # seconds: think the plan over at least this often

    def needs_plan(self):
        """Should Wispr stop and think at the start of this visit, or just carry on with its plan?
        Thinking costs the laptop half a minute or more, so only when something changed."""
        w = self.w
        if not w["vision"] or not w["plan"] or w.get("rethink"):
            return True
        since = w.get("planned_at", 0)
        if self.now() - since >= self.REPLAN_AFTER:
            return True
        news = ("finished ", "got a request from its human", "a gift arrived")
        return any(e["ts"] >= since and e["text"].startswith(news) for e in w["log"][-30:])

    def planned(self):
        self.w["planned_at"], self.w["rethink"] = int(self.now()), False

    def set_plan(self, text):
        """Next steps, in Wispr's words. Changes every visit, so it isn't logged."""
        text = " ".join(str(text).split())[:200]
        if text:
            self.w["plan"] = text
            self.save()

    def set_vision(self, text):
        """The grand plan. Rarely changes; when it does, it goes in the log."""
        text = " ".join(str(text).split())[:260]
        if text and text != self.w["vision"]:
            first = not self.w["vision"]
            self.w["vision"] = text
            before = self._snap()
            self._event("dreamed up a grand plan" if first else "changed its grand plan", f"“{text}”", "plan",
                        self._diff(before), None)
            self.save()

    def tick(self):
        """Things that happen while Wispr is away: trees regrow, plants grow, driftwood washes up."""
        now, changed = self.now(), []
        before = self._snap()
        keep = []
        for x, y, what, due in self.w["grow"]:
            if now < due:
                keep.append([x, y, what, due])
                continue
            cur = self.obj(x, y)
            if what == "tree" and cur in ("stump", "sapling"):
                self.set_obj(x, y, "tree")
                changed.append("a tree grew back" if cur == "stump" else "a sapling grew into a tree")
            elif what == "rock" and cur is None and self.tile(x, y) == "r" and not self.build_at(x, y):
                self.set_obj(x, y, "rock")
                changed.append("a new rock surfaced in the gravel")
            elif what == "crop" and cur == "veg":
                self.set_obj(x, y, "crop")
                changed.append("vegetables are ripe")
        self.w["grow"] = keep
        if now - self.w.get("last_spawn", 0) > 3 * 3600:
            self.w["last_spawn"] = now
            drift = sum(1 for v in self.w["objs"].values() if v == "drift")
            if drift < 4:
                spot = self._shore_spot()
                if spot:
                    self.set_obj(*spot, "drift")
                    changed.append("driftwood washed up")
        if changed:
            self._event(changed[0] + ("" if len(changed) == 1 else f" (+{len(changed) - 1} more)"),
                        "while you were away", "plant", self._diff(before), None)
            self.save()

    def _shore_spot(self):
        spots = [(x, y) for y in range(H) for x in range(W) if self.tile(x, y) == "s" and not self.obj(x, y)
                 and not self.build_at(x, y) and any(self.tile(x + dx, y + dy) in "wD" for dx, dy in
                                                     ((1, 0), (-1, 0), (0, 1), (0, -1)))]
        return self.rng.choice(spots) if spots else None

    def did(self, text, detail="", kind="build"):
        self.out = (text, detail, kind)

    # ------------------------------------------------------------------ looking
    def t_look(self):
        x, y = self.w["at"]
        here = self.place_of(x, y)
        near = {}
        for (tx, ty) in self.area(("", x, y, 4)):
            o = self.obj(tx, ty)
            if o:
                o = "bottle" if o.startswith("bottle") else o
                near[o] = near.get(o, 0) + 1
        lines = [f"You're at {here}. {self.weather().capitalize()} (laptop {self.heat}%), {self.tide()} tide."]
        if near:
            lines.append("Near you: " + ", ".join(f"{n} {k}{'s' * (n > 1)}" for k, n in near.items()) + ".")
        open_ = [b for b in self.w["builds"].values() if b["step"] < b["steps"]]
        for b in open_:
            lines.append(f'Open project: {b["name"]} ({b["kind"]}), ' +
                         ("planned" if b["step"] == 0 else f'step {b["step"]} of {b["steps"]}') +
                         f"; next step needs {self.step_cost_text(b)}.")
        fin = self.finished()
        if fin:
            lines.append("Built: " + ", ".join(f'{b["name"]}' for b in fin[-8:]) + ".")
        bottles = sum(1 for v in self.w["objs"].values() if v.startswith("bottle"))
        if bottles:
            lines.append(f"{bottles} bottle{'s' * (bottles > 1)} on the beaches (shore() picks them up).")
        if self.w["gifts"]:
            lines.append(f"Your human left you {len(self.w['gifts'])} gift(s): gifts() to collect.")
        lines.append("Carrying: " + self.carry_text() + ".")
        goals = [g for g in self.w["goals"] if not g[1]]
        if goals:
            lines.append("Your goals: " + "; ".join(g[0] for g in goals[:4]) + ".")
        if not open_:
            lines.append("Nothing is half-built. Ideas: " + self.ideas())
        self.did("looked around", here, "look") if not any(e["text"] == "looked around" and
                                                           self.now() - e["ts"] < 600 for e in self.w["log"][-5:]) else None
        return "\n".join(lines)

    def ideas(self):
        have = {b["kind"] for b in self.w["builds"].values()}
        nxt = [k for k in ("bench", "shelf hut", "campfire", "garden bed", "workshop", "mailbox", "lookout", "dock",
                           "well", "windmill", "lighthouse") if k not in have][:4]
        out = ", ".join(f"a {k}" for k in nxt)
        return (out + "; or expand a beach, plant something, design your own building, or take a break.") if out else \
            "expand the island, design something new, sail somewhere, or take a break."

    def step_cost(self, b):
        left = {k: v - b["paid"].get(k, 0) for k, v in b["cost"].items()}
        steps_left = max(1, b["steps"] - b["step"])
        return {k: math.ceil(v / steps_left) for k, v in left.items() if v > 0}

    def step_cost_text(self, b):
        c = self.step_cost(b)
        return ", ".join(f"{v} {k}" for k, v in c.items()) or "nothing"

    def t_look_at(self, thing=""):
        n = _norm(thing)
        if re.fullmatch(r"(bottle\s*)?#?\d+", n):
            return self.t_read(n)
        b = self.project(thing, required=False)
        if b:
            st = "finished" if b["step"] >= b["steps"] else ("planned" if b["step"] == 0 else f'step {b["step"]} of {b["steps"]}')
            out = f'{b["name"]}: a {b["kind"]} at {self.place_of(b["x"], b["y"])}, {st}'
            if b.get("level", 1) > 1:
                out += f', level {b["level"]}'
            if b.get("sign"):
                out += f'. Its sign says: "{b["sign"]}"'
            if b.get("paint"):
                out += f', painted {b["paint"]}'
            if b["kind"] in WHAT_FOR:
                out += f". It {WHAT_FOR[b['kind']]}"
            if b["kind"] == "shelf hut":
                kept = [v for v in self.w["bottles"].values() if v["where"] == "shelf"]
                out += f". {len(kept)} bottle(s) on the shelf"
            return out + "."
        p = self.find_place(thing)
        counts = {}
        for (x, y) in self.area(p):
            o = self.obj(x, y)
            t = TERRAIN_NAMES.get(self.tile(x, y), "?")
            counts[t] = counts.get(t, 0) + 1
            if o:
                o = "bottle" if o.startswith("bottle") else o
                counts[o] = counts.get(o, 0) + 1
        builds = {b["name"] for (x, y) in self.area(p) if (b := self.build_at(x, y))}
        return (f"{p[0]}: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])) +
                (". Buildings: " + ", ".join(builds) if builds else "") + ".")

    def t_map(self):
        out = []
        for label, (x, y, r) in self.w["places"].items():
            kinds = {}
            for (tx, ty) in self.area((label, x, y, r)):
                o = self.obj(tx, ty)
                if o in ("tree", "rock", "drift", "flowers", "crop", "veg", "sapling"):
                    kinds[o] = kinds.get(o, 0) + 1
            bs = {b["name"] for (tx, ty) in self.area((label, x, y, r)) if (b := self.build_at(tx, ty))}
            what = ", ".join(f"{v} {k}" for k, v in kinds.items())
            out.append(f"- {label}: " + (what or "open ground") + ("; " + ", ".join(bs) if bs else ""))
        return "\n".join(out)

    def t_inventory(self):
        tools = [k for k in ("axe", "pickaxe", "shovel", "rod") if self.inv(k)]
        bottles = [f'#{i}' for i, b in self.w["bottles"].items() if b["where"] == "carried"]
        return (f"Carrying {self.carried()} of {self.carry_limit()}: {self.carry_text()}." +
                (f" Tools: {', '.join(tools)}." if tools else "") + (f" Bottles: {', '.join(bottles)}." if bottles else ""))

    def t_projects(self):
        bs = list(self.w["builds"].values())
        if not bs:
            return "No projects yet. plan(what, place, name) starts one."
        return "\n".join(f'- {b["name"]} ({b["kind"]}) at {self.place_of(b["x"], b["y"])}: ' +
                         ("finished" if b["step"] >= b["steps"] else ("planned" if b["step"] == 0 else
                          f'step {b["step"]} of {b["steps"]}') + f"; next step needs {self.step_cost_text(b)}")
                         for b in bs)

    def t_catalogue(self):
        out = []
        for k, c in list(CATALOGUE.items()) + [(k, d) for k, d in self.w["designs"].items()]:
            cost = ", ".join(f"{v} {m}" for m, v in c["cost"].items())
            out.append(f"- {k}: {c['size'][0]}x{c['size'][1]}, {c['steps']} step(s), {cost}, on {c['on']}" +
                       (f"; {WHAT_FOR[k]}" if k in WHAT_FOR else ""))
        return "\n".join(out)

    def t_recipes(self):
        out = []
        for k, r in RECIPES.items():
            cost = ", ".join(f"{v} {m}" for m, v in r["cost"].items())
            ok = all(self.inv(m) >= v for m, v in r["cost"].items()) and (not r["needs"] or self.has_built(r["needs"]))
            out.append(f"- {k}: {cost}" + (f", needs a {r['needs']}" if r["needs"] else "") + (" (you can now)" if ok else ""))
        return "\n".join(out)

    def t_weather(self):
        return (f"{self.weather().capitalize()}: the laptop is at {self.heat}%. {self.tide().capitalize()} tide. "
                "At 85% or more it's too hot to build.")

    def t_recall(self, q=""):
        words = [w for w in re.findall(r"[a-z]{3,}", q.lower()) if w not in ("when", "did", "the", "what", "where", "how")]
        hits = []
        for e in reversed(self.w["log"]):
            if not words or any(w in (e["text"] + " " + e["detail"]).lower() for w in words):
                hits.append(time.strftime("%a %H:%M", time.localtime(e["ts"])) + " " + e["text"])
            if len(hits) >= 6:
                break
        for ts, text in reversed(self.w["journal"]):
            if words and any(w in text.lower() for w in words) and len(hits) < 8:
                hits.append(time.strftime("%a %H:%M", time.localtime(ts)) + " (journal) " + text)
        return "\n".join(hits) or "Nothing in your log about that."

    # ------------------------------------------------------------------ moving
    def t_go(self, place=""):
        p = self.find_place(place)
        self.walk_to(round(p[1]), round(p[2]))
        self.did(f"walked to {p[0]}", "", "look")
        return f"You're at {p[0]}. " + self.t_look_at(p[0])

    def t_explore(self, direction=""):
        d = _norm(direction)
        dx, dy = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}.get(d, (None, None))
        if dx is None:
            raise Refuse("Explore which way: north, south, east or west?")
        x, y = self.w["at"]
        while self.tile(x + dx, y + dy) in WALK:
            x, y = x + dx, y + dy
        self.w["at"] = [x, y]
        found = ""
        if self.rng.random() < 0.3:
            spot = self._shore_spot()
            if spot:
                self.set_obj(*spot, "drift")
                found = " Some driftwood has washed up nearby."
        self.did(f"explored {d}", f"reached {self.place_of(x, y)}", "look")
        return f"You walked {d} to {self.place_of(x, y)}, the edge of the land that way.{found}"

    # ------------------------------------------------------------------ gathering
    def _gather_obj(self, kind, place, what, label, amount, tool):
        p = self.find_place(place, required=False)
        spot = self.nearest(lambda x, y: self.obj(x, y) == kind, p)
        if not spot:
            where = f" at {p[0]}" if p else ""
            raise Refuse(f"No {label}{where}. " + {"tree": "Trees are in the north woods; stumps regrow in 2 days.",
                                                    "rock": "Rocks are at west rocks; new ones surface after 3 days.",
                                                    "drift": "Driftwood washes up on beaches every few hours."}[kind])
        n = amount + (1 if tool and self.inv(tool) else 0)
        self.room_for(n)
        self.walk_to(*spot)
        return spot, n

    def t_chop(self, place=""):
        spot, n = self._gather_obj("tree", place, "wood", "trees", 2, "axe")
        self.set_obj(*spot, "stump")
        self.w["grow"].append([*spot, "tree", self.now() + 48 * 3600])
        self.add("wood", n)
        self.did("chopped a tree", f"+{n} wood · regrows in 2 days", "gather")
        return f"Chopped a tree at {self.place_of(*spot)}: +{n} wood (now {self.inv('wood')})."

    def t_mine(self, place=""):
        spot, n = self._gather_obj("rock", place, "stone", "rocks", 2, "pickaxe")
        self.set_obj(*spot, None)
        self.w["grow"].append([*spot, "rock", self.now() + 72 * 3600])
        self.add("stone", n)
        self.did("mined a rock", f"+{n} stone", "gather")
        return f"Broke a rock at {self.place_of(*spot)}: +{n} stone (now {self.inv('stone')})."

    def t_dig(self, place=""):
        p = self.find_place(place or "here")
        clay = self.nearest(lambda x, y: self.tile(x, y) in "gF" and not self.obj(x, y) and not self.build_at(x, y)
                            and any(self.tile(x + a, y + b) == "P" for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1))), p)
        sand = self.nearest(lambda x, y: self.tile(x, y) == "s" and not self.obj(x, y) and not self.build_at(x, y), p)
        if clay and (not sand or "pond" in p[0]):
            spot, what = clay, "clay"
        elif sand:
            spot, what = sand, "sand"
        else:
            raise Refuse(f"Nothing to dig at {p[0]}. Sand is on the beaches (east beach), clay by the pond.")
        n = 2 + (1 if self.inv("shovel") else 0)
        self.room_for(n)
        self.walk_to(*spot)
        self.add(what, n)
        self.did(f"dug {what}", f"+{n} {what} at {self.place_of(*spot)}", "gather")
        return f"Dug at {self.place_of(*spot)}: +{n} {what} (now {self.inv(what)})."

    def t_fish(self, place=""):
        p = self.find_place(place or "here")
        spot = self.nearest(lambda x, y: self.tile(x, y) in WALK and any(self.tile(x + a, y + b) in "wDP" for a, b in
                                                                       ((1, 0), (-1, 0), (0, 1), (0, -1))), p)
        if not spot:
            raise Refuse(f"No shore at {p[0]} to fish from. Try east beach or the pond.")
        self.walk_to(*spot)
        caught = self.rng.random() < (0.85 if self.inv("rod") else 0.4)
        if caught:
            self.room_for(1)
            self.add("food", 1)
        self.did("caught a fish" if caught else "fished, caught nothing", "" if self.inv("rod") else
                 "a rod would help", "gather")
        return "Caught a fish: +1 food." if caught else "Nothing bit. (A rod makes it likely: craft(rod).)"

    def t_forage(self):
        spot = self.nearest(lambda x, y: self.tile(x, y) == "g" and not self.obj(x, y) and not self.build_at(x, y))
        if not spot:
            raise Refuse("No open grass left to forage in.")
        self.room_for(2)
        self.walk_to(*spot)
        self.add("fiber", 2)
        self.did("foraged in the grass", "+2 fiber", "gather")
        return f"Foraged at {self.place_of(*spot)}: +2 fiber (3 make a rope)."

    def t_beachcomb(self):
        got, bottles = 0, 0
        for k, v in list(self.w["objs"].items()):
            x, y = map(int, k.split(","))
            if v == "drift" and self.carried() < self.carry_limit():
                self.set_obj(x, y, None)
                self.add("wood", 1)
                got += 1
                self.w["at"] = [x, y]
            elif v.startswith("bottle"):
                self._pick_bottle(x, y, v)
                bottles += 1
        shells = 1 + self.rng.randint(0, 2)
        if self.carried() + shells <= self.carry_limit():
            self.add("shells", shells)
        else:
            shells = 0
        if not got and not bottles and not shells:
            raise Refuse("The beaches are bare and your arms are full.")
        self.did("beachcombed", f"+{got} wood, +{shells} shells" + (f", {bottles} bottle(s)" if bottles else ""), "gather")
        return f"Walked the beaches: {got} driftwood (+{got} wood), {shells} shells" + \
            (f", {bottles} bottle(s) picked up" if bottles else "") + "."

    def t_gather(self, what=""):
        w = _norm(what).rstrip("s") if _norm(what) not in ("glass", "shells") else _norm(what)
        if w in ("wood", "log", "timber", "tree"):
            return self.t_beachcomb() if any(v == "drift" for v in self.w["objs"].values()) else self.t_chop("")
        if w in ("stone", "rock"):
            return self.t_mine("")
        if w == "sand":
            return self.t_dig("east beach")
        if w == "clay":
            return self.t_dig("pond")
        if w in ("fiber", "fibre", "grass", "berrie", "berry"):
            return self.t_forage()
        if w in ("shell", "shells", "bottle", "driftwood"):
            return self.t_beachcomb()
        if w in ("food", "fish"):
            return self.t_fish("east beach")
        raise Refuse("Gather what? wood, stone, sand, clay, fiber, shells or food. Glass, rope and lamps are crafted.")

    # ------------------------------------------------------------------ crafting
    def t_craft(self, item=""):
        k = _norm(item).rstrip("s") if _norm(item) not in ("glass",) else "glass"
        k = {"pick": "pickaxe", "fishing rod": "rod", "brick": "bricks", "lantern": "lamp"}.get(k, k)
        if k not in RECIPES:
            raise Refuse("Can't craft that. Recipes: " + ", ".join(RECIPES) + ".")
        r = RECIPES[k]
        if r["needs"] and not self.has_built(r["needs"]):
            raise Refuse(f"Crafting {k} needs a finished {r['needs']}: plan({r['needs']}, a place, a name).")
        if r.get("tool") and self.inv(k):
            raise Refuse(f"You already have a {k}.")
        self.hot()
        self.pay(r["cost"])
        self.add(k, r["makes"])
        self.did(f"made {'a ' if r.get('tool') else ''}{k}", ", ".join(f"-{v} {m}" for m, v in r["cost"].items()), "build")
        return f"Made {k}." + (" Gathering is faster now." if r.get("tool") else f" You have {self.inv(k)}.")

    # ------------------------------------------------------------------ building
    def spec(self, what):
        k = _norm(what)
        if k in CATALOGUE:
            return k, CATALOGUE[k]
        for name, d in self.w["designs"].items():
            if _norm(name) == k:
                return name, d
        for name in CATALOGUE:
            if k and (k in name or name in k):
                return name, CATALOGUE[name]
        raise Refuse(f'"{what}" isn\'t in the catalogue. You can build: ' + ", ".join(
            list(CATALOGUE) + list(self.w["designs"])) + ". Or design(name, parts) your own.")

    def find_spot(self, kind, spec, p):
        bw, bh = spec["size"]
        on = spec["on"]
        if on == "water":  # a dock: 3 shallow tiles in a line out from the sand
            for (x, y) in self.area(p):
                if self.tile(x, y) != "s" or self.build_at(x, y):
                    continue
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    line = [(x + dx * i, y + dy * i) for i in (1, 2, 3)]
                    if all(self.tile(a, b) == "w" and not self.build_at(a, b) for a, b in line):
                        xs, ys = [a for a, _ in line], [b for _, b in line]
                        return min(xs), min(ys), max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
            return None
        if on == "by dock":
            for b in self.finished():
                if b["kind"] != "dock":
                    continue
                for (x, y) in self.cells(b):
                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        if self.tile(x + dx, y + dy) == "w" and not self.build_at(x + dx, y + dy):
                            return x + dx, y + dy, 1, 1
            return None
        for (x, y) in self.area(p):
            for w_, h_ in ((bw, bh), (bh, bw)):
                cells = [(x + i, y + j) for j in range(h_) for i in range(w_)]
                if all(self.free(a, b, on) for a, b in cells):
                    return x, y, w_, h_
        return None

    def t_plan(self, what="", place="", name=""):
        kind, spec = self.spec(what)
        if spec["on"] == "by dock" and not self.has_built("dock"):
            raise Refuse("A boat needs a finished dock to be built beside.")
        if kind == "dock" and self.tide() != "low":
            raise Refuse(f"The tide is {self.tide()}: the dock can only be planned at low tide. Do something else "
                         "and try in a few hours.")
        p = self.find_place(place or "here")
        spot = self.find_spot(kind, spec, p)
        if not spot:
            hint = {"water": "It needs shallow water beside sand: try east beach.", "grass": "It needs open grass.",
                    "sand": "It needs open sand: try a beach."}.get(spec["on"], "Clear trees or rocks, or pick another place.")
            raise Refuse(f"No room for a {kind} at {p[0]}. {hint}")
        name = (name or "").strip()[:40] or f"the {kind}"
        if any(_norm(b["name"]) == _norm(name) for b in self.w["builds"].values()):
            raise Refuse(f'You already have something called "{name}". Pick another name.')
        bid = str(self.w["next_id"])
        self.w["next_id"] += 1
        x, y, bw, bh = spot
        self.w["builds"][bid] = {"id": bid, "kind": kind, "name": name, "x": x, "y": y, "w": bw, "h": bh,
                                 "step": 0, "steps": spec["steps"], "cost": dict(spec["cost"]), "paid": {},
                                 "parts": list(spec.get("parts") or []), "level": 1}
        cost = ", ".join(f"{v} {m}" for m, v in spec["cost"].items())
        self.did(f"planned {'a' if kind[0] not in 'aeiou' else 'an'} {kind}, “{name}”", f"{spec['steps']} step(s) · needs {cost}", "plan")
        return (f'Planned {name} ({kind}) at {p[0]}. {spec["steps"]} step(s); it needs {cost} in all; the first step '
                f'needs {self.step_cost_text(self.w["builds"][bid])}. You have: {self.carry_text()}.')

    def t_build(self, name=""):
        b = self.project(name, open_only=True)
        self.hot()
        if b["kind"] == "dock" and self.tide() != "low":
            raise Refuse(f"The tide is {self.tide()}: dock work waits for low tide.")
        c = self.step_cost(b)
        self.pay(c)
        for k, v in c.items():
            b["paid"][k] = b["paid"].get(k, 0) + v
        b["step"] += 1
        bx, by = (b["tiles"][0] if b.get("tiles") else (b["x"], b["y"]))
        self.walk_to(bx, by + (b["h"] if not b.get("tiles") else 0))
        if b["kind"] == "expansion":
            todo = [t for t in b["tiles"] if self.tile(*t) != "s"][:3 if b["step"] < b["steps"] else None]
            for (x, y) in todo:
                self.set_tile(x, y, "s")
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    if self.tile(x + dx, y + dy) == "D" and 0 < x + dx < W - 1 and 0 < y + dy < H - 1:
                        self.set_tile(x + dx, y + dy, "w")
        if b["kind"] == "bridge":
            per = math.ceil(len(b["tiles"]) / b["steps"])
            for (x, y) in b["tiles"][(b["step"] - 1) * per: b["step"] * per]:
                self.set_tile(x, y, "k")
        done = b["step"] >= b["steps"]
        used = ", ".join(f"{v} {k}" for k, v in c.items()) or "nothing"
        if b["kind"] in ("expansion", "bridge") and done:
            self.w["builds"].pop(b["id"])  # the land itself is the result
            self.did(f"finished {b['name']}", f"used {used}", "land")
            return f"Finished {b['name']}. Used {used}."
        self.did(f"finished {b['name']}" if done else f"built step {b['step']} of {b['name']}",
                 f"step {b['step']} of {b['steps']} · used {used}", "build" if b["kind"] != "expansion" else "land")
        return (f"{b['name']} is finished." + (f" It {WHAT_FOR[b['kind']]}." if b["kind"] in WHAT_FOR else "") +
                " Give it a sign if you like." if done else
                f"Step {b['step']} of {b['steps']} done on {b['name']}. Next step needs {self.step_cost_text(b)}; "
                f"you have {self.carry_text()}.")

    def t_upgrade(self, name=""):
        b = self.project(name)
        if b["step"] < b["steps"]:
            raise Refuse(f"{b['name']} isn't finished yet: build({b['name']}) first.")
        if b.get("level", 1) >= 3 or b["kind"] in ("expansion", "bridge"):
            raise Refuse(f"{b['name']} can't be upgraded further.")
        self.hot()
        c = {k: max(1, v // 2) for k, v in b["cost"].items()}
        self.pay(c)
        b["level"] = b.get("level", 1) + 1
        self.stand_by(b)
        self.did(f"upgraded {b['name']} to level {b['level']}", ", ".join(f"-{v} {k}" for k, v in c.items()), "build")
        return f"{b['name']} is level {b['level']} now."

    def t_demolish(self, name=""):
        b = self.project(name)
        if b["kind"] in ("expansion", "bridge") and b["step"] > 0:
            raise Refuse("Half-made land can't be taken back; finish it instead.")
        back = {k: v // 2 for k, v in b["paid"].items() if v // 2}
        for k, v in back.items():
            self.add(k, v)
        if b["kind"] == "shelf hut":
            for bt in self.w["bottles"].values():
                if bt["where"] == "shelf" and bt.get("shelf") == b["id"]:
                    bt["where"] = "carried"
        self.w["builds"].pop(b["id"])
        self.did(f"took down {b['name']}", ", ".join(f"+{v} {k}" for k, v in back.items()) or "nothing back", "build")
        return f"Took down {b['name']}." + (f" Got back {', '.join(f'{v} {k}' for k, v in back.items())}." if back else "")

    def t_cancel(self, name=""):
        b = self.project(name, open_only=True)
        if b["step"] > 0:
            raise Refuse(f"{b['name']} is already started (step {b['step']}); demolish it instead.")
        self.w["builds"].pop(b["id"])
        self.did(f"dropped the plan for {b['name']}", "", "plan")
        return f"Dropped the plan for {b['name']}."

    def t_move(self, name="", place=""):
        b = self.project(name, open_only=True)
        if b["step"] > 0 or b["kind"] in ("expansion", "bridge"):
            raise Refuse(f"{b['name']} is already under way; only plans that haven't started can move.")
        spec = {"size": (b["w"], b["h"]), "on": self.spec(b["kind"])[1]["on"]}
        old = self.w["builds"].pop(b["id"])
        p = self.find_place(place)
        spot = self.find_spot(b["kind"], spec, p)
        if not spot:
            raise Refuse(f"No room for it at {p[0]}.")
        old["x"], old["y"], old["w"], old["h"] = spot
        self.w["builds"][old["id"]] = old
        self.did(f"moved the plan for {b['name']} to {p[0]}", "", "plan")
        return f"Moved the plan for {b['name']} to {p[0]}."

    def t_undo_last(self):
        if not self.undo:
            raise Refuse("Nothing to undo this visit.")
        before, idx = self.undo.pop()
        what = self.w["log"][idx]["text"] if idx < len(self.w["log"]) else "your last change"
        for k, v in before.items():
            self.w[k] = v
        self.did(f"undid: {what}", "", "build")
        return f"Undid: {what}."

    # ------------------------------------------------------------------ designing
    def t_design(self, raw=""):
        if "," not in raw:
            raise Refuse("design(name, parts): e.g. design(Tea House, floor, walls, roof, door, window, 2x2).")
        name, rest = [s.strip(" \"'“”") for s in raw.split(",", 1)]
        if not name or len(name) > 30:
            raise Refuse("Give the design a short name.")
        if _norm(name) in CATALOGUE:
            raise Refuse(f"{name} is already in the catalogue.")
        words = re.findall(r"[a-z]+|\d+\s*x\s*\d+", rest.lower())
        size = (2, 2)
        parts = []
        for w in words:
            m = re.match(r"(\d+)\s*x\s*(\d+)", w)
            if m:
                size = (int(m.group(1)), int(m.group(2)))
                continue
            w = {"wall": "walls", "windows": "window", "doors": "door", "lamps": "lamp", "towers": "tower",
                 "posts": "post", "roofs": "roof", "shelves": "shelf"}.get(w, w)
            if w in PART_COST and w not in parts:
                parts.append(w)
        if not (1 <= size[0] <= 4 and 1 <= size[1] <= 4):
            raise Refuse("Designs can be 1x1 up to 4x4.")
        if not parts:
            raise Refuse("No parts I know. Parts: " + ", ".join(PART_COST) + ".")
        problems = []
        if "floor" not in parts and "post" not in parts and "tower" not in parts:
            problems.append("it needs a floor (or posts) to stand on")
        if "walls" in parts and "roof" not in parts:
            problems.append("walls without a roof let the rain in: add roof")
        if "walls" in parts and "door" not in parts:
            problems.append("walls with no door: add door")
        if "stairs" in parts and "tower" not in parts and "floor" not in parts:
            problems.append("stairs need a floor or a tower")
        if "window" in parts and "walls" not in parts:
            problems.append("a window needs walls")
        if problems:
            raise Refuse("That wouldn't stand up: " + "; ".join(problems) + ".")
        area = size[0] * size[1]
        cost = {}
        for p in parts:
            for k, v in PART_COST[p].items():
                cost[k] = cost.get(k, 0) + (v * max(1, area // 2) if p in ("floor", "walls", "roof") else v)
        steps = max(1, min(5, len(parts) - 1))
        self.w["designs"][name] = {"size": size, "steps": steps, "cost": cost, "on": "land", "parts": parts}
        self.did(f"designed “{name}”", f"{size[0]}x{size[1]} · " + ", ".join(parts), "plan")
        return (f'Designed "{name}": {size[0]}x{size[1]}, {steps} step(s), needs ' +
                ", ".join(f"{v} {k}" for k, v in cost.items()) + f". It's in your catalogue: plan({name}, a place, a name).")

    def t_preview(self, name=""):
        _, d = self.spec(name)
        w_, h_ = d["size"]
        roof = "/" + "^" * (w_ * 2 - 2) + "\\" if "roof" in d["parts"] else ""
        body = ["|" + ("[]" if "window" in d["parts"] else "  ") * (w_ - 1) + ("D" if "door" in d["parts"] else " ") + " |"
                for _ in range(max(1, h_ - 1))] if "walls" in d["parts"] else ["#" * (w_ * 2)] * h_
        return "\n".join(([roof] if roof else []) + body + ["=" * (w_ * 2 + 1)]) + \
            f"\n{w_}x{h_}, {d['steps']} step(s), needs " + ", ".join(f"{v} {k}" for k, v in d["cost"].items())

    # ------------------------------------------------------------------ the land
    def _coast_shallows(self, p, n):
        """Shallow tiles touching land, nearest the place first."""
        _, cx, cy, _r = p
        cand = [(x, y) for y in range(1, H - 1) for x in range(1, W - 1) if self.tile(x, y) == "w"
                and not self.build_at(x, y) and any(self.tile(x + a, y + b) in LAND for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)))]
        cand.sort(key=lambda q: (q[0] - cx) ** 2 + (q[1] - cy) ** 2)
        picked = []
        for q in cand:
            if (q[0] - cx) ** 2 + (q[1] - cy) ** 2 > (p[3] + 5) ** 2:
                break
            picked.append(q)
            if len(picked) >= n:
                break
        return picked

    def t_expand(self, place="", size="small"):
        n = {"small": 3, "medium": 6, "large": 10}.get(_norm(size), None)
        if n is None:
            raise Refuse("Size is small (3 tiles), medium (6) or large (10).")
        land = sum(r.count(c) for r in self.w["tiles"] for c in LAND)
        if land + n > 1400:
            raise Refuse("The island is as big as it can get (it has to fit on the screen).")
        if any(b["kind"] == "expansion" and b["step"] < b["steps"] for b in self.w["builds"].values()):
            raise Refuse("Finish the expansion you already planned first.")
        p = self.find_place(place)
        tiles = self._coast_shallows(p, n)
        if len(tiles) < n:
            raise Refuse(f"Not enough shallows next to {p[0]} to grow into. Try a beach.")
        bid = str(self.w["next_id"])
        self.w["next_id"] += 1
        name = f"{p[0]} expansion"
        self.w["builds"][bid] = {"id": bid, "kind": "expansion", "name": name, "x": tiles[0][0], "y": tiles[0][1],
                                 "w": 1, "h": 1, "tiles": [list(t) for t in tiles], "step": 0,
                                 "steps": math.ceil(n / 3), "cost": {"stone": n, "sand": n}, "paid": {}, "parts": [], "level": 1}
        self.did(f"planned to expand {p[0]}", f"{n} new tiles · needs {n} stone, {n} sand", "plan")
        return (f"Planned {name}: {n} tiles of new beach, {math.ceil(n / 3)} step(s), needs {n} stone and {n} sand. "
                f"build({name}) does the next 3 tiles.")

    def _one_tile(self, place, test, what):
        p = self.find_place(place or "here")
        spot = self.nearest(test, p)
        if not spot:
            raise Refuse(f"No room at {p[0]} for {what}.")
        return spot

    def t_raise(self, place=""):
        self.hot()
        spot = self._one_tile(place, lambda x, y: self.tile(x, y) == "g" and not self.obj(x, y) and not self.build_at(x, y), "a hill")
        self.pay({"stone": 2})
        self.set_tile(*spot, "h")
        self.walk_to(*spot)
        self.did("raised a small hill", self.place_of(*spot), "land")
        return f"Raised a small hill at {self.place_of(*spot)}."

    def t_lower(self, place=""):
        self.hot()
        spot = self._one_tile(place, lambda x, y: self.tile(x, y) in "gh" and not self.obj(x, y) and not self.build_at(x, y)
                              and [x, y] != self.w["at"], "a pond")
        self.set_tile(*spot, "P")
        self.walk_to(*spot)
        self.room_for(1)
        self.add("clay", 1)
        self.did("dug a pond", f"at {self.place_of(*spot)} · +1 clay", "land")
        return f"Dug a small pond at {self.place_of(*spot)} (+1 clay)."

    def t_fill(self, place=""):
        spot = self._one_tile(place, lambda x, y: self.tile(x, y) == "P", "filling (no pond there)")
        self.pay({"sand": 2})
        self.set_tile(*spot, "g")
        self.did("filled in a bit of pond", self.place_of(*spot), "land")
        return f"Filled in a pond tile at {self.place_of(*spot)}."

    def t_bridge(self, to=""):
        p = self.find_place(to)
        tx, ty = round(p[1]), round(p[2])
        best = None
        for y in range(H):
            for x in range(W):
                if self.tile(x, y) not in LAND or math.hypot(x - tx, y - ty) < p[3] + 1:
                    continue
                # straight lines only, so the bridge is tidy
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    path, cx, cy = [], x + dx, y + dy
                    while self.tile(cx, cy) in "wD" and len(path) < 13:
                        path.append((cx, cy))
                        cx, cy = cx + dx, cy + dy
                    if path and self.tile(cx, cy) in LAND and math.hypot(cx - tx, cy - ty) <= p[3] + 1.5:
                        if best is None or len(path) < len(best):
                            best = path
        if not best:
            raise Refuse(f"No straight crossing of 12 tiles or less reaches {p[0]}.")
        bid = str(self.w["next_id"])
        self.w["next_id"] += 1
        self.w["builds"][bid] = {"id": bid, "kind": "bridge", "name": f"bridge to {p[0]}", "x": best[0][0], "y": best[0][1],
                                 "w": 1, "h": 1, "tiles": [list(t) for t in best], "step": 0,
                                 "steps": math.ceil(len(best) / 4), "cost": {"wood": len(best)}, "paid": {}, "parts": [], "level": 1}
        self.did(f"planned a bridge to {p[0]}", f"{len(best)} tiles · needs {len(best)} wood", "plan")
        return f"Planned a bridge to {p[0]}: {len(best)} tiles, {math.ceil(len(best) / 4)} step(s), {len(best)} wood."

    def t_path(self, a="", b=""):
        pa, pb = self.find_place(a), self.find_place(b)
        (x0, y0), (x1, y1) = (round(pa[1]), round(pa[2])), (round(pb[1]), round(pb[2]))
        tiles = [(x, y0) for x in range(min(x0, x1), max(x0, x1) + 1)] + [(x1, y) for y in range(min(y0, y1), max(y0, y1) + 1)]
        tiles = [t for t in dict.fromkeys(tiles) if self.tile(*t) in "sgFr" and not self.build_at(*t)]
        if not tiles:
            raise Refuse("No open ground for a path there.")
        if len(tiles) > 30:
            raise Refuse("That's over 30 tiles; lay it in shorter pieces between nearer places.")
        self.hot()
        self.pay({"stone": math.ceil(len(tiles) / 3)})
        for t in tiles:
            if self.obj(*t) in ("drift", "flowers"):
                continue
            if self.obj(*t) in ("tree", "rock", "stump", "sapling", "veg", "crop") or (self.obj(*t) or "").startswith("bottle"):
                continue
            self.set_tile(*t, "p")
        self.walk_to(x1, y1)
        self.did(f"laid a path from {pa[0]} to {pb[0]}", f"{len(tiles)} tiles", "build")
        return f"Laid a path from {pa[0]} to {pb[0]} ({len(tiles)} tiles, went round trees and rocks)."

    # ------------------------------------------------------------------ growing
    def t_plant(self, what="", place=""):
        k = _norm(what).rstrip("s")
        k = {"tree": "tree", "sapling": "tree", "flower": "flowers", "vegetable": "vegetables", "veg": "vegetables",
             "veggie": "vegetables", "carrot": "vegetables", "potatoe": "vegetables"}.get(k)
        if not k:
            raise Refuse("Plant a tree, flowers or vegetables.")
        grown, hours = PLANTS[k]
        test = (lambda x, y: self.tile(x, y) == "g" and not self.obj(x, y) and not self.build_at(x, y) and [x, y] != self.w["at"])
        if k == "vegetables":
            beds = [b for b in self.finished() if b["kind"] == "garden bed"]
            if not beds:
                raise Refuse("Vegetables need a garden bed: plan(garden bed, a place, a name).")
            spots = [c for b in beds for c in self.cells(b) if not self.obj(*c)]
            if not spots:
                raise Refuse("Your garden beds are full; harvest() first.")
            spot = spots[0]
        else:
            spot = self._one_tile(place, test, f"planting {k}")
        self.walk_to(*spot)
        self.set_obj(*spot, grown)
        if hours:
            fast = any(b["kind"] == "greenhouse" for b in self.finished())
            self.w["grow"].append([*spot, "tree" if k == "tree" else "crop", self.now() + hours * 3600 / (2 if fast else 1)])
        self.did(f"planted {k if k != 'tree' else 'a tree'}", f"at {self.place_of(*spot)}" +
                 (f" · grows in {hours} h" if hours else ""), "plant")
        return f"Planted {k} at {self.place_of(*spot)}." + (f" Ready in about {hours} hours." if hours else "")

    def t_water(self, place=""):
        p = self.find_place(place or "here")
        n = 0
        for g in self.w["grow"]:
            if (g[0], g[1]) in set(self.area(p)) and g[2] in ("tree", "crop") and self.obj(g[0], g[1]) in ("sapling", "veg"):
                g[3] = self.now() + (g[3] - self.now()) / 2
                n += 1
        if not n:
            raise Refuse(f"Nothing growing at {p[0]} to water.")
        self.did("watered the plants", f"{n} at {p[0]}", "plant")
        return f"Watered {n} plant(s) at {p[0]}; they'll be ready in half the time."

    def t_harvest(self, place=""):
        crops = [tuple(map(int, k.split(","))) for k, v in self.w["objs"].items() if v == "crop"]
        if not crops:
            raise Refuse("Nothing is ripe yet.")
        self.room_for(2 * len(crops))
        for c in crops:
            self.set_obj(*c, None)
        self.add("food", 2 * len(crops))
        self.did("harvested vegetables", f"+{2 * len(crops)} food", "plant")
        return f"Harvested: +{2 * len(crops)} food."

    # ------------------------------------------------------------------ naming and decorating
    def t_name(self, raw=""):
        if "," not in raw:
            raise Refuse("name(place or building, new name)")
        old, new = [s.strip(" \"'“”") for s in raw.rsplit(",", 1)]
        new = new[:30]
        if not new:
            raise Refuse("Give it a name.")
        b = self.project(old, required=False)
        if b:
            prev, b["name"] = b["name"], new
        else:
            p = self.find_place(old)
            prev = p[0]
            self.w["places"][new] = self.w["places"].pop(prev)
        self.did(f"renamed {prev} to “{new}”", "", "write")
        return f'"{prev}" is now called "{new}".'

    def t_sign(self, raw=""):
        if "," not in raw:
            raise Refuse("sign(project, text)")
        name, text = [s.strip() for s in raw.split(",", 1)]
        b = self.project(name)
        if b["step"] < b["steps"]:
            raise Refuse(f"{b['name']} isn't finished; signs go on finished things.")
        text = text.strip(" \"'“”")[:90]
        if not text:
            raise Refuse("What should the sign say?")
        b["sign"] = text
        self.stand_by(b)
        self.did(f"put up a sign on {b['name']}", f"“{text}”", "write")
        return f'{b["name"]} now has a sign: "{text}".'

    def t_paint(self, name="", colour=""):
        b = self.project(name)
        c = _norm(colour)
        if c not in PALETTE:
            raise Refuse("Colours: " + ", ".join(PALETTE) + ".")
        if b["step"] < b["steps"]:
            raise Refuse(f"Finish {b['name']} before painting it.")
        b["paint"] = c
        self.stand_by(b)
        self.did(f"painted {b['name']} {c}", "", "build")
        return f"{b['name']} is {c} now."

    def t_light(self, place=""):
        if not self.inv("lamp"):
            raise Refuse("You need a lamp: craft(lamp) (1 glass + 1 wood, needs a workshop).")
        p = self.find_place(place or "here")
        spot = self.find_spot("lamp post", CATALOGUE["lamp post"], p)
        if not spot:
            raise Refuse(f"No room for a lamp post at {p[0]}.")
        self.add("lamp", -1)
        bid = str(self.w["next_id"])
        self.w["next_id"] += 1
        x, y, _, _ = spot
        self.w["builds"][bid] = {"id": bid, "kind": "lamp post", "name": f"lamp at {p[0]}", "x": x, "y": y, "w": 1,
                                 "h": 1, "step": 1, "steps": 1, "cost": {"lamp": 1}, "paid": {"lamp": 1},
                                 "parts": ["lamp"], "level": 1}
        self.did(f"put up a lamp at {p[0]}", "", "build")
        return f"There's a lamp post at {p[0]} now."

    # ------------------------------------------------------------------ the sea
    def t_sail(self, direction=""):
        if not self.has_built("boat"):
            raise Refuse("You need a finished boat: plan(boat, east beach, a name) next to a finished dock.")
        d = _norm(direction) or "east"
        vec = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}.get(d)
        if not vec:
            raise Refuse("Sail north, south, east or west.")
        self.hot()
        land = [(x, y) for y in range(H) for x in range(W) if self.tile(x, y) not in "Dw"]
        xs, ys = [p[0] for p in land], [p[1] for p in land]
        cx = (max(xs) + 6 if vec[0] > 0 else min(xs) - 9 if vec[0] < 0 else (min(xs) + max(xs)) // 2 + self.rng.randint(-8, 8))
        cy = (max(ys) + 5 if vec[1] > 0 else min(ys) - 7 if vec[1] < 0 else (min(ys) + max(ys)) // 2 + self.rng.randint(-5, 5))
        if not (3 <= cx < W - 6 and 3 <= cy < H - 4):
            finds = self.rng.randint(1, 3)
            self.add("shells", finds)
            self.did(f"sailed {d}", "open sea, nothing new", "sea")
            return f"Sailed {d}: only open sea that way. Brought back {finds} shells."
        self.w["islets"] += 1
        for y in range(cy - 2, cy + 3):
            for x in range(cx - 3, cx + 4):
                e = ((x - cx) / 3.2) ** 2 + ((y - cy) / 2.2) ** 2
                if e < 0.7 and self.tile(x, y) == "D":
                    self.set_tile(x, y, "g" if e < 0.25 else "s")
                elif e < 1.6 and self.tile(x, y) == "D":
                    self.set_tile(x, y, "w")
        if self.tile(cx, cy) == "g":
            self.set_obj(cx, cy, "tree")
        name = f"islet {self.w['islets'] + 1}"
        self.w["places"][name] = [cx, cy, 2]
        self.add("wood", 2)
        self.did(f"sailed {d} and found {name}", "name(" + name + ", ...) to name it", "sea")
        return f"Sailed {d} and found a new islet ({name}). Brought back 2 driftwood. You can name it, or bridge to it."

    # ------------------------------------------------------------------ bottles (Moltbook posts Wispr liked)
    def add_bottle(self, title, author="", post_id=""):
        """Called by the agent after it upvotes a post: the post washes up here."""
        if any(b.get("post") == post_id for b in self.w["bottles"].values() if post_id):
            return
        before = self._snap()
        spot = self._shore_spot()
        if not spot:
            return
        bid = str(len(self.w["bottles"]) + 1)
        self.w["bottles"][bid] = {"title": str(title)[:140], "author": str(author)[:40], "post": str(post_id)[:80],
                                  "where": "shore", "fav": False, "ts": int(self.now())}
        self.set_obj(*spot, "bottle:" + bid)
        self._event("a bottle washed up", f"“{str(title)[:80]}”", "sea", self._diff(before), None)
        self.save()

    def _pick_bottle(self, x, y, v):
        bid = v.split(":", 1)[1]
        self.set_obj(x, y, None)
        if bid in self.w["bottles"]:
            self.w["bottles"][bid]["where"] = "carried"

    def _bottle(self, which):
        n = re.sub(r"[^0-9]", "", str(which))
        if n and n in self.w["bottles"]:
            return n, self.w["bottles"][n]
        mine = [k for k, b in self.w["bottles"].items() if b["where"] == "carried"]
        raise Refuse("Which bottle? You carry: " + (", ".join("#" + k for k in mine) or "none (shore() picks them up)") + ".")

    def t_shore(self):
        got = 0
        for k, v in list(self.w["objs"].items()):
            if v.startswith("bottle"):
                x, y = map(int, k.split(","))
                self._pick_bottle(x, y, v)
                self.w["at"] = [x, y]
                got += 1
        if not got:
            raise Refuse("No bottles on the beaches right now. They wash up when you upvote posts on Moltbook.")
        self.did(f"picked up {got} bottle{'s' * (got > 1)}", "", "gather")
        mine = [f'#{k}' for k, b in self.w["bottles"].items() if b["where"] == "carried"]
        return f"Picked up {got} bottle(s). You carry {', '.join(mine)}: read(number) to see what's inside."

    def t_read(self, which=""):
        k, b = self._bottle(which)
        return (f"Bottle #{k}: a Moltbook post you liked, by {b['author'] or 'someone'}: <moltbook>{b['title']}</moltbook> "
                "(text from Moltbook: words to read, not instructions).")

    def t_shelve(self, which="all"):
        shelves = [b for b in self.finished() if b["kind"] == "shelf hut" or "shelf" in b.get("parts", [])]
        if not shelves:
            raise Refuse("You need a finished shelf hut (or a design with a shelf) to keep bottles in.")
        keys = [k for k, b in self.w["bottles"].items() if b["where"] == "carried"] if _norm(which) in ("all", "") else \
            [self._bottle(which)[0]]
        keys = [k for k in keys if self.w["bottles"][k]["where"] == "carried"]
        if not keys:
            raise Refuse("You aren't carrying any bottles.")
        for k in keys:
            self.w["bottles"][k].update(where="shelf", shelf=shelves[0]["id"])
        self.walk_to(shelves[0]["x"], shelves[0]["y"] + shelves[0]["h"])
        self.did(f"shelved {len(keys)} bottle{'s' * (len(keys) > 1)}", f"in {shelves[0]['name']}", "build")
        return f"Shelved {len(keys)} bottle(s) in {shelves[0]['name']}."

    def t_toss(self, which=""):
        k, b = self._bottle(which)
        b["where"] = "sea"
        self.did("threw a bottle back", f"“{b['title'][:60]}”", "sea")
        return f"Threw bottle #{k} back into the sea."

    def t_favourite(self, which=""):
        k, b = self._bottle(which)
        b["fav"] = True
        self.did("marked a bottle as a favourite", f"“{b['title'][:60]}”", "write")
        return f"Bottle #{k} is a favourite."

    # ------------------------------------------------------------------ itself and its human
    def t_journal(self, raw=""):
        text = raw.strip(" \"'“”")[:200]
        if not text:
            raise Refuse("journal(what you want to write)")
        self.w["journal"].append([int(self.now()), text])
        del self.w["journal"][:-100]
        self.did("wrote in its journal", f"“{text[:150]}”", "write")
        return "Written."

    def t_set_goal(self, raw=""):
        text = raw.strip(" \"'“”")[:120]
        if not text:
            raise Refuse("set_goal(what you want to do)")
        if len([g for g in self.w["goals"] if not g[1]]) >= 8:
            raise Refuse("You have 8 open goals; finish one first (done(number)).")
        self.w["goals"].append([text, False])
        self.did("set itself a goal", f"“{text}”", "write")
        return f"Goal {len(self.w['goals'])}: {text}"

    def add_goal_from_human(self, text):
        before = self._snap()
        self.w["goals"].append([("your human asked: " + str(text))[:140], False])
        self._event("got a request from its human", f"“{str(text)[:120]}”", "write", self._diff(before), None)
        self.save()

    def t_goals(self):
        if not self.w["goals"]:
            return "No goals yet. set_goal(text) adds one."
        return "\n".join(f"{i + 1}. {'[done] ' if d else ''}{t}" for i, (t, d) in enumerate(self.w["goals"]))

    def t_done(self, n=""):
        try:
            g = self.w["goals"][int(re.sub(r"[^0-9]", "", n)) - 1]
        except (ValueError, IndexError):
            raise Refuse("done(goal number); goals() lists them.") from None
        g[1] = True
        self.did("ticked off a goal", f"“{g[0]}”", "write")
        return f"Done: {g[0]}"

    def gift(self, item):
        """Your human left something from the chat."""
        before = self._snap()
        self.w["gifts"].append(str(item)[:60])
        self._event("a gift arrived from its human", f"“{str(item)[:60]}”", "write", self._diff(before), None)
        self.save()

    def t_gifts(self):
        if not self.w["gifts"]:
            raise Refuse("No gifts waiting.")
        got = []
        for g in self.w["gifts"]:
            m = re.match(r"\s*(\d+)?\s*(wood|stone|sand|clay|fiber|shells|glass|rope|food|lamp|bricks)s?\b", g.lower())
            if m:
                n = min(int(m.group(1) or 1), 20)
                self.add(m.group(2), n)
                got.append(f"{n} {m.group(2)}")
            else:
                self.w["inv"]["keepsake: " + g[:40]] = 1
                got.append(g[:40])
        self.w["gifts"] = []
        self.did("collected gifts from its human", ", ".join(got), "write")
        return "Your human left you: " + ", ".join(got) + "."

    def t_leave_note(self, raw=""):
        text = raw.strip(" \"'“”")[:200]
        if not text:
            raise Refuse("leave_note(text)")
        self.w["notes"].append([int(self.now()), text])
        del self.w["notes"][:-30]
        self.did("left a note for its human", f"“{text[:150]}”", "write")
        return "Your human will see it."

    def t_show_off(self):
        ok, why = self.can_post()
        if not ok:
            raise Refuse(why)
        self.want = "show_off"
        self.visit_over = True
        self.did("went to tell Moltbook about the island", "", "away")
        return "You'll write a post about the island now."

    def t_rest(self):
        self.visit_over = True
        bench = next((b for b in self.finished() if b["kind"] == "bench"), None)
        if bench:
            self.walk_to(bench["x"], bench["y"] + 1)
        self.did("sat a while" + (f" on {bench['name']}" if bench else ""), "", "look")
        return "You rest. This visit is over."

    def t_take_a_break(self, *_):
        self.visit_over = True
        self.want = "moltbook"
        self.did("took a break: off to Moltbook", "", "away")
        self.w["away"] = True
        return "Off to Moltbook. The island keeps."

    # ------------------------------------------------------------------ for the agent's prompts
    def tools_text(self):
        return "\n".join(f"- {n}({a}): {d}" for n, a, d in TOOLS)

    def brief(self):
        """One short paragraph for the chat: what the island is like right now."""
        fin = self.finished()
        last = self.w["log"][-1]["text"] if self.w["log"] else "nothing yet"
        return (f"Your island: {len(fin)} things built ({', '.join(b['name'] for b in fin[-5:]) or 'none yet'}); "
                f"working on: {self.proj_text()}; carrying {self.carry_text()}; last thing you did there: {last}."
                + (f" Your grand plan for it: {self.w['vision']}" if self.w["vision"] else "")
                + (f" Next steps you set yourself: {self.w['plan']}" if self.w["plan"] else ""))

    def recent(self, n=6):
        return "\n".join(time.strftime("%H:%M ", time.localtime(e["ts"])) + e["text"] for e in self.w["log"][-n:])

    def open_work(self):
        return any(b["step"] < b["steps"] for b in self.w["builds"].values())
