#![forbid(unsafe_code)]
mod caller;
mod dispatch;
mod framing;
mod scale;
mod seen;
mod wide;

use std::{
    fs,
    io::{self, Write},
    time::Instant,
};

#[derive(Default)]
struct Run {
    check: bool,
    tails: bool,
    fold: u64,
    trace: Vec<u8>,
    accepted: usize,
    duplicates: usize,
    math: usize,
    selected: usize,
    output: Vec<u8>,
    ns: u128,
    raw: Vec<u128>,
}
impl Run {
    fn word(&mut self, v: u64) {
        self.fold = (self.fold ^ v).wrapping_mul(1099511628211);
        if self.check {
            self.trace.extend(v.to_le_bytes());
        }
    }
}
fn placement() -> String {
    let host = fs::read_to_string("/proc/sys/kernel/hostname").unwrap();
    let status = fs::read_to_string("/proc/self/status").unwrap();
    let cpu: u32 = status
        .lines()
        .find_map(|s| s.strip_prefix("Cpus_allowed_list:"))
        .unwrap()
        .trim()
        .parse()
        .unwrap();
    format!("{} {cpu}", host.trim())
}
fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let (row, mode) = (&args[0], args[1].as_str());
    assert!(matches!(mode, "check" | "dry" | "sample" | "tails"));
    let place = placement();
    let mut r = Run {
        check: mode == "check",
        tails: mode == "tails",
        fold: 1,
        output: Vec::with_capacity(32768),
        raw: Vec::with_capacity(if mode == "tails" { 262146 } else { 256 }),
        ..Run::default()
    };
    let (family, name) = row.split_once('/').unwrap();
    let ops = match family {
        "seen" => seen::run(name, &mut r),
        "caller" => caller::run(name, &mut r),
        "framing" => framing::run(name, &mut r),
        "dispatch" => dispatch::run(name, &mut r),
        "scale" => scale::run(name, &mut r),
        "clock" if name == "empty" => {
            for i in 0..256 {
                let t = Instant::now();
                let ns = t.elapsed().as_nanos();
                r.raw.push(ns);
                r.word(i);
            }
            256
        }
        _ => panic!("unknown row"),
    };
    assert_eq!(place, placement());
    println!("R {place} {row} {ops} {}", r.fold);
    if r.check {
        println!(
            "{} {} {} {} {}",
            r.accepted,
            r.duplicates,
            r.math,
            r.selected,
            r.output.len()
        );
        let mut out = io::stdout().lock();
        out.write_all(&r.trace).unwrap();
        out.write_all(&r.output).unwrap();
    } else if mode == "sample" || mode == "tails" {
        if r.raw.is_empty() {
            r.raw.push(r.ns);
        }
        let mut out = io::BufWriter::new(io::stdout().lock());
        for ns in r.raw {
            writeln!(out, "{ns}").unwrap();
        }
        out.flush().unwrap();
    }
}
