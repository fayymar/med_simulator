// Shows the result of an attempt with scores. Used by exam.html, index.html and admin.html.
// `a` is an attempt as the server gives it: {evaluation, grade}. Reviews without scores have no `grade`.
const Grade = (() => {
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
  const list = (title, items) => items.length ? `<h4>${title}</h4><ul>${items.map(i => `<li>${esc(i)}</li>`).join('')}</ul>` : '';
  const RESULTS = { met: '✅', partial: '🟡', not_met: '❌', not_applicable: '➖' };
  const RESULT_NAMES = { met: 'Met', partial: 'Partly met', not_met: 'Not met', not_applicable: 'Not applicable' };

  function verdict(g) {
    return `<span class="grade-verdict ${g.passed ? 'pass' : 'fail'}">${g.passed ? 'Passed' : 'Not passed'}</span>`;
  }

  // The total, the stages, critical mistakes and what was left out.
  function summary({ evaluation, grade: g }) {
    if (!g) return '';
    const name = id => g.stages.find(s => s.id === id).name;
    const stages = g.stages.filter(s => s.score !== null).map(s => `
      <div class="grade-stage" data-stage="${esc(s.id)}">
        <div class="grade-stage-head"><span>${esc(s.name)}</span><span class="grade-weight">${s.weight}% of the total</span><b>${s.score}</b></div>
        <div class="grade-bar"><i style="width:${Number(s.score)}%"></i></div>
        ${s.comment ? `<div class="grade-comment"><b>Instructor:</b> ${esc(s.comment)}</div>` : ''}
      </div>`).join('');
    const critical = evaluation.criteria.filter(c => c.critical);
    return `<div class="grade">
      <div class="grade-total"><div><b>${g.total}</b><span> / 100</span></div>${verdict(g)}
        <div class="grade-note">Pass mark: ${g.passing_threshold}${g.corrected_at ? '. Corrected by an instructor' : ''}</div></div>
      ${g.comment ? `<div class="grade-comment" style="margin-bottom:14px"><b>Instructor:</b> ${esc(g.comment)}</div>` : ''}
      ${stages}
      ${critical.length ? `<div class="grade-critical"><h4>Critical mistakes</h4><ul>${critical.map(c =>
        `<li>${esc(c.feedback)} <span>Expected: ${esc(c.expected)}</span></li>`).join('')}</ul></div>` : ''}
      ${list('Answers not given', evaluation.missed.map(m => `${name(m.stage)}: ${m.label}`))}
    </div>`;
  }

  // Every criterion with its points, the passage it rests on and the expected answer. `staff`: also why.
  function details({ evaluation, grade: g }, staff = false) {
    if (!g) return '';
    const criterion = c => `<div class="grade-criterion" data-criterion="${esc(c.id)}">
      <p>${RESULTS[c.result]} <b>${RESULT_NAMES[c.result]}</b>${c.applicable ? ` · ${c.points} of ${c.max_points}` : ''}${c.critical ? ' · critical mistake' : ''}</p>
      <p>${esc(c.feedback)}</p>
      ${c.level_note ? `<p class="muted">${esc(c.level_note)}</p>` : ''}
      <p><b>Expected:</b> ${esc(c.expected)}</p>
      ${c.evidence.map(e => `<p class="muted">${esc(e.label)}: <q>${esc(e.quote)}</q></p>`).join('')}
      ${staff && c.rationale ? `<p class="muted">Reason: ${esc(c.rationale)}</p>` : ''}</div>`;
    return `<div class="grade">
      ${list('What to practise', evaluation.recommendations)}
      <h4>Points and expected answers</h4>
      ${g.stages.map(s => [s, evaluation.criteria.filter(c => c.stage === s.id)]).filter(([, found]) => found.length)
        .map(([s, found]) => `<details><summary>${esc(s.name)}</summary>${found.map(criterion).join('')}</details>`).join('')}
      <div class="grade-note">The points were given by an AI using the rubric of this case.${g.corrected_at ? ' The scores of the stages above are those of the instructor.' : ''}</div>
    </div>`;
  }

  // Cases without a rubric have it too: their reviews in words do not name it.
  function diagnosis({ correct_diagnosis: text }) {
    return text ? `<div class="grade"><div class="grade-comment grade-diagnosis"><b>Correct diagnosis:</b> ${esc(text)}</div></div>` : '';
  }

  const short = a => a.score === null || a.score === undefined ? '' : `${a.score} / 100 · ${a.passed ? 'Passed' : 'Not passed'}`;
  return { summary, diagnosis, details, short, verdict };
})();
