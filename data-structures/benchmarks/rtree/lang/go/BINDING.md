# Go binding

Write `rtree.go` in `package rtree` (standard library only). You may add more
`.go` files to the same package. The driver imports the package as
`bench/rtree`.

```go
package rtree

type RTree struct { /* ... */ }

func New() *RTree
func (t *RTree) Insert(x0, y0, x1, y1, id int32)
func (t *RTree) Remove(x0, y0, x1, y1, id int32) bool
func (t *RTree) Search(x0, y0, x1, y1 int32, outIDs []int32) int
func (t *RTree) Nearest(x, y int32, k int, outIDs []int32) int
func (t *RTree) Len() int
func (t *RTree) Height() int
func (t *RTree) NodeCount() int
```

- Coordinates and ids are `int32`, always within the ranges of the
  specification (coordinates in `[0, 2^20)`, ids in `[0, 2^31)`).
- `Search`: the cap is `len(outIDs)`. It returns the total number of matches
  and writes the ids of the first `min(total, len(outIDs))` it finds to
  `outIDs`.
- `Nearest`: `len(outIDs) >= k`. It writes `min(k, Len())` ids to `outIDs`
  and returns how many it wrote. It may keep scratch space in the tree.
- The driver never copies a tree; it keeps only the `*RTree`.
- Maps and `container/list` must not hold the entries or the nodes; plain
  slices used as node storage or node pools are fine, and so are
  `container/heap` and `slices`/`sort` sorting used as scratch inside one
  operation (for example the candidate queue of `Nearest`).
- The `unsafe` package is allowed; cgo is not.

Build and run commands used by the benchmark (the solution files are placed
in a `rtree/` directory next to the driver's `go.mod`):

```
go build -o driver .
./driver <case> <n> <reps> <warmup>
```
