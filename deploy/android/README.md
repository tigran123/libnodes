# LibNodes on an Android device

The guest catalogue (`README.md` §A book for a device nobody registered) served from a
phone or tablet, over the library on its own card: a browser or KOReader on the same
Wi-Fi, or on the device's own hotspot, gets any book. Runs under [Termux]. Three devices
carry it: a Galaxy Tab S4 LTE (`s4l`, Android 10) and a Note 10+ (`note10`, Android 12, a
1 TB card: 20,581 files, 239 GiB) since 2026-12-03, and a Tab S4 Wi-Fi (`s4w`, Android 10:
25,355 files, 239 GiB) since 2026-12-04.

[Termux]: https://termux.dev

## Using it

In Termux on the device:

```bash
libnodes start      # serve; prints the addresses to give a reader
libnodes status     # is it up, how much it holds, the addresses now
libnodes stop
libnodes reindex    # after books were added to the card or removed from it
libnodes log        # follow the server's log
```

`start` takes Termux's wake lock, without which Android suspends Termux soon after the
screen goes dark; `stop` leaves it held, because an `sshd` running there needs the same
lock (`termux-wake-unlock`, or the Termux notification, releases it). Nothing starts at
boot. Leave Termux itself running: once it is exited, Android is free to end what it
started.

`status` asks the device for its addresses each time, so run it again after switching
the hotspot on: the server is bound to every address and answers on the new one without a
restart. The Tab S4 LTE's hotspot is `192.168.43.1`. In KOReader each address is its own
catalogue entry (`http://<address>:8090/opds`, with *Use server filenames* ticked).

## What it is, and is not

- **The catalogue only.** No `LIBNODES_PASSWORD` is set, and with guest on that closes
  the fleet pages (403) rather than opening them (`deploy/README.md` §Access). A device
  that should also manage a fleet needs the password, and a decision nobody has made:
  two hosts pushing to one device is unguarded.
- **Every book or none.** Clearance and titles come from urantia-library's catalogue,
  joined on a book's blob id. A card holds plain files, which have neither, so every
  book counts as unclassified: the settings file says `LIBNODES_GUEST_CLEARANCE=100`, or
  the page would be empty. Open work, `TODO.md`.
- **Open to every network the device is on while it runs.** A café's Wi-Fi as much as
  the hotspot. `LIBNODES_GUEST_PASSWORD` in the settings file asks readers for a password
  (KOReader's catalogue dialog has the field; a browser prompts); otherwise, `stop` it.
- **Indexed when asked.** No walk on a timer: 62 s on the Note 10+, 30 and 34 s on the
  Tab S4s, every stat a round trip through Android's storage layer. A book copied to the
  card is not offered until `libnodes reindex`. KOReader's `*.sdr/` folders are never
  indexed (68 on the Note 10+'s card).

## Setting a device up

Once per device. `pkg install python rsync curl openssh`, with `sshd` running so that the
workstation can reach it.

1. **The compiled dependencies.** PyPI has an Android wheel for none of the six (asked
   2026-12-03), so they are built once and kept in `~/libnodes-wheels`. Built on the
   Note 10+ in 20 minutes (`pkg install rust` first) and copied unchanged to both Tab S4s:
   they fit any arm64 Termux with the same Python minor version, 3.14 here. A Termux
   upgrade to another minor means building again.

   ```bash
   export ANDROID_API_LEVEL=24 CARGO_BUILD_JOBS=4
   python -m venv ~/wheel-build && mkdir -p ~/libnodes-wheels
   for p in httptools==0.8.0 pyyaml==6.0.3 markupsafe==3.0.3 \
            pydantic-core==2.46.4 watchfiles==1.2.0 uvloop==0.22.1; do
       ~/wheel-build/bin/pip wheel --no-deps -w ~/libnodes-wheels "$p"
   done
   ```

   The versions are `requirements.txt`'s. When it moves one of these six, build that one
   again.

2. **The tree**, from the workstation: `deploy/android/push.sh <ssh host>` makes the
   device's `~/libnodes` this tree.

3. **The environment and the command**, on the device:

   ```bash
   cd ~/libnodes
   python -m venv .venv
   .venv/bin/pip install --find-links ~/libnodes-wheels -r requirements.txt
   ln -sf ~/libnodes/deploy/android/libnodes $PREFIX/bin/libnodes
   ```

4. **The settings**, `~/.config/libnodes/env`: `KEY=value` lines, any `LIBNODES_`
   variable of `deploy/README.md`'s table. Only the first has no default.

   ```bash
   LIBNODES_LIBRARY_ROOT=$HOME/sd/Books
   LIBNODES_GUEST_CLEARANCE=100
   ```

   The launcher adds what a device needs and a server does not (`deploy/android/libnodes`
   says why at each): state in `~/.local/state/libnodes`, an empty fleet, no reindex
   timer, and port 8090, which `LIBNODES_PORT` there changes.

`libnodes start`. The first start walks the library and says so.

## Updating

`deploy/android/push.sh <ssh host>` again: it copies the tree and restarts the catalogue
if it was running. The environment needs step 3's `pip install` again only when
`requirements.txt` changed.
