#!/usr/bin/env python3
"""Answer a question with a local model, looking it up in an offline library first.

  ask.py                           used by the popup: one JSON line in, JSON lines out
  ask.py ask [--in NAME] QUESTION  the same from a terminal
  ask.py library                   show the libraries; also: add PATH, add arch, add omarchy, update, remove
  ask.py model [NAME|next]         show the models, or choose one
  ask.py open PATH [SECTION]       open an article in the browser, offline
  ask.py check                     show what is set up and what is missing
  ask.py setup [--lang en]         choose and download a Wikipedia

Standard library only. Talks to a model server on this machine and to a kiwix-serve
it starts for the length of one question, or half an hour for an opened article. Only `setup` and
`library add omarchy` use the internet.
"""
import argparse, ast, datetime, glob, hashlib, html, json, math, multiprocessing, operator, os, re, shutil, socket, sqlite3, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))  # `python3 -I`, as the popup runs this, leaves it out
sys.dont_write_bytecode = True
import prompts

NAME = "tinydragon"
WIKIPEDIA = "Wikipedia"  # the library that is always offered
CONFIG = os.environ.get("TINYDRAGON_CONFIG") or os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), NAME, "config.json")
DATA = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), NAME)
# Tried in order when the config names no server: llama.cpp, Ollama, LM Studio.
COMMON = ["http://127.0.0.1:8080/v1", "http://127.0.0.1:11434/v1", "http://127.0.0.1:1234/v1"]
READER = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or DATA, NAME + "-reader")  # address of the reader an opened article uses
SELECTION_LIMIT = 6000
DOWNLOADS = "https://download.kiwix.org/zim/wikipedia/"


class Problem(Exception):
    """Something the user can fix. `code` picks the popup's message."""
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


# --- settings and the model server -----------------------------------------

def load_config():
    try:
        with open(CONFIG) as f:
            c = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise Problem("config", f"{CONFIG}: {e}")
    if not isinstance(c, dict):
        raise Problem("config", f"{CONFIG}: expected a JSON object")
    return c


def get(url, timeout=5, headers=None):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": NAME, **(headers or {})}), timeout=timeout) as r:
        return r.read()


def start(command):
    """Run a start command from the user's own config: a list, never a shell string."""
    if command:
        if not isinstance(command, list):
            raise Problem("config", "start commands must be lists, such as [\"systemctl\", \"--user\", \"start\", \"my-model\"]")
        subprocess.run([os.path.expanduser(str(a)) for a in command], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def save_config(**changes):
    """Write the chosen model to the config, keeping everything else in it."""
    config = {**load_config(), **changes}
    path = os.path.realpath(CONFIG)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)
        f.write("\n")
    if os.path.exists(path):
        shutil.copymode(path, path + ".new")
    os.replace(path + ".new", path)


class Model:
    def __init__(self, config):
        self.headers = {"Content-Type": "application/json"}
        self.context = config.get("context") or 8192
        self.cut = False  # whether the last answer ran into the length limit
        if config.get("key_file"):
            with open(os.path.expanduser(config["key_file"])) as f:
                self.headers["Authorization"] = "Bearer " + f.read().strip()
        start(config.get("start"))
        servers = [config["server"].rstrip("/")] if config.get("server") else COMMON
        deadline = time.time() + (60 if config.get("start") else 0)
        while True:
            for self.url in servers:
                try:
                    listed = json.loads(get(self.url + "/models", headers=self.headers)).get("data") or []
                    self.names = [m["id"] for m in self.chat_models(listed)]
                    self.name = config.get("model") or self.pick(listed)
                    return
                except (OSError, ValueError, AttributeError, KeyError):
                    pass
            if time.time() >= deadline:
                raise Problem("nomodel", "No model server answered at " + ", ".join(servers))
            time.sleep(0.3)

    @staticmethod
    def chat_models(listed):
        return [m for m in listed if not re.search(r"embed|rerank|bge-|minilm", m.get("id", ""), re.I)]

    @staticmethod
    def pick(listed):
        """A model already in memory if the server says so, otherwise the first that can chat."""
        chat = Model.chat_models(listed)
        if not chat:
            raise Problem("nomodel", "The model server has no chat models")
        loaded = [m for m in chat if isinstance(m.get("status"), dict) and m["status"].get("value") == "loaded"]
        return (loaded or chat)[0]["id"]

    def fit(self, messages, reply):
        """The latest messages that leave room for the reply. Counted in characters: about three to a token, to be safe."""
        room = max(3000, (self.context - reply - 300) * 3) - sum(len(m["content"]) for m in messages if m["role"] == "system")
        kept = []
        for m in reversed([m for m in messages if m["role"] != "system"]):
            room -= len(m["content"])
            if kept and room < 0:
                break
            kept.insert(0, m)
        while len(kept) > 1 and kept[0]["role"] == "assistant":
            kept.pop(0)
        return [m for m in messages if m["role"] == "system"] + kept

    def request(self, messages, think, max_tokens, stream):
        body = {"model": self.name, "messages": messages, "stream": stream, "temperature": 0.2, "max_tokens": max_tokens,
                "chat_template_kwargs": {"enable_thinking": think}}
        if not think and ":11434/" in self.url:
            body["reasoning_effort"] = "none"  # Ollama's way of saying the same
        return urllib.request.urlopen(urllib.request.Request(self.url + "/chat/completions", json.dumps(body).encode(), self.headers), timeout=300)

    def say(self, prompt, max_tokens):
        with self.request([{"role": "user", "content": prompt}], False, max_tokens, False) as r:
            text = json.load(r)["choices"][0]["message"].get("content") or ""
        return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()

    def stream(self, messages, think, length=1500):
        """Yields ("think", "") while it reasons, then ("text", piece)."""
        length, self.cut = 3000 if think else length, False
        with self.request(self.fit(messages, length), think, length, True) as r:
            for line in r:
                if not line.startswith(b"data: ") or line.strip() == b"data: [DONE]":
                    continue
                part = json.loads(line[6:])
                if "error" in part:
                    raise RuntimeError(part["error"])
                choice = (part.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                self.cut = self.cut or choice.get("finish_reason") == "length"
                if delta.get("reasoning_content") or delta.get("reasoning"):
                    yield "think", ""
                if delta.get("content"):
                    yield "text", delta["content"]


# --- Wikipedia ---------------------------------------------------------------

STOP = set("a an the of in on at to for from by with and or is are was were be been do does did how what when where who whom which why whose many much that this it its as than then into about have has had can could would should i you he she they we".split())
SKIP_CLASSES = {"reference", "navbox", "reflist", "references", "mw-editsection", "hatnote", "sidebar", "metadata", "noprint"}
SKIP_SECTIONS = {"references", "external links", "see also", "further reading", "notes", "bibliography", "sources", "citations"}


def words(text):
    return [w for w in re.findall(r"[^\W_]+", text.lower()) if w not in STOP]


class Article(HTMLParser):
    """Collects (section, text) blocks: paragraphs, list items and table rows."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self.section, self.text = [], "", []
        self.skip, self.depth, self.row, self.heading = None, 0, 0, False

    def flush(self):
        text = re.sub(r"\s+", " ", "".join(self.text)).strip()
        self.text = []
        if text:
            self.blocks.append((self.section, text))

    def handle_starttag(self, tag, attrs):
        if self.skip:
            self.depth += tag == self.skip
            return
        if tag in ("style", "script") or SKIP_CLASSES & set((dict(attrs).get("class") or "").split()):
            if tag not in ("br", "img", "hr", "input", "link", "meta", "wbr"):
                self.skip, self.depth = tag, 1
            return
        if tag in ("h1", "h2", "h3"):
            self.flush()
            self.heading, self.row = True, 0
        elif tag == "tr":
            self.flush()
            self.row += 1
        elif tag in ("p", "li", "dd") and not self.row:
            self.flush()
        elif tag in ("td", "th", "br", "li", "div", "p"):
            self.text.append(" ")

    def handle_endtag(self, tag):
        if self.skip:
            self.depth -= tag == self.skip
            if not self.depth:
                self.skip = None
            return
        if tag in ("h1", "h2", "h3") and self.heading:
            title = re.sub(r"\s+", " ", "".join(self.text)).strip()
            self.text, self.heading = [], False
            self.section = "" if tag == "h1" else title.rstrip("# ")
        elif tag == "tr":
            self.flush()
            self.row = max(0, self.row - 1)
        elif tag in ("p", "li", "dd", "ul", "ol", "table") and not self.row:
            self.flush()

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)


def find_wikipedia(config):
    if config.get("wikipedia"):
        path = os.path.expanduser(config["wikipedia"])
        if os.path.isfile(path):
            return path
        raise Problem("nowiki", f"No file at {path}")
    found = sorted(glob.glob(os.path.join(glob.escape(DATA), "*.zim")), key=os.path.getmtime)
    if not found:
        raise Problem("nowiki", "No offline Wikipedia. Run: ask.py setup")
    return found[-1]


class Wiki:
    def __init__(self, path):
        server = shutil.which("kiwix-serve")
        if not server:
            raise Problem("nokiwix", "kiwix-serve is missing. Install the kiwix-tools package")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        # It exits by itself if this process goes away, however that happens.
        self.process = subprocess.Popen([server, "-i", "127.0.0.1", "-p", str(port), "-a", str(os.getpid()), path],
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.url, self.book = f"http://127.0.0.1:{port}", None
        for _ in range(500):
            if self.process.poll() is not None:
                break
            try:
                self.book = re.search(r'href="/content/([^"/]+)"', get(self.url + "/catalog/v2/entries").decode()).group(1)
                return
            except (OSError, AttributeError):
                time.sleep(0.02)
        self.close()
        raise Problem("nowiki", f"kiwix-serve could not open {path}")

    def close(self):
        self.process.terminate()
        self.process.wait()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def query(self, page, **params):
        return get(f"{self.url}/{page}?" + urllib.parse.urlencode({"content": self.book, **params}), timeout=20)

    def suggest(self, title):
        return [(m["path"], m["value"]) for m in json.loads(self.query("suggest", term=title, count=6)) if m.get("kind") == "path" and m.get("path")]

    def search(self, text):
        try:
            root = ET.fromstring(self.query("search", pattern=text, pageLength=25, format="xml"))
        except (urllib.error.HTTPError, ET.ParseError):
            return []
        prefix = f"/content/{self.book}/"
        return [(urllib.parse.unquote(i.findtext("link", "")[len(prefix):]), i.findtext("title", "")) for i in root.iter("item")]

    def find(self, titles, searches, subjects_=(), limit=8):
        """Articles most likely to help: exact titles, then similar titles, then full text."""
        score, names = Counter(), {}

        def add(hits, weight, count):
            hits = [(p, t) for p, t in hits if not re.match(r"(Category|Portal|Template|Wikipedia|File|Help):", p)][:count]
            for i, (path, title) in enumerate(hits):
                score[path] += weight / (i + 1)
                names.setdefault(path, title)
        for title in titles:
            path = (title[:1].upper() + title[1:]).replace(" ", "_")
            add([(path, title)], 3, 1)  # may not exist: article() then returns nothing
            add(self.suggest(title), 1, 3)
        for title in subjects_:
            add([(title.replace(" ", "_"), title)], 1.5, 1)
        for text in searches:
            add(self.search(text), 1.5, 5)
        return [(p, names[p]) for p, _ in score.most_common(limit + 3)]

    def article(self, path):
        """(address after redirects, title, blocks), or None when this edition doesn't have it."""
        try:
            with urllib.request.urlopen(f"{self.url}/content/{self.book}/{urllib.parse.quote(path)}", timeout=20) as r:
                address, page = r.geturl(), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError:
            return None
        title = re.search(r"<title>(.*?)</title>", page, re.S)
        parser = Article()
        parser.feed(page)
        parser.flush()
        return address, html.unescape(title.group(1)).strip() if title else path.replace("_", " "), parser.blocks


def passages(title, blocks, size=900):
    out, section, buffer = [], "", []

    def flush():
        if buffer:
            out.append({"title": title, "section": section, "text": " ".join(buffer)})
            buffer.clear()
    for where, text in blocks:
        if where != section:
            flush()
            section = where
        if len(text) < 12 or where.lower() in SKIP_SECTIONS:
            continue
        for i in range(0, len(text), size):
            if sum(map(len, buffer)) + len(text[i:i + size]) > size:
                flush()
            buffer.append(text[i:i + size])
    flush()
    return out


def singular(word):
    return word[:-3] + "y" if len(word) > 4 and word.endswith("ies") else word[:-1] if len(word) > 3 and word.endswith("s") and word[-2] not in "su" else word


def rank_words(question, found, count, main=()):
    """BM25: good at names and numbers, and needs no extra model. Passages from the `main` articles count for more."""
    docs = [Counter(map(singular, words(f"{p['title']} {p['section']} {p['text']}"))) for p in found]
    if not docs:
        return []
    average = sum(sum(d.values()) for d in docs) / len(docs)
    rarity = {}
    for t in set(map(singular, words(question))):
        n = sum(t in d for d in docs)
        rarity[t] = math.log(1 + (len(docs) - n + 0.5) / (n + 0.5))
    score = [sum(r * d[t] * 2.2 / (d[t] + 1.2 * (0.25 + 0.75 * sum(d.values()) / average)) for t, r in rarity.items() if t in d) * (1.6 if p.get("path") in main else 1) for p, d in zip(found, docs)]
    return [found[i] for i in sorted(range(len(docs)), key=lambda i: -score[i])[:count]]


def rank_model(config, question, found, count):
    """Optional: a reranking model (llama-server --reranking) reads and orders the passages."""
    start(config.get("start"))
    body = {"model": config.get("model", ""), "query": question, "documents": [p["text"] if p.get("path") == "shortcuts.md" else f"{p['title']} - {p['section']}: {p['text']}" for p in found]}
    for attempt in range(60):
        try:
            with urllib.request.urlopen(urllib.request.Request(config["url"], json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=120) as r:
                results = json.load(r)["results"]
            for x in results:
                found[x["index"]]["score"] = x["relevance_score"]
            return [found[x["index"]] for x in sorted(results, key=lambda x: -x["relevance_score"])[:count]]
        except urllib.error.HTTPError as e:
            if e.code != 503:
                raise
        except urllib.error.URLError:
            if not config.get("start"):
                raise
        time.sleep(0.25)
    raise RuntimeError("the reranker did not start")


def best(config, question, found, count):
    """The passages that fit best: by the reranking model if there is one, otherwise in the order given."""
    if config.get("reranker") and len(found) > 1:
        try:
            found = rank_model(config["reranker"], question, found, count)
            # With a clear answer in hand, passages about something else only distract a small model.
            return [p for i, p in enumerate(found) if i < 2 or p["score"] > 0.05] if sure(found) else found
        except (OSError, ValueError, KeyError, RuntimeError) as e:
            print(f"reranker: {e}; ranking by words instead", file=sys.stderr)
    return found[:count]


def top_score(found):
    """The reranking model's best score, or None without one. Only for models that score from 0 to 1."""
    scores = [p["score"] for p in found if "score" in p]
    return max(scores) if scores and all(0 <= x <= 1 for x in scores) else None


def weak(found):
    top = top_score(found)
    return top is not None and top < 0.3


def sure(found):
    return (top_score(found) or 0) > 0.8


def read_plan(text, kinds="title|search", most=3):
    plan = {kind: [] for kind in kinds.split("|")}
    for kind, value in re.findall(rf"^\W*({kinds})\w*\W*:\W*(.+?)\W*$", text, re.M | re.I):
        found = plan[kind.lower()]
        if len(found) < most and value not in found:
            found.append(value)
    return plan


def subjects(question):
    """Names in the question, such as Iceland or Solar System: often the title of the article that has the answer."""
    names = re.findall(r"(?:[A-Z0-9][\w'’.-]*)(?: (?:(?:of|the|and|de|la) )*[A-Z0-9][\w'’.-]*)*", question)
    names = [re.sub(r"['’]s?$", "", n.strip(".")) for n in names]
    return [n for n in dict.fromkeys(names) if words(n) and not n.isdigit() and n.lower() not in STOP][:3]


class WikiSearch:
    """Looks one question up in a .zim file, and can look again somewhere else."""
    def __init__(self, model, wiki, config, question, name=WIKIPEDIA):
        self.model, self.wiki, self.config, self.question, self.name = model, wiki, config, question, name
        self.articles, self.main, self.missing, self.used, self.tried = {}, [], [], set(), set()

    def open(self, titles, searches, limit=8):
        """Reads the articles that fit best. Returns the paths of the new ones, best first."""
        names, new = subjects(self.question) if not self.tried else [], []
        wanted = {t.lower() for t in list(titles) + names}
        for path, _ in self.wiki.find(titles, searches, names, limit):
            if path in self.tried or len(new) == limit:
                continue
            self.tried.add(path)
            article = self.wiki.article(path)
            if not article:
                self.missing.append(path.replace("_", " "))
                continue
            real = urllib.parse.unquote(article[0].split(f"/content/{self.wiki.book}/", 1)[-1])
            if real not in self.articles:
                self.articles[real] = [{**p, "path": real} for p in passages(article[1], article[2])]
                new.append(real)
            # The article about the subject, not one that only mentions it.
            if real not in self.main and (path.replace("_", " ").lower() in wanted or article[1].lower() in wanted):
                self.main.append(real)
        return new

    def first(self):
        plan = read_plan(self.model.say(prompts.PLAN.format(name="an offline Wikipedia" if self.name == WIKIPEDIA else self.name, question=self.question), 150))
        opened = self.open(plan["title"], plan["search"] + [" ".join(words(self.question))])
        # The fact box and introduction hold most simple facts, but rarely repeat the question's words.
        lead = [path for path in opened if path in self.main][:2] or opened[:1]
        first = [p for path in lead for p in self.articles[path][:2]]
        rest = [p for path in opened for p in (self.articles[path][2:] if path in lead else self.articles[path])]
        if self.config.get("reranker"):
            found = best(self.config, self.question, first + rank_words(self.question, rest, 30 - len(first), self.main), 8)
            # A question about two things needs both, even when one of them fits the question much better.
            alone = [self.articles[path][:2] for path in self.main[:3] if self.articles[path] and not any(p["path"] == path for p in found)]
            return self.give(found[:8 - len(alone)] + [p for parts in alone for p in parts] if len(self.main) > 1 else found)
        return self.give(first + rank_words(self.question, rest, 8 - len(first), self.main))

    def again(self):
        """Somewhere else to look, knowing what has been read. Returns only passages not given before."""
        outline = []
        for path in (self.main + [p for p in self.articles if p not in self.main])[:5]:
            unread = dict.fromkeys(p["section"] for p in self.articles[path] if p["section"] and id(p) not in self.used)
            if self.articles[path]:
                outline.append(f"- {self.articles[path][0]['title']}: " + "; ".join(list(unread)[:25]))
        plan = read_plan(self.model.say(prompts.AGAIN.format(name=self.name, read="\n".join(outline) or "- nothing", question=self.question,
            missing=f"It has no article called: {'; '.join(self.missing[:6])}.\n" if self.missing else ""), 200), "section|title|search")
        new = self.open(plan["title"], plan["search"], 6)
        wanted = {re.sub(r"\W+", " ", part.lower()).strip() for line in plan["section"] for part in re.split(r"[>:;]", line)}
        text = " ".join([self.question] + plan["search"])
        unread = [p for parts in self.articles.values() for p in parts if id(p) not in self.used]
        chosen = rank_words(text, [p for p in unread if p["section"] and re.sub(r"\W+", " ", p["section"].lower()).strip() in wanted], 4, self.main)
        lead = [p for path in new if path in self.main for p in self.articles[path][:2]][:4]
        picked = list({id(p): p for p in lead + chosen}.values())
        rest = [p for p in unread if not any(p is q for q in picked)]
        if self.config.get("reranker"):
            return self.give(best(self.config, self.question, picked + rank_words(text, rest, 30 - len(picked), self.main), 8))
        return self.give(picked + rank_words(text, rest, 10 - len(picked), self.main))

    def absent(self):
        """What the question is about, if there is no article on it."""
        about = set(words(self.question))
        return next((t for t in self.missing if words(t) and set(words(t)) <= about and t.lower() in self.question.lower()
                     and not any(set(words(t)) <= set(words(m)) for m in self.main)), "")

    def give(self, found):
        self.used.update(id(p) for p in found)
        return found


# --- other libraries: a folder of documents, or any .zim file -----------------

INDEX_VERSION = 3  # raise it when documents are read differently, so that every index is made again
DOCUMENTS = {".md", ".markdown", ".txt", ".org", ".rst", ".html", ".htm", ".pdf"}
ARCH = "/usr/share/doc/arch-wiki/html/en"
MANUAL = "https://omarchy.org/manual/"
ALL_FILES = "All my files"  # the data folder itself, when there are files next to the folders
OMARCHY = os.environ.get("OMARCHY_PATH") or "/usr/share/omarchy"


def data_folder(config):
    """Where people put their own folders. In Documents, so that removing the plugin's data never takes them along."""
    if config.get("folder"):
        return os.path.realpath(os.path.expanduser(str(config["folder"])))
    documents = os.path.expanduser("~/Documents")
    try:
        with open(os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "user-dirs.dirs")) as f:
            m = re.search(r'^XDG_DOCUMENTS_DIR="(?:\$HOME/)?([^"$]+)"', f.read(), re.M)
        documents = os.path.join(os.path.expanduser("~"), m[1]) if m else documents
    except OSError:
        pass
    return os.path.join(documents, "TinyDragon")


def own_libraries(config, taken=()):
    """Every folder and .zim file in the data folder is a library, without having to add it."""
    root, found = data_folder(config), {}
    try:
        entries = sorted(os.scandir(root), key=lambda e: e.name.lower())
    except OSError:
        return {}
    loose = False
    for entry in entries[:200]:
        if entry.name[0] == ".":
            continue
        name, kind = os.path.splitext(entry.name)
        if entry.is_dir():
            found[entry.name[:30].strip()] = entry.path
        elif kind.lower() == ".zim":
            found[name[:30].strip()] = entry.path
        else:
            loose = loose or kind.lower() in DOCUMENTS
    if loose:  # files put straight into it
        found[ALL_FILES] = root
    return {n: p for n, p in found.items() if n and n != WIKIPEDIA and n not in taken}


def libraries(config):
    """{name: path} of the libraries next to Wikipedia: those in the settings, then those in the data folder."""
    added = {str(x["name"]): os.path.expanduser(str(x["path"])) for x in config.get("libraries") or []
             if isinstance(x, dict) and x.get("name") and x.get("path")}
    paths = {os.path.realpath(p) for p in added.values()}
    return {**added, **{n: p for n, p in own_libraries(config, added).items() if os.path.realpath(p) not in paths}}


def span(value):
    """A cell's rowspan or colspan. The page is not trusted to be sensible."""
    return min(max(int(value), 1), 100) if re.fullmatch(r"\d{1,4}", value or "") else 1


def table_rows(rows):
    """[(group, text, [[heading, value]] or None)] of a table's rows, each value next to its column's heading. A bare row of numbers means nothing.
    rows: [[(is heading, text, columns, rows)]]. A row that is one wide cell names the group of rows below it."""
    grid, held = [], {}
    for row in rows:
        line, cells = [], iter(row)
        while True:
            if len(line) in held:
                cell, left = held.pop(len(line))
                if left > 1:
                    held[len(line)] = (cell, left - 1)
                line.append(cell)
                continue
            cell = next(cells, None)
            if cell is None:
                break
            for _ in range(cell[2]):
                if cell[3] > 1:
                    held[len(line)] = (cell, cell[3] - 1)
                line.append(cell)
        grid.append(line)
    top = 0
    while top < len(grid) and len({id(c) for c in grid[top]}) > 1 and all(c[0] for c in grid[top]):
        top += 1
    heads = [list(dict.fromkeys(c[1] for c in column if c[1])) for column in zip(*grid[:top])]
    if not top or len(heads) < 2 or top == len(grid):
        return [("", " ".join(c[1] for c in row if c[1]), None) for row in rows]
    out, group, first = [], "", [c[1] for c in grid[top - 1]]
    for line in grid[top:]:
        if len({id(c) for c in line}) == 1:
            group = line[0][1]
            continue
        if [c[1] for c in line] == first:
            continue
        parts, above, values = [], None, []
        for i, cell in enumerate(line):
            head = heads[i] if i < len(heads) else []
            if i and cell is line[i - 1] or not cell[1]:
                continue
            values.append([" / ".join(head), cell[1]])
            if len(head) > 1 and head[0] == above:
                parts[-1] += f", {' '.join(head[1:])} {cell[1]}"
            elif len(head) > 1:
                parts.append(f"{head[0]}: {' '.join(head[1:])} {cell[1]}")
            else:
                parts.append(f"{head[0]}: {cell[1]}" if head else cell[1])
            above = head[0] if len(head) > 1 else None
        out.append((group, "; ".join(parts), values))
    return out


class Page(Article):
    """A web page saved as a file. Unlike Wikipedia's, it is full of commands, so <pre> keeps its lines."""
    def __init__(self, title=""):
        super().__init__()
        self.pre, self.title = False, title
        self.tables, self.rows, self.cell, self.names = 0, [], None, []
        self.records = []  # (section, [[heading, value]]) of every table row, for questions about all of them

    def end_cell(self):
        if self.cell:
            text = re.sub(r"\s+", " ", "".join(self.text)).strip()
            # A wiki links ヴァンパイア to its page "Vampire", which is what someone may type.
            names = [n for n in dict.fromkeys(self.names) if n.isascii() and n.lower() not in text.lower()]
            if self.rows and not text.isascii() and len(names) == 1:
                text += f" ({names[0]})"
            self.rows[-1].append((self.cell[0], text, *self.cell[1:]))
        self.text, self.cell, self.names = [], None, []

    def in_table(self, tag, attrs):
        """Handles a tag inside a table. A table inside a cell is read as that cell's text."""
        attrs = dict(attrs)
        if self.tables == 1 and tag == "tr":
            self.end_cell()
            self.rows.append([])
        elif self.tables == 1 and tag in ("td", "th"):
            self.end_cell()
            if not self.rows:
                self.rows.append([])
            self.cell = (tag == "th", span(attrs.get("colspan")), span(attrs.get("rowspan")))
        else:
            if tag == "a" and attrs.get("title"):
                self.names.append(attrs["title"].replace(" (page does not exist)", ""))
            self.text.append(" " if tag in ("td", "th", "tr", "br", "li", "div", "p", "pre", "dd", "dt") else "")

    def end_table(self):
        self.end_cell()
        for group, text, values in table_rows([r for r in self.rows if r]):
            section = " > ".join(x for x in (self.section, group) if x)
            if text:
                self.blocks.append((section, text))
            if values:
                self.records.append((section, values))
        self.rows = []

    def handle_starttag(self, tag, attrs):
        if not self.skip and not self.pre and tag == "table":
            if not self.tables:
                self.flush()
            self.tables += 1
        elif self.tables and not self.skip and tag not in ("style", "script", "button", "svg") and not SKIP_CLASSES & set((dict(attrs).get("class") or "").split()):
            self.in_table(tag, attrs)
        elif not self.skip and dict(attrs).get("id") == "toc":
            self.skip, self.depth = tag, 1
        elif not self.skip and (tag in ("nav", "footer", "aside", "button", "svg") or "archwiki-template-meta-related-articles" in (dict(attrs).get("class") or "")):
            self.skip, self.depth = tag, 1
        elif tag == "pre" and not self.skip:
            self.flush()
            self.pre = True
        elif self.pre:
            self.depth += tag == self.skip
        else:
            super().handle_starttag({"h4": "h3", "h5": "h3", "dt": "p"}.get(tag, tag), attrs)

    def handle_endtag(self, tag):
        if self.tables and not self.skip:
            if tag == "table":
                self.tables -= 1
                if not self.tables:
                    self.end_table()
            elif self.tables == 1 and tag in ("td", "th", "tr"):
                self.end_cell()
        elif tag == "h1" and self.heading and not self.skip:
            # The page's own name is not a section, but some wikis use h1 for sections too.
            name = re.sub(r"\s+", " ", "".join(self.text)).strip()
            super().handle_endtag(tag)
            self.section = "" if name.lower() in self.title.lower() else name
        elif self.pre and not self.skip:
            if tag == "pre":
                text, self.text, self.pre = "".join(self.text).strip("\n"), [], False
                if text.strip():
                    self.blocks.append((self.section, text))
        else:
            super().handle_endtag({"h4": "h3", "h5": "h3", "dt": "p"}.get(tag, tag))


def read_page(text, name):
    title = re.search(r"<title>(.*?)</title>", text, re.S)
    title = re.sub(r" [-–|] (ArchWiki|Omarchy|Omarchy Manual)$", "", html.unescape(title[1]).strip()) if title else name
    body = re.search(r'<div class="[^"]*mw-parser-output"|<main\b|<article\b|<body\b', text)
    end = re.search(r'class="printfooter"|class="catlinks"|</main>', text)
    page = Page(title)
    page.feed(text[body.start() if body else 0:end.start() if end else len(text)])
    if page.tables:
        page.end_table()
    page.flush()
    return title, page.blocks, page.records


def read_text(text, name):
    """Markdown, Org and plain text: headings make sections, blank lines make blocks."""
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    title, section, blocks, block, fenced = "", "", [], [], False
    for line in text.splitlines() + [""]:
        heading = None if fenced else re.match(r"(#{1,6}|\*+) +(.+?)[ #]*$", line)
        if heading and (heading[1][0] == "#" or name.endswith(".org")):
            blocks.append((section, "\n".join(block)))
            block = []
            if heading[1] in ("#", "*") and not title and not section:
                title = heading[2]
            else:
                section = heading[2]
        elif line.lstrip().startswith("```"):
            fenced = not fenced
        elif line.strip() or fenced:
            block.append(line.rstrip())
        else:
            blocks.append((section, "\n".join(block)))
            block = []
    blocks.append((section, "\n".join(block)))
    return title or os.path.splitext(name)[0].replace("_", " ").replace("-", " "), [b for b in blocks if b[1].strip()]


def read_document(path):
    """(title, blocks, table rows) of one file."""
    name, kind = os.path.basename(path), os.path.splitext(path)[1].lower()
    if kind == ".pdf":
        if not shutil.which("pdftotext"):
            return name, [], []
        text = subprocess.run(["pdftotext", "-q", path, "-"], stdin=subprocess.DEVNULL, capture_output=True, timeout=60).stdout.decode("utf-8", "replace")
        return os.path.splitext(name)[0], [(f"page {n}", re.sub(r"\s*\n\s*", " ", b).strip()) for n, page in enumerate(text.split("\f"), 1)
                                           for b in re.split(r"\n\s*\n", page) if b.strip()], []
    with open(path, "rb") as f:
        text = f.read(5_000_000).decode("utf-8", "replace")
    return read_page(text, os.path.splitext(name)[0]) if kind.startswith(".htm") else (*read_text(text, name), [])


def split(blocks, size=900):
    """[(section, text)] pieces a small model can read several of."""
    out, buffer, section = [], [], None
    for where, text in blocks + [(None, "")]:
        if buffer and (where != section or sum(map(len, buffer)) + len(text) > size):
            out.append((section, "\n".join(buffer)))
            buffer = []
        section = where
        while len(text) > size:
            cut = max(text.rfind("\n", 0, size), text.rfind(". ", 0, size) + 1, size // 2)
            out.append((section, text[:cut].strip()))
            text = text[cut:]
        if text.strip():
            buffer.append(text.strip("\n"))
    return out


def digest(job):
    path, name = job
    try:
        title, blocks, records = read_document(path)
        return name, title, split(blocks), records
    except (OSError, ValueError, AssertionError, subprocess.SubprocessError) as e:
        print(f"skipped {path}: {e}", file=sys.stderr)
        return name, "", [], []


class Folder:
    """Documents in a folder, with a search index kept up to date as they change."""
    def __init__(self, path, emit=lambda kind, text: None):
        self.root = os.path.realpath(path)
        if not os.path.isdir(self.root):
            raise Problem("library", f"No folder at {path}")
        if os.path.exists(os.path.join(self.root, ".tinydragon-omarchy")):
            write_omarchy(self.root)
        os.makedirs(os.path.join(DATA, "index"), mode=0o700, exist_ok=True)
        self.index = index_file(self.root)
        os.close(os.open(self.index, os.O_CREAT, 0o600))
        self.db = sqlite3.connect(self.index, timeout=30)
        self.db.executescript("create table if not exists files(name text primary key, stamp text, first int, last int);"
                              "create table if not exists records(name text, title text, section text, cells text);"
                              "create index if not exists records_name on records(name);"
                              "create virtual table if not exists pieces using fts5(title, section, text, name unindexed, tokenize='porter unicode61 remove_diacritics 2');")
        if self.db.execute("pragma user_version").fetchone()[0] != INDEX_VERSION:
            self.db.executescript(f"delete from files; delete from pieces; delete from records; pragma user_version = {INDEX_VERSION};")
        self.refresh(emit)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def documents(self):
        found = {}
        for folder, inside, names in os.walk(self.root):
            inside[:] = [d for d in inside if d[0] != "." and d not in ("node_modules", "__pycache__")]
            for name in names:
                if name[0] != "." and os.path.splitext(name)[1].lower() in DOCUMENTS:
                    path = os.path.join(folder, name)
                    try:
                        info = os.stat(path)
                    except OSError:
                        continue
                    found[os.path.relpath(path, self.root)] = f"{info.st_mtime_ns} {info.st_size}"
            if len(found) > 20000:
                raise Problem("library", f"More than 20,000 documents in {self.root}. Choose a smaller folder")
        return found

    def refresh(self, emit):
        now, before = self.documents(), {n: (s, a, b) for n, s, a, b in self.db.execute("select * from files")}
        gone = [n for n, (stamp, *_) in before.items() if now.get(n) != stamp]
        new = [n for n, stamp in now.items() if before.get(n, ("",))[0] != stamp]
        if not gone and not new:
            return
        emit("index", "")
        with self.db:
            for name in gone:
                self.db.execute("delete from pieces where rowid between ? and ?", before[name][1:])
                self.db.execute("delete from files where name = ?", (name,))
                self.db.execute("delete from records where name = ?", (name,))
            jobs = [(os.path.join(self.root, n), n) for n in new]
            if len(jobs) > 40:
                with multiprocessing.get_context("fork").Pool(min(4, os.cpu_count() or 1)) as pool:
                    self.store(pool.imap(digest, jobs, 8), now)
            else:
                self.store(map(digest, jobs), now)

    def store(self, documents, stamps):
        for name, title, pieces, records in documents:
            first = (self.db.execute("select max(rowid) from pieces").fetchone()[0] or 0) + 1
            self.db.executemany("insert into pieces(rowid, title, section, text, name) values (?, ?, ?, ?, ?)",
                                [(first + i, title, section, text, name) for i, (section, text) in enumerate(pieces)])
            self.db.executemany("insert into records values (?, ?, ?, ?)", [(name, title, section, json.dumps(cells, ensure_ascii=False)) for section, cells in records])
            self.db.execute("insert or replace into files values (?, ?, ?, ?)", (name, stamps[name], first, first + len(pieces) - 1))

    def rank(self, text, only="", limit=30):
        """Pieces with any of these words, best first. `only` narrows it to some titles or one document."""
        text = re.sub(r"\bwi-?fi\b", "wifi wi-fi wireless", text, flags=re.I)
        query = " OR ".join(f'"{w}"' for w in dict.fromkeys(words(text)))
        if not query:
            return []
        where = f"({only}) AND ({query})" if only else query
        return [row for row, in self.db.execute("select rowid from pieces where pieces match ? order by bm25(pieces, 6, 4, 1) limit ?", (where, limit))]

    def inside(self, path, text):
        """The pieces of one document, best first."""
        rows = self.db.execute("select first, last from files where name = ?", (path,)).fetchone()
        query = " OR ".join(f'"{w}"' for w in dict.fromkeys(words(text)))
        if not rows or not query:
            return []
        return [row for row, in self.db.execute("select rowid from pieces where pieces match ? and rowid between ? and ? order by bm25(pieces, 6, 4, 1)", (query, *rows))]

    def find(self, question, titles=(), searches=(), count=8, skip=()):
        """The pieces that rank best over all the searches, not too many from one document."""
        score = Counter()
        for text, weight in [(question, 2)] + [(t, 1) for t in searches]:
            for i, row in enumerate(self.rank(text)):
                score[row] += weight / (6 + i)
            if weight == 1 and len(set(words(text))) == 1:  # one word is usually a command: where is it used for this?
                for i, row in enumerate(self.rank(question, f'"{words(text)[0]}"', 6)):
                    score[row] += 2 / (6 + i)
        for title in titles:  # pages about the subject, not only ones that mention it
            only = " AND ".join(f'title:"{w}"' for w in dict.fromkeys(words(title)))
            for i, row in enumerate(self.rank(question, only, 6) if only else []):
                score[row] += 2 / (6 + i)
        found, used = [], Counter()
        # On Omarchy, how to do something is first of all a shortcut.
        first = [] if skip else self.shortcuts(question)
        for row in first + [row for row, _ in score.most_common() if row not in first]:
            title, section, text, name = self.db.execute("select title, section, text, name from pieces where rowid = ?", (row,)).fetchone()
            if used[name] < max(4, count // 3) and len(found) < count and (name, section or "", text) not in skip:
                used[name] += 1
                found.append({"title": title, "section": section or "", "text": text, "path": name, "row": row})
        return found

    def widen(self, found, most=4, limit=1900):
        """Adds what stands just before and after the best passages, so "the command above" is there too."""
        given = {p["row"] for p in found}
        for p in found[:most]:
            around = p["text"]
            for row in (p["row"] - 1, p["row"] + 1):
                near = self.db.execute("select section, text from pieces where rowid = ? and name = ?", (row, p["path"])).fetchone()
                if near and row not in given and (near[0] or "") == p["section"] and len(around) + len(near[1]) < limit:
                    around = near[1] + "\n" + around if row < p["row"] else around + "\n" + near[1]
                    given.add(row)
            p["around"] = around
        return found

    def pieces(self, rows):
        found = [self.db.execute("select title, section, text, name, rowid from pieces where rowid = ?", (row,)).fetchone() for row in rows]
        return [{"title": t, "section": s or "", "text": text, "path": name, "row": row} for t, s, text, name, row in found]

    def shortcuts(self, question, limit=3):
        span = self.db.execute("select first, last from files where name = 'shortcuts.md'").fetchone()
        if not span or not os.path.exists(os.path.join(self.root, ".tinydragon-omarchy")):
            return []
        return [row for row in self.rank(question, 'title:"keyboard shortcuts"', limit) if span[0] <= row <= span[1]]


def index_file(root):
    return os.path.join(DATA, "index", hashlib.sha256(root.encode()).hexdigest()[:16] + ".db")


class FolderSearch:
    """Looks one question up in a folder of documents, and can look again somewhere else."""
    def __init__(self, model, folder, config, question, name):
        self.model, self.folder, self.config, self.question, self.name, self.used = model, folder, config, question, name, []

    def first(self):
        plan = read_plan(self.model.say(prompts.FOLDER_PLAN.format(name=self.name, question=self.question), 120))
        return self.give(self.choose(plan, 8))

    def again(self):
        read = "\n".join(dict.fromkeys(f"- {p['title']}: {p['section']}" for p in self.used))
        plan = read_plan(self.model.say(prompts.FOLDER_AGAIN.format(name=self.name, read=read or "- nothing", question=self.question), 150))
        return self.give(self.choose(plan, 10, {(p["path"], p["section"], p["text"]) for p in self.used}))

    def absent(self):
        return ""

    def choose(self, plan, count, skip=()):
        if not self.config.get("reranker"):
            return self.folder.widen(self.folder.find(self.question, plan["title"], plan["search"], count, skip))
        found = self.folder.find(self.question, plan["title"], plan["search"], 26, skip)
        # A page about a feature often reads better than the line with its shortcut, so the shortcuts are judged apart.
        keys = [] if skip else self.folder.pieces(self.folder.shortcuts(" ".join([self.question] + plan["search"]), 14))
        keys = [p for p in best(self.config, self.question, keys, 2) if p.get("score", 0) > 0.5]
        rest = best(self.config, self.question, [p for p in found if p["path"] != "shortcuts.md"], 26)
        rest = self.read_on(rest, " ".join([self.question] + plan["search"]), skip)
        rest = self.folder.widen(keys + rest[:count + 2 - len(keys)])
        if not ERASING.search(self.question):  # nobody asked for a command that wipes a disk
            safe = [p for p in rest if not erases(p.get("around", p["text"]))]
            rest = safe or rest
        return rest[:count]

    def read_on(self, found, text, skip, pages=2, more=14):
        """Reads further into the best pages: the right page is often found by a paragraph that is not the one with the answer."""
        if top_score(found) is None:
            return found
        seen, rows = {p["row"] for p in found}, []
        for path in list(dict.fromkeys(p["path"] for p in found))[:pages]:
            rows += [row for row in self.folder.inside(path, text) if row not in seen][:more]
        extra = [p for p in self.folder.pieces(rows) if (p["path"], p["section"], p["text"]) not in skip]
        found = sorted(found + best(self.config, self.question, extra, len(extra)), key=lambda p: -p.get("score", 0))
        # Above this the scores hardly differ, so the page with the most to say goes first, leaving room for others.
        good = [p for p in found if p.get("score", 0) > 0.95]
        size = Counter(p["path"] for p in good)
        good.sort(key=lambda p: -size[p["path"]])
        first, used = [], Counter()
        for p in good:
            used[p["path"]] += 1
            if used[p["path"]] <= 6:
                first.append(p)
        # In the page's own order: the usual way tends to be explained first, and the exceptions after it.
        place = {path: i for i, path in enumerate(dict.fromkeys(p["path"] for p in first))}
        first.sort(key=lambda p: (place[p["path"]], p["row"]))
        return first + [p for p in found if not any(p is x for x in first)]

    def give(self, found):
        self.used += found
        return found


# --- questions about a whole table ----------------------------------------------

# "Which songs are level 19?" cannot be answered from a few passages. The model only writes a small filter;
# the counting and sorting is done here, and the filter is shown so that it can be checked. English only, like sums.
WHOLE_TABLE = re.compile(r"\bhow many\b|\b(list|every|all)\b|^\W*(which|what)( \w+){0,2} (?!is\b|was\b|does\b|has\b)\w+s\b|\b(most|least|top \d+|\w{2,}est)\b", re.I)
SHOWN = 40


def numbers(value):
    """The numbers a cell stands for: "14 (SA)" is 14, "180-720" both, "7→6" was changed to 6."""
    value = value.split("→")[-1]
    m = re.match(r"\s*[~≈]?\s*(\d[\d,]*(?:\.\d+)?)(?:\s*[-–~]\s*(\d[\d,]*(?:\.\d+)?))?", value)
    return [float(x.replace(",", "")) for x in m.groups() if x] if m else []


def fits(value, sign, wanted):
    if sign == "contains":
        return wanted.lower() in value.lower()
    want, have = numbers(wanted), numbers(value)
    if not want or not re.fullmatch(r"[\d.,\s]+", wanted):
        return sign == "=" and bool(re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", value, re.I))
    return any({"=": h == want[0], ">": h > want[0], "<": h < want[0], ">=": h >= want[0], "<=": h <= want[0]}[sign] for h in have)


class Table:
    """The rows of all tables with the same columns, over the pages of a library."""
    def __init__(self, columns):
        self.columns, self.rows = columns, []  # rows: (path, title, section, {column: value})

    def matching(self, asked):
        """The columns meant by "SP Challenge", or by "SP" for any of them."""
        want = set(re.findall(r"\w+", asked.lower()))
        exact = [c for c in self.columns if set(re.findall(r"\w+", c.lower())) == want]
        return exact or [c for c in self.columns if want and want <= set(re.findall(r"\w+", c.lower()))]


    def asked_for(self, columns, question):
        """The columns the question means. For "the hardest", a model picks one level of difficulty: that should be all of them."""
        asked, out = set(words(question)), list(columns)
        for c in columns:
            head, _, last = c.partition(" / ")
            if last and not asked & set(words(last)):
                out += [other for other in self.columns if other.startswith(head + " / ")]
        return list(dict.fromkeys(out))

    def sections_in(self, question):
        """The parts of section names that the question spells out, such as "Removed Songs"."""
        asked, columns = set(words(question)), {w for c in self.columns for w in words(c)}
        found = []
        for part in dict.fromkeys(part for r in self.rows for part in r[2].split(" > ")):
            own = set(words(part))
            if own - columns and len(own & asked) >= 0.8 * len(own) and (own - columns) & asked:
                found.append(part)
        return found


def tables(folder, question, least=8, most=5):
    """The larger tables of the pages that may be about the question."""
    names = [n for n, in folder.db.execute("select distinct name from records")]
    if len(names) > 12:
        near = [folder.db.execute("select name from pieces where rowid = ?", (row,)).fetchone()[0] for row in folder.rank(question, "", 60)]
        names = [n for n in dict.fromkeys(near) if n in set(names)][:6]
    found = {}
    for name in names:
        for title, section, cells in folder.db.execute("select title, section, cells from records where name = ? order by rowid", (name,)):
            cells = dict(json.loads(cells))
            table = found.setdefault(tuple(cells), Table(list(cells)))
            table.rows.append((name, title, section, cells))
    return sorted((t for t in found.values() if len(t.rows) >= least and len(t.columns) > 1), key=lambda t: -len(t.rows))[:most]


def pages_named(question, pages):
    """The pages whose own word is in the question: "A20" tells A20's page from A3's."""
    parts = {p: set(re.findall(r"\w+", t)) for p, t in pages.items()}
    shared = set.intersection(*parts.values()) if parts else set()
    asked = set(re.findall(r"\w+", question))
    lower = {w.lower() for w in asked}
    # One letter counts only as a capital: "DDR A", not "a song".
    def named(own):
        return {w for w in own - shared if (w in asked if len(w) == 1 else w.lower() in lower)}
    whole = {p for p, own in parts.items() if own - shared and named(own) == own - shared}
    if whole:  # "A20" is the page A20 and not A20 PLUS, and the other way round
        return {p for p in whole if not any(parts[p] < parts[other] for other in whole)}
    return {p for p, own in parts.items() if named(own)}


def describe(found, pages, question=""):
    asked = set(words(question))
    out = [f"page {i}: {title}" for i, title in enumerate(pages.values(), 1)]
    for i, table in enumerate(found, 1):
        example = table.rows[len(table.rows) // 2][3]
        sections = Counter(r[2] for r in table.rows if r[2])
        for name in list(sections):  # the ones that sound like the question first, then the larger ones
            sections[name] += 1000 * len(asked & set(words(name)))
        sections = [name for name, _ in sections.most_common(12)]
        out.append(f"\ntable {i}, {len(table.rows)} rows\ncolumns: " + "; ".join(f"{c} (such as {example[c][:30]})" for c in table.columns) + ("\nsections: " + "; ".join(sections) if sections else ""))
    return "\n".join(out)


def read_filter(text, found, pages, question=""):
    """The model's filter as (table, {page paths}, section, [(columns, sign, value)], (columns, highest) or None), or None if it makes no sense."""
    table, chosen, section, where, order = None, set(), [], [], None
    if len(re.findall(r"^\W*section\W*:", text, re.M | re.I)) > 1:  # all of them, one by one
        text = re.sub(r"^\W*section\W*:.*$", "", text, flags=re.M | re.I)
    for key, value in re.findall(r"^\W*(table|page|section|where|sort)\W*:\s*(.+?)\s*$", text, re.M | re.I):
        key = key.lower()
        if key == "table":
            n = re.match(r"\D*(\d+)", value)
            table = found[int(n[1]) - 1] if n and 0 < int(n[1]) <= len(found) else None
            if not table:
                return None
        elif not table:
            return None
        elif key == "page":
            chosen |= {list(pages)[int(n) - 1] for n in re.findall(r"\d+", value) if 0 < int(n) <= len(pages)}
        elif key == "section" and value.lower() not in ("any", "all", "none"):
            section = [value]
        elif key == "where":
            m = re.match(r"(.+?)\s*(>=|<=|=|>|<|\bcontains\b)\s*(.+)$", value, re.I)
            columns = table.matching(m[1]) if m else []
            if not columns:
                if m and m[1].lower().startswith("section"):
                    continue
                return None
            value = m[3].strip("\"'")
            # "Any", or the page again as if it were a value: neither narrows anything down.
            if value.lower() in ("*", "any", "all") or any(value.lower() in pages[p].lower() for p in chosen):
                continue
            if question:  # models like to add conditions that nobody asked for
                if not (set(re.findall(r"\w+", value.lower())) & set(re.findall(r"\w+", question.lower()))):
                    continue
                columns = table.asked_for(columns, question)
            where.append((columns, m[2].lower(), value))
        elif key == "sort" and value.lower() != "none":
            m = re.match(r"(highest|lowest)\s+(.+)|(.+?)\s+(highest|lowest)$", value, re.I)
            columns = table.matching(m[2] or m[3]) if m else []
            if not columns:
                return None
            columns = table.asked_for(columns, question) if question else columns
            filled = [v for r in table.rows for c in columns for v in [r[3].get(c, "")] if re.search(r"\w", v)]
            if len([v for v in filled if numbers(v)]) > 0.6 * len(filled):  # there is no highest name
                order = (columns, (m[1] or m[4]).lower() == "highest")
    if question:
        chosen = pages_named(question, pages) if table else chosen
        section = table.sections_in(question) if table else section
    return (table, chosen, section, where, order) if table and (section or where or order) else None


def look_through(filter_, question):
    """(rows, the filter in words) for a filter."""
    table, chosen, section, where, order = filter_
    want = {part.lower() for part in section}
    rows = [r for r in table.rows if (not chosen or r[0] in chosen) and want <= set(r[2].lower().split(" > "))
            and all(any(fits(r[3].get(c, ""), sign, value) for c in columns) for columns, sign, value in where)]
    used = [c for columns, *_ in where + ([order] if order else []) for c in columns]
    once = {}  # the same thing may be in several tables
    for r in rows:
        once.setdefault((*[r[3][c] for c in table.columns[:2]], *[r[3].get(c) for c in used]), r)
    rows = list(once.values())
    def common(columns):
        return columns[0] if len(columns) == 1 else " or ".join(columns) if len(columns) < 3 else "any " + " or ".join(dict.fromkeys(c.split(" / ")[0] for c in columns))
    said = [f"{common(columns)} {sign} {value}" for columns, sign, value in where] + ([f"in {' > '.join(section)}"] if section else [])
    if order:
        pick = max if order[1] else min
        def key(r):
            values = [n for c in order[0] for n in numbers(r[3].get(c, ""))]
            return pick(values) if values else None
        rows = sorted((r for r in rows if key(r) is not None), key=key, reverse=order[1])
        count = re.search(r"\btop (\d+)|\b(\d+) \w*est\b", question, re.I)
        if rows:
            rows = rows[:int(count[1] or count[2])] if count else [r for r in rows if key(r) == key(rows[0])]
        said.append(f"{'highest' if order[1] else 'lowest'} {common(order[0])}")
    return rows, "; ".join(said)


def whole_table(model, folder, question, name):
    """(text, sources, how many) from going through a whole table, or None if that does not suit the question."""
    found = tables(folder, question) if WHOLE_TABLE.search(question) and not re.match(r"\W*how (do|can|to|does|should)\b", question, re.I) else []
    if not found:
        return None
    pages = {r[0]: r[1] for table in found for r in table.rows}
    written = model.say(prompts.TABLES.format(name=name, tables=describe(found, pages, question), question=question), 100)
    rows, said, filter_ = [], "", None
    if re.search(r"^\W*table\W*:", written, re.M | re.I):
        # It may pick the wrong table. The columns it names tell which one it meant.
        first = re.search(r"table\W*:\D*(\d+)", written, re.I)
        for i in dict.fromkeys(([int(first[1])] if first else []) + list(range(1, len(found) + 1))):
            filter_ = read_filter(re.sub(r"(table\W*:).*", rf"\g<1> {i}", written, count=1, flags=re.I), found, pages, question)
            rows, said = look_through(filter_, question) if filter_ else ([], "")
            if rows:
                break
    if not rows:  # a section the question spells out needs no model
        for table in found:
            section = table.sections_in(question)
            if section:
                filter_ = (table, pages_named(question, pages), section, [], None)
                rows, said = look_through(filter_, question)
                if rows:
                    break
    if not rows:
        return None
    table, chosen, _, where, order = filter_
    used = [c for columns, _, _ in where for c in columns] + (order[0] if order else [])
    several = len({r[0] for r in rows}) > 1
    lines = []
    for path, title, section, cells in rows[:SHOWN]:
        tell = [c for columns, sign, value in where for c in columns if fits(cells[c], sign, value)]
        if order:  # only the columns that make it the highest or lowest
            values = {c: (max if order[1] else min)(numbers(cells[c])) for c in order[0] if numbers(cells[c])}
            tell += [c for c, n in values.items() if n == (max if order[1] else min)(values.values())]
        more = [f"{c.replace(' / ', ' ')} {cells[c]}" for c in dict.fromkeys(tell) if c != table.columns[0]]
        lines.append(f"- {cells[table.columns[0]]}" + (f" ({cells[table.columns[1]]})" if table.columns[1] not in used else "") + (": " + ", ".join(more[:4]) if more else "") + (f" [{list(pages).index(path) + 1}]" if several else ""))
    parts = Counter(r[2] for r in rows if r[2])
    if re.search(r"\bhow many\b", question, re.I) and 1 < len(parts):  # a total often mixes things worth telling apart
        lines = [f"- {count} in {part}" for part, count in parts.most_common(15)] + (["", *lines] if len(rows) <= 10 else [])
    where_ = ", ".join(pages[p] for p in pages if p in chosen) or "all pages"
    text = f"{len(rows)} found:\n" + "\n".join(lines) + (f"\n…and {len(rows) - SHOWN} more" if len(rows) > SHOWN and len(lines) >= SHOWN else "") + f"\n\nLooked for: {said}. In the tables of: {where_}."
    sources = [{"n": i, "cited": True, "title": pages[p], "section": "", "text": f"Every row of its tables was checked. {said}", "path": p} for i, p in enumerate(pages, 1) if any(r[0] == p for r in rows)]
    return text, sources, len(rows)


def write_if_changed(path, text):
    try:
        with open(path) as f:
            if f.read() == text:
                return
    except OSError:
        pass
    with open(path, "w") as f:
        f.write(text)


def output(*command):
    try:
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def write_omarchy(folder):
    """What this computer knows about itself: its shortcuts, commands and guides. Redone when they may have changed."""
    done = os.path.join(folder, ".tinydragon-omarchy")
    config = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "hypr")
    sources = [config, OMARCHY, os.path.join(OMARCHY, "version")] + glob.glob(os.path.join(glob.escape(config), "*.lua"))
    changed = max((os.path.getmtime(p) for p in sources if os.path.exists(p)), default=0)
    if os.path.exists(os.path.join(folder, "shortcuts.md")) and os.path.getmtime(done) > changed:
        return
    keys = [line.split("→", 1) for line in output("omarchy-menu-keybindings", "--print").splitlines() if "→" in line]
    if keys:
        write_if_changed(os.path.join(folder, "shortcuts.md"), "# Keyboard shortcuts\n\n" + "".join(
            f"## {what.strip()}\n\nKeyboard shortcut for {what.strip()}: {re.sub(' +', ' ', key).strip()}\n{'Shows a list of all the keyboard shortcuts.' if what.strip() == 'Keybindings' else ''}\n" for key, what in keys))
    try:
        commands = [c for c in json.loads(output("omarchy", "commands", "--json"))["commands"] if not c.get("hidden")]
    except (ValueError, KeyError, TypeError):
        commands = []
    if commands:
        write_if_changed(os.path.join(folder, "commands.md"), "# Omarchy CLI\n\n" + "".join(
            f"## {c['route']}\n\n{c.get('summary') or ''}. Command: {c['route']} {c.get('args') or ''}\n"
            + "".join(f"Example: {e}\n" for e in (c.get("examples") or [])[:4]) + "\n" for c in commands))
    for path in glob.glob(os.path.join(glob.escape(OMARCHY), "default/agents/skills/omarchy/*.md")):
        if os.path.basename(path) != "SKILL.md":
            with open(path) as f:
                write_if_changed(os.path.join(folder, "guide-" + os.path.basename(path)), f.read())
    with open(done, "w"):
        pass


def download_omarchy(folder):
    os.makedirs(os.path.join(folder, "manual"), exist_ok=True)
    pages = sorted(set(re.findall(r'href="/manual/([a-z0-9-]+)/"', get(MANUAL, 30).decode())))[:200]
    if not pages:
        raise Problem("library", f"No pages found at {MANUAL}")

    def fetch(page):
        text = get(f"{MANUAL}{page}/", 30).decode("utf-8", "replace")
        title, main = re.search(r"<title>(.*?)</title>", text, re.S), re.search(r"<main\b.*?</main>", text, re.S)
        if not main:
            return 0
        main = re.sub(r"<(script|style|svg|nav|button)\b.*?</\1>|<(img|link|source)\b[^>]*>", "", main[0], flags=re.S)
        write_if_changed(os.path.join(folder, "manual", page + ".html"), f'<!DOCTYPE html><meta charset="utf-8"><title>{title[1] if title else page}</title>'
                         f'<style>body{{font:16px/1.6 sans-serif;max-width:44em;margin:2em auto;padding:0 1em}}pre{{overflow:auto}}</style>\n{main}\n')
        return 1
    with ThreadPoolExecutor(4) as pool:
        count = sum(pool.map(fetch, pages))
    if count == len(pages):  # all of it is new, so what is no longer in the manual can go
        for path in glob.glob(os.path.join(glob.escape(folder), "manual", "*.html")):
            if os.path.basename(path)[:-5] not in pages:
                os.remove(path)
        with open(os.path.join(folder, ".manual"), "w") as f:
            f.write(omarchy_version())
    return count


def omarchy_version():
    return output("omarchy", "version").strip()


def manual_is_old(folder):
    """Whether Omarchy was updated since its manual was downloaded. Needs no internet."""
    try:
        with open(os.path.join(folder, ".manual")) as f:
            had = f.read()
    except OSError:
        had = ""
    now = omarchy_version()
    return bool(now) and now != had


def cited(answer, found):
    numbers = sorted({int(n) for group in re.findall(r"\[([\d, ]+)\]", answer) for n in re.findall(r"\d+", group)})
    sources = [{"n": n, "cited": True, **found[n - 1]} for n in numbers if 0 < n <= len(found)]
    if sources:
        return sources
    first = {}  # nothing cited: offer the best passage of the first few articles it was given
    for n, p in enumerate(found, 1):
        first.setdefault(p["title"], {"n": n, "cited": False, **p})
    return list(first.values())[:3]


def label(source):
    return f"[{source['n']}] {source['title']}" + (f" > {source['section']}" if source["section"] else "")


# --- sums ----------------------------------------------------------------------

# Offered only when the question looks like a sum. Small models told about a calculator use it for
# everything: asked who designed a building, they work out how long it took to build.
SUM_WORDS = (r"\bhow (old|long ago)\b|\b(what|which) age\b|\bage (was|is|did|when|at)\b|\bhow many (years|months|weeks|days|hours)\b|\bhow long (did|was|were|has|have|ago)\b"
             r"|\bby (about |roughly |around )?how (many|much)\b|\bhow (much|many \w+) (more|less|fewer|older|younger|taller|higher|longer|shorter|bigger|larger|heavier|deeper|further|faster)\b")
SUM_NUMBERS = r"\d ?[-+*/x×÷−^] ?[£$€]?\d|\d ?%|\b(per ?cent|percentage|plus|minus|times|multiplied|divided|split|shared|total|sum|average|difference|between|each|at|vat|tip)\b"


def needs_sum(question):
    question = question.split("<text>")[0]
    return bool(re.search(SUM_WORDS, question, re.I) or len(re.findall(r"\d[\d.,]*", question)) > 1 and re.search(SUM_NUMBERS, question, re.I))


OPERATIONS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.USub: operator.neg, ast.UAdd: operator.pos}


SUM_LINES = 3
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()


def parse_date(text):
    """(year, month, day), with None for parts not given. 356 BC is year -355, so that subtracting works."""
    text = text.strip(" '\"").lower()
    if text == "today":
        return time.localtime()[:3]
    m = re.fullmatch(r"(\d{1,4})(?:-(\d{1,2})(?:-(\d{1,2}))?)?( ?bce?)?", text)
    if not m:
        raise ValueError(f"not a date: {text}")
    year, month, day = int(m[1]), int(m[2] or 0) or None, int(m[3] or 0) or None
    if month and month > 12 or day and day > 31:
        raise ValueError(f"not a date: {text}")
    return 1 - year if m[4] else year, month, day


def years_between(a, b):
    a, b = sorted((parse_date(a), parse_date(b)), key=lambda d: (d[0], d[1] or 0, d[2] or 0))
    years = b[0] - a[0]
    for x, y in zip(a[1:], b[1:]):
        if x is None or y is None:  # only the years are known
            return f"{years - 1} or {years}, depending on the dates" if years else "0"
        if x != y:
            return str(years - (x > y))
    return str(years)


def days_between(a, b):
    a, b = (datetime.date(*(part or 0 for part in parse_date(d))) for d in (a, b))
    return str(abs((b - a).days))


def calculate(expression):
    """Works out a sum the model wrote. Only numbers, + - * / ^, percentages, years() and days(); never runs code."""
    text = expression.strip().rstrip("=. ")
    if len(text) > 200:
        raise ValueError("too long")
    if not re.search(r"[-+*/^%×÷−(]", text):
        raise ValueError("nothing to work out")
    span = re.fullmatch(r"(years|days)\(([^(),]+),([^(),]+)\)", text, re.I)
    if span:
        return (years_between if span[1].lower() == "years" else days_between)(span[2], span[3])
    text = re.sub(r"(years|days)\(([^(),]+),([^(),]+)\)",
                  lambda m: (years_between if m[1].lower() == "years" else days_between)(m[2], m[3]), text, flags=re.I)
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text).replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    text = re.sub(r"[£$€]", "", text)
    text = re.sub(r"^(.+?) ?([+-]) ?(\d+(?:\.\d+)?) ?%$", r"(\1)*(1\2\3/100)", text)  # 1250 + 20% adds a fifth
    text = re.sub(r"(\d+(?:\.\d+)?) ?%(?: of\b)?", lambda m: f"({m[1]}/100)" + ("*" if m[0].endswith("of") else ""), text)

    def value(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in OPERATIONS:
            return OPERATIONS[type(node.op)](value(node.operand))
        if isinstance(node, ast.BinOp):
            left, right = value(node.left), value(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) <= 64 and abs(left) <= 1e6:
                return float(left) ** right
            if type(node.op) in OPERATIONS:
                return OPERATIONS[type(node.op)](left, right)
        raise ValueError("not a sum")
    result = value(ast.parse(text.strip(), mode="eval").body)
    if isinstance(result, complex) or not abs(result) <= 1e30:
        raise ValueError("out of range")
    return f"{result:,.10g}" if abs(result) < 1e10 else f"{result:,.0f}"


def only_known_dates(expression, source):
    """Models invent birthdays. A date that isn't in the text it was given counts only as its year."""
    def check(m):
        month, day = int(m[2]), int(m[3])
        if not 1 <= month <= 12:
            return m[1]
        name, day = MONTHS[month - 1] + r"[a-z]*\.?", rf"0?{day}(?:st|nd|rd|th)?"
        year = str(int(m[1]))
        return m[0] if re.search(rf"\b(?:{day} (?:of )?{name},? {year}|{name} {day},? {year}|{re.escape(m[0])})\b", source, re.I) else m[1]
    source = re.sub(r"\s+", " ", source)
    return re.sub(r"\b(\d{4})-(\d\d?)-(\d\d?)\b", check, expression)


def work_out(text, source=None):
    """The sums in a reply that starts with CALC, as "sum = result" lines."""
    done = []
    for expression in re.findall(r"CALC:?[ \t]*([^\n]+)", text)[:SUM_LINES]:
        expression = expression.strip(" `*")
        if source is not None:
            expression = only_known_dates(expression, source)
        try:
            done.append(f"{expression} = {calculate(expression)}")
        except (ValueError, SyntaxError, ArithmeticError, TypeError, RecursionError, MemoryError):
            pass
    return done


def readable(line):
    return re.sub(r"^(years|days)\(([^,]+), ?([^)]+)\) = (.*?\d)(,.*)?$", r"\2 → \3 = \4 \1\5", line)


def reply(model, messages, think, emit, source=None, sum_=True, length=1500):
    """Streams the answer. A reply that starts with CALC is worked out and handed back instead of shown."""
    for turn in range(3):
        text, shown = "", False
        for kind, piece in model.stream(messages, think, length):
            if kind != "text":
                emit(kind, piece)
                continue
            text += piece
            if shown:
                emit("text", piece)
            elif not sum_ or not "CALC".startswith(text.lstrip(" `*\n")[:4]):
                shown = True
                emit("text", text)
            elif text.count("\n") >= SUM_LINES or len(text) > 600:
                break  # enough sums: small models can go on and on
        if not text.strip() and think:  # it thought until there was no room left to answer
            think = False
            continue
        if shown or not text.strip():
            return text
        sums = work_out(text, source)
        if sums:
            emit("sums", [readable(s) for s in dict.fromkeys(sums)])
        messages = messages + [{"role": "assistant", "content": text.strip()}, {"role": "user", "content":
            ("Results: " + "; ".join(sums) if sums else "That could not be worked out.") + ". Now answer my question in a short sentence, with numbers as digits"
            + (", using these results exactly. If a result has two possible values, give both." if sums else ".") + (" Do not write CALC again." if turn else "")}]
    return ""


def find_library(config, name):
    if name == WIKIPEDIA:
        return find_wikipedia(config)
    path = libraries(config).get(name)
    if not path or not (os.path.isdir(path) or path.endswith(".zim") and os.path.isfile(path)):
        raise Problem("library", f"No library called {name}" if not path else f"Nothing at {path}")
    return path


GAVE_UP = (r"(could|can|did) ?not (be )?(find|found|determined?)|(couldn|can|didn)['’]t (find|determine)|\b(do|does|did)(es)? not (\w+ ){0,2}(contain|mention|provide|state|specify|include|give|say|list|explain)|"
           r"don['’]t (contain|mention|provide|state|say)|no (information|mention) |not (explicitly |directly )?(mentioned|stated|provided|given|specified|contained) in|none (of the \w+ )?mention")
MORE_LOOKS = 2  # how often to look somewhere else when the passages did not have the answer


# Checked here because a small model will happily offer these as the answer to something harmless.
ERASES = re.compile(r"\b(blkdiscard|wipefs|shred|mkfs(\.\w+)?|luksFormat|nvme (format|sanitize)|--security-erase\S*|sgdisk (-Z|--zap-all|-o)|dd\b[^\n]*\bof=|rm -\w*[rf]\w*)(?![\w-])")


ERASING = re.compile(r"\b(eras|wip|format|delet|remov|destroy|clear|shred|partition|discard|blkdiscard|dd|mkfs|image|usb|encrypt|luks|file ?system|install)", re.I)


def erases(text):
    """The first command in an answer that destroys data, or nothing."""
    m = ERASES.search(text)
    return re.split(r"[ .]", m[1])[0].strip("-") if m else ""


MODIFIERS = {"super", "ctrl", "alt", "shift"}
KEY = r"(?:super|ctrl|control|alt|shift|return|enter|space|comma|tab|esc(?:ape)?|print(?: ?screen)?|prtscr|delete|backspace|capslock|home|end|page ?up|page ?down|up|down|left|right|arrow|f\d\d?|[a-z0-9,./](?![\w]))"
KEYS = re.compile(rf"\b(?:super|ctrl|control|alt|shift)\b(?:(?:[ \t]*\+[ \t]*|[ \t]+){KEY})+", re.I)


def shortcuts_in(text):
    """The key combinations in a text, as sets, so that "SUPER CTRL + L" and "Super + Ctrl + L" are the same."""
    same = {"control": "ctrl", ",": "comma", "enter": "return", "prtscr": "print", "printscreen": "print", "print screen": "print", "escape": "esc"}
    return {frozenset(same.get(k, k) for k in re.findall(KEY, m[0].lower())): m[0].strip() for m in KEYS.finditer(text)}


def invented_keys(text, found):
    """A shortcut in the answer that none of the passages has. Following one could do anything."""
    known = shortcuts_in("\n".join(p.get("around") or p["text"] for p in found))
    letters = {next(iter(k - MODIFIERS), "") for k in known}
    for keys, written in shortcuts_in(text).items():
        rest = keys - MODIFIERS
        if keys not in known and len(rest) == 1 and not (next(iter(rest)).isdigit() and any(x.isdigit() for x in letters)):
            return written
    return ""


def gave_up(text):
    return bool(re.search(GAVE_UP, text, re.I))


def kind_of(library, path):
    """What sort of answers a library is for: facts, how to do something, or the reader's own documents."""
    if library == WIKIPEDIA:
        return prompts.FACTS
    manual = path.endswith(".zim") or os.path.realpath(path) == os.path.realpath(ARCH) or os.path.exists(os.path.join(path, ".tinydragon-omarchy"))
    return prompts.HOW_TO if manual else prompts.DOCUMENTS


# "Make that shorter" needs the last answer, not another search. Small models can't tell the two apart; in other
# languages it is looked up like any question.
SAME_AGAIN = re.compile(r"^\W*(ok(ay)?\W+|now\W+|and\W+|please\W+|(can|could|would) you\W+(please\W+)?)*("
                        r"(make|say|put|explain|translate|rewrite|rephrase|reword|shorten|simplify|summari[sz]e|repeat|turn|format|give me|write) (that|it|this|those|them|the answer|your answer)\b"
                        r"|(shorter|simpler|longer|more (simply|detail|briefly)|in (simpler|other|plain|fewer|one|a|bullet)\b.*(words?|english|sentences?|points|list)|as (a |bullet )?(list|points|table)|translate (in)?to)\b)", re.I)


def follow_up(model, question, history):
    """The question on its own, or nothing if it is only about the answer already given."""
    talk = "\n".join(f"{m['role']}: {m['content'][:600]}" for m in history[-4:])
    if SAME_AGAIN.search(question) and len(words(question)) < 9:
        return ""
    return model.say(prompts.STAND_ALONE.format(talk=talk, question=question), 120) or question


def answer(messages, library, think, emit, sums=False, dig=False):
    """Emits (kind, text): status, search, index, think, sums, text, again, missing, erases, cut, sources, done.
    After "again" the text so far no longer counts: it is looking somewhere else. `dig` does that from the start."""
    config = load_config()
    emit("status", "")
    found = []
    if library:  # say what is missing before waking a model
        path = find_library(config, library)
        if not os.path.isdir(path) and not shutil.which("kiwix-serve"):
            raise Problem("nokiwix", "kiwix-serve is missing. Install the kiwix-tools package")
    model = Model(config)
    question = messages[-1]["content"]
    if library and len(messages) > 1:
        question = follow_up(model, question, messages[:-1])
        library = library if question else ""
    sum_ = sums and needs_sum(question)
    system = {"role": "system", "content": prompts.system(sum_)}
    if library:
        emit("search", "")
        with Folder(path, emit) if os.path.isdir(path) else Wiki(path) as source:
            if os.path.isdir(path) and not dig and not think:
                listed = whole_table(model, source, question, library)
                if listed:
                    emit("text", listed[0])
                    emit("sources", listed[1])
                    emit("done", "")
                    return listed[1]
            search = (FolderSearch if os.path.isdir(path) else WikiSearch)(model, source, config, question, library)
            found = search.first()
            if dig:
                emit("again", "")
                found = found[:4] + search.again()
            looks, nudged, invented = 0, False, ""
            while True:
                text, last = "", looks == MORE_LOOKS
                if last or not weak(found):
                    content = prompts.answer(kind_of(library, path), library, question, found, sum_, "" if sure(found) else search.absent(), weak(found),
                                             found[0]["path"] == "shortcuts.md" and found[0].get("score", 0) > 0.9 if found else False, nudged, invented)
                    text = reply(model, [system, {"role": "user", "content": content}], think, emit, content, sum_, 600)
                    if not gave_up(text):
                        made_up = invented_keys(text, found) if library != WIKIPEDIA else ""
                        if not made_up or invented:
                            break
                        invented = made_up  # once more, without it
                        emit("again", "")
                        continue
                    if sure(found) and not nudged:  # it is there: read again before looking elsewhere
                        nudged = True
                        emit("again", "")
                        continue
                    if last:
                        break
                looks, nudged = looks + 1, False
                emit("again", "")
                # What it did cite may be half of the answer.
                kept = [found[p["n"] - 1] for p in cited(text, found) if p["cited"]][:3] if text else [p for p in found if p.get("score", 0) > 0.05][:3]
                found = kept + search.again()
        if search.absent() and gave_up(text):
            emit("missing", search.absent())
        if found:
            emit("sources", cited(text, found))
    else:
        text = reply(model, [system] + messages, think, emit, None, sum_)
    if model.cut:
        emit("cut", "")
    if erases(text):
        emit("erases", erases(text))
    emit("done", "")
    return found


# --- commands ------------------------------------------------------------------

def popup():
    def emit(kind, text):
        print(json.dumps({"k": kind, "d": text}), flush=True)
    try:
        request = json.loads(sys.stdin.readline())
        answer(request["messages"], str(request.get("library") or ""), bool(request.get("think")), emit, bool(request.get("sums")), bool(request.get("dig")))
    except BrokenPipeError:
        pass
    except Problem as e:
        print(e, file=sys.stderr)
        emit(e.code, "")
    except Exception as e:
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        emit("error", "")


def ask(args):
    def emit(kind, text):
        if kind == "text":
            print(text, end="", flush=True)
        elif kind == "again":
            print("\n  (looking somewhere else)\n")
        elif kind == "missing":
            print(f"\n\nThis library has no article called {text}.", end="")
        elif kind == "cut":
            print("\n\n(It stopped there: the answer was too long.)", end="")
        elif kind == "erases":
            print(f"\n\nCareful: {text} erases data.", end="")
        elif kind == "sums":
            print("  " + "\n  ".join(text) + "\n")
        elif kind == "sources":
            print("\n\n" + "\n".join(map(label, text)), end="")
        elif kind == "done":
            print()
    answer([{"role": "user", "content": " ".join(args.question)}], "" if args.no_wiki else args.library, args.think, emit, args.sums)


def check(_):
    good, config = True, load_config()
    print(f"config     {CONFIG}" + ("" if os.path.exists(CONFIG) else " (none, using defaults)"))
    for label, test in (("wikipedia", lambda: find_wikipedia(config)),
                        ("libraries", lambda: ", ".join(libraries(config)) or "none added (optional)"),
                        ("reader", lambda: shutil.which("kiwix-serve") or "missing: sudo pacman -S kiwix-tools"),
                        ("model", lambda: (lambda m: f"{m.name} at {m.url}")(Model(config))),
                        ("reranker", lambda: (config.get("reranker") or {}).get("url") or "none (optional)")):
        try:
            result = test()
        except (Problem, OSError) as e:
            result = f"missing: {e}"
        good = good and not result.startswith("missing")
        print(f"{label:<10} {result}")
    return 0 if good else 1


def model(args):
    config = load_config()
    # A list in the config saves starting the server just to ask it.
    names, current = config.get("models"), config.get("model")
    if not names:
        server = Model(config)
        names, current = server.names, server.name
    if args.name:
        if args.name == "next":
            current = names[(names.index(current) + 1) % len(names)] if current in names else names[0]
        elif args.name in names:
            current = args.name
        else:
            raise Problem("config", f"No model called {args.name}. There is: {', '.join(names)}")
        save_config(model=current)
    if getattr(args, "json", False):
        print(json.dumps({"model": current or "", "models": names}))
    else:
        print("\n".join(("* " if n == current else "  ") + n for n in names))
    return 0


def selection(_):
    """The text selected in any app, for the popup to offer. Never waits long or reads much."""
    text = b""
    if load_config().get("selection", True) and shutil.which("wl-paste"):
        with subprocess.Popen(["timeout", "1", "wl-paste", "--primary", "--no-newline", "--type", "text/plain"],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as p:
            text = p.stdout.read(SELECTION_LIMIT * 4 + 4)
            p.terminate()
    text = text.decode("utf-8", "ignore").strip()
    print(json.dumps({"text": text[:SELECTION_LIMIT], "cut": len(text) > SELECTION_LIMIT}))
    return 0


def show(address):
    subprocess.run(["xdg-open", address], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def open_document(root, name, section):
    root = os.path.realpath(root)
    path = os.path.realpath(os.path.join(root, name))
    if os.path.commonpath([root, path]) != root or not os.path.isfile(path):
        raise Problem("library", f"No document at {name}")
    if section and path.endswith((".html", ".htm")):
        # xdg-open drops the #section from a file's address, so go through a page that jumps there.
        with open(path, encoding="utf-8", errors="replace") as f:
            page = f.read()
        section = section.split(" > ")[0]  # what follows is a heading inside a table
        ids = [section.replace(" ", "_"), re.sub(r"[^\w]+", "-", section.lower()).strip("-")]
        section = next((i for i in ids if f'id="{html.escape(i)}"' in page), "")
        address = html.escape("file://" + urllib.parse.quote(path) + "#" + urllib.parse.quote(section), quote=True)
        path = READER + ".html"
        with open(path, "w") as f:
            f.write(f'<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" content="0;url={address}"><a href="{address}">Open</a>')
    show(path)


def open_article(args):
    path = find_library(load_config(), args.library)
    if os.path.isdir(path):
        return open_document(path, args.path, args.section)
    note = READER + "-" + hashlib.sha256(path.encode()).hexdigest()[:8]

    def visit(server):
        show(f"{server}/{urllib.parse.quote(args.path)}" + ("#" + urllib.parse.quote(args.section.replace(" ", "_")) if args.section else ""))
    try:  # a reader may still be up from the last article
        with open(note) as f:
            server = f.read().strip()
        if re.fullmatch(r"http://127\.0\.0\.1:\d+/content/[^/]+", server):
            get(f"{server}/{urllib.parse.quote(args.path)}", 2)
            return visit(server)
    except OSError:
        pass
    with Wiki(path) as wiki:
        server = f"{wiki.url}/content/{wiki.book}"
        if not wiki.article(args.path):
            raise Problem("nowiki", f"No article at {args.path}")
        with open(note, "w") as f:
            f.write(server)
        visit(server)
        time.sleep(args.minutes * 60)


def library(args):
    config = load_config()
    have = libraries(config)
    own = own_libraries(config)

    def save(items):  # those in the data folder are found every time, so they are not written down
        save_config(libraries=[{"name": n, "path": p} for n, p in items.items() if own.get(n) != p])
    if getattr(args, "json", False):
        wiki = True
        try:
            find_wikipedia(config)
        except Problem:
            wiki = False
        print(json.dumps({"wikipedia": wiki, "folder": data_folder(config), "libraries": [{"name": n, "own": own.get(n) == p, "there": os.path.exists(p)} for n, p in have.items()]}, ensure_ascii=False))
        return
    if args.action == "folder":
        os.makedirs(data_folder(config), exist_ok=True)
        if args.what != "make":
            show(data_folder(config))
        print(data_folder(config))
        return
    if args.action == "add":
        if not args.what:
            raise Problem("library", "Add what? A folder, a .zim file, arch or omarchy")
        if args.what == "arch":
            name, path = args.name or "Arch Wiki", ARCH
            if not os.path.isdir(path):
                raise Problem("library", "First install the Arch Wiki (20 MB download, 230 MB on disk):  sudo pacman -S arch-wiki-docs")
        elif args.what == "omarchy":
            name, path = args.name or "Omarchy", os.path.join(DATA, "omarchy")
            print(f"Downloading the manual from {MANUAL}")
            print(f"{download_omarchy(path)} pages, and this computer's own shortcuts and commands")
            write_omarchy(path)
        else:
            path = os.path.realpath(os.path.expanduser(args.what))
            name = args.name or os.path.splitext(os.path.basename(path))[0]
            if not (os.path.isdir(path) or path.endswith(".zim") and os.path.isfile(path)):
                raise Problem("library", f"No folder or .zim file at {path}")
            if path in ("/", os.path.expanduser("~")):
                raise Problem("library", "That is too much to search. Choose a folder of documents")
        name = name.strip()[:30]
        if not name or name == WIKIPEDIA:
            raise Problem("library", "Choose another name, with --name")
        if os.path.isdir(path):
            began = time.time()
            with Folder(path) as folder:
                files, pieces = folder.db.execute("select count(*) from files").fetchone()[0], folder.db.execute("select count(*) from pieces").fetchone()[0]
            if not pieces:
                raise Problem("library", f"Nothing readable in {path}. It can use {', '.join(sorted(DOCUMENTS))}")
            print(f"Read {files} documents in {time.time() - began:.0f} s")
        save({**have, name: path})
        print(f"Added {name}. In the popup, Shift+Tab chooses the library.")
    elif args.action == "update":
        for name, path in have.items():
            if os.path.isdir(path):
                if os.path.exists(os.path.join(path, ".tinydragon-omarchy")):
                    download_omarchy(path)
                with Folder(path) as folder:
                    print(f"{name}: {folder.db.execute('select count(*) from files').fetchone()[0]} documents")
    elif args.action == "remove":
        if args.what not in have:
            raise Problem("library", f"No library called {args.what}")
        if args.what in own:
            raise Problem("library", f"{args.what} is in your data folder. To remove it, move it out of {data_folder(config)}")
        path = have.pop(args.what)
        save(have)
        if os.path.exists(index_file(os.path.realpath(path))):
            os.remove(index_file(os.path.realpath(path)))
        print(f"Removed {args.what} from the list, and its search index. The documents are still in {path}")
    else:
        for name, path in {WIKIPEDIA: config.get("wikipedia") or DATA, **have}.items():
            print(f"{name:<16} {path}")


def human(size):
    return f"{size / 1e9:.1f} GB"


def setup(args):
    if not re.fullmatch(r"[a-z-]{2,12}", args.lang):
        raise Problem("config", "--lang takes a Wikipedia language code, such as en, de or pt")
    if not shutil.which("kiwix-serve"):
        print("First install the reader:  sudo pacman -S kiwix-tools\n")
    latest = {}
    for name in re.findall(r'href="(wikipedia_[\w-]+\.zim)"', get(DOWNLOADS, 30).decode()):
        m = re.fullmatch(rf"wikipedia_{re.escape(args.lang)}_(top|top1m|all)_nopic_(\d{{4}}-\d\d)\.zim", name)
        if m:
            latest[m[1]] = max(latest.get(m[1], ""), name)
    choices = []
    for edition, about in (("top", "the most popular articles"), ("top1m", "the top million articles"), ("all", "every article")):
        if edition in latest:
            with urllib.request.urlopen(urllib.request.Request(DOWNLOADS + latest[edition], method="HEAD"), timeout=30) as r:
                choices.append((latest[edition], int(r.headers["Content-Length"]), about))
    if not choices:
        raise Problem("nowiki", f"Kiwix has no text-only Wikipedia for '{args.lang}'. See {DOWNLOADS}")
    os.makedirs(DATA, exist_ok=True)
    free = shutil.disk_usage(DATA).free
    print(f"Wikipedia without pictures, from {DOWNLOADS}\nSaved in {DATA} ({human(free)} free)\n")
    for i, (name, size, about) in enumerate(choices, 1):
        print(f"  {i}. {human(size):>8}  {about}  ({name})")
    pick = input("\nWhich one? Enter a number, or nothing to cancel: ").strip()
    if not pick.isdigit() or not 0 < int(pick) <= len(choices):
        print("Nothing downloaded.")
        return 1
    name, size, _ = choices[int(pick) - 1]
    download(name, size, free)
    if load_config().get("wikipedia"):  # otherwise the one chosen before would still be used
        save_config(wikipedia=os.path.join(DATA, name))
    return 0


def download(name, size, free):
    target, part = os.path.join(DATA, name), os.path.join(DATA, name + ".part")
    if os.path.exists(target):
        print("You already have it.")
        return
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if have > size:
        have = 0
    if size - have > free - 2e9:
        raise Problem("nowiki", "Not enough free disk space")
    want = get(DOWNLOADS + name + ".sha256", 30).decode().split()[0]
    digest = hashlib.sha256()
    if have:
        with open(part, "rb") as f:
            while block := f.read(1 << 20):
                digest.update(block)
    if have < size:
        with urllib.request.urlopen(urllib.request.Request(DOWNLOADS + name, headers={"Range": f"bytes={have}-"} if have else {}), timeout=60) as r:
            if have and r.status != 206:  # the mirror can't resume: start over
                have, digest = 0, hashlib.sha256()
            with open(part, "ab" if have else "wb") as f:
                while block := r.read(1 << 20):
                    f.write(block)
                    digest.update(block)
                    have += len(block)
                    print(f"\r  {have * 100 // size:3}%  {human(have)} of {human(size)}", end="", flush=True)
        print()
    if have < size:
        raise Problem("nowiki", "The download was cut short. Run setup again to resume it")
    if digest.hexdigest() != want:
        os.remove(part)
        raise Problem("nowiki", "The download did not match its checksum and was deleted. Run setup again")
    os.replace(part, target)
    print(f"Verified. Saved {target}")


def main():
    if len(sys.argv) < 2:
        popup()
        return 0
    parser = argparse.ArgumentParser(prog="ask.py")
    commands = parser.add_subparsers(required=True)
    p = commands.add_parser("ask", help="ask a question")
    p.add_argument("question", nargs="+")
    p.add_argument("--in", dest="library", metavar="NAME", default=WIKIPEDIA, help="the library to look in")
    p.add_argument("--no-wiki", action="store_true", help="look nothing up")
    p.add_argument("--think", action="store_true")
    p.add_argument("--sums", action="store_true", help="work out sums and ages exactly, when the question looks like one")
    p.set_defaults(run=ask)
    p = commands.add_parser("model", help="show or choose the model")
    p.add_argument("name", nargs="?", help="a model, or next")
    p.add_argument("--json", action="store_true")
    p.set_defaults(run=model)
    commands.add_parser("selection", help="print the selected text as JSON").set_defaults(run=selection)
    p = commands.add_parser("open", help="open an article in the browser")
    p.add_argument("--in", dest="library", metavar="NAME", default=WIKIPEDIA)
    p.add_argument("path")
    p.add_argument("section", nargs="?", default="")
    p.add_argument("--minutes", type=float, default=30, help="how long to keep it readable")
    p.set_defaults(run=open_article)
    p = commands.add_parser("library", help="show, add, update or remove libraries")
    p.add_argument("action", nargs="?", choices=["add", "update", "remove", "folder"])
    p.add_argument("what", nargs="?", help="add: a folder, a .zim file, arch or omarchy. remove: a name")
    p.add_argument("--name", help="what to call it")
    p.add_argument("--json", action="store_true")
    p.set_defaults(run=library)
    commands.add_parser("check", help="show what is set up").set_defaults(run=check)
    p = commands.add_parser("setup", help="download a Wikipedia")
    p.add_argument("--lang", default="en")
    p.set_defaults(run=setup)
    args = parser.parse_args()
    try:
        return args.run(args) or 0
    except (Problem, OSError) as e:
        print(f"\n{e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
