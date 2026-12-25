"""Clinical cases. Full content stays here: the browser gets only what its attempt has opened."""
import json
from pathlib import Path

from . import db

CATALOGUE = json.loads((Path(__file__).parent / "catalogue.json").read_text(encoding="utf-8"))
LABELS = {stage: {item["key"]: item["label"] for group in groups for item in group["items"]}
          for stage, groups in CATALOGUE.items()}

STAGES = ("anamnesis", "exam", "preliminary_diagnosis", "labs", "final")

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


# ── What the browser may see ─────────────────────────
def intro(case: dict) -> dict:
    """Shown before the start."""
    patient = case["patient"]
    durations = {stage: s["duration"] for stage in STAGES
                 if (s := (case.get("stages") or {}).get(stage) or {}).get("duration")}
    return {"patient": {k: patient.get(k) for k in ("gender", "age")}, "durations": durations}


def _images(case: dict, attempt_id: str, images) -> list:
    return [{"src": f"/api/attempts/{attempt_id}/assets/{case['assets'][i['src']]}",
             "caption": i.get("caption"), "credit": i.get("credit")} for i in images or []]


def opening(case: dict, attempt_id: str) -> dict:
    """Shown when the attempt starts."""
    stages = {}
    for stage, s in (case.get("stages") or {}).items():
        stages[stage] = {"question": s.get("question")}
        if m := s.get("materials"):
            stages[stage]["materials"] = {"title": m.get("title"), "text": m.get("text"), "rows": m.get("rows"),
                                          "images": _images(case, attempt_id, m.get("images"))}
    return {"avatar": case["avatar"], "greeting": case["greeting"], "stages": stages, "catalogue": CATALOGUE}


def result(case: dict, attempt_id: str, stage: str, key: str) -> dict:
    """What an ordered item shows. Without data it says only that there is none."""
    found = (case.get(stage) or {}).get(key)
    if not found:
        return {"key": key, "label": LABELS[stage][key], "available": False}
    title = (found.get("name") if stage == "labs" else None) or LABELS[stage][key]
    return {"key": key, "label": LABELS[stage][key], "available": True, "title": title,
            "rows": found.get("rows") or [], "images": _images(case, attempt_id, found.get("images"))}


def opened_assets(case: dict, orders: list) -> set:
    """IDs of the images this attempt has been shown."""
    shown = [i for s in (case.get("stages") or {}).values() for i in (s.get("materials") or {}).get("images") or []]
    for o in orders:
        shown += ((case.get(o["stage"]) or {}).get(o["item_key"]) or {}).get("images") or []
    return {case["assets"][i["src"]] for i in shown}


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
Correct diagnosis: {case['correct_diagnosis']}
Key points: {' | '.join(case['key_points'])}
This is an English-only exam: answers written in another language are not accepted and count as not given."""
