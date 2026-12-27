# Go binding

Write `unionfind.go` in `package unionfind` (standard library only). You may
add more `.go` files to the same package. The driver imports the package as
`bench/unionfind`.

```go
package unionfind

type UnionFind struct { /* ... */ }

func New(n uint32) *UnionFind                // new(n): elements 0 .. n-1, n may be 0
func (u *UnionFind) Find(x uint32) uint32
func (u *UnionFind) Union(a, b uint32) bool
func (u *UnionFind) Connected(a, b uint32) bool
func (u *UnionFind) SetSize(x uint32) uint32  // the specification's set_size
func (u *UnionFind) Sets() uint32
func (u *UnionFind) Len() uint32
func (u *UnionFind) Parent(x uint32) uint32
```

- Elements and counts are `uint32`; `n` is less than 2^31.
- `Find`, `Union`, `Connected` and `SetSize` may shorten paths; `Parent` must
  not change anything.
- The driver never copies a structure; it keeps only the `*UnionFind`.
- Maps, `container/list` and other library containers must not be used to
  hold the sets or their members; plain slices of integers are fine.
- The `unsafe` package is allowed; cgo is not.

Build and run commands used by the benchmark (the solution files are placed
in a `unionfind/` directory next to the driver's `go.mod`):

```
go build -o driver .
./driver <case> <n> <reps> <warmup>
```
