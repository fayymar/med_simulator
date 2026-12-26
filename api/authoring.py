"""The rules for cases and rubrics that staff write: what may be stored, and what must be right before publishing."""
import re
import secrets

from . import cases
from .catalogue import LABELS
from .cases import DEFAULT_MINUTES, HISTORY, STAGES, TOTAL_MINUTES

STAGE_NAMES = {"anamnesis": "History", "exam": "Physical examination", "preliminary_diagnosis": "Preliminary diagnosis",
               "labs": "Investigations", "final": "Diagnosis and management"}
DEFAULT_WEIGHTS = dict(zip(STAGES, (20, 10, 15, 25, 30)))
GENDERS = ("male", "female")
FLAGS = ("ok", "wa", "ab")  # how a result is coloured: normal, borderline, abnormal
HINT_LEVELS = [key for key, rules in cases.DIFFICULTY[cases.DIFFICULTY_VERSION].items() if rules["hints"]]
CRITERION_ID = re.compile(r"^[a-z0-9_]{3,40}$")
TASK_ID = re.compile(r"^q_[0-9a-f]{8}$")  # questions that authors add; the common ones keep their names
TASKS_MAX = 12

TEXT_MAX, LINE_MAX, LIST_MAX = 10_000, 500, 200


class Invalid(Exception):
    """Something no draft may hold. The message is for the author."""


def _check(ok, message: str):
    if not ok:
        raise Invalid(message)


def _object(value, name: str, allowed=None) -> dict:
    _check(value is None or isinstance(value, dict), f"{name}: invalid value")
    value = value or {}
    if allowed is not None:
        unknown = sorted(str(k) for k in set(value) - set(allowed))
        _check(not unknown, f"{name}: unknown field {', '.join(unknown)}")
    return value


def _list(value, name: str) -> list:
    _check(value is None or isinstance(value, list), f"{name}: invalid value")
    _check(len(value or []) <= LIST_MAX, f"{name}: at most {LIST_MAX} entries")
    return value or []


def text(value, name: str, max_chars: int = TEXT_MAX) -> str:
    _check(value is None or isinstance(value, str), f"{name}: invalid text")
    value = value or ""
    _check(len(value) <= max_chars, f"{name}: at most {max_chars} characters")
    _check("\x00" not in value and not re.search("[\ud800-\udfff]", value), f"{name}: invalid characters")
    return value


def _texts(source: dict, fields: dict, name: str) -> dict:
    """The fields that are filled in. `fields` is {field: longest length}."""
    found = {f: text(source.get(f), f"{name}, {f.replace('_', ' ')}", n) for f, n in fields.items()}
    return {f: v for f, v in found.items() if v}


# ── Content ──────────────────────────────────────────
def _rows(value, name: str) -> list:
    rows = []
    for row in _list(value, name):
        row = _object(row, name, ("k", "v", "r", "s"))
        _check(row.get("s") in (None, "", *FLAGS), f"{name}: unknown mark of a result")
        rows.append({"k": text(row.get("k"), name, LINE_MAX), "v": text(row.get("v"), name),
                     **{f: text(row[f], name, LINE_MAX) for f in ("r", "s") if f in row}})
    return rows


def _images(value, name: str, assets) -> list:
    images = []
    for image in _list(value, name):
        image = _object(image, name, ("src", "caption", "credit"))
        _check(image.get("src") in assets, f"{name}: the image is not among the images of this case")
        images.append({"src": image["src"], **_texts(image, {"caption": LINE_MAX, "credit": LINE_MAX}, name)})
    return images


def _tasks(value, stage: str) -> list:
    """The questions of a stage, in the order the student sees them. The conclusion cannot be removed or made optional."""
    name, tasks = f"{STAGE_NAMES[stage]}, questions", []
    common = {"task_answer", *(t["id"] for t in cases.common_tasks({})[stage])}
    for task in _list(value, name):
        task = _object(task, name, ("id", "label", "placeholder", "optional"))
        task_id = task.get("id") or f"q_{secrets.token_hex(4)}"
        _check(isinstance(task_id, str) and (task_id in common or TASK_ID.match(task_id)), f"{name}: invalid ID")
        _check(task.get("optional") in (None, True, False), f"{name}: invalid value")
        tasks.append({"id": task_id, "label": text(task.get("label"), name), **_texts(task, {"placeholder": LINE_MAX}, name),
                      **({"optional": True} if task.get("optional") else {})})
    _check(len(tasks) <= TASKS_MAX, f"{name}: at most {TASKS_MAX}")
    _check(len({t["id"] for t in tasks}) == len(tasks), f"{name}: two questions have the same ID")
    # Every stage ends with the conclusion; at the last one it is the diagnosis, which the plan may follow.
    required = [t["id"] for t in (tasks if stage == "final" else tasks[-1:]) if not t.get("optional")]
    _check(set(required) & set(cases.CONCLUSIONS[stage]), f"{name}: the conclusion must stay, required"
           + ("" if stage == "final" else " and last"))
    return tasks


def clean_content(value, assets) -> dict:
    """The content in its stored form. Gaps are allowed in a draft; unknown fields and images are not.

    `assets` are the source paths of the images of this version. The order of results is kept.
    """
    value = _object(value, "Case", ("case_title", "patient", "avatar", "persona", "greeting", "history", "exam", "labs",
                                    "stages", "hints", "correct_diagnosis", "key_points"))
    patient = _object(value.get("patient"), "Patient", ("name", "age", "gender", "occupation"))
    age = patient.get("age")
    _check(age is None or (type(age) is int and 0 <= age <= 120), "Patient: the age is a whole number from 0 to 120")
    _check(patient.get("gender") in (None, "", *GENDERS), "Patient: choose male or female")
    content = {
        "case_title": text(value.get("case_title"), "Title", LINE_MAX),
        "patient": {**_texts(patient, {"name": LINE_MAX}, "Patient"), "age": age, "gender": patient.get("gender") or "",
                    **_texts(patient, {"occupation": LINE_MAX}, "Patient")},
        "avatar": text(value.get("avatar"), "Initials", 4),
        "persona": text(value.get("persona"), "Role of the AI patient"),
        "greeting": text(value.get("greeting"), "Greeting"),
        "history": _texts(_object(value.get("history"), "History", HISTORY), dict.fromkeys(HISTORY, TEXT_MAX), "History"),
    }
    for stage in LABELS:
        content[stage] = {}
        for key, result in _object(value.get(stage), STAGE_NAMES[stage]).items():
            _check(key in LABELS[stage], f"{STAGE_NAMES[stage]}: “{key[:50]}” is not in the catalogue")
            name = f"{STAGE_NAMES[stage]}, {LABELS[stage][key]}"
            result = _object(result, name, ("name", "rows", "images"))
            images = _images(result.get("images"), name, assets)
            content[stage][key] = {**_texts(result, {"name": LINE_MAX}, name), "rows": _rows(result.get("rows"), name),
                                   **({"images": images} if images else {})}
    stages = {}
    for stage, given in _object(value.get("stages"), "Stages", STAGES).items():
        name = STAGE_NAMES[stage]
        given = _object(given, name, ("duration", "question", "tasks", "materials"))
        duration = given.get("duration")
        _check(duration is None or (type(duration) is int and 0 <= duration <= TOTAL_MINUTES * 60 and not duration % 60),
               f"{name}: the time is a whole number of minutes")
        stages[stage] = {"duration": duration} if duration else {}
        if given.get("tasks") is None:
            stages[stage].update(_texts(given, {"question": TEXT_MAX}, name))
        else:  # the list holds the question too
            stages[stage]["tasks"] = _tasks(given["tasks"], stage)
        materials = _object(given.get("materials"), name, ("title", "text", "rows", "images"))
        materials = {**_texts(materials, {"title": LINE_MAX, "text": TEXT_MAX}, name),
                     "rows": _rows(materials.get("rows"), name), "images": _images(materials.get("images"), name, assets)}
        if materials := {k: v for k, v in materials.items() if v}:
            stages[stage]["materials"] = materials
    content["stages"] = {stage: stages[stage] for stage in stages if stages[stage]}
    hints = {}
    for level, by_stage in _object(value.get("hints"), "Hints", HINT_LEVELS).items():
        kept = {stage: [text(h, "Hints", LINE_MAX) for h in _list(lines, "Hints") if h]
                for stage, lines in _object(by_stage, "Hints", STAGES).items()}
        hints[level] = {stage: lines for stage, lines in kept.items() if lines}
    if hints := {level: by_stage for level, by_stage in hints.items() if by_stage}:
        content["hints"] = hints
    content["correct_diagnosis"] = text(value.get("correct_diagnosis"), "Correct diagnosis")
    content["key_points"] = [text(p, "Key points") for p in _list(value.get("key_points"), "Key points") if p]
    return content


def blank_content(title: str) -> dict:
    return clean_content({"case_title": title}, ())


def minutes(content: dict) -> dict:
    stages = content.get("stages") or {}
    return {s: round((stages.get(s) or {}).get("duration", 0) / 60) or DEFAULT_MINUTES[s] for s in STAGES}


def image_uses(content: dict) -> list:
    """(source path, stage, caption) of every place where the content shows an image."""
    places = [(stage, result) for stage in LABELS for result in (content.get(stage) or {}).values()]
    places += [(stage, s.get("materials") or {}) for stage, s in (content.get("stages") or {}).items()]
    return [(i["src"], stage, i.get("caption") or "") for stage, place in places for i in place.get("images") or []]


# ── Rubric ───────────────────────────────────────────
def blank_rubric() -> dict:
    return {"weights": dict(DEFAULT_WEIGHTS), "passing_threshold": None, "criteria": []}


CRITERION = ("id", "stage", "task_id", "expected", "alternatives", "max_points", "partial_credit", "applies_when", "critical",
             "image", "orders", "evidence")


def _number(value, low, high) -> bool:
    return type(value) in (int, float) and low <= value <= high


def clean_criterion(value, assets) -> dict:
    value = _object(value, "Criterion", CRITERION)
    stage = value.get("stage")
    _check(stage in STAGES, "Criterion: choose a stage")
    points = value.get("max_points")
    _check(points is None or _number(points, 0, 100), "Criterion: points are a number from 0 to 100")
    _check(value.get("critical") in (None, True, False), "Criterion: invalid value")
    _check(not value.get("image") or value["image"] in assets, "Criterion: the image is not among the images of this case")
    orders = _list(value.get("orders"), "Criterion")
    _check(all(isinstance(k, str) and k in LABELS.get(stage, {}) for k in orders),
           "Criterion: an examination or investigation is not in the catalogue of this stage")
    given_id = value.get("id") or f"c_{secrets.token_hex(4)}"
    _check(isinstance(given_id, str) and CRITERION_ID.match(given_id), "Criterion: invalid ID")
    return {"id": given_id, "stage": stage, "task_id": text(value.get("task_id"), "Criterion", 60) or None,
            "expected": text(value.get("expected"), "Criterion"),
            "alternatives": [text(a, "Criterion") for a in _list(value.get("alternatives"), "Criterion") if a],
            "max_points": points, "partial_credit": text(value.get("partial_credit"), "Criterion"),
            "applies_when": text(value.get("applies_when"), "Criterion"), "critical": bool(value.get("critical")),
            "image": value.get("image") or None, "orders": list(dict.fromkeys(orders)),
            "evidence": text(value.get("evidence"), "Criterion")}


def clean_rubric(value, assets) -> dict:
    """The rubric in its stored form. New criteria get an ID, which stays the same in every later version."""
    value = _object(value, "Rubric", ("weights", "passing_threshold", "criteria"))
    weights = _object(value.get("weights"), "Weights", STAGES)
    _check(all(type(w) is int and 0 <= w <= 100 for w in weights.values()), "Weights are whole numbers from 0 to 100")
    threshold = value.get("passing_threshold")
    _check(threshold is None or _number(threshold, 0, 100), "The pass mark is a number from 0 to 100")
    criteria = [clean_criterion(c, assets) for c in _list(value.get("criteria"), "Criteria")]
    _check(len({c["id"] for c in criteria}) == len(criteria), "Two criteria have the same ID")
    return {"weights": {s: weights.get(s, 0) for s in STAGES}, "passing_threshold": threshold, "criteria": criteria}


# ── What must be right before publishing ─────────────
def in_range(value: str, reference: str):
    """True or False when the result is one number and the range is a plain one; None when it cannot be told."""
    number = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:[^\d\s<>][^<>]*)?", value)
    limits = re.fullmatch(r"\s*(?:(\d+(?:\.\d+)?)\s*[–-]\s*(\d+(?:\.\d+)?)|([<>≤≥])\s*(\d+(?:\.\d+)?))\s*(?:[^\d]*)", reference)
    if not number or not limits:
        return None
    number = float(number[1])
    if limits[1]:
        return float(limits[1]) <= number <= float(limits[2])
    limit = float(limits[4])
    return {"<": number < limit, "≤": number <= limit, ">": number > limit, "≥": number >= limit}[limits[3]]


def check(version: dict) -> list:
    """Problems of a version: `error` stops publishing, `warning` is for the author to judge."""
    content, rubric, report = version["content"]["en"], version.get("rubric"), version.get("import_report") or {}
    found = []

    def error(section, message):
        found.append({"level": "error", "section": section, "text": message})

    def warning(section, message):
        found.append({"level": "warning", "section": section, "text": message})

    def required(section, value, message):
        if not str(value or "").strip():
            error(section, message)

    patient = content["patient"]
    required("overview", content["case_title"], "The title is empty")
    required("overview", version["specialty"], "The specialty is empty")
    required("overview", version["teaser"], "The description for the list of cases is empty")
    required("overview", content["correct_diagnosis"], "The correct diagnosis is empty")
    if not any(p.strip() for p in content["key_points"]):
        error("overview", "There are no key points")
    if patient["age"] is None:
        error("patient", "The age of the patient is empty")
    required("patient", patient["gender"], "The gender of the patient is empty")
    required("patient", content["avatar"], "The initials of the patient are empty")
    required("patient", content["persona"], "The role of the AI patient is empty")
    required("patient", content["greeting"], "The greeting is empty")
    required("patient", content["history"].get("presenting"), "The complaint is empty")
    if not patient.get("name"):
        warning("patient", "The patient has no name")
    for section, name, value in (("patient", "role of the AI patient", content["persona"]),
                                 ("overview", "description for the list of cases", version["teaser"])):
        ages = {int(a) for a in re.findall(r"\b(\d{1,3})(?=-year|\s+years? old)", value)}
        ages |= {int(a) for a in re.findall(r"^(?:fe)?male,\s*(\d{1,3})\b", value, re.I)}
        if patient["age"] is not None and ages - {patient["age"]}:
            warning(section, f"The age in the {name} differs from the age of the patient")

    values = {}
    for stage in LABELS:
        if not content[stage]:
            error(stage, "There are no results")
        for key, result in content[stage].items():
            label = LABELS[stage][key]
            if not result["rows"] and not result.get("images"):
                error(stage, f"{label}: there is no result")
            elif not result["rows"]:
                error(stage, f"{label}: write the report of the image. The student does not see it, the reviewer needs it")
            for row in result["rows"]:
                if not row["k"].strip() or not row["v"].strip():
                    error(stage, f"{label}: a row has no name or no value")
                    continue
                if re.match(r"\s*[<>]?\d", row["v"]):
                    values.setdefault(row["k"].strip().lower(), {}).setdefault(row["v"].strip(), label)
                normal = in_range(row["v"], row.get("r", ""))
                if normal is not None and row.get("s") and normal != (row["s"] == "ok"):
                    warning(stage, f"{label}: {row['k']} is {row['v']}, range {row['r']}, but it is marked as "
                                   f"{'normal' if row['s'] == 'ok' else 'not normal'}")
    for name, places in values.items():
        if len(places) > 1:
            warning("labs", "Different values of the same item: " + "; ".join(f"{name} {v} ({p})" for v, p in places.items()))

    for stage, s in content["stages"].items():
        if (materials := s.get("materials")) and not (materials.get("title") or "").strip():
            error("stages", f"{STAGE_NAMES[stage]}: the material has no title")
        for n, task in enumerate(s.get("tasks") or [], 1):
            required("stages", task["label"], f"{STAGE_NAMES[stage]}: question {n} is empty")
    split = minutes(content)
    if sum(split.values()) != TOTAL_MINUTES:
        error("stages", f"The time of the stages is {sum(split.values())} minutes; it must be {TOTAL_MINUTES}")

    used = image_uses(content)
    for src, _, caption in used:
        if not caption.strip():
            error("images", "An image has no caption: the student needs to know which image to describe")
    if unused := set(version["assets"]) - {src for src, _, _ in used}:
        warning("images", f"Images not used in the case: {len(unused)}")

    if waiting := sum(not f["resolved"] for f in report.get("flags", [])):
        error("import", f"Notes on the Word file to go through: {waiting}")

    if not rubric:
        error("rubric", "There is no rubric")
        return found
    if (total := sum(rubric["weights"].values())) != 100:
        error("rubric", f"The weights of the stages make {total}%; they must make 100%")
    if rubric["passing_threshold"] is None:
        error("rubric", "The pass mark is empty")
    tasks = cases.tasks({**content, "assets": version["assets"]}, {}, [])
    shown = {(stage, src) for src, stage, _ in used}
    for stage in STAGES:
        criteria = [c for c in rubric["criteria"] if c["stage"] == stage]
        if rubric["weights"][stage] and not any(not c["applies_when"].strip() and c["max_points"] for c in criteria):
            error("rubric", f"{STAGE_NAMES[stage]}: at least one criterion that always applies is needed")
        for n, c in enumerate(criteria, 1):
            name = f"{STAGE_NAMES[stage]}, criterion {n}"
            required("rubric", c["expected"], f"{name}: the expected answer is empty")
            if not c["max_points"]:
                error("rubric", f"{name}: the points are empty")
            required("rubric", c["evidence"], f"{name}: write which data of the case support it")
            if c["task_id"] and c["task_id"] not in {t["id"] for t in tasks[stage]}:
                error("rubric", f"{name}: the question it belongs to is no longer in the case")
            if c["image"] and (stage, c["image"]) not in shown:
                error("rubric", f"{name}: its image is not shown at this stage")
            for key in c["orders"]:
                if key not in content[stage]:
                    error("rubric", f"{name}: the case has no result for {LABELS[stage][key]}")
        if not rubric["weights"][stage] and criteria:
            warning("rubric", f"{STAGE_NAMES[stage]}: the criteria do not count, the weight is 0")
        for task in tasks[stage]:
            if not any(c["task_id"] == task["id"] for c in criteria):
                warning("rubric", f"{STAGE_NAMES[stage]}: no criterion for “{task['label']}”")
            elif task.get("optional"):
                warning("rubric", f"{STAGE_NAMES[stage]}: “{task['label']}” is optional, but a student who skips it loses the "
                                  "points of its criterion")
    for stage, src in sorted(shown - {(c["stage"], c["image"]) for c in rubric["criteria"]}):
        caption = next(caption for s, st, caption in used if (st, s) == (stage, src))
        warning("rubric", f"No criterion for the description of the image “{caption}”")
    return found


def errors(problems: list, rubric: bool) -> list:
    """The errors that stop the approval of the rubric or of everything else."""
    return [p["text"] for p in problems if p["level"] == "error" and (p["section"] == "rubric") == rubric]


# ── Preview ──────────────────────────────────────────
def preview(version: dict, level: str) -> dict:
    """What a student at this level would see, stage by stage, if they ordered everything. No attempt is made."""
    case = {**version["content"]["en"], "assets": version["assets"]}
    attempt = {"id": "preview", "difficulty": level, "difficulty_version": cases.DIFFICULTY_VERSION}
    orders = [{"stage": stage, "item_key": key} for stage in LABELS for key in case[stage]]
    seen = cases.opening(case, attempt, orders, STAGES)
    results = {stage: [cases.result(case, "preview", stage, key) for key in case[stage]] for stage in LABELS}
    for place in [*seen["materials"].values(), *results["exam"], *results["labs"]]:
        for image in place["images"]:
            image["src"] = f"/api/admin/case-versions/{version['id']}/assets/{image['id']}"
    return {"level": seen["difficulty"], "patient": case["patient"], "minutes": minutes(case),
            "greeting": seen["greeting"], "avatar": seen["avatar"], "history_reminder": seen["history_reminder"],
            "stages": [{"id": s, "name": STAGE_NAMES[s], "hints": seen["hints"][s], "tasks": seen["tasks"][s],
                        "materials": seen["materials"].get(s), "results": results.get(s, [])} for s in STAGES]}
