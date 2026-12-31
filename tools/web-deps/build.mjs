// From this directory: npm ci --ignore-scripts && node build.mjs
import { build } from 'esbuild';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
const base = dirname(fileURLToPath(import.meta.url));
const local = resolve(base, 'node_modules');
const out = resolve(base, '../../frontend/vendor');
const read = path => readFile(resolve(local, path), 'utf8');
await mkdir(out, { recursive: true });
await build({
  entryPoints: [resolve(local, '@novnc/novnc/core/rfb.js')],
  outfile: resolve(out, 'novnc.js'), platform:'browser', format:'esm',
  bundle:true, target:'es2022', minify:true, legalComments:'inline',
  banner:{js:'/*! noVNC 1.7.0, MPL-2.0. Unmodified upstream sources and notices in notices.txt */'}
});
const chart = (await read('chart.js/dist/chart.umd.js')).replace(/^\/\/# sourceMappingURL=.*$/m,'');
await writeFile(resolve(out, 'chart.js'),chart);
const files = ['@novnc/novnc/LICENSE.txt','@novnc/novnc/AUTHORS',
  '@novnc/novnc/docs/LICENSE.MPL-2.0','@novnc/novnc/docs/LICENSE.BSD-2-Clause',
  '@novnc/novnc/docs/LICENSE.BSD-3-Clause','@novnc/novnc/vendor/pako/LICENSE',
  'chart.js/LICENSE.md','@kurkle/color/LICENSE.md'];
const notices = ['noVNC 1.7.0 source: https://registry.npmjs.org/@novnc/novnc/-/novnc-1.7.0.tgz',
  'Chart.js 4.4.7 source: https://registry.npmjs.org/chart.js/-/chart.js-4.4.7.tgz'];
for (const path of files) notices.push(path, (await read(path)).trimEnd());
await writeFile(resolve(out, 'notices.txt'), notices.join('\n\n')+'\n');
