import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { copyFileSync, mkdirSync, rmSync, statSync } from 'node:fs';
import { build } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { viteSingleFile } from 'vite-plugin-singlefile';

const __dirname = dirname(fileURLToPath(import.meta.url));
const rootDir = resolve(__dirname, '..');
const tempOutDir = resolve(rootDir, '.tmp-build');
const outHtml = resolve(rootDir, '..', 'ui', 'panel.html');

try {
  await build({
    root: rootDir,
    configFile: false,
    plugins: [react(), tailwindcss(), viteSingleFile()],
    build: {
      outDir: tempOutDir,
      emptyOutDir: true,
      assetsInlineLimit: 100000000,
      cssCodeSplit: false,
      rollupOptions: {
        input: resolve(rootDir, 'index.html'),
      },
    },
  });

  mkdirSync(dirname(outHtml), { recursive: true });
  copyFileSync(resolve(tempOutDir, 'index.html'), outHtml);
  const sizeKb = (statSync(outHtml).size / 1024).toFixed(1);
  console.log(`\n[turnout-ui] Built single-file panel: ${outHtml} (${sizeKb} KB)`);
} finally {
  rmSync(tempOutDir, { recursive: true, force: true });
}
