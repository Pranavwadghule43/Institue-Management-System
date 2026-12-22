// Module 07 (Dec 2026): correction form and installment marks. The API (backend/tests/test_finance_module_07.py) stays the authority.
const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');
const path = require('node:path');
const esbuild = require('esbuild');

const filename = path.join(process.cwd(), 'src/lib/payments.ts');
const built = new Module(filename, module);
built.paths = module.paths;
built._compile(esbuild.buildSync({ entryPoints: [filename], bundle: true, platform: 'node', format: 'cjs', write: false }).outputFiles[0].text, filename);
const P = built.exports;
const old = { amount: '1000.00', mode: 'Cash', reference: null, remarks: null };
const form = (over = {}) => ({ amount: 3000, mode: 'Cash', reference: '', remarks: '', reason: 'Entered 1000 by mistake', ...over });

test('a correction needs a real change, a reason and an amount the student owes', () => {
  const limit = P.correctionLimit(4000, 1000);
  assert.equal(limit, 5000);
  assert.equal(P.correctionProblem(form(), old, limit), '');
  assert.match(P.correctionProblem(form({ amount: '' }), old, limit), /Enter the amount/);
  assert.match(P.correctionProblem(form({ amount: 5000.01 }), old, limit), /more than/);
  assert.match(P.correctionProblem(form({ amount: 1000 }), old, limit), /Nothing is changed/);
  assert.equal(P.correctionProblem(form({ amount: 1000, mode: 'UPI' }), old, limit), '');
  assert.match(P.correctionProblem(form({ mode: 'Bank' }), old, limit), /UTR/);
  assert.match(P.correctionProblem(form({ reason: ' abc ' }), old, limit), /reason/);
  assert.equal(P.correctionLimit(0.1, 0.2), 0.3);
});

test('installment marks: paid, part paid, open, and unknown on older receipts', () => {
  const marks = [{ amount: '850.00', paid: '850.00' }, { amount: '850.00', paid: '150.00' }, { amount: '850.00', paid: '0.00' }, { amount: '850.00' }].map(P.installmentMark);
  assert.deepEqual(marks, ['paid', 'part', '', '']);
});
