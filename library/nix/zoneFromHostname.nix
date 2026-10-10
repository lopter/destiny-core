# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

hostname:
let
  knownZones = [
    "cdg"
    "cfr"
    "cfr2"
    "sfo"
  ];
  capturePattern = builtins.concatStringsSep "|" knownZones;
  groups = builtins.match ".+-(${capturePattern})(-.+)?$" hostname;
in
if groups == null then
  builtins.warn "Could not recognize zone in hostname `${hostname}`" null
else
  builtins.elemAt groups 0
