// The Rust side of hirsel/main.hirsel, with the same operations in the same order: KERNEL SIZE REPS.
use std::arch::x86_64::*;
use std::hint::black_box;
use std::ops::{Add, Div, Mul, Sub};
use std::time::Instant;

const TRIALS: usize = 15;
const SEED: u64 = 14695981039346656037;

#[rustfmt::skip]
const BEGIN: [f64; 35] = [
    0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0,
    4.841431442464721, -1.1603200440274284, -0.10362204447112311,
    0.001660076642744037, 0.007699011184197404, -0.0000690460016972063, 0.0009547919384243266,
    8.34336671824458, 4.124798564124305, -0.4035234171143214,
    -0.002767425107268624, 0.004998528012349172, 0.000023041729757376393, 0.0002858859806661308,
    12.894369562139131, -15.111151401698631, -0.22330757889265573,
    0.002964601375647616, 0.0023784717395948095, -0.000029658956854023756, 0.00004366244043351563,
    15.379697114850917, -25.919314609987964, 0.17925877295037118,
    0.0026806777249038932, 0.001628241700382423, -0.00009515922545197159, 0.000051513890204661145,
];

fn mix(h: u64, x: u64) -> u64 {
    (h ^ x).wrapping_mul(1099511628211)
}

trait Lane: Copy + Add<Output = Self> + Sub<Output = Self> + Mul<Output = Self> + Div<Output = Self> {
    fn splat(x: f64) -> Self;
    fn sqrt(self) -> Self;
    fn lane(self, i: usize) -> f64;
}

impl Lane for f64 {
    #[inline(always)]
    fn splat(x: f64) -> f64 {
        x
    }
    #[inline(always)]
    fn sqrt(self) -> f64 {
        f64::sqrt(self)
    }
    #[inline(always)]
    fn lane(self, _: usize) -> f64 {
        self
    }
}

// Every intrinsic here is AVX, which the build turns on for the whole program.
#[derive(Clone, Copy)]
struct F64x4(__m256d);

macro_rules! lanewise {
    ($($trait:ident $method:ident $intrinsic:ident),*) => {$(
        impl $trait for F64x4 {
            type Output = F64x4;
            #[inline(always)]
            fn $method(self, other: F64x4) -> F64x4 {
                F64x4(unsafe { $intrinsic(self.0, other.0) })
            }
        }
    )*};
}
lanewise!(Add add _mm256_add_pd, Sub sub _mm256_sub_pd, Mul mul _mm256_mul_pd, Div div _mm256_div_pd);

impl F64x4 {
    #[inline(always)]
    fn load(xs: &[f64], at: usize) -> F64x4 {
        let xs: &[f64; 4] = xs[at..at + 4].try_into().unwrap();
        F64x4(unsafe { _mm256_loadu_pd(xs.as_ptr()) })
    }
    #[inline(always)]
    fn lanes(self) -> [f64; 4] {
        let mut out = [0.0; 4];
        unsafe { _mm256_storeu_pd(out.as_mut_ptr(), self.0) };
        out
    }
    #[inline(always)]
    fn within(self, limit: F64x4) -> u64 {
        unsafe { _mm256_movemask_pd(_mm256_cmp_pd::<_CMP_LE_OQ>(self.0, limit.0)) as u64 }
    }
}

impl Lane for F64x4 {
    #[inline(always)]
    fn splat(x: f64) -> F64x4 {
        F64x4(unsafe { _mm256_set1_pd(x) })
    }
    #[inline(always)]
    fn sqrt(self) -> F64x4 {
        F64x4(unsafe { _mm256_sqrt_pd(self.0) })
    }
    #[inline(always)]
    fn lane(self, i: usize) -> f64 {
        self.lanes()[i]
    }
}

#[inline(never)]
fn nbody<T: Lane, const N: usize>(p: &[f64; 35], steps: u64, second: T) -> [u64; N] {
    let dt = T::splat(0.01);
    macro_rules! bodies {
        ($($at:literal $x:ident $y:ident $z:ident $vx:ident $vy:ident $vz:ident $m:ident;)*) => {$(
            let mut $x = if $at == 1 { second } else { T::splat(p[7 * $at]) };
            let (mut $y, mut $z) = (T::splat(p[7 * $at + 1]), T::splat(p[7 * $at + 2]));
            let (mut $vx, mut $vy, mut $vz) =
                (T::splat(p[7 * $at + 3]), T::splat(p[7 * $at + 4]), T::splat(p[7 * $at + 5]));
            let $m = T::splat(p[7 * $at + 6]);
        )*};
    }
    macro_rules! pair {
        ($x0:ident $y0:ident $z0:ident $vx0:ident $vy0:ident $vz0:ident $m0:ident,
         $x1:ident $y1:ident $z1:ident $vx1:ident $vy1:ident $vz1:ident $m1:ident) => {
            let (x, y, z) = ($x0 - $x1, $y0 - $y1, $z0 - $z1);
            let d = x * x + y * y + z * z;
            let g = dt / (d * d.sqrt());
            let (a, b) = ($m1 * g, $m0 * g);
            $vx0 = $vx0 - x * a;
            $vy0 = $vy0 - y * a;
            $vz0 = $vz0 - z * a;
            $vx1 = $vx1 + x * b;
            $vy1 = $vy1 + y * b;
            $vz1 = $vz1 + z * b;
        };
    }
    macro_rules! advance {
        ($($x:ident $v:ident),*) => {$($x = $x + dt * $v;)*};
    }
    macro_rules! fold {
        ($($x:ident)*) => {{
            std::array::from_fn(|i| {
                let mut h = SEED;
                $(h = mix(h, $x.lane(4 - N + i).to_bits());)*
                h
            })
        }};
    }
    bodies! {
        0 x0 y0 z0 vx0 vy0 vz0 m0;
        1 x1 y1 z1 vx1 vy1 vz1 m1;
        2 x2 y2 z2 vx2 vy2 vz2 m2;
        3 x3 y3 z3 vx3 vy3 vz3 m3;
        4 x4 y4 z4 vx4 vy4 vz4 m4;
    }
    for _ in 0..steps {
        pair!(x0 y0 z0 vx0 vy0 vz0 m0, x1 y1 z1 vx1 vy1 vz1 m1);
        pair!(x0 y0 z0 vx0 vy0 vz0 m0, x2 y2 z2 vx2 vy2 vz2 m2);
        pair!(x0 y0 z0 vx0 vy0 vz0 m0, x3 y3 z3 vx3 vy3 vz3 m3);
        pair!(x0 y0 z0 vx0 vy0 vz0 m0, x4 y4 z4 vx4 vy4 vz4 m4);
        pair!(x1 y1 z1 vx1 vy1 vz1 m1, x2 y2 z2 vx2 vy2 vz2 m2);
        pair!(x1 y1 z1 vx1 vy1 vz1 m1, x3 y3 z3 vx3 vy3 vz3 m3);
        pair!(x1 y1 z1 vx1 vy1 vz1 m1, x4 y4 z4 vx4 vy4 vz4 m4);
        pair!(x2 y2 z2 vx2 vy2 vz2 m2, x3 y3 z3 vx3 vy3 vz3 m3);
        pair!(x2 y2 z2 vx2 vy2 vz2 m2, x4 y4 z4 vx4 vy4 vz4 m4);
        pair!(x3 y3 z3 vx3 vy3 vz3 m3, x4 y4 z4 vx4 vy4 vz4 m4);
        advance!(x0 vx0, y0 vy0, z0 vz0, x1 vx1, y1 vy1, z1 vz1, x2 vx2, y2 vy2, z2 vz2);
        advance!(x3 vx3, y3 vy3, z3 vz3, x4 vx4, y4 vy4, z4 vz4);
    }
    fold!(x0 y0 z0 vx0 vy0 vz0 x1 y1 z1 vx1 vy1 vz1 x2 y2 z2 vx2 vy2 vz2
          x3 y3 z3 vx3 vy3 vz3 x4 y4 z4 vx4 vy4 vz4)
}

#[inline(never)]
fn mandelbrot(n: u64) -> u64 {
    let scale = 2.0 / n as f64;
    let mut inside = 0;
    for y in 0..n {
        let ci = scale * y as f64 - 1.0;
        for x in 0..n {
            let cr = scale * x as f64 - 1.5;
            let (mut r, mut i, mut left) = (0.0f64, 0.0f64, 50u64);
            while left > 0 && r * r + i * i <= 4.0 {
                let ri = r * i;
                r = r * r - i * i + cr;
                i = ri + ri + ci;
                left -= 1;
            }
            if left == 0 && r * r + i * i <= 4.0 {
                inside += 1;
            }
        }
    }
    inside
}

#[inline(never)]
fn mandelbrot_packet(cols: &[f64], n: u64) -> u64 {
    let scale = 2.0 / n as f64;
    let limit = F64x4::splat(4.0);
    let mut inside = 0;
    for y in 0..n {
        let ci = F64x4::splat(scale * y as f64 - 1.0);
        for x in (0..n as usize).step_by(8) {
            let (c0, c1) = (F64x4::load(cols, x), F64x4::load(cols, x + 4));
            let mut r0 = F64x4::splat(0.0);
            let (mut r1, mut i0, mut i1) = (r0, r0, r0);
            let (mut live, mut left) = (255u64, 50u64);
            while left > 0 && live != 0 {
                for _ in 0..5 {
                    let (q0, q1) = (r0 * i0, r1 * i1);
                    r0 = r0 * r0 - i0 * i0 + c0;
                    r1 = r1 * r1 - i1 * i1 + c1;
                    i0 = q0 + q0 + ci;
                    i1 = q1 + q1 + ci;
                }
                let (m0, m1) = (r0 * r0 + i0 * i0, r1 * r1 + i1 * i1);
                live = m0.within(limit) | m1.within(limit) << 4;
                left -= 5;
            }
            inside += live.count_ones() as u64;
        }
    }
    inside
}

#[inline(never)]
fn times(v: &[f64], out: &mut [f64], n: usize, transpose: bool) {
    for i in 0..n {
        let mut sum = 0.0;
        for j in 0..n {
            let k = i + j;
            let at = if transpose { j } else { i };
            sum += v[j] / (k * (k + 1) / 2 + at + 1) as f64;
        }
        out[i] = sum;
    }
}

#[inline(never)]
fn times_packet(tri: &[f64], v: &[f64], out: &mut [f64], n: usize, transpose: bool) {
    for i in 0..n {
        let fi = i as f64;
        let (from, plus) = if transpose { (i + 1, -fi) } else { (i, fi + 1.0) };
        let add = F64x4::splat(plus);
        let base = &tri[from..from + n];
        let mut lo = F64x4::splat(0.0);
        let mut hi = lo;
        for j in (0..n).step_by(8) {
            lo = lo + F64x4::load(v, j) / (F64x4::load(base, j) + add);
            hi = hi + F64x4::load(v, j + 4) / (F64x4::load(base, j + 4) + add);
        }
        let s = (lo + hi).lanes();
        out[i] = s[0] + s[1] + s[2] + s[3];
    }
}

fn spectral(tri: &[f64], n: usize, packet: bool) -> u64 {
    let (mut u, mut v, mut t) = (vec![1.0; n], vec![0.0; n], vec![0.0; n]);
    let mul = |x: &[f64], out: &mut [f64], transpose| {
        if packet {
            times_packet(tri, x, out, n, transpose)
        } else {
            times(x, out, n, transpose)
        }
    };
    for _ in 0..10 {
        mul(&u, &mut t, false);
        mul(&t, &mut v, true);
        mul(&v, &mut t, false);
        mul(&t, &mut u, true);
    }
    let (mut uv, mut vv) = (0.0, 0.0);
    for i in 0..n {
        uv += u[i] * v[i];
        vv += v[i] * v[i];
    }
    f64::sqrt(uv / vv).to_bits()
}

#[inline(never)]
fn fannkuch(n: usize) -> u64 {
    let mut perm1: Vec<u32> = (0..n as u32).collect();
    let (mut perm, mut count) = (vec![0u32; n], vec![0u32; n]);
    let (mut most, mut check, mut turn, mut r) = (0u64, 0u64, 0u64, n);
    loop {
        while r != 1 {
            count[r - 1] = r as u32;
            r -= 1;
        }
        for i in 0..n {
            perm[i] = perm1[i];
        }
        let mut flips = 0;
        loop {
            let k = perm[0] as usize;
            if k == 0 {
                break;
            }
            let (mut i, mut j) = (0, k);
            while i < j {
                let x = perm[i];
                perm[i] = perm[j];
                perm[j] = x;
                i += 1;
                j -= 1;
            }
            flips += 1;
        }
        if flips > most {
            most = flips;
        }
        check = if turn % 2 == 0 { check.wrapping_add(flips) } else { check.wrapping_sub(flips) };
        loop {
            if r == n {
                return check.wrapping_mul(1000).wrapping_add(most);
            }
            let first = perm1[0];
            for i in 0..r {
                perm1[i] = perm1[i + 1];
            }
            perm1[r] = first;
            count[r] -= 1;
            if count[r] > 0 {
                break;
            }
            r += 1;
        }
        turn += 1;
    }
}

#[inline(never)]
fn lcs_rows(masks: &[u64], rows: &mut [u64], lines: usize, words: usize) -> u64 {
    for row in (0..lines).rev() {
        let id = row * 7 % 64;
        let mut carry = 0;
        for w in 0..words {
            let open = !rows[(row + 1) * words + w];
            let hit = open & masks[id * words + w];
            let sum = open.wrapping_add(hit);
            let next = sum.wrapping_add(carry);
            carry = (sum < open || next < sum) as u64;
            rows[row * words + w] = !(next | open & !hit);
        }
    }
    rows[..words].iter().fold(SEED, |h, &x| mix(h, x))
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let n: usize = args[2].parse().unwrap();
    let reps: u64 = args[3].parse().unwrap();
    let mut begin = BEGIN;
    for i in 0..5 {
        for k in 3..6 {
            begin[i * 7 + k] *= 365.24;
        }
        begin[i * 7 + 6] *= 39.47841760435743;
    }
    let scale = 2.0 / n as f64;
    let cols: Vec<f64> = (0..n).map(|x| scale * x as f64 - 1.5).collect();
    let tri: Vec<f64> = (0..2 * n + 8).map(|k| k as f64 * (k as f64 + 1.0) * 0.5).collect();
    let mut x = 88172645463325252u64;
    let masks: Vec<u64> = (0..512)
        .map(|_| {
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            x
        })
        .collect();
    let mut rows = vec![0u64; (n + 1) * 8];
    let mut took = Vec::new();
    let mut answer = None;
    let mut lanes = [0; 4];
    for _ in 0..TRIALS {
        let from = Instant::now();
        for _ in 0..reps {
            let n = black_box(n);
            let got = match args[1].as_str() {
                "nbody" => nbody::<f64, 1>(&begin, n as u64, begin[7])[0],
                "nbody-simd" => nbody::<F64x4, 1>(&begin, n as u64, F64x4::splat(begin[7]))[0],
                "nbody-simd-all" => {
                    let x = begin[7];
                    let starts = F64x4::load(&[x, x + 0.00390625, x + 0.0078125, x + 0.01171875], 0);
                    lanes = nbody::<F64x4, 4>(&begin, n as u64, starts);
                    lanes.into_iter().fold(SEED, mix)
                }
                "mandelbrot" => mandelbrot(n as u64),
                "mandelbrot-simd" => mandelbrot_packet(&cols, n as u64),
                "spectral-norm" => spectral(&tri, n, false),
                "spectral-norm-simd" => spectral(&tri, n, true),
                "fannkuch" => fannkuch(n),
                "row4" => lcs_rows(&masks, &mut rows, n, 4),
                "row8" => lcs_rows(&masks, &mut rows, n, 8),
                _ => std::process::exit(3),
            };
            assert!(answer.is_none_or(|a| a == got));
            answer = Some(got);
        }
        took.push(from.elapsed().as_nanos() as u64);
    }
    took.sort();
    print!("{{\"answer\":\"{}\",", answer.unwrap());
    if args[1] == "nbody-simd-all" {
        for (i, h) in lanes.iter().enumerate() {
            print!("\"lane{i}\":\"{h}\",");
        }
    }
    println!("\"kernel_ns\":{}}}", took[TRIALS / 2] / reps);
}
