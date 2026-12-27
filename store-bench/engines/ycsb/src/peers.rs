//! The YCSB peers (METHOD.md §12). Every write is a durable commit of its own, set once for the
//! whole process and read back into the config row (FR1, FR14); nothing toggles sync.
//!
//!   sqlite-wal  journal_mode=WAL, synchronous=FULL, WITHOUT ROWID table of BLOB keys
//!   rocksdb     OptimisticTransactionDB, WriteOptions sync=true, WAL on
//!   redb        Durability::Immediate on every write transaction
//!   lmdb        heed, default flags (no NO_SYNC / NO_META_SYNC)
//!   postgres    PostgreSQL 18 server in Docker over a Unix socket; fsync=on,
//!               synchronous_commit=on, full_page_writes=on, read back with SHOW
//!
//! Each engine's cache is `--cache-bytes` where it has one: redb's cache, RocksDB's block cache,
//! SQLite's cache_size, PostgreSQL's shared_buffers. LMDB reads through the page cache.

use crate::trace::{self, Digest, Fp1};
use std::ops::Bound;
use std::path::{Path, PathBuf};

pub trait Engine {
    /// One durable transaction of inserts (the load stage's chunk).
    fn load(&mut self, rows: &[(Vec<u8>, Vec<u8>)]);
    fn read(&mut self, k: &[u8]) -> Option<u64>;
    fn update(&mut self, k: &[u8], v: &[u8]);
    fn insert(&mut self, k: &[u8], v: &[u8]);
    fn scan(&mut self, k: &[u8], n: usize, d: &mut Digest);
    /// Read then write the record in one durable transaction; returns the read's first word.
    fn rmw(&mut self, k: &[u8], v: &[u8]) -> Option<u64>;
    fn fp1(&mut self) -> (u64, String);
    fn readback(&mut self) -> serde_json::Value;
}

pub fn open(engine: &str, dir: &Path, cache: usize, pg: Option<&str>) -> Box<dyn Engine> {
    std::fs::create_dir_all(dir).unwrap();
    match engine {
        "sqlite-wal" => Box::new(Sqlite::open(&dir.join("sqlite.db"), cache)),
        "rocksdb" => Box::new(Rocks::open(&dir.join("rocksdb"), cache)),
        "redb" => Box::new(Redb::open(&dir.join("redb.db"), cache)),
        "lmdb" => Box::new(Lmdb::open(&dir.join("lmdb"))),
        "postgres" => Box::new(Pg::open(pg.expect("postgres needs --pg-socket"))),
        other => panic!("unknown engine {other}"),
    }
}

// ---------------------------------------------------------------- SQLite

pub struct Sqlite {
    conn: rusqlite::Connection,
    path: PathBuf,
}

impl Sqlite {
    fn open(path: &Path, cache: usize) -> Self {
        let conn = rusqlite::Connection::open(path).unwrap();
        let mode: String = conn.query_row("PRAGMA journal_mode=WAL", [], |r| r.get(0)).unwrap();
        assert_eq!(mode, "wal");
        conn.execute_batch(&format!(
            "PRAGMA synchronous=FULL; PRAGMA cache_size=-{};
             CREATE TABLE IF NOT EXISTS usertable (k BLOB PRIMARY KEY, v BLOB NOT NULL) WITHOUT ROWID;",
            cache / 1024
        ))
        .unwrap();
        Sqlite { conn, path: path.to_path_buf() }
    }
}

impl Engine for Sqlite {
    fn load(&mut self, rows: &[(Vec<u8>, Vec<u8>)]) {
        let tx = self.conn.transaction().unwrap();
        {
            let mut st = tx.prepare_cached("INSERT INTO usertable (k, v) VALUES (?1, ?2)").unwrap();
            for (k, v) in rows {
                st.execute(rusqlite::params![k, v]).unwrap();
            }
        }
        tx.commit().unwrap();
    }
    fn read(&mut self, k: &[u8]) -> Option<u64> {
        let mut st = self.conn.prepare_cached("SELECT v FROM usertable WHERE k = ?1").unwrap();
        let mut rows = st.query([k]).unwrap();
        rows.next().unwrap().map(|r| trace::first_word(r.get_ref(0).unwrap().as_blob().unwrap()))
    }
    fn update(&mut self, k: &[u8], v: &[u8]) {
        let mut st = self.conn.prepare_cached("UPDATE usertable SET v = ?2 WHERE k = ?1").unwrap();
        assert_eq!(st.execute(rusqlite::params![k, v]).unwrap(), 1);
    }
    fn insert(&mut self, k: &[u8], v: &[u8]) {
        let mut st = self.conn.prepare_cached("INSERT INTO usertable (k, v) VALUES (?1, ?2)").unwrap();
        st.execute(rusqlite::params![k, v]).unwrap();
    }
    fn scan(&mut self, k: &[u8], n: usize, d: &mut Digest) {
        d.scans += 1;
        let mut st = self
            .conn
            .prepare_cached("SELECT v FROM usertable WHERE k >= ?1 ORDER BY k LIMIT ?2")
            .unwrap();
        let mut rows = st.query(rusqlite::params![k, n as i64]).unwrap();
        while let Some(r) = rows.next().unwrap() {
            d.row(trace::first_word(r.get_ref(0).unwrap().as_blob().unwrap()));
        }
    }
    fn rmw(&mut self, k: &[u8], v: &[u8]) -> Option<u64> {
        let tx = self.conn.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate).unwrap();
        let got = {
            let mut st = tx.prepare_cached("SELECT v FROM usertable WHERE k = ?1").unwrap();
            let mut rows = st.query([k]).unwrap();
            rows.next().unwrap().map(|r| trace::first_word(r.get_ref(0).unwrap().as_blob().unwrap()))
        };
        tx.prepare_cached("UPDATE usertable SET v = ?2 WHERE k = ?1")
            .unwrap()
            .execute(rusqlite::params![k, v])
            .unwrap();
        tx.commit().unwrap();
        got
    }
    fn fp1(&mut self) -> (u64, String) {
        let mut f = Fp1::new();
        let mut st = self.conn.prepare("SELECT k, v FROM usertable ORDER BY k").unwrap();
        let mut rows = st.query([]).unwrap();
        while let Some(r) = rows.next().unwrap() {
            f.add(r.get_ref(0).unwrap().as_blob().unwrap(), r.get_ref(1).unwrap().as_blob().unwrap());
        }
        f.finish()
    }
    fn readback(&mut self) -> serde_json::Value {
        let q = |c: &rusqlite::Connection, s: &str| -> String {
            c.query_row(s, [], |r| r.get::<_, rusqlite::types::Value>(0))
                .map(|v| format!("{v:?}"))
                .unwrap()
        };
        let fresh = rusqlite::Connection::open(&self.path).unwrap();
        serde_json::json!({
            "journal_mode": q(&self.conn, "PRAGMA journal_mode"),
            "synchronous": q(&self.conn, "PRAGMA synchronous"),
            "synchronous_note": "2 = FULL",
            "journal_mode_fresh_connection": q(&fresh, "PRAGMA journal_mode"),
            "cache_size": q(&self.conn, "PRAGMA cache_size"),
            "sqlite_version": rusqlite::version(),
        })
    }
}

// ---------------------------------------------------------------- RocksDB

pub struct Rocks {
    db: rocksdb::OptimisticTransactionDB,
    wo: rocksdb::WriteOptions,
    cache: usize,
}

impl Rocks {
    fn open(path: &Path, cache: usize) -> Self {
        let blocks = rocksdb::Cache::new_lru_cache(cache);
        let mut bb = rocksdb::BlockBasedOptions::default();
        bb.set_block_cache(&blocks);
        bb.set_bloom_filter(10.0, false);
        bb.set_cache_index_and_filter_blocks(true);
        let mut opts = rocksdb::Options::default();
        opts.set_block_based_table_factory(&bb);
        opts.create_if_missing(true);
        opts.set_compression_type(rocksdb::DBCompressionType::None);
        opts.increase_parallelism(std::thread::available_parallelism().map_or(1, |n| n.get()) as i32);
        let db = rocksdb::OptimisticTransactionDB::open(&opts, path).unwrap();
        let mut wo = rocksdb::WriteOptions::new();
        wo.set_sync(true);
        wo.disable_wal(false);
        Rocks { db, wo, cache }
    }
}

impl Engine for Rocks {
    fn load(&mut self, rows: &[(Vec<u8>, Vec<u8>)]) {
        let mut b = rocksdb::WriteBatchWithTransaction::<true>::default();
        for (k, v) in rows {
            b.put(k, v);
        }
        self.db.write_opt(b, &self.wo).unwrap();
    }
    fn read(&mut self, k: &[u8]) -> Option<u64> {
        self.db.get_pinned(k).unwrap().map(|v| trace::first_word(&v))
    }
    fn update(&mut self, k: &[u8], v: &[u8]) {
        self.db.put_opt(k, v, &self.wo).unwrap();
    }
    fn insert(&mut self, k: &[u8], v: &[u8]) {
        self.db.put_opt(k, v, &self.wo).unwrap();
    }
    fn scan(&mut self, k: &[u8], n: usize, d: &mut Digest) {
        d.scans += 1;
        let mut it = self.db.raw_iterator();
        it.seek(k);
        for i in 0..n {
            if i > 0 {
                it.next();
            }
            let Some(v) = it.value() else { break };
            d.row(trace::first_word(v));
        }
        it.status().unwrap();
    }
    fn rmw(&mut self, k: &[u8], v: &[u8]) -> Option<u64> {
        let txn = self.db.transaction_opt(&self.wo, &rocksdb::OptimisticTransactionOptions::default());
        let got = txn.get_pinned_for_update(k, true).unwrap().map(|v| trace::first_word(&v));
        txn.put(k, v).unwrap();
        txn.commit().unwrap();
        got
    }
    fn fp1(&mut self) -> (u64, String) {
        let mut f = Fp1::new();
        for item in self.db.iterator(rocksdb::IteratorMode::Start) {
            let (k, v) = item.unwrap();
            f.add(&k, &v);
        }
        f.finish()
    }
    fn readback(&mut self) -> serde_json::Value {
        serde_json::json!({"write_options": "sync=true, disable_wal=false on every write (set once)",
                           "block_cache": self.cache, "db": "OptimisticTransactionDB",
                           "compression": "none"})
    }
}

// ---------------------------------------------------------------- redb

const REDB_TABLE: redb::TableDefinition<&[u8], &[u8]> = redb::TableDefinition::new("usertable");

pub struct Redb {
    db: redb::Database,
    cache: usize,
}

impl Redb {
    fn open(path: &Path, cache: usize) -> Self {
        let db = redb::Database::builder().set_cache_size(cache).create(path).unwrap();
        let mut r = Redb { db, cache };
        r.write(|_| {});
        r
    }
    fn write<R>(&mut self, f: impl FnOnce(&mut redb::Table<&[u8], &[u8]>) -> R) -> R {
        let mut txn = self.db.begin_write().unwrap();
        txn.set_durability(redb::Durability::Immediate).unwrap();
        let out = {
            let mut t = txn.open_table(REDB_TABLE).unwrap();
            f(&mut t)
        };
        txn.commit().unwrap();
        out
    }
}

impl Engine for Redb {
    fn load(&mut self, rows: &[(Vec<u8>, Vec<u8>)]) {
        self.write(|t| {
            for (k, v) in rows {
                t.insert(k.as_slice(), v.as_slice()).unwrap();
            }
        });
    }
    fn read(&mut self, k: &[u8]) -> Option<u64> {
        use redb::ReadableDatabase as _;
        let txn = self.db.begin_read().unwrap();
        let t = txn.open_table(REDB_TABLE).unwrap();
        redb::ReadableTable::get(&t, k).unwrap().map(|g| trace::first_word(g.value()))
    }
    fn update(&mut self, k: &[u8], v: &[u8]) {
        self.write(|t| {
            t.insert(k, v).unwrap();
        });
    }
    fn insert(&mut self, k: &[u8], v: &[u8]) {
        self.update(k, v);
    }
    fn scan(&mut self, k: &[u8], n: usize, d: &mut Digest) {
        use redb::ReadableDatabase as _;
        d.scans += 1;
        let txn = self.db.begin_read().unwrap();
        let t = txn.open_table(REDB_TABLE).unwrap();
        for item in redb::ReadableTable::range(&t, k..).unwrap().take(n) {
            let (_, v) = item.unwrap();
            d.row(trace::first_word(v.value()));
        }
    }
    fn rmw(&mut self, k: &[u8], v: &[u8]) -> Option<u64> {
        self.write(|t| {
            let got = redb::ReadableTable::get(t, k).unwrap().map(|g| trace::first_word(g.value()));
            t.insert(k, v).unwrap();
            got
        })
    }
    fn fp1(&mut self) -> (u64, String) {
        use redb::ReadableDatabase as _;
        let mut f = Fp1::new();
        let txn = self.db.begin_read().unwrap();
        let t = txn.open_table(REDB_TABLE).unwrap();
        for item in redb::ReadableTable::iter(&t).unwrap() {
            let (k, v) = item.unwrap();
            f.add(k.value(), v.value());
        }
        f.finish()
    }
    fn readback(&mut self) -> serde_json::Value {
        serde_json::json!({"durability": "Durability::Immediate set on every write transaction",
                           "cache_size": self.cache})
    }
}

// ---------------------------------------------------------------- LMDB

type HeedDb = heed::Database<heed::types::Bytes, heed::types::Bytes>;

pub struct Lmdb {
    env: heed::Env,
    db: HeedDb,
}

const LMDB_MAP: usize = 64 * 1024 * 1024 * 1024;

impl Lmdb {
    fn open(path: &Path) -> Self {
        std::fs::create_dir_all(path).unwrap();
        // SAFETY: one process opens this environment, once.
        let env = unsafe { heed::EnvOpenOptions::new().map_size(LMDB_MAP).open(path).unwrap() };
        let mut tx = env.write_txn().unwrap();
        let db: HeedDb = env.create_database(&mut tx, None).unwrap();
        tx.commit().unwrap();
        Lmdb { env, db }
    }
}

impl Engine for Lmdb {
    fn load(&mut self, rows: &[(Vec<u8>, Vec<u8>)]) {
        let mut tx = self.env.write_txn().unwrap();
        for (k, v) in rows {
            self.db.put(&mut tx, k, v).unwrap();
        }
        tx.commit().unwrap();
    }
    fn read(&mut self, k: &[u8]) -> Option<u64> {
        let tx = self.env.read_txn().unwrap();
        self.db.get(&tx, k).unwrap().map(trace::first_word)
    }
    fn update(&mut self, k: &[u8], v: &[u8]) {
        let mut tx = self.env.write_txn().unwrap();
        self.db.put(&mut tx, k, v).unwrap();
        tx.commit().unwrap();
    }
    fn insert(&mut self, k: &[u8], v: &[u8]) {
        self.update(k, v);
    }
    fn scan(&mut self, k: &[u8], n: usize, d: &mut Digest) {
        d.scans += 1;
        let tx = self.env.read_txn().unwrap();
        let range = (Bound::Included(k), Bound::Unbounded);
        for item in self.db.range(&tx, &range).unwrap().take(n) {
            let (_, v) = item.unwrap();
            d.row(trace::first_word(v));
        }
    }
    fn rmw(&mut self, k: &[u8], v: &[u8]) -> Option<u64> {
        let mut tx = self.env.write_txn().unwrap();
        let got = self.db.get(&tx, k).unwrap().map(trace::first_word);
        self.db.put(&mut tx, k, v).unwrap();
        tx.commit().unwrap();
        got
    }
    fn fp1(&mut self) -> (u64, String) {
        let mut f = Fp1::new();
        let tx = self.env.read_txn().unwrap();
        for item in self.db.iter(&tx).unwrap() {
            let (k, v) = item.unwrap();
            f.add(k, v);
        }
        f.finish()
    }
    fn readback(&mut self) -> serde_json::Value {
        let flags = self.env.get_flags().unwrap_or(0);
        serde_json::json!({"env_flags": flags, "flags_note": "0: no MDB_NOSYNC / MDB_NOMETASYNC / MDB_WRITEMAP",
                           "map_size": LMDB_MAP})
    }
}

// ---------------------------------------------------------------- PostgreSQL

pub struct Pg {
    c: postgres::Client,
    get: postgres::Statement,
    put: postgres::Statement,
    add: postgres::Statement,
    scan: postgres::Statement,
}

impl Pg {
    fn open(socket_dir: &str) -> Self {
        let mut c = postgres::Client::connect(
            &format!("host={socket_dir} user=postgres dbname=postgres"),
            postgres::NoTls,
        )
        .unwrap();
        c.batch_execute(
            "DROP TABLE IF EXISTS usertable;
             CREATE TABLE usertable (k bytea PRIMARY KEY, v bytea NOT NULL);
             CHECKPOINT;",
        )
        .unwrap();
        let get = c.prepare("SELECT v FROM usertable WHERE k = $1").unwrap();
        let put = c.prepare("UPDATE usertable SET v = $2 WHERE k = $1").unwrap();
        let add = c.prepare("INSERT INTO usertable (k, v) VALUES ($1, $2)").unwrap();
        let scan = c.prepare("SELECT v FROM usertable WHERE k >= $1 ORDER BY k LIMIT $2").unwrap();
        Pg { c, get, put, add, scan }
    }
}

fn pg_word(v: &[u8]) -> u64 {
    trace::first_word(v)
}

impl Engine for Pg {
    fn load(&mut self, rows: &[(Vec<u8>, Vec<u8>)]) {
        let mut tx = self.c.transaction().unwrap();
        for (k, v) in rows {
            tx.execute(&self.add, &[k, v]).unwrap();
        }
        tx.commit().unwrap();
    }
    fn read(&mut self, k: &[u8]) -> Option<u64> {
        self.c.query_opt(&self.get, &[&k]).unwrap().map(|r| pg_word(r.get::<_, &[u8]>(0)))
    }
    fn update(&mut self, k: &[u8], v: &[u8]) {
        assert_eq!(self.c.execute(&self.put, &[&k, &v]).unwrap(), 1);
    }
    fn insert(&mut self, k: &[u8], v: &[u8]) {
        self.c.execute(&self.add, &[&k, &v]).unwrap();
    }
    fn scan(&mut self, k: &[u8], n: usize, d: &mut Digest) {
        d.scans += 1;
        for r in self.c.query(&self.scan, &[&k, &(n as i64)]).unwrap() {
            d.row(pg_word(r.get::<_, &[u8]>(0)));
        }
    }
    fn rmw(&mut self, k: &[u8], v: &[u8]) -> Option<u64> {
        let mut tx = self.c.transaction().unwrap();
        let got = tx.query_opt("SELECT v FROM usertable WHERE k = $1 FOR UPDATE", &[&k]).unwrap().map(|r| pg_word(r.get::<_, &[u8]>(0)));
        tx.execute(&self.put, &[&k, &v]).unwrap();
        tx.commit().unwrap();
        got
    }
    fn fp1(&mut self) -> (u64, String) {
        let mut f = Fp1::new();
        let first = self.c.prepare("SELECT k, v FROM usertable ORDER BY k LIMIT 10000").unwrap();
        let next = self
            .c
            .prepare("SELECT k, v FROM usertable WHERE k > $1 ORDER BY k LIMIT 10000")
            .unwrap();
        let mut last: Option<Vec<u8>> = None;
        loop {
            let rows = match &last {
                None => self.c.query(&first, &[]).unwrap(),
                Some(l) => self.c.query(&next, &[l]).unwrap(),
            };
            if rows.is_empty() {
                break;
            }
            for r in &rows {
                f.add(r.get::<_, &[u8]>(0), r.get::<_, &[u8]>(1));
            }
            last = Some(rows.last().unwrap().get::<_, &[u8]>(0).to_vec());
        }
        f.finish()
    }
    fn readback(&mut self) -> serde_json::Value {
        let mut out = serde_json::Map::new();
        for s in ["server_version", "fsync", "synchronous_commit", "full_page_writes",
                  "wal_sync_method", "shared_buffers", "wal_level", "commit_delay"] {
            let v: String = self.c.query_one(&format!("SHOW {s}"), &[]).unwrap().get(0);
            out.insert(s.to_string(), serde_json::Value::from(v));
        }
        serde_json::Value::Object(out)
    }
}
