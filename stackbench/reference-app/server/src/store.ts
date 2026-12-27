import crypto from "node:crypto";

export type Row = Record<string, any>;

export interface StoreSnapshot {
  version: number;
  tables: Record<string, Row[]>;
}

export interface StoreSession {
  tables: Record<string, Row[]>;
  dirty: Set<string>;
}

let storeEndpoint = "";
let storeAuthHeader = "";
let idCounter = Math.floor(Math.random() * 0xffffff);
let txTail: Promise<unknown> = Promise.resolve();

export function newId(): string {
  const seconds = Math.floor(Date.now() / 1000).toString(16).padStart(8, "0");
  const random = crypto.randomBytes(5).toString("hex");
  idCounter = (idCounter + 1) & 0xffffff;
  return `${seconds}${random}${idCounter.toString(16).padStart(6, "0")}`;
}

export function isValidId(value: unknown): value is string {
  return typeof value === "string" && /^[a-f0-9]{24}$/i.test(value);
}

export function normalizeId(value: unknown): string | null {
  return isValidId(value) ? value.toLowerCase() : null;
}

export async function connectStore(databaseUrl: string): Promise<void> {
  const parsed = new URL(databaseUrl);
  const user = decodeURIComponent(parsed.username);
  const password = decodeURIComponent(parsed.password);
  storeAuthHeader = "Basic " + Buffer.from(`${user}:${password}`).toString("base64");
  parsed.username = "";
  parsed.password = "";
  storeEndpoint = parsed.toString();
  await fetchSnapshot();
}

export async function fetchSnapshot(): Promise<StoreSnapshot> {
  if (!storeEndpoint) throw new Error("Hirsel Store is not connected");
  const response = await fetch(storeEndpoint, {
    method: "GET",
    headers: { authorization: storeAuthHeader },
  });
  if (!response.ok) throw new Error(`Hirsel Store GET failed: ${response.status}`);
  const data = (await response.json()) as StoreSnapshot;
  if (!Number.isSafeInteger(data.version) || !data.tables || Array.isArray(data.tables)) {
    throw new Error("Invalid Hirsel Store snapshot");
  }
  return data;
}

async function commitTables(version: number, tables: Record<string, Row[]>): Promise<boolean> {
  const response = await fetch(storeEndpoint, {
    method: "PUT",
    headers: {
      authorization: storeAuthHeader,
      "if-match": JSON.stringify(String(version)),
      "content-type": "application/json",
    },
    body: JSON.stringify(tables),
  });
  if (response.status === 412) return false;
  if (!response.ok) throw new Error(`Hirsel Store PUT failed: ${response.status}`);
  return true;
}

function projectOrderTables(session: StoreSession): void {
  if (session.dirty.has("users")) {
    const users = session.tables.users ?? [];
    session.tables.order_account = users.map(u => ({
      id: String(u.id),
      username: String(u.username),
    }));
    session.dirty.add("order_account");
  }
  if (session.dirty.has("carts")) {
    const carts = session.tables.carts ?? [];
    const cartRows: Row[] = [];
    const reservationRows: Row[] = [];
    for (const cart of carts) {
      const accountId = String(cart.userId);
      for (const line of cart.items ?? []) {
        cartRows.push({
          account_id: accountId,
          item_id: String(line.itemId),
          quantity: Number(line.quantity),
        });
        for (const warehouseId of line.reservedWarehouseIds ?? []) {
          reservationRows.push({
            account_id: accountId,
            item_id: String(line.itemId),
            warehouse_id: String(warehouseId),
            quantity: 1,
          });
        }
      }
    }
    session.tables.order_cart = cartRows;
    session.tables.order_reservation = reservationRows;
    session.dirty.add("order_cart");
    session.dirty.add("order_reservation");
  }
  if (session.dirty.has("orders")) {
    const orders = session.tables.orders ?? [];
    const headers: Row[] = [];
    const lines: Row[] = [];
    const allocations: Row[] = [];
    for (const order of orders) {
      const orderId = String(order.id);
      headers.push({
        id: orderId,
        account_id: String(order.userId),
        total: Number(order.total),
        status: String(order.status),
        refunded: order.status === "cancelled" ? Number(order.total) : Number(order.refundTotal ?? 0),
      });
      const items = order.items ?? [];
      for (let lineIndex = 0; lineIndex < items.length; lineIndex += 1) {
        const line = items[lineIndex];
        const lineId = `${orderId}:${lineIndex}`;
        lines.push({
          id: lineId,
          order_id: orderId,
          item_id: String(line.itemId),
          quantity: Number(line.quantity),
          unit_price: Number(line.price),
        });
        for (const alloc of line.allocations ?? []) {
          allocations.push({
            order_line_id: lineId,
            warehouse_id: String(alloc.warehouseId),
            quantity: Number(alloc.quantity),
          });
        }
      }
    }
    session.tables.order_header = headers;
    session.tables.order_line = lines;
    session.tables.order_allocation = allocations;
    session.dirty.add("order_header");
    session.dirty.add("order_line");
    session.dirty.add("order_allocation");
  }
}

const CONTRACT_TABLES = [
  "item",
  "warehouse",
  "stock",
  "order_account",
  "order_cart",
  "order_reservation",
  "order_header",
  "order_line",
  "order_allocation",
] as const;

export async function initializeOrderData(): Promise<void> {
  await runTransaction(async session => {
    for (const name of CONTRACT_TABLES) {
      if (!Array.isArray(session.tables[name])) {
        session.tables[name] = [];
        session.dirty.add(name);
      }
    }
    // Re-project in case seeded users/carts/orders already exist.
    if (Array.isArray(session.tables.users)) session.dirty.add("users");
    if (Array.isArray(session.tables.carts)) session.dirty.add("carts");
    if (Array.isArray(session.tables.orders)) session.dirty.add("orders");
  });
}

function enqueue<T>(work: () => Promise<T>): Promise<T> {
  const next = txTail.then(work, work);
  txTail = next.then(() => undefined, () => undefined);
  return next;
}

export function runTransaction<T>(fn: (session: StoreSession) => Promise<T> | T): Promise<T> {
  return enqueue(async () => {
    for (let attempt = 0; attempt < 64; attempt += 1) {
      const snapshot = await fetchSnapshot();
      const session: StoreSession = {
        tables: structuredClone(snapshot.tables),
        dirty: new Set(),
      };
      const result = await fn(session);
      if (session.dirty.size === 0) return result;
      projectOrderTables(session);
      const payload: Record<string, Row[]> = {};
      for (const name of session.dirty) payload[name] = session.tables[name] ?? [];
      if (await commitTables(snapshot.version, payload)) return result;
      await new Promise(resolve => setTimeout(resolve, Math.min(50, 2 + attempt * 2)));
    }
    throw new Error("Hirsel Store transaction failed after repeated CAS conflicts");
  });
}

// ---------------------------------------------------------------------------
// Document model layer over Hirsel Store tables
// ---------------------------------------------------------------------------

function normalizeKey(key: string): string {
  return key === "_id" ? "id" : key;
}

function isPlainObject(value: unknown): value is Record<string, any> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value) && !(value instanceof Date);
}

function comparable(value: unknown): unknown {
  if (value instanceof Date) return value.getTime();
  if (typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/.test(value)) {
    const parsed = Date.parse(value);
    if (!Number.isNaN(parsed)) return parsed;
  }
  return value;
}

function valuesEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (a === null || a === undefined || b === null || b === undefined) return a === b;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, idx) => valuesEqual(item, b[idx]));
  }
  return comparable(a) === comparable(b);
}

function getPath(obj: any, path: string): unknown {
  const parts = path.split(".").map(normalizeKey);
  let cur: any = obj;
  for (const part of parts) {
    if (cur === null || cur === undefined) return undefined;
    cur = cur[part];
  }
  return cur;
}

function matchCondition(actual: unknown, condition: unknown): boolean {
  if (isPlainObject(condition)) {
    const ops = Object.keys(condition);
    if (ops.length > 0 && ops.every(k => k.startsWith("$"))) {
      for (const [op, expected] of Object.entries(condition)) {
        if (op === "$ne") {
          if (valuesEqual(actual, expected)) return false;
        } else if (op === "$gte") {
          const left = comparable(actual);
          const right = comparable(expected);
          if (typeof left !== "number" || typeof right !== "number" || !(left >= right)) return false;
        } else if (op === "$lte") {
          const left = comparable(actual);
          const right = comparable(expected);
          if (typeof left !== "number" || typeof right !== "number" || !(left <= right)) return false;
        } else if (op === "$lt") {
          const left = comparable(actual);
          const right = comparable(expected);
          if (typeof left !== "number" || typeof right !== "number" || !(left < right)) return false;
        } else if (op === "$gt") {
          const left = comparable(actual);
          const right = comparable(expected);
          if (typeof left !== "number" || typeof right !== "number" || !(left > right)) return false;
        } else if (op === "$in") {
          if (!Array.isArray(expected) || !expected.some(item => valuesEqual(actual, item))) return false;
        } else if (op === "$exists") {
          const exists = actual !== undefined;
          if (Boolean(expected) !== exists) return false;
        } else {
          throw new Error(`Unsupported query operator: ${op}`);
        }
      }
      return true;
    }
  }
  return valuesEqual(actual, condition);
}

function matchFilter(doc: Row, filter: Row | undefined): { matched: boolean; indexes: Record<string, number> } {
  const indexes: Record<string, number> = {};
  if (!filter || Object.keys(filter).length === 0) return { matched: true, indexes };

  for (const [rawKey, expected] of Object.entries(filter)) {
    if (rawKey === "$or") {
      const branches = expected as Row[];
      if (!branches.some(branch => matchFilter(doc, branch).matched)) return { matched: false, indexes };
      continue;
    }
    if (rawKey === "$expr") {
      const expr = expected as Row;
      if (expr.$lt && Array.isArray(expr.$lt)) {
        const [aRef, bRef] = expr.$lt;
        const aVal = typeof aRef === "string" && aRef.startsWith("$") ? getPath(doc, aRef.slice(1)) : aRef;
        const bVal = typeof bRef === "string" && bRef.startsWith("$") ? getPath(doc, bRef.slice(1)) : bRef;
        if (!(Number(aVal) < Number(bVal))) return { matched: false, indexes };
        continue;
      }
      throw new Error("Unsupported $expr operator");
    }

    const key = normalizeKey(rawKey);
    if (isPlainObject(expected) && "$elemMatch" in expected) {
      const arr = getPath(doc, key);
      if (!Array.isArray(arr)) return { matched: false, indexes };
      const idx = arr.findIndex(el => isPlainObject(el) && matchFilter(el, expected.$elemMatch).matched);
      if (idx === -1) return { matched: false, indexes };
      indexes[key] = idx;
      continue;
    }

    if (key.includes(".")) {
      const [head, ...rest] = key.split(".");
      const tail = rest.join(".");
      const container = doc[head];
      if (Array.isArray(container)) {
        if (/^\d+$/.test(rest[0])) {
          const idx = Number(rest[0]);
          const target = rest.length === 1 ? container[idx] : getPath(container[idx], rest.slice(1).join("."));
          if (!matchCondition(target, expected)) return { matched: false, indexes };
          continue;
        }
        // Negative operator ($ne) on an array path means NO element matches the negated value.
        if (isPlainObject(expected) && Object.keys(expected).length === 1 && "$ne" in expected) {
          if (container.some(el => valuesEqual(getPath(el, tail), expected.$ne))) return { matched: false, indexes };
          continue;
        }
        const idx = container.findIndex(el => matchCondition(getPath(el, tail), expected));
        if (idx === -1) return { matched: false, indexes };
        indexes[head] = idx;
        continue;
      }
      if (!matchCondition(getPath(doc, key), expected)) return { matched: false, indexes };
      continue;
    }

    if (!matchCondition(doc[key], expected)) return { matched: false, indexes };
  }
  return { matched: true, indexes };
}

function serializeValue(value: unknown): any {
  if (value instanceof Date) return value.toISOString();
  if (Array.isArray(value)) return value.map(serializeValue);
  if (isPlainObject(value)) {
    const out: Row = {};
    for (const [k, v] of Object.entries(value)) {
      if (k === "_id" || typeof v === "function" || v === undefined) continue;
      out[k] = serializeValue(v);
    }
    return out;
  }
  return value;
}

function setByPath(target: Row, rawPath: string, value: unknown, indexes: Record<string, number>): void {
  const parts = rawPath.split(".").map(normalizeKey);
  let cur: any = target;
  for (let i = 0; i < parts.length - 1; i += 1) {
    let part: string | number = parts[i];
    if (part === "$") {
      const parentKey = parts[i - 1];
      part = indexes[parentKey] ?? 0;
    }
    if (cur[part] === undefined || cur[part] === null) cur[part] = {};
    cur = cur[part];
  }
  const last = parts[parts.length - 1];
  cur[last] = serializeValue(value);
}

function incByPath(target: Row, rawPath: string, delta: number, indexes: Record<string, number>): void {
  const parts = rawPath.split(".").map(normalizeKey);
  let cur: any = target;
  for (let i = 0; i < parts.length - 1; i += 1) {
    let part: string | number = parts[i];
    if (part === "$") {
      const parentKey = parts[i - 1];
      part = indexes[parentKey] ?? 0;
    }
    cur = cur[part];
  }
  const last = parts[parts.length - 1];
  cur[last] = Number(cur[last] ?? 0) + Number(delta);
}

function pushByPath(target: Row, rawPath: string, value: unknown, indexes: Record<string, number>): void {
  const parts = rawPath.split(".").map(normalizeKey);
  let cur: any = target;
  for (let i = 0; i < parts.length - 1; i += 1) {
    let part: string | number = parts[i];
    if (part === "$") {
      const parentKey = parts[i - 1];
      part = indexes[parentKey] ?? 0;
    }
    cur = cur[part];
  }
  const last = parts[parts.length - 1];
  if (!Array.isArray(cur[last])) cur[last] = [];
  if (isPlainObject(value) && Array.isArray(value.$each)) {
    for (const item of value.$each) cur[last].push(serializeValue(item));
  } else {
    cur[last].push(serializeValue(value));
  }
}

export interface CollectionSchema {
  table: string;
  defaults?: () => Row;
  unique?: string[][];
  timestamps?: boolean;
  uppercase?: string[];
  dateFields?: string[];
  nestedDateFields?: Record<string, string[]>;
}

export type StoreDoc<T extends Row = Row> = T & {
  id: string;
  _id: string;
  save(opts?: { session?: StoreSession; timestamps?: boolean }): Promise<StoreDoc<T>>;
  deleteOne(opts?: { session?: StoreSession }): Promise<void>;
  toJSON(): any;
};

class Query<R> implements PromiseLike<R> {
  private _sort?: Record<string, 1 | -1>;
  private _limit?: number;
  private _session?: StoreSession;

  constructor(private readonly runner: (opts: {
    sort?: Record<string, 1 | -1>;
    limit?: number;
    session?: StoreSession;
  }) => Promise<R>) {}

  sort(spec: Record<string, 1 | -1>): this {
    this._sort = spec;
    return this;
  }

  limit(n: number): this {
    this._limit = n;
    return this;
  }

  select(_fields: string): this {
    return this;
  }

  session(session?: StoreSession): this {
    this._session = session;
    return this;
  }

  then<TResult1 = R, TResult2 = never>(
    onfulfilled?: ((value: R) => TResult1 | PromiseLike<TResult1>) | null,
    onrejected?: ((reason: unknown) => TResult2 | PromiseLike<TResult2>) | null,
  ): Promise<TResult1 | TResult2> {
    return this.runner({ sort: this._sort, limit: this._limit, session: this._session }).then(onfulfilled, onrejected);
  }
}

export class StoreCollection<T extends Row = Row> {
  constructor(private readonly schema: CollectionSchema) {}

  private normalizeRow(raw: Row, isInsert: boolean, touchTimestamps: boolean): Row {
    const now = new Date().toISOString();
    const base = isInsert ? { ...(this.schema.defaults?.() ?? {}) } : {};
    const merged: Row = { ...base, ...serializeValue(raw) };
    if (!merged.id) merged.id = newId();
    for (const field of this.schema.uppercase ?? []) {
      if (typeof merged[field] === "string") merged[field] = merged[field].toUpperCase();
    }
    if (this.schema.timestamps) {
      if (!merged.createdAt) merged.createdAt = now;
      if (isInsert || touchTimestamps || !merged.updatedAt) merged.updatedAt = now;
    }
    return merged;
  }

  private hydrate(raw: Row): StoreDoc<T> {
    const copy = structuredClone(raw);
    for (const field of this.schema.dateFields ?? []) {
      if (copy[field]) copy[field] = new Date(copy[field]);
    }
    if (this.schema.timestamps) {
      if (copy.createdAt) copy.createdAt = new Date(copy.createdAt);
      if (copy.updatedAt) copy.updatedAt = new Date(copy.updatedAt);
    }
    for (const [arrayField, fields] of Object.entries(this.schema.nestedDateFields ?? {})) {
      if (Array.isArray(copy[arrayField])) {
        for (const el of copy[arrayField]) {
          if (!el || typeof el !== "object") continue;
          for (const f of fields) {
            if (el[f]) el[f] = new Date(el[f]);
          }
        }
      }
    }

    const collection = this;
    Object.defineProperty(copy, "_id", {
      enumerable: false,
      configurable: true,
      get() { return copy.id; },
      set(val: string) { copy.id = String(val); },
    });
    Object.defineProperty(copy, "toJSON", {
      enumerable: false,
      value() {
        const plain = serializeValue(copy);
        plain.id = String(copy.id);
        delete plain._id;
        return plain;
      },
    });
    Object.defineProperty(copy, "save", {
      enumerable: false,
      async value(opts?: { session?: StoreSession; timestamps?: boolean }) {
        const exec = async (session: StoreSession) => {
          const rows = collection.rows(session);
          const idx = rows.findIndex(r => r.id === copy.id);
          const next = collection.normalizeRow(copy, idx === -1, opts?.timestamps !== false);
          collection.checkUnique(rows, next, idx);
          if (idx === -1) rows.push(next);
          else rows[idx] = next;
          session.dirty.add(collection.schema.table);
          Object.assign(copy, collection.hydrate(next));
          return copy;
        };
        if (opts?.session) return exec(opts.session);
        return runTransaction(exec);
      },
    });
    Object.defineProperty(copy, "deleteOne", {
      enumerable: false,
      async value(opts?: { session?: StoreSession }) {
        const exec = async (session: StoreSession) => {
          const rows = collection.rows(session);
          const next = rows.filter(r => r.id !== copy.id);
          if (next.length !== rows.length) {
            session.tables[collection.schema.table] = next;
            session.dirty.add(collection.schema.table);
          }
        };
        if (opts?.session) return exec(opts.session);
        return runTransaction(exec);
      },
    });
    return copy as StoreDoc<T>;
  }

  private rows(session: StoreSession): Row[] {
    if (!Array.isArray(session.tables[this.schema.table])) {
      session.tables[this.schema.table] = [];
    }
    return session.tables[this.schema.table];
  }

  private checkUnique(rows: Row[], candidate: Row, skipIndex: number): void {
    for (const fields of this.schema.unique ?? []) {
      const conflict = rows.some((row, idx) =>
        idx !== skipIndex && fields.every(f => valuesEqual(row[f], candidate[f])));
      if (conflict) {
        throw Object.assign(new Error(`Duplicate key on ${this.schema.table}(${fields.join(",")})`), { code: 11000 });
      }
    }
  }

  private applySort(rows: Row[], sort?: Record<string, 1 | -1>): Row[] {
    if (!sort) return rows;
    const entries = Object.entries(sort).map(([k, dir]) => [normalizeKey(k), dir] as const);
    return [...rows].sort((a, b) => {
      for (const [key, dir] of entries) {
        const av = comparable(a[key]);
        const bv = comparable(b[key]);
        if (av === bv) continue;
        if (av === undefined || av === null) return 1;
        if (bv === undefined || bv === null) return -1;
        const cmp = typeof av === "number" && typeof bv === "number"
          ? av - bv
          : String(av).localeCompare(String(bv));
        if (cmp !== 0) return cmp * dir;
      }
      return 0;
    });
  }

  private async readRows(session?: StoreSession): Promise<Row[]> {
    if (session) return this.rows(session);
    const snap = await fetchSnapshot();
    return snap.tables[this.schema.table] ?? [];
  }

  find(filter?: Row): Query<StoreDoc<T>[]> {
    return new Query(async ({ sort, limit, session }) => {
      const rows = (await this.readRows(session)).filter(r => matchFilter(r, filter).matched);
      const sorted = this.applySort(rows, sort);
      const sliced = limit !== undefined ? sorted.slice(0, limit) : sorted;
      return sliced.map(r => this.hydrate(r));
    });
  }

  findOne(filter?: Row): Query<StoreDoc<T> | null> {
    return new Query(async ({ sort, session }) => {
      const rows = (await this.readRows(session)).filter(r => matchFilter(r, filter).matched);
      const sorted = this.applySort(rows, sort);
      return sorted[0] ? this.hydrate(sorted[0]) : null;
    });
  }

  findById(id: string): Query<StoreDoc<T> | null> {
    return this.findOne({ id: String(id) });
  }

  async exists(filter: Row): Promise<boolean> {
    return (await this.findOne(filter)) !== null;
  }

  async countDocuments(filter?: Row): Promise<number> {
    const rows = await this.readRows();
    return rows.filter(r => matchFilter(r, filter).matched).length;
  }

  async distinct(field: string, filter?: Row): Promise<any[]> {
    const rows = (await this.readRows()).filter(r => matchFilter(r, filter).matched);
    const seen = new Set<string>();
    const out: any[] = [];
    for (const row of rows) {
      const val = getPath(row, field);
      if (val !== undefined && !seen.has(String(val))) {
        seen.add(String(val));
        out.push(val);
      }
    }
    return out;
  }

  create(docs: Row[], opts?: { session?: StoreSession }): Promise<StoreDoc<T>[]>;
  create(doc: Row, opts?: { session?: StoreSession }): Promise<StoreDoc<T>>;
  async create(docOrDocs: Row | Row[], opts?: { session?: StoreSession }): Promise<StoreDoc<T> | StoreDoc<T>[]> {
    const isList = Array.isArray(docOrDocs);
    const list = isList ? docOrDocs : [docOrDocs];
    const exec = async (session: StoreSession) => {
      const rows = this.rows(session);
      const created: StoreDoc<T>[] = [];
      for (const raw of list) {
        const next = this.normalizeRow(raw, true, true);
        this.checkUnique(rows, next, -1);
        rows.push(next);
        created.push(this.hydrate(next));
      }
      session.dirty.add(this.schema.table);
      return isList ? created : created[0];
    };
    if (opts?.session) return exec(opts.session);
    return runTransaction(exec);
  }

  async insertMany(docs: Row[], opts?: { session?: StoreSession }): Promise<StoreDoc<T>[]> {
    return this.create(docs, opts);
  }

  private applyUpdate(doc: Row, update: Row, indexes: Record<string, number>, isInsert: boolean): Row {
    const next = structuredClone(doc);
    const hasOps = Object.keys(update).some(k => k.startsWith("$"));
    if (!hasOps) {
      for (const [k, v] of Object.entries(update)) {
        if (k === "_id" || k === "id") continue;
        next[k] = serializeValue(v);
      }
    } else {
      if (isInsert && update.$setOnInsert) {
        for (const [k, v] of Object.entries(update.$setOnInsert)) setByPath(next, k, v, indexes);
      }
      if (update.$set) {
        for (const [k, v] of Object.entries(update.$set)) setByPath(next, k, v, indexes);
      }
      if (update.$inc) {
        for (const [k, v] of Object.entries(update.$inc)) incByPath(next, k, Number(v), indexes);
      }
      if (update.$push) {
        for (const [k, v] of Object.entries(update.$push)) pushByPath(next, k, v, indexes);
      }
    }
    return next;
  }

  private seedFromFilter(filter: Row): Row {
    const seed: Row = {};
    for (const [rawKey, value] of Object.entries(filter)) {
      if (rawKey.startsWith("$") || rawKey.includes(".")) continue;
      if (isPlainObject(value) && Object.keys(value).some(k => k.startsWith("$"))) continue;
      seed[normalizeKey(rawKey)] = serializeValue(value);
    }
    return seed;
  }

  async updateOne(
    filter: Row,
    update: Row,
    opts?: { upsert?: boolean; session?: StoreSession; timestamps?: boolean },
  ): Promise<{ matchedCount: number; modifiedCount: number }> {
    const exec = async (session: StoreSession) => {
      const rows = this.rows(session);
      for (let idx = 0; idx < rows.length; idx += 1) {
        const match = matchFilter(rows[idx], filter);
        if (!match.matched) continue;
        const updated = this.normalizeRow(
          this.applyUpdate(rows[idx], update, match.indexes, false),
          false,
          opts?.timestamps !== false,
        );
        this.checkUnique(rows, updated, idx);
        rows[idx] = updated;
        session.dirty.add(this.schema.table);
        return { matchedCount: 1, modifiedCount: 1 };
      }
      if (opts?.upsert) {
        const seed = this.seedFromFilter(filter);
        const inserted = this.normalizeRow(this.applyUpdate(seed, update, {}, true), true, true);
        this.checkUnique(rows, inserted, -1);
        rows.push(inserted);
        session.dirty.add(this.schema.table);
        return { matchedCount: 0, modifiedCount: 1 };
      }
      return { matchedCount: 0, modifiedCount: 0 };
    };
    if (opts?.session) return exec(opts.session);
    return runTransaction(exec);
  }

  async findOneAndUpdate(
    filter: Row,
    update: Row,
    opts?: {
      sort?: Record<string, 1 | -1>;
      upsert?: boolean;
      new?: boolean;
      setDefaultsOnInsert?: boolean;
      session?: StoreSession;
    },
  ): Promise<StoreDoc<T> | null> {
    const exec = async (session: StoreSession) => {
      const rows = this.rows(session);
      const matched = rows
        .map((row, idx) => ({ row, idx, match: matchFilter(row, filter) }))
        .filter(entry => entry.match.matched);
      if (matched.length > 0) {
        if (opts?.sort) {
          const sortedRows = this.applySort(matched.map(m => m.row), opts.sort);
          const firstRow = sortedRows[0];
          const chosen = matched.find(m => m.row === firstRow)!;
          const updated = this.normalizeRow(
            this.applyUpdate(chosen.row, update, chosen.match.indexes, false),
            false,
            true,
          );
          this.checkUnique(rows, updated, chosen.idx);
          rows[chosen.idx] = updated;
          session.dirty.add(this.schema.table);
          return this.hydrate(opts?.new ? updated : chosen.row);
        }
        const chosen = matched[0];
        const updated = this.normalizeRow(
          this.applyUpdate(chosen.row, update, chosen.match.indexes, false),
          false,
          true,
        );
        this.checkUnique(rows, updated, chosen.idx);
        rows[chosen.idx] = updated;
        session.dirty.add(this.schema.table);
        return this.hydrate(opts?.new ? updated : chosen.row);
      }
      if (opts?.upsert) {
        const seed = this.seedFromFilter(filter);
        const inserted = this.normalizeRow(this.applyUpdate(seed, update, {}, true), true, true);
        this.checkUnique(rows, inserted, -1);
        rows.push(inserted);
        session.dirty.add(this.schema.table);
        return this.hydrate(inserted);
      }
      return null;
    };
    if (opts?.session) return exec(opts.session);
    return runTransaction(exec);
  }

  async findByIdAndUpdate(
    id: string,
    update: Row,
    opts?: { new?: boolean; session?: StoreSession },
  ): Promise<StoreDoc<T> | null> {
    return this.findOneAndUpdate({ id: String(id) }, update, opts);
  }

  async updateMany(
    filter: Row,
    update: Row,
    opts?: { session?: StoreSession; timestamps?: boolean },
  ): Promise<{ matchedCount: number; modifiedCount: number }> {
    const exec = async (session: StoreSession) => {
      const rows = this.rows(session);
      let matchedCount = 0;
      for (let idx = 0; idx < rows.length; idx += 1) {
        const match = matchFilter(rows[idx], filter);
        if (!match.matched) continue;
        const updated = this.normalizeRow(
          this.applyUpdate(rows[idx], update, match.indexes, false),
          false,
          opts?.timestamps !== false,
        );
        this.checkUnique(rows, updated, idx);
        rows[idx] = updated;
        matchedCount += 1;
      }
      if (matchedCount > 0) session.dirty.add(this.schema.table);
      return { matchedCount, modifiedCount: matchedCount };
    };
    if (opts?.session) return exec(opts.session);
    return runTransaction(exec);
  }

  async deleteMany(filter?: Row, opts?: { session?: StoreSession }): Promise<{ deletedCount: number }> {
    const exec = async (session: StoreSession) => {
      const rows = this.rows(session);
      const kept = rows.filter(r => !matchFilter(r, filter).matched);
      const deletedCount = rows.length - kept.length;
      if (deletedCount > 0) {
        session.tables[this.schema.table] = kept;
        session.dirty.add(this.schema.table);
      }
      return { deletedCount };
    };
    if (opts?.session) return exec(opts.session);
    return runTransaction(exec);
  }
}
