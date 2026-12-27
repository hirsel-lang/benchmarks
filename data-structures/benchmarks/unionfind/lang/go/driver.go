// Union-find benchmark driver (Go). This is a port of lang/cpp/driver.cpp,
// the canonical driver; it must produce identical "checksum" and "verify"
// values for a correct union-find. Keep the two files in step, case by case.
//
// usage: driver <case|all> <n> <reps> <warmup>
//
// For each repetition of each case, prints one JSON line:
//
//	{"case":"random_unions","n":1000,"rep":0,"warmup":true,"ops":2000,
//	 "ns":12345,"checksum":"...","verify":"..."}
//
// Each repetition has three parts:
//
//	setup   (untimed)  build the workload slices and, if needed, the forest
//	timed   (timed)    a tight loop of union-find operations; results are
//	                   summed into "checksum". Most cases run it in several
//	                   rounds, each on a new structure, and add the times up;
//	                   the work between rounds is untimed
//	verify  (untimed)  inspect the forest; results are hashed into "verify"
//
// Which element represents a set is up to the implementation, so a
// representative never enters a checksum or a hash. Checksums are built from
// what Union() and Connected() answer and from set sizes; the partition
// itself is hashed through the smallest element of every element's set.
//
// Go-specific: every case calls runtime.GC() after setup (and after creating
// the structures it times), immediately before each timed region, so that
// garbage left by setup, by earlier rounds and by earlier repetitions is not
// collected (and charged) inside the timed region. GC settings are otherwise
// left at their defaults.
package main

import (
	"fmt"
	"os"
	"runtime"
	"strconv"
	"time"

	"bench/unionfind"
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

// pairAt is the j-th random pair of elements below m (m >= 1) of stream
// `salt`, both taken from one random number: the low 32 bits give a, the
// high 32 bits b.
func pairAt(salt, j, m uint64) (a, b uint32) {
	r := rnd(salt, j)
	a = uint32((r & 0xFFFFFFFF) % m)
	b = uint32((r >> 32) % m)
	return
}

// fold is an order-sensitive hash step (FNV-1a over 64-bit words).
const foldInit uint64 = 0xCBF29CE484222325

func fold(h *uint64, x uint64) { *h = (*h ^ x) * 0x100000001B3 }

// tag is what a true answer at step j adds to a checksum: a small weight
// that depends on the step, so the sum records which steps answered true.
func tag(j uint64) uint64 { return (j & 1023) + 1 }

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

// floorLog2 is floor(log2(x)) for x >= 1.
func floorLog2(x uint64) uint32 {
	r := uint32(0)
	for x > 1 {
		x >>= 1
		r++
	}
	return r
}

// permutation fills p[0:m] with a random permutation of 0 .. m-1
// (Fisher-Yates over stream `salt`).
func permutation(p []uint32, m, salt uint64) {
	for i := uint64(0); i < m; i++ {
		p[i] = uint32(i)
	}
	for i := m; i > 1; i-- {
		k := rnd(salt, i-1) % i
		p[i-1], p[k] = p[k], p[i-1]
	}
}

// walkRoot follows Parent() from x up to the root of its tree, which is
// returned with its distance from x. Fails if Parent() leaves the elements,
// or if the root is more than `cap` steps away (which also stops a cycle).
func walkRoot(caseName string, n uint64, uf *unionfind.UnionFind, x, cap uint32) (root, depth uint32) {
	m := uf.Len()
	y := x
	d := uint32(0)
	for {
		p := uf.Parent(y)
		if p == y {
			break
		}
		if p >= m {
			fail(caseName, n, fmt.Sprintf("parent(%d) = %d is not an element", y, p))
		}
		d++
		if d > cap {
			fail(caseName, n, fmt.Sprintf(
				"following parent() from element %d does not reach a root within %d steps; "+
					"union by size or by rank keeps every tree of %d elements at most "+
					"floor(log2(%d)) levels deep", x, cap, m, m))
		}
		y = p
	}
	return y, d
}

// rootOf is the root of x's tree, found through Parent() only (no Find(),
// so nothing is compressed).
func rootOf(caseName string, n uint64, uf *unionfind.UnionFind, x uint32) uint32 {
	r, _ := walkRoot(caseName, n, uf, x, floorLog2(uint64(uf.Len())))
	return r
}

// checkShortening checks that Find(x) shortens the path of an element x that
// is `d` >= 2 levels deep: afterwards x must be at most ceil(d / 2) levels
// deep (path halving and path splitting reach exactly that, full path
// compression 1).
func checkShortening(caseName string, n uint64, uf *unionfind.UnionFind, x, d, root uint32) {
	f := uf.Find(x)
	if f != root {
		fail(caseName, n, fmt.Sprintf("find(%d) is not the root reached by following parent()", x))
	}
	_, d2 := walkRoot(caseName, n, uf, x, d)
	if d2 > (d+1)/2 {
		fail(caseName, n, fmt.Sprintf(
			"element %d was %d levels deep and is still %d levels deep after find(); find must "+
				"shorten the path (full compression, halving or splitting)", x, d, d2))
	}
}

// verifyFresh checks behaviour on fresh structures, independent of the case:
// the empty and the one-element structure, two long chains of unions that
// build a degenerate tree without a union heuristic, and a balanced build of
// maximal height whose deepest element must get closer to the root through
// Find().
func verifyFresh(caseName string, n uint64) uint64 {
	h := foldInit
	{
		e := unionfind.New(0)
		fold(&h, uint64(e.Len()))
		fold(&h, uint64(e.Sets()))
	}
	{
		one := unionfind.New(1)
		fold(&h, uint64(one.Len()))
		fold(&h, uint64(one.Sets()))
		fold(&h, b2u(one.Find(0) == 0))
		fold(&h, b2u(one.Parent(0) == 0))
		fold(&h, uint64(one.SetSize(0)))
		fold(&h, b2u(one.Connected(0, 0)))
		fold(&h, b2u(one.Union(0, 0)))
		fold(&h, uint64(one.Sets()))
	}
	// Chains: Union(i, i + 1) for ascending i, then for descending i. A
	// forest that links without a heuristic (always the first root under the
	// second, or the second under the first, or by element number) turns one
	// of them into a path of 1000 levels.
	const c uint32 = 1000
	for dir := uint32(0); dir < 2; dir++ {
		ch := unionfind.New(c)
		for k := uint32(0); k+1 < c; k++ {
			i := k
			if dir != 0 {
				i = c - 2 - k
			}
			fold(&h, b2u(ch.Union(i, i+1)))
		}
		fold(&h, uint64(ch.Sets()))
		fold(&h, b2u(ch.Union(0, c-1)))
		fold(&h, b2u(ch.Union(c/2, c/3)))
		cap := floorLog2(uint64(c))
		for x := uint32(0); x < c; x++ {
			walkRoot(caseName, n, ch, x, cap)
		}
		fold(&h, uint64(ch.SetSize(c-1)))
		fold(&h, b2u(ch.Connected(0, c-1)))
		fold(&h, uint64(ch.Sets()))
	}
	// Balanced build of 1024 elements: level by level, unite the roots of
	// the sets {i .. i+s-1} and {i+s .. i+2s-1}. Uniting roots compresses
	// nothing, so union by size or rank builds a tree of exactly 10 levels.
	const b uint32 = 1024
	bt := unionfind.New(b)
	for s := uint32(1); s < b; s *= 2 {
		for i := uint32(0); i+s < b; i += 2 * s {
			ra := rootOf(caseName, n, bt, i)
			rb := rootOf(caseName, n, bt, i+s)
			fold(&h, b2u(bt.Union(ra, rb)))
		}
		fold(&h, uint64(bt.Sets()))
	}
	cap := floorLog2(uint64(b))
	var deep, dmax, droot uint32
	for x := uint32(0); x < b; x++ {
		r, d := walkRoot(caseName, n, bt, x, cap)
		if d > dmax {
			dmax = d
			deep = x
			droot = r
		}
	}
	if dmax >= 2 {
		checkShortening(caseName, n, bt, deep, dmax, droot)
	}
	fold(&h, uint64(bt.SetSize(deep)))
	fold(&h, b2u(bt.Connected(0, b-1)))
	fold(&h, b2u(bt.Union(b-1, 0)))
	fold(&h, uint64(bt.Sets()))
	return h
}

// verifyFull hashes the observable state of the forest: its size, its number
// of sets, and for every element the smallest element of its set (which
// describes the partition exactly, whatever the representatives are), then
// set sizes and Connected() for sampled elements and pairs. Checks that
// following Parent() from every element reaches, within floor(log2(size of
// its set)) steps, the root that Find() returns; that Sets() is the number
// of roots; that Find() shortens the longest path; and that SetSize() and
// Connected() agree with the partition. The forest is modified (Find()
// compresses paths); this is the last thing a case does with it.
func verifyFull(caseName string, n uint64, uf *unionfind.UnionFind) uint64 {
	h := foldInit
	m := uf.Len()
	s := uf.Sets()
	fold(&h, uint64(m))
	fold(&h, uint64(s))

	// The tree of every element, through Parent() only.
	cap := uint32(0)
	if m > 0 {
		cap = floorLog2(uint64(m))
	}
	root := make([]uint32, m)
	depth := make([]uint8, m)
	var deep, dmax uint32
	for x := uint32(0); x < m; x++ {
		r, d := walkRoot(caseName, n, uf, x, cap)
		root[x] = r
		depth[x] = uint8(d)
		if d > dmax {
			dmax = d
			deep = x
		}
	}
	if dmax >= 2 {
		checkShortening(caseName, n, uf, deep, dmax, root[deep])
	}

	// Find() returns the root; the number and size of the sets.
	cnt := make([]uint32, m) // indexed by root
	low := make([]uint32, m) // indexed by root
	roots := uint32(0)
	for x := uint32(0); x < m; x++ {
		f := uf.Find(x)
		if f != root[x] {
			fail(caseName, n, fmt.Sprintf(
				"find(%d) = %d is not the root reached by following parent() (%d)", x, f, root[x]))
		}
		if cnt[f] == 0 {
			low[f] = x
			roots++
		}
		cnt[f]++
	}
	if roots != s {
		fail(caseName, n, fmt.Sprintf("sets() = %d, but the forest has %d trees", s, roots))
	}
	for x := uint32(0); x < m; x++ {
		r := root[x]
		if (uint64(1) << depth[x]) > uint64(cnt[r]) {
			fail(caseName, n, fmt.Sprintf(
				"element %d is %d levels deep in a set of %d elements; union by size or by rank "+
					"never builds a tree deeper than floor(log2(size of the set))", x, depth[x], cnt[r]))
		}
		fold(&h, uint64(low[r]))
	}

	// Sampled set sizes and pairs: a random pair, then an element and the
	// smallest element of its set.
	samples := min(uint64(m), 65536)
	for j := uint64(0); j < samples; j++ {
		a, b := pairAt(11, j, uint64(m))
		sz := uf.SetSize(a)
		if sz != cnt[root[a]] {
			fail(caseName, n, fmt.Sprintf(
				"set_size(%d) = %d, but its set has %d elements", a, sz, cnt[root[a]]))
		}
		fold(&h, uint64(sz))
		c1 := uf.Connected(a, b)
		if c1 != (root[a] == root[b]) {
			fail(caseName, n, fmt.Sprintf("connected(%d, %d) disagrees with find()", a, b))
		}
		fold(&h, b2u(c1))
		l := low[root[b]]
		c2 := uf.Connected(l, b)
		if !c2 {
			fail(caseName, n, fmt.Sprintf(
				"connected(%d, %d) is false for two elements of one set", l, b))
		}
		fold(&h, uint64(l))
	}
	if m > 0 {
		fold(&h, b2u(uf.Connected(0, m-1)))
		fold(&h, b2u(uf.Union(m-1, m-1)))
		fold(&h, uint64(uf.Sets()))
	}
	fold(&h, verifyFresh(caseName, n))
	return h
}

type result struct {
	ops, ns, checksum, verify uint64
}

// ------------------------------------------------------------------ cases

// random_unions: rounds of n unions of random pairs on n singletons, which
// ends with one giant set and many small ones. Each round starts from a new
// structure, created untimed; the previous one is collected by the
// runtime.GC() before the timer.
func caseRandomUnions(name string, n uint64) result {
	const rounds uint64 = 4
	ua := make([]uint32, n)
	ub := make([]uint32, n)
	for j := uint64(0); j < n; j++ {
		ua[j], ub[j] = pairAt(1, j, n)
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		uf := unionfind.New(uint32(n))
		runtime.GC()
		t0 := time.Now()
		for j := uint64(0); j < n; j++ {
			if uf.Union(ua[j], ub[j]) {
				acc += tag(j)
			}
		}
		ns += uint64(time.Since(t0))
		acc += uint64(uf.Sets())
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, uf))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// chain: rounds of the n - 1 unions Union(i, i + 1), for ascending i in even
// rounds and for descending i in odd rounds. Without a union heuristic, one
// of the two orders builds a single path of n levels.
func caseChain(name string, n uint64) result {
	const rounds uint64 = 28
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		uf := unionfind.New(uint32(n))
		runtime.GC()
		t0 := time.Now()
		if round%2 == 0 {
			for i := uint64(0); i+1 < n; i++ {
				if uf.Union(uint32(i), uint32(i+1)) {
					acc += tag(i)
				}
			}
		} else {
			for i := n - 1; i > 0; i-- {
				if uf.Union(uint32(i-1), uint32(i)) {
					acc += tag(i)
				}
			}
		}
		ns += uint64(time.Since(t0))
		acc += uint64(uf.Sets())
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, uf))
		}
	}
	return result{rounds * (n - 1), ns, acc, h}
}

// pairwise: rounds of balanced merging of the elements taken in a random
// order p. Level by level (s = 1, 2, 4, ...), Union(p[i], p[i + s]) for
// every i that is a multiple of 2s, so sets of size s are merged in pairs:
// n - 1 unions in all, on arbitrary members of the sets, which are scattered
// in memory.
func casePairwise(name string, n uint64) result {
	const rounds uint64 = 7
	p := make([]uint32, n)
	permutation(p, n, 3)
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		uf := unionfind.New(uint32(n))
		k := uint64(0)
		runtime.GC()
		t0 := time.Now()
		for s := uint64(1); s < n; s *= 2 {
			for i := uint64(0); i+s < n; i += 2 * s {
				if uf.Union(p[i], p[i+s]) {
					acc += tag(k)
				}
				k++
			}
		}
		ns += uint64(time.Since(t0))
		acc += uint64(uf.Sets())
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, uf))
		}
	}
	return result{rounds * (n - 1), ns, acc, h}
}

// find_deep: rounds of n finds of random elements on forests built
// (untimed) to be as deep as the union heuristic allows: the elements, in a
// random order p, are merged level by level as in pairwise, but always by
// uniting the roots of the two sets, into sets of up to 2^k elements with
// 2^k < n / 8. Uniting two roots shortens no path, so with union by size or
// rank every set is a tree of exactly k levels, whose nodes are scattered in
// memory. The finds shorten the paths as they go. Find() returns
// representatives, which may not enter a checksum: they are stored, and
// afterwards each is checked to be a root and replaced by the smallest
// element of its set.
func caseFindDeep(name string, n uint64) result {
	const rounds uint64 = 7
	cap := max(1, n/16)
	p := make([]uint32, n)
	q := make([]uint32, n)
	r := make([]uint32, n)
	cur := make([]uint32, n)
	low := make([]uint32, n)
	permutation(p, n, 3)
	for j := uint64(0); j < n; j++ {
		q[j] = uint32(rnd(4, j) % n)
	}
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		uf := unionfind.New(uint32(n))
		// cur[i] is the root of the set that starts at position i of p.
		for i := uint64(0); i < n; i++ {
			cur[i] = p[i]
		}
		for s := uint64(1); s < cap; s *= 2 {
			for i := uint64(0); i+s < n; i += 2 * s {
				ra := cur[i]
				uf.Union(ra, cur[i+s])
				nr := uf.Parent(ra) // ra itself, or the root it now hangs from
				if uf.Parent(nr) != nr {
					fail(name, n, "after uniting two roots, the first is neither a root nor a child of one")
				}
				cur[i] = nr
			}
		}
		runtime.GC()
		t0 := time.Now()
		for j := uint64(0); j < n; j++ {
			r[j] = uf.Find(q[j])
		}
		ns += uint64(time.Since(t0))
		// The smallest element of every set, indexed by its root.
		for x := n; x > 0; x-- {
			low[uf.Find(uint32(x-1))] = uint32(x - 1)
		}
		for j := uint64(0); j < n; j++ {
			if uf.Parent(r[j]) != r[j] {
				fail(name, n, fmt.Sprintf("find(%d) returned %d, which is not a root", q[j], r[j]))
			}
			acc += uint64(low[r[j]]) ^ (j & 1023)
		}
		acc += uint64(uf.Sets())
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, uf))
		}
	}
	return result{rounds * n, ns, acc, h}
}

// connected_same:   passes over n Connected() queries on a forest of sets of
//
//	1024 random elements each; 90% of the pairs are two
//	elements of the same set, 10% are random.
//
// connected_random: the same with random pairs, which are almost never in
//
//	the same set.
//
// The forest is built untimed: in each set, every element is united with a
// random earlier element of the set.
func caseConnected(name string, n uint64, same bool) result {
	const passes uint64 = 14
	const g uint64 = 1024
	p := make([]uint32, n)
	qa := make([]uint32, n)
	qb := make([]uint32, n)
	permutation(p, n, 3)
	uf := unionfind.New(uint32(n))
	for i := uint64(0); i < n; i++ {
		k := i % g
		if k > 0 {
			uf.Union(p[i], p[i-1-rnd(5, i)%k])
		}
	}
	for j := uint64(0); j < n; j++ {
		x := rnd(6, j)
		if same && x%10 != 0 {
			i := (x >> 8) % n
			g0 := i - i%g
			gs := min(g, n-g0)
			qa[j] = p[i]
			qb[j] = p[g0+(x>>40)%gs]
		} else {
			qa[j], qb[j] = pairAt(7, j, n)
		}
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for j := uint64(0); j < n; j++ {
			if uf.Connected(qa[j], qb[j]) {
				acc += tag(j)
			}
		}
	}
	ns := uint64(time.Since(t0))
	acc += uint64(uf.Sets())
	return result{passes * n, ns, acc, verifyFull(name, n, uf)}
}

// set_size: passes over n SetSize() queries of random elements, on a forest
// made (untimed) by n / 2 random unions, which leaves sets of very different
// sizes.
func caseSetSize(name string, n uint64) result {
	const passes uint64 = 10
	q := make([]uint32, n)
	uf := unionfind.New(uint32(n))
	for j := uint64(0); j < n/2; j++ {
		a, b := pairAt(8, j, n)
		uf.Union(a, b)
	}
	for j := uint64(0); j < n; j++ {
		q[j] = uint32(rnd(9, j) % n)
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for j := uint64(0); j < n; j++ {
			acc += uint64(uf.SetSize(q[j])) ^ (j & 1023)
		}
	}
	ns := uint64(time.Since(t0))
	acc += uint64(uf.Sets())
	return result{passes * n, ns, acc, verifyFull(name, n, uf)}
}

const (
	opUnion     uint8 = 0
	opConnected uint8 = 1
	opSetSize   uint8 = 2
)

// percolation: rounds of site percolation on a w x w grid, w = floor(sqrt(n
// / 2)), plus a virtual top and bottom element (w * w + 2 elements). The
// cells are opened in random order; opening a cell unites it with each open
// neighbour (and with top or bottom in the first and last row), and after
// every w openings Connected(top, bottom) asks whether the grid percolates.
// The stream of operations is precomputed.
func casePercolation(name string, n uint64) result {
	const rounds uint64 = 6
	w := uint64(1)
	for (w+1)*(w+1) <= n/2 {
		w++
	}
	cells := w * w
	top, bottom := uint32(cells), uint32(cells+1)
	order := make([]uint32, cells)
	permutation(order, cells, 10)
	open := make([]uint8, cells)
	op := make([]uint8, 0, 2*cells+2*w)
	a := make([]uint32, 0, 2*cells+2*w)
	b := make([]uint32, 0, 2*cells+2*w)
	for k := uint64(0); k < cells; k++ {
		c := uint64(order[k])
		row, col := c/w, c%w
		open[c] = 1
		nb := [4]uint64{c - w, c + w, c - 1, c + 1}
		ok := [4]bool{row > 0, row+1 < w, col > 0, col+1 < w}
		if row == 0 {
			op = append(op, opUnion)
			a = append(a, uint32(c))
			b = append(b, top)
		}
		if row+1 == w {
			op = append(op, opUnion)
			a = append(a, uint32(c))
			b = append(b, bottom)
		}
		for e := 0; e < 4; e++ {
			if ok[e] && open[nb[e]] != 0 {
				op = append(op, opUnion)
				a = append(a, uint32(c))
				b = append(b, uint32(nb[e]))
			}
		}
		if (k+1)%w == 0 {
			op = append(op, opConnected)
			a = append(a, top)
			b = append(b, bottom)
		}
	}
	length := uint64(len(op))
	var acc, ns uint64
	h := foldInit
	for round := uint64(0); round < rounds; round++ {
		uf := unionfind.New(uint32(cells + 2))
		runtime.GC()
		t0 := time.Now()
		for j := uint64(0); j < length; j++ {
			var yes bool
			if op[j] == opUnion {
				yes = uf.Union(a[j], b[j])
			} else {
				yes = uf.Connected(a[j], b[j])
			}
			if yes {
				acc += tag(j)
			}
		}
		ns += uint64(time.Since(t0))
		acc += uint64(uf.Sets())
		if round+1 == rounds {
			fold(&h, verifyFull(name, n, uf))
		}
	}
	return result{rounds * length, ns, acc, h}
}

// kruskal_small: Kruskal's algorithm on many small graphs of v = min(n,
// 4096) vertices and 4v random edges each, taken in order (as if sorted by
// weight): Union() says whether an edge joins two components, that is,
// whether it belongs to the minimum spanning forest. Each graph has its own
// structure, which fits in the CPU caches. A pass processes all the graphs
// (about n edges in all) in one timed region, on structures created untimed
// just before it; there are several passes.
func caseKruskalSmall(name string, n uint64) result {
	const passes uint64 = 20
	v := min(n, 4096)
	e := 4 * v
	graphs := max(1, n/e)
	length := graphs * e
	ea := make([]uint32, length)
	eb := make([]uint32, length)
	for j := uint64(0); j < length; j++ {
		ea[j], eb[j] = pairAt(12, j, v)
	}
	var acc, ns uint64
	h := foldInit
	for pass := uint64(0); pass < passes; pass++ {
		ufs := make([]*unionfind.UnionFind, graphs)
		for gi := uint64(0); gi < graphs; gi++ {
			ufs[gi] = unionfind.New(uint32(v))
		}
		runtime.GC()
		t0 := time.Now()
		for gi := uint64(0); gi < graphs; gi++ {
			uf := ufs[gi]
			for j := gi * e; j < (gi+1)*e; j++ {
				if uf.Union(ea[j], eb[j]) {
					acc += tag(j)
				}
			}
		}
		ns += uint64(time.Since(t0))
		for gi := uint64(0); gi < graphs; gi++ {
			acc += uint64(ufs[gi].Sets())
		}
		if pass+1 == passes {
			fold(&h, verifyFull(name, n, ufs[graphs-1]))
		}
	}
	return result{passes * length, ns, acc, h}
}

// mixed_small: streams of 2v operations on random elements of a structure of
// v = min(n, 65536) elements, which fits in the CPU caches: 40% union, 50%
// connected, 10% set_size. Over a stream the sets grow from singletons into
// one giant set. Each stream has its own structure. A pass runs all the
// streams (about n operations in all) in one timed region, on structures
// created untimed just before it; there are several passes.
func caseMixedSmall(name string, n uint64) result {
	const passes uint64 = 10
	v := min(n, 65536)
	e := 2 * v
	streams := max(1, n/e)
	length := streams * e
	op := make([]uint8, length)
	a := make([]uint32, length)
	b := make([]uint32, length)
	for j := uint64(0); j < length; j++ {
		x := rnd(13, j)
		pc := x % 100
		a[j] = uint32((x >> 8) % v)
		b[j] = uint32((x >> 36) % v)
		switch {
		case pc < 40:
			op[j] = opUnion
		case pc < 90:
			op[j] = opConnected
		default:
			op[j] = opSetSize
		}
	}
	var acc, ns uint64
	h := foldInit
	for pass := uint64(0); pass < passes; pass++ {
		ufs := make([]*unionfind.UnionFind, streams)
		for si := uint64(0); si < streams; si++ {
			ufs[si] = unionfind.New(uint32(v))
		}
		runtime.GC()
		t0 := time.Now()
		for si := uint64(0); si < streams; si++ {
			uf := ufs[si]
			for j := si * e; j < (si+1)*e; j++ {
				switch op[j] {
				case opUnion:
					if uf.Union(a[j], b[j]) {
						acc += tag(j)
					}
				case opConnected:
					if uf.Connected(a[j], b[j]) {
						acc += tag(j)
					}
				default:
					acc += uint64(uf.SetSize(a[j])) ^ (j & 1023)
				}
			}
		}
		ns += uint64(time.Since(t0))
		for si := uint64(0); si < streams; si++ {
			acc += uint64(ufs[si].Sets())
		}
		if pass+1 == passes {
			fold(&h, verifyFull(name, n, ufs[streams-1]))
		}
	}
	return result{passes * length, ns, acc, h}
}

// ------------------------------------------------------------------- main

var cases = []string{
	"random_unions", "chain", "pairwise", "find_deep", "connected_same",
	"connected_random", "set_size", "percolation", "kruskal_small", "mixed_small",
}

func runCase(name string, n uint64) result {
	switch name {
	case "random_unions":
		return caseRandomUnions(name, n)
	case "chain":
		return caseChain(name, n)
	case "pairwise":
		return casePairwise(name, n)
	case "find_deep":
		return caseFindDeep(name, n)
	case "connected_same":
		return caseConnected(name, n, true)
	case "connected_random":
		return caseConnected(name, n, false)
	case "set_size":
		return caseSetSize(name, n)
	case "percolation":
		return casePercolation(name, n)
	case "kruskal_small":
		return caseKruskalSmall(name, n)
	case "mixed_small":
		return caseMixedSmall(name, n)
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
