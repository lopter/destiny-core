<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# §8 Source references

Every load-bearing claim in this specification is anchored here to a repository,
commit, and `file:line` (or symbol). Line numbers are as of the commits in
§0.6; re-anchor on the named symbol if they drift.

## 8.1 destiny-core `63f414d` — the code being changed

| Anchor | What it grounds |
| --- | --- |
| `library/python/backups/clan_destiny/backups/config.py:10-21` | `BaseModel` camelCase/frozen/strict (§0.5, §1) |
| `config.py:51-75` | `OpenBao` model + TLS-name validator (§1.4) |
| `config.py:78-89` | `SSH` model + key properties (§1.5) |
| `config.py:97-103` | `_validate_absolute` / `AbsolutePath` (§1.3, §1.4) |
| `config.py:106-135` | `BackupJob` + `validate_job_requirements` (§1.3) |
| `config.py:138-186` | `ValidationContext`, `Config`, `load` (deleted/rewritten; §1.2, §1.6) |
| `__main__.py:18-83` | CLI group + `validate-config` + `--fqdn` (§4.1, §4.2) |
| `dump/__init__.py:23-42` | `dump` group, `is-mounted`/`run` commands (§4.1) |
| `dump/__init__.py:45-104` | `_send_status_email` (§2.7) |
| `dump/__init__.py:107-171` | fleet loop `run()` (§2.6) |
| `dump/job.py:19-52` | `BackupResult` capture machinery (§2.2) |
| `dump/job.py:55-111` | `BackupJob` base, `from_name_and_config`, `run` (§2.4) |
| `dump/job.py:114-211` | `RsyncBackupJob` (§2.4, §3) |
| `dump/job.py:213-332` | `ResticB2BackupJob` (§2.4, §2.6) |
| `dump/rsync.py:23-43` | `_make_base` ssh plumbing (§3.6) |
| `dump/rsync.py:79-121` | `copy`, `_make_server_src_dst`, `server_mirror_copy` (deleted; §3.6) |
| `ssh_ca.py:29-33` | AppRole login (§4.3) |
| `ssh_ca.py:41-72` | `issue_cert` + client-chosen `force-command` (removed; §3.1, §4.3) |
| `ssh_ca.py:95-125` | `TLSAdapter` (unchanged; §4.3) |
| `sshd_agent/command.py:15-37` | envvar options + debug stub (§3.3) |
| `sshd_agent/auth_info.py:11-78` | cert parse + `read_string` (§3.2) |
| `restore/__init__.py:17-81` | old restic-only restore (folded in; §2.1, §2.6) |
| `interactive.py:17-50` | current interactive + `setup_debug_scripts` (§4.4) |
| `utils.py:14-68` | `is_mounted`, `make_tmp_dir` (§2.6, §3.3) |
| `flake-module.nix:38-39` | `pkgs.python3Packages` (3.13 default; §0.4) |
| `flake-module.nix:45-391` | `checks.rsync-dump-restore` VM test (§7.6) |
| `flake-module.nix:201-218` | permissive test role, `allowed_critical_options="force-command"` (§7.6) |
| `setup.py` | console-script entry point, `include_package_data` (§2.1) |
| `tests/conftest.py:89-301` | OpenBao/sshd integration fixtures (§7.2) |
| `tests/conftest.py:128-143` | test role config (permissive; retargeted §7.2) |
| `tests/test_ssh_ca.py:6-22` | cert assertions incl. `force-command` (§7.3) |
| `tests/test_sshd_agent.py:9-57` | WIP test + `Config(...)` construction (§7.4) |
| `tests/sshd_config.in:7,12,16` | `ExposeAuthInfo`, `PermitRootLogin`, `TrustedUserCAKeys` (§5.7, §7.2) |
| `library/python/toolbelt/toolbelt/commands/vault.py:347-462` | `rotate-approle` (§6.4) |
| `vault.py:357-401` | policy path default `../destiny-config/...` (§6.5) |
| `vault.py:412,432,452-460` | policy-name = role; `clan vars set` (§6.4) |
| `vault.py:274-318` | `init` (bao CLI style model; §6.2) |
| `toolbelt/commands/utils/clan.py:10-46` | `ensure_root_directory`, `vars_set/get` (§6.1, §6.2) |
| `toolbelt/__init__.py:45-50` | command registration (§6.1) |

## 8.2 clan-destiny `05d3f72`

| Anchor | What it grounds |
| --- | --- |
| `library/nix/nixosModules/backups.nix:14-108` | `clan-destiny.backups` options (§5.2) |
| `backups.nix:110-153` | JSON generation + `checkPhase` (`--fqdn`) (§5.3) |
| `backups.nix:155-217` | per-machine `clan-destiny-backups` generator, timer, service (§5.1) |
| `nixosModules/ssh.nix:20-38` | `knownHosts` consumption via `lib.pipe`; `PermitRootLogin="yes"` (§5.6, §5.7) |
| `nixosModules/typed-tags.nix:6-58` | `typed-tags.knownHosts` schema (`hostNames`/`sshPubKey`) (§1.5, §5.6) |
| `nixosModules/vault.nix:9,11,68` | `ports.vault`, `destiny-config.lib.vault.fqdn` (§5.3) |
| `vault.nix:92-106` | snapshooter AppRole generator pattern (§5.4.1) |
| `vault.nix:171-179` | `clan-destiny-vault-common`: `share=true` + `secret=false` + persisted prompt (§5.4) |
| `nixosModules/nginx.nix:53-70` | AppRole creds generator + `files.*.path` consumption (§5.4.1) |

## 8.3 destiny-config `08aca12`

| Anchor | What it grounds |
| --- | --- |
| `library/nix/nixosModules/backups.nix:1-32` | companion value-setter, B2 jobs (§5.8) |
| `library/nix/knownHosts.nix` (+ `flake-module.nix:5`) | `lib.knownHosts` data shape (§1.5, §5.6) |
| `library/vault-policies/*.hcl` | five existing policies to relocate (§6.5) |
| `vanguard-analyzer/tests/test_parse_pdf_statement.py:294-318` | `dobles.expect(...).with_args(...).and_return(...).once()` (§7.1) |
| `rental-manager/tests/test_rent_receipt.py:186-225` | `InstanceDouble`, module/constructor stubbing (§7.1) |
| `rental-manager/tests/conftest.py:240-266` | fixture-as-double-factory, `with_args_validator` (§7.1) |

## 8.4 openbao `988c88d7ef`

| Anchor | What it grounds |
| --- | --- |
| `builtin/logical/ssh/path_issue_sign.go:297-321` | `calculateCriticalOptions`: default-applies-only-when-empty; empty allowed = allow-all; `"none"` sentinel (§6.3) — **the most important citation in this spec** |
| `path_issue_sign.go:323-377` | `calculateExtensions`: empty `allowed_extensions` = deny-all; `"*"` = allow-all (§6.3) |
| `path_issue_sign.go:148-152` | sign response: `serial_number`, `signed_key`, `issuer_id` (§4.3) |
| `path_roles.go:121-131,185-200,227-248,249-285,295-338,371-398` | role field registrations + defaults (`default_user`, `allowed_users`, `ttl`/`max_ttl`, critical-options/extensions, cert/key-id flags, `not_before_duration`, `allow_empty_principals`) (§6.2) |
| `path_config_ca.go:34,43` + `fields.go:23-59` | `config/ca` path, `UpdateOperation`, import fields (§6.2) |
| `path_sign.go:15,24,29-67` | `sign/:role`, `UpdateOperation`, request/response fields (§6.2, §6.5) |
| `vault/logical_system_paths.go:4381` + `logical_system.go:978` | `POST /sys/mounts/<path>` `{type}` mount handler (§6.2) |
| `api/env.go` (`ReadBaoVariable`) | `BAO_*` with `VAULT_*` fallback; headers stay `X-Vault-Token` (background for `bao`/`hvac` interop) |

## 8.5 rsync `3305a7a0` (v3.4.1, protocol 32)

| Anchor | What it grounds |
| --- | --- |
| `options.c:2596` | `--server` written first (§3.7 rule 1) |
| `options.c:2598-2599` | `--sender` iff `!am_sender` (client is receiver) (§3.5) |
| `options.c:2601-2713` | short-option blob assembly + attach (§3.7 rule 3) |
| `options.c:2807-2831` | delete family emitted only when `am_sender` (client) (§3.5) |
| `options.c:3003-3047` | `maybe_add_e_option`: `-e<blob>` is build-/negotiation-dependent (§3.7 rule 3) |
| `options.c:1530` | `-a` → `-rlptgoD` (§3.5 context) |
| `main.c:504-615` | `do_cmd` remote argv order; literal `.` then path (§3.7 rule 5) |
| `rsync.h:114` | `PROTOCOL_VERSION 32`; `version.h` `RSYNC_VERSION 3.4.1` |
| `support/rrsync:164-167,171,27-129,197,295-339` | prior-art validation: command shape, `--sender ` prefix, option tables, `-e` blob tolerance, path confinement (§3.7) |

## 8.6 clan-core `8d5cb86a1`

| Anchor | What it grounds |
| --- | --- |
| `modules/clan/export-modules/generic-generator.nix:47,237-251,363` | `prompts.<n>.persist` materialises `files.<n>` (§5.4) |
| `generic-generator.nix:132-205` | file submodule: `owner`/`group`/`mode`/`neededFor` (§5.4) |
| `generic-generator.nix:314-317` | `share` (generate-once, reuse across machines) (§5.4, §6.4) |
| `modules/clan/vars/settings-opts.nix:35-91` | `secret`, `path`, `exists` semantics (§5.4) |
| `nixosModules/clanCore/vars/secret/sops/*` | sops deployment to `/run/secrets*` (background) |

## 8.7 Specs / man pages

| Source | What it grounds |
| --- | --- |
| draft-miller-ssh-cert-06 §2 | ed25519 cert wire field order (host key field 3, signature key field 13) (§3.2) |
| draft-miller-ssh-cert-06 §2.1.4 | critical-options/extensions encoding; critical = must-understand, extensions = may-ignore (§3.2, §6.3) |
| RFC 4253 §6.6 / RFC 4251 §5 | SSH public-key wire format; `string` encoding (§1.5, §3.2) |
| `man sshd_config` | `TrustedUserCAKeys`, `AuthorizedPrincipalsFile`, `ExposeAuthInfo`, `ForceCommand`/`SSH_ORIGINAL_COMMAND`, `PermitRootLogin` (§5.7, §3.1) |

## 8.8 Toolchain versions (for §0.4)

| Source | Fact |
| --- | --- |
| cpython `c63aec69bd5` | tag is `Python 3.14.6` (3.14 available if a feature earns it) |
| dobles `4b5a491` (v4.0.2) | pytest-plugin auto-verify/teardown; CI only 3.9–3.12 → validate on 3.14 if chosen (§0.4, §7.1) |
| click `cdab890` (8.3.x) | `requires-python>=3.10`, py3.14 tested; `CliRunner` captures stderr separately (§7.4.2) |
| pytest `c5da826ea` (9.1.dev) | classifiers include 3.14 |
| nixpkgs test driver | `testScript` checked by Astral `ty` + `ruff`, not mypy/pyflakes (§7.6) |
