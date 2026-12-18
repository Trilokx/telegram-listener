#!/usr/bin/env python3
"""Telegram Listener showcase asset builder.

Renders HTML/CSS/SVG sources with headless Google Chrome into PNG files and
combines workflow frames into the animated demo GIF with ffmpeg.

Usage:
    python3 build.py      # writes banner/social-preview/icon/workflow/demo into ../
    python3 build.py html # only writes the generated HTML files into src/html/

All visuals are illustrative and use fictional demo data. The Telegram glyph
comes from Simple Icons (CC0 1.0); see brand/NOTICE.md.
"""
import os, subprocess, shutil, sys

SRC = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.dirname(SRC)
KEY = "telegram-listener"
HTML = os.path.join(SRC, "html")
FRAMES = os.path.join(SRC, "frames")
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
FFMPEG = os.environ.get("FFMPEG") or shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
os.makedirs(HTML, exist_ok=True)

# Simple Icons (CC0 1.0) path, viewBox 0 0 24 24 — from simple-icons@16.41.0
SI = {
    "telegram": open(os.path.join(SRC, "brand/simple-icons-telegram.svg")).read().split('d="')[1].split('"')[0],
}

IC = {
    "server": '<rect x="3" y="4" width="18" height="6.5" rx="2"/><rect x="3" y="13.5" width="18" height="6.5" rx="2"/><path d="M7 7.25h.01M7 16.75h.01"/>',
    "bot": '<path d="M12 3v3M5 8h14a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2zM9 13h.01M15 13h.01"/>',
    "plug": '<path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4"/>',
    "doc": '<path d="M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6"/>',
    "lock": '<rect x="4.5" y="10.5" width="15" height="10" rx="2.5"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5M12 15v2"/>',
    "shield": '<path d="M12 3l8 3v6c0 4.5-3.2 8-8 9-4.8-1-8-4.5-8-9V6z"/><path d="m9 12 2 2 4-4"/>',
    "db": '<path d="M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    "send": '<path d="M21 3 10 14M21 3l-7 18-4-7-7-4z"/>',
    "chart": '<path d="M4 20V10M10 20V4M16 20v-7M21 20H3"/>',
    "eye": '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    "globe": '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.4 2.4 3.4 5.3 3.4 8.5s-1 6.1-3.4 8.5c-2.4-2.4-3.4-5.3-3.4-8.5s1-6.1 3.4-8.5z"/>',
    "gauge": '<path d="M4 16a8 8 0 1 1 16 0M12 16l4-5M7 19.5h10"/>',
    "layers": '<path d="m12 3 9 5-9 5-9-5zM3 13l9 5 9-5"/>',
    "wave": '<circle cx="8" cy="12" r="2"/><path d="M13 7.5a6 6 0 0 1 0 9M16.5 4.5a10.5 10.5 0 0 1 0 15"/>',
    "arrow": '<path d="M5 12h14m-5-5 5 5-5 5"/>',
}
def ic(n, s=22, sw=1.7):
    return f'<svg class="ic" width="{s}" height="{s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="{sw}" stroke-linecap="round" stroke-linejoin="round">{IC[n]}</svg>'
def si(n, s=22):
    return f'<svg class="ic" width="{s}" height="{s}" viewBox="0 0 24 24" fill="currentColor"><path d="{SI[n]}"/></svg>'

# ------------------------------------------------------------------ per-project config
def k(t): return f'<i class="k">{t}</i>'
def s_(t): return f'<i class="s">{t}</i>'
def n_(t): return f'<i class="n">{t}</i>'
def c_(t): return f'<i class="c">{t}</i>'

CFG = {
"telegram-listener": dict(
  title="Telegram Listener",
  tag="Authenticated Telegram ingest, a durable pipeline and MCP access for the channels you choose.",
  chips=["MTProto gateway", "Authenticated webhooks", "Retention controls", "MCP server"],
  a="#38b6f0", b="#7aa2ff", bg1="#0a111b", bg2="#0f1a29", ink="#04131f",
  flow_title="From channel message to agent-readable briefing.",
  nodes=[("MTProto gateway", "One user session · 127.0.0.1", "tg"), ("Authenticated ingest", "Bearer-token webhook", "lock"),
         ("Intel pipeline", "Dedup · stories · scoring", "layers"), ("Retention", "Scheduled cleanup", "clock"), ("MCP server", "stdio · agent tools", "bot")],
  lp_title="POST /ingest", lp_tag="gateway → pipeline",
  lp=[(0, c_("# 1 · gateway receives a live event from a monitored channel")),
      (1, c_("# 2 · forwards it as an authenticated webhook")),
      (1, f'POST /ingest HTTP/1.1'), (1, f'Authorization: Bearer {s_("••••••••")}'), (1, ""),
      (1, "{"),
      (1, f'  {k(chr(34)+"source_id"+chr(34))}: {s_(chr(34)+"demo-channel-01"+chr(34))},'),
      (1, f'  {k(chr(34)+"message_hash"+chr(34))}: {s_(chr(34)+"9f2c…e41a"+chr(34))},'),
      (1, f'  {k(chr(34)+"text"+chr(34))}: {s_(chr(34)+"Example: release notes for v1.2 are live"+chr(34))},'),
      (1, f'  {k(chr(34)+"sent_at"+chr(34))}: {s_(chr(34)+"2026-01-01T12:00:00Z"+chr(34))}'),
      (1, "}"), (2, ""),
      (2, c_("# 3 · dedup on (source_id, message_hash) → story → score")),
      (3, c_("# 4 · daily cleanup ages out old messages per retention config"))],
  rp_title="briefing_draft", rp_tag="MCP tool result",
  rp=[(4, c_("// 5 · agent reads the result through the MCP server")),
      (4, "{"), (4, f'  {k(chr(34)+"group"+chr(34))}: {s_(chr(34)+"demo-group"+chr(34))},'),
      (4, f'  {k(chr(34)+"stories"+chr(34))}: [{{'),
      (4, f'    {k(chr(34)+"headline"+chr(34))}: {s_(chr(34)+"Example: v1.2 release announced"+chr(34))},'),
      (4, f'    {k(chr(34)+"sources"+chr(34))}: {n_("2")}, {k(chr(34)+"duplicates_merged"+chr(34))}: {n_("1")},'),
      (4, f'    {k(chr(34)+"score"+chr(34))}: {n_("0.82")}'),
      (4, "  }],"),
      (4, f'  {k(chr(34)+"retention_days"+chr(34))}: {n_("30")}'),
      (4, "}")],
  foot="Illustrative visual · fictional demo data · Telegram mark: Simple Icons (CC0); not affiliated with or endorsed by Telegram"),
}[KEY]
C = CFG

# ------------------------------------------------------------------ marks
def mark_inner():
    arcs = "".join(f'<path d="M{176+r*0.7071:.1f} {256-r*0.7071:.1f} A{r} {r} 0 0 1 {176+r*0.7071:.1f} {256+r*0.7071:.1f}" fill="none" stroke="url(#mg)" stroke-width="{w}" stroke-linecap="round" stroke-opacity="{o}"/>' for r,w,o in [(80,26,1),(138,26,.7),(196,26,.45)])
    return f'<circle cx="176" cy="256" r="34" fill="url(#mg)"/>{arcs}'
def mark_svg(size, tile=True):
    defs = f'<defs><linearGradient id="mg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{C["a"]}"/><stop offset="1" stop-color="{C["b"]}"/></linearGradient><linearGradient id="tg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{C["bg2"]}"/><stop offset="1" stop-color="{C["bg1"]}"/></linearGradient></defs>'
    t = f'<rect width="512" height="512" rx="112" fill="url(#tg)"/><rect x="2" y="2" width="508" height="508" rx="110" fill="none" stroke="#fff" stroke-opacity=".10" stroke-width="4"/>' if tile else ""
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 512 512">{defs}{t}{mark_inner()}</svg>'

def motif():
    a, b = C["a"], C["b"]
    arcs = "".join(f'<path d="M{100+r*0.7071:.1f} {280-r*0.7071:.1f} A{r} {r} 0 0 1 {100+r*0.7071:.1f} {280+r*0.7071:.1f}" fill="none" stroke="{a}" stroke-width="5" stroke-opacity="{o}" stroke-linecap="round"/>' for r,o in [(70,.9),(130,.55),(190,.3)])
    cards = "".join(f'<g transform="translate({330+i*20},{y})"><rect width="200" height="64" rx="16" fill="#0e1a2b" stroke="{a}" stroke-opacity="{.6-i*.12}"/><rect x="20" y="20" width="{w}" height="9" rx="4.5" fill="{a}" fill-opacity=".7"/><rect x="20" y="38" width="{w-40}" height="9" rx="4.5" fill="#fff" fill-opacity=".25"/></g>' for i,(y,w) in enumerate([(130,140),(228,150),(326,120)]))
    flow = f'<path d="M150 280C230 280 260 162 330 162M150 280H330M150 280C230 280 260 358 330 358" stroke="{a}" stroke-opacity=".45" stroke-width="2.5" fill="none" stroke-dasharray="6 8"/>'
    return f'<circle cx="100" cy="280" r="26" fill="url(#mg)"/>{arcs}{flow}{cards}'

# ------------------------------------------------------------------ pages
FONT = "@font-face{font-family:Geist;src:url('../fonts/geist-latin-wght-normal.woff2') format('woff2');font-weight:100 900}"
BASE = FONT + """
*{box-sizing:border-box;margin:0;padding:0}
html,body{overflow:hidden}
body{font-family:Geist,ui-sans-serif,system-ui,sans-serif;color:#eef2fb;-webkit-font-smoothing:antialiased;letter-spacing:-.01em}
.mono,.code{font-family:ui-monospace,'SF Mono',Menlo,monospace}
"""
def bgcss(w, h):
    return f"""body{{width:{w}px;height:{h}px;background:radial-gradient({w*.55}px {h*.8}px at 80% 45%,{C['a']}2e,transparent 70%),radial-gradient({w*.5}px {h*.7}px at 85% 100%,{C['b']}26,transparent 70%),linear-gradient(135deg,{C['bg2']},{C['bg1']} 70%);position:relative}}
body:before{{content:"";position:absolute;inset:0;background-image:linear-gradient(#8ab7c9 1px,transparent 1px),linear-gradient(90deg,#8ab7c9 1px,transparent 1px);background-size:48px 48px;opacity:.045}}"""

def hero(w, h, u, tscale):
    chips = "".join(f'<span>{t}</span>' for t in C["chips"])
    return f"""<!doctype html><meta charset=utf-8><style>{BASE}{bgcss(w,h)}
.wrap{{position:absolute;left:{110*u}px;top:0;bottom:0;width:{(w-110*u)*0.54}px;display:flex;flex-direction:column;justify-content:center;gap:{26*u}px}}
.mk{{width:{84*u}px;height:{84*u}px}}
h1{{font-size:{104*u*tscale}px;line-height:1.0;font-weight:680;letter-spacing:-.035em;background:linear-gradient(100deg,#fff 30%,{C['a']});-webkit-background-clip:text;color:transparent}}
p{{font-size:{34*u*tscale}px;line-height:1.28;color:#b8c3dc;font-weight:420;max-width:{(w-110*u)*0.52}px;text-wrap:balance}}
.chips{{display:flex;flex-wrap:wrap;gap:{10*u}px}}
.chips span{{font-size:{18*u}px;padding:{6*u}px {14*u}px;border-radius:99px;border:1px solid {C['a']}55;color:#d9e6fb;background:#ffffff0a;font-weight:500}}
.art{{position:absolute;right:{70*u}px;top:50%;width:{560*u}px;height:{560*u}px;margin-top:{-280*u}px}}
.art svg{{width:100%;height:100%;font-family:Geist,sans-serif}}
.chips.hide{{display:none}}
</style><body>
<div class=wrap><div class=mk>{mark_svg(84*u)}</div><h1>{C['title']}</h1><p>{C['tag']}</p><div class="chips {'hide' if tscale>1 else ''}">{chips}</div></div>
<div class=art><svg viewBox="0 0 560 560"><defs><linearGradient id="mg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{C['a']}"/><stop offset="1" stop-color="{C['b']}"/></linearGradient></defs>{motif()}</svg></div>
</body>"""

def icon_page():
    return f"<!doctype html><meta charset=utf-8><style>*{{margin:0}}html,body{{width:512px;height:512px;background:transparent;overflow:hidden}}</style><body>{mark_svg(512)}</body>"

def workflow_page():
    nodes = C["nodes"]; N = len(nodes)
    ncards = ""
    for i, (t, sub, icn) in enumerate(nodes):
        icon_html = si("telegram", 26) if icn == "tg" else ic(icn, 26)
        arrow = f'<div class="arr" data-s="{i+1}">{ic("arrow",26)}</div>' if i < N-1 else ""
        ncards += f'<div class="node" data-i="{i}"><div class="ni">{icon_html}</div><div class="nt">{t}</div><div class="ns">{sub}</div></div>{arrow}'
    def panel(title, tag, lines):
        body = "".join(f'<div class="ln" data-s="{st}">{t or "&nbsp;"}</div>' for st, t in lines)
        return f'<div class="panel"><div class="ph"><i></i><i></i><i></i><b>{title}</b><em>{tag}</em></div><pre class="code">{body}</pre></div>'
    mx = N  # final step
    return f"""<!doctype html><meta charset=utf-8><style>{BASE}{bgcss(1600,900)}
.hd{{position:absolute;left:70px;right:70px;top:46px;display:flex;align-items:center;gap:20px}}
.hd .m{{width:56px;height:56px}} .hd b{{font-size:30px;font-weight:650;letter-spacing:-.02em}} .hd span{{font-size:25px;color:#9fb0cf;margin-left:6px}}
.hd .pill{{margin-left:auto;font-size:17px;padding:7px 16px;border:1px solid {C['a']}55;border-radius:99px;color:#cfe0f7;background:#ffffff0a}}
.flow{{position:absolute;left:70px;right:70px;top:140px;height:200px;display:flex;align-items:center}}
.node{{flex:1;height:190px;border-radius:22px;background:#ffffff08;border:1px solid #ffffff1f;padding:22px 20px;display:flex;flex-direction:column;gap:8px;transition:none;opacity:.55}}
.node .ni{{width:50px;height:50px;border-radius:14px;display:grid;place-items:center;color:{C['a']};background:{C['a']}18;border:1px solid {C['a']}44;margin-bottom:6px}}
.node .nt{{font-size:24px;font-weight:620;letter-spacing:-.015em}} .node .ns{{font-size:16.5px;color:#a3b2cc;line-height:1.35}}
.node.on{{opacity:1;background:{C['a']}1c;border-color:{C['a']};box-shadow:0 0 0 4px {C['a']}22,0 18px 50px -18px {C['a']}88}}
.node.done{{opacity:1}}
.arr{{width:52px;display:grid;place-items:center;color:{C['a']};opacity:0}}
.arr.v{{opacity:.85}}
.panels{{position:absolute;left:70px;right:70px;top:372px;bottom:96px;display:grid;grid-template-columns:1fr 1fr;gap:26px}}
.panel{{border-radius:20px;background:#070b16f2;border:1px solid #ffffff1a;overflow:hidden;display:flex;flex-direction:column}}
.ph{{display:flex;align-items:center;gap:8px;padding:14px 20px;border-bottom:1px solid #ffffff12;background:#ffffff08}}
.ph i{{width:12px;height:12px;border-radius:50%;background:#ffffff26}} .ph b{{margin-left:10px;font-size:17px;font-weight:600;color:#e3ecfb}} .ph em{{margin-left:auto;font-style:normal;font-size:15px;color:{C['a']}}}
pre{{padding:16px 22px;font-size:16.5px;line-height:1.5;color:#d7e0f1;white-space:pre;overflow:hidden}}
.ln{{visibility:hidden;min-height:1.5em}} .ln.v{{visibility:visible}}
.k{{color:#9bbcff;font-style:normal}} .s{{color:#9be3b5;font-style:normal}} .n{{color:#ffcf8a;font-style:normal}} .c{{color:#6f80a0;font-style:normal}}
.ft{{position:absolute;left:70px;right:70px;bottom:36px;font-size:16.5px;color:#8798b8;display:flex;justify-content:space-between}}
</style><body>
<div class=hd><div class=m>{mark_svg(56)}</div><b>{C['title']}</b><span>{C['flow_title']}</span><div class=pill>illustrative · fictional data</div></div>
<div class=flow>{ncards}</div>
<div class=panels>{panel(C['lp_title'], C['lp_tag'], C['lp'])}{panel(C['rp_title'], C['rp_tag'], C['rp'])}</div>
<div class=ft><span>{C['foot']}</span></div>
<script>
const N={N}, MX={mx};
const q=new URLSearchParams(location.hash.slice(1)); const s=q.has('s')?+q.get('s'):MX;
document.querySelectorAll('.ln').forEach(e=>{{if(+e.dataset.s<=s)e.classList.add('v')}});
document.querySelectorAll('.node').forEach(e=>{{const i=+e.dataset.i; if(s>=MX)e.classList.add('done'); else if(i===s)e.classList.add('on'); else if(i<s)e.classList.add('done');}});
document.querySelectorAll('.arr').forEach(e=>{{if(+e.dataset.s<=s)e.classList.add('v')}});
</script></body>"""

# ------------------------------------------------------------------ render
def shot(html_name, out, w, h, frag=""):
    # headless Chrome screenshot; window height padded to avoid the viewport shrink quirk
    cmd = [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
           "--allow-file-access-from-files", "--default-background-color=00000000",
           f"--window-size={w},{h}", f"--screenshot={out}", f"file://{os.path.join(HTML, html_name)}{frag}"]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)

def write(name, html):
    with open(os.path.join(HTML, name), "w", encoding="utf-8") as handle:
        handle.write(html)

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "html":
        write("banner.html", hero(1600, 800, 1.0, 1.0))
        write("social-preview.html", hero(1280, 640, 0.8, 1.12))
        write("icon.html", icon_page()); write("workflow.html", workflow_page())
        return
    write("banner.html", hero(1600, 800, 1.0, 1.0))
    write("social-preview.html", hero(1280, 640, 0.8, 1.12))
    write("icon.html", icon_page()); write("workflow.html", workflow_page())
    shot("banner.html", f"{OUT}/banner.png", 1600, 800)
    shot("social-preview.html", f"{OUT}/social-preview.png", 1280, 640)
    shot("icon.html", f"{OUT}/icon.png", 512, 512)
    shot("workflow.html", f"{OUT}/workflow.png", 1600, 900)
    open(os.path.join(SRC, "brand/mark.svg"), "w", encoding="utf-8").write(mark_svg(512))
    # demo.gif: silent loop, stepping through the workflow
    os.makedirs(FRAMES, exist_ok=True)
    nsteps = len(C["nodes"]) + 1
    for i in range(nsteps):
        shot("workflow.html", f"{FRAMES}/f{i:02d}.png", 1600, 900, f"#s={i}")
    # each step 1.1s, final step held 2.6s
    lst = os.path.join(FRAMES, "list.txt")
    with open(lst, "w") as f:
        for i in range(nsteps):
            f.write(f"file 'f{i:02d}.png'\nduration {2.6 if i==nsteps-1 else 1.1}\n")
        f.write(f"file 'f{nsteps-1:02d}.png'\n")
    pal = os.path.join(FRAMES, "pal.png")
    vf = "scale=960:-1:flags=lanczos"
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "concat", "-i", lst, "-vf", f"{vf},palettegen=max_colors=96", pal], check=True)
    subprocess.run([FFMPEG, "-y", "-loglevel", "error", "-f", "concat", "-i", lst, "-i", pal, "-lavfi", f"{vf}[x];[x][1:v]paletteuse=dither=bayer:bayer_scale=4", "-loop", "0", f"{OUT}/demo.gif"], check=True)
    shutil.rmtree(FRAMES)
    for f in ("banner.png", "social-preview.png", "icon.png", "workflow.png", "demo.gif"):
        print(f, os.path.getsize(os.path.join(OUT, f)))

if __name__ == "__main__":
    main()
