// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

package zfs

import "fmt"

// Fake is an in-memory Runner that records calls, for table tests of the
// executor (the planner is pure and needs no runner). UnmountBusy / FailOn let a
// case provoke the transient and hard error paths.
type Fake struct {
	Calls       []string
	UnmountBusy map[string]bool // dataset -> Unmount returns an error
	FailOn      map[string]bool // "kind:dataset" -> the op returns an error
}

func NewFake() *Fake {
	return &Fake{UnmountBusy: map[string]bool{}, FailOn: map[string]bool{}}
}

func (f *Fake) record(s string) { f.Calls = append(f.Calls, s) }

func (f *Fake) fail(kind, name string) error {
	if f.FailOn[kind+":"+name] {
		return fmt.Errorf("fake: %s %s failed", kind, name)
	}
	return nil
}

func (f *Fake) Create(name string, props map[string]string) error {
	f.record("create " + name)
	return f.fail("create", name)
}

func (f *Fake) SetProp(name, key, value string) error {
	f.record(fmt.Sprintf("set %s %s=%s", name, key, value))
	return f.fail("set", name)
}

func (f *Fake) Inherit(name, key string) error {
	f.record(fmt.Sprintf("inherit %s %s", name, key))
	return f.fail("inherit", name)
}

func (f *Fake) Mount(name string) error {
	f.record("mount " + name)
	return f.fail("mount", name)
}

func (f *Fake) Unmount(name string) error {
	f.record("unmount " + name)
	if f.UnmountBusy[name] {
		return fmt.Errorf("fake: %s busy", name)
	}
	return nil
}

func (f *Fake) Destroy(name string) error {
	f.record("destroy " + name)
	return f.fail("destroy", name)
}
