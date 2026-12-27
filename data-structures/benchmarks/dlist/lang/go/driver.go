// Doubly linked list benchmark driver (Go). This is a port of
// lang/cpp/driver.cpp, the canonical driver; it must produce identical
// "checksum" and "verify" values for a correct list. Keep the two files in
// step, case by case.
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//
//	{"case":"traverse","n":1000,"rep":0,"warmup":true,"ops":2000,
//	 "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//
//	setup   (untimed)  build the workload slices and, if needed, the list
//	timed   (timed)    a tight loop of list operations; results are summed
//	                   into "checksum" (wrapping uint64 arithmetic). A few
//	                   cases run it in several rounds and add the times up;
//	                   the work between rounds is untimed
//	verify  (untimed)  walk the list; results are hashed into "verify"
//
// Handles are opaque to the driver: it stores them, passes them back, and
// compares them with each other and with 0. They never enter a checksum.
//
// Go-specific: every case calls runtime.GC() after setup, immediately before
// each timed region, so that garbage left by setup and by earlier
// repetitions is not collected (and charged) inside the timed region. GC
// settings are otherwise left at their defaults.
package main

import (
	"fmt"
	"math"
	"os"
	"runtime"
	"strconv"
	"time"

	"bench/dlist"
)

// ---------------------------------------------------------------- helpers

// mix64 is the splitmix64 finalizer: a bijection on 64-bit integers.
func mix64(x uint64) uint64 {
	x += 0x9E3779B97F4A7C15
	x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9
	x = (x ^ (x >> 27)) * 0x94D049BB133111EB
	return x ^ (x >> 31)
}

// rnd is the j-th pseudo-random number of stream `salt`.
func rnd(salt, j uint64) uint64 { return mix64(mix64(salt) + j) }

// fold is an order-sensitive hash step (FNV-1a over 64-bit words).
const foldInit uint64 = 0xCBF29CE484222325

func fold(h *uint64, x uint64) { *h = (*h ^ x) * 0x100000001B3 }

func b2u(b bool) uint64 {
	if b {
		return 1
	}
	return 0
}

func fail(caseName string, n uint64, msg string) {
	fmt.Fprintf(os.Stderr, "FAIL %s n=%d: %s\n", caseName, n, msg)
	os.Exit(1)
}

// valAt is the value of the i-th element a case creates.
func valAt(i uint64) int64 { return int64(mix64(i ^ 0x5A5A5A5A5A5A5A5A)) }

// verifyFull hashes the observable state of the list: its length, every
// value from front to back and from back to front, then the results of a few
// operations at both ends. Every link is checked against its neighbour's.
// The list is left as it was found.
func verifyFull(caseName string, n uint64, l *dlist.DList) uint64 {
	h := foldInit
	length := uint64(l.Len())
	fold(&h, length)

	var count, before uint64
	for x := l.Front(); x != 0; x = l.Next(x) {
		if count == length {
			fail(caseName, n, "walking next() from front() visits more than len() nodes")
		}
		if l.Prev(x) != before {
			fail(caseName, n, fmt.Sprintf(
				"prev() of the node at position %d is not the node before it", count))
		}
		fold(&h, uint64(l.Get(x)))
		before = x
		count++
	}
	if count != length {
		fail(caseName, n, fmt.Sprintf(
			"walking next() from front() visits %d nodes, but len() = %d", count, length))
	}
	if l.Back() != before {
		fail(caseName, n, "back() is not the last node reached by next()")
	}

	var after uint64
	count = 0
	for x := l.Back(); x != 0; x = l.Prev(x) {
		if count == length {
			fail(caseName, n, "walking prev() from back() visits more than len() nodes")
		}
		if l.Next(x) != after {
			fail(caseName, n, fmt.Sprintf(
				"next() of the node %d places from the back is not the node after it", count))
		}
		fold(&h, uint64(l.Get(x)))
		after = x
		count++
	}
	if count != length {
		fail(caseName, n, fmt.Sprintf(
			"walking prev() from back() visits %d nodes, but len() = %d", count, length))
	}
	if l.Front() != after {
		fail(caseName, n, "front() is not the last node reached by prev()")
	}

	// Operations at both ends, undone again.
	a := l.PushFront(math.MinInt64)
	b := l.PushBack(math.MaxInt64)
	fold(&h, uint64(l.Get(l.Front())))
	fold(&h, uint64(l.Get(l.Back())))
	c := l.InsertAfter(a, 7)
	d := l.InsertBefore(b, -7)
	fold(&h, uint64(l.Len()))
	fold(&h, uint64(l.Get(l.Next(a))))
	fold(&h, uint64(l.Get(l.Prev(b))))
	fold(&h, b2u(l.Next(a) == c))
	fold(&h, b2u(l.Prev(b) == d))
	l.MoveToFront(d)
	fold(&h, b2u(l.Front() == d))
	fold(&h, b2u(l.Next(d) == a))
	fold(&h, b2u(l.Prev(a) == d))
	l.MoveToFront(d) // already the first: nothing changes
	fold(&h, uint64(l.Get(l.Front())))
	fold(&h, b2u(l.Prev(l.Front()) == 0))
	fold(&h, b2u(l.Next(l.Back()) == 0))
	fold(&h, uint64(l.Len()))
	fold(&h, uint64(l.Remove(c)))
	fold(&h, uint64(l.Remove(a)))
	v, ok := l.PopFront() // d
	fold(&h, b2u(ok))
	fold(&h, uint64(v))
	v, ok = l.PopBack() // b
	fold(&h, b2u(ok))
	fold(&h, uint64(v))
	fold(&h, uint64(l.Len()))
	if length == 0 {
		_, ok = l.PopFront()
		fold(&h, b2u(ok))
		_, ok = l.PopBack()
		fold(&h, b2u(ok))
		fold(&h, b2u(l.Front() == 0))
		fold(&h, b2u(l.Back() == 0))
	}
	return h
}

// buildSequential appends valAt(0..n) in order, keeping the handles (untimed
// setup). With a pool or a bump allocator the nodes end up in memory in list
// order.
func buildSequential(l *dlist.DList, hs []uint64, n uint64) {
	for i := uint64(0); i < n; i++ {
		hs[i] = l.PushBack(valAt(i))
	}
}

// scatterPlan says where the j-th element of a scattered list goes: next to
// a random earlier element (`at` is that element's number, `side` says
// before or after).
func scatterPlan(at []uint64, side []uint8, n uint64) {
	at[0] = 0
	side[0] = 0
	for j := uint64(1); j < n; j++ {
		r := rnd(1, j)
		at[j] = (r >> 1) % j
		side[j] = uint8(r & 1)
	}
}

// buildScattered builds a list of n elements in which every element is
// inserted next to a random earlier one (untimed setup). The order of the
// list is then unrelated to the order in which the nodes were created.
func buildScattered(l *dlist.DList, hs []uint64, n uint64) {
	at := make([]uint64, n)
	side := make([]uint8, n)
	scatterPlan(at, side, n)
	hs[0] = l.PushBack(valAt(0))
	for j := uint64(1); j < n; j++ {
		if side[j] != 0 {
			hs[j] = l.InsertAfter(hs[at[j]], valAt(j))
		} else {
			hs[j] = l.InsertBefore(hs[at[j]], valAt(j))
		}
	}
}

type result struct {
	ops, ns, checksum, verify uint64
}

// ------------------------------------------------------------------ cases

// push_back: 20 rounds of n appends to an empty list. Each round builds a
// new list; the previous one is destroyed outside the timed region
// (collected by the runtime.GC() before the timer).
func casePushBack(name string, n uint64) result {
	const rounds uint64 = 20
	vs := make([]int64, n)
	hs := make([]uint64, n)
	for i := uint64(0); i < n; i++ {
		vs[i] = valAt(i)
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		l := dlist.New()
		runtime.GC()
		t0 := time.Now()
		for i := uint64(0); i < n; i++ {
			hs[i] = l.PushBack(vs[i])
		}
		ns += uint64(time.Since(t0))
		acc += uint64(l.Len())
		fold(&h, uint64(l.Get(hs[n/2])))
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, l))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// insert_random: 4 rounds that each build a list of n elements by inserting
// every element immediately before or after a random element that is
// already in the list. Each round builds a new list.
func caseInsertRandom(name string, n uint64) result {
	const rounds uint64 = 4
	at := make([]uint64, n)
	hs := make([]uint64, n)
	side := make([]uint8, n)
	vs := make([]int64, n)
	scatterPlan(at, side, n)
	for i := uint64(0); i < n; i++ {
		vs[i] = valAt(i)
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		l := dlist.New()
		hs[0] = l.PushBack(vs[0])
		runtime.GC()
		t0 := time.Now()
		for j := uint64(1); j < n; j++ {
			if side[j] != 0 {
				hs[j] = l.InsertAfter(hs[at[j]], vs[j])
			} else {
				hs[j] = l.InsertBefore(hs[at[j]], vs[j])
			}
		}
		ns += uint64(time.Since(t0))
		acc += uint64(l.Len())
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, l))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// traverse: walk a scattered list front to back and back to front, reading
// every value.
// traverse_sequential: the same on a list built by appending, 24 times over.
func caseTraverse(name string, n uint64, scattered bool) result {
	passes := uint64(24)
	if scattered {
		passes = 1
	}
	l := dlist.New()
	hs := make([]uint64, n)
	if scattered {
		buildScattered(l, hs, n)
	} else {
		buildSequential(l, hs, n)
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for x := l.Front(); x != 0; x = l.Next(x) {
			acc += uint64(l.Get(x))
		}
		for x := l.Back(); x != 0; x = l.Prev(x) {
			acc += uint64(l.Get(x)) ^ 1
		}
	}
	ns := uint64(time.Since(t0))
	return result{passes * 2 * n, ns, acc, verifyFull(name, n, l)}
}

// remove_random: 6 rounds that each remove all n elements of a list in
// random order, leaving an empty list that must still be usable. Each round
// starts from a newly built list (untimed).
func caseRemoveRandom(name string, n uint64) result {
	const rounds uint64 = 6
	hs := make([]uint64, n)
	d := make([]uint64, n)
	order := make([]uint64, n)
	for j := uint64(0); j < n; j++ {
		order[j] = j
	}
	for j := n - 1; j > 0; j-- { // a random permutation (Fisher-Yates)
		k := rnd(2, j) % (j + 1)
		order[j], order[k] = order[k], order[j]
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		l := dlist.New()
		buildSequential(l, hs, n)
		for j := uint64(0); j < n; j++ {
			d[j] = hs[order[j]]
		}
		runtime.GC()
		t0 := time.Now()
		for j := uint64(0); j < n; j++ {
			acc += uint64(l.Remove(d[j])) ^ j
		}
		ns += uint64(time.Since(t0))
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, l))
			again := min(n, 100) // an emptied list must be usable again
			for i := uint64(0); i < again; i++ {
				if i&1 != 0 {
					l.PushFront(valAt(i))
				} else {
					l.PushBack(valAt(i))
				}
			}
			fold(&h, verifyFull(name, n, l))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// move_to_front: 6n times (6 passes over n random picks), move a random
// element to the front of a scattered list of n elements. This is what a
// least-recently-used cache does on every access.
func caseMoveToFront(name string, n uint64) result {
	const passes uint64 = 6
	l := dlist.New()
	hs := make([]uint64, n)
	q := make([]uint64, n)
	buildScattered(l, hs, n)
	for j := uint64(0); j < n; j++ {
		q[j] = hs[rnd(3, j)%n]
	}
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for j := uint64(0); j < n; j++ {
			l.MoveToFront(q[j])
		}
	}
	ns := uint64(time.Since(t0))
	var acc, i uint64 // the checksum looks at the first elements afterwards
	for x := l.Front(); x != 0 && i < 1000; x, i = l.Next(x), i+1 {
		acc += uint64(l.Get(x)) ^ i
	}
	return result{passes * n, ns, acc, verifyFull(name, n, l)}
}

// queue: a first-in, first-out queue holding n / 8 elements: 16n times,
// append one element and remove the first.
func caseQueue(name string, n uint64) result {
	const passes uint64 = 16
	held := max(1, n/8)
	vs := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		vs[i] = valAt(n + i)
	}
	l := dlist.New()
	for i := uint64(0); i < held; i++ {
		l.PushBack(valAt(i))
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for i := uint64(0); i < n; i++ {
			l.PushBack(vs[i])
			v, _ := l.PopFront()
			acc += uint64(v) ^ i
		}
	}
	ns := uint64(time.Since(t0))
	return result{passes * 2 * n, ns, acc, verifyFull(name, n, l)}
}

// josephus: 6 rounds of the Josephus problem: walk round and round a list of
// n elements, removing every third one, until none is left. Each round
// starts from a newly built list (untimed).
func caseJosephus(name string, n uint64) result {
	const rounds uint64 = 6
	hs := make([]uint64, n)
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		l := dlist.New()
		buildSequential(l, hs, n)
		runtime.GC()
		t0 := time.Now()
		x := l.Front()
		for i := uint64(0); i < n; i++ {
			for s := 0; s < 2; s++ { // skip two, wrapping around
				x = l.Next(x)
				if x == 0 {
					x = l.Front()
				}
			}
			nx := l.Next(x)
			acc += uint64(l.Remove(x)) ^ i
			if nx != 0 {
				x = nx
			} else {
				x = l.Front()
			}
		}
		ns += uint64(time.Since(t0))
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, l))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// deque: 8 rounds that each add n elements, alternately at the back and at
// the front of an empty list, then remove them all, alternately from the
// front and from the back.
func caseDeque(name string, n uint64) result {
	const rounds uint64 = 8
	vs := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		vs[i] = valAt(i)
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		l := dlist.New()
		runtime.GC()
		t0 := time.Now()
		for i := uint64(0); i < n; i++ {
			if i&1 != 0 {
				l.PushFront(vs[i])
			} else {
				l.PushBack(vs[i])
			}
		}
		for i := uint64(0); i < n; i++ {
			var v int64
			if i&1 != 0 {
				v, _ = l.PopBack()
			} else {
				v, _ = l.PopFront()
			}
			acc += uint64(v) ^ i
		}
		ns += uint64(time.Since(t0))
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, l))
		}
	}
	return result{rounds * 2 * n, ns, acc, h}
}

const (
	opAfter  uint8 = 0
	opBefore uint8 = 1
	opRemove uint8 = 2
	opGet    uint8 = 3
	opMove   uint8 = 4
)

// mixed: a stream of 3n operations on random elements of a list of n
// elements: 30% insert_after, 10% insert_before, 30% remove, 20% get, 10%
// move_to_front. The driver keeps the handles of all live elements in a
// slice; `at` says which of them an operation works on.
func caseMixed(name string, n uint64) result {
	count := 3 * n
	hs := make([]uint64, n+count)
	op := make([]uint8, count)
	at := make([]uint64, count)
	vs := make([]int64, count)
	live := n
	for j := uint64(0); j < count; j++ {
		r := rnd(9, j)
		p := r % 100
		at[j] = (r >> 8) % live
		vs[j] = int64(mix64(r))
		switch {
		case p < 30:
			op[j] = opAfter
			live++
		case p < 40:
			op[j] = opBefore
			live++
		case p < 70 && live > 1:
			op[j] = opRemove
			live--
		case p < 90:
			op[j] = opGet
		default:
			op[j] = opMove
		}
	}
	l := dlist.New()
	buildSequential(l, hs, n)
	live = n
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < count; j++ {
		x := hs[at[j]]
		switch op[j] {
		case opAfter:
			hs[live] = l.InsertAfter(x, vs[j])
			live++
		case opBefore:
			hs[live] = l.InsertBefore(x, vs[j])
			live++
		case opRemove:
			acc += uint64(l.Remove(x)) ^ j
			live--
			hs[at[j]] = hs[live]
		case opGet:
			acc += uint64(l.Get(x)) ^ j
		default:
			l.MoveToFront(x)
		}
	}
	ns := uint64(time.Since(t0))
	acc += uint64(l.Len())
	return result{count, ns, acc, verifyFull(name, n, l)}
}

// ------------------------------------------------------------------- main

var cases = []string{
	"push_back", "insert_random", "traverse", "traverse_sequential", "remove_random",
	"move_to_front", "queue", "josephus", "deque", "mixed",
}

func runCase(name string, n uint64) result {
	switch name {
	case "push_back":
		return casePushBack(name, n)
	case "insert_random":
		return caseInsertRandom(name, n)
	case "traverse":
		return caseTraverse(name, n, true)
	case "traverse_sequential":
		return caseTraverse(name, n, false)
	case "remove_random":
		return caseRemoveRandom(name, n)
	case "move_to_front":
		return caseMoveToFront(name, n)
	case "queue":
		return caseQueue(name, n)
	case "josephus":
		return caseJosephus(name, n)
	case "deque":
		return caseDeque(name, n)
	case "mixed":
		return caseMixed(name, n)
	}
	fmt.Fprintf(os.Stderr, "unknown case: %s\n", name)
	os.Exit(2)
	return result{}
}

// parseU64 mirrors strtoull for well-formed input; anything unparsable is 0.
func parseU64(s string) uint64 {
	v, err := strconv.ParseUint(s, 10, 64)
	if err != nil {
		return 0
	}
	return v
}

func main() {
	if len(os.Args) != 5 {
		fmt.Fprintf(os.Stderr, "usage: %s <case|all> <n> <reps> <warmup>\n", os.Args[0])
		os.Exit(2)
	}
	which := os.Args[1]
	n := parseU64(os.Args[2])
	reps := parseU64(os.Args[3])
	warmup := parseU64(os.Args[4])
	if n < 1 {
		fmt.Fprintf(os.Stderr, "n must be at least 1\n")
		os.Exit(2)
	}
	for _, name := range cases {
		if which != "all" && which != name {
			continue
		}
		for rep := uint64(0); rep < warmup+reps; rep++ {
			r := runCase(name, n)
			// os.Stdout is unbuffered, so each line is flushed as it is written.
			fmt.Fprintf(os.Stdout,
				"{\"case\":\"%s\",\"n\":%d,\"rep\":%d,\"warmup\":%t,\"ops\":%d,"+
					"\"ns\":%d,\"checksum\":\"%d\",\"verify\":\"%d\"}\n",
				name, n, rep, rep < warmup, r.ops, r.ns, r.checksum, r.verify)
		}
	}
}
