# Go binding

Write `skiplist.go` in `package skiplist` (standard library only). You may add
more `.go` files to the same package. The driver imports the package as
`bench/skiplist`.

```go
package skiplist

type SkipList struct { /* ... */ }

func New() *SkipList
func (t *SkipList) Insert(key, value int64) bool
func (t *SkipList) Get(key int64) (value int64, ok bool)
func (t *SkipList) Remove(key int64) bool
func (t *SkipList) Range(lo, hi int64, outKeys, outVals []int64) int
func (t *SkipList) Len() int
func (t *SkipList) Height() int
func (t *SkipList) LevelCount(level int) int
```

- `Range`: `outKeys` and `outVals` have the same length, which is the
  `limit`. Write the i-th matching entry to `outKeys[i]` and `outVals[i]` and
  return the number of entries written.
- `LevelCount` may be called with any level from 0 to `Height()` inclusive,
  including levels at or above your maximum height; it returns 0 for any
  level `>= Height()`.
- `math/rand`, `math/rand/v2` and `crypto/rand` must not be used: tower
  heights come from a generator you write yourself.
- The `unsafe` package is allowed; cgo is not.

Build and run commands used by the benchmark (the solution files are placed
in a `skiplist/` directory next to the driver's `go.mod`):

```
go build -o driver .
./driver <case> <n> <reps> <warmup>
```
