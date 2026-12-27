# Go binding

Write `dlist.go` in `package dlist` (standard library only). You may add more
`.go` files to the same package. The driver imports the package as
`bench/dlist`.

```go
package dlist

type DList struct { /* ... */ }

func New() *DList
func (l *DList) PushFront(value int64) uint64
func (l *DList) PushBack(value int64) uint64
func (l *DList) InsertBefore(node uint64, value int64) uint64
func (l *DList) InsertAfter(node uint64, value int64) uint64
func (l *DList) Remove(node uint64) int64
func (l *DList) PopFront() (value int64, ok bool)
func (l *DList) PopBack() (value int64, ok bool)
func (l *DList) MoveToFront(node uint64)
func (l *DList) Front() uint64           // 0 if the list is empty
func (l *DList) Back() uint64            // 0 if the list is empty
func (l *DList) Next(node uint64) uint64 // 0 if node is the last
func (l *DList) Prev(node uint64) uint64 // 0 if node is the first
func (l *DList) Get(node uint64) int64
func (l *DList) Len() int
```

- Handles are `uint64`; `0` is never a handle.
- `PopFront`, `PopBack`: `ok` is false if the list is empty.
- A handle is an integer, which the garbage collector does not treat as a
  reference. A solution that turns pointers into handles (for example with
  `unsafe`) must keep every node in the list reachable some other way, or
  the collector may free nodes the list still uses.
- `container/list` must not be used.
- The `unsafe` package is allowed; cgo is not.

Build and run commands used by the benchmark (the solution files are placed
in a `dlist/` directory next to the driver's `go.mod`):

```
go build -o driver .
./driver <case> <n> <reps> <warmup>
```
