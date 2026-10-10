# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# Normative skeleton for the NixOS VM test (spec §7.6), factored out of the
# inline `checks.rsync-dump-restore` (flake-module.nix:45-391) into its own file
# so it stays readable as it grows. flake-module.nix wires it as:
#
#   checks.rsync-dump-restore = pkgs.testers.runNixOSTest (import ./nixos-test.nix {
#     inherit self pkgs lib;
#     backups = backups;            # the buildPythonApplication from flake-module.nix
#   });
#
# It exercises the COMPLETE direction x action -> sender matrix (§3.5) end to end
# through the locked-down trust model (role-forced force-command,
# allowed_critical_options="none", ExposeAuthInfo, TrustedUserCAKeys), plus one
# negative case proving sshd-agent rejects an out-of-bounds request.
#
# | # | action  | direction | client -> | server is | --sender at server |
# | 1 | dump    | push      | siteA->B  | receiver  | no                 |
# | 2 | dump    | pull      | B<-siteA  | sender    | yes                |
# | 3 | restore | push      | siteA<-B  | sender    | yes                |
# | 4 | restore | pull      | B->siteA  | receiver  | no                 |
#
# A cell's data only moves if sshd-agent accepted the correct --sender for that
# cell (validate_server_command, §3.7), so the data assertions ARE the matrix
# assertions; the subtest titles name the expected server role.

{ self, pkgs, lib, backups, ... }:
let
  inherit (self.inputs) nixpkgs;

  certs = import (nixpkgs + "/nixos/tests/common/acme/server/snakeoil-certs.nix");
  openBaoDomain = certs.domain;

  # Build-time CA keypair, imported into OpenBao at run time and trusted by sshd
  # via TrustedUserCAKeys (mirrors what `clan-destiny backups init-ca` provisions).
  sshCA =
    pkgs.runCommandLocal "generate-backups-ssh-ca" { nativeBuildInputs = [ pkgs.openssh ]; }
      ''
        mkdir $out
        ssh-keygen -t ed25519 -N "" -C "Test backups CA" -f $out/ssh-ca
      '';
  caPub = "${sshCA}/ssh-ca.pub";

  # Production force-command path. `backups` is in systemPackages, so this exists
  # at /run/current-system/sw/bin on every site, and it reads its config from the
  # default /etc/clan-destiny-backups.json (the forced command cannot pass -c).
  forcedCommand = "/run/current-system/sw/bin/clan-destiny-backups sshd-agent";

  # Both sites are simultaneously rsync CLIENTS (for the job they own) and rsync
  # SERVERS (for the peer's job), so the module config is identical on both; only
  # the per-node `fqdn` in the JSON differs (written in testScript).
  siteModule =
    { ... }:
    {
      security.pki.certificateFiles = [ certs.ca.cert ];

      # The snakeoil cert CN is `openBaoDomain`; point it at the OpenBao node.
      # The driver assigns 192.168.1.N to nodes in alphabetical order, and
      # "openbao" sorts before "siteA"/"siteB", so it is .1.
      networking.extraHosts = ''
        192.168.1.1 ${openBaoDomain}
      '';

      services.openssh = {
        enable = true;
        hostKeys = [
          { path = "/etc/ssh/ssh_host_ed25519_key"; type = "ed25519"; }
        ];
        settings = {
          PasswordAuthentication = false;
          KbdInteractiveAuthentication = false;
          PermitRootLogin = "yes";          # §5.7: must not be "no"
          TrustedUserCAKeys = caPub;        # §5.7
          ExposeAuthInfo = true;            # §5.7: makes SSH_USER_AUTH available
        };
      };

      # rsync/openssh are propagated by `backups`, but list them explicitly so the
      # tools are unambiguously on PATH for the client `clan-destiny-backups` runs
      # and the hand-built ssh in the negative test.
      environment.systemPackages = [ backups pkgs.rsync pkgs.openssh pkgs.jq ];
    };
in
{
  name = "rsync-dump-restore";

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

    siteA = siteModule;
    siteB = siteModule;
  };

  testScript = # python
    ''
      import base64
      import json
      import shlex

      ENGINE = "ssh-backups-ca"
      ROLE = "sshd-agent"
      APPROLE = "backups"
      POLICY = "ssh-backups-signer"
      BAO_ADDR = "https://${openBaoDomain}:8200"
      FORCED = "${forcedCommand}"
      CA_PUB = "${caPub}"

      # Shared, fleet-wide job set (identical on both sites; each site filters by
      # its own fqdn). One push job owned by siteA, one pull job owned by siteB,
      # each making the *other* host the rsync server.
      JOBS = {
          "push-a-to-b": {
              "type": "rsync", "direction": "push",
              "localHost": "siteA", "localPath": "/data/source/",
              "remoteHost": "siteB", "remotePath": "/data/pushed-from-a/",
              "oneFileSystem": False,
          },
          "pull-a-to-b": {
              "type": "rsync", "direction": "pull",
              "localHost": "siteB", "localPath": "/data/backup-from-a/",
              "remoteHost": "siteA", "remotePath": "/data/source/",
              "oneFileSystem": False,
          },
      }

      start_all()

      # ---- OpenBao bring-up -------------------------------------------------
      with subtest("OpenBao up, initialised, unsealed"):
          openbao.wait_for_unit("openbao.service")
          openbao.wait_for_open_port(8200)
          init = json.loads(openbao.succeed(
              "bao operator init -format=json -key-shares=1 -key-threshold=1"))
          openbao.succeed(f"bao operator unseal {init['unseal_keys_b64'][0]}")
          openbao.succeed(f"bao login {init['root_token']}")

      # ---- SSH CA provisioning (mirrors `backups init-ca`, §6.2) ------------
      with subtest("Provision the ssh-backups-ca engine, issuer and locked-down role"):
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
              "allowed_critical_options": "none",   # §6.3 — the load-bearing value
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
      # up from the presented certificate (§1.5, §3.2, §5.6).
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
              # fqdn now comes from the file; no --fqdn (§4.2).
              node.succeed("clan-destiny-backups -c /etc/clan-destiny-backups.json validate-config")
          # ssh host-key trust for the client->server hop (separate from
          # config.ssh.known_hosts, which sshd-agent uses):
          siteA.succeed("install -d -m700 /root/.ssh")
          siteB.succeed("install -d -m700 /root/.ssh")
          siteA.succeed("ssh-keyscan -H siteB >> /root/.ssh/known_hosts 2>/dev/null")
          siteB.succeed("ssh-keyscan -H siteA >> /root/.ssh/known_hosts 2>/dev/null")

      def seed_source(tag):
          siteA.succeed("rm -rf /data/source && mkdir -p /data/source/subdir")
          siteA.succeed(f"echo {tag}-file1   > /data/source/file1.txt")
          siteA.succeed(f"echo {tag}-nested  > /data/source/subdir/nested.txt")

      with subtest("Seed canonical data on siteA"):
          seed_source("v1")
          siteB.succeed("mkdir -p /data/pushed-from-a /data/backup-from-a")

      # ---- The matrix -------------------------------------------------------

      with subtest("[1] dump x push  (server siteB is RECEIVER, no --sender)"):
          siteA.succeed("clan-destiny-backups dump --job push-a-to-b")
          assert "v1-file1" in siteB.succeed("cat /data/pushed-from-a/file1.txt")
          assert "v1-nested" in siteB.succeed("cat /data/pushed-from-a/subdir/nested.txt")

      with subtest("[2] dump x pull  (server siteA is SENDER, --sender)"):
          siteB.succeed("clan-destiny-backups dump --job pull-a-to-b")
          assert "v1-file1" in siteB.succeed("cat /data/backup-from-a/file1.txt")
          assert "v1-nested" in siteB.succeed("cat /data/backup-from-a/subdir/nested.txt")

      with subtest("[3] restore x push  (server siteB is SENDER, --sender)"):
          # Restore siteA's local from siteB's pushed backup (cell #1 output).
          siteA.succeed("echo CORRUPT > /data/source/file1.txt")
          siteA.succeed("clan-destiny-backups restore --job push-a-to-b")
          assert "v1-file1" in siteA.succeed("cat /data/source/file1.txt")
          assert "v1-nested" in siteA.succeed("cat /data/source/subdir/nested.txt")

      with subtest("[4] restore x pull  (server siteA is RECEIVER, no --sender)"):
          # Restore siteA's remote source from siteB's pulled backup (cell #2 output).
          siteA.succeed("echo CORRUPT2 > /data/source/file1.txt")
          siteB.succeed("clan-destiny-backups restore --job pull-a-to-b")
          assert "v1-file1" in siteA.succeed("cat /data/source/file1.txt")
          assert "v1-nested" in siteA.succeed("cat /data/source/subdir/nested.txt")

      # ---- Negative: sshd-agent rejects an out-of-bounds request ------------
      with subtest("sshd-agent rejects a request whose path escapes remote_path"):
          # Mint a real cert for a legitimate job (also exercises
          # interactive-issue-cert, §4.5), then hand-build an SSH_ORIGINAL_COMMAND
          # whose trailing path is /etc/ instead of the job's remotePath. The
          # cert's role-forced command runs sshd-agent regardless of what we ask
          # ssh to run, so our string becomes SSH_ORIGINAL_COMMAND and is rejected
          # by validate_server_command (§3.7 rule 5).
          cert = siteA.succeed(
              "clan-destiny-backups interactive-issue-cert push-a-to-b --out-dir /run").strip()
          marker = "clan-destiny-backups-request:" + base64.urlsafe_b64encode(
              json.dumps({"jobName": "push-a-to-b", "action": "dump"},
                         separators=(",", ":")).encode()).decode()
          bad = f"{marker} --server -logDtpr . /etc/"
          out = siteA.fail(
              "ssh -o StrictHostKeyChecking=no "
              "-i /etc/ssh/ssh_host_ed25519_key -i " + shlex.quote(cert) + " "
              "root@siteB " + shlex.quote(bad) + " 2>&1")
          assert 'clan-destiny-backups: {"error"' in out, out
          # The legitimate paths still work afterwards (server not wedged):
          siteA.succeed("clan-destiny-backups dump --job push-a-to-b")
    '';
}
