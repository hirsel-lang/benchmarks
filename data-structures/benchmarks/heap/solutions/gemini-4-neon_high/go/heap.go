package heap

import (
	"math"
	"unsafe"
)

type entry struct {
	k, v int64
}

// emptySentinel provides a shared, immutable sentinel slot for newly created
// empty heaps so New() avoids allocating a backing slice until the first Push.
// Its backing array has length and capacity 1, so Push always grows to a fresh
// allocation before writing.
var emptySentinel = [1]entry{{k: math.MinInt64, v: math.MinInt64}}

// prefetchSink prevents the compiler from eliminating software prefetch loads
// issued 3 levels ahead (8*i) during large-heap sift-downs.
var prefetchSink int64 = 0x13579BDF2468ACE1

// Heap is a 1-based array binary min-heap of (key, value) int64 pairs.
// data[0] holds the sentinel {MinInt64, MinInt64}; entries occupy data[1 : n+1].
// Using 1-based indexing places sibling pairs (2*i, 2*i+1) in the same aligned
// 32-byte block and all 8 great-grandchildren (8*i .. 8*i+7) in a single
// 128-byte Apple M3 cache line.
type Heap struct {
	data []entry
	n    int
}

// New creates an empty binary min-heap.
func New() *Heap {
	return &Heap{data: emptySentinel[:1:1]}
}

// Build creates a binary min-heap containing (keys[i], values[i]) in O(m) time
// without modifying or retaining the input slices.
func Build(keys, values []int64) *Heap {
	m := len(keys)
	if m == 0 {
		return &Heap{data: emptySentinel[:1:1]}
	}

	data := make([]entry, m+1)
	data[0] = entry{k: math.MinInt64, v: math.MinInt64}
	base := unsafe.Pointer(unsafe.SliceData(data))
	kp := unsafe.Pointer(unsafe.SliceData(keys))
	vp := unsafe.Pointer(unsafe.SliceData(values))

	if m <= 32768 {
		copyInterleave(base, kp, vp, 1, m)
		half := m >> 1
		quarter := m >> 2
		heapifyHeight1(base, quarter+1, half, m)
		for i := quarter; i >= 1; i-- {
			siftDownBuild(base, i, m)
		}
		return &Heap{data: data, n: m}
	}

	// Cache-blocked fused copy + Floyd heapify for large heaps:
	// Partition the tree at a power-of-2 split level s so each subtree has at
	// most ~32K entries (<= 512 KB, comfortably inside M3's 4 MB L2 cache).
	// Each subtree's levels are copied into L2 and immediately heapified while
	// resident in L2, avoiding a full second DRAM pass over the heap.
	s := 2
	for m/s > 32768 {
		s <<= 1
	}

	copyInterleave(base, kp, vp, 1, s-1)
	half := m >> 1

	for r := s; r < s<<1; r++ {
		lo := r
		hi := r
		maxD := 0
		for d := 0; ; d++ {
			end := hi
			if end > m {
				end = m
			}
			copyInterleave(base, kp, vp, lo, end)
			maxD = d
			nextLo := lo << 1
			if nextLo > m {
				break
			}
			lo = nextLo
			hi = (hi << 1) | 1
		}

		// Depth maxD-1 nodes in subtree r have no grandchildren <= m (height 1).
		if maxD >= 1 {
			lLo := r << (maxD - 1)
			lHi := ((r + 1) << (maxD - 1)) - 1
			if lHi > half {
				lHi = half
			}
			heapifyHeight1(base, lLo, lHi, m)
		}
		for d := maxD - 2; d >= 0; d-- {
			lLo := r << d
			lHi := ((r + 1) << d) - 1
			if lHi > half {
				lHi = half
			}
			for i := lHi; i >= lLo; i-- {
				siftDownBuild(base, i, m)
			}
		}
	}

	// Heapify the small top region [1 .. s-1].
	for i := s - 1; i >= 1; i-- {
		siftDownBuild(base, i, m)
	}

	return &Heap{data: data, n: m}
}

// Len returns the number of entries in the heap.
func (h *Heap) Len() int {
	return h.n
}

// Slot returns the entry at 0-based tree position i.
func (h *Heap) Slot(i int) (key, value int64) {
	e := h.data[i+1]
	return e.k, e.v
}

// Peek returns the smallest entry without removing it.
func (h *Heap) Peek() (key, value int64, ok bool) {
	if h.n == 0 {
		return 0, 0, false
	}
	e := *(*entry)(unsafe.Add(unsafe.Pointer(unsafe.SliceData(h.data)), 16))
	return e.k, e.v, true
}

// Push adds (key, value) to the heap.
func (h *Heap) Push(key, value int64) {
	i := h.n + 1
	if i >= len(h.data) {
		h.grow()
	}
	h.n = i
	base := unsafe.Pointer(unsafe.SliceData(h.data))
	p := i >> 1
	pe := *(*entry)(unsafe.Add(base, uintptr(p)<<4))
	if key >= pe.k {
		if key > pe.k || value >= pe.v {
			*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = entry{k: key, v: value}
			return
		}
	}
	siftUpFrom(base, i, p, pe, key, value)
}

// Pop removes and returns the smallest entry.
func (h *Heap) Pop() (key, value int64, ok bool) {
	n := h.n
	if n == 0 {
		return 0, 0, false
	}
	base := unsafe.Pointer(unsafe.SliceData(h.data))
	root := *(*entry)(unsafe.Add(base, 16))
	n--
	h.n = n
	if n > 0 {
		last := *(*entry)(unsafe.Add(base, uintptr(n+1)<<4))
		siftDownBottomUp(base, n, last.k, last.v)
	}
	return root.k, root.v, true
}

// Replace removes and returns the smallest entry, then inserts (key, value)
// along a single root-to-leaf path. If empty, inserts (key, value) and returns ok=false.
func (h *Heap) Replace(key, value int64) (oldKey, oldValue int64, ok bool) {
	n := h.n
	if n == 0 {
		h.pushEmpty(key, value)
		return 0, 0, false
	}
	base := unsafe.Pointer(unsafe.SliceData(h.data))
	root := *(*entry)(unsafe.Add(base, 16))
	if n > 16384 {
		siftDownTopDown(base, n, key, value)
	} else {
		siftDownBottomUp(base, n, key, value)
	}
	return root.k, root.v, true
}

// PushPop inserts (key, value) and returns the smallest entry along a single
// root-to-leaf path (or returns the new entry directly when empty or <= root).
func (h *Heap) PushPop(key, value int64) (outKey, outValue int64) {
	n := h.n
	if n == 0 {
		return key, value
	}
	base := unsafe.Pointer(unsafe.SliceData(h.data))
	root := *(*entry)(unsafe.Add(base, 16))
	if key <= root.k {
		if key < root.k || value <= root.v {
			return key, value
		}
	}
	if n > 16384 {
		siftDownTopDown(base, n, key, value)
	} else {
		siftDownBottomUp(base, n, key, value)
	}
	return root.k, root.v
}

//go:noinline
func (h *Heap) pushEmpty(key, value int64) {
	if len(h.data) <= 1 {
		h.grow()
	}
	h.n = 1
	*(*entry)(unsafe.Add(unsafe.Pointer(unsafe.SliceData(h.data)), 16)) = entry{k: key, v: value}
}

//go:noinline
func (h *Heap) grow() {
	old := h.data
	newCap := len(old) << 1
	if newCap < 64 {
		newCap = 64
	}
	next := make([]entry, newCap)
	copy(next, old[:h.n+1])
	h.data = next
}

//go:noinline
func siftUpFrom(base unsafe.Pointer, i, p int, pe entry, key, value int64) {
	for {
		*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = pe
		i = p
		p = i >> 1
		pe = *(*entry)(unsafe.Add(base, uintptr(p)<<4))
		if key >= pe.k {
			if key > pe.k || value >= pe.v {
				break
			}
		}
	}
	*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = entry{k: key, v: value}
}

//go:noinline
func siftDownBottomUp(base unsafe.Pointer, n int, k, v int64) {
	i := 1
	if n > 4096 {
		// Levels 0..8 (L1-resident): both children always exist since 1023 < 4096 < n.
		for i < 512 {
			c := i << 1
			cp := unsafe.Add(base, uintptr(c)<<4)
			lk := *(*int64)(cp)
			rk := *(*int64)(unsafe.Add(cp, 16))
			c1 := c + 1
			if lk != rk {
				if rk < lk {
					c = c1
				}
			} else if *(*int64)(unsafe.Add(cp, 24)) < *(*int64)(unsafe.Add(cp, 8)) {
				c = c1
			}
			*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = *(*entry)(unsafe.Add(base, uintptr(c)<<4))
			i = c
		}

		// Levels 9..H-3: prefetch 8*i (single 128B cache line for all 8 great-grandchildren).
		limit := n >> 3
		var pf int64
		for i <= limit {
			pf += *(*int64)(unsafe.Add(base, uintptr(i)<<7))
			c := i << 1
			cp := unsafe.Add(base, uintptr(c)<<4)
			lk := *(*int64)(cp)
			rk := *(*int64)(unsafe.Add(cp, 16))
			c1 := c + 1
			if lk != rk {
				if rk < lk {
					c = c1
				}
			} else if *(*int64)(unsafe.Add(cp, 24)) < *(*int64)(unsafe.Add(cp, 8)) {
				c = c1
			}
			*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = *(*entry)(unsafe.Add(base, uintptr(c)<<4))
			i = c
		}
		if pf == prefetchSink {
			prefetchSink = pf ^ 1
		}
	}

	// Remaining levels (or all levels when n <= 4096).
	for {
		c := i << 1
		if c >= n {
			if c == n {
				*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = *(*entry)(unsafe.Add(base, uintptr(n)<<4))
				i = n
			}
			break
		}
		cp := unsafe.Add(base, uintptr(c)<<4)
		lk := *(*int64)(cp)
		rk := *(*int64)(unsafe.Add(cp, 16))
		c1 := c + 1
		if lk != rk {
			if rk < lk {
				c = c1
			}
		} else if *(*int64)(unsafe.Add(cp, 24)) < *(*int64)(unsafe.Add(cp, 8)) {
			c = c1
		}
		*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = *(*entry)(unsafe.Add(base, uintptr(c)<<4))
		i = c
	}

	// Bounce back up from leaf hole i; sentinel at data[0] guarantees termination.
	for {
		p := i >> 1
		pe := *(*entry)(unsafe.Add(base, uintptr(p)<<4))
		if k >= pe.k {
			if k > pe.k || v >= pe.v {
				break
			}
		}
		*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = pe
		i = p
	}
	*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = entry{k: k, v: v}
}

//go:noinline
func siftDownTopDown(base unsafe.Pointer, n int, k, v int64) {
	i := 1
	// Called only when n > 16384, so both children always exist for i < 512 and i <= n>>3.
	for i < 512 {
		c := i << 1
		cp := unsafe.Add(base, uintptr(c)<<4)
		lk := *(*int64)(cp)
		rk := *(*int64)(unsafe.Add(cp, 16))
		c1 := c + 1
		if lk != rk {
			if rk < lk {
				c = c1
				lk = rk
			}
		} else if *(*int64)(unsafe.Add(cp, 24)) < *(*int64)(unsafe.Add(cp, 8)) {
			c = c1
		}
		if k <= lk {
			if k < lk || v <= *(*int64)(unsafe.Add(base, uintptr(c)<<4+8)) {
				*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = entry{k: k, v: v}
				return
			}
		}
		*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = *(*entry)(unsafe.Add(base, uintptr(c)<<4))
		i = c
	}

	limit := n >> 3
	var pf int64
	for i <= limit {
		pf += *(*int64)(unsafe.Add(base, uintptr(i)<<7))
		c := i << 1
		cp := unsafe.Add(base, uintptr(c)<<4)
		lk := *(*int64)(cp)
		rk := *(*int64)(unsafe.Add(cp, 16))
		c1 := c + 1
		if lk != rk {
			if rk < lk {
				c = c1
				lk = rk
			}
		} else if *(*int64)(unsafe.Add(cp, 24)) < *(*int64)(unsafe.Add(cp, 8)) {
			c = c1
		}
		if k <= lk {
			if k < lk || v <= *(*int64)(unsafe.Add(base, uintptr(c)<<4+8)) {
				if pf == prefetchSink {
					prefetchSink = pf ^ 1
				}
				*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = entry{k: k, v: v}
				return
			}
		}
		*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = *(*entry)(unsafe.Add(base, uintptr(c)<<4))
		i = c
	}
	if pf == prefetchSink {
		prefetchSink = pf ^ 1
	}

	for {
		c := i << 1
		if c >= n {
			if c == n {
				le := *(*entry)(unsafe.Add(base, uintptr(n)<<4))
				if le.k < k || (le.k == k && le.v < v) {
					*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = le
					i = n
				}
			}
			*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = entry{k: k, v: v}
			return
		}
		cp := unsafe.Add(base, uintptr(c)<<4)
		lk := *(*int64)(cp)
		rk := *(*int64)(unsafe.Add(cp, 16))
		c1 := c + 1
		if lk != rk {
			if rk < lk {
				c = c1
				lk = rk
			}
		} else if *(*int64)(unsafe.Add(cp, 24)) < *(*int64)(unsafe.Add(cp, 8)) {
			c = c1
		}
		if k <= lk {
			if k < lk || v <= *(*int64)(unsafe.Add(base, uintptr(c)<<4+8)) {
				*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = entry{k: k, v: v}
				return
			}
		}
		*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = *(*entry)(unsafe.Add(base, uintptr(c)<<4))
		i = c
	}
}

func copyInterleave(base, kp, vp unsafe.Pointer, lo, hi int) {
	srcOff := uintptr(lo-1) << 3
	dstOff := uintptr(lo) << 4
	count := hi - lo + 1

	for count >= 4 {
		k0 := *(*int64)(unsafe.Add(kp, srcOff))
		v0 := *(*int64)(unsafe.Add(vp, srcOff))
		k1 := *(*int64)(unsafe.Add(kp, srcOff+8))
		v1 := *(*int64)(unsafe.Add(vp, srcOff+8))
		k2 := *(*int64)(unsafe.Add(kp, srcOff+16))
		v2 := *(*int64)(unsafe.Add(vp, srcOff+16))
		k3 := *(*int64)(unsafe.Add(kp, srcOff+24))
		v3 := *(*int64)(unsafe.Add(vp, srcOff+24))

		*(*entry)(unsafe.Add(base, dstOff)) = entry{k: k0, v: v0}
		*(*entry)(unsafe.Add(base, dstOff+16)) = entry{k: k1, v: v1}
		*(*entry)(unsafe.Add(base, dstOff+32)) = entry{k: k2, v: v2}
		*(*entry)(unsafe.Add(base, dstOff+48)) = entry{k: k3, v: v3}

		srcOff += 32
		dstOff += 64
		count -= 4
	}
	for count > 0 {
		k0 := *(*int64)(unsafe.Add(kp, srcOff))
		v0 := *(*int64)(unsafe.Add(vp, srcOff))
		*(*entry)(unsafe.Add(base, dstOff)) = entry{k: k0, v: v0}
		srcOff += 8
		dstOff += 16
		count--
	}
}

func heapifyHeight1(base unsafe.Pointer, lo, hi, m int) {
	if lo > hi {
		return
	}
	if (hi << 1) == m {
		ip := unsafe.Add(base, uintptr(hi)<<4)
		cp := unsafe.Add(base, uintptr(m)<<4)
		ek := *(*int64)(ip)
		ck := *(*int64)(cp)
		if ck < ek || (ck == ek && *(*int64)(unsafe.Add(cp, 8)) < *(*int64)(unsafe.Add(ip, 8))) {
			ce := *(*entry)(cp)
			*(*entry)(cp) = *(*entry)(ip)
			*(*entry)(ip) = ce
		}
		hi--
	}
	for i := hi; i >= lo; i-- {
		c := i << 1
		cp := unsafe.Add(base, uintptr(c)<<4)
		lk := *(*int64)(cp)
		rk := *(*int64)(unsafe.Add(cp, 16))
		c1 := c + 1
		if lk != rk {
			if rk < lk {
				c = c1
				lk = rk
			}
		} else if *(*int64)(unsafe.Add(cp, 24)) < *(*int64)(unsafe.Add(cp, 8)) {
			c = c1
		}
		ip := unsafe.Add(base, uintptr(i)<<4)
		ek := *(*int64)(ip)
		if lk <= ek {
			if lk < ek || *(*int64)(unsafe.Add(base, uintptr(c)<<4+8)) < *(*int64)(unsafe.Add(ip, 8)) {
				ce := *(*entry)(unsafe.Add(base, uintptr(c)<<4))
				*(*entry)(unsafe.Add(base, uintptr(c)<<4)) = *(*entry)(ip)
				*(*entry)(ip) = ce
			}
		}
	}
}

func siftDownBuild(base unsafe.Pointer, start, m int) {
	i := start
	c := i << 1
	if c >= m {
		if c == m {
			ip := unsafe.Add(base, uintptr(i)<<4)
			cp := unsafe.Add(base, uintptr(m)<<4)
			ek := *(*int64)(ip)
			ck := *(*int64)(cp)
			if ck < ek || (ck == ek && *(*int64)(unsafe.Add(cp, 8)) < *(*int64)(unsafe.Add(ip, 8))) {
				ce := *(*entry)(cp)
				*(*entry)(cp) = *(*entry)(ip)
				*(*entry)(ip) = ce
			}
		}
		return
	}

	cp := unsafe.Add(base, uintptr(c)<<4)
	lk := *(*int64)(cp)
	rk := *(*int64)(unsafe.Add(cp, 16))
	c1 := c + 1
	if lk != rk {
		if rk < lk {
			c = c1
			lk = rk
		}
	} else if *(*int64)(unsafe.Add(cp, 24)) < *(*int64)(unsafe.Add(cp, 8)) {
		c = c1
	}
	ip := unsafe.Add(base, uintptr(i)<<4)
	e := *(*entry)(ip)
	if e.k <= lk {
		if e.k < lk || e.v <= *(*int64)(unsafe.Add(base, uintptr(c)<<4+8)) {
			return
		}
	}
	*(*entry)(ip) = *(*entry)(unsafe.Add(base, uintptr(c)<<4))
	i = c

	for {
		c = i << 1
		if c >= m {
			if c == m {
				le := *(*entry)(unsafe.Add(base, uintptr(m)<<4))
				if le.k < e.k || (le.k == e.k && le.v < e.v) {
					*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = le
					i = m
				}
			}
			*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = e
			return
		}
		cp = unsafe.Add(base, uintptr(c)<<4)
		lk = *(*int64)(cp)
		rk = *(*int64)(unsafe.Add(cp, 16))
		c1 = c + 1
		if lk != rk {
			if rk < lk {
				c = c1
				lk = rk
			}
		} else if *(*int64)(unsafe.Add(cp, 24)) < *(*int64)(unsafe.Add(cp, 8)) {
			c = c1
		}
		if e.k <= lk {
			if e.k < lk || e.v <= *(*int64)(unsafe.Add(base, uintptr(c)<<4+8)) {
				*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = e
				return
			}
		}
		*(*entry)(unsafe.Add(base, uintptr(i)<<4)) = *(*entry)(unsafe.Add(base, uintptr(c)<<4))
		i = c
	}
}
