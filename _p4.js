// -*- coding: utf-8 -*-
/** part4: 启动补装 + /quant/activity busy 用事件推导（更可靠），并修正 assetsInstall 的 this 绑定 */
const fs = require("fs"), path = require("path");
const F = path.join(__dirname, "harness", "home", "profiles", "web", "plugins", "dsq-quant-bridge.js");
let s = fs.readFileSync(F, "utf8");
// ---------------------------------------------------------------------------
// ★2026-09-25 idempotency guard: this is a ONE-SHOT anchor-insert patch.
//   Insert-style patches keep their anchor after running, so re-running it would
//   inject the same CSS / code block a second time. Bail out when the sentinel
//   below (a string that only this patch introduces) is already in the target.
const SENTINEL = 'copyDirIfMissing';
if (s.indexOf(SENTINEL) >= 0) {
  console.log('[skip] already applied (sentinel found) -> ' + F);
  process.exit(0);
}
// ---------------------------------------------------------------------------

const must = (n, x) => { if (s.indexOf(x) < 0) throw new Error("anchor missing: " + n); console.log("ok " + n); };

//  修正 this 绑定
must("assetsInstall copy", "        for (const nm of names) {\n          if (!nm || nm[0] === '.') continue\n          try { if (copyDirIfMissing(path.join(src, nm), path.join(dst, nm))) done[kind].push(nm) } catch (e) {}");
s = s.replace(
  "        for (const nm of names) {\n" +
  "          if (!nm || nm[0] === '.') continue\n" +
  "          try { if (copyDirIfMissing(path.join(src, nm), path.join(dst, nm))) done[kind].push(nm) } catch (e) {}",
  "        for (const nm of names) {\n" +
  "          if (!nm || nm[0] === '.') continue\n" +
  "          try { if (copyDirIfMissing.call(null, path.join(src, nm), path.join(dst, nm))) done[kind].push(nm) } catch (e) {}"
);

//  启动即幂等补装（同步、幂等；失败不影响插件加载）
must("loadUnlocked()", "    loadArchived()\n    loadUnlocked()");
s = s.replace(
  "    loadArchived()\n    loadUnlocked()",
  "    loadArchived()\n" +
  "    loadUnlocked()\n" +
  "    // 2026-09-15：启动即幂等补装技能/预设运行库被重建后不再「丢失」（只补缺、不覆盖）\n" +
  "    try { assetsInstall() } catch (e) {}"
);

//  /quant/activity：busy 由「最后一条 user 之后是否已有 assistant 回复」推导（不依赖内存计时）
must("activity busy", "      json(res, 200, { ok: true, sessionId: String(sid), busy: !!busySessions[String(sid)],");
s = s.replace(
  "      json(res, 200, { ok: true, sessionId: String(sid), busy: !!busySessions[String(sid)],\n" +
  "                       status: busySessions[String(sid)] || null, items: items.slice(-limit) })",
  "      let lastUser = -1, lastAssistant = -1\n" +
  "      for (let i = 0; i < items.length; i++) {\n" +
  "        if (items[i].kind === 'user') lastUser = i\n" +
  "        else if (items[i].kind === 'assistant') lastAssistant = i\n" +
  "      }\n" +
  "      const derivedBusy = lastUser >= 0 && lastAssistant < lastUser\n" +
  "      const memBusy = !!busySessions[String(sid)]\n" +
  "      json(res, 200, { ok: true, sessionId: String(sid), busy: !!(derivedBusy || memBusy),\n" +
  "                       busySource: derivedBusy ? 'events' : (memBusy ? 'memory' : null),\n" +
  "                       status: busySessions[String(sid)] || null, items: items.slice(-limit) })"
);

fs.writeFileSync(F, s, "utf8");
console.log("part4 applied:", s.length);
