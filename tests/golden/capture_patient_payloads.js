// Captures the exact model-facing payloads of the AI patient (what the backend
// sends to Groq) for all cases, through the real UI, against the fake stack.
// Usage: BASE_URL=... FAKE_URL=... OUT=path node capture_patient_payloads.js
const { chromium } = require('playwright');
const fs = require('fs');
const BASE = process.env.BASE_URL, FAKE = process.env.FAKE_URL, OUT = process.env.OUT;
// Turn 1-2 and 4 are covered by case data; turn 3 is an unknown question
// (the patient must answer "I don't know").
const QUESTIONS = [
  'What brings you in today?',
  'Do you smoke?',
  'What did you have for breakfast this morning?',
  'Do you have any allergies to medicines?',
];
(async () => {
  const cases = JSON.parse(await (await fetch(`${BASE}/cases/index.json`)).text()).map(c => c.id);
  const login = await (await fetch(`${BASE}/api/login`, { method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ login: 'STU-001', password: 'pass-word1' }) })).json();
  const browser = await chromium.launch();
  const out = [];
  for (const id of cases) {
    await fetch(`${FAKE}/_reset`, { method: 'POST' });
    const page = await browser.newPage();
    await page.goto(`${BASE}/exam.html?case=${id}&student_id=${login.student_id}&name=STU-001`);
    await page.waitForFunction(() => !document.getElementById('instr-start-btn').disabled);
    await page.click('#instr-start-btn');
    await page.waitForSelector('#chatinput-anamnesis');
    for (let i = 0; i < QUESTIONS.length; i++) {
      await page.fill('#chatinput-anamnesis', QUESTIONS[i]);
      await page.press('#chatinput-anamnesis', 'Enter');
      await page.waitForFunction(n => !document.getElementById('typing-anamnesis') && document.querySelectorAll('#chatbody-anamnesis .msg.patient').length >= n, i + 2);
    }
    const calls = await (await fetch(`${FAKE}/_calls`)).json();
    if (calls.length !== QUESTIONS.length) throw new Error(`${id}: ${calls.length} calls`);
    calls.forEach((body, i) => out.push({ case_id: id, turn: i + 1, unknown_question: i === 2, body }));
    await page.close();
  }
  await browser.close();
  fs.writeFileSync(OUT, JSON.stringify(out, null, 1));
  console.log(`captured ${out.length} payloads`);
})().catch(e => { console.error(e); process.exit(1); });
