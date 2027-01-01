#![forbid(unsafe_code)]

use std::process::ExitCode;
use std::time::{Duration, Instant};

struct Sample {
    checksum: i64,
    work_count: usize,
    elapsed: Duration,
}

fn next_word(state: &mut u32) -> u32 {
    *state ^= *state << 13;
    *state ^= *state >> 17;
    *state ^= *state << 5;
    *state
}

fn crc32() -> Sample {
    let mut seed = 0x2545_f491;
    let data: Vec<_> = (0..1_048_576).map(|_| next_word(&mut seed) as u8).collect();
    let mut table = [0u32; 256];
    for (i, entry) in table.iter_mut().enumerate() {
        let mut v = i as u32;
        for _ in 0..8 {
            v = (v >> 1) ^ if v & 1 == 0 { 0 } else { 0xedb8_8320 };
        }
        *entry = v;
    }
    let mut state = u32::MAX;
    let mut work_count = 0;
    let start = Instant::now();
    for _ in 0..16 {
        for &byte in &data {
            state = (state >> 8) ^ table[(state as u8 ^ byte) as usize];
        }
        work_count += data.len();
    }
    let elapsed = start.elapsed();
    Sample {
        checksum: i64::from(!state),
        work_count,
        elapsed,
    }
}

fn quicksort(mut items: &mut [i32]) {
    while items.len() > 16 {
        let last = items.len() - 1;
        let mid = last / 2;
        if items[mid] < items[0] {
            items.swap(mid, 0);
        }
        if items[last] < items[0] {
            items.swap(last, 0);
        }
        if items[last] < items[mid] {
            items.swap(last, mid);
        }
        let pivot = items[mid];
        let (mut left, mut right) = (0, items.len());
        while left < right {
            while items[left] < pivot {
                left += 1;
            }
            while items[right - 1] > pivot {
                right -= 1;
            }
            if left < right {
                right -= 1;
                items.swap(left, right);
                left += 1;
            }
        }
        if right < items.len() - left {
            quicksort(&mut items[..right]);
            items = &mut items[left..];
        } else {
            quicksort(&mut items[left..]);
            items = &mut items[..right];
        }
    }
    for i in 1..items.len() {
        let v = items[i];
        let mut j = i;
        while j > 0 && items[j - 1] > v {
            items[j] = items[j - 1];
            j -= 1;
        }
        items[j] = v;
    }
}

fn sort() -> Sample {
    let mut seed = 0x9e37_79b9;
    let source: Vec<_> = (0..100_000).map(|_| next_word(&mut seed) as i32).collect();
    let mut values = vec![0; source.len()];
    let mut checksum = 0i64;
    let mut work_count = 0;
    let start = Instant::now();
    for round in 0..10 {
        for (out, v) in values.iter_mut().zip(&source) {
            *out = v ^ round;
        }
        quicksort(&mut values);
        for &value in &values {
            checksum = checksum.wrapping_mul(31).wrapping_add(i64::from(value));
            work_count += 1;
        }
    }
    Sample {
        checksum,
        work_count,
        elapsed: start.elapsed(),
    }
}

struct Body {
    x: f64,
    y: f64,
    z: f64,
    vx: f64,
    vy: f64,
    vz: f64,
    mass: f64,
}

fn solar_system() -> [Body; 5] {
    use std::f64::consts::PI;
    let body = |x, y, z, vx, vy, vz, mass| Body {
        x,
        y,
        z,
        vx: vx * 365.24,
        vy: vy * 365.24,
        vz: vz * 365.24,
        mass: mass * (4.0 * PI * PI),
    };
    let mut bodies = [
        body(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0),
        body(
            4.84143144246472090,
            -1.16032004402742839,
            -1.03622044471123109e-1,
            1.66007664274403694e-3,
            7.69901118419740425e-3,
            -6.90460016972063023e-5,
            9.54791938424326609e-4,
        ),
        body(
            8.34336671824457987,
            4.12479856412430479,
            -4.03523417114321381e-1,
            -2.76742510726862411e-3,
            4.99852801234917238e-3,
            2.30417297573763929e-5,
            2.85885980666130812e-4,
        ),
        body(
            1.28943695621391310e1,
            -1.51111514016986312e1,
            -2.23307578892655734e-1,
            2.96460137564761618e-3,
            2.37847173959480950e-3,
            -2.96589568540237556e-5,
            4.36624404335156298e-5,
        ),
        body(
            1.53796971148509165e1,
            -2.59193146099879641e1,
            1.79258772950371181e-1,
            2.68067772490389322e-3,
            1.62824170038242295e-3,
            -9.51592254519715870e-5,
            5.15138902046611451e-5,
        ),
    ];
    let (mut px, mut py, mut pz) = (0.0, 0.0, 0.0);
    for b in &bodies {
        px += b.mass * b.vx;
        py += b.mass * b.vy;
        pz += b.mass * b.vz;
    }
    let sun = &mut bodies[0];
    sun.vx = -px / sun.mass;
    sun.vy = -py / sun.mass;
    sun.vz = -pz / sun.mass;
    bodies
}

fn energy(bodies: &[Body; 5]) -> f64 {
    let mut total = 0.0;
    for (i, a) in bodies.iter().enumerate() {
        total += 0.5 * a.mass * (a.vx * a.vx + a.vy * a.vy + a.vz * a.vz);
        for b in &bodies[i + 1..] {
            let (x, y, z) = (a.x - b.x, a.y - b.y, a.z - b.z);
            total -= a.mass * b.mass / (x * x + y * y + z * z).sqrt();
        }
    }
    total
}

fn interact(a: &mut Body, b: &mut Body) {
    let (x, y, z) = (a.x - b.x, a.y - b.y, a.z - b.z);
    let r2 = x * x + y * y + z * z;
    let mag = 0.01 / (r2 * r2.sqrt());
    let left = mag * b.mass;
    let right = mag * a.mass;
    a.vx -= x * left;
    a.vy -= y * left;
    a.vz -= z * left;
    b.vx += x * right;
    b.vy += y * right;
    b.vz += z * right;
}

fn nbody() -> Sample {
    let mut bodies = solar_system();
    let mut work_count = 0;
    let start = Instant::now();
    for _ in 0..1_000_000 {
        let [a, b, c, d, e] = &mut bodies;
        interact(a, b);
        interact(a, c);
        interact(a, d);
        interact(a, e);
        interact(b, c);
        interact(b, d);
        interact(b, e);
        interact(c, d);
        interact(c, e);
        interact(d, e);
        work_count += 10;
        for body in &mut bodies {
            body.x += 0.01 * body.vx;
            body.y += 0.01 * body.vy;
            body.z += 0.01 * body.vz;
        }
    }
    let elapsed = start.elapsed();
    Sample {
        checksum: energy(&bodies).to_bits() as i64,
        work_count,
        elapsed,
    }
}

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    if args.len() != 1 {
        return ExitCode::from(2);
    }
    let name = args.next().unwrap();
    let Some(id) = name.to_str() else {
        return ExitCode::from(2);
    };
    let Sample {
        checksum,
        work_count,
        elapsed,
    } = match id {
        "crc32" => crc32(),
        "sort" => sort(),
        "nbody" => nbody(),
        _ => return ExitCode::from(2),
    };
    let live = checksum != 0 && work_count > 0;
    let kernel_ns = elapsed.as_nanos();
    println!(
        r#"{{"id":"{id}","checksum":"{checksum}","work_count":{work_count},"live":{live},"kernel_ns":{kernel_ns}}}"#
    );
    ExitCode::SUCCESS
}
