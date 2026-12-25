# Running LibNodes on pi5

The host is **pi5** — `192.168.1.32`, aarch64, Debian 13 (trixie), Raspberry Pi 5 Model B
Rev 1.1, 4 cores at `arm_freq=2800`, 15 GB RAM, 1 Gbps ethernet. `ssh pi5` logs in as
`tigran`; the tree lives at `/home/tigran/libnodes` and the library at `/Books`. Both are on
one **931 GB NVMe** — a WD Blue SN570 1TB, 917 G ext4 `rw,noatime`, 282 G used. Nothing is a
bind mount and nothing needs one.

The drive runs at **PCIe Gen2 x1** (`dtparam=pciex1_gen=2` in `/boot/firmware/config.txt`;
the link reports 5.0 GT/s x1, the drive itself is 8.0 GT/s x4 capable and the Pi 5 only
offers the one lane). Measured **430 MB/s** sequential — `dd iflag=direct` on an 824 MB
blob, 2026-08-19 — against ~210 MB/s before, which is Gen1. That ceiling is the reason
`LIBNODES_CONCURRENCY=3` is safe here at all; see §pi5 resource notes.

**Development happens on the workstation (`super`), not here.** The tree the service execs is
a git checkout of the same `origin`, so going live is a push from there, then here
`git pull --ff-only`, `sudo systemctl restart libnodes` and a look at `http://pi5:8090/` —
plus `uv pip sync requirements-dev.txt` when the requirements changed. `CLAUDE.md`
§Commands is the loop. `deploy.sh` refuses this host, as it refuses any git checkout: it
would rsync over the checkout, delete the git-ignored `shots/` and strip pytest and ruff
from the venv.

It was a Raspberry Pi 3 (`ssh pi`) until 2026-08-17. Since 2026-12-04 that machine runs
LibNodes again, as the guest catalogue alone: its fleet is van, an upstream, which nothing
will push to, so two hosts still never push to one device. Nothing in the code stops that if
the Pi 3 is ever given a device of pi5's: drive transfers from one host at a time. See
§The Pi 3.

## Restarting

```bash
sudo systemctl restart libnodes && curl -s localhost:8090/healthz
```

About a second, and no password: `/etc/sudoers.d/libnodes` carries
`tigran ALL=(root) NOPASSWD: /usr/bin/systemctl restart libnodes`, and `stop` and `start`
beside it — those three verbs on this one unit, and nothing else. `stop`/`start` are there
for the case `restart` cannot serve: a `VACUUM` of `var/manifests.db` needs nothing holding
the file, which a restart never provides. Reach for `restart`; a `stop` leaves the fleet UI
down until something starts it again.
Restarting is cheap partly because `var/probe.json` is written at shutdown and read at
start, so the fleet's dots survive it; a restart used to blank every node that happened to
be asleep, and on this fleet the Kobo can be asleep for days.

Dependencies, when `requirements.txt` changes:

```bash
uv pip sync requirements-dev.txt        # a superset of requirements.txt; see CLAUDE.md
```

That single venv is both the service's and the test suite's — `ExecStart` names
`.venv/bin/uvicorn` — so sync the **dev** file, never the runtime one alone, and never a
list that could drop `uvloop` or `httptools`.

## Deploying somewhere else

`./deploy/deploy.sh` is for a host whose tree is not a git checkout — today the Pi 3. It
syncs the source with `--delete` (excluding `var/`, `.venv/`, `tests/`,
`design_handoff_libnodes/`), runs `uv pip sync requirements.txt` there, restarts the service
if the unit is installed, then polls `/healthz` for 30 s so a push that starts a broken
build fails at the push rather than looking fine.

It refuses three targets before it writes anything: none at all (there is no default host),
the tree it is run from, and any tree holding `.git`, which is how pi5 is kept out however
it is named. A checkout is updated with `git pull --ff-only` and a restart instead.

`LIBNODES_HOST` is required; `LIBNODES_DEST`, `LIBNODES_UV` and `LIBNODES_PORT` override
the other three targets. Note the `uv` paths differ per host: `~/.local/bin/uv` is what
`PATH` picks on pi5 (0.12.5; the root-owned `/usr/local/bin/uv` is older, and is what
`LIBNODES_UV` still defaults to), and `/home/pi/.local/bin/uv` on the old Pi.

## The Pi 3: the guest catalogue, following van

`ssh pi`, 192.168.1.33, user `pi`: Raspbian 10 (buster, glibc 2.28), armv7l, 923 MB, a 15 GB
root with almost no room left and a 2.8 TB USB disk at `/ext/disk4`. Since 2026-12-04 it
serves its own `/Books` to the home LAN as the guest catalogue (§The guest catalogue), and
keeps that library following van.

- **Settings.** `/etc/default/libnodes` holds `LIBNODES_PASSWORD`, `LIBNODES_GUEST=true`,
  `LIBNODES_GUEST_CLEARANCE=100` (every book, classified or not), `LIBNODES_GUEST_PASSWORD`
  and `LIBNODES_PULL_INTERVAL=14400`. The unit is the Pi 3's own, installed since 2026-08:
  user `pi`, `MemoryMax=320M`, no `LIBNODES_CONCURRENCY`, no `LIBNODES_LOCAL_SERVICE`.
- **Its fleet is van alone** (`var/devices.yaml`), an upstream reached by its LAN name: `vanf`
  is pi5's 2.5 Gbps link, which the Pi 3 is not on. It pulls every four hours; a pull with
  nothing to bring compared the whole library in 12 s there (dry run, 2026-12-04), and the
  reindex after it takes about 97 s. With no `LIBNODES_LOCAL_SERVICE` a pull brings no
  catalogue: `lib.db` stays as it was, and each pull's log says so. Not wanted there — at
  clearance 100 what a guest sees does not depend on it — so a book added since is found by
  its filename only.
- **The tree** is `/ext/disk4/work/libnodes`, seen as `/home/pi/libnodes` through an fstab
  bind mount, because the root has no room for it. A bind mount holds the directory, not its
  name: recreate the source and the mount goes on showing the deleted one until
  `sudo umount /home/pi/libnodes && sudo mount /home/pi/libnodes`.
- **Python 3.14 from uv**, not from source: uv's prebuilt `cpython-3.14-linux-armv7-gnueabihf`
  in `/ext/disk4/opt/uv-python`, outside uv's default directory, so a venv names its
  interpreter. `pydantic-core` and `watchfiles` have armv7 wheels; httptools, markupsafe,
  pyyaml (without libyaml) and uvloop compile, 14 minutes, and their wheels are kept in
  `/ext/disk4/opt/uv-cache`. The suite passes there in 45 minutes.

Deploying, which carries that cache so a changed `requirements.txt` does not build on the
full root (`deploy.sh` splices `LIBNODES_UV` into the remote command unquoted). It makes a
venv only where none exists, from `.python-version`'s 3.12, so the Pi 3's 3.14 stays:

```bash
LIBNODES_HOST=pi LIBNODES_DEST=/home/pi/libnodes \
LIBNODES_UV="env UV_CACHE_DIR=/ext/disk4/opt/uv-cache /home/pi/.local/bin/uv" ./deploy/deploy.sh
```

## The service, already installed

`/etc/systemd/system/libnodes.service` is a copy of `deploy/libnodes.service`, enabled and
active. Editing the file in the tree changes nothing until it is copied over — that copy and
the `daemon-reload` after it are the one part of this that needs full root, so it belongs to
the machine's sysadmin, not to a deploy:

```bash
sudo cp deploy/libnodes.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now libnodes
```

`sudo systemctl restart libnodes` on its own needs no password (see §Restarting); everything
above does.

## `var/` is this host's, and it is live

`deploy.sh` excludes it deliberately, and on pi5 there is a second reason: the running
service holds `index.db`, `jobs.db`, `manifests.db` and `probe.json` **open**. A second
LibNodes started in this tree picks up `LIBNODES_STATE_DIR=<project>/var` by default and
then both processes write those files and both ssh the whole fleet. `var/shot-profile/` is
`tools/shot.py`'s chromium profile, holding its login cookie.

`var/devices.yaml` is the real fleet: 9 devices, hand-edited, hot-reloaded. It was brought
across from the old Pi once, by hand — and since pi5 now has a key there, from the pi5 side:

```bash
ssh pi 'cat ~/libnodes/var/devices.yaml' > ~/libnodes/var/devices.yaml
```

The index, jobs and manifests were not: they rebuild. A first start therefore shows
`PRESENT ON` blank everywhere until each device has been scanned once.

One thing in that file remembers the old host and is correct as it stands: `nexus10`'s
target is `/sdcard/koreader/cache/webbrowser/192.168.1.33` — a path **on the tablet**, where
the books already are; renaming it to `…/.32` would orphan them and force a full re-push.

## Outbound ssh from pi5

Every push and probe is `ssh` from pi5 to a node, so pi5's `~/.ssh/config` is part of the
deployment. It already carries `ControlMaster auto` / `ControlPersist 3600` — which
`libnodes/probe.py` and the rsync `-e ssh` rely on for connection reuse — and the six
port-2222 root entries for the termux and Kobo nodes. `thinkpad` (the `sync_mode: mirror`
node) has **no `~/.ssh/config` entry** and needs none: it is `192.168.1.3` in `/etc/hosts`,
and `devices.yaml` supplies its `user: tigran` and `port: 22` on the command line, which is
where every push and probe gets them anyway. It was off — no route — when this was checked
on 2026-08-19, so mirror behaviour could not be re-verified against it that day.

pi5's public key is installed on every registered node. Host keys are not pre-seeded, but
`StrictHostKeyChecking=accept-new` in `ssh_argv` handles the first connection.

## Looking at the UI on a host with no display

pi5 has no X and no Wayland session, so nobody sees the UI by opening a window here. Two ways
it gets seen:

- **From your own machine**, `http://pi5:8090/` over the LAN. This is the real thing, and the
  password applies.
- **`tools/shot.py`**, which drives the installed chromium (151.0.7922.137) headless over the
  DevTools protocol and writes a PNG — or answers a question about the rendered page. It
  runs the same here and on super (whose browser is google-chrome), and photographs
  `http://pi5:8090` from either:

```bash
uv run tools/shot.py /devices                              # writes shots/devices.png
uv run tools/shot.py /devices --show                       # ...and opens it on your screen
uv run tools/shot.py /library shots/lib.png --full --theme light
uv run tools/shot.py /devices - --eval \
    "getComputedStyle(document.querySelector('.trow')).gridTemplateColumns"
```

`--show` hands the PNG to ImageMagick's `display`, which only means anything inside an
X-forwarded session. Connect as `ssh -S none -4 -Y pi5`: `-Y` asks for forwarding (sshd here
allows it and `xauth` is installed, which is the part that silently breaks it when absent),
and **`-S none` is the load-bearing flag** — `~/.ssh/config` sets `ControlMaster auto` for
`Host *`, so without it the session rides a master opened without forwarding and you get no
`DISPLAY` and no explanation. Nothing outbound is affected: the connection reuse
`libnodes/probe.py` and rsync depend on is pi5 → node, not this.

The first argument is the **route**; the file is the second and is optional. `shot.py
devices.png` therefore photographs the route `/devices.png` — which the tool now refuses by
name, having once done it silently and exited 0.

Three things about it are measured rather than chosen. It passes a private
`--user-data-dir` (`var/shot-profile/`) because with Chromium's default profile the *same*
screenshot takes **25.7 s** instead of **0.7 s** — the time goes on failing GCM registration
against Google before the page will render. It waits for htmx to go quiet rather than for
the load event, because every page here finishes assembling itself over HTMX. And it drives
CDP rather than `chromium --headless --screenshot=…`, because the one-liner can neither carry
a login cookie nor report a computed style.

The password: `$LIBNODES_SHOT_PASSWORD`, or `~/.config/libnodes/shot-password` (mode 600,
on pi5 and on super alike), neither of which is in the tree. It logs in by filling the real
form once; `remember` is checked by default and `LIBNODES_SESSION_DAYS` is 30, so the
profile's cookie then serves for a month. With no password available it still runs and
photographs the login card.

## There is no reverse proxy, and that is the decision

**LibNodes is reachable on the LAN only**, at `http://pi5:8090/`. uvicorn binds
`0.0.0.0:8090`, the router does not forward that port, and no nginx vhost proxies it.

`deploy/libnodes.nginx` is in the tree but **is not installed** — it is the withdrawn
public vhost, kept so that reinstating one is an edit rather than a rediscovery. Its header
carries four things to check first, including the one that will bite: its no-SNI
`default_server` block is already live on pi5 under a different filename, and two default
servers on `:443` is a config error.

It was briefly public, at `https://proxyai.ddns.net/` behind nginx with a valid certificate
and an `allow <home-ip>; deny all;` rule, on 2026-08-17. That lasted about an hour and was
withdrawn the same evening. The reason is worth keeping, because the setup looked safe:

- **The allowlist was pinned to a rotating address.** `allow 78.147.193.57` was the house's
  public IP — and the whole reason this box runs DDNS is that the IP changes. When it does,
  the lockout is the harmless half; the other half is that whoever the ISP hands the address
  to next inherits the allow rule. A guard that silently transfers to a stranger is worse
  than no public door, in front of a panel that starts transfers, deletes job history,
  drives `rsync --delete` at the mirror node and prunes this host's own library on a Pull.
- **The name was found in 17 minutes.** A scanner fetched `/.git/config` from
  `proxyai.ddns.net` by name at 23:02, seventeen minutes after the vhost went live. 63
  distinct hostile source IPs were blocked across this host's vhosts that day.
- The upside was small: pi5 does the rsync and pi5 is on the LAN, so a remote push would
  genuinely have worked — but the device is normally in your hand when you want it synced.

`proxyai.ddns.net` now resolves to a host that answers nothing (see below). If LibNodes is
ever exposed again, note that **it only works at the URL root** — roughly 64 template URLs
are absolute (`hx-get="/jobs/dock"`), `asset()` emits `/static/…`, and `AuthMiddleware`
matches `scope["path"]` against exact strings in `OPEN_PATHS`. A sub-path such as
`/libnodes` is a feature (`LIBNODES_URL_PREFIX`), not an nginx setting. And `/jobs/stream`
would need `proxy_buffering off`: it is Server-Sent Events, and a buffering proxy makes the
sync dock appear to freeze mid-transfer.

`--host 0.0.0.0` in the unit is therefore load-bearing rather than lazy — it *is* the LAN
door. That also means the LAN is the whole attack surface, and `LIBNODES_PASSWORD` is the
only thing guarding it. See §Access.

### What else is on pi5's nginx

`ulib.ddns.net` on 443 proxies the urantia-library webapp on `127.0.0.1:8000`, with its own
Let's Encrypt cert, a per-IP rate limit on `/api/(login|register)`, and a public-IP
allowlist. A shared `listen 80` block 301s every name to https — though port 80 is not
forwarded either, so that redirect only ever runs for requests originating on the LAN.

`/etc/nginx/sites-available/no-sni-default` is a leftover of the brief public experiment
that was kept on purpose, and is not managed by this repo. A client connecting by IP sends
no SNI, so nginx falls back to the default server for the socket; without an explicit one
that is whichever `listen 443 ssl` block was parsed first, by filename ordering. It now
returns `444` — connection closed, nothing served — which is also where `proxyai.ddns.net`
lands. It still needs a certificate, because the handshake must complete before nginx can
discover there was no SNI.

Port 8080 is free on pi5 — the plain `/Books` file browser that occupied it on the old Pi
was not brought across.

## pi5 resource notes

- **`LIBNODES_CONCURRENCY=3`**, set in the unit. The code default is `1` and stays `1`: that
  is the right default for a host whose disk and NIC might share a bus, as the Pi 3's USB
  2.0 did. On pi5 the library is on PCIe NVMe and the NIC is separate, so the host is no
  longer the constraint; what is still shared is Wi-Fi airtime across the six wireless
  nodes, which is why it is 3 and not unbounded.
- A full reindex walks 24,621 entries (20,782 files, 248 GiB) in **0.61 s** on a single
  background thread — measured 2026-08-19 on the Gen2 NVMe, three consecutive runs at
  0.61/0.64/0.61 s. It was 1.0 s on the previous drive and ~29 s on the Pi 3. It is safe to
  run during a transfer.
- Expect ~65 MB RSS (67.4 MB measured, idle, index loaded, after four hours up).
  `MemoryMax=1G` in the unit is a leak-catcher, not a budget.
- The suite is **~730 tests in ~30 s** here (`uv run pytest`), and needs no network.
- Logs are capped at `LIBNODES_LOG_RETENTION` (200) files under `var/logs/`.

## Environment

Every setting is a `LIBNODES_`-prefixed environment variable or a line in `.env`. The unit
sets five of them (`LIBRARY_ROOT`, `STATE_DIR`, `CATALOG_DB`, `CONCURRENCY=3`,
`LOCAL_SERVICE`) and reads `LIBNODES_PASSWORD` from `/etc/default/libnodes`, where
`LIBNODES_PULL_INTERVAL` is commented out (§Pull); everything else runs at its default:

| Variable | Default | Notes |
|---|---|---|
| `LIBNODES_LIBRARY_ROOT` | `/Books` | the library root |
| `LIBNODES_STATE_DIR` | `<project>/var` | index, jobs, manifests, logs, devices.yaml, probe.json |
| `LIBNODES_CATALOG_DB` | `/Books/.data/db/lib.db` | read-only; optional |
| `LIBNODES_CONCURRENCY` | `1` | simultaneous rsyncs; the pi5 unit sets `3` |
| `LIBNODES_LOCAL_SERVICE` | *(empty)* | the systemd unit **on this host** paused while a Pull swaps `lib.db` in. Empty skips the catalog phase rather than overwriting a live WAL database under a running reader. The pi5 unit sets `urantia-library.service`, which pi5 no longer runs: a unit inactive or absent means a swap without a stop — see §Pull |
| `LIBNODES_PROBE_INTERVAL` | `10` | seconds between reachability sweeps |
| `LIBNODES_PROBE_BACKOFF_MAX` | `300` | ceiling on the per-device backoff — in effect, how long a recovery can go unnoticed when nobody has a Devices page open |
| `LIBNODES_PROBE_BACKOFF_WATCHED` | `30` | the same ceiling while a Devices page is polling |
| `LIBNODES_WATCH_WINDOW` | `150` | how long after the last Devices request the fleet still counts as watched — above 60s on purpose, since a backgrounded tab polls only once a minute |
| `LIBNODES_REINDEX_INTERVAL` | `1800` | seconds; `0` disables the periodic rebuild |
| `LIBNODES_PULL_INTERVAL` | `0` | seconds between the Pulls the service starts on its own, from every upstream node; `0` never. A pull queued, waiting or running holds the next one back, and an upstream that is not answering gets one deferred pull, which starts when it answers. The Pi 3 sets `14400`, in `/etc/default/libnodes`; pi5 sets none, and pulls by hand (§Pull) |
| `LIBNODES_PULL_MAX_DELETE` | `1000` | ceiling on what one Pull may prune from **this host's** library. Hitting it is rsync exit 25: nothing further is deleted and the job says to read the dry run. Negative removes the cap; `0` is rsync's own "delete nothing, but exit 25 if anything would have been" |
| `LIBNODES_LOG_RETENTION` | `200` | job logs kept on disk |
| `LIBNODES_PASSWORD` | *(empty)* | the shared login password; **empty means no login at all** |
| `LIBNODES_SESSION_DAYS` | `30` | how long "stay signed in" lasts |
| `LIBNODES_GUEST` | `false` | serve the read-only guest catalogue (`/books`, `/opds`) to whoever can reach the port. With no `LIBNODES_PASSWORD` the fleet pages then answer 403 — see §Access |
| `LIBNODES_GUEST_PASSWORD` | *(empty)* | asked of guests over HTTP Basic (any user name); empty asks nothing. Must differ from `LIBNODES_PASSWORD`, or the service refuses to start |
| `LIBNODES_GUEST_CLEARANCE` | `0` | the highest catalogue `clearance` a guest is shown and served. `100` shares every book, classified or not |

## Access

LibNodes binds `0.0.0.0`, so without a password every host on the LAN can start transfers,
abort them and delete history. Being LAN-only is not a substitute: the LAN is not a trust
boundary — it holds six of the fleet's own nodes, and anything that joins the Wi-Fi is on
it. With no reverse proxy in front, this password is the *only* guard.

**One is set.** `/etc/default/libnodes` exists, `root:root` `0600`, and the last start logged
no warning — which is how you check, since the warning below is the only signal. Setting one
from scratch:

```bash
sudo install -m 600 /dev/null /etc/default/libnodes
echo "LIBNODES_PASSWORD=your-password-here" | sudo tee /etc/default/libnodes >/dev/null
sudo systemctl restart libnodes
```

`libnodes.service` reads that file through `EnvironmentFile=-/etc/default/libnodes`. The
leading `-` makes it optional, so the unit still starts on a machine that has no such file.

**Do not put the password in `.env`.** That hazard is now hypothetical rather than routine —
nothing rsyncs over this tree any more — but it is one edit away from being live again, and
the failure is silent: `deploy.sh` syncs with `--delete` and does not
exclude it, so a `.env` written on pi5 is deleted by the next deploy and the lock silently
disappears. `/etc/default/libnodes` is outside `$DEST`, so rsync cannot reach it, and it
never enters git. Mode `600` keeps it away from any other user on the host.

With no password set the service still starts and serves normally, and logs

```
WARNING:  no LIBNODES_PASSWORD set - the UI is open to every host that can reach this port.
```

That warning is the only guard: `journalctl -u libnodes | grep LIBNODES_PASSWORD` after a
deploy is how you check the lock actually came back up.

Changing the password and restarting logs everybody out — the cookie is signed with a key
derived from the password, so old sessions stop verifying. There is nothing to clear.

### The guest catalogue

Off unless `LIBNODES_GUEST=true`, and pi5 does not set it. On, `/books`, `/opds` and
`/books/get/…` are served **without** the login, to GET and HEAD only; every other path
keeps the lock. It goes in `/etc/default/libnodes` beside the password, for the same reason
the password does:

```bash
echo "LIBNODES_GUEST=true" | sudo tee -a /etc/default/libnodes >/dev/null
sudo systemctl restart libnodes
```

What a guest can then reach is decided by three things, and it is worth knowing which:

- **Clearance.** Only books the catalogue rates at or below `LIBNODES_GUEST_CLEARANCE` are
  listed, found or served; a book with no catalogue row counts as 100. On pi5 (2026-12-03)
  that is 2,801 of 20,882 books at the default of 0. A book reclassified in urantia-library
  changes for guests at the next index rebuild — every `LIBNODES_REINDEX_INTERVAL`, and at
  the end of every Pull — not at once.
- **The guest password**, if one is set. It is sent on every request in what is, without
  TLS, clear text; it keeps a neighbour out, not an eavesdropper. It never opens `/login`.
- **The main password.** With guest on and `LIBNODES_PASSWORD` unset, the fleet pages
  answer 403 instead of opening, and the service logs

  ```
  WARNING:  LIBNODES_GUEST is on and no LIBNODES_PASSWORD is set - only the guest catalogue is served; ...
  ```

  Fail-open was a decision about a home LAN. A host that turns guest on has said strangers
  are expected, so there a lost password must not hand them the fleet.

A guest download is recorded nowhere: not in a manifest (nobody knows whose device it
was) and not in the job history. The requests are in the journal, as every request is.

## Pull, and the one privilege LibNodes needs

`sync_mode: upstream` (`var/devices.yaml`) makes a node a **pull source and never a push
target**. There is one: since 2026-11-30 van, over the 2.5 Gbps link (`host: vanf`), and
since 2026-12-22 the library itself (`ulib.ddns.net`), which admins upload to; until then
it was a mirror of the one on the VPS, `ulib.sigmaai.au`, which was the upstream before it
and is no more.
The upstream is ahead of pi5 rather than behind it. Every writing action — Push
Selected, Full Sync, Replicate, Adopt — refuses such a node at its route *and* in
`jobs.build_argv` itself, so a code path nobody remembered cannot compose one.

A Pull starts from the node's row, or on a timer where a host sets `LIBNODES_PULL_INTERVAL`
(`JobRunner.pull_due`): the same job, labelled `(scheduled pull · whole root)`, which
opens no dock card — nobody pressed anything — and is followed in the Jobs table. The Pi 3
sets it to four hours (§The Pi 3), the first round one interval after a start, and so
follows van's deletions as it follows its additions.

**pi5 pulls by hand, since 2026-12-22** (Tigran's ruling; every four hours from 2026-12-18
until then): Dry run first, and the Pull only when what it would delete is what was meant.
`LIBNODES_PULL_MAX_DELETE` could not be that guard, being asked of each pull alone: a
thousand files deleted on van, then ten, then a thousand more pass it at three pulls. Until
that Pull pi5 keeps what van has lost, and lacks what van has gained. A dry run lists no
more deletions than the cap either: over it, it ends in exit 25 and says how many more
there are, `(N skipped)`.

A book uploaded to van is on pi5 at its next Pull, title and all, and on a mirror at the
Replicate after that: a Replicate sends pi5's own tree and catalog, so one run before the
Pull finds nothing to send. **There is one database, van's `lib.db`**, and a Pull takes a
snapshot of it once the files have arrived, so the catalog is never older than the books it
came with. Until 2026-12-25 it took a second file instead, `catalog.db`, which a timer on
van made every 20 minutes without the readers: a Pull inside those minutes brought books
without their titles, and the Replicate after it sent every mirror that gap (29 books that
day, on super, where an `.inpx` is made from `lib.db`). Tigran's ruling: one database, and
it must match the books.

**Both jobs end by saying whether it does.** A Pull, after its reindex, and a Replicate,
after the catalog has gone, compare the catalog's `book_locations` with the library's files
(`LibraryIndex.catalog_gaps`): `✓ the catalog matches the books here · 20,921 files`, or
how many files have no entry and how many entries have no file, with the first few of each.
A mismatch leaves the job done — the books did arrive — and its banner and tab amber,
`SYNC COMPLETE · … · CHECK THE CATALOG`. What a pull holds back (`/Unsorted/`) and what the
index never walks (`Recommended/`) are not counted as missing.

An upstream serves the public, so what it sends is not trusted with this host's own:

- `config.PULL_BOUNDARY` is held back from every pull, and a device's `pull_excludes`
  replaces only the preference beside it (`/Unsorted/`): the app's checkout, half-written
  files, `/.data/db/` whole (the live database, which comes as a snapshot instead, its
  backups and a lock), the avatars, what readers sent, the GeoIP file;
- `--safe-links`: a link that is absolute or climbs out of the tree is not made;
- the index admits a link only if it leads into this library's vault, so a link to a file
  of this host's can be neither browsed nor pushed (`library._walk`);
- the catalog lands beside ours and replaces it only if it is sound and has `books`
  (`jobs.check_catalog`); refused, ours stays and the job says why. It is the upstream's
  whole database, so **van's accounts are in pi5's `lib.db`, and in every mirror's after a
  Replicate**, each 0600: until 2026-12-25 one that held an account was refused.

One field of an upstream's entry, a path under its target:

- `pull_lock: .data/db/replica.lock` — a file the far end's rsync runs under
  (`flock -s -w 900`): a writer there that holds it is waited for. van's refresh job did,
  until 2026-12-22; nobody does now, and **the line and the file stay all the same**. A
  file that is not there fails the pull, and it is not there when van's `/Books` is not
  mounted (`nofail`): without it such a pull finds an empty library and deletes this one,
  `LIBNODES_PULL_MAX_DELETE` files at each round.

And one of a mirror's: `send_catalog: false` keeps that mirror's own `lib.db` — files only
— for the host where the library is developed.

A Pull runs a preflight and six phases, and only the middle ones need anything special:

0. preflight — `systemctl is-active urantia-library.service`, and if it is running the
   no-op `systemctl --no-ask-password start` that travels the same polkit path as `stop`.
   Refused, and the pull fails before a byte moves;
1. the library — `rsync` from the upstream into `/Books`, both services still running.
   This phase **deletes**: an upstream is the source of truth, so a book it has dropped is
   pruned here, blob and cover with it. The excludes are outside the prune (rsync never
   deletes what an `--exclude` matched), `--max-delete=$LIBNODES_PULL_MAX_DELETE` refuses a
   runaway — which is what a half-mounted upstream looks like — and the **Dry run lists
   every deletion** under the same cap;
2. snapshot the upstream's catalog **while it keeps serving**, via
   `python3 -c 'sqlite3 … .backup …'` over ssh. `Connection.backup` reads a live WAL
   database without blocking its writer, which is why **production is never stopped**
   (measured against sigmaai.au's live catalog: 82 tables, 7,224 pages, 1.07 s; van's
   30.6 MB in 0.07 s). The snapshot is written under the home of the user the pull logs in
   as, `~/.cache/libnodes/pull-snapshot.<this host>.db`, mode 0600: the database's own
   directory on van is `ulib`'s, which that user may read and not write. So an upstream
   needs `python3`, and a login that can read its `lib.db` — on van, `tigran` in group
   `ulib` — and nothing installed;
3. `systemctl stop urantia-library.service` — **on pi5 only**, and only if it is running
   at that moment (asked again: hours may have passed). A stopped unit is swapped under
   without a quiet window and left stopped;
4. fetch the snapshot as `/Books/.data/db/lib.db.pull-incoming`, check it (sound,
   `books`), and only then drop it in as `lib.db`, stale `-wal`/`-shm` removed first;
5. `systemctl start` again, in a `finally`, if phase 3 stopped it. Abort cannot interrupt
   the `systemctl` calls: a killed `stop` client does not cancel the stop;
6. remove the snapshot from the upstream, on a failure too.

So a site of pi5's own would be down for the seconds phases 3-5 take, and the upstream
never is. pi5 serves no site since 2026-11-29: the unit is inactive, and the swap is made
without a stop.

### The polkit rule — install this, or the catalog phase cannot run

`libnodes.service` sets `NoNewPrivileges=yes`, which makes `sudo`'s setuid bit inert: it
refuses outright, with a different message from the "password required" one people expect,
and **no sudoers rule fixes that**. The privilege comes from polkit instead, so the unit
keeps every constraint it has. Install the copy that ships in this directory:

```bash
sudo install -m 0644 -o root -g root \
    deploy/50-libnodes-urantia.rules /etc/polkit-1/rules.d/
```

polkit rescans `rules.d` on its own, but a JS syntax error is logged to the journal and
the rule silently ignored, so verify rather than assume:

```bash
systemctl is-active urantia-library.service                       # expect: active
systemctl --no-ask-password start urantia-library.service && echo AUTHORISED
```

Starting an already-active unit is a no-op and travels the exact path `stop` will, so that
is a probe, not a change. `Interactive authentication required` means the rule did not
take. Neither `pkcheck` form works as a probe here, and both were tried: with `--detail` it
is refused to untrusted callers outright (`Only trusted callers … can use
CheckAuthorization() and pass details`), and without it `action.lookup("unit")` is
undefined, so a unit-scoped rule never matches and it reports "not authorised" whether or
not the rule is installed.

Until the rule is in place a Pull fails at its preflight, before transferring anything,
with a message naming this file — rather than moving the whole library and only then
finding it cannot stop the service.

### `var/service-hold.json`

Written immediately before phase 3 and unlinked after phase 5. It exists for the one case
a `finally` cannot cover: this process going away *inside* the quiet window, which
`sudo systemctl restart libnodes` does in about a second. `JobRunner.start()` reads it,
starts the unit named in it, and unlinks it, before accepting any work. Same shape as
`var/probe.json` — a file that only matters across an unclean exit.
