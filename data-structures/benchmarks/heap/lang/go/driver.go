// Binary heap benchmark driver (Go). This is a port of lang/cpp/driver.cpp,
// the canonical driver; it must produce identical "checksum" and "verify"
// values for a correct heap. Keep the two files in step, case by case.
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//
//	{"case":"pop_all","n":1000,"rep":0,"warmup":true,"ops":1000,
//	 "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//
//	setup   (untimed)  build the workload slices and, if needed, the heap
//	timed   (timed)    a tight loop of heap operations; results are combined
//	                   into "checksum" (wrapping uint64 arithmetic). A few
//	                   cases run it in several rounds and add the times up;
//	                   the work between rounds is untimed
//	verify  (untimed)  inspect the heap; results are hashed into "verify"
//
// The timed loops only read precomputed slices and combine what the heap
// returns; they never compute a workload value from a returned entry.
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

	"bench/heap"
)

// ---------------------------------------------------------------- helpers

// mix64 is the splitmix64 finalizer: a bijection on 64-bit integers.
func mix64(x uint64) uint64 {
	x += 0x9E3779B97F4A7C15
	x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9
	x = (x ^ (x >> 27)) * 0x94D049BB133111EB
	return x ^ (x >> 31)
}

// keyAt is the i-th workload key. Distinct i give distinct keys.
func keyAt(i uint64) int64 { return int64(mix64(i)) }

// valOf is the value that goes with a key.
func valOf(k int64) int64 {
	return int64(mix64(uint64(k)^0xA5A5A5A5A5A5A5A5) | 1)
}

// rnd is the j-th pseudo-random number of stream `salt`.
func rnd(salt, j uint64) uint64 { return mix64(mix64(salt) + j) }

// fold is an order-sensitive hash step (FNV-1a over 64-bit words).
const foldInit uint64 = 0xCBF29CE484222325

func fold(h *uint64, x uint64) { *h = (*h ^ x) * 0x100000001B3 }

// take combines the j-th entry a timed loop received into its checksum. The
// sum depends on which entry arrived at which step, and has no dependency
// chain.
func take(acc *uint64, j uint64, key, value int64) {
	*acc += (uint64(key) ^ j) + (uint64(value) ^ (j << 32))
}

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

func entryLess(ak, av, bk, bv int64) bool {
	return ak < bk || (ak == bk && av < bv)
}

// edge holds the entries pushed during verification: extreme keys and
// values, equal keys with different values, and one entry twice.
var edge = [8][2]int64{
	{math.MinInt64, 5}, {math.MaxInt64, 0}, {math.MinInt64, -5}, {0, 0},
	{math.MinInt64, -5}, {-1, math.MinInt64}, {math.MaxInt64, math.MaxInt64}, {math.MinInt64, math.MinInt64},
}

// verifyFull hashes the observable state of the heap. It checks the heap
// property at every position through Slot(), hashes the contents
// independently of their layout, then pushes a few special entries and pops
// the smallest entries. The heap is modified: this is the last thing a case
// does with it.
func verifyFull(caseName string, n uint64, hp *heap.Heap) uint64 {
	h := foldInit
	length := uint64(hp.Len())
	fold(&h, length)

	bk := make([]int64, length)
	bv := make([]int64, length)
	for i := uint64(0); i < length; i++ {
		bk[i], bv[i] = hp.Slot(int(i))
	}
	var sum, xr uint64
	for i := uint64(0); i < length; i++ {
		if i > 0 {
			p := (i - 1) / 2
			if entryLess(bk[i], bv[i], bk[p], bv[p]) {
				fail(caseName, n, fmt.Sprintf(
					"heap property violated: slot(%d) is smaller than its parent slot(%d)", i, p))
			}
		}
		e := mix64(uint64(bk[i]) ^ mix64(uint64(bv[i])))
		sum += e
		xr ^= e
	}
	fold(&h, sum)
	fold(&h, xr)

	k, v, ok := hp.Peek()
	fold(&h, b2u(ok))
	if ok {
		fold(&h, uint64(k))
		fold(&h, uint64(v))
	}

	for j := 0; j < 8; j++ {
		hp.Push(edge[j][0], edge[j][1])
	}
	fold(&h, uint64(hp.Len()))
	k, v, _ = hp.Peek()
	fold(&h, uint64(k))
	fold(&h, uint64(v))

	// The smallest entries, in order.
	takes := min(length+8, 72)
	for j := uint64(0); j < takes; j++ {
		k, v, ok = hp.Pop()
		fold(&h, b2u(ok))
		fold(&h, uint64(k))
		fold(&h, uint64(v))
	}
	fold(&h, uint64(hp.Len()))

	// Replace and PushPop, with a new entry that is smaller than everything
	// and one that is larger than everything.
	k, v, ok = hp.Replace(math.MinInt64, math.MinInt64)
	fold(&h, b2u(ok))
	if ok {
		fold(&h, uint64(k))
		fold(&h, uint64(v))
	}
	k, v, _ = hp.Replace(math.MaxInt64, math.MaxInt64)
	fold(&h, uint64(k))
	fold(&h, uint64(v))
	k, v = hp.PushPop(math.MinInt64, math.MinInt64)
	fold(&h, uint64(k))
	fold(&h, uint64(v))
	k, v = hp.PushPop(math.MaxInt64, math.MaxInt64)
	fold(&h, uint64(k))
	fold(&h, uint64(v))
	fold(&h, uint64(hp.Len()))

	if length+8 <= 72 { // small heap: empty it completely
		for {
			k, v, ok = hp.Pop()
			if !ok {
				break
			}
			fold(&h, uint64(k))
			fold(&h, uint64(v))
		}
		fold(&h, uint64(hp.Len()))
		_, _, ok = hp.Peek()
		fold(&h, b2u(ok))
		_, _, ok = hp.Pop()
		fold(&h, b2u(ok))
		k, v = hp.PushPop(3, 4) // on an empty heap: returns the new entry
		fold(&h, uint64(k))
		fold(&h, uint64(v))
		fold(&h, uint64(hp.Len()))
		_, _, ok = hp.Replace(1, 2) // on an empty heap: adds the entry
		fold(&h, b2u(ok))
		hp.Push(1, 1)
		k, v, _ = hp.Pop()
		fold(&h, uint64(k))
		fold(&h, uint64(v))
		fold(&h, uint64(hp.Len()))
	}
	return h
}

type result struct {
	ops, ns, checksum, verify uint64
}

// ------------------------------------------------------------------ cases

// push_random: 8 rounds of n pushes of random keys into an empty heap.
// push_descending: 6 rounds of n pushes of descending keys, so that every
// new entry travels all the way up to the root.
// Each round builds a new heap; the previous one is destroyed outside the
// timed region (collected by the runtime.GC() before the timer).
func casePush(name string, n uint64, descending bool) result {
	rounds := uint64(8)
	if descending {
		rounds = 6
	}
	ks := make([]int64, n)
	vs := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		if descending {
			ks[i] = int64(2 * (n - i))
		} else {
			ks[i] = keyAt(i)
		}
		vs[i] = valOf(ks[i])
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		hp := heap.New()
		runtime.GC()
		t0 := time.Now()
		for i := uint64(0); i < n; i++ {
			hp.Push(ks[i], vs[i])
		}
		ns += uint64(time.Since(t0))
		acc += uint64(hp.Len())
		k, v, _ := hp.Peek()
		fold(&h, uint64(k))
		fold(&h, uint64(v))
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, hp))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// build: 12 rounds that each build a heap of n entries from slices in random
// order.
func caseBuild(name string, n uint64) result {
	const rounds uint64 = 12
	ks := make([]int64, n)
	vs := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		ks[i] = keyAt(i)
		vs[i] = valOf(ks[i])
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		runtime.GC()
		t0 := time.Now()
		hp := heap.Build(ks, vs)
		ns += uint64(time.Since(t0))
		acc += uint64(hp.Len())
		k, v, _ := hp.Peek()
		fold(&h, uint64(k))
		fold(&h, uint64(v))
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, hp))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// pop_all: pop every entry of a heap of n entries (the second half of a heap
// sort), leaving an empty heap that must still be usable.
func casePopAll(name string, n uint64) result {
	ks := make([]int64, n)
	vs := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		ks[i] = keyAt(i)
		vs[i] = valOf(ks[i])
	}
	hp := heap.Build(ks, vs)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < n; j++ {
		k, v, _ := hp.Pop()
		take(&acc, j, k, v)
	}
	ns := uint64(time.Since(t0))
	return result{n, ns, acc, verifyFull(name, n, hp)}
}

// hold: n times, pop the smallest entry and push a new one (the "hold"
// model of a simulation's event queue), on a heap of n entries.
// replace: the same workload with one Replace() per step.
// Step j adds an entry whose key lies a random distance above (j + 1) * 4096,
// which is roughly where the smallest key is by then.
func caseHold(name string, n uint64, useReplace bool) result {
	const step uint64 = 4096
	span := n * step    // the initial keys are spread over [0, span)
	ahead := span/8 + 1 // new keys land in the lowest eighth of that
	ks := make([]int64, n)
	vs := make([]int64, n)
	nk := make([]int64, n)
	nv := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		r := rnd(4, i)
		ks[i] = int64(r % span)
		vs[i] = int64(mix64(r) | 1)
	}
	for j := uint64(0); j < n; j++ {
		r := rnd(5, j)
		nk[j] = int64((j+1)*step + r%ahead)
		nv[j] = int64(mix64(r) | 1)
	}
	hp := heap.Build(ks, vs)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	if useReplace {
		for j := uint64(0); j < n; j++ {
			k, v, _ := hp.Replace(nk[j], nv[j])
			take(&acc, j, k, v)
		}
	} else {
		for j := uint64(0); j < n; j++ {
			k, v, _ := hp.Pop()
			take(&acc, j, k, v)
			hp.Push(nk[j], nv[j])
		}
	}
	ns := uint64(time.Since(t0))
	return result{n, ns, acc, verifyFull(name, n, hp)}
}

// merge: a k-way merge of k = min(n, 4096) sorted runs holding 4n entries in
// total. The heap holds the next entry of every run, with the run's number
// as its value. Each step looks at the smallest entry and replaces it with
// the next entry of the same run, or pops it when that run is used up. The
// heap stays small enough for the CPU caches.
func caseMerge(name string, n uint64) result {
	k := min(n, 4096)
	per := 4 * n / k // entries per run
	// Run r is rk[r*per : (r+1)*per], ascending.
	rk := make([]int64, k*per)
	pos := make([]uint64, k)
	end := make([]uint64, k)
	hp := heap.New()
	for r := uint64(0); r < k; r++ {
		key := rnd(6, r) % 1024
		for i := uint64(0); i < per; i++ {
			rk[r*per+i] = int64(key)
			key += rnd(7, r*per+i)%1024 + 1
		}
		hp.Push(rk[r*per], int64(r)) // the run's first entry
		pos[r] = r*per + 1
		end[r] = (r + 1) * per
	}
	count := k * per
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < count; j++ {
		_, tv, _ := hp.Peek()
		r := uint64(tv)
		var ek, ev int64
		if pos[r] < end[r] {
			ek, ev, _ = hp.Replace(rk[pos[r]], int64(r))
			pos[r]++
		} else {
			ek, ev, _ = hp.Pop()
		}
		take(&acc, j, ek, ev)
	}
	ns := uint64(time.Since(t0))
	return result{count, ns, acc, verifyFull(name, n, hp)}
}

// top_k: keep the k = max(1, n / 4) largest of a stream of 4n random
// entries: push the first k, then PushPop each of the others, which drops
// the smallest of the k + 1.
func caseTopK(name string, n uint64) result {
	k := max(1, n/4)
	count := 4 * n
	ks := make([]int64, count)
	vs := make([]int64, count)
	for j := uint64(0); j < count; j++ {
		ks[j] = keyAt(j)
		vs[j] = valOf(ks[j])
	}
	hp := heap.New()
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < k; j++ {
		hp.Push(ks[j], vs[j])
	}
	for j := k; j < count; j++ {
		ek, ev := hp.PushPop(ks[j], vs[j])
		take(&acc, j, ek, ev)
	}
	ns := uint64(time.Since(t0))
	return result{count, ns, acc, verifyFull(name, n, hp)}
}

// sort_blocks: 2 passes that sort the n entries in blocks of 1024: push a
// block, pop it all, then the next block, on one heap that is emptied again
// and again and stays inside the CPU caches.
func caseSortBlocks(name string, n uint64) result {
	const passes, block uint64 = 2, 1024
	ks := make([]int64, n)
	vs := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		ks[i] = keyAt(i)
		vs[i] = valOf(ks[i])
	}
	hp := heap.New()
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for lo := uint64(0); lo < n; lo += block {
			hi := min(n, lo+block)
			for i := lo; i < hi; i++ {
				hp.Push(ks[i], vs[i])
			}
			for i := lo; i < hi; i++ {
				ek, ev, _ := hp.Pop()
				take(&acc, i, ek, ev)
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{passes * 2 * n, ns, acc, verifyFull(name, n, hp)}
}

const (
	opPush uint8 = 0
	opPop  uint8 = 1
	opPeek uint8 = 2
)

// mixed: a stream of 2n operations on a heap of n entries: 50% push, 40% pop,
// 10% peek. Keys are drawn from a domain of n / 16 values, so many entries
// share a key and are ordered by their values.
func caseMixed(name string, n uint64) result {
	domain := n/16 + 1
	count := 2 * n
	ks := make([]int64, n)
	vs := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		r := rnd(8, i)
		ks[i] = int64(r % domain)
		vs[i] = int64(mix64(r) | 1)
	}
	op := make([]uint8, count)
	a := make([]int64, count)
	b := make([]int64, count)
	for j := uint64(0); j < count; j++ {
		r := rnd(9, j)
		p := r % 100
		a[j] = int64((r >> 8) % domain)
		b[j] = int64(mix64(r) | 1)
		switch {
		case p < 50:
			op[j] = opPush
		case p < 90:
			op[j] = opPop
		default:
			op[j] = opPeek
		}
	}
	hp := heap.Build(ks, vs)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < count; j++ {
		switch op[j] {
		case opPush:
			hp.Push(a[j], b[j])
		case opPop:
			if ek, ev, ok := hp.Pop(); ok {
				take(&acc, j, ek, ev)
			}
		default:
			if ek, ev, ok := hp.Peek(); ok {
				take(&acc, j, ek, ev)
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{count, ns, acc, verifyFull(name, n, hp)}
}

// ------------------------------------------------------------------- main

var cases = []string{
	"push_random", "push_descending", "build", "pop_all", "hold",
	"replace", "merge", "top_k", "sort_blocks", "mixed",
}

func runCase(name string, n uint64) result {
	switch name {
	case "push_random":
		return casePush(name, n, false)
	case "push_descending":
		return casePush(name, n, true)
	case "build":
		return caseBuild(name, n)
	case "pop_all":
		return casePopAll(name, n)
	case "hold":
		return caseHold(name, n, false)
	case "replace":
		return caseHold(name, n, true)
	case "merge":
		return caseMerge(name, n)
	case "top_k":
		return caseTopK(name, n)
	case "sort_blocks":
		return caseSortBlocks(name, n)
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
