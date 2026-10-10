// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

// Package plan is fsflip's pure core: given the observed ZFS state, the config
// and run options, Plan returns the ordered ops to converge the system. It does
// no I/O, so it is exhaustively table-testable; the run layer reads state,
// stamps Now, and executes the ops via a zfs.Runner.
package plan

import (
	"fmt"
	"maps"
	"slices"
	"time"

	"clan-destiny.net/fsflip/internal/config"
	"clan-destiny.net/fsflip/internal/zfs"
)

// OpKind enumerates the operations. Warn and SkipTransient are non-mutating; the
// executor logs them (SkipTransient also raises the EX_TEMPFAIL exit code).
type OpKind string

const (
	OpCreate        OpKind = "create"
	OpSet           OpKind = "set"
	OpInherit       OpKind = "inherit"
	OpMount         OpKind = "mount"
	OpUnmount       OpKind = "unmount"
	OpDestroy       OpKind = "destroy"
	OpWarn          OpKind = "warn"
	OpSkipTransient OpKind = "skip-transient"
)

// Op is one planned operation. Fields are populated per Kind; the zero value of
// unused fields keeps table-test cases terse.
type Op struct {
	Kind    OpKind
	Dataset string
	Key     string            // set, inherit
	Value   string            // set
	Props   map[string]string // create
	Reason  string            // warn, skip-transient
}

// Options carries the run-time inputs the planner must not read itself.
type Options struct {
	Now          time.Time
	Grace        time.Duration
	AllowDestroy bool
}

// immutable lists the creation-time-only ZFS properties: drift on these is
// warned about, never applied.
var immutable = map[string]bool{
	"encryption": true, "keyformat": true, "casesensitivity": true,
	"utf8only": true, "normalization": true, "volblocksize": true,
	"pbkdf2iters": true, "pbkdf2salt": true,
}

// Plan computes the ordered ops. Create/update run parents-first; the deletion
// lifecycle runs children-first so a parent and child scheduled together
// converge in one reaper run.
func Plan(state zfs.State, cfg config.Config, opts Options) ([]Op, error) {
	order := topoSort(slices.Collect(maps.Keys(cfg.Zfs.Datasets)))
	var ops []Op

	// Pass 1, parents first: create / update datasets that are not scheduled.
	for _, name := range order {
		d := cfg.Zfs.Datasets[name]
		if _, scheduled, err := d.DeletedAt(); err != nil {
			return nil, err // Validate should have caught this
		} else if scheduled {
			continue
		}
		if op, skip := poolGate(state, name); skip {
			ops = append(ops, op)
			continue
		}
		obs := state.Get(name)
		if !obs.Exists {
			ops = append(ops, planCreate(name, d)...)
		} else {
			ops = append(ops, planUpdate(name, d, obs)...)
		}
	}

	// Pass 2, children first: wind down / destroy scheduled datasets, but only
	// on a reaper run.
	if opts.AllowDestroy {
		for i := len(order) - 1; i >= 0; i-- {
			name := order[i]
			d := cfg.Zfs.Datasets[name]
			deletedAt, scheduled, err := d.DeletedAt()
			if err != nil {
				return nil, err
			}
			if !scheduled {
				continue
			}
			if op, skip := poolGate(state, name); skip {
				ops = append(ops, op)
				continue
			}
			ops = append(ops, planDelete(name, d, state.Get(name), deletedAt, opts)...)
		}
	}

	return ops, nil
}

func poolGate(state zfs.State, name string) (Op, bool) {
	pool := config.PoolOf(name)
	if !state.PoolImported[pool] {
		return Op{Kind: OpSkipTransient, Dataset: name,
			Reason: fmt.Sprintf("pool %q is not imported", pool)}, true
	}
	return Op{}, false
}

func planCreate(name string, d config.Dataset) []Op {
	props := map[string]string{}
	for k, v := range d.Options {
		props[k] = v
	}
	if d.Mountpoint != nil {
		props["mountpoint"] = *d.Mountpoint
		props["canmount"] = "on"
	}
	ops := []Op{{Kind: OpCreate, Dataset: name, Props: props}}
	if d.Mountpoint != nil {
		ops = append(ops, Op{Kind: OpMount, Dataset: name})
	}
	return ops
}

func planUpdate(name string, d config.Dataset, obs zfs.Dataset) []Op {
	var ops []Op

	// Managed properties: set when the effective value differs. Never prune a
	// property absent from the config — the property space is shared.
	for _, k := range slices.Sorted(maps.Keys(d.Options)) {
		v := d.Options[k]
		cur, has := obs.Properties[k]
		if immutable[k] {
			if !has || cur.Value != v {
				ops = append(ops, Op{Kind: OpWarn, Dataset: name, Key: k, Value: v,
					Reason: "creation-time-only property differs; left unchanged"})
			}
			continue
		}
		if !has || cur.Value != v {
			ops = append(ops, Op{Kind: OpSet, Dataset: name, Key: k, Value: v})
		}
	}

	// Explicit reverts/removals — no-op unless currently local/received.
	for _, k := range slices.Concat(d.InheritOptions, d.UnsetOptions) {
		if cur, has := obs.Properties[k]; has &&
			(cur.Source == zfs.SourceLocal || cur.Source == zfs.SourceReceived) {
			ops = append(ops, Op{Kind: OpInherit, Dataset: name, Key: k})
		}
	}

	// Mount ownership.
	if d.Mountpoint != nil {
		if obs.Properties["mountpoint"].Value != *d.Mountpoint {
			ops = append(ops, Op{Kind: OpSet, Dataset: name, Key: "mountpoint", Value: *d.Mountpoint})
		}
		if obs.Properties["canmount"].Value != "on" {
			ops = append(ops, Op{Kind: OpSet, Dataset: name, Key: "canmount", Value: "on"})
		}
		if !obs.Mounted {
			ops = append(ops, Op{Kind: OpMount, Dataset: name})
		}
	}
	return ops
}

func planDelete(name string, d config.Dataset, obs zfs.Dataset, deletedAt time.Time, opts Options) []Op {
	if !obs.Exists {
		return nil // already gone — do not recreate
	}
	var ops []Op
	if obs.Properties["canmount"].Value != "noauto" {
		ops = append(ops, Op{Kind: OpSet, Dataset: name, Key: "canmount", Value: "noauto"})
	}
	if obs.Mounted {
		ops = append(ops, Op{Kind: OpUnmount, Dataset: name})
	}

	due := d.DestroyNow || !opts.Now.Before(deletedAt.Add(opts.Grace))
	if !due {
		return append(ops, Op{Kind: OpWarn, Dataset: name,
			Reason: "scheduled for deletion; grace period not elapsed"})
	}
	if len(obs.Children) > 0 || len(obs.Clones) > 0 {
		return append(ops, Op{Kind: OpWarn, Dataset: name,
			Reason: "refusing to destroy: dataset has child datasets or clones"})
	}
	return append(ops, Op{Kind: OpDestroy, Dataset: name})
}
