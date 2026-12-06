//go:build !windows

package main

import (
	"os/exec"
	"syscall"
)

// detach starts the sidecar in its own session so it outlives the TUI and
// does not receive the terminal's Ctrl+C.
func detach(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
}
