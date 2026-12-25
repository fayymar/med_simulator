"""Scores by a rubric. Everything that can be decided without the AI is decided here, and the AI's answer is checked.

Criterion → points → points at the level of difficulty → score of the stage (0-100) → total, by the weights of the stages. The formulas are in
docs/architecture.md, "Grading". Nothing here calls the AI or the database.
"""
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from . import quotes
from .attempts import is_answered
from .catalogue import LABELS
from .cases import STAGES

TEXT_MAX = 2000


class NotGradable(Exception):
    """The rubric cannot give a score. A published one always can: see authoring.check."""


# ── The student's work ───────────────────────────────
class Work:
    """The submitted work, cut into sources the AI may quote: the dialogue, the orders and each written answer."""

    def __init__(self, blocks: dict, orders: list, assets: dict):
        self.ordered = {stage: {o["item_key"] for o in orders if o["stage"] == stage} for stage in LABELS}
        self.images = {}   # source path → ID of the task to describe it, for the images that were opened
        self.labels = {}   # source → what it is
        self.sources = {}  # source → text; empty answers are here too
        self.missed = []
        turns = (blocks["anamnesis"].get("transcript") or [])[1:]  # the greeting is not something the student has achieved
        if any(t["role"] == "student" for t in turns):
            self._add("anamnesis", "dialogue", "Dialogue with the patient",
                      "\n".join(f"{t['role'].capitalize()}: {t['text']}" for t in turns))
        paths = {asset: path for path, asset in assets.items()}
        for stage in STAGES:
            block = blocks[stage]
            if block.get("ordered"):
                self._add(stage, "orders", "Ordered", "\n".join(block["ordered"]))
            for task in block.get("tasks") or []:
                self._add(stage, task["id"], task["label"], block.get(task["id"]) or "")
                if task.get("image") in paths:
                    self.images[paths[task["image"]]] = task["id"]
                if task["id"] in (block.get("missing") or []):
                    self.missed.append({"stage": stage, "label": task["label"]})

    def _add(self, stage: str, name: str, label: str, text: str):
        self.sources[f"{stage}.{name}"] = text
        self.labels[f"{stage}.{name}"] = label

    def answered(self, source: str) -> bool:
        return is_answered(self.sources.get(source))

    def written(self) -> dict:
        return {s: t for s, t in self.sources.items() if self.answered(s)}


def names(stage: str, keys) -> str:
    return ", ".join(LABELS[stage][k] for k in keys)


def places(case: dict, stage: str, src: str) -> set:
    """The orders of a stage that show this image."""
    return {key for key, r in (case.get(stage) or {}).items() if any(i["src"] == src for i in r.get("images") or [])}


# ── What needs no AI ─────────────────────────────────
def decide(criterion: dict, rubric: dict, case: dict, work: Work) -> dict:
    """`points` when the outcome is certain, otherwise the `sources` the AI may quote.

    `points` None with `applicable` False: the criterion does not count.
    """
    stage, src = criterion["stage"], criterion["image"]
    ordered = [k for k in criterion["orders"] if k in work.ordered.get(stage, ())]
    lacking = [k for k in criterion["orders"] if k not in ordered]
    nothing = {"applicable": True, "points": 0, "evidence": []}
    if criterion["orders"]:
        if not ordered or (lacking and not criterion["partial_credit"].strip()):
            return {**nothing, "feedback": f"Not ordered: {names(stage, lacking)}."}
        if not lacking and not criterion["task_id"] and not src:
            return {"applicable": True, "points": criterion["max_points"],
                    "evidence": [{"source": f"{stage}.orders", "quote": LABELS[stage][k]} for k in ordered],
                    "feedback": f"You ordered: {names(stage, ordered)}."}
    if src and src not in work.images:
        shown_by = places(case, stage, src)
        if any(shown_by & set(c["orders"]) for c in rubric["criteria"]
               if c is not criterion and c["stage"] == stage and not c["applies_when"].strip()):
            # The missing order already costs points in that criterion: not twice.
            return {"applicable": False, "points": None, "evidence": [],
                    "feedback": "This image was not opened. The missing order is counted in another criterion."}
        return {**nothing, "feedback": "The image was not opened, so it was not described"
                + (f". It is shown by: {names(stage, sorted(shown_by))}." if shown_by else ".")}
    tasks = [t for t in (criterion["task_id"], src and work.images[src]) if t]
    sources = [f"{stage}.{t}" for t in tasks] or [s for s in work.sources if s.startswith(f"{stage}.")]
    if criterion["orders"] and not tasks:
        sources = [f"{stage}.orders"]
    answered = [s for s in sources if work.answered(s)]
    if not answered:
        asked = "; ".join(work.labels.get(s, "") for s in sources if tasks)
        return {**nothing, "feedback": f"Not answered: {asked}." if asked else "Nothing was done at this stage."}
    return {"sources": answered, "lacking": lacking}


def to_judge(rubric: dict, case: dict, work: Work) -> tuple:
    """(outcomes known now {criterion ID: outcome}, criteria for the AI {criterion ID: what it gets}).

    A criterion with a condition may be in both: the AI is asked only whether the condition is fulfilled.
    """
    known, asked = {}, {}
    for c in rubric["criteria"]:
        outcome = decide(c, rubric, case, work)
        if "sources" not in outcome:
            known[c["id"]] = outcome
            if not c["applies_when"].strip() or not outcome["applicable"]:
                continue
        asked[c["id"]] = {k: c[k] for k in ("id", "stage", "expected", "alternatives", "max_points", "partial_credit",
                                            "applies_when", "evidence") if c[k]}
        # In the rubric `evidence` is the data of the case behind the criterion; for the AI that word means quotes.
        asked[c["id"]]["case_data"] = asked[c["id"]].pop("evidence", "")
        asked[c["id"]]["sources"] = outcome.get("sources", [])
        if c["task_id"] and not c["image"]:
            asked[c["id"]]["judge_reasons"] = True
        if outcome.get("lacking"):
            asked[c["id"]]["at_most_part"] = f"Not ordered: {names(c['stage'], outcome['lacking'])}"
    return known, asked


# ── Checking the AI's answer ─────────────────────────
def _text(value) -> str:
    return value.strip()[:TEXT_MAX] if isinstance(value, str) else ""


def _quoted(item, sources: dict, allowed: list) -> bool:
    if not isinstance(item, dict) or item.get("source") not in allowed or not is_answered(_text(item.get("quote"))):
        return False
    whole = quotes.plain(sources[item["source"]])
    return all(quotes.said(part, whole) for part in _text(item["quote"]).replace("…", "...").split("...") if part.strip())


def check(entry: dict, asked: dict, work: Work, known: dict = None) -> dict:
    """The outcome of one criterion. ValueError says what is wrong with the AI's answer."""
    if type(entry.get("applicable")) is not bool:
        raise ValueError("applicable must be true or false")
    texts = {"rationale": _text(entry.get("rationale")), "feedback": _text(entry.get("feedback"))}
    if not entry["applicable"]:
        if not asked.get("applies_when"):
            raise ValueError("this criterion always applies")
        return {"applicable": False, "points": None, "evidence": [], **texts}
    if known:
        return known
    points, limit = entry.get("points"), asked["max_points"]
    if type(points) not in (int, float) or not 0 <= points <= limit:
        raise ValueError(f"points must be from 0 to {limit}")
    if 0 < points < limit and not asked.get("partial_credit"):
        raise ValueError(f"no partial credit is given here: the points are 0 or {limit}")
    if points == limit and asked.get("at_most_part"):
        raise ValueError(f"full points are impossible. {asked['at_most_part']}")
    if not texts["feedback"]:
        raise ValueError("feedback is empty")
    reasons = entry.get("reasons") if asked.get("judge_reasons") else "not_needed"
    if type(entry.get("content_complete")) is not bool or reasons not in ("given", "missing", "not_needed"):
        raise ValueError("content_complete must be true or false, reasons one of given, missing, not_needed")
    # Correct, but not explained: at some levels this is enough, see apply_level.
    bare = reasons == "missing" and entry["content_complete"] and not asked.get("at_most_part")
    given = entry.get("evidence") if isinstance(entry.get("evidence"), list) else []
    evidence = [{"source": e["source"], "quote": _text(e["quote"])} for e in given if _quoted(e, work.sources, asked["sources"])]
    if (points or bare) and not evidence:
        raise ValueError("no quote is in the allowed sources word for word: quote exactly, or give 0 points")
    return {"applicable": True, "points": points, "evidence": evidence, "reasons": reasons, "complete_without_reasons": bare, **texts}


def read_answer(answer: dict, asked: dict, known: dict, work: Work) -> tuple:
    """(outcomes, problems), both by criterion ID. Criteria the rubric does not have are ignored."""
    entries = {}
    for entry in answer.get("criteria") if isinstance(answer.get("criteria"), list) else []:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            entries.setdefault(entry["id"], []).append(entry)
    outcomes, problems = {}, {}
    for key, criterion in asked.items():
        found = entries.get(key, [])
        try:
            if len(found) != 1:
                raise ValueError("this criterion was judged twice" if found else "this criterion was not judged")
            outcomes[key] = check(found[0], criterion, work, known.get(key))
        except ValueError as e:
            problems[key] = str(e)
    return outcomes, problems


# ── The level of difficulty ──────────────────────────
def apply_level(outcome: dict, criterion: dict, level: dict) -> dict:
    """What a conclusion without reasons is worth at this level: `without_reasons` in difficulty.json, as shares of the points.

    `at_most` limits every such answer; `at_least` lifts one that is correct in everything else. The AI does not know the
    level, so the same work never gets less at an easier one.
    """
    rule = (level or {}).get("without_reasons")
    if not rule or not outcome["applicable"] or outcome.get("reasons") != "missing":
        return outcome
    full, points = _exact(criterion["max_points"]), _exact(outcome["points"])
    low = full * _exact(rule["at_least"]) if outcome["complete_without_reasons"] else Fraction(0)
    new = max(low, min(points, full * _exact(rule["at_most"])))
    if new == points:
        return outcome
    note = (f"At the level {level['name']} a correct conclusion is enough, so the missing reasons cost no points." if new == full else
            f"At the level {level['name']} an answer without reasons gets at most {float(rule['at_most']):.0%} of the points.")
    return {**outcome, "points": round(float(new), 2), "points_before_level": outcome["points"], "level_note": note}


# ── Arithmetic ───────────────────────────────────────
def _round(value: Fraction) -> float:
    """To one decimal, halves up."""
    return float((Decimal(value.numerator) / Decimal(value.denominator)).quantize(Decimal("0.1"), ROUND_HALF_UP))


def _exact(number) -> Fraction:
    return Fraction(str(number))


def total(scores: dict, weights: dict, threshold) -> dict:
    """The total from the rounded scores of the stages, so that anybody can check it from what is shown."""
    value = _round(sum((_exact(scores[s]) * weights[s] for s in STAGES if weights[s]), Fraction(0)) / 100)
    return {"total": value, "passed": value >= threshold}


def result_of(outcome: dict, criterion: dict) -> str:
    if not outcome["applicable"]:
        return "not_applicable"
    return "met" if outcome["points"] == criterion["max_points"] else "partial" if outcome["points"] else "not_met"


def grade(rubric: dict, outcomes: dict, work: Work) -> dict:
    """The evaluation as it is stored, apart from the recommendations and who made it."""
    criteria = []
    for c in rubric["criteria"]:
        outcome = outcomes[c["id"]]
        result = result_of(outcome, c)
        criteria.append({
            "id": c["id"], "stage": c["stage"], "expected": c["expected"], "max_points": c["max_points"], "result": result,
            "critical": c["critical"] and result == "not_met", "rationale": "", **outcome,
            "evidence": [{**e, "label": work.labels[e["source"]]} for e in outcome["evidence"]]})
    scores = {}
    for stage in STAGES:
        counted = [c for c in criteria if c["stage"] == stage and c["applicable"]]
        possible = sum((_exact(c["max_points"]) for c in counted), Fraction(0))
        if possible:
            scores[stage] = _round(100 * sum(_exact(c["points"]) for c in counted) / possible)
        elif rubric["weights"][stage]:
            raise NotGradable(f"No criterion applies at the stage {stage}")
    if sum(rubric["weights"].values()) != 100 or rubric["passing_threshold"] is None:
        raise NotGradable("The rubric has no pass mark, or its weights do not make 100")
    return {"kind": "rubric", "weights": rubric["weights"], "passing_threshold": rubric["passing_threshold"],
            "scores": scores, **total(scores, rubric["weights"], rubric["passing_threshold"]),
            "criteria": criteria, "missed": work.missed,
            # The two lists of a review without scores, so that a page of the previous version can show this one.
            "positive_points": [c["feedback"] for c in criteria if c["result"] == "met"],
            "negative_points": [c["feedback"] for c in criteria if c["result"] in ("partial", "not_met")]}
