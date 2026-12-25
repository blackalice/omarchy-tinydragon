#!/usr/bin/env python3
"""Score real answers against tests/questions.json. Needs a model and a Wikipedia set up.
usage: evaluate.py [--no-wiki] [--sums] [--only GROUP,GROUP] [--out answers.txt]     Scoring is by pattern: read the answers too."""
import json, os, re, sys, time
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(here))
import ask
GAVE_UP = r"(could|can) ?not (be )?(find|found|determine)|couldn't find|do(es)? not (know|have|contain|mention|provide|state|specify|include)|don't (know|have)|no (information|record|mention|evidence)|not (mentioned|found|provided|contained|specified|available)|unable to"
use_wiki = "--no-wiki" not in sys.argv
out = open(sys.argv[sys.argv.index("--out") + 1], "w") if "--out" in sys.argv else None
only = sys.argv[sys.argv.index("--only") + 1].split(",") if "--only" in sys.argv else None
LIBRARY = {"arch": "Arch Wiki", "arch new": "Arch Wiki", "new arch": "Arch Wiki", "new omarchy": "Omarchy", "hold arch": "Arch Wiki", "hold omarchy": "Omarchy", "omarchy": "Omarchy", "omarchy new": "Omarchy"}  # groups that need another library
total, taken = {}, []
for group, items in json.load(open(os.path.join(here, "questions.json"))).items():
    if only and group not in only or not only and group in LIBRARY: continue
    tally = total.setdefault(group, {"right": 0, "wrong": 0, "gave up": 0, "of": len(items)})
    for question, pattern in items:
        text, sums, looks, began = [], [], [], time.time()
        def emit(kind, data):
            if kind == "text": text.append(data)
            elif kind == "again": text.clear(); looks.append(1)
            elif kind == "sums": sums.extend(data)
        ask.answer([{"role": "user", "content": question}], "" if not use_wiki or group.startswith("plain") else LIBRARY.get(group, ask.WIKIPEDIA), False, emit, "--sums" in sys.argv)
        taken.append(time.time() - began)
        said = "".join(text)
        gave_up = bool(re.search(GAVE_UP, said, re.I))
        result = "right" if (gave_up if pattern is None else not gave_up and re.search(pattern, said, re.I)) else "gave up" if gave_up else "wrong"
        tally[result] += 1
        line = f"{result:8} {question}" + (f"  (looked again {len(looks)}x, {taken[-1]:.0f}s)" if looks else "") + f"\n         {said.strip()!r}" + (f"\n         worked out: {'; '.join(sums)}" if sums else "")
        if out: print(line, file=out, flush=True)
        if result != "right": print(line, flush=True)
print(json.dumps(total)); print(f"average {sum(taken) / len(taken):.1f}s, slowest {max(taken):.1f}s")
