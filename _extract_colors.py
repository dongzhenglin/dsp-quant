# -*- coding: utf-8 -*-
"""Extract every red/yellow-coloured text node from the rendered /data DOM."""
import io, re, sys
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
import lxml.html

RED = ("f87171", "eb5757", "ef4444", "dc2626", "ff6b6b")
YEL = ("f2c94c", "fbbf24", "eab308", "facc15", "ffd166")
GRN = ("4ade80", "22c55e")

doc = lxml.html.parse(r"D:\DEEPSEEK\DSHQuant\_data_rendered.html").getroot()
# drop <style>/<script>
for bad in doc.xpath("//style|//script"):
    bad.getparent().remove(bad)

def own_text(el):
    t = " ".join(x.strip() for x in el.itertext() if x.strip())
    return re.sub(r"\s+", " ", t).strip()

def stylecolor(el):
    s = (el.get("style") or "").lower()
    m = re.search(r"color\s*:\s*#?([0-9a-f]{3,6})", s)
    return m.group(1) if m else ""

hits = []
for el in doc.iter():
    if not isinstance(el.tag, str):
        continue
    cls = (el.get("class") or "")
    col = stylecolor(el)
    kind = None
    if col.startswith(tuple(RED)) or re.search(r"\bd2-b r\b|\bd2-chip bad\b|\bd2-dot bad\b|\bcl-bad\b", cls):
        kind = "RED"
    elif col.startswith(tuple(YEL)) or re.search(r"\bd2-b y\b|\bd2-chip warn\b|\bd2-dot warn\b|\bd2-dot run\b", cls):
        kind = "YELLOW"
    if not kind:
        continue
    # only report the innermost element carrying colour
    if any(isinstance(c.tag, str) for c in el):
        sub = [c for c in el.iterdescendants() if isinstance(c.tag, str)
               and (stylecolor(c).startswith(tuple(RED + YEL))
                    or re.search(r"\bd2-b r\b|\bd2-b y\b|\bd2-chip bad\b|\bd2-chip warn\b", c.get("class") or ""))]
        if sub:
            continue
    txt = own_text(el)
    if not txt:
        continue
    hits.append((kind, col or cls, txt[:300], el.get("class") or "", el.tag))

print("total coloured text nodes: %d" % len(hits))
print()
seen = set()
for kind, col, txt, cls, tag in hits:
    key = (kind, txt)
    if key in seen:
        continue
    seen.add(key)
    print("[%s] <%s class=%r> %s" % (kind, tag, cls[:60], txt))
