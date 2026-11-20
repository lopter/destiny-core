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

      packages.claude-sandbox = pkgs.writeShellApplication {
        name = "claude-sandbox";
        runtimeInputs = with pkgs; [
          bubblewrap
          coreutils
          gawk
          gnused
          passt
        ];
        text = ''
          : "''${SHARED_CLAUDE_TMP:?"Please set SHARED_CLAUDE_TMP to a directory you wanna share with claude."}"

          # Link-local address that pasta forwards to the host resolver.
          dns_forward=169.254.1.1

          # pasta does not give file descriptors other than stdio to its
          # command, and maps the user to uid 0. Thus this script runs again
          # under pasta with the host uid and gid, and only then starts bwrap.
          if [ -z "''${_CLAUDE_SANDBOX_UID:-}" ]; then
              [ -c /dev/net/tun ] || {
                  printf >&2 "%s: /dev/net/tun is missing, pasta needs it to give the sandbox its own network namespace\n" "$(basename "$0")"
                  exit 1
              }
              dns_host="$(awk '$1 == "nameserver" { print $2; exit }' /etc/resolv.conf)"
              [ -n "$dns_host" ] || {
                  printf >&2 "%s: no nameserver in /etc/resolv.conf, the sandbox needs one to resolve names\n" "$(basename "$0")"
                  exit 1
              }

              _CLAUDE_SANDBOX_UID="$(id -u)"
              _CLAUDE_SANDBOX_GID="$(id -g)"
              export _CLAUDE_SANDBOX_UID _CLAUDE_SANDBOX_GID
              exec pasta \
                  --config-net \
                  --quiet \
                  --tcp-ports none \
                  --udp-ports none \
                  --tcp-ns none \
                  --udp-ns none \
                  --map-host-loopback none \
                  --dns-forward "$dns_forward" \
                  --dns-host "$dns_host" \
                  -- "''${BASH_SOURCE[0]}" "$@"
          fi
          uid="$_CLAUDE_SANDBOX_UID"
          gid="$_CLAUDE_SANDBOX_GID"
          unset _CLAUDE_SANDBOX_UID _CLAUDE_SANDBOX_GID

          resolv_conf_path="$(realpath /etc/resolv.conf)"
          resolv_conf="$(sed '/^nameserver/d' /etc/resolv.conf; printf 'nameserver %s\n' "$dns_forward")"

          current_system="$(readlink /run/current-system)" || {
              printf >&2 "%s: /run/current-system is not a symlink, this sandbox expects a NixOS host\n" "$(basename "$0")"
              exit 1
          }

          extra_args=()
          if [ -n "''${CLAUDE_SANDBOX_BWRAP_ARGS:-}" ]; then
              mapfile -t extra_args <<< "$CLAUDE_SANDBOX_BWRAP_ARGS"
          fi

          run_args=()
          if [ -n "''${CLAUDE_SANDBOX_RUN_PATHS:-}" ]; then
              mapfile -t run_paths <<< "$CLAUDE_SANDBOX_RUN_PATHS"
              for run_path in "''${run_paths[@]}"; do
                  [ -n "$run_path" ] || continue
                  run_path="$(realpath --canonicalize-missing --no-symlinks "$run_path")"
                  case "$run_path" in
                      /run/*) ;;
                      *)
                          printf >&2 "%s: %s in CLAUDE_SANDBOX_RUN_PATHS is not under /run, use CLAUDE_SANDBOX_BWRAP_ARGS to expose other paths\n" \
                              "$(basename "$0")" "$run_path"
                          exit 1
                          ;;
                  esac
                  run_args+=(--ro-bind-try "$run_path" "$run_path")
              done
          fi

          # "--symlink ../run /var/run": glibc finds the nscd socket through /var/run.
          exec bwrap \
              --unshare-user \
              --uid "$uid" \
              --gid "$gid" \
              --ro-bind /nix /nix \
              --ro-bind /etc /etc \
              --tmpfs /run \
              --symlink "$current_system" /run/current-system \
              --ro-bind /run/wrappers /run/wrappers \
              --ro-bind /run/nscd /run/nscd \
              --symlink ../run /var/run \
              --ro-bind-data 3 "$resolv_conf_path" \
              "''${run_args[@]}" \
              --ro-bind /bin /bin \
              --ro-bind /usr/bin /usr/bin \
              --proc /proc \
              --dev /dev \
              --dev-bind-try /dev/kvm /dev/kvm \
              --tmpfs "$HOME" \
              --tmpfs "/run/user/$uid" \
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
              -- "$@" \
              3<<< "$resolv_conf"
        '';
      };

      packages.claude-gui-sandbox = pkgs.writeShellApplication {
        name = "claude-gui-sandbox";
        text = ''
          runtime_dir="''${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
          wayland_socket="$runtime_dir/''${WAYLAND_DISPLAY:-wayland-0}"

          [ -S "$wayland_socket" ] || {
              printf >&2 "%s: no Wayland socket at %s; start this from a Wayland session, or use claude-sandbox if no window is needed\n" \
                  "$(basename "$0")" "$wayland_socket"
              exit 1
          }

          CLAUDE_SANDBOX_BWRAP_ARGS="$(printf '%s\n' \
              ''${CLAUDE_SANDBOX_BWRAP_ARGS:+"$CLAUDE_SANDBOX_BWRAP_ARGS"} \
              --ro-bind "$wayland_socket" "$wayland_socket" \
              --dev-bind-try /dev/dri /dev/dri \
          )"
          export CLAUDE_SANDBOX_BWRAP_ARGS

          CLAUDE_SANDBOX_RUN_PATHS="$(printf '%s\n' \
              ''${CLAUDE_SANDBOX_RUN_PATHS:+"$CLAUDE_SANDBOX_RUN_PATHS"} \
              /run/opengl-driver \
              /run/opengl-driver-32 \
          )"
          export CLAUDE_SANDBOX_RUN_PATHS
          exec ${pkgs.lib.getExe config.packages.claude-sandbox} "$@"
        '';
      };

      packages.claude-desktop-sandbox = pkgs.writeShellApplication {
        name = "claude-desktop-sandbox";
        text = ''
          # claude-desktop (Electron) needs a persistent ~/.config/Claude.
          config_dir="''${XDG_CONFIG_HOME:-$HOME/.config}/Claude"

          mkdir -p "$config_dir"

          CLAUDE_SANDBOX_BWRAP_ARGS="$(printf '%s\n' \
              ''${CLAUDE_SANDBOX_BWRAP_ARGS:+"$CLAUDE_SANDBOX_BWRAP_ARGS"} \
              --bind "$config_dir" "$config_dir" \
          )"
          export CLAUDE_SANDBOX_BWRAP_ARGS
          exec ${pkgs.lib.getExe config.packages.claude-gui-sandbox} claude-desktop "$@"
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
