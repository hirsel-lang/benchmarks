package main

import (
	"errors"
	"fmt"
	"log"
	"math"
	"path/filepath"
	"time"
)

type capacity struct {
	Build              build
	Rate, FirstFailure int
	LimitMS            float64
	Points             []result
}

func percent(n, p int) int { return max(1, (n*p+50)/100) }
func (c capacity) valid() bool {
	if c.Rate < 1 || c.FirstFailure <= c.Rate || c.LimitMS < 1000 {
		return false
	}
	for _, r := range c.Points {
		if r.Rate == c.Rate && r.DurationS == 600 && r.Verified && r.Pass && len(r.Windows) == 1 && classify(r.Windows[0].phase, c.LimitMS).Pass {
			return true
		}
	}
	return false
}
func (t *testbed) search(c *capacity) error {
	path := filepath.Join(t.dir, "peak.json")
	t.limit = 1000
	ref, err := t.point("reference", 10, 30*time.Second, time.Minute, 1)
	if err != nil {
		return err
	}
	t.limit = math.Round(math.Max(1000, 10*ref.Windows[0].Latency.P50))
	c.LimitMS = t.limit
	c.Points = append(c.Points, ref)
	top := ref
	step := func(kind string, rate int, hold time.Duration) (bool, error) {
		if len(c.Points) > 35 {
			return false, errors.New("search bound reached")
		}
		if err := t.quiet(false); err != nil {
			return false, err
		}
		name := fmt.Sprintf("%02d-%s-%d", len(c.Points), kind, rate)
		r, err := t.point(name, rate, 30*time.Second, hold, 1)
		if err != nil {
			return false, err
		}
		c.Points = append(c.Points, r)
		if r.Rate >= top.Rate {
			top = r
		}
		return r.Pass, write(path, c)
	}
	rate := t.cfg.Start
	last, hi := 0, 0
	for hi == 0 {
		pass, err := step("up", rate, time.Minute)
		if err != nil {
			return err
		}
		if pass {
			last = rate
			rate = percent(rate, 150)
		} else {
			hi = rate
		}
	}
	lower := func(r int) int { return min(r-1, (r*2+1)/3) }
	for last == 0 && hi > 1 {
		rate = lower(hi)
		pass, err := step("down", rate, time.Minute)
		if err != nil {
			return err
		}
		if pass {
			last = rate
		} else {
			hi = rate
		}
	}
	for last > 0 {
		pass, err := step("confirm", last, 10*time.Minute)
		if err != nil {
			return err
		}
		if pass {
			break
		}
		hi = last
		last = lower(last)
	}
	if last == 0 {
		return errors.New("no passing 10 minute point")
	}
	for i := 0; i < 3 && hi-last > 1; i++ {
		mid := (last + hi + 1) / 2
		pass, err := step("bisect", mid, 10*time.Minute)
		if err != nil {
			return err
		}
		if pass {
			last = mid
		} else {
			hi = mid
		}
	}
	c.Rate = last
	c.FirstFailure = hi
	log.Printf("W4 held %d/s, first failure %d/s, limit %.0f ms", c.Rate, c.FirstFailure, c.LimitMS)
	if err = write(path, c); err != nil {
		return err
	}
	for i := 0; i < 10; i++ {
		w := top.Windows[0]
		if w.WorstP99 > 10000 || 100*w.OK < 99*w.Scheduled {
			break
		}
		if _, err = step("extend", max(top.Rate+1, percent(top.Rate, 125)), time.Minute); err != nil {
			return err
		}
	}
	return nil
}
