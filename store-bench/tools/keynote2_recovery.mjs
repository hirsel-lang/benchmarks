// Print whether the emitted SDK sends keynote2's transfer once (transact_unrecovered).
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const sdk = process.argv[2];
const load = (name) => import(pathToFileURL(join(sdk, name)).href);
const [{ want }, { unrecovered }] = await Promise.all([load('main/entries.js'), load('client/lanes.js')]);
const name = (w) => new TextDecoder().decode(w.identity);
const transfer = want.filter((w) => name(w).includes('/main/transfer('));
if (transfer.length !== 1) throw new Error(`expected one transfer Want, found ${transfer.length}`);
console.log(JSON.stringify({ transfer_unrecovered: unrecovered(transfer[0]) }));
