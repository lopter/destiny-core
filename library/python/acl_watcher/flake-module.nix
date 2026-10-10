# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { pkgs, ... }:
    {
      packages.acl-watcher =
        with pkgs.python3Packages;
        buildPythonApplication {
          pname = "acl-watcher";
          src = ./.;
          version = "1.0.0-rc.1";
          doCheck = false;
          pyproject = true;

          build-system = [
            setuptools
            setuptools-scm
          ];

          dependencies = [
            click
            pywatchman
          ];

          propagatedBuildInputs = with pkgs; [
            acl
          ];
        };
    };
}
