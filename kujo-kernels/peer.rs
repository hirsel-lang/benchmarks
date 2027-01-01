#![forbid(unsafe_code)]

use serde_json::Value;
use std::{env, fs, process};

const STEPS: u64 = 50_000_000;
const MODULUS: u64 = 1 << 31;

fn next(state: u64) -> u64 {
    (state * 1_103_515_245 + 12_345) % MODULUS
}

fn tail(steps: u64) -> (u64, u64) {
    let mut state = 42;
    for _ in 0..steps {
        state = next(state);
    }
    (state, steps)
}

fn jump(mut steps: u64) -> (u64, u64) {
    let (mut state, mut a, mut b) = (42, 1_103_515_245, 12_345);
    let mut rounds = 0;
    while steps != 0 {
        if steps % 2 == 1 {
            state = (a * state + b) % MODULUS;
        }
        b = ((a + 1) * b) % MODULUS;
        a = (a * a) % MODULUS;
        steps /= 2;
        rounds += 1;
    }
    (state, rounds)
}

fn vector(hoisted: bool) -> (u64, u64) {
    let mut values = vec![0u64; 1_000_000];
    for (i, value) in values.iter_mut().enumerate() {
        *value = (i as u64 * 17 + 3) % 997;
    }
    let mut work = values.len() as u64;
    let mut total = 0;
    for _ in 0..if hoisted { 1 } else { 500 } {
        total += values.iter().sum::<u64>();
        work += values.len() as u64;
    }
    (if hoisted { total * 500 } else { total }, work)
}

fn json_count(path: String) -> Result<(u64, u64), &'static str> {
    let data = fs::read(path).map_err(|_| "cannot read payload")?;
    let doc: Value = serde_json::from_slice(&data).map_err(|_| "invalid JSON")?;
    let items = doc.as_array().ok_or("invalid array")?;
    Ok((items.len() as u64, data.len() as u64))
}

fn mandelbrot() -> (u64, u64) {
    let (mut total, mut pixels) = (0, 0);
    for y in 0..2000 {
        let ci = y as f64 * 0.001 - 1.0;
        for x in 0..2000 {
            let cr = x as f64 * 0.001 - 1.5;
            let (mut zr, mut zi) = (0.0, 0.0);
            let mut it = 0;
            while it < 200 {
                let rr = zr * zr;
                let ii = zi * zi;
                if rr + ii > 4.0 {
                    break;
                }
                let ri = zr * zi;
                zi = ri + ri + ci;
                zr = rr - ii + cr;
                it += 1;
            }
            total += it;
            pixels += 1;
        }
    }
    (total, pixels)
}

fn collatz() -> (u64, u64) {
    let (mut total, mut starts) = (0, 0);
    for start in 1..=1_000_000u64 {
        let mut n = start;
        let mut count = 0;
        while n != 1 {
            n = if n % 2 == 0 { n / 2 } else { 3 * n + 1 };
            count += 1;
        }
        total += count;
        starts += 1;
    }
    (total, starts)
}

fn sort() -> Result<(u64, u64), &'static str> {
    let mut values = vec![0u64; 2_000_000];
    let mut state = 42;
    for value in &mut values {
        state = next(state);
        *value = state;
    }
    values.sort_unstable();
    let mut checksum = 0;
    for (i, &value) in values.iter().enumerate() {
        if i > 0 && values[i - 1] > value {
            return Err("out of order");
        }
        checksum = (checksum * 31 + value) % MODULUS;
    }
    Ok((checksum, values.len() as u64))
}

fn run() -> Result<(u64, u64), &'static str> {
    let mut args = env::args().skip(1);
    match args.next().as_deref() {
        Some("tail-lcg") => Ok(tail(STEPS)),
        Some("jump-lcg") => Ok(jump(STEPS)),
        Some("vector-sum") => Ok(vector(false)),
        Some("hoisted-vector-sum") => Ok(vector(true)),
        Some("json-count") => json_count(args.next().ok_or("path")?),
        Some("mandelbrot") => Ok(mandelbrot()),
        Some("collatz") => Ok(collatz()),
        Some("sort") => sort(),
        _ => Err("case"),
    }
}

fn main() {
    match run() {
        Ok((answer, work)) => println!("{{\"answer\":{answer},\"work\":{work}}}"),
        Err(reason) => {
            eprintln!("{reason}");
            process::exit(1);
        }
    }
}
