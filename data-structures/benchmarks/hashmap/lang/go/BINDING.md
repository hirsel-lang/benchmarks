# Go binding

Write `hashmap.go` in `package hashmap` (standard library only). You may add
more `.go` files to the same package. The driver imports the package as
`bench/hashmap`.

```go
package hashmap

type HashMap struct { /* ... */ }

func New() *HashMap
func (m *HashMap) Insert(key, value int64) bool
func (m *HashMap) Get(key int64) (value int64, ok bool)
func (m *HashMap) Remove(key int64) bool
func (m *HashMap) Scan(outKeys, outVals []int64) int
func (m *HashMap) Len() int
func (m *HashMap) Capacity() int
```

- `Scan`: write the i-th entry visited to `outKeys[i]` and `outVals[i]` and
  return the number of entries written, which is `Len()`. Both slices hold at
  least that many elements.
- Go's built-in `map` type must not be used.

Build and run commands used by the benchmark (the solution files are placed
in a `hashmap/` directory next to the driver's `go.mod`):

```
go build -o driver .
./driver <case> <n> <reps> <warmup>
```
