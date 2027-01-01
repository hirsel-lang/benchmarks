#![forbid(unsafe_code)]

use std::array;
use std::ops::{Add, AddAssign, Div, Mul, Sub};
use std::process::ExitCode;
use std::time::{Duration, Instant};

const N: usize = 10_000;
const WARM: usize = 100;
const FRAMES: usize = 1_000;

struct Sample {
    checksum: i64,
    work: usize,
    elapsed: Duration,
}

fn timed<T>(run: impl FnOnce() -> T) -> (T, Duration) {
    let start = Instant::now();
    let result = run();
    (result, start.elapsed())
}

fn frames(mut advance: impl FnMut(usize)) -> Duration {
    advance(WARM);
    timed(|| advance(FRAMES)).1
}

trait Scalar:
    Copy
    + From<i16>
    + Into<f64>
    + PartialEq
    + AddAssign
    + Add<Output = Self>
    + Sub<Output = Self>
    + Mul<Output = Self>
    + Div<Output = Self>
{
}
impl Scalar for f32 {}
impl Scalar for f64 {}

fn checked<F: Scalar>(value: F, expected: F) -> i64 {
    assert!(value == expected);
    value.into() as i64
}

fn integrate<F: Scalar>(n: usize, one: bool, layout: bool) -> Sample {
    let mut x = vec![F::from(0); n];
    let mut y = vec![F::from(0); n];
    let mut z = vec![F::from(0); n];
    let mut vx = vec![F::from(1); n];
    let mut vy = vec![F::from(1); n];
    let mut vz = vec![F::from(1); n];
    if layout {
        for i in 0..n {
            vx[i] = F::from(1 + (i % 4) as i16);
            vy[i] = F::from(2);
            vz[i] = F::from(3);
        }
    }
    let elapsed = frames(|passes| {
        for _ in 0..passes {
            let xs = x.iter_mut().zip(&vx);
            if one {
                for (p, &v) in xs {
                    *p += v;
                }
            } else {
                let ys = y.iter_mut().zip(&vy);
                let zs = z.iter_mut().zip(&vz);
                for (((px, &dx), (py, &dy)), (pz, &dz)) in xs.zip(ys).zip(zs) {
                    *px += dx;
                    *py += dy;
                    *pz += dz;
                }
            }
        }
    });
    let count = F::from((WARM + FRAMES) as i16);
    let other = if one { F::from(0) } else { count };
    let mut checksum = 0;
    for i in 0..n {
        checksum += checked(x[i], count * vx[i])
            + checked(y[i], other * vy[i])
            + checked(z[i], other * vz[i]);
    }
    Sample {
        checksum,
        work: n * FRAMES * if one { 1 } else { 3 },
        elapsed,
    }
}

fn insert<F: Scalar>() -> Sample {
    let fields = array::from_fn::<_, 25, _>(|i| {
        F::from(i16::from(matches!(i, 0 | 5 | 10 | 15 | 16 | 19 | 22)))
    });
    let mut worlds: [[Vec<F>; 25]; 6] =
        array::from_fn(|_| array::from_fn(|_| Vec::with_capacity(N)));
    let spawn = |world: &mut [Vec<F>; 25]| {
        for _ in 0..N {
            for (column, field) in world.iter_mut().zip(fields.iter()) {
                column.push(*field);
            }
        }
    };
    spawn(&mut worlds[0]);
    let mut elapsed = Duration::ZERO;
    for world in &mut worlds[1..] {
        elapsed += timed(|| spawn(world)).1;
    }
    let mut checksum = 0;
    for world in &worlds {
        for (column, &field) in world.iter().zip(fields.iter()) {
            assert_eq!(column.len(), N);
            for &value in column {
                checksum += checked(value, field);
            }
        }
    }
    Sample {
        checksum,
        work: worlds[1..].iter().map(|world| world[0].len()).sum(),
        elapsed,
    }
}

fn fragmented<F: Scalar>(twice: bool) -> Sample {
    let mut columns: [Vec<F>; 26] = array::from_fn(|_| vec![F::from(1); 20]);
    let advance = |column: &mut [F], passes| {
        for _ in 0..passes {
            for value in &mut *column {
                *value = if twice {
                    *value * F::from(2)
                } else {
                    *value + F::from(1)
                };
            }
        }
    };
    for column in &mut columns {
        advance(column, WARM);
    }
    let mut elapsed = Duration::ZERO;
    for column in &mut columns {
        elapsed += timed(|| advance(column, 900)).1;
    }
    let mut checksum = 0;
    let half = F::from(1) / F::from(2);
    for column in &columns {
        for &value in column {
            let mut x = value;
            if twice {
                for _ in 0..1000 {
                    x = x * half;
                }
            }
            checksum += checked(x, F::from(if twice { 1 } else { 1001 }));
        }
    }
    Sample {
        checksum,
        work: columns.len() * 20 * 900,
        elapsed,
    }
}

fn presence<I: Copy + From<i16> + AddAssign + Add<Output = I> + PartialEq>() -> Sample {
    let mut flags = vec![I::from(0); N];
    let mut counts = vec![I::from(0); N];
    let elapsed = frames(|passes| {
        for _ in 0..passes {
            for i in 0..N {
                flags[i] += counts[i] + I::from(1);
            }
            for i in 0..N {
                counts[i] = flags[i];
                flags[i] = I::from(0);
            }
        }
    });
    let mut checksum = 0;
    for i in 0..N {
        let empty = flags[i] == I::from(0);
        let complete = counts[i] == I::from((WARM + FRAMES) as i16);
        assert!(empty && complete);
        checksum += i64::from(empty) + i64::from(complete);
    }
    Sample {
        checksum,
        work: 2 * N * FRAMES,
        elapsed,
    }
}

fn invert<F: Scalar>(m: &mut [Vec<F>; 33], passes: usize) -> F {
    let mut trace = F::from(0);
    let n = m[0].len();
    for pass in 0..passes {
        for row in 0..n {
            let [a, b, c, d, e, f, g, h, i, j, k, l, p, q, r, s] =
                array::from_fn(|col| m[col][row]);
            let u0 = a * f - b * e;
            let u1 = a * g - c * e;
            let u2 = a * h - d * e;
            let u3 = b * g - c * f;
            let u4 = b * h - d * f;
            let u5 = c * h - d * g;
            let v0 = i * q - j * p;
            let v1 = i * r - k * p;
            let v2 = i * s - l * p;
            let v3 = j * r - k * q;
            let v4 = j * s - l * q;
            let v5 = k * s - l * r;
            let det = u0 * v5 - u1 * v4 + u2 * v3 + u3 * v2 - u4 * v1 + u5 * v0;
            m[32][row] = det;
            m[16][row] = (f * v5 - g * v4 + h * v3) / det;
            m[17][row] = (c * v4 - b * v5 - d * v3) / det;
            m[18][row] = (q * u5 - r * u4 + s * u3) / det;
            m[19][row] = (k * u4 - j * u5 - l * u3) / det;
            m[20][row] = (g * v2 - e * v5 - h * v1) / det;
            m[21][row] = (a * v5 - c * v2 + d * v1) / det;
            m[22][row] = (r * u2 - p * u5 - s * u1) / det;
            m[23][row] = (i * u5 - k * u2 + l * u1) / det;
            m[24][row] = (e * v4 - f * v2 + h * v0) / det;
            m[25][row] = (b * v2 - a * v4 - d * v0) / det;
            m[26][row] = (p * u4 - q * u2 + s * u0) / det;
            m[27][row] = (j * u2 - i * u4 - l * u0) / det;
            m[28][row] = (f * v1 - e * v3 - g * v0) / det;
            m[29][row] = (a * v3 - b * v1 + c * v0) / det;
            m[30][row] = (q * u1 - p * u3 - r * u0) / det;
            m[31][row] = (i * u3 - j * u1 + k * u0) / det;
            for col in 0..16 {
                m[col][row] = m[16 + col][row];
            }
        }
        trace += m[32][pass % n];
    }
    trace
}

fn heavy<F: Scalar>() -> Sample {
    let seed = [-3, -3, 2, -3, 2, -3, -1, -3, -1, -1, 2, 2, 1, 2, -3, -3].map(F::from);
    let mut m = array::from_fn(|c| vec![if c < 16 { seed[c] } else { F::from(0) }; 1000]);
    assert!(invert(&mut m, 300) == F::from(375));
    let (trace, elapsed) = timed(|| invert(&mut m, 1000));
    assert!(trace == F::from(1250));
    let mut sum = F::from(0);
    for row in 0..m[0].len() {
        for c in 0..32 {
            assert!(m[c][row] == seed[c % 16]);
            sum += m[c][row];
        }
        assert!(m[32][row] == F::from(1) / F::from(2));
        sum += m[32][row];
    }
    Sample {
        checksum: checked(sum, F::from(-25500)),
        work: 1000 * m[0].len(),
        elapsed,
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Schedule {
    Sweeps,
    Stripe,
    Fused,
}

fn sweep(column: &mut [f64], velocity: &[f64], passes: usize) {
    for _ in 0..passes {
        for (x, dx) in column.iter_mut().zip(velocity) {
            *x += dx;
        }
    }
}

fn fusion(mode: Schedule, rules: usize) -> Sample {
    let velocity = vec![1.0; N];
    let mut p: [Vec<f64>; 8] = array::from_fn(|_| vec![0.0; N]);
    let mut run = |passes| match mode {
        Schedule::Stripe => {
            for _ in 0..passes {
                for column in &mut p[..rules] {
                    sweep(column, &velocity, 1);
                }
            }
        }
        Schedule::Fused if rules > 1 => {
            for _ in 0..passes {
                for (i, &dx) in velocity.iter().enumerate() {
                    p[0][i] += dx;
                    p[1][i] += dx;
                    if rules >= 4 {
                        p[2][i] += dx;
                        p[3][i] += dx;
                    }
                    if rules == 8 {
                        p[4][i] += dx;
                        p[5][i] += dx;
                        p[6][i] += dx;
                        p[7][i] += dx;
                    }
                }
            }
        }
        Schedule::Sweeps | Schedule::Fused => {
            for column in &mut p[..rules] {
                sweep(column, &velocity, passes);
            }
        }
    };
    let warmup = WARM + usize::from(mode == Schedule::Stripe);
    run(warmup);
    let elapsed = timed(|| run(FRAMES)).1;
    let mut checksum = 0;
    for (i, column) in p.iter().enumerate() {
        let expected = if i < rules {
            (warmup + FRAMES) as f64
        } else {
            0.0
        };
        for &value in column {
            checksum += checked(value, expected);
        }
    }
    Sample {
        checksum,
        work: rules * N * FRAMES,
        elapsed,
    }
}

#[repr(C)]
struct Particle {
    x: f32,
    y: f32,
    z: f32,
    vx: f32,
    vy: f32,
    vz: f32,
}

fn particles() -> Sample {
    let mut rows: Vec<Particle> = (0..4 * N)
        .map(|i| Particle {
            x: 0.0,
            y: 0.0,
            z: 0.0,
            vx: (1 + i % 4) as f32,
            vy: 2.0,
            vz: 3.0,
        })
        .collect();
    let elapsed = frames(|passes| {
        for _ in 0..passes {
            for p in &mut rows {
                p.x += p.vx;
                p.y += p.vy;
                p.z += p.vz;
            }
        }
    });
    let count = (WARM + FRAMES) as f32;
    let mut checksum = 0;
    for (i, p) in rows.iter().enumerate() {
        checksum += checked(p.x, (1 + i % 4) as f32 * count)
            + checked(p.y, 2.0 * count)
            + checked(p.z, 3.0 * count);
    }
    Sample {
        checksum,
        work: 3 * rows.len() * FRAMES,
        elapsed,
    }
}

fn sparse(indexed: bool) -> Sample {
    let mut mask = vec![0u8; N];
    let mut indices = Vec::new();
    for (i, active) in mask.iter_mut().enumerate() {
        if (i * 7919 + 173) % N < N / 10 {
            *active = 1;
            indices.push(i);
        }
    }
    let mut x = vec![0f32; N];
    let elapsed = frames(|passes| {
        for _ in 0..passes {
            if indexed {
                for &i in &indices {
                    x[i] += 1.0;
                }
            } else {
                for i in 0..N {
                    if mask[i] == 1 {
                        x[i] += 1.0;
                    }
                }
            }
        }
    });
    let mut checksum = 0;
    for i in 0..N {
        checksum += checked(x[i], f32::from(mask[i]) * (WARM + FRAMES) as f32);
    }
    Sample {
        checksum,
        work: indices.len() * FRAMES,
        elapsed,
    }
}

fn churn() -> Sample {
    let mut ids: Vec<_> = (0..N).collect();
    let mut slots = vec![N; 2 * N];
    for i in 0..N {
        slots[i] = i;
    }
    let mut values: Vec<_> = (1..=N as u64).collect();
    let mut replace = |passes| {
        let mut removed = 0;
        for frame in 0..passes {
            let from = (frame % 2) * N;
            let to = N - from;
            for i in 0..N {
                let old = from + i;
                let pos = slots[old];
                removed += values.swap_remove(pos);
                ids.swap_remove(pos);
                if pos != ids.len() {
                    slots[ids[pos]] = pos;
                }
                slots[old] = N;
                let next = to + i;
                slots[next] = ids.len();
                ids.push(next);
                values.push(next as u64 + 1);
            }
        }
        removed
    };
    replace(WARM);
    let (mut sum, elapsed) = timed(|| replace(FRAMES));
    for i in 0..N {
        let pos = slots[i];
        assert_eq!(slots[N + i], N);
        assert_eq!(ids[pos], i);
        assert_eq!(values[pos], i as u64 + 1);
        sum += values[pos];
    }
    Sample {
        checksum: sum as i64,
        work: 2 * N * FRAMES,
        elapsed,
    }
}

fn run(id: &str) -> Option<Sample> {
    Some(match id {
        "simple-iter-f32" => integrate::<f32>(N, false, false),
        "simple-iter-f64" => integrate::<f64>(N, false, false),
        "simple-iter-1col-f32" => integrate::<f32>(N, true, false),
        "simple-iter-1col-f64" => integrate::<f64>(N, true, false),
        "simple-insert-f32" => insert::<f32>(),
        "simple-insert-f64" => insert::<f64>(),
        "heavy-compute-f32" => heavy::<f32>(),
        "heavy-compute-f64" => heavy::<f64>(),
        "fragmented-iter-f32" => fragmented::<f32>(false),
        "fragmented-iter-f64" => fragmented::<f64>(true),
        "add-remove-i32" => presence::<i32>(),
        "add-remove-i64" => presence::<i64>(),
        "layout-aos" => particles(),
        "layout-soa" => integrate::<f32>(4 * N, false, true),
        "sparse-mask" => sparse(false),
        "sparse-index" => sparse(true),
        "churn" => churn(),
        _ => {
            let (mode, count) = id.strip_prefix("rf-")?.split_once('-')?;
            let mode = match mode {
                "sweeps" => Schedule::Sweeps,
                "stripe" => Schedule::Stripe,
                "fused" => Schedule::Fused,
                _ => return None,
            };
            let rules = match count {
                "1" => 1,
                "2" => 2,
                "4" => 4,
                "8" => 8,
                _ => return None,
            };
            fusion(mode, rules)
        }
    })
}

fn main() -> ExitCode {
    let mut args = std::env::args().skip(1);
    let (Some(id), None) = (args.next(), args.next()) else {
        return ExitCode::from(2);
    };
    let Some(s) = run(&id) else {
        eprintln!("unknown ECS workload");
        return ExitCode::from(2);
    };
    if s.checksum == 0 || s.work == 0 || s.elapsed.is_zero() {
        return ExitCode::FAILURE;
    }
    println!(
        r#"{{"id":"{id}","checksum":{},"work_count":{},"kernel_ns":{}}}"#,
        s.checksum,
        s.work,
        s.elapsed.as_nanos()
    );
    ExitCode::SUCCESS
}
