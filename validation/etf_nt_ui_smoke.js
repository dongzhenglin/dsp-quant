/* validation/etf_nt_ui_smoke.js — 「资金」页 ETF量化看板 的**渲染级**冒烟验收
 *
 * 做法：用最小 DOM stub **真实执行** ui_v2/pages/moneyflow.html 的内联脚本，模拟用户操作：
 *   点「ETF量化看板」Tab → 总览渲染 → 点区间按钮 → 点「全部」→ 点表格行进详情，
 *   并对每一步产出的 HTML 做断言。比只查 HTTP 200 强得多：能抓住"按钮绑不上/渲染抛异常/
 *   字段没下发"这类**只有真跑 JS 才暴露**的问题（本看板的 `data-er/e1/es` 漏登记 bug 就是这样抓到的）。
 *
 * 用法（先确保 deck 在 127.0.0.1:8787 运行）：
 *     node validation/etf_nt_ui_smoke.js
 *     node validation/etf_nt_ui_smoke.js http://127.0.0.1:8787 ../ui_v2/pages/moneyflow.html
 */
'use strict';
const fs = require('fs');
const vm = require('vm');
const path = require('path');
const http = require('http');

const BASE = (process.argv[2] || 'http://127.0.0.1:8787').replace(/\/$/, '');
const PAGE = process.argv[3]
  ? path.resolve(process.argv[3])
  : path.resolve(__dirname, '..', 'ui_v2', 'pages', 'moneyflow.html');

let failures = 0;
function chk(cond, msg, extra) {
  if (cond) { console.log('  PASS  ' + msg); }
  else { failures++; console.log('  FAIL  ' + msg + (extra ? '  << ' + extra : '')); }
}

function get(pathname) {
  return new Promise((resolve, reject) => {
    http.get(BASE + pathname, res => {
      let b = '';
      res.setEncoding('utf8');
      res.on('data', c => { b += c; });
      res.on('end', () => {
        try { resolve(JSON.parse(b)); } catch (e) { reject(new Error('非 JSON：' + b.slice(0, 200))); }
      });
    }).on('error', reject);
  });
}

(async function main() {
  const HTML = fs.readFileSync(PAGE, 'utf8');
  const blocks = [...HTML.matchAll(/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/gi)].map(m => m[1]);
  const SRC = blocks.join('\n');
  chk(blocks.length >= 1, '页面含内联脚本（' + blocks.length + ' 块）');

  /* ── 先取真实接口数据（渲染测的是真数据，不是造出来的假样本） ── */
  const overview = await get('/api/live/etf_nt?view=overview');
  chk(overview && overview.ok === true, '接口 /api/live/etf_nt?view=overview ok=true');
  const codes = (overview.rows || []).map(r => r.code);
  const sh = codes.find(c => /^5/.test(c)) || codes[0];
  const detail = await get('/api/live/etf_nt?view=detail&code=' + sh);
  chk(detail && detail.ok === true, '接口 detail&code=' + sh + ' ok=true');

  /* ── DOM stub（按 selector 记忆化 + innerHTML 变更即失效） ── */
  const els = new Map();
  function parseAttrs(tag) {
    const a = {};
    const re = /([a-zA-Z0-9_:\-]+)\s*=\s*"([^"]*)"/g;
    let m;
    while ((m = re.exec(tag))) a[m[1]] = m[2];
    return a;
  }
  function makeStub(id) {
    const el = {
      id, textContent: '', value: '', style: {}, _handlers: [], _attrs: {},
      scrollTop: 0, scrollHeight: 400, clientHeight: 100, offsetHeight: 30,
      _html: '', _qcache: {},
      classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
      getAttribute(n) { return Object.prototype.hasOwnProperty.call(el._attrs, n) ? el._attrs[n] : null; },
      hasAttribute(n) { return Object.prototype.hasOwnProperty.call(el._attrs, n); },
      addEventListener(_e, fn) { el._handlers.push(fn); },
      scrollIntoView() {},
      querySelector(sel) {
        if (sel.charAt(0) === '#') {
          const i = sel.slice(1);
          if (el.innerHTML.indexOf('id="' + i + '"') >= 0) return makeStub('qs-' + i);
          return el.querySelectorAll(sel)[0] || null;
        }
        const tag = sel.replace(/[#.\[].*$/, '');
        if (tag && new RegExp('<' + tag + '[\\s>]').test(el.innerHTML)) return makeStub('qs-' + sel);
        return el.querySelectorAll(sel)[0] || null;
      },
      querySelectorAll(sel) {
        // 纯 [data-*] 选择器按属性集合归一键：页面用长选择器绑定、测试用短选择器查询时
        // 必须拿到**同一批**对象，否则 handler 全丢，看起来像"按钮失灵"（其实是测试假象）。
        let key = sel;
        if (/^\[data-[a-z]+\](,\[data-[a-z]+\])*$/.test(sel)) key = sel.split(',').sort().join(',');
        if (el._qcache[key]) return el._qcache[key];
        let html = el.innerHTML;
        if (/data-etf/.test(sel) && html.indexOf('data-etf=') < 0) {
          html = '';                                   // 表格行在子容器里（stub 不真的嵌套）
          for (const s of els.values()) html += s.innerHTML;
        }
        let arr;
        if (/\.mf-tab/.test(sel)) {
          arr = [...html.matchAll(/<button[^>]*data-tab="([^"]+)"/g)].map(m => {
            const b = makeStub('tab-' + m[1]); b._attrs['data-tab'] = m[1]; return b;
          });
        } else if (/data-etf/.test(sel)) {
          arr = [...html.matchAll(/<tr[^>]*data-etf="([^"]+)"/g)].map(m => {
            const t = makeStub('tr-' + m[1]); t._attrs['data-etf'] = m[1]; return t;
          });
        } else {
          arr = [];
          const names = [...new Set([...sel.matchAll(/data-([a-z]+)/g)].map(m => 'data-' + m[1]))];
          if (names.length) {
            for (const tag of html.match(/<button[^>]*>/g) || []) {
              const at = parseAttrs(tag);
              if (names.some(n => n in at)) { const b = makeStub('btn'); b._attrs = at; arr.push(b); }
            }
          }
        }
        const seen = new Set();
        arr = arr.filter(b => {
          const k = b.id + '|' + JSON.stringify(b._attrs);
          if (seen.has(k)) return false;
          seen.add(k); return true;
        });
        el._qcache[key] = arr;
        return arr;
      },
    };
    Object.defineProperty(el, 'innerHTML', {
      get() { return el._html; },
      set(v) { el._html = String(v == null ? '' : v); el._qcache = {}; },
    });
    return el;
  }
  const document = {
    getElementById(id) { if (!els.has(id)) els.set(id, makeStub(id)); return els.get(id); },
    querySelectorAll() { return []; }, querySelector() { return null; },
    addEventListener() {}, body: makeStub('body'),
  };
  const E = id => document.getElementById(id);
  const apiCalls = [];
  const LW = {
    sidebar: { render() {} },
    render: {
      esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, c =>
          ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
      },
    },
    api: {
      get(url) {
        apiCalls.push(url);
        if (url.indexOf('/api/live/etf_nt') === 0) {
          return Promise.resolve(url.indexOf('view=detail') >= 0 ? detail : overview);
        }
        return Promise.resolve({ ok: false, error: 'stub: 非本测试范围' });
      },
    },
  };
  const sandbox = { document, window: {}, LW, console, setTimeout, Promise, JSON, Date, Math,
                    Number, String, Object, Array, parseInt, parseFloat, isNaN, encodeURIComponent };
  sandbox.globalThis = sandbox;
  vm.createContext(sandbox);

  console.log('='.repeat(74));
  console.log('[0] 执行页面内联脚本');
  try { vm.runInContext(SRC, sandbox, { filename: 'moneyflow-inline.js' });
    chk(true, '脚本执行无异常'); }
  catch (e) { chk(false, '脚本执行无异常', e.message); process.exit(1); }

  console.log('='.repeat(74));
  console.log('[1] 点「ETF量化看板」Tab');
  const tabs = E('mf-tabs');
  const tabBtns = tabs.querySelectorAll('.mf-tab');
  const labels = [...tabs.innerHTML.matchAll(/data-tab="([^"]+)">([^<]+)</g)].map(m => m[1]);
  chk(tabBtns.length === 5, 'Tab 数量 = 5（实测 ' + tabBtns.length + '）');
  console.log('     ' + labels.join(' | '));
  chk(labels[3] === 'board' && labels[4] === 'etf', 'Tab 顺序：…板块五档 → etf（在其后）');
  const etfTab = tabBtns.find(b => b.getAttribute('data-tab') === 'etf');
  etfTab._handlers.forEach(fn => fn());
  chk(apiCalls.some(u => u.indexOf('view=overview') >= 0), '点击后请求 view=overview');
  chk(E('mf-p-etf').style.display === '', 'ETF 卡片显示');
  chk(E('mf-p-board').style.display === 'none', '板块五档卡片隐藏');

  await new Promise(r => setTimeout(r, 150));

  console.log('='.repeat(74));
  console.log('[2] 总览渲染结果');
  const kpi = E('mf-etf-kpi').innerHTML;
  const bar = E('mf-etf-bar').innerHTML;
  const chart = E('mf-etf-chart').innerHTML;
  const legend = E('mf-etf-legend').innerHTML;
  const note = E('mf-etf-note').innerHTML;
  const nRow = overview.rows.length;
  chk(kpi.indexOf('国家队 ETF') >= 0 && kpi.indexOf(String(overview.kpi.n_nt)) >= 0,
      'KPI 含国家队 ETF 数 ' + overview.kpi.n_nt);
  chk(kpi.indexOf('国家队合计持有') >= 0, 'KPI 含「国家队合计持有」');
  chk(kpi.indexOf(String(overview.kpi.report_latest_std)) >= 0,
      'KPI 含最新标准报告期 ' + overview.kpi.report_latest_std);
  chk(/<button[^>]*data-er="66"/.test(bar), '工具条含区间按钮 data-er=66');
  chk(/<button[^>]*data-ei="/.test(bar), '工具条含指数叠加开关');
  chk(/<button[^>]*data-es="chg_q"/.test(bar), '工具条含排序按钮 data-es=chg_q');
  chk(chart.indexOf('<svg') >= 0 && chart.indexOf('<polyline') >= 0, 'SVG 折线图已生成');
  chk(chart.indexOf('#c084fc') >= 0, '图中含季频线（紫）');
  chk(chart.indexOf('#22d3ee') >= 0, '图中含日频线（青）');
  chk(legend.indexOf('季频合计份额') >= 0, '图例含季频合计份额');
  chk(legend.indexOf('深市无日频历史') >= 0, '图例标注深市无日频历史');
  chk((note.match(/⚠/g) || []).length === (overview.caveats || []).length,
      '口径警示渲染 ' + (overview.caveats || []).length + ' 条');
  const rows = (E('mf-etf-body').innerHTML.match(/<tr[^>]*data-etf=/g) || []).length;
  chk(rows === nRow, '明细表 ' + nRow + ' 行（实测 ' + rows + '）');
  chk(E('mf-etf-body').innerHTML.indexOf('国家队占比') >= 0 &&
      E('mf-etf-body').innerHTML.indexOf('新进') >= 0, '表头含国家队占比 / 新进');
  chk(E('mf-etf-cnt').textContent.indexOf('共 ' + nRow + ' 只') >= 0,
      '计数文案正确（' + E('mf-etf-cnt').textContent + '）');
  chk(E('mf-etf-share-h').textContent.indexOf('仅标准季末') >= 0, '标题注明「仅标准季末」');
  chk(E('mf-etf-share-h').textContent.indexOf('仅沪市') >= 0, '标题注明「仅沪市」');

  console.log('='.repeat(74));
  console.log('[3] 点「3月」区间 → 重渲染（★必须与 bindBar 用同一选择器串取按钮）');
  const BAR_SEL = '[data-rng],[data-lv],[data-pd],[data-ord],[data-bt],[data-fl],[data-so],'
                + '[data-er],[data-ei],[data-es]';
  const barBtns = E('mf-etf-bar').querySelectorAll(BAR_SEL);
  const b3 = barBtns.find(b => b.getAttribute('data-er') === '66');
  chk(!!b3, '找到 3月 按钮');
  if (b3) b3._handlers.forEach(fn => fn());
  chk((E('mf-etf-body').innerHTML.match(/<tr[^>]*data-etf=/g) || []).length === nRow,
      '切区间后明细仍 ' + nRow + ' 行');
  chk(/共 6[0-9] 个交易日/.test(E('mf-etf-share-h').textContent),
      '区间切换生效（' + E('mf-etf-share-h').textContent.slice(0, 110) + '）');

  console.log('='.repeat(74));
  console.log('[4] 点「全部」→ 季频长历史不被日频窗口裁掉');
  const bAll = barBtns.find(b => b.getAttribute('data-er') === '0');
  if (bAll) bAll._handlers.forEach(fn => fn());
  const nq = overview.quarter_series.length;
  chk(new RegExp('共 ' + nq + ' 期').test(E('mf-etf-share-h').textContent),
      '「全部」显示全部 ' + nq + ' 期季频');

  console.log('='.repeat(74));
  console.log('[5] 点明细表 ' + sh + ' 行 → 加载详情');
  const trs = E('mf-p-etf').querySelectorAll('tr[data-etf]');
  chk(trs.length === nRow, '可点行 ' + nRow + ' 条');
  const row = trs.find(t => t.getAttribute('data-etf') === sh);
  chk(!!row, '找到 ' + sh + ' 行');
  row._handlers.forEach(fn => fn());
  chk(apiCalls.some(u => u.indexOf('view=detail') >= 0 && u.indexOf(sh) >= 0),
      '点击后请求 detail&code=' + sh);

  await new Promise(r => setTimeout(r, 150));

  console.log('='.repeat(74));
  console.log('[6] 详情渲染结果');
  const dh = E('mf-etf-det-h').innerHTML;
  const det = E('mf-etf-det').innerHTML;
  const dchart = E('mf-etf-det-chart').innerHTML;     // 双轴图写在子容器里（stub 不嵌套）
  chk(dh.length > 0 && dh.indexOf('国家队占比') >= 0, '详情标题含代码/国家队占比');
  chk(dchart.indexOf('<svg') >= 0, '详情双轴图已生成');
  chk(det.indexOf('十大持有人 · 最新期') >= 0, '含「十大持有人最新期」表');
  chk(det.indexOf('上一期对比') >= 0, '含「上一期对比」表');
  chk(dchart.indexOf('收盘价') >= 0 && dchart.indexOf('日频份额') >= 0 &&
      dchart.indexOf('季频期末总份额') >= 0, '详情图例三项齐全');
  chk(det.indexOf('★国家队') >= 0, '国家队持有人带 ★国家队 标记');

  console.log('='.repeat(74));
  console.log(failures === 0 ? 'ALL PASS（0 failures）' : failures + ' FAILURES');
  process.exit(failures === 0 ? 0 : 1);
})().catch(e => { console.error('FATAL', e); process.exit(2); });
