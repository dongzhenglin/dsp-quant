// validation/factor_chain/ui_smoke.js — 因子页 ↔ 工厂页 整合关联的**渲染级**冒烟
//
// 为什么需要：HTTP 200 + 契约齐备只能证明"接口给了数据"，不能证明"页面把它渲染出来了"
//   （历史同类问题：loadBacktest 曾是不可达死代码，接口全通但用户看不到）。
// 做法：用最小 DOM/LW 桩跑两页的 inline script，把**真实接口产物**喂进去（默认从运行中的
//   Deck 拉 /api/live/factor_chain 与 /api/live/factory），断言渲染结果含关键内容。
//
// 用法：
//   node validation/factor_chain/ui_smoke.js <repo根> [base，如 http://127.0.0.1:8795]
//
// ★首版踩到的两个坑（已修，别再改回去）：
//   ① 只读磁盘上的 factor_chain_latest.json 当 payload —— 那是**总报告**，不含 `chain` 块
//      （`chain` 由 deck/live_api.py::_chain_rows 在请求时从 detail 派生）⇒ 页面当然渲染不出候选。
//      正解：从**运行中的接口**取真实响应。
//   ② DOM 桩的 `querySelector` 恒返回 null —— 工厂页 `document.querySelector('#ff-chain tbody')`
//      抛错后被它的 .catch 吞掉，页面看起来"什么都没渲染"。正解：按选择器返回独立桩元素。
const fs = require('fs');
const path = require('path');
const http = require('http');

const ROOT = process.argv[2] || '.';
const BASE = (process.argv[3] || '').replace(/\/$/, '');
const FAILS = [];
function check(name, ok, detail) {
  console.log(`  [${ok ? 'PASS' : 'FAIL'}] ${name}${detail ? ' :: ' + detail : ''}`);
  if (!ok) FAILS.push(name);
}

function fetchJson(p) {
  return new Promise((resolve) => {
    if (!BASE) { resolve(null); return; }
    http.get(BASE + p, (res) => {
      let b = '';
      res.on('data', (c) => { b += c; });
      res.on('end', () => { try { resolve(JSON.parse(b)); } catch (e) { resolve(null); } });
    }).on('error', () => resolve(null));
  });
}

// ---------------- 最小 DOM 桩（选择器感知）----------------
const elements = {};
const qs = {};
function el(key) {
  if (!elements[key]) {
    elements[key] = {
      key, innerHTML: '', textContent: '', style: {}, children: [], dataset: {},
      appendChild(c) { this.children.push(c); return c; },
      querySelectorAll() { return []; }, querySelector() { return null; },
      addEventListener() {}, setAttribute() {}, getAttribute() { return null; },
      closest() { return null; },
    };
  }
  return elements[key];
}
global.document = {
  getElementById(id) { return el('#' + String(id).replace(/^#/, '')); },
  querySelector(sel) { if (!qs[sel]) qs[sel] = el('q:' + sel); return qs[sel]; },
  querySelectorAll() { return []; },
  createElement(tag) { return el('tmp:' + tag + ':' + Math.random()); },
  addEventListener() {}, body: el('#body'), head: { appendChild() {} },
};
global.window = global;
global.location = { href: '' };
global.performance = { now: () => 0 };
global.setInterval = () => 0;
global.clearInterval = () => 0;
global.setTimeout = (fn) => { try { fn(); } catch (e) { /* ignore */ } return 0; };
global.navigator = { userAgent: 'node' };
global.fetch = () => Promise.resolve({ json: () => Promise.resolve({}) });

const TABS = {};
function esc(v) {
  return String(v == null ? '' : v).replace(/[&<>"']/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
let FACTORY_PAYLOAD = { ok: true };
let CHAIN_PAYLOAD = { ok: true, available: false };
global.LW = {
  sidebar: { render() {} },
  tabs: { init(id, defs) { TABS[id] = defs; return { reload() {} }; } },
  api: {
    get(p) {
      if (p === '/api/live/factor_chain') return Promise.resolve(CHAIN_PAYLOAD);
      if (p === '/api/live/factory') return Promise.resolve(FACTORY_PAYLOAD);
      return Promise.resolve({});
    },
  },
  render: {
    esc, _f: (v, d) => (v == null || v === '' ? (d === undefined ? '—' : d) : String(v)),
    color: () => '#4ade80', styleColor: () => '#4ade80', stripEmoji: s => String(s || ''),
    loadEnums: () => Promise.resolve({}), mount() {}, table: () => '', spark: () => '',
  },
};

function runInline(pagePath, label) {
  const html = fs.readFileSync(pagePath, 'utf-8');
  const m = html.match(/<script>\r?\n([\s\S]*?)<\/script>/);
  if (!m) { check(label + ' 含 inline script', false); return false; }
  try { new Function(m[1])(); return true; } catch (e) {
    check(label + ' inline script 可执行', false, e.message); return false;
  }
}

function settle() { return new Promise(r => process.nextTick(r)); }

(async function main() {
  console.log(`== 整合关联 渲染级冒烟 ==  base=${BASE || '(离线，用磁盘产物兜底)'}`);

  const chainApi = await fetchJson('/api/live/factor_chain');
  const factoryApi = await fetchJson('/api/live/factory');
  if (chainApi) {
    CHAIN_PAYLOAD = chainApi;
    check('取自运行接口 /api/live/factor_chain', !!chainApi.available,
      'stages=' + Object.keys(chainApi.stages || {}).length);
  } else {
    // 离线兜底：从总报告 detail 派生 chain 块（与 live_api._chain_rows 同构，仅字段子集）
    const rp = path.join(ROOT, 'output', 'factor_chain', 'reports', 'factor_chain_latest.json');
    if (!fs.existsSync(rp)) { console.error('缺产物且无 --base，无法验收'); process.exit(2); }
    const raw = JSON.parse(fs.readFileSync(rp, 'utf-8'));
    const icr = (raw.detail.stage3 || {}).results || [];
    const bt = {}; ((raw.detail.stage4 || {}).ranked || []).forEach(r => { bt[r.factor] = r; });
    const mk = r => Object.assign({}, r, {
      annual_return: (bt[r.factor] || {}).annual_return,
      sharpe: (bt[r.factor] || {}).sharpe, verdict_bt: (bt[r.factor] || {}).verdict,
    });
    CHAIN_PAYLOAD = Object.assign({}, raw, {
      available: true, schema_version: '1.0',
      links: { factors: '/factors', factory: '/factory', backtest: '/backtest', report: '/report', data: '/data' },
      run_cmd: 'python -X utf8 validation/factor_chain/cli.py all --stocks 300',
      chain: {
        factory: icr.filter(r => r.source === 'factory').map(mk),
        factors: icr.filter(r => r.source === 'alpha191' && r.selected).map(mk),
        anchors: [], audit: {}, walk_forward: {}, rc: {}, independent: {},
      },
    });
  }
  FACTORY_PAYLOAD = (factoryApi && factoryApi.chain)
    ? factoryApi
    : { ok: true, runs: [], latest: null, vocab: {}, registry: [], chain: CHAIN_PAYLOAD.chain || {} };

  // ---- 因子页：驱动「因子链」页签 ----
  runInline(path.join(ROOT, 'ui_v2', 'pages', 'factors.html'), 'factors.html');
  const tabs = TABS['tabs-demo'] || [];
  const chainTab = tabs.filter(t => t.id === 'chain')[0];
  check('factors.html 登记 chain 页签', !!chainTab, 'tabs=' + tabs.map(t => t.id).join(','));
  if (chainTab) {
    const box = el('box-factors-chain');
    await chainTab.load(box);
    const h = box.innerHTML;
    check('因子链页签渲染出内容', h.length > 500, h.length + ' 字符');
    check('渲染含「因子链回测」标题', h.indexOf('因子链回测') >= 0);
    check('渲染含五阶段产物表', h.indexOf('五阶段产物') >= 0);
    check('渲染含工厂成绩单卡', h.indexOf('工厂产出在因子链中的成绩单') >= 0);
    const nfx = (h.match(/fx_[0-9a-f]{8}/g) || []).length;
    check('渲染含工厂候选 fx_*', nfx > 0, nfx + ' 处');
    check('渲染含 DSR / 样本外裁决', h.indexOf('DSR') >= 0 && h.indexOf('样本外') >= 0);
    check('渲染含互链 /factory', h.indexOf('href="/factory"') >= 0);
    check('渲染含复算命令', h.indexOf('validation/factor_chain/cli.py') >= 0);
    check('主口径数字落地（健康度/入选数）',
      h.indexOf(String((CHAIN_PAYLOAD.summary || {}).ic ? CHAIN_PAYLOAD.summary.ic.n_factors : '')) >= 0);
    // ★2026-10-05 准入裁决卡（回答"接上消费链没有"）
    const adm = CHAIN_PAYLOAD.admission || {};
    check('渲染含「因子池准入裁决」卡', h.indexOf('因子池准入裁决') >= 0);
    check('渲染含六门闸门 chips', h.indexOf('过拟合') >= 0 && h.indexOf('独立') >= 0);
    check('渲染含准入档 T1/T2/T3', h.indexOf('T1 准入') >= 0 || h.indexOf('T2 观察') >= 0);
    check('渲染含池登记状态（monitoring 中文文案）',
      h.indexOf('监控（低权重参考）') >= 0 || h.indexOf('准入监控') >= 0 || h.indexOf('未在池') >= 0);
    check('渲染含消费契约路径', h.indexOf('chain_admission') >= 0 || h.indexOf('消费契约') >= 0);
    if (adm.available) {
      check('准入数字与接口一致', h.indexOf(String(adm.n_admitted)) >= 0,
        'n_admitted=' + adm.n_admitted);
    }
  }

  // ---- 工厂页：驱动 renderChain（load() 自动调用）----
  runInline(path.join(ROOT, 'ui_v2', 'pages', 'factory.html'), 'factory.html');
  await settle(); await settle(); await settle();
  const note = el('#ff-chain-note').innerHTML;
  const kpis = el('#ff-chain-kpis').innerHTML;
  const tbody = el('q:#ff-chain tbody').innerHTML;
  check('工厂页成绩单 note 渲染', note.length > 0 && note.indexOf('加载中') < 0, note.slice(0, 70));
  check('工厂页成绩单 KPI 渲染', kpis.indexOf('工厂候选进链') >= 0, kpis.length + ' 字符');
  const nfx2 = (tbody.match(/fx_[0-9a-f]{8}/g) || []).length;
  check('工厂页成绩单表体渲染出候选', nfx2 > 0 || tbody.indexOf('alpha191') >= 0, nfx2 + ' 处');
  check('工厂页成绩单互链指向 /factors', note.indexOf('/factors') >= 0);
  const alertEl = el('#ff-alert').textContent || '';
  check('工厂页无加载失败提示', alertEl.indexOf('加载失败') < 0, alertEl.slice(0, 80));

  console.log(`\n[ui_smoke] ${FAILS.length === 0 ? 'ALL PASS' : FAILS.length + ' FAIL: ' + FAILS.join(' | ')}`);
  process.exit(FAILS.length === 0 ? 0 : 1);
})();
