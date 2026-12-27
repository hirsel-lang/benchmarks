//! arrow-rs (`parquet` crate) peer: warm in-process cells.
//!
//!     pqrs DATASET OP COMP W WARM ITERS SRC OUT MANIFEST
//!
//! OP is full, proj, pred (reads of SRC), ramwrite (SRC decoded into
//! RecordBatches before the timer, then written to OUT) or streamwrite (SRC
//! read batch by batch and written to OUT).
//!
//! Reads parse Parquet metadata once per call and share `ArrowReaderMetadata`
//! across W worker threads without per-batch `arrow_cast`. Writes use a single
//! `ArrowWriter` for W=1 and parallel `ArrowRowGroupWriterFactory` encoding
//! across W threads for W>1. Prints one JSON line.

use std::fs::File;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Instant;

use arrow_array::cast::AsArray;
use arrow_array::types::{
    ArrowPrimitiveType, ByteArrayType, Date32Type, Date64Type, Float32Type, Float64Type,
    Int16Type, Int32Type, Int64Type, Int8Type, Time32MillisecondType, Time32SecondType,
    Time64MicrosecondType, Time64NanosecondType, TimestampMicrosecondType,
    TimestampMillisecondType, TimestampNanosecondType, TimestampSecondType, UInt16Type,
    UInt32Type, UInt64Type, UInt8Type,
};
use arrow_array::{
    Array, ArrayRef, BooleanArray, Date32Array, Date64Array, GenericByteArray, Int16Array,
    Int32Array, Int64Array, Int8Array, OffsetSizeTrait, RecordBatch, RecordBatchReader, Scalar,
    TimestampMicrosecondArray, TimestampMillisecondArray, TimestampNanosecondArray,
    TimestampSecondArray, UInt16Array, UInt32Array, UInt64Array, UInt8Array,
};
use arrow_buffer::ArrowNativeType;
use arrow_schema::{ArrowError, DataType, Schema, TimeUnit};
use parquet::arrow::arrow_reader::statistics::StatisticsConverter;
use parquet::arrow::arrow_reader::{
    ArrowPredicateFn, ArrowReaderMetadata, ArrowReaderOptions, ParquetRecordBatchReaderBuilder,
    RowFilter,
};
use parquet::arrow::arrow_writer::{compute_leaves, ArrowColumnChunk, ArrowRowGroupWriterFactory};
use parquet::arrow::{ArrowWriter, ProjectionMask};
use parquet::basic::{Compression, ZstdLevel};
use parquet::errors::ParquetError;
use parquet::file::properties::WriterProperties;
use serde_json::{json, Value};

const BATCH: usize = 65536;

#[derive(Clone)]
struct Col {
    name: String,
    kind: String,
}

#[derive(Clone)]
struct Filter {
    col: String,
    op: String,
    value: i64,
}

/// Per-column triple [n, a, b] (METHOD.md §4), merged by wrapping addition.
#[derive(Clone, Default, Debug, PartialEq, Eq)]
struct Sums {
    rows: u64,
    cols: Vec<[u64; 3]>,
}

impl Sums {
    fn merge(&mut self, o: &Sums) {
        self.rows += o.rows;
        for (a, b) in self.cols.iter_mut().zip(&o.cols) {
            for k in 0..3 {
                a[k] = a[k].wrapping_add(b[k]);
            }
        }
    }
}

fn bytes_triple<T: ByteArrayType>(a: &GenericByteArray<T>) -> [u64; 3]
where
    T::Offset: OffsetSizeTrait,
{
    let offs = a.value_offsets();
    let data = a.value_data();
    let (mut n, mut len, mut first) = (0u64, 0u64, 0u64);
    for i in 0..a.len() {
        if a.is_null(i) {
            continue;
        }
        n += 1;
        let (s, e) = (offs[i].as_usize(), offs[i + 1].as_usize());
        len += (e - s) as u64;
        if e > s {
            first += data[s] as u64;
        }
    }
    [n, len, first]
}

fn byte_slice_triple<'a>(iter: impl Iterator<Item = Option<&'a [u8]>>) -> [u64; 3] {
    let (mut n, mut len, mut first) = (0u64, 0u64, 0u64);
    for bytes in iter.flatten() {
        n += 1;
        len += bytes.len() as u64;
        if let Some(&b0) = bytes.first() {
            first += b0 as u64;
        }
    }
    [n, len, first]
}

#[inline]
fn primitive_int_triple<T: ArrowPrimitiveType>(
    arr: &ArrayRef,
    to_u64: impl Fn(T::Native) -> u64,
) -> [u64; 3] {
    let a = arr.as_primitive::<T>();
    let (mut n, mut s) = (0u64, 0u64);
    if a.null_count() == 0 {
        let vals = a.values();
        n = vals.len() as u64;
        for &v in vals.iter() {
            s = s.wrapping_add(to_u64(v));
        }
    } else {
        for v in a.iter().flatten() {
            n += 1;
            s = s.wrapping_add(to_u64(v));
        }
    }
    [n, s, 0]
}

fn triple(arr: &ArrayRef, kind: &str) -> Result<[u64; 3], ArrowError> {
    match kind {
        "f64" => {
            let a = arr.as_primitive::<Float64Type>();
            let (mut n, mut hi, mut lo) = (0u64, 0u64, 0u64);
            if a.null_count() == 0 {
                let vals = a.values();
                n = vals.len() as u64;
                for &v in vals.iter() {
                    let b = v.to_bits();
                    hi += b >> 32;
                    lo += b & 0xffff_ffff;
                }
            } else {
                for v in a.iter().flatten() {
                    let b = v.to_bits();
                    n += 1;
                    hi += b >> 32;
                    lo += b & 0xffff_ffff;
                }
            }
            Ok([n, hi, lo])
        }
        "text" | "blob" => Ok(match arr.data_type() {
            DataType::Utf8 => bytes_triple(arr.as_string::<i32>()),
            DataType::LargeUtf8 => bytes_triple(arr.as_string::<i64>()),
            DataType::Binary => bytes_triple(arr.as_binary::<i32>()),
            DataType::LargeBinary => bytes_triple(arr.as_binary::<i64>()),
            DataType::Utf8View => byte_slice_triple(
                arr.as_string_view().iter().map(|opt| opt.map(str::as_bytes)),
            ),
            DataType::BinaryView => byte_slice_triple(arr.as_binary_view().iter()),
            t => return Err(ArrowError::CastError(format!("{t} is not text"))),
        }),
        _ => Ok(match arr.data_type() {
            DataType::Int8 => primitive_int_triple::<Int8Type>(arr, |v| (v as i64) as u64),
            DataType::Int16 => primitive_int_triple::<Int16Type>(arr, |v| (v as i64) as u64),
            DataType::Int32 => primitive_int_triple::<Int32Type>(arr, |v| (v as i64) as u64),
            DataType::Int64 => primitive_int_triple::<Int64Type>(arr, |v| v as u64),
            DataType::UInt8 => primitive_int_triple::<UInt8Type>(arr, |v| v as u64),
            DataType::UInt16 => primitive_int_triple::<UInt16Type>(arr, |v| v as u64),
            DataType::UInt32 => primitive_int_triple::<UInt32Type>(arr, |v| v as u64),
            DataType::UInt64 => primitive_int_triple::<UInt64Type>(arr, |v| v),
            DataType::Timestamp(TimeUnit::Second, _) => {
                primitive_int_triple::<TimestampSecondType>(arr, |v| v as u64)
            }
            DataType::Timestamp(TimeUnit::Millisecond, _) => {
                primitive_int_triple::<TimestampMillisecondType>(arr, |v| v as u64)
            }
            DataType::Timestamp(TimeUnit::Microsecond, _) => {
                primitive_int_triple::<TimestampMicrosecondType>(arr, |v| v as u64)
            }
            DataType::Timestamp(TimeUnit::Nanosecond, _) => {
                primitive_int_triple::<TimestampNanosecondType>(arr, |v| v as u64)
            }
            DataType::Date32 => primitive_int_triple::<Date32Type>(arr, |v| (v as i64) as u64),
            DataType::Date64 => primitive_int_triple::<Date64Type>(arr, |v| v as u64),
            DataType::Time32(TimeUnit::Second) => {
                primitive_int_triple::<Time32SecondType>(arr, |v| (v as i64) as u64)
            }
            DataType::Time32(TimeUnit::Millisecond) => {
                primitive_int_triple::<Time32MillisecondType>(arr, |v| (v as i64) as u64)
            }
            DataType::Time64(TimeUnit::Microsecond) => {
                primitive_int_triple::<Time64MicrosecondType>(arr, |v| v as u64)
            }
            DataType::Time64(TimeUnit::Nanosecond) => {
                primitive_int_triple::<Time64NanosecondType>(arr, |v| v as u64)
            }
            DataType::Float32 => {
                primitive_int_triple::<Float32Type>(arr, |v| (v as i64) as u64)
            }
            DataType::Boolean => {
                let a = arr.as_boolean();
                let (mut n, mut s) = (0u64, 0u64);
                for v in a.iter().flatten() {
                    n += 1;
                    s = s.wrapping_add(v as u64);
                }
                [n, s, 0]
            }
            t => return Err(ArrowError::CastError(format!("unsupported integer column {t}"))),
        }),
    }
}

fn fold_batch(s: &mut Sums, b: &RecordBatch, cols: &[Col], col_indices: &[usize]) -> Result<(), ArrowError> {
    s.rows += b.num_rows() as u64;
    for (k, (c, &idx)) in cols.iter().zip(col_indices).enumerate() {
        let arr = b.column(idx);
        let t = triple(arr, &c.kind)?;
        for j in 0..3 {
            s.cols[k][j] = s.cols[k][j].wrapping_add(t[j]);
        }
    }
    Ok(())
}

fn typed_scalar(dt: &DataType, v: i64) -> Result<Scalar<ArrayRef>, ArrowError> {
    let arr: ArrayRef = match dt {
        DataType::Int8 => Arc::new(Int8Array::from(vec![i8::try_from(v).map_err(|_| {
            ArrowError::CastError(format!("{v} out of range for Int8"))
        })?])),
        DataType::Int16 => Arc::new(Int16Array::from(vec![i16::try_from(v).map_err(|_| {
            ArrowError::CastError(format!("{v} out of range for Int16"))
        })?])),
        DataType::Int32 => Arc::new(Int32Array::from(vec![i32::try_from(v).map_err(|_| {
            ArrowError::CastError(format!("{v} out of range for Int32"))
        })?])),
        DataType::Int64 => Arc::new(Int64Array::from(vec![v])),
        DataType::UInt8 => Arc::new(UInt8Array::from(vec![u8::try_from(v).map_err(|_| {
            ArrowError::CastError(format!("{v} out of range for UInt8"))
        })?])),
        DataType::UInt16 => Arc::new(UInt16Array::from(vec![u16::try_from(v).map_err(|_| {
            ArrowError::CastError(format!("{v} out of range for UInt16"))
        })?])),
        DataType::UInt32 => Arc::new(UInt32Array::from(vec![u32::try_from(v).map_err(|_| {
            ArrowError::CastError(format!("{v} out of range for UInt32"))
        })?])),
        DataType::UInt64 => Arc::new(UInt64Array::from(vec![u64::try_from(v).map_err(|_| {
            ArrowError::CastError(format!("{v} out of range for UInt64"))
        })?])),
        DataType::Timestamp(TimeUnit::Second, tz) => {
            Arc::new(TimestampSecondArray::from(vec![v]).with_timezone_opt(tz.clone()))
        }
        DataType::Timestamp(TimeUnit::Millisecond, tz) => {
            Arc::new(TimestampMillisecondArray::from(vec![v]).with_timezone_opt(tz.clone()))
        }
        DataType::Timestamp(TimeUnit::Microsecond, tz) => {
            Arc::new(TimestampMicrosecondArray::from(vec![v]).with_timezone_opt(tz.clone()))
        }
        DataType::Timestamp(TimeUnit::Nanosecond, tz) => {
            Arc::new(TimestampNanosecondArray::from(vec![v]).with_timezone_opt(tz.clone()))
        }
        DataType::Date32 => Arc::new(Date32Array::from(vec![i32::try_from(v).map_err(|_| {
            ArrowError::CastError(format!("{v} out of range for Date32"))
        })?])),
        DataType::Date64 => Arc::new(Date64Array::from(vec![v])),
        t => return Err(ArrowError::CastError(format!("unsupported filter scalar {t}"))),
    };
    Ok(Scalar::new(arr))
}

fn compare_scalar(arr: &dyn Array, op: &str, s: &Scalar<ArrayRef>) -> Result<BooleanArray, ArrowError> {
    use arrow_ord::cmp;
    match op {
        ">=" => cmp::gt_eq(&arr, s),
        ">" => cmp::gt(&arr, s),
        "<" => cmp::lt(&arr, s),
        "<=" => cmp::lt_eq(&arr, s),
        "==" => cmp::eq(&arr, s),
        _ => Err(ArrowError::InvalidArgumentError(op.to_string())),
    }
}

#[derive(Clone)]
struct BoundFilter {
    col: String,
    op: String,
    scalar: Scalar<ArrayRef>,
}

fn bind_filters(schema: &Schema, filters: &[Filter]) -> Result<Vec<BoundFilter>, ArrowError> {
    filters
        .iter()
        .map(|f| {
            let field = schema.field_with_name(&f.col)?;
            Ok(BoundFilter {
                col: f.col.clone(),
                op: f.op.clone(),
                scalar: typed_scalar(field.data_type(), f.value)?,
            })
        })
        .collect()
}

/// Row groups whose min/max statistics cannot rule out every filter term.
fn kept_groups(metadata: &ArrowReaderMetadata, filters: &[BoundFilter]) -> Vec<usize> {
    let md = metadata.metadata();
    let n = md.num_row_groups();
    if filters.is_empty() {
        return (0..n).collect();
    }
    let mut keep = vec![true; n];
    for f in filters {
        let conv =
            StatisticsConverter::try_new(&f.col, metadata.schema(), metadata.parquet_schema())
                .unwrap();
        let mins = conv.row_group_mins(md.row_groups().iter()).unwrap();
        let maxs = conv.row_group_maxes(md.row_groups().iter()).unwrap();
        // A group is dropped only when its stats prove no row can match.
        let drop = match f.op.as_str() {
            ">=" => compare_scalar(maxs.as_ref(), "<", &f.scalar).unwrap(),
            ">" => compare_scalar(maxs.as_ref(), "<=", &f.scalar).unwrap(),
            "<" => compare_scalar(mins.as_ref(), ">=", &f.scalar).unwrap(),
            "<=" => compare_scalar(mins.as_ref(), ">", &f.scalar).unwrap(),
            _ => {
                let lo = compare_scalar(maxs.as_ref(), "<", &f.scalar).unwrap();
                let hi = compare_scalar(mins.as_ref(), ">", &f.scalar).unwrap();
                arrow_arith::boolean::or(&lo, &hi).unwrap()
            }
        };
        for g in 0..n {
            if drop.is_valid(g) && drop.value(g) {
                keep[g] = false;
            }
        }
    }
    (0..n).filter(|g| keep[*g]).collect()
}

fn read_groups(
    src: &str,
    metadata: ArrowReaderMetadata,
    groups: Vec<usize>,
    cols: &[Col],
    mask: ProjectionMask,
    fmask: Option<ProjectionMask>,
    filters: &[BoundFilter],
) -> Sums {
    let mut s = Sums { rows: 0, cols: vec![[0; 3]; cols.len()] };
    if groups.is_empty() {
        return s;
    }
    let mut b2 = ParquetRecordBatchReaderBuilder::new_with_metadata(
        File::open(src).unwrap(),
        metadata,
    )
    .with_row_groups(groups)
    .with_batch_size(BATCH);
    if let Some(fm) = fmask {
        let fl = filters.to_vec();
        let pred = ArrowPredicateFn::new(fm, move |batch: RecordBatch| {
            let mut acc: Option<BooleanArray> = None;
            for f in &fl {
                let m = compare_scalar(
                    batch.column_by_name(&f.col).unwrap().as_ref(),
                    &f.op,
                    &f.scalar,
                )?;
                acc = Some(match acc {
                    None => m,
                    Some(a) => arrow_arith::boolean::and(&a, &m)?,
                });
            }
            Ok(acc.unwrap())
        });
        b2 = b2.with_row_filter(RowFilter::new(vec![Box::new(pred)]));
    }
    let reader = b2.with_projection(mask).build().unwrap();
    let out_schema = reader.schema();
    let col_indices: Vec<usize> = cols
        .iter()
        .map(|c| out_schema.index_of(&c.name).expect("projected column"))
        .collect();
    for batch in reader {
        fold_batch(&mut s, &batch.unwrap(), cols, &col_indices).unwrap();
    }
    s
}

struct ReadPlan {
    metadata: ArrowReaderMetadata,
    mask: ProjectionMask,
    fmask: Option<ProjectionMask>,
    filters: Vec<BoundFilter>,
}

impl ReadPlan {
    fn prepare(src: &str, cols: &[Col], filters: &[Filter]) -> Self {
        let metadata =
            ArrowReaderMetadata::load(&File::open(src).unwrap(), ArrowReaderOptions::new())
                .unwrap();
        let pschema = metadata.parquet_schema();
        let idx = |name: &str| pschema.columns().iter().position(|c| c.name() == name).unwrap();
        let mask = ProjectionMask::roots(pschema, cols.iter().map(|c| idx(&c.name)));
        let bound = bind_filters(metadata.schema(), filters).unwrap();
        let fmask = if bound.is_empty() {
            None
        } else {
            Some(ProjectionMask::roots(pschema, bound.iter().map(|f| idx(&f.col))))
        };
        Self { metadata, mask, fmask, filters: bound }
    }
}

fn read_cell(src: &str, plan: &ReadPlan, w: usize, cols: &[Col]) -> Sums {
    let groups = kept_groups(&plan.metadata, &plan.filters);
    let w = w.max(1).min(groups.len().max(1));
    let mut parts: Vec<Vec<usize>> = vec![Vec::new(); w];
    let per = groups.len().div_ceil(w);
    for (i, g) in groups.into_iter().enumerate() {
        parts[i / per.max(1)].push(g);
    }
    let mut total = Sums { rows: 0, cols: vec![[0; 3]; cols.len()] };
    if w == 1 {
        total.merge(&read_groups(
            src,
            plan.metadata.clone(),
            parts.pop().unwrap(),
            cols,
            plan.mask.clone(),
            plan.fmask.clone(),
            &plan.filters,
        ));
        return total;
    }
    std::thread::scope(|sc| {
        let hs: Vec<_> = parts
            .into_iter()
            .map(|p| {
                let md = plan.metadata.clone();
                let mask = plan.mask.clone();
                let fmask = plan.fmask.clone();
                let fl = &plan.filters;
                sc.spawn(move || read_groups(src, md, p, cols, mask, fmask, fl))
            })
            .collect();
        for h in hs {
            total.merge(&h.join().unwrap());
        }
    });
    total
}

fn props(comp: &str, group: usize) -> WriterProperties {
    let c = if comp == "zstd" {
        Compression::ZSTD(ZstdLevel::try_new(3).unwrap())
    } else {
        Compression::UNCOMPRESSED
    };
    WriterProperties::builder()
        .set_compression(c)
        .set_max_row_group_row_count(Some(group))
        .build()
}

fn encode_row_group(
    factory: &ArrowRowGroupWriterFactory,
    schema: &Schema,
    rg_idx: usize,
    batches: &[RecordBatch],
) -> Result<Vec<ArrowColumnChunk>, ParquetError> {
    let mut col_writers = factory.create_column_writers(rg_idx)?;
    for batch in batches {
        let mut leaf_idx = 0;
        for (arr, field) in batch.columns().iter().zip(schema.fields()) {
            for leaf in compute_leaves(field, arr)? {
                col_writers[leaf_idx].write(&leaf)?;
                leaf_idx += 1;
            }
        }
    }
    col_writers.into_iter().map(|cw| cw.close()).collect()
}

fn encode_row_group_parallel_columns(
    factory: &ArrowRowGroupWriterFactory,
    schema: &Schema,
    rg_idx: usize,
    batches: &[RecordBatch],
    w: usize,
) -> Result<Vec<ArrowColumnChunk>, ParquetError> {
    let col_writers = factory.create_column_writers(rg_idx)?;
    let num_leaves = col_writers.len();
    let mut leaf_batches: Vec<Vec<_>> = (0..num_leaves).map(|_| Vec::with_capacity(batches.len())).collect();
    for batch in batches {
        let mut leaf_idx = 0;
        for (arr, field) in batch.columns().iter().zip(schema.fields()) {
            for leaf in compute_leaves(field, arr)? {
                leaf_batches[leaf_idx].push(leaf);
                leaf_idx += 1;
            }
        }
    }
    let slots: Vec<_> = col_writers
        .into_iter()
        .zip(leaf_batches)
        .map(|(cw, leaves)| std::sync::Mutex::new(Some((cw, leaves))))
        .collect();
    let out: Vec<_> = (0..num_leaves).map(|_| std::sync::Mutex::new(None)).collect();
    let next = AtomicUsize::new(0);
    let workers = w.min(num_leaves).max(1);
    std::thread::scope(|sc| {
        let handles: Vec<_> = (0..workers)
            .map(|_| {
                let slots = &slots;
                let out = &out;
                let next = &next;
                sc.spawn(move || -> Result<(), ParquetError> {
                    loop {
                        let i = next.fetch_add(1, Ordering::Relaxed);
                        if i >= num_leaves {
                            break;
                        }
                        let (mut cw, leaves) = slots[i].lock().unwrap().take().unwrap();
                        for leaf in &leaves {
                            cw.write(leaf)?;
                        }
                        let chunk = cw.close()?;
                        *out[i].lock().unwrap() = Some(chunk);
                    }
                    Ok(())
                })
            })
            .collect();
        for h in handles {
            h.join().unwrap()?;
        }
        Ok::<(), ParquetError>(())
    })?;
    Ok(out.into_iter().map(|m| m.into_inner().unwrap().unwrap()).collect())
}

fn pack_row_groups(batches: &[RecordBatch], group_rows: usize) -> Vec<Vec<RecordBatch>> {
    let mut groups: Vec<Vec<RecordBatch>> = Vec::new();
    let mut cur: Vec<RecordBatch> = Vec::new();
    let mut cur_rows = 0usize;
    for batch in batches {
        let mut offset = 0usize;
        let len = batch.num_rows();
        while offset < len {
            let take = (group_rows - cur_rows).min(len - offset);
            let slice = if offset == 0 && take == len {
                batch.clone()
            } else {
                batch.slice(offset, take)
            };
            cur.push(slice);
            cur_rows += take;
            offset += take;
            if cur_rows == group_rows {
                groups.push(std::mem::take(&mut cur));
                cur_rows = 0;
            }
        }
    }
    if !cur.is_empty() {
        groups.push(cur);
    }
    groups
}

fn write_batches(
    out: &str,
    schema: Arc<Schema>,
    batches: &[RecordBatch],
    p: WriterProperties,
    group_rows: usize,
    w: usize,
) -> Result<(), ParquetError> {
    if w <= 1 {
        let mut wr = ArrowWriter::try_new(File::create(out)?, schema, Some(p))?;
        for b in batches {
            wr.write(b)?;
        }
        wr.close()?;
        return Ok(());
    }
    let groups = pack_row_groups(batches, group_rows);
    let wr = ArrowWriter::try_new(File::create(out)?, schema.clone(), Some(p))?;
    let (mut file_writer, factory) = wr.into_serialized_writer()?;
    if groups.len() == 1 {
        let chunks = encode_row_group_parallel_columns(&factory, &schema, 0, &groups[0], w)?;
        let mut rg = file_writer.next_row_group()?;
        for chunk in chunks {
            chunk.append_to_row_group(&mut rg)?;
        }
        rg.close()?;
    } else if !groups.is_empty() {
        let num_groups = groups.len();
        let workers = w.min(num_groups);
        // Process in waves of up to `w` row groups so peak buffered memory stays bounded.
        for wave_start in (0..num_groups).step_by(workers) {
            let wave_end = (wave_start + workers).min(num_groups);
            let wave = &groups[wave_start..wave_end];
            let encoded: Vec<Result<Vec<ArrowColumnChunk>, ParquetError>> = std::thread::scope(|sc| {
                let handles: Vec<_> = wave
                    .iter()
                    .enumerate()
                    .map(|(local_i, rg_batches)| {
                        let rg_idx = wave_start + local_i;
                        let factory = &factory;
                        let schema = &schema;
                        sc.spawn(move || encode_row_group(factory, schema, rg_idx, rg_batches))
                    })
                    .collect();
                handles.into_iter().map(|h| h.join().unwrap()).collect()
            });
            for chunks in encoded {
                let mut rg = file_writer.next_row_group()?;
                for chunk in chunks? {
                    chunk.append_to_row_group(&mut rg)?;
                }
                rg.close()?;
            }
        }
    }
    file_writer.close()?;
    Ok(())
}

fn stream_write(
    src: &str,
    out: &str,
    p: WriterProperties,
    group_rows: usize,
    w: usize,
) -> Result<(), ParquetError> {
    let r = ParquetRecordBatchReaderBuilder::try_new(File::open(src)?)?
        .with_batch_size(group_rows)
        .build()?;
    let schema = r.schema();
    if w <= 1 {
        let mut wr = ArrowWriter::try_new(File::create(out)?, schema, Some(p))?;
        for b in r {
            wr.write(&b?)?;
        }
        wr.close()?;
        return Ok(());
    }
    let wr = ArrowWriter::try_new(File::create(out)?, schema.clone(), Some(p))?;
    let (mut file_writer, factory) = wr.into_serialized_writer()?;
    let mut wave: Vec<Vec<RecordBatch>> = Vec::with_capacity(w);
    let mut cur: Vec<RecordBatch> = Vec::new();
    let mut cur_rows = 0usize;
    let mut rg_base = 0usize;

    let flush_wave = |file_writer: &mut parquet::file::writer::SerializedFileWriter<File>,
                      factory: &ArrowRowGroupWriterFactory,
                      schema: &Schema,
                      wave: &mut Vec<Vec<RecordBatch>>,
                      rg_base: &mut usize|
     -> Result<(), ParquetError> {
        if wave.is_empty() {
            return Ok(());
        }
        let encoded: Vec<Result<Vec<ArrowColumnChunk>, ParquetError>> = if wave.len() == 1 {
            vec![encode_row_group_parallel_columns(factory, schema, *rg_base, &wave[0], w)]
        } else {
            let start = *rg_base;
            std::thread::scope(|sc| {
                let handles: Vec<_> = wave
                    .iter()
                    .enumerate()
                    .map(|(local_i, rg_batches)| {
                        let rg_idx = start + local_i;
                        sc.spawn(move || encode_row_group(factory, schema, rg_idx, rg_batches))
                    })
                    .collect();
                handles.into_iter().map(|h| h.join().unwrap()).collect()
            })
        };
        for chunks in encoded {
            let mut rg = file_writer.next_row_group()?;
            for chunk in chunks? {
                chunk.append_to_row_group(&mut rg)?;
            }
            rg.close()?;
            *rg_base += 1;
        }
        wave.clear();
        Ok(())
    };

    for batch in r {
        let batch = batch?;
        let mut offset = 0usize;
        let len = batch.num_rows();
        while offset < len {
            let take = (group_rows - cur_rows).min(len - offset);
            let slice = if offset == 0 && take == len {
                batch.clone()
            } else {
                batch.slice(offset, take)
            };
            cur.push(slice);
            cur_rows += take;
            offset += take;
            if cur_rows == group_rows {
                wave.push(std::mem::take(&mut cur));
                cur_rows = 0;
                if wave.len() == w {
                    flush_wave(&mut file_writer, &factory, &schema, &mut wave, &mut rg_base)?;
                }
            }
        }
    }
    if !cur.is_empty() {
        wave.push(cur);
    }
    flush_wave(&mut file_writer, &factory, &schema, &mut wave, &mut rg_base)?;
    file_writer.close()?;
    Ok(())
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let (name, op, comp) = (&a[1], a[2].as_str(), a[3].as_str());
    let w: usize = a[4].parse().unwrap();
    let warm: usize = a[5].parse().unwrap();
    let iters: usize = a[6].parse().unwrap();
    let (src, out) = (a[7].clone(), a[8].clone());
    let m: Value = serde_json::from_reader(File::open(&a[9]).unwrap()).unwrap();
    let ds = m["datasets"]
        .as_array()
        .unwrap()
        .iter()
        .find(|d| d["name"] == name.as_str())
        .unwrap()
        .clone();
    let group = ds["group_rows"].as_u64().unwrap() as usize;
    let all: Vec<Col> = ds["columns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| Col {
            name: c["name"].as_str().unwrap().into(),
            kind: c["kind"].as_str().unwrap().into(),
        })
        .collect();

    let mut run: Box<dyn FnMut() -> Option<Sums>> = match op {
        "ramwrite" => {
            let r = ParquetRecordBatchReaderBuilder::try_new(File::open(&src).unwrap())
                .unwrap()
                .with_batch_size(group)
                .build()
                .unwrap();
            let batches: Vec<RecordBatch> = r.map(|b| b.unwrap()).collect();
            let schema = batches[0].schema();
            let p = props(comp, group);
            Box::new(move || {
                write_batches(&out, schema.clone(), &batches, p.clone(), group, w).unwrap();
                None
            })
        }
        "streamwrite" => {
            let p = props(comp, group);
            Box::new(move || {
                stream_write(&src, &out, p.clone(), group, w).unwrap();
                None
            })
        }
        _ => {
            let spec = &ds["cells"][op];
            let cols: Vec<Col> = if spec["columns"] == "*" {
                all.clone()
            } else {
                spec["columns"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .map(|n| all.iter().find(|c| c.name == n.as_str().unwrap()).unwrap().clone())
                    .collect()
            };
            let filters: Vec<Filter> = spec["filter"]
                .as_array()
                .map(|fs| {
                    fs.iter()
                        .map(|f| Filter {
                            col: f[0].as_str().unwrap().into(),
                            op: f[1].as_str().unwrap().into(),
                            value: f[2].as_i64().unwrap(),
                        })
                        .collect()
                })
                .unwrap_or_default();
            Box::new(move || {
                let plan = ReadPlan::prepare(&src, &cols, &filters);
                Some(read_cell(&src, &plan, w, &cols))
            })
        }
    };

    let (mut warm_ns, mut ns, mut last) = (Vec::new(), Vec::new(), None);
    for k in 0..warm + iters {
        let t0 = Instant::now();
        last = run();
        let dt = t0.elapsed().as_nanos() as u64;
        if k < warm {
            warm_ns.push(dt);
        } else {
            ns.push(dt);
        }
    }
    let mut res = json!({"warm_ns": warm_ns, "ns": ns});
    if let Some(s) = last {
        let spec = &ds["cells"][op];
        let names: Vec<String> = if spec["columns"] == "*" {
            all.iter().map(|c| c.name.clone()).collect()
        } else {
            spec["columns"]
                .as_array()
                .unwrap()
                .iter()
                .map(|n| n.as_str().unwrap().to_string())
                .collect()
        };
        let cols: serde_json::Map<String, Value> =
            names.into_iter().zip(s.cols).map(|(n, t)| (n, json!(t))).collect();
        res["sums"] = json!({"rows": s.rows, "cols": cols});
    }
    println!("{res}");
}

#[cfg(test)]
mod tests {
    use super::*;
    use arrow_array::{
        BinaryViewArray, Float64Array, StringArray, StringViewArray,
    };
    use arrow_schema::Field;

    fn sample_batches(num_groups: usize, rows_per_group: usize) -> (Arc<Schema>, Vec<RecordBatch>) {
        let schema = Arc::new(Schema::new(vec![
            Field::new("id", DataType::Int32, true),
            Field::new("u16", DataType::UInt16, true),
            Field::new("ts", DataType::Timestamp(TimeUnit::Microsecond, None), true),
            Field::new("val", DataType::Float64, true),
            Field::new("txt", DataType::Utf8, true),
        ]));
        let mut batches = Vec::with_capacity(num_groups);
        for g in 0..num_groups {
            let base = (g * rows_per_group) as i32;
            let ids: Vec<Option<i32>> = (0..rows_per_group)
                .map(|i| if i % 17 == 0 { None } else { Some(base + i as i32 - 5) })
                .collect();
            let u16s: Vec<Option<u16>> = (0..rows_per_group)
                .map(|i| Some(((g * 100 + i) % 65000) as u16))
                .collect();
            let ts: Vec<Option<i64>> = (0..rows_per_group)
                .map(|i| Some(1_706_140_000_000_000 + ((g * rows_per_group + i) as i64) * 1_000_000))
                .collect();
            let vals: Vec<Option<f64>> = (0..rows_per_group)
                .map(|i| Some((g * rows_per_group + i) as f64 * 0.25))
                .collect();
            let txts: Vec<Option<String>> = (0..rows_per_group)
                .map(|i| if i % 11 == 0 { None } else { Some(format!("row-{g}-{i}")) })
                .collect();
            let b = RecordBatch::try_new(
                schema.clone(),
                vec![
                    Arc::new(Int32Array::from(ids)),
                    Arc::new(UInt16Array::from(u16s)),
                    Arc::new(TimestampMicrosecondArray::from(ts)),
                    Arc::new(Float64Array::from(vals)),
                    Arc::new(StringArray::from(txts)),
                ],
            )
            .unwrap();
            batches.push(b);
        }
        (schema, batches)
    }

    #[test]
    fn parallel_write_matches_single_threaded_and_filtered_read() {
        let (schema, batches) = sample_batches(6, 256);
        let cols = vec![
            Col { name: "id".into(), kind: "int32".into() },
            Col { name: "u16".into(), kind: "uint16".into() },
            Col { name: "ts".into(), kind: "micros".into() },
            Col { name: "val".into(), kind: "f64".into() },
            Col { name: "txt".into(), kind: "text".into() },
        ];
        let tmp = std::env::temp_dir().join(format!("pqrs-test-{}", std::process::id()));
        std::fs::create_dir_all(&tmp).unwrap();
        let w1_path = tmp.join("w1.parquet").to_string_lossy().into_owned();
        let w4_path = tmp.join("w4.parquet").to_string_lossy().into_owned();
        let sw4_path = tmp.join("sw4.parquet").to_string_lossy().into_owned();

        write_batches(&w1_path, schema.clone(), &batches, props("zstd", 256), 256, 1).unwrap();
        write_batches(&w4_path, schema.clone(), &batches, props("zstd", 256), 256, 4).unwrap();
        stream_write(&w1_path, &sw4_path, props("zstd", 256), 256, 4).unwrap();

        let p1 = ReadPlan::prepare(&w1_path, &cols, &[]);
        let p4 = ReadPlan::prepare(&w4_path, &cols, &[]);
        let ps4 = ReadPlan::prepare(&sw4_path, &cols, &[]);
        assert_eq!(p4.metadata.metadata().num_row_groups(), 6);
        assert_eq!(ps4.metadata.metadata().num_row_groups(), 6);

        let s1 = read_cell(&w1_path, &p1, 1, &cols);
        let s4 = read_cell(&w4_path, &p4, 4, &cols);
        let ss4 = read_cell(&sw4_path, &ps4, 4, &cols);
        assert_eq!(s1, s4);
        assert_eq!(s1, ss4);
        assert_eq!(s1.rows, 6 * 256);

        let filters = vec![Filter {
            col: "ts".into(),
            op: ">=".into(),
            value: 1_706_140_000_000_000 + 700 * 1_000_000,
        }];
        let fp1 = ReadPlan::prepare(&w1_path, &cols, &filters);
        let fp4 = ReadPlan::prepare(&w4_path, &cols, &filters);
        assert_eq!(read_cell(&w1_path, &fp1, 1, &cols), read_cell(&w4_path, &fp4, 4, &cols));
        assert_eq!(read_cell(&w4_path, &fp4, 4, &cols).rows, 6 * 256 - 700);

        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn triple_handles_view_and_signed_types_without_cast() {
        let sv: ArrayRef = Arc::new(StringViewArray::from(vec![Some("abc"), None, Some("z")]));
        assert_eq!(triple(&sv, "text").unwrap(), [2, 4, b'a' as u64 + b'z' as u64]);

        let bv: ArrayRef = Arc::new(BinaryViewArray::from(vec![Some(&b"\x02\x03"[..]), Some(&b""[..])]));
        assert_eq!(triple(&bv, "blob").unwrap(), [2, 2, 2]);

        let neg: ArrayRef = Arc::new(Int16Array::from(vec![Some(-1i16), Some(5i16), None]));
        assert_eq!(triple(&neg, "int16").unwrap(), [2, 4u64, 0]);
    }
}
