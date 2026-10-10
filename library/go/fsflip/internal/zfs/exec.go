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

// listing is one row of `zfs list -H -o name,mounted,origin`.
type listing struct {
	mounted bool
	origin  string
}

// Observe builds State from `zfs list`/`zfs get`. It enumerates the existing
// datasets per imported pool (to compute children/clones correctly), then reads
// effective properties only over the requested datasets that actually exist (a
// non-existent dataset makes `zfs get` fail). Pool import status comes from
// zpool(8); datasets on an unimported pool simply do not appear (Exists=false).
func (c CLI) Observe(datasets, pools []string) (State, error) {
	st := State{PoolImported: map[string]bool{}, Datasets: map[string]Dataset{}}
	for _, p := range pools {
		st.PoolImported[p] = poolImported(p)
	}

	// Per imported pool, the full filesystem/volume listing, so children and
	// clones resolve over names outside the requested set too.
	all := map[string]listing{}
	for p, up := range st.PoolImported {
		if !up {
			continue
		}
		out, err := c.run("list", "-H", "-o", "name,mounted,origin", "-t", "filesystem,volume", "-r", p)
		if err != nil {
			return State{}, err
		}
		sc := bufio.NewScanner(strings.NewReader(out))
		for sc.Scan() {
			fields := strings.Split(sc.Text(), "\t")
			if len(fields) != 3 {
				continue
			}
			all[fields[0]] = listing{mounted: fields[1] == "yes", origin: fields[2]}
		}
		if err := sc.Err(); err != nil {
			return State{}, err
		}
	}

	// Effective properties for the requested datasets that exist.
	var existing []string
	for _, name := range datasets {
		if _, ok := all[name]; ok {
			existing = append(existing, name)
		}
	}
	props := map[string]map[string]Property{}
	if len(existing) > 0 {
		args := append([]string{"get", "-H", "-p", "-o", "name,property,value,source", "all"}, existing...)
		out, err := c.run(args...)
		if err != nil {
			return State{}, err
		}
		sc := bufio.NewScanner(strings.NewReader(out))
		for sc.Scan() {
			fields := strings.Split(sc.Text(), "\t")
			if len(fields) != 4 {
				continue
			}
			name, property, value, source := fields[0], fields[1], fields[2], fields[3]
			if props[name] == nil {
				props[name] = map[string]Property{}
			}
			props[name][property] = Property{Value: value, Source: Source(source)}
		}
		if err := sc.Err(); err != nil {
			return State{}, err
		}
	}

	// Build a Dataset for each requested name. Children/clones are computed over
	// the full per-pool listing, but only requested names get a Datasets entry.
	for _, name := range datasets {
		l, exists := all[name]
		d := Dataset{Name: name, Exists: exists, Properties: props[name]}
		if d.Properties == nil {
			d.Properties = map[string]Property{}
		}
		if exists {
			d.Mounted = l.mounted
			prefix := name + "/"
			snap := name + "@"
			for other, ol := range all {
				if other != name && strings.HasPrefix(other, prefix) {
					d.Children = append(d.Children, other)
				}
				if strings.HasPrefix(ol.origin, snap) {
					d.Clones = append(d.Clones, other)
				}
			}
			slices.Sort(d.Children)
			slices.Sort(d.Clones)
		}
		st.Datasets[name] = d
	}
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
