// -*- coding: utf-8 -*-
/** part3: activityOf 投影 + /quant/activity 改为读持久化事件 + chat2 忙判定 */
const fs = require("fs"), path = require("path");
const F = path.join(__dirname, "harness", "home", "profiles", "web", "plugins", "dsq-quant-bridge.js");
let s = fs.readFileSync(F, "utf8");
// ---------------------------------------------------------------------------
// ★2026-09-25 idempotency guard: this is a ONE-SHOT anchor-insert patch.
//   Insert-style patches keep their anchor after running, so re-running it would
//   inject the same CSS / code block a second time. Bail out when the sentinel
//   below (a string that only this patch introduces) is already in the target.
const SENTINEL = 'kind: \'tool_result\'';
if (s.indexOf(SENTINEL) >= 0) {
  console.log('[skip] already applied (sentinel found) -> ' + F);
  process.exit(0);
}
// ---------------------------------------------------------------------------

const must = (n, x) => { if (s.indexOf(x) < 0) throw new Error("anchor missing: " + n); console.log("ok " + n); };

//  activityOf 投影（插在 readPersistedEvents 之前）
must("readPersistedEvents", "    function readPersistedEvents(id) {");
s = s.replace(
  "    function readPersistedEvents(id) {",
  "    /* 2026-09-15：回合过程投影供控制台对话框显示 agent 实际在做什么 */\n" +
  "    function clipText(t, n) { t = String(t == null ? '' : t); return t.length > n ? t.slice(0, n) + '' : t }\n" +
  "    function activityOf(ev) {\n" +
  "      if (!ev || !ev.type) return null\n" +
  "      const d = ev.data || {}\n" +
  "      const t = String(ev.type)\n" +
  "      if (t === 'user/message') {\n" +
  "        const m = d.message && d.message.role ? d.message : d\n" +
  "        const x = textOfContent(m.content)\n" +
  "        if (!x || isNoise(x)) return null\n" +
  "        return { seq: ev.seq, kind: 'user', text: clipText(x, 400) }\n" +
  "      }\n" +
  "      if (t === 'assistant/message') {\n" +
  "        const m = d.message && d.message.role ? d.message : d\n" +
  "        const x = textOfContent(m.content)\n" +
  "        if (!x) return null\n" +
  "        return { seq: ev.seq, kind: 'assistant', text: clipText(x, 900) }\n" +
  "      }\n" +
  "      if (t === 'assistant/reasoning' || t === 'assistant/thinking' || t === 'assistant/reasoning-delta') {\n" +
  "        const x = d.text || d.content || (d.delta && d.delta.text) || ''\n" +
  "        if (!x) return null\n" +
  "        return { seq: ev.seq, kind: 'reasoning', text: clipText(x, 300) }\n" +
  "      }\n" +
  "      if (t.indexOf('tool/call') === 0 || t === 'tool/call') {\n" +
  "        const nm = d.name || d.tool || d.toolName || (d.call && d.call.name) || 'tool'\n" +
  "        let arg = d.arguments || d.args || d.input || (d.call && d.call.arguments) || ''\n" +
  "        if (arg && typeof arg === 'object') { try { arg = JSON.stringify(arg) } catch (e) { arg = String(arg) } }\n" +
  "        return { seq: ev.seq, kind: 'tool_call', tool: String(nm), text: clipText(arg || '', 220) }\n" +
  "      }\n" +
  "      if (t.indexOf('tool/result') === 0 || t === 'tool/result') {\n" +
  "        let x = d.text || d.output || d.result || d.content || ''\n" +
  "        if (x && typeof x === 'object') { try { x = JSON.stringify(x) } catch (e) { x = String(x) } }\n" +
  "        return { seq: ev.seq, kind: 'tool_result', tool: String(d.name || d.tool || d.toolName || ''), text: clipText(x || '', 260) }\n" +
  "      }\n" +
  "      return null\n" +
  "    }\n" +
  "    function readPersistedEvents(id) {"
);

//  /quant/activity 改用持久化事件（live 只作兜底，因为 live 常不含本轮）
must("activity route", "    mgmtRoute('/quant/activity', 'GET', async (req, res) => {");
s = s.replace(
  "      let evs = null\n" +
  "      try { const r = await messagesOf(sid, 1); evs = r && r.events ? r.events : null } catch (e) {}\n" +
  "      if (!evs) evs = readPersistedEvents(sid)\n" +
  "      if (!evs) evs = []",
  "      let evs = null\n" +
  "      try { evs = readPersistedEvents(sid) } catch (e) { evs = null }\n" +
  "      if (!evs || !evs.length) {\n" +
  "        try {\n" +
  "          const sess = resolveSession(sid)\n" +
  "          if (sess && Array.isArray(sess.events)) evs = sess.events\n" +
  "          else if (sess && typeof sess.deriveMessages === 'function') evs = sess.deriveMessages()\n" +
  "        } catch (e) {}\n" +
  "      }\n" +
  "      if (!evs) evs = []"
);

//  chat2 忙判定（同会话已有未完成回合  409，不静默排队）
must("chat2 followup", "          const agent = resolveAgent(sessionId)");
s = s.replace(
  "          const agent = resolveAgent(sessionId)\n" +
  "          if (!agent) { json(res, 404, { ok: false, error: 'no agent', sessionId: sessionId || defaultAgentId() }); return }",
  "          const agent = resolveAgent(sessionId)\n" +
  "          if (!agent) { json(res, 404, { ok: false, error: 'no agent', sessionId: sessionId || defaultAgentId() }); return }\n" +
  "          // 2026-09-15 修复「显示新命令、实际跑上一条」：\n" +
  "          //   agent.followup() 会把消息**追加到当前回合之后**；界面却已清空输入并开始等回复，\n" +
  "          //   于是用户看到新命令、会话里先跑完旧命令  观感是「跑的是上一条」。\n" +
  "          //   改为：同会话有命令在跑时直接 409 拒绝，让前端保持门闩与原文。\n" +
  "          const _aid = String(agent.id)\n" +
  "          if (busySessions[_aid]) {\n" +
  "            json(res, 409, { ok: false, busy: true, sessionId: _aid,\n" +
  "                             error: '该会话已有命令在运行中，请等待完成', status: busySessions[_aid] })\n" +
  "            return\n" +
  "          }\n" +
  "          busySessions[_aid] = { startedAt: Date.now(), text: text.slice(0, 120) }"
);

// followup/steer 成功后：不立即清 busy；由前端轮询 /quant/activity 观察到空闲后自然结束。
// 为防泄漏，加 10 分钟兜底清除。
must("chat2 ok", "          json(res, 200, { ok: true, accepted: true, sessionId: String(agent.id) })");
s = s.replace(
  "          json(res, 200, { ok: true, accepted: true, sessionId: String(agent.id) })",
  "          setTimeout(function () { try { delete busySessions[_aid] } catch (e) {} }, 600000)\n" +
  "          json(res, 200, { ok: true, accepted: true, sessionId: String(agent.id), busy: true })"
);
s = s.replace(
  "        } catch (e) { json(res, 500, { ok: false, error: String((e && e.message) || e).slice(0, 200) }) }\n" +
  "      }\n" +
  "    }))\n\n" +
  "    ctx.effect(() => webServer.register({\n" +
  "      kind: 'exact', path: '/quant/recent',",
  "        } catch (e) {\n" +
  "          try { delete busySessions[String(sessionId || '')] } catch (x) {}\n" +
  "          json(res, 500, { ok: false, error: String((e && e.message) || e).slice(0, 200) })\n" +
  "        }\n" +
  "      }\n" +
  "    }))\n\n" +
  "    ctx.effect(() => webServer.register({\n" +
  "      kind: 'exact', path: '/quant/recent',"
);

fs.writeFileSync(F, s, "utf8");
console.log("part3 applied:", s.length);
