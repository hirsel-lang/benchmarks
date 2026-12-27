package main

import (
	"fmt"
	"os"
	"strconv"
	"time"
)

//go:noinline
func kernel(x, rounds uint64) uint64 {
	for range rounds {
		x ^= x << 13
		x ^= x >> 7
		x ^= x << 17
	}
	return x
}

type answer struct {
	id, value, stage uint64
}

func leaf(id, grain uint64) answer { return answer{id, kernel(id, grain), 1} }

func grainJob[T any](work func() T) chan T {
	done := make(chan T, 1)
	go func() { done <- work() }()
	return done
}

func gather(jobs []chan []answer) []answer {
	var rows []answer
	for i := len(jobs) - 1; i >= 0; i-- {
		rows = append(rows, (<-jobs[i])...)
	}
	return rows
}

func grainIndependent(lanes, waves, grain uint64) []answer {
	rows := make([]answer, 0, lanes*waves)
	for wave := range waves {
		jobs := make([]chan answer, 0, lanes)
		for lane := range lanes {
			jobs = append(jobs, grainJob(func() answer { return leaf(wave*lanes+lane+1, grain) }))
		}
		for i := len(jobs) - 1; i >= 0; i-- {
			rows = append(rows, <-jobs[i])
		}
	}
	return rows
}

func grainStage(input <-chan answer, output chan<- answer, count, grain, first, stride, depth uint64) <-chan struct{} {
	done := make(chan struct{})
	go func() {
		defer close(done)
		for i := range count {
			row := <-input
			if row.id != first+i*stride || row.stage != depth {
				panic("wrong stage, sequence or destination")
			}
			output <- answer{row.id, kernel(row.value, grain), depth + 1}
		}
	}()
	return done
}

func grainPair(start, count, grain uint64) []answer {
	request, reply := make(chan answer, 1), make(chan answer, 1)
	done := grainStage(request, reply, count, grain, start, 1, 0)
	rows := make([]answer, 0, count)
	for i := range count {
		request <- answer{start + i, start + i, 0}
		row := <-reply
		if row.id != start+i {
			panic("wrong reply")
		}
		rows = append(rows, row)
	}
	<-done
	return rows
}

func grainChain(start, count, grain uint64) []answer {
	rows := make([]answer, 0, count)
	for i := range count {
		rows = append(rows, <-grainJob(func() answer { return leaf(start+i, grain) }))
	}
	return rows
}

func grainLanes(count, grain uint64, work func(uint64, uint64, uint64) []answer) []answer {
	jobs := make([]chan []answer, 0, lanes)
	for lane := uint64(0); lane < lanes; lane++ {
		jobs = append(jobs, grainJob(func() []answer { return work(lane*count+1, count, grain) }))
	}
	return gather(jobs)
}

func grainCollect(input <-chan answer, count, sources uint64, striped bool, jobs []<-chan struct{}) []answer {
	next := make([]uint64, sources)
	rows := make([]answer, 0, count*sources)
	for range count * sources {
		row := <-input
		index := row.id - 1
		lane, seq := index/count, index%count
		if striped {
			lane, seq = index%sources, index/sources
		}
		if seq != next[lane] {
			panic("sender FIFO")
		}
		next[lane]++
		rows = append(rows, row)
	}
	for i := len(jobs) - 1; i >= 0; i-- {
		<-jobs[i]
	}
	return rows
}

func grainFanIn(count, grain uint64) []answer {
	output := make(chan answer, queue)
	jobs := make([]<-chan struct{}, 0, lanes)
	for lane := uint64(0); lane < lanes; lane++ {
		done := make(chan struct{})
		jobs = append(jobs, done)
		go func() {
			defer close(done)
			for i := range count {
				output <- leaf(lane*count+i+1, grain)
			}
		}()
	}
	return grainCollect(output, count, lanes, false, jobs)
}

func grainFanOut(count, grain uint64) []answer {
	output := make(chan answer, queue)
	jobs := make([]<-chan struct{}, 0, lanes+1)
	inputs := make([]chan answer, lanes)
	for lane := range inputs {
		inputs[lane] = make(chan answer, queue)
		jobs = append(jobs, grainStage(inputs[lane], output, count, grain, uint64(lane)+1, lanes, 0))
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		for i := range count {
			for lane, input := range inputs {
				id := i*lanes + uint64(lane) + 1
				input <- answer{id, id, 0}
			}
		}
	}()
	return grainCollect(output, count, lanes, true, append(jobs, done))
}

func grainPipeline(count, grain uint64) []answer {
	sender := make(chan answer, queue)
	input := sender
	jobs := make([]<-chan struct{}, 0, 9)
	for stage := range 8 {
		output := make(chan answer, queue)
		jobs = append(jobs, grainStage(input, output, count, grain, 1, 1, uint64(stage)))
		input = output
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		for i := range count {
			sender <- answer{i + 1, i + 1, 0}
		}
	}()
	return grainCollect(input, count, 1, false, append(jobs, done))
}

func grainTree(start, leaves, grain uint64) []answer {
	if leaves == 1 {
		return []answer{leaf(start, grain)}
	}
	half := leaves / 2
	a := grainJob(func() []answer { return grainTree(start, half, grain) })
	b := grainJob(func() []answer { return grainTree(start+half, half, grain) })
	left, right := <-a, <-b
	if uint64(len(left)) != half || uint64(len(right)) != half {
		panic("tree coverage")
	}
	return append(left, right...)
}

func grainForest(waves, grain uint64) []answer {
	rows := make([]answer, 0, waves*64)
	for wave := range waves {
		rows = append(rows, grainTree(wave*64+1, 64, grain)...)
	}
	return rows
}

func grainHub(count, grain uint64) []answer {
	request := make(chan int, 1)
	release := make(chan struct{}, 1)
	replies := make([]chan struct{}, lanes)
	jobs := make([]chan []answer, 0, lanes)
	for lane := range replies {
		grant := make(chan struct{}, 1)
		replies[lane] = grant
		jobs = append(jobs, grainJob(func() []answer {
			rows := make([]answer, 0, count)
			for i := range count {
				value := leaf(uint64(lane)*count+i+1, grain)
				request <- lane
				<-grant
				rows = append(rows, value)
				release <- struct{}{}
			}
			return rows
		}))
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		for range lanes * count {
			replies[<-request] <- struct{}{}
			<-release
		}
	}()
	sum := gather(jobs)
	<-done
	return sum
}

func grainTimers(count, grain, hot uint64) []answer {
	type wake struct {
		row answer
		ns  uint64
	}
	type hotResult struct {
		rows []answer
		ns   uint64
	}
	var hotJob chan hotResult
	if hot != 0 {
		hotJob = make(chan hotResult, 1)
		go func() {
			start := time.Now()
			sum := grainPair(count+1, hot, grain)
			hotJob <- hotResult{sum, uint64(time.Since(start).Nanoseconds())}
		}()
	}
	jobs := make([]chan wake, 0, count)
	for i := range count {
		done := make(chan wake, 1)
		jobs = append(jobs, done)
		go func() {
			deadline := time.Now().Add(time.Duration(2000+i) * time.Microsecond)
			time.Sleep(time.Until(deadline))
			lag := max(0, time.Since(deadline).Nanoseconds())
			rounds := grain
			if hot != 0 {
				rounds = 0
			}
			done <- wake{leaf(i+1, rounds), uint64(lag)}
		}()
	}
	rows := make([]answer, 0, count+hot)
	var lag, worst uint64
	for i := len(jobs) - 1; i >= 0; i-- {
		result := <-jobs[i]
		rows = append(rows, result.row)
		lag += result.ns
		worst = max(worst, result.ns)
	}
	if hotJob != nil {
		result := <-hotJob
		rows = append(rows, result.rows...)
		fmt.Fprintf(os.Stderr, "hot-ns=%d\n", result.ns)
	}
	fmt.Fprintf(os.Stderr, "wake-mean-ns=%d\nwake-max-ns=%d\n", lag/count, worst)
	return rows
}

func runGrain(name string, count, grain uint64) (uint64, []answer) {
	switch name {
	case "independent16":
		return 16 * count, grainIndependent(16, count, grain)
	case "independent256", "idle_burst":
		return 256 * count, grainIndependent(256, count, grain)
	case "coarse":
		return count * lanes, grainLanes(count, grain, func(start, count, grain uint64) []answer {
			rows := make([]answer, 0, count)
			for i := range count {
				rows = append(rows, leaf(start+i, grain))
			}
			return rows
		})
	case "pairs":
		return lanes * count, grainLanes(count, grain, grainPair)
	case "single_pair":
		return count, grainPair(1, count, grain)
	case "fanin":
		return lanes * count, grainFanIn(count, grain)
	case "fanout":
		return lanes * count, grainFanOut(count, grain)
	case "pipeline":
		return count, grainPipeline(count, grain)
	case "grain_spawn_join":
		return count, grainChain(1, count, grain)
	case "grain_spawn_chain":
		return lanes * count, grainLanes(count, grain, grainChain)
	case "spawn_tree":
		return count * 64, grainForest(count, grain)
	case "channel_hub":
		return lanes * count, grainHub(count, grain)
	case "skewed_burst", "balanced", "donors", "shifted":
		return count, burst(name, count, grain)
	case "timer_compute", "busy_burst":
		size := count
		if name == "busy_burst" {
			size *= 256
		}
		hog := grainJob(func() []answer {
			rows := make([]answer, 256)
			for i := range rows {
				rows[i] = leaf(size+1+uint64(i), 64000)
			}
			return rows
		})
		var rows []answer
		if name == "busy_burst" {
			rows = grainIndependent(256, count, grain)
		} else {
			rows = grainTimers(count, grain, 0)
		}
		return size + 256, append(rows, (<-hog)...)
	case "skew":
		return 1000 + count, grainTimers(1000, grain, count)
	case "timers":
		return count, grainTimers(count, grain, 0)
	case "calibrate", "serial":
		rows := make([]answer, 0, count)
		for i := range count {
			rows = append(rows, leaf(i+1, grain))
		}
		return count, rows
	default:
		panic("unknown grain workload")
	}
}

func validate(name string, rows []answer, expected, grain uint64) (uint64, bool) {
	if expected == 0 || uint64(len(rows)) != expected {
		return 0, false
	}
	seen := make([]bool, expected)
	var sum uint64
	stages := uint64(1)
	if name == "pipeline" {
		stages = 8
	}
	for _, r := range rows {
		if r.id == 0 || r.id > expected || seen[r.id-1] || r.stage != stages {
			return 0, false
		}
		seen[r.id-1] = true
		rounds := grain * stages
		if name == "skew" && r.id <= 1000 {
			rounds = 0
		}
		if (name == "timer_compute" || name == "busy_burst") && r.id > expected-256 {
			rounds = 64000
		}
		if r.value != kernel(r.id, rounds) {
			return 0, false
		}
		sum += r.value
	}
	return sum, true
}

func measureGrain(name string, count uint64, arg string, evidence bool) {
	grain, err := strconv.ParseUint(arg, 10, 64)
	if err != nil || count == 0 {
		panic("invalid work")
	}
	if name == "id_negative" {
		rows := grainIndependent(16, 1, 0)
		if sum, ok := validate(name, rows, 16, 0); !ok || sum != 136 {
			panic("valid wave rejected")
		}
		var total uint64
		for i, r := range rows {
			if r.id == 1 {
				rows[i] = leaf(2, 0)
			}
			if r.id == 4 {
				rows[i] = leaf(3, 0)
			}
			total += rows[i].value
		}
		if _, ok := validate(name, rows, 16, 0); ok || total != 136 {
			panic("duplicate accepted")
		}
		fmt.Println("duplicate rejected")
		return
	}
	if name == "idle_burst" || name == "busy_burst" {
		if sum, ok := validate("independent16", grainIndependent(16, 1, 0), 16, 0); !ok || sum != 136 {
			panic("warmup")
		}
		time.Sleep(20 * time.Millisecond)
	}
	started := time.Now()
	if name == "matrix" || name == "matrix_negative" || name == "stream" || name == "chase" {
		var sum uint64
		total := count
		if name == "matrix" || name == "matrix_negative" {
			sum = matrix(count, name == "matrix_negative")
		} else {
			sum = memoryWork(count, grain, name == "chase")
			total *= grain * lanes
		}
		fmt.Fprintf(os.Stderr, "kernel-ns=%d\n", time.Since(started).Nanoseconds())
		fmt.Println(total, sum)
		return
	}
	completed, rows := runGrain(name, count, grain)
	elapsed := time.Since(started).Nanoseconds()
	sum, ok := validate(name, rows, completed, grain)
	if !ok {
		panic("invalid completion set")
	}
	fmt.Fprintf(os.Stderr, "kernel-ns=%d\n", elapsed)
	if evidence {
		for _, row := range rows {
			fmt.Println(row.id, row.value, row.stage)
		}
	}
	fmt.Println(completed, sum)
}

func burst(name string, n, grain uint64) []answer {
	donors := uint64(1)
	if name == "balanced" {
		donors = lanes
	} else if name == "donors" {
		donors = 4
	}
	owner := func(i uint64) uint64 {
		shift := uint64(0)
		if name == "shifted" && i >= n/2 {
			shift = 1
		}
		return (i%donors + shift) % lanes
	}
	type source struct {
		rows        []answer
		first, last int64
	}
	jobs := make([]chan source, lanes)
	for lane := range jobs {
		epoch := time.Now()
		jobs[lane] = grainJob(func() source {
			first := time.Since(epoch).Nanoseconds()
			var pending []chan answer
			for i := range n {
				if owner(i) == uint64(lane) {
					pending = append(pending, grainJob(func() answer { return leaf(i+1, grain) }))
				}
			}
			rows := make([]answer, 0, len(pending))
			for i := len(pending) - 1; i >= 0; i-- {
				rows = append(rows, <-pending[i])
			}
			return source{rows, first, time.Since(epoch).Nanoseconds()}
		})
	}
	rows := make([]answer, 0, n)
	for lane := lanes - 1; lane >= 0; lane-- {
		part := <-jobs[lane]
		expected := 0
		for i := range n {
			if owner(i) == uint64(lane) {
				expected++
			}
		}
		if len(part.rows) != expected {
			panic("source count")
		}
		for _, r := range part.rows {
			if owner(r.id-1) != uint64(lane) {
				panic("wrong source")
			}
		}
		fmt.Fprintf(os.Stderr, "source=%d %d %d %d\n", lane, expected, part.first, part.last)
		rows = append(rows, part.rows...)
	}
	return rows
}

func memoryWork(words, passes uint64, chase bool) uint64 {
	if words < 2 || words&(words-1) != 0 || passes == 0 {
		panic("invalid memory shape")
	}
	jobs := make([]chan uint64, lanes)
	for lane := range jobs {
		jobs[lane] = grainJob(func() uint64 {
			data := make([]uint64, words)
			mask := words - 1
			for i := range words {
				data[i] = (i*5 + uint64(lane)*2 + 1) & mask
			}
			var sum, pos uint64
			for i := range words * passes {
				index := i & mask
				if chase {
					index = pos
				}
				pos = data[index]
				sum += pos
			}
			return sum
		})
	}
	var total uint64
	for i := lanes - 1; i >= 0; i-- {
		part := <-jobs[i]
		if part != words/2*(words-1)*passes {
			panic("memory sum")
		}
		total += part
	}
	return total
}

func matrix(rounds uint64, negative bool) uint64 {
	const n = 256
	const block = 16
	a := make([]float64, n*n)
	for i := range n {
		for j := range n {
			a[i*n+j] = float64(i*i-j*j) / 65536
		}
	}
	var cells uint64
	for range rounds {
		cols := make([]float64, n*n)
		for j := range n {
			for i := range n {
				cols[j*n+i] = a[i*n+j]
			}
		}
		jobs := make([]chan []float64, lanes)
		for b := range jobs {
			left := append([]float64(nil), a[b*block*n:(b+1)*block*n]...)
			columns := append([]float64(nil), cols...)
			jobs[b] = grainJob(func() []float64 {
				result := make([]float64, block*n)
				for i := range block {
					for j := range n {
						var sum float64
						for k := range n {
							sum += left[i*n+k] * columns[j*n+k]
						}
						result[i*n+j] = sum
					}
				}
				return result
			})
		}
		for b := lanes - 1; b >= 0; b-- {
			part := <-jobs[b]
			valid := func() bool {
				var second, fourth float64
				for k := range n {
					second += float64(k * k)
					fourth += float64(k * k * k * k)
				}
				for p, v := range part {
					i, j := b*block+p/n, p%n
					x, y := float64(i*i), float64(j*j)
					if v != ((x+y)*second-fourth-256*x*y)/4294967296 {
						return false
					}
				}
				return len(part) == block*n
			}
			if !valid() {
				panic("bad matrix tile")
			}
			if negative && b == 0 {
				part[1]++
				if valid() {
					panic("corruption accepted")
				}
			}
			cells += block * n
		}
	}
	return cells
}
