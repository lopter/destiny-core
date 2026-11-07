# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    { config, pkgs, ... }:
    let
      hass-pam-authenticate = pkgs.python3Packages.buildPythonApplication {
        pname = "hass-pam-authenticate";
        src = ./.;
        version = "1.0.0-rc.1";
        pyproject = true;

        build-system = with pkgs.python3Packages; [
          setuptools
          setuptools-scm
        ];

        dependencies = [
          config.packages.common
        ]
        ++ (with pkgs.python3Packages; [
          click
          python-pam
        ]);

        propagatedBuildInputs = with pkgs; [
          coreutils
        ];

        nativeCheckInputs = with pkgs.python3Packages; [
          dobles
          pytestCheckHook
        ];
      };
    in
    {
      packages.hass-pam-authenticate = hass-pam-authenticate;
      devShells.hass-pam-authenticate = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          hass-pam-authenticate
        ];
      };
    };
}
