use bytes::{Buf, Bytes};
use parquet::basic::{Encoding, Type};
use parquet::column::page::Page;
use parquet::encodings::rle::RleDecoder;
use parquet::file::reader::{FileReader, SerializedFileReader};
use std::fs::{self, File};
use std::hint::black_box;
use std::io::{BufWriter, Write};
use std::time::Instant;

fn hex(data: &[u8]) -> String {
    use std::fmt::Write;
    let mut s = String::with_capacity(data.len() * 2);
    for b in data {
        write!(s, "{b:02x}").unwrap();
    }
    s
}

fn extract(path: &str) {
    let reader = SerializedFileReader::new(File::open(path).unwrap()).unwrap();
    for g in 0..reader.num_row_groups() {
        let group = reader.get_row_group(g).unwrap();
        for c in 0..group.num_columns() {
            let desc = group.metadata().column(c).column_descr();
            assert_eq!(desc.max_rep_level(), 0);
            assert!(desc.max_def_level() <= 1);
            let mut dict = Vec::new();
            for (p, page) in group.get_column_page_reader(c).unwrap().enumerate() {
                let page = page.unwrap();
                let n = page.num_values() as usize;
                let encoding = page.encoding();
                let (levels, mut data) = match page {
                    Page::DictionaryPage { mut buf, .. } => {
                        let size = match desc.physical_type() {
                            Type::INT32 | Type::FLOAT => 4,
                            Type::INT64 | Type::DOUBLE => 8,
                            Type::INT96 => 12,
                            Type::BYTE_ARRAY => 0,
                            t => panic!("unexpected dictionary {t:?}"),
                        };
                        println!("dict\t{g}/{c}\t{size}\t{n}\t{}", hex(&buf));
                        for _ in 0..n {
                            let len = if size == 0 {
                                buf.get_u32_le() as usize
                            } else {
                                size
                            };
                            dict.push(buf.split_to(len));
                        }
                        assert!(buf.is_empty());
                        continue;
                    }
                    Page::DataPage {
                        mut buf,
                        def_level_encoding,
                        ..
                    } => {
                        let len = if desc.max_def_level() == 1 && n > 0 {
                            assert_eq!(def_level_encoding, Encoding::RLE);
                            buf.get_u32_le() as usize
                        } else {
                            0
                        };
                        (buf.split_to(len), buf)
                    }
                    Page::DataPageV2 {
                        mut buf,
                        def_levels_byte_len,
                        rep_levels_byte_len,
                        ..
                    } => {
                        buf.advance(rep_levels_byte_len as usize);
                        (buf.split_to(def_levels_byte_len as usize), buf)
                    }
                };
                let mut live = n;
                if !levels.is_empty() {
                    let mut d = RleDecoder::new(1);
                    d.set_data(levels.clone()).unwrap();
                    let mut decoded = vec![0u8; n];
                    assert_eq!(d.get_batch(&mut decoded).unwrap(), n);
                    live = decoded.iter().map(|&x| x as usize).sum();
                } else {
                    assert!(n == 0 || desc.max_def_level() == 0);
                }
                let mut expanded = vec![Bytes::new(); live];
                let (width, ids) = if live != 0
                    && matches!(
                        encoding,
                        Encoding::PLAIN_DICTIONARY | Encoding::RLE_DICTIONARY
                    ) {
                    let w = data.get_u8();
                    let mut d = RleDecoder::new(w);
                    d.set_data(data.clone()).unwrap();
                    assert_eq!(
                        d.get_batch_with_dict(&dict, &mut expanded, live).unwrap(),
                        live
                    );
                    (w, data)
                } else {
                    expanded.clear();
                    (0, Bytes::new())
                };
                let mut words = Vec::new();
                for v in expanded {
                    words.extend_from_slice(&(v.len() as u32).to_le_bytes());
                    words.extend_from_slice(&v);
                }
                println!(
                    "page\t{g}/{c}/{p}\t{n}\t{}\t{width}\t{}\t{}",
                    hex(&levels),
                    hex(&ids),
                    hex(&words)
                );
            }
        }
    }
}

struct Input {
    data: Bytes,
    dict: Vec<u32>,
    width: u8,
    count: usize,
    padding: usize,
}

fn main() {
    let args: Vec<_> = std::env::args().collect();
    if args[1] == "extract" {
        return extract(&args[2]);
    }
    let op = args[1].as_str();
    let rounds: usize = args[3].parse().unwrap();
    static CORPUS: std::sync::OnceLock<Vec<u8>> = std::sync::OnceLock::new();
    let mut buf = Bytes::from_static(CORPUS.get_or_init(|| fs::read(&args[2]).unwrap()));
    let mut decoders: Vec<_> = (0..=32).map(RleDecoder::new).collect();
    let mut pages = Vec::new();
    while buf.has_remaining() {
        let width = buf.get_u32_le() as u8;
        let count = buf.get_u32_le() as usize;
        let len = buf.get_u32_le() as usize;
        let entries = buf.get_u32_le();
        let data = buf.split_to(len);
        let dict = (0..entries).map(|_| buf.get_u32_le()).collect();
        pages.push(Input {
            data,
            dict,
            count,
            width,
            padding: 0,
        });
    }
    let cap = pages.iter().map(|p| p.count).max().unwrap();
    let mut levels = vec![0u8; cap];
    let mut words = vec![0u32; cap];
    let verify = rounds == 0;
    let mut output = BufWriter::new(std::io::stdout().lock());
    for k in 0..2 {
        let start = Instant::now();
        for _ in 0..if k == 0 || verify { 1 } else { rounds } {
            for p in &mut pages {
                let d = &mut decoders[p.width as usize];
                d.set_data(p.data.clone()).unwrap();
                let n = p.count;
                let read = match op {
                    "levels" => d.get_batch(&mut levels[..n]),
                    "indices" => d.get_batch(&mut words[..n]),
                    "gather" => d.get_batch_with_dict(&p.dict, &mut words[..n], n),
                    _ => panic!("unknown row"),
                }
                .unwrap_or_else(|e| {
                    eprintln!("{e}");
                    std::process::exit(2)
                });
                if verify && read != n {
                    eprintln!("short batch {read}/{n}");
                    std::process::exit(3)
                }
                if k == 0 {
                    p.padding = d.skip(7).unwrap();
                    continue;
                }
                if p.padding != 0 {
                    d.skip(p.padding).unwrap();
                }
                if verify {
                    if op == "levels" {
                        output.write_all(&levels[..n]).unwrap();
                    } else {
                        for word in &words[..n] {
                            output.write_all(&word.to_le_bytes()).unwrap();
                        }
                    }
                }
            }
        }
        let elapsed = start.elapsed().as_nanos();
        black_box((&levels, &words));
        if k != 0 && !verify {
            writeln!(output, "{elapsed}").unwrap();
        }
    }
}
