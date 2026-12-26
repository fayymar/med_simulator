# A class at once

`class_load.py` plays 50 students on a running **test copy** of the site: sign-in, the exam or a practice case, questions to the
AI patient, orders, autosave, five stages and the wait for the result. An instructor keeps the exam and the analytics open meanwhile.
At the end it compares every answer the server kept with what was sent, checks that there is one attempt per student, and that nothing
of an exam can be seen before the publication. It prints the times (p50, p95, max) and the problems; the exit code is 1 if there are any.

```bash
MEDSIM_STAFF_LOGIN=ADM-01 MEDSIM_STAFF_PASSWORD=... \
  python tests/load/class_load.py https://med-simulator-staging.onrender.com --mode exam
```

- It needs only `httpx`, and refuses an address without "staging" in it, apart from localhost.
- It touches only students `LOAD-…`, makes those that are missing, and gives them new tokens. The tokens are not saved.
- The exam it makes is cancelled at the end. The attempts, the exam and the entries in `audit_log` stay.
- One run asks the real AI for 150 answers of the patient and 50 evaluations, which costs money.
- `--mode practice`, `--students`, `--minutes`, `--arrive`, `--questions`, `--case`, `--level`: see `--help`. Six minutes per
  case, as preset, are harder for the server than a real lesson, where the same work takes 25.
