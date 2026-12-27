use postgres::error::SqlState;
use redb::{ReadableDatabase, ReadableTable};
use serde_json::{Value, json};
use std::{
    path::{Path, PathBuf},
    sync::{
        Mutex, RwLock,
        atomic::{AtomicU64, Ordering},
    },
    time::Duration,
};

type Key = [u8; 8];
const TABLE: redb::TableDefinition<&[u8], &[u8]> = redb::TableDefinition::new("records");
const SQLITE_PUT: &str =
    "INSERT INTO records VALUES (?1, ?2) ON CONFLICT (k) DO UPDATE SET v = excluded.v";
const PG_PUT: &str =
    "INSERT INTO records VALUES ($1, $2) ON CONFLICT (k) DO UPDATE SET v = excluded.v";

#[derive(Debug)]
pub enum Error {
    Postgres(postgres::Error),
    Sqlite(rusqlite::Error),
}

impl Error {
    pub fn retryable(&self) -> bool {
        match self {
            Self::Postgres(e) => matches!(
                e.code(),
                Some(&SqlState::T_R_SERIALIZATION_FAILURE | &SqlState::T_R_DEADLOCK_DETECTED)
            ),
            Self::Sqlite(rusqlite::Error::SqliteFailure(e, _)) => matches!(
                e.code,
                rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked
            ),
            _ => false,
        }
    }
}

pub trait ReadTransaction {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error>;
}

pub trait Transaction: ReadTransaction {
    fn put(&mut self, k: &Key, v: &[u8]) -> Result<(), Error>;
    fn delete(&mut self, k: &Key) -> Result<(), Error>;
}

enum Engine {
    Sqlite(PathBuf, usize),
    Redb(redb::Database),
    Lmdb(
        heed::Env,
        heed::Database<heed::types::Bytes, heed::types::Bytes>,
    ),
    Rocks(rocksdb::TransactionDB, Mutex<()>),
    Postgres(PathBuf, Mutex<()>),
}

pub struct Database {
    engine: Engine,
    seq_gate: RwLock<()>,
}

enum EngineClient<'a> {
    Sqlite(rusqlite::Connection),
    Redb(&'a redb::Database),
    Lmdb(
        &'a heed::Env,
        heed::Database<heed::types::Bytes, heed::types::Bytes>,
    ),
    Rocks(&'a rocksdb::TransactionDB, &'a Mutex<()>),
    Postgres(PgClient, &'a Mutex<()>),
}

pub struct Client<'a> {
    engine: EngineClient<'a>,
    seq_gate: &'a RwLock<()>,
}

fn pg_connect(socket: &Path) -> postgres::Client {
    let mut config = postgres::Config::new();
    config.user("postgres").dbname("postgres").host_path(socket);
    config.connect(postgres::NoTls).unwrap()
}

fn sqlite_connect(path: &Path, cache: usize) -> rusqlite::Connection {
    let conn = rusqlite::Connection::open(path).unwrap();
    conn.busy_timeout(Duration::from_secs(1)).unwrap();
    conn.execute_batch(&format!(
        "PRAGMA synchronous=FULL; PRAGMA cache_size=-{};",
        cache / 1024
    ))
    .unwrap();
    conn
}

impl Database {
    /// `cache` is the engine's whole cache. SQLite caches per connection, so each client's
    /// connection gets an equal part of it.
    pub fn open(
        engine: &str,
        dir: &Path,
        cache: usize,
        clients: usize,
        pg_socket: Option<&Path>,
    ) -> Self {
        let engine = match engine {
            "sqlite-wal" => {
                let path = dir.join("sqlite.db");
                let cache = cache / clients;
                let conn = sqlite_connect(&path, cache);
                let mode: String = conn
                    .query_row("PRAGMA journal_mode=WAL", [], |r| r.get(0))
                    .unwrap();
                assert_eq!(mode, "wal");
                conn.execute_batch(
                    "CREATE TABLE records (k BLOB PRIMARY KEY, v BLOB NOT NULL) WITHOUT ROWID;",
                )
                .unwrap();
                Engine::Sqlite(path, cache)
            }
            "redb" => {
                let db = redb::Database::builder()
                    .set_cache_size(cache)
                    .create(dir.join("redb.db"))
                    .unwrap();
                let mut tx = db.begin_write().unwrap();
                tx.set_durability(redb::Durability::Immediate).unwrap();
                tx.open_table(TABLE).unwrap();
                tx.commit().unwrap();
                Engine::Redb(db)
            }
            "lmdb" => {
                let path = dir.join("lmdb");
                std::fs::create_dir(&path).unwrap();
                // The driver owns this freshly created path and opens a single environment.
                let env =
                    unsafe { heed::EnvOpenOptions::new().map_size(16 << 30).open(path) }.unwrap();
                let mut tx = env.write_txn().unwrap();
                let db = env.create_database(&mut tx, None).unwrap();
                tx.commit().unwrap();
                Engine::Lmdb(env, db)
            }
            "rocksdb" => {
                let mut options = rocksdb::Options::default();
                let cache = rocksdb::Cache::new_lru_cache(cache);
                let mut blocks = rocksdb::BlockBasedOptions::default();
                blocks.set_block_cache(&cache);
                options.set_block_based_table_factory(&blocks);
                options.create_if_missing(true);
                options.set_compression_type(rocksdb::DBCompressionType::None);
                let db = rocksdb::TransactionDB::open(
                    &options,
                    &Default::default(),
                    dir.join("rocksdb"),
                )
                .unwrap();
                Engine::Rocks(db, Mutex::new(()))
            }
            "postgres" => {
                let socket = pg_socket.unwrap();
                let mut client = pg_connect(socket);
                client
                    .batch_execute("CREATE TABLE records (k BYTEA PRIMARY KEY, v BYTEA NOT NULL);")
                    .unwrap();
                Engine::Postgres(socket.to_path_buf(), Mutex::new(()))
            }
            _ => panic!("unknown engine {engine}"),
        };
        Self {
            engine,
            seq_gate: RwLock::new(()),
        }
    }

    pub fn is_postgres(&self) -> bool {
        matches!(self.engine, Engine::Postgres(..))
    }

    pub fn client(&self) -> Client<'_> {
        let engine = match &self.engine {
            Engine::Sqlite(path, cache) => EngineClient::Sqlite(sqlite_connect(path, *cache)),
            Engine::Redb(db) => EngineClient::Redb(db),
            Engine::Lmdb(env, db) => EngineClient::Lmdb(env, *db),
            Engine::Rocks(db, lock) => EngineClient::Rocks(db, lock),
            Engine::Postgres(socket, lock) => EngineClient::Postgres(PgClient::open(socket), lock),
        };
        Client {
            engine,
            seq_gate: &self.seq_gate,
        }
    }
}

impl Client<'_> {
    pub fn read_transaction<R>(
        &mut self,
        order: &AtomicU64,
        body: impl FnOnce(&mut dyn ReadTransaction) -> Result<R, Error>,
    ) -> Result<(u64, R), Error> {
        match &mut self.engine {
            EngineClient::Sqlite(conn) => {
                let _rg = self.seq_gate.read().unwrap();
                let mut tx = conn
                    .transaction_with_behavior(rusqlite::TransactionBehavior::Deferred)
                    .map_err(Error::Sqlite)?;
                let value = body(&mut tx)?;
                let seq = order.fetch_add(1, Ordering::AcqRel);
                tx.commit().map_err(Error::Sqlite)?;
                Ok((seq, value))
            }
            EngineClient::Redb(db) => {
                let (tx, seq) = {
                    let _rg = self.seq_gate.read().unwrap();
                    let tx = db.begin_read().unwrap();
                    let seq = order.fetch_add(1, Ordering::AcqRel);
                    (tx, seq)
                };
                let mut table = tx.open_table(TABLE).unwrap();
                let value = body(&mut table)?;
                Ok((seq, value))
            }
            EngineClient::Lmdb(env, db) => {
                let (txn, seq) = {
                    let _rg = self.seq_gate.read().unwrap();
                    let txn = env.read_txn().unwrap();
                    let seq = order.fetch_add(1, Ordering::AcqRel);
                    (txn, seq)
                };
                let value = body(&mut (*db, &*txn))?;
                Ok((seq, value))
            }
            EngineClient::Rocks(db, _) => {
                let (snap, seq) = {
                    let _rg = self.seq_gate.read().unwrap();
                    let snap = db.snapshot();
                    let seq = order.fetch_add(1, Ordering::AcqRel);
                    (snap, seq)
                };
                let value = body(&mut RocksReadTxn { snap: &snap })?;
                Ok((seq, value))
            }
            EngineClient::Postgres(pg, _) => {
                let _rg = self.seq_gate.read().unwrap();
                let mut txn = pg
                    .conn
                    .build_transaction()
                    .isolation_level(postgres::IsolationLevel::Serializable)
                    .read_only(true)
                    .start()
                    .map_err(Error::Postgres)?;
                let value = body(&mut PgReadTransaction {
                    txn: &mut txn,
                    statements: &pg.statements,
                })?;
                let seq = order.fetch_add(1, Ordering::AcqRel);
                txn.commit().map_err(Error::Postgres)?;
                Ok((seq, value))
            }
        }
    }

    pub fn transaction<R>(
        &mut self,
        order: &AtomicU64,
        body: impl FnOnce(&mut dyn Transaction) -> Result<(R, bool), Error>,
    ) -> Result<(u64, R), Error> {
        match &mut self.engine {
            EngineClient::Sqlite(conn) => {
                let mut tx = conn
                    .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
                    .map_err(Error::Sqlite)?;
                let (value, changed) = body(&mut tx)?;
                let seq = if changed {
                    let _wg = self.seq_gate.write().unwrap();
                    tx.commit().map_err(Error::Sqlite)?;
                    order.fetch_add(1, Ordering::AcqRel)
                } else {
                    let _rg = self.seq_gate.read().unwrap();
                    let seq = order.fetch_add(1, Ordering::AcqRel);
                    tx.commit().map_err(Error::Sqlite)?;
                    seq
                };
                Ok((seq, value))
            }
            EngineClient::Redb(db) => {
                let mut tx = db.begin_write().unwrap();
                tx.set_durability(redb::Durability::Immediate).unwrap();
                let (value, changed) = body(&mut tx.open_table(TABLE).unwrap())?;
                let seq = if changed {
                    let _wg = self.seq_gate.write().unwrap();
                    tx.commit().unwrap();
                    order.fetch_add(1, Ordering::AcqRel)
                } else {
                    let _rg = self.seq_gate.read().unwrap();
                    let seq = order.fetch_add(1, Ordering::AcqRel);
                    tx.abort().unwrap();
                    seq
                };
                Ok((seq, value))
            }
            EngineClient::Lmdb(env, db) => {
                let mut txn = env.write_txn().unwrap();
                let (value, changed) = body(&mut (*db, &mut txn))?;
                let seq = if changed {
                    let _wg = self.seq_gate.write().unwrap();
                    txn.commit().unwrap();
                    order.fetch_add(1, Ordering::AcqRel)
                } else {
                    let _rg = self.seq_gate.read().unwrap();
                    let seq = order.fetch_add(1, Ordering::AcqRel);
                    txn.abort();
                    seq
                };
                Ok((seq, value))
            }
            EngineClient::Rocks(db, lock) => {
                let _guard = lock.lock().unwrap();
                let mut options = rocksdb::WriteOptions::default();
                options.set_sync(true);
                options.disable_wal(false);
                let mut tx = db.transaction_opt(&options, &Default::default());
                let (value, changed) = body(&mut tx)?;
                let seq = if changed {
                    let _wg = self.seq_gate.write().unwrap();
                    tx.commit().unwrap();
                    order.fetch_add(1, Ordering::AcqRel)
                } else {
                    let _rg = self.seq_gate.read().unwrap();
                    order.fetch_add(1, Ordering::AcqRel)
                };
                Ok((seq, value))
            }
            EngineClient::Postgres(pg, lock) => {
                let mut txn = pg
                    .conn
                    .build_transaction()
                    .isolation_level(postgres::IsolationLevel::Serializable)
                    .start()
                    .map_err(Error::Postgres)?;
                let (value, changed) = body(&mut PgTransaction {
                    txn: &mut txn,
                    statements: &pg.statements,
                })?;
                // Bodies contend on native row locks. Serialize write COMMIT statements so
                // synchronous_commit also produces an individual flush for this panel.
                let seq = if changed {
                    let _guard = lock.lock().unwrap();
                    let _wg = self.seq_gate.write().unwrap();
                    txn.commit().map_err(Error::Postgres)?;
                    order.fetch_add(1, Ordering::AcqRel)
                } else {
                    let _rg = self.seq_gate.read().unwrap();
                    let seq = order.fetch_add(1, Ordering::AcqRel);
                    txn.commit().map_err(Error::Postgres)?;
                    seq
                };
                Ok((seq, value))
            }
        }
    }

    pub fn scan(&mut self, mut row: impl FnMut(&[u8], &[u8])) {
        match &mut self.engine {
            EngineClient::Sqlite(conn) => {
                let mut stmt = conn.prepare("SELECT k, v FROM records ORDER BY k").unwrap();
                let mut rows = stmt.query([]).unwrap();
                while let Some(r) = rows.next().unwrap() {
                    row(
                        r.get_ref(0).unwrap().as_blob().unwrap(),
                        r.get_ref(1).unwrap().as_blob().unwrap(),
                    );
                }
            }
            EngineClient::Redb(db) => {
                let tx = db.begin_read().unwrap();
                let table = tx.open_table(TABLE).unwrap();
                for entry in table.iter().unwrap() {
                    let (k, v) = entry.unwrap();
                    row(k.value(), v.value());
                }
            }
            EngineClient::Lmdb(env, db) => {
                let tx = env.read_txn().unwrap();
                for entry in db.iter(&tx).unwrap() {
                    let (k, v) = entry.unwrap();
                    row(k, v);
                }
            }
            EngineClient::Rocks(db, _) => {
                for entry in db.iterator(rocksdb::IteratorMode::Start) {
                    let (k, v) = entry.unwrap();
                    row(&k, &v);
                }
            }
            EngineClient::Postgres(pg, _) => {
                use postgres::fallible_iterator::FallibleIterator;
                let mut rows = pg
                    .conn
                    .query_raw(
                        "SELECT k, v FROM records ORDER BY k",
                        std::iter::empty::<&[u8]>(),
                    )
                    .unwrap();
                while let Some(r) = rows.next().unwrap() {
                    row(r.get(0), r.get(1));
                }
            }
        }
    }

    pub fn config(&mut self) -> Value {
        match &mut self.engine {
            EngineClient::Sqlite(conn) => {
                let synchronous: u32 = conn
                    .query_row("PRAGMA synchronous", [], |r| r.get(0))
                    .unwrap();
                let journal_mode: String = conn
                    .query_row("PRAGMA journal_mode", [], |r| r.get(0))
                    .unwrap();
                assert_eq!((synchronous, journal_mode.as_str()), (2, "wal"));
                json!({"synchronous": synchronous, "journal_mode": journal_mode, "isolation": "BEGIN DEFERRED (read) / BEGIN IMMEDIATE (write)", "version": rusqlite::version()})
            }
            EngineClient::Redb(_) => {
                json!({"durability": "Immediate", "isolation": "native read snapshots / single writer"})
            }
            EngineClient::Lmdb(..) => json!({"flags": "default sync", "isolation": "native read snapshots / single writer"}),
            EngineClient::Rocks(..) => {
                json!({"sync": true, "wal": true, "isolation": "native snapshots / one writer via driver lock"})
            }
            EngineClient::Postgres(pg, _) => {
                let mut value = json!({"isolation": "SERIALIZABLE READ ONLY (read) / ordered FOR UPDATE (write)", "commit": "client serializes write COMMIT"});
                for key in [
                    "fsync",
                    "synchronous_commit",
                    "full_page_writes",
                    "server_version",
                ] {
                    let setting: String = pg
                        .conn
                        .query_one(format!("SHOW {key}").as_str(), &[])
                        .unwrap()
                        .get(0);
                    if key != "server_version" {
                        assert_eq!(setting, "on");
                    }
                    value[key] = json!(setting);
                }
                value
            }
        }
    }
}

impl ReadTransaction for rusqlite::Transaction<'_> {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error> {
        use rusqlite::OptionalExtension;
        self.prepare_cached("SELECT v FROM records WHERE k=?1")
            .and_then(|mut stmt| stmt.query_row([k], |r| r.get(0)).optional())
            .map_err(Error::Sqlite)
    }
}

impl Transaction for rusqlite::Transaction<'_> {
    fn put(&mut self, k: &Key, v: &[u8]) -> Result<(), Error> {
        self.prepare_cached(SQLITE_PUT)
            .and_then(|mut stmt| stmt.execute(rusqlite::params![k, v]))
            .map(|_| ())
            .map_err(Error::Sqlite)
    }
    fn delete(&mut self, k: &Key) -> Result<(), Error> {
        self.prepare_cached("DELETE FROM records WHERE k=?1")
            .and_then(|mut stmt| stmt.execute([k]))
            .map(|_| ())
            .map_err(Error::Sqlite)
    }
}

impl ReadTransaction for redb::ReadOnlyTable<&[u8], &[u8]> {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error> {
        Ok(ReadableTable::get(self, k.as_slice())
            .unwrap()
            .map(|v| v.value().to_vec()))
    }
}

impl ReadTransaction for redb::Table<'_, &[u8], &[u8]> {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error> {
        Ok(ReadableTable::get(self, k.as_slice())
            .unwrap()
            .map(|v| v.value().to_vec()))
    }
}

impl Transaction for redb::Table<'_, &[u8], &[u8]> {
    fn put(&mut self, k: &Key, v: &[u8]) -> Result<(), Error> {
        self.insert(k.as_slice(), v).unwrap();
        Ok(())
    }
    fn delete(&mut self, k: &Key) -> Result<(), Error> {
        self.remove(k.as_slice()).unwrap();
        Ok(())
    }
}

type LmdbRead<'a, 'b> = (
    heed::Database<heed::types::Bytes, heed::types::Bytes>,
    &'a heed::RoTxn<'b>,
);
impl ReadTransaction for LmdbRead<'_, '_> {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error> {
        Ok(self.0.get(self.1, k).unwrap().map(ToOwned::to_owned))
    }
}

type LmdbWrite<'a, 'b> = (
    heed::Database<heed::types::Bytes, heed::types::Bytes>,
    &'a mut heed::RwTxn<'b>,
);
impl ReadTransaction for LmdbWrite<'_, '_> {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error> {
        Ok(self.0.get(self.1, k).unwrap().map(ToOwned::to_owned))
    }
}
impl Transaction for LmdbWrite<'_, '_> {
    fn put(&mut self, k: &Key, v: &[u8]) -> Result<(), Error> {
        self.0.put(self.1, k, v).unwrap();
        Ok(())
    }
    fn delete(&mut self, k: &Key) -> Result<(), Error> {
        self.0.delete(self.1, k).unwrap();
        Ok(())
    }
}

struct RocksReadTxn<'a> {
    snap: &'a rocksdb::SnapshotWithThreadMode<'a, rocksdb::TransactionDB>,
}

impl ReadTransaction for RocksReadTxn<'_> {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error> {
        Ok(self.snap.get(k).unwrap())
    }
}

impl ReadTransaction for rocksdb::Transaction<'_, rocksdb::TransactionDB> {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error> {
        Ok(rocksdb::Transaction::get(self, k).unwrap())
    }
}

impl Transaction for rocksdb::Transaction<'_, rocksdb::TransactionDB> {
    fn put(&mut self, k: &Key, v: &[u8]) -> Result<(), Error> {
        rocksdb::Transaction::put(self, k, v).unwrap();
        Ok(())
    }
    fn delete(&mut self, k: &Key) -> Result<(), Error> {
        rocksdb::Transaction::delete(self, k).unwrap();
        Ok(())
    }
}

struct Statements {
    get_ro: postgres::Statement,
    get: postgres::Statement,
    put: postgres::Statement,
    delete: postgres::Statement,
}

pub struct PgClient {
    conn: postgres::Client,
    statements: Statements,
}

impl PgClient {
    fn open(socket: &Path) -> Self {
        let mut conn = pg_connect(socket);
        let statements = Statements {
            get_ro: conn
                .prepare("SELECT v FROM records WHERE k=$1")
                .unwrap(),
            get: conn
                .prepare("SELECT v FROM records WHERE k=$1 FOR UPDATE")
                .unwrap(),
            put: conn.prepare(PG_PUT).unwrap(),
            delete: conn.prepare("DELETE FROM records WHERE k=$1").unwrap(),
        };
        Self { conn, statements }
    }
}

struct PgReadTransaction<'a, 'b> {
    txn: &'a mut postgres::Transaction<'b>,
    statements: &'a Statements,
}

impl ReadTransaction for PgReadTransaction<'_, '_> {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error> {
        self.txn
            .query_opt(&self.statements.get_ro, &[&k.as_slice()])
            .map(|r| r.map(|r| r.get(0)))
            .map_err(Error::Postgres)
    }
}

struct PgTransaction<'a, 'b> {
    txn: &'a mut postgres::Transaction<'b>,
    statements: &'a Statements,
}

impl ReadTransaction for PgTransaction<'_, '_> {
    fn get(&mut self, k: &Key) -> Result<Option<Vec<u8>>, Error> {
        self.txn
            .query_opt(&self.statements.get, &[&k.as_slice()])
            .map(|r| r.map(|r| r.get(0)))
            .map_err(Error::Postgres)
    }
}

impl Transaction for PgTransaction<'_, '_> {
    fn put(&mut self, k: &Key, v: &[u8]) -> Result<(), Error> {
        self.txn
            .execute(&self.statements.put, &[&k.as_slice(), &v])
            .map(|_| ())
            .map_err(Error::Postgres)
    }
    fn delete(&mut self, k: &Key) -> Result<(), Error> {
        self.txn
            .execute(&self.statements.delete, &[&k.as_slice()])
            .map(|_| ())
            .map_err(Error::Postgres)
    }
}
