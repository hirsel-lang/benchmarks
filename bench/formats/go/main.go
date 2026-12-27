// Writes the inputs and runs the Go side of each case.
// usage: formats make <dir> | formats <case> <dir> <rounds>
package main

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"time"

	"formats/scale"
)

func must(err error) {
	if err != nil {
		panic(err)
	}
}

func mix(x uint64) uint64 {
	x += 0x9E3779B97F4A7C15
	x = (x ^ x>>30) * 0xBF58476D1CE4E5B9
	x = (x ^ x>>27) * 0x94D049BB133111EB
	return x ^ x>>31
}

type random struct{ salt, i uint64 }

func (r *random) next() uint64 { r.i++; return mix(mix(r.salt) + r.i) }

func noise(salt uint64, n int) []byte {
	r := random{salt: salt}
	b := make([]byte, 0, n+8)
	for len(b) < n {
		b = binary.LittleEndian.AppendUint64(b, r.next())
	}
	return b[:n]
}

// Words drawn from a skewed vocabulary, which Deflate packs to roughly a third.
func text(salt uint64, n int) []byte {
	r := random{salt: salt}
	b := make([]byte, 0, n+32)
	for len(b) < n {
		x := r.next()
		word := mix(x % (1 << (1 + x>>32%12)))
		for i := uint64(0); i < 2+word%9; i++ {
			b = append(b, 'a'+byte(word>>(8+5*i)&31)%26)
		}
		b = append(b, " \n"[x>>60/15])
	}
	return b[:n]
}

func putCompact(b []byte, x uint64) []byte {
	switch {
	case x < 1<<6:
		return append(b, byte(x<<2))
	case x < 1<<14:
		return binary.LittleEndian.AppendUint16(b, uint16(x<<2|1))
	case x < 1<<30:
		return binary.LittleEndian.AppendUint32(b, uint32(x<<2|2))
	}
	raw := binary.LittleEndian.AppendUint64(nil, x)
	n := 8
	for raw[n-1] == 0 {
		n--
	}
	return append(append(b, byte(n-4)<<2|3), raw[:n]...)
}

type file struct {
	name string
	body []byte
}

func archives(dir, name string, files []file, method uint16) {
	var z, t bytes.Buffer
	zw, tw := zip.NewWriter(&z), tar.NewWriter(&t)
	for _, f := range files {
		w, err := zw.CreateHeader(&zip.FileHeader{Name: f.name, Method: method})
		must(err)
		_, err = w.Write(f.body)
		must(err)
		must(tw.WriteHeader(&tar.Header{Name: f.name, Mode: 0o644, Size: int64(len(f.body))}))
		_, err = tw.Write(f.body)
		must(err)
	}
	must(zw.Close())
	must(tw.Close())
	must(os.WriteFile(filepath.Join(dir, name+".zip"), z.Bytes(), 0o644))
	must(os.WriteFile(filepath.Join(dir, name+".tar"), t.Bytes(), 0o644))
}

func inputs(dir string) {
	var big, many []file
	for i := range 32 {
		big = append(big, file{fmt.Sprintf("data/part-%02d.txt", i), text(uint64(i), 1<<20)})
	}
	for i := range 4000 {
		many = append(many, file{fmt.Sprintf("tree/%02d/entry-%04d", i%50, i), text(uint64(i), 40+i%200)})
	}
	archives(dir, "deflate", big, zip.Deflate)
	archives(dir, "big", big, zip.Store)
	archives(dir, "many", many, zip.Store)
	must(os.WriteFile(filepath.Join(dir, "noise"), noise(7, 8<<20), 0o644))
	r := random{salt: 9}
	const n = 200000
	ints, compact, records := putCompact(nil, n), putCompact(nil, n), putCompact(nil, n)
	for i := range n {
		x := r.next()
		ints = binary.LittleEndian.AppendUint32(ints, uint32(x))
		compact = putCompact(compact, mix(x)>>(8+x%56))
		records = binary.LittleEndian.AppendUint32(records, uint32(i))
		records = putCompact(records, mix(x)>>(8+x%56))
		records = append(records, byte(x&1))
		name := noise(x, int(8+x>>8%17))
		records = append(putCompact(records, uint64(len(name))), name...)
	}
	must(os.WriteFile(filepath.Join(dir, "ints.scale"), ints, 0o644))
	must(os.WriteFile(filepath.Join(dir, "compact.scale"), compact, 0o644))
	must(os.WriteFile(filepath.Join(dir, "records.scale"), records, 0o644))
}

type visit func([]byte) uint64

func size(b []byte) uint64 { return uint64(len(b)) }

func sum(b []byte) uint64 {
	h := uint64(0)
	for _, c := range b {
		h += uint64(c)
	}
	return h
}

func drain(r io.Reader, buf []byte, f visit) uint64 {
	total := uint64(0)
	for {
		n, err := r.Read(buf)
		total += f(buf[:n])
		if err == io.EOF {
			return total
		}
		must(err)
	}
}

func readZip(data, buf []byte, f visit) uint64 {
	z, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
	must(err)
	total := uint64(0)
	for _, e := range z.File {
		r, err := e.Open()
		must(err)
		total += f([]byte(e.Name)) + drain(r, buf, f)
		must(r.Close())
	}
	return total
}

func readTar(data, buf []byte, f visit) uint64 {
	t := tar.NewReader(bytes.NewReader(data))
	total := uint64(0)
	for {
		h, err := t.Next()
		if err == io.EOF {
			return total
		}
		must(err)
		total += f([]byte(h.Name)) + drain(t, buf, f)
	}
}

type record struct {
	ID     uint32
	Amount uint64
	Live   bool
	Name   []byte
}

func decoder(data []byte) (*scale.Decoder, uint64) {
	d := scale.NewDecoder(bytes.NewReader(data))
	n, err := d.DecodeUintCompact()
	must(err)
	return d, n.Uint64()
}

func main() {
	if len(os.Args) == 3 && os.Args[1] == "make" {
		inputs(os.Args[2])
		return
	}
	name, dir := os.Args[1], os.Args[2]
	rounds, err := strconv.Atoi(os.Args[3])
	must(err)
	load := func(file string) []byte {
		b, err := os.ReadFile(filepath.Join(dir, file))
		must(err)
		return b
	}
	buf := make([]byte, 65536)
	var body func() uint64
	check := uint64(0)
	switch name {
	case "zip_deflate", "zip_big", "zip_many":
		data := load(name[4:] + ".zip")
		check = readZip(data, buf, sum)
		body = func() uint64 { return readZip(data, buf, size) }
	case "tar_big", "tar_many":
		data := load(name[4:] + ".tar")
		check = readTar(data, buf, sum)
		body = func() uint64 { return readTar(data, buf, size) }
	case "base64_encode":
		data := load("noise")
		out := make([]byte, base64.StdEncoding.EncodedLen(len(data)))
		body = func() uint64 { base64.StdEncoding.Encode(out, data); return sum(out[:64]) }
		body()
		check = sum(out)
	case "base64_decode":
		data := base64.StdEncoding.EncodeToString(load("noise"))
		out := make([]byte, base64.StdEncoding.DecodedLen(len(data)))
		body = func() uint64 {
			_, err := base64.StdEncoding.Decode(out, []byte(data))
			must(err)
			return sum(out[:64])
		}
		body()
		check = sum(out[:8<<20])
	case "hex_encode":
		data := load("noise")
		out := make([]byte, 2*len(data))
		body = func() uint64 { hex.Encode(out, data); return sum(out[:64]) }
		body()
		check = sum(out)
	case "hex_decode":
		data := []byte(hex.EncodeToString(load("noise")))
		out := make([]byte, len(data)/2)
		body = func() uint64 { _, err := hex.Decode(out, data); must(err); return sum(out[:64]) }
		body()
		check = sum(out)
	case "scale_ints":
		data := load("ints.scale")
		body = func() uint64 {
			var xs []uint32
			must(scale.NewDecoder(bytes.NewReader(data)).Decode(&xs))
			h := uint64(0)
			for _, x := range xs {
				h += uint64(x)
			}
			return h
		}
	case "scale_compact":
		data := load("compact.scale")
		body = func() uint64 {
			d, n := decoder(data)
			xs := make([]uint64, 0, n)
			for range n {
				x, err := d.DecodeUintCompact()
				must(err)
				xs = append(xs, x.Uint64())
			}
			h := uint64(0)
			for _, x := range xs {
				h += x
			}
			return h
		}
	case "scale_records":
		data := load("records.scale")
		body = func() uint64 {
			d, n := decoder(data)
			xs := make([]record, 0, n)
			for range n {
				var r record
				must(d.Decode(&r.ID))
				x, err := d.DecodeUintCompact()
				must(err)
				r.Amount = x.Uint64()
				must(d.Decode(&r.Live))
				must(d.Decode(&r.Name))
				xs = append(xs, r)
			}
			h := uint64(0)
			for _, r := range xs {
				h += uint64(r.ID) + r.Amount + uint64(len(r.Name))
				if r.Live {
					h++
				}
			}
			return h
		}
	default:
		panic("unknown case")
	}
	got := uint64(0)
	start := time.Now()
	for range rounds {
		got += body()
	}
	fmt.Printf("{\"case\":%q,\"rounds\":%d,\"ns\":%d,\"got\":\"%d\",\"check\":\"%d\"}\n", name, rounds, time.Since(start).Nanoseconds(), got, check)
}
