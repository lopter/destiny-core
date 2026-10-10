# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The formatter configuration that every repository in this homelab shares.
#
# What belongs here is anything that needs no knowledge of the repository
# importing it: the formatters for languages all of them contain, and the file
# types none of them should format. Formatters that have to be told where the
# sources are, or that dereference this repository's packages, stay in this
# repository's own `flake.nix` instead.
#
# `inputs` arrives from the module system and is the *importing* flake's, not
# this one's, so a repository importing this module needs a `treefmt-nix` input
# of its own: `inputs.treefmt-nix.follows = "destiny-core/treefmt-nix";`
{ inputs, ... }:
{
  imports = [ inputs.treefmt-nix.flakeModule ];

  perSystem = {
    treefmt = {
      # Not `.git/config`: that is a directory only in the main worktree. In a
      # linked worktree `.git` is a file, and treefmt would fail to find the
      # project root.
      projectRootFile = "flake.nix";

      programs.deadnix.enable = true;
      programs.nixfmt.enable = true;
      programs.shellcheck.enable = true;

      settings.global.excludes = [
        "*.png"
        "*.jpeg"
        "*.gitignore"
        ".vscode/*"
        "*.toml"
        "*.age"
      ];
    };
  };
}
