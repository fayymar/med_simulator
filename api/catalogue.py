"""The common catalogue of examinations and investigations, the same in every case and at every level.

It says nothing about what a case has results for. Case results are in `cases.py`.
"""
import json
import re
from difflib import get_close_matches
from pathlib import Path

CATALOGUE = json.loads((Path(__file__).parent / "catalogue.json").read_text(encoding="utf-8"))
ITEMS = {stage: {item["key"]: item for group in groups for item in group["items"]}
         for stage, groups in CATALOGUE.items()}
LABELS = {stage: {key: item["label"] for key, item in items.items()} for stage, items in ITEMS.items()}

# A request in the student's own words that is not in the catalogue is stored under this prefix.
OWN_WORDS = "own:"
REQUEST_MAX_CHARS = 200
# Words that do not tell one test from another.
FILLER = set("a an and of the for to in on with please check do order request perform test tests level levels "
             "measure measurement examination exam scan".split())


def normalise(text: str) -> str:
    """Lower case, letters and digits only. exam.html does the same."""
    return " ".join(re.findall(r"[^\W_]+", text.lower()))


def _names(item: dict) -> list:
    # "Full blood count (FBC)" is also found as "full blood count".
    return [normalise(name) for name in (item["label"], re.sub(r"\(.*?\)", "", item["label"]), *item["aliases"])]


NAMES = {stage: {key: _names(item) for key, item in items.items()} for stage, items in ITEMS.items()}


def exact(stage: str, text: str) -> list:
    """Items with exactly this name or synonym. More than one means the name is ambiguous."""
    wanted = normalise(text)
    return [key for key, names in NAMES[stage].items() if wanted in names]


def similar(stage: str, text: str, limit: int = 8) -> list:
    """Items the student may have meant, best first: one name holds the other, or differs by small mistakes."""
    wanted = set(normalise(text).split()) - FILLER
    known = {word for names in NAMES[stage].values() for name in names for word in name.split()}
    # A word of the catalogue stays as it is; another is read as the closest one.
    wanted = {word if word in known or len(word) < 5 else (get_close_matches(word, known, 1, 0.8) or [word])[0]
              for word in wanted}
    found = []
    for key, names in NAMES[stage].items():
        scores = []
        for name in names:
            words = set(name.split()) - FILLER
            if words and wanted and (words <= wanted or wanted <= words):
                scores.append(len(words & wanted) / len(words | wanted))
        if scores:
            found.append((-max(scores), key))
    return [key for _, key in sorted(found, key=lambda f: f[0])][:limit]
