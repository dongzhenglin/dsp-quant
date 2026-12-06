const fs = require("fs"), path = require("path");
const FILE = path.join(__dirname, "harness", "plugins", "dsq-quant-bridge", "index.js");
let s = fs.readFileSync(FILE, "utf8");
// ---------------------------------------------------------------------------
// ★2026-09-25 idempotency guard: this one-shot script replaces [syncAssets, saveNiu)
//   with a block that also re-declares the helpers _fsStat/_copyAsset, which live
//   OUTSIDE that range -> every re-run duplicated them (+21 lines each time).
//   Bail out when the corrected helper is already present.
const SENTINEL = 'async function _fsStat(p)';
if (s.indexOf(SENTINEL) >= 0) {
  console.log('[skip] already applied (sentinel found) -> harness/plugins/dsq-quant-bridge/index.js');
  process.exit(0);
}
// ---------------------------------------------------------------------------
const start = s.indexOf("    async function syncAssets() {");
const end = s.indexOf("    async function saveNiu() {");
if (start < 0 || end < 0 || end < start) throw new Error("block not found");
const good = `
    // 2026-09-15：重连/重装后技能与预设「丢失」的根因资产只在发布包 assets/ 里，
    //   运行库被重建后不会自动补装。本组函数用 DSH 真实 fs API
    //   （resolve/stat/listDir/readText/writeText，无 exists/mkdir）幂等补装。
    async function _fsStat(p) { try { return await fsSvc.stat(await fsSvc.resolve(p)) } catch (e) { return undefined } }
    async function _copyAsset(src, dst) {
      const st = await _fsStat(src)
      if (!st) return false
      if (st.isDirectory) {
        const kids = await fsSvc.listDir(await fsSvc.resolve(src))
        for (const k of kids) {
          const nm = String((k && k.name) || k)
          if (!nm || nm[0] === '.') continue
          await _copyAsset(src + '/' + nm, dst + '/' + nm)
        }
        return true
      }
      const txt = await fsSvc.readText(await fsSvc.resolve(src))
      await fsSvc.writeText(await fsSvc.resolve(dst), txt)
      return true
    }
    async function syncAssets() {
      const out = { skills: [], presets: [], skipped: [] }
      if (!fsSvc) return out
      for (const kind of ['skills', 'presets']) {
        const srcRoot = ASSETS_DIR + '/' + kind
        const dstRoot = kind === 'skills' ? SKILLS_HOME : PRESETS_HOME
        const rootSt = await _fsStat(srcRoot)
        if (!rootSt) { out.skipped.push(kind + ':no-src'); continue }
        let kids = []
        try { kids = await fsSvc.listDir(await fsSvc.resolve(srcRoot)) } catch (e) { continue }
        for (const k of kids) {
          const name = String((k && k.name) || k)
          if (!name || name[0] === '.') continue
          const dst = dstRoot + '/' + name
          if (await _fsStat(dst)) { out.skipped.push(kind + ':' + name); continue }
          try { await _copyAsset(srcRoot + '/' + name, dst); out[kind].push(name) }
          catch (e) { out.skipped.push(kind + ':' + name + ':err') }
        }
      }
      return out
    }
    async function listAssets() {
      const out = { skills: [], presets: [], counts: { skills: { total: 0, installed: 0 }, presets: { total: 0, installed: 0 } } }
      if (!fsSvc) return out
      for (const kind of ['skills', 'presets']) {
        const srcRoot = ASSETS_DIR + '/' + kind
        const dstRoot = kind === 'skills' ? SKILLS_HOME : PRESETS_HOME
        const rootSt = await _fsStat(srcRoot)
        let kids = []
        if (rootSt) { try { kids = await fsSvc.listDir(await fsSvc.resolve(srcRoot)) } catch (e) { kids = [] } }
        for (const k of kids) {
          const name = String((k && k.name) || k)
          if (!name || name[0] === '.') continue
          out[kind].push({ name: name, installed: !!(await _fsStat(dstRoot + '/' + name)) })
        }
        out.counts[kind].total = out[kind].length
        out.counts[kind].installed = out[kind].filter(function (x) { return x.installed }).length
      }
      return out
    }
`;
s = s.slice(0, start) + good + s.slice(end);
fs.writeFileSync(FILE, s, "utf8");
console.log("replaced asset block:", start, "->", end);
