package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"slices"
)

const steps = 50_000_000
const modulus = 1 << 31

func emit(answer, work uint64) {
	fmt.Printf("{\"answer\":%d,\"work\":%d}\n", answer, work)
}

func next(x uint64) uint64 {
	return (x*1103515245 + 12345) % modulus
}

func tail() {
	state := uint64(42)
	for i := 0; i < steps; i++ {
		state = next(state)
	}
	emit(state, steps)
}

func jump() {
	state, a, b := uint64(42), uint64(1103515245), uint64(12345)
	var rounds uint64
	for remaining := steps; remaining > 0; remaining /= 2 {
		if remaining%2 == 1 {
			state = (a*state + b) % modulus
		}
		b = ((a + 1) * b) % modulus
		a = (a * a) % modulus
		rounds++
	}
	emit(state, rounds)
}

func vector(hoisted bool) {
	const passes = 500
	values := make([]uint64, 1_000_000)
	for i := range values {
		values[i] = (uint64(i)*17 + 3) % 997
	}
	work := uint64(len(values))
	reductions := passes
	if hoisted {
		reductions = 1
	}
	var total uint64
	for pass := 0; pass < reductions; pass++ {
		var sum uint64
		for _, value := range values {
			sum += value
		}
		total += sum
		work += uint64(len(values))
	}
	if hoisted {
		total *= passes
	}
	emit(total, work)
}

func collatz() {
	var total, starts uint64
	for start := uint64(1); start <= 1_000_000; start++ {
		var count uint64
		for n := start; n != 1; count++ {
			if n%2 == 0 {
				n /= 2
			} else {
				n = 3*n + 1
			}
		}
		total += count
		starts++
	}
	emit(total, starts)
}

func mandelbrot() {
	var total, pixels uint64
	for y := 0; y < 2000; y++ {
		ci := float64(y)*.001 - 1.0
		for x := 0; x < 2000; x++ {
			cr := float64(x)*.001 - 1.5
			var zr, zi float64
			var it uint64
			for it < 200 {
				rr, ii := zr*zr, zi*zi
				if rr+ii > 4 {
					break
				}
				ri := zr * zi
				zi = ri + ri + ci
				zr = rr - ii + cr
				it++
			}
			total += it
			pixels++
		}
	}
	emit(total, pixels)
}

func sortCase() {
	values := make([]uint64, 2_000_000)
	state := uint64(42)
	for i := range values {
		state = next(state)
		values[i] = state
	}
	slices.Sort(values)
	var checksum uint64
	for i, x := range values {
		if i > 0 && values[i-1] > x {
			fail("out of order")
		}
		checksum = (checksum*31 + x) % modulus
	}
	emit(checksum, uint64(len(values)))
}

// Reproduce the upstream prepare.sh byte stream during untimed setup.
func prepare() {
	w := bufio.NewWriter(os.Stdout)
	w.WriteByte('[')
	for i := 0; i < 100_000; i++ {
		if i > 0 {
			w.WriteByte(',')
		}
		fmt.Fprintf(w, "{\"id\":%d,\"name\":\"user_%06d\",\"score\":%d,\"active\":%t,\"tags\":[\"a\",\"b\"]}", i, i, i*37%10000, i%2 == 0)
	}
	w.WriteByte(']')
	if err := w.Flush(); err != nil {
		fail(err)
	}
}

func jsonCount(path string) {
	data, err := os.ReadFile(path)
	if err != nil {
		fail(err)
	}
	var doc any
	if json.Unmarshal(data, &doc) != nil {
		fail("invalid JSON")
	}
	items, ok := doc.([]any)
	if !ok {
		fail("invalid array")
	}
	emit(uint64(len(items)), uint64(len(data)))
}

func fail(err any) {
	fmt.Fprintln(os.Stderr, err)
	os.Exit(1)
}

func main() {
	if len(os.Args) < 2 {
		fail("case")
	}
	switch os.Args[1] {
	case "prepare":
		prepare()
	case "tail-lcg":
		tail()
	case "jump-lcg":
		jump()
	case "vector-sum":
		vector(false)
	case "hoisted-vector-sum":
		vector(true)
	case "json-count":
		if len(os.Args) != 3 {
			fail("path")
		}
		jsonCount(os.Args[2])
	case "mandelbrot":
		mandelbrot()
	case "collatz":
		collatz()
	case "sort":
		sortCase()
	default:
		fail("case")
	}
}
