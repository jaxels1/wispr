import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent"))
from challenge import solve, numbers

CASES = [
    ("A] lO^bSt-Er S[wImS aT/ tW]eNn-Tyy mE^tE[rS aNd] SlO/wS bY^ fI[vE", "15.00"),
    ("a LoB^sTeR cLaW pR]eSsEs wItH tHiRtY-tWo NeWtOnS aNd/ GaInS sEvEn MoRe", "39.00"),
    ("tHe] cRaB cArRiEs FoRtY fIvE sHeLlS dIvIdEd bY nInE", "5.00"),
    ("A sHrImP sWiMs aT tWeLvE mEtErS pEr SeCoNd aNd SpEeDs Up By ThReE", "15.00"),
    ("eAcH oF sIx LoBsTeRs HaS fOuR lEgS, hOw MaNy TiMeS... sIx TiMeS fOuR", "24.00"),
    ("a lobster at one hundred and five meters drops by twenty", "85.00"),
    ("lobster force 3.5 newtons plus 2 newtons", "5.50"),
    ("A] lO^bSt-Er wEiGhS sEvVeNtEeN gRaMs AnD lOsEs ThReE", "14.00"),
]
bad = 0
for text, want in CASES:
    got, how = solve(text)
    ok = got == want
    bad += not ok
    print("ok " if ok else "BAD", want, got, how, numbers(text))
print("all passed" if not bad else f"{bad} failed")
sys.exit(1 if bad else 0)
