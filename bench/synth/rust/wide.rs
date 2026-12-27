use super::{Instant, Run};
#[derive(Debug)]
enum Bad {
    Invalid,
    Short,
}

fn width(input: &[u8]) -> Result<(usize, usize), Bad> {
    let head = *input.first().ok_or(Bad::Invalid)?;
    let (word, size) = match head & 3 {
        0 => return Ok(((head >> 2) as usize, 1)),
        1 => (
            u16::from_le_bytes(input.first_chunk().copied().ok_or(Bad::Invalid)?) as usize,
            2,
        ),
        2 => (
            u32::from_le_bytes(input.first_chunk().copied().ok_or(Bad::Invalid)?) as usize,
            4,
        ),
        _ => return Err(Bad::Invalid),
    };
    if word < (if size == 2 { 256 } else { 65536 }) {
        return Err(Bad::Invalid);
    }
    Ok((word >> 2, size))
}

fn scan(input: &[u8], validate: bool, r: &mut Run) -> Result<(usize, usize), Bad> {
    let (count, mut at) = width(input)?;
    for _ in 0..count {
        let (n, used) = width(&input[at..])?;
        let end = at + used + n;
        let item = input.get(at..end).ok_or(Bad::Short)?;
        if !validate {
            r.word(item.len() as u64);
            r.word(*item.last().unwrap() as u64);
        }
        at = end;
    }
    Ok((count, at))
}

fn prefix(b: &mut Vec<u8>, n: usize) {
    match n {
        0..64 => b.push((n * 4) as u8),
        64..16384 => b.extend(((n * 4 + 1) as u16).to_le_bytes()),
        _ => b.extend(((n * 4 + 2) as u32).to_le_bytes()),
    }
}

fn wire(count: usize, short: bool, x: usize) -> Vec<u8> {
    let mut data = Vec::with_capacity(2 + 161 * count);
    prefix(&mut data, count);
    for j in 0..count {
        let n = match (count, j) {
            (64, 0) => 16384,
            (64, 1) => 63,
            _ => 96 + (x + j) % 64,
        };
        prefix(&mut data, n);
        data.resize(data.len() + n, (x + j) as u8);
    }
    if short {
        data.pop();
    }
    data
}

pub fn run(kind: &str, n: usize, r: &mut Run) -> usize {
    let short = kind == "wide-short";
    let validate = kind == "wide-validate";
    assert!((kind == "wide-batch" && matches!(n, 1 | 16 | 64)) || ((short || validate) && n == 16));
    let buffers: Vec<_> = (0..256).map(|x| wire(n, short, x)).collect();
    let start = Instant::now();
    for i in 0..256 {
        let b = &buffers[(i * 73 + 17) % 256];
        let tick = r.tails.then(Instant::now);
        match scan(b, validate, r) {
            Ok((count, end)) => {
                assert!(!short && count == n && end == b.len());
                if validate {
                    r.word(count as u64);
                    r.word(end as u64);
                }
                r.word(1);
            }
            Err(Bad::Short) => {
                assert!(short);
                r.word(0);
            }
            Err(Bad::Invalid) => panic!("invalid prefix"),
        }
        if let Some(t) = tick {
            r.raw.push(t.elapsed().as_nanos());
        }
    }
    r.ns = start.elapsed().as_nanos();
    256
}
