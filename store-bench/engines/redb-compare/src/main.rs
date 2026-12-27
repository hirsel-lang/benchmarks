//! store-bench Tier 1a peer driver.
//!
//! Runs redb's own `redb_bench::benchmark()` (pinned `redb-bench`, unchanged) against one
//! engine per process, through redb's own adapters (`redb-bench-compare/benches/common/mod.rs`,
//! copied verbatim by the Store Makefile and checked against the sha256 in
//! `datasets/MANIFEST.json`). Engine setup mirrors `redb-bench-compare/benches/lmdb_benchmark.rs`
//! line for line, with three differences: `--cache-bytes` replaces its 4 GiB `CACHE_SIZE`; the
//! `sqlite-wal` column sets the persistent `journal_mode=WAL` on the file before redb's SQLite
//! adapter opens it; and SQLite gets the full `--cache-bytes` budget matching peers instead of
//! SQLite's 2 MiB default or a 1/32 slice.
//!
//! After `benchmark()` returns, the driver reopens the engine through the same adapter and
//! computes the store-bench final-state fingerprint (METHOD.md "Fingerprint FP1"): the number
//! of entries and sha256 over `u32le(len k) k u32le(len v) v` in ascending key order.
//! It writes one JSON line per phase plus one `final` line to `--out`.

mod common;
mod witness;

use common::*;
use redb_bench::*;
use sha2::{Digest, Sha256};
use std::io::Write;
use std::os::raw::{c_char, c_int};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Instant;
use witness::Witness;

static SQLITE_CACHE: AtomicUsize = AtomicUsize::new(0);

fn sqlite_cache_kib(cache_bytes: usize) -> usize {
    cache_bytes / 1024
}

/// Runs on every connection redb's adapter opens. Gives SQLite the full `--cache-bytes`
/// budget matching peers (`redb`, `rocksdb`, `fjall`, `hirsel`) instead of a 1/32 slice.
unsafe extern "C" fn sqlite_cache(
    db: *mut rusqlite::ffi::sqlite3,
    _: *mut *mut c_char,
    _: *const rusqlite::ffi::sqlite3_api_routines,
) -> c_int {
    let kib = sqlite_cache_kib(SQLITE_CACHE.load(Ordering::Relaxed));
    let sql = std::ffi::CString::new(format!("PRAGMA cache_size=-{kib}")).unwrap();
    let none = std::ptr::null_mut();
    unsafe { rusqlite::ffi::sqlite3_exec(db, sql.as_ptr(), None, none, none.cast()) }
}

struct Args {
    engine: String,
    dir: PathBuf,
    out: PathBuf,
    cache: usize,
}

fn parse_args() -> Args {
    let mut engine = None;
    let mut dir = None;
    let mut out = None;
    let mut cache = None;
    let mut it = std::env::args().skip(1);
    while let Some(a) = it.next() {
        match a.as_str() {
            "--engine" => engine = it.next(),
            "--dir" => dir = it.next().map(PathBuf::from),
            "--out" => out = it.next().map(PathBuf::from),
            "--cache-bytes" => cache = it.next().map(|v| v.parse().unwrap()),
            other => panic!("unknown argument {other}"),
        }
    }
    Args {
        engine: engine.expect("--engine"),
        dir: dir.expect("--dir"),
        out: out.expect("--out"),
        cache: cache.expect("--cache-bytes"),
    }
}

/// FP1 over the adapter's own reader: every entry with key >= the empty key, in key order.
fn fingerprint<T: BenchDatabase>(db: &T) -> (u64, String) {
    let connection = db.connect();
    let txn = connection.read_transaction();
    let mut reader = txn.get_reader();
    let mut hasher = Sha256::new();
    let mut count = 0u64;
    // LMDB refuses an empty key (MDB_BAD_VALSIZE), so the walk starts at [0x00]: every key
    // the workload writes is 24 or 32 bytes long and so sorts at or after it.
    let first: [u8; 1] = [0];
    let mut iter = reader.range_from(&first);
    while let Some((k, v)) = iter.next() {
        let k = k.as_ref();
        let v = v.as_ref();
        hasher.update((k.len() as u32).to_le_bytes());
        hasher.update(k);
        hasher.update((v.len() as u32).to_le_bytes());
        hasher.update(v);
        count += 1;
    }
    (count, hex(&hasher.finalize()))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn status_kib(field: &str) -> u64 {
    let status = std::fs::read_to_string("/proc/self/status").unwrap_or_default();
    status
        .lines()
        .find(|l| l.starts_with(field))
        .and_then(|l| l.split_whitespace().nth(1))
        .and_then(|n| n.parse().ok())
        .unwrap_or(0)
}

fn cpu_ns() -> u64 {
    let mut usage: libc::rusage = unsafe { std::mem::zeroed() };
    unsafe { libc::getrusage(libc::RUSAGE_SELF, &mut usage) };
    let tv = |t: libc::timeval| t.tv_sec as u64 * 1_000_000_000 + t.tv_usec as u64 * 1_000;
    tv(usage.ru_utime) + tv(usage.ru_stime)
}

fn sqlite_readback(path: &Path) -> serde_json::Value {
    let conn = rusqlite::Connection::open(path).unwrap();
    let q = |sql: &str| -> String {
        conn.query_row(sql, [], |row| {
            row.get::<_, rusqlite::types::Value>(0).map(|v| match v {
                rusqlite::types::Value::Integer(i) => i.to_string(),
                rusqlite::types::Value::Text(t) => t,
                other => format!("{other:?}"),
            })
        })
        .unwrap()
    };
    serde_json::json!({
        "journal_mode": q("PRAGMA journal_mode"),
        "synchronous_fresh_connection": q("PRAGMA synchronous"),
        "cache_size_fresh_connection": q("PRAGMA cache_size"),
        "mmap_size_fresh_connection": q("PRAGMA mmap_size"),
        "sqlite_version": q("select sqlite_version()"),
        "note": "redb's adapter calls PRAGMA synchronous=FULL on its writer after the nosync phase; before it the writer runs at the compile-time default read back here",
    })
}

fn result_json(name: &str, r: &ResultType) -> serde_json::Value {
    match r {
        ResultType::Throughput {
            count,
            duration,
            unit,
        } => {
            let unit = match unit {
                ThroughputUnit::Key => "key",
                ThroughputUnit::Transaction => "txn",
                ThroughputUnit::Scan => "scan",
            };
            serde_json::json!({"phase": name, "kind": "throughput", "count": count,
                "ns": duration.as_nanos() as u64, "unit": unit,
                "rate": *count as f64 / duration.as_secs_f64()})
        }
        ResultType::Latency(d) => {
            serde_json::json!({"phase": name, "kind": "latency", "ns": d.as_nanos() as u64})
        }
        ResultType::SizeInBytes(b) => {
            serde_json::json!({"phase": name, "kind": "size", "bytes": b})
        }
        ResultType::NA => serde_json::json!({"phase": name, "kind": "na"}),
    }
}

fn main() {
    let args = parse_args();
    let cache_size = args.cache;
    std::fs::create_dir_all(&args.dir).unwrap();
    let started = Instant::now();
    let cpu0 = cpu_ns();
    let mut readback = serde_json::json!({});

    let (results, (count, digest)) = match args.engine.as_str() {
        "redb" => {
            let path = args.dir.join("redb.db");
            let mut db = redb::Database::builder()
                .set_cache_size(cache_size)
                .create(&path)
                .unwrap();
            readback = serde_json::json!({"durability": "Durability::Immediate (redb default)", "cache_size": cache_size});
            let results = benchmark(Witness(RedbBenchDatabase::new(&mut db)), &path);
            let fp = fingerprint(&RedbBenchDatabase::new(&mut db));
            (results, fp)
        }
        "lmdb" => {
            let path = args.dir.join("lmdb");
            std::fs::create_dir_all(&path).unwrap();
            let open = |p: &Path| unsafe {
                heed::EnvOpenOptions::new()
                    .map_size(4096 * 1024 * 1024)
                    .open(p)
                    .unwrap()
            };
            readback = serde_json::json!({"flags": "default (no NO_SYNC/NO_META_SYNC) on durable phases", "map_size": 4096u64 * 1024 * 1024});
            let results = benchmark(Witness(HeedBenchDatabase::new(open(&path))), &path);
            let fp = fingerprint(&HeedBenchDatabase::new(open(&path)));
            (results, fp)
        }
        "rocksdb" => {
            let path = args.dir.join("rocksdb");
            let cache = rocksdb::Cache::new_lru_cache(cache_size);
            let write_buffer = rocksdb::WriteBufferManager::new_write_buffer_manager_with_cache(
                cache_size / 2,
                false,
                cache.clone(),
            );
            let mut bb = rocksdb::BlockBasedOptions::default();
            bb.set_block_cache(&cache);
            bb.set_bloom_filter(10.0, false);
            bb.set_cache_index_and_filter_blocks(true);
            bb.set_pin_l0_filter_and_index_blocks_in_cache(false);
            bb.set_pin_top_level_index_and_filter(false);
            let mut opts = rocksdb::Options::default();
            opts.set_block_based_table_factory(&bb);
            opts.set_write_buffer_manager(&write_buffer);
            opts.set_max_write_buffer_size_to_maintain((cache_size / 2) as i64);
            opts.create_if_missing(true);
            opts.set_compression_type(rocksdb::DBCompressionType::None);
            opts.increase_parallelism(
                std::thread::available_parallelism().map_or(1, |n| n.get()) as i32,
            );
            let db = rocksdb::OptimisticTransactionDB::open(&opts, &path).unwrap();
            readback = serde_json::json!({"write_options": "sync=true on durable phases, WAL on", "block_cache": cache_size});
            let results = benchmark(Witness(RocksdbBenchDatabase::new(&db)), &path);
            let fp = fingerprint(&RocksdbBenchDatabase::new(&db));
            (results, fp)
        }
        "fjall" => {
            let path = args.dir.join("fjall");
            let mut db = fjall::SingleWriterTxDatabase::builder(&path)
                .cache_size(cache_size.try_into().unwrap())
                .open()
                .unwrap();
            readback = serde_json::json!({"persist": "redb adapter: SyncAll on durable commits", "cache_size": cache_size});
            let results = benchmark(Witness(FjallBenchDatabase::new(&mut db)), &path);
            let fp = fingerprint(&FjallBenchDatabase::new(&mut db));
            (results, fp)
        }
        "sqlite" | "sqlite-wal" => {
            let path = args.dir.join("sqlite.db");
            SQLITE_CACHE.store(cache_size, Ordering::Relaxed);
            // SAFETY: registered once, before any connection opens.
            let rc = unsafe { rusqlite::ffi::sqlite3_auto_extension(Some(sqlite_cache)) };
            assert_eq!(rc, rusqlite::ffi::SQLITE_OK);
            if args.engine == "sqlite-wal" {
                let conn = rusqlite::Connection::open(&path).unwrap();
                let mode: String = conn
                    .query_row("PRAGMA journal_mode=WAL", [], |row| row.get(0))
                    .unwrap();
                assert_eq!(mode, "wal");
            }
            let results = benchmark(Witness(SqliteBenchDatabase::new(&path)), &path);
            readback = sqlite_readback(&path);
            let fp = fingerprint(&SqliteBenchDatabase::new(&path));
            (results, fp)
        }
        other => panic!("unknown engine {other}"),
    };

    let wall_ns = started.elapsed().as_nanos() as u64;
    let mut out = std::fs::File::create(&args.out).unwrap();
    for (name, r) in &results {
        let mut row = result_json(name, r);
        row["engine"] = serde_json::Value::from(args.engine.clone());
        writeln!(out, "{row}").unwrap();
    }
    let final_row = serde_json::json!({
        "engine": args.engine,
        "phase": "final",
        "count": count,
        "fp1_sha256": digest,
        "reads": witness::reads(),
        "wall_ns": wall_ns,
        "cpu_ns": cpu_ns() - cpu0,
        "vm_hwm_kib": status_kib("VmHWM:"),
        "settings_readback": readback,
    });
    writeln!(out, "{final_row}").unwrap();
    println!("FINAL {} count={count} fp1={digest}", args.engine);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sqlite_cache_matches_full_peer_budget() {
        // 1 GiB cache budget must map to 1,048,576 KiB (not 32 MiB = 32,768 KiB).
        assert_eq!(sqlite_cache_kib(1 << 30), 1024 * 1024);

        let dir = std::env::temp_dir().join(format!("redb-sqlite-cache-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("sqlite.db");

        SQLITE_CACHE.store(1 << 30, Ordering::Relaxed);
        let rc = unsafe { rusqlite::ffi::sqlite3_auto_extension(Some(sqlite_cache)) };
        assert_eq!(rc, rusqlite::ffi::SQLITE_OK);

        let conn = rusqlite::Connection::open(&path).unwrap();
        let mode: String = conn
            .query_row("PRAGMA journal_mode=WAL", [], |row| row.get(0))
            .unwrap();
        assert_eq!(mode, "wal");
        drop(conn);

        let rb = sqlite_readback(&path);
        assert_eq!(rb["journal_mode"], "wal");
        assert_eq!(rb["synchronous_fresh_connection"], "2");
        assert_eq!(rb["cache_size_fresh_connection"], "-1048576");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
