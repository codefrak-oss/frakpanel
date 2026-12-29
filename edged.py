r"""
edged.py -- frakpanel's kiosk daemon: runs on the machine a Corsair Xeneon Edge
is plugged into (the "panel host"; Windows or Linux).

The panel host owns the hardware and knows nothing about what is shown. Other
machines serve their own pages; edged is told which URL goes in which slot,
and a kiosk browser on the Edge renders them. Touch lands in whichever slot's
page is under the finger, so there are no input events to forward.

Two jobs in one process:
  1. HTTP on port 7781 (all interfaces; EDGED_PORT):
       GET  /          the shell page: 3 fixed, equal slots (one iframe
                       each, 812x720 on the panel) plus a 120px control
                       column at the right edge that belongs to the shell (no
                       slot can cover it): clock, connected laptop count,
                       keyboard and mouse charge (batteries.py), reload, tile picker, unpin with a timed re-pin, desktop
                       (close the kiosk, with a timed return). Polls
                       /layout and rebuilds slots when they change.
                       Slots are completely fixed: every page is built for
                       exactly one slot and nothing spans (README, "Fixed
                       slots").
       GET  /layout    {"slots":["<url>", "<url>", "<url>"], "shell":"<hash>",
                        "pinned":bool, "repin_in":seconds|null, "laptops":n,
                        "kiosk":"running"|"stopped", "restart_in":seconds|null,
                        "batteries":[{"kind":"keyboard"|"mouse", "name", "percent":n|null}]}
                       (restart_in is null while running or stopped untimed).
       POST /layout    {"slots":["http://host:port/x", "", "relay://air/"]}
                       sets all slots; fewer than 3 are padded with "".
                       url "" -> /home (the clock);
                       url "relay://<name>/<path>" -> a laptop connected
                       through edgerelay.py (resolved in GET /layout, with a
                       /home fallback while that laptop is disconnected).
       POST /slot      {"slot":0, "url":"relay://air/"} sets one slot (0-2).
       GET  /relays    connected relay clients and their host-local ports.
       GET  /tiles     what the column's tile picker offers: {"tiles":[{"url",
                       "title","online","laptop"?}], "slots":[raw urls]}. The
                       clock and local_tiles.json (fixed URLs) come first,
                       then one entry per relay name seen since edged started
                       (title from the relay's hello; greyed while it is away).
                       "deletable" says whether POST /tiles/delete takes it.
       POST /tiles/delete  {"url":...} what the picker's swipe-right + "yes"
                       sends: removes a tile registered over MCP from
                       mcp_tiles.json, or forgets an away relay name until
                       that laptop reconnects. 404 for an unknown url, 409
                       for the clock, local_tiles.json entries and a
                       connected relay. Slots showing it keep their URL.
       POST /mcp       MCP server (Streamable HTTP, stateless, JSON replies;
                       protocol 2026-07-28, and 2025-06-18 / 2025-03-26
                       through initialize) whose
                       tools register_tile / remove_tile manage URL tiles
                       kept in mcp_tiles.json and listed by /tiles after
                       local_tiles.json, list_tiles returns every tile the
                       picker offers (the /tiles list, clock included), and get_layout / set_slot
                       {slot, url} read and change the slots like GET /layout
                       and POST /slot; see mcp_tiles.py and TILES.md.
       GET  /virtual   the virtual Edge (virtual_edge.py): the shell in a
                       2560x720 iframe, scaled to fit the window at 2560:720
                       and letterboxed, so a Mac can stand in for the panel.
       GET  /home      host-local placeholder page (clock, "nothing claimed").
       POST /front     pin the kiosk window above every other window (default).
       POST /release   unpin it, so other windows (e.g. over RDP) can come
                       forward. Lasts until /front or an edged restart, or
                       for {"seconds":N} if given (the column sends 300).
       POST /kiosk/stop  close the kiosk browser so the panel shows the plain
                       desktop; it is not relaunched until /kiosk/start, an
                       edged restart, or {"seconds":N} (0 < N <= 86400) if
                       given. Replies {"stopped":true, "restart_in":N|null}.
       POST /kiosk/start  end a stop: the supervisor relaunches the browser on
                       its next tick, pinned as after a normal launch.
                       Replies {"started":true}.
       GET  /displays  {"displays": {"<id>": [raw urls], ...}}: every display with a layout.
       Remote viewers: GET /layout hands a non-loopback viewer each
                       relay tile and host-local tile (http://127.0.0.1:<port>/
                       or localhost) as http://<the host it used for 7781>:<port>/,
                       so its browser talks to the tile's own port: relay ports
                       listen on the LAN (EDGE_RELAY_BIND), and a host-local tile
                       must listen on the LAN itself to show there.
     Displays: GET/POST /layout, POST /slot, GET /tiles, / and /virtual take
     ?display=<id> ([a-z0-9_-]{1,32}; /layout and /slot also a body field
     "display"), so each virtual Edge window keeps its own slots; no display
     is "panel", the physical panel. /tiles lists the same tiles for every
     display. The shell passes its own ?display= on to its fetches.
     Last POST wins (per display). No claims, priorities or heartbeats. No auth: anything
     that can reach the port can put a page on the panel, so LAN only.
  2. Keeps a Google Chrome kiosk window pointed at http://127.0.0.1:7781/,
     with its own profile dir so it never merges with a normal browser window.
     Relaunches it if it goes away. "Is it running" is answered by the
     profile's lockfile (held open by the browser), not by our child handle,
     because chrome.exe can hand off to another process and exit. A browser
     that is running but has had no kiosk window for KIOSK_DEAD_AFTER is
     treated as gone and killed, since the lockfile alone would otherwise
     block the relaunch forever.
     The browser and its window are the platform part: kiosk_win.py (Chrome,
     lockfile, user32 topmost) and kiosk_linux.py (Chrome or Chromium,
     SingletonLock, X11 via xdotool and wmctrl). Their docstrings have the
     details; this file only drives the Kiosk interface they share.

       GET  /version   {"version", "channel", "latest", "checked", "error"}: this
                       build and what the updater last saw (updater.py).

The panel's layout survives restarts in edge_layout.json, other displays' in
edge_layouts/<id>.json, in $FRAKPANEL_DATA (set by
launcher.py to the install's data/ dir) or else beside this file.

Standard library only. Runs with:
    pythonw.exe edged.py     (Scheduled Task "frakpanel", install-windows.ps1)
    python3 edged.py         (systemd user unit "frakpanel", install-linux.sh)
    python3 edged.py --no-browser    HTTP and relay only, on any OS (development)
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import html
import http.server
import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import batteries
import edgerelay
import mcp_tiles
import updater

if sys.platform == "win32":
    import kiosk_win as kiosk_platform  # Chrome + user32
else:
    import kiosk_linux as kiosk_platform  # Chrome/Chromium + X11 (xdotool, wmctrl)

HERE = os.path.dirname(os.path.abspath(__file__))
# Runtime state. Installed copies run from versions/<ver>/ under launcher.py,
# which points this at the install's data/ dir so state survives updates; a
# plain checkout keeps it beside the scripts.
DATA = os.environ.get("FRAKPANEL_DATA", HERE)
VERSION = updater.read_version(HERE)
HOST = "0.0.0.0"
PORT = int(os.environ.get("EDGED_PORT", "7781"))
LOG_PATH = os.path.join(DATA, "edged.log")
LAYOUT_PATH = os.path.join(DATA, "edge_layout.json")  # the panel's (default display's) layout
LAYOUTS_DIR = os.path.join(DATA, "edge_layouts")  # <display id>.json for every other display
DEFAULT_DISPLAY = "panel"
DISPLAY_RE = re.compile(r"[a-z0-9_-]{1,32}")
SLOTS = 3  # completely fixed; see the module docstring
LOCAL_TILES_PATH = os.path.join(DATA, "local_tiles.json")  # optional; see load_local_tiles()
MCP_TILES_PATH = os.path.join(DATA, "mcp_tiles.json")  # tiles registered through POST /mcp (mcp_tiles.py)
RELAUNCH_MIN_INTERVAL = 15.0  # seconds between browser launches, so a crash loop can't spawn windows
REPIN_SECONDS = 300  # the column's unpin re-pins itself, since other windows can cover the re-pin button
SETTLE_SECONDS = 0.4  # after a raise, how long the kiosk must stay on top before we call it raised
KIOSK_DEAD_AFTER = 30.0  # seconds the browser may run with no kiosk window before it is killed and relaunched
KEEPER_LOG_EVERY = 60.0  # seconds; the keeper can re-pin 4x/s, so log at most this often while it is losing

HOME_PAGE = """<!doctype html><meta charset="utf-8"><title>frakpanel home</title>
<style>
html,body{margin:0;height:100%;background:#000;color:#8a8f98;font-family:system-ui,sans-serif;cursor:none;overflow:hidden}
html.cursor,html.cursor *{cursor:auto}
body{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2vh}
#t,#s{white-space:nowrap;max-width:94vw;overflow:hidden;text-overflow:ellipsis}
#t{font-size:min(36vh,17vw);line-height:1;color:#e6e6e6;font-variant-numeric:tabular-nums;font-weight:200}
#s{font-size:min(4vh,3vw)}
</style>
<div id="t"></div><div id="s">__HOSTNAME__ &middot; nothing claimed this slot</div>
<script>
if(new URLSearchParams(location.search).has('cursor'))document.documentElement.classList.add('cursor');
const t=document.getElementById('t');
const waiting=new URLSearchParams(location.search).get('waiting');
if(waiting)document.getElementById('s').textContent='waiting for '+waiting+' to connect';
function tick(){t.textContent=new Date().toLocaleTimeString([], {hour:'numeric',minute:'2-digit'});}
tick();setInterval(tick,1000);
</script>""".replace("__HOSTNAME__", html.escape(socket.gethostname().split(".")[0]))

SHELL_PAGE = """<!doctype html><meta charset="utf-8"><title>frakpanel shell</title>
<style>
html,body{margin:0;width:100%;height:100%;background:#000;overflow:hidden;cursor:none;user-select:none;font-family:system-ui,sans-serif}
html.cursor,html.cursor *{cursor:auto}
#wrap{display:flex;width:100%;height:100%;position:relative}
#row{flex:1;display:flex;min-width:0}
iframe{border:0;height:100%;min-width:0;flex:1;background:#000}
iframe+iframe{border-left:2px solid #1a1a1a}
#col{width:120px;flex:none;background:#0d0f14;border-left:2px solid #22262f;display:flex;flex-direction:column;align-items:center;padding:10px 0;box-sizing:border-box;gap:8px;color:#8a8f98}
#pick{position:absolute;left:0;top:0;bottom:0;width:calc(100% - 120px);display:flex;background:#0d0f14;color:#aab0bb}
#pick[hidden]{display:none}
#pick .slot{flex:1;min-width:0;display:flex;flex-direction:column;gap:10px;padding:14px 18px;box-sizing:border-box;overflow-y:auto;touch-action:pan-y;scrollbar-width:none}
#pick .slot+.slot{border-left:2px solid #22262f}
#pick h2{margin:0 0 4px;font-size:18px;font-weight:400;color:#5c6270}
#pick .card{min-height:88px;flex:none;border-radius:14px;background:#171b24;border:2px solid #171b24;display:flex;flex-direction:column;justify-content:center;padding:10px 22px;box-sizing:border-box;touch-action:manipulation}
#pick .card b{font-size:24px;font-weight:500;color:#e6e6e6;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#pick .card small{font-size:14px;color:#8a8f98;display:block;white-space:normal;overflow-wrap:break-word}
#pick .card.on{border-color:#6fcf97}
#pick .card.off b{color:#5c6270}
#pick .card{position:relative;transition:transform .15s}
#pick .card.swiped{transform:translateX(14px);background:#2a3140}
#pick .card .del{display:none;position:absolute;right:8px;top:8px;bottom:8px;width:96px;border-radius:12px;background:#c0392b;color:#fff;font-size:18px;align-items:center;justify-content:center}
#pick .card.swiped .del{display:flex}
#confirm{position:absolute;inset:0;background:rgba(0,0,0,.7);display:flex;align-items:center;justify-content:center}
#confirm[hidden]{display:none}
#confirm div{background:#171b24;border:2px solid #22262f;border-radius:14px;padding:24px 30px;color:#e6e6e6;font-size:22px;text-align:center}
#confirm span{display:inline-block;margin:18px 12px 0;padding:14px 34px;border-radius:12px;background:#2a3140}
#confirm #yes{background:#c0392b}
#tiles.open{background:#2a3140;color:#e6e6e6}
.time{font-size:26px;color:#e6e6e6;font-weight:300;font-variant-numeric:tabular-nums}
.btn{width:100px;height:72px;border-radius:12px;background:#171b24;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:4px;font-size:13px;color:#aab0bb;touch-action:manipulation}
.btn.hit{background:#2f4f8f}
.btn svg{width:38px;height:24px}
.dot{width:8px;height:8px;border-radius:50%;background:#5c6270;display:inline-block;margin-right:5px}
.dot.live{background:#6fcf97}
.spacer{flex:1}
.bat{display:flex;align-items:center;justify-content:center;gap:8px;font-size:20px;line-height:24px;color:#aab0bb;font-variant-numeric:tabular-nums}
.bat svg{width:28px;height:20px;flex:none}
.bat span{min-width:48px}
.bat.low{color:#f5a623}
.bat.crit{color:#e07b6f}
.bat.away{color:#5c6270}
#pin.off{background:#5a3a12;color:#ffd9a0}
#down{color:#e07b6f}
#confirm .dur{display:block;margin:14px auto 0;padding:14px 20px}
#confirm .dur.sel{background:#2f4f8f}
#hitlp{position:fixed;left:10vw;top:7.5vh;width:80vw;height:85vh;z-index:10;box-sizing:border-box;background:#171b24;border:6px solid #f5a623;border-radius:24px;box-shadow:0 0 0 100vmax rgba(0,0,0,.6);display:flex;flex-direction:column;justify-content:center;gap:3vh;padding:4vh 4vw;color:#e6e6e6}
#hitlp[hidden]{display:none}
#hitlp h1{margin:0;font-size:5vh;font-weight:500;color:#f5a623}
#hitlp #hitlpt{flex:0 1 auto;min-height:0;font-size:7vh;line-height:1.15;overflow-y:auto;overflow-wrap:break-word;touch-action:pan-y;scrollbar-width:none;overscroll-behavior:contain}
#hitlp #hitlpt.long{font-size:4.5vh}
#hitlp #hitlpt.longer{font-size:3.5vh}
#hitlp #hitlpt.more{-webkit-mask-image:linear-gradient(#000 80%,transparent);mask-image:linear-gradient(#000 80%,transparent)}
#hitlp #hitlpm{font-size:3vh;color:#8a8f98}
#hitlp #hitlpa{display:flex;flex-wrap:wrap;gap:2vh 2vw}
#hitlp #hitlpa span,#hitlp #hitlpa button{padding:2vh 4vw;border-radius:14px;background:#2f4f8f;color:#e6e6e6;font-size:3.5vh;border:0;touch-action:manipulation}
#hitlp #hitlpa .no{background:#c0392b}
#hitlp #hitlpa input{flex:1;min-width:30vw;padding:2vh 2vw;border-radius:14px;border:2px solid #2a3140;background:#0f1218;color:#e6e6e6;font-size:3.5vh}
#hitlp #hitlpe{font-size:3vh;color:#e07b6f}
#hitlp #hitlpx{align-self:flex-start;padding:2vh 4vw;border-radius:14px;background:#2a3140;font-size:3.5vh;touch-action:manipulation}
</style>
<div id="wrap">
  <div id="row"></div>
  <div id="pick" hidden></div>
  <div id="confirm" hidden><div><p id="confirmq"></p><span id="yes">yes</span><span id="no">no</span></div></div>
  <div id="hitlp" hidden><h1>Permission request</h1><div id="hitlpt"></div><div id="hitlpm"></div><div id="hitlpa"></div><div id="hitlpe"></div><div id="hitlpx">dismiss</div></div>
  <div id="col">
    <div class="time" id="t"></div>
    <div style="font-size:13px" id="laptops"><span class="dot"></span><span>0 laptops</span></div>
    <div id="bats"></div>
    <div class="btn" id="reload"><svg viewBox="0 0 34 22"><path d="M24 6a9 9 0 1 0 2 7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M25 1v6h-6" fill="none" stroke="currentColor" stroke-width="2"/></svg>reload</div>
    <div class="btn" id="tiles"><svg viewBox="0 0 34 22"><path d="M3 3h8v7H3zM13 3h8v7h-8zM23 3h8v7h-8zM3 12h8v7H3zM13 12h8v7h-8z" fill="none" stroke="currentColor" stroke-width="2"/></svg>tiles</div>
    <div class="spacer"></div>
    <div id="down" hidden>edged not responding</div>
    <div class="btn" id="pin"><svg viewBox="0 0 34 22"><path d="M17 2v10M11 12h12l-2-6h-8zM17 12v9" fill="none" stroke="currentColor" stroke-width="2"/></svg><span id="pinl">unpin</span></div>
    <div class="btn" id="desk"><svg viewBox="0 0 34 22"><path d="M4 2h26v14H4zM12 20h10M17 16v4" fill="none" stroke="currentColor" stroke-width="2"/></svg>desktop</div>
  </div>
</div>
<script>
const $ = id => document.getElementById(id);
const REPIN_SECONDS = __REPIN_SECONDS__;
const DISPLAY = new URLSearchParams(location.search).get('display');  // a virtual Edge's own layout; none is the panel
const Q = DISPLAY ? '?display=' + encodeURIComponent(DISPLAY) : '';
// ?cursor=1 (the virtual Edge window): show the pointer here and pass it on to
// every tile, per the TILES.md convention; tiles on other origins can't be styled from here
const CURSOR = new URLSearchParams(location.search).has('cursor');
if (CURSOR) document.documentElement.classList.add('cursor');
function tileUrl(url){
  if (!CURSOR) return url;
  try { const u = new URL(url, location.href); u.searchParams.set('cursor', '1'); return u.href; }
  catch (e) { return url; }
}
let current = null, shell = null, repinAt = 0, fails = 0;
function render(slots){
  $('row').replaceChildren(...slots.map(url => {
    const f = document.createElement('iframe');
    f.src = tileUrl(url || '/home');
    f.allow = 'autoplay; fullscreen; clipboard-read; clipboard-write';
    return f;
  }));
}
function drawPin(){
  const left = repinAt ? Math.max(0, Math.ceil((repinAt - Date.now()) / 1000)) : -1;
  $('pin').classList.toggle('off', left >= 0);
  $('pinl').textContent = left < 0 ? 'unpin' : left === Infinity ? 're-pin' : 're-pin ' + Math.floor(left / 60) + ':' + String(left % 60).padStart(2, '0');
}
const BAT_ICONS = {
  keyboard: '<rect x="1.5" y="4" width="25" height="13" rx="2"/><path d="M6 8.5h2M11 8.5h2M16 8.5h2M21 8.5h2M8 13h12"/>',
  mouse: '<rect x="8" y="1.5" width="12" height="17" rx="6"/><path d="M14 5v3.5"/>',
};
function drawBatteries(list){
  $('bats').replaceChildren(...list.filter(b => BAT_ICONS[b.kind]).map(b => {
    const p = b.percent, d = document.createElement('div');
    d.className = 'bat' + (p == null ? ' away' : p <= 10 ? ' crit' : p <= 20 ? ' low' : '');
    d.innerHTML = '<svg viewBox="0 0 28 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">' + BAT_ICONS[b.kind] + '</svg><span></span>';
    d.lastChild.textContent = p == null ? '\u2013' : p + '%';
    return d;
  }));
}
function apply(j){
  if (shell && j.shell !== shell) { location.reload(); return; }  // edged redeployed with a new shell
  shell = j.shell;
  const key = JSON.stringify(j.slots);
  if (key !== current) { current = key; render(j.slots); }
  const n = j.laptops || 0;
  $('laptops').firstChild.classList.toggle('live', n > 0);
  $('laptops').lastChild.textContent = n + (n === 1 ? ' laptop' : ' laptops');
  drawBatteries(j.batteries || []);
  repinAt = j.pinned ? 0 : (j.repin_in == null ? Infinity : Date.now() + j.repin_in * 1000);
  drawPin();
}
async function poll(){
  try {
    const r = await fetch('/layout' + Q, {cache: 'no-store'});
    apply(await r.json());
    fails = 0;
  } catch (e) { fails++; }  // edged restarting; keep the current slots and retry
  $('down').hidden = fails < 3;
}
async function post(path, body){
  try {
    await fetch(path + Q, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
  } catch (e) {}
  poll();
}
function hit(el){ el.classList.add('hit'); setTimeout(() => el.classList.remove('hit'), 150); }
// The picker covers the three slots (drawn by the shell, so no tile can block it):
// one column per slot listing every tile, the current one outlined. A tap sets that slot.
function showPicker(open){
  $('pick').hidden = !open;
  $('tiles').classList.toggle('open', open);
  if (open) fillPicker();
}
async function fillPicker(){
  let j;
  try { j = await (await fetch('/tiles' + Q, {cache: 'no-store'})).json(); } catch (e) { return; }
  $('pick').replaceChildren(...j.slots.map((cur, i) => {
    const col = document.createElement('div');
    col.className = 'slot';
    const h = document.createElement('h2');
    h.textContent = 'slot ' + (i + 1);
    col.append(h, ...j.tiles.map(t => {
      const c = document.createElement('div');
      c.className = 'card' + (t.url === cur ? ' on' : '') + (t.online ? '' : ' off');
      const b = document.createElement('b'); b.textContent = t.title;
      const s = document.createElement('small'); s.textContent = t.laptop ? 'webserver registers itself to frakpanel web server \u00b7 ' + t.laptop + (t.online ? '' : ' \u00b7 away') : 'frakpanel connects to web server';
      c.append(b, s);
      if (t.deletable && t.url) swipeToDelete(c, t);  // never the clock (url ""), whatever /tiles says
      c.addEventListener('click', e => {  // click, not pointerdown: a scroll drag must not pick
        if (e.target.classList.contains('del')) return;
        if (c.dataset.swiped) {  // the click right after a swipe is ignored; a later tap restores the card
          if (c.dataset.swiped === '2') unswipe(c); else c.dataset.swiped = '2';
          return;
        }
        hit(c); showPicker(false); post('/slot', {slot: i, url: t.url});
      });
      return c;
    }));
    return col;
  }));
}
// Swipe right on a deletable card (MCP-registered, or an away relay) to reveal its delete
// button. The column keeps touch-action:pan-y, so a vertical drag is the browser's scroll
// (we get pointercancel); only a mostly-horizontal drag of SWIPE_PX or more counts.
const SWIPE_PX = 60;
function swipeToDelete(c, t){
  let x0 = null, y0 = 0;
  const del = document.createElement('div');
  del.className = 'del'; del.textContent = 'delete';
  del.addEventListener('click', () => confirmDelete(c, t));
  c.append(del);
  c.addEventListener('pointerdown', e => { x0 = e.clientX; y0 = e.clientY; });
  c.addEventListener('pointercancel', () => { x0 = null; });
  c.addEventListener('pointerup', e => {
    if (x0 === null) return;
    const dx = e.clientX - x0, dy = e.clientY - y0;
    x0 = null;
    if (dx >= SWIPE_PX && Math.abs(dx) > 2 * Math.abs(dy)) {
      c.classList.add('swiped');
      c.dataset.swiped = '1';  // the click that follows this pointerup must not pick
    } else if (c.dataset.swiped && dx <= -SWIPE_PX) {
      unswipe(c);
    }
  });
}
function unswipe(c){ c.classList.remove('swiped'); setTimeout(() => delete c.dataset.swiped, 0); }
function confirmDelete(c, t){
  $('confirmq').textContent = 'Delete ' + t.title + '?';
  $('confirm').hidden = false;
  $('no').onclick = () => { $('confirm').hidden = true; unswipe(c); };
  $('yes').onclick = async () => {
    $('confirm').hidden = true;
    try {
      await fetch('/tiles/delete', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({url: t.url})});
    } catch (e) {}
    fillPicker();  // the card leaves all three columns; slots showing it keep their URL
  };
}
$('tiles').addEventListener('pointerdown', () => { hit($('tiles')); showPicker($('pick').hidden); });
if (new URLSearchParams(location.search).get('picker')) showPicker(true);  // for screenshots
$('reload').addEventListener('pointerdown', () => { hit($('reload')); current = null; poll(); });
// desktop: close the kiosk browser (this page goes with it), so the confirmation picks
// when edged brings it back; "until I bring it back" means POST /kiosk/start or an edged restart.
const STOP_CHOICES = [['15 minutes', 900], ['1 hour', 3600], ['until I bring it back', null]];
function confirmStop(){
  let pick = 0;
  $('confirmq').textContent = 'Close the kiosk and show the desktop? Bring it back after:';
  const durs = STOP_CHOICES.map(([label], i) => {
    const d = document.createElement('span');
    d.className = 'dur' + (i === pick ? ' sel' : ''); d.textContent = label;
    d.onclick = () => { pick = i; durs.forEach((x, j) => x.classList.toggle('sel', j === i)); };
    return d;
  });
  $('confirmq').after(...durs);
  const close = () => { durs.forEach(d => d.remove()); $('confirm').hidden = true; };
  $('confirm').hidden = false;
  $('no').onclick = close;
  $('yes').onclick = () => { const s = STOP_CHOICES[pick][1]; close(); post('/kiosk/stop', s ? {seconds: s} : {}); };
}
$('desk').addEventListener('pointerdown', () => { hit($('desk')); confirmStop(); });
$('pin').addEventListener('pointerdown', () => { hit($('pin')); repinAt ? post('/front') : post('/release', {seconds: REPIN_SECONDS}); });
function tick(){ $('t').textContent = new Date().toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'}).replace(/\\s?[AP]M/, ''); }
tick(); setInterval(tick, 5000); setInterval(drawPin, 1000);
poll(); setInterval(poll, 2000);
document.addEventListener('contextmenu', e => e.preventDefault());  // long-press menu
// HITLP permission requests: edged pushes show/hide over SSE; EventSource reconnects by itself, no timer.
// The overlay is a sibling of the slot iframes, which it never touches. Every display shows it:
// the panel and each virtual Edge share one edged, so a decision on any of them closes it on all.
{
  let hitlpId = null;
  const hitlp = new EventSource('/hitlp/events');
  hitlp.addEventListener('show', e => {
    const tasks = JSON.parse(e.data).tasks, t = tasks[0];
    const fresh = hitlpId !== t.id;
    hitlpId = t.id;
    const q = $('hitlpt');
    q.textContent = t.summary;
    q.className = t.summary.length > 400 ? 'longer' : t.summary.length > 160 ? 'long' : '';
    if (fresh) q.scrollTop = 0;
    fade();
    const due = t.deadline && new Date(t.deadline);
    const until = due && !isNaN(due) ? 'answer by ' + due.toLocaleString([], {weekday: 'short', hour: 'numeric', minute: '2-digit'}) : '';
    $('hitlpm').textContent = [t.detail, until, tasks.length > 1 ? '+' + (tasks.length - 1) + ' more pending' : ''].filter(Boolean).join(' \u00b7 ');
    if (fresh) { $('hitlpe').textContent = ''; answers(t); }
    $('hitlp').hidden = false;
  });
  // Fade the question's bottom edge while there is more of it below.
  function fade(){ const q = $('hitlpt'); q.classList.toggle('more', q.scrollTop + q.clientHeight < q.scrollHeight - 2); }
  $('hitlpt').addEventListener('scroll', fade);
  // The page sends only the choice; edged adds the surface credential and HITLP's payloadDigest.
  // A decision closes the popup through the stream's hide, like any other surface's.
  async function answer(id, choice){
    $('hitlpe').textContent = 'sending\u2026';
    try {
      const r = await fetch('/hitlp/answer' + Q, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(Object.assign({id}, choice))});
      const j = await r.json().catch(() => ({}));
      if (id === hitlpId) $('hitlpe').textContent = r.ok ? '' : 'not sent: ' + (j.error || r.status);
    } catch (e) { if (id === hitlpId) $('hitlpe').textContent = 'not sent: edged unreachable'; }
  }
  function btn(label, cls, choice, id){
    const b = document.createElement('span');
    b.textContent = label; if (cls) b.className = cls;
    b.addEventListener('pointerdown', () => answer(id, choice()));
    return b;
  }
  function answers(t){
    const a = $('hitlpa'); a.replaceChildren();
    if (t.primitive === 'approve') {
      a.append(btn('approve', '', () => ({outcome: 'approve'}), t.id), btn('reject', 'no', () => ({outcome: 'reject'}), t.id));
    } else if (t.primitive === 'ask' && t.options.length) {
      t.options.forEach(o => a.append(btn(o.label, '', () => ({answer: o.value}), t.id)));
    } else if (t.primitive === 'ask') {
      const f = document.createElement('input'); f.placeholder = 'your answer';
      a.append(f, btn('send', '', () => ({answer: f.value}), t.id));
    }
  }
  hitlp.addEventListener('hide', () => { hitlpId = null; $('hitlp').hidden = true; });
  $('hitlpx').addEventListener('pointerdown', () => { if (hitlpId) post('/hitlp/dismiss', {id: hitlpId}); });
}
</script>""".replace("__REPIN_SECONDS__", str(REPIN_SECONDS))

VIRTUAL_PAGE = """<!doctype html><meta charset="utf-8"><title>frakpanel virtual Edge</title>
<style>
html,body{margin:0;height:100%;overflow:hidden;background:#000}
iframe{position:absolute;left:0;top:0;width:2560px;height:720px;border:0;transform-origin:0 0}
</style>
<iframe id="edge" src="/"></iframe>
<script>
// ?display=<id>: this window's layout; cursor=1: the shell and its tiles show the pointer
const q = new URLSearchParams(location.search);
q.set('cursor', '1');
document.getElementById('edge').src = '/?' + q;
// fit the 2560x720 shell to the window, keeping its aspect; CSS transforms map
// pointer coordinates back, so clicks land where they would on the panel
const f = document.getElementById('edge');
function fit() {
  const W = innerWidth, H = innerHeight, s = Math.min(W / 2560, H / 720);
  f.style.transform = 'translate(' + (W - 2560 * s) / 2 + 'px,' + (H - 720 * s) / 2 + 'px) scale(' + s + ')';
}
addEventListener('resize', fit);
fit();
</script>
"""

SHELL_HASH = hashlib.sha1((SHELL_PAGE + HOME_PAGE).encode()).hexdigest()[:12]


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def clean_url(url) -> str:
    url = "" if url is None else url
    if not isinstance(url, str) or (url and not url.startswith(("http://", "https://", "/", "relay://"))):
        raise ValueError(f"bad url {url!r}")
    return url


def clean_display(display) -> str:
    """A display id: lowercase [a-z0-9_-]{1,32}; None or "" is the panel."""
    if display is None or display == "":
        return DEFAULT_DISPLAY
    if not isinstance(display, str) or not DISPLAY_RE.fullmatch(display.lower()):
        raise ValueError(f"display must match [a-z0-9_-]{{1,32}}, not {display!r}")
    return display.lower()


class Layout:
    """Which URL is in each of the SLOTS fixed slots, per display. "" is the /home clock.

    The panel (display "panel", the default) keeps edge_layout.json as before;
    each other display (a virtual Edge window) has edge_layouts/<id>.json and
    starts on all clocks."""

    def __init__(self):
        self.lock = threading.Lock()
        self.layouts: dict[str, list[str]] = {}
        for name in self.stored_displays():
            self.layouts[name] = self.load(name)
        self.layouts.setdefault(DEFAULT_DISPLAY, self.load(DEFAULT_DISPLAY))

    @staticmethod
    def path(display: str) -> str:
        return LAYOUT_PATH if display == DEFAULT_DISPLAY else os.path.join(LAYOUTS_DIR, display + ".json")

    @staticmethod
    def stored_displays() -> list[str]:
        try:
            names = os.listdir(LAYOUTS_DIR)
        except OSError:
            return []
        return [n[:-5] for n in names if n.endswith(".json") and DISPLAY_RE.fullmatch(n[:-5])
                and n[:-5] != DEFAULT_DISPLAY]

    @staticmethod
    def clean(obj) -> list[str]:
        slots = obj.get("slots") if isinstance(obj, dict) else None
        if not isinstance(slots, list) or len(slots) > SLOTS:
            raise ValueError(f"slots must be a list of at most {SLOTS} urls")
        return [clean_url(u) for u in slots] + [""] * (SLOTS - len(slots))

    def load(self, display: str = DEFAULT_DISPLAY) -> list[str]:
        path = self.path(display)
        try:
            with open(path, encoding="utf-8") as f:
                return self.clean(json.load(f))
        except (OSError, ValueError) as exc:
            if not isinstance(exc, FileNotFoundError):
                log(f"ignoring {path}: {exc}")
            return [""] * SLOTS

    def save(self, display: str) -> None:  # caller holds self.lock
        path = self.path(display)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"slots": self.layouts[display]}, f, indent=2)
        os.replace(tmp, path)

    def set(self, obj, display=None) -> list[str]:
        display = clean_display(display)
        slots = self.clean(obj)
        with self.lock:
            self.layouts[display] = slots
            self.save(display)
        return list(slots)

    def set_slot(self, obj, display=None) -> list[str]:
        display = clean_display(display)
        i = obj.get("slot")
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < SLOTS:
            raise ValueError(f"slot must be an integer 0-{SLOTS - 1}")
        url = clean_url(obj.get("url"))
        with self.lock:
            slots = self.layouts.setdefault(display, [""] * SLOTS)
            slots[i] = url
            self.save(display)
            return list(slots)

    def get(self, display=None) -> list[str]:
        display = clean_display(display)
        with self.lock:
            return list(self.layouts.get(display) or [""] * SLOTS)

    def displays(self) -> list[str]:
        """Every display with a stored layout, the panel first."""
        with self.lock:
            return [DEFAULT_DISPLAY] + sorted(d for d in self.layouts if d != DEFAULT_DISPLAY)


# HITLP's terminal statuses are completed, failed and cancelled (a deadline ends a task as one of
# the first two); the rest are kept for other servers' wording.
HITLP_DONE = ("completed", "failed", "cancelled", "canceled", "closed", "decided", "expired", "withdrawn",
              "answered", "resolved")


class Hitlp:
    """Open HITLP permission requests, for the shell's overlay (GET /hitlp/events).

    listen() holds one outbound SSE stream to HITLP's GET /events (EDGED_HITLP_URL,
    with EDGED_HITLP_TOKEN as bearer) and blocks on it: no timer. A new task is read
    once with GET /tasks/{id}; a closed/decided/expired event drops it,
    and a task past its deadline is hidden even if no event comes. After the
    stream drops it reconnects with backoff and resyncs once with GET /tasks.
    """

    def __init__(self, url: str = "", token: str = "", logf=None):
        self.url, self.token, self.log = url.rstrip("/"), token, logf or (lambda m: None)
        self.tasks: dict[str, dict] = {}  # id -> {"id", "summary", "detail"}, oldest first
        self.dismissed: set[str] = set()
        self.version = 0
        self.cond = threading.Condition()

    @staticmethod
    def due(task: dict) -> float | None:
        """The task's deadline as epoch seconds, or None if it has none we can read."""
        try:
            return datetime.fromisoformat(task.get("deadline", "").replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError):
            return None

    def visible(self) -> list[dict]:  # caller holds self.cond
        # A request past its deadline goes away on its own, without waiting for HITLP's expired event.
        now = time.time()
        return [t for i, t in self.tasks.items()
                if i not in self.dismissed and (self.due(t) or float("inf")) > now]

    def changed(self) -> None:  # caller holds self.cond
        self.version += 1
        self.cond.notify_all()

    def add(self, task: dict) -> None:
        with self.cond:
            self.tasks[task["id"]] = task
            self.changed()

    def remove(self, tid: str) -> None:
        with self.cond:
            if self.tasks.pop(tid, None) is not None or tid in self.dismissed:
                self.dismissed.discard(tid)
                self.changed()

    def dismiss(self, tid: str) -> bool:
        with self.cond:
            if tid not in self.tasks:
                return False
            self.dismissed.add(tid)
            self.changed()
            return True

    def replace(self, tasks: list[dict]) -> None:
        with self.cond:
            self.tasks = {t["id"]: t for t in tasks}
            self.dismissed &= set(self.tasks)
            self.changed()

    def wait(self, version: int, timeout: float) -> tuple[int, list[dict]]:
        with self.cond:
            # Wake at the next deadline too, so an expiring request is hidden on time.
            now = time.time()
            dues = [d - now for t in self.visible() if (d := self.due(t)) is not None]
            self.cond.wait_for(lambda: self.version != version, max(0.0, min([timeout, *dues])))
            return self.version, self.visible()

    @staticmethod
    def view(obj: dict, tid: str = "") -> dict | None:
        obj = obj.get("task", obj) if isinstance(obj, dict) else {}
        tid = str(obj.get("id") or obj.get("taskId") or tid)
        if not tid:
            return None
        summary = next((str(obj[k]) for k in ("title", "summary", "action", "question") if obj.get(k)), "")
        # HITLP nests these: attested.requester (the server vouches for it), asserted.why (the requester's word).
        att = obj.get("attested") if isinstance(obj.get("attested"), dict) else {}
        asr = obj.get("asserted") if isinstance(obj.get("asserted"), dict) else {}
        found = (obj.get("requester") or att.get("requester"), obj.get("why") or asr.get("why"), obj.get("reason"))
        detail = " \u00b7 ".join(str(v) for v in found if v)
        primitive = str(obj.get("primitive") or "").lower()
        options = [{"value": str(o["value"]), "label": str(o.get("label") or o["value"])}
                   for o in obj.get("options") or [] if isinstance(o, dict) and "value" in o]
        view = {"id": tid, "summary": summary or f"task {tid}", "detail": detail,
                "primitive": primitive if primitive in ("ask", "approve") else "", "options": options,
                "deadline": str(obj.get("deadline") or "")}  # ISO; the page shows it in local time
        if obj.get("payloadDigest"):
            view["payloadDigest"] = str(obj["payloadDigest"])
        return view

    def decide(self, tid: str, choice: dict) -> tuple[int, dict]:
        """POST /tasks/{id}/decision for an open task: {"answer"} for an Ask, {"outcome"} for an Approve."""
        with self.cond:
            task = self.tasks.get(tid)
        if task is None:
            return 404, {"error": "no open request"}
        if task["primitive"] == "approve":
            if choice.get("outcome") not in ("approve", "reject"):
                raise ValueError("outcome must be approve or reject")
            body = {"outcome": choice["outcome"]}
            if task.get("payloadDigest"):
                body["payloadDigest"] = task["payloadDigest"]  # HITLP refuses (409) if the payload changed
        elif task["primitive"] == "ask":
            if not isinstance(choice.get("answer"), str):
                raise ValueError("answer must be a string")
            body = {"answer": choice["answer"]}
        else:
            return 409, {"error": "unknown request type"}
        req = urllib.request.Request(f"{self.url}/tasks/{urllib.parse.quote(tid)}/decision", json.dumps(body).encode(),
                                     {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json",
                                      "Accept": "application/json"}, method="POST")
        # HITLP's surface stream only announces new tasks, never a task ending, so a decision
        # made here closes the popup here: on success, and on a refusal for a task that has ended.
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                out = json.loads(r.read() or b"null") or {}
            self.remove(tid)
            return 200, out
        except urllib.error.HTTPError as exc:
            try:
                err = str(json.loads(exc.read() or b"{}").get("error") or exc.reason)
            except (ValueError, AttributeError):
                err = str(exc.reason)
            self.log(f"hitlp: decision on {tid} refused: {exc.code} {err}")
            if exc.code in (404, 409) and self.ended(tid):
                self.remove(tid)
                return 409, {"error": "already decided"}
            return 502, {"error": f"HITLP {exc.code}: {err}"}
        except (OSError, ValueError) as exc:
            self.log(f"hitlp: decision on {tid} failed: {exc!r}")
            return 502, {"error": f"HITLP unreachable: {exc}"}

    def ended(self, tid: str) -> bool:
        """Whether HITLP says the task is over (or gone)."""
        try:
            obj = self.get(f"/tasks/{urllib.parse.quote(tid)}")
        except urllib.error.HTTPError as exc:
            return exc.code == 404
        except (OSError, ValueError):
            return False
        obj = obj.get("task", obj) if isinstance(obj, dict) else {}
        return str(obj.get("status") or "").lower() in HITLP_DONE

    def get(self, path: str):
        req = urllib.request.Request(self.url + path, headers={"Authorization": f"Bearer {self.token}",
                                                               "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"null")

    def on_event(self, name: str, data: str) -> None:
        try:
            obj = json.loads(data) if data else {}
        except ValueError:
            obj = {}
        if not isinstance(obj, dict):
            obj = {}
        kind = (name or str(obj.get("type") or obj.get("event") or "")).lower()
        status = str(obj.get("status") or obj.get("state") or "").lower()
        tid = str(obj.get("id") or obj.get("taskId") or (obj.get("task") or {}).get("id") or "")
        if not tid:
            return
        if any(w in kind or w == status for w in HITLP_DONE):
            self.remove(tid)
        else:
            try:
                task = self.view(self.get(f"/tasks/{urllib.parse.quote(tid)}"), tid)
            except (OSError, ValueError) as exc:
                self.log(f"hitlp: GET /tasks/{tid} failed: {exc!r}")
                task = self.view(obj, tid)
            if task:
                self.add(task)

    def resync(self) -> None:
        obj = self.get("/tasks")
        items = obj.get("tasks", obj.get("items", [])) if isinstance(obj, dict) else obj or []
        self.replace([t for t in (self.view(o) for o in items if isinstance(o, dict)
                                  and str(o.get("status") or "pending").lower() not in HITLP_DONE) if t])

    def stream(self) -> None:
        req = urllib.request.Request(self.url + "/events", headers={"Authorization": f"Bearer {self.token}",
                                                                    "Accept": "text/event-stream"})
        with urllib.request.urlopen(req, timeout=300) as r:  # HITLP's keep-alives refresh the read timeout
            name, data = "", []
            for raw in r:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if not line:
                    if data or name:
                        self.on_event(name, "\n".join(data))
                    name, data = "", []
                elif line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())

    def listen(self) -> None:
        backoff = 1.0
        while True:
            try:
                self.resync()
                self.log(f"hitlp: listening on {self.url}/events")
                self.stream()
                backoff = 1.0
            except Exception as exc:  # noqa: BLE001 - keep the listener alive
                self.log(f"hitlp: stream dropped: {exc!r}")
            time.sleep(backoff)  # reconnect backoff after a dropped stream, not polling
            backoff = min(backoff * 2, 60.0)


def load_local_tiles() -> list[dict]:
    """The picker's fixed entries: the clock, then local_tiles.json if it exists.

    local_tiles.json is a list of {"url", "title"} for pages the panel host can
    reach without a relay (a tile served on the host itself, Grafana, Jellyfin).
    """
    tiles = [{"url": "", "title": "clock"}]
    try:
        with open(LOCAL_TILES_PATH, encoding="utf-8") as f:
            tiles += [{"url": clean_url(t["url"]), "title": str(t["title"])} for t in json.load(f)]
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log(f"ignoring {LOCAL_TILES_PATH}: {exc}")
    return tiles


class Handler(http.server.BaseHTTPRequestHandler):
    layout: Layout
    local_tiles: list[dict]
    mcp: mcp_tiles.McpServer
    relay: edgerelay.RelayServer
    updater: updater.Updater
    batteries = batteries.Batteries(log)  # main() starts it; until then there are no rows
    hitlp: Hitlp = Hitlp()  # main() replaces it; with no EDGED_HITLP_URL it never shows anything

    @classmethod
    def picker_tiles(cls) -> list[dict]:
        """What the column's tile picker offers, in order: the clock and
        local_tiles.json, MCP-registered tiles, relay tiles; GET /tiles and MCP list_tiles."""
        return ([dict(t, online=True, deletable=False) for t in cls.local_tiles]
                + [dict(t, online=True, deletable=True) for t in cls.mcp.registry.list()]
                + [dict(t, deletable=not t["online"]) for t in cls.relay.tiles()])

    def log_message(self, fmt, *args) -> None:  # quiet: the shell polls every 2s
        pass

    def reply(self, code: int, body: str | bytes, ctype: str) -> None:
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def json(self, code: int, obj) -> None:
        self.reply(code, json.dumps(obj), "application/json")

    def remote(self) -> bool:
        """The viewer is on another machine, so it cannot reach the relays' 127.0.0.1 ports."""
        return not ipaddress.ip_address(self.client_address[0].removeprefix("::ffff:")).is_loopback

    def hub_host(self) -> str:
        """The name or address this viewer used to reach edged (its Host header)."""
        host = urllib.parse.urlsplit("//" + (self.headers.get("Host") or "")).hostname or socket.gethostname()
        return f"[{host}]" if ":" in host else host

    def resolve(self, url: str) -> str:
        if url.startswith("relay://"):
            name, _, rest = url[len("relay://"):].partition("/")
            url = self.relay.url_for(name, rest)
            if url is None:
                return f"/home?waiting={name}"
        if self.remote():
            u = urllib.parse.urlsplit(url)
            if u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost"):
                return urllib.parse.urlunsplit(u._replace(netloc=f"{self.hub_host()}:{u.port or 80}"))
        return url

    def display(self, body: dict | None = None) -> str:
        """The display a request is for: ?display=, else the body's "display", else the panel."""
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("display")
        return clean_display(q[0] if q else (body or {}).get("display"))

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        try:
            display = self.display()
        except ValueError as exc:
            self.json(400, {"error": str(exc)})
            return
        if path == "/":
            self.reply(200, SHELL_PAGE, "text/html; charset=utf-8")
        elif path == "/virtual":
            self.reply(200, VIRTUAL_PAGE, "text/html; charset=utf-8")
        elif path == "/home":
            self.reply(200, HOME_PAGE, "text/html; charset=utf-8")
        elif path == "/layout":
            self.json(200, {
                "slots": [self.resolve(u) for u in self.layout.get(display)],
                "display": display,
                "shell": SHELL_HASH,
                "pinned": pinned,
                "repin_in": None if pinned or repin_at is None else max(0, round(repin_at - time.monotonic())),
                "laptops": len(self.relay.status()),
                "kiosk": "stopped" if kiosk_stopped else "running",
                "restart_in": None if not kiosk_stopped or restart_at is None
                else max(0, round(restart_at - time.monotonic())),
                "batteries": self.batteries.rows,
            })
        elif path == "/relays":
            self.json(200, self.relay.status())
        elif path == "/tiles":
            self.json(200, {"tiles": self.picker_tiles(), "slots": self.layout.get(display), "display": display})
        elif path == "/displays":
            self.json(200, {"displays": {d: self.layout.get(d) for d in self.layout.displays()}})
        elif path == "/version":
            self.json(200, self.updater.status())
        elif path == "/hitlp/events":
            self.hitlp_events()
        elif path == "/mcp":  # stateless Streamable HTTP: no server-initiated SSE stream
            self.send_response(405)
            self.send_header("Allow", "POST")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.json(404, {"error": "not found"})

    def hitlp_events(self) -> None:
        """SSE to the shell: `show` {tasks} on connect and on every change, `hide` when none is left."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        version, last = -1, None
        try:
            while True:
                version, tasks = self.hitlp.wait(version, 25.0)
                msg = f"event: show\ndata: {json.dumps({'tasks': tasks})}\n\n" if tasks else "event: hide\ndata: {}\n\n"
                self.wfile.write((msg if msg != last else ": keep-alive\n\n").encode())
                self.wfile.flush()
                last = msg
        except OSError:
            pass

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, MCP-Protocol-Version, Mcp-Method, Mcp-Name")
        self.end_headers()

    def body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        obj = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(obj, dict):
            raise ValueError("body must be a JSON object")
        return obj

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        who = self.client_address[0]
        if path == "/mcp":
            status, out = self.mcp.respond(self.rfile.read(int(self.headers.get("Content-Length") or 0)),
                                           self.headers)
            if out is None:
                self.reply(status, b"", "application/json")
            else:
                self.json(status, out)
            return
        try:
            if path == "/front":
                raised = pin()
                log(f"front from {who}: raised={raised}")
                self.json(200, {"raised": raised, "pinned": True})
            elif path == "/release":
                seconds = self.body().get("seconds")
                if seconds is not None and not (isinstance(seconds, (int, float)) and 0 < seconds <= 86400):
                    raise ValueError("seconds must be in (0, 86400]")
                found = release(seconds)
                log(f"release from {who}: window found={found}, " + (f"re-pin in {seconds}s" if seconds else "until /front"))
                self.json(200, {"released": found, "pinned": False, "repin_in": seconds})
            elif path == "/kiosk/stop":
                seconds = self.body().get("seconds")
                if seconds is not None and not (isinstance(seconds, (int, float)) and not isinstance(seconds, bool)
                                                and 0 < seconds <= 86400):
                    raise ValueError("seconds must be in (0, 86400]")
                stop_kiosk(seconds)
                log(f"kiosk stop from {who}: " + (f"restart in {seconds}s" if seconds else "until /kiosk/start"))
                self.json(200, {"stopped": True, "restart_in": seconds})
            elif path == "/kiosk/start":
                start_kiosk()
                log(f"kiosk start from {who}")
                self.json(200, {"started": True})
            elif path in ("/layout", "/slot"):
                body = self.body()
                display = self.display(body)
                slots = self.layout.set(body, display) if path == "/layout" else self.layout.set_slot(body, display)
                log(f"{path[1:]} {display} from {who}: {[u or '/home' for u in slots]}")
                self.json(200, {"slots": slots, "display": display})
            elif path == "/hitlp/dismiss":
                tid = self.body().get("id")
                if not isinstance(tid, str):
                    raise ValueError("id must be a string")
                if not self.hitlp.dismiss(tid):
                    self.json(404, {"error": "no open request"})
                else:
                    log(f"hitlp dismiss from {who}: {tid}")
                    self.json(200, {"dismissed": tid})
            elif path == "/hitlp/answer":
                body = self.body()
                tid = body.get("id")
                if not isinstance(tid, str):
                    raise ValueError("id must be a string")
                code, res = self.hitlp.decide(tid, body)
                log(f"hitlp answer from {who}: {tid} -> {code}" + (f" {res['error']}" if code != 200 else ""))
                self.json(code, {"decided": tid} if code == 200 else res)
            elif path == "/tiles/delete":
                url = self.body().get("url")
                if not isinstance(url, str):
                    raise ValueError("url must be a string")
                if any(t["url"] == url for t in self.local_tiles):
                    self.json(409, {"error": "fixed tile (clock or local_tiles.json)"})
                elif self.mcp.registry.remove(url):
                    log(f"tile deleted from {who}: {url}")
                    self.json(200, {"deleted": url})
                elif url.startswith("relay://"):
                    gone = self.relay.forget(url[len("relay://"):].partition("/")[0])
                    if gone is None:
                        self.json(404, {"error": "unknown tile"})
                    elif not gone:
                        self.json(409, {"error": "relay is connected"})
                    else:
                        log(f"relay forgotten from {who}: {url}")
                        self.json(200, {"deleted": url})
                else:
                    self.json(404, {"error": "unknown tile"})
            else:
                self.json(404, {"error": "not found"})
        except (ValueError, TypeError) as exc:
            self.json(400, {"error": str(exc)})


_kiosk = None
pinned = True  # kiosk stays above every window (taskbar, pop-ups) until POST /release
repin_at: float | None = None  # time.monotonic() when a timed /release ends
kiosk_stopped = False  # POST /kiosk/stop: the browser is closed on purpose and not relaunched
restart_at: float | None = None  # time.monotonic() when a timed /kiosk/stop ends


def kiosk():
    """This platform's Kiosk (kiosk_win.py / kiosk_linux.py), made on first use."""
    global _kiosk
    if _kiosk is None:
        _kiosk = kiosk_platform.Kiosk(log)
    return _kiosk


def bring_to_front(timeout: float = 20.0) -> bool:
    """Pin the kiosk window above everything else on the panel host, retrying until it exists or timeout."""
    w = kiosk().windows
    if w is None:
        return False
    deadline = time.monotonic() + timeout
    while True:
        hwnd = w.kiosk_window()
        if hwnd:
            if not w.on_top(hwnd):
                w.pin(hwnd, True)
                w.try_focus(hwnd)
            if w.on_top(hwnd):
                # try_focus can dismiss whatever was covering us just long enough for
                # this check to pass, after which the shell puts it straight back. Only
                # a raise that survives SETTLE_SECONDS counts -- a bare on_top() here
                # reported success while the panel still showed the desktop (2026-09-14).
                time.sleep(SETTLE_SECONDS)
                if w.on_top(hwnd):
                    return True
                log("kiosk raised but something took the top back within "
                    f"{SETTLE_SECONDS}s (shell UI such as the Start menu outranks topmost)")
        if time.monotonic() >= deadline:
            log(f"could not raise kiosk window (window {'found' if hwnd else 'not found'})")
            return False
        time.sleep(1)


def keep_on_top() -> None:
    """While pinned, re-pin whenever something (taskbar, a pop-up) covers the kiosk."""
    w = kiosk().windows
    if w is None:
        return
    last_log = 0.0
    while True:
        time.sleep(w.KEEPER_INTERVAL)
        if not pinned and repin_at is not None and time.monotonic() >= repin_at:
            pin(raise_now=False)  # the check below does the raising
            log("timed release ended; re-pinning")
        if not pinned:
            continue
        try:
            hwnd = w.kiosk_window()
            if hwnd and not w.on_top(hwnd):
                w.pin(hwnd, True)
                # Some windows cannot be covered at all (the Start menu and the rest of
                # the shell outrank topmost), and against those this runs 4x/s forever --
                # so rate-limit, or one stray Win key writes megabytes of identical lines.
                if time.monotonic() - last_log >= KEEPER_LOG_EVERY:
                    last_log = time.monotonic()
                    log(f"re-pinned kiosk window on top (now on_top={w.on_top(hwnd)})")
        except Exception as exc:  # never let the keeper thread die silently
            log(f"keep_on_top: {exc!r}")


def pin(raise_now: bool = True) -> bool:
    global pinned, repin_at
    pinned, repin_at = True, None
    return bring_to_front(timeout=3.0) if raise_now else True


def release(seconds: float | None = None) -> bool:
    global pinned, repin_at
    pinned = False
    repin_at = time.monotonic() + seconds if seconds else None
    w = kiosk().windows
    hwnd = w.kiosk_window() if w else None
    if hwnd:
        w.pin(hwnd, False)
    return bool(hwnd)


def stop_kiosk(seconds: float | None = None) -> None:
    """Close the kiosk browser and hold the supervisor off until start_kiosk() or the timer."""
    global kiosk_stopped, restart_at
    kiosk_stopped = True  # set before the kill, so the supervisor never relaunches in between
    restart_at = time.monotonic() + seconds if seconds else None
    kiosk().kill()


def start_kiosk() -> None:
    """End a stop; the supervisor relaunches on its next tick, and the new window is pinned."""
    global kiosk_stopped, restart_at
    kiosk_stopped, restart_at = False, None
    pin(raise_now=False)  # supervise_browser's bring_to_front raises the relaunched window


def may_run_kiosk(now: float | None = None) -> bool:
    """The supervisor's gate: False while stopped; ends a timed stop whose time has come."""
    if not kiosk_stopped:
        return True
    if restart_at is not None and (time.monotonic() if now is None else now) >= restart_at:
        start_kiosk()
        log("timed kiosk stop ended; relaunching")
        return True
    return False


def supervise_browser() -> None:
    k = kiosk()
    last_launch = 0.0
    windowless_since: float | None = None
    while True:
        if not may_run_kiosk():  # stopped on purpose: no wedge check, no kill, no log
            windowless_since = None
            time.sleep(3)
            continue
        running = k.running()
        if running:
            # A live browser with no kiosk window is wedged, and the relaunch below will
            # not fire while its profile lock is held -- so restarting edged re-attaches
            # to the dead window and changes nothing. Kill it and let the next tick
            # build a fresh one. (2026-09-14: a day-old Chrome whose window never came
            # back after the Start menu took the panel.) A merely minimized window still
            # counts as found; the keeper's SW_RESTORE handles that case.
            w = k.windows
            if w is not None and w.kiosk_window() is None:
                windowless_since = windowless_since or time.monotonic()
                if time.monotonic() - windowless_since >= KIOSK_DEAD_AFTER:
                    log(f"kiosk browser has had no window for {KIOSK_DEAD_AFTER:.0f}s; killing it")
                    k.kill()
                    windowless_since = None
                    time.sleep(3)  # let the profile lock clear before running() is asked again
                    continue
            else:
                windowless_since = None
        if not running and time.monotonic() - last_launch >= RELAUNCH_MIN_INTERVAL:
            last_launch = time.monotonic()
            flags = [
                "--kiosk", f"http://127.0.0.1:{PORT}/",
                f"--user-data-dir={k.profile_dir}",
                "--no-first-run", "--no-default-browser-check",
                "--disable-pinch",
                "--overscroll-history-navigation=0",
                "--autoplay-policy=no-user-gesture-required",
            ]
            try:
                k.launch(flags)
                log("launched kiosk browser")
                bring_to_front()
            except OSError as exc:
                log(f"browser launch failed: {exc}")
        time.sleep(3)


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    Handler.layout = Layout()
    Handler.local_tiles = load_local_tiles()
    Handler.mcp = mcp_tiles.McpServer(mcp_tiles.TileRegistry(MCP_TILES_PATH, log), VERSION, log,
                                         Handler.layout, kiosk_platform.screenshot, Handler.picker_tiles)
    Handler.relay = edgerelay.RelayServer(log)
    Handler.batteries.start()
    Handler.hitlp = Hitlp(os.environ.get("EDGED_HITLP_URL", ""), os.environ.get("EDGED_HITLP_TOKEN", ""), log)
    if Handler.hitlp.url and Handler.hitlp.token:
        threading.Thread(target=Handler.hitlp.listen, daemon=True).start()
    threading.Thread(target=Handler.relay.serve, daemon=True).start()
    with Server((HOST, PORT), Handler) as srv:
        log(f"frakpanel {VERSION} listening on {HOST}:{PORT}, shell {SHELL_HASH}, slots {Handler.layout.get()}")
        Handler.updater = updater.Updater(HERE, DATA, VERSION, log)
        threading.Thread(target=Handler.updater.run, daemon=True).start()
        if "--no-browser" not in sys.argv:
            threading.Thread(target=supervise_browser, daemon=True).start()
            threading.Thread(target=keep_on_top, daemon=True).start()
        srv.serve_forever()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # pythonw has no console; make crashes visible in the log
        log(f"fatal: {exc!r}")
        raise
