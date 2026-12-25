"""Every instruction the model is given, in one place.

They were chosen by reading answers from tests/evaluate.py and tests/compare.py, mostly with models of 2 to 4 billion
parameters. Such models follow an example better than a list of rules, and offered a way out of saying
"I could not find it" they take it. Change one thing at a time, and run the made-up questions too.
"""
import time

# --- finding -------------------------------------------------------------------

PLAN = """Plan how to look up the answer in {name}. Give:
- titles: up to 3 article titles most likely to contain the answer. If the question compares things, one title for each.
- searches: up to 3 keyword searches of 2 to 4 important words each.
Do not answer the question. Write one per line, exactly like this:
title: Mount Everest
search: Everest first ascent

Question: {question}"""

AGAIN = """You are looking up the answer to a question in {name}. The passages read so far did not contain it.
Articles opened, with the sections not read yet:
{read}
{missing}
Suggest where to look next. Give:
- section: up to 3 sections from the list above that could contain the answer.
- title: up to 3 other article titles that would mention it: a broader subject, a list, or a person, place or thing it is part of.
- search: up to 3 searches of 2 to 4 words likely to appear beside the answer.
Do not answer the question. Write one per line, exactly like this:
section: Geography
title: List of highest mountains
search: Everest elevation metres

Question: {question}"""

FOLDER_PLAN = """Plan how to look up the answer in {name}. Give:
- titles: up to 3 pages most likely to be about it, by the name of the program, tool or subject.
- searches: up to 3 keyword searches of 1 to 4 important words each, with different words for the same thing. If a command does this, make its name one of the searches.
Do not answer the question. Write one per line, exactly like this:
title: Backlight
search: screen brightness

Question: {question}"""

FOLDER_AGAIN = """You are looking up the answer to a question in {name}. These were read and did not contain it:
{read}

Suggest where to look next. Give:
- title: up to 3 other pages, by the name of the program, tool or subject.
- search: up to 3 searches of 1 to 3 words not tried yet: the name of a command that does this, or other words for it.
Do not answer the question. Write one per line, exactly like this:
title: Backlight
search: brightnessctl

Question: {question}"""

TABLES = """These tables are in {name}:
{tables}

Can the question be answered by going through the rows of one table? If so, write a filter for it. Otherwise write only: none
- table: the number of the table.
- page: the numbers of the pages it is about. Leave it out for all pages.
- section: only if the question is about one of the sections.
- where: a column, then one of = > < >= <= contains, then a value. One line for each condition the question gives, and no others. The first part of a name, such as Size of "Size / Small" and "Size / Large", means any of its columns.
- sort: highest or lowest, then a column. Only for the most or least of something.
A table with cities, for the question "Which French city has the most people?":
table: 3
page: 2
where: Country = France
sort: highest Population

Question: {question}"""

STAND_ALONE = """Rewrite the last question so it makes sense without the conversation: replace words like it, he, she, they and there with what they refer to. If it already makes sense alone, repeat it unchanged. Reply with the question only.

{talk}

Last question: {question}"""

# --- answering -----------------------------------------------------------------

FACTS = """Answer the question using the passages below from {name}, in one to three sentences. Cite the passages you used like [1]. {sums}"""

HOW_TO = """Answer the question using the passages below from {name}. The reader is at the computer and wants to do it now, and cannot see the passages.
If it asks how to do something, answer in this order, leaving out what the passages do not give:
1. The simplest usual way: {way}.
2. One short sentence on what happens, and what to replace with their own, such as a name or a size.
3. Another way, on a new line starting with "Or".
Use only keys and commands that are written in the passages. Never write "above" or "as described". If a command erases data, say so.
Otherwise answer in one to three sentences. Cite the passages you used like [1]. {sums}"""
# No worked example here: Qwen 3.5 4B copied one about dimming a lamp into answers about the hostname and SSDs.
WAY_KEYS = "the exact keys to press, or else the full command"
WAY_COMMAND = "the full command to run, or the file to edit and what to put in it"
INVENTED = "Do not mention {keys}: that is not in the passages."

DOCUMENTS = """Answer the question using the passages below from the reader's own documents, called {name}. Be short and exact: copy names, dates, amounts and conditions as they are written. Say which document it is from when more than one is about it, and if they disagree, give both. Cite the passages you used like [1]. {sums}"""

NOT_FOUND = ("If the passages point to the answer, give it, even if you have to put two facts together or read it out of a name, a date or a list. "
             "Only if they are about something else, say that you could not find it.")
ABSENT = ("{name} has no article called {title}, so the passages may be about something else with similar words. "
          "Answer only if a passage names {title} and gives the answer for it.")
LIKELY = "Passage [1] or [2] very likely has the answer, perhaps as part of a name, a date or a list, or in other words than the question. Read them closely."
SHORTCUT = "The keyboard shortcut in passage [1] fits the question best: give it first."
WEAK = "The passages are probably about something else. Unless one of them clearly answers this exact question, only say that you could not find it."

CALCULATE = "Compare or calculate where needed. "
SUMS_FIRST = "Find the full dates or numbers in the passages and reply with only a CALC line first. "
SUMS = ("Do not do arithmetic in your head. First reply with only one line: CALC: and the sum, such as CALC: A - B, CALC: A% of B or CALC: years(1902-03-14, 1951-10-02). "
        "years() and days() count between two dates, written YYYY-MM-DD or today. You will be given the result, and then you answer.")


def system(sums):
    return ("You answer quick questions in a small popup. Be brief and direct. Use plain text only: no Markdown, no LaTeX, no headings. "
            f"If you are not sure of a fact, say so. {SUMS + ' ' if sums else ''}Today is {time.strftime('%A %d %B %Y')}.")


def passages(found):
    return "\n\n".join(f"[{i}] {p['title']}" + (f", {p['section']}" if p["section"] else "") + f"\n{p.get('around') or p['text']}" for i, p in enumerate(found, 1))


def answer(kind, name, question, found, sums=False, absent="", weak=False, shortcut=False, likely=False, invented=""):
    """`kind` is FACTS, HOW_TO or DOCUMENTS."""
    notes = [ABSENT.format(name=name, title=absent)] if absent else []
    if invented:
        notes.append(INVENTED.format(keys=invented))
    if likely:
        notes.append(LIKELY)
    if shortcut:
        notes.append(SHORTCUT)
    if weak:
        notes.append(WEAK)
    # The question comes first as well as last: models read the passages better when they know what to look for.
    return "\n\n".join([f"Question: {question}", kind.format(name=name, way=WAY_KEYS if any("super" in p["text"].lower() for p in found) else WAY_COMMAND, sums=SUMS_FIRST if sums else CALCULATE if kind is FACTS else "") + NOT_FOUND, passages(found)] + notes + [f"Question: {question}"])
