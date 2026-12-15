// Module 02 (Dec 2026): follow-up form rules and dashboard cards. The API (backend/tests/test_enquiry_module_02.py) has the last word.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const esbuild = require('esbuild');

function loadSource(source) {
  const filename = path.join(process.cwd(), source);
  const result = esbuild.buildSync({ entryPoints: [filename], bundle: true, platform: 'node', format: 'cjs', write: false });
  const compiled = new Module(filename, module);
  compiled.filename = filename;
  compiled.paths = module.paths;
  compiled._compile(result.outputFiles[0].text, filename);
  return compiled.exports;
}
const { CARDS, VIEW_LABELS, isView, followUpErrors, OUTCOMES, LOST_REASONS, CONTACT_MODES, STATUSES } = loadSource('src/lib/enquiry.ts');
const api = fs.readFileSync(path.join(process.cwd(), '../backend/app/routers/enquiries.py'), 'utf8');

const today = '2026-12-15', now = '2026-12-15T11:30';
const form = (f) => ({ status: 'Follow-Up', reason: '', reasonOther: '', next: '', contacted: now, ...f });

test('eight cards, overdue and today first, every card a known view', () => {
  assert.equal(CARDS.length, 8);
  assert.deepEqual(CARDS.slice(0, 2).map((c) => c.view), ['follow_up_overdue', 'follow_up_today']);
  assert.deepEqual(CARDS.filter((c) => c.tone).map((c) => c.view), ['follow_up_overdue', 'follow_up_today']);
  for (const c of CARDS) assert.ok(VIEW_LABELS[c.view], c.view);
  assert.ok(!isView('anything') && !isView(null) && isView('confirmed'));
});

test('views and choices are the ones the API knows', () => {
  for (const v of Object.keys(VIEW_LABELS)) assert.ok(api.includes(`"${v}"`), v);
  for (const v of [...OUTCOMES, ...CONTACT_MODES, ...STATUSES, ...LOST_REASONS.filter((r) => r !== 'Other')]) assert.ok(api.includes(`"${v}"`), v);
});

test('follow-up form: a plain contact now is fine, also without a next date', () => {
  assert.deepEqual(followUpErrors(form({}), today, now), {});
  assert.deepEqual(followUpErrors(form({ next: today }), today, now), {});
});

test('follow-up form: no future contact, no past next date', () => {
  assert.ok(followUpErrors(form({ contacted: '2026-12-15T11:31' }), today, now).contacted_at);
  assert.ok(followUpErrors(form({ contacted: '' }), today, now).contacted_at);
  assert.ok(followUpErrors(form({ next: '2026-12-14' }), today, now).next_follow_up_date);
});

test('not interested needs a reason, and Other needs its text', () => {
  assert.ok(followUpErrors(form({ status: 'Not Interested' }), today, now).lost_reason);
  assert.ok(followUpErrors(form({ status: 'Not Interested', reason: 'Other', reasonOther: '  ' }), today, now).lost_reason);
  assert.deepEqual(followUpErrors(form({ status: 'Not Interested', reason: 'Distance' }), today, now), {});
  // the old next date is cleared on closing, so it can't block the save
  assert.deepEqual(followUpErrors(form({ status: 'Not Interested', reason: 'Other', reasonOther: 'Moved away', next: '2020-01-01' }), today, now), {});
});
