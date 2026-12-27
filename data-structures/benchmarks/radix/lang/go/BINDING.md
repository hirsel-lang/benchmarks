# Go binding

Write `radix.go` in `package radix` (standard library only). You may add more
`.go` files to the same package. The driver imports the package as
`bench/radix`.

```go
package radix

type RadixTree struct { /* ... */ }

func New() *RadixTree
func (t *RadixTree) Insert(key []byte, value int64) bool
func (t *RadixTree) Get(key []byte) (value int64, ok bool)
func (t *RadixTree) Remove(key []byte) bool
func (t *RadixTree) LongestPrefix(key []byte) (length int, value int64, ok bool)
func (t *RadixTree) PrefixCount(prefix []byte) int
func (t *RadixTree) PrefixValues(prefix []byte, outValues []int64) int
func (t *RadixTree) Len() int
func (t *RadixTree) NodeCount() int
func (t *RadixTree) Height() int
```

- A key or prefix is a sub-slice of a buffer that belongs to the driver (all
  of a workload's keys sit in one contiguous buffer). It is valid only during
  the call and at most 255 bytes long; it may be empty. Copy the bytes you
  keep and never keep the slice itself (the driver reuses the buffer, and a
  kept slice would also keep the whole buffer alive).
- `Get`: `ok` is false if the key is absent (the value is then ignored).
- `LongestPrefix`: the length in bytes and the value of the longest stored
  key that is a prefix of `key`; `ok` is false if there is none.
- `PrefixValues`: `len(outValues)` is the `limit`. Write the i-th value, in
  key order, to `outValues[i]` and return the number written.
- Go's built-in `map` must not be used.
- The `unsafe` package is allowed; cgo is not.

Build and run commands used by the benchmark (the solution files are placed
in a `radix/` directory next to the driver's `go.mod`):

```
go build -o driver .
./driver <case> <n> <reps> <warmup>
```
