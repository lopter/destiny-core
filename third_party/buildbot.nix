# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# Replace the buildbot 4.3.0 of nixpkgs with buildbot 4.4.0a1.
#
# `library/python/buildbot` type checks only against 4.4, which adds
# `buildbot.interfaces.IMaybeRenderableType` and uses it in the step and
# scheduler annotations.
#
# 4.4.0a1 is not on PyPI. The plugins come from the GitHub release assets,
# which contain the built web assets. Thus nothing here builds JavaScript.

let
  version = "4.4.0a1";

  # The master and the worker build from the repository tarball. The plugins
  # build from the sdists of the release.
  srcHashes = {
    repo = "sha256-Jouz/2vhf0ygY5HAe9LP+hbr3uNOq+F/EMI8QVGVi2Y=";
    buildbot_www = "sha256-oPtRMBpjOYLYvPZhi91XQ6RZlYCnGnjXoaHHbhRjD6g=";
    buildbot_console_view = "sha256-j3er+MvMzAtUS84e4E9I5Mv00uTqo4xpZDLG0vB+t3A=";
    buildbot_waterfall_view = "sha256-ltUTj5dhefAlWyrMb414T6fNmsATm4tdIye/8cKW4FI=";
    buildbot_grid_view = "sha256-jnCiin1jKQr8ks38Bd3bMkoHk7nF11jIddbgE/AufEo=";
    buildbot_wsgi_dashboards = "sha256-/cr0y+wMN8iB0qhSa+nPohgACT5ZSaJ16CboE2bYSVk=";
    buildbot_badges = "sha256-UCak5aoW5jJbHB5b23FJAb4fD1NnuX9q2yV8K4EE6+A=";
  };
in
final: prev: {
  buildbotPackages = prev.buildbotPackages.overrideScope (
    bbFinal: bbPrev:
    let
      inherit (final) lib;
      py = bbFinal.python.pkgs;

      src = final.fetchFromGitHub {
        owner = "buildbot";
        repo = "buildbot";
        rev = "v${version}";
        hash = srcHashes.repo;
      };

      # 4.4 uses setuptools-scm, which reads the version from the git history.
      # The tarball has no history, thus we give the version.
      scmVersion = {
        build-system = [
          py.setuptools
          py.setuptools-scm
        ];
        env.SETUPTOOLS_SCM_PRETEND_VERSION = version;
      };

      # Buildbot finds each web application through the `buildbot.www`
      # entry point group. A plugin that is not installed removes that part
      # of the web interface.
      mkPlugin =
        {
          pname,
          dependencies ? [ ],
        }:
        py.buildPythonPackage (
          scmVersion
          // {
            inherit pname version dependencies;
            pyproject = true;

            src = final.fetchurl {
              url = "https://github.com/buildbot/buildbot/releases/download/v${version}/${pname}-${version}.tar.gz";
              hash = srcHashes.${pname};
            };

            # The plugins depend on buildbot, and buildbot depends on the
            # plugins. `buildbot-full` puts both in one environment, thus we
            # can remove this dependency.
            pythonRemoveDeps = [ "buildbot" ];

            doCheck = false; # The sdists contain no tests.

            meta = {
              homepage = "https://buildbot.net/";
              license = lib.licenses.gpl2Only;
              teams = [ lib.teams.buildbot ];
            };
          }
        );
    in
    {
      buildbot = bbPrev.buildbot.overridePythonAttrs (
        _:
        scmVersion
        // {
          inherit src version;

          # We apply none of the three nixpkgs patches.
          # `buildbot_worker_no_pythonpath_merging.patch` has nothing to remove
          # in 4.4. The other two do not apply. Nothing here configures a
          # `DockerLatentWorker` registry, and the upstream tests do not run.
          #
          # The first patch is buildbot/buildbot#9266. Without it,
          # `buildbot.test` imports setuptools, and the step tests need
          # `buildbot.test.steps`. Remove the patch when `rev` includes it.
          #
          # The second patch: when a worker disconnects while the master
          # attaches it, PB never calls the logout, so the master keeps the
          # dead connection. Each later login of the worker then fails in the
          # arbitration of the duplicate connection, until the master restarts.
          patches = [
            (final.fetchpatch {
              name = "buildbot-test-drop-setuptools-import.patch";
              url = "https://github.com/buildbot/buildbot/commit/1a1b9f21cdd8da848fc259674d264e8ed296853c.patch";
              hash = "sha256-F3g//dZkAMv/Q4hKwTPMDqzG6MbzpqvdsIQOSUhK0VQ=";
            })
            ./buildbot_pb_detach_lost_broker.patch
          ];

          # The upstream suite takes about one hour and tests an alpha release.
          # The type check of `library/python/buildbot` tests the interfaces
          # that we use.
          doCheck = false;

          # 4.4 removed `buildbot-pkg`, which was a check input.
          nativeCheckInputs = [ ];

          pythonImportsCheck = [
            "buildbot"
            "buildbot.interfaces"
            "buildbot.test.steps"
          ];

          postPatch = ''
            cd master
            touch buildbot/py.typed
            substituteInPlace buildbot/scripts/logwatcher.py \
              --replace-fail '/usr/bin/tail' "$(type -P tail)"
          '';
        }
      );

      # The worker uses the `src` and `version` of the master above.
      buildbot-worker = bbPrev.buildbot-worker.overridePythonAttrs (
        oldAttrs:
        scmVersion
        // {
          patches = [ ];

          # 4.4 reads the worker version through `importlib.metadata`, and
          # always requires the backport.
          #
          # Also pull in `twisted.optional-dependencies.tls` for TLS support.
          dependencies =
            oldAttrs.dependencies ++ [ py.importlib-metadata ] ++ py.twisted.optional-dependencies.tls;

          postPatch = ''
            cd worker
            touch buildbot_worker/py.typed
            substituteInPlace buildbot_worker/scripts/logwatcher.py \
              --replace-fail /usr/bin/tail "${final.coreutils}/bin/tail"
          '';
        }
      );

      # 4.4 removed the `pkg/` directory, and the plugins do not use it.
      buildbot-pkg = throw (
        "buildbot-pkg does not exist at buildbot ${version}: upstream deleted the "
        + "pkg/ directory and the plugins now build with setuptools-scm directly. "
        + "Drop the buildbot-pkg dependency from whatever asked for it."
      );

      buildbot-plugins = lib.recurseIntoAttrs {
        www = mkPlugin { pname = "buildbot_www"; };
        console-view = mkPlugin { pname = "buildbot_console_view"; };
        waterfall-view = mkPlugin { pname = "buildbot_waterfall_view"; };
        grid-view = mkPlugin { pname = "buildbot_grid_view"; };
        wsgi-dashboards = mkPlugin { pname = "buildbot_wsgi_dashboards"; };
        badges = mkPlugin {
          pname = "buildbot_badges";
          dependencies = with py; [
            cairocffi
            cairosvg
            jinja2
            klein
          ];
        };
      };
    }
  );

  # nixpkgs exports these names from the scope at the top level. Export them
  # from the new scope too, or they stay at 4.3.0. `buildbot-ui` and
  # `buildbot-full` use `withPlugins` in the scope, thus they follow the
  # overrides.
  inherit (final.buildbotPackages)
    buildbot
    buildbot-ui
    buildbot-full
    buildbot-plugins
    buildbot-worker
    ;
}
