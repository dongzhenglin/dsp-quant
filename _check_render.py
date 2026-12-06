# -*- coding: utf-8 -*-
"""Validate the rendered /data DOM: did the page JS run, and which domains show red/yellow?"""
import io, re, sys
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
import lxml.html

src = open(r"D:\DEEPSEEK\DSHQuant\_data_rendered2.html", encoding="utf-8", errors="replace").read()
print("rendered bytes:", len(src))
print("chip-bar placeholder still present (= JS did NOT finish)?", "数据源…" in src)

doc = lxml.html.fromstring(src)
for bad in doc.xpath("//style|//script"):
    bad.getparent().remove(bad)

def txt(el):
    return re.sub(r"\s+", " ", " ".join(x.strip() for x in el.itertext() if x.strip())).strip()

bar = doc.xpath("//*[@id='chip-bar']")
print("\n=== chip bar ===")
print(txt(bar[0])[:600] if bar else "(missing)")

RED = ("f87171", "eb5757", "ef4444")
YEL = ("f2c94c", "fbbf24", "eab308")


def stylecolor(el):
    m = re.search(r"color\s*:\s*#?([0-9a-f]{3,6})", (el.get("style") or "").lower())
    return m.group(1) if m else ""


hits = []
for el in doc.iter():
    if not isinstance(el.tag, str):
        continue
    cls = el.get("class") or ""
    col = stylecolor(el)
    kind = None
    if col.startswith(tuple(RED)) or re.search(r"\bd2-b r\b|\bd2-chip bad\b|\bd2-dot bad\b", cls):
        kind = "RED"
    elif col.startswith(tuple(YEL)) or re.search(r"\bd2-b y\b|\bd2-chip warn\b|\bd2-dot warn\b|\bd2-dot run\b", cls):
        kind = "YELLOW"
    if not kind:
        continue
    if any(isinstance(c.tag, str) for c in el):
        sub = [c for c in el.iterdescendants() if isinstance(c.tag, str)
               and (stylecolor(c).startswith(tuple(RED + YEL))
                    or re.search(r"\bd2-b r\b|\bd2-b y\b|\bd2-chip bad\b|\bd2-chip warn\b", c.get("class") or ""))]
        if sub:
            continue
    t = txt(el)
    if t:
        hits.append((kind, t[:200]))

print("\n=== red/yellow text nodes (deduped): %d ===" % len(hits))
seen = set()
for kind, t in hits:
    if (kind, t) in seen:
        continue
    seen.add((kind, t))
    print("[%s] %s" % (kind, t))
