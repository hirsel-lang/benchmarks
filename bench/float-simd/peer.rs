// Scalar-source peer. The compiler may vectorize independent columns and residues.
use std::hint::black_box;
use std::time::Instant;

const N: usize = 32;
const H: usize = 512;
const S: usize = 385;
const TRIALS: usize = 31;
const GEMM: usize = 128;
const FFT: usize = 512;
const SCORE: usize = 16384;

#[inline(never)]
fn gemm(a: &[f64], b: &[f64], c: &mut [f64], n: usize) {
    for i in 0..n {
        let mut j = 0;
        while n - j >= 4 {
            let mut acc = [0.0; 4];
            for k in 0..n {
                let x = a[i * n + k];
                for lane in 0..4 {
                    acc[lane] += x * b[k * n + j + lane];
                }
            }
            let at = i * n + j;
            c[at..at + 4].copy_from_slice(&acc);
            j += 4;
        }
        while j < n {
            let mut acc = 0.0;
            for k in 0..n {
                acc += a[i * n + k] * b[k * n + j];
            }
            c[i * n + j] = acc;
            j += 1;
        }
    }
}

#[inline(never)]
fn fft(re: &[f64], im: &[f64], wr: &[f64], wi: &[f64], out: &mut [f64], h: usize) {
    for j in 0..h {
        let x = re[h + j] * wr[j] - im[h + j] * wi[j];
        let y = re[h + j] * wi[j] + im[h + j] * wr[j];
        out[j] = re[j] + x;
        out[h + j] = re[j] - x;
        out[2 * h + j] = im[j] + y;
        out[3 * h + j] = im[j] - y;
    }
}

#[inline(never)]
fn score(a: &[f32], b: &[f32], l2: bool) -> f32 {
    let product = |x: f32, y: f32| {
        if l2 {
            let d = x - y;
            d * d
        } else {
            x * y
        }
    };
    let mut acc = [0.0; 8];
    let mut i = 0;
    while a.len() - i >= 8 {
        for j in 0..8 {
            acc[j] += product(a[i + j], b[i + j]);
        }
        i += 8;
    }
    let lo = (acc[0] + acc[1]) + (acc[2] + acc[3]);
    let hi = (acc[4] + acc[5]) + (acc[6] + acc[7]);
    let mut sum = lo + hi;
    while i < a.len() {
        sum += product(a[i], b[i]);
        i += 1;
    }
    if l2 { -sum } else { sum }
}

fn median(ns: &mut [u128; TRIALS], reps: usize) -> f64 {
    ns.sort_unstable();
    ns[TRIALS / 2] as f64 / reps as f64
}

fn main() {
    let mut a = vec![0.5; N * N];
    let b = vec![0.25; N * N];
    let wr = vec![0.5; H];
    let wi = vec![-0.25; H];
    let mut c = vec![0.0; N * N];
    let mut out = vec![0.0; 4 * H];
    let mut x = vec![0.5; S];
    let y = vec![0.25; S];
    let mut ns = [[0; TRIALS]; 4];
    for trial in 0..=TRIALS {
        c.fill(0.0);
        out.fill(0.0);
        let mut dot = 0.0;
        let mut l2 = 0.0;
        let t0 = Instant::now();
        for r in 0..GEMM {
            a[r] = 0.5;
            gemm(black_box(&a), &b, &mut c, N);
        }
        let t1 = Instant::now();
        for r in 0..FFT {
            a[r] = 0.5;
            fft(black_box(&a), &b, &wr, &wi, &mut out, H);
        }
        let t2 = Instant::now();
        for r in 0..SCORE {
            x[r % S] = 0.5;
            dot = score(black_box(&x), &y, false);
        }
        let t3 = Instant::now();
        for r in 0..SCORE {
            x[r % S] = 0.5;
            l2 = score(black_box(&x), &y, true);
        }
        let t4 = Instant::now();
        assert!(c.iter().all(|v| v.to_bits() == 4.0_f64.to_bits()));
        let want = [0.8125_f64, 0.1875, 0.25, 0.25];
        for (i, v) in out.iter().enumerate() {
            assert_eq!(v.to_bits(), want[i / H].to_bits());
        }
        assert_eq!(dot.to_bits(), 48.125_f32.to_bits());
        assert_eq!(l2.to_bits(), (-24.0625_f32).to_bits());
        if trial > 0 {
            ns[0][trial - 1] = (t1 - t0).as_nanos();
            ns[1][trial - 1] = (t2 - t1).as_nanos();
            ns[2][trial - 1] = (t3 - t2).as_nanos();
            ns[3][trial - 1] = (t4 - t3).as_nanos();
        }
    }
    println!(
        r#"{{"ok":1,"gemm_ns":{:.3},"fft_ns":{:.3},"dot_ns":{:.3},"l2_ns":{:.3}}}"#,
        median(&mut ns[0], GEMM),
        median(&mut ns[1], FFT),
        median(&mut ns[2], SCORE),
        median(&mut ns[3], SCORE)
    );
}
