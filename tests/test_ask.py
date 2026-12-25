#!/usr/bin/env python3
"""Checks that need no model, Wikipedia or internet: python3 tests/test_ask.py"""
import hashlib, http.server, io, json, os, sys, tempfile, threading, unittest
from contextlib import redirect_stdout
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ask


class Server(http.server.BaseHTTPRequestHandler):
    files, seen, resume = {}, [], True
    def log_message(self, *_): pass
    def reply(self, body, code=200):
        self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers()
        if self.command != "HEAD": self.wfile.write(body)
    def do_GET(self):
        Server.seen.append((self.path, dict(self.headers)))
        body = Server.files.get(self.path)
        if body is None: return self.reply(b"", 404)
        start = self.headers.get("Range", "")[6:-1]
        if start and Server.resume: return self.reply(body[int(start):], 206)
        self.reply(body)
    do_HEAD = do_GET


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.http.server_port}/"
    @classmethod
    def tearDownClass(cls): cls.http.shutdown(); cls.http.server_close()
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        ask.DATA, ask.DOWNLOADS, Server.files, Server.seen, Server.resume = self.dir.name, self.url, {}, [], True

    def blocks(self, page):
        a = ask.Article(); a.feed(page); a.flush(); return a.blocks

    def test_article_text(self):
        got = self.blocks('<h1>Bridge</h1><style>x{}</style><table><tr><th>Length</th><td><div>2,467 m</div></td></tr></table>'
                          '<p>A <b>rail</b> bridge.<sup class="reference">[1]</sup></p><h2>History</h2><ul><li>Opened <a>1890</a></li><li>Painted</li></ul>'
                          '<div class="navbox"><div>junk</div><p>more junk</p></div><p>After.</p>')
        self.assertEqual(got, [("", "Length 2,467 m"), ("", "A rail bridge."), ("History", "Opened 1890"), ("History", "Painted"), ("History", "After.")])

    def test_passages(self):
        got = ask.passages("T", [("", "a" * 2000), ("References", "b" * 50), ("S", "c" * 50)])
        self.assertEqual([len(p["text"]) for p in got], [900, 900, 200, 50]); self.assertEqual(got[-1]["section"], "S")

    def test_word_ranking(self):
        ps = [{"title": "X", "section": "", "text": t} for t in ("cats sleep", "osmium density is 22.59", "dogs bark")]
        self.assertIn("osmium", ask.rank_words("What is the density of osmium?", ps, 1)[0]["text"]); self.assertEqual(ask.rank_words("x", [], 3), [])

    def test_warns_about_erasing(self):
        for text, want in (("Use the blkdiscard command [6].", "blkdiscard"), ("# mkfs.ext4 /dev/sda1", "mkfs"), ("dd if=a.iso of=/dev/sdb", "dd"), ("Run rm -rf ~/.cache", "rm"),
                           ("systemctl enable fstrim.timer", ""), ("Add it to the list", ""), ("pacman -Rns foo", "")):
            self.assertEqual(ask.erases(text), want, text)

    def test_gave_up(self):
        for text in ("I could not find it.", "The provided passages do not contain the answer.", "I couldn’t find that."):
            self.assertTrue(ask.gave_up(text), text)
        for text in ("Bromine boils at 58.8 °C [1].", "The Matterhorn is not higher than Mont Blanc."):
            self.assertFalse(ask.gave_up(text), text)

    def test_subjects(self):
        self.assertEqual(ask.subjects("What is the longest river in Iceland?"), ["Iceland"])
        self.assertIn("University of St Andrews", ask.subjects("When was the University of St Andrews founded?"))

    def test_invented_keys(self):
        found = [{"text": "Keyboard shortcut for Lock screen: SUPER CTRL + L"}, {"text": "Super + Ctrl + Alt + , silences notifications. SUPER SHIFT + 3 moves the window. Super + Ctrl + Print Screen reads text"}]
        for text in ("Press Super + Ctrl + L [1].", "Press SUPER CTRL + L to lock.", "Press SUPER CTRL ALT + COMMA", "Press SUPER SHIFT + 7", "Press SUPER CTRL + PRINT.", "Run chsh -s /bin/zsh", "Super Ctrl L"):
            self.assertEqual(ask.invented_keys(text, found), "", text)
        self.assertEqual(ask.invented_keys("Press SUPER + L [1]. It gets dimmer.", found), "SUPER + L")
        self.assertEqual(ask.invented_keys("Press SUPER + R [1].", found), "SUPER + R")

    def test_citations(self):
        ps = [{"title": "A", "section": ""}, {"title": "B", "section": "S"}]
        self.assertEqual([ask.label(c) for c in ask.cited("Yes [2], [1, 9].", ps)], ["[1] A", "[2] B > S"])
        loose = ask.cited("Yes.", ps); self.assertTrue(loose and not any(c["cited"] for c in loose))

    def test_calculate(self):
        for sum_, result in {"8,611 − 8,586": "25", "15% of 240": "36", "1250 + 20%": "1,500", "200 - 25%": "150", "£86.40 / 5": "17.28", "0.1+0.2": "0.3", "2^10": "1,024",
                             "years(1819-05-24, 1837-06-20)": "18", "years(1930-08-05, 1969-07-20)": "38", "years(356-07-20 BC, 323-06-10 BC)": "32",
                             "years(1819, 1837)": "17 or 18, depending on the dates", "days(2026-03-01, 2026-12-25)": "299"}.items():
            self.assertEqual(ask.calculate(sum_), result, sum_)
        for bad in ("9^9^9^9", "1/0", "__import__('os').system('x')", "().__class__", "9" * 199, "(1" * 60, "True+1", "1e400*0", "x", "", "years(1819-13-01, 1837)"):
            self.assertEqual(ask.work_out("CALC: " + bad), [], bad)

    def test_folder(self):
        ask.DATA = os.path.join(self.dir.name, "data"); root = os.path.join(self.dir.name, "notes"); os.makedirs(os.path.join(root, ".git")); os.makedirs(os.path.join(root, "sub"))
        def put(name, text):
            with open(os.path.join(root, name), "w") as f: f.write(text)
        put("boiler.md", "---\ntag: x\n---\n# The boiler\n\n## Pressure\n\nTop it up to 1.5 bar.\n\n```\nturn # valve\n  slowly\n```\n\n## Service\n\nEvery June.\n")
        put("sub/net.html", '<html><head><title>Router - ArchWiki</title></head><body><nav>menu junk</nav><main><h1>Router</h1><h4>Restart</h4><p>Run:</p><pre># ip link\n# reboot</pre></main><footer>foot junk</footer></body></html>')
        put(".secret.md", "hidden boiler"); put(".git/a.md", "hidden boiler"); put("photo.jpg", "boiler")
        with ask.Folder(root) as f:
            top = f.find("boiler pressure")[0]
            self.assertEqual((top["title"], top["section"], top["path"]), ("The boiler", "Pressure", "boiler.md")); self.assertIn("turn # valve\n  slowly", top["text"])
            page = f.find("restart router")[0]
            self.assertEqual((page["title"], page["section"]), ("Router", "Restart")); self.assertIn("# ip link\n# reboot", page["text"])
            self.assertEqual(f.find("junk hidden"), []); self.assertEqual(f.find('"; drop table pieces; -- *'), [])
        self.assertEqual(os.stat(ask.index_file(os.path.realpath(root))).st_mode & 0o777, 0o600)
        put("boiler.md", "# The boiler\n\nSold it, bought a heat pump.\n"); os.remove(os.path.join(root, "sub/net.html"))
        with ask.Folder(root) as f:
            self.assertEqual(len(f.find("boiler pressure service")), 1); self.assertTrue(f.find("heat pumps")); self.assertEqual(f.find("router"), [])
        said = []
        with ask.Folder(root, lambda k, d: said.append(k)): self.assertEqual(said, [])  # nothing changed, nothing read
        with self.assertRaises(ask.Problem): ask.open_document(root, "../data/index", "")

    def test_library_command(self):
        ask.CONFIG, ask.DATA = os.path.join(self.dir.name, "config.json"), os.path.join(self.dir.name, "data"); root = os.path.join(self.dir.name, "My notes"); os.makedirs(root)
        with open(ask.CONFIG, "w") as f: f.write('{"model": "m"}')
        def run(*words):
            args = type("A", (), dict(zip(("action", "what", "name"), words + (None,) * 3)))
            with redirect_stdout(io.StringIO()) as out: ask.library(args)
            return out.getvalue()
        with self.assertRaises(ask.Problem): run("add", root)  # empty
        with open(os.path.join(root, "a.txt"), "w") as f: f.write("The bins go out on Tuesday.")
        run("add", root); self.assertEqual(ask.libraries(ask.load_config()), {"My notes": root}); self.assertEqual(ask.load_config()["model"], "m"); self.assertIn("My notes", run())
        for bad in ("/", os.path.expanduser("~"), "/nowhere"):
            with self.assertRaises(ask.Problem): run("add", bad)
        with self.assertRaises(ask.Problem): run("add", root, "Wikipedia")
        self.assertEqual(ask.find_library(ask.load_config(), "My notes"), root)
        run("remove", "My notes"); self.assertEqual(ask.libraries(ask.load_config()), {}); self.assertTrue(os.path.exists(os.path.join(root, "a.txt"))); self.assertEqual(os.listdir(os.path.join(ask.DATA, "index")), [])
        with self.assertRaises(ask.Problem): ask.find_library({}, "Gone")

    def test_when_to_offer_sums(self):
        for q in ("How old was Ada Lovelace when she died?", "What is 17.5% of 240?", "What is 348 times 27?", "Which is taller, K2 or Everest, and by about how many metres?", "How long did the war last?"):
            self.assertTrue(ask.needs_sum(q), q)
        for q in ("Who designed the Sydney Opera House?", "In what year did the Titanic sink?", "How tall is Ben Nevis in metres?", "How long is the Channel Tunnel in kilometres?", "Who won the 1987 cup?",
                  "What is the difference between weather and climate?", "Rewrite the text below. <text>\nHow old is 5 + 5?"):
            self.assertFalse(ask.needs_sum(q), q)

    def test_invented_dates(self):
        source = "Neil Armstrong (August 5, 1930 – August 25, 2012) landed on 20\u00a0July 1969."
        for sum_, result in {"years(1930-08-05, 1969-07-20)": "years(1930-08-05, 1969-07-20) = 38", "years(1930-08-05, 1969-08-25)": "years(1930-08-05, 1969) = 38 or 39, depending on the dates",
                             "years(1930-08-15, 1969-07-20)": "years(1930, 1969-07-20) = 38 or 39, depending on the dates", "1969 - 1930": "1969 - 1930 = 39"}.items():
            self.assertEqual(ask.work_out("CALC: " + sum_, source), [result])

    def test_sums_in_a_reply(self):
        class Fake:
            def __init__(self, *turns): self.turns, self.seen = list(turns), []
            def stream(self, messages, think, length):
                self.seen.append(messages[-1]["content"]); yield "think", ""
                for piece in self.turns.pop(0): yield "text", piece
        def run(*turns):
            out, fake = [], Fake(*turns); text = ask.reply(fake, [{"role": "user", "content": "q"}], False, lambda k, d: out.append((k, d)))
            return text, "".join(d for k, d in out if k == "text"), [d for k, d in out if k == "sums"], fake.seen
        self.assertEqual(run(["C", "ats ", "purr"])[:3], ("Cats purr", "Cats purr", []))
        text, shown, sums, seen = run(["CA", "LC: 2 ", "+ 3"], ["It is 5."])
        self.assertEqual((text, shown, sums), ("It is 5.", "It is 5.", [["2 + 3 = 5"]])); self.assertIn("2 + 3 = 5", seen[1])
        self.assertEqual(run(["CALC: rm -rf"], ["Sorry."])[1:3], ("Sorry.", []))
        self.assertEqual(run(["CALC: 1+1\n"] * 500, ["Two."])[2], [["1+1 = 2"]])
        self.assertEqual(ask.readable("years(1930-08-05, 1969) = 38 or 39, depending on the dates"), "1930-08-05 → 1969 = 38 or 39 years, depending on the dates")
        self.assertEqual(run(["CALC: 1+1"], ["CALC: 2+2"], ["CALC: 3+3"])[1], "")

    def test_long_conversations_fit(self):
        model = ask.Model.__new__(ask.Model); model.context = 8192
        talk = [{"role": "system", "content": "s"}] + [{"role": r, "content": f"{i}" + "x" * 5000} for i in range(6) for r in ("user", "assistant")] + [{"role": "user", "content": "last"}]
        kept = model.fit(talk, 1500)
        self.assertEqual((kept[0]["role"], kept[1]["role"], kept[-1]["content"]), ("system", "user", "last")); self.assertLess(sum(len(m["content"]) for m in kept), (8192 - 1500) * 3)
        self.assertEqual(model.fit(talk[-1:], 1500), talk[-1:])
        self.assertEqual(len(model.fit([{"role": "user", "content": "x" * 90000}], 1500)), 1)

    def test_thinking_that_never_answers(self):
        class Fake:
            def stream(self, messages, think, length):
                yield "think", ""
                if not think: yield "text", "Yes."
        self.assertEqual(ask.reply(Fake(), [{"role": "user", "content": "q"}], True, lambda *_: None), "Yes.")

    def test_follow_up(self):
        class Fake:
            def say(self, prompt, _): return "looked up"
        for same in ("make that shorter", "Can you explain it more simply?", "translate that to French", "say that in one sentence", "put it as bullet points", "shorter please", "in plain English", "Ok, now shorten it"):
            self.assertEqual(ask.follow_up(Fake(), same, []), "", same)
        for new in ("when did she die?", "where does it save them?", "what about just one window?", "how do I make text bigger?", "how do I make it start at boot?", "and how do I record a video?", "translate button shortcut?", "in what year was that?", "explain the second command"):
            self.assertEqual(ask.follow_up(Fake(), new, []), "looked up", new)

    def test_weak_passages(self):
        self.assertTrue(ask.weak([{"score": 0.1}, {"score": 0.02}])); self.assertFalse(ask.weak([{"score": 0.1}, {"score": 0.9}]))
        self.assertFalse(ask.weak([{}])); self.assertFalse(ask.weak([{"score": -4.0}]))  # other models score differently

    def test_instructions(self):
        found = [{"title": "Lamp", "section": "", "text": "short", "around": "before short after"}]
        text = ask.prompts.answer(ask.prompts.HOW_TO, "Omarchy", "how {x}?", found, absent="Lamps", weak=True)
        for part in ("from Omarchy", "[1] Lamp\nbefore short after", "no article called Lamps", "probably about something else", "Question: how {x}?"):
            self.assertIn(part, text)
        self.assertEqual(ask.kind_of("Wikipedia", "x.zim"), ask.prompts.FACTS); self.assertEqual(ask.kind_of("Notes", self.dir.name), ask.prompts.DOCUMENTS)

    def test_selection(self):
        fake = os.path.join(self.dir.name, "wl-paste"); path = os.environ["PATH"]
        ask.CONFIG = os.path.join(self.dir.name, "config.json")
        def read(script):
            with open(fake, "w") as f: f.write("#!/bin/sh\n" + script)
            os.chmod(fake, 0o755); out = io.StringIO(); os.environ["PATH"] = self.dir.name + ":" + path
            try:
                with redirect_stdout(out): ask.selection(None)
            finally: os.environ["PATH"] = path
            return json.loads(out.getvalue())
        self.assertEqual(read("printf ' h\\303\\251llo <b> '"), {"text": "h\u00e9llo <b>", "cut": False})
        got = read("yes abcdefg"); self.assertEqual((len(got["text"]), got["cut"]), (ask.SELECTION_LIMIT, True))
        self.assertEqual(read("exit 1")["text"], ""); self.assertEqual(read("sleep 9")["text"], "")
        with open(ask.CONFIG, "w") as f: f.write('{"selection": false}')
        self.assertEqual(read("printf secret")["text"], "")

    def test_model_choice(self):
        self.assertEqual(ask.Model.pick([{"id": "bge-m3"}, {"id": "a"}, {"id": "b", "status": {"value": "loaded"}}]), "b")
        with self.assertRaises(ask.Problem): ask.Model.pick([{"id": "nomic-embed"}])

    def test_key_file(self):
        key = os.path.join(self.dir.name, "key"); open(key, "w").write("s3cret\n"); Server.files["/v1/models"] = b'{"data":[{"id":"m"}]}'
        self.assertEqual(ask.Model({"server": self.url + "v1/", "key_file": key}).name, "m"); self.assertEqual(Server.seen[-1][1]["Authorization"], "Bearer s3cret")

    def test_choosing_a_model(self):
        ask.CONFIG = os.path.join(self.dir.name, "sub", "config.json"); Server.files["/v1/models"] = b'{"data":[{"id":"a"},{"id":"x-embed"},{"id":"b"}]}'
        def choose(name):
            out = io.StringIO(); args = ask.argparse.Namespace(name=name, json=True)
            with redirect_stdout(out): ask.model(args)
            return json.loads(out.getvalue())
        old, ask.COMMON = ask.COMMON, [self.url + "v1"]
        try:
            self.assertEqual(choose(None), {"model": "a", "models": ["a", "b"]}); self.assertFalse(os.path.exists(ask.CONFIG))
            self.assertEqual(choose("b")["model"], "b"); self.assertEqual(choose("next")["model"], "a")
            with self.assertRaises(ask.Problem): choose("nope")
            with open(ask.CONFIG, "w") as f: json.dump({"model": "m2", "models": ["m1", "m2"], "mine": 1}, f)
            os.chmod(ask.CONFIG, 0o600); self.assertEqual(choose("next")["model"], "m1")
            with open(ask.CONFIG) as f: self.assertEqual(json.load(f), {"model": "m1", "models": ["m1", "m2"], "mine": 1})
            self.assertEqual(os.stat(ask.CONFIG).st_mode & 0o777, 0o600)
        finally: ask.COMMON = old

    def test_start_must_be_a_list(self):
        with self.assertRaises(ask.Problem): ask.start("rm -rf x; true")

    def fetch(self, body, checksum=None):
        Server.files["/w.zim"] = body; Server.files["/w.zim.sha256"] = ((checksum or hashlib.sha256(body).hexdigest()) + "  w.zim\n").encode()
        with redirect_stdout(io.StringIO()): ask.download("w.zim", len(body), 10**12)
    def test_download_resumes(self):
        for can_resume in (True, False):
            with self.subTest(can_resume):
                Server.resume = can_resume; body = os.urandom(3 << 20); target = os.path.join(self.dir.name, "w.zim")
                open(target + ".part", "wb").write(body[:1 << 20]); self.fetch(body)
                self.assertEqual(open(target, "rb").read(), body); self.assertEqual(os.listdir(self.dir.name), ["w.zim"]); os.remove(target)
    def test_bad_download_is_deleted(self):
        with self.assertRaises(ask.Problem): self.fetch(b"tampered", "0" * 64)
        self.assertEqual(os.listdir(self.dir.name), [])

    def test_popup_reports_problems(self):
        ask.CONFIG = os.path.join(self.dir.name, "config.json"); open(ask.CONFIG, "w").write("{bad")
        old, sys.stdin, out = sys.stdin, io.StringIO('{"messages":[{"role":"user","content":"hi"}]}\n'), io.StringIO()
        try:
            with redirect_stdout(out): ask.popup()
        finally: sys.stdin = old
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])["k"], "config")


class Tables(unittest.TestCase):
    def read(self, body):
        return ask.read_page(f"<title>Game - Wiki</title><body>{body}</body>", "x")[1]

    def test_headings_spans_and_groups(self):
        blocks = self.read("""<h1>Game</h1><p>Intro</p><h1>Songs</h1><table><tr><th rowspan=2>Song</th><th colspan=2>Single</th></tr>
            <tr><th>Easy</th><th>Hard</th></tr><tr><th colspan=3>New</th></tr>
            <tr><td><a title="Vampire">ヴァンパイア</a></td><td>1</td><td>9</td></tr><tr><td rowspan=2>Two</td><td>3</td><td>-</td></tr><tr><td>4</td><td>8</td></tr></table>""")
        self.assertEqual(blocks, [("", "Intro"), ("Songs > New", "Song: ヴァンパイア (Vampire); Single: Easy 1, Hard 9"),
                                  ("Songs > New", "Song: Two; Single: Easy 3, Hard -"), ("Songs > New", "Song: Two; Single: Easy 4, Hard 8")])

    def test_without_headings_or_broken(self):
        self.assertEqual(self.read("<table><tr><td>a</td><td>b</td></tr></table><p>after</p>"), [("", "a b"), ("", "after")])
        self.assertEqual(self.read("<table><tr><th>k</th><th>v</th></tr><tr><td colspan=99999999>x<td rowspan=zz>y"), [("", "k: x; v: y")])
        self.assertEqual(self.read("<table><tr><td>out <table><tr><td>in</td></tr></table></td></tr></table>"), [("", "out in")])


class Opening(unittest.TestCase):
    def test_document_at_section(self):
        shown, before, reader = [], ask.show, ask.READER
        with tempfile.TemporaryDirectory() as d:
            try:
                ask.show, ask.READER = shown.append, os.path.join(d, "reader")
                open(os.path.join(d, "a.html"), "w").write('<h1 id="Removed_Songs">Removed Songs</h1>')
                ask.open_document(d, "a.html", "Removed Songs > Removed at launch")
                self.assertIn("a.html#Removed_Songs", open(shown[0]).read())
                self.assertRaises(ask.Problem, ask.open_document, d, "../x", "")
            finally:
                ask.show, ask.READER = before, reader


class Whole(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual([ask.numbers(x) for x in ("14 (SA)", "180-720", "7→6", "-", "1,196", "Ace 5")], [[14], [180, 720], [6], [], [1196], []])

    def test_filter(self):
        t = ask.Table(["Song", "BPM", "SP / Hard", "DP / Hard"])
        t.rows = [("a", "A", "New", {"Song": n, "BPM": b, "SP / Hard": s, "DP / Hard": d}) for n, b, s, d in (("One", "150", "9", "8"), ("Two", "90-200", "-", "9"), ("Three", "120", "9 (SA)", "-"), ("One", "150", "9", "8"))]
        def go(text, question="which"):
            f = ask.read_filter(text, [t], {"a": "A"})
            return f and [r[3]["Song"] for r in ask.look_through(f, question)[0]]
        self.assertEqual(go("table: 1\nwhere: SP Hard = 9"), ["One", "Three"])
        self.assertEqual(go("table: 1\nwhere: Hard >= 9"), ["One", "Two", "Three"])
        self.assertEqual(go("table: 1\nsort: highest BPM"), ["Two"])
        self.assertEqual(go("table: 1\nsort: lowest BPM", "top 2 slowest"), ["Two", "Three"])
        self.assertEqual(go("table: 1\nsection: New\nwhere: Song contains thr"), ["Three"])
        for bad in ("none", "table: 7\nwhere: BPM = 1", "table: 1", "table: 1\nwhere: Colour = red"):
            self.assertIsNone(go(bad))


if __name__ == "__main__": unittest.main()
