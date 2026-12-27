package main

import (
	"os"
	"time"

	"golang.org/x/sys/unix"
)

// pacer waits for arrival times on a timerfd. time.Sleep cannot pace a schedule: once every
// goroutine is blocked, the Go poller rounds a wait up to a whole millisecond, so arrivals
// 50 µs apart leave as one burst of 20 and the burst's queueing is charged to the server.
type pacer struct {
	timer *os.File
}

func newPacer() (pacer, error) {
	fd, err := unix.TimerfdCreate(unix.CLOCK_MONOTONIC, unix.TFD_NONBLOCK|unix.TFD_CLOEXEC)
	if err != nil {
		return pacer{}, os.NewSyscallError("timerfd_create", err)
	}
	return pacer{os.NewFile(uintptr(fd), "timerfd")}, nil
}

func (p pacer) until(at time.Time) error {
	delay := time.Until(at)
	if delay <= 0 {
		return nil
	}
	conn, err := p.timer.SyscallConn()
	if err != nil {
		return err
	}
	var armed error
	spec := unix.ItimerSpec{Value: unix.NsecToTimespec(int64(delay))}
	if err := conn.Control(func(fd uintptr) { armed = unix.TimerfdSettime(int(fd), 0, &spec, nil) }); err != nil {
		return err
	}
	if armed != nil {
		return os.NewSyscallError("timerfd_settime", armed)
	}
	var expirations [8]byte
	_, err = p.timer.Read(expirations[:])
	return err
}

func (p pacer) close() { p.timer.Close() }
