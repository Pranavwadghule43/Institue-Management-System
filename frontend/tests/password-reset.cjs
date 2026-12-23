const test = require('node:test');
const assert = require('node:assert/strict');
const Module = require('node:module');
const path = require('node:path');
const fs = require('node:fs');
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

const { resetTokenFrom, newPasswordIssue, cleanIdentifier, MIN_PASSWORD_LENGTH } = loadSource('src/lib/passwordReset.ts');

test('21 Dec: the reset token is read from the link and damaged links give none', () => {
  const t = 'Ab3_-'.repeat(9);
  assert.equal(resetTokenFrom(`?token=${t}`), t);
  assert.equal(resetTokenFrom(''), '');
  assert.equal(resetTokenFrom('?token=short'), '');
  assert.equal(resetTokenFrom('?token=has%20space%20inside-and-long-enough'), '');
  assert.equal(resetTokenFrom(`?token=${t}<script>`), '');
});

test('21 Dec: the new password must be long, varied and typed twice the same', () => {
  assert.equal(MIN_PASSWORD_LENGTH, 10);
  assert.match(newPasswordIssue('short', 'short'), /at least 10/);
  assert.match(newPasswordIssue('aaaaabbbbb', 'aaaaabbbbb'), /mix/);
  assert.match(newPasswordIssue('Fresh-chief-2026', 'Fresh-chief-2027'), /match/);
  assert.equal(newPasswordIssue('Fresh-chief-2026', 'Fresh-chief-2026'), null);
});

test('21 Dec: the username or email is sent tidied', () => {
  assert.equal(cleanIdentifier('  Admin  '), 'Admin');
  assert.equal(cleanIdentifier(' a  b '), 'a b');
});

test('21 Dec: the recovery-key screens are gone from the app', () => {
  assert.equal(fs.existsSync(path.join(process.cwd(), 'src/components/RecoveryKey.tsx')), false);
  for (const file of ['src/App.tsx', 'src/pages/Login.tsx', 'src/pages/SecuritySetup.tsx', 'src/app/AppShell.tsx', 'src/app/AppContext.tsx', 'src/pages/Admin.tsx', 'src/api/types.ts']) {
    const text = fs.readFileSync(path.join(process.cwd(), file), 'utf8');
    assert.ok(!/recovery[ _-]?key|\/auth\/recover/i.test(text), `${file} still mentions the recovery key`);
  }
  const app = fs.readFileSync(path.join(process.cwd(), 'src/App.tsx'), 'utf8');
  for (const route of ['/forgot-password', '/forgot-password/sent', '/reset-password']) assert.ok(app.includes(`"${route}"`), route);
});
