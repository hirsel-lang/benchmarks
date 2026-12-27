//! Tier 1c native peer driver. Inputs are immutable and shared across engines.
mod financial;
mod peers;
mod tatp;
#[allow(dead_code)]
#[path = "../../ycsb/src/trace.rs"]
mod trace;

use financial::Operation;
use peers::{Database, Error};
use serde_json::json;
use std::{
    env, fs,
    io::{BufWriter, Write},
    path::Path,
    sync::{
        Barrier, Mutex, OnceLock,
        atomic::AtomicU64,
    },
    thread,
    time::{Duration, Instant},
};

const CHUNK: usize = 2000;
const RETRY_LIMIT: u64 = 1000;

struct Sample {
    latency: [u64; 4],
    receipt: [u64; 6],
}

fn wait_until(due: Instant) {
    while let Some(left) = due.checked_duration_since(Instant::now()) {
        if left > Duration::from_micros(200) {
            thread::sleep(left - Duration::from_micros(100));
        } else {
            std::hint::spin_loop();
        }
    }
}

fn ns(origin: Instant) -> u64 {
    origin.elapsed().as_nanos() as u64
}

fn word(bytes: &[u8]) -> u64 {
    u64::from_le_bytes(bytes.try_into().unwrap())
}

fn mono_ns() -> u64 {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // CLOCK_MONOTONIC shares the host time base with the tracepoint timestamps.
    assert_eq!(
        unsafe { libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts) },
        0
    );
    ts.tv_sec as u64 * 1_000_000_000 + ts.tv_nsec as u64
}

fn run_pass(
    db: &Database,
    workload: &str,
    operations: &[Operation],
    start_id: usize,
    schedule: &[u64],
    clients: usize,
    order: &AtomicU64,
) -> (Vec<Sample>, u64, u64, u64) {
    let barrier = Barrier::new(clients + 1);
    let origin = OnceLock::new();
    let serial = (workload == "tatp" && db.is_postgres()).then(|| Mutex::new(()));
    let smallbank = workload == "smallbank";
    let mut begin = 0;
    let mut end = 0;
    let samples = thread::scope(|scope| {
        let connections = (0..clients).map(|_| db.client()).collect::<Vec<_>>();
        let jobs = connections
            .into_iter()
            .enumerate()
            .map(|(worker, mut client)| {
                let barrier = &barrier;
                let origin = &origin;
                let serial = &serial;
                scope.spawn(move || {
                    let mut samples = Vec::with_capacity(operations.len().div_ceil(clients));
                    barrier.wait();
                    barrier.wait();
                    let origin = *origin.get().unwrap();
                    for i in (worker..operations.len()).step_by(clients) {
                        let op = operations[i];
                        let due = if schedule.is_empty() {
                            ns(origin)
                        } else {
                            schedule[i]
                        };
                        wait_until(origin + Duration::from_nanos(due));
                        let start = ns(origin);
                        let mut retries = 0;
                        let read_only = if workload == "tatp" {
                            tatp::is_read_only(op)
                        } else {
                            financial::is_read_only(op, smallbank)
                        };
                        let (seq, (committed, observed, writes)) = loop {
                            let attempt = if read_only {
                                client.read_transaction(order, |tx| {
                                    if workload == "tatp" {
                                        return tatp::apply_read(tx, op);
                                    }
                                    let keys = op.keys(smallbank);
                                    let rows = keys
                                        .iter()
                                        .map(|key| {
                                            let value = tx
                                                .get(&key.to_be_bytes())?
                                                .expect("missing account");
                                            Ok((
                                                *key,
                                                value.try_into().expect("invalid account width"),
                                            ))
                                        })
                                        .collect::<Result<Vec<_>, Error>>()?;
                                    let result = financial::apply(op, smallbank, &rows);
                                    debug_assert!(result.writes.is_empty());
                                    Ok((result.committed, result.observed, 0))
                                })
                            } else {
                                let gate = serial.as_ref().map(|lock| lock.lock().unwrap());
                                let res = client.transaction(order, |tx| {
                                    if workload == "tatp" {
                                        let (committed, observed, writes) = tatp::apply(tx, op)?;
                                        return Ok(((committed, observed, writes), writes != 0));
                                    }
                                    let keys = op.keys(smallbank);
                                    let rows = keys
                                        .iter()
                                        .map(|key| {
                                            let value = tx
                                                .get(&key.to_be_bytes())?
                                                .expect("missing account");
                                            Ok((
                                                *key,
                                                value.try_into().expect("invalid account width"),
                                            ))
                                        })
                                        .collect::<Result<Vec<_>, Error>>()?;
                                    let result = financial::apply(op, smallbank, &rows);
                                    for (key, value) in &result.writes {
                                        tx.put(&key.to_be_bytes(), value)?;
                                    }
                                    let writes = result.writes.len() as u64;
                                    Ok((
                                        (result.committed, result.observed, writes),
                                        writes != 0,
                                    ))
                                });
                                drop(gate);
                                res
                            };
                            match attempt {
                                Ok(result) => break result,
                                Err(err) if err.retryable() && retries < RETRY_LIMIT => {
                                    retries += 1;
                                    thread::sleep(Duration::from_micros(50));
                                }
                                Err(err) => panic!(
                                    "transaction {} failed after {retries} retries: {err:?}",
                                    i + start_id
                                ),
                            }
                        };
                        samples.push(Sample {
                            latency: [due, start, ns(origin), op.kind],
                            receipt: [
                                (i + start_id) as u64,
                                seq,
                                u64::from(committed),
                                observed,
                                writes,
                                retries,
                            ],
                        });
                    }
                    samples
                })
            })
            .collect::<Vec<_>>();
        barrier.wait();
        begin = mono_ns();
        origin.set(Instant::now()).unwrap();
        barrier.wait();
        let mut samples = Vec::with_capacity(operations.len());
        for job in jobs {
            samples.extend(job.join().unwrap());
        }
        end = mono_ns();
        samples
    });
    let elapsed = samples
        .iter()
        .map(|sample| sample.latency[2])
        .max()
        .unwrap();
    (samples, elapsed, begin, end)
}

fn save<const N: usize>(path: &Path, records: impl IntoIterator<Item = [u64; N]>) {
    let mut output = BufWriter::new(fs::File::create(path).unwrap());
    for record in records {
        for word in record {
            output.write_all(&word.to_le_bytes()).unwrap();
        }
    }
    output.flush().unwrap();
}

fn main() {
    let args = env::args().skip(1).collect::<Vec<_>>();
    assert!(
        (6..=7).contains(&args.len()),
        "ENGINE WORKDIR WORKLOAD CLIENTS CLOSED_OPS CACHE_BYTES [PG_SOCKET]"
    );
    let work = Path::new(&args[1]);
    let workload = args[2].as_str();
    assert!(matches!(workload, "smallbank" | "transfer" | "tatp"));
    let row_length = if workload == "tatp" {
        tatp::ROW_LENGTH
    } else {
        24
    };
    let clients = args[3].parse().unwrap();
    let closed: usize = args[4].parse().unwrap();
    let raw = fs::read(work.join("load.bin")).unwrap();
    assert_eq!(raw.len() % row_length, 0);
    let input = fs::read(work.join("ops.bin")).unwrap();
    let operations = input
        .chunks_exact(32)
        .map(Operation::decode)
        .collect::<Vec<_>>();
    let schedule = fs::read(work.join("open.sched")).unwrap();
    let schedule = schedule.chunks_exact(8).map(word).collect::<Vec<_>>();
    assert_eq!(operations.len(), closed + schedule.len());
    let db = Database::open(
        &args[0],
        work,
        args[5].parse().unwrap(),
        clients,
        args.get(6).map(Path::new),
    );
    let mut client = db.client();
    println!("{}", json!({"kind": "config", "settings": client.config()}));
    let load_start = mono_ns();
    let load_order = AtomicU64::new(0);
    for batch in raw.chunks(CHUNK * row_length) {
        client
            .transaction(&load_order, |tx| {
                for row in batch.chunks_exact(row_length) {
                    tx.put(row[..8].try_into().unwrap(), &row[8..])?;
                }
                Ok(((), true))
            })
            .unwrap();
    }
    let load_end = mono_ns();
    println!(
        "{}",
        json!({"kind": "load", "count": raw.len() / row_length, "start": load_start, "end": load_end})
    );
    let order = AtomicU64::new(1);
    for (name, from, to, schedule) in [
        ("closed", 0, closed, &[][..]),
        ("open", closed, operations.len(), schedule.as_slice()),
    ] {
        let (mut samples, elapsed, begin, end) = run_pass(
            &db,
            workload,
            &operations[from..to],
            from,
            schedule,
            clients,
            &order,
        );
        samples.sort_unstable_by_key(|sample| sample.receipt[0]);
        save(
            &work.join(format!("{name}.lat")),
            samples.iter().map(|s| s.latency),
        );
        save(
            &work.join(format!("{name}.receipt")),
            samples.into_iter().map(|s| s.receipt),
        );
        println!(
            "{}",
            json!({"kind": name, "ns": elapsed, "start": begin, "end": end})
        );
    }
    let mut fp = trace::Fp1::new();
    let mut total = 0i64;
    let mut min = i64::MAX;
    client.scan(|key, value| {
        fp.add(key, value);
        if workload != "tatp" {
            let (c, s) = financial::decode(value.try_into().unwrap());
            total += c + s;
            min = min.min(c);
        }
    });
    let (count, digest) = fp.finish();
    println!(
        "{}",
        json!({"kind": "state", "count": count, "fp1": digest, "balance": total, "min": min})
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tatp_key(id: u64, tag: u64) -> [u8; 8] {
        ((id << 8) | tag).to_be_bytes()
    }

    #[test]
    fn tatp_read_only_classification_matches_80pct_read_queries() {
        for kind in 0..=2 {
            assert!(tatp::is_read_only(Operation { kind, a: 1, b: 1, amount: 0 }));
        }
        for kind in 3..=6 {
            assert!(!tatp::is_read_only(Operation { kind, a: 1, b: 1, amount: 0 }));
        }
        assert!(financial::is_read_only(Operation { kind: 1, a: 1, b: 1, amount: 0 }, true));
        assert!(!financial::is_read_only(Operation { kind: 1, a: 1, b: 1, amount: 0 }, false));
        assert!(!financial::is_read_only(Operation { kind: 0, a: 1, b: 1, amount: 0 }, true));
    }

    #[test]
    fn embedded_peers_serve_tatp_reads_via_read_transactions() {
        use std::collections::BTreeMap;

        let base = std::env::temp_dir().join(format!("oltp-ro-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&base);
        for engine in ["sqlite-wal", "redb", "lmdb", "rocksdb"] {
            let dir = base.join(engine);
            fs::create_dir_all(&dir).unwrap();
            let db = Database::open(engine, &dir, 16 << 20, 4, None);
            let mut writer = db.client();
            let load_order = AtomicU64::new(0);
            let mut initial: BTreeMap<[u8; 8], [u8; 64]> = BTreeMap::new();
            for id in 1u64..=3 {
                let mut sub = [0u8; 64];
                sub[0..15].copy_from_slice(format!("{id:015}").as_bytes());
                sub[15] = 1;
                let mut fac = [0u8; 64];
                fac[0] = 1;
                let mut cf = [0u8; 64];
                cf[0] = 20;
                cf[1..16].copy_from_slice(b"000000000000042");
                let mut acc = [0u8; 64];
                acc[0..10].copy_from_slice(b"abcdefghij");
                let mut idx = [0u8; 64];
                idx[0..8].copy_from_slice(&id.to_le_bytes());
                for (tag, val) in [(0, sub), (1, acc), (5, fac), (9, cf), (21, idx)] {
                    initial.insert(tatp_key(id, tag), val);
                }
            }
            writer
                .transaction(&load_order, |tx| {
                    for (k, v) in &initial {
                        tx.put(k, v)?;
                    }
                    Ok(((), true))
                })
                .unwrap();

            // Mixed 80% read-only / 20% write TATP workload across 4 concurrent clients on 3 hot subscribers.
            let mut ops = Vec::with_capacity(100);
            for i in 0u64..100 {
                let id = (i % 3) + 1;
                let op = match i % 5 {
                    0 | 1 => Operation { kind: 0, a: id, b: 1, amount: 0 },
                    2 => Operation { kind: 1, a: id, b: 1 | (0 << 8) | (5 << 16), amount: 0 },
                    3 => Operation { kind: 2, a: id, b: 1, amount: 0 },
                    _ => Operation { kind: 4, a: id, b: 1, amount: 1000 + i },
                };
                ops.push(op);
            }
            let order = AtomicU64::new(1);
            let (mut samples, _, _, _) = run_pass(&db, "tatp", &ops, 0, &[], 4, &order);
            assert_eq!(samples.len(), ops.len());

            // Serial replay in recorded `seq` order must match every observed read and final FP1!
            samples.sort_by_key(|s| s.receipt[1]);
            let mut model = initial.clone();
            let mut last_seq = 0u64;
            for s in &samples {
                let id = s.receipt[0] as usize;
                let seq = s.receipt[1];
                assert!(seq > last_seq, "{engine}: non-monotonic seq {seq} <= {last_seq}");
                last_seq = seq;
                let op = ops[id];
                let (want_ok, want_obs, want_w) = match op.kind {
                    0 => {
                        let sub = &model[&tatp_key(op.a, 0)];
                        let d = sub[..53].iter().fold(1u64, |acc, &b| acc.wrapping_mul(131).wrapping_add(u64::from(b)));
                        (1u64, d, 0u64)
                    }
                    1 => {
                        let cf = &model[&tatp_key(op.a, 9)];
                        let d = cf[1..16].iter().fold(1u64, |acc, &b| acc.wrapping_mul(131).wrapping_add(u64::from(b)));
                        (1u64, d, 0u64)
                    }
                    2 => {
                        let acc = &model[&tatp_key(op.a, 1)];
                        let d = acc[..10].iter().fold(1u64, |acc, &b| acc.wrapping_mul(131).wrapping_add(u64::from(b)));
                        (1u64, d, 0u64)
                    }
                    4 => {
                        let sub = model.get_mut(&tatp_key(op.a, 0)).unwrap();
                        let cur = u32::from_le_bytes(sub[49..53].try_into().unwrap());
                        let tgt = op.amount as u32;
                        let w = if cur != tgt {
                            sub[49..53].copy_from_slice(&tgt.to_le_bytes());
                            1u64
                        } else {
                            0u64
                        };
                        (1u64, 1u64, w)
                    }
                    _ => unreachable!(),
                };
                assert_eq!(
                    (s.receipt[2], s.receipt[3], s.receipt[4]),
                    (want_ok, want_obs, want_w),
                    "{engine} op #{id} (kind={}, seq={seq}) replay mismatch",
                    op.kind
                );
            }

            // Final DB FP1 must match model FP1.
            let mut db_fp = trace::Fp1::new();
            writer.scan(|k, v| db_fp.add(k, v));
            let mut model_fp = trace::Fp1::new();
            for (k, v) in &model {
                model_fp.add(k, v);
            }
            assert_eq!(db_fp.finish(), model_fp.finish(), "{engine} FP1 mismatch");

            // Verify concurrent read_transaction on two threads does not block on write locks
            // (both threads hold active read transactions simultaneously across a barrier).
            let ro_barrier = Barrier::new(2);
            let ro_order = AtomicU64::new(1000);
            thread::scope(|s| {
                let mut r1 = db.client();
                let mut r2 = db.client();
                let ro_barrier = &ro_barrier;
                let ro_order = &ro_order;
                let t1 = s.spawn(move || {
                    r1.read_transaction(ro_order, |tx1| {
                        assert!(tx1.get(&tatp_key(1, 0))?.is_some());
                        ro_barrier.wait();
                        assert!(tx1.get(&tatp_key(2, 0))?.is_some());
                        Ok(())
                    })
                    .unwrap();
                });
                let t2 = s.spawn(move || {
                    r2.read_transaction(ro_order, |tx2| {
                        ro_barrier.wait();
                        assert!(tx2.get(&tatp_key(1, 0))?.is_some());
                        Ok(())
                    })
                    .unwrap();
                });
                t1.join().unwrap();
                t2.join().unwrap();
            });
        }
        let _ = fs::remove_dir_all(&base);
    }
}
