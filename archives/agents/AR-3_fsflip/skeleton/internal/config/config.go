// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

// Package config models fsflip's on-disk JSON configuration: a curated subset
// of the clan-destiny.fsflip NixOS option, serialized to
// /etc/clan-destiny-fsflip.json. It owns the config types, their parsers, and
// validation. It is import-clean (no I/O beyond reading the config file), so the
// pure planner can depend on it.
package config

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"
)

// DeletedAtProp is the ZFS user property that schedules a dataset for deletion.
// The config is authoritative; the live property is advisory (written for
// `zfs get` visibility, never read for decisions).
const DeletedAtProp = "net.clan-destiny.fsflip:deleted_at"

// PoolInheritedProps are properties a dataset inherits from the pool root.
// They must never appear in a dataset's options.
var PoolInheritedProps = []string{"encryption", "keyformat", "keylocation"}

// Config is the whole document.
type Config struct {
	DestroyGracePeriod string `json:"destroyGracePeriod"`
	Zfs                Zfs    `json:"zfs"`
}

// Zfs groups the dataset map (room to grow other ZFS concerns later).
type Zfs struct {
	Datasets map[string]Dataset `json:"datasets"`
}

// Dataset is one managed ZFS filesystem, keyed in Zfs.Datasets by its
// fully-qualified <pool>/<dataset> name.
type Dataset struct {
	// Mountpoint, when non-nil, makes fsflip own the mount: it sets the ZFS
	// mountpoint property and canmount=on and mounts the dataset. When nil,
	// fsflip never touches mountpoint/canmount (use Options for legacy/none/off).
	Mountpoint *string `json:"mountpoint"`

	// DestroyNow bypasses DestroyGracePeriod. Requires DeletedAtProp to be set.
	DestroyNow bool `json:"destroyNow"`

	// Options is the ZFS property map fsflip is authoritative for. Pool-inherited
	// keys must be omitted. Setting DeletedAtProp schedules deletion.
	Options map[string]string `json:"options"`

	// InheritOptions reverts these properties to their inherited value
	// (zfs inherit). UnsetOptions removes these (typically user) properties (also
	// zfs inherit, clearing the local value). Both are no-ops unless the property
	// is currently set local/received. This is the ONLY way fsflip drops a
	// property — it never prunes by absence.
	InheritOptions []string `json:"inheritOptions"`
	UnsetOptions   []string `json:"unsetOptions"`
}

// Load reads and parses the config JSON. It does not validate (see Validate).
func Load(path string) (Config, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return Config{}, fmt.Errorf("reading config %q: %w", path, err)
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.DisallowUnknownFields()
	var cfg Config
	if err := dec.Decode(&cfg); err != nil {
		return Config{}, fmt.Errorf("parsing config %q: %w", path, err)
	}
	return cfg, nil
}

// DeletedAt returns the parsed deletion date and whether one is scheduled.
func (d Dataset) DeletedAt() (t time.Time, scheduled bool, err error) {
	v, ok := d.Options[DeletedAtProp]
	if !ok {
		return time.Time{}, false, nil
	}
	t, err = ParseDate(v)
	if err != nil {
		return time.Time{}, true, err
	}
	return t, true, nil
}

// PoolOf returns the pool component of a fully-qualified dataset name.
func PoolOf(name string) string {
	if i := strings.IndexByte(name, '/'); i >= 0 {
		return name[:i]
	}
	return name
}

// ParseDuration parses a grace period: a non-negative integer suffixed with one
// of s, m (minute), h, d (day) or w (week). The stdlib time.ParseDuration tops
// out at h and has no d/w, hence this small parser. Note m is minutes, not
// months.
func ParseDuration(s string) (time.Duration, error) {
	if s == "" {
		return 0, fmt.Errorf("invalid duration %q", s)
	}
	unit := s[len(s)-1]
	if unit >= '0' && unit <= '9' {
		return 0, fmt.Errorf("invalid duration %q: missing unit (want s/m/h/d/w)", s)
	}
	n, err := strconv.Atoi(s[:len(s)-1])
	if err != nil || n < 0 {
		return 0, fmt.Errorf("invalid duration %q: want a non-negative integer and an unit", s)
	}
	var mult time.Duration
	switch unit {
	case 's':
		mult = time.Second
	case 'm':
		mult = time.Minute
	case 'h':
		mult = time.Hour
	case 'd':
		mult = 24 * time.Hour
	case 'w':
		mult = 7 * 24 * time.Hour
	default:
		return 0, fmt.Errorf("invalid duration %q: unknown unit %q (want s/m/h/d/w)", s, string(unit))
	}
	return time.Duration(n) * mult, nil
}

// ParseDate parses a deleted_at value: an ISO 8601 date (2006-01-02, treated as
// midnight UTC) or an RFC 3339 timestamp.
func ParseDate(s string) (time.Time, error) {
	if t, err := time.Parse("2006-01-02", s); err == nil {
		return t, nil
	}
	if t, err := time.Parse(time.RFC3339, s); err == nil {
		return t, nil
	}
	return time.Time{}, fmt.Errorf("invalid date %q: want an ISO 8601 date or RFC 3339 timestamp", s)
}

// Validate checks a parsed config for the invariants fsflip relies on. It
// returns the first violation found (deterministically ordered by dataset name)
// so callers can surface a single clear EX_CONFIG message.
func Validate(cfg Config) error {
	if _, err := ParseDuration(cfg.DestroyGracePeriod); err != nil {
		return fmt.Errorf("destroyGracePeriod: %w", err)
	}

	names := make([]string, 0, len(cfg.Zfs.Datasets))
	for name := range cfg.Zfs.Datasets {
		names = append(names, name)
	}
	slices.Sort(names)

	mountpoints := map[string]string{} // mountpoint -> first dataset claiming it
	for _, name := range names {
		d := cfg.Zfs.Datasets[name]
		if err := validateDataset(name, d); err != nil {
			return err
		}
		if d.Mountpoint != nil {
			if owner, dup := mountpoints[*d.Mountpoint]; dup {
				return fmt.Errorf("datasets %q and %q both claim mountpoint %q", owner, name, *d.Mountpoint)
			}
			mountpoints[*d.Mountpoint] = name
		}
	}
	return nil
}

func validateDataset(name string, d Dataset) error {
	// Key must be a fully-qualified <pool>/<dataset>.
	if !strings.Contains(name, "/") || strings.HasPrefix(name, "/") || strings.HasSuffix(name, "/") {
		return fmt.Errorf("dataset %q: name must be a fully-qualified <pool>/<dataset>", name)
	}

	if d.Mountpoint != nil {
		if !strings.HasPrefix(*d.Mountpoint, "/") {
			return fmt.Errorf("dataset %q: mountpoint %q is not absolute", name, *d.Mountpoint)
		}
		if _, ok := d.Options["mountpoint"]; ok {
			return fmt.Errorf("dataset %q: mountpoint set as a field and in options (two owners)", name)
		}
		if _, ok := d.Options["canmount"]; ok {
			return fmt.Errorf("dataset %q: non-null mountpoint conflicts with canmount in options", name)
		}
	}

	for _, k := range PoolInheritedProps {
		if _, ok := d.Options[k]; ok {
			return fmt.Errorf("dataset %q: %q is inherited from the pool root and must be omitted", name, k)
		}
	}

	if v, ok := d.Options[DeletedAtProp]; ok {
		if _, err := ParseDate(v); err != nil {
			return fmt.Errorf("dataset %q: %s: %w", name, DeletedAtProp, err)
		}
	} else if d.DestroyNow {
		return fmt.Errorf("dataset %q: destroyNow requires %s", name, DeletedAtProp)
	}

	// A property may not be both set and dropped.
	for _, k := range slices.Concat(d.InheritOptions, d.UnsetOptions) {
		if _, ok := d.Options[k]; ok {
			return fmt.Errorf("dataset %q: property %q is in both options and inherit/unsetOptions", name, k)
		}
	}
	return nil
}
