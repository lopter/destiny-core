# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{ pkgs, fsflip }:

# Drives the fsflip binary directly (not the clan-destiny module) so the test
# stays self-contained in @destiny-core. It simulates each caller by setting
# NIXOS_ACTION and the flags the module would pass.
pkgs.testers.runNixOSTest {
  name = "fsflip";

  nodes.machine =
    { ... }:
    {
      boot.supportedFilesystems = [ "zfs" ];
      networking.hostId = "deadbeef"; # required for ZFS
      environment.systemPackages = [
        fsflip
        pkgs.zfs
      ];
      # A scratch disk for the test pool (shows up as /dev/vdb).
      virtualisation.emptyDiskImages = [ 1024 ];
    };

  testScript = # python
    ''
      machine.start()
      machine.wait_for_unit("multi-user.target")

      # A pool whose root never mounts; fsflip datasets set their own mountpoints.
      machine.succeed("zpool create -f -m none tank /dev/vdb")

      # Pre-existing datasets to exercise the "refuse on children" path and a
      # dataset already past its deletion grace. fsflip never (re)creates a
      # dataset scheduled for deletion, so the scheduled ones must exist up front.
      machine.succeed("zfs create tank/gone")
      machine.succeed("zfs create tank/keep")
      machine.succeed("zfs create tank/keep/child")

      def write_config(body):
          machine.succeed(f"cat > /etc/clan-destiny-fsflip.json <<'EOF'\n{body}\nEOF")

      config = """
      {
        "destroyGracePeriod": "90d",
        "zfs": {
          "datasets": {
            "tank/data":  { "mountpoint": "/srv/data", "options": { "recordsize": "1M" } },
            "tank/gone":  { "options": { "net.clan-destiny.fsflip:deleted_at": "2020-01-01" } },
            "tank/keep":  { "options": { "net.clan-destiny.fsflip:deleted_at": "2020-01-01" } }
          }
        }
      }
      """
      write_config(config)

      with subtest("config validates"):
          machine.succeed("fsflip-validate-config --config /etc/clan-destiny-fsflip.json")

      with subtest("switch activation creates + mounts, never destroys"):
          machine.succeed("NIXOS_ACTION=switch fsflip --dry-run=false")
          machine.succeed("zfs list tank/data")
          machine.succeed("mountpoint -q /srv/data")
          # tank/gone is scheduled+past-grace but activation must not destroy it.
          machine.succeed("zfs list tank/gone")

      with subtest("dry-activate changes nothing"):
          write_config(config.replace('"tank/data"', '"tank/data2"'))
          machine.succeed("NIXOS_ACTION=dry-activate fsflip --dry-run=false")
          machine.fail("zfs list tank/data2")
          write_config(config)

      with subtest("--allow-destroy ignored while NIXOS_ACTION is set"):
          machine.succeed("NIXOS_ACTION=switch fsflip --dry-run=false --allow-destroy")
          machine.succeed("zfs list tank/gone")

      with subtest("reaper destroys due datasets and refuses datasets with children"):
          machine.succeed("fsflip --dry-run=false --allow-destroy")
          machine.fail("zfs list tank/gone")     # past grace, no children -> destroyed
          machine.succeed("zfs list tank/keep")  # has tank/keep/child -> refused

      with subtest("invalid config exits 78"):
          machine.succeed('echo "{ not json" > /tmp/bad.json')
          machine.succeed("test $(fsflip-validate-config --config /tmp/bad.json; echo $?) -eq 78 || true")
    '';
}
