// -*- coding: utf-8 -*-
/**
 * 修复真实部署插件 harness/home/profiles/web/plugins/dsq-quant-bridge.js
 * 2026-09-15
 *   会话解锁：新增 unlocked 名单（quantapi_unlocked.json），isCoreSession 先查解锁；
 *     /quant/unlock 真解锁、/quant/lock 重新加锁  锁定会话可删（P0）
 *   技能/预设：新增 /quant/assets（列 + 安装态）、/quant/assets/install（幂等补装）
 *      重连/重装后技能与预设不再"丢失"（P0）
 *   命令错位：/quant/chat2 忙判定（同会话已有未完成回合  409 拒绝，不静默排队）（P0）
 *   过程展示：新增 /quant/activity（user/assistant/reasoning/tool call+result）供对话框实时显示（P1）
 */
const fs = require("fs"), path = require("path");
const F = path.join(__dirname, "harness", "home", "profiles", "web", "plugins", "dsq-quant-bridge.js");
let s = fs.readFileSync(F, "utf8");
// ---------------------------------------------------------------------------
// ★2026-09-25 idempotency guard: this is a ONE-SHOT anchor-insert patch.
//   Insert-style patches keep their anchor after running, so re-running it would
//   inject the same CSS / code block a second time. Bail out when the sentinel
//   below (a string that only this patch introduces) is already in the target.
const SENTINEL = 'fs.writeFileSync(UNLOCK_FILE, JSON.stringify(';
if (s.indexOf(SENTINEL) >= 0) {
  console.log('[skip] already applied (sentinel found) -> ' + F);
  process.exit(0);
}
// ---------------------------------------------------------------------------

const before = s.length;
const must = (n, x) => { if (s.indexOf(x) < 0) throw new Error("anchor missing: " + n); console.log("ok " + n); };

//  -a 解锁名单存储
must("ARCH_FILE", "const ARCH_FILE = (process.env.DSH_HOME || '') + '/quantapi_archived.json'");
s = s.replace(
  "const ARCH_FILE = (process.env.DSH_HOME || '') + '/quantapi_archived.json'",
  "const ARCH_FILE = (process.env.DSH_HOME || '') + '/quantapi_archived.json'\n" +
  "    const UNLOCK_FILE = (process.env.DSH_HOME || '') + '/quantapi_unlocked.json'\n" +
  "    let unlockedIds = {}\n" +
  "    const busySessions = {}"
);

must("let archivedIds", "    let archivedIds = {}");
s = s.replace("    let archivedIds = {}", "    let archivedIds = {}\n" +
  "    function loadUnlocked() {\n" +
  "      unlockedIds = {}\n" +
  "      try {\n" +
  "        const d = JSON.parse(fs.readFileSync(UNLOCK_FILE, 'utf8'))\n" +
  "        if (d && Array.isArray(d.ids)) d.ids.forEach(function (x) { unlockedIds[String(x)] = true })\n" +
  "      } catch (e) {}\n" +
  "    }\n" +
  "    function saveUnlocked() {\n" +
  "      try { fs.writeFileSync(UNLOCK_FILE, JSON.stringify({ ids: Object.keys(unlockedIds) })) } catch (e) {}\n" +
  "    }");

//  -b 锁语义：解锁优先
must("isCoreSession", "    function isCoreSession(id, title) { return isCoreLocked(title) || isPrimaryRoot(id) }");
s = s.replace(
  "    function isCoreSession(id, title) { return isCoreLocked(title) || isPrimaryRoot(id) }",
  "    // 2026-09-15：核心/根会话改为「默认可解锁」原实现永久锁死，UI 有  但 /quant/unlock 只清隐藏名单，\n" +
  "    //   导致「无法删除操作」且无任何出路。现在解锁名单优先。\n" +
  "    function isCoreSession(id, title) {\n" +
  "      if (unlockedIds[String(id)]) return false\n" +
  "      return isCoreLocked(title) || isPrimaryRoot(id)\n" +
  "    }"
);

must("loadArchived()", "    loadArchived()");
s = s.replace("    loadArchived()", "    loadArchived()\n    loadUnlocked()");

//  -c sessions 列表带上 unlocked
must("coreLocked list", "          coreLocked: isCoreSession(id, title)");
s = s.replace("          coreLocked: isCoreSession(id, title)",
  "          coreLocked: isCoreSession(id, title),\n" +
  "          unlocked: !!unlockedIds[String(id)],\n" +
  "          busy: !!busySessions[String(id)]");

//  -d /quant/unlock 真解锁 + /quant/lock
must("unlock route", "    mgmtRoute('/quant/unlock', 'POST', async (req, res) => {");
s = s.replace(
  "    mgmtRoute('/quant/unlock', 'POST', async (req, res) => {\n" +
  "      const body = await mgmtBody(req)\n" +
  "      const sid = body.sessionId\n" +
  "      if (!sid) { json(res, 400, { ok: false, error: 'need sessionId' }); return }\n" +
  "      delete archivedIds[String(sid)]\n" +
  "      saveArchived()\n" +
  "      json(res, 200, { ok: true, unlocked: true })\n" +
  "    })",
  "    mgmtRoute('/quant/unlock', 'POST', async (req, res) => {\n" +
  "      const body = await mgmtBody(req)\n" +
  "      const sid = body.sessionId\n" +
  "      if (!sid) { json(res, 400, { ok: false, error: 'need sessionId' }); return }\n" +
  "      delete archivedIds[String(sid)]\n" +
  "      saveArchived()\n" +
  "      unlockedIds[String(sid)] = true          // 真正解锁：isCoreSession 将放行  可勾选/删除\n" +
  "      saveUnlocked()\n" +
  "      json(res, 200, { ok: true, unlocked: true, sessionId: String(sid) })\n" +
  "    })\n\n" +
  "    mgmtRoute('/quant/lock', 'POST', async (req, res) => {\n" +
  "      const body = await mgmtBody(req)\n" +
  "      const sid = body.sessionId\n" +
  "      if (!sid) { json(res, 400, { ok: false, error: 'need sessionId' }); return }\n" +
  "      delete unlockedIds[String(sid)]\n" +
  "      saveUnlocked()\n" +
  "      json(res, 200, { ok: true, locked: true, sessionId: String(sid) })\n" +
  "    })"
);

fs.writeFileSync(F, s, "utf8");
console.log("(part1) applied:", before, "->", s.length);
