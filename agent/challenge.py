"""Solver for Moltbook's verification challenges.

A challenge is an obfuscated word problem with two numbers and one operation, e.g.
  "A] lO^bSt-Er S[wImS aT/ tW]eNn-Tyy mE^tE[rS aNd] SlO/wS bY^ fI[vE"  ->  20 - 5 = "15.00"

The numbers are found here, in code. Only when no operation word is found does the
model get asked, and then only to pick one of + - * /.
"""
import re

UNITS = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
         "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60,
        "seventy": 70, "eighty": 80, "ninety": 90}
SCALES = {"hundred": 100, "thousand": 1000}


def squash(w):
    """Lowercase letters only, with doubled letters collapsed: 'tWeNn-Tyy' -> 'twenty'."""
    w = re.sub(r"[^a-z]", "", w.lower())
    return re.sub(r"(.)\1+", r"\1", w)


WORDS = {squash(w): i for i, w in enumerate(UNITS)}
WORDS.update({squash(k): v for k, v in TENS.items()})
SCALE = {squash(k): v for k, v in SCALES.items()}

# operation cues, checked against the cleaned text (longest first)
OPS = [
    ("-", ["slows by", "slows down by", "loses", "lost", "minus", "decreases by", "decreases", "drops by", "drops",
           "falls by", "reduces by", "reduced by", "less than", "fewer", "subtract", "takes away", "gives away",
           "remaining", "how many are left", "left over", "difference", "sheds", "eats", "sinks by", "retreats"]),
    ("+", ["speeds up by", "gains", "gained", "increases by", "increases", "adds", "added", "plus", "more",
           "grows by", "rises by", "joins", "combined", "in total", "total", "altogether", "together", "sum",
           "accelerates by", "finds another", "another", "extra"]),
    ("*", ["times", "multiplied by", "multiplies", "each with", "each carrying", "each has", "doubles", "triples",
           "product"]),
    ("/", ["divided by", "divides", "split evenly", "splits", "shared equally", "shared among", "per", "halves",
           "ratio"]),
]


def clean(text):
    t = text.lower()
    t = re.sub(r"[^a-z0-9.\s]", "", t)          # drop the scattered symbols
    t = re.sub(r"(?<![0-9])\.|\.(?![0-9])", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def numbers(text):
    """All numbers in order, from digits or number words (joined across stray splits)."""
    toks = clean(text).split()
    out, i = [], 0
    while i < len(toks):
        tok = toks[i]
        if re.fullmatch(r"\d+(\.\d+)?", tok):
            out.append(float(tok)); i += 1; continue
        val, used = _word_number(toks, i)
        if used:
            out.append(float(val)); i += used
        else:
            i += 1
    return out


def _unit(s):
    if s in WORDS:
        return WORDS[s]
    for t, tv in TENS.items():  # 'twentyfive' written as one word
        t = squash(t)
        if s.startswith(t) and s[len(t):] in WORDS and WORDS[s[len(t):]] < 10:
            return tv + WORDS[s[len(t):]]
    return None


def _word_number(toks, i):
    """Parse a number starting at toks[i]. Returns (value, tokens used)."""
    total, cur, j, any_ = 0, 0, i, False
    while j < len(toks):
        hit = None
        for span in (1, 2, 3):  # a word may be split by a stray space
            s = squash("".join(toks[j:j + span]))
            if j + span > len(toks):
                break
            v = _unit(s)
            if v is not None:
                hit = ("n", v, span)
                break
            if s in SCALE:
                hit = ("s", SCALE[s], span)
                break
            if s == "and" and any_:
                hit = ("and", 0, span)
                break
        if not hit:
            break
        kind, v, span = hit
        if kind == "n":
            if any_ and cur % 10 == 0 and cur >= 20 and v < 10:
                cur += v
            elif any_ and cur:
                break  # two separate numbers next to each other
            else:
                cur = v
        elif kind == "s":
            cur = max(cur, 1) * v
            if v >= 1000:
                total, cur = total + cur, 0
        elif kind == "and":
            if j + span >= len(toks) or _unit(squash(toks[j + span])) is None:
                break
        any_ = True
        j += span
    if not any_:
        return 0, 0
    if j > i and squash(toks[j - 1]) == "and":
        j -= 1
    return total + cur, j - i


def operation(text):
    t = " " + clean(text) + " "
    t2 = " " + " ".join(squash(w) for w in clean(text).split()) + " "
    best = None  # the longest matching cue wins; "slows by" beats a stray "more"
    for op, cues in OPS:
        for cue in cues:
            for hay, c in ((t, cue), (t2, " ".join(squash(w) for w in cue.split()))):
                k = hay.find(" " + c + " ")
                if k >= 0 and (best is None or (len(c), -k) > (best[1], -best[2])):
                    best = (op, len(c), k)
    return best[0] if best else None


def apply(a, op, b):
    if op == "+": return a + b
    if op == "-": return a - b
    if op == "*": return a * b
    if op == "/": return a / b if b else None
    return None


def fmt(x):
    return f"{x:.2f}"


def solve(text, pick_op=None):
    """Returns (answer_string, how) or (None, reason). pick_op(cleaned_text) -> '+','-','*','/'."""
    nums = numbers(text)
    if len(nums) < 2:
        return None, f"found {len(nums)} numbers"
    a, b = nums[0], nums[1]
    op = operation(text)
    how = "keywords"
    if op is None and pick_op:
        op, how = pick_op(clean(text)), "model"
    if op not in ("+", "-", "*", "/"):
        return None, "no operation"
    r = apply(a, op, b)
    if r is None:
        return None, "division by zero"
    return fmt(r), f"{a:g} {op} {b:g} ({how})"
