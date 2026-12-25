#!/usr/bin/env python3
"""Ask several models the same questions, with everything else the same, and show where they differ.
usage: compare.py [--only GROUP,GROUP] [--out FOLDER] MODEL MODEL ...      compare.py --show FOLDER

Uses your own settings apart from the model, and changes none of them. The answers are kept in the folder: read them.
Scoring is by pattern, which cannot tell a useful answer from one that only contains the right word."""
import argparse, json, os, re, subprocess, sys, tempfile
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(here))
import ask

EVERY = "main,hard,fresh,unseen,new wiki,arch,arch new,new arch,omarchy,omarchy new,new omarchy"


def read(path):
    answers = {}
    with open(path) as f:
        lines = f.read().split("\n")
    for i, line in enumerate(lines):
        m = re.match(r"(right|wrong|gave up) +(.*?)(  \(looked again.*)?$", line)
        if m:
            answers[m[2]] = (m[1], lines[i + 1].strip())
    return answers


def show(folder):
    results = {f[:-4]: read(os.path.join(folder, f)) for f in sorted(os.listdir(folder)) if f.endswith(".txt")}
    for name, answers in results.items():
        count = [sum(r == kind for r, _ in answers.values()) for kind in ("right", "gave up", "wrong")]
        print(f"{name:32} right {count[0]:3}   could not find it {count[1]:3}   wrong {count[2]:3}   of {len(answers)}")
    for question in dict.fromkeys(q for answers in results.values() for q in answers):
        row = {n: a[question] for n, a in results.items() if question in a}
        if len({r for r, _ in row.values()}) > 1:
            print("\n" + question)
            for name, (result, text) in row.items():
                print(f"  {result:8} {name:28} {text[:200]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("models", nargs="*"); parser.add_argument("--only", default=EVERY); parser.add_argument("--out"); parser.add_argument("--show")
    args = parser.parse_args()
    folder = args.show or args.out or tempfile.mkdtemp(prefix="tinydragon-compare-")
    if not args.show:
        os.makedirs(folder, exist_ok=True)
        for model in args.models:  # one at a time: they share the same memory
            name = re.sub(r"[^\w.-]", "_", model)
            with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
                json.dump({**ask.load_config(), "model": model}, f); f.flush()
                with open(os.path.join(folder, name + ".log"), "w") as log:
                    subprocess.run([sys.executable, os.path.join(here, "evaluate.py"), "--only", args.only, "--out", os.path.join(folder, name + ".txt")],
                                   env={**os.environ, "TINYDRAGON_CONFIG": f.name}, stdout=log, stderr=log, check=False)
    show(folder)
    print("\nAnswers in " + folder)


main()
