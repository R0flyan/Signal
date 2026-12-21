import { createHash } from 'node:crypto';
import { cp, mkdir, readFile, readdir, writeFile } from 'node:fs/promises';
import { dirname, resolve, join, relative } from 'node:path';
import { stripTypeScriptTypes } from 'node:module';

const root = resolve(import.meta.dirname, '..');
const out = join(root, 'dist');
const src = join(root, 'src');
const paths = (await readdir(src, { recursive: true, withFileTypes: true }))
  .filter(entry => entry.isFile() && !/\.(?:test|d)\.ts$/.test(entry.name))
  .map(entry => relative(src, join(entry.parentPath, entry.name))).sort();
const files = await Promise.all(paths.map(async path => [path, await readFile(join(src, path))]));
const hash = createHash('sha256');
for (const [path, contents] of files) {
  hash.update(path.replaceAll('\\', '/')).update('\0').update(contents).update('\0');
}
// Give the document, stylesheet and module graph one revision per build.
const revision = `?v=${hash.digest('hex').slice(0, 12)}`;
for (const [path, contents] of files) {
  const destination = join(out, 'src', path.replace(/\.ts$/, '.js'));
  await mkdir(dirname(destination), { recursive: true });
  if (path.endsWith('.ts')) {
    const code = stripTypeScriptTypes(contents.toString('utf8'), { mode: 'strip' });
    const js = code.replace(/(from\s+['"]\.[^'"]+)\.ts(['"])/g, `$1.js${revision}$2`);
    await writeFile(destination, js);
  } else {
    await writeFile(destination, contents);
  }
}
await cp(join(root, 'public'), out, { recursive: true });
const html = (await readFile(join(root, 'index.html'), 'utf8'))
  .replace('/src/styles.css', `/src/styles.css${revision}`)
  .replace('/src/main.ts', `/src/main.js${revision}`);
await writeFile(join(out, 'index.html'), html);
console.log(`Built ${relative(root, out)}/ — static frontend, no external dependencies.`);
