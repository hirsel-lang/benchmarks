// Skip list benchmark driver (Go). This is a port of lang/cpp/driver.cpp,
// the canonical driver; it must produce identical "checksum" and "verify"
// values for a correct skip list. Keep the two files in step, case by
// case.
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
//	setup   (untimed)  build the workload slices and, if needed, the list
//	timed   (timed)    a tight loop of skip list operations; results are summed
//	                   into "checksum" (wrapping uint64 arithmetic). A few
//	                   cases run it in several rounds and add the times up;
//	                   the work between rounds (refilling the list) is untimed
//	verify  (untimed)  inspect the list; results are hashed into "verify"
//
// Go-specific: every case calls runtime.GC() after setup, immediately before
// each timed region (so once per round in the cases that run in rounds), so
// that garbage left by setup, by earlier rounds and by earlier repetitions is
// not collected (and charged) inside the timed region. GC settings are
// otherwise left at their defaults.
package main

import (
	"fmt"
	"math"
	"os"
	"runtime"
	"slices"
	"strconv"
	"time"

	"bench/skiplist"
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

func satAdd(a, span int64) int64 {
	if a > math.MaxInt64-span {
		return math.MaxInt64
	}
	return a + span
}

func fail(caseName string, n uint64, msg string) {
	fmt.Fprintf(os.Stderr, "FAIL %s n=%d: %s\n", caseName, n, msg)
	os.Exit(1)
}

// checkLevels checks the tower heights of a skip list holding `length` keys
// through Height() and LevelCount(). Tower heights are random, so these
// numbers differ between correct implementations: they are checked but never
// hashed. The checks are exact where the structure dictates the answer, and
// statistical where it does not, with bounds that a correct list drawing
// heights with any p between 1/8 and 3/4 fails with probability far below
// 1e-9 per check:
//   - Height() is 0 for an empty list, and otherwise between
//     max(1, floor(log2(len)) / 4) (integer division) and 64;
//   - LevelCount(0) == len, the counts never grow with the level,
//     LevelCount(height - 1) >= 1 and LevelCount(height) == 0;
//   - with 4096 keys or more, between len/16 and 0.8 * len nodes reach
//     level 1.
func checkLevels(caseName string, n uint64, t *skiplist.SkipList, length uint64) {
	height := uint64(t.Height())
	var lo, hi uint64
	if length > 0 {
		lg := uint64(0) // floor(log2(len))
		for (length >> lg) > 1 {
			lg++
		}
		lo = max(1, lg/4)
		hi = 64
	}
	if height < lo || height > hi {
		fail(caseName, n, fmt.Sprintf(
			"height() = %d but a skip list with %d keys must have between %d and %d levels",
			height, length, lo, hi))
	}
	prev := length
	for level := uint64(0); level <= height; level++ {
		c := uint64(t.LevelCount(int(level)))
		if level == 0 && c != length {
			fail(caseName, n, fmt.Sprintf("level_count(0) = %d but len() = %d", c, length))
		}
		if level > 0 && c > prev {
			fail(caseName, n, fmt.Sprintf(
				"level_count(%d) = %d is larger than level_count(%d) = %d", level, c, level-1, prev))
		}
		if level+1 == height && c == 0 {
			fail(caseName, n, fmt.Sprintf("height() = %d but level_count(%d) = 0", height, level))
		}
		if level == height && c != 0 {
			fail(caseName, n, fmt.Sprintf("height() = %d but level_count(%d) = %d", height, level, c))
		}
		if level == 1 && length >= 4096 && (c*16 < length || c*10 > length*8) {
			fail(caseName, n, fmt.Sprintf(
				"level_count(1) = %d for %d keys, but between len/16 and 0.8 * len nodes must reach level 1",
				c, length))
		}
		prev = c
	}
}

// verifyFull hashes the observable state of the list: its length, a full
// in-order scan, some point lookups, and some range queries with arbitrary
// bounds.
func verifyFull(caseName string, n uint64, t *skiplist.SkipList) uint64 {
	h := foldInit
	length := uint64(t.Len())
	fold(&h, length)
	checkLevels(caseName, n, t, length)

	bk := make([]int64, length+1)
	bv := make([]int64, length+1)
	c := uint64(t.Range(math.MinInt64, math.MaxInt64, bk, bv))
	fold(&h, c)
	for i := uint64(0); i < c; i++ {
		fold(&h, uint64(bk[i]))
		fold(&h, uint64(bv[i]))
	}

	for j := uint64(0); j < 64; j++ {
		k := keyAt(rnd(101, j) % (2 * n))
		v, ok := t.Get(k)
		fold(&h, b2u(ok))
		if ok {
			fold(&h, uint64(v))
		} else {
			fold(&h, 0)
		}
	}

	pk := make([]int64, 8)
	pv := make([]int64, 8)
	span := (math.MaxInt64 / int64(length+64)) * 16
	for j := uint64(0); j < 32; j++ {
		lo := int64(rnd(102, j))
		hi := satAdd(lo, span)
		c = uint64(t.Range(lo, hi, pk, pv))
		fold(&h, c)
		for i := uint64(0); i < c; i++ {
			fold(&h, uint64(pk[i]))
			fold(&h, uint64(pv[i]))
		}
	}

	c = uint64(t.Range(-5, 5, pk, pv))
	fold(&h, c)
	for i := uint64(0); i < c; i++ {
		fold(&h, uint64(pk[i]))
		fold(&h, uint64(pv[i]))
	}
	fold(&h, uint64(t.Range(5, 4, pk, pv)))                                 // lo > hi
	fold(&h, uint64(t.Range(math.MinInt64, math.MaxInt64, pk[:0], pv[:0]))) // limit 0
	return h
}

// fill inserts keyAt(0..n) with their initial values (untimed setup).
func fill(t *skiplist.SkipList, n uint64) {
	for i := uint64(0); i < n; i++ {
		k := keyAt(i)
		t.Insert(k, valOf(k))
	}
}

func sortedKeys(n uint64) []int64 {
	sorted := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		sorted[i] = keyAt(i)
	}
	slices.Sort(sorted)
	return sorted
}

type result struct {
	ops, ns, checksum, verify uint64
}

// ------------------------------------------------------------------ cases

// insert_sequential: 6 rounds of n inserts of ascending keys into an empty list.
// insert_random:     n inserts of random keys into an empty list.
// Each round builds a new list; the previous one is destroyed outside the
// timed region.
func caseInsert(name string, n uint64, sequential bool) result {
	rounds := uint64(1)
	if sequential {
		rounds = 6
	}
	ks := make([]int64, n)
	vs := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		if sequential {
			ks[i] = int64(i) - int64(n/2)
		} else {
			ks[i] = keyAt(i)
		}
		vs[i] = valOf(ks[i])
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		t := skiplist.New()
		runtime.GC()
		t0 := time.Now()
		for i := uint64(0); i < n; i++ {
			if t.Insert(ks[i], vs[i]) {
				acc++
			}
		}
		ns += uint64(time.Since(t0))
		fold(&h, uint64(t.Len()))
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, t))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// get_hit:  2 passes of n lookups of keys that are present, in random order.
// get_miss: 2 passes of n lookups of keys that are absent.
func caseGet(name string, n uint64, hit bool) result {
	const passes uint64 = 2
	t := skiplist.New()
	fill(t, n)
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
			if v, ok := t.Get(q[j]); ok {
				acc += uint64(v) + 1
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{passes * n, ns, acc, verifyFull(name, n, t)}
}

// range_short: n/8 range queries that each return 100 entries.
// range_long:  200 range queries that each return n/10 entries.
func caseRange(name string, n uint64, isShort bool) result {
	t := skiplist.New()
	fill(t, n)
	sorted := sortedKeys(n)

	var span, q, limit, salt uint64
	if isShort {
		span, q, limit, salt = min(100, n), max(1, n/8), 128, 5
	} else {
		span, q, salt = max(1, n/10), 200, 6
		limit = span
	}
	lo := make([]int64, q)
	hi := make([]int64, q)
	for j := uint64(0); j < q; j++ {
		start := rnd(salt, j) % (n - span + 1)
		lo[j] = sorted[start]
		hi[j] = sorted[start+span-1]
	}
	bk := make([]int64, limit)
	bv := make([]int64, limit)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < q; j++ {
		c := uint64(t.Range(lo[j], hi[j], bk, bv))
		acc += c
		for x := uint64(0); x < c; x++ {
			acc += uint64(bk[x]) + uint64(bv[x])
		}
	}
	ns := uint64(time.Since(t0))
	return result{q, ns, acc, verifyFull(name, n, t)}
}

// delete_random: 2 rounds that each remove half of the keys of a list of n
// keys, in random order. Between rounds the removed keys are inserted again
// (untimed).
func caseDeleteRandom(name string, n uint64) result {
	const rounds uint64 = 2
	t := skiplist.New()
	fill(t, n)
	m := n / 2
	d := make([]int64, m)
	dv := make([]int64, m)
	for j := uint64(0); j < m; j++ {
		d[j] = keyAt(2*j + 1)
		dv[j] = valOf(d[j])
	}
	var acc, ns uint64
	for round := uint64(0); round < rounds; round++ {
		if round > 0 { // put the removed keys back (untimed)
			for j := uint64(0); j < m; j++ {
				t.Insert(d[j], dv[j])
			}
		}
		runtime.GC()
		t0 := time.Now()
		for j := uint64(0); j < m; j++ {
			if t.Remove(d[j]) {
				acc++
			}
		}
		ns += uint64(time.Since(t0))
	}

	h := verifyFull(name, n, t)
	for i := uint64(0); i < n; i++ { // removed keys are gone, the rest remain
		v, ok := t.Get(keyAt(i))
		fold(&h, b2u(ok))
		if ok {
			fold(&h, uint64(v))
		} else {
			fold(&h, 0)
		}
	}
	for j := uint64(0); j < 16; j++ { // removing keys that were never present
		fold(&h, b2u(t.Remove(keyAt(n+j))))
	}
	if n >= 2 {
		fold(&h, b2u(t.Remove(keyAt(1)))) // already removed
	}
	fold(&h, uint64(t.Len()))
	return result{rounds * m, ns, acc, h}
}

// delete_sequential: 5 rounds that each remove every key of a list of n keys
// in ascending order, leaving an empty list. The list is filled before each
// round (untimed): the first time from new, after that by refilling the
// emptied list, always in the same random order.
func caseDeleteSequential(name string, n uint64) result {
	const rounds uint64 = 5
	t := skiplist.New()
	ks := make([]int64, n)
	vs := make([]int64, n)
	sorted := make([]int64, n)
	for i := uint64(0); i < n; i++ {
		ks[i] = keyAt(i)
		vs[i] = valOf(ks[i])
		sorted[i] = ks[i]
	}
	slices.Sort(sorted)
	var acc, ns uint64
	for round := uint64(0); round < rounds; round++ {
		for i := uint64(0); i < n; i++ { // (re)fill, untimed
			t.Insert(ks[i], vs[i])
		}
		runtime.GC()
		t0 := time.Now()
		for i := uint64(0); i < n; i++ {
			if t.Remove(sorted[i]) {
				acc++
			}
		}
		ns += uint64(time.Since(t0))
	}

	h := verifyFull(name, n, t)
	m := min(n, 100) // an emptied list must be usable again
	for i := uint64(0); i < m; i++ {
		k := keyAt(i)
		fold(&h, b2u(t.Insert(k, valOf(k))))
	}
	fold(&h, verifyFull(name, n, t))
	return result{rounds * n, ns, acc, h}
}

const (
	opGet    uint8 = 0
	opInsert uint8 = 1
	opRemove uint8 = 2
	opRange  uint8 = 3
)

// runOps runs a precomputed operation stream; shared by `mixed` and `churn`.
// len(bk) == len(bv) is the range limit.
func runOps(t *skiplist.SkipList, op []uint8, a, b, bk, bv []int64) uint64 {
	var acc uint64
	for j := range op {
		switch op[j] {
		case opGet:
			if v, ok := t.Get(a[j]); ok {
				acc += uint64(v) + 1
			}
		case opInsert:
			if t.Insert(a[j], b[j]) {
				acc++
			}
		case opRemove:
			if t.Remove(a[j]) {
				acc++
			}
		default:
			c := t.Range(a[j], b[j], bk, bv)
			acc += uint64(c)
			for x := 0; x < c; x++ {
				acc += uint64(bk[x]) + uint64(bv[x])
			}
		}
	}
	return acc
}

// mixed: n operations on a list of n keys: 70% get, 12% insert, 12% remove,
// 6% range (about 32 entries each). Keys are drawn from a domain of 2n keys,
// half of which start out present.
func caseMixed(name string, n uint64) result {
	t := skiplist.New()
	fill(t, n)
	op := make([]uint8, n)
	a := make([]int64, n)
	b := make([]int64, n)
	span := (math.MaxInt64 / int64(n+64)) * 64
	for j := uint64(0); j < n; j++ {
		r := rnd(9, j)
		p := r % 100
		k := keyAt((r >> 8) % (2 * n))
		a[j] = k
		switch {
		case p < 70:
			op[j] = opGet
			b[j] = 0
		case p < 82:
			op[j] = opInsert
			b[j] = int64(mix64(r) | 1)
		case p < 94:
			op[j] = opRemove
			b[j] = 0
		default:
			op[j] = opRange
			b[j] = satAdd(k, span)
		}
	}
	bk := make([]int64, 64)
	bv := make([]int64, 64)
	runtime.GC()
	t0 := time.Now()
	acc := runOps(t, op, a, b, bk, bv)
	ns := uint64(time.Since(t0))
	return result{n, ns, acc, verifyFull(name, n, t)}
}

// churn: 3 passes over a stream of n write-heavy operations on an initially
// empty list, over a domain of n/16 keys. The stream alternates between
// growing phases (75% insert, 5% remove) and shrinking phases (5% insert,
// 75% remove); the rest is 15% get and 5% range. Each pass starts from the
// list the previous one left behind.
func caseChurn(name string, n uint64) result {
	const passes uint64 = 3
	t := skiplist.New()
	domain := max(1, n/16)
	op := make([]uint8, n)
	a := make([]int64, n)
	b := make([]int64, n)
	span := (math.MaxInt64 / int64(domain+64)) * 16
	for j := uint64(0); j < n; j++ {
		r := rnd(10, j)
		p := r % 100
		k := keyAt((r >> 8) % domain)
		grow := ((j*8/n)%2 == 0)
		insertBelow := uint64(5)
		if grow {
			insertBelow = 75
		}
		a[j] = k
		switch {
		case p < insertBelow:
			op[j] = opInsert
			b[j] = int64(mix64(r) | 1)
		case p < 80:
			op[j] = opRemove
			b[j] = 0
		case p < 95:
			op[j] = opGet
			b[j] = 0
		default:
			op[j] = opRange
			b[j] = satAdd(k, span)
		}
	}
	bk := make([]int64, 64)
	bv := make([]int64, 64)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		acc += runOps(t, op, a, b, bk, bv)
	}
	ns := uint64(time.Since(t0))
	return result{passes * n, ns, acc, verifyFull(name, n, t)}
}

// ------------------------------------------------------------------- main

var cases = []string{
	"insert_sequential", "insert_random", "get_hit", "get_miss", "range_short",
	"range_long", "delete_random", "delete_sequential", "mixed", "churn",
}

func runCase(name string, n uint64) result {
	switch name {
	case "insert_sequential":
		return caseInsert(name, n, true)
	case "insert_random":
		return caseInsert(name, n, false)
	case "get_hit":
		return caseGet(name, n, true)
	case "get_miss":
		return caseGet(name, n, false)
	case "range_short":
		return caseRange(name, n, true)
	case "range_long":
		return caseRange(name, n, false)
	case "delete_random":
		return caseDeleteRandom(name, n)
	case "delete_sequential":
		return caseDeleteSequential(name, n)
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
