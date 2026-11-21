<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 13. The Python packages

This section gives the division of the Python code into packages, the
imports that are permitted between them, and the conventions that each
module follows. The code in destiny-core is authoritative for its shape:
this section names modules, classes and functions and states their
contracts, and it does not repeat their bodies.

Invariants: K-1, I-2, I-12 (§18).

## 13.1 The eight packages

All eight are in destiny-core under `library/python/`. They follow
`library/python/AGENTS.md` and `library/python/new-package-setup.claude.md`.
Each one has `setup.py`, `flake-module.nix`, `package.nix`, `ruff.toml`,
`mypy.ini`, `.envrc` and `tests/`. The six packages that have a program
also have `bin/`. The two libraries do not.

| Directory | Nix attribute | Namespace | Console scripts |
|---|---|---|---|
| `common` | `common` | `clan_destiny.common` | none |
| `buildbot/common` | `buildbot-common` | `clan_destiny.buildbot.common` | none |
| `buildbot/master` | `buildbot-master` | `clan_destiny.buildbot.master` | `clan-destiny-buildbot-master` |
| `buildbot/evaluator` | `buildbot-evaluator` | `clan_destiny.buildbot.evaluator` | `clan-destiny-evaluator`, `clan-destiny-eval-jobs` |
| `buildbot/signer` | `buildbot-signer` | `clan_destiny.buildbot.signer` | `clan-destiny-signer`, `clan-destiny-signer-store` |
| `buildbot/vars-gate` | `buildbot-vars-gate` | `clan_destiny.buildbot.vars_gate` | `clan-destiny-vars-gate` |
| `buildbot/changesource` | `buildbot-changesource` | `clan_destiny.buildbot.changesource` | `clan-destiny-git-changesource` |
| `deploy-agent` | `deploy-agent` | `clan_destiny.deploy_agent` | `clan-destiny-deploy-agent` |

The distribution names are `clan-destiny-common`,
`clan-destiny-buildbot-<name>` and `clan-destiny-deploy-agent`.
`library/python/buildbot/flake-module.nix` imports the six `buildbot/*`
flake modules.

**One package for each host role.** A host installs the package of its
role and the dependencies of that package. `buildbot` is a dependency of
`buildbot-master` only:

| Host role | Installs |
|---|---|
| the master host | `buildbot-master`, and through it `buildbot-common` and `deploy-agent` |
| the build host | `buildbot-evaluator`, and through it `buildbot-vars-gate` and `buildbot-common`; a buildbot worker; `buildbot-signer`, only for the forced command of `clan-signer-store`; `deploy-agent`, also on the `PATH` of the worker for `reconcile-signatures` (§12.11) |
| the signer host | `buildbot-signer` |
| the git server host, which is the master host | `buildbot-changesource`, through the hook module of §14.1 |
| each deployable machine (§15.2) | `deploy-agent` |

### Namespaces and markers

`clan_destiny/` and `clan_destiny/buildbot/` are implicit namespace
packages (PEP 420). Do not add an `__init__.py` at either level: six
distributions install below the second and two below the first, thus more
than one distribution would contain the file. Each sub-package below
these two levels belongs to exactly one distribution and has an
`__init__.py`. There is one exception: `master/steps/` has no
`__init__.py`, and contains `nix/` (a regular package) and `utils.py`.

`py.typed` is declared on the sub-package, for example
`package_data={"clan_destiny.buildbot.common": ["py.typed"]}`, and not on
a namespace level. The `strict` mypy of a consumer analyses an installed
dependency only if it has the marker. Without the marker, each value from
the dependency has the type `Any`.

Each `setup.py` limits its search with
`setuptools.find_namespace_packages(include=["clan_destiny*"])`. A search
without a limit also returns `tests`. Several of these distributions
install into one environment, where each one would install its own
`site-packages/tests/`. Thus code that two suites share is under
`clan_destiny.*`, because `tests/` is not installed.

### The graph

```
common
 ├── buildbot-common
 │    ├── buildbot-evaluator ──→ buildbot-vars-gate
 │    ├── buildbot-signer
 │    └── buildbot-master ──→ deploy-agent
 └── buildbot-evaluator
buildbot-vars-gate, buildbot-changesource, deploy-agent: none of our packages
```

`package.nix` of each package declares these edges, and the imports
agree with them: no import uses an edge that is not in the graph.
`buildbot-evaluator` depends on `common` directly, for
`clan_destiny.common.systemd`, `substitute` and `netstrings`. Four edges
have a rule:

- **`buildbot-master` → `deploy-agent`, and not the opposite.** The
  master decodes the replies of the agent with the models of the agent
  (§13.7). The agent is an enforcement point (§3.6), thus it depends on
  none of our packages: the dependency goes from the party that asks to
  the party that decides.
- **`buildbot-common` declares the messages of the evaluator and of the
  signer.** The rule for each protocol: `buildbot.common.protocol`
  declares it, unless its remote end must depend on nothing. In that case
  the remote end declares it, and the caller imports it. The agent is the
  only such remote end. If each service declared its own messages, the
  closure of the master would contain `nix-eval-jobs` and `nix` only to
  type check a field name. Neither service is an enforcement point against
  the code of the master.
- **`buildbot-evaluator` → `buildbot-vars-gate`.** The gate runs in the
  evaluator one time for each evaluation, on metadata that nix-eval-jobs
  returns with each toplevel. `--select` adds `clanDestinyVars`, which is
  the result of the function body that `gate.guarded_metadata` builds, and
  `clanDestinyMachines`, the names of all the configurations of the commit.
  `--apply` returns the two as the `vars` and `machines` of `extraValue`,
  which `models.JobSuccess.vars_metadata` and
  `models.JobSuccess.commit_machines` read. `gate.read_guarded`,
  `gate.check_machine` and `gate.shared_generator_conflicts` decide from
  this metadata, thus the tree is evaluated one time.
  `gate.check_machines`, which the command line of the operator calls,
  runs its own `nix eval`.
- **`buildbot-vars-gate` and `buildbot-changesource` depend on none of
  our packages.** Neither is an end of a socket protocol of ours. The
  change source is the only package of this set that the hook needs.

### One development shell

`devShells.buildbot` (`library/python/buildbot/flake-module.nix`) is the
aggregate shell. It uses `inputsFrom` with the shells of the six
`buildbot/*` packages, of `deploy-agent` and of `common`. Its hook puts
the root of each package on `PYTHONPATH` and each `bin/` on `PATH`. Thus
one `mypy` run checks a change to two packages, and the console scripts
run from the working tree. Without the root of `common`,
`clan_destiny.common` would be the installed copy that `buildbot-common`
propagates. The aggregate shell contains buildbot, because the master
needs it. Thus it cannot show that a service does not import buildbot:
use the shell of the package, or the build of the package, for that check.

### `package.nix`

`package.nix` sets `PATH` through `makeWrapperArgs` with each tool that
the package calls through `subprocess`, and unsets `PYTHONPATH`, as
`AGENTS.md` requires. A service has no login shell, thus a name that does
not resolve would show only at the first request. The two libraries have
no program and no wrapper.

| Package | `PATH` | Reason |
|---|---|---|
| `common` | none | no program, no subprocess |
| `buildbot-common` | none | no program. `refs` runs `git ls-remote` (§7.4, §8.5), thus the evaluator and the signer have `git`, and the suite has `git` as a check input |
| `buildbot-master` | none | `PYTHONPATH` is unset only. The shell steps run on a worker. `check-agents` runs `ssh` from the environment of the operator |
| `buildbot-evaluator` | `git`, `nix`, `nix-eval-jobs`, `systemd` | the resolution; the flake source path; the evaluation of §8.3; the `systemd-inhibit` of §6.4 |
| `buildbot-signer` | `git`, `nix`, `openssh` | the resolution, which the signer does itself (§7.4); `nix store sign --store ssh-ng://… --recursive`; its own connections to the build host (§7.7) |
| `buildbot-vars-gate` | `nix` | the `nix eval` of the command line of the operator. It does not need `git`, because the caller gives a source tree |
| `buildbot-changesource` | `git` | it reads the pushed revisions from the repository where the hook runs |
| `deploy-agent` | `nix`, `openssh`, `systemd` | the realise, the checks and the profile; the ssh request of `reconcile-signatures`; `systemd-run`, `systemctl` and `journalctl` for the activation unit. `nix` is a formal argument, and the NixOS module overrides it with `config.nix.package` of the host |

**Each package runs its suite in its own build.** Each `package.nix` has
`pytestCheckHook` in `nativeCheckInputs`, and a `pythonImportsCheck` that
names its entry points or its modules. `pyproject = true` alone runs no
test. The closure of the build is the declared dependencies of the
package and nothing more. Thus, if a module of the evaluator imports
buildbot, the build of the evaluator fails.

The four packages that read a file from Nix (`buildbot-master`,
`buildbot-evaluator`, `buildbot-signer`, `deploy-agent`) export
`passthru.writeConfig { name, config }`. It writes `config` as JSON, and
its `checkPhase` runs `validate-config` on the file. Each of these
packages has two flake checks, `<name>-write-config` and
`<name>-write-config-invalid`. The second one makes sure that a bad file
fails the build.

Other dependencies. `buildbot-master` depends on `psycopg2`, the driver
of the URL of §4.2, because buildbot depends on SQLAlchemy and on no
driver. It depends on `buildbot`, which its `flake-module.nix` converts
with `python3Packages.toPythonModule`, and on `buildbot-worker` from the
top level of nixpkgs, because `LocalWorker` cannot be created without it
and `python3Packages` has no attribute with that name.
`buildbot-changesource` depends on `twisted` with
`twisted.optional-dependencies.tls`, because its `tls:` client endpoint
imports pyOpenSSL and service-identity when it connects. `deploy-agent`
depends on `cryptography`, to verify Ed25519 signatures (§13.7).
`common` depends on `systemd-python`.

### mypy

Each `mypy.ini` sets `strict = True`, `warn_unreachable = True`, the
error codes `ignore-without-code`, `possibly-undefined`, `truthy-bool`
and `truthy-iterable`, and `explicit_package_bases = True`. Without the
last setting, mypy cannot find the module name of a path below the
namespace levels.

| Override | In | Reason |
|---|---|---|
| `[mypy-systemd.*] ignore_missing_imports` | `common`, `evaluator` | the two packages whose check reads `clan_destiny.common.systemd`. It is in the configuration, because the error code is different when the module is not installed |
| `disallow_untyped_calls = False`, `disallow_untyped_decorators = False` on the modules of the package | `master`, `changesource` | buildbot and Twisted have `py.typed`, but most of their functions have no annotations. Thus each step, scheduler, renderable, credential or endpoint is an untyped call |
| the same two settings on `tests.*` | `master` | the tests call the same libraries |
| `ignore_errors` on `twisted.*` | `master`, `changesource` | the annotations of Twisted are used. Its own errors are not ours to correct |
| `ignore_errors` on `buildbot.*`, `buildbot_worker.*` | `master` | the same, for buildbot |

The other six packages import neither library, and their check has
`disallow_untyped_calls` on.

### Console scripts

    clan-destiny-buildbot-master validate-config --settings …
    clan-destiny-buildbot-master check-agents [--settings …]
    clan-destiny-evaluator --config … serve | validate-config | resolve <ref>
    clan-destiny-eval-jobs --socket … --ref … --machine … --timeout …
    clan-destiny-signer --config … serve | validate-config | check | resolve <ref>
    clan-destiny-signer-store --records-dir … --nix-daemon …
    clan-destiny-vars-gate --source … [--flake …] --machine … [--timeout …]
    clan-destiny-git-changesource --master … --trust-roots … --username …
        --password-file … --repository … --project … [--timeout …]
    clan-destiny-deploy-agent --config … serve --allow … | verify <path>
        | validate-config | reconcile-signatures …

A **group** is a service and the tools of its operator. The groups of the
evaluator, the signer and the deploy agent have a required `--config`
option, and put the parsed `Config` in `ctx.obj` for their commands. Each
option has an environment variable: `CLAN_DESTINY_EVALUATOR_CONFIG`,
`CLAN_DESTINY_SIGNER_CONFIG`, `CLAN_DESTINY_DEPLOY_AGENT_CONFIG`. The
group of the master has no option. Each of its two commands has
`--settings`, and `check-agents` also reads
`CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS`.

A **command** has no configuration. `clan-destiny-eval-jobs` is the
untrusted side of the socket. A client that had the configuration of the
service would have the data that decides if the service accepts the
client. `--config` is only on the group of the service, thus a client
cannot get one. `clan-destiny-signer-store` is a forced command. The Nix
module writes its two options on the forced command line, because the
build host has no configuration of the signer.

On the master host, `ci.buildbot-master`
(`clan-destiny/library/nix/nixosModules/ci/buildbot-master.nix`) installs
a `clan-destiny-buildbot-master` wrapper in `environment.systemPackages`.
The wrapper sets `CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS` to the settings
file of the unit and runs the script of the package. Thus an operator
runs `sudo -u buildbot-master clan-destiny-buildbot-master check-agents`
without `--settings`, and `--settings` overrides the variable. The script
of the package is not on the `PATH` of that host. On the signer host,
`ci.clan-signer` installs a `clan-destiny-signer` wrapper that gives
`--config` and the git environment of the forced command.

Each entry point is a function named `main`:
`master.commands:main`, `evaluator.commands:main`,
`evaluator.commands.eval_jobs:main`, `signer.commands:main`,
`signer.commands.store:main`, `vars_gate.cli:main`,
`changesource.git:main` and `deploy_agent:main`. No click group or
command in the eight packages declares `name=`. A group that is an entry
point gets its program name from `sys.argv[0]`, thus `name=` would repeat
the `console_scripts` table. A command gets its name from its function,
with `_` changed to `-`, thus `name=` would be a second spelling that can
become different. A test in the evaluator and one in the deploy agent
make sure that the command names stay the names that the Nix modules
write. The `clan-destiny buildbot` commands are in `toolbelt`
(`library/python/toolbelt/toolbelt/commands/buildbot.py`) and use its
style, which writes `name=` on each command.

Each group has the shape of `toolbelt`: one group for each service, one
module for each command, and options with environment variables
(`library/python/toolbelt/toolbelt/__init__.py`). It does not use the
`AliasedGroup` of `toolbelt`. The group of a package is in its
`commands/__init__.py` (§13.8). The group of the agent is in its root
`__init__.py`, because that package is an application and no code imports
it for another purpose. `buildbot-vars-gate` and `buildbot-changesource`
have one command each and no group.

### Nix-rendered configuration

Each service that reads a file from Nix declares it as a module-level
`BaseModel` with

    model_config = pydantic.ConfigDict(
        alias_generator=pydantic.alias_generators.to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
        strict=True,
    )

The names are snake case in Python and camel case in the file, and no
alias is written by hand. `clan_destiny.backups` uses the same
convention (`library/python/backups/clan_destiny/backups/config.py`).
With `extra="forbid"`, a key that the model does not know fails the
build, through the `validate-config` of `writeConfig`. pydantic relaxes
`strict=True` for JSON input, but not for a dictionary: thus
`Config.model_validate_json` accepts `"machines": ["a"]`, and
`model_validate({...})` refuses it. All configurations are read from
JSON, also in the tests. The records of nix-eval-jobs use the same alias
generator, with `extra="allow"`. The protocols between our own processes
use snake case: the two ends are Python, and Nix does not write them.

| Model | Module | File |
|---|---|---|
| `Settings` | `master/settings.py` | the settings of the master |
| `CodebaseSettings` | `master/codebases/clan_destiny/settings.py` | the settings of the codebase |
| `Ownership`, `SigningPolicies` | `master/codebases/clan_destiny/tables.py` | the two tables of §4.6 |
| `Config` | `evaluator/config.py` | the configuration of the evaluator |
| `Config` | `signer/config.py` | the policy table of the signer |
| `Config` | `deploy_agent/config.py` | the policy of a machine |
| `LiteralRef`, `OwnerPrefix` | `buildbot/common/refs.py` | the reference rule in the two policy tables |

## 13.2 The `clan_destiny.buildbot` tree

The directory below `clan_destiny/buildbot/` is the distribution, and
there is no code above it. `master/` has two axes: a concern (`steps`,
`builders`, `schedulers`, `changes`, `constants`, and `factories` in a
codebase) and a technology (`nix`, `clan`, `changes`, `ssh`, `workers`).
The layout is the same on the two sides of the `codebases/` boundary
(§13.10). A concern is a package when it needs more than one module, and
a module if not. The `__init__.py` of a concern package re-exports its
modules or chains their results with `itertools.chain`.

    master/
      __init__.py  config.py  settings.py
      auth.py  authz.py  www.py  db.py  workers.py
      builders/{dummy,hold}.py
      changes/{filters,source}.py
      schedulers/force.py
      steps/utils.py  steps/generation.py  steps/nix/{build,eval}.py
      constants/{changes,clan,globals,master,nix,ssh,workers}.py
      commands/{check_agents,validate_config}.py
      codebases/__init__.py
      codebases/clan_destiny/
        __init__.py  constants.py  settings.py  tables.py
        authz.py  builders.py  filters.py
        factories/{eval,machine,deploy}.py
        schedulers/{push,triggerable,force}.py
        steps/clan.py  steps/nix/{sign,distribute}.py

`master/config.py` contains `initialize(given=None, secret_reader=…)`,
which installs the settings and returns the `BuildmasterConfig`
dictionary. The `master.cfg` that Nix writes sets `BuildmasterConfig` to
its return value. `master/settings.py` contains the values of the
deployment as one model, `Settings`. Its `codebases` field gives, for
each codebase name, the path of a second file, which
`codebases/clan_destiny/settings.py` reads as `CodebaseSettings`: the
repository, the paths of the two tables, the socket and the deadlines of
the evaluator, the ssh identity for the signer, the two ssh identities of
a deployment, and the deadlines of the deployment steps. Thus a new
codebase adds a file and does not change the schema of the master.
`settings.running_generation()` and `settings.read_installed_generation()`
give the running and the installed generation of the master (§9.6).

`settings.install(settings, secret_reader)` installs the settings and
the secret reader, and `read_secret` calls the installed reader.
`validate-config` installs `placeholder_secret`, which only makes sure
that a path is absolute. `master.cfg` uses the default,
`read_secret_file`. `settings.installed(...)` is the context manager form,
for `check-agents` and the tests. `codebases/__init__.py` contains
`codebaseGenerator` and the functions that collect the builders, the
schedulers, the projects and the authorisation of each codebase.

The `__init__.py` of `master`, of `codebases` and of
`codebases/clan_destiny` import their sub-modules at first use, with a
module-level `__getattr__`. Thus `settings`, `constants` and `tables` can
be imported without buildbot, and `tables.py` does not import buildbot.

Five classes change the behaviour of buildbot:

| Class | Base | Function |
|---|---|---|
| `auth.ClanUserInfoProvider` | `buildbot.www.auth.UserInfoProviderBase` | returns `email`, `full_name` and `groups` from a thread (§4.4.5) |
| `authz.RolesFromAnonymous` | `buildbot.www.authz.roles.RolesFromBase` | §4.5.4 |
| `authz.ForceSchedulerEndpointMatcher` | `buildbot.www.authz.endpointmatchers.ForceBuildEndpointMatcher` | §4.5.6: it also compares the scheduler name, which the base class ignores, and refuses an empty name or a name with `*`, `?` or `[` for the scheduler or the builder |
| `codebases.clan_destiny.authz.RolesFromMachineOwner` | `buildbot.www.authz.roles.RolesFromBase` | §4.5.3. It is in the codebase, because the role names a machine |
| `workers.WolLatentWorker` | `buildbot.worker.latent.AbstractLatentWorker` | §5.1 |

`www['auth']` is `buildbot.www.auth.RemoteUserAuth` without a change: the
transport is the control (§4.4.4).

### Where the classes come from

Import a class from the module that defines it, and not from
`buildbot.plugins`. A plugin namespace answers each attribute, thus a
type checker reports a wrong name only where the name is an annotation.
`ForceScheduler` is not in `buildbot.plugins.util`, and
`util.ForceScheduler` raises `PluginDBError('Unknown component name: …')`
(`buildbot/plugins/db.py:178`) when buildbot loads the configuration, not
when Python imports the module. The class is
`buildbot.schedulers.forcesched.ForceScheduler`
(`buildbot/schedulers/forcesched.py:701`), and its parameter types are in
the same module: `FixedParameter` (`:241`), `StringParameter` (`:252`),
`ChoiceStringParameter` (`:317`), `CodebaseParameter` (`:581`). Import
them from there too, although `util` resolves them. `buildbot-www` stays
installed, because buildbot finds the web applications only through the
`buildbot.www` entry point group
(`buildbot/www/service.py:188,302-304`).

**`builders.py` and `schedulers/` do not import each other.** The four
names for each machine (`builder_build_name`, `builder_deploy_name`,
`scheduler_trigger_build_name`, `scheduler_trigger_deploy_name`) are
functions of the `constants.py` of the codebase. That module imports
nothing from its package, and each reader uses its functions. **One
scheduler has one builder**, also each force scheduler and each
triggerable scheduler. A force request that gives no builder builds each
builder of the scheduler, and the endpoint matcher allows the request if
the caller can force one of them (§4.5.6).

### Import conventions

These rules add to `AGENTS.md`:

| Rule | Example |
|---|---|
| import a constant of a technology by name, and add the technology with `as`. A property *value* contains its technology | `PROPERTY_COMMIT as PROPERTY_NIX_COMMIT`; `nix_drv_path`, `clan_machine` |
| a constant whose module is a concern already has its prefix. Import it without `as` | `WOL_PORT` from `constants/workers.py`; `LOCK_EVAL` from `constants/globals.py` |
| a deployment value is installed, not imported. `initialize()` calls `settings.install`, the other modules call `current()`, and no module reads the environment at import | `master_settings.current()` |
| a generated table is not a parameter. `Ownership` and `SigningPolicies` are one store path each for a process, and class methods read them | `tables.Ownership.built()` |
| use the constants of a codebase through their module | `constants.BUILDER_EVAL` |
| a name in a namespace that buildbot does not divide comes from the codebase that owns it, as an argument | `master.builders.dummy.initialize(name=constants.BUILDER_EVAL_FAILED, …)` |
| import a module of buildbot or Twisted, not a class from it | `buildbot.config.builder.BuilderConfig(...)`; `buildstep.BuildStep` |
| import a sibling concern as its package. A module with the name of its concern imports `master` from the root | `master.changes.filters.is_repository(...)`; `master.builders.dummy` |
| in a codebase, use the full path of a sibling. A package uses a relative import for its own sub-modules | `from clan_destiny.buildbot.master.codebases.clan_destiny import constants`; `from . import force, push` |
| write an import from a parent with its full path | not `from .. import` |
| `steps` is also the name of `buildbot.steps`, thus our step modules have an alias | `steps_nix`, `steps_clan`, `steps_utils` |
| a module whose name occurs two times gets an alias that says what it is | `signer as signer_protocol`, `client as evaluator_client` |
| a name does not repeat its namespace | `evaluator.Client`, `steps_nix.Build` |
| do not use a `_mod` alias. Remove the conflict, or use the module from the root | `import clan_destiny.common.systemd` |

### Order within a module

Definitions follow the call graph, with the entry points first. The
exception class of a module is first, because all functions raise it and
it calls nothing. A pydantic model comes before each model that has it as
a field, because pydantic resolves annotations when it creates a class.
This does not apply to other classes and functions, because Python 3.14
does not evaluate an annotation when it defines a function.

### Where `Any` is allowed

In the master, an `Any` is for a value that buildbot or Twisted does not
type, and for nothing else: the `**kwargs` that a step gives to
`BuildStep.__init__` (`buildbot/process/buildstep.py:265`), a
configuration fragment (`MasterConfig.loadFromDict` takes
`dict[str, Any]`, `buildbot/config/master.py:301`), a dictionary of the
data API, and the send type of an `inlineCallbacks` generator. A
renderable step argument has the type `IMaybeRenderableType[T]`
(`buildbot/interfaces.py:238`), with `T` written. `steps_utils.rendered`
gives the type that the argument has in `run`, because buildbot replaces
it with its rendered value before `run`. In the vars gate, `Any` is the
type of the generator metadata, which is JSON from Nix.

A `cast` is used only where a type checker cannot see a fact:
`steps_utils.rendered`; the log observer that `EvalJobs` gives to
`addLogObserver`, whose zope interface a type checker does not see; the
request type of `socketserver` in `clan_destiny.common.systemd`; and the
reactor of `twisted.internet.task.react` in the change source.

`MasterConfig.loadFromDict(initialize())` is part of the suite and of
`validate-config` (§4.6). It finds errors that `mypy --strict` does not
find: a name from a plugin namespace, a `BuilderConfig` whose project is
not in `c['projects']`, and a scheduler with a wrong base class.

## 13.3 `master/steps/nix/`

The steps that name no codebase. The modules are divided by function,
and no module imports the other.

| Module | Class | Base | Function |
|---|---|---|---|
| `eval` | `EvalJobs` | `SleepLockedShellMixin`, `BuildStep` | §9.4. It runs `clan-destiny-eval-jobs` on the worker, reads each line of its standard output when it arrives, triggers the pipeline of each machine, and waits only until each buildset exists. It writes an `absent` log for a requested machine that the commit does not have, and an `unknown` log for a machine of the commit that the table of the master does not have. Each gives WARNINGS |
| `eval` | `EvalFailed` | `BuildStep` | §8.9. It writes the `nix_error` property to an `error` log, and gives FAILURE |
| `build` | `Build` | `SleepLockedShellMixin`, `BuildStep` | `nix build -L --option keep-going true --out-link <link> <drvPath>^*`, always: the out-link is the root of the closure on the build host until the copy (§9.1) |
| `build` | `DropOutLinks` | `SleepLockedShellMixin`, `BuildStep` | §10.5 class 2; `alwaysRun`. A failed removal gives WARNINGS |

`EvalJobs` is a shell step with a log observer, because the `run` body
of a step executes in the process of the master, and the socket of the
evaluator is on the build host (§9.4). The observer has a line limit of
`wire.MAX_RESPONSE_BYTES`. The step fails if a buildset cannot be
created, a line cannot be read, a machine is reported two times or has no
pipeline, a record is fatal, the command fails, no `evaluate-done`
arrives, or a requested machine has no record, no error and no `absent`
mark. `Build` uses the `<drvPath>^*` installable, thus the worker needs
the derivation path and not the flake. No step in this package has a
condition.

`master/builders/dummy.py` makes the builder that runs `EvalFailed`. The
codebase gives it its name, `eval-failed`, its project, and the
master-local worker, because the build host can be the component that
failed.

`master/steps/generation.py` has `Reevaluate` (§9.6, §12.12), a
`BuildStep` that runs no command. `master/builders/hold.py` has
`can_start_build` and `collapse_requests`, which the codebase gives to
its evaluation builder (§9.6). Neither module names a codebase: the
scheduler and the codebase of `Reevaluate` are arguments, and the
codebase chooses the builders. `master/constants/master.py` has the two
property names of §9.6, `PROPERTY_EVALUATING_GENERATION`
(`master_evaluating_generation`) and `PROPERTY_HOLD` (`master_hold`),
which a module imports as `PROPERTY_MASTER_EVALUATING_GENERATION` and
`PROPERTY_MASTER_HOLD`.

## 13.4 The clan-destiny steps

The steps that name something that only this codebase has are in
`codebases/clan_destiny/steps/`, divided by function as in §13.3.

| Module | Class | Base | Function |
|---|---|---|---|
| `steps/nix/sign.py` | `Sign` | `SleepLockedShellMixin`, `BuildStep` | §7.4. It runs `ssh` on the worker to the forced command of the signer, with the request on standard input. It gives SKIPPED, with a `policy` log, when the signing policy of the reference does not cover the machine |
| `steps/nix/distribute.py` | `Copy` | `SleepLockedShellMixin`, `BuildStep` | §10.1 and §10.2, after the probe of §10.3 (`nix store info`). The factory gives it the full `grpc://…` store URI |
| `steps/nix/distribute.py` | `AddSignatures` | `SleepLockedShellMixin`, `BuildStep` | §12.11. It runs `clan-destiny-deploy-agent reconcile-signatures` on the build host and reads its report. It writes a `refused` log and an `unsigned` log, which give WARNINGS, and a `repair` log, which gives FAILURE, when the command of §20.18 is the remedy |
| `steps/nix/distribute.py` | `RegisterRoot` | `SleepLockedShellMixin`, `BuildStep` | §12.7 |
| `steps/clan.py` | `VarsVerdict` | `BuildStep` | §11. It changes the verdict from the trigger into a result: WARNINGS for stale vars, FAILURE for a gate that did not run. It runs no command; `alwaysRun` |
| `steps/clan.py` | `ResolveDeployInputs` | `BuildStep` | §12.6. It finds, in the database of the master, the inputs that a forced deployment did not get |
| `steps/clan.py` | `DeployProbe` | `SleepLockedShellMixin`, `BuildStep` | §12.6: the `ping` request, on the master-local worker, with `sleep_lock = False` |
| `steps/clan.py` | `Deploy` | `SleepLockedShellMixin`, `BuildStep` | §12.3, on the master-local worker, with `sleep_lock = False`. It gives SKIPPED, with a `superseded` log, when a newer pipeline build replaces its closure |

A step that needs the build host runs a command there. No step reads the
filesystem of the worker from the master (§5.2). `VarsVerdict`,
`ResolveDeployInputs` and `EvalFailed` are not shell steps, because their
inputs are on the master: properties, and `self.master.data`. The cache
status is a condition of no step (§9.1). The signing policy is the
condition of `Copy`, `AddSignatures`, `RegisterRoot` and the deploy
trigger, through one function, `sign.signed`, which is true when `Sign`
set the `nix_signed_by` property. No step calls the `clan` command line
(§11.8).

The three factories of the codebase put the steps together:
`factories/eval.py` (`EvalJobs`, with the `nix-eval` master lock),
`factories/machine.py` (`Build`, `Sign`, `Copy`, `AddSignatures`,
`RegisterRoot`, `DropOutLinks`, `VarsVerdict`, then the deploy
`Trigger`), and `factories/deploy.py` (`ResolveDeployInputs` when the
build has no closure property, `DeployProbe`, `Deploy`, with one master
lock for each machine).

The builders are `eval`, `build-<machine>`, `deploy-<machine>` and
`eval-failed`, all in the buildbot project `clan-destiny`. The step
names, in pipeline order, are `nix-build`, `nix-sign`, `nix-copy`,
`nix-add-signatures`, `nix-register-root`, `nix-drop-out-links` and
`clan-vars-gate`. The evaluation steps are `nix-eval-jobs` and
`nix-eval-failed`, and the deployment steps are `clan-deploy-inputs`,
`clan-deploy-probe` and `clan-deploy`.

## 13.5 `master/steps/utils.py`

`SleepLockedShellMixin` is a subclass of `ShellMixin`. Its
`makeRemoteShellCommand` puts each command in `inhibited()`
(`systemd-inhibit --what=sleep --who=<step> --why=<builder>: <step>`),
which is the sleep lock of §6.4. Each shell step that runs on the build
host derives from it, thus no step can make a worker command without the
lock. A step on the master-local worker sets `sleep_lock = False`,
because the account of the master has no grant on the inhibit action. The
mixin refuses a shell string with a `TypeError`: with a string,
`systemd-inhibit` would run a program whose name is the full command
line.

`ssh_command` builds the ssh command line of each step and of
`check-agents` (§12.8). It reads no configuration file (`-F none`), uses
only the given key and the given `known_hosts` file, does a strict host
key check, and sets `ConnectTimeout` to `constants.ssh.CONNECT_TIMEOUT_SEC`
(10 s). The module also contains the `doStepIf` combinator
`chain_do_step_if`, `rendered` (§13.2), and `one_line_summary`, which
formats `key=count` pairs for a result summary.

## 13.6 The two services, and the contents of `buildbot-common`

The location of each part of the evaluator and of the signer, in its own
distribution or in `buildbot-common`, decides which host installs it, and
which parts cannot become different from each other.

| In `buildbot-common` | In the service |
|---|---|
| `protocol/evaluator.py`, `protocol/signer.py` | the client or the forced command, the server, the configuration, the work |
| `wire.py`, `refs.py`, `records.py`, `peers.py` | none |
| `testing/` (§13.9) | the suite that uses it |

A request type is declared one time. The server validates a request with
the constraints that the client used to build it. A response type is
declared one time, and the reader uses the model that the writer used.
The master reads the responses of the two services through the same
modules. The four shared modules:

| Module | Contents | Why one copy |
|---|---|---|
| `refs.py` | `resolve`, `flake_url`, `list_heads`, the reference rules `LiteralRef` and `OwnerPrefix` (`RefRule`), and `overlapping` | the two services resolve a reference separately, by design, and the selection of the line of `git ls-remote` has one implementation: the exact name match of §7.4. The two policy tables read one rule type |
| `records.py` | `Store(directory, records_kept, records_max)`, `Evaluation` | the evaluator writes a record, and the forced command of the signer reads it on the build host. The store prunes the records of each reference with its own sequence number, never with a file time, and keeps `records_max` records at most. The defaults are 30 and 200. `forget_refs(live)` removes the history of a deleted reference |
| `wire.py` | `Request` (`extra="forbid"`), `Response` (`extra="ignore"`), the two framings (`to_frame`, `to_line`), the four string types (`StorePath`, `RefName`, `MachineName`, `CommitId`), `clamp_error`, `clamp_items`, `RequestSession`, `ResponseSession` | one service puts a machine name into a Nix expression, and the other compares it with a record |
| `peers.py` | the `SO_PEERCRED` check of §8.4 (`uids_of`, `check`, `credentials`) | `testing/` uses it, and a second service with a socket would need it |

The limits are in bytes: `MAX_REQUEST_BYTES` (8 KiB) for a request,
`MAX_RESPONSE_BYTES` (64 KiB) for a response frame on the socket, and
`MAX_LINE_BYTES` (4 KiB) for a response as a line, because the log reader
of buildbot cuts a longer line (`MAX_LINELENGTH` in
`buildbot/util/lineboundaries.py`). The request limit is smaller because
the request comes from the untrusted side: the largest request names all
the machines of the fleet. `MAX_ERROR_BYTES` is `MAX_LINE_BYTES` less
512 bytes for the other fields and one byte for the newline.

`clamp_error(text, budget=MAX_ERROR_BYTES)` cuts a text so that its JSON
encoding fits in `budget` bytes. It counts encoded bytes, because JSON
encodes a control character in six bytes. A cut text keeps its start and
its end, and between them a note that gives the number of removed
characters. The start tells what failed and the end tells why, because
nix prints the cause of an error after its trace (§8.7). When `budget`
cannot hold the note, the result is a start of the text only. The callers
are: an evaluation error, a `failure` of the evaluator or of the signer,
and the error of a vars verdict. `clamp_items` keeps the first whole
items that fit, and adds a note that counts the others.

`protocol/evaluator.py` also declares the vars verdict: `VarsVerdict`;
`JobRecord.vars`, whose default is `VARS_ABSENT`, thus a record with no
verdict is a gate that did not run and not a gate that passed; and
`EvaluateDone.shared_vars_problems`. It declares `JobError.absent`, for a
requested machine that the commit does not have, and
`EvaluateDone.unrequested_machines`, the machines of the commit that the
caller did not request (§8.7). It declares `CacheStatus`, and
`evaluator/models.py` imports it, because the evaluator does not change
the value.

The `config.py` of the evaluator declares each timeout without a default,
and `deadlineSec`. A validator makes sure that `deadlineSec` covers the
three timeouts and two times `graceSec`. `client.Client(socket_path,
timeout)` uses `timeout` as the deadline of the full response. Thus the
`maxTime` of the step and the deadline of the client come from one set of
values that Nix writes (§8.3), and `CodebaseSettings` makes sure that the
`maxTime` is longer than the deadline of the client.
`nonMachinesPattern` is an optional regular expression: a configuration
name that fully matches it is not reported as a machine of the commit.
`evaluate.prune_gc_roots(cfg, keep)` removes the garbage collection roots
of each commit that has no record.

**The evaluator decides one time what goes through the socket.**
`models.parse_record` classifies each record of nix-eval-jobs on the side
that read it. The socket carries the result, a `job` or a `job-error`
message, with only the fields that a later step reads (§8.7). A client
raises on a `failure`, which can arrive after some records and applies to
the full evaluation. The list is complete only after an `evaluate-done`.

### The key selection is one function

`signer/config.py` contains the policy table of §7.3 and the only
function that changes a reference into key files,
`Config.select(ref) -> Policy`. It raises when no policy matches and when
more than one matches. No variant takes a policy name. With one signer
account for all the policies (§16.9), this selection is what keeps a
request for one policy away from the key of another policy, and its suite
is table driven on each row (§13.9 target 3). `Config` also refuses, when
it loads, two rules that cover a common reference, and a policy name, a
key name or a key file that occurs two times.

The key file of a shared generator is
`/run/secrets/vars/shared/<generator>/secret-key` (clan-core,
`nixosModules/clanCore/vars/secret/sops/default.nix:36`). `select`
checks the files of the selected row at each request, because a var that
was not generated has the path `/no-such-path` (§11.2). A row whose file
is absent or not readable is disabled, and `select` refuses that policy
with its name and the path. Thus a missing var of one policy does not
stop the others (§7.8). `check` does the same test on each row.

`BuildHost` in `signer/config.py` is the only code that changes the name
of the build host, the account, the key and the known hosts file into an
ssh command line or an `ssh-ng` store URI. No request field goes into
either (§7.4). `signer/build_host.py` reads the record of a commit over
ssh, with a limit on the size of the output and a deadline, and
`signer/store.py` is the forced command on the build host (§7.7).
`signer/serve.py` reads one line from the standard input that sshd gives
and writes one line (§13.12).

## 13.7 `clan_destiny.deploy_agent`

The modules of the package:

| Module | Contents |
|---|---|
| `protocol` | the request and reply types of §12.3, `SENTINEL`, `MAX_REQUEST_BYTES`, `find_result`, `find_report` |
| `config` | the machine policy of §12.4, with `lockWaitSec` (600 by default) |
| `dispatch` | reads one request, makes sure that the forced command allows its operation, and calls the work |
| `provenance` | §12.4 steps 2 to 5 |
| `activate` | the lock, the realise, and the transient unit of the activation |
| `gcroots` | §12.7 |
| `signatures` | §12.11 on the receiver: the path information of a closure, the fingerprint, the check of each signature, and the temporary binary cache that `nix store copy-sigs` reads |
| `reconcile` | §12.11 on the build host: the read of the closure, the entries, the ssh request and the report |
| `commands/` | `serve --allow`, `verify <path>`, `validate-config`, `reconcile-signatures`. The click group is in the root `__init__.py` |

`provenance.py` uses no privilege, and its only subprocesses are
`nix path-info` and `nix store verify`. It is the security boundary of
§12, and its tests are table driven. A `deploy` that finds the lock of
the machine held, or the activation unit active, waits `lockWaitSec` at
most, and writes a line to standard error at the start of the wait and
each 30 s. Then the agent refuses it.

`signatures.py` contains the checks of §12.11 steps 2 and 3 as functions
of the path information and the integrity set, without a subprocess
(`check`, `check_entries`). Thus their cases are table driven: a
signature that verifies; a signature with a key name that is not in the
integrity set; a signature of another path; a signature of a copy with a
different NAR hash; a signature whose bytes do not decode; an entry for a
path that is not in the closure; an entry for a copy whose own signature
verifies, which is not checked; and a copy with no entry, which is
unsigned. The module verifies Ed25519 with `cryptography`, and converts
the SRI NAR hash of `nix path-info --json` to the `sha256:<nix32>` form
of the fingerprint. The subprocesses of the operation, `nix path-info`
(`read_closure`) and `nix store copy-sigs` (`add`), are also in
`signatures.py`. The handler in `dispatch.py` runs no subprocess itself.

`reconcile.request_entries` computes the entries from the path
information of the build host, without a subprocess, thus its cases are
table driven too. `reconcile.reconcile` reads the closure through
`signatures.read_closure` and runs `ssh`. `MAX_REQUEST_BYTES` is 4 MiB
for all operations. It is in `protocol.py`, and `reconcile.py` does not
connect for a longer request: it returns a report with `repair` set.

### The master imports `protocol.py`, and no other module of the agent

The master builds each request with `PingRequest`, `DeployRequest` and
`RegisterRootRequest`, and reads each reply with `find_result`, which
returns a member of the `Result` union. `reconcile-signatures` builds
`AddSignaturesRequest` on the build host, and the master reads its
`ReconcileSignaturesReport` with `find_report`. Each request and reply
goes through the model on the two ends. Thus a field that the master
reads and the agent does not set is an `attr-defined` error of the type
check, and not a property with the value `None`. This is true only while
the agent has `py.typed` (§13.1).

| Reply | Fields other than `machine` and `op` |
|---|---|
| `PingResult` | `accepted_keys`, the names of the live keys that the machine accepts; on a receiver, `zone_accepted_keys`, machine → key names |
| `DeployResult` | `generation`, `label`, `action`, `signer`, `signer_policy` |
| `RegisterRootResult` | `root`, `signer`, `signer_policy` |
| `AddSignaturesResult` | `added`; `refused`, a list of `path`, `key_name` and `reason`; `unsigned`, the paths that need a signature and that the request has no signature for |
| `ReconcileSignaturesReport` | `entries`, `added`, `refused`, `unsigned`, `request_bytes`, and `repair`, the reason why a repair by hand is the remedy (`request-too-long` or `agent-refused-operation`), or null. The command writes it, not `serve` |

Each field is required, with one exception for two ends at different
revisions: the two key fields of `PingResult` have the default `None`,
which means "not reported". `check-agents` reports such an agent, and
does not read `None` as an empty set (§20.2). `zone_accepted_keys` is
also `None` on a host that is not a receiver. The master also checks the
operation with `isinstance`, because `deploy` and `register-root` report
different numbers: a profile generation and a root number.

`extra` is `forbid` on a request and `ignore` on a reply. The agent
refuses an unknown request field, because a caller could add a field that
the agent ignores and a later step trusts. A reply goes to the party that
this design does not trust. An ignored unknown field there lets a newer
agent, which reports one more fact, run before the master that reads the
fact.

`find_result` uses the **last** line that starts with `SENTINEL`
(`clan-destiny-deploy: `). The lines before the reply of the agent on
standard output come from the activation, and an activation can print a
line that looks like a reply. On a failure, the agent writes the same
prefix and a JSON object with an `error` field on standard error, and
exits with 1.

**`protocol.py` and `buildbot.common.wire` contain approximately thirty
lines that are the same, by design.** `StorePath`, `MachineName`,
`PROTOCOL_VERSION` and `DecodeError` are in the two modules, because the
agent depends on none of our packages. The two also differ: the
`StorePath` of the agent refuses a `.drv`. `nix-store --realise` builds a
`.drv`, and the agent realises before it verifies the signatures: it
checks only the name of the store path before the realise. The evaluator
uses derivation paths.

## 13.8 Why the commands are a sub-package

A sub-module is an attribute of its package. Thus a `def serve` with a
click decorator in the `__init__.py` of a package replaces the `serve`
module attribute with a `click.Command`. A later `serve.serve(...)` then
raises `AttributeError: 'Command' object has no attribute 'serve'` at
call time, and `py_compile`, pyflakes, mypy and pyright do not find it.
With the commands in `commands/`, the command functions and the work
modules are in two namespaces, and neither can hide the other.

In the master, the evaluator and the signer, `commands/__init__.py`
contains the group, its options and its `add_command` calls, and nothing
more. It registers each command through its module,
`main.add_command(serve.serve)`, as `toolbelt` does
(`library/python/toolbelt/toolbelt/commands/forms/__init__.py`). In the
deploy agent, `commands/__init__.py` re-exports the four command
functions, and the root `__init__.py` registers them with
`main.add_command(commands.serve)`. A command module imports the work
modules from the root of the package with their full path. The risk
applies to each distribution, thus each one has its own `commands/`.

## 13.9 Testing

The tests are table driven with `pytest`, and have type annotations. They
use `dobles`, as `library/python/pytest-dobles-guidelines.claude.md`
requires.

| Rule | Reason |
|---|---|
| a fixture that is not trivial is a file below `tests/data`, and a `Config` is built from it with `model_validate_json` | a deployment reads a file from Nix with `model_validate_json` (§13.1) |
| each distribution has its own flat `tests/`, and its suite runs in its own build | the dependency closure, and not a directory convention, keeps buildbot out of seven packages |
| `master/tests/conftest.py` has one autouse fixture, which installs the settings. No other package has a `conftest.py` | an autouse fixture that imports `master/settings.py` must not apply to the other suites |
| `master/tests/fixtures.py` writes the two settings files into the `tmp_path` of the test and reads them. A test that needs another table uses `fixtures.installed(tmp_path, ownership=...)` | no test replaces an attribute of one of our modules: a path is a settings value |
| no fixture file is used by two distributions | the signer reads its own configuration, and never the policy table of the master |
| an assertion helper returns `T \| None`, and not a sentinel that is a possible value (`_option` in `deploy-agent/tests/test_provenance.py`) | an absent `secret-key-files` and an empty one are opposite answers (§12.4) |
| a suite for an isolation boundary has two or more of each thing that the code selects, and asserts that the others were not selected | the policy keys are a subset of the integrity set, thus a positive assertion alone passes when the two sets are merged |
| a fake does what the real class does: the scheduler double returns the two deferreds of `Triggerable.trigger`, `(bsid, brids)` and `(results, brids)` | a double with another shape lets the step pass with a value that production does not give |

`pytest.MonkeyPatch` is used for environment variables and, one time, for
a method of a buildbot base class. `unittest.mock.create_autospec` is
used in that same test only.

**`buildbot-common` contains the helpers that two suites share.**
`clan_destiny.buildbot.common.testing` contains `pair()` and `drive()`
on a `socketpair`, and `frames()` to decode netstrings. They are in a
runtime package, because `tests/` is not installed. They import only the
standard library and `clan_destiny.common.netstrings`. `drive()` makes
the handler with `object.__new__` and does not call the `__init__` of
`socketserver`, which serves the connection. Thus an `__init__` of a
handler does not run in `drive()`: if a handler gets one, change
`drive()`. A ruff rule refuses an import of the module outside `tests/`,
in `buildbot/common`, `evaluator`, `signer` and `master`:

    [lint]
    extend-select = ["TID251"]
    [lint.flake8-tidy-imports.banned-api]
    "clan_destiny.buildbot.common.testing".msg = "…"
    [lint.per-file-ignores]
    "tests/*" = ["TID251"]

The step tests use `master/tests/harness.py`. `StepTestCase` derives from
`buildbot.test.steps.TestBuildStepMixin`,
`buildbot.test.reactor.TestReactorMixin` and
`twisted.trial.unittest.TestCase`, and uses `setup_step`,
`expect_commands` and `expect_outcome`. It runs under pytest without a
trial runner: its `drain` method advances the test clock until a deferred
fires. The authorisation tests use
`buildbot.test.fake.fakemaster.make_master(self, wantData=True)`. These
are the only tests that are not plain functions on a table.

The targets, by decreasing value:

| # | Suite | It must cover |
|---|---|---|
| 1 | `deploy_agent.provenance` | a signature whose **name** is accepted but whose bytes do not verify; a content-addressed toplevel; a wrong name, hostname or machine; a failed integrity check; the two keys of a rotation; `secret-key-files ""` and one `--substituter` for each cache in the argument vector |
| 2 | `deploy_agent.activate` | the lock with a second holder, the wait and its end, and the release on failure |
| 3 | `signer.config` | `select`: one match, no match, rows that overlap refused when the table loads, a key file that is not readable. The test asserts **which key file** the function returns, with three policies |
| 4 | `signer.serve` | each refusal **before** `sign.sign` runs, one accepted case for each row, the two key files of a rotation and no third |
| 5 | `signer.store`, `signer.build_host` | the pinned `nix-daemon --stdio` and nothing more; each failure on the end of the signer is a failure, and never "no record" |
| 6 | `refs` | the wrong answer, not only the absent answer, with a decoy reference of an owner |
| 7 | `records` | a machine that is readable **before** the run ends; pruning that does not read the clock |
| 8 | `evaluator.server` | each record shape of nix-eval-jobs |
| 9 | the two protocols | the fields that a caller could add, with a `commit`; the size limit |
| 10 | `tables.py`, `models.py` | the two tables and their cross-check; the records of an evaluation |
| 11 | `vars_gate` | a temporary directory tree |
| 12 | the custom steps | `EvalJobs` with each record shape and a truncated stream; `ResolveDeployInputs`, which refuses the green unsigned build |
| 13 | `common.netstrings` | a frame split at each boundary; the limit applied to the prefix; a frame that the end of the stream cuts (§13.12) |
| 14 | the authorisation matrix of §4.5.1 | each cell, through `Authz.assertUserAllowed` on the configuration that `initialize()` returns |
| 15 | `deploy_agent.signatures` | a signature whose key name is in the integrity set and that does not verify for the copy of this store; one with a name that is not in the set; the SRI to nix32 conversion, compared with a value that nix printed; an entry for a path that is not in the closure, which is refused; the entry of a content-addressed copy, or of a copy whose own signature verifies, which is not checked; a copy whose own signature has an integrity key name and does not verify, whose entry is checked; a copy with no entry, which is unsigned |
| 16 | `deploy_agent.reconcile` | the entries for the closure of the build host: the integrity signatures only, an upstream path with `cache.nixos.org-1`, no entry for a path with no integrity signature, and none for a content-addressed path; the `unsigned` of the reply in the report; the refusal of the operation, which sets `repair`; the same text outside the error line of the agent, and another refusal, which do not; a request longer than 4 MiB, which is not sent |
| 17 | `builders.hold`, `steps.generation` | a request held for the running generation, one held for another generation, and one with no hold; a collapse refused when one request is held and the other is not, and the default rule when the two are held or neither is; `Reevaluate` with equal generations, different generations, no evaluating generation, and an installed generation that cannot be read |

## 13.10 The `codebases/` boundary, and what a second codebase uses again

The direct children of `clan_destiny.buildbot.master` do not depend on a
codebase: they name no machine, zone, owner, signing policy or
deployment. A repository of packages that are built and not activated
would use them without a change. All other code is below
`master/codebases/<codebase>/`. A module goes there if one of these is
true:

- it reads a table of the fleet or contains its path (`tables.py`,
  `settings.py`);
- it makes a name, for a machine or for the codebase, in a namespace that
  buildbot does not divide (the four name functions of `constants.py`,
  `builders.py`, `schedulers/push.py`, `schedulers/triggerable.py`, the
  force schedulers of the owners);
- it names a thing that only this clan has (`steps/nix/sign.py`,
  `steps/nix/distribute.py`, `steps/clan.py`, the three factories,
  `filters.push_filter`, `authz.RolesFromMachineOwner`).

A module with parts on the two sides is divided. The roles, the last
rules and the assembly of `authz.py` are in the master, and the rules for
each machine are in the codebase. `changes/filters.py` tells which
repository a change is from, and the codebase tells if the reference of
the change has a signing policy. `schedulers/force.py` in the master
makes the force scheduler of an administrator for one builder, and the
codebase makes the schedulers of the owners. `constants/clan.py` does not
depend on a codebase: its axis is a technology, clan-core, and it
contains property names and name prefixes, not names.

**clan-destiny only:** all code below `master/codebases/clan_destiny/`,
`master/commands/check_agents.py`, `buildbot-vars-gate`, the deploy
agent, and `signer/` (§7.11).

**The evaluator depends in part on this codebase**, because the gate
runs in it. A second codebase replaces or removes four parts: the
`clanDestinyVars` attribute that `select.nix.in` adds in `--select`, and
the `--apply` expression that returns it; the `vars_gate.gate` calls in
`evaluate.py` and `server.py`; `JobRecord.vars` and
`EvaluateDone.shared_vars_problems`; and the vars-gate dependency in
`package.nix`. The resolution, the record store, the socket and the
framing do not change. A repository whose outputs are only built does not
call a signer.

**To add a codebase**, add a directory below `codebases/` with the same
concern packages and its own `constants.py` and `settings.py`; add it to
the functions of `codebases/__init__.py`, the only module of the master
that knows the codebases; add its settings file to the `codebases` of the
master settings; and add the tables that it reads. No other module of
`master/` changes, §7 and §12 stay as they are, and the vars extension of
the evaluator becomes a choice for each repository. §9.2 gives the
precondition that the trigger relies on.

## 13.11 `clan_destiny.common`

A library with no program: `netstrings` (§13.12), `systemd` and
`substitute`. `clan_destiny` is a namespace package and
`clan_destiny.common` is a regular package, by the rule of §13.1. Its
consumers are `buildbot-common`, `buildbot-evaluator` and
`hass-pam-authenticate`.

`systemd.UnixStreamServer` and `systemd.ThreadingUnixStreamServer` find
their descriptor by its `FileDescriptorName=` in
`systemd.daemon.listen_fds_with_names()`. Thus a unit can get a second
socket without a change of descriptor numbers, and the error for a
missing name gives the names that systemd passed. They are two classes
and not one parameter, because the behaviour comes from a base class,
which is fixed when Python creates the class. The evaluator and
`hass-pam-authenticate` use the plain class. For the evaluator, one
request at a time is the memory limit (§8.4). The threading class has its
own tests, for the next socket service: `ThreadingMixIn` must be first in
the bases, or the server serves each request on the thread that accepts,
with no error. Without `daemon_threads`, `server_close` waits for the
longest request.

In the `clan_destiny.buildbot` packages, the module is imported as
`import clan_destiny.common.systemd` and written in full, because the
distribution that it imports also has the name `systemd`.

`substitute.all(template, values)` replaces each `@name@` of a template
with a value, and a value of more than one line keeps the indentation of
the line of its placeholder. It is for templates of a language that uses
braces and `${}`, such as Nix: the evaluator fills
`evaluator/select.nix.in` with it (§8.3).

## 13.12 `clan_destiny.common.netstrings`

The socket of the evaluator sends each message as a netstring
(<https://cr.yp.to/proto/netstrings.txt>): `<length>:<payload>,`, with
no leading zero, thus each frame has one spelling. A declared length is
better than a delimiter, because the reader refuses a message that is
too long before it stores the message, and can tell a truncated frame
from a stream that ended.

`encode.one` and `encode.all` have no limit: the sender must keep a
message in the limit of the reader (`clamp_error`, `clamp_items`).
`decode.Session` does no input or output. `recv(data)` adds bytes, and
empty bytes end the stream. `decode_one()` returns a
`Result(Status, payload)`, and `decode_all()` yields each complete frame.
`decode.IoSession(read_once)` is the subclass that does the read loop
(`read_frames`, `read_one`). Thus the type of a `Session` shows that it
does not block. The loop decodes before it tests for the end of the
stream, and tests before it reads. Neither class has a constructor with
default limits, because mypy does not compare a `cls(...)` call with the
`__init__` of a subclass. The errors are `errors.InvalidFrame`,
`errors.Overflow` and `errors.Closed`.

**Limits.** Each class has one `MAX_FRAME_SIZE`. The session compares it
with the length that a frame **declares**, and refuses a length with more
digits than the limit needs when it sees the digits. The buffer holds
`MAX_BUFFERED_FRAMES` full frames, and a read is not larger than the
buffer or than `MAX_READ_SIZE`. `__init_subclass__` refuses a value that
is not positive when Python defines the class. For the two classes of
`wire`, `RequestSession` (one frame) and `ResponseSession` (two frames),
that is the start of the service.

**The end of a stream keeps the buffer.** A frame that arrived with the
end is decoded. A partial frame is an `InvalidFrame`, and not a clean
end. `decode_one` returns `CLOSED` only when the buffer is empty.

**What has its own framing.** `clan-destiny-eval-jobs` writes one line
for each response to standard output, because its reader is the
`LineConsumerLogObserver` of buildbot
(`buildbot/process/logobserver.py:114`), whose limit (`:78`) the step
sets to `MAX_RESPONSE_BYTES`, and the output is a build log that a person
reads. The signer reads one request line and writes one answer line on
its ssh session, and limits its read to the request limit and one byte.
The deploy agent reads one request line, limited to `MAX_REQUEST_BYTES`
and one byte, and writes its reply line with the `clan-destiny-deploy: `
prefix (§12.3), because the caller reads it from the output of an ssh
session, after the output of the activation.
