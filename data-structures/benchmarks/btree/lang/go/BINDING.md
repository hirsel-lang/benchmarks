# Go binding

Write `btree.go` in `package btree` (standard library only). You may add more
`.go` files to the same package. The driver imports the package as
`bench/btree`.

```go
package btree

type BTree struct { /* ... */ }

func New() *BTree
func (t *BTree) Insert(key, value int64) bool
func (t *BTree) Get(key int64) (value int64, ok bool)
func (t *BTree) Remove(key int64) bool
func (t *BTree) Range(lo, hi int64, outKeys, outVals []int64) int
func (t *BTree) Len() int
func (t *BTree) Height() int
```

- `Range`: `outKeys` and `outVals` have the same length, which is the
  `limit`. Write the i-th matching entry to `outKeys[i]` and `outVals[i]` and
  return the number of entries written.

Build and run commands used by the benchmark (the solution files are placed
in a `btree/` directory next to the driver's `go.mod`):

```
go build -o driver .
./driver <case> <n> <reps> <warmup>
```
