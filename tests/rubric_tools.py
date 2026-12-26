"""A rubric for the tests and an evaluator that follows a script. The criteria are invented and say nothing medical."""
import json
import time

from api.cases import STAGES
from conftest import CASE_IDS
from test_attempt_clock import pass_time
from test_attempts import act, begin, finish

CT = "adrenal_ct"


def criterion(stage, name="main", **values):
    return {"id": f"c_{stage}_{name}", "stage": stage, "task_id": None, "expected": f"EXPECTED {stage} {name}", "alternatives": [],
            "max_points": 4, "partial_credit": "", "applies_when": "", "critical": False, "image": None, "orders": [],
            "evidence": "Key points", **values}


def rubric(*criteria, weights=(20, 10, 15, 25, 30), threshold=60):
    """One criterion for the last written answer of each stage, except for the stages that `criteria` cover."""
    last = dict(zip(STAGES, ("summary", "summary", "text", "task_answer", "diagnosis")))
    covered = {c["stage"] for c in criteria}
    return {"weights": dict(zip(STAGES, weights)), "passing_threshold": threshold, "criteria": [
        *(criterion(s, task_id=last[s]) for s in STAGES if s not in covered), *criteria]}


def set_rubric(app, slug, value):
    """Gives the published version a rubric, as if it had been published with it."""
    case = next(c for c in app.db.tables["cases"] if c["slug"] == slug)
    next(v for v in app.db.tables["case_versions"] if v["case_id"] == case["id"] and v["status"] == "published")["rubric"] = value


def sent(body):
    """(the student's work, the criteria) in a request to the evaluator."""
    text = body["messages"][1]["content"]
    work = text.split("as JSON {source: text}:\n")[1].split("\n\nCRITERIA:\n")[0]
    criteria = text.split("\n\nCRITERIA:\n")[1].split("\n\nJSON SCHEMA OF YOUR ANSWER:")[0]
    return json.loads(work), json.loads(criteria)


def grader(changes=None, recommendations=("Practise more.",)):
    """Full points with a true quote for everything it is asked about, apart from `changes`: {criterion ID: fields}."""
    def reply(body):
        if "CRITERIA:" not in body["messages"][1]["content"]:
            return json.dumps({"positive_points": ["A review in words."], "negative_points": []})
        work, criteria = sent(body)
        entries = []
        for c in criteria:
            entry = {"id": c["id"], "applicable": True, "points": c["max_points"], "rationale": "WHY", "content_complete": True,
                     "reasons": "given" if c.get("judge_reasons") else "not_needed",
                     "evidence": [{"source": s, "quote": work[s]} for s in c["sources"][:1]], "feedback": f"FEEDBACK {c['id']}"}
            change = (changes or {}).get(c["id"], {})
            entries += [{**entry, **x} for x in (change if isinstance(change, list) else [change])]
        return json.dumps({"criteria": entries, "recommendations": list(recommendations)})
    return reply


SLUG = CASE_IDS[0]
CT_IMAGE = f"images/cases/{SLUG}/ct-adrenal.png"


def graded(app, student, value, reply=None, before=None, difficulty="intermediate"):
    """Takes the case with this rubric to the end and returns the result as the student gets it."""
    set_rubric(app, SLUG, value)
    app.groq.evaluator_reply = reply or grader()
    attempt_id = begin(app, student, SLUG, difficulty=difficulty).json()["attempt_id"]
    if before:
        before(attempt_id)
    r = finish(student, attempt_id)
    assert r.status_code == 200, r.text
    return r.json()


def by_id(result):
    return {c["id"]: c for c in result["evaluation"]["criteria"]}


def attempt(app):
    return app.db.tables["attempts"][0]


def job(app):
    return app.db.tables["grading_jobs"][0]


def run_out(app, student, attempt_id):
    """The time runs out; the page notices, closes the attempt and asks for the result."""
    pass_time(app, 1600)
    act(student, attempt_id, "open")
    return student.post(f"/api/attempts/{attempt_id}/review", json={}).json()


def until(condition, seconds=8):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "It did not happen in time"
        time.sleep(0.05)
