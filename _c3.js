// -*- coding: utf-8 -*-
/** control.html 行为层补丁  2026-09-15
 *  A) 会话列表：应用 busy 标记 + 解锁/加锁按钮 + 禁用忙会话
 *  B) 活动流：loadActivity() 拉 /quantapi/activity 渲染运行过程
 *  C) sendMsg：门闩（忙则拒发）+ 提交后轮询确认本条命令已进入 + 回合结束才解锁
 */
const fs = require("fs"), path = require("path");
const F = path.join(__dirname, "ui_v2", "pages", "control.html");
let s = fs.readFileSync(F, "utf8");
// ---------------------------------------------------------------------------
// ★2026-09-25 idempotency guard: this is a ONE-SHOT anchor-insert patch.
//   Insert-style patches keep their anchor after running, so re-running it would
//   inject the same CSS / code block a second time. Bail out when the sentinel
//   below (a string that only this patch introduces) is already in the target.
const SENTINEL = 'data-kind="root" data-sid="';
if (s.indexOf(SENTINEL) >= 0) {
  console.log('[skip] already applied (sentinel found) -> ' + F);
  process.exit(0);
}
// ---------------------------------------------------------------------------

const must = (n, x) => { if (s.indexOf(x) < 0) throw new Error("anchor missing: " + n); console.log("ok " + n); };

//  A) 会话项加 data-busy + 解锁/加锁点击
must("sess item", "'<div class=\"hz-sess-item' + active + '\" data-kind=\"root\" data-sid=\"' + esc(s.id) + '\">'");
s = s.replace(
  "'<div class=\"hz-sess-item' + active + '\" data-kind=\"root\" data-sid=\"' + esc(s.id) + '\">'",
  "'<div class=\"hz-sess-item' + active + (s.busy ? ' busy' : '') + '\" data-kind=\"root\" data-sid=\"' + esc(s.id) + '\">'"
);

// 解锁按钮：原来只绑定 .unlockable，逻辑不变即可（后端已有 /quantapi/unlock）
// 增加：已解锁可点  重新加锁（可选），并给 busy 会话加提示
must("unlock bind", "list.querySelectorAll('.hz-lock.unlockable').forEach(function (lk) {");
s = s.replace(
  "list.querySelectorAll('.hz-lock.unlockable').forEach(function (lk) {",
  "list.querySelectorAll('.hz-lock.unlocked').forEach(function (lk) {\n" +
  "      lk.addEventListener('click', function (ev) {\n" +
  "        ev.stopPropagation();\n" +
  "        var sid = lk.closest('.hz-sess-item').getAttribute('data-sid');\n" +
  "        if (!confirm('重新加锁该会话？（加锁后本面板不可勾选/删除）')) return;\n" +
  "        hzPost('/api/proxy/quant/lock', { sessionId: sid }).then(function () { loadSessions(); });\n" +
  "      });\n" +
  "    });\n" +
  "    list.querySelectorAll('.hz-lock.unlockable').forEach(function (lk) {"
);

//  B) 活动流渲染（插在 renderMsgs 之前）
must("renderMsgs fn", "  function renderMsgs(messages, thinking) {");
s = s.replace(
  "  function renderMsgs(messages, thinking) {",
  "  /* 2026-09-15：运行过程流（推理 / 工具调用 / 工具结果 / 助手输出） */\n" +
  "  function renderActivity(d) {\n" +
  "    var wrap = document.getElementById('hz-act');\n" +
  "    var body = document.getElementById('hz-act-body');\n" +
  "    var pill = document.getElementById('hz-act-pill');\n" +
  "    var txt = document.getElementById('hz-act-txt');\n" +
  "    if (!wrap || !body) return;\n" +
  "    var items = (d && d.items) || [];\n" +
  "    if (!items.length && !(d && d.busy)) { wrap.style.display = 'none'; return; }\n" +
  "    wrap.style.display = 'flex';\n" +
  "    if (d && d.busy) {\n" +
  "      pill.className = 'pill'; pill.textContent = '运行中';\n" +
  "      var st = d.status || {};\n" +
  "      var sec = st.startedAt ? Math.round((Date.now() - st.startedAt) / 1000) : '';\n" +
  "      txt.textContent = (sec ? sec + 's  ' : '') + (st.text ? '命令：' + st.text.slice(0, 40) : '');\n" +
  "    } else {\n" +
  "      pill.className = 'pill done'; pill.textContent = '已结束'; txt.textContent = '';\n" +
  "    }\n" +
  "    var label = { user: '我', assistant: '助手', reasoning: '推理', tool_call: '调用工具', tool_result: '工具结果' };\n" +
  "    body.innerHTML = items.slice(-40).map(function (it) {\n" +
  "      var k = it.kind || 'assistant';\n" +
  "      var head = label[k] || k;\n" +
  "      if (it.tool) head += '  ' + it.tool;\n" +
  "      return '<div class=\"hz-act-item k-' + esc(k) + '\"><span class=\"k\">' + esc(head) + '</span>' +\n" +
  "        '<span class=\"v\">' + esc(String(it.text || '')) + '</span></div>';\n" +
  "    }).join('');\n" +
  "    body.scrollTop = body.scrollHeight;\n" +
  "  }\n" +
  "  function loadActivity() {\n" +
  "    if (!curTarget) return Promise.resolve(null);\n" +
  "    if (curTarget.kind === 'niu') return Promise.resolve(null);   /* 牛散为直连 LLM，无工具过程 */\n" +
  "    return hzGet('/api/proxy/quant/activity?sessionId=' + encodeURIComponent(curTarget.id) + '&limit=40', 8000)\n" +
  "      .then(function (d) { renderActivity(d); return d; })\n" +
  "      .catch(function () { return null; });\n" +
  "  }\n" +
  "  function setBusyUI(on, note) {\n" +
  "    busy = !!on;\n" +
  "    var row = document.getElementById('hz-input');\n" +
  "    var btn = document.getElementById('hz-send');\n" +
  "    if (row && row.parentNode) row.parentNode.classList.toggle('busy', !!on);\n" +
  "    if (btn) btn.textContent = on ? '运行中' : '发送';\n" +
  "    if (row) row.disabled = false;   /* 允许预输入下一条，但 busy 时拒发 */\n" +
  "    if (note) document.getElementById('hz-chat-status').textContent = note;\n" +
  "  }\n" +
  "  function renderMsgs(messages, thinking) {"
);

fs.writeFileSync(F, s, "utf8");
console.log("behavior patch A/B done:", s.length);
