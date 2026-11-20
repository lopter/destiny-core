# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  perSystem =
    {
      config,
      lib,
      pkgs,
      ...
    }:
    let
      buildbot-master = pkgs.callPackage ./package.nix {
        clan-destiny-buildbot-common = config.packages.buildbot-common;
        clan-destiny-deploy-agent = config.packages.deploy-agent;
        # nixpkgs packages buildbot as an application, which a Python package
        # cannot depend on. The buildbot NixOS module does the same conversion.
        buildbotModule = pkgs.python3Packages.toPythonModule pkgs.buildbot;
      };

      # The settings of `tests/fixtures.py`, for the checks below.
      codebaseSettings = pkgs.writeText "clan-destiny-codebase.json" (
        builtins.toJSON {
          repository = "gitolite@git.example.invalid:clan-destiny";
          tables = {
            ownershipPath = "${./tests/data/ownership.json}";
            signingPoliciesPath = "${./tests/data/signing-policies.json}";
          };
          services = {
            evaluatorSocketPath = "/run/clan-evaluator/sock";
            evaluatorClientTimeoutSec = 7995;
            evaluatorStepMaxTimeSec = 8055;
          };
          signer = {
            host = "nsrv-bbb-signer";
            user = "clan-signer";
            identityPath = "/run/credentials/signer-caller";
            knownHostsPath = "/etc/ssh/ssh_known_hosts";
          };
          deploy = {
            master = {
              identityPath = "/run/credentials/master-deploy";
              knownHostsPath = "/etc/ssh/ssh_known_hosts";
            };
            worker = {
              identityPath = "/run/credentials/worker-deploy";
              knownHostsPath = "/etc/ssh/ssh_known_hosts";
            };
          };
        }
      );
      masterSettings = {
        web = {
          url = "https://buildbot.example.invalid/";
          title = "clan-destiny";
          titleUrl = "https://example.invalid/";
          socketPath = "/run/buildbot-master/www.sock";
          authHeader = "X-Forwarded-User";
          allowAnonymousRead = false;
          emailDomain = "example.invalid";
        };
        database.url = "postgresql+psycopg2:///buildbot-master?host=/run/postgresql";
        workers = {
          pb = {
            port = 62000;
            certChainPath = "/run/credentials/pb-cert.pem";
            keyPath = "/run/credentials/pb-key.pem";
          };
          local.host = "nsrv-aaa-master";
          latent = {
            host = "wks-aaa-builder";
            passwordPath = "/run/credentials/worker-password";
            wakeOnLan = {
              mac = "00:11:22:33:44:55";
              interface = "eth0";
            };
          };
        };
        changeSource.passwordPath = "/run/credentials/change-source-password";
        host = {
          machine = "nsrv-aaa-shared";
          installedGenerationPath = "/run/buildbot-master-generation/installed";
        };
        codebases.clan-destiny = "${codebaseSettings}";
      };
    in
    {
      apps.buildbot-master.type = "app";
      apps.buildbot-master.program = "${buildbot-master}/bin/clan-destiny-buildbot-master";

      packages.buildbot-master = buildbot-master;

      # A valid configuration builds, and an invalid one fails the build.
      checks.buildbot-master-write-config = buildbot-master.writeConfig {
        name = "buildbot-master.json";
        config = masterSettings;
      };
      checks.buildbot-master-write-config-invalid = pkgs.testers.testBuildFailure' {
        drv = buildbot-master.writeConfig {
          name = "buildbot-master.json";
          config = lib.recursiveUpdate masterSettings {
            # nginx drops a header name with an underscore.
            web.authHeader = "X_Forwarded_User";
          };
        };
        # click exits with 2 for a bad parameter.
        expectedBuilderExitCode = 2;
        expectedBuilderLogEntries = [ "Invalid value for '--settings'" ];
      };

      devShells.buildbot-master = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy
        ]
        # When `doCheck` is set, `nativeBuildInputs` also contains the
        # test dependencies.
        ++ buildbot-master.nativeBuildInputs
        ++ buildbot-master.propagatedBuildInputs;

        shellHook = # bash
          ''
            export GIT_ROOT="$(git rev-parse --show-toplevel)"
            export PKG_ROOT="$GIT_ROOT/library/python/buildbot/master"
            export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
            export PATH="$PKG_ROOT/bin":"$PATH"
          '';
      };
    };
}
