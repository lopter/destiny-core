// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

// Package zfs defines fsflip's view of ZFS state and the interfaces the run
// layer uses to read and mutate it. The pure planner (package plan) consumes a
// State and never calls these interfaces; only the executor does.
package zfs

// Source is the origin of a property's effective value.
type Source string

const (
	SourceLocal     Source = "local"
	SourceReceived  Source = "received"
	SourceInherited Source = "inherited"
	SourceDefault   Source = "default"
	SourceNone      Source = "-"
)

// Property is a property's effective value and where it comes from.
type Property struct {
	Value  string
	Source Source
}

// Dataset is fsflip's observed view of one ZFS filesystem.
type Dataset struct {
	Name       string
	Exists     bool
	Mounted    bool
	Properties map[string]Property
	// Children are child filesystems/volumes (excluding Name itself); snapshots
	// are deliberately not counted here.
	Children []string
	// Clones are datasets whose origin is a snapshot of Name.
	Clones []string
}

// State is the observed system relevant to the config: which pools are
// imported, and the observed datasets (existing or not) we were asked about.
type State struct {
	PoolImported map[string]bool
	Datasets     map[string]Dataset
}

// Get returns the observed dataset for name (zero value, Exists=false, if it
// was not observed).
func (s State) Get(name string) Dataset {
	if d, ok := s.Datasets[name]; ok {
		return d
	}
	return Dataset{Name: name}
}

// Observer reads system state. Faked in tests.
type Observer interface {
	// Observe reports the import status of pools and the state of datasets.
	Observe(datasets, pools []string) (State, error)
}

// Runner executes ZFS mutations. Faked in tests. None of these auto-mount on
// create (the executor mounts explicitly via Mount).
type Runner interface {
	Create(name string, props map[string]string) error
	SetProp(name, key, value string) error
	Inherit(name, key string) error
	Mount(name string) error
	Unmount(name string) error
	// Destroy removes the dataset's snapshots, then the dataset itself with a
	// plain `zfs destroy` (never -r/-R), so a raced-in child fails loudly and a
	// clone elsewhere blocks the destroy.
	Destroy(name string) error
}
