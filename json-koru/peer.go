package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"runtime"
	"time"
)

type PartialMeta struct {
	Name    string `json:"name"`
	Version uint64 `json:"version"`
}
type Partial struct {
	Meta PartialMeta `json:"meta"`
}
type UserMeta struct {
	K    uint64 `json:"k"`
	Note string `json:"note"`
}
type User struct {
	ID     uint64   `json:"id"`
	Name   string   `json:"name"`
	Email  string   `json:"email"`
	Score  float64  `json:"score"`
	Active bool     `json:"active"`
	Tags   []string `json:"tags"`
	Meta   UserMeta `json:"meta"`
}
type FullMeta struct {
	Title   string `json:"title"`
	Version uint64 `json:"version"`
}
type Full struct {
	Items []User   `json:"items"`
	Meta  FullMeta `json:"meta"`
}

func mix(h, x uint64) uint64 { return (h ^ x) * 16777619 & 4294967295 }
func word(h uint64, s string) uint64 {
	h = mix(h, uint64(len(s)))
	for i := 0; i < len(s); i++ {
		h = mix(h, uint64(s[i]))
	}
	return h
}
func digest(v any) uint64 {
	switch x := v.(type) {
	case nil:
		return 1
	case bool:
		if x {
			return 3
		}
		return 2
	case json.Number:
		return word(4, x.String())
	case string:
		return word(5, x)
	case []any:
		h := uint64(6)
		for _, it := range x {
			h = mix(h, digest(it))
		}
		return mix(h, 7)
	case map[string]any:
		h := uint64(8)
		for k, it := range x {
			h += mix(word(9, k), digest(it))
		}
		return mix(h, uint64(len(x)))
	case json.Delim:
		switch x {
		case '[':
			return 6
		case ']':
			return 7
		case '{':
			return 8
		case '}':
			return 9
		}
	}
	panic("unhandled JSON value")
}
func require(ok bool) {
	if !ok {
		fmt.Fprintln(os.Stderr, "invalid input")
		os.Exit(1)
	}
}
func run(mode string, data []byte) (int64, uint64, uint64) {
	t := time.Now()
	switch mode {
	case "recognize":
		require(json.Valid(data))
		ns := time.Since(t).Nanoseconds()
		return ns, uint64(len(bytes.TrimSpace(data))), uint64(len(bytes.TrimRight(data, " \t\r\n")))
	case "tokens":
		d := json.NewDecoder(bytes.NewReader(data))
		d.UseNumber()
		h := uint64(2166136261)
		n, depth := uint64(0), 0
		for {
			tok, err := d.Token()
			if err == io.EOF {
				break
			}
			require(err == nil && (depth > 0 || n == 0))
			if b, ok := tok.(json.Delim); ok {
				if b == '[' || b == '{' {
					depth++
				} else {
					depth--
				}
			}
			h = mix(h, digest(tok))
			n++
		}
		require(n > 0 && depth == 0)
		return time.Since(t).Nanoseconds(), h, n
	case "dom":
		d := json.NewDecoder(bytes.NewReader(data))
		d.UseNumber()
		var tree any
		require(d.Decode(&tree) == nil && len(bytes.TrimSpace(data[d.InputOffset():])) == 0)
		ns := time.Since(t).Nanoseconds()
		return ns, digest(tree), uint64(len(data))
	case "partial":
		var doc Partial
		require(json.Unmarshal(data, &doc) == nil)
		ns := time.Since(t).Nanoseconds()
		return ns, uint64(len(doc.Meta.Name)) + doc.Meta.Version, mix(word(1, doc.Meta.Name), doc.Meta.Version)
	case "full":
		var doc Full
		require(json.Unmarshal(data, &doc) == nil)
		ns := time.Since(t).Nanoseconds()
		sum := uint64(len(doc.Meta.Title)) + doc.Meta.Version
		h := mix(word(1, doc.Meta.Title), doc.Meta.Version)
		for _, it := range doc.Items {
			sum += it.ID + uint64(len(it.Name)+len(it.Email)+len(it.Tags)+len(it.Meta.Note)) + it.Meta.K
			h = word(word(mix(h, it.ID), it.Name), it.Email)
			bits := math.Float64bits(it.Score)
			h = mix(mix(h, bits), bits>>32)
			if it.Active {
				h = mix(h, 1)
			} else {
				h = mix(h, 0)
			}
			h = mix(h, uint64(len(it.Tags)))
			for _, tag := range it.Tags {
				h = word(h, tag)
			}
			h = word(mix(h, it.Meta.K), it.Meta.Note)
		}
		return ns, sum, h
	}
	panic("unknown mode")
}
func main() {
	runtime.GOMAXPROCS(1)
	require(len(os.Args) >= 3)
	mode := os.Args[1]
	data, err := os.ReadFile(os.Args[2])
	if err != nil {
		panic(err)
	}
	if len(os.Args) == 4 && os.Args[3] == "check" {
		_, sum, h := run(mode, data)
		fmt.Printf("%s %d %d %d\n", mode, len(data), sum, h)
		return
	}
	passes, checksum, detail := 0, uint64(0), uint64(0)
	var parseNS int64
	start := time.Now()
	for ; passes < 128; passes++ {
		ns, sum, h := run(mode, data)
		parseNS += ns
		checksum += sum
		detail += h
	}
	batch := time.Since(start).Nanoseconds()
	fmt.Printf("{\"mode\":\"%s\",\"input_bytes\":%d,\"passes\":%d,\"work\":%d,\"checksum\":%d,\"detail\":%d,\"parse_ns\":%d,\"batch_ns\":%d,\"other_ns\":%d}\n", mode, len(data), passes, passes*len(data), checksum, detail, parseNS, batch, batch-parseNS)
}
