# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{ ... }:
{
  perSystem =
    { config, pkgs, ... }:
    {
      packages.git-fetch-and-checkout = pkgs.writeShellApplication {
        name = "gfc";
        runtimeInputs = with pkgs; [ git ];
        text = ''
          branch="$(git rev-parse --abbrev-ref HEAD)"

          [ $# -ne 0 ] && {
            printf >&2 "Usage: gfc\n"
            printf >&2 "\n"
            printf >&2 'This will do "git fetch origin %s && git checkout -B %s origin/%s"\n' "$branch" "$branch" "$branch"
            exit 1;
          }

          git diff-index --quiet HEAD || {
            printf >&2 "You have uncommited changes that would be erased by this command\n"
            printf >&2 "Note that any commits in this branch not present in origin will be erased too\n"
            exit 1;
          }

          git fetch origin "$branch" && git checkout -B "$branch" "origin/$branch"
        '';
      };
      packages.n = pkgs.writeShellApplication {
        name = "n";
        runtimeInputs = with pkgs; [ nix ];
        text = ''
          new_args=()
          local_inputs=()
          for arg in "$@"; do {
            new_args+=("$arg");
            [ "$arg" = "flake" ] && {
              local_inputs+=(
                "--override-input" "destiny-core" "../destiny-core"
                "--override-input" "destiny-config" "../destiny-config"
                "--override-input" "clan-core" "../../src/nix/clan-core"
              );
            };
          }; done
          new_args+=("''${local_inputs[@]}");
          echo "nix" "''${new_args[@]}"
          exec nix "''${new_args[@]}"
        '';
      };
      packages.vault-shell = pkgs.writeShellScriptBin "vault-shell" ''
        cleanup() {
          shred -f ~/.vault-token ~/.bao-token
          rm -vf ~/.vault-token ~/.bao-token
        }
        trap cleanup EXIT INT QUIT TERM
        bao login
        PS1="\n(vault) ''${PS1:2}" $SHELL -i
      '';

      # Useful in the installer when nixos-enter is not cutting it:
      packages.chroot-enter =
        with pkgs;
        writeShellApplication {
          name = "chroot-enter";
          text = ''
            #!${lib.getExe' bash "sh"} -x

            target="''${1:-"/mnt"}"
            mount --bind /proc "$target/proc"
            mount --bind /sys "$target/sys"
            mount --bind /dev "$target/dev"
            mount --bind /dev/pts "$target/dev/pts"
            mount --bind /run "$target/run"
            chroot /mnt /bin/sh
          '';
          runtimeInputs = [
            bash
            coreutils
            util-linux
          ];
        };

      # Runs a program in a bubblewrap sandbox that only exposes what an AI
      # coding agent needs. CLAUDE_SANDBOX_BWRAP_ARGS is a newline-separated
      # list of extra bwrap arguments for wrappers that need more (see
      # claude-desktop-sandbox below); they come after the binds below so that
      # they can bind into the private $HOME and /run/user/$UID.
      packages.claude-sandbox = pkgs.writeShellApplication {
        name = "claude-sandbox";
        runtimeInputs = with pkgs; [ bubblewrap ];
        text = ''
          : "''${SHARED_CLAUDE_TMP:?"Please set SHARED_CLAUDE_TMP to a directory you wanna share with claude."}"

          extra_args=()
          if [ -n "''${CLAUDE_SANDBOX_BWRAP_ARGS:-}" ]; then
              mapfile -t extra_args <<< "$CLAUDE_SANDBOX_BWRAP_ARGS"
          fi

          exec bwrap \
              --ro-bind /nix /nix \
              --ro-bind /etc /etc \
              --ro-bind /run /run \
              --ro-bind /bin /bin \
              --ro-bind /usr/bin /usr/bin \
              --proc /proc \
              --dev /dev \
              --dev-bind-try /dev/kvm /dev/kvm \
              --tmpfs "$HOME" \
              --tmpfs "/run/user/$(id -u)" \
              --bind "$SHARED_CLAUDE_TMP" /tmp \
              --bind "$HOME/../syncthing/archives/claude" "$HOME/archives/claude" \
              --bind "$HOME/../syncthing/archives/projs" "$HOME/archives/projs" \
              --bind "$HOME/../syncthing/archives/snippets" "$HOME/archives/snippets" \
              --bind "$HOME/.cache" "$HOME/.cache" \
              --bind-try "$HOME/src" "$HOME/src" \
              --bind-try "$HOME/projs" "$HOME/projs" \
              --bind-try "$HOME/.claude" "$HOME/.claude" \
              --bind-try "$HOME/.claude.json" "$HOME/.claude.json" \
              --bind-try "$HOME/.codex" "$HOME/.codex" \
              --ro-bind "$HOME/.ssh/config" "$HOME/.ssh/config" \
              --ro-bind-try "$HOME/.ssh/known_hosts" "$HOME/.ssh/known_hosts" \
              --ro-bind-try "$HOME/.config/apm" "$HOME/.config/apm" \
              --ro-bind-try "$HOME/.config/direnv" "$HOME/.config/direnv" \
              --ro-bind-try "$HOME/.config/git" "$HOME/.config/git" \
              --ro-bind-try "$HOME/.config/nix" "$HOME/.config/nix" \
              --ro-bind-try "$HOME/.gitconfig" "$HOME/.gitconfig" \
              --ro-bind-try "$HOME/.local/state/nix" "$HOME/.local/state/nix" \
              --ro-bind-try "$HOME/.nix-profile" "$HOME/.nix-profile" \
              "''${extra_args[@]}" \
              --unshare-pid \
              --die-with-parent \
              -- "$@"
        '';
      };

      # Runs claude-desktop (Electron) through claude-sandbox. Beyond what the
      # sandbox exposes it needs the Wayland socket (a read-only bind is enough
      # to connect, and the compositor remains the isolation boundary), the GPU
      # render nodes, and a persistent ~/.config/Claude since the sandbox's
      # $HOME is a tmpfs. The session D-Bus is deliberately left out: without
      # it Electron falls back to its "basic" safeStorage backend instead of
      # KWallet, and the sandbox does not get to talk to every service on the
      # bus. Like `claude-sandbox claude`, this looks claude-desktop up on
      # PATH: bwrap inherits the environment, so the caller can put it there
      # with a wrapper instead of installing it in ~/.nix-profile, where it
      # would also be an unsandboxed entry point.
      packages.claude-desktop-sandbox = pkgs.writeShellApplication {
        name = "claude-desktop-sandbox";
        text = ''
          runtime_dir="''${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
          wayland_socket="$runtime_dir/''${WAYLAND_DISPLAY:-wayland-0}"
          config_dir="''${XDG_CONFIG_HOME:-$HOME/.config}/Claude"

          [ -S "$wayland_socket" ] || {
              printf >&2 "%s: no Wayland socket at %s; claude-desktop must be started from a Wayland session\n" \
                  "$(basename "$0")" "$wayland_socket"
              exit 1
          }
          mkdir -p "$config_dir"

          CLAUDE_SANDBOX_BWRAP_ARGS="$(printf '%s\n' \
              --ro-bind "$wayland_socket" "$wayland_socket" \
              --dev-bind-try /dev/dri /dev/dri \
              --bind "$config_dir" "$config_dir" \
          )"
          export CLAUDE_SANDBOX_BWRAP_ARGS
          exec ${pkgs.lib.getExe config.packages.claude-sandbox} claude-desktop "$@"
        '';
      };

      packages.ssh-untrusted = pkgs.writeShellApplication {
        name = "ssh-untrusted";
        runtimeInputs = with pkgs; [ openssh ];
        text = ''
          exec ssh \
            -o ForwardAgent=no                  \
            -o GlobalKnownHostsFile=/dev/null   \
            -o StrictHostKeyChecking=no         \
            -o UserKnownHostsFile=/dev/null     \
            "$@"
        '';
      };

      packages.scp-untrusted = pkgs.writeShellApplication {
        name = "scp-untrusted";
        runtimeInputs = with pkgs; [ openssh ];
        text = ''
          exec scp \
            -o ForwardAgent=no                  \
            -o GlobalKnownHostsFile=/dev/null   \
            -o StrictHostKeyChecking=no         \
            -o UserKnownHostsFile=/dev/null     \
            "$@"
        '';
      };

      # Useful in the installer to mount filesystems for a specific nixos configuration:
      packages.mount-mnt =
        with pkgs;
        writeShellApplication {
          name = "mount-mnt";
          text = ''
            #!${lib.getExe' bash "sh"}

            [ $# -eq 2 ] || {
              printf >&2 "Usage: %s flake_path hostname\n" "$(basename "$0")"
              exit 1;
            }

            flake_path="$1"
            hostname="$2"

            pvscan
            vgchange -a y

            nix eval --json "''${flake_path}#nixosConfigurations.''${hostname}.config.fileSystems" \
              | jq -r '
                to_entries
                    | map("mount -o \(.value.options | join(",")) \(.value.device) /mnt\(.key)")
                    | .[]
              ' \
              | ${lib.getExe' bash "sh"} -x
          '';
          runtimeInputs = [
            bash
            jq
            nix
            lvm2
          ];
        };
    };
}
