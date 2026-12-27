import { Session } from 'node:inspector/promises';
import { writeFile } from 'node:fs/promises';
import { getHeapStatistics } from 'node:v8';

export async function startCpuProfile() {
  const session = new Session();
  session.connect();
  await session.post('Profiler.enable');
  await session.post('Profiler.setSamplingInterval', { interval: 250 });
  await session.post('Profiler.start');
  return async () => {
    const { profile } = await session.post('Profiler.stop');
    session.disconnect();
    return profile;
  };
}

export async function measureAllocations(work) {
  const session = new Session();
  session.connect();
  // A one-byte interval admits virtually every V8 heap object. Keep this pass
  // short because V8 retains entries even after their objects are collected.
  await session.post('HeapProfiler.startSampling', {
    samplingInterval: 1,
    includeObjectsCollectedByMajorGC: true,
    includeObjectsCollectedByMinorGC: true,
  });
  const before = getHeapStatistics();
  try {
    const { launched } = await work();
    const { profile } = await session.post('HeapProfiler.stopSampling');
    const after = getHeapStatistics();
    return {
      profile,
      allocation_pass_calls: launched,
      sampled_objects: profile.samples.length,
      v8_allocations_per_call_est: profile.samples.length / launched,
      v8_allocated_bytes_per_call_est: profile.samples.reduce((sum, s) => sum + s.size, 0) / launched,
      retained_heap_delta_bytes: after.used_heap_size - before.used_heap_size,
      external_memory_delta_bytes: after.external_memory - before.external_memory,
    };
  } finally {
    session.disconnect();
  }
}

export async function saveProfiles(file, cpu, allocation, calls) {
  const { profile: heap, ...stats } = allocation;
  await writeFile(file, JSON.stringify({ cpu, heap }));

  const nodes = new Map(cpu.nodes.map(node => [node.id, node.callFrame]));
  const self = new Map();
  for (const [i, id] of cpu.samples.entries()) {
    const frame = nodes.get(id);
    const fn = frame.functionName || '(anonymous)';
    const file = frame.url.split('/').at(-1);
    const key = file ? `${fn} (${file}:${frame.lineNumber + 1})` : fn;
    self.set(key, (self.get(key) ?? 0) + cpu.timeDeltas[i]);
  }
  return {
    ...stats,
    sampled_self_us_per_call: [...self].sort((a, b) => b[1] - a[1]).slice(0, 35)
      .map(([frame, us]) => ({ frame, us_per_call: us / calls })),
    profile: file,
  };
}
