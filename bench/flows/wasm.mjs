// Adapt the compute ABI loop in crates/hirsel-core-driver/examples/wasm_compute/bench.mjs.
// Each trial is a new process. The engine compiles the module's functions on their first call,
// so a trial reports its first instance apart from the next one.
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { performance } from 'node:perf_hooks';

const key = 0x5a5a5a5a5a5a5a5an;
function identity({ memory, hc_control, hc_begin, hc_run, hc_release }, word) {
  const offset = hc_control();
  if (hc_begin(0, 8, 1048576n, 0xffffffffffffffffn, key, key) !== 0) throw Error('hc_begin');
  const input = new Uint32Array(memory.buffer, offset, 8)[2];
  new DataView(memory.buffer, input, 8).setBigUint64(0, word, true);
  if (hc_run() !== 0) throw Error('hc_run');
  const record = new Uint32Array(memory.buffer, offset, 8);
  if (record[5] !== 8 || new DataView(memory.buffer, record[4], 8).getBigUint64(0, true) !== word) {
    throw Error('wrong scalar identity result');
  }
  if (hc_release() !== 0) throw Error('hc_release');
}

const [, script, wasm, mode] = process.argv;
if (mode === '--check') {
  const instance = new WebAssembly.Instance(new WebAssembly.Module(readFileSync(wasm)));
  const words = [42, 43];
  for (const word of words) identity(instance.exports, BigInt(word));
  console.log(JSON.stringify(words));
} else if (mode === '--trial') {
  const module = new WebAssembly.Module(readFileSync(wasm));
  const start = performance.now();
  identity(new WebAssembly.Instance(module).exports, 41n);
  const first = performance.now();
  const instance = new WebAssembly.Instance(module);
  identity(instance.exports, 42n);
  const fresh = performance.now();
  identity(instance.exports, 43n);
  const reused = performance.now();
  console.log(JSON.stringify({ first_ms: first - start, fresh_ms: fresh - first, reused_ms: reused - fresh }));
} else {
  const count = Number(mode);
  if (!Number.isSafeInteger(count) || count < 1 || count > 1000) throw Error('invalid Wasm trial count');
  const samples = [];
  for (let i = 0; i < count; i++) {
    samples.push(JSON.parse(execFileSync(process.execPath, [script, wasm, '--trial'], { encoding: 'utf8' })));
  }
  console.log(JSON.stringify(samples));
}
