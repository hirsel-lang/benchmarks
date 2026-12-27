// The keynote2 pair stream from upstream's zipf.ts, laid out as keynote2-ops Pairs::write:
// every `from`, then every `to`, little-endian u32. Run with tsx from the keynote2 tree:
//   node --import tsx keynote2_pairs.mjs <keynote2 src> <accounts> <count> <out>
import { writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import { join } from 'node:path';

const [src, accounts, count, out] = process.argv.slice(2);
const { zipfSampler, pickTwoDistinct } = await import(pathToFileURL(join(src, 'core/zipf.ts')).href);
const n = Number(count);
const pick = zipfSampler(Number(accounts), 0);
const from = new Uint32Array(n);
const to = new Uint32Array(n);
for (let i = 0; i < n; i++) [from[i], to[i]] = pickTwoDistinct(pick);
writeFileSync(out, Buffer.concat([Buffer.from(from.buffer), Buffer.from(to.buffer)]));
