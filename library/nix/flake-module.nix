{ lib, ... }:
{
  flake.lib.attrsToEnvironmentString = (import ./attrsToEnvironmentString.nix) lib;
  flake.lib.dockerNssHelpers = (import ./dockerNssHelpers.nix) lib;
  flake.lib.escapeSystemdDirectiveArg = (import ./escapeSystemdDirectiveArg.nix) lib;
  flake.lib.idFromHostname = (import ./idFromHostname.nix) lib;
  flake.lib.zoneFromHostname = import ./zoneFromHostname.nix;
}
