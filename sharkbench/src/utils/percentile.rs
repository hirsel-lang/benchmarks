/// Nearest rank on sorted observations, including the maximum for small samples.
pub fn p50<T: Copy>(values: &[T]) -> T {
    values[values.len().div_ceil(2) - 1]
}

pub fn p99<T: Copy>(values: &[T]) -> T {
    values[values.len() - values.len() / 100 - 1]
}

#[test]
fn nearest_rank() {
    for n in [1, 2, 3, 10, 99, 100, 101, 1000] {
        let v: Vec<usize> = (1..=n).collect();
        assert_eq!(p50(&v), n.div_ceil(2));
        assert_eq!(p99(&v), (99 * n).div_ceil(100));
    }
}
