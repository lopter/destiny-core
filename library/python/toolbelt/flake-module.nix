{
  perSystem =
    { pkgs, inputs', ... }:
    let
      toolbelt = pkgs.python3Packages.buildPythonApplication {
        pname = "clan-destiny";
        src = ./.;
        version = "1.0.0-rc.1";
        pyproject = true;

        build-system = with pkgs.python3Packages; [
          setuptools
        ];

        dependencies = with pkgs.python3Packages; [
          boto3
          click
          ovh
          pexpect
          pillow
          pymupdf
          pyyaml
          weasyprint
        ];

        nativeBuildInputs = [ pkgs.installShellFiles ];

        nativeCheckInputs = [
          pkgs.python3Packages.boto3-stubs
          pkgs.python3Packages.types-pyyaml
        ];

        propagatedBuildInputs = with pkgs; [
          cfssl

          (inputs'.nixpkgs-unfree.legacyPackages.vault.overrideAttrs (_prev: {
            doCheck = false;
          }))

          inputs'.clan-core.packages.clan-cli

          openssh # ssh-keygen (`backups init-ca`); ssh/scp (`udm reconcile`)

          pass
        ];

        postInstall = ''
          installShellCompletion --cmd clan-destiny \
            --bash <(_CLAN_DESTINY_COMPLETE=bash_source $out/bin/clan-destiny) \
            --zsh <(_CLAN_DESTINY_COMPLETE=zsh_source $out/bin/clan-destiny) \
            --fish <(_CLAN_DESTINY_COMPLETE=fish_source $out/bin/clan-destiny)
        '';
      };
    in
    {
      packages.toolbelt = toolbelt;
      devShells.toolbelt = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.python3Packages.ipython
          pkgs.python3Packages.mypy

          toolbelt.nativeBuildInputs
          toolbelt.propagatedBuildInputs
        ];

        shellHook = ''
          export GIT_ROOT="$(git rev-parse --show-toplevel)"
          export PKG_ROOT="$GIT_ROOT/library/python/toolbelt"
          export PYTHONPATH="$PKG_ROOT''${PYTHONPATH:+:$PYTHONPATH:}"
          export PATH="$PKG_ROOT/bin":"$PATH"
        '';
      };
    };
}
