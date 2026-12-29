# frakpanel

Turn a [Corsair Xeneon Edge](https://www.corsair.com/us/en/p/monitors/cc-9011306-ww/xeneon-edge-14-5-lcd-touchscreen-cc-9011306-ww)
(the 14.5" 2560x720 touch strip) into a shared control surface for several
computers, without iCUE.

The panel stays plugged into one small always-on machine (the **panel host**;
ours is an Intel NUC). That machine runs a kiosk browser on the panel and
nothing else of interest. Every other computer on the desk serves its own
**[tiles](TILES.md)**: ordinary web pages, sized for one third of the panel,
that show whatever that computer knows and take taps.

```
+---------------------- Xeneon Edge, 2560x720 ----------------------+
|                    |                    |                    | 12 |
|       slot 0       |       slot 1       |       slot 2       | :0 |
|      812x720       |      812x720       |      812x720       | 7  |
|                    |                    |                    |    |
|  a page from the   |  a page from the   |  a page served on  | co |
|  personal laptop   |  work laptop       |  the panel host    | lu |
|                    |                    |                    | mn |
+--------------------------------------------------------------------+
```

- **The host owns the hardware; the meaning stays where the state is.** The
  host is told which URL goes in which slot. It never knows what a button
  means.
- **Touch needs no protocol.** A tap lands in whichever page is under the
  finger, and that page calls back to its own server.
- **Laptops dial out.** A laptop's tile binds `127.0.0.1` and reaches the
  panel through an outbound relay connection, so nothing on the laptop is
  exposed and inbound firewalls and VPNs don't matter. Server-sent events,
  streaming and WebSockets pass through.
- **A control column the tiles can't cover**: clock, connected laptops,
  the charge of a Bluetooth keyboard and mouse (Windows), reload, a tile picker (tap to choose what goes in each slot), and unpin.
- **Python standard library only.** No packages on the host or the laptops.

Not affiliated with or endorsed by Corsair. "Xeneon" is their trademark.

## What's here

| File | Runs on | What |
|---|---|---|
| `edged.py` | panel host | The daemon: shell page and layout API on HTTP 7781, the relay server on TCP 7782, and supervision of the kiosk browser. Its docstring is the API reference. |
| `kiosk_win.py`, `kiosk_linux.py` | panel host | The platform part of `edged`: launching Chrome and keeping its window on top. |
| `batteries.py` | panel host | Charge of the keyboard and mouse paired to the host, for the column (Windows; nothing shown elsewhere). |
| `edgerelay.py` | both | The relay. `edged` imports the server half; a laptop runs it as a client. Its docstring is the protocol reference. |
| `install-windows.ps1`, `install-linux.sh` | panel host | Install into a per-user folder and start it at logon (Scheduled Task / systemd user unit). |
| `launcher.py`, `updater.py` | panel host | What the installed copy runs: the launcher keeps `edged` running and rolls back a bad update; the updater (opt-in) fetches new releases. |
| `edge-shot.ps1`, `edge-shot.sh` | panel host | Screenshot the panel, for checking it over ssh. |
| `examples/demo_tile.py` | laptop | A complete working tile: a page, an SSE stream, and a timed tap round trip. |
| `examples/self_hosted_tile.py` | laptop or host | A tile that polls a self-hosted HTTP API server-side and renders its data. |
| `examples/uebersicht/` | Mac | Optional [Übersicht](https://tracesof.net/uebersicht/) widgets: `edge-tile-preview.jsx` previews a tile at slot size on the desktop; `frakpanel-tiles.jsx` shows 1-4 tiles from a hub, picked and sized from a ⚙ panel, view only (for clicks, use `desk_tiles.swift`). |
| [`TILES.md`](TILES.md) | | **How to build a tile.** Written so it can be handed, with `edgerelay.py` and `demo_tile.py`, to someone (or a coding agent) on another machine. |
| [`docs/hardware-notes.md`](docs/hardware-notes.md) | | What the Edge is on the wire, panel settings over DDC, and why the panel isn't plugged into a Mac. |

## Quick start

**Try it with no panel**, on any machine with Python 3.9+:

```
python3 edged.py --no-browser &                 # HTTP + relay only
python3 examples/demo_tile.py &                 # a tile on 127.0.0.1:8790
python3 edgerelay.py --host 127.0.0.1 --name demo --target 127.0.0.1:8790 --title "Demo" &
curl -XPOST http://127.0.0.1:7781/slot -d '{"slot":0,"url":"relay://demo/"}'
open http://127.0.0.1:7781/                     # the shell, in a 2560x720 window for the real look
```

**Virtual Edge on macOS**: instead of `edged.py --no-browser` and `open`, run

```
python3 virtual_edge.py                         # edged (no kiosk) + a resizable Edge window
```

or, for an app in Spotlight and the Dock that keeps itself up to date,
`sh install-virtual-edge.sh` (same arguments; "Releases and updates").

It starts edged without the kiosk and opens a Google Chrome app window on
`/virtual`: the 2560x720 shell scaled to fit, keeping its aspect, so resize
the window freely. Mouse clicks and drags act as touches (taps, the picker's
swipe-to-delete). `--size 1920x540` sets the starting window, `--no-edged`
attaches to an edged already running, `--port` picks its port. Without
Chrome it opens the page in the default browser. Ctrl-C or closing the
window stops edged. Start the demo tile and relay as above to fill a slot.

**Remote virtual Edge** (a laptop showing its own layout from the panel
host's edged, e.g. a personal laptop over Tailscale or a work laptop on the
home LAN): point `--hub` at the panel host and no local edged is started:

```
python3 virtual_edge.py --hub http://nuc.local:7781 --display work
```

Each display keeps its own three slots on the one hub: `panel` is the
physical Edge (the default for every API call without a display, and still
stored in `edge_layout.json`, so an existing setup is unchanged), and each
virtual Edge window has its own id (`--display`, default this machine's
hostname), stored in `edge_layouts/<id>.json`. Picking a tile on one display
never changes another; every display's picker offers the same tiles. For
curl and MCP, add `?display=<id>` to `/layout`, `/slot`, `/tiles` (or a
`"display"` body field), `display` to `get_layout`/`set_slot`; `GET
/displays` and MCP `list_displays` list them. The laptop only needs to reach
port 7781 on the hub's address (LAN IP, `.local` name or Tailscale name, no
special code for either) plus each tile's own port: edged hands a remote
window relay tiles and host-local tiles (`http://127.0.0.1:<port>/` or
`localhost`) as `http://<the hub name it used>:<port>/`, so the window's
browser talks to the tile directly, streams and absolute paths included.
Relay ports (7790 and up) listen on the LAN for this (`EDGE_RELAY_BIND=127.0.0.1`
keeps them local); a host-local tile shows in remote windows only if it
listens on the LAN itself, and the hub's firewall must allow those ports.
One relay tile can show on the panel and any number of windows at once. Laptops that
also serve tiles still dial 7782 with `edgerelay.py`. There is no auth (see
Security): anyone who can reach 7781 can change any display.

**Desk tiles on macOS** (`desk_tiles.swift`): 1-4 tiles from a hub pinned to
the desktop in the top-right corner, scaled (30-80% of a slot) and
clickable, on every Space and ignored by tiling window managers such as
AeroSpace. A ▦ menu bar item picks the size, how many tiles, the tile in
each slot and the hub. Needs the Xcode command line tools:

```
swiftc -O desk_tiles.swift -o desk_tiles
./desk_tiles --hub http://nuc.local:7781      # the hub is remembered after
```

To install it as an app that starts at login (also on a Mac without a
clone of this repo):

```
curl -fsSL https://raw.githubusercontent.com/codefrak-oss/frakpanel/main/install-desk-tiles.sh | sh -s -- --hub http://nuc.local:7781
```

It builds `~/Applications/Frakpanel Desk Tiles.app` and a LaunchAgent; run
it again to update. The app bundle matters: a bare binary started by
launchd gets no Local Network permission, so it can't reach the hub,
while one started from a terminal borrows the terminal's.

**On the panel host** (the Edge plugged in as a display at 2560x720, scale
100%, with Google Chrome installed), download the latest
[release](https://github.com/codefrak-oss/frakpanel/releases), unzip it, and
run the installer from the unzipped folder:

```
powershell -ExecutionPolicy Bypass -File install-windows.ps1     # Windows: frakpanel-<ver>-windows-x64.zip
./install-linux.sh --system && ./install-linux.sh                # Linux (X11): frakpanel-<ver>.zip, Python 3.9+
```

On Windows, run it from an elevated PowerShell as the user who stays logged in
at the panel: elevation lets it add the one firewall rule frakpanel needs
(inbound 7781/7782). Without it, Windows asks on the panel's desktop, behind
the kiosk, and an unanswered prompt becomes a block rule. The Windows zip
brings its own Python, so nothing else needs installing. Either
installer also works from a git checkout (on Windows, `pythonw.exe` must then
be on PATH). The install lands in `%LOCALAPPDATA%\frakpanel` or
`~/.local/share/frakpanel`, and the panel shows three clocks and the column.

**On each laptop**, copy over `edgerelay.py` (the only file a laptop needs)
and point it at a local web server:

```
python3 edgerelay.py --host <panel-host> --name air-demo --target 127.0.0.1:8790 --title "Demo"
```

Then open the picker on the panel (the column's `tiles` button) and tap the
tile into a slot, or do the same from anywhere on the LAN:

```
curl -XPOST http://<panel-host>:7781/slot -d '{"slot":0,"url":"relay://air-demo/"}'
curl http://<panel-host>:7781/layout      # what is in each slot
curl http://<panel-host>:7781/tiles       # what the picker offers
```

[`TILES.md`](TILES.md) has the tile contract, previewing, and keeping a tile
running with launchd, and how an MCP client registers a URL tile through
edged's unauthenticated MCP server at `http://<panel-host>:7781/mcp`.

## How it works

`edged` serves a **shell page** and keeps a Chrome `--kiosk` window showing it
on the panel. The shell is three iframes and the column. It polls
`GET /layout` every 2 s and rebuilds a slot only when that slot's URL changes.

A slot's URL is one of:

| URL | Meaning |
|---|---|
| `""` | The host's own clock (`/home`). |
| `http://...` | Any page the panel host can reach directly: a tile served on the host itself, Grafana, Home Assistant, Jellyfin. |
| `relay://<name>/<path>` | A laptop connected through `edgerelay.py` under that name. While the laptop is away the slot shows the clock with "waiting for \<name\>", not an error page. |

**The relay.** A laptop opens one control connection to the host on 7782 and
says `hello` with a name and a title. The host gives that name its own
`127.0.0.1`-only port. When the kiosk browser connects to that port, the host
asks the laptop to dial a fresh stream connection and splices the two sockets
together, bytes untouched. Because each name is its own origin on the host,
pages can use absolute paths. The browser and `edged` are on the same machine,
so the relay adds an in-process byte copy to the normal LAN round trip and no
extra hop.

**The picker** lists the clock, the host's own fixed entries, and every relay
name seen since `edged` started (greyed while away). Tiles announce
themselves through their relay title; nothing is registered by hand. To add
fixed entries, copy `local_tiles.example.json` to `local_tiles.json` beside
`edged.py` and restart it. Swipe right on a card to reveal `delete`, then
confirm yes or no: that works on tiles registered over MCP (removed from
`mcp_tiles.json`) and on away relay entries (forgotten until that laptop
reconnects). The clock, `local_tiles.json` entries and connected relays
cannot be deleted; edit the file to drop a fixed entry. A slot showing a
deleted tile keeps it until you pick another.

**Staying on top.** On Windows, touching the panel pops the taskbar up over
the kiosk, and pop-ups can cover it. `edged` keeps the kiosk pinned topmost
and re-checks four times a second. `POST /release` (the column's `unpin`)
lets other windows come forward, and re-pins itself after 5 minutes, because
once unpinned another window can cover the very button that would re-pin.

**Showing the desktop.** The column's `desktop` button (`POST /kiosk/stop`)
closes the kiosk browser outright, so the panel shows the plain desktop, and
`edged` holds off relaunching it. The shell page and its column close with the
browser, so the panel cannot bring itself back: the confirmation asks when the
kiosk should return (15 minutes, 1 hour, or until you bring it back; the API
takes `{"seconds": N}`). To end it early, or after "until I bring it back",
`curl -X POST http://<panel-host>:7781/kiosk/start` from another machine, or
restart `edged`. `GET /layout` reports `"kiosk": "running" | "stopped"` and
`"restart_in"`.

### Fixed slots

The panel is always three equal slots beside the column. One source per slot,
and nothing spans. This is deliberate:

- Every page is built for one size (812x720 CSS px), the only size it ever
  has to support.
- Choosing what shows is one slot index, with no layout state beyond "which
  URL is in slot i".
- A source that wants more room takes two slots with two pages, which usually
  beats one stretched page.
- It can be loosened later without breaking existing tiles; the reverse isn't
  true.

### Configuration

| What | Where |
|---|---|
| HTTP port (7781) | `EDGED_PORT` |
| Relay port (7782) | `EDGE_RELAY_PORT`, set the same on host and laptops |
| Panel host for the relay client | `--host` or `FRAKPANEL_HOST` |
| Fixed picker entries | `local_tiles.json` |
| Which output is the panel (Linux) | found by its 2560x720 mode in `xrandr`, or `EDGE_POSITION="x,y"` |
| Updates | `update.json` in the data folder (below) |
| State | `edge_layout.json`, `edge_relays.json`, `edged.log`, `launcher.log`, in the install's `data` folder (`%LOCALAPPDATA%\frakpanel\data`, `~/.local/share/frakpanel/data`); beside the scripts when run from a checkout |
| Fixed picker entries, installed | `local_tiles.json` goes in that `data` folder too |

### Releases and updates

Releases are [GitHub Releases](https://github.com/codefrak-oss/frakpanel/releases),
built by `.github/workflows/release.yml`:

- **beta**: every push to `main` publishes `v<VERSION>-beta.<n>` as a
  prerelease.
- **stable**: pushing the tag `v<VERSION>` publishes that version. Bump
  `VERSION` straight after; until then, betas fail on purpose.

**Promoting a beta to stable.** A stable release is rebuilt from the tagged
commit, so tag the commit of a beta that has already run well (on the
beta-channel panel, say a day of normal use with no rollback in
`launcher.log`):

```
git tag v0.1.0 <commit of the good beta>   # VERSION must read 0.1.0
git push origin v0.1.0                     # CI publishes frakpanel 0.1.0
echo 0.2.0 > VERSION                       # next planned stable; commit and push
```

Until that `VERSION` bump lands, pushes to `main` fail the release job on
purpose. Stable-channel installs pick the new release up within the hour.

An installed copy updates itself only if you opt in. Create `update.json` in
the data folder:

```
{"channel": "stable"}      or      {"channel": "beta"}
```

It checks every 15 seconds on beta and hourly on stable (`"check_seconds"`),
installs a newer release beside the current one, and restarts into it, so a
beta reaches the panel within about 15 seconds of CI publishing it. The
frequent checks are conditional requests that GitHub answers with an empty
304 while nothing has changed, which doesn't count against the rate limit of
an authenticated request. Without a `"github_token"`, GitHub allows only 60
API calls an hour per IP, so checks slow to one every 2 minutes. If the new version keeps dying within its
first two minutes, the launcher rolls back to the previous one and the updater
skips that release. `curl http://<panel-host>:7781/version` shows the running
version, the channel, and the last check. The kiosk browser is untouched by
an update.

**The virtual Edge app** (`install-virtual-edge.sh`, macOS) installs the
newest release on its channel (`--channel beta`, the default, or `stable`)
into `~/Library/Application Support/frakpanel-virtual` and checks for a newer
one at every launch. Without `--hub` it runs its edged through `launcher.py`,
so it also updates while open, like a panel; with `--hub` the page comes from
the hub's edged anyway. `--dev` builds the app around your checkout instead,
which never updates.

On Windows every version runs on the install's one `runtime\pythonw.exe`, so
the firewall rule never changes. That also means an update never changes
Python: when a release moves to a newer Python (`PY_EMBED` in the workflow),
rerun its installer to bring `runtime\` up to date.

## Security

**There is no authentication.** Anything that can reach port 7781 can put any
web page on the panel, and anything that can reach 7782 and says `hello` with
a name gets that name's tile. Run it on a LAN you trust and don't expose
either port beyond it. Don't put a tile on the panel that shouldn't be
readable by whoever is at the desk.

Tiles are loaded over plain http, so they get no secure context (no clipboard
API, no service workers).

## Platform notes

**Windows** is where this runs day to day (Windows 11, Intel NUC). Windows
handles the Edge's touch digitizer natively, with no driver or calibration.

- **RDP steals the panel.** Windows has one interactive session. An RDP
  connection moves it off the console, the panel shows the lock screen, and it
  stays locked after RDP disconnects. A panel with no keyboard can't get past
  that. Before closing RDP, hand the session back from an elevated prompt:
  `tscon ((quser $env:USERNAME | Select -Skip 1) -split '\s+')[2] /dest:console`
  (check `quser` first; the field index shifts if the line starts with `>`).
  The pinned kiosk covers the RDP desktop too, so `POST /release` first.
- **Display queries over ssh lie.** An ssh session has no real display, so
  resolution queries report the wrong mode. Use the `frakpanel-shot` task to
  see what the panel shows.
- **Shell UI outranks topmost.** The Start menu can cover the kiosk and no
  window can cover it back. `edged` logs this and recovers when it closes; if
  the browser is left with no window for 30 s it is killed and relaunched.
- **With a second monitor on the host**, Windows may map touch to the wrong
  screen. Fix it with "Calibrate the screen for pen or touch input" > Setup.
- An unactivated Windows draws its watermark over the panel, above everything.

**Linux** support is X11 only (xdotool, wmctrl, xprop, xrandr) and, as of this
writing, **has not been run on a real panel**: the code is there and the
window handling mirrors the Windows side, but expect to fix things. Under
Wayland the kiosk is launched and relaunched but not placed or pinned; use
your compositor's window rules for that (see `kiosk_linux.py`).

**macOS** is not supported as a panel host: macOS has no native touchscreen
support. [`docs/hardware-notes.md`](docs/hardware-notes.md) has what was
tried. Macs work fine as laptops serving tiles.

## Limitations

- Three slots, fixed. No spanning, no per-slot priorities or claims: the last
  `POST` or picker tap wins.
- A tile can't be told to reload when its server is redeployed. Tap `reload`
  in the column, or clear the slot and set it back.
- Sites that forbid framing (`X-Frame-Options`, `frame-ancestors`) render
  blank in a slot.
- One relay client exposes one local port, so each tile gets its own relay
  name.

## License

MIT. See [LICENSE](LICENSE).

## HITLP permission popups

Set `EDGED_HITLP_URL` (HITLP's surface API URL, ending in `/surface/v1`, e.g.
`https://hitlp.example.lan/surface/v1`) and `EDGED_HITLP_TOKEN` (a HITLP surface
credential) in edged's environment. edged then holds one outbound SSE connection to HITLP's
`GET /events`. For each new task it reads `GET /tasks/{id}` once, and it drops the task on a
decided, cancelled or expired event. If the stream drops, edged reconnects with backoff and resyncs once
with `GET /tasks`. Nothing polls.

The shell page subscribes to edged's own `GET /hitlp/events` (SSE, on port 7781). It draws a popup
above all three slots, 80vw × 85vh, with the request's title, action or question. The popup closes
when HITLP reports the task closed, or when **dismiss** is tapped (`POST /hitlp/dismiss {"id"}`,
held in edged's memory). The popup also answers the request: an Ask shows one button per option, or a
text field and **send** when it has none; an Approve shows **approve** and **reject**. A tap sends the
choice to edged's `POST /hitlp/answer {"id", "answer"|"outcome"}`, which calls HITLP's
`POST /tasks/{id}/decision` with `EDGED_HITLP_TOKEN` (an Approve also carries the task's `payloadDigest`),
so the decision record names edged's surface. The browser never sees the token. A refused or failed
decision is logged and shown on the popup; a recorded one closes it through the event stream. The slot
iframes are never touched. With neither variable set, nothing changes. No new port is opened.
