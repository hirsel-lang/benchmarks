import { execFileSync } from 'node:child_process';
import type { TextCommandExecutor } from '../../runtime/command-executor.js';
import { assertLeasedContainer, type LeasedDatabase } from '../backend-reset-guard.js';
import { checkoutId } from '../checkout-state.js';
import { readOrderDataSnapshot, orderDataColumns, type OrderDataStorage } from '../order-data.js';
import { stockInterfaceError, stockQuantity } from '../stock-interface.js';

// The client runs in the leased database container. Only selected columns or a
// marker count cross back to the controller, never a command from the application.
const client = `
const {method, version, database, tables, columns, marker}=JSON.parse(require('fs').readFileSync(0,'utf8'));
if (process.env.STORE_PATH !== '/'+database) throw Error('wrong Store database');
const headers={authorization:process.env.STORE_AUTH};
if (version !== undefined) headers['if-match']=JSON.stringify(String(version));
fetch('http://127.0.0.1:6538'+process.env.STORE_PATH,{method,headers,body:JSON.stringify(tables)})
  .then(async response=>{
    if (response.status===412) return console.log('false');
    if (!response.ok) throw Error('Store request failed: '+response.status);
    const data=await response.json();
    if (method!=='GET') return console.log(JSON.stringify(data));
    if (marker) {
      function contains(value) {
        return value===marker || (!!value && typeof value==='object' && Object.values(value).some(contains));
      }
      return console.log(Object.values(data.tables).filter(rows=>rows.some(contains)).length);
    }
    if (columns) data.tables=Object.fromEntries(Object.entries(columns).filter(([name])=>Object.hasOwn(data.tables,name))
      .map(([name,fields])=>[name,fields === null ? data.tables[name] : data.tables[name].map(row=>Object.fromEntries(fields.map(field=>
        [field,field==='id'?row.id??row._id:row[field]])))]));
    console.log(JSON.stringify(data));
  }).catch(()=>process.exit(1));`;

type Target = { lease: LeasedDatabase; exec?: TextCommandExecutor };
type Row = Record<string, unknown>;
type Snapshot = { version: number; tables: Record<string, Row[]> };

function request({ lease, exec = execFileSync }: Target, method: string, args: object): unknown {
  const id = assertLeasedContainer(lease.resources.container, exec, 5000, 'Store operation');
  return JSON.parse(exec('docker', ['exec', '-i', id, 'node', '-e', client], {
    input: JSON.stringify({ database: lease.resources.database, method, ...args }),
    encoding: 'utf8', stdio: 'pipe', timeout: 60_000,
  }));
}

function read(target: Target, columns: Record<string, string[] | null>): Snapshot {
  const data = request(target, 'GET', { columns }) as Snapshot;
  if (!Number.isSafeInteger(data.version) || !data.tables || Array.isArray(data.tables))
    throw new Error('invalid Store snapshot');
  return data;
}

export function resetHirsel(target: Target) {
  const { version } = read(target, {});
  if (request(target, 'DELETE', { version }) !== true) throw new Error('Store changed during reset');
  return 'reset Hirsel Store ' + target.lease.resources.database;
}

export function prepareHirselDatabase(input: Target & { name: string; expectedName: string; wipe: boolean }) {
  if (input.name !== input.expectedName || input.name !== input.lease.resources.database)
    throw new Error('database target does not match its lease');
  if (input.wipe) resetHirsel(input);
  else read(input, {});
  return input.name;
}

export function proveHirselUse(input: Target & { marker: unknown }) {
  if (typeof input.marker !== 'string' || !input.marker) throw new Error('application marker required');
  const matches = request(input, 'GET', { marker: input.marker });
  if (typeof matches !== 'number' || !Number.isSafeInteger(matches) || matches < 0)
    throw new Error('invalid Store marker count');
  return { ok: matches > 0, verified: true, matches, reason: 'Store collections containing marker: ' + matches };
}

export function getHirselCheckoutState(input: Target & { account: string; item: string; storage?: OrderDataStorage }) {
  if (!input.storage) throw new Error('Hirsel requires the order data contract');
  const { tables } = read(input, orderDataColumns(input.storage));
  return readOrderDataSnapshot(tables, input.account, input.item, input.storage);
}

type Stock = Target & { item: string; warehouse?: string };
const columns = { item: ['id', 'name'], warehouse: ['id', 'name'], stock: ['item_id', 'warehouse_id', 'quantity'] };

function holdings({ item, warehouse }: Stock, { tables }: Snapshot) {
  const invalid = (name: string): never => { throw stockInterfaceError('invalid or ambiguous ' + name, { invalid: true }); };
  const id = (value: unknown) => {
    try { return checkoutId(value); } catch { return invalid('identifier'); }
  };
  const rows = (name: string): Row[] => {
    const table = tables[name];
    if (!Array.isArray(table)) throw stockInterfaceError('missing collection ' + name);
    return table;
  };
  const lookup = (table: 'item' | 'warehouse', name: string) => {
    const found = rows(table).filter(row => row.name === name);
    if (!found.length) throw stockInterfaceError('missing ' + table, { missingRow: table });
    if (found.length !== 1) return invalid(table);
    return id(found[0]!.id ?? found[0]!._id);
  };
  const product = lookup('item', item);
  const location = warehouse === undefined ? undefined : lookup('warehouse', warehouse);
  const seen = new Set<string>();
  const matches = rows('stock').filter(row => {
    if (id(row.item_id) !== product) return false;
    const key = id(row.warehouse_id);
    if (location !== undefined && location !== key) return false;
    if (seen.has(key) || rows('warehouse').filter(w => id(w.id ?? w._id) === key).length !== 1) return invalid('stock');
    seen.add(key);
    stockQuantity(row.quantity);
    return true;
  });
  if (!matches.length) throw stockInterfaceError('missing stock', { missingRow: 'stock' });
  return matches;
}

export function getHirselStock(input: Stock) {
  const quantity = holdings(input, read(input, columns))
    .reduce((sum, row) => stockQuantity(sum + stockQuantity(row.quantity)), 0);
  return {
    backend: 'hirsel',
    item: input.item,
    ...(input.warehouse === undefined ? {} : { warehouse: input.warehouse }),
    quantity,
  };
}

export function setHirselStock(input: Stock & { warehouse: string; quantity: number }) {
  const quantity = stockQuantity(input.quantity);
  const snapshot = read(input, { ...columns, stock: null });
  holdings(input, snapshot)[0]!.quantity = quantity;
  if (request(input, 'PUT', { version: snapshot.version, tables: { stock: snapshot.tables.stock } }) !== true)
    throw new Error('concurrent Store change during stock correction');
  return { backend: 'hirsel', item: input.item, warehouse: input.warehouse, quantity };
}
