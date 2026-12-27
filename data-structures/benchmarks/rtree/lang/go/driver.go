// R-tree benchmark driver (Go). This is a port of lang/cpp/driver.cpp, the
// canonical driver; it must produce identical "checksum" and "verify" values
// for a correct R-tree. Keep the two files in step, case by case.
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//
//	{"case":"search_small","n":1000,"rep":0,"warmup":true,"ops":1000,
//	 "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//
//	setup   (untimed)  build the workload slices and, if needed, the tree
//	timed   (timed)    a tight loop of tree operations; results are combined
//	                   into "checksum" (wrapping arithmetic). The insert
//	                   cases run it in several rounds and add the times up;
//	                   the work between rounds is untimed
//	verify  (untimed)  query the tree; results are hashed into "verify"
//
// Two correct R-trees may have different shapes (tie-breaking is left to the
// implementation), so nothing that is hashed depends on the shape: search
// results are sets and are hashed independently of their order, Nearest()
// results are fully determined, and Height() and NodeCount() are only
// checked against bounds that every legal tree meets.
//
// The timed loops only read precomputed slices and combine what the tree
// returns; they never compute a workload value from a returned id. Their
// accumulators are 32-bit (lo and hi halves of the checksum).
//
// Go-specific: every case calls runtime.GC() after setup, immediately before
// each timed region (so once per round in the insert cases), so that garbage
// left by setup, by earlier rounds and by earlier repetitions is not
// collected (and charged) inside the timed region. GC settings are otherwise
// left at their defaults.
package main

import (
	"fmt"
	"os"
	"runtime"
	"slices"
	"strconv"
	"time"

	"bench/rtree"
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

// Coordinates are integers in [0, W).
const W int64 = 1 << 20
const maxID int32 = 2147483647

// idOf is the id of the i-th workload entry: a bijection from i < 2^30 onto
// the even numbers in [0, 2^31). Odd ids are left for the edge cases of
// verifyFull.
func idOf(i uint64) int32 { return int32(((i * 0x9E3779B1) & 0x3FFFFFFF) << 1) }

// idmix is a 32-bit mix of an id, for the checksums of the timed loops
// (wrapping uint32 multiplication).
func idmix(a uint32) uint32 { return a * 0x9E3779B1 }

// takeSet folds the ids a search returned (the j-th search of a timed loop)
// into the two halves of a checksum, independently of their order.
func takeSet(lo, hi *uint32, j uint64, ids []int32, t uint64) {
	var s, x uint32
	for i := uint64(0); i < t; i++ {
		s += idmix(uint32(ids[i]))
		x ^= uint32(ids[i])
	}
	*lo += s ^ uint32(j)
	*hi += x + uint32(t)
}

// takeList folds the ids Nearest() returned (in order) into the two halves of
// a checksum.
func takeList(lo, hi *uint32, j uint64, ids []int32, c uint64) {
	for i := uint64(0); i < c; i++ {
		*lo += idmix(uint32(ids[i]) ^ uint32(i))
		*hi += uint32(ids[i]) ^ uint32(j)
	}
	*hi += uint32(c)
}

func halves(lo, hi uint32) uint64 { return uint64(hi)<<32 | uint64(lo) }

func clamp(v, lo, hi int64) int64 {
	if v < lo {
		return lo
	}
	if v > hi {
		return hi
	}
	return v
}

// isqrt is floor(sqrt(v)) for v < 2^62, by bisection (exact in every
// language).
func isqrt(v uint64) uint64 {
	lo, hi := uint64(0), uint64(1)<<31
	for lo < hi {
		mid := (lo + hi + 1) / 2
		if mid*mid <= v {
			lo = mid
		} else {
			hi = mid - 1
		}
	}
	return lo
}

// sideFor is the side of a square window that holds about `per` entries'
// worth of area when n entries are spread over the whole domain (clamped to
// [1, W]).
func sideFor(per, n uint64) int64 {
	return clamp(int64(isqrt(per*(uint64(1)<<40)/n)), 1, W)
}

// --------------------------------------------------------- workload data
//
// Data: rectangles of mixed sizes (20% points, 70% small with sides below
// 128, 9.8% medium with sides below 1024, 0.2% large with sides below 2^14),
// 70% of them around 4096 cluster centres (each with a spread between 2^11
// and 2^15) and 30% spread uniformly, and 1% exact copies of an earlier
// rectangle (under a different id). 64 square holes of side 2^14, on a
// grid of pitch 2^17, are kept empty: a rectangle that would overlap a hole
// is moved to the right of it. The search_miss queries lie inside the holes.

const clusters uint64 = 4096
const holePitch int64 = 1 << 17
const holeSide int64 = 1 << 14
const holeOff = (holePitch - holeSide) / 2 // start of a hole in its cell

type rects struct {
	x0, y0, x1, y1, id []int32
}

func newRects(count uint64) *rects {
	return &rects{
		x0: make([]int32, count), y0: make([]int32, count),
		x1: make([]int32, count), y1: make([]int32, count),
		id: make([]int32, count),
	}
}

func (d *rects) clone() *rects {
	return &rects{
		x0: slices.Clone(d.x0), y0: slices.Clone(d.y0),
		x1: slices.Clone(d.x1), y1: slices.Clone(d.y1),
		id: slices.Clone(d.id),
	}
}

// holeAxis: does [lo, hi] (at most 2^15 long) overlap a hole on one axis?
// Only the last hole starting at or before hi can overlap it.
func holeAxis(lo, hi int64) bool {
	if hi < holeOff {
		return false
	}
	start := (hi-holeOff)/holePitch*holePitch + holeOff
	return lo <= start+holeSide-1
}

// makeRect is the rectangle of width w and height h (both below 2^15)
// centred on (cx, cy), clipped to the domain and moved out of the holes.
func makeRect(cx, cy, w, h int64, out []int32) {
	x0 := clamp(cx-w/2, 0, W-1)
	x1 := min(x0+w, W-1)
	y0 := clamp(cy-h/2, 0, W-1)
	y1 := min(y0+h, W-1)
	if holeAxis(x0, x1) && holeAxis(y0, y1) {
		x0 += holeSide + w // just right of the hole, before the next one
		x1 = min(x0+w, W-1)
	}
	out[0] = int32(x0)
	out[1] = int32(y0)
	out[2] = int32(x1)
	out[3] = int32(y1)
}

// samplePoint is a point from the data's spatial distribution: 70% near a
// cluster centre, 30% uniform. r is a random number.
func samplePoint(r uint64) (px, py int64) {
	b := mix64(r)
	if r%10 < 7 {
		c := rnd(1, (r>>8)%clusters) // the cluster's centre and spread
		spread := int64(2048) << ((c >> 40) % 5)
		d := mix64(b)
		px = clamp(int64(c%uint64(W))+int64(b%uint64(spread))-int64((b>>32)%uint64(spread)), 0, W-1)
		py = clamp(int64((c>>20)%uint64(W))+int64(d%uint64(spread))-int64((d>>32)%uint64(spread)), 0, W-1)
	} else {
		px = int64(b % uint64(W))
		py = int64((b >> 32) % uint64(W))
	}
	return
}

// genEntries generates entries first .. first + count - 1 of the workload
// (entry i gets idOf(i)). Copies refer to earlier entries of the same call.
func genEntries(d *rects, first, count uint64) {
	var out [4]int32
	for k := uint64(0); k < count; k++ {
		i := first + k
		r := rnd(2, i)
		a := mix64(r)
		d.id[k] = idOf(i)
		if k > 0 && (r>>40)%100 == 0 { // an exact copy of an earlier rectangle
			src := (r >> 48) % k
			d.x0[k] = d.x0[src]
			d.y0[k] = d.y0[src]
			d.x1[k] = d.x1[src]
			d.y1[k] = d.y1[src]
			continue
		}
		kind := r % 1000
		var w, h int64
		if kind < 200 { // a point
		} else if kind < 900 {
			w = int64(a % 128)
			h = int64((a >> 16) % 128)
		} else if kind < 998 {
			w = int64(a % 1024)
			h = int64((a >> 16) % 1024)
		} else {
			w = int64(a % 16384)
			h = int64((a >> 16) % 16384)
		}
		cx, cy := samplePoint(mix64(a))
		makeRect(cx, cy, w, h, out[:])
		d.x0[k] = out[0]
		d.y0[k] = out[1]
		d.x1[k] = out[2]
		d.y1[k] = out[3]
	}
}

func insertAll(t *rtree.RTree, d *rects, count uint64) {
	for i := uint64(0); i < count; i++ {
		t.Insert(d.x0[i], d.y0[i], d.x1[i], d.y1[i], d.id[i])
	}
}

// makeWindow is a query window of about side s (each side between s/2 and
// 3s/2) around a point of the data distribution.
func makeWindow(r uint64, s int64, out []int32) {
	px, py := samplePoint(r)
	a := mix64(r ^ 0x5555555555555555)
	w := s/2 + int64(a%uint64(s+1))
	h := s/2 + int64((a>>32)%uint64(s+1))
	x0 := clamp(px-w/2, 0, W-1)
	y0 := clamp(py-h/2, 0, W-1)
	out[0] = int32(x0)
	out[1] = int32(y0)
	out[2] = int32(min(x0+w, W-1))
	out[3] = int32(min(y0+h, W-1))
}

// makeMiss is a query window inside one of the 64 holes (so it matches
// nothing), with sides between 1 and 2^13.
func makeMiss(r uint64, out []int32) {
	a := mix64(r)
	hx := int64(r%8)*holePitch + holeOff
	hy := int64((r>>3)%8)*holePitch + holeOff
	w := 1 + int64(a%uint64(holeSide/2))
	h := 1 + int64((a>>16)%uint64(holeSide/2))
	x0 := hx + int64((a>>32)%uint64(holeSide-w))
	y0 := hy + int64((a>>48)%uint64(holeSide-h))
	out[0] = int32(x0)
	out[1] = int32(y0)
	out[2] = int32(x0 + w - 1)
	out[3] = int32(y0 + h - 1)
}

// stabPoint is a point query (as a degenerate window) at a random point
// inside a random one of the first n entries of d, so that it matches at
// least that entry while it is in the tree.
func stabPoint(r uint64, d *rects, n uint64, out []int32) {
	e := r % n
	a := mix64(r)
	px := d.x0[e] + int32(a%uint64(d.x1[e]-d.x0[e]+1))
	py := d.y0[e] + int32((a>>32)%uint64(d.y1[e]-d.y0[e]+1))
	out[0], out[2] = px, px
	out[1], out[3] = py, py
}

// morton is the Z-order (Morton) code of a point: the bits of x and y
// interleaved.
func morton(x, y uint64) uint64 {
	var z uint64
	for b := uint64(0); b < 20; b++ {
		z |= ((x >> b) & 1) << (2 * b)
		z |= ((y >> b) & 1) << (2*b + 1)
	}
	return z
}

// ------------------------------------------------------------ verification

// checkShape checks the legal range of Height() and NodeCount() for a tree
// of `len` entries with at most 16 and (except the root) at least 6 entries
// per node, and an internal root with at least 2 children.
func checkShape(caseName string, n uint64, t *rtree.RTree) {
	length := uint64(t.Len())
	ht := uint64(t.Height())
	nc := uint64(t.NodeCount())
	if length == 0 {
		if ht != 0 {
			fail(caseName, n, fmt.Sprintf("height() of an empty tree is %d, not 0", ht))
		}
		if nc != 0 {
			fail(caseName, n, fmt.Sprintf("node_count() of an empty tree is %d, not 0", nc))
		}
		return
	}
	// Fewest levels: a node holds at most 16 entries, so h levels hold at
	// most 16^h. Most levels: 2 * 6^(h-1) entries are needed for h >= 2.
	hmin, capacity := uint64(1), uint64(16)
	for capacity < length {
		capacity *= 16
		hmin++
	}
	hmax, need := uint64(1), uint64(12)
	for need <= length {
		need *= 6
		hmax++
	}
	if ht < hmin || ht > hmax {
		fail(caseName, n, fmt.Sprintf(
			"height() = %d is impossible for %d entries (it must be between %d and %d)",
			ht, length, hmin, hmax))
	}
	// Fewest nodes: every level has at least ceil(below / 16) nodes. Most
	// nodes: every level below the root has at most floor(below / 6), plus
	// the root.
	nlo, c := uint64(0), length
	for {
		c = (c + 15) / 16
		nlo += c
		if c <= 1 {
			break
		}
	}
	nhi := uint64(1)
	c = length / 6
	for c > 0 {
		nhi += c
		c /= 6
	}
	if nc < nlo || nc > nhi {
		fail(caseName, n, fmt.Sprintf(
			"node_count() = %d is impossible for %d entries (it must be between %d and %d)",
			nc, length, nlo, nhi))
	}
}

// foldSet hashes a set of ids independently of their order.
func foldSet(h *uint64, ids []int32, t uint64) {
	var s, x uint64
	for i := uint64(0); i < t; i++ {
		e := mix64(uint64(uint32(ids[i])))
		s += e
		x ^= e
	}
	fold(h, t)
	fold(h, s)
	fold(h, x)
}

// searchFold runs one search through a buffer large enough for any answer,
// checks that the answer fits, and hashes it.
func searchFold(caseName string, n uint64, t *rtree.RTree, h *uint64, buf []int32, x0, y0, x1, y1 int64) uint64 {
	got := uint64(t.Search(int32(x0), int32(y0), int32(x1), int32(y1), buf))
	if got > uint64(t.Len()) {
		fail(caseName, n, "search() reports more matches than len()")
	}
	foldSet(h, buf, got)
	return got
}

// edge holds the rectangles inserted (and removed again) by verifyFull, with
// odd ids.
var edge = [6][5]int32{
	{0, 0, 0, 0, 1}, // the smallest point
	{1048575, 1048575, 1048575, 1048575, maxID}, // the largest point, the largest id
	{0, 0, 1048575, 1048575, 3},                 // the whole domain
	{5, 100, 5, 900000, 5},                      // a vertical line
	{777777, 333333, 777800, 333400, 7},         // the same rectangle ...
	{777777, 333333, 777800, 333400, 9},         // ... twice
}

// verifyFull hashes the observable state of the tree: its length, the set of
// all ids, the answers to window, point and nearest queries, then the effect
// of inserting and removing some special entries. Checks Height() and
// NodeCount() against the bounds every legal tree meets, and that Search()
// respects its cap. The tree is left with the entries it had.
func verifyFull(caseName string, n uint64, t *rtree.RTree) uint64 {
	h := foldInit
	length := uint64(t.Len())
	fold(&h, length)
	checkShape(caseName, n, t)
	buf := make([]int32, length+16)

	// Every entry, through a search of the whole domain.
	got := searchFold(caseName, n, t, &h, buf, 0, 0, W-1, W-1)
	if got != length {
		fail(caseName, n, fmt.Sprintf(
			"a search of the whole domain finds %d entries, but len() = %d", got, length))
	}
	all := slices.Clone(buf[:length])
	slices.Sort(all)
	for i := uint64(1); i < length; i++ {
		if all[i] == all[i-1] {
			fail(caseName, n, "a search reports the same id twice")
		}
	}

	// The cap: nothing is written with cap 0, and with cap 3 three distinct
	// ids of the answer are written. Either way the total is returned.
	buf[0] = -1
	got = uint64(t.Search(0, 0, int32(W-1), int32(W-1), buf[:0]))
	if got != length || buf[0] != -1 {
		fail(caseName, n, "search() with cap 0 must write nothing and return the total")
	}
	if length >= 3 {
		got = uint64(t.Search(0, 0, int32(W-1), int32(W-1), buf[:3]))
		if got != length {
			fail(caseName, n, "search() with a small cap must still return the total")
		}
		for i := 0; i < 3; i++ {
			_, found := slices.BinarySearch(all, buf[i])
			if !found || (i > 0 && buf[i] == buf[0]) || (i > 1 && buf[i] == buf[1]) {
				fail(caseName, n, "search() with a small cap must write distinct ids of the answer")
			}
		}
	}

	// A grid of 8 x 8 tiles.
	for ty := int64(0); ty < 8; ty++ {
		for tx := int64(0); tx < 8; tx++ {
			s := W / 8
			searchFold(caseName, n, t, &h, buf, tx*s, ty*s, tx*s+s-1, ty*s+s-1)
		}
	}
	// Windows of three sizes, points, and windows in the holes.
	sides := [3]int64{sideFor(2, n), sideFor(100, n), sideFor(1000, n)}
	var q [4]int32
	for j := uint64(0); j < 48; j++ {
		makeWindow(rnd(20, j), sides[j%3], q[:])
		searchFold(caseName, n, t, &h, buf, int64(q[0]), int64(q[1]), int64(q[2]), int64(q[3]))
	}
	for j := uint64(0); j < 32; j++ {
		px, py := samplePoint(rnd(21, j))
		searchFold(caseName, n, t, &h, buf, px, py, px, py)
	}
	for j := uint64(0); j < 8; j++ {
		makeMiss(rnd(22, j), q[:])
		searchFold(caseName, n, t, &h, buf, int64(q[0]), int64(q[1]), int64(q[2]), int64(q[3]))
	}

	// Nearest neighbours: k = 1, 8 and more than len, and k = 0.
	var near [32]int32
	for j := uint64(0); j < 24; j++ {
		px, py := samplePoint(rnd(23, j))
		k := uint64(17)
		if j%3 == 0 {
			k = 1
		} else if j%3 == 1 {
			k = 8
		}
		c := uint64(t.Nearest(int32(px), int32(py), int(k), near[:]))
		if c != min(k, length) {
			fail(caseName, n, "nearest() must return min(k, len()) ids")
		}
		fold(&h, c)
		for i := uint64(0); i < c; i++ {
			fold(&h, uint64(uint32(near[i])))
		}
	}
	if t.Nearest(0, 0, 0, near[:]) != 0 {
		fail(caseName, n, "nearest() with k = 0 must return 0")
	}

	// Special entries: extreme coordinates and ids, the whole domain, a
	// line, and one rectangle twice.
	for e := 0; e < 6; e++ {
		t.Insert(edge[e][0], edge[e][1], edge[e][2], edge[e][3], edge[e][4])
	}
	fold(&h, uint64(t.Len()))
	checkShape(caseName, n, t)
	big := make([]int32, length+32)
	searchFold(caseName, n, t, &h, big, 0, 0, 0, 0)
	searchFold(caseName, n, t, &h, big, W-1, W-1, W-1, W-1)
	searchFold(caseName, n, t, &h, big, 777777, 333333, 777800, 333400)
	searchFold(caseName, n, t, &h, big, 5, 900000, 5, 900000)
	searchFold(caseName, n, t, &h, big, 0, 950000, 4, 1000000) // just misses the line ...
	searchFold(caseName, n, t, &h, big, 6, 0, 6, 99)           // ... and so does this
	c := uint64(t.Nearest(int32(W-1), int32(W-1), 3, near[:]))
	fold(&h, c)
	for i := uint64(0); i < c; i++ {
		fold(&h, uint64(uint32(near[i])))
	}
	c = uint64(t.Nearest(777790, 333350, 2, near[:]))
	fold(&h, c)
	for i := uint64(0); i < c; i++ {
		fold(&h, uint64(uint32(near[i])))
	}

	// Removal: only an entry with exactly that rectangle and id goes.
	fold(&h, b2u(t.Remove(0, 0, 0, 0, 3))) // wrong id
	fold(&h, b2u(t.Remove(0, 0, 0, 1, 1))) // wrong rectangle
	fold(&h, b2u(t.Remove(0, 0, 0, 0, 1)))
	fold(&h, b2u(t.Remove(0, 0, 0, 0, 1))) // already gone
	fold(&h, b2u(t.Remove(777777, 333333, 777800, 333400, 7)))
	searchFold(caseName, n, t, &h, big, 777777, 333333, 777800, 333400)
	for e := 1; e < 6; e++ {
		if e == 4 {
			continue
		}
		fold(&h, b2u(t.Remove(edge[e][0], edge[e][1], edge[e][2], edge[e][3], edge[e][4])))
	}
	fold(&h, uint64(t.Len()))
	checkShape(caseName, n, t)
	if uint64(t.Len()) != length {
		fail(caseName, n, "len() is wrong after inserting and removing entries")
	}
	got = searchFold(caseName, n, t, &h, buf, 0, 0, W-1, W-1)
	if got != length {
		fail(caseName, n, "a search of the whole domain disagrees with len()")
	}
	if length == 0 {
		fold(&h, b2u(t.Remove(0, 0, 0, 0, 1))) // remove from an empty tree
		fold(&h, uint64(t.Nearest(5, 5, 4, near[:])))
	}
	return h
}

type result struct {
	ops, ns, checksum, verify uint64
}

// ------------------------------------------------------------------ cases

// insert_random: 3 rounds that each insert the n entries, in the order
// they were generated (spatially random), into an empty tree.
// insert_sorted: 4 rounds of the same with the entries in Z-order of their
// centres, as data from a spatially sorted source arrives.
// Each round builds a new tree; the previous one is destroyed untimed
// (collected by the runtime.GC() before the timer). Below 1,000,000 entries
// there are fewer rounds (at least 1), to keep the test suite fast.
func caseInsert(name string, n uint64, sorted bool) result {
	var rounds uint64
	if sorted {
		rounds = min(max(n/250000, 1), 4)
	} else {
		rounds = min(max(n/330000, 1), 3)
	}
	d := newRects(n)
	genEntries(d, 0, n)
	if sorted {
		key := make([]uint64, n)
		for i := uint64(0); i < n; i++ {
			cx := (uint64(d.x0[i]) + uint64(d.x1[i])) / 2
			cy := (uint64(d.y0[i]) + uint64(d.y1[i])) / 2
			key[i] = morton(cx, cy)<<24 | i // distinct keys: n < 2^24
		}
		slices.Sort(key)
		s := newRects(n)
		for j := uint64(0); j < n; j++ {
			i := key[j] & 0xFFFFFF
			s.x0[j] = d.x0[i]
			s.y0[j] = d.y0[i]
			s.x1[j] = d.x1[i]
			s.y1[j] = d.y1[i]
			s.id[j] = d.id[i]
		}
		d = s
	}
	x0, y0, x1, y1, id := d.x0, d.y0, d.x1, d.y1, d.id
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		t := rtree.New()
		runtime.GC()
		t0 := time.Now()
		for i := uint64(0); i < n; i++ {
			t.Insert(x0[i], y0[i], x1[i], y1[i], id[i])
		}
		ns += uint64(time.Since(t0))
		acc += uint64(t.Len())
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, t))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// All on a tree of the n entries:
// search_small: n windows around points of the data distribution, sized to
// match about 10 entries each.
// search_large: n / 16 windows sized to match about 1000 entries each.
// search_miss: 2n windows inside the empty holes, which match nothing but
// overlap the bounding rectangles of nearby nodes.
// point: n points, each inside a random entry (stabbing queries).
const (
	qSmall uint8 = 0
	qLarge uint8 = 1
	qMiss  uint8 = 2
	qPoint uint8 = 3
)

func caseSearch(name string, n uint64, kind uint8) result {
	var count uint64
	switch kind {
	case qLarge:
		count = max(1, n/16)
	case qMiss:
		count = 2 * n
	default:
		count = n
	}
	d := newRects(n)
	genEntries(d, 0, n)
	t := rtree.New()
	insertAll(t, d, n)
	q := make([]int32, 4*count)
	s := sideFor(2, n)
	if kind == qLarge {
		s = sideFor(1000, n)
	}
	for j := uint64(0); j < count; j++ {
		r := rnd(10+uint64(kind), j)
		if kind == qMiss {
			makeMiss(r, q[4*j:])
		} else if kind == qPoint {
			stabPoint(r, d, n, q[4*j:])
		} else {
			makeWindow(r, s, q[4*j:])
		}
	}
	capacity := n + 16
	out := make([]int32, capacity)
	var lo, hi uint32
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < count; j++ {
		got := uint64(t.Search(q[4*j], q[4*j+1], q[4*j+2], q[4*j+3], out))
		if got > capacity {
			fail(name, n, "search() reports more matches than the tree holds")
		}
		takeSet(&lo, &hi, j, out, got)
	}
	ns := uint64(time.Since(t0))
	return result{count, ns, halves(lo, hi), verifyFull(name, n, t)}
}

// nearest: n / 4 queries for the 8 entries nearest to a point of the data
// distribution, on a tree of the n entries.
func caseNearest(name string, n uint64) result {
	const k = 8
	count := max(1, n/4)
	d := newRects(n)
	genEntries(d, 0, n)
	t := rtree.New()
	insertAll(t, d, n)
	px := make([]int32, count)
	py := make([]int32, count)
	for j := uint64(0); j < count; j++ {
		x, y := samplePoint(rnd(14, j))
		px[j] = int32(x)
		py[j] = int32(y)
	}
	out := make([]int32, 8)
	var lo, hi uint32
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < count; j++ {
		c := uint64(t.Nearest(px[j], py[j], k, out))
		takeList(&lo, &hi, j, out, c)
	}
	ns := uint64(time.Since(t0))
	return result{count, ns, halves(lo, hi), verifyFull(name, n, t)}
}

// remove: remove all n entries of a tree in random order, which empties it.
// The emptied tree is verified, refilled with a few entries and verified
// again.
func caseRemove(name string, n uint64) result {
	d := newRects(n)
	genEntries(d, 0, n)
	order := make([]uint64, n)
	for j := uint64(0); j < n; j++ {
		order[j] = j
	}
	for j := n - 1; j > 0; j-- { // a random permutation (Fisher-Yates)
		k := rnd(15, j) % (j + 1)
		order[j], order[k] = order[k], order[j]
	}
	r := newRects(n)
	for j := uint64(0); j < n; j++ {
		i := order[j]
		r.x0[j] = d.x0[i]
		r.y0[j] = d.y0[i]
		r.x1[j] = d.x1[i]
		r.y1[j] = d.y1[i]
		r.id[j] = d.id[i]
	}
	t := rtree.New()
	insertAll(t, d, n)
	x0, y0, x1, y1, id := r.x0, r.y0, r.x1, r.y1, r.id
	var lo, hi uint32
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < n; j++ {
		if t.Remove(x0[j], y0[j], x1[j], y1[j], id[j]) {
			lo += uint32(j)
			hi++
		} else {
			lo++
		}
	}
	ns := uint64(time.Since(t0))
	h := foldInit
	fold(&h, verifyFull(name, n, t))
	again := min(n, 100) // an emptied tree must be usable again
	insertAll(t, d, again)
	fold(&h, verifyFull(name, n, t))
	return result{n, ns, halves(lo, hi), h}
}

// move: n steps of a moving-objects simulation on a tree of n entries: each
// step removes a random entry and inserts it again (same id and size) up to
// 1024 units away from where it was.
func caseMove(name string, n uint64) result {
	count := n
	d := newRects(n)
	genEntries(d, 0, n)
	t := rtree.New()
	insertAll(t, d, n)
	cur := d.clone()
	from := newRects(count)
	to := newRects(count)
	var out [4]int32
	for j := uint64(0); j < count; j++ {
		r := rnd(16, j)
		e := r % n
		w, h := int64(cur.x1[e]-cur.x0[e]), int64(cur.y1[e]-cur.y0[e])
		cx := (int64(cur.x0[e])+int64(cur.x1[e]))/2 + int64((r>>32)%2049) - 1024
		cy := (int64(cur.y0[e])+int64(cur.y1[e]))/2 + int64((r>>44)%2049) - 1024
		from.x0[j] = cur.x0[e]
		from.y0[j] = cur.y0[e]
		from.x1[j] = cur.x1[e]
		from.y1[j] = cur.y1[e]
		from.id[j] = cur.id[e]
		makeRect(cx, cy, w, h, out[:])
		cur.x0[e] = out[0]
		to.x0[j] = out[0]
		cur.y0[e] = out[1]
		to.y0[j] = out[1]
		cur.x1[e] = out[2]
		to.x1[j] = out[2]
		cur.y1[e] = out[3]
		to.y1[j] = out[3]
		to.id[j] = cur.id[e]
	}
	var lo, hi uint32
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < count; j++ {
		ok := t.Remove(from.x0[j], from.y0[j], from.x1[j], from.y1[j], from.id[j])
		t.Insert(to.x0[j], to.y0[j], to.x1[j], to.y1[j], to.id[j])
		if ok {
			lo += uint32(j)
			hi++
		} else {
			lo++
		}
	}
	ns := uint64(time.Since(t0))
	return result{2 * count, ns, halves(lo, hi), verifyFull(name, n, t)}
}

const (
	opSearch uint8 = 0
	opPoint  uint8 = 1
	opNear1  uint8 = 2
	opNear8  uint8 = 3
	opInsert uint8 = 4
	opRemove uint8 = 5
)

// mixed: a read-heavy stream of 2n operations on a small tree that stays in
// the CPU caches (m = n / 16 entries, the same density of queries): 40%
// small-window searches, 20% point queries, 15% nearest with k = 1, 5%
// nearest with k = 8, 10% inserts of new entries and 10% removals of random
// entries. The driver keeps the indexes of the live entries in a slice to
// choose what to remove.
func caseMixed(name string, n uint64) result {
	m := max(1, n/16)
	count := 2 * n
	d := newRects(m + count) // entries m .. m + count - 1 are inserted by the stream
	genEntries(d, 0, m+count)
	op := make([]uint8, count)
	q := make([]int32, 5*count)
	live := make([]uint64, m+count)
	for i := uint64(0); i < m; i++ {
		live[i] = i
	}
	nlive, added := m, m
	s := sideFor(2, m)
	for j := uint64(0); j < count; j++ {
		r := rnd(17, j)
		p := r % 100
		x := q[5*j : 5*j+5]
		if p < 40 {
			op[j] = opSearch
			makeWindow(r>>8, s, x)
		} else if p < 60 {
			op[j] = opPoint
			stabPoint(r>>8, d, m, x)
		} else if p < 80 {
			px, py := samplePoint(r >> 8)
			if p < 75 {
				op[j] = opNear1
			} else {
				op[j] = opNear8
			}
			x[0], x[2] = int32(px), int32(px)
			x[1], x[3] = int32(py), int32(py)
		} else if p < 90 || nlive == 0 {
			op[j] = opInsert
			e := added
			added++
			x[0] = d.x0[e]
			x[1] = d.y0[e]
			x[2] = d.x1[e]
			x[3] = d.y1[e]
			x[4] = d.id[e]
			live[nlive] = e
			nlive++
		} else {
			op[j] = opRemove
			at := (r >> 8) % nlive
			e := live[at]
			x[0] = d.x0[e]
			x[1] = d.y0[e]
			x[2] = d.x1[e]
			x[3] = d.y1[e]
			x[4] = d.id[e]
			nlive--
			live[at] = live[nlive]
		}
	}
	t := rtree.New()
	insertAll(t, d, m)
	capacity := m + count + 16
	out := make([]int32, capacity)
	var lo, hi uint32
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < count; j++ {
		b := 5 * j
		switch op[j] {
		case opSearch, opPoint:
			got := uint64(t.Search(q[b], q[b+1], q[b+2], q[b+3], out))
			if got > capacity {
				fail(name, n, "search() reports more matches than the tree holds")
			}
			takeSet(&lo, &hi, j, out, got)
		case opNear1, opNear8:
			k := 8
			if op[j] == opNear1 {
				k = 1
			}
			c := uint64(t.Nearest(q[b], q[b+1], k, out))
			takeList(&lo, &hi, j, out, c)
		case opInsert:
			t.Insert(q[b], q[b+1], q[b+2], q[b+3], q[b+4])
		default:
			if t.Remove(q[b], q[b+1], q[b+2], q[b+3], q[b+4]) {
				lo += uint32(j)
			} else {
				lo++
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{count, ns, halves(lo, hi), verifyFull(name, n, t)}
}

// ------------------------------------------------------------------- main

var cases = []string{
	"insert_random", "insert_sorted", "search_small", "search_large", "search_miss",
	"point", "nearest", "remove", "move", "mixed",
}

func runCase(name string, n uint64) result {
	switch name {
	case "insert_random":
		return caseInsert(name, n, false)
	case "insert_sorted":
		return caseInsert(name, n, true)
	case "search_small":
		return caseSearch(name, n, qSmall)
	case "search_large":
		return caseSearch(name, n, qLarge)
	case "search_miss":
		return caseSearch(name, n, qMiss)
	case "point":
		return caseSearch(name, n, qPoint)
	case "nearest":
		return caseNearest(name, n)
	case "remove":
		return caseRemove(name, n)
	case "move":
		return caseMove(name, n)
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
