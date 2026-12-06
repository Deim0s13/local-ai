"""Turns the brief's Markdown into a dashboard page: one self-contained HTML file
(no CDNs, works from file://), light and dark, phone to wide screen.

Layout: header (date, quick stats, past week) / alerts / two columns:
  left  = Your day (agenda timeline) + Email (tabs: Sent to you, newsletters, rest)
  right = News at a glance + News (tabs per section) + Model check
"""
from __future__ import annotations

import html
import re


# ---------------------------------------------------------------- markdown -> html
def inline(s: str) -> str:
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return re.sub(r"(?<!\w)_(.+?)_(?!\w)", r"<em>\1</em>", s)


def blocks(md: str, li_hook=None) -> str:
    body, in_list, in_code, in_table = [], False, False, False
    for line in md.splitlines():
        if line.startswith("|") and not in_code:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(re.fullmatch(r":?-+:?", c) for c in cells):
                continue
            if not in_table:
                body.append('<div class="tbl"><table>')
                in_table, tag = True, "th"
            else:
                tag = "td"
            body.append("<tr>" + "".join(f"<{tag}>{inline(c)}</{tag}>" for c in cells) + "</tr>")
            continue
        if in_table:
            body.append("</table></div>")
            in_table = False
        if line.startswith("```"):
            body.append("</pre>" if in_code else "<pre>")
            in_code = not in_code
            continue
        if in_code:
            body.append(html.escape(line))
            continue
        if line.startswith("- ") and not in_list:
            body.append("<ul>")
            in_list = True
        elif not line.startswith("- ") and in_list:
            body.append("</ul>")
            in_list = False
        if line.startswith("### "):
            body.append(f"<h3>{inline(line[4:])}</h3>")
        elif line.startswith("- "):
            body.append(li_hook(line[2:]) if li_hook else f"<li>{inline(line[2:])}</li>")
        elif line.strip():
            body.append(f"<p>{inline(line)}</p>")
    if in_list:
        body.append("</ul>")
    if in_table:
        body.append("</table></div>")
    return "\n".join(body)


def split(md: str) -> tuple[str, list[tuple[str, str]]]:
    """(title, [(section name, section markdown)])."""
    title, secs, cur, buf = "", [], None, []
    for line in md.splitlines():
        if line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.startswith("## "):
            if cur is not None:
                secs.append((cur, "\n".join(buf).strip()))
            cur, buf = line[3:].strip(), []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        secs.append((cur, "\n".join(buf).strip()))
    return title, secs


def subsplit(md: str) -> tuple[str, list[tuple[str, str]]]:
    """Split a section on ### headings: (intro, [(name, body)])."""
    intro, subs, cur, buf = [], [], None, []
    for line in md.splitlines():
        if line.startswith("### "):
            if cur is not None:
                subs.append((cur, "\n".join(buf).strip()))
            cur, buf = line[4:].strip(), []
        elif cur is None:
            intro.append(line)
        else:
            buf.append(line)
    if cur is not None:
        subs.append((cur, "\n".join(buf).strip()))
    return "\n".join(intro).strip(), subs


# ---------------------------------------------------------------- pieces
def agenda_item(text: str) -> str:
    m = re.match(r"(All day|\d{2}:\d{2}-\d{2}:\d{2}) (.*)", text)
    if not m:
        return f"<li>{inline(text)}</li>"
    when, rest = m.groups()
    cls = "allday" if when == "All day" else ""
    start, _, end = when.partition("-")
    t = f'<span class="t1">{start}</span><span class="t2">{end}</span>' if end else f'<span class="t1">{when}</span>'
    tent = " tent" if "tentative" in rest else ""
    return f'<li class="ev {cls}{tent}"><div class="when">{t}</div><div class="what">{inline(rest)}</div></li>'


def tabs(group: str, items: list[tuple[str, str, str]]) -> str:
    """items: (label, badge, inner html). Small JS switches; first tab shows without JS."""
    if not items:
        return ""
    btns, panes = [], []
    for i, (label, badge, inner) in enumerate(items):
        b = f'<span class="badge">{html.escape(badge)}</span>' if badge else ""
        on = " on" if i == 0 else ""
        btns.append(f'<button class="tab{on}" data-g="{group}" data-i="{i}">{html.escape(label)}{b}</button>')
        panes.append(f'<div class="pane{on}" data-g="{group}" data-i="{i}">{inner}</div>')
    return f'<div class="tabs" role="tablist">{"".join(btns)}</div>{"".join(panes)}'


def card(cls: str, title: str, inner: str, extra: str = "") -> str:
    return (f'<section class="card {cls}"><h2>{html.escape(title)}{extra}</h2>'
            f'<div class="body">{inner}</div></section>')


def short_label(name: str) -> str:
    return re.sub(r"\s*\(\d+ emails?\)$", "", name)


# ---------------------------------------------------------------- page
def clear_bar(name: str, clear: dict | None) -> str:
    """Move to Trash bar for a newsletter tab. The JS fills in the live state."""
    n = (clear or {}).get("groups", {}).get(name, 0)
    if not n:
        return ""
    a = lambda v: html.escape(str(v), quote=True)
    s = "s" if n != 1 else ""
    return (f'<div class="clean" data-group="{a(name)}" data-date="{a(clear["date"])}" data-key="{a(clear["key"])}" '
            f'data-port="{a(clear["port"])}" data-n="{n}"><p><span class="msg">Done with today\'s {n} {a(name)} '
            f'email{s}?</span><small>Moves only these {n} to Trash in your mailbox. Flagged emails are kept, and you '
            f'can restore them from Trash.</small></p><button class="cbtn" type="button">Move {n} to Trash</button></div>')


def switch_bars(clear: dict | None) -> str:
    """A Switch button per model the scout found better. The JS fills in the live state."""
    models = (clear or {}).get("models") or {}
    a = lambda v: html.escape(str(v), quote=True)
    out = []
    for role, m in models.items():
        job = "coding (OpenCode)" if role == "code" else "chat (brief, Jan)"
        out.append(
            f'<div class="clean swap" data-role="{a(role)}" data-date="{a(clear["date"])}" data-key="{a(clear["key"])}" '
            f'data-port="{a(clear["port"])}" data-label="{a(m["label"])}" data-job="{a(job)}"><p><span class="msg">'
            f'{a(m["label"])} is better for {a(job)}. Switch to it?</span><small>{a(m["why"])}. It loads and tests '
            f'the model first, backs up your OpenCode settings, and you can undo.</small></p>'
            f'<button class="cbtn" type="button">Switch</button></div>')
    return "".join(out)


def render_page(md: str, title: str, nav, news_names: list[str], icon: str, clear: dict | None = None) -> str:
    heading, secs = split(md)
    by = dict(secs)
    date = heading.replace("Morning brief:", "").strip()
    footer = next((l for l in md.splitlines()[::-1] if l.startswith("_Made") or l.startswith("_Headlines")), "")

    # quick stats for the header chips
    chips = []
    day = by.get("Your day", "")
    m = re.search(r"(\d+) meetings?, about ([\d.]+) h", day)
    if m:
        chips.append((m.group(1), "meetings", f"{m.group(2)} h"))
    elif "Nothing in your calendar" in day:
        chips.append(("0", "meetings", "free day"))
    mail = by.get("Email", "")
    m = re.search(r"(\d+) emails since \w+: (\d+) sent to you directly", mail)
    if m:
        chips.append((m.group(2), "to you", f"of {m.group(1)} emails"))
    n_news = sum(len(re.findall(r"^- ", by.get(n, ""), re.M)) for n in news_names)
    if n_news:
        chips.append((str(n_news), "stories", f"{sum(1 for n in news_names if n in by)} sections"))
    chip_html = "".join(f'<div class="chip"><b>{a}</b><span>{b}</span><i>{c}</i></div>' for a, b, c in chips)

    past = "".join(f'<a href="{href}"{" class=on" if on else ""}>{html.escape(label)}</a>' for label, href, on in nav)

    # Homebrew status: a slim strip at the top, green when all went well
    alerts = ""
    if "Homebrew" in by:
        hb = by["Homebrew"]
        ok = "with no errors" in hb
        alerts += (f'<div class="status {"ok" if ok else "bad"}"><span class="dot"></span>'
                   f'<div>{blocks(hb)}</div></div>')
    # alerts: brew, anything else that needs action
    for name, body in secs:
        if name.startswith("Needs you"):
            alerts += card("alert", name, blocks(body))

    left, right = [], []
    if "Your day" in by:
        intro_lines = [l for l in day.splitlines() if l.strip() and not l.startswith("- ")]
        items = "\n".join(l for l in day.splitlines() if l.startswith("- "))
        inner = "".join(f"<p class=lead>{inline(l)}</p>" for l in intro_lines[:1])
        inner += f'<ul class="agenda">{blocks(items, agenda_item).replace("<ul>", "").replace("</ul>", "")}</ul>' if items else ""
        inner += "".join(f"<p class=next>{inline(l)}</p>" for l in intro_lines[1:])
        left.append(card("day", "Your day", inner))
    if mail:
        intro, subs = subsplit(mail)
        items = []
        for name, body in subs:
            cnt = str(len(re.findall(r"^- ", body, re.M))) if name == "Sent to you" else ""
            m = re.search(r"\((\d+) emails?\)", name)
            label = short_label(name)
            items.append((label, cnt or (m.group(1) if m else ""), clear_bar(label, clear) + blocks(body)))
        inner = (f"<p class=lead>{inline(intro)}</p>" if intro else "") + tabs("mail", items)
        left.append(card("mail", "Email", inner if subs else blocks(mail)))

    if "News at a glance" in by:
        right.append(card("glance", "News at a glance", blocks(by["News at a glance"])))
    news = [(n, "", blocks(by[n])) for n in news_names if n in by]
    if news:
        right.append(card("news", "News", tabs("news", news)))
    for name, body in secs:
        if name.startswith("Model check"):
            right.append(card("check", name, switch_bars(clear) + blocks(body)))

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{html.escape(title)}</title>
{icon}
<style>{CSS}</style></head><body>
<header><div class="in">
  <div class="top"><div><div class="kicker">Morning brief</div><h1>{html.escape(date)}</h1></div>
  <nav class="past">{past}</nav></div>
  <div class="chips">{chip_html}</div>
</div></header>
<main>
{alerts}
<div class="grid"><div class="col">{''.join(left)}</div><div class="col">{''.join(right)}</div></div>
<footer>{inline(footer)}</footer>
</main>
<script>{JS}</script>
</body></html>
"""


JS = r"""
// Live page: check every minute (and when the tab comes back into view) for a newer brief,
// and reload when one lands. Keeps a pinned tab current; past days' pages stay put.
(() => {
  if (location.protocol !== 'http:' || !/^\/(latest\.html)?$/.test(location.pathname)) return;
  let seen = null;
  const check = () => fetch('/ping?page=1', {cache: 'no-store'}).then(r => r.json()).then(j => {
    if (seen === null) seen = j.brief; else if (j.brief && j.brief !== seen) location.reload();
  }).catch(() => {});
  check(); setInterval(check, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) check(); });
})();
document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => {
  const g = b.dataset.g, i = b.dataset.i;
  document.querySelectorAll('[data-g="' + g + '"]').forEach(e => e.classList.toggle('on', e.dataset.i === i));
  try { localStorage.setItem('tab-' + g, i); } catch (e) {}
}));
document.querySelectorAll('.tabs').forEach(t => {
  const first = t.querySelector('.tab'); if (!first) return;
  let i = null; try { i = localStorage.getItem('tab-' + first.dataset.g); } catch (e) {}
  const b = i !== null && t.querySelector('[data-i="' + i + '"]'); if (b && first.dataset.g === 'news') b.click();
});
// A saved copy of the page (file://, e.g. a pinned tab from an old notification) turns itself
// into the live page in the same tab when the brief helper is running. Never opens a new tab.
const livePort = (document.querySelector('[data-port]') || {dataset: {port: '8765'}}).dataset.port;
const isLive = p => location.protocol === 'http:' && location.port === p;
const livePath = () => /latest\.html$/.test(location.pathname) || location.protocol === 'http:' ? ''
  : 'pages/' + location.pathname.split('/').pop();
const goLive = () => location.replace('http://127.0.0.1:' + livePort + '/' + livePath());
const tryLive = () => fetch('http://127.0.0.1:' + livePort + '/ping', {mode: 'no-cors', cache: 'no-store'}).then(goLive);
if (location.protocol === 'file:') { tryLive().catch(() => {}); setInterval(() => tryLive().catch(() => {}), 60000); }
const liveButton = text => {
  const b = document.createElement('button'); b.className = 'cbtn ghost'; b.textContent = text;
  b.addEventListener('click', e => { e.preventDefault(); tryLive().catch(() => location.reload()); });
  return b;
};
// Move to Trash for newsletter tabs: works on the live page (http://127.0.0.1:<port>/)
document.querySelectorAll('.clean:not(.swap)').forEach(bar => {
  const d = bar.dataset, btn = bar.querySelector('button'), msg = bar.querySelector('.msg'), small = bar.querySelector('small');
  if (!isLive(d.port)) {
    msg.textContent = 'Want to clear these ' + d.n + ' emails?';
    small.textContent = 'The brief helper isn\'t answering. Run: local-ai start, then refresh.';
    btn.replaceWith(liveButton('Refresh')); return;
  }
  const hint = small.textContent;
  const call = action => fetch('/api/' + action, {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({date: d.date, group: d.group, key: d.key})}).then(r => r.json());
  const show = s => {
    btn.disabled = false;
    if (s.error) { msg.textContent = 'That didn\'t work.'; small.textContent = s.error; btn.textContent = 'Try again'; btn.dataset.a = s.state === 'cleared' ? 'undo' : 'clear'; return; }
    if (s.state === 'cleared') {
      msg.textContent = 'Moved ' + s.moved + ' ' + d.group + ' email' + (s.moved === 1 ? '' : 's') + ' to Trash.';
      small.textContent = 'They leave Mimestream on its next sync. The summary stays here.';
      btn.textContent = 'Undo'; btn.className = 'cbtn ghost'; btn.dataset.a = 'undo';
    } else {
      msg.textContent = 'Done with today\'s ' + s.count + ' ' + d.group + ' email' + (s.count === 1 ? '' : 's') + '?';
      small.textContent = s.note || hint;
      btn.textContent = 'Move ' + s.count + ' to Trash'; btn.className = 'cbtn'; btn.dataset.a = 'clear';
    }
  };
  btn.dataset.a = 'clear';
  call('status').then(show).catch(() => {});
  btn.addEventListener('click', () => {
    btn.disabled = true; btn.textContent = 'Working...';
    call(btn.dataset.a).then(show).catch(() => show({error: 'The brief helper is not answering.'}));
  });
});
// Switch to a better model (and Undo): runs in the background in the brief helper
document.querySelectorAll('.swap').forEach(bar => {
  const d = bar.dataset, btn = bar.querySelector('button'), msg = bar.querySelector('.msg'), small = bar.querySelector('small');
  if (!isLive(d.port)) {
    small.textContent = 'The brief helper isn\'t answering. Run: local-ai start, then refresh.';
    btn.replaceWith(liveButton('Refresh')); return;
  }
  const hint = small.textContent, ask = msg.textContent;
  const call = action => fetch('/api/model-' + action, {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({date: d.date, role: d.role, key: d.key})}).then(r => r.json());
  let timer = null;
  const show = s => {
    clearTimeout(timer); btn.disabled = false;
    if (s.error) { msg.textContent = 'That didn\'t work.'; small.textContent = s.error; btn.textContent = 'Try again'; return; }
    if (s.state === 'working') {
      msg.textContent = (s.last === 'undo' || btn.dataset.a === 'undo' ? 'Switching back...' : 'Switching to ' + d.label + '...');
      small.textContent = 'Loading and testing the model in oMLX. This can take a minute or two.';
      btn.disabled = true; btn.textContent = 'Working...';
      timer = setTimeout(() => call('status').then(show).catch(() => {}), 4000); return;
    }
    if (s.state === 'switched') {
      msg.textContent = 'Now using ' + d.label + ' for ' + d.job + '.'; small.textContent = s.msg || '';
      btn.textContent = 'Undo'; btn.className = 'cbtn ghost'; btn.dataset.a = 'undo'; return;
    }
    if (s.state === 'error') { msg.textContent = 'The switch didn\'t happen.'; small.textContent = s.msg; btn.textContent = 'Try again'; btn.className = 'cbtn'; btn.dataset.a = s.last || 'switch'; return; }
    msg.textContent = s.last === 'undo' ? 'Switched back. ' + ask : ask; small.textContent = s.last === 'undo' ? (s.msg || hint) : hint;
    btn.textContent = 'Switch'; btn.className = 'cbtn'; btn.dataset.a = 'switch';
  };
  btn.dataset.a = 'switch';
  call('status').then(show).catch(() => {});
  btn.addEventListener('click', () => {
    btn.disabled = true; btn.textContent = 'Working...';
    call(btn.dataset.a).then(show).catch(() => show({error: 'The brief helper is not answering.'}));
  });
});
// a pinned tab picks up a new brief when you come back to it
const loaded = Date.now();
addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && Date.now() - loaded > 10 * 60 * 1000) location.reload();
});
"""

CSS = """
:root{--bg:#f4f1ea;--card:#fffdf8;--fg:#1c1d21;--muted:#6b6d76;--line:#e6e1d6;--accent:#e2702a;
--accent-soft:#fbe6d6;--navy:#1f2a44;--navy-fg:#f4efe6;--good:#2f7d5b;--warn:#b4231f;--shadow:0 1px 2px rgba(20,20,30,.05),0 6px 20px rgba(20,20,30,.05)}
@media (prefers-color-scheme:dark){:root{--bg:#121318;--card:#1b1d24;--fg:#ececf1;--muted:#9a9ca8;--line:#2a2d36;
--accent:#ff9a55;--accent-soft:#3a2a20;--navy:#0f1626;--navy-fg:#e9e4da;--good:#5cc49a;--warn:#ff6b5e;--shadow:none}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif}
a{color:inherit;text-decoration-color:var(--line);text-underline-offset:3px}
a:hover{color:var(--accent)}
header{background:var(--navy);color:var(--navy-fg);padding:28px 16px 22px;position:relative;overflow:hidden}
header:after{content:"";position:absolute;right:-60px;top:-120px;width:320px;height:320px;border-radius:50%;
background:radial-gradient(circle,rgba(255,138,61,.55),rgba(255,138,61,0) 70%);pointer-events:none}
header .in,main{max-width:1180px;margin:0 auto}
.top{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap;position:relative;z-index:1}
.kicker{font-size:13px;letter-spacing:.12em;text-transform:uppercase;color:#ffb37a;font-weight:600}
h1{margin:4px 0 0;font-size:30px;line-height:1.15;font-weight:700}
.past{display:flex;gap:6px;flex-wrap:wrap}
.past a{font-size:13px;padding:5px 10px;border-radius:999px;background:rgba(255,255,255,.08);text-decoration:none}
.past a.on{background:#ff8a3d;color:#1f2a44;font-weight:600}
.chips{display:flex;gap:10px;margin-top:18px;flex-wrap:wrap;position:relative;z-index:1}
.chip{background:rgba(255,255,255,.08);border-radius:12px;padding:8px 14px;display:flex;align-items:baseline;gap:8px}
.chip b{font-size:22px}.chip span{font-weight:600}.chip i{font-style:normal;opacity:.7;font-size:13px}
main{padding:20px 16px 48px}
.grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.15fr);gap:18px;align-items:start}
.col{display:flex;flex-direction:column;gap:18px;min-width:0}
@media (max-width:900px){.grid{grid-template-columns:minmax(0,1fr)}}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;box-shadow:var(--shadow);overflow:hidden}
.card h2{margin:0;padding:14px 18px 0;font-size:13px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
.card .body{padding:8px 18px 16px}
.card.alert{border-color:var(--warn);margin-bottom:18px}.card.alert h2{color:var(--warn)}
.card.glance{background:linear-gradient(135deg,var(--accent-soft),var(--card) 60%)}
.card.glance p{font-size:17.5px;line-height:1.6;margin:8px 0}
.lead{color:var(--muted);margin:6px 0 10px}.next{color:var(--muted);font-size:14px;margin:12px 0 0}
ul{padding-left:18px;margin:8px 0}li{margin:0 0 10px}
h3{font-size:15px;margin:16px 0 6px}
em{color:var(--muted);font-style:normal;font-size:13px}
.agenda{list-style:none;padding:0;margin:4px 0 0;position:relative}
.agenda:before{content:"";position:absolute;left:58px;top:6px;bottom:6px;width:2px;background:var(--line)}
.ev{display:flex;gap:26px;margin:0;padding:8px 0}
.ev .when{width:46px;flex:none;text-align:right;font-variant-numeric:tabular-nums;line-height:1.25}
.ev .t1{display:block;font-weight:700}.ev .t2{display:block;font-size:12px;color:var(--muted)}
.ev .what{position:relative;padding-left:4px}
.ev .what:before{content:"";position:absolute;left:-18px;top:7px;width:10px;height:10px;border-radius:50%;
background:var(--accent);box-shadow:0 0 0 3px var(--card)}
.ev.allday .what:before{background:var(--good)}.ev.tent .what{opacity:.7}
.ev.allday .t1{font-size:12px;font-weight:600;color:var(--good)}
.tabs{display:flex;gap:4px;flex-wrap:wrap;border-bottom:1px solid var(--line);margin:6px 0 10px}
.tab{font:inherit;font-size:14px;background:none;border:0;color:var(--muted);padding:8px 10px;cursor:pointer;
border-bottom:2px solid transparent;margin-bottom:-1px}
.tab.on{color:var(--fg);border-bottom-color:var(--accent);font-weight:600}
.badge{display:inline-block;margin-left:6px;min-width:20px;padding:0 6px;border-radius:999px;background:var(--accent-soft);
color:var(--accent);font-size:12px;font-weight:700;text-align:center}
.pane{display:none}.pane.on{display:block}
.card.mail .pane[data-i="0"] li strong{color:var(--fg)}
.tbl{overflow-x:auto}table{border-collapse:collapse;font-size:13.5px;width:100%}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);white-space:nowrap}th{color:var(--muted)}
pre{background:var(--bg);border:1px solid var(--line);padding:10px 12px;border-radius:8px;overflow-x:auto;font-size:13px}
code{font-size:13px}
.clean{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:10px 12px;margin:0 0 12px;border:1px solid var(--line);
border-radius:10px;background:var(--accent-soft)}
.clean p{margin:0;flex:1;min-width:180px;font-size:14px}.clean small{display:block;color:var(--muted);font-size:12px}
.cbtn{border:1px solid var(--accent);border-radius:8px;padding:8px 14px;font:600 14px/1.2 inherit;font-family:inherit;
background:var(--accent);color:#fff;cursor:pointer;text-decoration:none;white-space:nowrap}
.cbtn.ghost{background:transparent;color:var(--accent)}.cbtn:disabled{opacity:.6;cursor:default}
.status{display:flex;gap:10px;align-items:flex-start;padding:10px 14px;margin-bottom:18px;border-radius:12px;
border:1px solid var(--line);background:var(--card);font-size:14px}
.status p,.status ul{margin:0 0 4px}.status .dot{flex:none;width:10px;height:10px;border-radius:50%;margin-top:6px;background:var(--good)}
.status.bad{border-color:var(--warn)}.status.bad .dot{background:var(--warn)}
footer{color:var(--muted);font-size:13px;margin-top:22px;text-align:center}
"""
