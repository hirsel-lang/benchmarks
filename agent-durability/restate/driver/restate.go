package main

// Local control for short probes only. The server, services and load
// generator all come from the upstream benchmark or its pinned image.
import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

type peerFiles struct{ Node, Server, App, Bench string }

func peerRequest(dir, file, url, body string) ([]byte, error) {
	method := "GET"
	if body != "" {
		method = "POST"
	}
	req, err := http.NewRequest(method, "http://127.0.0.1:"+url, strings.NewReader(body))
	if err != nil {
		return nil, err
	}
	if body != "" {
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Accept", "application/json")
	}
	client := http.Client{Timeout: 10 * time.Second}
	resp, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	if err != nil {
		return nil, err
	}
	if err = os.WriteFile(filepath.Join(dir, file), data, 0600); err != nil {
		return nil, err
	}
	if resp.StatusCode/100 != 2 {
		return nil, fmt.Errorf("%s %s: %s (see %s)", method, url, resp.Status, file)
	}
	return data, nil
}

// Each primary aggregates the entire cluster on its own metrics port.
func stepCounter(metrics []byte) (int64, error) {
	var count int64
	found := false
	for _, line := range strings.Split(string(metrics), "\n") {
		if !strings.HasPrefix(line, "bench_step_executions_total{") {
			continue
		}
		_, raw, ok := strings.Cut(strings.TrimSpace(line), "} ")
		if !ok || found {
			return 0, errors.New("ambiguous step counter")
		}
		n, err := strconv.ParseInt(raw, 10, 64)
		if err != nil || n < 0 {
			return 0, errors.New("invalid step counter")
		}
		found, count = true, n
	}
	if !found {
		return 0, errors.New("missing step counter")
	}
	return count, nil
}

func appCounters(dir, phase string) ([2]int64, error) {
	var counters [2]int64
	for i, port := range []string{"9464", "9465"} {
		data, err := peerRequest(dir, port+"-"+phase, port+"/metrics", "")
		if err != nil {
			return counters, err
		}
		counters[i], err = stepCounter(data)
		if err != nil {
			return counters, err
		}
	}
	return counters, nil
}

func scoreRestate(dir, point string, r result, successes int64, n int) (result, error) {
	counters, err := appCounters(dir, "final")
	if err != nil {
		return r, err
	}
	r.StepCounts = counters[:]
	r.Verified = counters[0] == 0 && counters[1] == successes*width*depth && len(r.Windows) == n
	r.Pass = r.Pass && r.Verified
	if err = write(filepath.Join(point, "evaluation.json"), r); err != nil {
		return r, err
	}
	if !r.Verified || r.Client.Saturated {
		return r, fmt.Errorf("invalid Restate probe: step counters %v, successes %d, saturated %t", counters, successes, r.Client.Saturated)
	}
	return r, nil
}

// Only stop a process launched by this run, with its original executable.
// Node's cluster primary forwards SIGTERM to its workers.
func stopPeer(cmd *exec.Cmd) error {
	pid := strconv.Itoa(cmd.Process.Pid)
	name, err := exec.Command("ps", "-o", "comm=", "-p", pid).Output()
	if err != nil {
		return errors.Join(err, cmd.Wait())
	}
	exe, err := os.Readlink("/proc/" + pid + "/exe")
	expected, resolveErr := filepath.EvalSymlinks(cmd.Path)
	comm := strings.TrimSpace(string(name))
	if err != nil || resolveErr != nil || exe != expected || !(comm == filepath.Base(cmd.Path) || comm == "node-MainThread" && filepath.Base(cmd.Path) == "node") {
		return fmt.Errorf("unexpected process %s (%s), refusing to stop", pid, comm)
	}
	if err = cmd.Process.Signal(syscall.SIGTERM); err != nil {
		return err
	}
	return cmd.Wait()
}

func syncedLog(config []byte) bool {
	return bytes.Count(config, []byte("\nrocksdb-disable-wal-fsync = false\n")) == 2 &&
		bytes.Contains(config, []byte("\ndefault-replication = 1\n")) &&
		bytes.Contains(config, []byte("\nrocksdb-disable-wal = false\n")) &&
		bytes.Contains(config, []byte("\ndefault-provider = \"replicated\"\n"))
}

func probeRestate(cfg settings, dir, state string, log io.Writer) (err error) {
	// The upstream cluster app and this process counter require a primary
	// plus workers. Fixed ports belong exclusively to this disposable run.
	if cfg.Parents < 2 {
		return errors.New("need at least two Restate parent processes")
	}
	for _, port := range []string{"8080", "9070", "9080", "9081", "9464", "9465", "5122"} {
		listener, err := net.Listen("tcp4", "127.0.0.1:"+port)
		if err != nil {
			return err
		}
		listener.Close()
	}
	if err = os.Mkdir(state, 0700); err != nil {
		return err
	}
	t := testbed{cfg: cfg, dir: dir, state: state, limit: 1000, target: []string{
		"--system", "restate", "--restate-ingress", "http://127.0.0.1:8080", "--restate-scope", "request"}}
	command := func(bin string, args ...string) *exec.Cmd {
		cmd := exec.Command(filepath.Join(cfg.Restate, bin), args...)
		cmd.Dir = cfg.Restate
		cmd.Env = []string{"TZ=UTC", "RESTATE_DISABLE_TELEMETRY=true", "RESTATE_LOG_FILTER=warn", "RESTATE_LOGGING=WARN", "NODE_ENV=production"}
		cmd.Stderr = log
		return cmd
	}
	server := func(args ...string) *exec.Cmd {
		return command("restate-server", append([]string{"--no-logo", "--bind-ip", "127.0.0.1", "--base-dir", state}, args...)...)
	}
	config, err := server("--dump-config").Output()
	if err != nil {
		return err
	}
	if err = os.WriteFile(filepath.Join(dir, "config.toml"), config, 0600); err != nil {
		return err
	}
	if !syncedLog(config) {
		return errors.New("require single-node replication and WAL fsync for local and replicated logs")
	}
	app := func(name string, n, port, metrics int) *exec.Cmd {
		cmd := command("node", "dist/app.js")
		cmd.Env = append(cmd.Env, "RESTATE_SERVICES="+name, "NODE_PROCESSES="+strconv.Itoa(n), "PORT="+strconv.Itoa(port), "METRICS_PORT="+strconv.Itoa(metrics))
		return cmd
	}
	cmds := []*exec.Cmd{server(), app("W", cfg.Parents, 9080, 9464), app("Branch", cfg.Branches, 9081, 9465)}
	for _, cmd := range cmds {
		cmd.Stdout = log
		if err = cmd.Start(); err != nil {
			return err
		}
		defer func() { err = errors.Join(err, stopPeer(cmd)) }()
		t.pids = append(t.pids, cmd.Process.Pid)
	}
	deadline := time.Now().Add(30 * time.Second)
	for {
		if _, err = peerRequest(dir, "health", "9070/health", ""); err == nil {
			var c [2]int64
			c, err = appCounters(dir, "initial")
			if err == nil && c != [2]int64{} {
				return errors.New("expected fresh apps with no step executions")
			}
		}
		if err == nil {
			break
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("Restate startup: %w", err)
		}
		time.Sleep(250 * time.Millisecond)
	}
	for i, service := range []string{"W", "Branch"} {
		pid := cmds[i+1].Process.Pid
		children, err := os.ReadFile(fmt.Sprintf("/proc/%d/task/%d/children", pid, pid))
		if err != nil {
			return err
		}
		workers := strings.Fields(string(children))
		if len(workers) != []int{cfg.Parents, cfg.Branches}[i] {
			return fmt.Errorf("unexpected %s worker count %d", service, len(workers))
		}
		for _, child := range workers {
			n, err := strconv.Atoi(child)
			if err != nil {
				return err
			}
			t.pids = append(t.pids, n)
		}
		port := strconv.Itoa(9080 + i)
		data, err := peerRequest(dir, port+".json", "9070/deployments", `{"uri":"http://127.0.0.1:`+port+`"}`)
		if err != nil {
			return err
		}
		var deployment struct{ Services []struct{ Name string } }
		if err = json.Unmarshal(data, &deployment); err != nil {
			return err
		}
		if len(deployment.Services) != 1 || deployment.Services[0].Name != service {
			return fmt.Errorf("expected service %s", service)
		}
	}
	if err = write(filepath.Join(dir, "processes.json"), t.pids); err != nil {
		return err
	}
	_, err = t.point("probe", cfg.Start, cfg.ProbeWarmup, cfg.Duration, 1)
	return err
}
