// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

package zfs

import (
	"bufio"
	"fmt"
	"maps"
	"os/exec"
	"slices"
	"strings"
)

// CLI is the production Observer + Runner, shelling out to zfs(8). zfs is put on
// PATH by the Nix wrapper.
type CLI struct{}

func (CLI) run(args ...string) (string, error) {
	cmd := exec.Command("zfs", args...)
	out, err := cmd.CombinedOutput()
	if err != nil {
		return "", fmt.Errorf("zfs %s: %w: %s", strings.Join(args, " "), err, strings.TrimSpace(string(out)))
	}
	return string(out), nil
}

func (c CLI) Create(name string, props map[string]string) error {
	args := []string{"create", "-u", "-p"}
	for _, k := range slices.Sorted(maps.Keys(props)) {
		args = append(args, "-o", k+"="+props[k])
	}
	args = append(args, name)
	_, err := c.run(args...)
	return err
}

func (c CLI) SetProp(name, key, value string) error {
	_, err := c.run("set", key+"="+value, name)
	return err
}

func (c CLI) Inherit(name, key string) error {
	_, err := c.run("inherit", key, name)
	return err
}

func (c CLI) Mount(name string) error {
	_, err := c.run("mount", name)
	return err
}

func (c CLI) Unmount(name string) error {
	_, err := c.run("unmount", name)
	return err
}

func (c CLI) Destroy(name string) error {
	// Snapshots first (never -r, so a child filesystem that raced in makes the
	// final destroy fail rather than be silently removed).
	snaps, err := c.list("snapshot", name)
	if err != nil {
		return err
	}
	for _, s := range snaps {
		if _, err := c.run("destroy", s); err != nil {
			return err
		}
	}
	_, err = c.run("destroy", name)
	return err
}

// Observe builds State from `zfs get`/`zfs list`. Sketched: the real
// implementation issues one `zfs get -H -p -o name,property,value,source all`
// over the requested datasets, plus `zfs list -H -o name,mounted,origin` and a
// `zpool list` for import status, then folds the rows into Dataset values
// (children by name prefix, clones by matching origin snapshots).
func (c CLI) Observe(datasets, pools []string) (State, error) {
	st := State{PoolImported: map[string]bool{}, Datasets: map[string]Dataset{}}
	for _, p := range pools {
		st.PoolImported[p] = poolImported(p)
	}
	// ... fold `zfs get`/`zfs list` rows into st.Datasets ...
	return st, nil
}

// list returns the names of the given type (e.g. "snapshot", "filesystem")
// rooted at name. Stubbed signature shown for the Destroy path.
func (c CLI) list(typ, name string) ([]string, error) {
	out, err := c.run("list", "-H", "-o", "name", "-t", typ, "-r", name)
	if err != nil {
		return nil, err
	}
	var names []string
	sc := bufio.NewScanner(strings.NewReader(out))
	for sc.Scan() {
		if line := strings.TrimSpace(sc.Text()); line != "" && line != name {
			names = append(names, line)
		}
	}
	return names, sc.Err()
}

func poolImported(pool string) bool {
	return exec.Command("zpool", "list", pool).Run() == nil
}
