# Go binding

Write `rbtree.go` in `package rbtree` (standard library only). You may add more
`.go` files to the same package. The driver imports the package as
`bench/rbtree`.

```go
package rbtree

type RBTree struct { /* ... */ }

func New() *RBTree
func (t *RBTree) Insert(key, value int64) bool
func (t *RBTree) Get(key int64) (value int64, ok bool)
func (t *RBTree) Remove(key int64) bool
func (t *RBTree) Range(lo, hi int64, outKeys, outVals []int64) int
func (t *RBTree) Len() int
func (t *RBTree) Height() int
```

- `Range`: `outKeys` and `outVals` have the same length, which is the
  `limit`. Write the i-th matching entry to `outKeys[i]` and `outVals[i]` and
  return the number of entries written.

Build and run commands used by the benchmark (the solution files are placed
in a `rbtree/` directory next to the driver's `go.mod`):

```
go build -o driver .
./driver <case> <n> <reps> <warmup>
```
