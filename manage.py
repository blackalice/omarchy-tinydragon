#!/usr/bin/env python3
"""Downloads, starts and stops what TinyDragon needs. Used by the bar menu; works from a terminal too.

  manage.py status [--json]      what is here, and what could be
  manage.py get ID               download a model, the engine or a data set; "setup" gets what suits this computer
  manage.py check                look for newer data sets, and fetch Omarchy's manual again
  manage.py cancel               stop the download; it carries on from there next time
  manage.py remove ID            delete a model that was downloaded
  manage.py use ID               answer with this model
  manage.py start | stop         the model server
  manage.py chat | folder        open the chat page, or the folder for your own data sets

Everything comes from the addresses in this file, is checked against the checksum beside it, and runs only on
this computer. Nothing starts by itself when the computer does.
"""
import argparse, glob, hashlib, json, os, re, shutil, signal, subprocess, sys, tarfile, time, urllib.error, urllib.request

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import ask
from ask import Problem

GB = 1e9
HUB = "https://huggingface.co/{}/resolve/{}/{}"
CHAT, SEARCH = "tinydragon-chat", "tinydragon-search"  # systemd units, which exist only while running
CHAT_PORT, SEARCH_PORT = 8391, 8392

# The build all of this was tested with. It runs models on the Hexagon NPU of Snapdragon laptops.
ENGINE = {"id": "engine", "version": "b13665", "size": 30143560,
          "url": "https://github.com/ggml-org/llama.cpp/releases/download/b13665/llama-b13665-bin-linux-arm64-snapdragon.tar.gz",
          "sha256": "d7ccffe03eb33acf93f195e5521a6de1bcf98d008b6ee2aade496567376258b1"}


def hub(repo, revision, name, size, sha256, key="model"):
    return {"key": key, "name": name.split("/")[-1], "url": HUB.format(repo, revision, name), "size": size, "sha256": sha256}


# memory: what it takes while answering, in GB. least: the computer's memory below which it is not suggested.
MODELS = [
    {"id": "gemma-4-e4b", "name": "Gemma 4 E4B", "about": "best", "memory": 4.9, "least": 14, "options": {"spec-type": "draft-mtp", "spec-draft-n-max": "1"}, "files": [
        hub("unsloth/gemma-4-E4B-it-qat-GGUF", "8c5a9e4fd548", "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf", 4215695776, "df0fd4ee07072c607c29a0a1cb4f98918426cca12f45a2776bdd6ee6d09a4de3"),
        hub("unsloth/gemma-4-E4B-it-qat-GGUF", "8c5a9e4fd548", "mtp-gemma-4-E4B-it.gguf", 59678016, "423074e537504b4f9ec5eafed5c639fac82c96631626efccacdd3c4039b20605", "model-draft")]},
    {"id": "gemma-4-e2b", "name": "Gemma 4 E2B", "about": "fast", "memory": 3.9, "least": 7, "options": {}, "files": [
        hub("google/gemma-4-E2B-it-qat-q4_0-gguf", "675cff42a74c", "gemma-4-E2B_q4_0-it.gguf", 3349516256, "fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634")]},
    {"id": "dr-tulu2-4b", "name": "DR-Tulu2 4B", "about": "research", "memory": 4.1, "least": 10, "options": {}, "files": [
        hub("bartowski/allenai_DR-Tulu2-4B-GGUF", "71847f39f71b", "allenai_DR-Tulu2-4B-Q4_0.gguf", 2634337472, "472d0b2941d2e1972ad286bb9dab6186dc276b1e0022dc8d2f82120abe1415cf")]},
    {"id": "qwen3.5-4b", "name": "Qwen3.5 4B", "about": "allround", "memory": 4.1, "least": 10, "options": {}, "files": [
        hub("unsloth/Qwen3.5-4B-GGUF", "e87f176479d0", "Qwen3.5-4B-Q4_0.gguf", 2583221408, "298fcb5fe7a77ccc79745ae24751560c5ac56874caff4bb39b1f2055bd72b8bb")]},
]
RERANKER = {"id": "qwen3-reranker", "name": "Qwen3 Reranker", "about": "reranker", "memory": 1.5, "least": 10, "options": {}, "files": [
    hub("ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF", "a02f48bb4f05", "qwen3-reranker-0.6b-q8_0.gguf", 639153184, "22c9979ce4fbcdc5acdc310c6641c32797eff1aa980b8f7a2db8a8ea23429a48")]}
# Text-only editions of English Wikipedia. The sizes are those of late 2026; the newest is what gets downloaded.
WIKIS = [{"id": "wikipedia", "edition": "top", "size": 3467743184}, {"id": "wikipedia-top1m", "edition": "top1m", "size": 23.3e9}, {"id": "wikipedia-all", "edition": "all", "size": 52.7e9}]
SETS = [{"id": "wikipedia", "name": "Wikipedia", "size": WIKIS[0]["size"]}, {"id": "omarchy", "name": "Omarchy", "size": 2e6}, {"id": "arch", "name": "Arch Wiki", "size": 21.3e6}]

CHAT_PRESETS = """; Made by TinyDragon. One model is loaded at a time, and gives its memory back after 10 minutes without a question.
version = 1

[*]
device = HTP0
n-gpu-layers = 99
ctx-size = 8192
parallel = 1
jinja = true
; Without this, larger models can run out of the NPU's address space.
no-host = true
sleep-idle-seconds = 600
; llama.cpp keeps up to 8 GB of old prompts by default.
cache-ram = 256
ctx-checkpoints = 4
chat-template-kwargs = {"enable_thinking":false}
reasoning-budget = 2000
; A model that is killed while answering keeps the NPU's memory until the computer restarts.
stop-timeout = 120
"""
SEARCH_PRESETS = """; Made by TinyDragon.
version = 1

[*]
device = HTP0
n-gpu-layers = 99
no-host = true
stop-timeout = 120
parallel = 1
sleep-idle-seconds = 600
cache-ram = 0
"""


class Place:
    """Where things are. The "engine" setting points it at a server that was set up by hand."""
    def __init__(self):
        self.config = ask.load_config()
        own = self.config.get("engine") or {}
        def path(key, default):
            return os.path.expanduser(str(own.get(key) or os.path.join(ask.DATA, default)))
        self.by_hand = bool(own.get("presets"))
        self.engine = path("folder", "engine")
        self.models = path("models", "models")
        self.presets = path("presets", "chat-models.ini")
        self.search_presets = path("search_presets", "search-models.ini")
        self.job = os.path.join(ask.DATA, "download.json")
        self.stop = own.get("stop")
        self.address = str(self.config.get("server") or f"http://127.0.0.1:{CHAT_PORT}/v1").rstrip("/")

    def server(self):
        return os.path.join(self.engine, "bin", "llama-server")

    def sections(self, path):
        """{model: {setting: value}} of a presets file."""
        found, section = {}, None
        try:
            with open(path) as f:
                for line in f:
                    m = re.match(r"\s*\[(.+?)\]\s*$", line)
                    if m:
                        section = found.setdefault(m[1], {})
                    elif section is not None and "=" in line and line.lstrip()[:1] not in ";#":
                        key, value = line.split("=", 1)
                        section[key.strip()] = value.strip()
        except OSError:
            pass
        return found

    def presets_of(self, model):
        return self.search_presets if model is RERANKER else self.presets

    def has(self, model):
        return os.path.isfile(self.sections(self.presets_of(model)).get(model["id"], {}).get("model", ""))


# --- this computer -------------------------------------------------------------

def memory():
    with open("/proc/meminfo") as f:
        found = dict(re.findall(r"^(\w+):\s+(\d+)", f.read(), re.M))
    return int(found["MemTotal"]) * 1024 / GB, int(found["MemAvailable"]) * 1024 / GB


NPU, HEAP, DRIVER = "/dev/fastrpc-cdsp", "/dev/dma_heap/system", "/usr/lib/libcdsprpc.so"


def hardware():
    """Whether the NPU can be used: "ready", or what stands in the way. "driver": its package is missing. "missing": the
    system does not show an NPU. "access": this account may not use it. "other": a computer this can't set up."""
    try:
        with open("/proc/device-tree/compatible") as f:
            snapdragon = "qcom," in f.read()
    except OSError:
        snapdragon = False
    if os.uname().machine != "aarch64" or not snapdragon:
        return "other"
    if not os.path.exists(DRIVER):
        return "driver"
    if not os.path.exists(NPU):
        return "missing"
    return "ready" if all(os.access(p, os.R_OK | os.W_OK) for p in (NPU, HEAP)) else "access"


def answers(address):
    try:
        with urllib.request.urlopen(address.removesuffix("/v1") + "/health", timeout=1):
            return True
    except (OSError, ValueError):
        return False


def active(unit):
    return subprocess.run(["systemctl", "--user", "is-active", "-q", unit], check=False).returncode == 0


# --- downloads -----------------------------------------------------------------

def alive(job):
    """Whether the job's process is still this program, and not another that got its number."""
    try:
        with open(f"/proc/{int(job['pid'])}/cmdline", "rb") as f:
            return b"manage.py" in f.read()
    except (OSError, KeyError, TypeError, ValueError):
        return False


def read_job(place):
    try:
        with open(place.job) as f:
            job = json.load(f)
    except (OSError, ValueError):
        return None
    if job.get("state") == "running" and not alive(job):
        job["state"] = "stopped"
    return job


def write_job(place, **job):
    os.makedirs(os.path.dirname(place.job), exist_ok=True)
    part = place.job + ".part"
    with open(part, "w") as f:
        json.dump({"pid": os.getpid(), "time": time.time(), **job}, f)
    os.replace(part, place.job)


def fetch(url, target, size, sha256, progress):
    """Downloads to target.part, going on from where it was, and keeps the file only if its checksum is right."""
    if os.path.isfile(target) and os.path.getsize(target) == size:
        progress(size)
        return
    os.makedirs(os.path.dirname(target), exist_ok=True)
    part, digest = target + ".part", hashlib.sha256()
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if have > size:
        os.remove(part)
        have = 0
    if size - have > shutil.disk_usage(os.path.dirname(target)).free - 2 * GB:
        raise Problem("space", "Not enough free disk space")
    if have:
        with open(part, "rb") as f:
            while block := f.read(1 << 20):
                digest.update(block)
    for attempt in range(6):
        if have >= size:
            break
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "tinydragon", **({"Range": f"bytes={have}-"} if have else {})})
            with urllib.request.urlopen(request, timeout=60) as r:
                if have and r.status != 206:
                    have, digest = 0, hashlib.sha256()
                with open(part, "ab" if have else "wb") as f:
                    while have < size and (block := r.read(min(1 << 20, size - have))):
                        f.write(block)
                        digest.update(block)
                        have += len(block)
                        progress(have)
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise Problem("download", f"The server said {e.code}") from None
        except OSError:
            pass
        if have < size:
            time.sleep(2 * (attempt + 1))
    if have < size:
        raise Problem("offline", "The download stopped. Is there an internet connection?")
    if digest.hexdigest() != sha256:
        os.remove(part)
        raise Problem("checksum", "The file was damaged on the way and has been deleted")
    os.replace(part, target)


def get_engine(place, progress):
    if os.access(place.server(), os.X_OK):
        return
    archive, new = os.path.join(ask.DATA, "engine.tar.gz"), place.engine + ".new"
    fetch(ENGINE["url"], archive, ENGINE["size"], ENGINE["sha256"], progress)
    shutil.rmtree(new, ignore_errors=True)
    with tarfile.open(archive) as t:
        t.extractall(new, filter="data")
    inside = [new, *(e.path for e in os.scandir(new) if e.is_dir())]
    found = next((d for d in inside if os.path.isfile(os.path.join(d, "bin", "llama-server"))), None)
    if not found:
        raise Problem("download", "The engine's archive is not laid out as expected")
    os.replace(found, place.engine)
    shutil.rmtree(new, ignore_errors=True)
    os.remove(archive)


def add_preset(path, model, files, header):
    text = header
    if os.path.exists(path):
        with open(path) as f:
            text = f.read()
    lines = [f"[{model['id']}]"] + [f"{key} = {file}" for key, file in files] + [f"{k} = {v}" for k, v in model["options"].items()]
    if model is RERANKER:
        lines += ["reranking = true", "ctx-size = 2048", "batch-size = 2048", "ubatch-size = 2048"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".part", "w") as f:
        f.write(text.rstrip("\n") + "\n\n" + "\n".join(lines) + "\n")
    os.replace(path + ".part", path)


def without_section(text, name):
    """The presets file without one model, leaving the rest and its comments as they were."""
    m = re.search(rf"^\[{re.escape(name)}\][^\n]*\n(?:(?!\s*\[).*\n?)*", text, re.M)
    if not m:
        return text
    # Comments at its end, after an empty line, are about whatever comes next.
    after = re.search(r"\n\n((?:;.*\n|\n)+)\Z", m[0])
    return text[:m.start()] + (after[1] if after else "") + text[m.end():]


def settings_for(place, model):
    """What the popup needs to know to use what was downloaded. Settings that are there already stay."""
    me = os.path.realpath(__file__)
    changes = {}
    if model is RERANKER:
        if not place.config.get("reranker"):
            changes["reranker"] = {"url": f"http://127.0.0.1:{SEARCH_PORT}/v1/rerank", "model": RERANKER["id"], "start": ["python3", "-I", me, "start", "--search"]}
        return changes
    if not place.config.get("server"):
        changes.update(server=f"http://127.0.0.1:{CHAT_PORT}/v1", start=["python3", "-I", me, "start"])
    listed = place.config.get("models") or []
    if model["id"] not in listed:
        changes["models"] = [*listed, model["id"]]
    if not place.config.get("model"):
        changes["model"] = model["id"]
    return changes


def best_model():
    total = memory()[0]
    return next((m for m in MODELS if total >= m["least"]), MODELS[1])


def manual(place):
    """The folder with Omarchy's manual, or nothing."""
    return next((p for p in ask.libraries(place.config).values() if os.path.exists(os.path.join(p, ".tinydragon-omarchy"))), "")


def has_manual(place):
    return bool(manual(place))


def has_hotkey():
    """Whether a Hyprland settings file mentions the popup. Hyprland itself only tells what a key is called."""
    for path in glob.glob(os.path.expanduser("~/.config/hypr/*.lua")) + glob.glob(os.path.expanduser("~/.config/hypr/*.conf")):
        try:
            with open(path, errors="replace") as f:
                if any("blackalice.tinydragon" in line and line.lstrip()[:2] != "--" and line.lstrip()[:1] != "#" for line in f):
                    return True
        except OSError:
            pass
    return False


def better_search(place):
    """Whether passages are ranked by a model: "here", "removed" when someone chose to do without, or "missing"."""
    if place.config.get("reranker") and (place.by_hand or place.has(RERANKER) or f":{SEARCH_PORT}/" not in str(place.config["reranker"].get("url"))):
        return "here"
    return "removed" if "reranker" in place.config and not place.config["reranker"] else "missing"


def steps(place, wanted):
    """What to download for this, in order. Any model brings the better search along if it is missing and there is memory for it."""
    search = better_search(place)
    extra = [RERANKER["id"]] if memory()[0] >= RERANKER["least"] and search != "here" else []
    if wanted == "setup":
        try:
            ask.find_wikipedia(place.config)
            wiki = []
        except Problem:
            wiki = ["wikipedia"]
        manual = [] if has_manual(place) else ["omarchy"]
        return ([] if place.has(best_model()) else [best_model()["id"]]) + extra + manual + wiki
    return [wanted] + (extra if not place.by_hand and search == "missing" and any(m["id"] == wanted for m in MODELS) else [])


def size_of(wanted):
    model = next((m for m in [*MODELS, RERANKER] if m["id"] == wanted), None)
    return sum(f["size"] for f in model["files"]) if model else next((int(x["size"]) for x in [ENGINE, *SETS, *WIKIS] if x["id"] == wanted), 0)


def get(place, wanted):
    job = read_job(place)
    if job and job["state"] == "running" and job.get("pid") != os.getpid():
        raise Problem("busy", "Something is already being downloaded")
    if wanted not in ("setup", "engine", *(x["id"] for x in [*MODELS, RERANKER, *SETS, *WIKIS])):
        raise Problem("unknown", f"Nothing called {wanted}")
    todo = steps(place, wanted)
    total, done, last = sum(map(size_of, todo)), 0, [0.0]
    now_getting = [""]

    def progress(now):
        if time.time() - last[0] > 0.4:
            last[0] = time.time()
            write_job(place, id=wanted, step=now_getting[0], state="running", done=min(done + now, total), total=total)
    try:
        write_job(place, id=wanted, step=todo[0] if todo else "", state="running", done=0, total=total)
        for step in todo:
            now_getting[0] = step
            get_one(Place(), step, progress)  # each step may change the settings
            done += size_of(step)
        write_job(place, id=wanted, step="", state="done", done=total, total=total)
    except Problem as e:
        write_job(place, id=wanted, step=now_getting[0], state="failed", problem=e.code, done=0, total=total)
        raise
    except (OSError, ValueError, tarfile.TarError) as e:
        write_job(place, id=wanted, step=now_getting[0], state="failed", problem="download", done=0, total=total)
        raise Problem("download", str(e)) from None


def get_one(place, wanted, progress):
    model = next((m for m in [*MODELS, RERANKER] if m["id"] == wanted), None)
    if model:
        if not place.by_hand:
            if hardware() != "ready":
                raise Problem("driver" if hardware() in ("driver", "missing", "access") else "hardware", "The NPU can't be used yet. See: manage.py status")
            get_engine(place, lambda now: None)
        files, done = [], 0
        for f in model["files"]:
            target = os.path.join(place.models, f["name"])
            fetch(f["url"], target, f["size"], f["sha256"], lambda now: progress(done + now))
            done += f["size"]
            files.append((f["key"], target))
        if not place.has(model):
            add_preset(place.presets_of(model), model, files, SEARCH_PRESETS if model is RERANKER else CHAT_PRESETS)
        changes = settings_for(place, model)
        if changes:
            ask.save_config(**changes)
        restart(place)
    elif wanted == "engine":
        get_engine(place, progress)
    elif any(w["id"] == wanted for w in WIKIS):
        edition = next(w["edition"] for w in WIKIS if w["id"] == wanted)
        before, used = wikipedias(place).get(edition), os.path.expanduser(place.config.get("wikipedia") or "")
        new = get_wikipedia(edition, progress)
        if not before or before == used or not used:  # updating one that is not in use does not change which is
            ask.save_config(wikipedia=new)
        for old in glob.glob(os.path.join(glob.escape(ask.DATA), f"wikipedia_en_{edition}_nopic_*")):
            if old != new:
                os.remove(old)
    else:
        ask.library(argparse.Namespace(action="add", what=wanted, name=None, json=False))


def wikipedias(place):
    """{edition: path} of what is on this computer: downloaded here, or beside the file in the settings."""
    found = {}
    chosen = os.path.expanduser(place.config.get("wikipedia") or "")
    for folder in dict.fromkeys(filter(None, (os.path.dirname(chosen), ask.DATA))):
        for path in sorted(glob.glob(os.path.join(glob.escape(folder), "wikipedia_en_*_nopic_*.zim")), reverse=True):
            edition = re.search(r"_en_(\w+?)_nopic_", os.path.basename(path))[1]
            found.setdefault(edition, path)
            if path == chosen:
                found[edition] = path
    return found


def newest(edition, listing):
    return max(re.findall(rf'href="(wikipedia_en_{edition}_nopic_\d{{4}}-\d\d\.zim)"', listing), default="")


def month(path):
    found = re.search(r"(\d{4}-\d\d)\.zim$", path)
    return found[1] if found else ""


def check(place):
    """Looks for newer versions. Omarchy's manual is small and is fetched at once; Wikipedia waits to be asked for."""
    try:
        listing = ask.get(ask.DOWNLOADS, 30).decode()
        found = {}
        for w in WIKIS:
            name = newest(w["edition"], listing)
            if name and w["edition"] in wikipedias(place):
                with urllib.request.urlopen(urllib.request.Request(ask.DOWNLOADS + name, method="HEAD"), timeout=30) as r:
                    found[w["edition"]] = {"month": month(name), "size": int(r.headers["Content-Length"])}
        if has_manual(place):
            ask.download_omarchy(manual(place))
    except (OSError, ValueError) as e:
        raise Problem("offline", f"Could not look for updates: {e}") from None
    os.makedirs(ask.DATA, exist_ok=True)
    with open(os.path.join(ask.DATA, "updates.json.new"), "w") as f:
        json.dump(found, f)
    os.replace(os.path.join(ask.DATA, "updates.json.new"), os.path.join(ask.DATA, "updates.json"))


def refresh(place):
    """Fetches Omarchy's manual again if Omarchy was updated. The bar asks for this once, when it starts."""
    folder = manual(place)
    if folder and place.config.get("refresh") is not False and ask.manual_is_old(folder):
        ask.download_omarchy(folder)


def known_updates():
    try:
        with open(os.path.join(ask.DATA, "updates.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def get_wikipedia(edition, progress):
    """Downloads the newest text-only one of this size and returns where it is."""
    name = newest(edition, ask.get(ask.DOWNLOADS, 30).decode())
    if not name:
        raise Problem("download", "Kiwix does not list it any more")
    url = ask.DOWNLOADS + name
    with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30) as r:
        size = int(r.headers["Content-Length"])
    want = ask.get(url + ".sha256", 30).decode().split()[0]
    target = os.path.join(ask.DATA, name)
    fetch(url, target, size, want, progress)
    return target


def cancel(place):
    job = read_job(place)
    if job and job["state"] == "running":
        os.kill(int(job["pid"]), signal.SIGTERM)
        write_job(place, **{k: v for k, v in job.items() if k not in ("pid", "time")} | {"state": "stopped"})


def remove_wikipedia(place, wiki):
    path = wikipedias(place).get(wiki["edition"], "")
    if os.path.dirname(path) != ask.DATA:
        raise Problem("unknown", "Only a Wikipedia that was downloaded here can be removed")
    os.remove(path)
    if os.path.expanduser(place.config.get("wikipedia") or "") == path:
        ask.save_config(wikipedia=next(iter(wikipedias(Place()).values()), ""))


def remove(place, wanted):
    wiki = next((w for w in WIKIS if w["id"] == wanted), None)
    if wiki:
        return remove_wikipedia(place, wiki)
    model = next((m for m in [*MODELS, RERANKER] if m["id"] == wanted), None)
    path = place.presets_of(model) if model else ""
    sections = place.sections(path) if model else {}
    if wanted not in sections:
        raise Problem("unknown", f"No model called {wanted} to remove")
    stop(place)
    mine = {v for k, v in sections[wanted].items() if k in ("model", "model-draft", "mmproj")}
    others = {v for name, s in sections.items() if name != wanted for v in s.values()}
    with open(path) as f:
        text = f.read()
    if place.by_hand:
        shutil.copy2(path, f"{path}.bak.{int(time.time())}")
    with open(path + ".part", "w") as f:
        f.write(without_section(text, wanted))
    os.replace(path + ".part", path)
    for file in mine - others:  # one file may serve two entries, such as with and without images
        if os.path.dirname(os.path.realpath(file)) == os.path.realpath(place.models) and os.path.isfile(file):
            os.remove(file)
    if model is RERANKER:
        ask.save_config(reranker=None)
    else:
        left = [m for m in place.config.get("models") or [] if m != wanted]
        ask.save_config(models=left, **({"model": left[0] if left else ""} if place.config.get("model") == wanted else {}))


# --- running -------------------------------------------------------------------

def launch(place, unit, presets, port, most):
    if active(unit):
        return
    lib = os.path.join(place.engine, "lib")
    environment = {"LD_LIBRARY_PATH": lib, "ADSP_LIBRARY_PATH": lib, "GGML_HEXAGON_LIBHTP_DIR": lib, "DSPQUEUE_QUEUE_MONITOR": "2"}  # some X2 firmware hangs without the last one
    # Killing it in the middle of an answer would keep the NPU's memory taken until a restart.
    subprocess.run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={unit}", "--property=SendSIGKILL=no", "--property=TimeoutStopSec=60",
                    *(f"--setenv={k}={v}" for k, v in environment.items()), place.server(), "--models-preset", presets, "--models-max", str(most), "--host", "127.0.0.1", "--port", str(port)], check=True)


def start(place, search=False):
    if place.by_hand:
        command = (place.config.get("reranker") or {}).get("start") if search else place.config.get("start")
        if command:
            subprocess.run([os.path.expanduser(str(c)) for c in command], check=True, stdout=subprocess.DEVNULL)
        return
    if not os.access(place.server(), os.X_OK):
        raise Problem("nomodel", "Download a model first, from the menu in the bar")
    unit, presets, port = (SEARCH, place.search_presets, SEARCH_PORT) if search else (CHAT, place.presets, CHAT_PORT)
    launch(place, unit, presets, port, 1)
    for _ in range(120):
        if answers(f"http://127.0.0.1:{port}"):
            return
        if not active(unit):
            break
        time.sleep(0.5)
    raise Problem("nomodel", f"The model server did not start. To see why: journalctl --user -u {unit}")


def busy(place):
    """Whether a loaded model is answering. A sleeping one is not asked, because that would wake it."""
    base = place.address.removesuffix("/v1")
    try:
        models = json.loads(ask.get(base + "/v1/models", 2))["data"]
        for m in models:
            if (m.get("status") or {}).get("value") == "loaded":
                if any(s.get("is_processing") for s in json.loads(ask.get(f"{base}/slots?model={m['id']}&autoload=false", 2))):
                    return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return False


def stop(place):
    if place.stop:
        subprocess.run([os.path.expanduser(str(c)) for c in place.stop], check=True, stdout=subprocess.DEVNULL)
        return
    if place.by_hand:
        return
    for _ in range(120):
        if not busy(place):
            break
        time.sleep(0.5)
    else:
        raise Problem("answering", "The model is still answering. Stop the answer first")
    units = [u for u in (SEARCH, CHAT) if active(u)]
    if units:
        subprocess.run(["systemctl", "--user", "stop", *units], check=False)


def restart(place):
    """The server reads the list of models when it starts, so stop it. The next question starts it again."""
    if answers(place.address) and (place.stop or not place.by_hand):
        stop(place)


def status(place):
    total, free = memory()
    kind = hardware()
    here = [{**{k: m[k] for k in ("id", "name", "about", "memory")}, "size": sum(f["size"] for f in m["files"]), "here": place.has(m), "fits": total >= m["least"]} for m in [*MODELS, RERANKER]]
    known = {m["id"] for m in MODELS}
    extra = [{"id": name, "name": name, "about": "", "memory": 0, "size": 0, "here": True, "fits": True} for name in place.sections(place.presets) if name != "*" and name not in known]
    have = ask.libraries(place.config)
    try:
        wiki = ask.find_wikipedia(place.config)
    except Problem:
        wiki = ""
    disk, wikis = shutil.disk_usage(os.path.expanduser("~")).free, wikipedias(place)
    sizes = [{"id": w["id"], "size": w["size"], "here": w["edition"] in wikis, "used": wikis.get(w["edition"]) == wiki != "", "fits": disk > w["size"] + 2 * GB,
              "removable": os.path.dirname(wikis.get(w["edition"], "")) == ask.DATA, "needs": [] if shutil.which("kiwix-serve") else ["kiwix-tools"], "month": month(wikis[w["edition"]]) if w["edition"] in wikis else ""} for w in WIKIS]
    for w, size in zip(WIKIS, sizes):
        new = known_updates().get(w["edition"])
        size["newer"] = bool(size["here"] and new and new["month"] > size["month"])
        if size["newer"]:
            size.update(size=new["size"], fits=disk > new["size"] + 2 * GB)
    newer = {"wikipedia": any(s["newer"] and s["used"] for s in sizes), "omarchy": has_manual(place) and ask.manual_is_old(manual(place))}
    present = {"wikipedia": bool(wiki), "omarchy": has_manual(place), "arch": ask.ARCH in have.values()}
    needs = {"wikipedia": [] if shutil.which("kiwix-serve") else ["kiwix-tools"], "arch": [] if os.path.isdir(ask.ARCH) else ["arch-wiki-docs"]}
    todo = steps(place, "setup")
    return {"hardware": "ready" if place.by_hand else kind, "engine": place.by_hand or os.access(place.server(), os.X_OK), "managed": not place.by_hand or bool(place.stop),
            "running": answers(place.address), "model": place.config.get("model") or "", "memory": round(total, 1), "free": round(free, 1), "disk": round(shutil.disk_usage(os.path.expanduser("~")).free / GB),
            "models": here[:-1] + extra, "reranker": {**here[-1], "here": better_search(place) == "here", "state": better_search(place), "own": place.by_hand}, "best": best_model()["id"], "hotkey": has_hotkey(), "job": read_job(place), "folder": ask.data_folder(place.config),
            "wikipedias": sizes, "sets": [{**s, "here": present[s["id"]], "newer": newer.get(s["id"], False), "needs": needs.get(s["id"], [])} for s in SETS], "own": list(ask.own_libraries(place.config)),
            "setup": {"id": "setup", "size": sum(map(size_of, todo)), "steps": todo, "needs": sorted({p for s in todo for p in needs.get(s, [])})}}


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=["status", "get", "check", "refresh", "cancel", "remove", "use", "start", "stop", "chat", "folder"])
    p.add_argument("id", nargs="?")
    p.add_argument("--json", action="store_true")
    p.add_argument("--search", action="store_true", help="start: the reranking model")
    args = p.parse_args()
    place = Place()
    if args.action in ("get", "remove", "use") and not args.id:
        p.error(f"{args.action} what? See: manage.py status")
    if args.action == "status":
        s = status(place)
        if args.json:
            print(json.dumps(s, ensure_ascii=False))
            return
        print({"ready": "The NPU is ready.", "driver": "The NPU needs its driver first:  sudo pacman -S fastrpc",
               "missing": "The driver is here, but the system shows no NPU. Restart first. If that doesn't help, this laptop's NPU may not be supported yet.",
               "access": "This account may not use the NPU yet. Run  omarchy update  and restart.", "other": "This computer has no NPU this can set up. Any OpenAI-compatible server works: see the README."}[s["hardware"]])
        print(f"{s['free']} GB of {s['memory']} GB memory free, {s['disk']} GB of disk. The model server is {'on' if s['running'] else 'off'}.\n")
        names = {"wikipedia": "Popular articles", "wikipedia-top1m": "Top million", "wikipedia-all": "Every article"}
        for m in [*s["models"], s["reranker"], *({**w, "name": names[w["id"]]} for w in s["wikipedias"]), *s["sets"][1:]]:
            print(f"  {'*' if m['here'] else ' '} {m['id']:<20} {m['name']:<20} {m['size'] / GB:5.1f} GB" + ("" if m.get("fits", True) else "  (too large for this computer)"))
        print("\n* is here. To download one: manage.py get ID")
    elif args.action == "get":
        get(place, args.id)
    elif args.action == "check":
        check(place)
        print("\n".join(f"{x['id']}: there is a newer one, {x['size'] / GB:.1f} GB. To download it: manage.py get {x['id']}" for x in status(place)["wikipedias"] if x["newer"]) or "Up to date.")
    elif args.action == "refresh":
        refresh(place)
    elif args.action == "cancel":
        cancel(place)
    elif args.action == "remove":
        remove(place, args.id)
    elif args.action == "use":
        wiki = next((w for w in WIKIS if w["id"] == args.id), None)
        if wiki and wiki["edition"] in wikipedias(place):
            ask.save_config(wikipedia=wikipedias(place)[wiki["edition"]])
            return
        if args.id not in place.sections(place.presets):
            raise Problem("unknown", f"No model called {args.id}")
        ask.save_config(model=args.id)
    elif args.action == "start":
        start(place, args.search)
    elif args.action == "stop":
        stop(place)
    elif args.action == "chat":
        if place.config.get("chat"):  # another chat page, such as Open WebUI
            subprocess.Popen([os.path.expanduser(str(c)) for c in place.config["chat"]], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        start(place)
        ask.show(place.address.removesuffix("/v1"))
    elif args.action == "folder":
        os.makedirs(ask.data_folder(place.config), exist_ok=True)
        ask.show(ask.data_folder(place.config))


if __name__ == "__main__":
    try:
        main()
    except Problem as e:
        print(e, file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
