# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Constants for the worker set.

Each name has the prefix of its mechanism, for example `WOL_`. Do not
add a prefix with `as` when you import them.
"""

#: The discard port. The network interface reads the magic packet, and
#: no program receives it.
WOL_PORT = 9

#: The limited broadcast address. The socket is bound to an interface, so
#: a subnet broadcast address is not necessary.
WOL_LIMITED_BROADCAST = "255.255.255.255"

#: Six bytes of 0xff followed by the target address sixteen times.
WOL_SYNC_BYTES = 6
WOL_ADDRESS_REPEATS = 16

#: The maximum time from the magic packet to the worker connection. The
#: wake grace period of the host suspend is two times this value.
WOL_START_TIMEOUT_SEC = 300

#: The interval at which the wait checks for the worker connection.
WOL_POLL_INTERVAL_SEC = 2.0

#: The interval at which the wait sends the magic packet again. A packet
#: can be lost, or arrive while the host still goes into suspend.
WOL_RESEND_INTERVAL_SEC = 10.0

#: The time that an idle, connected worker has to answer a ping before a
#: build. After this time, the master drops the connection and wakes the
#: host. The buildbot ping before a build has no deadline. On a suspended
#: host, it waits about 15 minutes for the kernel to close the connection.
#: Only idle workers get this ping, because a host with builds holds a
#: sleep lock.
WOL_LIVENESS_TIMEOUT_SEC = 10

#: Negative: the master never disconnects an idle worker, and accepts a
#: worker that connects when no build asks for it. The build host is awake
#: most of the time, and its worker connects at each boot and resume. With
#: a value of zero or more, buildbot refuses that connection, and the worker
#: exits.
WOL_BUILD_WAIT_TIMEOUT_SEC = -1
