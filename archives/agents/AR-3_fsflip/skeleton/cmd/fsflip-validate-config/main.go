// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

// Command fsflip-validate-config validates the fsflip config without inspecting
// or touching the system. Exits 78 (EX_CONFIG) on any problem.
package main

import (
	"flag"
	"fmt"
	"os"

	"clan-destiny.net/fsflip/internal/config"
	"clan-destiny.net/fsflip/internal/fsflip"
)

func main() {
	cfgPath := flag.String("config", "/etc/clan-destiny-fsflip.json", "path to the JSON config")
	flag.Parse()

	cfg, err := config.Load(*cfgPath)
	if err != nil {
		fmt.Fprintf(os.Stderr, "fsflip: %v\n", err)
		os.Exit(int(fsflip.ExitConfig))
	}
	if err := config.Validate(cfg); err != nil {
		fmt.Fprintf(os.Stderr, "fsflip: %v\n", err)
		os.Exit(int(fsflip.ExitConfig))
	}
	fmt.Printf("fsflip: %s is valid (%d dataset(s))\n", *cfgPath, len(cfg.Zfs.Datasets))
}
