import { createHash } from "node:crypto";
import { writeFileSync } from "node:fs";

const [platform, target, phase, out] = process.argv.slice(2);
const adapter = (await import(`./${platform}.mjs`)).default;
const client = await adapter.init({ target });
const evidence = [];
for (let actor = 0; actor < 2; actor++) {
  const key = `recovery-${actor}`;
  const session = await adapter.open(client, key);
  for (let row = 0; row < 16; row++) {
    const expected = createHash("sha256").update(`${key}:${row}`).digest("hex");
    if (phase === "write") {
      const start = process.hrtime.bigint();
      await adapter.write(session, row, expected);
      evidence.push({ key, row, acknowledged: expected, ack_ns: Number(process.hrtime.bigint() - start) });
    } else {
      const recovered = await adapter.read(session, row);
      evidence.push({ key, row, expected, recovered });
    }
  }
}
writeFileSync(out, JSON.stringify(evidence) + "\n");
process.exit(evidence.some((row) => "recovered" in row && row.expected !== row.recovered) ? 1 : 0);
