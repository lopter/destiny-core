// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

package config

import (
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func ptr(s string) *string { return &s }

// checkErr implements the "expectedError string" idiom: empty means expect
// success (zero-value-as-expected on the happy path). require aborts the subtest
// on a mismatch, since continuing would be meaningless.
func checkErr(t *testing.T, err error, expected string) {
	t.Helper()
	if expected == "" {
		require.NoError(t, err)
		return
	}
	require.EqualError(t, err, expected)
}

func TestValidate(t *testing.T) {
	// A baseline valid config; each case overrides one field to exercise one rule.
	base := func() Config {
		return Config{
			DestroyGracePeriod: "90d",
			Zfs: Zfs{Datasets: map[string]Dataset{
				"tank/data": {Mountpoint: ptr("/srv/data"), Options: map[string]string{"recordsize": "1M"}},
			}},
		}
	}

	testCases := map[string]struct {
		mutate        func(*Config)
		expectedError string
	}{
		"a baseline config is valid": {
			mutate: func(*Config) {},
		},
		"a key without a pool prefix is rejected": {
			mutate:        func(c *Config) { c.Zfs.Datasets["lonely"] = Dataset{} },
			expectedError: `dataset "lonely": name must be a fully-qualified <pool>/<dataset>`,
		},
		"a non-absolute mountpoint is rejected": {
			mutate:        func(c *Config) { c.Zfs.Datasets["tank/data"] = Dataset{Mountpoint: ptr("srv/data")} },
			expectedError: `dataset "tank/data": mountpoint "srv/data" is not absolute`,
		},
		"a non-null mountpoint plus mountpoint in options is rejected": {
			mutate: func(c *Config) {
				c.Zfs.Datasets["tank/data"] = Dataset{Mountpoint: ptr("/srv/data"),
					Options: map[string]string{"mountpoint": "/elsewhere"}}
			},
			expectedError: `dataset "tank/data": mountpoint set as a field and in options (two owners)`,
		},
		"an inherited pool key in options is rejected": {
			mutate: func(c *Config) {
				c.Zfs.Datasets["tank/data"] = Dataset{Options: map[string]string{"encryption": "on"}}
			},
			expectedError: `dataset "tank/data": "encryption" is inherited from the pool root and must be omitted`,
		},
		"an unparseable deleted_at is rejected": {
			mutate: func(c *Config) {
				c.Zfs.Datasets["tank/data"] = Dataset{Options: map[string]string{DeletedAtProp: "soon"}}
			},
			expectedError: `dataset "tank/data": net.clan-destiny.fsflip:deleted_at: invalid date "soon": want an ISO 8601 date or RFC 3339 timestamp`,
		},
		"destroyNow without deleted_at is rejected": {
			mutate: func(c *Config) {
				c.Zfs.Datasets["tank/data"] = Dataset{DestroyNow: true}
			},
			expectedError: `dataset "tank/data": destroyNow requires net.clan-destiny.fsflip:deleted_at`,
		},
		"a property in both options and unsetOptions is rejected": {
			mutate: func(c *Config) {
				c.Zfs.Datasets["tank/data"] = Dataset{
					Options:      map[string]string{"recordsize": "1M"},
					UnsetOptions: []string{"recordsize"},
				}
			},
			expectedError: `dataset "tank/data": property "recordsize" is in both options and inherit/unsetOptions`,
		},
		"a duplicate mountpoint is rejected": {
			mutate: func(c *Config) {
				c.Zfs.Datasets["tank/b"] = Dataset{Mountpoint: ptr("/srv/data")}
			},
			expectedError: `datasets "tank/b" and "tank/data" both claim mountpoint "/srv/data"`,
		},
		"a bad grace period is rejected": {
			mutate:        func(c *Config) { c.DestroyGracePeriod = "soon" },
			expectedError: `destroyGracePeriod: invalid duration "soon": want a non-negative integer and a unit`,
		},
	}

	for name, test := range testCases {
		t.Run(name, func(t *testing.T) {
			cfg := base()
			test.mutate(&cfg)
			checkErr(t, Validate(cfg), test.expectedError)
		})
	}
}

func TestParseDuration(t *testing.T) {
	testCases := map[string]struct {
		in            string
		want          time.Duration
		expectedError string
	}{
		"seconds":           {in: "30s", want: 30 * time.Second},
		"minutes":           {in: "15m", want: 15 * time.Minute},
		"hours":             {in: "12h", want: 12 * time.Hour},
		"days":              {in: "90d", want: 90 * 24 * time.Hour},
		"weeks":             {in: "2w", want: 2 * 7 * 24 * time.Hour},
		"empty is rejected": {in: "", expectedError: `invalid duration ""`},
		"no unit rejected":  {in: "90", expectedError: `invalid duration "90": missing unit (want s/m/h/d/w)`},
		"bad unit rejected": {in: "90y", expectedError: `invalid duration "90y": unknown unit "y" (want s/m/h/d/w)`},
		"negative rejected": {in: "-1d", expectedError: `invalid duration "-1d": want a non-negative integer and a unit`},
	}

	for name, test := range testCases {
		t.Run(name, func(t *testing.T) {
			got, err := ParseDuration(test.in)
			checkErr(t, err, test.expectedError)
			if test.expectedError == "" {
				assert.Equal(t, test.want, got)
			}
		})
	}
}

func TestParseDate(t *testing.T) {
	testCases := map[string]struct {
		in            string
		want          time.Time
		expectedError string
	}{
		"an ISO 8601 date parses as midnight UTC": {
			in:   "2026-06-22",
			want: time.Date(2026, 6, 22, 0, 0, 0, 0, time.UTC),
		},
		"an RFC 3339 timestamp parses": {
			in:   "2026-06-22T13:45:00Z",
			want: time.Date(2026, 6, 22, 13, 45, 0, 0, time.UTC),
		},
		"garbage is rejected": {
			in:            "soon",
			expectedError: `invalid date "soon": want an ISO 8601 date or RFC 3339 timestamp`,
		},
	}

	for name, test := range testCases {
		t.Run(name, func(t *testing.T) {
			got, err := ParseDate(test.in)
			checkErr(t, err, test.expectedError)
			if test.expectedError == "" {
				assert.Equal(t, test.want, got)
			}
		})
	}
}
