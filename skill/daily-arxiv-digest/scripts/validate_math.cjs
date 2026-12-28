/* Syntax validation only; not a claim about the GitHub page renderer. */
const fs = require('node:fs');
const path = require('node:path');
const roots = [process.env.DIGEST_NODE_MODULES, process.env.CODEX_PRIMARY_RUNTIME_NODE_MODULES,
  path.join(__dirname, 'node_modules')].filter(Boolean);
let katex;
try { katex = require(require.resolve('katex', {paths: roots})); }
catch (_) { process.stderr.write('KaTeX unavailable; install scripts/package.json dependencies or set DIGEST_NODE_MODULES\n'); process.exit(2); }
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const errors = [];
input.forEach((x, i) => {
  try { katex.renderToString(x.tex, {displayMode: x.display, throwOnError: true, trust: false, strict: 'error'}); }
  catch (e) { errors.push(`formula ${i + 1}: ${e.message}`); }
});
process.stdout.write(JSON.stringify({engine:'katex', version:katex.version, errors}));
process.exitCode = errors.length ? 1 : 0;
