// Radix tree benchmark driver (Go). This is a port of lang/cpp/driver.cpp,
// the canonical driver; it must produce identical "checksum" and "verify"
// values for a correct radix tree. Keep the two files in step, case by case.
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
//	setup   (untimed)  build the workload keys and slices and, if needed,
//	                   the tree
//	timed   (timed)    a tight loop of tree operations; results are combined
//	                   into "checksum" (wrapping uint64 arithmetic)
//	verify  (untimed)  inspect the tree; results are hashed into "verify"
//
// The timed loops only read precomputed slices and combine what the tree
// returns; they never compute a workload value from a returned value.
//
// Keys are byte strings. All the keys of a workload live in one contiguous
// byte buffer with a slice of offsets (keyList), built in setup; the tree
// receives each key as a sub-slice of that buffer and must copy whatever it
// keeps.
//
// Go-specific: every case calls runtime.GC() after setup, immediately before
// the timed region, so that garbage left by setup and by earlier repetitions
// is not collected (and charged) inside the timed region. GC settings are
// otherwise left at their defaults.
package main

import (
	"fmt"
	"math"
	"os"
	"runtime"
	"strconv"
	"time"

	"bench/radix"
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

// valAt is the value first stored for workload key i (any int64, also
// negative).
func valAt(i uint64) int64 { return int64(mix64(i ^ 0x5DEECE66D)) }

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

// ------------------------------------------------------------ workload keys
//
// Workload key i (any uint64 i) is a path of '/'-separated segments with an
// optional decimal tail, built from the digits of i:
//
//	d0 = i % 16, r = i / 16       d0 picks the first segment
//	m  = d0 % 4                   number of further segments (0 to 3)
//	bin = d0 == 3 || d0 == 14     binary keys (2 of the 16 groups)
//	key = SEG[bin][0][d0]
//	for level = 1 .. m:  key += '/' + SEG[bin][level][r % 32];  r /= 32
//	if r > 0:            key += '/' + decimal(r)
//
// decimal(r) is r in ASCII decimal digits, most significant first, with no
// leading zeros. SEG[bin][level][d] (level 0: d < 16; levels 1-3: d < 32) is
// a segment of 2 to 8 bytes made by makeSegments() below: its first two
// "letters" are d >> 3 and d & 7, the rest are pseudo-random letters 0..25;
// text segments write letter x as the byte 'a' + x, binary segments as x / 2
// for even x and 255 - x / 2 for odd x (bytes 0x00-0x0C and 0xF3-0xFF).
//
// So keys share long prefixes at several depths (the same 16 first segments,
// the same 32 segments at each further level), vary from 2 to about 40
// bytes, and many are proper prefixes of others: the key with r == 0 ends
// where the keys of the same path with a tail begin, and the tail "/12" is a
// prefix of "/123". One key in eight is binary and starts with 0x00 or 0xFF.
//
// Distinct i give distinct keys: segments contain neither '/' nor digits,
// the two letters at the start of a segment identify its d, d0 fixes m and
// bin, and the tail (if any) gives r.
//
// No workload key contains '.', '~' or '!', and no tail is "0"; the driver
// uses this to make keys that are certainly absent.

var seg [2][4][32][]byte

func makeSegments() {
	for bin := uint64(0); bin < 2; bin++ {
		for level := uint64(0); level < 4; level++ {
			count := uint64(32)
			if level == 0 {
				count = 16
			}
			for d := uint64(0); d < count; d++ {
				r := rnd(100+level, d)
				length := 2 + r%7
				s := seg[bin][level][d][:0]
				for k := uint64(0); k < length; k++ {
					var x uint64
					switch k {
					case 0:
						x = d >> 3
					case 1:
						x = d & 7
					default:
						x = (r >> (5*k + 3)) % 26
					}
					var b byte
					if bin == 1 {
						if x%2 == 0 {
							b = byte(x / 2)
						} else {
							b = byte(255 - x/2)
						}
					} else {
						b = byte('a' + x)
					}
					s = append(s, b)
				}
				seg[bin][level][d] = s
			}
		}
	}
}

// appendDecimal appends v in decimal (no leading zeros; "0" for 0).
func appendDecimal(out []byte, v uint64) []byte {
	var digits [20]byte
	c := 0
	for {
		digits[c] = byte('0' + v%10)
		c++
		v /= 10
		if v == 0 {
			break
		}
	}
	for c > 0 {
		c--
		out = append(out, digits[c])
	}
	return out
}

// appendKey appends workload key i.
func appendKey(out []byte, i uint64) []byte {
	d0 := i % 16
	r := i / 16
	m := d0 % 4
	bin := 0
	if d0 == 3 || d0 == 14 {
		bin = 1
	}
	out = append(out, seg[bin][0][d0]...)
	for level := uint64(1); level <= m; level++ {
		out = append(out, '/')
		out = append(out, seg[bin][level][r%32]...)
		r /= 32
	}
	if r > 0 {
		out = append(out, '/')
		out = appendDecimal(out, r)
	}
	return out
}

// keyList holds many keys in one contiguous buffer: key j is
// bytes[off[j] .. off[j + 1]). Append a key's bytes to `bytes`, then call
// close().
type keyList struct {
	bytes []byte
	off   []uint64
}

func newKeyList() *keyList { return &keyList{off: []uint64{0}} }

func (kl *keyList) close()          { kl.off = append(kl.off, uint64(len(kl.bytes))) }
func (kl *keyList) count() uint64   { return uint64(len(kl.off) - 1) }
func (kl *keyList) lastLen() uint64 { return uint64(len(kl.bytes)) - kl.off[len(kl.off)-1] } // of the key being built

// at is key j, as a sub-slice of the buffer (capped, so that appending to it
// cannot overwrite the next key).
func (kl *keyList) at(j uint64) []byte {
	a, b := kl.off[j], kl.off[j+1]
	return kl.bytes[a:b:b]
}

// workloadKeys is the workload keys 0 .. count-1.
func workloadKeys(count uint64) *keyList {
	kl := newKeyList()
	for i := uint64(0); i < count; i++ {
		kl.bytes = appendKey(kl.bytes, i)
		kl.close()
	}
	return kl
}

// fill inserts keys[i] with valAt(i) for every i, in index order (untimed
// setup).
func fill(t *radix.RadixTree, keys *keyList) {
	for i := uint64(0); i < keys.count(); i++ {
		t.Insert(keys.at(i), valAt(i))
	}
}

// permutation is a pseudo-random permutation of 0 .. n-1 (Fisher-Yates
// driven by `salt`).
func permutation(n, salt uint64) []uint64 {
	p := make([]uint64, n)
	for i := uint64(0); i < n; i++ {
		p[i] = i
	}
	for i := n; i > 1; i-- {
		j := rnd(salt, i) % i
		p[i-1], p[j] = p[j], p[i-1]
	}
	return p
}

// --------------------------------------------------------------- checking

func repeatByte(b byte, count uint64) []byte {
	s := make([]byte, count)
	for i := range s {
		s[i] = b
	}
	return s
}

// checkShape: NodeCount() and Height() must be possible for a compressed
// trie of len keys: it has the root plus at most 2 * len - 1 further nodes,
// at least one node per key, and every edge consumes at least one byte of a
// key of at most 255 bytes, and at least one key below each step.
func checkShape(caseName string, n, length, nodes, height uint64) {
	lo := max(1, length)
	hi := max(1, 2*length)
	if nodes < lo || nodes > hi {
		fail(caseName, n, fmt.Sprintf(
			"node_count() = %d is impossible for a compressed trie of %d keys (it must lie between %d and %d)",
			nodes, length, lo, hi))
	}
	if height > length || height > 255 {
		fail(caseName, n, fmt.Sprintf(
			"height() = %d is impossible for a compressed trie of %d keys of at most 255 bytes",
			height, length))
	}
}

func expect(caseName string, n uint64, ok bool, what string) {
	if !ok {
		fail(caseName, n, "small tree: "+what)
	}
}

func expectShape(caseName string, n uint64, s *radix.RadixTree, length, nodes, height uint64, after string) {
	where := " after " + after
	expect(caseName, n, uint64(s.Len()) == length,
		fmt.Sprintf("len() = %d, expected %d%s", s.Len(), length, where))
	expect(caseName, n, uint64(s.NodeCount()) == nodes,
		fmt.Sprintf("node_count() = %d, expected %d%s", s.NodeCount(), nodes, where))
	expect(caseName, n, uint64(s.Height()) == height,
		fmt.Sprintf("height() = %d, expected %d%s", s.Height(), height, where))
}

var words = [7]string{"romane", "romanus", "romulus", "rubens",
	"ruber", "rubicon", "rubicundus"}

func bs(s string) []byte { return []byte(s) }

// checkSmallTree builds a small tree with known shape and takes it apart
// again: checks NodeCount() and Height() exactly against the definition in
// the specification, including the splits and merges.
func checkSmallTree(caseName string, n uint64) uint64 {
	h := foldInit
	s := radix.New()
	e := []byte{}
	out := make([]int64, 16)
	expectShape(caseName, n, s, 0, 1, 0, "new()")
	_, ok := s.Get(e)
	expect(caseName, n, !ok, "get(\"\") on an empty tree found a value")
	expect(caseName, n, s.PrefixCount(e) == 0, "prefix_count(\"\") on an empty tree")
	expect(caseName, n, s.PrefixValues(e, out[:16]) == 0,
		"prefix_values(\"\") on an empty tree")
	_, _, ok = s.LongestPrefix(bs("rom"))
	expect(caseName, n, !ok, "longest_prefix on an empty tree found a key")
	expect(caseName, n, !s.Remove(bs("rom")), "remove on an empty tree")

	for j := 0; j < 7; j++ {
		expect(caseName, n, s.Insert(bs(words[j]), int64(j)+1),
			"insert(\""+words[j]+"\") of a new key returned false")
	}
	// root, r, rom, roman, romane, romanus, romulus, rub, rube, rubens,
	// ruber, rubic, rubicon, rubicundus
	expectShape(caseName, n, s, 7, 14, 4, "inserting romane romanus romulus rubens ruber rubicon rubicundus")
	s.Insert(bs("rom"), 10) // a key at an existing branching node
	expectShape(caseName, n, s, 8, 14, 4, "inserting rom")
	s.Insert(bs("ro"), 11) // splits the edge r -> rom
	expectShape(caseName, n, s, 9, 15, 5, "inserting ro")
	expect(caseName, n, !s.Insert(bs("ro"), 12),
		"insert(\"ro\") of a present key returned true")

	ml, mv, ok := s.LongestPrefix(bs("romanesque"))
	expect(caseName, n, ok && ml == 6 && mv == 1,
		"longest_prefix(\"romanesque\") should be romane (length 6, value 1)")
	ml, mv, ok = s.LongestPrefix(bs("romb"))
	expect(caseName, n, ok && ml == 3 && mv == 10,
		"longest_prefix(\"romb\") should be rom (length 3, value 10)")
	_, _, ok = s.LongestPrefix(bs("r"))
	expect(caseName, n, !ok, "longest_prefix(\"r\") should be absent")
	expect(caseName, n, s.PrefixCount(bs("rom")) == 4, "prefix_count(\"rom\") != 4")
	expect(caseName, n, s.PrefixCount(bs("ru")) == 4, "prefix_count(\"ru\") != 4")
	expect(caseName, n, s.PrefixCount(bs("rubi")) == 2,
		"prefix_count(\"rubi\") != 2")
	expect(caseName, n, s.PrefixCount(bs("romanes")) == 0,
		"prefix_count(\"romanes\") != 0")
	expect(caseName, n, s.PrefixCount(e) == 9, "prefix_count(\"\") != 9")
	c := uint64(s.PrefixValues(bs("r"), out[:16]))
	expect(caseName, n, c == 9, "prefix_values(\"r\", limit 16) did not return 9 values")
	// ro rom romane romanus romulus rubens ruber rubicon rubicundus
	order := [9]int64{12, 10, 1, 2, 3, 4, 5, 6, 7}
	for x := 0; x < 9; x++ {
		expect(caseName, n, out[x] == order[x],
			"prefix_values(\"r\") did not return the values in key order")
	}
	c = uint64(s.PrefixValues(bs("rub"), out[:3]))
	expect(caseName, n, c == 3 && out[0] == 4 && out[1] == 5 && out[2] == 6,
		"prefix_values(\"rub\", limit 3) should be the values of rubens ruber rubicon")
	expect(caseName, n, s.PrefixValues(bs("rub"), out[:0]) == 0,
		"prefix_values with limit 0 returned values")

	expect(caseName, n, s.Remove(bs("romulus")), "remove(\"romulus\") returned false")
	expectShape(caseName, n, s, 8, 14, 5, "removing romulus")
	s.Remove(bs("rom")) // rom is left with one child: merged
	expectShape(caseName, n, s, 7, 13, 4, "removing rom")
	s.Remove(bs("ro")) // ro is left with one child: merged
	expectShape(caseName, n, s, 6, 12, 4, "removing ro")
	s.Remove(bs("ruber"))
	expectShape(caseName, n, s, 5, 10, 4, "removing ruber")
	s.Remove(bs("romane"))
	expectShape(caseName, n, s, 4, 8, 4, "removing romane")
	s.Remove(bs("romanus")) // r is left with one child: merged
	expectShape(caseName, n, s, 3, 6, 3, "removing romanus")
	expect(caseName, n, !s.Remove(bs("romanus")),
		"remove(\"romanus\") of an absent key returned true")
	expect(caseName, n, !s.Remove(bs("rub")),
		"remove(\"rub\") of a key that is only a branching point returned true")
	s.Remove(bs("rubens"))
	expectShape(caseName, n, s, 2, 4, 2, "removing rubens")
	s.Remove(bs("rubicon"))
	expectShape(caseName, n, s, 1, 2, 1, "removing rubicon")
	ml, mv, ok = s.LongestPrefix(bs("rubicundusx"))
	expect(caseName, n, ok && ml == 10 && mv == 7,
		"longest_prefix(\"rubicundusx\") should be rubicundus (length 10, value 7)")
	s.Remove(bs("rubicundus"))
	expectShape(caseName, n, s, 0, 1, 0, "removing every key")

	// The empty key lives at the root.
	expect(caseName, n, s.Insert(e, math.MinInt64), "insert(\"\") of a new key returned false")
	expectShape(caseName, n, s, 1, 1, 0, "inserting the empty key into an empty tree")
	s.Insert(bs("a"), math.MaxInt64)
	expectShape(caseName, n, s, 2, 2, 1, "inserting \"\" and \"a\"")
	ml, mv, ok = s.LongestPrefix(bs("b"))
	expect(caseName, n, ok && ml == 0 && mv == math.MinInt64,
		"longest_prefix(\"b\") should be the empty key")
	s.Remove(e)
	expectShape(caseName, n, s, 1, 2, 1, "removing the empty key from {\"\", \"a\"}")
	v, ok := s.Get(bs("a"))
	expect(caseName, n, ok && v == math.MaxInt64, "get(\"a\") lost its value")
	fold(&h, uint64(s.Len()))
	return h
}

// specialKeys are keys inserted during verification. None of them is a
// workload key.
func specialKeys() [][]byte {
	var ks [][]byte
	ks = append(ks, repeatByte(0x00, 1))
	ks = append(ks, repeatByte(0xFF, 1))
	ks = append(ks, repeatByte(0x00, 64))
	ks = append(ks, repeatByte(0x00, 255))
	ks = append(ks, repeatByte(0xFF, 255))
	var alt []byte
	for x := 0; x < 32; x++ {
		if x%2 == 0 {
			alt = append(alt, 0x00)
		} else {
			alt = append(alt, 0xFF)
		}
	}
	ks = append(ks, alt)
	ext := appendKey(nil, 0) // a workload key extended by a 0x00 byte
	ext = append(ext, 0x00)
	ks = append(ks, ext)
	one := appendKey(nil, 0) // the first byte of a workload key alone
	one = one[:1]
	ks = append(ks, one)
	return ks
}

var specialVals = [8]int64{math.MinInt64, math.MaxInt64, -1, 0, 1, math.MinInt64 + 1, 42, -42}

func foldMatch(h *uint64, length int, value int64, ok bool) {
	fold(h, b2u(ok))
	if ok {
		fold(h, uint64(length))
		fold(h, uint64(value))
	} else {
		fold(h, 0)
		fold(h, 0)
	}
}

// verifyFull hashes the observable state of the tree: its length and shape,
// every value in key order, point lookups and prefix queries; then inserts
// and removes special keys (the empty key, long runs of 0x00 and 0xFF bytes,
// extreme values) and checks that the shape returns to what it was; checks
// that the tree copies its keys; and checks a small tree of known shape. The
// tree is left with the keys it had.
func verifyFull(caseName string, n uint64, t *radix.RadixTree) uint64 {
	h := foldInit
	length := uint64(t.Len())
	fold(&h, length)
	nodes0 := uint64(t.NodeCount())
	height0 := uint64(t.Height())
	checkShape(caseName, n, length, nodes0, height0)
	fold(&h, nodes0)
	fold(&h, height0)

	// Every value, in key order.
	e := []byte{}
	all := make([]int64, length+1)
	c := uint64(t.PrefixValues(e, all))
	if c != length {
		fail(caseName, n, fmt.Sprintf(
			"prefix_values(\"\") returned %d values but len() = %d", c, length))
	}
	for x := uint64(0); x < c; x++ {
		fold(&h, uint64(all[x]))
	}
	pc := uint64(t.PrefixCount(e))
	if pc != length {
		fail(caseName, n, fmt.Sprintf("prefix_count(\"\") = %d but len() = %d", pc, length))
	}

	// Point lookups and prefix queries around workload keys.
	out := make([]int64, 4097)
	for j := uint64(0); j < 64; j++ {
		k := appendKey(nil, rnd(101, j)%(2*n))
		v, ok := t.Get(k)
		fold(&h, b2u(ok))
		if ok {
			fold(&h, uint64(v))
		} else {
			fold(&h, 0)
		}

		q := append([]byte{}, k...)
		q = append(q, '/')
		q = appendDecimal(q, rnd(102, j)%1000)
		ml, mv, mok := t.LongestPrefix(q)
		foldMatch(&h, ml, mv, mok)

		p := append([]byte{}, k...)
		p = p[:rnd(103, j)%uint64(len(k)+1)]
		cnt := uint64(t.PrefixCount(p))
		fold(&h, cnt)
		got := uint64(t.PrefixValues(p, out[:16]))
		if got != min(cnt, 16) {
			fail(caseName, n, fmt.Sprintf(
				"prefix_values with limit 16 returned %d values for a prefix with prefix_count() = %d",
				got, cnt))
		}
		for x := uint64(0); x < got; x++ {
			fold(&h, uint64(out[x]))
		}
		if cnt < 4096 {
			got = uint64(t.PrefixValues(p, out[:4097]))
			if got != cnt {
				fail(caseName, n, fmt.Sprintf(
					"prefix_values returned %d values for a prefix with prefix_count() = %d", got, cnt))
			}
			for x := uint64(0); x < got; x++ {
				fold(&h, uint64(out[x]))
			}
		}
	}

	// The empty key.
	v, ok := t.Get(e)
	fold(&h, b2u(ok))
	fold(&h, b2u(t.Insert(e, math.MinInt64)))
	fold(&h, b2u(t.Insert(e, math.MaxInt64))) // replaces the value
	v, ok = t.Get(e)
	if ok {
		fold(&h, uint64(v))
	} else {
		fold(&h, 0)
	}
	probe := appendKey(nil, n)
	probe = append(probe, '~')
	ml, mv, mok := t.LongestPrefix(probe) // at least the empty key
	foldMatch(&h, ml, mv, mok)
	ml, mv, mok = t.LongestPrefix(e)
	foldMatch(&h, ml, mv, mok)
	fold(&h, uint64(t.PrefixCount(e)))
	fold(&h, uint64(t.Len()))
	fold(&h, b2u(t.Remove(e)))
	fold(&h, b2u(t.Remove(e))) // already removed
	_, ok = t.Get(e)
	fold(&h, b2u(ok))

	// Special keys: runs of 0x00 and 0xFF up to the longest key, keys that
	// are prefixes of each other, a key that extends a workload key and a
	// one-byte key that splits an edge near the root.
	sk := specialKeys()
	for j := range sk {
		fold(&h, b2u(t.Insert(sk[j], specialVals[j])))
	}
	len1 := uint64(t.Len())
	nodes1 := uint64(t.NodeCount())
	height1 := uint64(t.Height())
	checkShape(caseName, n, len1, nodes1, height1)
	fold(&h, len1)
	fold(&h, nodes1)
	fold(&h, height1)
	for j := range sk {
		v, ok = t.Get(sk[j])
		fold(&h, b2u(ok))
		if ok {
			fold(&h, uint64(v))
		} else {
			fold(&h, 0)
		}
	}
	ml, mv, mok = t.LongestPrefix(repeatByte(0x00, 255))
	foldMatch(&h, ml, mv, mok)
	ml, mv, mok = t.LongestPrefix(repeatByte(0x00, 200))
	foldMatch(&h, ml, mv, mok)
	ml, mv, mok = t.LongestPrefix(repeatByte(0xFF, 254))
	foldMatch(&h, ml, mv, mok)
	zf := []byte{0x00, 0x01}
	ml, mv, mok = t.LongestPrefix(zf)
	foldMatch(&h, ml, mv, mok)
	z := repeatByte(0x00, 1)
	f := repeatByte(0xFF, 1)
	fold(&h, uint64(t.PrefixCount(z)))
	fold(&h, uint64(t.PrefixCount(f)))
	fold(&h, uint64(t.PrefixCount(repeatByte(0x00, 64))))
	fold(&h, uint64(t.PrefixCount(repeatByte(0x00, 65))))
	c = uint64(t.PrefixValues(z, out[:8]))
	fold(&h, c)
	for x := uint64(0); x < c; x++ {
		fold(&h, uint64(out[x]))
	}
	c = uint64(t.PrefixValues(f, out[:8]))
	fold(&h, c)
	for x := uint64(0); x < c; x++ {
		fold(&h, uint64(out[x]))
	}
	for j := range sk {
		fold(&h, b2u(t.Insert(sk[j], int64(j))))
	}
	for j := range sk {
		fold(&h, b2u(t.Remove(sk[j])))
	}
	for j := range sk {
		fold(&h, b2u(t.Remove(sk[j])))
	}
	len2 := uint64(t.Len())
	nodes2 := uint64(t.NodeCount())
	height2 := uint64(t.Height())
	if len2 != length || nodes2 != nodes0 || height2 != height0 {
		fail(caseName, n, fmt.Sprintf(
			"after inserting and removing again some keys, len() = %d, node_count() = %d, "+
				"height() = %d, but they were %d, %d, %d before (removal must merge nodes back)",
			len2, nodes2, height2, length, nodes0, height0))
	}

	// The tree must copy the keys it keeps: the caller's buffer is reused.
	buf := appendKey(nil, 1)
	buf = append(buf, '!')
	same := append([]byte{}, buf...)
	fold(&h, b2u(t.Insert(buf, 77)))
	for i := range buf {
		buf[i] = 'x'
	}
	v, ok = t.Get(same)
	if !ok || v != 77 {
		fail(caseName, n, "the tree does not keep its own copy of a key")
	}
	fold(&h, b2u(t.Remove(same)))

	fold(&h, checkSmallTree(caseName, n))
	return h
}

type result struct {
	ops, ns, checksum, verify uint64
}

// ------------------------------------------------------------------ cases

// insert: n inserts of the workload keys in random order into an empty tree,
// which splits edges as it grows.
func caseInsert(name string, n uint64) result {
	keys := workloadKeys(n)
	order := permutation(n, 1)
	vals := make([]int64, n)
	for j := uint64(0); j < n; j++ {
		vals[j] = valAt(order[j])
	}
	t := radix.New()
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < n; j++ {
		if t.Insert(keys.at(order[j]), vals[j]) {
			acc++
		}
	}
	ns := uint64(time.Since(t0))
	return result{n, ns, acc, verifyFull(name, n, t)}
}

// get_hit: n lookups of present keys, in random order.
func caseGetHit(name string, n uint64) result {
	keys := workloadKeys(n)
	t := radix.New()
	fill(t, keys)
	q := make([]uint64, n)
	for j := uint64(0); j < n; j++ {
		q[j] = rnd(3, j) % n
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < n; j++ {
		if v, ok := t.Get(keys.at(q[j])); ok {
			acc += uint64(v) + 1
		}
	}
	ns := uint64(time.Since(t0))
	return result{n, ns, acc, verifyFull(name, n, t)}
}

// get_miss: n lookups of absent keys that share long prefixes with present
// ones, on a tree of n keys. For query j, with r = rnd(4, j) and i = r % n:
//
//	(r >> 32) % 3 == 0: key i followed by "/0" (extends a present key)
//	(r >> 32) % 3 == 1: key i with its last byte replaced by '.'
//	(r >> 32) % 3 == 2: key n + i (the same path as key i, another tail)
func caseGetMiss(name string, n uint64) result {
	keys := workloadKeys(n)
	t := radix.New()
	fill(t, keys)
	q := newKeyList()
	for j := uint64(0); j < n; j++ {
		r := rnd(4, j)
		i := r % n
		kind := (r >> 32) % 3
		if kind == 0 {
			q.bytes = appendKey(q.bytes, i)
			q.bytes = append(q.bytes, '/', '0')
		} else if kind == 1 {
			q.bytes = appendKey(q.bytes, i)
			q.bytes[len(q.bytes)-1] = '.'
		} else {
			q.bytes = appendKey(q.bytes, n+i)
		}
		q.close()
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < n; j++ {
		if v, ok := t.Get(q.at(j)); ok {
			acc += uint64(v) + 1
		}
	}
	ns := uint64(time.Since(t0))
	return result{n, ns, acc, verifyFull(name, n, t)}
}

// longest_prefix: n longest-prefix queries on a tree of n keys.
// Query j, with r = rnd(5, j), is workload key r % (2n) (present or absent)
// followed by, depending on (r >> 40) % 4: nothing; three more digits
// (100 + (r >> 48) % 900); '/' and two digits (10 + (r >> 48) % 90); or the
// bytes 0x00 0xFF.
func caseLongestPrefix(name string, n uint64) result {
	keys := workloadKeys(n)
	t := radix.New()
	fill(t, keys)
	q := newKeyList()
	for j := uint64(0); j < n; j++ {
		r := rnd(5, j)
		q.bytes = appendKey(q.bytes, r%(2*n))
		ext := (r >> 40) % 4
		if ext == 1 {
			q.bytes = appendDecimal(q.bytes, 100+(r>>48)%900)
		} else if ext == 2 {
			q.bytes = append(q.bytes, '/')
			q.bytes = appendDecimal(q.bytes, 10+(r>>48)%90)
		} else if ext == 3 {
			q.bytes = append(q.bytes, 0x00, 0xFF)
		}
		q.close()
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < n; j++ {
		if ml, mv, ok := t.LongestPrefix(q.at(j)); ok {
			acc += uint64(mv) + uint64(ml)<<40
		}
	}
	ns := uint64(time.Since(t0))
	return result{n, ns, acc, verifyFull(name, n, t)}
}

// prefix_count: 4 passes of n counts on a tree of n keys. Prefix j, with
// r = rnd(6, j), is workload key r % n cut to (r >> 32) % (len + 1) bytes,
// so answers range from 1 key to the whole tree.
func casePrefixCount(name string, n uint64) result {
	const passes uint64 = 4
	keys := workloadKeys(n)
	t := radix.New()
	fill(t, keys)
	q := newKeyList()
	for j := uint64(0); j < n; j++ {
		r := rnd(6, j)
		q.bytes = appendKey(q.bytes, r%n)
		length := q.lastLen()
		q.bytes = q.bytes[:q.off[len(q.off)-1]+(r>>32)%(length+1)]
		q.close()
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for j := uint64(0); j < n; j++ {
			acc += uint64(t.PrefixCount(q.at(j)))
		}
	}
	ns := uint64(time.Since(t0))
	return result{passes * n, ns, acc, verifyFull(name, n, t)}
}

// autocomplete: 2 passes of n PrefixValues queries with limit 8 on a tree of
// n keys (the first 8 completions of a typed prefix). Prefix j, with
// r = rnd(7, j), is workload key r % n cut to 1 + (r >> 32) % len bytes.
func caseAutocomplete(name string, n uint64) result {
	const passes, limit uint64 = 2, 8
	keys := workloadKeys(n)
	t := radix.New()
	fill(t, keys)
	q := newKeyList()
	for j := uint64(0); j < n; j++ {
		r := rnd(7, j)
		q.bytes = appendKey(q.bytes, r%n)
		length := q.lastLen()
		q.bytes = q.bytes[:q.off[len(q.off)-1]+1+(r>>32)%length]
		q.close()
	}
	out := make([]int64, limit)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for j := uint64(0); j < n; j++ {
			c := uint64(t.PrefixValues(q.at(j), out))
			acc += c
			for x := uint64(0); x < c; x++ {
				acc += uint64(out[x]) ^ x
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{passes * n, ns, acc, verifyFull(name, n, t)}
}

// scan: 8 passes that read every value of large subtrees in key order with
// PrefixValues (no limit): the whole tree (prefix ""), each of the 16
// subtrees of a first segment, and each of the 384 subtrees of a first and
// second segment. A pass makes 401 calls and reads about 2.75n values.
func caseScan(name string, n uint64) result {
	const passes uint64 = 8
	keys := workloadKeys(n)
	t := radix.New()
	fill(t, keys)
	q := newKeyList()
	q.close() // the empty prefix
	for d0 := uint64(0); d0 < 16; d0++ {
		bin := 0
		if d0 == 3 || d0 == 14 {
			bin = 1
		}
		q.bytes = append(q.bytes, seg[bin][0][d0]...)
		q.close()
	}
	for d0 := uint64(0); d0 < 16; d0++ {
		bin := 0
		if d0 == 3 || d0 == 14 {
			bin = 1
		}
		if d0%4 == 0 {
			continue // keys of this group have no second segment
		}
		for d1 := 0; d1 < 32; d1++ {
			q.bytes = append(q.bytes, seg[bin][0][d0]...)
			q.bytes = append(q.bytes, '/')
			q.bytes = append(q.bytes, seg[bin][1][d1]...)
			q.close()
		}
	}
	count := q.count()
	out := make([]int64, n)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for pass := uint64(0); pass < passes; pass++ {
		for j := uint64(0); j < count; j++ {
			c := uint64(t.PrefixValues(q.at(j), out))
			acc += c
			for x := uint64(0); x < c; x++ {
				acc += uint64(out[x]) ^ x
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{passes * count, ns, acc, verifyFull(name, n, t)}
}

// remove: n removes that take all n keys out of a tree in random order,
// merging nodes all the way back to an empty tree, which must still be
// usable.
func caseRemove(name string, n uint64) result {
	keys := workloadKeys(n)
	order := permutation(n, 8)
	t := radix.New()
	fill(t, keys)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < n; j++ {
		if t.Remove(keys.at(order[j])) {
			acc++
		}
	}
	ns := uint64(time.Since(t0))

	h := verifyFull(name, n, t)
	again := min(n, 100) // an emptied tree must be usable again
	for i := uint64(0); i < again; i++ {
		fold(&h, b2u(t.Insert(keys.at(i), valAt(i))))
	}
	fold(&h, verifyFull(name, n, t))
	return result{n, ns, acc, h}
}

const (
	opGet     uint8 = 0
	opLongest uint8 = 1
	opCount   uint8 = 2
	opValues  uint8 = 3
	opInsert  uint8 = 4
	opRemove  uint8 = 5
)

// mixed: a read-heavy stream of n operations on a tree that starts with n
// keys, over a domain of the 2n workload keys 0 .. 2n-1, where op j has
// r = rnd(9, j), p = r % 100 and key k = (r >> 8) % (2n):
//
//	p < 60  Get(key k)
//	p < 70  LongestPrefix(key k + '/' + two digits 10 + (r >> 48) % 90)
//	p < 75  PrefixCount(key k without its last byte)
//	p < 80  PrefixValues(key k without its last byte, limit 4)
//	p < 90  Insert(key k, value int64(mix64(r)))
//	else    Remove(key k)
func caseMixed(name string, n uint64) result {
	const limit uint64 = 4
	domain := 2 * n
	count := n
	keys := workloadKeys(domain)
	t := radix.New()
	for i := uint64(0); i < n; i++ {
		t.Insert(keys.at(i), valAt(i))
	}
	op := make([]uint8, count)
	a := make([]uint64, count)
	b := make([]int64, count)
	q := newKeyList() // the derived keys of LongestPrefix, PrefixCount and PrefixValues
	for j := uint64(0); j < count; j++ {
		r := rnd(9, j)
		p := r % 100
		k := (r >> 8) % domain
		a[j] = k
		b[j] = 0
		if p < 60 {
			op[j] = opGet
		} else if p < 80 {
			if p < 70 {
				op[j] = opLongest
			} else if p < 75 {
				op[j] = opCount
			} else {
				op[j] = opValues
			}
			q.bytes = appendKey(q.bytes, k)
			if p < 70 {
				q.bytes = append(q.bytes, '/')
				q.bytes = appendDecimal(q.bytes, 10+(r>>48)%90)
			} else {
				q.bytes = q.bytes[:len(q.bytes)-1]
			}
			q.close()
			a[j] = q.count() - 1 // index into q
		} else if p < 90 {
			op[j] = opInsert
			b[j] = int64(mix64(r))
		} else {
			op[j] = opRemove
		}
	}
	out := make([]int64, limit)
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < count; j++ {
		switch op[j] {
		case opGet:
			if v, ok := t.Get(keys.at(a[j])); ok {
				acc += uint64(v) + 1
			}
		case opLongest:
			if ml, mv, ok := t.LongestPrefix(q.at(a[j])); ok {
				acc += uint64(mv) + uint64(ml)<<40
			}
		case opCount:
			acc += uint64(t.PrefixCount(q.at(a[j])))
		case opValues:
			c := uint64(t.PrefixValues(q.at(a[j]), out))
			acc += c
			for x := uint64(0); x < c; x++ {
				acc += uint64(out[x]) ^ x
			}
		case opInsert:
			if t.Insert(keys.at(a[j]), b[j]) {
				acc++
			}
		default:
			if t.Remove(keys.at(a[j])) {
				acc++
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{count, ns, acc, verifyFull(name, n, t)}
}

// churn: 3n inserts and removes on a small tree that stays inside the CPU
// caches. The domain is the workload keys 0 .. D-1 with D = 2 * min(n, 16384);
// the tree starts with keys 0 .. D/2 - 1. Op j, with r = rnd(10, j), works on
// key (r >> 1) % D: an insert with value int64(mix64(r)) if r is odd, else a
// remove. Inserts of absent keys split edges, removes merge nodes again.
func caseChurn(name string, n uint64) result {
	domain := 2 * min(n, 16384)
	count := 3 * n
	keys := workloadKeys(domain)
	t := radix.New()
	for i := uint64(0); i < domain/2; i++ {
		t.Insert(keys.at(i), valAt(i))
	}
	op := make([]uint8, count)
	a := make([]uint64, count)
	b := make([]int64, count)
	for j := uint64(0); j < count; j++ {
		r := rnd(10, j)
		a[j] = (r >> 1) % domain
		if r&1 != 0 {
			op[j] = opInsert
			b[j] = int64(mix64(r))
		} else {
			op[j] = opRemove
			b[j] = 0
		}
	}
	var acc uint64
	runtime.GC()
	t0 := time.Now()
	for j := uint64(0); j < count; j++ {
		if op[j] == opInsert {
			if t.Insert(keys.at(a[j]), b[j]) {
				acc++
			}
		} else {
			if t.Remove(keys.at(a[j])) {
				acc++
			}
		}
	}
	ns := uint64(time.Since(t0))
	return result{count, ns, acc, verifyFull(name, n, t)}
}

// ------------------------------------------------------------------- main

var cases = []string{
	"insert", "get_hit", "get_miss", "longest_prefix", "prefix_count",
	"autocomplete", "scan", "remove", "mixed", "churn",
}

func runCase(name string, n uint64) result {
	switch name {
	case "insert":
		return caseInsert(name, n)
	case "get_hit":
		return caseGetHit(name, n)
	case "get_miss":
		return caseGetMiss(name, n)
	case "longest_prefix":
		return caseLongestPrefix(name, n)
	case "prefix_count":
		return casePrefixCount(name, n)
	case "autocomplete":
		return caseAutocomplete(name, n)
	case "scan":
		return caseScan(name, n)
	case "remove":
		return caseRemove(name, n)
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
	makeSegments()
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
