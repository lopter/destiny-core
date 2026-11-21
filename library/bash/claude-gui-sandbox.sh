# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# shellcheck shell=bash

# Globals that the sandbox sees through wl-sandbox-proxy. The compositor
# also hides its privileged globals from the clients of the proxy.
allowed_interfaces=(
    wl_compositor
    wl_subcompositor
    wl_shm
    wl_seat
    wl_output
    wl_data_device_manager
    xdg_wm_base
    zxdg_output_manager_v1
    zxdg_decoration_manager_v1
    org_kde_kwin_server_decoration_manager
    zwp_linux_dmabuf_v1
    wp_linux_drm_syncobj_manager_v1
    wp_viewporter
    wp_fractional_scale_manager_v1
    wp_presentation
    wp_single_pixel_buffer_manager_v1
    wp_fifo_manager_v1
    wp_tearing_control_manager_v1
    wp_content_type_manager_v1
    wp_alpha_modifier_v1
    wp_color_manager_v1
    wp_color_representation_manager_v1
    wp_cursor_shape_manager_v1
    wp_pointer_warp_v1
    ext_background_effect_manager_v1
    zwp_primary_selection_device_manager_v1
    zwp_relative_pointer_manager_v1
    zwp_pointer_constraints_v1
    zwp_pointer_gestures_v1
    zwp_tablet_manager_v2
    zwp_text_input_manager_v2
    zwp_text_input_manager_v3
    zwp_idle_inhibit_manager_v1
    xdg_activation_v1
    xdg_wm_dialog_v1
    xdg_toplevel_icon_manager_v1
    xdg_toplevel_drag_manager_v1
    xdg_toplevel_tag_manager_v1
    xdg_system_bell_v1
    zxdg_exporter_v2
    zxdg_importer_v2
)

# The compositor gives this application id to the windows of the sandbox,
# unless the application id of a window starts with it.
app_id="${CLAUDE_SANDBOX_WAYLAND_APP_ID:-claude-sandbox}"

runtime_dir="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
wayland_display="${WAYLAND_DISPLAY:-wayland-0}"
case "$wayland_display" in
    /*) wayland_socket="$wayland_display" ;;
    *) wayland_socket="$runtime_dir/$wayland_display" ;;
esac

[ -S "$wayland_socket" ] || {
    printf >&2 "%s: no Wayland socket at %s; start this from a Wayland session, or use claude-sandbox if no window is needed\n" \
        "$(basename "$0")" "$wayland_socket"
    exit 1
}

allow_args=()
for interface in "${allowed_interfaces[@]}"; do
    allow_args+=(--allow "$interface")
done

# The proxy stops when this process exits. This process keeps its pid
# through the exec of claude-sandbox, then of pasta, until the sandbox
# stops. Another process cannot have this pid, thus a socket at this path is
# left from a proxy that was killed.
proxy_socket="$runtime_dir/claude-sandbox-wayland-$$"
rm -f "$proxy_socket"
XDG_RUNTIME_DIR="$runtime_dir" WAYLAND_DISPLAY="$wayland_display" wl-sandbox-proxy \
    --fork \
    --die-with-parent \
    --listen "$proxy_socket" \
    --app-id "$app_id" \
    --sandbox-engine claude-sandbox \
    "${allow_args[@]}" || {
    printf >&2 "%s: wl-sandbox-proxy did not start, see its error above\n" "$(basename "$0")"
    exit 1
}

CLAUDE_SANDBOX_BWRAP_ARGS="$(printf '%s\n' \
    ${CLAUDE_SANDBOX_BWRAP_ARGS:+"$CLAUDE_SANDBOX_BWRAP_ARGS"} \
    --ro-bind "$proxy_socket" "$wayland_socket" \
    --dev-bind-try /dev/dri /dev/dri \
)"
export CLAUDE_SANDBOX_BWRAP_ARGS

CLAUDE_SANDBOX_RUN_PATHS="$(printf '%s\n' \
    ${CLAUDE_SANDBOX_RUN_PATHS:+"$CLAUDE_SANDBOX_RUN_PATHS"} \
    /run/opengl-driver \
    /run/opengl-driver-32 \
)"
export CLAUDE_SANDBOX_RUN_PATHS

exec claude-sandbox "$@"
