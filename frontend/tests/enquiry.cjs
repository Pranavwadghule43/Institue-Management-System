// Module 01 (Dec 2026): UI-side enquiry rules. The API (backend/tests/test_enquiry_module_01.py) stays the authority;
// these check that the screen gives the same answer before the request is sent.
const test = require('node:test');
const assert = require('node:assert/strict');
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

const { nameError, cleanName, normalizeMobile, mobileError, otherError, NAME_ERROR } = loadSource('src/lib/validation.ts');
const { TITLES, GENDER_BY_TITLE, EDUCATION_OPTIONS, SOURCE_OPTIONS, splitOption, joinOption, optionLabel, changes } = loadSource('src/lib/enquiry.ts');

test('names: English and Marathi letters with name punctuation are accepted', () => {
  for (const n of ['Aarav Sharma', 'आर्या पाटील', 'ज्ञानेश्वर देशमुख', "Mary-Ann D'Souza", 'O’Neil', 'Dr. Ravi Kumar', 'श्री. सुर्‍या']) {
    assert.equal(nameError(n), '', n);
  }
  assert.equal(cleanName('  Ravi   Kumar '), 'Ravi Kumar');
});

test('names: digits, emoji, symbols and blanks are refused with a clear message', () => {
  for (const n of ['Rahul1', 'R@hul', 'Riya 😀', '१२३ पाटील', '...', '<b>X</b>', 'Ra_hul']) assert.equal(nameError(n), NAME_ERROR, n);
  assert.equal(nameError('   '), 'Enter the student name');
  assert.match(nameError('A'.repeat(161)), /at most 160/);
});

test('mobile numbers: 10 Indian digits, spaces and +91 ignored; parent number optional', () => {
  assert.equal(normalizeMobile('+91 98765 43210'), '9876543210');
  assert.equal(normalizeMobile('98765-43210'), '9876543210');
  assert.equal(normalizeMobile('5876543210'), null);
  assert.equal(normalizeMobile('12345'), null);
  assert.equal(mobileError('', true), 'Enter the mobile number');
  assert.equal(mobileError('', false), '');
  assert.match(mobileError('98765', false), /valid 10-digit/);
});

test('title sets gender: Mr. male, Mrs. and Miss female', () => {
  assert.deepEqual(TITLES, ['Mr.', 'Mrs.', 'Miss']);
  assert.deepEqual(TITLES.map((t) => GENDER_BY_TITLE[t]), ['Male', 'Female', 'Female']);
});

test('dropdown lists match the client document, with Other last', () => {
  assert.equal(EDUCATION_OPTIONS.length, 14);
  assert.equal(EDUCATION_OPTIONS[0], '5th Std.');
  assert.equal(EDUCATION_OPTIONS.at(-1), 'Other');
  assert.equal(SOURCE_OPTIONS.length, 13);
  assert.deepEqual(SOURCE_OPTIONS.slice(-2), ['X (Twitter)', 'Other']);
});

test('custom Other values: round trip, historical values shown as Other', () => {
  assert.deepEqual(splitOption('SSC', EDUCATION_OPTIONS), { choice: 'SSC', custom: '' });
  assert.deepEqual(splitOption('B.Sc. (CS)', EDUCATION_OPTIONS), { choice: 'Other', custom: 'B.Sc. (CS)' });
  assert.deepEqual(splitOption('Walk-in from road', SOURCE_OPTIONS), { choice: 'Other', custom: 'Walk-in from road' });
  assert.deepEqual(splitOption(null, SOURCE_OPTIONS), { choice: '', custom: '' });
  assert.equal(joinOption('Other', '  Local   fair '), 'Local fair');
  assert.equal(joinOption('Other', '   '), null);
  assert.equal(joinOption('Friends', 'ignored'), 'Friends');
  assert.equal(optionLabel('Walk-in', SOURCE_OPTIONS), 'Other: Walk-in');
  assert.equal(optionLabel(null, SOURCE_OPTIONS), '—');
  assert.equal(otherError('', 'enquiry source', 160), 'Type the enquiry source');
  assert.match(otherError('other', 'enquiry source', 160), /instead of "Other"/);
  assert.match(otherError('=cmd|x', 'enquiry source', 160), /letters, digits/);
});

test('edit sends only changed fields, so older values are never re-validated', () => {
  const before = { student_name: 'Legacy Name 2', mobile: '9876543210', remark: null, course_id: 1, course_subtype_ids: [3] };
  assert.deepEqual(changes(before, { ...before, remark: 'Called' }), { remark: 'Called' });
  assert.deepEqual(changes(before, { ...before, course_id: 2, course_subtype_ids: [] }), { course_id: 2, course_subtype_ids: [] });
  assert.deepEqual(changes(before, { ...before }), {});
});
