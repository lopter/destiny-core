// SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
//
// SPDX-License-Identifier: GPL-3.0-only

// Wayland proxy for sandboxes.
//
// The proxy connects to the compositor through a wp_security_context_v1
// socket, and shows clients only the globals in its allow-list. It reads the
// wl_registry messages, and copies all other bytes and file descriptors as
// they are.

#define _GNU_SOURCE

#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/pidfd.h>
#include <sys/prctl.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include <wayland-client.h>

#include "security-context-v1-client-protocol.h"

#define PROGRAM_NAME "wl-sandbox-proxy"

#define ARRAY_SIZE(array) (sizeof(array) / sizeof((array)[0]))

// A message starts with two 32-bit words: the object id, then the message
// size in the high 16 bits and the opcode in the low 16 bits. Arguments are
// aligned on 32 bits, and file descriptors go in SCM_RIGHTS, not in the bytes.
#define WIRE_HEADER_SIZE 8u
#define WIRE_SIZE_SHIFT 16u
#define WIRE_OPCODE_MASK 0xffffu
#define WIRE_ALIGNMENT 4u

#define WL_DISPLAY_OBJECT_ID 1u
#define WL_DISPLAY_REQUEST_GET_REGISTRY 1u
#define WL_REGISTRY_REQUEST_BIND 0u
#define WL_REGISTRY_EVENT_GLOBAL 0u
#define WL_REGISTRY_EVENT_GLOBAL_REMOVE 1u

#define DEFAULT_WAYLAND_DISPLAY "wayland-0"

// libwayland reads at most 28 file descriptors with each recvmsg
// (MAX_FDS_OUT), and drops the connection if one sendmsg has more.
#define MAX_FDS_PER_SEND 28u
// The kernel puts at most 253 file descriptors in one SCM_RIGHTS (SCM_MAX_FD).
#define MAX_FDS_PER_RECEIVE 253u
// File descriptors that one client can queue before their bytes arrive.
#define MAX_QUEUED_FDS 1024u
// When more than MAX_FDS_PER_SEND file descriptors wait, each sendmsg takes
// only this many bytes, to keep bytes for the next file descriptors.
#define BYTES_PER_FD_GROUP WIRE_ALIGNMENT
// The size field has 16 bits: this holds a full message and a part of the next.
#define INPUT_CAPACITY (2u * 65536u)
// Stop reading from one side while the other side has this much to write.
#define OUTPUT_HIGH_WATER (1024u * 1024u)

#define DEFAULT_MAX_CLIENTS 64ul
// After the compositor closes, the client has this time to read the last
// events, for example a protocol error.
#define DRAIN_TIMEOUT_MS 1000
// After accept fails for lack of resources, wait this time before the next try.
#define ACCEPT_BACKOFF_MS 100

#define MILLISECONDS_PER_SECOND 1000
#define NANOSECONDS_PER_MILLISECOND 1000000ll
#define NANOSECONDS_PER_SECOND 1000000000ll

#define REPORT_LINE_SIZE 1024u

#define INITIAL_ARRAY_CAPACITY 16u
#define ARRAY_GROWTH_FACTOR 2u

struct options {
    const char *listen_path;
    const char *app_id;
    const char *instance_id;
    const char *sandbox_engine;
    const char **allowed_interfaces;
    size_t allowed_interfaces_count;
    unsigned long max_clients;
    bool fork;
    bool die_with_parent;
    bool verbose;
};

struct byte_buffer {
    uint8_t *data;
    size_t len;
    size_t cap;
};

struct fd_queue {
    int *fds;
    size_t len;
    size_t cap;
};

struct u32_set {
    uint32_t *items;
    size_t len;
    size_t cap;
};

struct advertised_global {
    uint32_t name;
    char *interface;
};

struct global_list {
    struct advertised_global *items;
    size_t len;
    size_t cap;
};

// One side of a proxied connection. Bytes read from a stream go to the "out"
// buffer of the other stream.
struct stream {
    const char *name;
    int fd;
    bool read_closed;
    bool write_closed;
    struct byte_buffer in;
    struct fd_queue in_fds;
    struct byte_buffer out;
    struct fd_queue out_fds;
};

struct session {
    const struct options *options;
    pid_t client_pid;
    struct stream client;
    struct stream compositor;
    // Ids of the wl_registry objects of the client.
    struct u32_set registry_ids;
    // Globals shown to the client.
    struct global_list advertised_globals;
};

enum direction {
    DIRECTION_REQUESTS,
    DIRECTION_EVENTS,
};

enum verdict {
    VERDICT_FORWARD,
    VERDICT_DROP,
    VERDICT_REJECT,
};

struct wire_message {
    uint32_t object_id;
    uint32_t opcode;
    const uint8_t *body;
    size_t body_size;
};

struct wire_reader {
    const uint8_t *data;
    size_t size;
    size_t offset;
};

static bool parse_options(int argc, char **argv, struct options *options);
static bool parse_max_clients(const char *text, unsigned long *value);
static void usage(FILE *stream);
static bool make_private_dir(char *path, size_t path_size);
static int open_parent_fd(void);
static bool create_security_context(const struct options *options, const char *context_socket_path, int *close_fd_out);
static int connect_to_compositor(void);
static void registry_handle_global(void *data, struct wl_registry *registry, uint32_t name, const char *interface, uint32_t version);
static void registry_handle_global_remove(void *data, struct wl_registry *registry, uint32_t name);
static int listen_on_path(const char *path);
static int accept_loop(const struct options *options, int listen_fd, int close_fd, int parent_fd,
                       const char *context_socket_path);
static unsigned long reap_clients(void);
static void wait_before_next_accept(int signal_fd);
static int serve_client(const struct options *options, int client_fd, const char *context_socket_path);
static pid_t peer_pid(int fd);
static int connect_to_path(const char *path);
static bool set_nonblocking(int fd);
static bool run_session(struct session *session);
static struct timespec deadline_after(int milliseconds);
static int milliseconds_until(const struct timespec *deadline);
static short stream_poll_events(const struct stream *stream, const struct stream *peer);
static bool service_stream(struct session *session, struct stream *stream, struct stream *peer, enum direction direction,
                           short requested, short revents);
static bool read_stream(struct session *session, struct stream *stream, struct stream *peer, enum direction direction);
static bool queue_received_fds(struct session *session, struct stream *stream, const struct stream *peer,
                               struct msghdr *message);
static bool process_messages(struct session *session, struct stream *stream, struct stream *peer, enum direction direction);
static enum verdict check_request(struct session *session, const struct wire_message *message);
static enum verdict check_event(struct session *session, const struct wire_message *message);
static bool interface_is_allowed(const struct options *options, const char *interface);
static bool flush_stream(struct stream *stream);
static void session_destroy(struct session *session);
static struct wire_reader wire_reader_from_message(const struct wire_message *message);
static bool wire_reader_u32(struct wire_reader *reader, uint32_t *value);
static bool wire_reader_string(struct wire_reader *reader, const char **value);
static uint32_t load_u32(const uint8_t *data);
static bool byte_buffer_reserve(struct byte_buffer *buffer, size_t capacity);
static bool byte_buffer_append(struct byte_buffer *buffer, const uint8_t *data, size_t size);
static void byte_buffer_consume(struct byte_buffer *buffer, size_t size);
static bool fd_queue_push(struct fd_queue *queue, int fd);
static bool fd_queue_move_all(struct fd_queue *from, struct fd_queue *to);
static void fd_queue_close_front(struct fd_queue *queue, size_t count);
static bool u32_set_add(struct u32_set *set, uint32_t value);
static bool u32_set_contains(const struct u32_set *set, uint32_t value);
static bool global_list_add(struct global_list *list, uint32_t name, const char *interface);
static const struct advertised_global *global_list_find(const struct global_list *list, uint32_t name);
static void global_list_free(struct global_list *list);
static void *grow_array(void *items, size_t *capacity, size_t needed, size_t item_size);
static void report(const char *format, ...) __attribute__((format(printf, 1, 2)));

static const struct wl_registry_listener registry_listener = {
    .global = registry_handle_global,
    .global_remove = registry_handle_global_remove,
};

int main(int argc, char **argv)
{
    struct options options = {0};
    if (!parse_options(argc, argv, &options))
        return EXIT_FAILURE;

    char private_dir[PATH_MAX];
    if (!make_private_dir(private_dir, sizeof(private_dir)))
        return EXIT_FAILURE;

    int status = EXIT_FAILURE;
    int close_fd = -1;
    int listen_fd = -1;
    int parent_fd = -1;

    char context_socket_path[PATH_MAX];
    int written = snprintf(context_socket_path, sizeof(context_socket_path), "%s/compositor", private_dir);
    if (written < 0 || (size_t)written >= sizeof(context_socket_path)) {
        report("the path of the compositor socket in %s is too long", private_dir);
        goto out;
    }

    // With --fork, the process that forks exits: watch its parent.
    if (options.die_with_parent) {
        parent_fd = open_parent_fd();
        if (parent_fd < 0)
            goto out;
    }

    if (!create_security_context(&options, context_socket_path, &close_fd))
        goto out;

    listen_fd = listen_on_path(options.listen_path);
    if (listen_fd < 0)
        goto out;

    if (options.fork) {
        pid_t pid = fork();
        if (pid < 0) {
            report("cannot fork to the background: %s", strerror(errno));
            goto out;
        }
        // The parent exits when the socket is ready, the child keeps it.
        if (pid > 0)
            _exit(EXIT_SUCCESS);
    }

    status = accept_loop(&options, listen_fd, close_fd, parent_fd, context_socket_path);

out:
    if (listen_fd >= 0) {
        close(listen_fd);
        unlink(options.listen_path);
    }
    if (close_fd >= 0)
        close(close_fd);
    if (parent_fd >= 0)
        close(parent_fd);
    unlink(context_socket_path);
    rmdir(private_dir);
    free(options.allowed_interfaces);
    return status;
}

static bool parse_options(int argc, char **argv, struct options *options)
{
    enum {
        OPTION_LISTEN = 256,
        OPTION_APP_ID,
        OPTION_INSTANCE_ID,
        OPTION_SANDBOX_ENGINE,
        OPTION_ALLOW,
        OPTION_MAX_CLIENTS,
        OPTION_FORK,
        OPTION_DIE_WITH_PARENT,
        OPTION_VERBOSE,
        OPTION_HELP,
    };
    static const struct option long_options[] = {
        {"listen", required_argument, NULL, OPTION_LISTEN},
        {"app-id", required_argument, NULL, OPTION_APP_ID},
        {"instance-id", required_argument, NULL, OPTION_INSTANCE_ID},
        {"sandbox-engine", required_argument, NULL, OPTION_SANDBOX_ENGINE},
        {"allow", required_argument, NULL, OPTION_ALLOW},
        {"max-clients", required_argument, NULL, OPTION_MAX_CLIENTS},
        {"fork", no_argument, NULL, OPTION_FORK},
        {"die-with-parent", no_argument, NULL, OPTION_DIE_WITH_PARENT},
        {"verbose", no_argument, NULL, OPTION_VERBOSE},
        {"help", no_argument, NULL, OPTION_HELP},
        {NULL, 0, NULL, 0},
    };
    static char default_instance_id[32];
    const char *no_short_options = "";
    int *no_long_index = NULL;

    options->sandbox_engine = PROGRAM_NAME;
    options->max_clients = DEFAULT_MAX_CLIENTS;
    // Each --allow takes two arguments, so argc is more than enough.
    options->allowed_interfaces = calloc((size_t)argc, sizeof(*options->allowed_interfaces));
    if (!options->allowed_interfaces) {
        report("cannot allocate the allow-list: %s", strerror(errno));
        return false;
    }

    int option;
    while ((option = getopt_long(argc, argv, no_short_options, long_options, no_long_index)) != -1) {
        switch (option) {
        case OPTION_LISTEN:
            options->listen_path = optarg;
            break;
        case OPTION_APP_ID:
            options->app_id = optarg;
            break;
        case OPTION_INSTANCE_ID:
            options->instance_id = optarg;
            break;
        case OPTION_SANDBOX_ENGINE:
            options->sandbox_engine = optarg;
            break;
        case OPTION_ALLOW:
            options->allowed_interfaces[options->allowed_interfaces_count++] = optarg;
            break;
        case OPTION_MAX_CLIENTS:
            if (!parse_max_clients(optarg, &options->max_clients))
                return false;
            break;
        case OPTION_FORK:
            options->fork = true;
            break;
        case OPTION_DIE_WITH_PARENT:
            options->die_with_parent = true;
            break;
        case OPTION_VERBOSE:
            options->verbose = true;
            break;
        case OPTION_HELP:
            usage(stdout);
            exit(EXIT_SUCCESS);
        default:
            usage(stderr);
            return false;
        }
    }

    if (optind != argc) {
        report("unexpected argument %s, all arguments are options", argv[optind]);
        usage(stderr);
        return false;
    }
    if (!options->listen_path) {
        report("--listen is missing, it gives the socket path for the sandboxed clients");
        return false;
    }
    if (!options->app_id) {
        report("--app-id is missing, the compositor uses it to identify the sandbox");
        return false;
    }
    if (options->allowed_interfaces_count == 0) {
        report("--allow is missing, without it the clients see no globals");
        return false;
    }
    if (!options->instance_id) {
        snprintf(default_instance_id, sizeof(default_instance_id), "%ld", (long)getpid());
        options->instance_id = default_instance_id;
    }
    return true;
}

static bool parse_max_clients(const char *text, unsigned long *value)
{
    const int decimal_base = 10;
    char *end = NULL;

    errno = 0;
    unsigned long parsed = strtoul(text, &end, decimal_base);
    if (errno != 0 || end == text || *end != '\0' || text[0] == '-' || parsed == 0) {
        report("--max-clients %s is not valid, it must be a positive integer", text);
        return false;
    }
    *value = parsed;
    return true;
}

static void usage(FILE *stream)
{
    fprintf(stream,
            "Usage: " PROGRAM_NAME " --listen PATH --app-id ID --allow INTERFACE... [OPTIONS]\n"
            "\n"
            "Listen on PATH for Wayland clients, and connect each one to the compositor\n"
            "through a wp_security_context_v1 socket. The clients only see the globals\n"
            "whose interface is given with --allow.\n"
            "\n"
            "Options:\n"
            "  --listen PATH            socket for the sandboxed clients\n"
            "  --app-id ID              application id given to the compositor\n"
            "  --instance-id ID         instance id given to the compositor (default: pid)\n"
            "  --sandbox-engine NAME    sandbox engine given to the compositor (default: " PROGRAM_NAME ")\n"
            "  --allow INTERFACE        show the globals of INTERFACE, can be repeated\n"
            "  --max-clients COUNT      refuse clients beyond COUNT connections (default: %lu)\n"
            "  --fork                   go to the background once PATH accepts clients\n"
            "  --die-with-parent        stop when the process that started the proxy exits\n"
            "  --verbose                report the hidden globals\n"
            "  --help                   show this help\n"
            "\n"
            "The compositor is found with WAYLAND_DISPLAY and XDG_RUNTIME_DIR.\n"
            "\n"
            "Do not allow wl_fixes: a registry id stays a registry for the proxy, thus a\n"
            "client that destroys a registry and uses its id again is disconnected.\n",
            DEFAULT_MAX_CLIENTS);
}

static bool make_private_dir(char *path, size_t path_size)
{
    static const char runtime_dir_variable[] = "XDG_RUNTIME_DIR";
    const char *runtime_dir = getenv(runtime_dir_variable);
    if (!runtime_dir || runtime_dir[0] != '/') {
        report("%s is not an absolute path, it must give the directory for the compositor socket", runtime_dir_variable);
        return false;
    }

    int written = snprintf(path, path_size, "%s/" PROGRAM_NAME ".XXXXXX", runtime_dir);
    if (written < 0 || (size_t)written >= path_size) {
        report("%s=%s is too long", runtime_dir_variable, runtime_dir);
        return false;
    }
    if (!mkdtemp(path)) {
        report("cannot create a private directory in %s: %s", runtime_dir, strerror(errno));
        return false;
    }
    return true;
}

// Returns a pidfd for the parent process, or -1 when it is gone or when the
// pidfd cannot be opened. The pidfd has the close-on-exec flag.
static int open_parent_fd(void)
{
    const unsigned int no_flags = 0;
    pid_t parent = getppid();

    int fd = pidfd_open(parent, no_flags);
    if (fd < 0) {
        report("cannot watch the process %ld that started the proxy (--die-with-parent): %s", (long)parent,
               strerror(errno));
        return -1;
    }
    // When the parent exits, the proxy gets a new parent and the pid can be
    // used again. If the parent is the same after pidfd_open, the pidfd is
    // for the parent.
    if (getppid() != parent) {
        report("the process %ld that started the proxy exited before the proxy could watch it (--die-with-parent)",
               (long)parent);
        close(fd);
        return -1;
    }
    return fd;
}

static bool create_security_context(const struct options *options, const char *context_socket_path, int *close_fd_out)
{
    int compositor_fd = connect_to_compositor();
    if (compositor_fd < 0)
        return false;
    // wl_display_connect_to_fd closes the socket when it fails.
    struct wl_display *display = wl_display_connect_to_fd(compositor_fd);
    if (!display) {
        report("cannot start a Wayland connection to the compositor: %s", strerror(errno));
        return false;
    }

    bool ok = false;
    int listen_fd = -1;
    int close_pipe[2] = {-1, -1};
    struct wp_security_context_manager_v1 *manager = NULL;
    struct wl_registry *registry = wl_display_get_registry(display);
    wl_registry_add_listener(registry, &registry_listener, &manager);

    if (wl_display_roundtrip(display) < 0) {
        report("cannot list the globals of the compositor: %s", strerror(wl_display_get_error(display)));
        goto out;
    }
    if (!manager) {
        report("the compositor does not offer %s, thus it cannot restrict the sandboxed clients",
               wp_security_context_manager_v1_interface.name);
        goto out;
    }

    listen_fd = listen_on_path(context_socket_path);
    if (listen_fd < 0)
        goto out;

    // The security context stays active until the write end of this pipe is
    // closed, that is until this process and its children stop.
    if (pipe2(close_pipe, O_CLOEXEC) != 0) {
        report("cannot create the pipe that keeps the security context active: %s", strerror(errno));
        goto out;
    }

    struct wp_security_context_v1 *context =
        wp_security_context_manager_v1_create_listener(manager, listen_fd, close_pipe[0]);
    wp_security_context_v1_set_sandbox_engine(context, options->sandbox_engine);
    wp_security_context_v1_set_app_id(context, options->app_id);
    wp_security_context_v1_set_instance_id(context, options->instance_id);
    wp_security_context_v1_commit(context);
    wp_security_context_v1_destroy(context);

    if (wl_display_roundtrip(display) < 0) {
        report("the compositor refused the security context: %s", strerror(wl_display_get_error(display)));
        goto out;
    }

    *close_fd_out = close_pipe[1];
    close_pipe[1] = -1;
    ok = true;

out:
    if (close_pipe[0] >= 0)
        close(close_pipe[0]);
    if (close_pipe[1] >= 0)
        close(close_pipe[1]);
    if (listen_fd >= 0)
        close(listen_fd);
    if (manager)
        wp_security_context_manager_v1_destroy(manager);
    wl_registry_destroy(registry);
    wl_display_disconnect(display);
    return ok;
}

// wl_display_connect uses WAYLAND_SOCKET when it is set, thus the proxy finds
// the socket itself.
static int connect_to_compositor(void)
{
    static const char wayland_display_variable[] = "WAYLAND_DISPLAY";
    static const char runtime_dir_variable[] = "XDG_RUNTIME_DIR";

    const char *display_name = getenv(wayland_display_variable);
    if (!display_name || display_name[0] == '\0')
        display_name = DEFAULT_WAYLAND_DISPLAY;
    if (display_name[0] == '/')
        return connect_to_path(display_name);

    const char *runtime_dir = getenv(runtime_dir_variable);
    if (!runtime_dir || runtime_dir[0] != '/') {
        report("%s is not an absolute path, it must give the directory of the %s socket", runtime_dir_variable,
               display_name);
        return -1;
    }
    char path[PATH_MAX];
    int written = snprintf(path, sizeof(path), "%s/%s", runtime_dir, display_name);
    if (written < 0 || (size_t)written >= sizeof(path)) {
        report("the path of the compositor socket %s/%s is too long", runtime_dir, display_name);
        return -1;
    }
    return connect_to_path(path);
}

static void registry_handle_global(void *data, struct wl_registry *registry, uint32_t name, const char *interface,
                                   uint32_t version)
{
    struct wp_security_context_manager_v1 **manager = data;
    const uint32_t manager_version = 1;

    (void)version;
    if (strcmp(interface, wp_security_context_manager_v1_interface.name) == 0)
        *manager = wl_registry_bind(registry, name, &wp_security_context_manager_v1_interface, manager_version);
}

static void registry_handle_global_remove(void *data, struct wl_registry *registry, uint32_t name)
{
    (void)data;
    (void)registry;
    (void)name;
}

static int listen_on_path(const char *path)
{
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    size_t path_len = strlen(path);
    if (path_len >= sizeof(address.sun_path)) {
        report("socket path %s has %zu bytes, the limit is %zu bytes", path, path_len, sizeof(address.sun_path) - 1);
        return -1;
    }
    memcpy(address.sun_path, path, path_len + 1);

    const int default_protocol = 0;
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, default_protocol);
    if (fd < 0) {
        report("cannot create a socket for %s: %s", path, strerror(errno));
        return -1;
    }
    if (bind(fd, (struct sockaddr *)&address, sizeof(address)) != 0) {
        report("cannot bind %s: %s", path, strerror(errno));
        close(fd);
        return -1;
    }
    if (listen(fd, SOMAXCONN) != 0) {
        report("cannot listen on %s: %s", path, strerror(errno));
        close(fd);
        unlink(path);
        return -1;
    }
    return fd;
}

static int accept_loop(const struct options *options, int listen_fd, int close_fd, int parent_fd,
                       const char *context_socket_path)
{
    sigset_t handled_signals;
    sigset_t previous_mask;
    sigemptyset(&handled_signals);
    sigaddset(&handled_signals, SIGHUP);
    sigaddset(&handled_signals, SIGINT);
    sigaddset(&handled_signals, SIGTERM);
    sigaddset(&handled_signals, SIGCHLD);
    if (sigprocmask(SIG_BLOCK, &handled_signals, &previous_mask) != 0) {
        report("cannot block the signals of the accept loop: %s", strerror(errno));
        return EXIT_FAILURE;
    }

    const int new_signal_fd = -1;
    int signal_fd = signalfd(new_signal_fd, &handled_signals, SFD_CLOEXEC);
    if (signal_fd < 0) {
        report("cannot create a signalfd for the signals of the accept loop: %s", strerror(errno));
        return EXIT_FAILURE;
    }

    const pid_t parent_pid = getpid();
    const int no_timeout = -1;
    struct sockaddr *no_peer_address = NULL;
    socklen_t *no_peer_address_len = NULL;
    unsigned long client_count = 0;
    int status = EXIT_FAILURE;

    for (;;) {
        // poll ignores parent_fd when it is -1.
        struct pollfd fds[] = {
            {.fd = listen_fd, .events = POLLIN},
            {.fd = signal_fd, .events = POLLIN},
            {.fd = parent_fd, .events = POLLIN},
        };
        if (poll(fds, ARRAY_SIZE(fds), no_timeout) < 0) {
            if (errno == EINTR)
                continue;
            report("cannot wait for clients: %s", strerror(errno));
            break;
        }

        if (fds[1].revents & POLLIN) {
            struct signalfd_siginfo info;
            if (read(signal_fd, &info, sizeof(info)) != sizeof(info))
                continue;
            if (info.ssi_signo == SIGCHLD) {
                unsigned long reaped = reap_clients();
                client_count -= reaped < client_count ? reaped : client_count;
                continue;
            }
            if (options->verbose)
                report("stopping on signal %u", info.ssi_signo);
            status = EXIT_SUCCESS;
            break;
        }

        // A pidfd is readable when the process exits, and hangs up when it is
        // reaped.
        if (fds[2].revents & (POLLIN | POLLHUP)) {
            if (options->verbose)
                report("stopping: the process that started the proxy exited (--die-with-parent)");
            status = EXIT_SUCCESS;
            break;
        }

        if (!(fds[0].revents & POLLIN))
            continue;

        int client_fd = accept4(listen_fd, no_peer_address, no_peer_address_len, SOCK_CLOEXEC);
        if (client_fd < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == ECONNABORTED)
                continue;
            if (errno == EMFILE || errno == ENFILE || errno == ENOMEM || errno == ENOBUFS) {
                report("cannot accept a client on %s: %s; trying again in %d ms", options->listen_path,
                       strerror(errno), ACCEPT_BACKOFF_MS);
                wait_before_next_accept(signal_fd);
                continue;
            }
            report("cannot accept a client on %s: %s", options->listen_path, strerror(errno));
            break;
        }

        if (client_count >= options->max_clients) {
            report("refused a client on %s: %lu clients are connected, the limit is %lu (--max-clients)",
                   options->listen_path, client_count, options->max_clients);
            close(client_fd);
            continue;
        }

        // One process for each client: a fault stops one client only.
        pid_t pid = fork();
        if (pid < 0) {
            report("cannot start a process for a new client: %s", strerror(errno));
            close(client_fd);
            continue;
        }
        if (pid == 0) {
            close(listen_fd);
            close(signal_fd);
            close(close_fd);
            if (parent_fd >= 0)
                close(parent_fd);
            sigprocmask(SIG_SETMASK, &previous_mask, NULL);
            // Stop with the accept loop, and do not start if it is gone.
            prctl(PR_SET_PDEATHSIG, SIGTERM);
            if (getppid() != parent_pid)
                _exit(EXIT_FAILURE);
            _exit(serve_client(options, client_fd, context_socket_path));
        }
        client_count++;
        close(client_fd);
    }

    close(signal_fd);
    return status;
}

static unsigned long reap_clients(void)
{
    const pid_t any_child = -1;
    unsigned long reaped = 0;
    int wait_status;

    while (waitpid(any_child, &wait_status, WNOHANG) > 0)
        reaped++;
    return reaped;
}

// Waits for ACCEPT_BACKOFF_MS, or less when a signal arrives: the accept loop
// then reads the signal.
static void wait_before_next_accept(int signal_fd)
{
    struct pollfd signal_poll = {.fd = signal_fd, .events = POLLIN};
    const nfds_t one_fd = 1;

    poll(&signal_poll, one_fd, ACCEPT_BACKOFF_MS);
}

static int serve_client(const struct options *options, int client_fd, const char *context_socket_path)
{
    struct session session = {
        .options = options,
        .client_pid = peer_pid(client_fd),
        .client = {.name = "client", .fd = client_fd},
        .compositor = {.name = "compositor", .fd = -1},
    };
    int status = EXIT_FAILURE;

    session.compositor.fd = connect_to_path(context_socket_path);
    if (session.compositor.fd < 0)
        goto out;
    if (!set_nonblocking(session.client.fd) || !set_nonblocking(session.compositor.fd))
        goto out;
    if (!byte_buffer_reserve(&session.client.in, INPUT_CAPACITY) ||
        !byte_buffer_reserve(&session.compositor.in, INPUT_CAPACITY)) {
        report("cannot allocate the buffers for client %ld: %s", (long)session.client_pid, strerror(errno));
        goto out;
    }

    if (run_session(&session))
        status = EXIT_SUCCESS;

out:
    session_destroy(&session);
    return status;
}

static pid_t peer_pid(int fd)
{
    struct ucred credentials;
    socklen_t credentials_len = sizeof(credentials);
    if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &credentials, &credentials_len) != 0)
        return -1;
    return credentials.pid;
}

static int connect_to_path(const char *path)
{
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    size_t path_len = strlen(path);
    if (path_len >= sizeof(address.sun_path)) {
        report("socket path %s has %zu bytes, the limit is %zu bytes", path, path_len, sizeof(address.sun_path) - 1);
        return -1;
    }
    memcpy(address.sun_path, path, path_len + 1);

    const int default_protocol = 0;
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, default_protocol);
    if (fd < 0) {
        report("cannot create a socket to connect to %s: %s", path, strerror(errno));
        return -1;
    }
    if (connect(fd, (struct sockaddr *)&address, sizeof(address)) != 0) {
        report("cannot connect to the compositor through %s: %s", path, strerror(errno));
        close(fd);
        return -1;
    }
    return fd;
}

static bool set_nonblocking(int fd)
{
    int flags = fcntl(fd, F_GETFL);
    if (flags < 0 || fcntl(fd, F_SETFL, flags | O_NONBLOCK) != 0) {
        report("cannot make socket %d non-blocking: %s", fd, strerror(errno));
        return false;
    }
    return true;
}

static bool run_session(struct session *session)
{
    struct stream *client = &session->client;
    struct stream *compositor = &session->compositor;
    const int no_timeout = -1;
    const int not_polled = -1;
    struct timespec drain_deadline = {0};
    bool draining = false;

    for (;;) {
        // Nothing can read the events of a client that is gone.
        if (client->read_closed || client->write_closed)
            return true;

        int timeout = no_timeout;
        if (compositor->read_closed) {
            // Write the last events, for example a protocol error, then stop.
            if (client->out.len == 0)
                return true;
            if (!draining) {
                drain_deadline = deadline_after(DRAIN_TIMEOUT_MS);
                draining = true;
            }
            timeout = milliseconds_until(&drain_deadline);
            if (timeout == 0) {
                if (session->options->verbose)
                    report("client %ld did not read the last events within %d ms", (long)session->client_pid,
                           DRAIN_TIMEOUT_MS);
                return true;
            }
        }

        // A stream that waits for nothing is not polled: poll reports POLLHUP
        // even when it is not requested.
        short client_events = stream_poll_events(client, compositor);
        short compositor_events = stream_poll_events(compositor, client);
        struct pollfd fds[] = {
            {.fd = client_events ? client->fd : not_polled, .events = client_events},
            {.fd = compositor_events ? compositor->fd : not_polled, .events = compositor_events},
        };
        if (poll(fds, ARRAY_SIZE(fds), timeout) < 0) {
            if (errno == EINTR)
                continue;
            report("cannot wait on client %ld: %s", (long)session->client_pid, strerror(errno));
            return false;
        }

        if (!service_stream(session, client, compositor, DIRECTION_REQUESTS, client_events, fds[0].revents))
            return false;
        if (!service_stream(session, compositor, client, DIRECTION_EVENTS, compositor_events, fds[1].revents))
            return false;
    }
}

static struct timespec deadline_after(int milliseconds)
{
    struct timespec deadline;
    clock_gettime(CLOCK_MONOTONIC, &deadline);
    deadline.tv_sec += milliseconds / MILLISECONDS_PER_SECOND;
    deadline.tv_nsec += (long)(milliseconds % MILLISECONDS_PER_SECOND) * NANOSECONDS_PER_MILLISECOND;
    if (deadline.tv_nsec >= NANOSECONDS_PER_SECOND) {
        deadline.tv_sec++;
        deadline.tv_nsec -= NANOSECONDS_PER_SECOND;
    }
    return deadline;
}

// Returns 0 when the deadline has passed. Rounds up, thus poll does not return
// just before the deadline.
static int milliseconds_until(const struct timespec *deadline)
{
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    long long remaining = (long long)(deadline->tv_sec - now.tv_sec) * NANOSECONDS_PER_SECOND +
                          (deadline->tv_nsec - now.tv_nsec);
    if (remaining <= 0)
        return 0;
    return (int)((remaining + NANOSECONDS_PER_MILLISECOND - 1) / NANOSECONDS_PER_MILLISECOND);
}

static short stream_poll_events(const struct stream *stream, const struct stream *peer)
{
    short events = 0;
    bool peer_takes_bytes = !peer->read_closed && !peer->write_closed && peer->out.len < OUTPUT_HIGH_WATER;
    if (!stream->read_closed && peer_takes_bytes)
        events |= POLLIN;
    if (!stream->write_closed && stream->out.len > 0)
        events |= POLLOUT;
    return events;
}

static bool service_stream(struct session *session, struct stream *stream, struct stream *peer, enum direction direction,
                           short requested, short revents)
{
    const short hang_up = POLLHUP | POLLERR;

    if ((requested & POLLOUT) && (revents & (POLLOUT | hang_up)) && !flush_stream(stream))
        return false;
    if ((requested & POLLIN) && (revents & (POLLIN | hang_up))) {
        if (!read_stream(session, stream, peer, direction))
            return false;
        if (!flush_stream(peer))
            return false;
    }
    return true;
}

static bool read_stream(struct session *session, struct stream *stream, struct stream *peer, enum direction direction)
{
    if (stream->read_closed)
        return true;

    struct byte_buffer *in = &stream->in;
    // A message is smaller than INPUT_CAPACITY / 2, thus process_messages
    // always leaves space.
    union {
        struct cmsghdr align;
        uint8_t data[CMSG_SPACE(sizeof(int) * MAX_FDS_PER_RECEIVE)];
    } control;
    struct iovec iov = {.iov_base = in->data + in->len, .iov_len = in->cap - in->len};
    struct msghdr message = {
        .msg_iov = &iov,
        .msg_iovlen = 1,
        .msg_control = control.data,
        .msg_controllen = sizeof(control.data),
    };

    ssize_t received = recvmsg(stream->fd, &message, MSG_CMSG_CLOEXEC | MSG_DONTWAIT);
    if (received < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR)
            return true;
        if (errno == ECONNRESET) {
            stream->read_closed = true;
            return true;
        }
        report("cannot read from the %s of client %ld: %s", stream->name, (long)session->client_pid, strerror(errno));
        return false;
    }

    bool fds_queued = queue_received_fds(session, stream, peer, &message);
    if (message.msg_flags & MSG_CTRUNC) {
        report("the %s of client %ld sent more than %u file descriptors at once, they were lost",
               stream->name, (long)session->client_pid, MAX_FDS_PER_RECEIVE);
        return false;
    }
    if (!fds_queued)
        return false;

    if (received == 0) {
        stream->read_closed = true;
        return true;
    }
    in->len += (size_t)received;
    return process_messages(session, stream, peer, direction);
}

// Returns false when a file descriptor cannot be queued. All file descriptors
// of the message are queued or closed.
static bool queue_received_fds(struct session *session, struct stream *stream, const struct stream *peer,
                               struct msghdr *message)
{
    bool ok = true;

    for (struct cmsghdr *header = CMSG_FIRSTHDR(message); header; header = CMSG_NXTHDR(message, header)) {
        if (header->cmsg_level != SOL_SOCKET || header->cmsg_type != SCM_RIGHTS)
            continue;
        size_t fd_count = (header->cmsg_len - CMSG_LEN(0)) / sizeof(int);
        const uint8_t *fd_data = CMSG_DATA(header);
        for (size_t index = 0; index < fd_count; index++) {
            int fd;
            memcpy(&fd, fd_data + index * sizeof(int), sizeof(fd));
            if (!ok) {
                close(fd);
                continue;
            }
            if (stream->in_fds.len + peer->out_fds.len >= MAX_QUEUED_FDS) {
                report("the %s of client %ld queued more than %u file descriptors without their messages",
                       stream->name, (long)session->client_pid, MAX_QUEUED_FDS);
                close(fd);
                ok = false;
                continue;
            }
            if (!fd_queue_push(&stream->in_fds, fd)) {
                report("cannot queue a file descriptor from the %s: %s", stream->name, strerror(errno));
                close(fd);
                ok = false;
            }
        }
    }
    return ok;
}

static bool process_messages(struct session *session, struct stream *stream, struct stream *peer, enum direction direction)
{
    struct byte_buffer *in = &stream->in;
    size_t offset = 0;
    bool ok = true;

    while (in->len - offset >= WIRE_HEADER_SIZE) {
        const uint8_t *data = in->data + offset;
        uint32_t size_and_opcode = load_u32(data + sizeof(uint32_t));
        uint32_t size = size_and_opcode >> WIRE_SIZE_SHIFT;
        if (size < WIRE_HEADER_SIZE || size % WIRE_ALIGNMENT != 0) {
            report("the %s of client %ld sent a message of %u bytes, which is not a valid size",
                   stream->name, (long)session->client_pid, size);
            ok = false;
            break;
        }
        if (in->len - offset < size)
            break;

        struct wire_message message = {
            .object_id = load_u32(data),
            .opcode = size_and_opcode & WIRE_OPCODE_MASK,
            .body = data + WIRE_HEADER_SIZE,
            .body_size = size - WIRE_HEADER_SIZE,
        };
        enum verdict verdict = direction == DIRECTION_REQUESTS ? check_request(session, &message)
                                                               : check_event(session, &message);
        if (verdict == VERDICT_REJECT) {
            ok = false;
            break;
        }
        if (verdict == VERDICT_FORWARD && !byte_buffer_append(&peer->out, data, size)) {
            report("cannot queue a message for the %s: %s", peer->name, strerror(errno));
            ok = false;
            break;
        }
        offset += size;
    }
    byte_buffer_consume(in, offset);

    // File descriptors arrive with or before the bytes of their message.
    // When they go out with the next bytes, they do not arrive late.
    if (!fd_queue_move_all(&stream->in_fds, &peer->out_fds)) {
        report("cannot queue file descriptors for the %s: %s", peer->name, strerror(errno));
        return false;
    }
    return ok;
}

static enum verdict check_request(struct session *session, const struct wire_message *message)
{
    struct wire_reader reader = wire_reader_from_message(message);

    if (message->object_id == WL_DISPLAY_OBJECT_ID && message->opcode == WL_DISPLAY_REQUEST_GET_REGISTRY) {
        uint32_t registry_id;
        if (!wire_reader_u32(&reader, &registry_id)) {
            report("client %ld sent wl_display.get_registry without an object id", (long)session->client_pid);
            return VERDICT_REJECT;
        }
        // The id stays a registry even if the client uses it again for another
        // object: then the checks can only refuse more messages.
        if (!u32_set_add(&session->registry_ids, registry_id)) {
            report("cannot record a registry of client %ld: %s", (long)session->client_pid, strerror(errno));
            return VERDICT_REJECT;
        }
        return VERDICT_FORWARD;
    }

    if (message->opcode == WL_REGISTRY_REQUEST_BIND && u32_set_contains(&session->registry_ids, message->object_id)) {
        uint32_t name;
        const char *interface;
        if (!wire_reader_u32(&reader, &name) || !wire_reader_string(&reader, &interface)) {
            report("client %ld sent a wl_registry.bind that is not valid", (long)session->client_pid);
            return VERDICT_REJECT;
        }
        const struct advertised_global *global = global_list_find(&session->advertised_globals, name);
        if (!global) {
            report("client %ld tried to bind global %u, which was not shown to it; closing its connection",
                   (long)session->client_pid, name);
            return VERDICT_REJECT;
        }
        // The compositor also compares the interface with the one of the
        // global, thus a name recorded from another event gives no access.
        if (strcmp(global->interface, interface) != 0) {
            report("client %ld tried to bind global %u (%s) as %s; closing its connection",
                   (long)session->client_pid, name, global->interface, interface);
            return VERDICT_REJECT;
        }
    }
    return VERDICT_FORWARD;
}

static enum verdict check_event(struct session *session, const struct wire_message *message)
{
    if (!u32_set_contains(&session->registry_ids, message->object_id))
        return VERDICT_FORWARD;

    struct wire_reader reader = wire_reader_from_message(message);
    uint32_t name;

    if (message->opcode == WL_REGISTRY_EVENT_GLOBAL) {
        const char *interface;
        if (!wire_reader_u32(&reader, &name) || !wire_reader_string(&reader, &interface)) {
            report("the compositor sent a wl_registry.global event that is not valid");
            return VERDICT_REJECT;
        }
        if (!interface_is_allowed(session->options, interface)) {
            if (session->options->verbose)
                report("hiding global %u (%s) from client %ld", name, interface, (long)session->client_pid);
            return VERDICT_DROP;
        }
        if (!global_list_add(&session->advertised_globals, name, interface)) {
            report("cannot record global %u for client %ld: %s", name, (long)session->client_pid, strerror(errno));
            return VERDICT_REJECT;
        }
        return VERDICT_FORWARD;
    }

    if (message->opcode == WL_REGISTRY_EVENT_GLOBAL_REMOVE) {
        if (!wire_reader_u32(&reader, &name)) {
            report("the compositor sent a wl_registry.global_remove event that is not valid");
            return VERDICT_REJECT;
        }
        // libwayland does not use a global name again, thus the name stays in
        // the list for the other registries of the client.
        return global_list_find(&session->advertised_globals, name) ? VERDICT_FORWARD : VERDICT_DROP;
    }
    return VERDICT_FORWARD;
}

static bool interface_is_allowed(const struct options *options, const char *interface)
{
    for (size_t index = 0; index < options->allowed_interfaces_count; index++) {
        if (strcmp(options->allowed_interfaces[index], interface) == 0)
            return true;
    }
    return false;
}

static bool flush_stream(struct stream *stream)
{
    while (!stream->write_closed && stream->out.len > 0) {
        size_t fd_count = stream->out_fds.len < MAX_FDS_PER_SEND ? stream->out_fds.len : MAX_FDS_PER_SEND;
        size_t byte_count = stream->out.len;
        if (stream->out_fds.len > MAX_FDS_PER_SEND && byte_count > BYTES_PER_FD_GROUP)
            byte_count = BYTES_PER_FD_GROUP;

        union {
            struct cmsghdr align;
            uint8_t data[CMSG_SPACE(sizeof(int) * MAX_FDS_PER_SEND)];
        } control;
        struct iovec iov = {.iov_base = stream->out.data, .iov_len = byte_count};
        struct msghdr message = {.msg_iov = &iov, .msg_iovlen = 1};
        if (fd_count > 0) {
            message.msg_control = control.data;
            message.msg_controllen = CMSG_SPACE(sizeof(int) * fd_count);
            struct cmsghdr *header = CMSG_FIRSTHDR(&message);
            header->cmsg_level = SOL_SOCKET;
            header->cmsg_type = SCM_RIGHTS;
            header->cmsg_len = CMSG_LEN(sizeof(int) * fd_count);
            memcpy(CMSG_DATA(header), stream->out_fds.fds, sizeof(int) * fd_count);
        }

        ssize_t sent = sendmsg(stream->fd, &message, MSG_NOSIGNAL | MSG_DONTWAIT);
        if (sent < 0) {
            if (errno == EINTR)
                continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK)
                return true;
            // The stream can still have bytes to read, for example the
            // protocol error that made the compositor close.
            if (errno == EPIPE || errno == ECONNRESET) {
                stream->write_closed = true;
                return true;
            }
            report("cannot write to the %s: %s", stream->name, strerror(errno));
            return false;
        }
        // The file descriptors go with the first byte, thus all of them were
        // sent even when only a part of the bytes was sent.
        fd_queue_close_front(&stream->out_fds, fd_count);
        byte_buffer_consume(&stream->out, (size_t)sent);
    }
    return true;
}

static void session_destroy(struct session *session)
{
    struct stream *streams[] = {&session->client, &session->compositor};
    for (size_t index = 0; index < ARRAY_SIZE(streams); index++) {
        struct stream *stream = streams[index];
        if (stream->fd >= 0)
            close(stream->fd);
        fd_queue_close_front(&stream->in_fds, stream->in_fds.len);
        fd_queue_close_front(&stream->out_fds, stream->out_fds.len);
        free(stream->in.data);
        free(stream->out.data);
        free(stream->in_fds.fds);
        free(stream->out_fds.fds);
    }
    free(session->registry_ids.items);
    global_list_free(&session->advertised_globals);
}

static struct wire_reader wire_reader_from_message(const struct wire_message *message)
{
    return (struct wire_reader){.data = message->body, .size = message->body_size, .offset = 0};
}

static bool wire_reader_u32(struct wire_reader *reader, uint32_t *value)
{
    if (reader->size - reader->offset < sizeof(uint32_t))
        return false;
    *value = load_u32(reader->data + reader->offset);
    reader->offset += sizeof(uint32_t);
    return true;
}

// A string is its length with the NUL byte, then the bytes padded to 32 bits.
static bool wire_reader_string(struct wire_reader *reader, const char **value)
{
    uint32_t length;
    if (!wire_reader_u32(reader, &length) || length == 0)
        return false;

    size_t padded_length = ((size_t)length + WIRE_ALIGNMENT - 1) & ~((size_t)WIRE_ALIGNMENT - 1);
    if (reader->size - reader->offset < padded_length)
        return false;

    const char *string = (const char *)reader->data + reader->offset;
    if (memchr(string, '\0', length) != string + length - 1)
        return false;

    *value = string;
    reader->offset += padded_length;
    return true;
}

// The wire format uses the byte order of the host.
static uint32_t load_u32(const uint8_t *data)
{
    uint32_t value;
    memcpy(&value, data, sizeof(value));
    return value;
}

static bool byte_buffer_reserve(struct byte_buffer *buffer, size_t capacity)
{
    uint8_t *data = grow_array(buffer->data, &buffer->cap, capacity, sizeof(*data));
    if (!data)
        return false;
    buffer->data = data;
    return true;
}

static bool byte_buffer_append(struct byte_buffer *buffer, const uint8_t *data, size_t size)
{
    if (!byte_buffer_reserve(buffer, buffer->len + size))
        return false;
    memcpy(buffer->data + buffer->len, data, size);
    buffer->len += size;
    return true;
}

static void byte_buffer_consume(struct byte_buffer *buffer, size_t size)
{
    if (size == 0)
        return;
    memmove(buffer->data, buffer->data + size, buffer->len - size);
    buffer->len -= size;
}

static bool fd_queue_push(struct fd_queue *queue, int fd)
{
    int *fds = grow_array(queue->fds, &queue->cap, queue->len + 1, sizeof(*fds));
    if (!fds)
        return false;
    queue->fds = fds;
    queue->fds[queue->len++] = fd;
    return true;
}

static bool fd_queue_move_all(struct fd_queue *from, struct fd_queue *to)
{
    if (from->len == 0)
        return true;
    int *fds = grow_array(to->fds, &to->cap, to->len + from->len, sizeof(*fds));
    if (!fds)
        return false;
    to->fds = fds;
    memcpy(to->fds + to->len, from->fds, from->len * sizeof(*from->fds));
    to->len += from->len;
    from->len = 0;
    return true;
}

static void fd_queue_close_front(struct fd_queue *queue, size_t count)
{
    if (count == 0)
        return;
    for (size_t index = 0; index < count; index++)
        close(queue->fds[index]);
    memmove(queue->fds, queue->fds + count, (queue->len - count) * sizeof(*queue->fds));
    queue->len -= count;
}

static bool u32_set_add(struct u32_set *set, uint32_t value)
{
    if (u32_set_contains(set, value))
        return true;
    uint32_t *items = grow_array(set->items, &set->cap, set->len + 1, sizeof(*items));
    if (!items)
        return false;
    set->items = items;
    set->items[set->len++] = value;
    return true;
}

// The sets hold a few registries and a few dozen globals: a linear search is
// enough.
static bool u32_set_contains(const struct u32_set *set, uint32_t value)
{
    for (size_t index = 0; index < set->len; index++) {
        if (set->items[index] == value)
            return true;
    }
    return false;
}

// Each registry of the client announces the same globals: a name is recorded
// once.
static bool global_list_add(struct global_list *list, uint32_t name, const char *interface)
{
    if (global_list_find(list, name))
        return true;
    struct advertised_global *items = grow_array(list->items, &list->cap, list->len + 1, sizeof(*items));
    if (!items)
        return false;
    list->items = items;
    char *interface_copy = strdup(interface);
    if (!interface_copy)
        return false;
    list->items[list->len++] = (struct advertised_global){.name = name, .interface = interface_copy};
    return true;
}

static const struct advertised_global *global_list_find(const struct global_list *list, uint32_t name)
{
    for (size_t index = 0; index < list->len; index++) {
        if (list->items[index].name == name)
            return &list->items[index];
    }
    return NULL;
}

static void global_list_free(struct global_list *list)
{
    for (size_t index = 0; index < list->len; index++)
        free(list->items[index].interface);
    free(list->items);
}

// Returns items, or a larger copy of items that holds needed elements, or NULL
// when the allocation fails. capacity changes only on success.
static void *grow_array(void *items, size_t *capacity, size_t needed, size_t item_size)
{
    if (needed <= *capacity)
        return items;

    size_t new_capacity = *capacity ? *capacity : INITIAL_ARRAY_CAPACITY;
    while (new_capacity < needed)
        new_capacity *= ARRAY_GROWTH_FACTOR;

    void *new_items = reallocarray(items, new_capacity, item_size);
    if (new_items)
        *capacity = new_capacity;
    return new_items;
}

// Writes each line with one write, thus the lines of the client processes do
// not mix. A line that is too long is cut.
static void report(const char *format, ...)
{
    static const char prefix[] = PROGRAM_NAME ": ";
    char line[REPORT_LINE_SIZE];
    size_t len = sizeof(prefix) - 1;
    memcpy(line, prefix, len);

    va_list arguments;
    va_start(arguments, format);
    int message_len = vsnprintf(line + len, sizeof(line) - len, format, arguments);
    va_end(arguments);

    if (message_len > 0)
        len += (size_t)message_len;
    if (len > sizeof(line) - 1)
        len = sizeof(line) - 1;
    line[len++] = '\n';
    ssize_t ignored = write(STDERR_FILENO, line, len);
    (void)ignored;
}
