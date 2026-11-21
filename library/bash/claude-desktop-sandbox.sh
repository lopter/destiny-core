# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# shellcheck shell=bash

# claude-desktop (Electron) needs a persistent ~/.config/Claude.
config_dir="${XDG_CONFIG_HOME:-$HOME/.config}/Claude"

mkdir -p "$config_dir"

CLAUDE_SANDBOX_BWRAP_ARGS="$(printf '%s\n' \
    ${CLAUDE_SANDBOX_BWRAP_ARGS:+"$CLAUDE_SANDBOX_BWRAP_ARGS"} \
    --bind "$config_dir" "$config_dir" \
)"
export CLAUDE_SANDBOX_BWRAP_ARGS

# The application id of the claude-desktop window.
CLAUDE_SANDBOX_WAYLAND_APP_ID="${CLAUDE_SANDBOX_WAYLAND_APP_ID:-com.anthropic.Claude}"
export CLAUDE_SANDBOX_WAYLAND_APP_ID

# Disable the tray (menu bar) icon in the settings of claude-desktop. When
# it is enabled, a close of the window only hides the window. The sandbox
# has no session D-Bus, thus the tray icon does not show: the window cannot
# come back, and claude-desktop does not stop.
exec claude-gui-sandbox claude-desktop "$@"
