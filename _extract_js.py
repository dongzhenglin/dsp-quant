import re, io
h = open("ui_v2/pages/portal.html", encoding="utf-8").read()
blocks = re.findall(r"<script>(.*?)</script>", h, re.S)
print("内联 script 块数 =", len(blocks))
open("_portal_inline.js","w",encoding="utf-8").write(blocks[-1])
# 顺便统计
print("内联 JS 行数 =", blocks[-1].count("\n"))
