const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
const moduleDir = path.join(__dirname, 'node_modules');
const { createWorker } = require(path.join(moduleDir, 'tesseract.js'));
async function main() {
  const local = path.join(root, '.audit-cache', 'tessdata');
  fs.mkdirSync(local, { recursive: true });
  for (const lang of ['rus', 'eng']) {
    const name = lang + '.traineddata.gz';
    const target = path.join(local, name);
    if (!fs.existsSync(target)) {
      try {
        const source = path.join(moduleDir, '@tesseract.js-data', lang, '4.0.0_best_int', name);
        fs.symlinkSync(path.relative(local, source), target);
      } catch (e) { if (e.code !== 'EEXIST') throw e; }
    }
  }
  const bytes = fs.readFileSync(0);
  const w = await createWorker('rus+eng', 1, {langPath: local, cacheMethod: 'none'});
  try {
    const { data } = await w.recognize(bytes, {}, {blocks: true});
    const lines = (data.blocks || []).flatMap(b => b.paragraphs.flatMap(p => p.lines))
      .map(l => ({text: l.text.trim(), bbox: l.bbox, score: l.confidence / 100}));
    process.stdout.write(JSON.stringify(lines));
  } finally { await w.terminate(); }
}
main().catch(e => { process.stderr.write(e.message); process.exitCode = 1; });
