// Unit and component tests without extra dependencies: esbuild bundles every
// src/**/*.test.ts(x) for Node, then the built-in `node --test` runner executes them.
// Components are rendered with react-dom/server (static markup) and inspected as HTML.
import { build } from 'esbuild';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const out = path.join(root, '.test-build');
const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap((e) =>
  e.isDirectory() ? walk(path.join(d, e.name)) : [path.join(d, e.name)]);
const tests = walk(path.join(root, 'src')).filter((f) => /\.test\.tsx?$/.test(f));
fs.rmSync(out, { recursive: true, force: true });
await build({ entryPoints: tests, outdir: out, bundle: true, platform: 'node', format: 'esm', target: 'node22',
  jsx: 'automatic', outExtension: { '.js': '.mjs' }, logLevel: 'warning', packages: 'external',
  define: { 'process.env.NODE_ENV': '"test"' } });
const files = walk(out).filter((f) => f.endsWith('.mjs'));
const run = spawnSync(process.execPath, ['--test', ...files], { stdio: 'inherit' });
process.exit(run.status ?? 1);
