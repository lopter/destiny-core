// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

// Package fsflip is the application: it detects the run context from the
// environment, loads + validates the config, observes ZFS, plans, and executes.
// It owns the process exit codes and the run lock; the pure planner lives in
// package plan and the ZFS seam in package zfs.
package fsflip

import (
	"log/slog"
	"maps"
	"os"
	"slices"
	"time"

	"clan-destiny.net/fsflip/internal/config"
	"clan-destiny.net/fsflip/internal/plan"
	"clan-destiny.net/fsflip/internal/zfs"
)

// ExitCode is fsflip's process exit status (see sysexits.h). The values are not
// a severity order — TempFail (75) is numerically above Err (1) but is a
// *success* to systemd via SuccessExitStatus=75 — so execute resolves precedence
// explicitly (a hard error outranks a transient), never by max().
type ExitCode int

const (
	ExitOK  ExitCode = 0 // success
	ExitErr ExitCode = 1 // unexpected / programming error; fatal
	// ExitTempFail (EX_TEMPFAIL): a transient condition (pool not imported, busy
	// unmount, lock timeout). Non-fatal — the activation snippet maps it to
	// success and the reaper timer (SuccessExitStatus=75) converges later.
	ExitTempFail ExitCode = 75
	ExitConfig   ExitCode = 78 // EX_CONFIG: invalid configuration; fatal
)

const (
	lockPath    = "/run/clan-destiny-fsflip.lock"
	lockTimeout = 30 * time.Second
)

// Args are the parsed CLI flags.
type Args struct {
	ConfigPath   string
	DryRun       bool
	AllowDestroy bool
}

// Deps are the injected collaborators (real CLI in main, fakes in tests).
type Deps struct {
	Observer zfs.Observer
	Runner   zfs.Runner
	Now      func() time.Time
	Log      *slog.Logger
}

// Run performs one reconciliation and returns the process exit code.
func Run(args Args, deps Deps) ExitCode {
	log := deps.Log

	cfg, err := config.Load(args.ConfigPath)
	if err != nil {
		log.Error("loading config", "err", err)
		return ExitConfig
	}
	if err := config.Validate(cfg); err != nil {
		log.Error("invalid config", "err", err)
		return ExitConfig
	}

	if earlyBoot() {
		log.Info("early boot detected; deferring to clan-destiny-fsflip.service")
		return ExitOK
	}

	nixosAction := os.Getenv("NIXOS_ACTION")
	dry := args.DryRun || nixosAction == "dry-activate"
	// Activation runs never destroy, regardless of the flag.
	allowDestroy := args.AllowDestroy && nixosAction == ""

	grace, _ := config.ParseDuration(cfg.DestroyGracePeriod) // validated above

	if !dry {
		release, err := acquireLock(lockPath, lockTimeout)
		if err != nil {
			log.Warn("could not acquire lock; another run holds it", "err", err)
			return ExitTempFail
		}
		defer release()
	}

	state, err := deps.Observer.Observe(datasetNames(cfg), poolNames(cfg))
	if err != nil {
		log.Error("observing ZFS state", "err", err)
		return ExitErr
	}

	ops, err := plan.Plan(state, cfg, plan.Options{
		Now:          deps.Now(),
		Grace:        grace,
		AllowDestroy: allowDestroy,
	})
	if err != nil {
		log.Error("planning", "err", err)
		return ExitErr
	}

	return execute(deps.Runner, ops, dry, log)
}

// execute applies the plan and resolves an exit code from the per-op outcomes:
// a hard op failure (Err) outranks a transient skip or busy unmount (TempFail),
// which outranks success (OK). Precedence is explicit because the numeric codes
// are not severity-ordered (TempFail=75 > Err=1), and a transient masking a real
// error would let SuccessExitStatus=75 report a failed run as success.
func execute(r zfs.Runner, ops []plan.Op, dry bool, log *slog.Logger) ExitCode {
	var hardErr, transient bool
	for _, op := range ops {
		switch op.Kind {
		case plan.OpSkipTransient:
			log.Warn("skipping", "dataset", op.Dataset, "reason", op.Reason)
			transient = true
			continue
		case plan.OpWarn:
			log.Warn("warning", "dataset", op.Dataset, "key", op.Key, "reason", op.Reason)
			continue
		}
		if dry {
			log.Info("would "+string(op.Kind), "dataset", op.Dataset, "key", op.Key, "value", op.Value)
			continue
		}

		var err error
		switch op.Kind {
		case plan.OpCreate:
			err = r.Create(op.Dataset, op.Props)
		case plan.OpSet:
			err = r.SetProp(op.Dataset, op.Key, op.Value)
		case plan.OpInherit:
			err = r.Inherit(op.Dataset, op.Key)
		case plan.OpMount:
			err = r.Mount(op.Dataset)
		case plan.OpUnmount:
			if e := r.Unmount(op.Dataset); e != nil { // busy is transient, retried
				log.Warn("unmount failed (busy?); will retry next run", "dataset", op.Dataset, "err", e)
				transient = true
			}
			continue
		case plan.OpDestroy:
			err = r.Destroy(op.Dataset)
		}
		if err != nil {
			log.Error("operation failed", "kind", op.Kind, "dataset", op.Dataset, "err", err)
			hardErr = true
		}
	}
	switch {
	case hardErr:
		return ExitErr
	case transient:
		return ExitTempFail
	default:
		return ExitOK
	}
}

func earlyBoot() bool {
	if os.Getenv("IN_NIXOS_SYSTEMD_STAGE1") == "true" {
		return true
	}
	_, err := os.Stat("/run/systemd/system")
	return err != nil
}

func datasetNames(cfg config.Config) []string {
	return slices.Collect(maps.Keys(cfg.Zfs.Datasets))
}

func poolNames(cfg config.Config) []string {
	pools := map[string]bool{}
	for n := range cfg.Zfs.Datasets {
		pools[config.PoolOf(n)] = true
	}
	return slices.Sorted(maps.Keys(pools))
}
