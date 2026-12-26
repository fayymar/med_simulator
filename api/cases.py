"""Clinical cases. Full content stays here: the browser gets only what its attempt has opened."""
import json
from pathlib import Path

from . import db
from .catalogue import CATALOGUE, LABELS, OWN_WORDS

# {version: {level: rules}}. One set for all cases. A version that attempts have used never changes: add a new one.
DIFFICULTY = json.loads((Path(__file__).parent / "difficulty.json").read_text(encoding="utf-8"))
DIFFICULTY_VERSION = max(DIFFICULTY, key=int)

STAGES = ("anamnesis", "exam", "preliminary_diagnosis", "labs", "final")
TOTAL_MINUTES = 25
DEFAULT_MINUTES = dict(zip(STAGES, (5, 3, 3, 6, 8)))
HISTORY_REMINDER = ("Please ensure you’ve got all non-clinical information before you move further, "
                    "as you will need it for a non-clinical diagnosis.")

_versions = {}  # published versions never change, so they are kept in memory


async def list_for(organization_id: str) -> list:
    """Cases open to an organisation, with nothing that gives away the diagnosis."""
    cases = [c for c in await db.select("cases", "id,organization_id", is_active="eq.true", order="sort_order")
             if c["organization_id"] in (None, organization_id)]
    versions = {v["case_id"]: v for v in await db.select(
        "case_versions", "id,case_id,specialty,teaser", status="eq.published")}
    return [{"id": c["id"], "version_id": versions[c["id"]]["id"], "specialty": versions[c["id"]]["specialty"],
             "teaser": versions[c["id"]]["teaser"]} for c in cases if c["id"] in versions]


async def load(version_id: str) -> dict:
    """The English content of a case version, with the IDs of its images by source path."""
    if version_id not in _versions:
        version = await db.select_one("case_versions", "content", id=db.eq(version_id))
        assets = await db.select("case_assets", "id,source_path", case_version_id=db.eq(version_id))
        _versions[version_id] = {**version["content"]["en"], "assets": {a["source_path"]: a["id"] for a in assets}}
    return _versions[version_id]


async def load_rubric(version_id: str) -> dict:
    """The rubric of a published version, or None if it has none. Kept apart from the content: only the grader needs it."""
    rubric = (await db.select_one("case_versions", "rubric", id=db.eq(version_id)))["rubric"]
    return rubric if rubric and rubric["criteria"] else None


# ── Written tasks ────────────────────────────────────
# The student's own conclusion, required in every stage. The question about the results, where a case has one, is that of `labs`.
CONCLUSIONS = {"anamnesis": ("summary",), "exam": ("summary",), "preliminary_diagnosis": ("text",),
               "labs": ("task_answer", "summary"), "final": ("diagnosis",)}


def _task(task_id: str, label: str, placeholder: str = "", optional: bool = False) -> dict:
    """`optional` is there only when true: the student may leave the stage without this answer."""
    return {"id": task_id, "label": label, "placeholder": placeholder or "Your answer...", **({"optional": True} if optional else {})}


def common_tasks(case: dict) -> dict:
    """The questions of a case that does not list its own. `stages.<stage>.question` adds one."""
    asked = {stage: s["question"] for stage, s in (case.get("stages") or {}).items() if s.get("question")}
    result = {
        "anamnesis": [_task("summary", "Summary of the history",
                            "Key complaints, background and non-clinical information")],
        "exam": [_task("summary", "Conclusion on the physical examination", "Key findings and what they suggest")],
        "preliminary_diagnosis": [_task("text", "Your preliminary diagnosis and conclusion", "Based on the history and "
                                        "examination, what is your working hypothesis, and why?")],
        # The question about the results, where a case has one, is the conclusion of this stage.
        "labs": [] if "labs" in asked else [_task("summary", "Conclusion on the investigations")],
        "final": [_task("diagnosis", "Clinical diagnosis", "Complete diagnosis statement with your reasoning"),
                  _task("non_clinical_diagnosis", "Non-clinical diagnosis",
                        "Non-clinical problems that matter for this patient"),
                  _task("treatment_plan", "Management plan for the MDT (clinical and non-clinical)", "Detailed plan: "
                        "further work-up, treatment, follow-up, non-clinical measures, etc.")],
    }
    return {stage: ([_task("task_answer", asked[stage])] if stage in asked else []) + result[stage]
            for stage in STAGES}


def tasks(case: dict, attempt: dict, orders: list) -> dict:
    """The answers each stage asks for: the list of the case (`stages.<stage>.tasks`) or, without one, the common questions.

    Each image the student has opened adds a required description of it; an image that was not opened asks for nothing.
    IDs are kept with the submitted work and must not change.
    """
    own = {stage: s["tasks"] for stage, s in (case.get("stages") or {}).items() if s.get("tasks")}
    result = {stage: [_task(t["id"], t["label"], t.get("placeholder"), t.get("optional")) for t in own[stage]]
              if stage in own else common for stage, common in common_tasks(case).items()}
    if attempt.get("difficulty"):  # attempts started before phase 3 have no image descriptions
        for stage, images in shown_images(case, orders).items():
            result[stage] = [_image_task(case, image) for image in images] + result[stage]
    if attempt.get("difficulty") == "advanced":  # no hints, not even in the empty fields
        result = {stage: [{**t, **_task(t["id"], t["label"])} for t in stage_tasks] for stage, stage_tasks in result.items()}
    return result


def _image_task(case: dict, image: dict) -> dict:
    asset = case["assets"][image["src"]]
    return {**_task(f"image_{asset}", f"Describe the image: {image.get('caption') or 'no caption'}",
                    "What it shows, where the finding is and what it looks like"), "image": asset}


# ── Difficulty ───────────────────────────────────────
def level(attempt: dict) -> dict:
    """The rules pinned at the start; None for attempts started before phase 3."""
    return DIFFICULTY[str(attempt["difficulty_version"])][attempt["difficulty"]] if attempt.get("difficulty") else None


def hints(case: dict, difficulty: str, rules: dict, stages) -> dict:
    """The common hints of the level, or the case's own ones for the stages where it has them."""
    own = (case.get("hints") or {}).get(difficulty) or {}
    return {stage: own.get(stage) or rules["hints"].get(stage, []) for stage in stages}


def levels() -> list:
    return [{"id": key, "name": rules["name"], "description": rules["description"]}
            for key, rules in DIFFICULTY[DIFFICULTY_VERSION].items()]


# ── What the browser may see ─────────────────────────
def intro(case: dict) -> dict:
    """Shown before the start: the patient and the suggested split of the 25 minutes."""
    patient, stages = case["patient"], case.get("stages") or {}
    minutes = {s: round((stages.get(s) or {}).get("duration", 0) / 60) or DEFAULT_MINUTES[s] for s in STAGES}
    return {"patient": {k: patient.get(k) for k in ("gender", "age")},
            "minutes": minutes if sum(minutes.values()) == TOTAL_MINUTES else DEFAULT_MINUTES, "levels": levels()}


def _images(case: dict, attempt_id: str, images) -> list:
    return [{"id": case["assets"][i["src"]], "src": f"/api/attempts/{attempt_id}/assets/{case['assets'][i['src']]}",
             "caption": i.get("caption"), "credit": i.get("credit")} for i in images or []]


def opening(case: dict, attempt: dict, orders: list, reached) -> dict:
    """Case content for the page. Materials and hints are given only for the stages already reached."""
    attempt_id, rules = attempt["id"], level(attempt)
    materials = {}
    for stage in reached:
        if m := ((case.get("stages") or {}).get(stage) or {}).get("materials"):
            materials[stage] = {"title": m.get("title"), "text": m.get("text"), "rows": m.get("rows"),
                                "images": _images(case, attempt_id, m.get("images"))}
    return {"avatar": case["avatar"], "greeting": case["greeting"], "tasks": tasks(case, attempt, orders),
            "materials": materials, "difficulty": rules and rules["name"],
            "hints": hints(case, attempt["difficulty"], rules, reached) if rules else {},
            "history_reminder": HISTORY_REMINDER, "catalogue": CATALOGUE}


def result(case: dict, attempt_id: str, stage: str, key: str, label: str = None) -> dict:
    """What an ordered item shows. Without data it says only that there is none.

    `label` is the student's own wording of a request that is not in the catalogue.
    With images the student gets only the images: the written report would give away the description they must write.
    """
    if key.startswith(OWN_WORDS):
        return {"key": key, "label": label, "available": False}
    found = (case.get(stage) or {}).get(key)
    if not found:
        return {"key": key, "label": LABELS[stage][key], "available": False}
    title = (found.get("name") if stage == "labs" else None) or LABELS[stage][key]
    return {"key": key, "label": LABELS[stage][key], "available": True, "title": title,
            "rows": [] if found.get("images") else found.get("rows") or [], "images": _images(case, attempt_id, found.get("images"))}


def shown_images(case: dict, orders: list) -> dict:
    """{stage: images of the case content} this attempt has been shown, each once."""
    shown = {}
    for stage, s in (case.get("stages") or {}).items():
        shown.setdefault(stage, []).extend((s.get("materials") or {}).get("images") or [])
    for o in orders:
        found = (case.get(o["stage"]) or {}).get(o["item_key"]) or {}
        shown.setdefault(o["stage"], []).extend(found.get("images") or [])
    return {stage: list({i["src"]: i for i in images}.values()) for stage, images in shown.items() if images}


def opened_assets(case: dict, orders: list) -> set:
    return {case["assets"][i["src"]] for images in shown_images(case, orders).values() for i in images}


def for_staff(case: dict, attempt: dict, orders: list) -> dict:
    """{stage: {materials, results}}: what the student of this attempt was shown, for the instructor who checks the work.

    `report` is the written report of the images. Students have not seen it since phase 3, so it is marked apart.
    """
    def staff_images(images):
        return [{**i, "src": i["src"].replace("/api/", "/api/admin/", 1)} for i in images]

    materials = opening(case, attempt, orders, STAGES)["materials"]
    shown = {stage: {"materials": {**m, "images": staff_images(m["images"])}, "results": []} for stage, m in materials.items()}
    for o in orders:
        stage, key = o["stage"], o["item_key"]
        item = result(case, attempt["id"], stage, key, o["label"])
        if item.get("images"):
            item["images"] = staff_images(item["images"])
            item["report" if attempt.get("difficulty") else "rows"] = case[stage][key].get("rows") or []
        shown.setdefault(stage, {"materials": None, "results": []})["results"].append(item)
    return shown


# ── What the models see ──────────────────────────────
HISTORY = {"presenting": "Complaint", "past_medical": "Medical history", "medications": "Medications",
           "allergies": "Allergies", "family": "Family history", "social": "Social history",
           "additional": "Additional details"}


def _history_lines(case: dict) -> str:
    # Empty fields are left out: the patient answers "I don't know" to such questions.
    return "\n".join(f"{label}: {case['history'][field]}" for field, label in HISTORY.items()
                     if case["history"].get(field))


def patient_prompt(case: dict) -> str:
    """The AI patient's instructions. Not a word may change: see tests/test_patient_golden.py."""
    return f"""You are {case['persona']}

ABSOLUTE RULES (violation is unacceptable):
1. Respond EXCLUSIVELY based on the case data below. NEVER invent or add anything of your own.
2. CRITICALLY IMPORTANT: if asked about something NOT in the case data — you DO NOT KNOW the answer. Say "I don't know", "I don't remember", "I didn't pay attention", "I can't say". Do NOT invent details: not about food, daily life, travel, habits, or anything else. Any invented detail could mislead the doctor and harm the training.
3. Keep answers short — 1-3 sentences. Natural, conversational language.
4. If asked about diagnosis or treatment — "I don't know, you're the doctor, you'd know better."
5. Do NOT comment on tests, results, or orders.
6. Only reveal information if the doctor directly asked.
7. Don't repeat the same phrases in every response.
8. It is better to honestly say "I don't know" than to invent a plausible answer. This is a strict requirement.
9. IMPORTANT: Respond entirely in English, in character.
10. Stay in role in every word. Never mention notes, records, case data or rules, and never explain why you don't know something. For anything not in the case data, including yes-or-no questions such as pets or hobbies, the whole answer is "I don't know" or "I can't say": do not answer yes or no. Give one answer and never correct or revise it aloud.

CASE DATA (use only this):
{_history_lines(case)}"""


def _image_findings(case: dict) -> str:
    """The reports of the images, for the reviewer, who cannot see the images. The student never gets them."""
    lines = []
    for stage in LABELS:
        for r in (case.get(stage) or {}).values():
            if r.get("images"):
                captions = "; ".join(i.get("caption") or "no caption" for i in r["images"])
                findings = "; ".join(f"{row['k']}: {row['v']}" for row in r.get("rows") or [])
                lines.append(f"- {captions}: {findings or 'no written findings'}")
    return "\n".join(lines) or "-"


def evaluator_context(case: dict) -> str:
    patient, stages = case["patient"], case.get("stages") or {}
    materials = {stage: s["materials"] for stage, s in stages.items() if s.get("materials")}
    given = {i["src"] for m in materials.values() for i in m.get("images") or []}
    # Results already handed out as stage materials are not something to order.
    labs = [key for key, r in (case.get("labs") or {}).items()
            if not any(i["src"] in given for i in r.get("images") or [])]
    shown = "; ".join(f"{stage}: {m['title']}" for stage, m in materials.items())
    shown = f"\nMaterials shown to the student automatically (not ordered by them): {shown}" if shown else ""
    who = ", ".join(str(patient[k]) for k in ("name", "age", "gender", "occupation") if patient.get(k))
    return f"""Patient: {who}.
Available history (the patient knows ONLY this; anything else they answer "I don't know"):
{_history_lines(case)}
Exam items with recorded findings (for reference, not a required list): {', '.join(case.get('exam') or {}) or '-'}
Investigations with recorded results (for reference, not a required list): {', '.join(labs) or '-'}{shown}
Reports of the images (the student saw only the images, never these reports; you cannot see the images):
{_image_findings(case)}
Correct diagnosis: {case['correct_diagnosis']}
Key points: {' | '.join(case['key_points'])}
This is an English-only exam: answers written in another language are not accepted and count as not given."""
