// -*- coding: utf-8 -*-
/** part2: /quant/assets + /quant/assets/install + /quant/activity */
const fs = require("fs"), path = require("path");
const F = path.join(__dirname, "harness", "home", "profiles", "web", "plugins", "dsq-quant-bridge.js");
let s = fs.readFileSync(F, "utf8");
// ---------------------------------------------------------------------------
// ★2026-09-25 idempotency guard: this is a ONE-SHOT anchor-insert patch.
//   Insert-style patches keep their anchor after running, so re-running it would
//   inject the same CSS / code block a second time. Bail out when the sentinel
//   below (a string that only this patch introduces) is already in the target.
const SENTINEL = '/quant/assets/install';
if (s.indexOf(SENTINEL) >= 0) {
  console.log('[skip] already applied (sentinel found) -> ' + F);
  process.exit(0);
}
// ---------------------------------------------------------------------------

const must = (n, x) => { if (s.indexOf(x) < 0) throw new Error("anchor missing: " + n); console.log("ok " + n); };

must("mgmtRoute def", "    function mgmtRoute(path, method, fn) {");
const block = `    /* 2026-09-15：技能/预设资产通道重连或重装后运行库被重建时，
       资产只在发布包 assets/ 里，插件不会自动补  用户看到「技能与预设丢失」且导入弹层 404。
       这里补齐 /quant/assets（清单+安装态）与 /quant/assets/install（幂等补装，只补缺不覆盖）。 */
    function assetsRoots() {
      let base = process.env.DSQUANT_ASSETS
      if (!base) {
        const home = process.env.DSH_HOME || ''
        base = home ? path.join(home, '..', '..', 'assets') : path.join(process.cwd(), 'assets')
      }
      return {
        base: base,
        skills: path.join(base, 'skills'),
        presets: path.join(base, 'presets'),
        skillsHome: path.join(process.env.DSH_HOME || '', 'skills'),
        presetsHome: path.join(process.env.DSH_HOME || '', '.agent-presets'),
      }
    }
    function copyDirIfMissing(src, dst) {
      let st = null
      try { st = fs.statSync(src) } catch (e) { return false }
      if (st.isDirectory()) {
        let exists = false
        try { exists = fs.statSync(dst).isDirectory() } catch (e) { exists = false }
        if (!exists) { try { fs.mkdirSync(dst, { recursive: true }) } catch (e) {} }
        for (const nm of fs.readdirSync(src)) {
          if (!nm || nm[0] === '.') continue
          copyDirIfMissing(path.join(src, nm), path.join(dst, nm))
        }
        return true
      }
      let have = false
      try { have = fs.statSync(dst).isFile() } catch (e) { have = false }
      if (have) return false                     // 只补缺，不覆盖用户改动
      try { fs.mkdirSync(path.dirname(dst), { recursive: true }) } catch (e) {}
      fs.copyFileSync(src, dst)
      return true
    }
    function assetsStatus() {
      const R = assetsRoots()
      const out = { root: R.base, skills: [], presets: [], counts: { skills: { total: 0, installed: 0 }, presets: { total: 0, installed: 0 } } }
      for (const kind of ['skills', 'presets']) {
        const src = R[kind], dst = kind === 'skills' ? R.skillsHome : R.presetsHome
        let names = []
        try { names = fs.readdirSync(src) } catch (e) { names = [] }
        for (const nm of names) {
          if (!nm || nm[0] === '.') continue
          let installed = false
          try { installed = fs.statSync(path.join(dst, nm)).isDirectory() } catch (e) { installed = false }
          out[kind].push({ name: nm, installed: installed })
        }
        out.counts[kind].total = out[kind].length
        out.counts[kind].installed = out[kind].filter(function (x) { return x.installed }).length
      }
      return out
    }
    function assetsInstall() {
      const R = assetsRoots()
      const done = { skills: [], presets: [] }
      for (const kind of ['skills', 'presets']) {
        const src = R[kind], dst = kind === 'skills' ? R.skillsHome : R.presetsHome
        let names = []
        try { names = fs.readdirSync(src) } catch (e) { continue }
        for (const nm of names) {
          if (!nm || nm[0] === '.') continue
          try { if (copyDirIfMissing(path.join(src, nm), path.join(dst, nm))) done[kind].push(nm) } catch (e) {}
        }
      }
      return done
    }

    function mgmtRoute(path, method, fn) {`;
s = s.replace("    function mgmtRoute(path, method, fn) {", block);

// 注册三个路由（插在 mgmtRoute 定义之后、第一条 mgmtRoute 调用之前）
const firstCall = s.indexOf("    mgmtRoute('/quant/delete'");
if (firstCall < 0) throw new Error("first mgmtRoute call not found");
const routes = `    mgmtRoute('/quant/assets', 'GET', async (req, res) => { json(res, 200, assetsStatus()) })
    mgmtRoute('/quant/assets/install', 'POST', async (req, res) => {
      const done = assetsInstall()
      json(res, 200, { ok: true, installed: done.skills.concat(done.presets), detail: done, status: assetsStatus() })
    })
    mgmtRoute('/quant/activity', 'GET', async (req, res) => {
      const q = parseQuery(req.url)
      const sid = q.sessionId || defaultAgentId()
      const limit = Math.max(1, Math.min(80, parseInt(q.limit || '40', 10) || 40))
      if (!sid) { json(res, 400, { ok: false, error: 'need sessionId' }); return }
      let evs = null
      try { const r = await messagesOf(sid, 1); evs = r && r.events ? r.events : null } catch (e) {}
      if (!evs) evs = readPersistedEvents(sid)
      if (!evs) evs = []
      const items = []
      for (const ev of evs) { const it = activityOf(ev); if (it) items.push(it) }
      json(res, 200, { ok: true, sessionId: String(sid), busy: !!busySessions[String(sid)],
                       status: busySessions[String(sid)] || null, items: items.slice(-limit) })
    })

`;
s = s.slice(0, firstCall) + routes + s.slice(firstCall);
fs.writeFileSync(F, s, "utf8");
console.log("assets/activity routes added:", s.length);
