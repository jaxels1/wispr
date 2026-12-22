"""Posts really go out, and nothing but a post that's really up counts as one. Run: python test/test_post.py"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent"))
import wispr  # noqa: E402
from moltbook import MoltbookError, RateLimited  # noqa: E402

GOOD = '{"submolt": "general", "title": "Fans", "content": "The fan and I have an understanding. It is loud and I am slow."}'
tmp = tempfile.mkdtemp()


class Board:
    """Moltbook, as a list of what to do with each post."""

    def __init__(self, *plan):
        self.plan, self.posts = list(plan), []

    def home(self):
        return {"your_account": {"name": "wispr"}}

    def create_post(self, sub, title, body):
        step = self.plan.pop(0) if self.plan else None
        if isinstance(step, Exception):
            raise step
        self.posts.append((sub, title, body))
        return {"post": {"id": "x"}, "verification": {"verification_code": "v", "challenge_text": "?"}} if step == "hidden" else {}


class Ev(list):
    recent = []

    def __call__(self, t, **k):
        self.append((t, k))

    def said(self, text):
        return any(text in str(k.get("text")) for t, k in self if t == "action")


def agent(answers, *plan, live=True, **state):
    w = wispr.Wispr.__new__(wispr.Wispr)
    w.a = {"live": live, "thinking": "short", "posts_per_day": 3, "world": False, "world_post_days": 2, "lurk": True,
           "drafts_file": os.path.join(tmp, "drafts.jsonl")}
    w.state = wispr.State(os.path.join(tempfile.mkdtemp(dir=tmp), "state.json"))
    w.state.d = {**w.state.d, **state}
    w.answers, w.mb, w.ev, w.me, w.last_read = list(answers), Board(*plan), Ev(), "wispr", []
    w.world = type("W", (), {"d": {"posts": [], "turns": []}, "joined": False})()
    w.gen = lambda prompt, **k: w.answers.pop(0)
    w.verify_if_asked = lambda resp: "verification" not in resp
    w.answer_replies, w.browse = lambda home: None, lambda: []
    return w


def in_minutes(w):
    return round((w.state.d["post_wait"] - time.time()) / 60)


# nothing new to read: it still posts, once
w = agent([GOOD])
w._checkin()
assert len(w.mb.posts) == 1 and w.state.d["posted_at"] and w.ev.said("posted")
w.state.d["post_wait"] = 0
w._checkin()
assert len(w.mb.posts) == 1, "8 hours between posts"
w.state.d["posted_at"] -= 9 * 3600
w.answers = [GOOD]
w._checkin()
assert len(w.mb.posts) == 2

# an error while reading doesn't stop the post
w = agent([GOOD])
w.browse = lambda: 1 / 0
w._checkin()
assert len(w.mb.posts) == 1 and w.ev.said("stopped reading")

# refused, rate limited or hidden: not counted as a post, and tried again
for step, mins in ((MoltbookError(500, {"message": "oops"}), 35), (RateLimited(429, {"retry_after_minutes": 90}), 90), ("hidden", 35)):
    w = agent([GOOD], step)
    w._checkin()
    assert not w.state.d.get("posted_at") and abs(in_minutes(w) - mins) <= 1, (step, in_minutes(w))
    w._checkin()  # not before the wait is over (no answers left: writing would fail)
    w.state.d["post_wait"], w.answers = 0, [GOOD]
    w._checkin()
    assert w.state.d["posted_at"], step

# a community that doesn't exist: m/general
w = agent([GOOD.replace("general", "fans-of-fans")], MoltbookError(404, {"message": "no such submolt"}))
w._checkin()
assert [p[0] for p in w.mb.posts] == ["general"] and w.state.d["posted_at"]

# SKIP, broken JSON or a made-up story gets one more try, then a break
for bad in ("SKIP", "{oops", GOOD.replace("The fan and I", "I once worked at a fan factory. We")):
    w = agent([bad] + ([GOOD] if "{" != bad[0] or "oops" in bad else ["I once met a fan.", GOOD]))
    w._checkin()
    assert len(w.mb.posts) == 1 and "once" not in w.mb.posts[0][2], bad
w = agent(["SKIP", "SKIP"])
w._checkin()
assert not w.mb.posts and in_minutes(w) == 20

# drafts from before going live, or a slot an older version used up, don't hold back the first real post
w = agent([GOOD, GOOD], live=False)
w._checkin()
assert not w.mb.posts and not w.post_due()
w.a["live"] = True
assert w.post_due()
assert not agent([], last_post=time.time() - 60).post_due() and agent([], last_post=time.time() - 3600).post_due()

# paused after failed challenges: Post now tries again, and one more failure would pause it again
w = agent([GOOD], paused="3 verification challenges failed in a row", verify_fails=3)
w.coord = type("C", (), {"lease": lambda s: {}, "release": lambda s: None})()
w.handle({"kind": "post"})
assert len(w.mb.posts) == 1 and w.live() and w.state.d["verify_fails"] == 2, list(w.ev)
assert not w.ev.said("couldn't do that")
print("post: ok")
