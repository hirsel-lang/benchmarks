use super::{Instant, Run};
pub fn batch(seed: usize, n: usize, short: bool) -> Vec<u8> {
    let mut b = Vec::with_capacity(1 + 64 * n);
    b.push(n as u8);
    for j in 0..n {
        let len = 32 + (seed + j) % 32;
        b.push(len as u8);
        b.extend(((17 + seed * n + j) as u64).to_le_bytes());
        b.resize(b.len() + len - 8, (seed + j) as u8);
    }
    if short {
        b.pop();
    }
    b
}
pub fn parse(b: &[u8], mut visit: impl FnMut(&[u8])) -> bool {
    let Some((&n, mut rest)) = b.split_first() else {
        return false;
    };
    for _ in 0..n {
        let Some((&len, more)) = rest.split_first() else {
            return false;
        };
        if len < 8 || more.len() < len as usize {
            return false;
        }
        let (item, next) = more.split_at(len as usize);
        visit(item);
        rest = next;
    }
    rest.is_empty()
}

struct Decoder {
    buf: Vec<u8>,
    need: usize,
}
impl Decoder {
    fn poll(&mut self, part: &[u8]) -> bool {
        self.buf.extend_from_slice(part);
        if self.need == 0 && self.buf.len() >= 2 {
            self.need = 2 + u16::from_le_bytes(self.buf[..2].try_into().unwrap()) as usize;
        }
        self.need != 0 && self.buf.len() == self.need
    }
}
fn frames(step: usize, r: &mut Run) -> usize {
    assert!(matches!(step, 47 | 211));
    let mut src = 256u16.to_le_bytes().to_vec();
    src.extend(0..=255);
    let mut d = Decoder {
        buf: Vec::with_capacity(258),
        need: 0,
    };
    let start = Instant::now();
    for _ in 0..256 {
        let tick = r.tails.then(Instant::now);
        let mut at = 0;
        while at < 258 {
            let end = (at + step).min(258);
            let ready = d.poll(&src[at..end]);
            if r.check {
                assert_eq!(d.need, 258);
                assert_eq!(d.buf, &src[..end]);
                assert_eq!(ready, end == 258);
            }
            r.word(d.buf.len() as u64);
            r.word(ready as u64);
            at = end;
        }
        assert_eq!(d.need, 258);
        let payload = &d.buf[2..d.need];
        r.word(payload.len() as u64);
        r.word(payload[255] as u64);
        d.buf.clear();
        d.need = 0;
        if r.check {
            assert!(d.buf.is_empty() && d.need == 0 && d.buf.capacity() >= 258);
        }
        r.word(d.buf.len() as u64);
        if let Some(t) = tick {
            r.raw.push(t.elapsed().as_nanos());
        }
    }
    r.ns = start.elapsed().as_nanos();
    256
}
pub fn run(name: &str, r: &mut Run) -> usize {
    let (kind, size) = name.split_once('/').unwrap();
    let n = size.parse().unwrap();
    if kind == "poll" {
        return frames(n, r);
    }
    if kind.starts_with("wide-") {
        return super::wide::run(kind, n, r);
    }
    let short = kind == "short";
    assert!((kind == "batch" && matches!(n, 1 | 16 | 64)) || (short && n == 16));
    let buffers: Vec<_> = (0..256).map(|i| batch(i, n, short)).collect();
    let start = Instant::now();
    for b in &buffers {
        let tick = r.tails.then(Instant::now);
        let ok = parse(b, |item| {
            r.word(item.len() as u64);
            r.word(*item.last().unwrap() as u64);
        });
        if r.check {
            assert_ne!(ok, short);
        }
        r.word(ok as u64);
        if let Some(t) = tick {
            r.raw.push(t.elapsed().as_nanos());
        }
    }
    r.ns = start.elapsed().as_nanos();
    256
}
