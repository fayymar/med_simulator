// Helpers of the staff pages: cases.html, exams.html, groups.html. Each has #title, #status, #actions, #main and #dialog.
// admin.html uses only downloadTokens.
'use strict';
let leaving = false;   // the session has ended: nothing to ask before the page goes
const $ = id => document.getElementById(id);

// Everything is put on the page as text, never as HTML: cases, Word files and AI answers are not trusted.
function h(tag, props = {}, ...children){
  const el = document.createElement(tag);
  for(const [k, v] of Object.entries(props)){
    if(v === undefined || v === null || v === false) continue;
    if(k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if(k === 'class') el.className = v;
    else if(k === 'value') el.value = v;
    else if(k === 'checked' || k === 'disabled' || k === 'selected') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...children.flat(Infinity).filter(c => c !== null && c !== undefined && c !== false));
  return el;
}
const button = (label, onclick, cls = '') => h('button', {type:'button', class:`btn ${cls}`, onclick}, label);

async function request(path, options = {}){
  let res;
  try{ res = await fetch('/api/admin' + path, options); }
  catch(e){ throw new Error('No connection to the server'); }
  if(res.status === 401){ leaving = true; location.href = 'admin.html'; }
  let data = {};
  try{ data = await res.json(); }catch(e){}
  if(!res.ok) throw Object.assign(new Error(data.detail || `The request failed (${res.status})`), {status: res.status, code: data.code, data});
  return data;
}
const send = (path, body = {}, method = 'POST') =>
  request(path, {method, headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});

function dialog(...content){
  $('dialog').replaceChildren(...content);
  $('dialog').showModal();
}
// Asks before a step; resolves to the text (or true), or null.
function ask(title, text, action, {field, value = '', danger} = {}){
  return new Promise(resolve => {
    const input = field && h('textarea', {value, 'aria-label': field});
    const done = answer => { $('dialog').onclose = null; $('dialog').close(); resolve(answer); };
    dialog(h('h2', {}, title), h('p', {}, text), field && h('label', {class:'f'}, h('span', {}, field), input),
      h('div', {class:'row'}, button(action, () => { if(!input) done(true); else if(input.value.trim()) done(input.value.trim()); else input.focus(); }, danger ? 'danger' : 'main'),
        button('Cancel', () => done(null))));
    $('dialog').onclose = () => resolve(null);
  });
}
const say = (text, bad) => { $('status').textContent = text; $('status').classList.toggle('bad', !!bad); };
// Runs a step with its button off, and shows what went wrong.
async function run(e, step){
  const b = e?.currentTarget;
  if(b) b.disabled = true;
  try{ return await step(); }
  catch(error){ say(error.message, true); }
  finally{ if(b) b.disabled = false; }
}
const date = s => s ? new Date(s).toLocaleString('en-GB', {dateStyle:'medium', timeStyle:'short'}) : '';

function downloadCsv(name, rows){
  // A cell that starts with = + - @ could run as a formula in a spreadsheet.
  const cell = v => `"${String(v).replace(/^([=+\-@\t\r])/, "'$1").replace(/"/g, '""')}"`;
  const url = URL.createObjectURL(new Blob([rows.map(r => r.map(cell).join(',')).join('\r\n') + '\r\n'], {type:'text/csv'}));
  const a = Object.assign(document.createElement('a'), {href: url, download: name});
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
// Tokens just issued. The server does not show them again, so this file is the only copy.
const downloadTokens = issued => downloadCsv('access-tokens.csv', [['student_id', 'group', 'access_token', 'valid_until'],
  ...issued.map(i => [i.login, i.groups.join('; '), i.token, i.expires_at.slice(0, 10)])]);

// The IDs in pasted text or in a CSV file, found among `students`: {found: [student], unknown: [text]}.
function findStudents(text, students){
  const byLogin = new Map(students.map(s => [s.login, s])), found = new Set(), unknown = new Set();
  for(const word of text.split(/[\s,;"]+/).filter(Boolean)){
    const s = byLogin.get(word.toUpperCase());
    if(s) found.add(s);
    else if(/^[A-Za-z]+-?\d+$/.test(word)) unknown.add(word); // other words are headings or names of groups
  }
  return {found: [...found], unknown: [...unknown]};
}
// A field for IDs with a button and a file picker. `add` gets the students found.
function idsField(label, students, add){
  const text = h('textarea', {'aria-label': label, placeholder: 'STU-001, STU-002'});
  const file = h('input', {type:'file', accept:'.csv,.txt', 'aria-label':'File with IDs', onchange: async () => {
    if(file.files[0]) text.value = await file.files[0].text();
    file.value = '';
  }});
  const message = h('p', {class:'muted', role:'status'});
  return h('div', {}, h('label', {class:'f'}, h('span', {}, label), text), h('div', {class:'row'}, file, button('Add', async e => {
    const {found, unknown} = findStudents(text.value, students);
    message.textContent = [found.length ? '' : 'No known IDs in this text.', unknown.length ? `Unknown IDs: ${unknown.join(', ')}` : ''].join(' ');
    text.value = unknown.join(', ');
    if(found.length) await add(found, e);
  })), message);
}
