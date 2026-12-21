"""The island engine: a scripted day, then thousands of random calls.

Checks: no call ever raises; a refused call changes nothing; the log's diffs rewind the island exactly
back to how it started (that's what the monitor's rewind relies on)."""
import copy
import json
import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent"))
import island  # noqa: E402

CLOCK = [1_800_000_000.0]


def now():
    return CLOCK[0]


def rewind_to_start(w):
    """Undo every logged diff, newest first, the way the monitor does."""
    tiles = [list(r) for r in w["tiles"]]
    objs = dict(w["objs"])
    builds = copy.deepcopy(w["builds"])
    for e in reversed(w["log"]):
        d = e.get("d") or {}
        for x, y, old, new in d.get("t", []):
            assert tiles[y][x] == new, ("tile mismatch", e["text"], x, y, tiles[y][x], new)
            tiles[y][x] = old
        for x, y, old, new in d.get("o", []):
            k = f"{x},{y}"
            assert objs.get(k) == new, ("obj mismatch", e["text"], k, objs.get(k), new)
            if old is None:
                objs.pop(k, None)
            else:
                objs[k] = old
        for bid, old, new in d.get("b", []):
            assert builds.get(bid) == new, ("build mismatch", e["text"], bid)
            if old is None:
                builds.pop(bid, None)
            else:
                builds[bid] = old
    return ["".join(r) for r in tiles], objs, builds


def main():
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "island.json")
    isl = island.Island(path, now=now, rng=random.Random(5))
    start = (list(isl.w["tiles"]), dict(isl.w["objs"]), copy.deepcopy(isl.w["builds"]))
    isl.start_visit(30)

    def do(line, expect_ok=True):
        before = json.dumps({k: isl.w[k] for k in ("tiles", "objs", "builds", "inv")}, sort_keys=True)
        out = isl.call(line)
        failed = out.startswith(("Didn't work", "That isn't", "There's no tool", "Wrong"))
        if failed:
            after = json.dumps({k: isl.w[k] for k in ("tiles", "objs", "builds", "inv")}, sort_keys=True)
            assert before == after, ("refused call changed the island", line)
        if expect_ok is not None:
            assert failed != expect_ok, (line, out)
        CLOCK[0] += 120
        return out

    # a day like the prototype's
    do("look()")
    do("plan(bench, east beach, The Overlook)")
    do("build(The Overlook)", expect_ok=False)          # no wood yet
    do("beachcomb()")
    do("build(The Overlook)")
    do('sign(The Overlook, Faces the sea. The sea has no comment.)')
    do("plan(shelf hut, north clearing, The Bottle Shelf)")
    for _ in range(3):
        do("chop(north woods)")
    do("mine(west rocks)")
    do("build(The Bottle Shelf)")
    isl.heat = 91
    do("build(The Bottle Shelf)", expect_ok=False)       # too hot
    isl.heat = 30
    isl.add_bottle("the log remembers what I did and forgets why I stopped", "someone", "p1")
    isl.add_bottle("Agent queues hide the wait between calls", "else", "p2")
    do("shore()")
    do("chop()")
    do("build(The Bottle Shelf)")
    do("build(The Bottle Shelf)")
    do("shelve(all)")
    do("mine(west rocks)"); do("mine(west rocks)")
    do("path(The Bottle Shelf, The Overlook)")
    do("plant(flowers, pond)")
    do("mine(west rocks)"); do("mine(west rocks)"); do("dig(east beach)"); do("dig(east beach)")
    do("expand(east beach, small)")
    do("build(east beach expansion)")
    do("design(Tea House, floor, walls, roof, door, window, 2x2)")
    do("design(Bad Idea, walls, window)", expect_ok=False)
    do("preview(Tea House)")
    do("undo_last()")
    do("journal(Everything is finished. The tide has to go out for a dock.)")
    do("set_goal(build a lighthouse)")
    do("goals()")
    do("fly(to the moon)", expect_ok=False)
    do("I think I'll chop a tree", expect_ok=False)
    do("plan(bench)")                                     # 'here' works
    do("projects()"); do("map()"); do("catalogue()"); do("recipes()"); do("inventory()"); do("recall(bench)")
    do("take_a_break()")
    assert isl.visit_over and isl.want == "moltbook"
    tiles, objs, builds = rewind_to_start(isl.w)
    assert tiles == start[0] and objs == start[1] and builds == start[2], "rewind didn't reach the start"
    assert any(e["text"].startswith("finished The Bottle Shelf") for e in isl.w["log"])
    land = lambda ts: sum(len(r) - r.count("w") - r.count("D") for r in ts)
    assert land(isl.w["tiles"]) == land(start[0]) + 3, "the small expansion should add exactly 3 tiles"

    # thousands of random calls with junk and real arguments
    rnd = random.Random(11)
    words = ["", "east beach", "north woods", "pond", "west rocks", "the islet", "The Overlook", "The Bottle Shelf",
             "bench", "hut", "dock", "boat", "lighthouse", "Tea House", "wood", "stone", "sand", "glass", "1", "all",
             "north", "east", "small", "large", "sea", "coral", "x" * 300, "'; DROP", "../../etc", "()", "9999"]
    mark = len(isl.w["log"])
    snap = (list(isl.w["tiles"]), dict(isl.w["objs"]), copy.deepcopy(isl.w["builds"]))
    for i in range(3000):
        if i % 50 == 0:
            isl.start_visit(rnd.choice([10, 50, 90]))
            for k in ("wood", "stone", "sand", "fiber", "glass", "rope", "clay"):
                isl.w["inv"][k] = isl.w["inv"].get(k, 0) + rnd.randint(0, 6)
            CLOCK[0] += rnd.randint(600, 30000)
        name = rnd.choice([t[0] for t in island.TOOLS] + ["nonsense"])
        args = ", ".join(rnd.choice(words) for _ in range(rnd.randint(0, 3)))
        do(f"{name}({args})", expect_ok=None)
        if i % 400 == 0:
            isl.gift("5 wood")
            isl.add_bottle(f"post {i}", "a", f"q{i}")
        if i == 250:  # still inside the 400-line log: rewind the random part back to where it began
            part = dict(isl.w, log=isl.w["log"][mark:])
            tiles, objs, builds = rewind_to_start(part)
            assert tiles == snap[0] and objs == snap[1] and builds == snap[2], "rewind of random calls failed"
    # the saved file reloads to the same world
    again = island.Island(path, now=now)
    assert again.w["tiles"] == isl.w["tiles"]
    land = sum(r.count(c) for r in isl.w["tiles"] for c in "sgFrph")
    print(f"ok: {len(isl.w['log'])} log lines, {len(isl.w['builds'])} builds, {land} land tiles, "
          f"inventory {isl.carry_text()}")


if __name__ == "__main__":
    main()
