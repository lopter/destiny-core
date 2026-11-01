# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

lib:
{
  varPrefix ? "",
  export ? false,
  attrs,
}:
let
  # Turns a set like { package = { module = { var1 = "val1"; }; }; }
  # Into [ "PACKAGE_MODULE_VAR1=val1" ]
  mapAttrsRecursiveToList =
    set:
    let
      makePair =
        lineage: key:
        let
          path = lineage ++ [ key ];
          value = lib.attrsets.attrByPath path null set;
          name = lib.strings.toUpper (builtins.concatStringsSep "_" path);
          maybeExport = lib.optionalString export "export ";
          maybePrefix = lib.optionalString (builtins.stringLength varPrefix > 0) "${varPrefix}_";
        in
        # A value that coerces to a string is a leaf. A derivation, a flake
        # input and a source tree are attribute sets that refer to themselves.
        # Recursion into them does not stop.
        if builtins.isAttrs value && !(lib.isStringLike value) then
          map (makePair path) (builtins.attrNames value)
        else
          "${maybeExport}${maybePrefix}${name}=${lib.escapeShellArg (toString value)}";
    in
    lib.lists.flatten (map (makePair [ ]) (builtins.attrNames set));
in
builtins.concatStringsSep "\n" (mapAttrsRecursiveToList attrs)
# Write the result to a file with:
#
#  attrsToEnvironmentFile = { fileName, attrs, varPrefix }:
#    pkgs.writeText fileName (attrsToEnvironmentString { inherit attrs varPrefix; });
