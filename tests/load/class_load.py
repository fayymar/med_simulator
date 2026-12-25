"""A class of students at once, against a running copy of the site. Not part of the test suite: see README.md here.

    MEDSIM_STAFF_LOGIN=ADM-01 MEDSIM_STAFF_PASSWORD=... python tests/load/class_load.py https://...staging... --mode exam

Each student signs in, takes one case (questions to the patient, orders, autosave, five stages) and waits for the result, as
the pages do. Meanwhile an instructor keeps the exam and the analytics open. Afterwards the work kept by the server is compared
with what was sent. It works only with students whose IDs begin with LOAD, and refuses any address that is not a test copy.
"""
import argparse
import asyncio
import os
import random
import statistics
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

PREFIX = "LOAD"
QUESTIONS = ["What brings you here today?", "When did it start?", "Do you take any medicines?", "Any illnesses in the family?",
             "How do you sleep?", "Do you smoke?"]
ORDERS = {"exam": ["vitals"], "labs": ["cbc"]}
SHARES = {"anamnesis": 5, "exam": 3, "preliminary_diagnosis": 3, "labs": 6, "final": 8}  # minutes, as the page suggests
TRIES = 3


class Failed(Exception):
    pass


class Report:
    def __init__(self):
        self.times, self.errors, self.problems = defaultdict(list), Counter(), []

    def print(self):
        print(f"\n{'request':<22}{'count':>7}{'p50':>8}{'p95':>8}{'max':>8}   seconds")
        for name, times in sorted(self.times.items()):
            ordered = sorted(times)
            p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
            print(f"{name:<22}{len(ordered):>7}{statistics.median(ordered):>8.2f}{p95:>8.2f}{ordered[-1]:>8.2f}")
        print("\nFailed requests (repeated, as the page does):", dict(self.errors) or "none")
        print("Problems:", "none" if not self.problems else "")
        for problem in self.problems:
            print(" -", problem)


class User:
    """One browser. `call` measures the request and repeats it after a lost connection or a server error."""

    def __init__(self, url: str, report: Report):
        self.report = report
        self.http = httpx.AsyncClient(base_url=url, timeout=60, headers={"User-Agent": "medsim-load-test"})

    async def call(self, name: str, method: str, path: str, body=None, expect=(200,), params=None):
        for attempt in range(1, TRIES + 1):
            start = time.monotonic()
            try:
                r = await self.http.request(method, path, json=body, params=params)
            except httpx.HTTPError as e:
                self.report.errors[f"{name}: {type(e).__name__}"] += 1
            else:
                self.report.times[name].append(time.monotonic() - start)
                if r.status_code in expect:
                    return r
                code = r.json().get("code", "") if "json" in r.headers.get("content-type", "") else ""
                self.report.errors[f"{name}: HTTP {r.status_code} {code}".strip()] += 1
                if r.status_code < 500 and r.status_code != 429:
                    break
            await asyncio.sleep(2 * attempt)
        raise Failed(f"{name} did not succeed")


class Staff(User):
    async def prepare(self, args) -> list:
        """Signs in and returns [(student ID, login, token)]. Missing test students are made."""
        login, password = os.environ.get("MEDSIM_STAFF_LOGIN"), os.environ.get("MEDSIM_STAFF_PASSWORD")
        if not login or not password:
            sys.exit("Set MEDSIM_STAFF_LOGIN and MEDSIM_STAFF_PASSWORD")
        await self.call("staff sign-in", "POST", "/api/admin/login", {"login": login, "password": password})

        async def found():
            listed = (await self.call("staff students", "GET", "/api/admin/students")).json()
            return [s for s in listed if s["login"].startswith(f"{PREFIX}-")][:args.students]
        students = await found()
        if len(students) < args.students:
            await self.call("staff new IDs", "POST", "/api/admin/students/create",
                            {"count": args.students - len(students), "prefix": PREFIX})
            students = await found()
        tokens = {}
        for i in range(0, len(students), 100):
            r = await self.call("staff tokens", "POST", "/api/admin/student-tokens", {"student_ids": [s["id"] for s in students[i:i + 100]]})
            tokens.update({t["login"]: t["token"] for t in r.json()["tokens"]})
        return [(s["id"], s["login"], tokens[s["login"]]) for s in students]

    async def make_exam(self, args, students: list) -> str:
        cases = (await self.call("staff exam options", "GET", "/api/admin/exam-options")).json()["cases"]
        now = datetime.now(timezone.utc)
        settings = {"title": f"Load test {now:%Y-%m-%d %H:%M}", "instructions": "", "timezone": "UTC", "case_order": "fixed",
                    "opens_at": f"{now - timedelta(minutes=1):%Y-%m-%dT%H:%M}", "closes_at": f"{now + timedelta(hours=3):%Y-%m-%dT%H:%M}",
                    "attempt_limit": 1, "locks_practice": True, "student_ids": [s[0] for s in students],
                    "cases": [{"version_id": cases[args.case - 1]["version_id"], "difficulty": args.level}]}
        exam_id = (await self.call("staff new exam", "POST", "/api/admin/exams", settings)).json()["id"]
        body, r = {"revision": 0}, None
        for _ in range(2):  # these students may know the case from an earlier run: that is confirmed
            r = await self.call("staff assign", "POST", f"/api/admin/exams/{exam_id}/assign", body, expect=(200, 409))
            if r.status_code == 200:
                return exam_id
            body["seen_confirmed"] = r.json().get("confirm")
        raise Failed(f"The exam could not be assigned: {r.text}")

    async def look_around(self, exam_id: str):
        """An instructor with the pages open while the class works."""
        while True:
            try:
                if exam_id:
                    await self.call("staff exam page", "GET", f"/api/admin/exams/{exam_id}")
                await self.call("staff analytics", "GET", "/api/admin/analytics", params={"mode": "exam" if exam_id else "practice"})
            except Failed as e:
                self.report.problems.append(str(e))
            await asyncio.sleep(10)


class Student(User):
    def __init__(self, url, report, args, identity, exam_id):
        super().__init__(url, report)
        self.args, self.exam_id, self.page = args, exam_id, str(uuid.uuid4())
        self.id, self.login, self.token = identity
        self.attempt_id, self.sent, self.submitted_at = None, {}, None

    async def act(self, name: str, action: str, **body):
        return (await self.call(name, "POST", f"/api/attempts/{self.attempt_id}/{action}", {"page": self.page, **body})).json()

    async def start(self) -> dict:
        await self.call("sign-in", "POST", "/api/login", {"token": self.token})
        await self.call("dashboard", "GET", "/api/attempts")
        await self.call("exams", "GET", "/api/exams")
        listed = (await self.call("cases", "GET", "/api/cases")).json()
        if self.exam_id:
            exam = (await self.call("exam page", "GET", f"/api/exams/{self.exam_id}")).json()
            if not exam["next"]:
                raise Failed("the exam offers no case")
            return (await self.call("start", "POST", f"/api/exams/{self.exam_id}/start",
                                    {**exam["next"], "minutes": SHARES, "page": self.page})).json()
        if len(listed) < self.args.case:
            raise Failed("the case is not open for practice")
        return (await self.call("start", "POST", "/api/attempts", {
            "case_id": listed[self.args.case - 1]["id"], "minutes": SHARES, "difficulty": self.args.level, "page": self.page})).json()

    async def work(self):
        # Everybody comes within a short time, as at the beginning of a lesson.
        await asyncio.sleep(random.uniform(0, self.args.arrive))
        state = await self.start()
        self.attempt_id = state["attempt_id"]
        while stage := state["clock"].get("stage"):
            state = await self.take_stage(stage, state["tasks"][stage])
        self.submitted_at = time.monotonic()
        if self.exam_id:
            await self.check_withheld()
        else:
            await self.wait_for_result()

    async def take_stage(self, stage: str, tasks: list) -> dict:
        end = time.monotonic() + self.args.minutes * 60 * SHARES[stage] / 25 * random.uniform(0.8, 1.2)
        if stage == "anamnesis":
            for question in random.sample(QUESTIONS, self.args.questions):
                await self.act("patient answer", "chat", questions=[{"id": str(uuid.uuid4()), "text": question}])
                await asyncio.sleep(random.uniform(1, 4) * min(1, self.args.minutes / 5))
        if stage in ORDERS:
            tasks = (await self.act("order", "orders", stage=stage, keys=ORDERS[stage]))["tasks"]
        answers = {t["id"]: "" for t in tasks}
        n = 0
        while time.monotonic() < end:
            n += 1
            task = random.choice(list(answers))
            answers[task] += f"{self.login} {stage} part {n}: findings and reasons. "
            await self.act("autosave", "answers", stage=stage, answers={task: answers[task]})
            await asyncio.sleep(random.uniform(2, 8))
        answers = {t: text or f"{self.login} {stage}: conclusion." for t, text in answers.items()}
        self.sent[stage] = answers
        return await self.act("next stage", "advance", stage=stage, answers=answers)

    async def wait_for_result(self):
        while time.monotonic() < self.submitted_at + self.args.patience:
            r = await self.call("result (waits)", "POST", f"/api/attempts/{self.attempt_id}/review", {}, expect=(200, 409))
            if r.status_code == 200:
                self.report.times["work → result"].append(time.monotonic() - self.submitted_at)
                return
            if r.json().get("code") != "pending":
                raise Failed(f"no result: {r.json().get('detail')}")
            await asyncio.sleep(1)
        raise Failed("the result did not come in time")

    async def check_withheld(self):
        """Before the publication the student must see neither the result nor the title of the case."""
        await self.call("exam page", "GET", f"/api/exams/{self.exam_id}")
        shown = (await self.call("own attempt", "GET", f"/api/attempts/{self.attempt_id}")).json()
        listed = next(a for a in (await self.call("dashboard", "GET", "/api/attempts")).json()["attempts"] if a["id"] == self.attempt_id)
        if shown["evaluation"] or shown["grade"] or listed["score"] is not None or not listed["case_title"].startswith("Load test"):
            self.report.problems.append(f"{self.login} sees something of an unpublished result")


async def check_kept_work(staff: Staff, students: list, began: datetime, report: Report):
    """One attempt for each student, with exactly the answers that were sent, and evaluated."""
    async def check(student):
        listed = (await staff.call("staff attempts", "GET", f"/api/admin/students/{student.id}/attempts")).json()
        new = [a for a in listed if datetime.fromisoformat(a["started_at"].replace("Z", "+00:00")) >= began]
        if student.attempt_id and [a["id"] for a in new] != [student.attempt_id]:
            report.problems.append(f"{student.login} has {len(new)} new attempts instead of 1")
        if not student.submitted_at:
            return
        kept = (await staff.call("staff attempt", "GET", f"/api/admin/attempts/{student.attempt_id}")).json()
        for stage, answers in student.sent.items():
            for task, text in answers.items():
                if kept["blocks"][stage].get(task) != text:
                    report.problems.append(f"{student.login}: the answer {stage}.{task} is not what was sent")
        if kept["status"] != "completed":
            report.problems.append(f"{student.login}: not evaluated, {kept['grading']}")
    for i in range(0, len(students), 5):
        await asyncio.gather(*(check(s) for s in students[i:i + 5]))


async def finish_exam(staff: Staff, exam_id: str, students: list, report: Report, patience: int):
    """Waits for the evaluations, publishes them, checks that one student sees the result, and cancels the exam."""
    done, start = [s for s in students if s.submitted_at], time.monotonic()
    path = f"/api/admin/exams/{exam_id}"
    while True:
        exam = (await staff.call("staff exam page", "GET", path)).json()
        waiting = sum(p["state"] in ("submitted", "processing") for p in exam["participants"])
        if not waiting or time.monotonic() > start + patience:
            break
        await asyncio.sleep(3)
    print(f"All evaluations: {time.monotonic() - min((s.submitted_at for s in done), default=start):.0f} s after the first student finished")
    early = await staff.call("staff publish", "POST", f"{path}/publish", {}, expect=(200, 409))
    if early.status_code == 409:
        early = await staff.call("staff publish", "POST", f"{path}/publish", {"early": True}, expect=(200, 409))
    if done and early.status_code == 200:
        shown = (await done[0].call("own attempt", "GET", f"/api/attempts/{done[0].attempt_id}")).json()
        if not shown["evaluation"]:
            report.problems.append("A published result is not shown to its student")
    await staff.call("staff cancel", "POST", f"{path}/cancel", {"revision": exam["revision"]})


async def main(args) -> int:
    report, began = Report(), datetime.now(timezone.utc) - timedelta(seconds=5)
    staff = Staff(args.url, report)
    identities = await staff.prepare(args)
    exam_id = await staff.make_exam(args, identities) if args.mode == "exam" else None
    students = [Student(args.url, report, args, i, exam_id) for i in identities]
    print(f"{len(students)} students, {args.mode}, about {args.minutes} minutes for the case")
    watching = asyncio.create_task(staff.look_around(exam_id))

    async def take(student):
        try:
            await student.work()
        except Failed as e:
            report.problems.append(f"{student.login}: {e}")
        except Exception as e:  # one broken student must not stop the others or the check
            report.problems.append(f"{student.login}: {type(e).__name__}: {e}")
    await asyncio.gather(*map(take, students))
    watching.cancel()
    if exam_id:
        await finish_exam(staff, exam_id, students, report, args.patience)
    await check_kept_work(staff, students, began, report)
    for kind in ("csv", "xlsx"):
        await staff.call(f"staff {kind} file", "GET", f"/api/admin/analytics/export.{kind}", params={"mode": args.mode})
    print(f"Finished the case: {sum(bool(s.submitted_at) for s in students)} of {len(students)}")
    report.print()
    for user in (staff, *students):
        await user.http.aclose()
    return 1 if report.problems else 0


def arguments():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("url")
    p.add_argument("--mode", choices=("practice", "exam"), default="exam")
    p.add_argument("--students", type=int, default=50)
    p.add_argument("--minutes", type=float, default=6, help="how long a student works on the case")
    p.add_argument("--arrive", type=float, default=30, help="all students begin within so many seconds")
    p.add_argument("--questions", type=int, default=3, choices=range(1, len(QUESTIONS) + 1), help="to the AI patient, per student")
    p.add_argument("--case", type=int, default=1, help="which case of the list")
    p.add_argument("--level", choices=("easy", "intermediate", "advanced"), default="intermediate")
    p.add_argument("--patience", type=int, default=600, help="how long to wait for the evaluations, in seconds")
    args = p.parse_args()
    host = urlsplit(args.url).hostname or ""
    if host not in ("localhost", "127.0.0.1") and "staging" not in host:
        p.error("this address is not a test copy: only localhost or an address with 'staging' in its name is allowed")
    return args


if __name__ == "__main__":
    sys.exit(asyncio.run(main(arguments())))
