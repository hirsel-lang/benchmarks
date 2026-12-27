use std::time::Instant;

const IV: [u32; 8] = [
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
];

const K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

fn scalar(h: &mut [u32; 8], data: &[u8]) {
    for block in data.chunks_exact(64) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes(block[4 * i..4 * i + 4].try_into().unwrap());
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = *h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ (!e & g);
            let t1 = hh.wrapping_add(s1).wrapping_add(ch).wrapping_add(K[i]).wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        for (x, y) in h.iter_mut().zip([a, b, c, d, e, f, g, hh]) {
            *x = x.wrapping_add(y);
        }
    }
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "sha,sse2,ssse3,sse4.1")]
unsafe fn shani(h: &mut [u32; 8], data: &[u8]) {
    use std::arch::x86_64::*;
    let mask = _mm_set_epi64x(0x0c0d0e0f08090a0b, 0x0405060700010203);
    let t = _mm_loadu_si128(h.as_ptr() as *const __m128i);
    let mut s1 = _mm_loadu_si128(h.as_ptr().add(4) as *const __m128i);
    let t = _mm_shuffle_epi32(t, 0xb1);
    s1 = _mm_shuffle_epi32(s1, 0x1b);
    let mut s0 = _mm_alignr_epi8(t, s1, 8);
    s1 = _mm_blend_epi16(s1, t, 0xf0);
    for block in data.chunks_exact(64) {
        let (a0, b0) = (s0, s1);
        let p = block.as_ptr() as *const __m128i;
        let mut m = [
            _mm_shuffle_epi8(_mm_loadu_si128(p), mask),
            _mm_shuffle_epi8(_mm_loadu_si128(p.add(1)), mask),
            _mm_shuffle_epi8(_mm_loadu_si128(p.add(2)), mask),
            _mm_shuffle_epi8(_mm_loadu_si128(p.add(3)), mask),
        ];
        for r in 0..16 {
            let k = _mm_loadu_si128(K.as_ptr().add(4 * r) as *const __m128i);
            let x = _mm_add_epi32(m[r % 4], k);
            s1 = _mm_sha256rnds2_epu32(s1, s0, x);
            s0 = _mm_sha256rnds2_epu32(s0, s1, _mm_shuffle_epi32(x, 0x0e));
            if r < 12 {
                let a = _mm_sha256msg1_epu32(m[r % 4], m[(r + 1) % 4]);
                let b = _mm_add_epi32(a, _mm_alignr_epi8(m[(r + 3) % 4], m[(r + 2) % 4], 4));
                m[r % 4] = _mm_sha256msg2_epu32(b, m[(r + 3) % 4]);
            }
        }
        s0 = _mm_add_epi32(s0, a0);
        s1 = _mm_add_epi32(s1, b0);
    }
    let t = _mm_shuffle_epi32(s0, 0x1b);
    s1 = _mm_shuffle_epi32(s1, 0xb1);
    let lo = _mm_blend_epi16(t, s1, 0xf0);
    let hi = _mm_alignr_epi8(s1, t, 8);
    _mm_storeu_si128(h.as_mut_ptr() as *mut __m128i, lo);
    _mm_storeu_si128(h.as_mut_ptr().add(4) as *mut __m128i, hi);
}

fn compress(kind: &str, h: &mut [u32; 8], data: &[u8]) {
    match kind {
        "scalar" => scalar(h, data),
        "shani" => {
            assert!(is_x86_feature_detected!("sha") && is_x86_feature_detected!("sse4.1"));
            unsafe { shani(h, data) }
        }
        _ => panic!("unknown kind"),
    }
}

fn hash(kind: &str, data: &[u8]) -> [u8; 32] {
    let mut h = IV;
    let full = data.len() / 64 * 64;
    compress(kind, &mut h, &data[..full]);
    let mut tail = [0u8; 128];
    let rest = &data[full..];
    tail[..rest.len()].copy_from_slice(rest);
    tail[rest.len()] = 0x80;
    let len = if rest.len() < 56 { 64 } else { 128 };
    tail[len - 8..len].copy_from_slice(&((data.len() as u64) * 8).to_be_bytes());
    compress(kind, &mut h, &tail[..len]);
    let mut out = [0u8; 32];
    for (i, w) in h.iter().enumerate() {
        out[4 * i..4 * i + 4].copy_from_slice(&w.to_be_bytes());
    }
    out
}

fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    assert!(a.len() == 6 && a[1] == "sha256", "usage: sha256 KIND API BYTES ITERS");
    let (kind, api) = (a[2].as_str(), a[3].as_str());
    let n: usize = a[4].parse().unwrap();
    let iters: u64 = a[5].parse().unwrap();
    let b: Vec<u8> = (0..n).map(|i| (i.wrapping_mul(131).wrapping_add(7)) as u8).collect();
    let mut fold = 0u64;
    let t0 = Instant::now();
    let last = if api == "hash" {
        let mut d = [0u8; 32];
        for _ in 0..iters {
            d = hash(kind, std::hint::black_box(&b));
            fold += d[0] as u64;
        }
        hex(&d)
    } else {
        assert!(api == "blocks" && n % 64 == 0);
        let mut h = IV;
        for _ in 0..iters {
            h = IV;
            compress(kind, &mut h, std::hint::black_box(&b));
            fold += (h[0] & 0xff) as u64;
        }
        let mut out = [0u8; 32];
        for (i, w) in h.iter().enumerate() {
            out[4 * i..4 * i + 4].copy_from_slice(&w.to_be_bytes());
        }
        hex(&out)
    };
    let ns = t0.elapsed().as_nanos();
    println!("sha256 {api} {n} {iters} {ns} {last} {fold}");
}
