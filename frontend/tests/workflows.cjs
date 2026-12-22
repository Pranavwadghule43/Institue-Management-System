const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');
const path = require('node:path');
const esbuild = require('esbuild');

function loadSource(source) {
  const filename = path.join(process.cwd(), source);
  const result = esbuild.buildSync({ entryPoints: [filename], bundle: true, platform: 'node', format: 'cjs', write: false, loader: { '.png': 'empty' } });
  const compiled = new Module(filename, module);
  compiled.filename = filename;
  compiled.paths = module.paths;
  compiled._compile(result.outputFiles[0].text, filename);
  return compiled.exports;
}

// Business rules live in the FastAPI backend (backend/tests). These cover the UI-side preview helpers only.
const { validInstituteSlot, formatInstituteSlot, addMonthsClamped, eligibleTimeSlots } = loadSource('src/lib/schedule.ts');

test('course time slots respect 8 AM to 10 PM and allow variable duration', () => {
  assert.equal(validInstituteSlot('08:00', '09:00'), true);
  assert.equal(validInstituteSlot('19:30', '21:00'), true);
  assert.equal(validInstituteSlot('07:59', '09:00'), false);
  assert.equal(validInstituteSlot('21:00', '22:00'), true);
  assert.equal(validInstituteSlot('21:00', '22:01'), false);
  assert.equal(validInstituteSlot('10:00', '10:00'), false);
  assert.equal(formatInstituteSlot('08:00', '09:30'), '8:00 AM – 9:30 AM');
  assert.equal(addMonthsClamped(new Date(2026, 0, 31), 1).getDate(), 28);
});

test('batch choices keep course-wide slots and match any selected subtype of the course', () => {
  const slots = [
    { id: 1, course_id: 10, course_subtype_id: null },
    { id: 2, course_id: 10, course_subtype_id: 4 },
    { id: 3, course_id: 10, course_subtype_id: 5 },
    { id: 4, course_id: 20, course_subtype_id: null },
  ];
  assert.deepEqual(eligibleTimeSlots(slots, 10, []).map((slot) => slot.id), [1]);
  assert.deepEqual(eligibleTimeSlots(slots, 10, [5]).map((slot) => slot.id), [1, 3]);
  assert.deepEqual(eligibleTimeSlots(slots, 10, [4, 5]).map((slot) => slot.id), [1, 2, 3]);
  assert.deepEqual(eligibleTimeSlots(slots, 20, [4, 5]).map((slot) => slot.id), [4]);
  assert.equal(eligibleTimeSlots(undefined, 10, [4]), undefined);
});

// Module 04: course and batch forms, filters and the batch choice at admission.
const batches = loadSource('src/lib/batches.ts');

test('durations offer every month from 1 to 12, keep 18 and an unusual old value', () => {
  assert.deepEqual(batches.durationOptions(), [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 18]);
  assert.deepEqual(batches.durationOptions(24).slice(-2), [18, 24]);
  assert.equal(batches.durationOptions(6).length, 13);
  assert.equal(batches.months(1), '1 month');
  assert.equal(batches.months(null), '—');
});

test('a timing uses every hour it touches', () => {
  assert.deepEqual(batches.hoursOf('08:00', '09:00'), [8]);
  assert.deepEqual(batches.hoursOf('20:00', '22:00'), [20, 21]);
  assert.deepEqual(batches.hoursOf('08:00', '09:30'), [8, 9]);
  assert.deepEqual(batches.hoursOf('09:00', '08:00'), []);
});

const b = (id, over) => ({ id, course_id: 1, course: { name: 'MS-CIT' }, course_subtype: null, name: `Batch ${id}`, timing: '8:00 AM – 9:00 AM', days: 'Mon – Sat', faculty: null,
  kind: 'single', category: 'Morning', is_active: true, status: 'Running', is_full: false, seats_left: 4, ...over });

test('batch filters work alone and together', () => {
  const rows = [b(1), b(2, { kind: 'double', is_full: true }), b(3, { category: 'Night', is_active: false }), b(4, { course_id: 2, course: { name: 'AutoCAD' }, faculty: 'Neha' }), b(5, { status: 'Completed' })];
  const ids = (over) => batches.filterBatches(rows, { ...batches.NO_FILTERS, ...over }).map((x) => x.id);
  assert.deepEqual(ids({}), [1, 2, 3, 4]);
  assert.deepEqual(ids({ status: 'ended' }), [5]);
  assert.deepEqual(ids({ status: 'all' }), [1, 2, 3, 4, 5]);
  assert.deepEqual(ids({ status: 'inactive' }), [3]);
  assert.deepEqual(ids({ kind: 'double' }), [2]);
  assert.deepEqual(ids({ part: 'Night' }), [3]);
  assert.deepEqual(ids({ seats: 'full' }), [2]);
  assert.deepEqual(ids({ seats: 'free', course: '1', status: 'active' }), [1]);
  assert.deepEqual(ids({ q: 'neha autocad' }), [4]);
  assert.deepEqual(ids({ q: 'neha', course: '1' }), []);
});

test('a full batch is never picked for an admission', () => {
  const full = b(1, { is_full: true, seats_left: 0 });
  assert.equal(batches.pickBatch([b(1), b(2)], ''), null);
  assert.equal(batches.pickBatch([b(1)], '').id, 1);
  assert.equal(batches.pickBatch([full], ''), null);
  assert.equal(batches.pickBatch([full, b(2)], '1'), null);
  assert.equal(batches.pickBatch([full, b(2)], '2').id, 2);
  assert.equal(batches.pickBatch(undefined, '2'), null);
  assert.equal(batches.seatsText(full), 'Full');
  assert.equal(batches.seatsText(b(1, { seats_left: 1 })), '1 seat free');
  assert.equal(batches.seatsText(b(1, { seats_left: 5, capacity_configured: false })), '5 seats free in batch · computers not set');
  assert.equal(batches.seatsText(b(1, { is_full: true, seats_left: 0, capacity_configured: false })), 'Full');
  assert.deepEqual(batches.groupByKind([b(1), b(2, { kind: 'double' }), b(3, { kind: 'custom' })]).map((g) => g.label), ['Single hour', 'Double hour', 'Other timing']);
});

// 19 Nov: bills and receipts open the chat for the registered number the same way the fee reminder does.
const { waLink, waNumber } = loadSource('src/lib/whatsapp.ts');

test('WhatsApp numbers follow the fee-reminder rules and open the exact chat', () => {
  assert.deepEqual(waNumber('98765 43210'), { local: '9876543210', problem: null });
  assert.deepEqual(waNumber('+91 98765 43210'), { local: '9876543210', problem: null });
  assert.deepEqual(waNumber('09876543210'), { local: '9876543210', problem: null });
  assert.equal(waNumber('').problem, 'missing');
  assert.equal(waNumber(null).problem, 'missing');
  assert.equal(waNumber('12345').problem, 'invalid');
  assert.equal(waNumber('5876543210').problem, 'invalid');
  assert.equal(waNumber('name 9876543210').problem, 'invalid');
  assert.equal(waLink('9876543210', 'Bill SB-1'), 'https://wa.me/919876543210?text=Bill%20SB-1');
});

const { admissionPrice } = loadSource('src/lib/admissionPricing.ts');
const { evenPlan, planError, rebalance, MAX_INSTALLMENTS } = loadSource('src/components/PlanEditor.tsx');
const { FeeReceiptPrint } = loadSource('src/components/PrintDocs.tsx');

test('admission pricing counts each configured subtype once and falls back to the course', () => {
  const first = { id: 1, fee: '4000.15' };
  const second = { id: 2, fee: '6000.20' };
  const blank = { id: 3, fee: null };
  assert.deepEqual(admissionPrice('7500.00', [blank]), { usesSubtypeFees: false, feePaise: 750000 });
  assert.deepEqual(admissionPrice('7500.00', [first, second, blank, first]), { usesSubtypeFees: true, feePaise: 1000035 });
  assert.deepEqual(admissionPrice('7500.00', [{ id: 4, fee: '0.00' }, blank]), { usesSubtypeFees: true, feePaise: 0 });
});

test('installment splitting and comparisons retain paise', () => {
  const rows = evenPlan(2, '2026-12-01', 7250.15);
  assert.deepEqual(rows.map((row) => row.amount), [3600, 3650.15]);
  assert.equal(planError(rows, 7250.15, '2026-11-19'), null);
  assert.equal(planError([{ due: '2026-12-01', amount: 0.1 }, { due: '2026-12-02', amount: 0.2 }], 0.3, '2026-11-19'), null);
});

test('20 Nov: typing one installment works out the ones after it', () => {
  // Fee 5000, paid 1000 today → 4000 over 3 installments; first set to 1500 → 1250 + 1250.
  let rows = evenPlan(3, '2026-12-10', 4000);
  assert.deepEqual(rows.map((r) => r.amount), [1300, 1300, 1400]);
  rows = rebalance(rows.map((r, i) => (i === 0 ? { ...r, amount: 1500, fixed: true } : r)), 4000, 0);
  assert.deepEqual(rows.map((r) => r.amount), [1500, 1250, 1250]);
  assert.equal(planError(rows, 4000, '2026-11-20'), null);
  // Then the second one by hand → only the third changes; the first stays as typed.
  rows = rebalance(rows.map((r, i) => (i === 1 ? { ...r, amount: 2000, fixed: true } : r)), 4000, 1);
  assert.deepEqual(rows.map((r) => r.amount), [1500, 2000, 500]);
  // Editing the last one, with nothing free after it, moves the difference to the free rows before it.
  let back = evenPlan(3, '2026-12-10', 4000);
  back = rebalance(back.map((r, i) => (i === 2 ? { ...r, amount: 1000, fixed: true } : r)), 4000, 2);
  assert.deepEqual(back.map((r) => r.amount), [1500, 1500, 1000]);
  // Initial payment changes to 2000 (balance 3000): rows typed by hand stay, the free one is worked out again.
  const after = rebalance(rows, 3000);
  assert.deepEqual(after.map((r) => r.amount), [1500, 2000, '']);
  assert.match(planError(after, 3000, '2026-11-20'), /more than/);
  assert.match(planError([{ due: '2026-12-10', amount: 3000 }, { due: '2027-01-10', amount: '' }], 3000, '2026-11-20'), /remove the empty installment/);
  // Nothing free to absorb a change: the plan is left as it is and the error explains it.
  const allFixed = rows.map((r) => ({ ...r, fixed: true }));
  assert.equal(rebalance(allFixed, 3500), allFixed);
  // Already adds up: nothing moves.
  assert.equal(rebalance(rows, 4000), rows);
  // Paise and odd balances keep the exact total.
  const odd = rebalance(evenPlan(3, '2026-12-10', 1000.15).map((r, i) => (i === 0 ? { ...r, amount: 333, fixed: true } : r)), 1000.15, 0);
  assert.equal(odd.reduce((t, r) => t + Math.round(Number(r.amount) * 100), 0), 100015);
});

test('a larger manual amount can draw from earlier automatic rows', () => {
  const rows = evenPlan(4, '2026-12-10', 4000);
  rows[0] = { ...rows[0], amount: 1000, fixed: true };
  rows[2] = { ...rows[2], amount: 2500, fixed: true };
  const updated = rebalance(rows, 4000, 2);
  assert.deepEqual(updated.map(({ amount }) => amount), [1000, 250, 2500, 250]);
  assert.deepEqual(updated.map(({ due }) => due), rows.map(({ due }) => due));
  assert.equal(planError(updated, 4000, '2026-11-20'), null);
});

test('a fully paid admission needs no schedule and very small balances need fewer rows', () => {
  const due = '2026-12-10';
  assert.deepEqual(evenPlan(3, due, 0), []);
  assert.match(planError(evenPlan(3, due, 0.02), 0.02, due), /fewer installments/);
  const rows = evenPlan(2, due, 0.03);
  assert.deepEqual(rows.map(({ amount }) => amount), [0.01, 0.02]);
  assert.equal(planError(rows, 0.03, due), null);
});

test('17 Dec: one to ten installments, always adding up to the balance', () => {
  const due = '2027-01-31';
  assert.equal(MAX_INSTALLMENTS, 10);
  assert.deepEqual(evenPlan(10, due, 7000).map((r) => r.amount), Array(10).fill(700)); // fee 9000, 2000 paid today
  for (const balance of [7000, 6999.93, 9000, 0.15]) {
    for (const count of [1, 5, 9, 10]) {
      const rows = evenPlan(count, due, balance);
      assert.equal(rows.length, count);
      assert.equal(rows.reduce((t, r) => t + Math.round(r.amount * 100), 0), Math.round(balance * 100));
      assert.equal(planError(rows, balance, due), null);
    }
  }
  assert.equal(planError(evenPlan(11, due, 7000), 7000, due), 'Choose 1 to 10 installments');
});

test('17 Dec: the printed receipt shows every installment and keeps the 8 boxes of shorter plans', () => {
  const { createElement } = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const html = (count) => renderToStaticMarkup(createElement(FeeReceiptPrint, { r: {
    receiptNo: 'RCP-1', issuedAt: '2026-12-17', studentName: 'Aarav Sharma', studentCode: 'UC-1', amountInWords: 'Two Thousand', amount: '2000.00',
    installments: Array.from({ length: count }, (_, i) => ({ due_date: `2027-01-${String(i + 1).padStart(2, '0')}`, amount: `${701 + i}.00` })),
    course: 'TALLY', totalCourseFee: '9000.00', paymentMode: 'Cash', balance: '7000.00', nextPaymentDate: '2027-01-01', inst: { name: 'Test' }, status: 'paid' } }));
  const boxes = (text) => text.split('"doc__box"').length - 1;
  for (const [count, shown] of [[0, 8], [3, 8], [8, 8], [9, 9], [10, 10], [12, 12]]) {
    const text = html(count);
    assert.equal(boxes(text), shown);
    assert.equal(text.includes('doc__boxes--five'), count > 8);
    for (let i = 0; i < count; i += 1) assert.ok(text.includes(String(701 + i)), `installment ${i + 1} of ${count}`);
  }
});

test('Module 07: the receipt prints both dates, marks paid installments and names the receipt it corrects', () => {
  const { createElement } = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const base = { receiptNo: 'RCP-2', issuedAt: '2026-12-22', paymentDate: '2026-12-19', studentName: 'आर्या पाटील', studentCode: 'UC-1', amountInWords: 'x', amount: '1000.00',
    course: 'TALLY', totalCourseFee: '9000.00', paymentMode: 'Cash', balance: '7000.00', nextPaymentDate: 'NIL', inst: { name: 'Test' }, status: 'paid',
    installments: [{ due_date: '2027-01-01', amount: '700.00', paid: '700.00' }, { due_date: '2027-02-01', amount: '700.00', paid: '300.00' }, { due_date: '2027-03-01', amount: '700.00', paid: '0.00' }] };
  const html = (over = {}) => renderToStaticMarkup(createElement(FeeReceiptPrint, { r: { ...base, ...over } }));
  const text = html({ replaces: 'RCP-1' });
  for (const part of ['19 Dec 2026', '22 Dec 2026', 'आर्या पाटील', 'replaces RCP-1', '(paid ₹300)']) assert.ok(text.includes(part), part);
  assert.equal(text.split('doc__tick').length - 1, 1);
  const older = html({ paymentDate: undefined, installments: base.installments.map(({ paid, ...x }) => x) }); // a receipt from before Module 07
  assert.ok(!older.includes('doc__tick') && !older.includes('replaces') && older.split('22 Dec 2026').length === 3);
});
