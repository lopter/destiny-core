// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

package plan

import (
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"clan-destiny.net/fsflip/internal/config"
	"clan-destiny.net/fsflip/internal/zfs"
)

// --- small fixture builders (the DRY lever) -------------------------------

func ptr(s string) *string { return &s }

func obs(name string, exists bool, mods ...func(*zfs.Dataset)) zfs.Dataset {
	d := zfs.Dataset{Name: name, Exists: exists, Properties: map[string]zfs.Property{}}
	for _, m := range mods {
		m(&d)
	}
	return d
}

func prop(k, v string, src zfs.Source) func(*zfs.Dataset) {
	return func(d *zfs.Dataset) { d.Properties[k] = zfs.Property{Value: v, Source: src} }
}
func mounted(d *zfs.Dataset)                  { d.Mounted = true }
func children(c ...string) func(*zfs.Dataset) { return func(d *zfs.Dataset) { d.Children = c } }
func clones(c ...string) func(*zfs.Dataset)   { return func(d *zfs.Dataset) { d.Clones = c } }

func state(pools map[string]bool, ds ...zfs.Dataset) zfs.State {
	m := map[string]zfs.Dataset{}
	for _, d := range ds {
		m[d.Name] = d
	}
	return zfs.State{PoolImported: pools, Datasets: m}
}

func deletedAt(date string) map[string]string {
	return map[string]string{config.DeletedAtProp: date}
}

var (
	now      = time.Date(2026, 6, 23, 12, 0, 0, 0, time.UTC)
	grace, _ = config.ParseDuration("90d")
	tankUp   = map[string]bool{"tank": true}
)

// --------------------------------------------------------------------------

func TestPlan(t *testing.T) {
	testCases := map[string]struct {
		state        zfs.State
		datasets     map[string]config.Dataset
		allowDestroy bool
		want         []Op
	}{
		"creates an absent dataset with a native mountpoint and mounts it": {
			state:    state(tankUp),
			datasets: map[string]config.Dataset{"tank/data": {Mountpoint: ptr("/srv/data"), Options: map[string]string{"recordsize": "1M"}}},
			want: []Op{
				{Kind: OpCreate, Dataset: "tank/data", Props: map[string]string{"recordsize": "1M", "mountpoint": "/srv/data", "canmount": "on"}},
				{Kind: OpMount, Dataset: "tank/data"},
			},
		},
		"creates an absent dataset without a native mountpoint": {
			state:    state(tankUp),
			datasets: map[string]config.Dataset{"tank/data": {Options: map[string]string{"recordsize": "1M"}}},
			want: []Op{
				{Kind: OpCreate, Dataset: "tank/data", Props: map[string]string{"recordsize": "1M"}},
			},
		},
		"sets a mutable property whose effective value differs": {
			state:    state(tankUp, obs("tank/data", true, prop("recordsize", "128K", zfs.SourceInherited))),
			datasets: map[string]config.Dataset{"tank/data": {Options: map[string]string{"recordsize": "1M"}}},
			want:     []Op{{Kind: OpSet, Dataset: "tank/data", Key: "recordsize", Value: "1M"}},
		},
		"leaves a property already matching via inheritance": {
			state:    state(tankUp, obs("tank/data", true, prop("recordsize", "1M", zfs.SourceInherited))),
			datasets: map[string]config.Dataset{"tank/data": {Options: map[string]string{"recordsize": "1M"}}},
			want:     nil,
		},
		"warns on a creation-time-only property and does not set it": {
			state:    state(tankUp, obs("tank/data", true, prop("normalization", "none", zfs.SourceLocal))),
			datasets: map[string]config.Dataset{"tank/data": {Options: map[string]string{"normalization": "formD"}}},
			want:     []Op{{Kind: OpWarn, Dataset: "tank/data", Key: "normalization", Value: "formD", Reason: "creation-time-only property differs; left unchanged"}},
		},
		"reverts a locally-set property named in inheritOptions": {
			state:    state(tankUp, obs("tank/data", true, prop("recordsize", "1M", zfs.SourceLocal))),
			datasets: map[string]config.Dataset{"tank/data": {InheritOptions: []string{"recordsize"}}},
			want:     []Op{{Kind: OpInherit, Dataset: "tank/data", Key: "recordsize"}},
		},
		"is a no-op for an inheritOptions property already inherited": {
			state:    state(tankUp, obs("tank/data", true, prop("recordsize", "128K", zfs.SourceInherited))),
			datasets: map[string]config.Dataset{"tank/data": {InheritOptions: []string{"recordsize"}}},
			want:     nil,
		},
		"never prunes a property absent from the config": {
			state: state(tankUp, obs("tank/data", true,
				prop("recordsize", "1M", zfs.SourceLocal),
				prop("com.backup:job", "nightly", zfs.SourceLocal))),
			datasets: map[string]config.Dataset{"tank/data": {Options: map[string]string{"recordsize": "1M"}}},
			want:     nil,
		},
		"mounts an existing fsflip-owned dataset that is not mounted": {
			state:    state(tankUp, obs("tank/data", true, prop("mountpoint", "/srv/data", zfs.SourceLocal), prop("canmount", "on", zfs.SourceLocal))),
			datasets: map[string]config.Dataset{"tank/data": {Mountpoint: ptr("/srv/data")}},
			want:     []Op{{Kind: OpMount, Dataset: "tank/data"}},
		},
		"winds down a scheduled dataset whose grace has not elapsed": {
			state:        state(tankUp, obs("tank/old", true, prop("canmount", "on", zfs.SourceLocal), mounted)),
			datasets:     map[string]config.Dataset{"tank/old": {Options: deletedAt("2026-06-01")}},
			allowDestroy: true,
			want: []Op{
				{Kind: OpSet, Dataset: "tank/old", Key: "canmount", Value: "noauto"},
				{Kind: OpUnmount, Dataset: "tank/old"},
				{Kind: OpWarn, Dataset: "tank/old", Reason: "scheduled for deletion; grace period not elapsed"},
			},
		},
		"destroys a scheduled dataset past its grace": {
			state:        state(tankUp, obs("tank/old", true, prop("canmount", "noauto", zfs.SourceLocal))),
			datasets:     map[string]config.Dataset{"tank/old": {Options: deletedAt("2020-01-01")}},
			allowDestroy: true,
			want:         []Op{{Kind: OpDestroy, Dataset: "tank/old"}},
		},
		"destroys immediately with destroyNow even before grace elapses": {
			state:        state(tankUp, obs("tank/old", true, prop("canmount", "noauto", zfs.SourceLocal))),
			datasets:     map[string]config.Dataset{"tank/old": {DestroyNow: true, Options: deletedAt("2026-06-22")}},
			allowDestroy: true,
			want:         []Op{{Kind: OpDestroy, Dataset: "tank/old"}},
		},
		"refuses to destroy a scheduled dataset with children": {
			state:        state(tankUp, obs("tank/parent", true, prop("canmount", "noauto", zfs.SourceLocal), children("tank/parent/child"))),
			datasets:     map[string]config.Dataset{"tank/parent": {Options: deletedAt("2020-01-01")}},
			allowDestroy: true,
			want:         []Op{{Kind: OpWarn, Dataset: "tank/parent", Reason: "refusing to destroy: dataset has child datasets or clones"}},
		},
		"refuses to destroy a scheduled dataset with a clone": {
			state:        state(tankUp, obs("tank/base", true, prop("canmount", "noauto", zfs.SourceLocal), clones("tank/clone"))),
			datasets:     map[string]config.Dataset{"tank/base": {Options: deletedAt("2020-01-01")}},
			allowDestroy: true,
			want:         []Op{{Kind: OpWarn, Dataset: "tank/base", Reason: "refusing to destroy: dataset has child datasets or clones"}},
		},
		"does not destroy when AllowDestroy is false": {
			state:        state(tankUp, obs("tank/old", true, prop("canmount", "on", zfs.SourceLocal), mounted)),
			datasets:     map[string]config.Dataset{"tank/old": {Options: deletedAt("2020-01-01")}},
			allowDestroy: false,
			want:         nil,
		},
		"does not recreate a destroyed-but-still-configured dataset": {
			state:        state(tankUp), // tank/old no longer exists
			datasets:     map[string]config.Dataset{"tank/old": {Options: deletedAt("2020-01-01")}},
			allowDestroy: true,
			want:         nil,
		},
		"skips a dataset whose pool is not imported": {
			state:    state(map[string]bool{"tank": false}),
			datasets: map[string]config.Dataset{"tank/data": {Options: map[string]string{"recordsize": "1M"}}},
			want:     []Op{{Kind: OpSkipTransient, Dataset: "tank/data", Reason: `pool "tank" is not imported`}},
		},
	}

	for name, test := range testCases {
		t.Run(name, func(t *testing.T) {
			cfg := config.Config{DestroyGracePeriod: "90d", Zfs: config.Zfs{Datasets: test.datasets}}
			ops, err := Plan(test.state, cfg, Options{Now: now, Grace: grace, AllowDestroy: test.allowDestroy})
			require.NoError(t, err)
			assert.Equal(t, test.want, ops)
		})
	}
}

func TestTopoSort(t *testing.T) {
	testCases := map[string]struct {
		in   []string
		want []string
	}{
		"orders parents before their children": {
			in:   []string{"tank/a/b/c", "tank", "tank/a/b", "tank/a"},
			want: []string{"tank", "tank/a", "tank/a/b", "tank/a/b/c"},
		},
		"orders siblings lexically": {
			in:   []string{"tank/b", "tank/a"},
			want: []string{"tank/a", "tank/b"},
		},
	}

	for name, test := range testCases {
		t.Run(name, func(t *testing.T) {
			got := topoSort(slices.Clone(test.in))
			assert.Equal(t, test.want, got)

			// Reversing the parents-first order yields the children-first order
			// the deletion pass walks.
			rev := slices.Clone(got)
			slices.Reverse(rev)
			for i := 0; i < len(rev); i++ {
				for j := i + 1; j < len(rev); j++ {
					assert.False(t, strings.HasPrefix(rev[j], rev[i]+"/"),
						"a parent %q must not precede its child %q in reverse order", rev[i], rev[j])
				}
			}
		})
	}
}
