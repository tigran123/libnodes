# TODO

The working list. `README.md` §Status is the user-facing summary of what works; this file is
what is left, with pointers into the code. Keep the two from contradicting each other.

## Unbuilt features

- [ ] **Device configuration drawer.** There is no per-device edit and no route to hang
      one on: `/device/new` was a stub page saying "stage 2", and it went with the button
      that linked it — a control that cannot do the thing it names is worse than no
      control. `devices.yaml` is hand-edited today. This is the first code that would
      *write* that file, so it needs validate-then-atomic-rename rather than an in-place
      write — and note that the inotify watcher will fire on our own save, so the reload
      path must tolerate seeing its own write come back.

- [ ] **Presets.** Saved selections that can be re-pushed in one action. The stub page
      and its nav item were removed — they had said "planned for stage 2" in the rail for
      long enough without ever saying anything else — so this now needs a route and a view
      as well as the feature.

- [ ] **Wake-on-LAN.** Needs a `mac:` field on `Device` (`libnodes/models.py`) and a row
      action next to the existing ones. It pairs with the *sleeping* state the probe already
      computes from `sleeping_window` — a device that answered recently but not now is
      exactly the one worth waking.

- [ ] **Keys page.** The informational stub is gone; what it said about `~/.ssh` and
      `BatchMode=yes` now sits at the foot of `/settings`. The real feature is still
      wanted: list the identities in the service user's `~/.ssh` and offer a per-device
      "test key" that runs the existing `probe.ssh_argv` and reports
      the exit status — the machinery is already there, only the view is missing.

- [ ] **A portable LibNodes: the guest catalogue on an Android device with the library on
      its card.** The catalogue itself is built (`routes/guest.py`, README §A book for a
      device nobody registered) and runs under Termux: on the Tab S4 it indexed the card's
      plain tree in 30 s and served a 536 MB book over the LAN at 27 MB/s, checksum intact
      (2026-12-03; Starlette's 64 KiB send chunk against 1 MiB made no difference, so it
      stays). It is installed on the Tab S4 and the Note 10+ and started by hand there
      (`deploy/android/`: the `libnodes` command, the recipe, `push.sh`), over the LAN and
      over the Tab S4's own hotspot. What is left, and each needs deciding before it is
      built:
      - *Titles and clearance on a plain tree.* The catalogue join is on the blob id, which
        a file that is no link does not have, so a device's own tree has no titles and
        every book is `UNCLEARED`: nothing shows below `LIBNODES_GUEST_CLEARANCE=100`.
        Intended: pi5 leaves a sidecar (path → blob, title, author, clearance) on the
        device after a push, and that device's `_enrich` joins it on path. It touches the
        push, a scan's extras and prune.
      - *A reindex is a restart there.* No walk on a timer (62 s on the Note 10+, each
        stat a 1.3 ms round trip through Android 12's storage layer; 30 s on the Tab S4),
        and with no fleet password there is no Rescan to press: `libnodes reindex` clears
        the index and starts again, a minute of "still being indexed". A way to ask the
        running server would keep the old index serving meanwhile.
      - *A fresh state directory seeds `devices.yaml` with four example hosts, and the
        probe starts asking for them.* Harmless at home (none resolves; one is a private
        address); wrong on a hotspot. The Android launcher writes `devices: []` first; a
        guest-only host should not need telling.
      - *Unmeasured on the Note 10+:* its hotspot (Android 12 picks its own subnet; the
        Tab S4's is `192.168.43.1`), and whether Android 12's limit on an app's child
        processes ever ends a server left running for days.
      - *Whether it also pushes.* Two hosts pushing to one device is unguarded today
        (CLAUDE.md §Gotchas), and a portable one must never prune. Its own `*.sdr/`
        folders are in no index, but rsync meets them inside any folder it sends: a push
        from a reader's tree needs `*.sdr/` in the target's `excludes`.
      - The suite's fake Kobo is `127.0.0.1:2222`, where Termux runs its own sshd: one test
        (`test_a_deferred_job_starts_when_its_device_answers`) fails there for that reason.

- [x] **Orphan blobs after a pull.** *(Done 2026-09-19.)* This asked for a read-only
      report on the grounds that "a pull that could remove local files is a different and
      much more dangerous thing than the one that exists" — and the answer turned out to
      be that the dangerous thing was the right one. A pull now carries `--delete`, bounded
      by the excludes (which rsync protects from deletion for free), by
      `LIBNODES_PULL_MAX_DELETE` and by the Dry run. The orphan blob goes with the symlink
      that stopped referencing it, in the same pass, so there is nothing left to report on.
      What prompted it: a book replaced upstream on 2026-09-19 left both editions here.

- [x] **Top-level non-CAS files are overwritten by a pull without notice.**
      *(Decided 2026-09-19.)* `/Books/CLAUDE.md` and its siblings are ordinary files, not
      links, so the upstream's copies replace this host's — and now that a pull prunes, a
      top-level file the upstream does *not* have is removed rather than merely overwritten.
      That is correct and stays: pi5 is strictly downstream, nothing but a pull writes
      `/Books` here, so a local-only file there is stale by the same definition every
      pruned symlink is. Not added to `config.PULL_EXCLUDES` — an exclude would make them
      the one part of the tree that silently stops replicating. *Revisited 2026-11-30:*
      on the upstream since then they are tigran's own links into the app's checkout,
      which a pull excludes, so they are in `config.PULL_BOUNDARY` with `.claude/`.

- [x] **A mirror's prune does not retract its manifest rows.** *(Done.)* `JobRunner._debit`
      retracts what any non-dry-run job pruned, at either end.

## Engineering hygiene

- [x] **`Scanner` and `JobRunner` deregister a subprocess while being cancelled.** *(Done
      2026-09-29.)* Both deregister only an exited child now, as the probe does; pinned by
      `test_scan_adopt.py::test_stopping_the_scanner_reaps_a_listing_still_running`.

- [x] **Add ruff.** *(Done 2026-09-29, lint only.)* `ruff.toml` selects pyflakes and
      bugbear; `tests/test_lint.py` runs it, so `uv run pytest` is the gate. The formatter
      is deliberately not adopted: it would rewrite 31 of 50 files against a hand layout.

- [ ] **Add CI.** There is no `.github/`. The suite needs no network and runs in ~30 s on
      pi5 (~730 tests, 2026-09-29), so a workflow that does
      `uv pip sync requirements-dev.txt && pytest` costs almost nothing and would catch the
      class of break that only shows up on a clean checkout. Worth more now that dev happens
      on the deployment host: nothing else exercises a clean tree.

- [x] **Resolve the dead schema fields.** *(Done 2026-09-29.)* `formats`, `rsync_flags`,
      `wol_mac`, `keep_free` and per-device `probe_interval` are gone; a file that still uses
      one is named in the Devices chip while the last good config keeps serving.

- [x] **Re-home the docs on pi5 as the dev host.** *(done 2026-08-19.)* Development moved
      onto pi5, so `deploy.sh` is no longer the loop — edit, `sudo systemctl restart
      libnodes`, look. `deploy.sh` was kept, for pushing to some *other* host, and given a
      guard that refuses to run when its target is this tree; the alternative was deleting it
      and losing the first-deploy and health-poll logic. `tools/shot.py` was added because
      this host has no display, and the drive figures were re-measured on the new Gen2 NVMe.

- [x] **`deploy/README.md` is out of date about the Pi bind mount.** *(done 2026-08-17, by
      the pi5 migration.)* All three copies of the stale claim are gone: the opening section
      of `deploy/README.md`, the note at the top of `deploy/libnodes.service`, and the
      `/etc/fstab` advice in `deploy.sh`'s error message. There is no bind mount on pi5 —
      `/home/tigran/libnodes` is plain NVMe — so the writability probe is now the only guard,
      as intended, and it `mkdir -p`s the destination so a first deploy to a new host works.
