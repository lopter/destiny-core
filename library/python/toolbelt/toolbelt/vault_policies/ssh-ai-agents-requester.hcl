# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# A sign request does not run when it arrives: OpenBao stores it and returns
# a wrapping token. One member of the group must authorize it before the
# unwrap runs it.
path "ssh-ai-agents-ca/sign/root" {
  capabilities = ["create", "update"]

  control_group {
    # How long the request waits for its approval and for its unwrap. A
    # control group with no ttl never issues a certificate.
    ttl = "5m"

    factor "operator" {
      controlled_capabilities = ["create", "update"]

      identity {
        group_names = ["ssh-ai-agents-approvers"]
        approvals   = 1
      }
    }
  }
}

# The requester checks the machines of a request against the role before it
# sends the request.
path "ssh-ai-agents-ca/roles/root" {
  capabilities = ["read"]
}
