# Go binding

Write `heap.go` in `package heap` (standard library only). You may add more
`.go` files to the same package. The driver imports the package as
`bench/heap`.

```go
package heap

type Heap struct { /* ... */ }

func New() *Heap
func Build(keys, values []int64) *Heap
func (h *Heap) Push(key, value int64)
func (h *Heap) Peek() (key, value int64, ok bool)
func (h *Heap) Pop() (key, value int64, ok bool)
func (h *Heap) Replace(key, value int64) (oldKey, oldValue int64, ok bool)
func (h *Heap) PushPop(key, value int64) (outKey, outValue int64)
func (h *Heap) Len() int
func (h *Heap) Slot(i int) (key, value int64)
```

- `Build` is the specification's `build`: it creates a heap of the entries
  `(keys[i], values[i])`. The two slices have the same length, which may be
  0. They belong to the caller and must not be modified or kept.
- `Peek`, `Pop`: `ok` is false if the heap is empty (the other results are
  then ignored).
- `Replace`: `ok` is false if the heap was empty; the new entry is added
  either way.
- `container/heap` and `sort`/`slices` sorting must not be used.
- The `unsafe` package is allowed; cgo is not.

Build and run commands used by the benchmark (the solution files are placed
in a `heap/` directory next to the driver's `go.mod`):

```
go build -o driver .
./driver <case> <n> <reps> <warmup>
```
