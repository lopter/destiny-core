# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# shellcheck shell=bash

: "${SHARED_CLAUDE_TMP:?"Please set SHARED_CLAUDE_TMP to a directory you wanna share with claude."}"

# Link-local address that pasta forwards to the host resolver.
dns_forward=169.254.1.1

# pasta does not give file descriptors other than stdio to its
# command, and maps the user to uid 0. Thus this script runs again
# under pasta with the host uid and gid, and only then starts bwrap.
if [ -z "${_CLAUDE_SANDBOX_UID:-}" ]; then
    [ -c /dev/net/tun ] || {
        printf >&2 "%s: /dev/net/tun is missing, pasta needs it to give the sandbox its own network namespace\n" "$(basename "$0")"
        exit 1
    }
    dns_host="$(awk '$1 == "nameserver" { print $2; exit }' /etc/resolv.conf)"
    [ -n "$dns_host" ] || {
        printf >&2 "%s: no nameserver in /etc/resolv.conf, the sandbox needs one to resolve names\n" "$(basename "$0")"
        exit 1
    }
    # bwrap cannot create the mount point of ~/projs/agents in the read-only
    # ~/projs.
    if [ -d "$HOME/projs" ]; then
        mkdir -p "$HOME/projs/agents"
    fi
    mkdir -p "$HOME/.cache/claude-sandbox"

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
        -- "${BASH_SOURCE[0]}" "$@"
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
if [ -n "${CLAUDE_SANDBOX_BWRAP_ARGS:-}" ]; then
    mapfile -t extra_args <<< "$CLAUDE_SANDBOX_BWRAP_ARGS"
fi

run_args=()
if [ -n "${CLAUDE_SANDBOX_RUN_PATHS:-}" ]; then
    mapfile -t run_paths <<< "$CLAUDE_SANDBOX_RUN_PATHS"
    for run_path in "${run_paths[@]}"; do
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

# ssh refuses a file that Include loads if its owner is not root or the
# user. Root is not mapped in the sandbox, thus give copies owned by the
# user in place of these files.
declare -A ssh_includes=()
ssh_args=()
ssh_bind_includes() {
    local config="$1" pattern path fd
    while read -r pattern; do
        case "$pattern" in
            /*) ;;
            *) pattern="/etc/ssh/$pattern" ;;
        esac
        # The glob expansion is necessary. A pattern without a match stays as
        # is, and the -f test skips it.
        # shellcheck disable=SC2086
        for path in $pattern; do
            if [ ! -f "$path" ] || [ -n "${ssh_includes["$path"]:-}" ]; then
                continue
            fi
            ssh_includes["$path"]=1
            exec {fd}<"$path"
            ssh_args+=(--ro-bind-data "$fd" "$path")
            ssh_bind_includes "$path"
        done
    done < <(awk '
        match(tolower($0), /^[ \t]*include([ \t]*=[ \t]*|[ \t]+)/) {
            n = split(substr($0, RLENGTH + 1), patterns)
            for (i = 1; i <= n; i++) print patterns[i]
        }
    ' "$config")
}
ssh_system_config=/etc/ssh/ssh_config
ssh_bind_includes "$ssh_system_config"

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
    "${ssh_args[@]}" \
    "${run_args[@]}" \
    --ro-bind /bin /bin \
    --ro-bind /usr/bin /usr/bin \
    --proc /proc \
    --dev /dev \
    --dev-bind-try /dev/kvm /dev/kvm \
    --tmpfs "$HOME" \
    --tmpfs "/run/user/$uid" \
    --bind "$SHARED_CLAUDE_TMP" /tmp \
    --setenv TMPDIR /tmp \
    --bind "$HOME/../syncthing/archives/claude" "$HOME/archives/claude" \
    --bind "$HOME/../syncthing/archives/projs" "$HOME/archives/projs" \
    --bind "$HOME/../syncthing/archives/snippets" "$HOME/archives/snippets" \
    --bind "$HOME/.cache/claude-sandbox" "$HOME/.cache" \
    --bind-try "$HOME/src" "$HOME/src" \
    --ro-bind-try "$HOME/projs" "$HOME/projs" \
    --bind-try "$HOME/projs/agents" "$HOME/projs/agents" \
    --bind-try "$HOME/.claude" "$HOME/.claude" \
    --bind-try "$HOME/.claude.json" "$HOME/.claude.json" \
    --bind-try "$HOME/.codex" "$HOME/.codex" \
    --ro-bind-try "$HOME/.config/apm" "$HOME/.config/apm" \
    --ro-bind-try "$HOME/.config/direnv" "$HOME/.config/direnv" \
    --ro-bind-try "$HOME/.config/git" "$HOME/.config/git" \
    --ro-bind-try "$HOME/.config/nix" "$HOME/.config/nix" \
    --ro-bind-try "$HOME/.gitconfig" "$HOME/.gitconfig" \
    --ro-bind-try "$HOME/.local/state/nix" "$HOME/.local/state/nix" \
    --ro-bind-try "$HOME/.nix-profile" "$HOME/.nix-profile" \
    "${extra_args[@]}" \
    --unshare-pid \
    --die-with-parent \
    -- "$@" \
    3<<< "$resolv_conf"
