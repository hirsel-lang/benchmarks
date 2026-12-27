use super::{Instant, Run};
const UNIT: u64 = 1_000_000_000_000_000_000;
fn scaled(a: u64, b: u64, unit: u64, up: bool) -> u64 {
    let product = a as u128 * b as u128;
    let (q, rem) = if product <= u64::MAX as u128 {
        let lo = product as u64;
        (lo / unit, lo % unit)
    } else {
        let d = unit as u128;
        if product >> 64 >= d {
            return u64::MAX;
        }
        ((product / d) as u64, (product % d) as u64)
    };
    q.saturating_add((up && rem != 0) as u64)
}
pub fn ceil(x: u64) -> u64 {
    scaled(x, 1_000_000_007, 1_000_000_000, true)
}
pub fn linear(x: u64) -> u64 {
    scaled(
        x.saturating_mul(3).saturating_add(7),
        UNIT - 17,
        UNIT,
        false,
    )
}

pub struct Plan {
    cells: [u8; 64],
    indices: [usize; 8],
}
impl Plan {
    pub fn new(seed: usize) -> Self {
        let mut p = Self {
            cells: [0; 64],
            indices: [0; 8],
        };
        for i in 0..8 {
            let at = (seed + i * 7) % 64;
            p.indices[i] = at;
            p.cells[at] = (1 + (seed + i * 13) % 255) as u8;
        }
        p
    }
    pub fn pack(&self, n: usize, offset: usize) -> u64 {
        let mut word = 0;
        for i in 0..n {
            word |= (self.cells[self.indices[(i + offset) % 8]] as u64) << (8 * i);
        }
        word
    }
}
pub fn run(name: &str, r: &mut Run) -> usize {
    let (kind, path) = name.split_once('/').unwrap();
    if matches!(kind, "select" | "setup") {
        let n = path.parse().unwrap();
        assert!(matches!(n, 1 | 8));
        let mut plans = Vec::with_capacity(256);
        if kind == "setup" {
            let start = Instant::now();
            for i in 0..256 {
                let tick = r.tails.then(Instant::now);
                plans.push(Plan::new(i));
                if let Some(t) = tick {
                    r.raw.push(t.elapsed().as_nanos());
                }
            }
            r.ns = start.elapsed().as_nanos();
            for p in &plans {
                for at in p.indices {
                    r.word(at as u64);
                }
                r.word(p.pack(8, 0));
            }
            return 256;
        }
        for i in 0..256 {
            plans.push(Plan::new(i));
        }
        let start = Instant::now();
        for i in 0..4096 {
            let tick = r.tails.then(Instant::now);
            r.word(plans[i % 256].pack(n, i / 256));
            if let Some(t) = tick {
                r.raw.push(t.elapsed().as_nanos());
            }
        }
        r.ns = start.elapsed().as_nanos();
        return 4096;
    }
    let a = matches!(kind, "ceil" | "pair");
    let b = matches!(kind, "linear" | "pair");
    assert!(a || b);
    let inputs: Vec<_> = (0..4096)
        .map(|i| match path {
            "bounded" => i % 4,
            "wide" => 50_000_000_000 + i,
            "boundary" => [
                0,
                1,
                3,
                4,
                1_000_000_000,
                18446744073,
                18446744074,
                6148914691236517202,
                6148914691236517203,
                u64::MAX,
            ][i as usize % 10],
            _ => panic!("unknown scale path"),
        })
        .collect();
    let start = Instant::now();
    for &x in &inputs {
        let tick = r.tails.then(Instant::now);
        if a {
            r.word(ceil(x));
        }
        if b {
            r.word(linear(x));
        }
        if let Some(t) = tick {
            r.raw.push(t.elapsed().as_nanos());
        }
    }
    r.ns = start.elapsed().as_nanos();
    if r.check {
        for &x in &inputs {
            let first = (x as u128 * 1_000_000_007).div_ceil(1_000_000_000);
            let line = (x as u128 * 3 + 7).min(u64::MAX as u128);
            assert_eq!(ceil(x), first.min(u64::MAX as u128) as u64);
            assert_eq!(
                linear(x),
                (line * (UNIT - 17) as u128 / UNIT as u128) as u64
            );
        }
    }
    4096
}
