# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# The SHARED OpenBao + SSH-CA bring-up for BOTH backend VM tests (spec AR-2§7.4,
# AR-2§7.5), factored out of the original self-contained nixos-test.nix so the two
# data-plane tests (rsync, zfs) reuse one source of truth with no copy-paste.
#
# Two SEPARATE checks, not one merged run (AR-2§7.5): the rsync test is the
# regression guard proving the RsyncBackupJob -> SshBackupJob refactor changed
# nothing, so it must stay independently green and must NOT be forced to carry
# ZFS provisioning on its node. The bring-up below is shared in SOURCE while the
# two runs stay separate derivations.
#
# Everything here — the build-time CA keypair, OpenBao init/unseal, the
# sshd-agent role with default force-command + allowed_critical_options="none" +
# empty extensions, the AppRole, the signer policy, TrustedUserCAKeys,
# ExposeAuthInfo, the per-site clan-destiny-backups config, knownHosts, and the
# ssh-keyscan into /root/.ssh/known_hosts — is IDENTICAL for both backends, which
# is exactly the property AR-2§6/AR-2§7.4 assert: the ZFS backend rides the same
# locked-down trust model with no provisioning delta.
#
# Three seams the data-plane tests supply:
#   * jobs        : the `jobsByName` attrset (fleet-wide, identical on both sites).
#   * siteModule  : a FUNCTION `nodeName -> NixOS module` merged into each node
#                   (so per-node values like networking.hostId differ). `_: {}`
#                   for rsync; the ZFS pool setup + per-node hostId for zfs.
#   * testScript  : the backend's matrix/negatives, appended after the bring-up in
#                   the SAME Python scope. The bring-up leaves these names in scope
#                   for the data plane: `siteA`, `siteB`, `JOBS`, `known_hosts`,
#                   `site_config`, `role_id`, `secret_id`.
{
  pkgs,
  backups,
  name ? "backups-ssh-transport-common",
  jobs,
  siteModule ? (_: { }),
  testScript,
}:
let
  certs = import (pkgs.path + "/nixos/tests/common/acme/server/snakeoil-certs.nix");
  openBaoDomain = certs.domain;

  # Build-time CA keypair, imported into OpenBao at run time and trusted by sshd
  # via TrustedUserCAKeys (mirrors what `clan-destiny backups init-ca` provisions).
  sshCA =
    pkgs.runCommandLocal "generate-backups-ssh-ca"
      {
        nativeBuildInputs = [ pkgs.openssh ];
      }
      ''
        mkdir $out
        ssh-keygen -t ed25519 -N "" -C "Test backups CA" -f $out/ssh-ca
      '';
  caPub = "${sshCA}/ssh-ca.pub";

  # Production force-command path. `backups` is in systemPackages, so this exists
  # at /run/current-system/sw/bin on every site, and it reads its config from the
  # default /etc/clan-destiny-backups.json (the forced command cannot pass -c).
  forcedCommand = "/run/current-system/sw/bin/clan-destiny-backups sshd-agent";

  # Per-node config: the SEAM's storage overlay + the shared SSH-CA trust wiring.
  # Both sites are simultaneously SSH-transport clients (for the job they own) and
  # servers (for the peer's job), so the module config is identical on both; only
  # the per-node `fqdn` in the JSON differs (written in testScript).
  mkNode = nodeName: {
    imports = [ (siteModule nodeName) ]; # backend storage overlay (_: {} for rsync)

    security.pki.certificateFiles = [ certs.ca.cert ];

    # The snakeoil cert CN is `openBaoDomain`; point it at the OpenBao node. The
    # driver assigns 192.168.1.N in alphabetical order, and "openbao" sorts before
    # "siteA"/"siteB", so it is .1.
    networking.extraHosts = ''
      192.168.1.1 ${openBaoDomain}
    '';

    services.openssh = {
      enable = true;
      hostKeys = [
        {
          path = "/etc/ssh/ssh_host_ed25519_key";
          type = "ed25519";
        }
      ];
      settings = {
        PasswordAuthentication = false;
        KbdInteractiveAuthentication = false;
        PermitRootLogin = "yes"; # AR-1§5.7: must not be "no"
        TrustedUserCAKeys = caPub; # AR-1§5.7
        ExposeAuthInfo = true; # AR-1§5.7: makes SSH_USER_AUTH available
      };
    };

    # backups propagates rsync/openssh, but the data-plane tests list the tools
    # they need explicitly via `siteModule`; here we add the always-needed ones.
    environment.systemPackages = [
      backups
      pkgs.openssh
      pkgs.jq
    ];
  };
in
{
  inherit name;

  interactive.sshBackdoor.enable = true;

  nodes = {
    openbao =
      { config, ... }:
      {
        security.pki.certificateFiles = [ certs.ca.cert ];
        networking.extraHosts = ''
          127.0.0.1 ${openBaoDomain}
        '';
        services.openbao = {
          enable = true;
          settings = {
            listener.default = {
              type = "tcp";
              address = "0.0.0.0:8200";
              tls_cert_file = certs.${openBaoDomain}.cert;
              tls_key_file = certs.${openBaoDomain}.key;
            };
            cluster_addr = "https://127.0.0.1:8201";
            api_addr = "https://${openBaoDomain}:8200";
            storage.raft.path = "/var/lib/openbao";
          };
        };
        environment.variables = {
          BAO_ADDR = config.services.openbao.settings.api_addr;
          BAO_FORMAT = "json";
        };
        networking.firewall.allowedTCPPorts = [ 8200 ];
      };

    siteA = mkNode "siteA";
    siteB = mkNode "siteB";
  };

  testScript = # python
    ''
      import json
      import shlex

      ENGINE = "ssh-backups-ca"
      ROLE = "sshd-agent"
      APPROLE = "backups"
      POLICY = "ssh-backups-signer"
      BAO_ADDR = "https://${openBaoDomain}:8200"
      FORCED = "${forcedCommand}"
      CA_PUB = "${caPub}"

      # Shared, fleet-wide job set, supplied by the data-plane test. json.loads so
      # JSON true/false/null parse cleanly into Python.
      JOBS = json.loads(r"""${builtins.toJSON jobs}""")

      start_all()

      # ---- OpenBao bring-up -------------------------------------------------
      with subtest("OpenBao up, initialised, unsealed"):
          openbao.wait_for_unit("openbao.service")
          openbao.wait_for_open_port(8200)
          init = json.loads(openbao.succeed(
              "bao operator init -format=json -key-shares=1 -key-threshold=1"))
          openbao.succeed(f"bao operator unseal {init['unseal_keys_b64'][0]}")
          openbao.succeed(f"bao login {init['root_token']}")

      # ---- SSH CA provisioning (mirrors `backups init-ca`, AR-1§6.2) ------------
      with subtest("Provision the ssh-backups-ca engine, issuer and role"):
          openbao.succeed(f"bao secrets enable -path={ENGINE} ssh")
          openbao.succeed(
              f"bao write {ENGINE}/config/ca "
              f"private_key=@${sshCA}/ssh-ca public_key=@${sshCA}/ssh-ca.pub")
          role = json.dumps({
              "key_type": "ca",
              "allow_user_certificates": True,
              "allow_user_key_ids": True,
              "default_user": "root",
              "allowed_users": "root",
              "ttl": "1h", "max_ttl": "24h",
              "default_critical_options": {"force-command": FORCED},
              "allowed_critical_options": "none",   # AR-1§6.3 — load-bearing
              "default_extensions": {},
              "allowed_extensions": "",
          })
          openbao.succeed(f"bao write {ENGINE}/roles/{ROLE} - <<'EOF'\n{role}\nEOF")

      # ---- AppRole `backups` + signer policy --------------------------------
      with subtest("Create the shared backups AppRole and signer policy"):
          openbao.succeed("bao auth enable approle")
          openbao.succeed(
              f"bao policy write {POLICY} - <<'EOF'\n"
              f'path "{ENGINE}/sign/{ROLE}" {{ capabilities = ["create", "update"] }}\n'
              "EOF")
          openbao.succeed(
              f"bao write auth/approle/role/{APPROLE} "
              f"token_policies={POLICY} token_ttl=1h token_max_ttl=4h")
          role_id = json.loads(openbao.succeed(
              f"bao read auth/approle/role/{APPROLE}/role-id"))["data"]["role_id"]
          secret_id = json.loads(openbao.succeed(
              f"bao write -f auth/approle/role/{APPROLE}/secret-id"))["data"]["secret_id"]

      # ---- Per-site config + credentials ------------------------------------
      def host_key_body(node):
          return node.succeed("cat /etc/ssh/ssh_host_ed25519_key.pub").split()[1]

      # knownHosts maps each host-key body -> fqdn, exactly what sshd-agent looks
      # up from the presented certificate (AR-2§1.5, AR-2§3.2, AR-1§5.6).
      known_hosts = {host_key_body(siteA): "siteA", host_key_body(siteB): "siteB"}

      def site_config(fqdn):
          return json.dumps({
              "fqdn": fqdn,
              "jobsByName": JOBS,
              "ssh": {
                  "publicKeyPath": "/etc/ssh/ssh_host_ed25519_key.pub",
                  "privateKeyPath": "/etc/ssh/ssh_host_ed25519_key",
                  "knownHosts": known_hosts,
                  "ca": {
                      "addr": BAO_ADDR,
                      "roleIdPath": "/etc/openbao-role-id",
                      "secretIdPath": "/etc/openbao-secret-id",
                      "tlsCaCert": "${certs.ca.cert}",
                      "tlsServerName": "${openBaoDomain}",
                      "enginePath": ENGINE,
                      "signerRole": ROLE,
                      "publicKeyPath": CA_PUB,
                  },
              },
          })

      with subtest("Deploy credentials and config to both sites"):
          for node, fqdn in ((siteA, "siteA"), (siteB, "siteB")):
              node.succeed(f"umask 077; printf '%s' {shlex.quote(role_id)} > /etc/openbao-role-id")
              node.succeed(f"umask 077; printf '%s' {shlex.quote(secret_id)} > /etc/openbao-secret-id")
              node.succeed(
                  "cat > /etc/clan-destiny-backups.json <<'EOF'\n"
                  + site_config(fqdn) + "\nEOF")
              # fqdn now comes from the file; no --fqdn (AR-2§4.2).
              node.succeed("clan-destiny-backups -c /etc/clan-destiny-backups.json validate-config")
          # ssh host-key trust for the client->server hop (separate from
          # config.ssh.known_hosts, which sshd-agent uses):
          siteA.succeed("install -d -m700 /root/.ssh")
          siteB.succeed("install -d -m700 /root/.ssh")
          siteA.succeed("ssh-keyscan -H siteB >> /root/.ssh/known_hosts 2>/dev/null")
          siteB.succeed("ssh-keyscan -H siteA >> /root/.ssh/known_hosts 2>/dev/null")

      # ---- backend data plane (supplied by the importing test) --------------
      ${testScript}
    '';
}
