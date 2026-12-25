"""python3 -I tests/test_manage.py   Needs no model, NPU or internet."""
import glob, hashlib, http.server, json, os, sys, tempfile, threading, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), ".."))
import ask, manage

BODY = os.urandom(3_000_000)


class Server(http.server.BaseHTTPRequestHandler):
    cut, asked = 0, []

    def do_GET(self):
        begin = int((self.headers.get("Range") or "bytes=0-")[6:-1])
        Server.asked.append(begin)
        body = BODY[begin:]
        if Server.cut:  # goes away in the middle
            body, Server.cut = body[:Server.cut], 0
        self.send_response(206 if begin else 200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_): pass


class Tests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.before = ask.DATA, ask.CONFIG, manage.time.sleep, manage.hardware, manage.answers, manage.get_engine, manage.MODELS, manage.RERANKER, manage.memory
        ask.DATA, ask.CONFIG = os.path.join(self.dir.name, "data"), os.path.join(self.dir.name, "config.json")
        manage.time.sleep, manage.hardware, manage.answers, manage.get_engine = lambda s: None, lambda: "ready", lambda a: False, lambda p, f: None
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/m.gguf"
        Server.cut, Server.asked = 0, []
        self.sum = hashlib.sha256(BODY).hexdigest()
        manage.MODELS = [{"id": i, "name": i, "about": "", "memory": 1, "least": 1, "options": {"spec-type": "x"}, "files": [
            {"key": "model", "name": i + ".gguf", "url": self.url, "size": len(BODY), "sha256": self.sum}]} for i in ("one", "two")]
        manage.RERANKER = {**manage.MODELS[0], "id": "ranker", "least": 10, "options": {}, "files": [{**manage.MODELS[0]["files"][0], "name": "ranker.gguf"}]}
        manage.memory = lambda: (16.0, 8.0)

    def tearDown(self):
        self.server.shutdown(); self.server.server_close()
        ask.DATA, ask.CONFIG, manage.time.sleep, manage.hardware, manage.answers, manage.get_engine, manage.MODELS, manage.RERANKER, manage.memory = self.before
        self.dir.cleanup()

    def test_resumes_and_checks(self):
        target = os.path.join(self.dir.name, "x", "m.gguf")
        Server.cut = 1_000_000
        manage.fetch(self.url, target, len(BODY), self.sum, lambda n: None)
        self.assertEqual(open(target, "rb").read(), BODY)
        self.assertEqual(Server.asked, [0, 1_000_000])

    def test_damaged_file_is_not_kept(self):
        target = os.path.join(self.dir.name, "m.gguf")
        with self.assertRaises(ask.Problem) as e:
            manage.fetch(self.url, target, len(BODY), "0" * 64, lambda n: None)
        self.assertEqual(e.exception.code, "checksum")
        self.assertEqual([f for f in os.listdir(self.dir.name) if "gguf" in f], [])

    def test_first_model_sets_everything_up(self):
        manage.get(manage.Place(), "one"); manage.get(manage.Place(), "two")
        place = manage.Place()
        self.assertEqual((place.config["model"], place.config["models"]), ("one", ["one", "two"]))
        self.assertTrue(place.config["server"].endswith(f":{manage.CHAT_PORT}/v1") and place.config["start"][-1] == "start")
        self.assertTrue(place.has(manage.MODELS[0]) and place.has(manage.MODELS[1]))
        self.assertEqual(manage.read_job(place)["state"], "done")
        manage.remove(place, "one")
        place = manage.Place()
        # The better search came along with the first model.
        self.assertEqual((place.config["model"], place.config["models"], sorted(os.listdir(place.models))), ("two", ["two"], ["ranker.gguf", "two.gguf"]))
        self.assertEqual(place.config["reranker"]["model"], "ranker")
        self.assertEqual(list(place.sections(place.presets)), ["*", "two"])

    def test_setup_suits_the_computer(self):
        place = manage.Place()
        self.assertEqual(manage.steps(place, "setup"), ["one", "ranker", "omarchy", "wikipedia"])
        manage.memory = lambda: (8.0, 4.0)
        self.assertEqual(manage.steps(place, "setup"), ["one", "omarchy", "wikipedia"])
        self.assertEqual(manage.steps(place, "two"), ["two"])

    def test_what_stands_in_the_way_of_the_npu(self):
        real, before = self.before[3], (manage.DRIVER, manage.NPU, manage.HEAP)
        driver, npu, heap = (os.path.join(self.dir.name, n) for n in ("driver", "npu", "heap"))
        if real() == "other":
            self.skipTest("not a Snapdragon")
        try:
            manage.DRIVER, manage.NPU, manage.HEAP = driver, npu, heap
            said = [real()]
            for path, mode in ((driver, 0o600), (npu, 0o600), (heap, 0o400)):
                open(path, "w").close()
                os.chmod(path, mode)
                said.append(real())
            os.chmod(heap, 0o600)
            self.assertEqual(said + [real()], ["driver", "missing", "access", "access", "ready"])
        finally:
            manage.DRIVER, manage.NPU, manage.HEAP = before

    def test_sizes_of_wikipedia(self):
        os.makedirs(ask.DATA)
        elsewhere = os.path.join(self.dir.name, "wikipedia_en_top_nopic_2026-01.zim")
        here = os.path.join(ask.DATA, "wikipedia_en_all_nopic_2026-01.zim")
        for path in (elsewhere, here):
            open(path, "w").close()
        ask.save_config(wikipedia=elsewhere)
        shown = lambda: [(w["here"], w["used"], w["removable"]) for w in manage.status(manage.Place())["wikipedias"]]
        self.assertEqual(shown(), [(True, True, False), (False, False, False), (True, False, True)])
        with self.assertRaises(ask.Problem):  # a file the plugin did not download stays
            manage.remove(manage.Place(), "wikipedia")
        ask.save_config(wikipedia=here)
        self.assertEqual([w[1] for w in shown()], [False, False, True])
        manage.remove(manage.Place(), "wikipedia-all")
        self.assertEqual((os.path.exists(here), os.path.exists(elsewhere)), (False, True))
        self.assertEqual(manage.status(manage.Place())["sets"][0]["here"], False)

    def test_newer_versions(self):
        os.makedirs(ask.DATA)
        file = lambda edition, month: os.path.join(ask.DATA, f"wikipedia_en_{edition}_nopic_{month}.zim")
        for path in (file("top", "2026-01"), file("all", "2026-01")):
            open(path, "w").close()
        ask.save_config(wikipedia=file("all", "2026-01"))
        with open(os.path.join(ask.DATA, "updates.json"), "w") as f:
            json.dump({"top": {"month": "2026-02", "size": 5}, "all": {"month": "2026-01", "size": 5}}, f)
        self.assertEqual([w["newer"] for w in manage.status(manage.Place())["wikipedias"]], [True, False, False])
        real = manage.get_wikipedia
        def fake(edition, progress):
            open(file(edition, "2026-02"), "w").close()
            return file(edition, "2026-02")
        try:
            manage.get_wikipedia = fake
            manage.get_one(manage.Place(), "wikipedia", None)  # not the one in use, so that stays
            self.assertEqual(ask.load_config()["wikipedia"], file("all", "2026-01"))
            manage.get_one(manage.Place(), "wikipedia-all", None)
            self.assertEqual(ask.load_config()["wikipedia"], file("all", "2026-02"))
        finally:
            manage.get_wikipedia = real
        self.assertEqual(sorted(glob.glob(os.path.join(ask.DATA, "*.zim"))), [file("all", "2026-02"), file("top", "2026-02")])

    def test_manual_is_old_after_an_update(self):
        real = ask.omarchy_version
        try:
            ask.omarchy_version = lambda: "4.7"
            self.assertTrue(ask.manual_is_old(self.dir.name))
            with open(os.path.join(self.dir.name, ".manual"), "w") as f:
                f.write("4.7")
            self.assertFalse(ask.manual_is_old(self.dir.name))
            ask.omarchy_version = lambda: ""  # not known: leave it
            self.assertFalse(ask.manual_is_old(self.dir.name))
        finally:
            ask.omarchy_version = real

    def test_better_search_comes_along(self):
        steps = lambda: manage.steps(manage.Place(), "two")
        self.assertEqual(steps(), ["two", "ranker"])
        manage.get_one(manage.Place(), "one", lambda n: None)  # as when the rest was cancelled
        self.assertEqual((manage.better_search(manage.Place()), steps()), ("missing", ["two", "ranker"]))
        manage.get_one(manage.Place(), "ranker", lambda n: None)
        self.assertEqual((manage.better_search(manage.Place()), steps()), ("here", ["two"]))
        manage.remove(manage.Place(), "ranker")  # someone who does without it is not given it again
        self.assertEqual((manage.better_search(manage.Place()), steps()), ("removed", ["two"]))
        manage.get_one(manage.Place(), "ranker", lambda n: None)
        self.assertEqual(manage.better_search(manage.Place()), "here")
        ask.save_config(reranker={"url": "http://127.0.0.1:8081/v1/rerank"})  # their own
        manage.remove(manage.Place(), "one")
        self.assertEqual((manage.better_search(manage.Place()), steps()), ("here", ["two"]))

    def test_own_settings_stay(self):
        ask.save_config(server="http://127.0.0.1:1/v1", model="mine", models=["mine"])
        manage.get(manage.Place(), "one")
        c = ask.load_config()
        self.assertEqual((c["server"], c["model"], c["models"], "start" in c), ("http://127.0.0.1:1/v1", "mine", ["mine", "one"], False))

    def test_remove_keeps_shared_files_and_others(self):
        text = "[*]\na = 1\n\n[one]\nmodel = {0}/s.gguf\n; about the draft\nmodel-draft = {0}/d.gguf\n\n; about two\n[two]\nmodel = {0}/s.gguf\n"
        os.makedirs(os.path.join(ask.DATA, "models"))
        folder = os.path.join(ask.DATA, "models")
        for f in "sd":
            open(os.path.join(folder, f + ".gguf"), "w").close()
        open(os.path.join(ask.DATA, "chat-models.ini"), "w").write(text.format(folder))
        manage.remove(manage.Place(), "one")
        self.assertEqual(open(os.path.join(ask.DATA, "chat-models.ini")).read(), f"[*]\na = 1\n\n; about two\n[two]\nmodel = {folder}/s.gguf\n")
        self.assertEqual(os.listdir(folder), ["s.gguf"])

    def test_one_at_a_time_and_dead_jobs(self):
        place = manage.Place()
        manage.write_job(place, id="x", state="running", done=1, total=2)
        job = json.load(open(place.job)); job["pid"] = 1; json.dump(job, open(place.job, "w"))
        self.assertEqual(manage.read_job(place)["state"], "stopped")  # that number is another program now

    def test_data_folder(self):
        root = os.path.join(self.dir.name, "mine")
        os.makedirs(os.path.join(root, "Recipes")); os.makedirs(os.path.join(root, ".hidden"))
        ask.save_config(folder=root, libraries=[{"name": "Added", "path": self.dir.name}])
        self.assertEqual(ask.libraries(ask.load_config()), {"Added": self.dir.name, "Recipes": os.path.join(root, "Recipes")})
        open(os.path.join(root, "a.md"), "w").close()
        self.assertEqual(ask.libraries(ask.load_config())[ask.ALL_FILES], root)


if __name__ == "__main__": unittest.main()
