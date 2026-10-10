# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The REUSE specification <https://reuse.software> as a flake check: it runs
# `reuse lint`, which fails when any file in the tree does not say what its
# licence is.
#
# This belongs in `checks` and not in the treefmt configuration: it is a linter,
# it has nothing to rewrite, and the existing treefmt block holds formatters
# only. What it is for is drift — a file committed without licence metadata is
# how a tree goes back to being ambiguous about its own terms, one commit at a
# time, and this is what notices.
#
# Nothing here is specific to this repository, which is why it is a module: the
# other two can import it unchanged.
{ self, ... }:
{
  perSystem =
    { pkgs, ... }:
    {
      # `self` is the tracked tree, which is the file set `reuse lint` should be
      # judging: it is what a recipient of the repository actually gets.
      checks.reuse-software = pkgs.runCommand "reuse-lint" { nativeBuildInputs = [ pkgs.reuse ]; } ''
        reuse --root ${self} lint | tee "$out"
      '';
    };
}
