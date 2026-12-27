//! The keynote2 transfer workload shared by the native Rust SDK drivers: upstream's pair stream,
//! worker windows, account deltas and the result record the launchers read.
use std::collections::{BTreeMap, HashMap};
use std::fmt::Write as _;
use std::path::{Path, PathBuf};
use std::sync::{Barrier, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub struct Args(HashMap<String, String>);

impl Args {
    pub fn parse() -> Self {
        let mut map = HashMap::new();
        let mut items = std::env::args().skip(1).peekable();
        while let Some(key) = items.next() {
            let Some(key) = key.strip_prefix("--") else {
                map.insert("phase".into(), key);
                continue;
            };
            let value = match items.peek() {
                Some(next) if !next.starts_with("--") => items.next().unwrap(),
                _ => "1".into(),
            };
            map.insert(key.into(), value);
        }
        Self(map)
    }

    pub fn text(&self, key: &str, default: &str) -> String {
        self.0.get(key).cloned().unwrap_or_else(|| default.into())
    }

    pub fn number<T: std::str::FromStr>(&self, key: &str, default: T) -> T {
        self.optional(key).unwrap_or(default)
    }

    pub fn optional<T: std::str::FromStr>(&self, key: &str) -> Option<T> {
        let text = self.0.get(key)?;
        Some(text.parse().unwrap_or_else(|_| fail(&format!("--{key} {text}"))))
    }

    pub fn flag(&self, key: &str) -> bool {
        self.0.get(key).is_some_and(|v| v != "0" && v != "false")
    }

    pub fn path(&self, key: &str) -> Option<PathBuf> {
        self.0.get(key).map(PathBuf::from)
    }
}

pub fn fail(message: &str) -> ! {
    eprintln!("keynote2: {message}");
    std::process::exit(2)
}

/// zipf.ts mulberry32. `t` is a JS number that is never wrapped, so it stays an f64 here and
/// loses the same low bits once it passes 2^53.
pub struct Rng {
    t: f64,
}

impl Rng {
    pub fn new(seed: u32) -> Self {
        Self { t: f64::from(seed) }
    }

    pub fn next(&mut self) -> f64 {
        self.t += 1_831_565_813.0;
        let t = self.t.rem_euclid(4_294_967_296.0) as u32;
        let mut r = (t ^ (t >> 15)).wrapping_mul(1 | t);
        r ^= r.wrapping_add((r ^ (r >> 7)).wrapping_mul(61 | r));
        f64::from(r ^ (r >> 14)) / 4_294_967_296.0
    }
}

pub struct Pairs {
    pub from: Vec<u32>,
    pub to: Vec<u32>,
}

impl Pairs {
    /// runner.ts precomputeZipfTransferPairs at alpha 0: a uniform pick and pickTwoDistinct.
    pub fn uniform(accounts: u32, count: usize) -> Self {
        let mut rng = Rng::new(0x1234_5678);
        let mut pick = || (rng.next() * f64::from(accounts)) as u32;
        let (mut from, mut to) = (Vec::with_capacity(count), Vec::with_capacity(count));
        for _ in 0..count {
            let a = pick();
            let mut b = pick();
            let mut spins = 0;
            while b == a && spins < 32 {
                spins += 1;
                b = pick();
            }
            from.push(a);
            to.push(b);
        }
        Self { from, to }
    }

    /// Every `from`, then every `to`, as little-endian u32.
    pub fn write(&self, path: &Path) {
        let mut bytes = Vec::with_capacity(self.from.len() * 8);
        for value in self.from.iter().chain(&self.to) {
            bytes.extend_from_slice(&value.to_le_bytes());
        }
        std::fs::write(path, bytes).unwrap_or_else(|e| fail(&format!("{}: {e}", path.display())));
    }
}

/// One finished transfer as a session reports it: `Err` carries the failure class.
pub type Finished = (u64, Result<(), String>);

/// A client connection the window drives. `poll` returns once something finished or `until`
/// passed, and never reports a tag twice.
pub trait Session {
    fn start(&mut self, tag: u64, from: u32, to: u32) -> Result<(), String>;
    fn poll(&mut self, until: Instant, done: &mut Vec<Finished>);
}

pub struct Plan {
    pub accounts: u32,
    pub clients: usize,
    pub offset: usize,
    pub total: usize,
    pub depth: usize,
    pub seconds: f64,
    pub warmup: f64,
    pub ops: Option<u64>,
    pub timeout: Duration,
    pub gate: Option<PathBuf>,
    pub out: PathBuf,
    pub oracle: bool,
}

impl Plan {
    pub fn from(args: &Args) -> Self {
        let clients = args.number("clients", 32);
        let depth = match args.text("depth", "off").as_str() {
            "off" => 1,
            text => text.parse().unwrap_or_else(|_| fail("--depth off|N")),
        };
        Self {
            accounts: args.number("accounts", 100_000),
            clients,
            offset: args.number("offset", 0),
            total: args.number("total", clients),
            depth,
            seconds: args.number("seconds", 0.0),
            warmup: args.number("warmup", 0.0),
            ops: args.optional("ops"),
            timeout: Duration::from_millis(args.number("timeout-ms", 15_000)),
            gate: args.path("gate"),
            out: args.path("out").unwrap_or_else(|| fail("--out")),
            oracle: args.flag("oracle"),
        }
    }
}

#[derive(Default)]
pub struct Tally {
    pub window: u64,
    pub total: u64,
    pub latencies_us: Vec<u64>,
    pub failures: BTreeMap<String, u64>,
    pub warmup_failures: BTreeMap<String, u64>,
    pub deltas: Vec<i64>,
}

impl Tally {
    fn merge(&mut self, other: Tally) {
        self.window += other.window;
        self.total += other.total;
        self.latencies_us.extend(other.latencies_us);
        for (key, n) in other.failures {
            *self.failures.entry(key).or_default() += n;
        }
        for (key, n) in other.warmup_failures {
            *self.warmup_failures.entry(key).or_default() += n;
        }
        if self.deltas.is_empty() {
            self.deltas = other.deltas;
        } else {
            for (sum, d) in self.deltas.iter_mut().zip(other.deltas) {
                *sum += d;
            }
        }
    }
}

/// One runner.ts `run()` for one worker. Its pair index starts at the worker's slice again.
fn window<S: Session>(
    session: &mut S,
    pairs: &Pairs,
    plan: &Plan,
    worker: usize,
    seconds: f64,
    tally: &mut Tally,
) -> BTreeMap<String, u64> {
    let per_worker = (pairs.from.len() / plan.total).max(1);
    let mut index = worker * per_worker;
    let mut failures = BTreeMap::new();
    let start = Instant::now();
    let end = match plan.ops {
        Some(_) => start + Duration::from_secs(1 << 30),
        None => start + Duration::from_secs_f64(seconds),
    };
    let mut launched = 0u64;
    let mut tag = 0u64;
    let mut flight: HashMap<u64, (Instant, u32, u32)> = HashMap::new();
    let mut done = Vec::new();
    let succeed = |tally: &mut Tally, t0: Instant, from: u32, to: u32| {
        let t1 = Instant::now();
        if plan.oracle {
            tally.deltas[from as usize] -= 1;
            tally.deltas[to as usize] += 1;
        }
        tally.total += 1;
        if t1 <= end {
            tally.window += 1;
            tally.latencies_us.push((t1 - t0).as_micros().max(1) as u64);
        }
    };
    loop {
        let open = |launched| Instant::now() < end && plan.ops.is_none_or(|n| launched < n);
        while open(launched) && flight.len() < plan.depth {
            if index >= pairs.from.len() {
                index = 0;
            }
            let (from, to) = (pairs.from[index], pairs.to[index]);
            index += 1;
            launched += 1;
            let t0 = Instant::now();
            if from == to {
                succeed(tally, t0, from, to);
                continue;
            }
            tag += 1;
            match session.start(tag, from, to) {
                Ok(()) => drop(flight.insert(tag, (t0, from, to))),
                Err(class) => *failures.entry(class).or_default() += 1,
            }
        }
        if flight.is_empty() && !open(launched) {
            return failures;
        }
        let oldest = flight.values().map(|(t0, ..)| *t0).min();
        let mut until = oldest.map_or(end, |t0| t0 + plan.timeout);
        if open(launched) {
            until = until.min(end);
        }
        session.poll(until, &mut done);
        for (tag, result) in done.drain(..) {
            let Some((t0, from, to)) = flight.remove(&tag) else {
                continue;
            };
            match result {
                Ok(()) => succeed(tally, t0, from, to),
                Err(class) => *failures.entry(class).or_default() += 1,
            }
        }
        let now = Instant::now();
        flight.retain(|_, (t0, ..)| {
            let late = *t0 + plan.timeout <= now;
            if late {
                let class = format!("timed out after {}ms", plan.timeout.as_millis());
                *failures.entry(class).or_default() += 1;
            }
            !late
        });
    }
}

fn wait_gate(gate: &Path, out: &Path) {
    let ready = PathBuf::from(format!("{}.ready", out.display()));
    std::fs::write(&ready, "ready").unwrap_or_else(|e| fail(&format!("{e}")));
    while !gate.exists() {
        std::thread::sleep(Duration::from_millis(10));
    }
    let epoch: u64 = std::fs::read_to_string(gate)
        .ok()
        .and_then(|t| t.trim().parse().ok())
        .unwrap_or_else(|| fail("gate holds no start time"));
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_millis() as u64;
    if epoch <= now {
        fail("missed split benchmark start");
    }
    std::thread::sleep(Duration::from_millis(epoch - now));
}

fn cpu_seconds() -> f64 {
    let stat = std::fs::read_to_string("/proc/self/stat").unwrap_or_default();
    let fields: Vec<&str> = stat.rsplit_once(')').map_or("", |(_, rest)| rest).split_whitespace().collect();
    let ticks = |i: usize| fields.get(i).and_then(|v| v.parse::<f64>().ok()).unwrap_or(0.0);
    (ticks(11) + ticks(12)) / 100.0
}

pub struct Outcome {
    pub tally: Tally,
    pub cpu_percent: f64,
    pub measured: f64,
}

/// Opens every client, runs the warmup and measured windows on one thread per client, and
/// drains each before the next.
pub fn run<S, F>(plan: &Plan, pairs: &Pairs, open: F) -> Outcome
where
    S: Session,
    F: Fn(usize) -> Result<S, String> + Sync,
{
    let opened = Barrier::new(plan.clients + 1);
    let warmed = Barrier::new(plan.clients + 1);
    let gated = Barrier::new(plan.clients + 1);
    let tallies = Mutex::new(Vec::new());
    let mut cpu = (0.0, Instant::now());
    std::thread::scope(|scope| {
        for client in 0..plan.clients {
            let (opened, warmed, gated, tallies, open) = (&opened, &warmed, &gated, &tallies, &open);
            std::thread::Builder::new()
                .name(format!("client-{client}"))
                .spawn_scoped(scope, move || {
                    let worker = plan.offset + client;
                    let mut session = open(worker).unwrap_or_else(|e| fail(&format!("client {worker}: {e}")));
                    let mut tally = Tally {
                        deltas: if plan.oracle { vec![0; plan.accounts as usize] } else { Vec::new() },
                        ..Tally::default()
                    };
                    opened.wait();
                    if plan.warmup > 0.0 {
                        tally.warmup_failures = window(&mut session, pairs, plan, worker, plan.warmup, &mut tally);
                        tally.window = 0;
                        tally.total = 0;
                        tally.latencies_us.clear();
                    }
                    warmed.wait();
                    gated.wait();
                    tally.failures = window(&mut session, pairs, plan, worker, plan.seconds, &mut tally);
                    tallies.lock().unwrap().push(tally);
                })
                .unwrap_or_else(|e| fail(&format!("{e}")));
        }
        opened.wait();
        warmed.wait();
        if let Some(gate) = &plan.gate {
            wait_gate(gate, &plan.out);
        }
        cpu = (cpu_seconds(), Instant::now());
        gated.wait();
    });
    let measured = cpu.1.elapsed().as_secs_f64();
    let cpu_percent = (cpu_seconds() - cpu.0) / measured * 100.0;
    let mut tally = Tally::default();
    for one in tallies.into_inner().unwrap() {
        tally.merge(one);
    }
    Outcome { tally, cpu_percent, measured }
}

pub fn json_string(text: &str) -> String {
    let mut out = String::from("\"");
    for c in text.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            c if (c as u32) < 0x20 => write!(out, "\\u{:04x}", c as u32).unwrap(),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn counts(map: &BTreeMap<String, u64>) -> String {
    let items: Vec<String> = map.iter().map(|(k, v)| format!("{}: {v}", json_string(k))).collect();
    format!("{{{}}}", items.join(", "))
}

impl Outcome {
    /// runner.ts's result record. Percentiles are exact over every window latency. A
    /// count-bounded smoke has no window, so it reports no rate.
    pub fn result_json(&mut self, plan: &Plan) -> String {
        let lat = &mut self.tally.latencies_us;
        lat.sort_unstable();
        let q = |p: f64| {
            if lat.is_empty() {
                return 0.0;
            }
            let rank = ((p / 100.0) * lat.len() as f64).ceil() as usize;
            lat[rank.clamp(1, lat.len()) - 1] as f64 / 1000.0
        };
        let mean = if lat.is_empty() { 0.0 } else { lat.iter().sum::<u64>() as f64 / lat.len() as f64 / 1000.0 };
        let tps = match plan.ops {
            Some(_) => "null".to_owned(),
            None => format!("{}", self.tally.window as f64 / plan.seconds),
        };
        let failed: u64 = self.tally.failures.values().sum();
        format!(
            "{{\"tps\": {tps}, \"samples\": {}, \"p50_ms\": {}, \"p95_ms\": {}, \"p99_ms\": {}, \"p999_ms\": {}, \
             \"max_ms\": {}, \"mean_ms\": {mean}, \"completed_total\": {}, \"failures\": {}, \
             \"warmup_failures\": {}, \"failed\": {failed}, \"client_cpu_percent\": {}}}",
            self.tally.window,
            q(50.0),
            q(95.0),
            q(99.0),
            q(99.9),
            lat.last().map_or(0.0, |v| *v as f64 / 1000.0),
            self.tally.total,
            counts(&self.tally.failures),
            counts(&self.tally.warmup_failures),
            self.cpu_percent,
        )
    }

    /// storebench.ts's `${SB_OUT}.deltas`: one f64 per account, little-endian.
    pub fn write_deltas(&self, plan: &Plan) {
        if !plan.oracle {
            return;
        }
        let mut bytes = Vec::with_capacity(self.tally.deltas.len() * 8);
        for d in &self.tally.deltas {
            bytes.extend_from_slice(&(*d as f64).to_le_bytes());
        }
        let path = format!("{}.deltas", plan.out.display());
        std::fs::write(&path, bytes).unwrap_or_else(|e| fail(&format!("{path}: {e}")));
    }
}
