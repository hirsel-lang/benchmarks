const { readFileSync } = require('node:fs');
const { createRequire } = require('node:module');
const { join } = require('node:path');
const [tree, ...paths] = process.argv.slice(2);
const hdr = createRequire(join(tree, 'package.json'))('hdr-histogram-js');
const docs = paths.map(path => JSON.parse(readFileSync(path)));

function mergeHistograms(encodedList) {
  const present = encodedList.filter(Boolean);
  if (!present.length) return null;
  const decoded = present.map(b64 => hdr.decodeFromCompressedBase64(b64));
  const [first, ...rest] = decoded;
  for (const h of rest) first.add(h);
  const count = first.totalCount;
  return {
    samples: count,
    p50_ms: count ? first.getValueAtPercentile(50) / 1000 : 0,
    p95_ms: count ? first.getValueAtPercentile(95) / 1000 : 0,
    p99_ms: count ? first.getValueAtPercentile(99) / 1000 : 0,
    p999_ms: count ? first.getValueAtPercentile(99.9) / 1000 : 0,
    max_ms: count ? first.maxValue / 1000 : 0,
    mean_ms: count ? first.mean / 1000 : 0,
  };
}

const main = mergeHistograms(docs.map(doc => doc.result?.hdr_base64));
const out = main ?? {
  samples: 0, p50_ms: 0, p95_ms: 0, p99_ms: 0, p999_ms: 0, max_ms: 0, mean_ms: 0,
};

const stageNames = new Set();
for (const doc of docs) {
  for (const key of Object.keys(doc.result?.stage_histograms ?? {})) {
    stageNames.add(key);
  }
}
if (stageNames.size) {
  const stages = {};
  for (const name of [...stageNames].sort()) {
    const merged = mergeHistograms(docs.map(doc => doc.result?.stage_histograms?.[name]));
    if (merged) stages[name] = merged;
  }
  out.stages = stages;
}

console.log(JSON.stringify(out));
