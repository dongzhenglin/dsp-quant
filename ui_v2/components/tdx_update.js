/* ui_v2/components/tdx_update.js — 「通达信更新」公共弹层（2026-11-30）
 *
 * 数据页头部 / 任务页（数据页 Tab 8）各有一个按钮（data-tdx-open），共用本弹层：
 *   GET  /api/live/tdx_catalog        可更新项（快速/慢速/不可用 + 最近数据日）
 *   POST /api/live/tdx_update         后台串行执行（单飞）
 *   GET  /api/live/tdx_update_status  轮询进度
 *
 * 设计纪律：
 *   · 只展示后端白名单项，前端不硬编码脚本/命令；
 *   · 不可用项置灰并显示原因（缺终端文件/缺数据源软件）；
 *   · 慢速项（分钟/分红）默认不勾，明确标「慢」；
 *   · 执行完只提示，页面自身 20s 轮询会刷新数据；不强制 reload。
 */
(function () {
  'use strict';
  var R = window.LW && LW.render;
  function esc(s) { return R ? R.esc(s) : String(s == null ? '' : s); }

  var CSS = ''
    + '.tdx-mask{position:fixed;inset:0;background:rgba(0,0,0,.62);z-index:9999;display:flex;'
    + 'align-items:center;justify-content:center;padding:24px}'
    + '.tdx-box{background:#131316;border:1px solid #2a2a30;border-radius:10px;width:min(760px,96vw);'
    + 'max-height:86vh;display:flex;flex-direction:column;box-shadow:0 18px 60px rgba(0,0,0,.6)}'
    + '.tdx-hd{display:flex;align-items:center;gap:10px;padding:14px 16px;border-bottom:1px solid #232329}'
    + '.tdx-hd b{font-size:15px}.tdx-hd .mini{color:#a1a1aa;font-size:12px}'
    + '.tdx-hd button{margin-left:auto;background:none;border:0;color:#a1a1aa;font-size:20px;cursor:pointer}'
    + '.tdx-body{padding:8px 16px 4px;overflow:auto}'
    + '.tdx-row{display:grid;grid-template-columns:22px 1fr auto;gap:8px 10px;padding:11px 0;'
    + 'border-bottom:1px solid #1e1e24;align-items:start}'
    + '.tdx-row:last-child{border-bottom:0}'
    + '.tdx-row input{margin-top:3px}'
    + '.tdx-row .nm{font-size:13px;color:#f4f4f5;font-weight:600}'
    + '.tdx-row .meta{grid-column:2 / 4;font-size:11px;color:#8b8b95;line-height:1.6}'
    + '.tdx-row .meta code{color:#c084fc}'
    + '.tdx-row .st{font-size:11px;white-space:nowrap;color:#a1a1aa}'
    + '.tdx-row .st.ok{color:#4ade80}.tdx-row .st.bad{color:#eb5757}.tdx-row .st.run{color:#f2c94c}'
    + '.tdx-row.off{opacity:.5}'
    + '.tdx-b{display:inline-block;font-size:10px;padding:0 5px;border-radius:4px;margin-left:6px;'
    + 'background:#2a2a30;color:#d4d4d8;font-weight:500;vertical-align:1px}'
    + '.tdx-b.slow{background:#3a2f1a;color:#f2c94c}'
    + '.tdx-b.pc{background:#1d2a3a;color:#7dd3fc}'
    + '.tdx-ft{display:flex;align-items:center;gap:8px;padding:12px 16px;border-top:1px solid #232329}'
    + '.tdx-ft .msg{flex:1;font-size:12px;color:#a1a1aa;min-height:16px}'
    + '.tdx-ft button{background:#1d1d23;border:1px solid #33333c;color:#e4e4e7;border-radius:6px;'
    + 'padding:7px 12px;font-size:12px;cursor:pointer}.tdx-ft button.primary{background:#5e6ad2;border-color:#5e6ad2}'
    + '.tdx-ft button:disabled{opacity:.55;cursor:default}'
    + '.tdx-prog{height:4px;background:#1e1e24;margin:0 16px 8px;border-radius:2px;overflow:hidden;display:none}'
    + '.tdx-prog.on{display:block}'
    + '.tdx-prog > i{display:block;height:100%;width:0;background:linear-gradient(90deg,#5e6ad2,#8b5cf6);transition:width .3s}'
    + '.tdx-out{grid-column:2 / 4;font-size:11px;color:#8b8b95;white-space:pre-wrap;'
    + 'max-height:90px;overflow:auto;background:#0f0f12;border:1px solid #1e1e24;border-radius:5px;padding:6px}';

  function injectCss() {
    if (document.getElementById('tdx-css')) return;
    var st = document.createElement('style');
    st.id = 'tdx-css';
    st.textContent = CSS;
    document.head.appendChild(st);
  }

  var M = null, CAT = null, LAST = null, TIMER = null;

  function modal() {
    if (M) return M;
    injectCss();
    var d = document.createElement('div');
    d.id = 'tdx-modal';
    d.className = 'tdx-mask';
    d.style.display = 'none';
    d.innerHTML = ''
      + '<div class="tdx-box" role="dialog" aria-label="通达信更新">'
      + '  <div class="tdx-hd"><b>通达信更新</b>'
      + '    <span class="mini">打开通达信终端后，选择数据源一键更新（快速项默认勾选）</span>'
      + '    <button data-tdx-close="1" title="关闭">×</button></div>'
      + '  <div class="tdx-prog" id="tdx-prog"><i id="tdx-progbar"></i></div>'
      + '  <div class="tdx-body" id="tdx-list"><div class="mini" style="padding:14px">加载中…</div></div>'
      + '  <div class="tdx-ft"><span class="msg" id="tdx-msg"></span>'
      + '    <button id="tdx-quick">快速更新</button>'
      + '    <button id="tdx-postclose" title="盘后更新：全市场日线 / 指数 / 板块 / 财务 gpcw / 北向（约 5 分钟，后台跑）">盘后更新</button>'
      + '    <button id="tdx-run" class="primary">更新选中</button>'
      + '    <button data-tdx-close="1">关闭</button></div>'
      + '</div>';
    document.body.appendChild(d);
    M = d;
    d.addEventListener('click', function (ev) {
      var t = ev.target;
      if (t && t.closest && t.closest('[data-tdx-close]')) { close(); return; }
      if (t && t.id === 'tdx-quick') { runQuick(); return; }
      if (t && t.id === 'tdx-postclose') { runPostclose(); return; }
      if (t && t.id === 'tdx-run') { runSelected(); return; }
    });
    return d;
  }

  function open() {
    modal().style.display = 'flex';
    msg('加载数据源目录…');
    LW.api.get('/api/live/tdx_catalog').then(function (r) {
      if (!r || r.ok === false) { msg('目录加载失败：' + ((r && r.error) || '未知错误')); return; }
      CAT = r.items || [];
      LAST = r.status || null;
      renderList();
      renderProgress(LAST && LAST.progress);
      if (LAST && LAST.busy) { msg('更新进行中…'); poll(); }
      else if (LAST && LAST.finished_at) { msg('上次：' + LAST.finished_at + (LAST.ok ? ' 成功' : ' 有失败')); }
      else { msg(''); }
    }).catch(function (e) { msg('目录加载失败：' + String(e)); });
  }

  function close() {
    if (TIMER) { clearTimeout(TIMER); TIMER = null; }
    if (M) M.style.display = 'none';
  }

  function msg(s) {
    var el = document.getElementById('tdx-msg');
    if (el) el.textContent = s || '';
  }

  function itemState(it) {
    if (!it) return '';
    var st = it.status || '';
    var pr = (LAST && LAST.progress) || {};
    if (st === 'running') {
      var t = (pr.item === it.key && pr.total) ? ' ' + pr.done + '/' + pr.total : '';
      return '<span class="st run">更新中' + t + '…</span>';
    }
    if (st === 'done') return '<span class="st ok">✓ ' + (it.elapsed != null ? it.elapsed + 's' : '完成') + '</span>';
    if (st === 'failed') return '<span class="st bad">✕ 失败' + (it.elapsed != null ? ' ' + it.elapsed + 's' : '') + '</span>';
    return '<span class="st">待更新</span>';
  }

  function renderProgress(p) {
    var box = document.getElementById('tdx-prog');
    var bar = document.getElementById('tdx-progbar');
    if (!box || !bar) return;
    if (!p || !p.item || (!LAST || !LAST.busy)) {
      box.classList.remove('on');
      bar.style.width = '0';
      return;
    }
    box.classList.add('on');
    bar.style.width = Math.max(0, Math.min(100, Number(p.percent) || 0)) + '%';
  }

  function renderList() {
    var box = document.getElementById('tdx-list');
    if (!box) return;
    var stMap = {};
    ((LAST && LAST.items) || []).forEach(function (x) { stMap[x.key] = x; });
    var h = '';
    (CAT || []).forEach(function (it) {
      var off = !it.available;
      var checked = it.quick && it.available;
      var st = stMap[it.key];
      h += '<div class="tdx-row' + (off ? ' off' : '') + '">'
        + '<input type="checkbox" data-tdx-key="' + esc(it.key) + '"' + (checked ? ' checked' : '')
        + (off ? ' disabled' : '') + '>'
        + '<div><span class="nm">' + esc(it.label) + '</span>'
        + '<span class="tdx-b' + (it.quick ? '' : (it.postclose ? ' pc' : ' slow')) + '">'
        + (it.quick ? '快' : (it.postclose ? '盘后' : '慢')) + '</span>'
        + (off ? '<span class="tdx-b slow">不可用</span>' : '') + '</div>'
        + '<div>' + itemState(st) + '</div>'
        + '<div class="meta">通道：' + esc(it.channel) + '<br>目标：<code>' + esc(it.target)
        + '</code> · 预计 ' + esc(it.est) + ' · 最近 ' + esc(it.last || '—')
        + (it.reason ? '<br><span style="color:#eb5757">' + esc(it.reason) + '</span>' : '') + '</div>'
        + (st && st.tail ? '<details class="tdx-out"><summary>输出</summary>' + esc(st.tail) + '</details>' : '')
        + '</div>';
    });
    box.innerHTML = h || '<div class="mini">没有可更新项</div>';
    renderProgress(LAST && LAST.progress);
  }

  function selected() {
    var out = [];
    document.querySelectorAll('#tdx-list [data-tdx-key]:checked').forEach(function (el) {
      out.push(el.getAttribute('data-tdx-key'));
    });
    return out;
  }

  function runQuick() {
    document.querySelectorAll('#tdx-list [data-tdx-key]').forEach(function (el) {
      var key = el.getAttribute('data-tdx-key');
      var it = (CAT || []).filter(function (x) { return x.key === key; })[0];
      el.checked = !!(it && it.quick && it.available);
    });
    runSelected();
  }

  function runPostclose() {
    document.querySelectorAll('#tdx-list [data-tdx-key]').forEach(function (el) {
      var key = el.getAttribute('data-tdx-key');
      var it = (CAT || []).filter(function (x) { return x.key === key; })[0];
      el.checked = !!(it && it.postclose && it.available);
    });
    var n = selected().length;
    if (!n) { msg('没有可用的盘后更新项'); return; }
    msg('盘后更新 ' + n + ' 项（全市场日线/指数/板块/财务/北向，约 5 分钟）…');
    runSelected();
  }

  function runSelected() {
    var keys = selected();
    if (!keys.length) { msg('请先勾选要更新的数据源'); return; }
    msg('启动中…');
    setBusy(true);
    LW.api.post('/api/live/tdx_update', { items: keys }).then(function (r) {
      if (!r || r.ok === false) { msg('启动失败：' + ((r && r.error) || '未知错误')); setBusy(false); return; }
      LAST = r;
      renderList();
      msg('已启动 ' + keys.length + ' 项，后台执行中…');
      poll();
    }).catch(function (e) { msg('启动失败：' + String(e)); setBusy(false); });
  }

  function setBusy(b) {
    ['tdx-quick', 'tdx-postclose', 'tdx-run'].forEach(function (id) {
      var el = document.getElementById(id); if (el) el.disabled = !!b;
    });
  }

  function poll() {
    if (TIMER) clearTimeout(TIMER);
    TIMER = setTimeout(function () {
      LW.api.get('/api/live/tdx_update_status').then(function (r) {
        if (!r || r.ok === false) { msg('状态读取失败：' + ((r && r.error) || '')); setBusy(false); return; }
        LAST = r;
        renderList();
        if (r.busy) {
          var cur = (r.current || '');
          var pr = r.progress || {};
          var done = (r.items || []).filter(function (x) { return x.status === 'done' || x.status === 'failed'; }).length;
          var pct = (pr.percent != null ? pr.percent : 0);
          msg('更新中… ' + done + '/' + (r.items || []).length +
              (cur ? '（当前 ' + cur + ' ' + pct + '%' + (pr.total ? ' · ' + pr.done + '/' + pr.total : '') + '）' : ''));
          renderProgress(pr);
          poll();
        } else {
          setBusy(false);
          renderProgress(null);
          msg(r.ok ? '✓ 更新完成（页面数据会在下次轮询刷新）' : '有项目失败，展开输出查看原因');
          setTimeout(function () { LW.api.get('/api/live/tdx_catalog').then(function (rr) {
            if (rr && rr.ok) { CAT = rr.items || []; renderList(); }
          }); }, 600);
        }
      }).catch(function (e) { msg('状态读取失败：' + String(e)); setBusy(false); });
    }, 1200);
  }

  document.addEventListener('click', function (ev) {
    var t = ev.target;
    if (t && t.closest && t.closest('[data-tdx-open]')) {
      ev.preventDefault();
      open();
    }
  });

  window.LW = window.LW || {};
  window.LW.tdxUpdate = { open: open, close: close };

  // 深链：/data?tdx=1 或 /control?tdx=1 直接打开（也用于无头渲染自检）
  try {
    if ((new URLSearchParams(window.location.search)).get('tdx') === '1') {
      setTimeout(open, 600);
    }
  } catch (e) { /* ignore */ }
})();
