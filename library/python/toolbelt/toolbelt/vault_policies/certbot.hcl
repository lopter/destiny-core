# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

path "kv/data/certbot/domains/*" {
  capabilities = ["create", "update"]
}
