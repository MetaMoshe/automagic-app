#!/usr/bin/env python3
"""Build the static portfolio site.

Takes the artifact HTML in src/ (copied verbatim from the published
claude.ai artifacts), adds a shared top navigation bar and a "more case
studies" strip, rewrites artifact links to in-site paths, and writes the
result to public/. Run:  python3 build.py
"""
import os, pathlib, re, shutil

ROOT = pathlib.Path(__file__).parent
SRC, OUT = ROOT / "src", ROOT / "public"

# slug, source file, nav label, artifact id (for link rewriting; None = not an artifact), blurb
PAGES = [
    ("work", "home.html", "Portfolio", None, "Featured case studies and every client at a glance"),
    ("clients", "portfolio.html", "Clients", "Xwe1YVfH51s8fDtv4XzFEv",
     "The full profile of every engagement"),
    ("hunter", "hunter.html", "Hunter Executive", "TLYDnbsNc4ojm2kMQSThz9",
     "Executive search · discovery findings and the PESA platform"),
    ("zugi", "zugi.html", "Zugi.ai", "H8UgAvWC9srxh36TgemtzZ",
     "Private markets · AI investment reasoning, end to end"),
]
CASES = ("hunter", "zugi")

def href(slug):
    return "/" if not slug else f"/{slug}/"

LOGO = '<svg viewBox="0 0 56 56" aria-hidden="true"><rect width="56" height="56" rx="10" fill="#8EE0C2"/><circle cx="23" cy="32" r="11" fill="none" stroke="#051715" stroke-width="7"/><rect x="31" y="16" width="7" height="27" fill="#051715"/><rect x="42" y="8" width="6" height="6" fill="#051715"/></svg>'

CSS = """<style id="am-nav-css">
:root{--am-nav-h:56px}
html{scroll-padding-top:calc(var(--am-nav-h) + 24px)!important}
.am-nav{position:sticky;top:0;z-index:40;background:var(--navy-deep,#2C3C53);color:#F4F7FA;border-bottom:1px solid rgba(255,255,255,.12);padding-top:env(safe-area-inset-top,0px)}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]) .am-nav{background:#0B1018}}
:root[data-theme="dark"] .am-nav{background:#0B1018}
.am-nav-in{max-width:1180px;margin:0 auto;height:var(--am-nav-h);display:flex;align-items:center;gap:20px;padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
.am-home{display:flex;align-items:center;gap:9px;color:inherit;text-decoration:none;font-family:var(--font-display);font-weight:600;font-size:16px;white-space:nowrap;flex:none}
.am-home svg{width:24px;height:24px}
.am-wm{display:block;height:34px;width:auto}
.am-links{display:flex;gap:4px;overflow-x:auto;scrollbar-width:none;margin-left:auto;min-width:0}
.am-links::-webkit-scrollbar{display:none}
.am-links a{font-family:var(--font-body);font-size:14px;font-weight:500;color:#C5D0DC;text-decoration:none;padding:7px 12px;border-radius:999px;white-space:nowrap}
.am-links a:hover{color:#fff;background:rgba(255,255,255,.08)}
.am-links a.am-cta{color:#1F2B3D;background:#B6E6F0;font-weight:600}
.am-links a.am-cta:hover{background:#D3F0F6;color:#1F2B3D}
@media (max-width:640px){.am-home span{display:none}.am-wm{height:28px}.am-nav-in{gap:10px}.am-links a{font-size:13px;padding:6px 10px}}
.band .topbar .brand{display:none}
.band .topbar{justify-content:flex-start;padding-block:18px 0}
@media (max-width:640px){.am-links a{padding:6px 8px}}
.rail{top:calc(var(--am-nav-h) + 24px)!important;max-height:calc(100vh - var(--am-nav-h) - 48px)!important}
.proj{scroll-margin-top:calc(var(--am-nav-h) + 24px)!important}
.am-more{border-top:1px solid var(--line);padding-block:40px 8px}
.am-more h2{font-family:var(--font-display);font-size:22px;margin:0 0 16px;color:var(--navy-deep)}
.am-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.am-card{display:block;text-decoration:none;border:1px solid var(--line);border-radius:12px;background:var(--surface);padding:16px 18px;min-width:0}
.am-card:hover{border-color:var(--navy)}
.am-card b{display:block;font-family:var(--font-display);font-size:17px;color:var(--navy-deep);margin-bottom:4px}
.am-card span{font-size:13.5px;color:var(--muted);line-height:1.45}
.am-legal{font-size:13px;color:var(--muted);margin:18px 0 0}.am-legal a{color:var(--cyan-ink)}
.am-card i{font-style:normal;display:block;margin-top:10px;font-family:var(--font-mono);font-size:11.5px;letter-spacing:.08em;text-transform:uppercase;color:var(--cyan-ink)}
</style>"""


WORDMARK = SRC / "brand" / "wordmark-light.svg"


def logo():
    if WORDMARK.exists():
        return '<img class="am-wm" src="/brand/wordmark-light.svg" alt="Automagic Consulting" width="155" height="34">'
    return LOGO + "<span>Automagic Consulting</span>"


WEBSITE = "/"
BOOK_CALL = "mailto:hello@automagic.agency?subject=Book%20a%20call"
EMAIL_OLD, EMAIL = "hello@moshedavid.xyz", "hello@automagic.agency"


def nav(active):
    return (f'<nav class="am-nav" aria-label="Site"><div class="am-nav-in">'
            f'<a class="am-home" href="/work/" aria-label="Automagic portfolio home">{logo()}</a>'
            f'<div class="am-links"><a href="{WEBSITE}">Return to website</a>'
            f'<a class="am-cta" href="{BOOK_CALL}" data-am-book>Book a Call</a></div></div></nav>')


def more(active):
    picks = [p for p in PAGES if p[0] in CASES and p[0] != active]
    picks += [p for p in PAGES if p[0] in ("work", "clients") and p[0] != active]
    cards = "".join(
        f'<a class="am-card" href="{href(s)}"><b>{label}</b><span>{blurb}</span>'
        f'<i>{"Read the case study" if s in CASES else "Open"} →</i></a>'
        for s, _, label, _, blurb in picks)
    return (f'<div class="wrap am-more"><h2>Keep exploring</h2><div class="am-cards">{cards}</div>'
            f'<p class="am-legal">Confidential. Shared under the <a href="/terms/">Terms of Access</a>; '
            f'please do not copy or share.</p></div>')


DROP_HUNTER = ["business-case", "investment-summary", "next-steps", "p-summary", "p-engagement-model",
               "p-fixed-costs", "p-running-and-third-party-costs-paid-by-hunter", "p-terms"]


def must(html, old, new):
    assert old in html, "Hunter clean-up: text not found: " + old[:60]
    return html.replace(old, new)


def clean_hunter(html):
    """Public version of the Hunter report: drop commercial terms and confidential labels."""
    for sid in DROP_HUNTER:
        html, n = re.subn(r'<section class="sec[^"]*" id="%s".*?</section>\s*' % sid, "", html, flags=re.S)
        assert n == 1, sid
        html = re.sub(r'<li><a href="#%s">.*?</a></li>' % sid, "", html)
    html, n = re.subn(r'<div class="part" id="proposal">.*?</div>\s*', "", html, flags=re.S)
    assert n == 1
    html, n = re.subn(r'<h5>Stage 1 proposal</h5>\s*<ol>\s*</ol>\s*', "", html)
    assert n == 1
    html = must(html, '<p class="kicker">Part three</p>', '<p class="kicker">Part two</p>')
    html, n = re.subn(r'<p class="note">.*?</p>',
        '<p class="note">This case study presents the Discovery Findings report Automagic delivered to Hunter Executive, '
        'with commercial terms removed. The PESA platform it proposed was then built and rolled out in three waves.</p>',
        html, count=1, flags=re.S)
    assert n == 1
    html = must(html, "Client report · Confidential", "Client case study · AI transformation")
    html = must(html, "Prepared 10 November 2026 · Confidential", "Published November 2026")
    html = must(html, "how Stage 1 is scoped, sequenced and priced", "how Stage 1 was scoped and sequenced")
    html, n = re.subn(r'<p><strong>The case and the cost\.</strong>.*?</p>',
        '<p><strong>The case.</strong> Stage 1 returns about 7 hours a week to each of 12 users and about three extra '
        'mandates a year, and on expected assumptions pays back in about 12 months. The engagement is a hybrid of a '
        'Fractional Transformation Lead, a monthly consultancy fee and a fixed cost per agent; Hunter owns what is built '
        'and pays providers directly.</p>', html, count=1, flags=re.S)
    assert n == 1
    # Roadmap: drop the running-cost column of the "After Stage 1" table.
    html = must(html, "<th>Indicative effort</th><th>Indicative running cost</th>", "<th>Indicative effort</th>")
    html, n = re.subn(r'(capabilities(?:, built alongside agent use)?</td>)<td>[^<]*(?:<span class="tbc">\$XXX</span>[^<]*)+</td>',
                      r"\1", html)
    assert n == 2, n
    html = must(html, '<span class="tbc">$XXX</span> a year (3 mandates × average fee)', "3 mandates a year × average fee")
    html = re.sub(r'loaded hourly cost \(<span class="tbc">\$XXX</span>\)', "loaded hourly cost", html)
    html = html.replace(", as set out in the investment summary", "")
    # Renumber the section eyebrows after the removals.
    k = iter(range(1, 100))
    html = re.sub(r'<p class="eyebrow">Section \d+</p>', lambda m: '<p class="eyebrow">Section %02d</p>' % next(k), html)
    assert "$XXX" not in html and "Confidential" not in html, "leftover"
    return html


def dark(html):
    """The whole site runs in the artifacts' dark theme."""
    html, n = re.subn(r"<html(?: lang=\"en\")?>", '<html lang="en" data-theme="dark">', html, count=1)
    assert n == 1
    return html


def portfolio_data():
    """Client data (CLIENTS, TYPES, SIZES, FLAGS, flagFor) from the portfolio artifact, for the homepage."""
    src = (SRC / "portfolio.html").read_text(encoding="utf-8")
    m = re.search(r"(var SERVICES=.*?\n\];)\n\n\(function", src, re.S)
    assert m, "portfolio data block not found"
    return m.group(1)


# Access to content pages is enforced by server.py (signed am_access cookie).

# Visitor analytics (src/beacon.js): first-party, no cookies, no third parties. One view event per page,
# then pings with active reading time, scroll depth and sections read.
BEACON = "<script>" + (SRC / "beacon.js").read_text(encoding="utf-8") + "</script>"

# Favicon and app icons (files in src/brand, copied to public/ by build()).
ICONS = ('<link rel="icon" href="/favicon.ico" sizes="any"><link rel="icon" type="image/svg+xml" href="/brand/favicon.svg"><link rel="apple-touch-icon" href="/apple-touch-icon.png"><meta name="theme-color" content="#051715">')

BOOK = (SRC / "book-call.html").read_text(encoding="utf-8")

# Standalone pages copied as-is (no nav, no gate).
STATIC = [("welcome", "welcome.html"), ("terms", "terms.html"), ("login", "login.html")]


def build():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir()
    ids = {aid: href(s) for s, _, _, aid, _ in PAGES if aid}
    data = portfolio_data()
    for slug, src, label, aid, _ in PAGES:
        html = (SRC / src).read_text(encoding="utf-8")
        if aid:
            # The artifact puts <title> inside <body>; move it into <head>.
            m = re.search(r"<title>.*?</title>", html, re.S)
            title = m.group(0) if m else f"<title>{label} · Automagic AI</title>"
            if m:
                html = html.replace(title, "", 1)
            html = html.replace("</head>", title + "</head>", 1)
        html = dark(html)
        html = html.replace("</head>", CSS + ICONS + "</head>", 1)
        if slug == "hunter":
            html = clean_hunter(html)
        html = re.sub(r"<body>", lambda m: "<body>" + nav(slug), html, count=1)
        html = html.replace("</body>", BOOK + BEACON + "</body>", 1)
        html = html.replace("/*%%PORTFOLIO_DATA%%*/", data).replace(EMAIL_OLD, EMAIL)
        # Cross-links: claude.ai artifact URLs -> in-site pages, opened in place.
        for a, path in ids.items():
            html = html.replace(f"https://claude.ai/artifact/{a}", path)
        html = html.replace(
            """href="'+esc(c.link.href)+'" target="_blank" rel="noopener">""",
            """href="'+esc(c.link.href)+'"'+(/^\\//.test(c.link.href)?'':' target="_blank" rel="noopener"')+'>""")
        if aid:
            # "Keep exploring" strip just above the page footer.
            html = html.replace('<footer><div class="wrap">', more(slug) + '<footer><div class="wrap">', 1)
        dest = OUT / slug / "index.html" if slug else OUT / "index.html"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(html, encoding="utf-8")
        print(f"built {dest.relative_to(ROOT)} ({len(html)//1024} KB)")
    # Brand files: logos (wordmark-light on dark pages, wordmark-dark on light ones), favicon and app icons.
    shutil.copytree(SRC / "brand", OUT / "brand", dirs_exist_ok=True)
    for name in ("favicon.ico", "apple-touch-icon.png"):  # browsers also ask for these at the site root
        shutil.copy(SRC / "brand" / name, OUT / name)
    for slug, src in STATIC:
        html = dark((SRC / src).read_text(encoding="utf-8")).replace(EMAIL_OLD, EMAIL)
        html = html.replace("</head>", ICONS + "</head>", 1)
        html = html.replace("</body>", BEACON + "</body>", 1)
        dest = OUT / slug / "index.html"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(html, encoding="utf-8")
        print(f"built {dest.relative_to(ROOT)}")
    # Public homepage (automagic.consulting): its own nav, plus the Book a Call pop-up and the visit beacon.
    html = (SRC / "site-home.html").read_text(encoding="utf-8")
    html = html.replace("</body>", BOOK + BEACON + "</body>", 1)
    (OUT / "index.html").write_text(html, encoding="utf-8")
    print("built public/index.html (homepage)")
    # Homepage photos, promo video and poster, served from /assets/home/.
    assets = SRC / "home-assets"
    if assets.is_dir():
        dest = OUT / "assets" / "home"
        dest.mkdir(parents=True, exist_ok=True)
        for f in assets.iterdir():
            if f.is_file():
                shutil.copy(f, dest / f.name)
        print("copied homepage assets to public/assets/home/")


if __name__ == "__main__":
    build()
