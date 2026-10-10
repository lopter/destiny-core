// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

package fsflip

import (
	"io"
	"log/slog"
	"testing"

	"github.com/stretchr/testify/assert"

	"clan-destiny.net/fsflip/internal/plan"
	"clan-destiny.net/fsflip/internal/zfs"
)

func TestExecuteExitCode(t *testing.T) {
	discard := slog.New(slog.NewTextHandler(io.Discard, nil))

	skip := plan.Op{Kind: plan.OpSkipTransient, Dataset: "tank/a", Reason: "pool not imported"}
	createOK := plan.Op{Kind: plan.OpCreate, Dataset: "tank/ok"}
	createBad := plan.Op{Kind: plan.OpCreate, Dataset: "tank/bad"}
	unmount := plan.Op{Kind: plan.OpUnmount, Dataset: "tank/busy"}
	warn := plan.Op{Kind: plan.OpWarn, Dataset: "tank/w", Reason: "refused"}

	testCases := map[string]struct {
		ops      []plan.Op
		setup    func(*zfs.Fake)
		dry      bool
		want     ExitCode
		noMutate bool // assert the runner was not touched
	}{
		"a clean run yields OK": {
			ops:  []plan.Op{createOK, warn},
			want: ExitOK,
		},
		"a transient skip alone yields TempFail": {
			ops:  []plan.Op{skip},
			want: ExitTempFail,
		},
		"a busy unmount is transient": {
			ops:   []plan.Op{unmount},
			setup: func(f *zfs.Fake) { f.UnmountBusy["tank/busy"] = true },
			want:  ExitTempFail,
		},
		"a hard op failure outranks a transient skip": {
			ops:   []plan.Op{skip, createBad},
			setup: func(f *zfs.Fake) { f.FailOn["create:tank/bad"] = true },
			want:  ExitErr,
		},
		"a dry run mutates nothing and yields OK": {
			ops:      []plan.Op{createBad},
			setup:    func(f *zfs.Fake) { f.FailOn["create:tank/bad"] = true },
			dry:      true,
			want:     ExitOK,
			noMutate: true,
		},
	}

	for name, test := range testCases {
		t.Run(name, func(t *testing.T) {
			f := zfs.NewFake()
			if test.setup != nil {
				test.setup(f)
			}
			got := execute(f, test.ops, test.dry, discard)
			assert.Equal(t, test.want, got)
			if test.noMutate {
				assert.Empty(t, f.Calls)
			}
		})
	}
}
