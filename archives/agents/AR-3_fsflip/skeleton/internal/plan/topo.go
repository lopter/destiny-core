// SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

package plan

import (
	"cmp"
	"slices"
	"strings"
)

// topoSort orders dataset names so a parent always precedes its children. The
// names form a tree by their <pool>/<path> hierarchy (no cycles possible), so a
// sort by depth then lexically is a valid topological order; reverse it for the
// children-first deletion pass. It sorts in place — callers pass a slice they
// own (e.g. freshly collected from maps.Keys).
func topoSort(names []string) []string {
	slices.SortFunc(names, func(a, b string) int {
		if d := cmp.Compare(strings.Count(a, "/"), strings.Count(b, "/")); d != 0 {
			return d
		}
		return cmp.Compare(a, b)
	})
	return names
}
