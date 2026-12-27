// Hash map benchmark driver (Go). This is a port of lang/cpp/driver.cpp, the
// canonical driver; it must produce identical "checksum" and "verify" values
// for a correct hash map. Keep the two files in step, case by case.
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//
//	{"case":"get_hit","n":1000,"rep":0,"warmup":true,"ops":1000,
//	 "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//
//	setup   (untimed)  build the workload slices and, if needed, the map
//	timed   (timed)    a tight loop of map operations; results are summed
//	                   into "checksum" (wrapping uint64 arithmetic). A few
//	                   cases run it in several rounds and add the times up;
//	                   the work between rounds (refilling the map) is untimed
//	verify  (untimed)  inspect the map; results are hashed into "verify"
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

	"bench/hashmap"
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

// valOf is the value first stored for a key. Always odd, so never MinInt64.
func valOf(k int64) int64 {
	return int64(mix64(uint64(k)^0xA5A5A5A5A5A5A5A5) | 1)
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

// minCapacity is the smallest capacity (a power of two, at least 16) whose
// load factor stays at or below 7/8 with `entries` entries.
func minCapacity(entries uint64) uint64 {
	c := uint64(16)
	for entries*8 > c*7 {
		c *= 2
	}
	return c
}

// checkCapacity: Capacity() must be a power of two of at least 16, must
// respect the maximum load factor of 7/8, and must not exceed twice the
// smallest capacity that fits `maxKeys` entries, where `maxKeys` is an upper
// bound on the number of entries the map can ever have held in this case.
func checkCapacity(caseName string, n, length, capacity, maxKeys uint64) {
	if capacity < 16 || (capacity&(capacity-1)) != 0 {
		fail(caseName, n, fmt.Sprintf(
			"capacity() = %d is not a power of two of at least 16", capacity))
	}
	if length*8 > capacity*7 {
		fail(caseName, n, fmt.Sprintf(
			"load factor above 7/8: len() = %d with capacity() = %d", length, capacity))
	}
	limit := 2 * minCapacity(maxKeys)
	if capacity > limit {
		fail(caseName, n, fmt.Sprintf(
			"capacity() = %d but a map that has held at most %d entries may have a capacity of at most %d",
			capacity, maxKeys, limit))
	}
}

var edgeKeys = [5]int64{0, -1, 1, math.MinInt64, math.MaxInt64}

// foldGet folds the result of a Get the way the C++ driver folds an
// optional: presence, then the value (or 0).
func foldGet(h *uint64, v int64, ok bool) {
	fold(h, b2u(ok))
	if ok {
		fold(h, uint64(v))
	} else {
		fold(h, 0)
	}
}

// foldVal folds only the value of a Get (or 0 if absent).
func foldVal(h *uint64, v int64, ok bool) {
	if ok {
		fold(h, uint64(v))
	} else {
		fold(h, 0)
	}
}

// verifyFull hashes the observable state of the map: its length, a full scan
// (hashed independently of the order the entries come in), some point
// lookups, and the behaviour of a few special keys. The map is left as it
// was found.
func verifyFull(caseName string, n uint64, m *hashmap.HashMap, maxKeys uint64) uint64 {
	h := foldInit
	length := uint64(m.Len())
	fold(&h, length)
	checkCapacity(caseName, n, length, uint64(m.Capacity()), maxKeys)

	bk := make([]int64, length+1)
	bv := make([]int64, length+1)
	c := uint64(m.Scan(bk, bv))
	fold(&h, c)
	var sum, xr uint64
	for i := uint64(0); i < c; i++ {
		e := mix64(uint64(bk[i]) ^ mix64(uint64(bv[i])))
		sum += e
		xr ^= e
	}
	fold(&h, sum)
	fold(&h, xr)

	for j := uint64(0); j < 64; j++ {
		k := keyAt(rnd(101, j) % (2 * n))
		v, ok := m.Get(k)
		foldGet(&h, v, ok)
	}

	for j := 0; j < 5; j++ {
		k := edgeKeys[j]
		v, ok := m.Get(k)
		foldGet(&h, v, ok)
		if ok {
			continue // already an entry: leave it alone
		}
		fold(&h, b2u(m.Insert(k, 7))) // new key
		v, ok = m.Get(k)
		foldVal(&h, v, ok)
		fold(&h, b2u(m.Insert(k, 9))) // replaces the value
		v, ok = m.Get(k)
		foldVal(&h, v, ok)
		fold(&h, uint64(m.Len()))
		fold(&h, b2u(m.Remove(k)))
		fold(&h, b2u(m.Remove(k))) // already removed
		_, ok = m.Get(k)
		fold(&h, b2u(ok))
	}
	fold(&h, uint64(m.Len()))
	return h
}

// fill inserts keyAt(0..count) with their initial values (untimed setup).
func fill(m *hashmap.HashMap, count uint64) {
	for i := uint64(0); i < count; i++ {
		k := keyAt(i)
		m.Insert(k, valOf(k))
	}
}

type result struct {
	ops, ns, checksum, verify uint64
}

// ------------------------------------------------------------------ cases

// insert: 2 rounds of n inserts of new keys into an empty map, growing it
// from 16 slots. Each round builds a new map; the previous one is destroyed
// outside the timed region (collected by the runtime.GC() before the timer).
func caseInsert(name string, n uint64) result {
	const rounds uint64 = 2
	ks := make([]int64, n)
	vs := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		ks[i] = keyAt(i)
		vs[i] = valOf(ks[i])
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		m := hashmap.New()
		runtime.GC()
		t0 := time.Now()
		for i := uint64(0); i < n; i++ {
			if m.Insert(ks[i], vs[i]) {
				acc++
			}
		}
		ns += uint64(time.Since(t0))
		fold(&h, uint64(m.Len()))
		fold(&h, uint64(m.Capacity()))
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, m, n))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// update: 6 passes of n inserts that each replace the value of a key that is
// already present.
func caseUpdate(name string, n uint64) result {
	const passes uint64 = 6
	m := hashmap.New()
	fill(m, n)
	ks := make([]int64, n)
	vs := make([]int64, n)
	for j := uint64(0); j < n; j++ {
		r := rnd(2, j)
		ks[j] = keyAt(r % n)
		vs[j] = int64(mix64(r) | 1)
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for j := uint64(0); j < n; j++ {
			if m.Insert(ks[j], vs[j]) {
				acc++
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{passes * n, ns, acc, verifyFull(name, n, m, n)}
}

// get_hit:  8 passes of n lookups of keys that are present, in random order.
// get_miss: 4 passes of n lookups of keys that are absent.
func caseGet(name string, n uint64, hit bool) result {
	passes := uint64(4)
	if hit {
		passes = 8
	}
	m := hashmap.New()
	fill(m, n)
	q := make([]int64, n)
	for j := uint64(0); j < n; j++ {
		if hit {
			q[j] = keyAt(rnd(3, j) % n)
		} else {
			q[j] = keyAt(n + j)
		}
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for j := uint64(0); j < n; j++ {
			if v, ok := m.Get(q[j]); ok {
				acc += uint64(v) + 1
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{passes * n, ns, acc, verifyFull(name, n, m, n)}
}

// get_dense: n lookups, half of present and half of absent keys, on a map
// filled to just under the maximum load factor for its capacity.
func caseGetDense(name string, n uint64) result {
	count := minCapacity(n)*7/8 - 2
	m := hashmap.New()
	fill(m, count)
	q := make([]int64, n)
	for j := uint64(0); j < n; j++ {
		r := rnd(7, j)
		if r&1 != 0 {
			q[j] = keyAt((r >> 8) % count)
		} else {
			q[j] = keyAt(count + j)
		}
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < n; j++ {
		if v, ok := m.Get(q[j]); ok {
			acc += uint64(v) + 1
		}
	}
	ns := uint64(time.Since(t0))
	return result{n, ns, acc, verifyFull(name, n, m, count)}
}

// scan: 80 full scans of a map of n entries.
func caseScan(name string, n uint64) result {
	m := hashmap.New()
	fill(m, n)
	const scans uint64 = 80
	bk := make([]int64, n)
	bv := make([]int64, n)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for s := uint64(0); s < scans; s++ {
		c := uint64(m.Scan(bk, bv))
		acc += c
		for x := uint64(0); x < c; x++ {
			acc += uint64(bk[x]) + uint64(bv[x])
		}
	}
	ns := uint64(time.Since(t0))
	return result{scans, ns, acc, verifyFull(name, n, m, n)}
}

// delete_half: 4 rounds that each remove half of the keys of a map of n keys.
// Between rounds the removed keys are inserted again (untimed).
func caseDeleteHalf(name string, n uint64) result {
	const rounds uint64 = 4
	m := hashmap.New()
	fill(m, n)
	count := n / 2
	d := make([]int64, count)
	dv := make([]int64, count)
	for j := uint64(0); j < count; j++ {
		d[j] = keyAt(2*j + 1)
		dv[j] = valOf(d[j])
	}
	var acc, ns uint64
	for round := uint64(0); round < rounds; round++ {
		if round > 0 { // put the removed keys back (untimed)
			for j := uint64(0); j < count; j++ {
				m.Insert(d[j], dv[j])
			}
		}
		runtime.GC()
		t0 := time.Now()
		for j := uint64(0); j < count; j++ {
			if m.Remove(d[j]) {
				acc++
			}
		}
		ns += uint64(time.Since(t0))
	}

	h := verifyFull(name, n, m, n)
	for i := uint64(0); i < n; i++ { // removed keys are gone, the rest remain
		v, ok := m.Get(keyAt(i))
		foldGet(&h, v, ok)
	}
	for j := uint64(0); j < 16; j++ { // removing keys that were never present
		fold(&h, b2u(m.Remove(keyAt(n+j))))
	}
	if n >= 2 {
		fold(&h, b2u(m.Remove(keyAt(1)))) // already removed
	}
	fold(&h, uint64(m.Len()))
	return result{rounds * count, ns, acc, h}
}

// delete_all: 3 rounds that each remove every key of a map of n keys, in an
// order unrelated to the order of insertion, leaving an empty map that must
// still be usable. The map is filled before each round (untimed): the first
// time from new, after that by refilling the emptied map.
func caseDeleteAll(name string, n uint64) result {
	const rounds uint64 = 3
	m := hashmap.New()
	ks := make([]int64, n)
	vs := make([]int64, n)
	d := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		ks[i] = keyAt(i)
		vs[i] = valOf(ks[i])
	}
	for j := uint64(0); j < n; j++ {
		d[j] = ks[(j*1000000007)%n]
	}
	var acc, ns uint64
	for round := uint64(0); round < rounds; round++ {
		for i := uint64(0); i < n; i++ { // (re)fill, untimed
			m.Insert(ks[i], vs[i])
		}
		runtime.GC()
		t0 := time.Now()
		for j := uint64(0); j < n; j++ {
			if m.Remove(d[j]) {
				acc++
			}
		}
		ns += uint64(time.Since(t0))
	}

	h := verifyFull(name, n, m, n)
	again := min(n, 100) // an emptied map must be usable again
	for i := uint64(0); i < again; i++ {
		k := keyAt(i)
		fold(&h, b2u(m.Insert(k, valOf(k))))
	}
	fold(&h, verifyFull(name, n, m, n))
	return result{rounds * n, ns, acc, h}
}

const (
	opGet    uint8 = 0
	opInsert uint8 = 1
	opRemove uint8 = 2
)

// runOps runs a precomputed operation stream; shared by `mixed` and `churn`.
func runOps(m *hashmap.HashMap, op []uint8, a, b []int64) uint64 {
	var acc uint64
	for j := range op {
		switch op[j] {
		case opGet:
			if v, ok := m.Get(a[j]); ok {
				acc += uint64(v) + 1
			}
		case opInsert:
			if m.Insert(a[j], b[j]) {
				acc++
			}
		default:
			if m.Remove(a[j]) {
				acc++
			}
		}
	}
	return acc
}

// mixed: 4 passes over a stream of n operations on a map of n keys: 70% get,
// 15% insert, 15% remove. Keys are drawn from a domain of 2n keys, half of
// which start out present. Each pass starts from the map the previous one
// left behind.
func caseMixed(name string, n uint64) result {
	const passes uint64 = 4
	m := hashmap.New()
	fill(m, n)
	op := make([]uint8, n)
	a := make([]int64, n)
	b := make([]int64, n)
	for j := uint64(0); j < n; j++ {
		r := rnd(9, j)
		p := r % 100
		a[j] = keyAt((r >> 8) % (2 * n))
		switch {
		case p < 70:
			op[j] = opGet
			b[j] = 0
		case p < 85:
			op[j] = opInsert
			b[j] = int64(mix64(r) | 1)
		default:
			op[j] = opRemove
			b[j] = 0
		}
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		acc += runOps(m, op, a, b)
	}
	ns := uint64(time.Since(t0))
	return result{passes * n, ns, acc, verifyFull(name, n, m, 2*n)}
}

// churn: 2 passes over a stream of 2n write-heavy operations on an initially
// empty map, over a domain of n/4 keys. The stream alternates between growing
// phases (75% insert, 5% remove) and shrinking phases (5% insert, 75% remove);
// the rest is get. The second pass starts from the map the first left behind.
func caseChurn(name string, n uint64) result {
	const passes uint64 = 2
	m := hashmap.New()
	domain := max(1, n/4)
	count := 2 * n
	op := make([]uint8, count)
	a := make([]int64, count)
	b := make([]int64, count)
	for j := uint64(0); j < count; j++ {
		r := rnd(10, j)
		p := r % 100
		grow := ((j*8/count)%2 == 0)
		insertBelow := uint64(5)
		if grow {
			insertBelow = 75
		}
		a[j] = keyAt((r >> 8) % domain)
		switch {
		case p < insertBelow:
			op[j] = opInsert
			b[j] = int64(mix64(r) | 1)
		case p < 80:
			op[j] = opRemove
			b[j] = 0
		default:
			op[j] = opGet
			b[j] = 0
		}
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		acc += runOps(m, op, a, b)
	}
	ns := uint64(time.Since(t0))
	return result{passes * count, ns, acc, verifyFull(name, n, m, domain)}
}

// ------------------------------------------------------------------- main

var cases = []string{
	"insert", "update", "get_hit", "get_miss", "get_dense",
	"scan", "delete_half", "delete_all", "mixed", "churn",
}

func runCase(name string, n uint64) result {
	switch name {
	case "insert":
		return caseInsert(name, n)
	case "update":
		return caseUpdate(name, n)
	case "get_hit":
		return caseGet(name, n, true)
	case "get_miss":
		return caseGet(name, n, false)
	case "get_dense":
		return caseGetDense(name, n)
	case "scan":
		return caseScan(name, n)
	case "delete_half":
		return caseDeleteHalf(name, n)
	case "delete_all":
		return caseDeleteAll(name, n)
	case "mixed":
		return caseMixed(name, n)
	case "churn":
		return caseChurn(name, n)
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
