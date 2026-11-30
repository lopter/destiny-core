# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

# `clan-destiny ai-agents ssh-ca` from end to end: the toolbelt provisions a
# real OpenBao, a session asks for a certificate, the operator approves it
# at a terminal, and sshd lets root in on the machine the certificate names
# and on no other.
#
# `pass` is the real one, over a GnuPG key with no passphrase. `clan` is a stub
# that writes each var to a file, because the toolbelt package does not carry
# the clan CLI (see package.nix). The last subtest runs a session as a user
# without privileges, in the real claude-sandbox.
{
  pkgs,
  toolbelt,
  claude-sandbox,
}:
let
  certs = import (pkgs.path + "/nixos/tests/common/acme/server/snakeoil-certs.nix");
  openBaoDomain = certs.domain;

  varsDir = "/var/lib/fake-clan-vars";
  fakeClan = pkgs.writeShellApplication {
    name = "clan";
    text = ''
      [ "$1 $2" = "vars set" ] || {
        printf >&2 "fake clan: only \`vars set\` is supported, got: %s\n" "$*"
        exit 2
      }
      dest="${varsDir}/$3/$4"
      mkdir -p "$(dirname "$dest")"
      cat > "$dest"
    '';
  };

  # The operator at a terminal: approve-cert refuses a standard input that
  # is not one, and asks for a code that it prints with the request.
  approve =
    pkgs.writers.writePython3Bin "approve" { libraries = [ pkgs.python3Packages.pexpect ]; }
      ''
        import sys

        import pexpect

        accessor, answer, *options = sys.argv[1:]
        arguments = ["ai-agents", "ssh-ca", "approve-cert", *options]
        child = pexpect.spawn(
            "clan-destiny", arguments, encoding="utf-8", timeout=60
        )
        child.logfile_read = sys.stdout
        child.expect("Accessor of the request")
        child.sendline(accessor)
        if answer == "early-yes":
            child.send("y\r")
        asked = child.expect([r"Type (\d+) to approve", pexpect.EOF]) == 0
        if asked:
            code = child.match.group(1)
            another_code = code[:-1] + str((int(code[-1]) + 1) % 10)
            replies = {
                "code": code,
                "another-code": another_code,
                "yes": "y",
                "early-yes": "",
            }
            child.sendline(replies[answer])
            child.expect(pexpect.EOF)
        child.close()
        sys.exit(1 if child.exitstatus is None else child.exitstatus)
      '';

  # The credential of the workstation, where clan vars deploy it, and a
  # secret of another generator that the same user owns.
  secretsDir = "/run/secrets/vars/per-machine/workstation";
  credentialDir = "${secretsDir}/clan-destiny-ai-agents-ssh-ca-requester";
  decoySecret = "${secretsDir}/another-generator/secret";

  # A session, inside the sandbox: what it cannot reach, what it can, then a
  # certificate and a login with it.
  sandboxProbe = pkgs.writeShellScript "sandbox-probe" ''
    set -euo pipefail
    # `set -e` does not stop on a command that `!` negates.
    refuse() {
      if "$@"; then
        printf >&2 'sandbox-probe: this must fail and did not: %s\n' "$*"
        exit 1
      fi
    }
    test ! -e "$HOME/.gnupg"
    test ! -e "$HOME/.password-store"
    # gpg-connect-agent exits with 0 when no agent answers.
    agent="$(gpg-connect-agent --no-autostart /bye 2>&1)"
    case "$agent" in
      *"no gpg-agent running"*) ;;
      *)
        printf >&2 'sandbox-probe: a gpg-agent answered: %s\n' "$agent"
        exit 1
        ;;
    esac
    test -r ${credentialDir}/vaultRoleId
    test -r ${credentialDir}/vaultSecretId
    test ! -e ${decoySecret}
    refuse touch /home/agent/projs/written
    key="$(clan-destiny ai-agents ssh-ca request-cert \
      --host host --reason 'in the sandbox')"
    ssh -F "$(dirname "$key")/ssh_config" -o BatchMode=yes \
      -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/dev/null \
      host id -un
    echo done
  '';
  agentSession = pkgs.writeShellScript "agent-session" ''
    export SHARED_CLAUDE_TMP="$HOME/shared"
    CLAUDE_SANDBOX_RUN_PATHS="$(printf '%s\n' \
      ${credentialDir}/vaultRoleId ${credentialDir}/vaultSecretId)"
    export CLAUDE_SANDBOX_RUN_PATHS
    exec claude-sandbox ${sandboxProbe}
  '';

  # A machine that AI agent sessions can log in to. The line that trusts the
  # CA is written by the test script, because the CA key pair is made at run
  # time; it has the form that the NixOS module of clan-destiny writes.
  mkHost = {
    services.openssh = {
      enable = true;
      settings = {
        PasswordAuthentication = false;
        KbdInteractiveAuthentication = false;
        PermitRootLogin = "yes";
        LogLevel = "VERBOSE";
      };
    };
  };
in
{
  name = "toolbelt-ai-agents-ssh-ca";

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

    workstation =
      { nodes, ... }:
      {
        security.pki.certificateFiles = [ certs.ca.cert ];
        # The certificate of OpenBao names this domain.
        networking.extraHosts = ''
          ${nodes.openbao.networking.primaryIPAddress} ${openBaoDomain}
        '';
        environment.variables = {
          BAO_ADDR = "https://${openBaoDomain}:8200";
          BAO_CACERT = "${certs.ca.cert}";
        };
        # claude-sandbox gives the sandbox its own network namespace with
        # pasta, and needs a nameserver line; names resolve from /etc/hosts.
        boot.kernelModules = [ "tun" ];
        networking.nameservers = [ "192.0.2.53" ];
        users.users.agent = {
          isNormalUser = true;
          uid = 1000;
        };
        environment.systemPackages = [
          approve
          claude-sandbox
          fakeClan
          toolbelt
          pkgs.gnupg
          pkgs.jq
          pkgs.openbao
          pkgs.openssh
          pkgs.pass
          pkgs.procps
        ];
      };

    host = mkHost;
    other = mkHost;
  };

  testScript = # python
    ''
      import json
      import shlex

      VARS = "${varsDir}"
      PASS_DIR = "io/lightsd/pki/vault"
      GENERATOR = f"{VARS}/workstation/clan-destiny-ai-agents-ssh-ca-requester"
      # The `clan` stub deploys no var: a command that root runs names the
      # two files.
      CREDENTIAL = (
          f"--vault-role-id-path {GENERATOR}/vaultRoleId "
          f"--vault-secret-id-path {GENERATOR}/vaultSecretId"
      )
      CLI = "clan-destiny ai-agents ssh-ca"
      APPROLE = "ai-agents-workstation"
      SIGN = "ssh-ai-agents-ca/sign/root"
      SSH = (
          "ssh -o BatchMode=yes -o IdentitiesOnly=yes "
          "-o StrictHostKeyChecking=accept-new"
      )
      SESSION_DIRS = "find /run -maxdepth 1 -name 'ai-agents-ssh-ca-*' | wc -l"
      # Longer than one poll of request-cert.
      ONE_POLL = "sleep 5"

      def start_request(name, options):
          """Start request-cert in the background; return the accessor."""
          workstation.succeed(
              f"{CLI} request-cert {CREDENTIAL} {options} "
              f"> /root/{name}.out 2> /root/{name}.err &"
          )
          workstation.wait_until_succeeds(
              f"grep -q 'accessor:' /root/{name}.err", timeout=30
          )
          return workstation.succeed(
              f"sed -n 's/.*accessor: *//p' /root/{name}.err"
          ).strip()

      def approve(accessor, answer="code", approver="operator", pass_dir=PASS_DIR):
          return (
              f"approve {accessor} {answer} "
              f"--approver-name {approver} --pass-dir {pass_dir} 2>&1"
          )

      def key_of(name):
          workstation.wait_until_succeeds(f"test -s /root/{name}.out", timeout=30)
          return workstation.succeed(f"cat /root/{name}.out").strip()

      def bao_as(token, arguments, body=None):
          """Run bao on the workstation with a token; return (status, output)."""
          command = f"BAO_TOKEN={shlex.quote(token)} bao {arguments} 2>&1"
          if body is not None:
              command += f" <<'EOF'\n{json.dumps(body)}\nEOF"
          return workstation.execute(command)

      start_all()

      with subtest("OpenBao up, initialised, unsealed"):
          openbao.wait_for_unit("openbao.service")
          openbao.wait_for_open_port(8200)
          init = json.loads(openbao.succeed(
              "bao operator init -format=json -key-shares=1 -key-threshold=1"))
          openbao.succeed(f"bao operator unseal {init['unseal_keys_b64'][0]}")
          root_token = init["root_token"]

      with subtest("A pass store that holds the root token"):
          workstation.succeed(
              "gpg --batch --pinentry-mode loopback --passphrase \"\" "
              "--quick-gen-key operator@test default default never"
          )
          workstation.succeed("pass init operator@test")
          workstation.succeed(
              f"printf '%s' {shlex.quote(root_token)} "
              f"| pass insert --multiline {PASS_DIR}/root_token"
          )
          workstation.succeed("mkdir /root/clan && touch /root/clan/inventory.json")

      with subtest("init checks the machines before it makes anything"):
          output = workstation.fail(
              f"cd /root/clan && {CLI} init --approver-name operator "
              "--machine host --machine Not_A_Name 2>&1"
          )
          assert "not usable in a principal" in output, output
          status, _ = bao_as(root_token, "read sys/mounts/ssh-ai-agents-ca")
          assert status != 0
          workstation.fail(f"pass ls {PASS_DIR}/ssh-ai-agents-ca")

      with subtest("init provisions the CA, the role, the policies, the approver"):
          workstation.succeed(
              f"cd /root/clan && {CLI} init --approver-name operator "
              "--machine host --machine other"
          )
          escrow = workstation.succeed(
              f"pass show {PASS_DIR}/ssh-ai-agents-ca/private-key")
          workstation.succeed(
              f"pass show {PASS_DIR}/ssh-ai-agents-ca/approver-password")
          # The var goes to the first machine of the role.
          ca_pub = workstation.succeed(
              f"cat {VARS}/host/clan-destiny-ai-agents-ssh-ca/ssh-public-key"
          ).strip()

      with subtest("The approver token has three uses and two minutes"):
          _, output = bao_as(
              root_token, "read -format=json auth/userpass/users/operator")
          user = json.loads(output)["data"]
          assert user["token_num_uses"] == 3, user
          assert user["token_ttl"] == 120, user
          assert user["token_max_ttl"] == 120, user
          assert user["token_no_default_policy"] is True, user
          assert user["token_policies"] == ["ssh-ai-agents-approver"], user

      with subtest("A second init replaces nothing"):
          output = workstation.fail(
              f"cd /root/clan && {CLI} init --approver-name operator "
              "--machine host 2>&1"
          )
          assert "Refusing to run" in output, output
          assert escrow == workstation.succeed(
              f"pass show {PASS_DIR}/ssh-ai-agents-ca/private-key")

      with subtest("rotate-approle gives the workstation its credential"):
          workstation.succeed(
              "cd /root/clan && clan-destiny vault rotate-approle "
              f"--role {APPROLE} --vault-policy ssh-ai-agents-requester "
              "--vars-generator clan-destiny-ai-agents-ssh-ca-requester "
              "--machine workstation"
          )

      with subtest("Each machine trusts the CA for its own principal"):
          for node, machine in ((host, "host"), (other, "other")):
              node.wait_for_unit("sshd.service")
              line = f'cert-authority,principals="root@{machine}" {ca_pub}'
              node.succeed("install -d -m 700 /root/.ssh")
              node.succeed(
                  f"cat > /root/.ssh/authorized_keys <<'EOF'\n{line}\nEOF")

      with subtest("No certificate before the approval"):
          accessor = start_request("first", "--host host --reason 'vm test'")
          workstation.succeed(ONE_POLL)
          workstation.fail("test -s /root/first.out")

      with subtest("approve-cert refuses an input that is not a terminal"):
          output = workstation.fail(
              f"echo {accessor} | {CLI} approve-cert "
              "--approver-name operator 2>&1"
          )
          assert "needs a terminal" in output, output

      with subtest("A yes, typed early or at the question, approves nothing"):
          for answer in ("early-yes", "yes", "another-code"):
              output = workstation.fail(approve(accessor, answer=answer))
              assert "Declined." in output, output
          workstation.succeed(ONE_POLL)
          workstation.fail("test -s /root/first.out")

      with subtest("The code approves, and the certificate is for its machine"):
          output = workstation.succeed(approve(accessor))
          for line in (
              "from:        the workstation workstation (AppRole " + APPROLE,
              'reason:      "vm test"',
              "root on:     host",
              "valid for:   15 minutes",
              "last start:  20",
          ):
              assert line in output, output
          fingerprint = workstation.succeed(
              "sed -n 's/.*session key: //p' /root/first.err").strip()
          assert fingerprint in output, output
          key = key_of("first")
          assert workstation.succeed(
              f"{SSH} -i {key} root@host id -un").strip() == "root"

      with subtest("sshd logs the workstation and the reason"):
          host.wait_until_succeeds(
              "journalctl --grep "
              "'Accepted publickey for root .* ID ai-agents@workstation: vm test'"
          )

      with subtest("The certificate is refused on a machine it does not name"):
          workstation.fail(f"{SSH} -i {key} root@other true")
          other.wait_until_succeeds(
              "journalctl --grep "
              "'Certificate does not contain an authorized principal'"
          )

      with subtest("The certificate gives a terminal and no forwarding"):
          listing = workstation.succeed(f"ssh-keygen -L -f {key}-cert.pub")
          assert "permit-pty" in listing, listing
          assert "forwarding" not in listing, listing
          assert "Critical Options: (none)" in listing, listing

      with subtest("An approver outside the group cannot approve"):
          accessor = start_request("outsider", "--host host --reason outsider")
          openbao.succeed(
              f"BAO_TOKEN={shlex.quote(root_token)} bao write "
              "auth/userpass/users/outsider password=outsider-password "
              "token_policies=ssh-ai-agents-approver token_num_uses=3"
          )
          workstation.succeed(
              "printf outsider-password | pass insert --multiline "
              "outsider/ssh-ai-agents-ca/approver-password"
          )
          output = workstation.fail(
              approve(accessor, approver="outsider", pass_dir="outsider"))
          assert "did not count the approval" in output, output
          workstation.succeed(ONE_POLL)
          workstation.fail("test -s /root/outsider.out")

      with subtest("A request-cert that is terminated leaves nothing"):
          before = int(workstation.succeed(SESSION_DIRS))
          workstation.succeed("pkill -TERM -f 'ssh-ca [r]equest-cert'")
          workstation.wait_until_fails("pgrep -f 'ssh-ca [r]equest-cert'", timeout=30)
          assert int(workstation.succeed(SESSION_DIRS)) == before - 1

      with subtest("request-cert refuses a machine that the role does not list"):
          before = int(workstation.succeed(SESSION_DIRS))
          output = workstation.fail(
              f"{CLI} request-cert {CREDENTIAL} "
              "--host workstation --reason stale 2>&1"
          )
          assert "Not machines that accept" in output, output
          assert "host, other" in output, output
          assert "sync-role" in output, output
          assert "accessor:" not in output, output
          assert int(workstation.succeed(SESSION_DIRS)) == before

      with subtest("sync-role adds a machine to the role"):
          workstation.succeed(
              f"cd /root/clan && {CLI} sync-role "
              "--machine host --machine other --machine workstation"
          )
          accessor = start_request("synced", "--host workstation --reason synced")
          workstation.succeed(approve(accessor))
          key_of("synced")

      with subtest("A request built by hand is refused before the question"):
          role_id = workstation.succeed(f"cat {GENERATOR}/vaultRoleId").strip()
          secret_id = workstation.succeed(
              f"cat {GENERATOR}/vaultSecretId").strip()
          requester_token = json.loads(workstation.succeed(
              "bao write -format=json auth/approle/login "
              f"role_id={role_id} secret_id={secret_id}"
          ))["auth"]["client_token"]
          good = {
              "public_key": workstation.succeed(f"cat {key}.pub").strip(),
              "valid_principals": "root@host",
              "ttl": "15m",
              "key_id": "ai-agents@workstation: by hand",
          }
          by_hand = {
              "an extension": good | {
                  "extensions": {"permit-port-forwarding": ""}},
              "the principal root": good | {"valid_principals": "root"},
              "another workstation in the key id": good | {
                  "key_id": "ai-agents@other: by hand"},
              "a reason that reads as a field": good | {
                  "key_id": "ai-agents@workstation: ok  valid for: 5 minutes"},
          }
          for what, body in by_hand.items():
              _, output = bao_as(
                  requester_token, f"write -format=json {SIGN} -", body=body)
              wrapped = json.loads(output)["wrap_info"]
              output = workstation.fail(approve(wrapped["accessor"]))
              assert "Request refused" in output, (what, output)
              assert "to approve" not in output, (what, output)

      with subtest("The role refuses what it must, even when it is approved"):
          workstation.succeed("ssh-keygen -q -t rsa -b 2048 -N \"\" -f /root/rsa")
          hostile = {
              "an extension": good | {
                  "extensions": {"permit-port-forwarding": ""}},
              "a critical option": good | {
                  "critical_options": {"force-command": "/bin/true"}},
              "a host certificate": good | {"cert_type": "host"},
              "61 minutes": good | {"ttl": "61m"},
              "the principal root": good | {"valid_principals": "root"},
              "a machine outside the role": good | {
                  "valid_principals": "root@elsewhere"},
              "no principal": {
                  k: v for k, v in good.items() if k != "valid_principals"},
              "an RSA key": good | {
                  "public_key": workstation.succeed("cat /root/rsa.pub").strip()},
          }
          password = workstation.succeed(
              f"pass show {PASS_DIR}/ssh-ai-agents-ca/approver-password").strip()
          for what, body in (("the control", good), *hostile.items()):
              _, output = bao_as(
                  requester_token, f"write -format=json {SIGN} -", body=body)
              wrapped = json.loads(output)["wrap_info"]
              # The approval goes straight to OpenBao, past approve-cert.
              approver_token = json.loads(workstation.succeed(
                  "bao write -format=json auth/userpass/login/operator "
                  f"password={password}"
              ))["auth"]["client_token"]
              _, output = bao_as(
                  approver_token,
                  "write -format=json sys/control-group/authorize "
                  f"accessor={wrapped['accessor']}",
              )
              assert json.loads(output)["data"]["approved"] is True, (what, output)
              status, output = bao_as(wrapped["token"], "unwrap -format=json")
              if what == "the control":
                  assert status == 0 and "signed_key" in output, output
              else:
                  assert status != 0 and "signed_key" not in output, (what, output)

      with subtest("A session in claude-sandbox gets a certificate, and no more"):
          # The user has a pass store and a gpg-agent outside the sandbox.
          workstation.succeed(
              "su - agent -c 'gpg --batch --pinentry-mode loopback "
              "--passphrase \"\" --quick-gen-key agent@test default default never "
              "&& pass init agent@test && echo s | pass insert -e s "
              "&& gpgconf --launch gpg-agent'"
          )
          # What claude-sandbox binds without `-try`.
          for path in ("claude", "projs", "snippets"):
              workstation.succeed(
                  f"install -d -o agent /home/syncthing/archives/{path}")
          workstation.succeed(
              "su - agent -c 'mkdir -p shared .cache .ssh projs "
              "&& touch .ssh/config'"
          )
          workstation.succeed(
              "install -d -o agent -m 700 ${credentialDir} "
              "$(dirname ${decoySecret})"
          )
          for name in ("vaultRoleId", "vaultSecretId"):
              workstation.succeed(
                  f"install -o agent -m 400 {GENERATOR}/{name} "
                  f"${credentialDir}/{name}"
              )
          workstation.succeed("install -o agent -m 400 /dev/null ${decoySecret}")
          # The redirections are outside `su`: the driver waits for the end
          # of the output of the command it runs.
          workstation.succeed(
              "su - agent -c ${agentSession} "
              "> /home/agent/shared/probe.out 2> /home/agent/shared/probe.err &"
          )
          try:
              workstation.wait_until_succeeds(
                  "grep -q 'accessor:' /home/agent/shared/probe.err",
                  timeout=60,
              )
              accessor = workstation.succeed(
                  "sed -n 's/.*accessor: *//p' /home/agent/shared/probe.err"
              ).strip()
              workstation.succeed(approve(accessor))
              workstation.wait_until_succeeds(
                  "grep -qx done /home/agent/shared/probe.out", timeout=60
              )
          except Exception:
              _, output = workstation.execute(
                  "cat /home/agent/shared/probe.out /home/agent/shared/probe.err"
              )
              print(f"The session in the sandbox wrote:\n{output}")
              raise
          assert "root" in workstation.succeed("cat /home/agent/shared/probe.out")
    '';
}
