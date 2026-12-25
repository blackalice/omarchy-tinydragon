# TinyDragon

**Actually useful offline AI, using your Snapdragon's NPU.**

A small popup for the [Omarchy](https://omarchy.org) shell. Press a key, type a question, and a
language model **on your own laptop** answers it from **offline copies of Wikipedia, the Arch Wiki and Omarchy's manual, or
from your own documents**, showing where it looked. No account, no cloud, no internet once it is set up.

> **Beta.** So far this has run on one laptop: a Yoga Slim 7 with a Snapdragon X2 Plus and 16 GB of memory. The engine also
> has code for the NPU in the X Elite and X Plus, but nobody has tried this plugin on one. If you do, please
> [say how it went](https://github.com/blackalice/omarchy-tinydragon/issues), with your laptop's name and the output of
> `manage.py status`.

![The popup answering a question from Wikipedia, and the menu in the bar](preview.png)

- Follow-up questions work: ask who designed a bridge, then "how long is it?"
- Ask your own documents too: put a folder in the data folder and it becomes a data set.
- Turn the library off for rewriting text and general questions.
- Nothing starts with the computer. The model starts with your first question, and gives its memory back after 10
  minutes without one.
- Nothing you ask is saved.

Small models make mistakes, even with the right article in front of them. Check anything that
matters against the sources listed under the answer.

## Requirements

- Omarchy 4 or later, with its shell. Python 3 and `wl-clipboard` are already part of it.
- **A Snapdragon laptop, for the automatic setup.** It gets a build of llama.cpp that runs models on the Hexagon NPU.
  With 16 GB of memory it suggests the best model, with 8 GB the smallest. 8 GB has not been tried.
- **Any other computer** needs a model server you set up yourself, with an OpenAI-compatible API: llama.cpp, Ollama,
  LM Studio, or `omarchy models`. The popup and data sets are the same.

## Install

```bash
omarchy plugin add https://github.com/blackalice/omarchy-tinydragon --enable
omarchy bar put blackalice.tinydragon --section right
```

Click the dragon in the bar, then **Set up**. It gets a model that suits your memory, better search, Wikipedia and Omarchy's
manual: about 8.4 GB on a computer with 16 GB of memory. To pick for yourself, choose *Choose for myself*:

| Model | Good for | Download | Memory in use |
|---|---|---|---|
| Gemma 4 E4B | Best answers | 4.3 GB | about 4.9 GB |
| Gemma 4 E2B | Fastest | 3.4 GB | about 3.9 GB |
| DR-Tulu2 4B | Close to E4B, smaller download | 2.6 GB | about 4.1 GB |
| Qwen3.5 4B | A good all-rounder | 2.6 GB | about 4.1 GB |
| Better search | Comes along with any model, nothing to set up | 0.6 GB | about 1.5 GB more |

Then the data sets you want: Wikipedia (the most popular articles, 3.5 GB), Omarchy's manual with your own shortcuts, and
the Arch Wiki. If the NPU's driver (`fastrpc`) or another package is missing, a terminal opens to install it.
If the menu says your account can't use the NPU, run `omarchy update` and restart: Omarchy itself gives you access to it.

Downloads carry on where they stopped, and each model is checked against a checksum kept in `manage.py`. From a terminal:
`python3 ~/.config/omarchy/plugins/blackalice.tinydragon/manage.py status`. For another language,
use `ask.py setup --lang de`, for example; only English has been tested.

**A larger Wikipedia:** under *Models and data*, *Data sets*, click *Wikipedia* to choose a size. All are text only. You can keep more
than one and switch between them. **Set up** gets the popular articles, which suits most people. *Every article* finds much more if you have the space, see [below](#which-size-of-wikipedia).

| Size | Download |
|---|---|
| Popular articles | 3.5 GB |
| Top million articles | 23 GB |
| Every article | 53 GB |

Then add a key: choose *Copy the line for a hotkey* in the menu and paste it at the end of `~/.config/hypr/bindings.lua`. This one is free in Omarchy at the time of writing:

```lua
o.bind("SUPER + CTRL + ALT + SHIFT + I", "TinyDragon", { panel = "blackalice.tinydragon" })
```

## Keys

| Key | Does |
|---|---|
| Enter | Ask, or ask a follow-up |
| Shift+Tab | Choose where to look. Type to narrow the list, Enter to use it |
| Tab | Thinking on or off, for models that support it |
| Ctrl+= | Sums on or off. Off by default, see below |
| Ctrl+M | Next model. Your choice is remembered |
| Ctrl+C / Ctrl+N | Copy the answer / start again |
| Ctrl+L | Look further: ask again, reading other articles and sections than the first time |
| Ctrl+Enter | Ask the same question again with thinking on, just this once. Slower |
| Ctrl+O | Open the first article the answer used, offline in your browser. Or click any source |
| Ctrl+P | Show or hide the passages behind the answer. If the model cited nothing, they are the ones it was given |
| Up / Down | Scroll |
| Esc | Stop the answer, or close |

The popup shows only the keys that matter at that moment. Hover over a setting at the bottom to see its key.

## Selected text

Select text in any app, then open the popup. Pick an action with Left, Right and Enter, click it, or use its key:

| Key | Does |
|---|---|
| Ctrl+E | Explain |
| Ctrl+S | Summarise |
| Ctrl+R | Rewrite. Type a wish first if you like, such as `friendlier` |
| Ctrl+T | Translate into your language, or type another one first |
| Ctrl+Enter | Ask the question you typed about it |

Each selection is offered once, and forgotten when you use it or close the popup.
Up to 6,000 characters are used, and Wikipedia is left out. A typed question and plain Enter ignores the selection.

## Libraries

**Your own documents:** choose *Add your own folders* under *Models and data* in the bar menu, or under Shift+Tab. It is `TinyDragon` in your
Documents. Every folder or `.zim` file you put there becomes a data set. To remove one, move it out.

Tables in saved web pages keep their headings, and questions about a whole table are worked out by the plugin: "which songs are
level 19?", "the top 5 by speed", "how many were removed?". The model only writes the filter, which is shown under the answer
so you can check it. This works in English, and not for Wikipedia.

Folders elsewhere can be added from a terminal:

```bash
cd ~/.config/omarchy/plugins/blackalice.tinydragon
python3 ask.py library add omarchy            # the Omarchy manual, your own shortcuts, and every omarchy command
python3 ask.py library add arch               # the Arch Wiki, from the arch-wiki-docs package
python3 ask.py library add ~/Documents/Notes  # your own folder. --name "My notes" calls it something else
python3 ask.py library add ~/Downloads/some.zim
python3 ask.py library                        # list them. Also: update, remove NAME
```

A folder can hold Markdown, text, Org, HTML and PDF files (PDFs need `poppler`, and scanned ones have no text to
read). Hidden files are left out. New and changed files are picked up when you next ask. The search index is a private copy of
the text in `~/.local/share/tinydragon/index`; `library remove` deletes it and leaves your documents alone.

**Keeping them up to date:** Omarchy's manual is fetched again when Omarchy has been updated, and its shortcuts and commands are read
from your computer. The Arch Wiki updates with your system. For Wikipedia, choose *Check for updates* under *Data sets*: it tells you
if there is a newer one, and downloads it only when you click *Update*. The old one is deleted after the new one has been checked, so
there has to be room for both.

Check a command before you run it.

## Sums

Small models are bad at arithmetic. With Sums on, a question that looks like a sum, an age or a length of
time (in English) is worked out by the plugin instead, and the working is shown under the answer. It only
handles numbers and dates and never runs code. A date the model did not find in the passages counts only as its
year. The model still picks the numbers, so check the working. Other questions are not affected.

## Settings

The bar menu fills these in. Without settings it uses the first server it finds on port 8080 (llama.cpp), 11434 (Ollama) or 1234
(LM Studio). To choose, copy `config.example.json` to `~/.config/tinydragon/config.json`:

| Setting | Meaning |
|---|---|
| `server` | The API address, ending in `/v1`. For `omarchy models`, see `omarchy models status` |
| `model` | Model name. Empty picks one that is loaded, or the first that can chat |
| `models` | Optional list for Ctrl+M to step through. Without it, all the server's chat models |
| `key_file` | File holding the API key, if the server needs one. For `omarchy models`: `~/.config/omarchy/agent-local/key` |
| `start` | Command that starts the server, as a list: `["systemctl", "--user", "start", "my-model"]` |
| `wikipedia` | A `.zim` file to use. Empty uses the newest in `~/.local/share/tinydragon/` |
| `libraries` | Written by `ask.py library`: a list of `name` and `path` |
| `folder` | The data folder, if not `TinyDragon` in your Documents |
| `engine` | Only for a server set up by hand: `presets` and `search_presets` (llama.cpp model lists), `models` (folder), `stop` (command) |
| `chat` | What "Open chat" runs instead of the simple chat page: a command, as a list |
| `refresh` | `false` stops Omarchy's manual from being fetched again by itself after an Omarchy update |
| `selection` | `false` stops the popup from reading selected text. On by default |
| `reranker` | Better search. Filled in for you on Snapdragon; for your own server, see below |
| `context` | How much the model can read at once, in tokens. 8192 unless you say otherwise |

### Running llama.cpp on 16 GB of memory or less

`llama-server` keeps up to 8 GB of old prompts by default. Start it with `--cache-ram 256
--ctx-checkpoints 4`, or it can slowly fill your memory as you ask questions.

### Better search

**On Snapdragon this is set up for you**, with any model, on computers with at least 10 GB of memory. The rest of this section
explains what it does, and how to have it with a server of your own.

A small second model, a reranker, reads the passages found and picks the ones that answer the question. It made the biggest
difference of anything tried: on 26 questions where matching words did not put the right passage in the first two, it came
first 20 times. It also tells when nothing found is about the question, so the popup looks elsewhere instead of guessing.
Qwen3-Reranker 0.6B uses about 1.5 GB and adds about a second.

With your own server, run it with `llama-server --reranking` and add:

```json
"reranker": { "url": "http://127.0.0.1:8081/v1/rerank", "model": "qwen3-reranker" }
```

Add `"start"` to it, a list like the one above, to have it started when needed.

## How it works

1. The model suggests article titles and searches.
2. `kiwix-serve`, on this machine only, finds the articles with the Wikipedia file's own index.
3. The best passages are picked, always including the main articles' introductions.
4. The model answers from those passages and cites them.
5. If it cannot find the answer, it is shown what it has read and suggests where else to look, up to twice.
6. The answer is checked. A shortcut that is not in the passages is sent back once to be corrected, and a command that
   erases data gets a warning. Neither check can catch everything: read a command before you run it.

Everything the model is told is in `prompts.py`.

`tests/test_ask.py` and `tests/test_manage.py` need nothing set up. `tests/evaluate.py` scores your own model, and
`tests/compare.py MODEL MODEL` compares several and shows where they differ.

## How good is it?

178 questions on a Snapdragon X2 Plus NPU with 16 GB of memory, all 4-bit models with better search: 110 for the
December 2026 "most popular" Wikipedia, 68 about Arch and Omarchy. 12 ask about made-up things, where the right answer is
that it could not be found. Marked by pattern, then the misses were read by the author's AI assistant, which corrected one mark.

| Model | Wikipedia | How-to | Made-up ones refused | Average time | Memory, with better search |
|---|---|---|---|---|---|
| Gemma 4 E4B | 106 | 65 | 11 | 4.1 s | about 6 GB |
| DR-Tulu2 4B * | 104 | 66 | 11 | 4.5 s | about 5.5 GB |
| Gemma 4 E2B * | 103 | 64 | 11 | 2.6 s | about 5.5 GB |

\* Measured on a slightly earlier version, before it read further into long pages and answered questions about whole tables.

The search and instructions were improved using most of these questions, so expect somewhat less on your own. On 32 questions
written afterwards, Gemma 4 E4B got 24 of 25 and refused all 7 made-up ones. Typical
mistakes are comparing things, and articles the small edition doesn't include. When it is wrong it usually sounds sure.

### Which size of Wikipedia?

Gemma 4 E4B on the same laptop, December 2026:

| | Popular articles, 3.5 GB | Every article, 53 GB |
|---|---|---|
| The 110 Wikipedia questions above | 106 | 108 |
| 14 questions about less common topics | 4 | 14 |
| Time to search and read, already cached | 0.5 s | 0.6 s |
| Time to search and read, straight from disk | 0.9 s | 1.5 s |

The 14 were picked as topics a small edition might lack, such as who invented the Stylophone. With the small one the answer was
nearly always "I could not find it", after a longer search, and not a wrong answer. *Top million articles* has not been tested.

## Privacy and safety

Selected text is read when the popup opens and shown to you. It goes to the model only if you choose an
action. An article you open stays readable on `127.0.0.1` for half an hour, then its reader stops.

Questions go only to the model server you configure and to a reader on `127.0.0.1`. The internet is used only when you
download something or check for updates, and to fetch Omarchy's manual again after an Omarchy update, which you can turn off. It downloads from `github.com` (llama.cpp), `huggingface.co` (models), `download.kiwix.org` (Wikipedia) and
`omarchy.org` (its manual). Model output is shown as plain text and never run.
Like every Omarchy plugin it runs unsandboxed in the shell, so read the code first: `Ask.qml`, `BarWidget.qml`, `ask.py`, `manage.py` and `prompts.py`.

## Remove

Choose Stop in the bar menu first. Your data folder is left alone.

```bash
omarchy plugin remove blackalice.tinydragon
rm -r ~/.local/share/tinydragon ~/.config/tinydragon    # the models, Wikipedia and your settings
```

Delete the line you added to `bindings.lua`, and `kiwix-tools` if nothing else needs it.

## Licence

MIT. Wikipedia's text is available under CC BY-SA 4.0. Not affiliated with Qualcomm, Wikipedia, the
Wikimedia Foundation, Kiwix or Omarchy. Snapdragon and Hexagon are trademarks of Qualcomm Incorporated.
