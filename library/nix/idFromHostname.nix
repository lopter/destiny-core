# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

lib:
# Type: idFromHostname :: String -> String
#
# Derive a host's short id from its (FQDN or bare) hostname: strip the DNS
# domain, then strip a leading `<role>-<zone>-` prefix when segment 1 looks
# like a zone code (3 letters + optional digits, e.g. sfo, cdg, cfr, cfr2),
# and join the remaining segments with `-`. Names that are not
# `<role>-<zone>-<name>` triples (e.g. straylight, lady-3jane) are returned
# as-is (minus any domain).
#
# Example:
#   idFromHostname "nsrv-cdg-jellicent.kalessin.fr" => "jellicent"
#   idFromHostname "nsrv-cfr2-mulogo"               => "mulogo"
#   idFromHostname "lady-3jane"                     => "lady-3jane"
#   idFromHostname "straylight"                     => "straylight"
hostname:
let
  parts =
    hostname
    |> (builtins.split "\\.")
    |> builtins.head
    |> (builtins.split "-")
    |> lib.flatten;
  getPart = builtins.elemAt parts;
  partsCount = builtins.length parts;
  hasZone = partsCount >= 3 && builtins.match "[a-z]{3}[0-9]*" (getPart 1) != null;
  idParts = if hasZone then builtins.genList (i: getPart (i + 2)) (partsCount - 2) else parts;
in
builtins.concatStringsSep "-" idParts
