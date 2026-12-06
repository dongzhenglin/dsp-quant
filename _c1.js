// -*- coding: utf-8 -*-
/** control.html 补丁  2026-09-15
 *   锁定会话： 一律可点解锁（ /quantapi/unlock），解锁后可勾选/删除；不再有"永久锁死"。
 *   命令错位：发送后**保持输入门闩**（busy），并轮询 /quantapi/activity 确认本条命令已进入会话；
 *     仍在跑  禁用发送并提示"上一条仍在执行"；已结束  解锁。
 *   过程展示：新增活动流面板（推理/工具调用/工具结果/助手输出），回合期间实时刷新。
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

const orig = s.length;
const must = (n, x) => { if (s.indexOf(x) < 0) throw new Error("anchor missing: " + n); console.log("ok: " + n); };

//  1) 会话项：锁一律可解锁（去掉 core/永久锁分支）
must("lock render", "(locked ? (s.coreLocked");
s = s.replace(
  "        (locked ? (s.coreLocked\n" +
  "          ? ' <span class=\"hz-lock core\" title=\"核心会话（主系统）永久锁死\"></span>'\n" +
  "          : ' <span class=\"hz-lock unlockable\" data-unlock=\"' + esc(s.id) + '\" title=\"点击解锁后可删除\"></span>') : '') +",
  "        (locked\n" +
  "          ? ' <span class=\"hz-lock unlockable\" data-unlock=\"' + esc(s.id) + '\" title=\"点击解锁后可删除（解锁仅影响本面板）\"></span>'\n" +
  "          : ' <span class=\"hz-lock unlocked\" title=\"已解锁\"></span>') +"
);

//  2) 活动流面板 + 输入门闩 UI（插在 msgs 之后）
must("msgs container", '<div class="hz-msgs" id="hz-msgs"><div class="hz-msg sys">连接 HARNESS 中</div></div>');
s = s.replace(
  '<div class="hz-msgs" id="hz-msgs"><div class="hz-msg sys">连接 HARNESS 中</div></div>',
  '<div class="hz-msgs" id="hz-msgs"><div class="hz-msg sys">连接 HARNESS 中</div></div>\n' +
  '        <div class="hz-act" id="hz-act" style="display:none"><div class="hz-act-head" id="hz-act-head">运行过程</div><div class="hz-act-body" id="hz-act-body"></div></div>'
);

//  3) 活动流样式
must("style anchor", ".hz-input-row { display:flex; gap:8px;");
s = s.replace(
  ".hz-input-row { display:flex; gap:8px;",
  ".hz-lock.unlocked { cursor:default; color:#3f9c5a; opacity:.85; }\n" +
  ".hz-act { border-top:1px solid #2a2a30; background:#0f0f12; max-height:190px; display:flex; flex-direction:column; }\n" +
  ".hz-act-head { padding:6px 12px; font-size:12px; color:#a1a1aa; border-bottom:1px solid #232329; display:flex; gap:8px; align-items:center; }\n" +
  ".hz-act-head .pill { background:#1d4ed8; color:#fff; border-radius:10px; padding:1px 8px; font-size:11px; }\n" +
  ".hz-act-head .pill.done { background:#166534; }\n" +
  ".hz-act-body { overflow-y:auto; padding:6px 12px; font-size:12px; line-height:1.55; }\n" +
  ".hz-act-item { display:flex; gap:8px; padding:2px 0; border-bottom:1px dashed #1f1f24; }\n" +
  ".hz-act-item .k { flex:0 0 74px; color:#71717a; }\n" +
  ".hz-act-item.k-tool_call .k { color:#f59e0b; }\n" +
  ".hz-act-item.k-tool_result .k { color:#22c55e; }\n" +
  ".hz-act-item.k-reasoning .k { color:#a78bfa; }\n" +
  ".hz-act-item.k-assistant .k { color:#60a5fa; }\n" +
  ".hz-act-item.k-user .k { color:#f4f4f5; }\n" +
  ".hz-act-item .v { flex:1; white-space:pre-wrap; word-break:break-word; color:#d4d4d8; }\n" +
  ".hz-input-row.busy input { opacity:.6; }\n" +
  ".hz-input-row.busy button { background:#52525b; cursor:not-allowed; }\n" +
  ".hz-input-row { display:flex; gap:8px;"
);

fs.writeFileSync(F, s, "utf8");
console.log("patched(1/3):", orig, "->", s.length);
