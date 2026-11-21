<!--
SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# 4. The buildbot master

This section specifies how the master runs and keeps its state, how a
person reaches its web interface and is identified there, and what each
person can ask it to do. The master enforces none of the boundaries of
§3.6: these rules decide what the master is asked to do, not what the
signer or a target accepts.

The NixOS module is clan-destiny
`library/nix/nixosModules/ci/buildbot-master.nix`, with its options
under `clan-destiny.ci.buildbot-master`. The configuration code is the
Python package `clan_destiny.buildbot.master` of destiny-core,
`library/python/buildbot/master/`.

## 4.1 Process, user, sockets

The master runs on the master host as the user `buildbot-master`, with
the group of the same name. The uid and the gid come from destiny-config,
as `usergroups.users.buildbot-master`. The module also declares the
groups `buildbot-login` and `buildbot-admin` (§4.5.3) and the group
`buildbot-change-source`, which can read the change-source password
(§14).

Invariants: I-15 (§18).

The master listens on two sockets.

| Socket | Use |
|---|---|
| tcp `pbPort` | worker PB listener, TLS |
| `/run/buildbot-master/www.sock` | web interface |

The default of `pbPort` is `ports.buildbot.master.pbTLS`, which
destiny-config allocates. The listener binds all addresses
(`settings.PbListener.descriptor`), because the tailnet address does not
exist before `tailscaled` authenticates. The firewall opens the port on
the interfaces of the typed-tags role `interfaceRole` only. The gitolite
hook on the master host connects over loopback (§14).

The web interface is a filesystem socket and never a port. That is the
access control for §4.4: nginx is the only process on the host that can
reach the interface, so the identity header that nginx sets cannot come
from another source.

`c['www']['port']` accepts any `strports` descriptor. `WWWService`
changes a bare integer to `tcp:<n>` and passes all other values through
unchanged (buildbot, `buildbot/www/service.py:224-228`), and
`twisted.application.strports.service` dispatches `unix:` to
twisted's `_parseUNIX` (`twisted/internet/endpoints.py:1464-1492`).
`settings.Web.socket_descriptor` gives:

    c['www']['port'] = 'unix:/run/buildbot-master/www.sock:mode=660'

`mode` is parsed as octal (`endpoints.py:1491`), so `660` means
`srw-rw----`. The permission on the socket is not the control, for two
reasons. Twisted documents the parameter as deprecated and says that the
directory carries the permission (`endpoints.py:1323-1325`), and
`twisted.internet.unix.Port.startListening`
(`twisted/internet/unix.py:437-443`) calls `chmod` after `bind`, which
leaves a short window at `0777 & ~umask`. The directory is therefore
the control:

    RuntimeDirectory=buildbot-master
    RuntimeDirectoryMode=0750

The `User` and the `Group` of the unit are `buildbot-master`, so the
directory belongs to that user. The module makes `nginx` a member of the
`buildbot-master` group, which lets nginx traverse the directory. Group
membership gives nginx nothing else on this host: the secrets of the
master have mode 0400 (§15.8).

Twisted does not create the directory. A missing directory makes `bind`
fail with `ENOENT`, and `Port.startListening` raises `CannotListenError`
(`unix.py:437-439`). `twisted.application.strports.service`
(`twisted/application/strports.py:53`) sets `_raiseSynchronously`, so
the failure aborts the start. It does not leave a master with no
interface.

`RuntimeDirectory=` also removes the socket and the lock file of Twisted
between two starts. The lock file is a symlink that names the owning
process (`twisted/python/lockfile.py:156`). If one stays and its process
identifier is reused, the next start is refused (`unix.py:412-415`).
systemd clears the directory, so this case cannot occur and the default
`lockfile=True` is kept. Nothing else removes the socket: a clean
shutdown unlinks it with no guard (`unix.py:465-467`).

The `http.log` of buildbot writes `-` in the client field. twisted's
`combinedLogFormatter` (`twisted/web/http.py:2995-3007`) prints an
address only when it is IPv4, IPv6 or the `X-Forwarded-For` address
that `proxiedLogFormatter` substitutes (`http.py:3093-3101`), and
`BuildbotSite` (`buildbot/www/service.py:127-140`) keeps the default
formatter, so a `UNIXAddress` prints as `-`. Client addresses therefore
come from the access log of nginx, which is the authentication trail.
§4.4.3 puts the rate limit there as well. nginx sets `X-Forwarded-For`
to `$remote_addr` in every location (§4.4.4), so that a formatter that
trusts the header reads the value of nginx and not the value of the
client.

The module has three package options. `package` is the buildbot package
of the master, without plugins (default `pkgs.buildbot`). `plugins` is
the list of web plugins (default `www`, `waterfall-view`,
`console-view`, `grid-view`). `configPackage` is the package that
contains `initialize()` (default: the `buildbot-master` package of
destiny-core). The Python environment of the master contains
`configPackage` and `plugins`. `buildbot-full` is not used for `package`:
it links the files of the application build, which is a different store
path from the Python module that `configPackage` depends on, and the
environment refuses the conflict. The unit has `pkgs.openssh` in its
path, because the deployment steps that run on the master host use `ssh`
(§12).

### 4.1.1 A change of the unit drains the master and starts it again

Invariants: L-14 (§18).

The unit has `reloadIfChanged = true`. A deployment of the master host
that changes `buildbot-master.service` reloads the unit and does not
restart it. A restart ends every build in progress in RETRY, and that
includes the deployment that changed the unit when the master host is
one of its targets.

`reloadIfChanged` writes `X-ReloadIfChanged=true` into the unit, and
then does not write `X-RestartIfChanged=false` (nixpkgs,
`nixos/lib/systemd-lib.nix:796-803`). `handle_modified_unit` of
`switch-to-configuration` tests `X-ReloadIfChanged` first, and puts the
unit in the reload list
(`pkgs/by-name/sw/switch-to-configuration-ng/src/main.rs:728-742`). The
switch reloads the manager (`:2360`) before it reloads the units
(`:2504`), so the reload runs the `ExecReload` of the new unit. The
switch waits for the reload job (`:2517`). A unit of the reload list that
is not active is started, and not reloaded (`:2467-2491`).

`ExecReload` sends `SIGUSR1` to the main process and returns, so the
reload job ends at once. `SIGUSR1` starts `BotMaster.cleanShutdown`
(buildbot, `buildbot/master.py:312-318`). This is the drain:

- the distributor starts only a request whose buildset has a parent
  build that waits for it (`buildbot/process/botmaster.py:151-154`,
  `buildbot/process/buildrequestdistributor.py:526-540`). No build of
  this design waits for its children (§9.4), so the drain starts no
  build;
- the drain waits for every running build (`botmaster.py:199-226`), and
  then stops the reactor (`:238-240`). The process exits with status 0;
- a second `SIGUSR1` does nothing: `cleanShutdown` returns at once when a
  drain runs (`botmaster.py:142-143`);
- nothing else reads the state of the drain. The change source records
  each push, and a scheduler or a step that triggers during the drain
  adds its buildset. Each new request stays pending;
- no interface of this master cancels a drain. buildbot cancels it only
  from the chat reporters (`buildbot/reporters/words.py:1091-1096`), and
  `initialize()` configures no reporter.

The unit has `Restart=always` and `RestartSec=5s`, so systemd starts the
unit again 5 seconds after the exit, with its new definition: the new
package, the new settings file and the new tables. At start, the master
examines each builder (`botmaster.py:359`), so the pending requests
start. After 5 starts in 300 seconds (`startLimitBurst`,
`startLimitIntervalSec`), systemd does not start the unit again (§20.4).

A change of the package alone drains and restarts the master in the same
way. A reconfiguration (`SIGHUP`) applies neither a package nor a
settings file: the package is fixed in the `PYTHONPATH` of the process,
and the environment variable that names the settings file does not
change for the process (§9.3).

The module writes `/etc/clan-destiny/buildbot-master/installed-generation`
(`installedGenerationFile`). The file contains the path of the settings
file of the installed unit, from the same `settingsFile` as the
`Environment=` line of the unit, so it changes at activation. The master
compares it with the generation that evaluated a run, and evaluates
again a run that changed the master (§9.6).

**A switch that restarts PostgreSQL stops the master.** The unit has
`requires` and `after` `postgresql.target`. When the switch restarts
PostgreSQL, systemd stops the master with it (`Requires=`,
systemd.unit(5)). The stop is a quick shutdown, which ends each running
build in RETRY (`buildbot/master.py:386-387`, `botmaster.py:159-169`).
The switch then starts the master with the new unit: a unit of its
reload list that is not active is started (`main.rs:2467-2491`), and
each active target is started again (`:1247-1268`). §16.38 accepts this
stop, and §9.6 gives what the deployment that runs again does.

## 4.2 Database

The master uses the PostgreSQL cluster that the `postgres` clan service
provides on the master host. That cluster is socket-only:
`listen_addresses` is `mkForce ""` with peer authentication
(clan-destiny, `library/nix/nixosModules/postgresql/default.nix`,
`services.postgresql.settings`). There is no password, and therefore no
vars generator for the database.

The module asserts `owner == name` for every entry of
`clan-destiny.postgresql.databases` (`postgresql/default.nix`,
`assertions`). The database therefore has the name of the role, which
has the name of the operating system user:

    clan-destiny.postgresql.databases = [
      { name = "buildbot-master"; owner = "buildbot-master"; }
    ];

`c['db']['db_url']` is:

    postgresql+psycopg2:///buildbot-master?host=/run/postgresql

The URL names no host and no user. The socket directory is the `host`
query parameter, which SQLAlchemy gives to the driver unchanged
(`sqlalchemy/dialects/postgresql/_psycopg_common.py`,
`create_connect_args`). libpq takes the role from the operating system
user, and peer authentication requires the two names to be the same.
The libpq spelling `postgresql://%2Frun%2Fpostgresql/buildbot-master`
does not work here: SQLAlchemy parses the URL itself and does not
decode the host (`sqlalchemy/engine/url.py`, `_parse_url`), so the
driver would receive the host name `%2Frun%2Fpostgresql`.
`settings.Database` refuses a URL that contains `%2f`, in any case, for
that reason.

buildbot depends on SQLAlchemy and on no database driver, so the master
package depends on `psycopg2` (§13.2).

`postgresql-setup.service` creates the role and the database. It runs
after the server starts, and `postgresql.target` requires both: nixpkgs'
`systemd.targets.postgresql`
(`nixos/modules/services/databases/postgresql.nix:743-750`) and
`systemd.services.postgresql-setup` (`postgresql.nix:870`).
The unit of the master is ordered after the target and requires it. It
is not ordered after `postgresql.service`: on a first boot, the master
would then log in before its role exists.

A reconfiguration cannot change `c['db']` (buildbot,
`buildbot/db/connector.py:125`). A change needs a restart, which a
deployment of the master host gives after a drain (§4.1.1).

Alembic migrations ship with buildbot. The `preStart` of the NixOS
module runs `buildbot create-master --db <url>` before every start, and
`createDB` applies them (`buildbot/scripts/create_master.py:84-95`).
A package upgrade therefore migrates before the master runs, and the
clan-destiny module adds nothing for it.

`db.configurators()` enables `JanitorConfigurator` with a `logHorizon`
of four weeks (`constants.globals.LOG_HORIZON`), at 04:00 each day.
`logs` and `logchunks` are most of the data
(`buildbot/db/model.py:85-1001`) and nothing else prunes them. The
janitor does not prune build requests. §12.6 covers the request that
would otherwise accumulate.

## 4.3 Web interface and routing

The web interface is at `https://<domain>/`, where the option `domain`
is the web interface's DNS name, which destiny-config provides. In the
examples of this section the name is `buildbot.example.org`. The
interface is reachable over the tailnet only. buildbot needs no public
ingress: `/change_hook` is denied, and changes arrive over the PB
listener (§14).

nginx on the master host terminates TLS on the addresses of
`listenAddresses`, which are the tailnet addresses of the host, and
proxies to the filesystem socket of §4.1. The module asserts that
`listenAddresses` is not empty.

### 4.3.1 Name resolution

destiny-config provides the DNS record of the web interface's DNS name
(§15.4). The name must resolve to the tailnet address of the master
host.

The clan hosts resolve names through unbound, and clan-destiny
`library/nix/nixosModules/unbound.nix` lists the tailnet ranges
`100.64.0.0/10` and `fc00::/7` in `private-address`. unbound therefore
drops an address record with a tailnet address, unless the owner name of
the record is under a `private-domain` entry of that file.

unbound applies the filter to the owner name of the **address** RRset
and not to the query name: `priv_rrset_bad` takes `rrset->dname`, and
the query name is not a parameter (unbound 1.26.1,
`iterator/iter_priv.c:372-380`). The call site reaches it only for `A`,
`AAAA`, `SVCB` and `HTTPS` (`iterator/iter_scrub.c:1094-1106`), so a
`CNAME` RRset is never tested. An address record for the target of the
`CNAME`, served from the zone of the `CNAME`, is out of bailiwick and
dropped (`iter_scrub.c:1115`), so unbound follows the `CNAME` with its
own query to the servers of the target.

The record of the web interface's DNS name is therefore a `CNAME` to a
name of the master host that is under a `private-domain` entry and
resolves to the tailnet address. With this record, `unbound.nix` needs
no change for the web interface.

The record must stay a `CNAME`. If the DNS provider flattens it, or
serves it through a proxy, the owner name of the address RRset becomes
the web interface's DNS name. If that name is not under a
`private-domain` entry, no clan host can resolve it.

### 4.3.2 The certificate

Issuance is DNS-01 for every certbot instance, and the `authenticator`
option accepts nothing else (clan-destiny,
`library/nix/nixosModules/certbot-vault.nix`, `instanceModule`).
A name that is reachable over the tailnet only is therefore issued and
renewed with no public exposure.

destiny-config adds the web interface's DNS name to the domains of a
certbot instance (§15.6). The `certbot-<instance>-renew` timer of that
instance then renews the certificate.

The first issuance is manual, one time, on the host that runs the
`certbot-vault` module. The generated unit only runs
`certbot-<instance> renew --cert-name <domain>`, and `renew` does not
create a lineage (the procedure is in the header of `certbot-vault.nix`):

    DOMAIN=buildbot.example.org
    sudo -u certbot -- certbot-<instance> -d "$DOMAIN"

### 4.3.3 Certificate delivery

The master module sets

    clan-destiny.nginx.certbotDomains = [ cfg.domain ];

The master host must have `clan-destiny.nginx.enable`. A non-empty
`certbotDomains` instantiates `clan-destiny.certbot-vault-agents.nginx`
(clan-destiny, `library/nix/nixosModules/nginx.nix`). That agent reads
the certificate of the domain from the secret store, writes
`<certsDirectory>/<domain>/{key,chain}.pem` with mode 0400, and reloads
nginx with `pkill -HUP --pidfile /run/nginx/nginx.pid`. The default of
`clan-destiny.nginx.certsDirectory` is `certs` in the home directory of
nginx. `systemd.paths.nginx-reload-certs` watches the two files.

A non-empty `certbotDomains` also instantiates the `clan-destiny-nginx`
vars generator (`nginx.nix`), which holds the AppRole credentials of the
agent. The AppRole is provisioned one time (§15.9).

### 4.3.4 The virtual host

The virtual host is `services.nginx.virtualHosts.<domain>`. It listens
on each address of `listenAddresses` only: port 443 with `ssl = true`,
and port 80 for the `forceSSL` redirect. The certificate and the key are
referenced by path, in the directory of §4.3.3. `enableACME` is not
used, because the certificates come from the vault agent.

The virtual host has no `allow` or `deny` block for client addresses.
The tailnet policy (§15.5) is the network access control.

Six locations:

| Location | Behaviour |
|---|---|
| `= /` | proxy to the socket, with the authentication of §4.4 |
| `/` | proxy to the socket, no authentication of its own |
| `= /ws` | proxy to the socket, `proxyWebsockets`, refused with 403 unless `Origin` is `https://<domain>` |
| `= /auth/login` | `return 302 /#$arg_redirect;` |
| `/sse` | `return 404;` |
| `/change_hook` | `deny all;` |

The upstream is the filesystem socket:

    proxy_pass http://unix:/run/buildbot-master/www.sock;

The websocket stays open as long as the page. Its location has
`proxy_read_timeout` and `proxy_send_timeout` set to `streamTimeoutSec`,
which is 600 seconds by default. The master pings the websocket every
sixty seconds (`www.WS_PING_INTERVAL_SEC`, as `www['ws_ping_interval']`),
so an idle page does not reach the read timeout and lose its event
stream.

**The data API and the websocket use the session cookie that the index
issued, and the master checks it.** Every data API request goes through
the authorisation rules (`buildbot/www/rest.py:161`), and the websocket
resource parses the token and asserts access before it subscribes to
anything: `WsProtocol.onConnect` (`buildbot/www/ws.py:194-210`).

The websocket checks who holds the cookie and not who opened the
connection. `WsProtocol.onConnect` (`buildbot/www/ws.py:194-210`)
reads the cookie and nothing else, and the factory accepts any origin:
`WsProtocolFactory.__init__` (`ws.py:214-218`) sets no
`allowedOrigins`.
`SameSite` (§4.4.6) keeps the cookie off a handshake from another
site. But a browser decides it per registrable domain, and the
registrable domain of the web interface's DNS name can serve other
virtual hosts, which are the same site. Without an origin check, a page
there, or on any other origin that a browser treats as same-site, could
open the websocket with the cookie of a clan user and read the live
message queue: every build, step, log and change of every machine. A
browser always sends `Origin` on a websocket handshake, so `= /ws`
compares it with the one origin of the interface and refuses a missing
or different value.

`= /auth/login` is a redirect. The login button of the frontend and an
expired session send the browser to `/auth/login?redirect=<page>`.
`RemoteUserAuth` always answers 403 for this path, because a login goes
through the index. nginx therefore answers 302 to `/#<page>`. The
frontend router is a `HashRouter`, so it opens the page from the
fragment after the index has authenticated the request.

The event stream is closed. `EventResource.render`
(`buildbot/www/sse.py:82-160`) does no authorisation, and the
frontend does not use it: it reads the websocket only
(`www/base/src/index.tsx:36-39`), and nothing in the web application of
buildbot constructs an `EventSource`. `/sse` therefore answers 404 and
is not authenticated. The index stays the only location that calls into
the account database.

Two resources answer an unauthenticated request, and that is
accepted. `/config` returns the frontend configuration with no
authorisation check (`buildbot/www/config.py:166-190`), and the static
assets of the web application are files. They carry no build data:
the configuration holds the title, the URL, the plugin and class names,
the component versions and the session of the caller, which for
an anonymous request is `{"anonymous": true}`. To authenticate `/` in
order to hide them would put a blocking account-database call on every
request of every page.

Every location that proxies sets `Host`, `X-Forwarded-Proto https` and
`X-Forwarded-For $remote_addr`, and clears `Authorization` (§4.4.4). The
master derives no URL from the request, so a missing `Host` has no
effect on the links of buildbot (§4.6). A missing `Host` would reach
`getRequestHostname`, which falls back to `getHost().host`
(`twisted/web/http.py:1563-1578`) and has no `host` on a `UNIXAddress`.
Nothing in the web stack of buildbot calls it.

The split between the authenticated index and `/` is necessary, and
§4.4 explains it.

## 4.4 Authentication

nginx authenticates. buildbot uses the result.

### 4.4.1 Why nginx and not buildbot

`CustomAuth.requestAvatarId` (`buildbot/www/auth.py:228-231`) calls
`check_credentials` synchronously, from `Portal.login` during `render`.
A blocking call there stalls the reactor, and with it every HTTP request
and all worker PB traffic. Authentication against PAM is a blocking
call. To do it in buildbot would need `threads.deferToThread` in an
overridden `requestAvatarId`, or a patch.

nginx has no such constraint, clan-destiny already builds nginx with the
PAM module, and the arrangement stays the same after a migration to an
identity provider, with no change to the buildbot configuration
(§4.4.5).

### 4.4.2 The nginx side

clan-destiny builds `nginxWithPamSupport` in `flake.nix`
(`packages.nginxWithPamSupport`), from `pkgs.nginxMainline` with
`modules = [ brotli dav moreheaders pam ]`, where `pkgs.nginxModules.pam`
is `ngx_http_auth_pam_module`, a static module.

nginx must be able to run the setgid `unix_chkpwd` helper of `pam_unix`.
That needs the `nginx` user in the `shadow` group, and a relaxed
`NoNewPrivileges`, `CapabilityBoundingSet` and `SystemCallFilter` on the
nginx unit. The syncthing module
(`library/nix/nixosModules/syncthing.nix`) selects the package and sets
all of this. The master module does not set them itself. It asserts that
`NoNewPrivileges` of the nginx unit is false and that `nginx` is in the
`shadow` group, and the message tells the administrator to enable the
syncthing module on the master host or to arrange the same there. The
master module adds no privilege and no nginx module.

`auth_pam` calls `pam_authenticate` synchronously in the worker process
and caches nothing, so each protected request blocks a worker for the
duration of a `unix_chkpwd` fork. That is why `= /` is the only
protected location. buildbot mounts `IndexResource` at the exact
path `/` and nowhere else (`buildbot/www/service.py:307-312`), and the
frontend is a `HashRouter` (`www/base/src/index.tsx:25,74`), so every
page load is one request to `/` and nothing else in the application is
HTML. `RemoteUserAuth.maybeAutoLogin` runs only from there
(`buildbot/www/config.py:228`). PAM is therefore called once per page
load, and `/api` and `/ws` use the session cookie of buildbot, which the
master checks itself (§4.3.4).

The location sets `auth_pam "<domain>"` and
`auth_pam_service_name "<pamService>"`. `auth_pam` answers 401 with
`WWW-Authenticate: Basic`, so a browser shows its own prompt on the
first load and caches the credential for the origin. After the challenge
at `/`, the browser sends the credential on every request below it,
which is every request of the interface. §4.4.4 explains why none of
them reaches the master with it.

### 4.4.3 The allowlist is a PAM stack, not code

A user who is not allowed to use buildbot is refused before any password
is tested. The rule is a line in the PAM stack and not application
code. The master module declares the service through the shared module
clan-destiny `library/nix/nixosModules/pam.nix`:

    clan-destiny.pam.passwordServices.<pamService> = {
      user = config.services.nginx.user;
      unit = "nginx";
      requireGroup = cfg.loginGroup;
    };

The default of `pamService` is `nginx-buildbot`, and the default of
`loginGroup` is `buildbot-login`. `mkStack` of `pam.nix` writes the
stack to `security.pam.services.<pamService>.text`:

    FO="dir=/run/clan-destiny-faillock deny=5 unlock_time=900"

    auth required                pam_faillock.so    preauth $FO
    auth requisite               pam_succeed_if.so  user ingroup buildbot-login quiet
    auth [success=1 default=bad] pam_unix.so
    auth [default=die]           pam_faillock.so    authfail $FO
    auth sufficient              pam_faillock.so    authsucc $FO
    auth required                pam_deny.so
    account required             pam_unix.so

`deny` and `unlock_time` are the options
`clan-destiny.pam.faillock.deny` and
`clan-destiny.pam.faillock.unlockTimeSec`, with the defaults 5 and 900.
The `requisite` check refuses the user before `pam_unix` runs, so it
records no failure.

`pam_faillock` supplies the account lockout. buildbot has none: the only
failure path is the `defer.fail(UnauthorizedLogin())` of
`CustomAuth.requestAvatarId` (`buildbot/www/auth.py:228-231`), with no
counter, no backoff, no lockout and no log line. nginx also limits the
request rate of the authenticated location:

    limit_req_zone $binary_remote_addr zone=buildbot_login:1m rate=10r/m;

The rate is the option `loginRate`, in requests per minute. The zone is
applied in `= /` with `burst=5 nodelay`. The limit and the lockout are
both necessary: the limit bounds the rate from one address, and the
lockout bounds the attempts against one account from all addresses.

**All the password services of a host share one tally.** Every service
of `clan-destiny.pam.passwordServices` on a host uses the same tally
directory, `/run/clan-destiny-faillock`. A failed login on one service
therefore counts for the others on that host, and a locked account is
locked on all of them. Each host has its own tally. The directory is on
a tmpfs, so a reboot clears the lockouts.

The two controls bound the guesses through the password services of
this host only. The password of a clan user is the same on every
machine, and not every other entry point of the clan has both controls
(§16.28).

The lockout is per account and not per caller. A tailnet member who
knows the login of an administrator can therefore lock that
administrator out of the web interface for the unlock interval, five
attempts at a time. That is accepted (§16.28): each such member is a
clan user, and each attempt is in the access log of nginx.

**Three details make the lockout work. If one is missing, the lockout
is configured and does not operate.**

The tally directory is writable by the process that runs the stack. The
process that writes the counter is an nginx worker, under the
unprivileged `nginx` user, not root. `pam_faillock` creates a tally file
with mode 0660, and cannot give the file to the user that it counts
without `CAP_CHOWN`. `pam.nix` therefore creates the directory with a
tmpfiles rule, as `2770 root clan-destiny-faillock`. The directory is
setgid, so each file gets the group of the directory, and the account of
each service (`user`) is a member of that group. The gid of
`clan-destiny-faillock` comes from destiny-config (§15.1).

The unit of the service (`unit`) has the directory in its
`ReadWritePaths`. nginx runs with `ProtectSystem = "strict"`, which
mounts the whole hierarchy outside `/dev`, `/proc` and `/sys` read-only:
nixpkgs' `systemd.services.nginx.serviceConfig.ProtectSystem`
(`nixos/modules/services/web-servers/nginx/default.nix:1623`). A
directory that exists and has the correct owner is still not writable
without the entry. Neither failure is reported: `authfail` records
nothing and the stack still authenticates.

`pam_unix` is `[success=1 default=bad]` and not `sufficient`, and
`authsucc` follows `authfail`. A `sufficient` module that succeeds ends
the stack, which skips `authsucc`. The jump goes to `authsucc` instead.
Without `authsucc`, a successful authentication never clears the tally:
an account that has failed four times stays one failure from a lockout
for the whole interval, however many times its owner then logs in. This
is the stack that pam_faillock(8) documents for the clear on success.

### 4.4.4 The buildbot side, and header spoofing

Invariants: I-15 (§18).

`www.initialize` sets:

    c['www']['auth'] = buildbot.www.auth.RemoteUserAuth(
        header="X-Forwarded-User",
        headerRegex=r"(?P<username>[a-z][a-z0-9_-]{0,31})$",
        userInfoProvider=auth.ClanUserInfoProvider(email_domain=...),
    )

The header name is `settings.Web.auth_header`. The NixOS module sets it
for nginx and for the master from one value, and it is not an option.
The regular expression is `www.HEADER_RE`. `RemoteUserAuth` uses
`re.match`, which anchors the start, so the pattern anchors only the
end.

`RemoteUserAuth.maybeAutoLogin` (`buildbot/www/auth.py:144-162`) reads
the header, matches `headerRegex`, and uses `res.groupdict()` unchanged
as `session.user_info`. The regular expression is its only validation:
there is no transport check, no secret and no address check. A request
that reaches the socket with that header is that user.

The transport makes that safe. The master listens on a filesystem
socket in a directory with mode 0750, owned by `buildbot-master` with
`nginx` in its group (§4.1). No other account on the host can open it,
and there is no port to reach from the network. A shared secret between
nginx and the master would be a second mechanism for a door that one
process can reach. It would also cost an nginx rebuild for `set-misc`, a
secret in a file, a clock skew window and an HMAC over SHA-1.

Two measures stay on the nginx side, because they guard against the
configuration of nginx and not against the transport.

**The header is set in the same location block as `proxy_pass`.** The
proxy module of nginx drops an inbound client header whose name is in
the `proxy_set_header` set, so the directive discards the copy of the
client. The hazard is inheritance, not an empty value. A configuration
level that declares a `proxy_set_header` of its own inherits none from
the level above it. Every location here declares several, and
`proxyWebsockets` declares two more, so a server-level
`proxy_set_header` would be silently discarded and the header of the
client would pass through.

The `include ...nginx-recommended-proxy_set_header-headers.conf` of the
NixOS module follows the same rule. It is emitted at http level when
`services.nginx.recommendedProxySettings` is on
(`nixos/modules/services/web-servers/nginx/default.nix:286-295`), and
inside a location only when that location sets
`services.nginx.virtualHosts.<name>.locations.<path>.proxyPass`
(`nginx/default.nix:591-593`). No location here sets it, because
`proxy_pass` is written in `extraConfig` with the headers. Every
location that proxies to buildbot has the header in its own
`extraConfig`, through `proxyHeaders` of the module.

`Authorization` is cleared in every location. The proxy module of nginx
forwards it unchanged, and the authentication of a location does not
remove it. It carries the login and the password in base64, and the
password is the same on every machine of the clan. The master would
receive the password of each user on each request: on the index, and on
every data API and websocket request after the browser has been
challenged at `/` (§4.4.2). The master is the component that this design
assumes can be compromised (§3.6). It needs only the name that nginx
asserts, so every location has

    proxy_set_header Authorization "";

with the identity header, and no credential from the browser reaches
the socket.

The value differs by location, and `$remote_user` is not a record of
an authenticated user. Its getter calls `ngx_http_auth_basic_user()`,
which base64-decodes the `Authorization: Basic` header of the client
with no verification. On a location that runs `auth_pam`, the decoded
value has been checked against the account database. On a location that
does not, the variable is the claim of the caller, and a header set from
it gives that claim to the master. The authenticated location therefore
has

    proxy_set_header X-Forwarded-User $remote_user;

and the other locations have

    proxy_set_header X-Forwarded-User "";

nginx omits a header whose value is empty, so this both drops the copy
of the client and sends nothing. The arrangement has no effect on the
current resources, because `maybeAutoLogin` runs only from the index
(§4.4.2) and the index is authenticated. It has an effect if a second
resource reads the header, or if a location is added without one.

The inbound header is also refused at server level, before the
locations, as a cheap assertion that a test can check:

    if ($http_x_forwarded_user) { return 400; }

The header name has a dash because nginx drops headers that contain
underscores unless `underscores_in_headers` is on. That option stays
off. `settings.HeaderName` refuses a name with an underscore, and a
check of the master package builds a settings file with
`X_Forwarded_User` and expects the build to fail
(`library/python/buildbot/master/flake-module.nix`,
`checks.buildbot-master-write-config-invalid`).

### 4.4.5 Groups, email, and the identity provider that is not here yet

The clan has no identity provider. The clan-destiny `README.md` and a
comment of `syncthing.nix` name one as a future goal only.

The contract between nginx and buildbot is one header that carries a
login, and a `userInfoProvider` that supplies `email` and `groups`.
When an identity provider arrives, only the producer of that header
changes. The buildbot configuration, the authorisation rules, the role
names and the force schedulers do not change. Three decisions keep that
true.

- Two roles come from POSIX groups with a `buildbot-` prefix, through
  `RolesFromGroups(groupPrefix="buildbot-")`, whose
  `RolesFromGroups.getRolesFromUser`
  (`buildbot/www/authz/roles.py:38-44`) removes the prefix: `admin` and
  `login`. Those two map one to one to groups in an identity provider.
  destiny-config provides the two groups with their members (§15.1), and
  the master module declares both on its host (§4.5.3). The ownership of
  a machine is not a group. §4.5.3 gives the reason.
- The `userInfoProvider` sets `email` to `<login>@<emailDomain>`. The
  default of the option `emailDomain` is the parent domain of `domain`.
  `RolesFromOwner.getRolesFromUser`
  (`buildbot/www/authz/roles.py:83-87`) compares the email only, and
  `V2RootResource.renderJsonRpc` (`buildbot/www/rest.py:264-273`) writes
  the `owner` of a build from `email` first. Without an `email`, the
  owner roles never match and nothing reports it.
- No login appears in the configuration of the master. The map from
  users to machines is generated (§15.2).

`updateUserInfo` merges the return value of
`userInfoProvider.getUserInfo(username)` into `session.user_info` and
issues the cookie again (`buildbot/www/auth.py:82-88`), so the provider
is the supported hook for both fields. `auth.ClanUserInfoProvider` does
its work in a thread, because it reads the local passwd and group
databases. It returns `email`, `full_name` (the first field of the
GECOS entry, or the login) and `groups` (the groups that list the login
as a member, and the primary group). If the login has no passwd entry,
it logs a warning and returns an empty `groups` list, so the user gets
no role from a group.

### 4.4.6 The session

On login, buildbot signs a JWT that holds `user_info` and `exp` with a
`session_secret` that is stored in the database, and gives it as the
cookie value: `BuildbotSession.uid`
(`buildbot/www/service.py:111-124`) signs it, and the secret comes from
`WWWService.makeSessionSecret` (`service.py:391-407`). There is no
server-side session store, and logout only resets the copy of the client
(`:100-102`, `buildbot/www/auth.py:260-266`), so a captured token stays
valid until it expires. `www['cookie_expiration_time']` is therefore
one hour (`constants.globals.COOKIE_EXPIRATION`), against a default of
one week (`service.py:383-385`).

`request.isSecure()` is false behind the socket, because it tests for an
SSL transport and not for an address. The cookie therefore has the name
`TWISTED_SESSION` and not `TWISTED_SECURE_SESSION`
(`buildbot/www/auth.py:298-305`). The name is consistent, because the
websocket resource derives it in the same way (`ws.py:190-199`).
buildbot sets no `Secure` attribute on the cookie, and no `HttpOnly` or
`SameSite` (`service.py:92-98`). nginx adds all three on every response:

    proxy_cookie_flags TWISTED_SESSION secure httponly samesite=strict;

The directive is at server level, and every location inherits it because
none declares its own. `HttpOnly` has no cost, because the frontend
never reads the cookie. `SameSite=Strict` has no cost for an arrival
from another site: the index request then carries no cookie,
authenticates against PAM as on every load, and issues a new cookie.

A token that is the whole session, and a credential that the browser
caches, have three consequences. They are accepted (§16.19):

- the groups in the token are those that the index read. A user who is
  removed from `buildbot-admin` keeps the role until the token expires.
  A websocket opened before that time stays open after it, because the
  token is checked only at the handshake;
- logout clears the cookie, but the browser still holds the Basic
  credential, so the next page load signs the user in again without a
  prompt. To end a session, close the browser;
- a page that stays open for more than one hour holds an expired token.
  Each request that it makes is anonymous and refused until the page is
  loaded again.

## 4.5 Authorisation

This section specifies what each kind of user can ask the master to do,
and how the rule list says it: a table of capabilities that is the
requirement, a rule list that is generated from the ownership table and
ends with a refusal, and force grants that name both their scheduler and
their one builder.

### 4.5.1 What the rules must achieve

This table is the requirement. Each rule below exists to produce a row
of it. The table is tested cell by cell through
`Authz.assertUserAllowed`, and not read from the rule list: offline
against the real `initialize()` configuration
(`library/python/buildbot/master/tests/test_authz.py`, `TestMatrix`;
§13.9 target 14) and against the running master by §17 check 40. A list
of rules that look correct must still be walked in order against the
roles of a caller, and a test of the rule list alone does not do that.

| Capability | anonymous | authenticated | machine owner | administrator |
|---|---|---|---|---|
| read anything | no | yes | yes | yes |
| force `eval` through their own scheduler, naming a branch under their own prefix | no | no | yes | yes |
| force `eval` through the fleet-wide scheduler, naming any branch it offers | no | no | no | yes |
| force `eval` through another owner's scheduler | no | no | no | yes |
| force `deploy-<machine>` of a machine they own | no | no | yes | yes |
| force `deploy-<machine>` of any other machine, shared ones included | no | no | no | yes |
| force `build-<machine>` | no | no | no | no scheduler reaches it |
| stop or rebuild `build-<machine>` or `deploy-<machine>` of a machine they own | no | no | yes | yes |
| stop or rebuild a build whose buildset records them as its owner | no | yes | yes | yes |
| stop or rebuild any other build | no | no | no | yes |
| cancel or reprioritise a queued build request | no | no | no | yes |
| set the priority of their own request when forcing it | no | no | yes | yes |
| every other control endpoint, scheduler enable and disable included | no | no | no | yes |

"authenticated" is a user who has the role `login` and owns no machine.
A machine owner also has `login`, so an owner has every row that an
authenticated user has. The anonymous column applies when
`allowAnonymousRead` is false, which is the default. When it is true, an
anonymous request can read.

Five rows are not obvious, and their reasons follow.

**An owner forces the `eval` builder, through their own scheduler.**
The builder is fleet-wide. The scheduler that reaches it for an owner is
not, which is the next row. Evaluation is not gated, by design (§8.2):
it needs no signature, produces nothing that can be activated, and
`cacheStatus` makes each machine that the branch did not change cost
nothing to build (§9.1). It is also the only way to start a run again
from the top without a new commit, because the evaluation produces the
derivation path, the output path and the source path that a machine
pipeline consumes. The deployment button continues a run that reached
the zone cache and stopped there (§12.6). Signing and deployment are
gated, and neither is gated here: the signer refuses a reference outside
its policy (§7.4) and the target refuses a closure that no key it
accepts has signed (§12.4).

An owner forces it through their own scheduler only. The signing policy
of a build is selected from the branch that its source stamp names
(§13.2, `codebases/clan_destiny/factories/machine.py`). An owner who
could name `refs/heads/wip` would have every pipeline of that run signed
under `admin` and get an administrator-signed fleet deployment. An owner
who could name the prefix of another owner would deploy the branch of
that owner to the machines of that owner. The branch parameter prevents
both, and a branch parameter belongs to a scheduler, so the grant must
name the scheduler. §4.5.6 explains why the shipped matcher does not do
that.

Nobody forces `build-<machine>`, and that includes an administrator. No
force scheduler names it. Its steps consume the derivation path, the
output path and the source path, and only an evaluation produces them,
so a forced build of it would start with none of its inputs. The
catch-all of the administrator would allow such a request. The request
is refused because there is no scheduler to send it to. §17 check 40
also asserts the refusal, so that a scheduler added in the future is
denied and not granted.

Nobody but an administrator cancels a queued request. The stop
matcher has a branch for build requests,
`match_BuildRequestEndpoint_stop` (`endpointmatchers.py:157-172`), and
it never fires: the control actions of a build request are `cancel` and
`set_priority` (`buildbot/data/buildrequests.py:152-163`), and the
matcher is looked up by action name. A request that has not started
falls to the catch-all of the administrators. That is the row above, and
it is not a gap to fill: an owner whose request waits for a worker can
stop the build when it starts.

An owner sets the priority of their own request, and only of that
request. Every force scheduler has the `priority` field of buildbot
(`ForceScheduler.__init__`, `buildbot/schedulers/forcesched.py:810-812`),
and `ForceScheduler.force` puts its value on the buildset that it
creates (`:931-956`), so the force grant that admits the request also
admits its priority. An owner can therefore put a request above the
requests of an administrator that are already queued on the same
builder. To change the priority of a request after it is queued stays
with the administrator, as the row above says. §16.34 accepts the
difference.

Read access is not restricted between clan users. buildbot has no
read-side scoping: `ViewBuildsEndpointMatcher` and
`BranchEndpointMatcher` are declared but implement no `match_*` method,
and therefore match nothing
(`buildbot/www/authz/endpointmatchers.py:238-255`). To hide the builds
of another machine would need a custom matcher, and there is none
(§16.21).

### 4.5.2 Default deny is not the default

`Authz.assertUserAllowed` (`buildbot/www/authz/authz.py:89-110`) walks
`allowRules` in order. It allows on the first rule that matches the
endpoint and whose `role` pattern matches one of the roles of the user.
On a match with no role hit, `defaultDeny=True` raises `Forbidden`
immediately and `False` continues to the next rule. If no rule matches
the endpoint, the loop ends with `return None`, which permits the
request. The shipped default is an open `Authz()`, in the `www` defaults
of `MasterConfig.__init__` (`buildbot/config/master.py:235`).

Invariants: I-16 (§18).

Each gap in §4.5.1 is therefore a grant. That is why the table is
exhaustive, and why `authz.allow_rules` ends the rule list with

    AnyEndpointMatcher(role="no-such-role")

whose `defaultDeny` is true and whose role (`authz.ROLE_NOBODY`) matches
nobody. That changes a fall-through into a refusal.

`role` is itself a glob, matched with `fnmatchStrMatcher`
(`buildbot/www/authz/authz.py:43-44`) unless `Authz(stringsMatcher=...)`
says otherwise: `Authz.__init__` (`buildbot/www/authz/authz.py:56-62`).
No role name used here contains glob metacharacters, and no builder name
or scheduler name does.

### 4.5.3 Where the roles come from

`authz.make_authz` gives four role matchers: `RolesFromGroups`,
`RolesFromOwner`, the role matchers of the codebases, and
`RolesFromAnonymous` (§4.5.4). The first three kinds are not
interchangeable.

`RolesFromGroups(groupPrefix="buildbot-")` gives `admin` from
`buildbot-admin` and `login` from `buildbot-login`. `login` is the
authenticated-user role of §4.5.1. `buildbot-login` is also the PAM
allowlist of §4.4.3, so each user who can reach the interface has the
role, and one group does both jobs. The group names are the options
`adminGroup` and `loginGroup`.

destiny-config provides the gid of each group, as
`usergroups.groups.<group>.gid`, and its `members` list, as
`usergroups.users.<group>.members` (§15.1). The master module declares
the two groups on its own host with that gid and that list. A member
must also be an account on that host: a login that the host does not
create is a member of no group there, and PAM refuses it and gives no
reason. The module therefore asserts that each member has an account,
and the message names the missing logins.

`RolesFromOwner(role="build-owner")` gives a role for a build that the
user started. `Authz.__init__` (`buildbot/www/authz/authz.py:68-69`)
separates it from the others by type, and `Authz.assertUserAllowed`
calls it with the owner of the build. `RolesFromOwner.getRolesFromUser`
(`buildbot/www/authz/roles.py:83-87`) compares that owner with the
email of the user only, which is why §4.4.5 sets `email`.

`RolesFromMachineOwner`
(`codebases/clan_destiny/authz.py`) gives `machine-owner-<machine>` from
the ownership map of §15.2, which it gets from
`tables.Ownership.machines_by_owner()`. A machine has exactly one owner,
so the role names one person. A rule that names the force scheduler of
one owner can therefore be granted through a role that has the name of a
machine.

There is no group per machine owner. A role matcher reads the ownership
from the table of §15.2, so no membership must be kept in step with the
table. Ownership is also clan data and not identity data, so it belongs
in the ownership table and not in a group that an identity provider
would have to mirror. A group name of this form would also be longer
than the 31 characters that nixpkgs accepts
(`nixos/modules/config/users-groups.nix:212`). The matcher reads
`username` from `session.user_info`, which `RemoteUserAuth` sets from
the header regex (§4.4.4). It is not a `RolesFromOwner` subclass, so it
stays among the ordinary `roleMatchers` and is called with one argument.

There is no role with the name of a person. The only role that
identifies a person is `machine-owner-<machine>`, and it does so through
the machine.

### 4.5.4 Anonymous users need a custom role matcher

The shipped matchers cannot grant anything to an unauthenticated
request. `session.user_info` is `{'anonymous': True}` from
`build_anonymous_user_info` (`buildbot/www/auth.py:294-295`), so
`getRolesFromUser` returns an empty set and the role loop of
`Authz.assertUserAllowed` (`buildbot/www/authz/authz.py:101`) never
runs. `authz.RolesFromAnonymous` (§13.2) returns the single role
`anonymous` for such a request. The rule "authenticated users can read,
anonymous users cannot" is then one flag: the setting
`web.allowAnonymousRead`, from the option `allowAnonymousRead`. The
setting has no default in the model, so that a missing value does not
open the interface.

### 4.5.5 The rules

The rules are generated from the ownership map of §15.2, not written by
hand: `codebases/clan_destiny/authz.py`, `initialize` and `owner_rules`.
**Only an owned machine produces rules.** A shared machine has no owner,
so a rule that names `machine-owner-<shared machine>` would name a role
that nobody can have: it would grant nothing, and the rule list would
read as though somebody could use it.

Every built machine gets a deployment force scheduler
(`codebases/clan_destiny/schedulers/force.py`). The scheduler of an
owned machine is for the owner, with the branch pinned to the prefix of
the owner. The scheduler of a shared machine is for the administrator,
with the branch choices of the fleet-wide scheduler, and no rule names
it, so only an administrator reaches it. Without this scheduler, an
administrator who must deploy a shared machine that was off during a run
would have to force the fleet evaluation, which activates every other
machine again.

For each owner, and each machine `m` of that owner:

    ForceSchedulerEndpointMatcher(scheduler=f"force-eval-{owner}",
                                  builder="eval",
                                  role=f"machine-owner-{m}", defaultDeny=False)
    ForceSchedulerEndpointMatcher(scheduler=f"force-deploy-{m}",
                                  builder=f"deploy-{m}",
                                  role=f"machine-owner-{m}", defaultDeny=False)
    StopBuildEndpointMatcher(builder=f"deploy-{m}", ...)
    RebuildBuildEndpointMatcher(builder=f"deploy-{m}", ...)
    StopBuildEndpointMatcher(builder=f"build-{m}", ...)
    RebuildBuildEndpointMatcher(builder=f"build-{m}", ...)

An owner with two machines therefore gets two rules that name the one
evaluation scheduler, one for each role that the owner has. The
alternative is a role with the name of the person, and §4.5.3 says why
there is none.

Stop and rebuild cover the pipeline and the deployment, because an owner
whose evaluation produced a running build must be able to stop it. A
rebuild creates the request again from the original buildset, and
therefore has the properties of the first build. Stop and rebuild do not
cover `eval`: that builder is fleet-wide, so to stop it would stop a run
that belongs to the whole clan.

Then `authz.allow_rules` adds, in this order: stop and rebuild for
`build-owner`, `AnyEndpointMatcher` for `admin`,
`AnyControlEndpointMatcher` for `admin` as the catch-all that refuses
every other control endpoint, `AnyEndpointMatcher` for `login` to permit
reads, the same for `anonymous` when `allowAnonymousRead` is true, and
the last refusal of §4.5.2.

Builder matching goes through
`self.authz.match(buildername, self.builder)` and supports globs
(`endpointmatchers.py:135-138,204-207`), so exact builder names scope
exactly.

### 4.5.6 A force grant names the scheduler, because the matcher does not

`ForceBuildEndpointMatcher` scopes by **builder** and not by scheduler.
`ForceBuildEndpointMatcher.match_ForceSchedulerEndpoint_force`
(`buildbot/www/authz/endpointmatchers.py:181-195`) resolves
`epdict['schedulername']`, computes the `builderNames` of that
scheduler, and matches `self.builder` against each of them. It has the
scheduler name and never filters on it.

Invariants: I-16 (§18).

A rule written `builder="eval"` for the role of one owner therefore
matches **any** force scheduler that reaches that builder, and that
includes the fleet-wide scheduler of the administrator, whose branch
parameter offers the shared branch. The grant intended as "evaluate your
own branch" would be "evaluate any branch that any scheduler offers",
which is "get an administrator-signed fleet deployment".

`authz.ForceSchedulerEndpointMatcher` (§13.2) is a subclass that
compares `epdict['schedulername']` with a name of its own before it
delegates to the builder check. The two comparisons together are the
restriction, and neither is sufficient alone.

A `builderid` aims a scheduler at any builder.
`ForceScheduler.computeBuilderNames`
(`buildbot/schedulers/forcesched.py:886-899`) intersects a
caller-supplied `builderNames` with the names of the scheduler, but a
`builderid` given without `builderNames` resolves to the name of that
builder and is not intersected with anything. `ForceScheduler.force`
(`buildbot/schedulers/forcesched.py:902-959`) then builds that builder,
with the parameters of the scheduler. A request to the deployment
scheduler of an owner that carries the `builderid` of the deployment of
another machine would deploy that other machine from the branch of the
owner. The builder check refuses it:
`ForceBuildEndpointMatcher.match_ForceSchedulerEndpoint_force`
(`buildbot/www/authz/endpointmatchers.py:181-195`) resolves the same
name from the same options and compares it with the `builder` of the
rule, which is exact.

A rule with no builder, or with a pattern, would therefore carry the
parameters of a scheduler to every builder that it matched. The
constructor of the subclass refuses both: a missing or empty scheduler
or builder, and a name that contains `*`, `?` or `[`, raise `ValueError`
at configuration time. With the same check, a scheduler that is pointed
at another builder stops matching the rule and does not carry its grant
along.

There is one evaluation builder for the fleet and none per machine. A
builder per machine would give a builder-scoped rule something narrow
to match, at the cost of one builder and one scheduler per machine for
a builder that evaluates the whole fleet whatever its name. A grant that
names the scheduler restricts the rule without them.
`build-<machine>` and `deploy-<machine>` are per machine, because stop
and rebuild are scoped by builder and have no scheduler to name (§9.3).

Scheduler enable and disable is for administrators only.
`EnableSchedulerEndpointMatcher` ignores a `builder` argument
(`endpointmatchers.py:227-231`), so it cannot be scoped, and it is left
to the `AnyControlEndpointMatcher` catch-all.

### 4.5.7 Closing the force-scheduler holes

**One `ForceScheduler` per builder, with exactly one entry in
`builderNames`.** A hand-written JSON-RPC `force` call that omits both
`builderNames` and `builderid` makes
`ForceScheduler.computeBuilderNames`
(`buildbot/schedulers/forcesched.py:886-899`) return every builder of
that scheduler, while
`ForceBuildEndpointMatcher.match_ForceSchedulerEndpoint_force`
(`buildbot/www/authz/endpointmatchers.py:181-195`) allows on the first
name that matches and `ForceScheduler.force` (`buildbot/schedulers/forcesched.py:902-959`)
then builds all of them. A scheduler with one builder cannot have that
difference. The scope of the grant by scheduler does not remove the
rule: the grant is still on a scheduler, and a scheduler that is reached
builds everything that it owns. The triggerable schedulers of §9.3
follow the same rule for the same reason. A call that carries a
`builderid` is the other case, and §4.5.6 closes it.

Invariants: I-16 (§18).

The force schedulers are these. `force-eval` is the fleet-wide
scheduler, from `schedulers.force.admin_force_scheduler`. Its branch is
a `ChoiceStringParameter` with `strict=True`, whose choices are
`refs/heads/wip` and then `refs/heads/<owner>/wip` for each owner
(`branches_of`). `force-eval-<owner>` is the evaluation scheduler of an
owner. `force-deploy-<machine>` is the deployment scheduler of a
machine: for a shared machine it is an `admin_force_scheduler` with the
same branch choices, and for an owned machine it has the branch
parameter of the owner.

Undeclared properties are dropped.
`ForceScheduler.gatherPropertiesAndChanges`
(`buildbot/schedulers/forcesched.py:859-883`) iterates only
`self.forcedProperties`, and `ForceScheduler.force`
(`buildbot/schedulers/forcesched.py:902-959`) discards unknown keys, so
a user can set only the properties that the scheduler declares.
`AnyPropertyParameter` (`:538-578`) accepts an arbitrary name and value
pair, and is therefore never added to one of these schedulers.

Declared parameters are constrained on the server.
`FixedParameter.parse_from_args` returns `self.default` and discards the
submitted value (`:241-249`). A plain string passed as a
`CodebaseParameter` field becomes such a parameter (`:627-630`); the
repository and the project are such strings.
`ChoiceStringParameter` with the default `strict=True` raises on the
server (`:317-331`). `regex` and `maxsize` are enforced in
`getFromKwargs` (`:196-203`). `hide=True` is a user-interface attribute
only (`:108,239`) and nothing here relies on it.

The branch is pinned to the prefix of the owner, on both schedulers of
an owner, and agrees with the gitolite refex. The value is a full
reference name, as everywhere else (§9.4). `owner_branch_pattern` gives
the pattern:

    branch = StringParameter(
        name="branch",
        regex=rf"^{re.escape(f'refs/heads/{owner}/')}[A-Za-z0-9._/-]{{1,100}}\Z",
        default=f"refs/heads/{owner}/wip", required=True, maxsize=211)

`maxsize` is the longest reference name that the signer and the
evaluator accept: `refs/heads/` and 200 characters.

The anchor is `\Z` and not `$`. `getFromKwargs` tests the value with
`self.regex.match` and not `fullmatch` (`forcesched.py:188-192`), and
the `$` of Python also matches immediately before a trailing newline. A
pattern anchored with `$` therefore accepts `refs/heads/<owner>/wip\n`
and any text after that newline. gitolite does not accept a reference
name that contains a newline, and the two patterns must agree.

`revision` is `None`, which removes the field. The evaluator and the
signer each resolve the reference themselves, so a revision submitted
here would be a commit that the caller chose and that nothing reads.

No scheduler declares a property. A deployment builder belongs to one
machine, so its factory already knows the machine. A declared property
that nothing reads is a parameter that a reader can mistake for a
constraint.

`owner` cannot be forged. `V2RootResource.renderJsonRpc`
(`buildbot/www/rest.py:264-273`) overwrites `params['owner']` from the
session after the authorisation check, and `"owner"`, `"builderNames"`
and `"builderid"` are rejected as parameter names
(`forcesched.py:148-150`).

## 4.6 Configuration transport

Invariants: K-1, K-8 (§18).

Nix generates `master.cfg`, which contains two statements:

    import clan_destiny.buildbot.master.config
    BuildmasterConfig = clan_destiny.buildbot.master.config.initialize()

`config.initialize()` builds the `BuildmasterConfig` dictionary in
Python (§13.2). It reads one environment variable,
`CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS`, which names one JSON file. The
package itself holds no deployment-specific data. `initialize()` also
sets `buildbotNetUsageData` to `None`, sets no secrets provider, and
enables the waterfall, console and grid views.

**One file and a model, not a flattened namespace.** The settings are a
nested Nix attribute set, rendered with `builtins.toJSON` and parsed by
`master/settings.py`. The models have `extra="forbid"`, are strict and
frozen, take camelCase keys, and have no default where no default is
safe. The signer and the evaluator are configured in the same way (§7.3,
§8.3).

The groups are the purpose. The values divide into a web interface
(`web`), a database (`database`), two workers and their listener
(`workers`), a change source (`changeSource`), the machine of the master
(`host`) and the codebases (`codebases`), and a model says which group a
new value belongs to. A
flat namespace cannot say that. The types come with the model: a `null`
is a validation error that names its field and not the empty string, a
boolean is a boolean and not `lib.boolToString`, a port is checked to be
an unprivileged port, a request header name is checked to have no
underscore (§4.4.4 is then a constraint and not a comment), a MAC
address, an interface name and a domain name are checked against their
patterns, and a unix socket path is checked against the 108 bytes that
`sun_path` holds, which would otherwise fail at the `bind`.

An environment file rendered by
`destiny-core.lib.attrsToEnvironmentString` and read name by name is
not used, because that transport has three faults that a JSON file does
not have. Its shell quoting is a second encoding whose reader is not a
shell, and the `EnvironmentFile` parser of `systemd` does not round-trip
a value that contains a single quote (`env-file.c`, `SINGLE_QUOTE_VALUE`
has no escape branch, so `'it'\''s'` reads back as `it''s'`). A name
that only one side renders is caught only by a comparison that a test
must do. And a flattened path cannot express a mapping.

Secrets are passed as **paths**, never as values, and their consumers
read them. A value in the environment is visible in
`/proc/<pid>/environ` and in `systemctl show`, and a value in the
settings file would be in the store. A path is neither. Every path field
is `Path` and not `FilePath`, because the same models are validated at
build time, where no secret is deployed: existence is a runtime fact and
belongs to the read.

The check is the file. `settingsFile` is the result of
`configPackage.writeConfig`, a `passthru` function of the master package
(`library/python/buildbot/master/package.nix`). It is a `writeTextFile`
whose `checkPhase` runs
`clan-destiny-buildbot-master validate-config --settings "$out"` on its
own output. The command parses the models and builds the whole
configuration, with `MasterConfig.loadFromDict`. The unit names that
derivation, so there is no separate check that can be forgotten: a
settings tree that the models refuse is a build failure of the host that
renders it, and not a master that does not start on the host that reads
it. The check catches a name that only one side renders, a type, a
range, a malformed URL, a socket path that is too long to bind, a
`BuilderConfig` that names an undeclared project and a scheduler that
names no builder. It reports each as a message and an exit status, not a
traceback. Because the check builds the whole configuration, it also
reads the codebase file and the two tables, which are therefore store
paths.

The check runs in the Nix build, where no secret is deployed. It
therefore builds the configuration with a placeholder for each secret
(`settings.placeholder_secret`), and for the path of a secret it checks
only that the path is absolute. The reader is installed with the
settings (`settings.install`): `initialize()` called from `master.cfg`
installs `settings.read_secret_file`, which reads the file, and a
missing secret is a start-up failure that names its path.
`validate-config` has no option to read the real files, because its only
caller is the build.

The module also installs an operator command with the same name,
`clan-destiny-buildbot-master`, on the master host. It is a wrapper that
sets `CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS` to the settings file of the
unit and runs the commands of the master package: `validate-config` and
`check-agents` (§20).

The two generated tables are separate files that the settings name
(§15.2, §7.3), and the settings of the codebase are a third file
(§13.10): they have different lifetimes. A machine added to the clan
changes the ownership table and changes nothing about the listener, the
database or the worker of the master. The signer reads its own signing
policy table in a process that has no master settings.

The ownership file has two mappings, because the zone of a machine must
resolve to a receiver before any builder exists (§3.4). `zones` gives
each zone its `receiver` and its `store`, which is the whole store URI
`grpc://<host>:<port>?ca-cert=<path>`. `machines` gives each machine its
`zone`, `target`, `system`, `owner` and `buildable` flag. Every machine
of the clan has a row. The port of §15.3 and the certificate authority
of the receiver are therefore in the table and not in the settings, so
that no call site builds the URI. The table has no zone cache URL: no
step of the master reads the copies of a receiver through it, and
`AddSignatures` lets the receiver compare (§12.11). `zone` is null for a
machine that this clan does not build, which is a machine with no
receiver, and a model validator requires it when `buildable` is true
(§3.4).

The `target` of a machine and the host of a receiver are the `endPoint`
of that host in the host key table
(`clan-destiny.typed-tags.knownHosts`), because the host key check of
ssh is strict and there is no fallback to the machine name. The module
asserts that each machine and each receiver has an `endPoint`, and that
the `endPoint` is one of the `hostNames` of that host. It also asserts
that the master host has a nix-grpc-store generator, which gives the
path of the certificate authority.

`host` has two fields. `machine` is the name of the master host in the
clan (`config.clan.core.settings.machine.name`). `installedGenerationPath`
is the path of the file of §4.1.1. The deployment builder of `machine` is
the only one that gets the step that evaluates a run again (§12.12). The
module asserts that `machine` has a row in the ownership table, built or
not. A name with no row would give no deployment builder the step, and
nothing would report it. A machine that the clan does not build has no
deployment builder, so it has no such step either.

The settings divide in two, and §13.10 specifies the split.
`master/settings.py` holds what this master needs whatever it builds.
The settings that describe a fleet are in
`master/codebases/clan_destiny/settings.py`: the repository, the two
table paths, the socket of the evaluator and its two deadlines, the host
and the user of the signer, the identities and the `known_hosts` files
that reach the signer and the machines, and the deadlines of the copy,
the activation, the root registration, the signature addition and the
probe. They are in their own file because a codebase that is a
repository of packages has none of them. The `codebases` mapping of the
master names that file by path and says nothing about its contents, so
the schema of the master never describes the subject of one codebase.
The module writes a deadline to the file only when its option under
`deploy` is set; otherwise the default of the package applies.

`master/constants/globals.py` has three values and reads nothing from
the environment: a retention horizon, a session lifetime and a lock
name. None is a fact about where this master runs, so any module can
import it.

`c['buildbotURL']` is the option `buildbotUrl`, whose default is
`https://<domain>/`. buildbot defaults it to `http://localhost:8080/`
(`buildbot/config/master.py:193`), and does not derive it from
`c['www']['port']`. It is the only source of links for reporters, for
the frontend and for the CORS origin check
(`buildbot/reporters/utils.py:326-346`, `buildbot/www/config.py:69`,
`buildbot/www/rest.py:436-443`), so with a filesystem socket there is no
port from which anything could be inferred. `c['title']` and
`c['titleURL']` are the options `title` and `titleUrl`.

`MasterConfig.loadFromDict` is public (`buildbot/config/master.py:301`),
and a custom `IConfigLoader` is therefore available. It is not used: the
generated `master.cfg` is simpler, and it keeps `buildbot checkconfig`
(`buildbot/scripts/checkconfig.py`) available as an offline gate
on the configuration code. `load_www` does not type-check `port`
(`config/master.py:832-843`), so the socket descriptor passes that gate.

Configuration code runs in a thread pool (`buildbot/master.py:452`). It
must not touch the reactor, and must not block on the network.
`initialize()` reads environment variables and files only.
