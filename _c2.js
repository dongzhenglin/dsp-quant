// -*- coding: utf-8 -*-
/**
 * control.html 补丁（正则稳健版） 2026-09-15
 *  锁一律可解锁   活动流面板 + 输入门闩   busy 轮询 + 命令确认
 */
const fs = require("fs"), path = require("path");
const F = path.join(__dirname, "ui_v2", "pages", "control.html");
let s = fs.readFileSync(F, "utf8");
// ---------------------------------------------------------------------------
// ★2026-09-25 idempotency guard: this is a ONE-SHOT anchor-insert patch.
//   Insert-style patches keep their anchor after running, so re-running it would
//   inject the same CSS / code block a second time. Bail out when the sentinel
//   below (a string that only this patch introduces) is already in the target.
const SENTINEL = '.hz-act-head { padding:6px 12px;';
if (s.indexOf(SENTINEL) >= 0) {
  console.log('[skip] already applied (sentinel found) -> ' + F);
  process.exit(0);
}
// ---------------------------------------------------------------------------

const before = s.length;

//   锁定渲染：core 永久锁  一律 unlockable；已解锁显 
const reLock = /\(locked \? \(s\.coreLocked[\s\S]{0,220}?\) : ''\) \+/;
if (!reLock.test(s)) throw new Error("lock block not found");
s = s.replace(reLock,
  "(locked\n" +
  "          ? ' <span class=\"hz-lock unlockable\" data-unlock=\"' + esc(s.id) + '\" title=\"点此解锁（解锁后即可勾选/删除；仅本面板生效）\"></span>'\n" +
  "          : ' <span class=\"hz-lock unlocked\" title=\"已解锁\"></span>') +");
console.log(" 锁渲染：可解锁");

//   活动流面板（插在消息区之后）
const reMsgs = /(<div class="hz-msgs" id="hz-msgs">[\s\S]*?<\/div><\/div>)/;
if (!reMsgs.test(s)) throw new Error("msgs container not found");
s = s.replace(reMsgs,
  "$1\n        <div class=\"hz-act\" id=\"hz-act\" style=\"display:none\">" +
  "<div class=\"hz-act-head\"><span>运行过程</span><span class=\"pill\" id=\"hz-act-pill\">运行中</span>" +
  "<span class=\"mini\" id=\"hz-act-txt\" style=\"margin-left:auto;opacity:.7\"></span></div>" +
  "<div class=\"hz-act-body\" id=\"hz-act-body\"></div></div>");
console.log(" 活动流面板已插入");

//   样式
const styleAnchor = ".hz-lock.unlockable:hover { color:#f2c94c; }";
if (s.indexOf(styleAnchor) < 0) throw new Error("style anchor missing");
s = s.replace(styleAnchor, styleAnchor + "\n" +
  "  .hz-lock.unlocked { cursor:default; color:#3f9c5a; opacity:.85; }\n" +
  "  .hz-act { border-top:1px solid #2a2a30; background:#0f0f12; max-height:200px; display:flex; flex-direction:column; }\n" +
  "  .hz-act-head { padding:6px 12px; font-size:12px; color:#a1a1aa; border-bottom:1px solid #232329; display:flex; gap:8px; align-items:center; }\n" +
  "  .hz-act-head .pill { background:#1d4ed8; color:#fff; border-radius:10px; padding:1px 8px; font-size:11px; }\n" +
  "  .hz-act-head .pill.done { background:#166534; }\n" +
  "  .hz-act-body { overflow-y:auto; padding:6px 12px; font-size:12px; line-height:1.55; }\n" +
  "  .hz-act-item { display:flex; gap:8px; padding:2px 0; border-bottom:1px dashed #1f1f24; }\n" +
  "  .hz-act-item .k { flex:0 0 76px; color:#71717a; }\n" +
  "  .hz-act-item.k-tool_call .k { color:#f59e0b; }\n" +
  "  .hz-act-item.k-tool_result .k { color:#22c55e; }\n" +
  "  .hz-act-item.k-reasoning .k { color:#a78bfa; }\n" +
  "  .hz-act-item.k-assistant .k { color:#60a5fa; }\n" +
  "  .hz-act-item .v { flex:1; white-space:pre-wrap; word-break:break-word; color:#d4d4d8; }\n" +
  "  .hz-input-row.busy input { opacity:.6; }\n" +
  "  .hz-input-row.busy button { background:#52525b; cursor:not-allowed; }\n");
console.log(" 样式已加");

fs.writeFileSync(F, s, "utf8");
console.log("done:", before, "->", s.length);
