// Module 03 (Dec 2026): admission form rules. The API (backend/tests/test_admission_module_03.py) stays the authority.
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
const A = loadSource('src/lib/admission.ts');
const { photoProblem, PHOTO_MAX_MB } = loadSource('src/lib/picture.ts');
const TODAY = '2026-12-16';
const enquiry = { title: 'Miss', student_name: 'आर्या पाटील', gender: 'Female', mobile: '9876543210', parent_mobile: '9822000001', education_qualification: 'ITI (नाशिक)', address: '12 Civil Lines' };
const ready = (over = {}) => ({ ...A.EMPTY_STUDENT, ...A.fromEnquiry(enquiry), dob: '2005-04-10', ...over });

test('enquiry data fills the form; only what it does not know is missing', () => {
  const f = { ...A.EMPTY_STUDENT, ...A.fromEnquiry(enquiry) };
  assert.deepEqual([f.title, f.gender, f.phone, f.parent, f.education, f.educationOther], ['Miss', 'Female', '9876543210', '9822000001', 'Other', 'ITI (नाशिक)']);
  assert.deepEqual(Object.keys(A.studentErrors(f, TODAY)), ['dob']);
  const old = A.fromEnquiry({ ...enquiry, title: null, gender: null, parent_mobile: null, education_qualification: null, address: null });
  assert.equal(old.gender, ''); // never guessed
  assert.deepEqual(Object.keys(A.studentErrors({ ...A.EMPTY_STUDENT, ...old }, TODAY)).sort(), ['address', 'dob', 'gender']);
});

test('title and gender stay in step', () => {
  assert.equal(A.withTitle(ready(), 'Mr.').gender, 'Male');
  assert.equal(A.withTitle(ready(), '').gender, 'Female');
  assert.equal(A.withGender(ready(), 'Male').title, '');
  assert.equal(A.withGender(ready(), 'Female').title, 'Miss');
});

test('wrong values are explained, the three numbers are checked separately', () => {
  const keys = (over) => Object.keys(A.studentErrors(ready(over), TODAY));
  assert.deepEqual(keys({}), []);
  assert.deepEqual(keys({ name: 'Rahul1' }), ['name']);
  assert.deepEqual(keys({ name: 'Al' }), ['name']);
  assert.deepEqual(keys({ dob: TODAY }), ['dob']);
  assert.deepEqual(keys({ phone: '12345' }), ['phone']);
  assert.deepEqual(keys({ parent: '12345' }), ['parent']);
  assert.deepEqual(keys({ parent: '' }), []);
  assert.deepEqual(keys({ sameWa: false, whatsapp: '' }), ['whatsapp']);
  assert.deepEqual(keys({ education: 'Other', educationOther: '' }), ['education']);
});

test('what is sent: cleaned text, empty values as null, no guardian, email or first due date', () => {
  const b = A.studentBody(ready({ name: '  आर्या   पाटील ', phone: '98765 43210', parent: '', sameWa: false, whatsapp: '91 91234 56789', education: 'SSC' }));
  assert.deepEqual(b, { full_name: 'आर्या पाटील', title: 'Miss', gender: 'Female', dob: '2005-04-10', mobile: '9876543210', parent_mobile: null,
    whatsapp_number: '9123456789', address: '12 Civil Lines', education_qualification: 'SSC' });
  assert.equal(A.studentBody(ready()).whatsapp_number, null);
});

test('suggested dates: one month after admission, month ends respected; the others follow the first date', () => {
  assert.equal(A.suggestedFirstDue(new Date(2026, 11, 16)), '2027-01-16');
  assert.equal(A.suggestedFirstDue(new Date(2027, 0, 31)), '2027-02-28');
  const rows = [{ due: '2027-01-31', amount: 10, fixed: true }, { due: 'x', amount: 20 }, { due: 'y', amount: 30 }];
  assert.deepEqual(A.followFirstDate(rows).map((r) => r.due), ['2027-01-31', '2027-02-28', '2027-03-31']);
  assert.deepEqual(A.followFirstDate(rows).map((r) => r.amount), [10, 20, 30]);
  assert.deepEqual(A.followFirstDate([{ due: '' }, { due: 'x' }]), [{ due: '' }, { due: 'x' }]);
});

test('course notice: same, changed, or not active any more', () => {
  const asked = { id: 1, name: 'DCA' };
  assert.equal(A.courseNotice(asked, '1', [1, 2]), 'none');
  assert.equal(A.courseNotice(asked, '2', [1, 2]), 'changed');
  assert.equal(A.courseNotice(asked, '1', [2]), 'inactive');
  assert.equal(A.courseNotice(asked, '2', [2]), 'changed');
  assert.equal(A.courseNotice(null, '2', [2]), 'none');
  assert.equal(A.courseNotice(asked, '1', undefined), 'none');
});

test('photo: type and size are checked before it is opened', () => {
  for (const type of ['image/jpeg', 'image/png', 'image/webp']) assert.equal(photoProblem({ type, size: 1000 }), '');
  for (const type of ['image/gif', 'image/svg+xml', 'application/pdf', '']) assert.match(photoProblem({ type, size: 1000 }), /JPG, PNG or WebP/);
  assert.match(photoProblem({ type: 'image/jpeg', size: PHOTO_MAX_MB * 1024 * 1024 + 1 }), /smaller than/);
});
