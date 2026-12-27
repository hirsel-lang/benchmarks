use std::fs::{self, File, OpenOptions};
use std::io::{self, BufRead, BufReader, Write};
use std::path::Path;

/// Append every measured batch, including regressions. Descriptor columns remain first.
pub fn write_result_to_file(
    path: &str,
    descriptors: &[(&str, &str)],
    values: &[(&str, &str)],
) -> io::Result<()> {
    let fields = descriptors.iter().chain(values);
    let mut keys = Vec::new();
    let mut row = Vec::new();
    for (name, value) in fields {
        if value.contains([',', '\r', '\n']) {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid CSV field",
            ));
        }
        keys.push(*name);
        row.push(*value);
    }
    let header = keys.join(",");
    fs::create_dir_all(Path::new(path).parent().unwrap())?;
    let mut file = OpenOptions::new().create(true).append(true).open(path)?;
    if file.metadata()?.len() == 0 {
        writeln!(file, "{header}")?;
    } else if BufReader::new(File::open(path)?)
        .lines()
        .next()
        .transpose()?
        .as_ref()
        != Some(&header)
    {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "CSV header differs",
        ));
    }
    writeln!(file, "{}", row.join(","))
}

#[test]
fn slower_batches_remain_visible() {
    let path = format!("target/history-{}.csv", std::process::id());
    for rps in ["100", "40", "80"] {
        write_result_to_file(&path, &[("lang", "rust")], &[("rps", rps)]).unwrap();
    }
    assert_eq!(
        fs::read_to_string(&path).unwrap(),
        "lang,rps\nrust,100\nrust,40\nrust,80\n"
    );
    fs::remove_file(path).unwrap();
}
