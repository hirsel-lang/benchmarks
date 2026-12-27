//! store-bench YCSB A–F (METHOD.md §12).
//!
//!   ycsb gen   --dir TRACES --records R --ops N --open M --seed S
//!   ycsb model --dir TRACES
//!   ycsb run   --engine E --dir TRACES --data DIR --lat DIR [--pg-socket DIR]
//!
//! `gen` writes the pre-generated traces every engine replays: load.trace (R inserts) and
//! {a,b,c,d,e,f}.trace (N closed-loop ops then M open-loop ops of that workload), plus
//! traces.json with their sha256s. tools/run.py writes {w}.sched (target/latency schedule, M
//! intended send times) beside them.
//!
//! `model` and `run` replay the stages in YCSB's documented order: load, A, B, C, F, D, a fresh
//! store and reload, E. Each workload stage is a closed-loop pass over its first N ops
//! (throughput and service time) and an open-loop pass over its last M ops, each issued at its
//! scheduled time (latency from intended send time). They print JSON lines: a `pass` row per
//! pass with its read digest, a `state` row after every stage with its count and FP1. `run`
//! writes each pass's per-op (intended, start, end, op) records to --lat/<stage>-<pass>.lat.

mod workload;
mod model;
mod peers;
mod trace;

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};
use trace::{Digest, Op};

pub const STAGES: [&str; 8] = ["load", "a", "b", "c", "f", "d", "reload", "e"];
pub const WORKLOADS: [char; 6] = ['a', 'b', 'c', 'd', 'e', 'f'];
pub const LOAD_CHUNK: usize = 10_000;

struct Args(Vec<String>);

impl Args {
    fn get(&self, name: &str) -> Option<String> {
        self.0.iter().position(|a| a == name).map(|i| self.0[i + 1].clone())
    }
    fn req(&self, name: &str) -> String {
        self.get(name).unwrap_or_else(|| panic!("{name} is required"))
    }
}

fn emit(row: serde_json::Value) {
    let mut out = std::io::stdout().lock();
    writeln!(out, "{row}").unwrap();
    out.flush().unwrap();
}

fn gen_cmd(a: &Args) {
    let dir = PathBuf::from(a.req("--dir"));
    let records: i64 = a.req("--records").parse().unwrap();
    let ops: i64 = a.req("--ops").parse().unwrap();
    let open: i64 = a.req("--open").parse().unwrap();
    let seed: u64 = a.req("--seed").parse().unwrap();
    std::fs::create_dir_all(&dir).unwrap();
    let mut files = serde_json::Map::new();
    let mut write = |name: String, ops: &[Op]| {
        let mut raw = Vec::with_capacity(ops.len() * trace::RECORD);
        for o in ops {
            trace::encode(o, &mut raw);
        }
        std::fs::write(dir.join(&name), &raw).unwrap();
        use sha2::Digest as _;
        let h = sha2::Sha256::digest(&raw);
        files.insert(name, serde_json::Value::from(h.iter().map(|b| format!("{b:02x}")).collect::<String>()));
    };
    write("load.trace".into(), &workload::load(records, seed));
    for (i, w) in WORKLOADS.iter().enumerate() {
        let t = workload::transactions(*w, records, ops + open, seed.wrapping_add(1 + i as u64));
        write(format!("{w}.trace"), &t);
    }
    let manifest = serde_json::json!({
        "records": records, "closed_ops": ops, "open_ops": open, "seed": seed,
        "stage_seeds": "load: seed; workload i of a..f: seed + 1 + i",
        "value_bytes": trace::VALUE_BYTES, "files": files,
    });
    std::fs::write(dir.join("traces.json"), serde_json::to_string_pretty(&manifest).unwrap()).unwrap();
    println!("{manifest}");
}

struct Stage {
    name: &'static str,
    ops: Vec<Op>,
    open: Vec<u64>,
}

fn stages(dir: &Path) -> Vec<Stage> {
    STAGES
        .iter()
        .map(|&name| {
            if name == "load" || name == "reload" {
                return Stage { name, ops: trace::read_trace(&dir.join("load.trace")), open: vec![] };
            }
            let ops = trace::read_trace(&dir.join(format!("{name}.trace")));
            let open = trace::read_schedule(&dir.join(format!("{name}.sched")));
            assert!(open.len() <= ops.len(), "{name}: schedule longer than the trace");
            Stage { name, ops, open }
        })
        .collect()
}

fn model_cmd(a: &Args) {
    let dir = PathBuf::from(a.req("--dir"));
    let mut m = model::Model::default();
    for st in stages(&dir) {
        if st.name == "reload" {
            m.clear();
        }
        let closed = st.ops.len() - st.open.len();
        let passes: Vec<(&str, &[Op])> = if st.open.is_empty() {
            vec![("load", &st.ops[..])]
        } else {
            vec![("closed", &st.ops[..closed]), ("open", &st.ops[closed..])]
        };
        for (pass, ops) in passes {
            let mut d = Digest::default();
            for o in ops {
                m.apply(o, &mut d);
            }
            emit(serde_json::json!({"engine": "model", "stage": st.name, "kind": "pass", "pass": pass,
                                    "ops": ops.len(), "digest": d.json()}));
        }
        let (count, fp1) = m.fp1();
        emit(serde_json::json!({"engine": "model", "stage": st.name, "kind": "state",
                                "count": count, "fp1_sha256": fp1}));
    }
}

fn exec(e: &mut dyn peers::Engine, o: &Op, d: &mut Digest) {
    match o.op {
        trace::READ => d.read(e.read(&o.key)),
        trace::UPDATE => e.update(&o.key, &trace::value(o.value_seed)),
        trace::INSERT => e.insert(&o.key, &trace::value(o.value_seed)),
        trace::SCAN => e.scan(&o.key, o.scan_len as usize, d),
        trace::RMW => {
            let v = trace::value(o.value_seed);
            d.read(e.rmw(&o.key, &v));
        }
        _ => unreachable!(),
    }
}

fn wait_until(t0: Instant, ns: u64) {
    let due = t0 + Duration::from_nanos(ns);
    loop {
        let now = Instant::now();
        if now >= due {
            return;
        }
        let left = due - now;
        if left > Duration::from_micros(200) {
            std::thread::sleep(left - Duration::from_micros(100));
        } else {
            std::hint::spin_loop();
        }
    }
}

fn run_cmd(a: &Args) {
    let engine = a.req("--engine");
    let dir = PathBuf::from(a.req("--dir"));
    let data = PathBuf::from(a.req("--data"));
    let lat = PathBuf::from(a.req("--lat"));
    let pg = a.get("--pg-socket");
    let cache: usize = a.req("--cache-bytes").parse().unwrap();
    std::fs::create_dir_all(&lat).unwrap();
    let all = stages(&dir);
    let mut round = 0;
    let mut e = peers::open(&engine, &data.join(format!("db{round}")), cache, pg.as_deref());
    emit(serde_json::json!({"engine": engine, "kind": "config", "readback": e.readback(),
                            "load_chunk": LOAD_CHUNK, "clients": 1}));
    for st in &all {
        if st.name == "reload" {
            drop(e);
            let _ = std::fs::remove_dir_all(data.join(format!("db{round}")));
            round += 1;
            e = peers::open(&engine, &data.join(format!("db{round}")), cache, pg.as_deref());
        }
        if st.open.is_empty() {
            let mut commits = 0;
            let mut ns = 0;
            for chunk in st.ops.chunks(LOAD_CHUNK) {
                let rows: Vec<(Vec<u8>, Vec<u8>)> =
                    chunk.iter().map(|o| (o.key.clone(), trace::value(o.value_seed))).collect();
                let t0 = Instant::now();
                e.load(&rows);
                ns += t0.elapsed().as_nanos() as u64;
                commits += 1;
            }
            emit(serde_json::json!({"engine": engine, "stage": st.name, "kind": "pass", "pass": "load",
                                    "ops": st.ops.len(), "ns": ns, "commits": commits,
                                    "digest": Digest::default().json()}));
        } else {
            let closed = st.ops.len() - st.open.len();
            for pass in ["closed", "open"] {
                let (ops, sched): (&[Op], Option<&[u64]>) = if pass == "closed" {
                    (&st.ops[..closed], None)
                } else {
                    (&st.ops[closed..], Some(&st.open[..]))
                };
                let mut d = Digest::default();
                let mut recs: Vec<u8> = Vec::with_capacity(ops.len() * 32);
                let t0 = Instant::now();
                for (i, o) in ops.iter().enumerate() {
                    let intended = match sched {
                        Some(s) => {
                            wait_until(t0, s[i]);
                            s[i]
                        }
                        None => t0.elapsed().as_nanos() as u64,
                    };
                    let start = (t0.elapsed().as_nanos() as u64).max(intended);
                    exec(e.as_mut(), o, &mut d);
                    let end = t0.elapsed().as_nanos() as u64;
                    for w in [intended, start, end, o.op as u64] {
                        recs.extend_from_slice(&w.to_le_bytes());
                    }
                }
                let ns = t0.elapsed().as_nanos() as u64;
                std::fs::write(lat.join(format!("{}-{pass}.lat", st.name)), &recs).unwrap();
                emit(serde_json::json!({"engine": engine, "stage": st.name, "kind": "pass", "pass": pass,
                                        "ops": ops.len(), "ns": ns, "digest": d.json()}));
            }
        }
        let (count, fp1) = e.fp1();
        emit(serde_json::json!({"engine": engine, "stage": st.name, "kind": "state",
                                "count": count, "fp1_sha256": fp1}));
    }
}

fn main() {
    let argv: Vec<String> = std::env::args().collect();
    let a = Args(argv[2..].to_vec());
    match argv.get(1).map(String::as_str) {
        Some("gen") => gen_cmd(&a),
        Some("model") => model_cmd(&a),
        Some("run") => run_cmd(&a),
        _ => {
            eprintln!("usage: ycsb gen|model|run ...");
            std::process::exit(2);
        }
    }
}
