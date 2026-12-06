// -*- coding: utf-8 -*-
/** part5: /quant/sessions 增加「磁盘持久化会话」兜底
 *    重连/重启后内存 agent 注册表为空时，面板仍能列出历史会话（不再显示为空/丢失）
 */
const fs = require("fs"), path = require("path");
const F = path.join(__dirname, "harness", "home", "profiles", "web", "plugins", "dsq-quant-bridge.js");
let s = fs.readFileSync(F, "utf8");
// ---------------------------------------------------------------------------
// ★2026-09-25 idempotency guard: this is a ONE-SHOT anchor-insert patch.
//   Insert-style patches keep their anchor after running, so re-running it would
//   inject the same CSS / code block a second time. Bail out when the sentinel
//   below (a string that only this patch introduces) is already in the target.
const SENTINEL = 'readdirSync(wsDir)';
if (s.indexOf(SENTINEL) >= 0) {
  console.log('[skip] already applied (sentinel found) -> ' + F);
  process.exit(0);
}
// ---------------------------------------------------------------------------

const must = (n, x) => { if (s.indexOf(x) < 0) throw new Error("anchor missing: " + n); console.log("ok " + n); };

//  磁盘会话扫描函数（插在 mgmtRoute 定义之前）
must("mgmtRoute def", "    function mgmtRoute(path, method, fn) {");
s = s.replace(
  "    function mgmtRoute(path, method, fn) {",
  "    /* 2026-09-15：持久化会话扫描重连/重启后 agents.roots() 为空时，\n" +
  "       面板仍能列出磁盘上的历史会话（否则用户看到「会话/技能丢失」）。 */\n" +
  "    function diskSessions(limit) {\n" +
  "      const home = process.env.DSH_HOME\n" +
  "      if (!home) return []\n" +
  "      const root = path.join(home, 'sessions')\n" +
  "      const out = []\n" +
  "      let dirs = []\n" +
  "      try { dirs = fs.readdirSync(root) } catch (e) { return [] }\n" +
  "      for (const ws of dirs) {\n" +
  "        const wsDir = path.join(root, ws)\n" +
  "        let ids = []\n" +
  "        try { ids = fs.readdirSync(wsDir) } catch (e) { continue }\n" +
  "        for (const id of ids) {\n" +
  "          const f = path.join(wsDir, id, 'session.v3.jsonl.zstd')\n" +
  "          if (!fs.existsSync(f)) continue\n" +
  "          let mtime = 0\n" +
  "          try { mtime = fs.statSync(f).mtimeMs } catch (e) {}\n" +
  "          out.push({ id: String(id), mtime: mtime })\n" +
  "        }\n" +
  "      }\n" +
  "      out.sort(function (a, b) { return b.mtime - a.mtime })\n" +
  "      return out.slice(0, limit || 40)\n" +
  "    }\n\n" +
  "    function mgmtRoute(path, method, fn) {"
);

//  sessions 路由：roots 为空  磁盘兜底
must("sessions list push", "          json(res, 200, { ok: true, sessions: list })");
s = s.replace(
  "          json(res, 200, { ok: true, sessions: list })",
  "          if (!list.length) {\n" +
  "            // 兜底：内存注册表为空（重连/重启） 用磁盘持久化会话填充，避免面板显示「无会话」\n" +
  "            const disk = diskSessions(40)\n" +
  "            for (let i = 0; i < disk.length; i++) {\n" +
  "              const id = disk[i].id\n" +
  "              if (archivedIds[id]) continue\n" +
  "              let msgs = { messages: [] }\n" +
  "              try { msgs = await messagesOf(id, 3) } catch (e) {}\n" +
  "              const last = recentTextOf(msgs.messages || [])\n" +
  "              const title = sessionTitleOf(id) || ('会话 ' + id.slice(0, 8))\n" +
  "              list.push({\n" +
  "                id: id, title: title, preview: last ? last.text : '', role: last ? last.role : '',\n" +
  "                ts: disk[i].mtime || Date.now(), current: i === 0, from: 'disk',\n" +
  "                locked: isLocked(id, title), coreLocked: isCoreSession(id, title),\n" +
  "                unlocked: !!unlockedIds[String(id)], busy: !!busySessions[String(id)]\n" +
  "              })\n" +
  "            }\n" +
  "          }\n" +
  "          json(res, 200, { ok: true, sessions: list, source: list.length && list[0].from === 'disk' ? 'disk' : 'live' })"
);

fs.writeFileSync(F, s, "utf8");
console.log("part5 applied:", s.length);
