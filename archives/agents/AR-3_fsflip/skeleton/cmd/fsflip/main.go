// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

// Command fsflip reconciles the live system against the fsflip config. It reads
// its run context from the environment (NIXOS_ACTION; IN_NIXOS_SYSTEMD_STAGE1 /
// /run/systemd/system for early-boot detection), so it needs no per-caller mode
// flag.
package main

import (
	"flag"
	"log/slog"
	"os"
	"time"

	"clan-destiny.net/fsflip/internal/fsflip"
	"clan-destiny.net/fsflip/internal/zfs"
)

func main() {
	cfgPath := flag.String("config", "/etc/clan-destiny-fsflip.json", "path to the JSON config")
	dryRun := flag.Bool("dry-run", true, "print actions without changing anything")
	allowDestroy := flag.Bool("allow-destroy", false, "enable the deletion lifecycle (reaper timer only)")
	flag.Parse()

	log := slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))

	cli := zfs.CLI{}
	code := fsflip.Run(
		fsflip.Args{ConfigPath: *cfgPath, DryRun: *dryRun, AllowDestroy: *allowDestroy},
		fsflip.Deps{Observer: cli, Runner: cli, Now: time.Now, Log: log},
	)
	os.Exit(int(code))
}
