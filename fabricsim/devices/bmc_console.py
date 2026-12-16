"""BMC web console of a GPU node: one self-contained page served at ``/``.

Everything it does goes through the node's own Redfish API (session login, power, boot override,
virtual media, inventory, event log and, on iDRAC nodes, BIOS settings and jobs), so the console and
automation always see the same state. It works on the node's port and under ``/devices/<name>/``.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .gpu import GpuNode


def console_html(dev: "GpuNode") -> str:
    cfg = {"name": dev.name, "bmc": dev.bmc, "label": dev.bmc_info["label"], "paths": dev.rf_paths,
           "hint": f"{dev.username} / {dev.password}" if dev.auth_enabled else "authentication disabled",
           "bios": {k: v[1] for k, v in _bios_options(dev).items()}}
    # "</" can't appear inside the JSON (no user-controlled HTML), but escape it anyway.
    return _PAGE.replace("__CONFIG__", json.dumps(cfg).replace("</", "<\\/")).replace("__TITLE__", f"{dev.name} BMC")


def _bios_options(dev: "GpuNode") -> dict[str, tuple[str, list[str]]]:
    from .gpu import IDRAC_BIOS
    return IDRAC_BIOS if dev.bmc == "idrac" else {}


_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root { --bg: #F1F5F9; --surface: #FFFFFF; --border: #E2E8F0; --text: #0F172A; --muted: #64748B; --accent: #2563EB;
  --accent-soft: #EFF6FF; --ok: #059669; --ok-soft: #ECFDF5; --warn: #B45309; --warn-soft: #FFFBEB; --bad: #DC2626;
  --bad-soft: #FEF2F2; --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #0B1120; --surface: #0F172A; --border: #1E293B; --text: #E2E8F0; --muted: #94A3B8; --accent: #3B82F6;
    --accent-soft: rgba(59,130,246,.15); --ok: #34D399; --ok-soft: rgba(52,211,153,.12); --warn: #FBBF24;
    --warn-soft: rgba(251,191,36,.12); --bad: #F87171; --bad-soft: rgba(248,113,113,.12); }
}
* { box-sizing: border-box; }
body { margin: 0; font: 13px/1.5 -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Arial, sans-serif;
  background: var(--bg); color: var(--text); }
header { display: flex; align-items: center; gap: 12px; padding: 12px 20px; background: var(--surface);
  border-bottom: 1px solid var(--border); position: sticky; top: 0; z-index: 2; }
header h1 { font-size: 16px; margin: 0; }
.badge { font-size: 11px; padding: 2px 9px; border-radius: 99px; background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.grow { flex: 1; }
main { padding: 18px 20px 40px; display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 14px;
  max-width: 1400px; margin: 0 auto; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; min-width: 0; }
.card.wide { grid-column: 1 / -1; }
h2 { font-size: 14px; margin: 0 0 10px; }
dl { display: grid; grid-template-columns: 130px 1fr; gap: 5px 10px; margin: 0; }
dt { color: var(--muted); } dd { margin: 0; word-break: break-all; }
button, select, input { font: inherit; color: inherit; }
button { border: 1px solid var(--border); background: var(--surface); border-radius: 7px; padding: 6px 12px; cursor: pointer; }
button:hover { border-color: var(--accent); }
button.primary { background: var(--accent); border-color: var(--accent); color: #FFFFFF; }
button.danger { color: var(--bad); }
button:disabled { opacity: .5; cursor: default; }
select, input { border: 1px solid var(--border); background: var(--bg); border-radius: 7px; padding: 6px 8px; min-width: 0; }
.row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-top: 8px; }
.row input { flex: 1; min-width: 180px; }
table { width: 100%; border-collapse: collapse; }
th { text-align: left; font-weight: 500; color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .04em;
  padding: 6px 8px; border-bottom: 1px solid var(--border); }
td { padding: 6px 8px; border-bottom: 1px solid var(--border); vertical-align: middle; }
tr:last-child td { border-bottom: 0; }
.mono { font-family: var(--mono); font-size: 12px; }
.pill { display: inline-block; font-size: 11px; font-weight: 600; padding: 1px 8px; border-radius: 99px; }
.pill.ok { background: var(--ok-soft); color: var(--ok); } .pill.off { background: var(--bg); color: var(--muted); }
.pill.warn { background: var(--warn-soft); color: var(--warn); } .pill.bad { background: var(--bad-soft); color: var(--bad); }
.muted { color: var(--muted); }
.log { max-height: 320px; overflow-y: auto; }
#toast { position: fixed; right: 16px; bottom: 16px; padding: 10px 14px; border-radius: 8px; background: #0F172A; color: #FFFFFF;
  display: none; max-width: 420px; z-index: 5; }
#toast.err { background: #B91C1C; }
.login { min-height: 100vh; display: grid; place-items: center; padding: 16px; }
.login form { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 26px; width: min(380px, 100%);
  display: flex; flex-direction: column; gap: 10px; }
.login h1 { font-size: 20px; margin: 0; }
.login .badge { align-self: flex-start; }
.login label { display: flex; flex-direction: column; gap: 4px; color: var(--muted); font-size: 12px; }
.login input { padding: 9px 10px; }
.err-msg { color: var(--bad); min-height: 18px; }
</style>
</head>
<body>
<div id="app"></div>
<div id="toast" role="status"></div>
<script>
const CFG = __CONFIG__;
const P = CFG.paths;
const base = location.pathname.endsWith('/') ? location.pathname : location.pathname + '/';
const KEY = 'bmc-session:' + CFG.name;
let session = null;
try { session = JSON.parse(sessionStorage.getItem(KEY) || 'null'); } catch (e) { session = null; }

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) el.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) el.append(c.nodeType ? c : String(c));
  return el;
}
function toast(msg, err) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.className = err ? 'err' : ''; t.style.display = 'block';
  clearTimeout(toast.id); toast.id = setTimeout(() => (t.style.display = 'none'), err ? 6000 : 2500);
}
async function api(path, opts = {}) {
  const headers = { 'content-type': 'application/json' };
  if (session) headers['X-Auth-Token'] = session.token;
  const r = await fetch(base + path.replace(/^\//, ''), { ...opts, headers: { ...headers, ...(opts.headers || {}) } });
  if (r.status === 401 && session) { logout(true); throw new Error('session expired'); }
  if (!r.ok) {
    let msg = r.status + ' ' + r.statusText;
    try { const j = await r.json(); msg = j.detail || j.error?.message || msg; } catch (e) { /* not JSON */ }
    throw new Error(msg);
  }
  return r.status === 204 || r.headers.get('content-length') === '0' ? null : r.json().catch(() => null);
}
const post = (p, body) => api(p, { method: 'POST', body: JSON.stringify(body || {}) });
const patch = (p, body) => api(p, { method: 'PATCH', body: JSON.stringify(body) });
async function act(fn, ok) {
  try { await fn(); if (ok) toast(ok); await refresh(); } catch (e) { toast(e.message, true); }
}

// ---- login -----------------------------------------------------------------
function loginView() {
  const err = h('div', { class: 'err-msg' });
  const user = h('input', { name: 'user', autocomplete: 'username', value: 'root' });
  const pass = h('input', { name: 'pass', type: 'password', autocomplete: 'current-password' });
  const form = h('form', { onsubmit: async (e) => {
    e.preventDefault(); err.textContent = '';
    const r = await fetch(base + 'redfish/v1/SessionService/Sessions', { method: 'POST',
      headers: { 'content-type': 'application/json' }, body: JSON.stringify({ UserName: user.value, Password: pass.value }) });
    if (!r.ok) { err.textContent = 'Login failed: wrong user name or password.'; return; }
    const j = await r.json();
    session = { token: r.headers.get('X-Auth-Token'), id: j.Id, user: user.value };
    sessionStorage.setItem(KEY, JSON.stringify(session));
    show();
  } },
    h('span', { class: 'badge' }, CFG.label),
    h('h1', {}, CFG.name),
    h('div', { class: 'muted' }, 'Baseboard management controller'),
    h('label', {}, 'User name', user), h('label', {}, 'Password', pass), err,
    h('button', { class: 'primary', type: 'submit' }, 'Log in'),
    h('div', { class: 'muted' }, 'Simulator login: ', h('span', { class: 'mono' }, CFG.hint)));
  document.getElementById('app').replaceChildren(h('div', { class: 'login' }, form));
  pass.focus();
}
async function logout(expired) {
  if (session && !expired) { try { await api('/redfish/v1/SessionService/Sessions/' + session.id, { method: 'DELETE' }); } catch (e) { /* gone */ } }
  session = null; sessionStorage.removeItem(KEY); clearInterval(refresh.id);
  loginView();
  if (expired) toast('Session expired, log in again', true);
}

// ---- dashboard ---------------------------------------------------------------
const $ = (id) => document.getElementById(id);
function fill(id, ...kids) { const el = $(id); if (el) el.replaceChildren(...kids.flat()); }
function pill(text, cls) { return h('span', { class: 'pill ' + cls }, text); }
function rows(cols, data) {
  return h('table', {}, h('thead', {}, h('tr', {}, cols.map((c) => h('th', {}, c)))),
    h('tbody', {}, data.length ? data.map((r) => h('tr', {}, r.map((c) => h('td', {}, c))))
      : h('tr', {}, h('td', { colspan: cols.length, class: 'muted' }, 'None'))));
}

function dashboard() {
  const target = h('select', { id: 'boot-target' }, ['None', 'Pxe', 'Cd', 'Hdd', 'UsbCd', 'BiosSetup'].map((v) => h('option', {}, v)));
  const enabled = h('select', { id: 'boot-enabled' }, ['Once', 'Continuous', 'Disabled'].map((v) => h('option', {}, v)));
  const media = h('input', { id: 'media-url', placeholder: 'http://server/images/ubuntu-24.04.iso' });
  const reset = (t, label, cls) => h('button', { class: cls || '', onclick: () => {
    if (/Off|Shutdown|Cycle|Restart/.test(t) && !confirm(label + ' ' + CFG.name + '?')) return;
    act(() => post(P.system + '/Actions/ComputerSystem.Reset', { ResetType: t }), label + ' requested');
  } }, label);
  const cards = [
    h('section', { class: 'card' }, h('h2', {}, 'System'), h('dl', { id: 'summary' })),
    h('section', { class: 'card' }, h('h2', {}, 'Power'), h('div', { id: 'power-state' }),
      h('div', { class: 'row' }, reset('On', 'Power on', 'primary'), reset('GracefulShutdown', 'Graceful shutdown'),
        reset('ForceOff', 'Force off', 'danger'), reset('PowerCycle', 'Power cycle'), reset('GracefulRestart', 'Restart')),
      h('h2', { style: 'margin-top:16px' }, 'Boot override'), h('div', { id: 'boot-state', class: 'muted' }),
      h('div', { class: 'row' }, target, enabled, h('button', { onclick: () => act(() => patch(P.system,
        { Boot: { BootSourceOverrideTarget: target.value, BootSourceOverrideEnabled: enabled.value } }), 'Boot override saved') }, 'Apply'))),
    h('section', { class: 'card' }, h('h2', {}, 'Virtual media'), h('div', { id: 'media-state' }),
      h('div', { class: 'row' }, media, h('button', { onclick: () => act(() => post(P.media + '/Actions/VirtualMedia.InsertMedia',
        { Image: media.value }), 'Media inserted') }, 'Insert'),
        h('button', { onclick: () => act(() => post(P.media + '/Actions/VirtualMedia.EjectMedia'), 'Media ejected') }, 'Eject'))),
    h('section', { class: 'card wide' }, h('h2', {}, 'GPUs and processors'), h('div', { id: 'procs' })),
    h('section', { class: 'card wide' }, h('h2', {}, 'Network interfaces'), h('div', { id: 'nics' })),
  ];
  if (CFG.bmc === 'idrac') {
    const sel = {};
    const biosRows = Object.entries(CFG.bios).map(([k, opts]) => {
      sel[k] = h('select', {}, h('option', { value: '' }, '(keep)'), opts.map((o) => h('option', {}, o)));
      return h('tr', {}, h('td', { class: 'mono' }, k), h('td', { id: 'bios-cur-' + k }), h('td', { id: 'bios-pend-' + k }), h('td', {}, sel[k]));
    });
    cards.push(h('section', { class: 'card wide' }, h('h2', {}, 'BIOS settings'),
      h('table', {}, h('thead', {}, h('tr', {}, ['Attribute', 'Current', 'Pending', 'Change'].map((c) => h('th', {}, c)))), h('tbody', {}, biosRows)),
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => {
        const attrs = Object.fromEntries(Object.entries(sel).filter(([, s]) => s.value).map(([k, s]) => [k, s.value]));
        if (!Object.keys(attrs).length) { toast('Choose at least one new value', true); return; }
        act(async () => { await patch(P.system + '/Bios/Settings', { Attributes: attrs, '@Redfish.SettingsApplyTime': { ApplyTime: 'OnReset' } });
          Object.values(sel).forEach((s) => (s.value = '')); }, 'BIOS job scheduled: changes apply at the next reboot');
      } }, 'Apply at next reboot'), h('span', { class: 'muted' }, 'Creates a BIOS configuration job, like the iDRAC job queue.')),
      h('h2', { style: 'margin-top:16px' }, 'Job queue'), h('div', { id: 'jobs' })));
  }
  cards.push(h('section', { class: 'card wide' }, h('div', { class: 'row', style: 'margin:0 0 8px' }, h('h2', { style: 'margin:0' }, 'System event log'),
    h('span', { class: 'grow' }), h('button', { onclick: () => act(() => post(P.sel + '/Actions/LogService.ClearLog'), 'Log cleared') }, 'Clear log')),
    h('div', { id: 'sel', class: 'log' })));
  document.getElementById('app').replaceChildren(
    h('header', {}, h('h1', {}, CFG.name), h('span', { class: 'badge' }, CFG.label), h('span', { class: 'grow' }),
      h('span', { class: 'muted' }, session.user), h('button', { onclick: () => logout(false) }, 'Log out')),
    h('main', {}, cards));
}

async function refresh() {
  if (!session) return;
  const [sys, mgr, procs, nics, media, sel] = await Promise.all([api(P.system), api(P.manager),
    api(P.system + '/Processors'), api(P.system + '/EthernetInterfaces'), api(P.media), api(P.sel + '/Entries')]);
  const procDocs = await Promise.all(procs.Members.map((m) => api(m['@odata.id'])));
  const nicDocs = await Promise.all(nics.Members.map((m) => api(m['@odata.id'])));
  const fs = sys.Oem?.FabricSim || {};
  const on = sys.PowerState === 'On';
  fill('summary', ...[['Model', sys.Model], ['Manufacturer', sys.Manufacturer],
    [CFG.bmc === 'idrac' ? 'Service tag' : 'Serial number', sys.SerialNumber],
    ['Health', pill(sys.Status?.Health || '?', sys.Status?.Health === 'OK' ? 'ok' : 'warn')],
    ['CPUs', `${sys.ProcessorSummary.Count} x ${sys.ProcessorSummary.Model}`],
    ['Memory', sys.MemorySummary.TotalSystemMemoryGiB + ' GiB'],
    ['Host OS', `${fs.OsImage || '?'} (${fs.OsState || '?'})`],
    ['BMC firmware', mgr.FirmwareVersion]].flatMap(([k, v]) => [h('dt', {}, k), h('dd', {}, v)]));
  fill('power-state', 'Power: ', pill(sys.PowerState, on ? 'ok' : 'off'));
  fill('boot-state', `Current override: ${sys.Boot.BootSourceOverrideTarget} (${sys.Boot.BootSourceOverrideEnabled}), mode ${sys.Boot.BootSourceOverrideMode}`);
  fill('media-state', media.Inserted ? ['Inserted: ', h('span', { class: 'mono' }, media.Image)] : h('span', { class: 'muted' }, 'No media inserted'));
  fill('procs', rows(['Id', 'Type', 'Model', 'Serial', 'Memory', 'TDP'], procDocs.map((p) => [h('span', { class: 'mono' }, p.Id),
    p.ProcessorType, p.Model, p.SerialNumber || '—', p.MemorySummary ? Math.round(p.MemorySummary.TotalMemorySizeMiB / 1024) + ' GiB' : '—',
    p.MaxTDPWatts ? p.MaxTDPWatts + ' W' : '—'])));
  fill('nics', rows(['Name', 'MAC', 'Speed', 'MTU', 'Role', 'Link'], nicDocs.map((n) => [h('span', { class: 'mono' }, n.Id),
    h('span', { class: 'mono' }, n.MACAddress), (n.SpeedMbps / 1000) + ' Gb/s', n.MTUSize, n.Oem?.FabricSim?.Role || '—',
    pill(n.LinkStatus === 'LinkUp' ? 'up' : 'down', n.LinkStatus === 'LinkUp' ? 'ok' : 'bad')])));
  fill('sel', rows(['#', 'Time', 'Severity', 'Message'], sel.Members.map((e) => [e.Id, h('span', { class: 'mono' }, e.Created),
    pill(e.Severity, e.Severity === 'OK' ? 'ok' : e.Severity === 'Warning' ? 'warn' : 'bad'), e.Message])));
  if (CFG.bmc === 'idrac') {
    const [bios, pend, jobs] = await Promise.all([api(P.system + '/Bios'), api(P.system + '/Bios/Settings'), api(P.manager + '/Jobs')]);
    for (const k of Object.keys(CFG.bios)) {
      fill('bios-cur-' + k, bios.Attributes[k]);
      fill('bios-pend-' + k, pend.Attributes[k] ? pill(pend.Attributes[k], 'warn') : h('span', { class: 'muted' }, '—'));
    }
    const jobDocs = await Promise.all(jobs.Members.map((m) => api(m['@odata.id'])));
    fill('jobs', rows(['Job', 'Name', 'State', 'Message'], jobDocs.reverse().map((j) => [h('span', { class: 'mono' }, j.Id), j.Name,
      pill(j.JobState, j.JobState === 'Completed' ? 'ok' : j.JobState === 'Failed' ? 'bad' : 'warn'), j.Message])));
  }
}

function show() {
  if (!session) { loginView(); return; }
  dashboard();
  refresh().catch((e) => toast(e.message, true));
  clearInterval(refresh.id);
  refresh.id = setInterval(() => refresh().catch(() => {}), 4000);
}
show();
</script>
</body>
</html>
"""
