/* deck/stock_link.js — 全站个股代码联动组件（2026-08-12 用户需求#181）
 * 板块数据互通：任意页面出现的股票代码自动可点 → 弹窗展示个股全息
 * （评级/维度/远期池三池/止损止盈/因子归因/审批历史/远期收益）
 * 用法：<script src="/stock_link.js"></script>（自动扫描 .code-link 或含股票代码的元素）
 */
(function () {
  const RE = /(\d{6}\.(?:SZ|SH|BJ))|(\d{6})/g;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function fmtPct(v) {
    if (v == null || isNaN(v)) return '—';
    return (v * 100 > 0 ? '+' : '') + (v * 100).toFixed(1) + '%';
  }

  /* 弹窗 */
  let modal = null;
  function showModal(html) {
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'lw-stock-link';
      modal.style.cssText = 'position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(2,8,23,.55);z-index:9999;display:flex;align-items:center;justify-content:center';
      modal.addEventListener('click', function (e) { if (e.target === modal) hideModal(); });
      document.body.appendChild(modal);
    }
    modal.innerHTML = '<div style="background:#fff;border-radius:14px;max-width:640px;width:92%;max-height:82vh;overflow:auto;padding:18px 22px;box-shadow:0 20px 60px rgba(0,0,0,.35)">' + html + '</div>';
    modal.style.display = 'flex';
  }
  function hideModal() { if (modal) modal.style.display = 'none'; }
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') hideModal(); });

  function drawKline(bars, canvasId, infoId) {
    const c = document.getElementById(canvasId);
    if (!c || !bars || !bars.length) return;
    const dpr = window.devicePixelRatio || 1;
    const cssW = c.clientWidth || 640, cssH = 230;
    c.width = Math.round(cssW * dpr); c.height = Math.round(cssH * dpr);
    const ctx = c.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, cssW, cssH);
    const padL = 8, padR = 52, padT = 8, gap = 22, volH = 42;
    const plotW = Math.max(60, cssW - padL - padR);
    const plotH = cssH - padT - gap - volH - 18;
    let hi = -Infinity, lo = Infinity;
    bars.forEach(function (b) { hi = Math.max(hi, b.h); lo = Math.min(lo, b.l); });
    if (!isFinite(hi) || !isFinite(lo) || hi <= lo) return;
    const y = function (p) { return padT + (hi - p) / (hi - lo) * plotH; };
    const n = bars.length, step = plotW / n, bw = Math.max(1, Math.min(9, step * 0.66));
    ctx.font = '10px system-ui,sans-serif'; ctx.fillStyle = '#94A3B8'; ctx.textAlign = 'left';
    for (let i = 0; i <= 4; i++) {
      const p = lo + (hi - lo) * i / 4, yy = y(p);
      ctx.strokeStyle = '#EEF2F7'; ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(padL + plotW, yy); ctx.stroke();
      ctx.fillText(p.toFixed(2), padL + plotW + 5, yy + 3);
    }
    let vmax = 0; bars.forEach(function (b) { vmax = Math.max(vmax, b.v || 0); });
    const volTop = padT + plotH + gap;
    const vyd = function (v) { return volTop + volH - (vmax ? (v / vmax) * volH : 0); };
    bars.forEach(function (b, i) {
      const x = padL + step * (i + 0.5);
      const up = b.c >= b.o;
      const col = up ? '#e74c3c' : '#27ae60';
      ctx.strokeStyle = col; ctx.fillStyle = col;
      ctx.beginPath(); ctx.moveTo(x, y(b.h)); ctx.lineTo(x, y(b.l)); ctx.stroke();
      const y1 = y(Math.max(b.o, b.c)), y2 = y(Math.min(b.o, b.c));
      ctx.fillRect(x - bw / 2, y1, bw, Math.max(1, y2 - y1));
      ctx.globalAlpha = 0.55;
      ctx.fillRect(x - bw / 2, vyd(b.v || 0), bw, volTop + volH - vyd(b.v || 0));
      ctx.globalAlpha = 1;
    });
    ctx.fillStyle = '#94A3B8'; ctx.textAlign = 'center';
    const tick = Math.max(1, Math.floor(n / 4));
    for (let i = 0; i < n; i += tick) {
      ctx.fillText(bars[i].d.slice(5), padL + step * (i + 0.5), cssH - 4);
    }
    const last = bars[bars.length - 1];
    const info = document.getElementById(infoId);
    if (info) {
      const chg = last.pct != null ? (last.pct > 0 ? '+' : '') + last.pct.toFixed(2) + '%' : '—';
      info.innerHTML = bars[0].d + ' ~ ' + last.d + ' · 收 <b>' + last.c.toFixed(2) +
        '</b>（' + chg + '）· 高 ' + hi.toFixed(2) + ' / 低 ' + lo.toFixed(2) +
        ' · 前复权日K';
    }
  }

  async function openStock(code) {
    showModal('<div style="text-align:center;color:#64748B">⏳ 正在聚合 ' + esc(code) + ' 全板块数据…</div>');
    try {
      const [r, kr] = await Promise.all([
        fetch('/api/stock_check?code=' + encodeURIComponent(code)),
        fetch('/api/stock_kline?code=' + encodeURIComponent(code) + '&days=250')
      ]);
      const d = await r.json();
      let k = null;
      try { k = await kr.json(); } catch (e) { k = null; }
      if (!d.ok) { showModal('<h3 style="margin:0 0 10px">' + esc(code) + '</h3><div style="color:#C0392B">' + esc(d.error || '查询失败') + '</div>'); return; }
      const lk = d.linkage || {};
      const poolCN = { auto_pitch: '🏆 自动入池', machine_top01: '🤖 机器强因子', human_select: '🧑 人工选择' };
      const sp = lk.pool_stop_plan || d.stop_plan || {};
      const fwd = d.forward || {};
      const rows = [
        ['🏅 综合评级', '<b>' + esc(d.rating || '—') + '</b>' + (d.conclusion ? '<div class="mini" style="color:#64748B;margin-top:4px">' + esc(d.conclusion) + '</div>' : '')],
        ['🎯 远期池', lk.pool_type ? '<b>' + esc(poolCN[lk.pool_type] || lk.pool_type) + '</b><div class="mini">T+1 ' + fmtPct((fwd.t1 || {}).ret) + ' · T+5 ' + fmtPct((fwd.t5 || {}).ret) + '</div>' : '<span style="color:#94A3B8">不在远期池</span>'],
        ['🛡 止损止盈', sp ? '<div class="mini">' + (sp.stop_loss_pct ? esc(sp.stop_loss_pct) + '% 硬止损 · ' : '') + (sp.time_stop_weeks ? esc(sp.time_stop_weeks) + ' 周时间止损 · ' : '') + (sp.max_drawdown_pct ? esc(sp.max_drawdown_pct) + '% 回撤' : '') + (sp.trailing_ma ? ' · 追踪MA' + esc(sp.trailing_ma) : '') + '</div>' : '—'],
        ['🧪 因子归因', lk.factors ? '<div class="mini">' + Object.entries(lk.factors).map(function (x) { return esc(x[0]) + '=' + (+x[1]).toFixed(2); }).join(' · ') + (lk.signal_family ? '（' + esc(lk.signal_family) + '家族）' : '') + '</div>' : '<span style="color:#94A3B8">无归因记录</span>'],
        ['📋 审批历史', lk.decisions && lk.decisions.length ? '<div class="mini">' + lk.decisions.map(function (x) { return x.date + (x.env ? ' @' + esc(x.env) : ''); }).join('<br>') + '</div>' : '<span style="color:#94A3B8">无审批记录</span>'],
        ['📊 持仓', d.position ? '<div class="mini">' + esc(d.position.status || '') + ' · 成本 ' + esc(d.position.cost || '—') + '</div>' : '<span style="color:#94A3B8">未持仓</span>'],
      ];
      const kl = (k && k.ok) ? (
        '<div style="margin:8px 0 12px;border:1px solid #E2E8F0;border-radius:10px;padding:10px 12px">' +
          '<div style="display:flex;align-items:baseline;gap:8px;flex-wrap:wrap">' +
            '<b style="font-size:13px">日K线</b><span class="mini">' + esc(k.adjust === 'qfq' ? '前复权' : '不复权') + ' · ' + k.days + ' 根</span>' +
            '<span style="margin-left:auto;font-size:11px;color:#64748B" id="sl-krange">' +
              '<button data-kr="60" class="sl-kr">60</button> <button data-kr="120" class="sl-kr">120</button> <button data-kr="250" class="sl-kr">250</button></span>' +
          '</div>' +
          '<canvas id="sl-kcanvas" style="width:100%;height:230px;display:block;margin-top:4px"></canvas>' +
          '<div id="sl-kinfo" class="mini" style="font-size:11px;color:#64748B;margin-top:2px"></div>' +
          '<div style="margin-top:8px;display:flex;align-items:center;gap:8px;flex-wrap:wrap">' +
            '<button id="sl-zxg" class="v2-btn" style="padding:5px 10px;font-size:12px">加入通达信自选股</button>' +
            '<label class="mini" style="font-size:11px;color:#64748B;display:inline-flex;align-items:center;gap:4px"><input type="checkbox" id="sl-autozxg"> 打开时自动加入</label>' +
            '<span id="sl-zxgmsg" class="mini" style="font-size:11px;color:#64748B"></span></div>' +
        '</div>'
      ) : '<div class="mini" style="color:#C0392B;margin:8px 0">K线不可用：' + esc((k && k.error) || '接口失败') + '</div>';
      const html =
        '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">' +
        '<h3 style="margin:0">' + esc(d.name || d.code) + ' <span style="color:#64748B;font-size:13px">' + esc(d.code) + '</span></h3>' +
        '<button onclick="StockLink.close()" style="background:none;border:none;font-size:18px;cursor:pointer;color:#64748B" title="关闭">✕</button></div>' +
        '<div id="sl-modal-close" style="display:none"></div>' +
        kl +
        rows.map(function (r) {
          return '<div style="padding:8px 0;border-bottom:1px solid #EEF2F7;font-size:13px"><div style="color:#64748B;font-size:11px;margin-bottom:2px">' + r[0] + '</div>' + r[1] + '</div>';
        }).join('') +
        '<div style="margin-top:12px;font-size:11px;color:#94A3B8;text-align:center">点击股票代码即可查看日K线 · 可加入通达信自选股</div>';
      showModal(html);
      if (k && k.ok) {
        let cur = k.bars || [];
        const redraw = function (n) { drawKline(cur.slice(-n), 'sl-kcanvas', 'sl-kinfo'); };
        redraw(120);
        document.querySelectorAll('.sl-kr').forEach(function (b) {
          b.onclick = function () { redraw(parseInt(b.getAttribute('data-kr'), 10) || 120); };
        });
        const auto = document.getElementById('sl-autozxg');
        if (auto) {
          auto.checked = localStorage.getItem('sl_auto_zxg') === '1';
          auto.onchange = function () { localStorage.setItem('sl_auto_zxg', auto.checked ? '1' : '0'); };
        }
        const zb = document.getElementById('sl-zxg');
        if (zb) zb.onclick = async function () {
          const msg = document.getElementById('sl-zxgmsg');
          zb.disabled = true; if (msg) { msg.textContent = '写入中…'; msg.style.color = '#64748B'; }
          try {
            const rr = await fetch('/api/live/tdx_watchlist', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code: d.code }) });
            const jd = await rr.json();
            if (msg) {
              if (jd.ok) { msg.textContent = (jd.added ? '✓ 已加入自选股' : '已在自选股中') + '（共 ' + jd.total + ' 只）' + (jd.added ? ' · ' + (jd.tdx_running ? '通达信正在运行：重启终端后生效（已备份）' : '打开终端即可看到') : ''); msg.style.color = jd.tdx_running ? '#b45309' : '#27ae60'; }
              else { msg.textContent = '✕ ' + (jd.error || '写入失败'); msg.style.color = '#C0392B'; }
            }
          } catch (e) {
            if (msg) { msg.textContent = '✕ ' + e.message; msg.style.color = '#C0392B'; }
          } finally { zb.disabled = false; }
        };
        if (zb && auto && auto.checked) setTimeout(function () { zb.click(); }, 300);
      }
    } catch (e) {
      showModal('<h3 style="margin:0 0 10px">' + esc(code) + '</h3><div style="color:#C0392B">连接失败：' + esc(e.message) + '</div>');
    }
  }

  let NAME2CODE = null, CODE2NAME = null, MAP_LOADED = false, SCHEDULED = false;

  function bindEl(el) {
    if (!el || el.dataset.slBound) return;
    if (el.closest && el.closest('#lw-stock-link,button,a,input,select,textarea,pre,code')) return;
    const code = el.dataset.code || (el.textContent.trim().match(/\d{6}/) || [])[0];
    if (!code) return;
    el.dataset.slBound = '1';
    el.style.cursor = 'pointer';
    el.style.textDecoration = 'underline dotted';
    el.style.textUnderlineOffset = '3px';
    el.addEventListener('click', function (ev) {
      ev.preventDefault();
      ev.stopPropagation();
      openStock(String(code));
    });
  }

  function maybeLinkText(node) {
    if (!node || !node.nodeValue) return;
    const raw = node.nodeValue, t = raw.trim();
    if (!t || t.length > 24) return;
    const p = node.parentElement;
    if (!p) return;
    if (p.closest && p.closest('#lw-stock-link,button,a,input,select,textarea,pre,code,script,style,#sidebar,.v2-h,h1,h2,h3,.code-link,[data-code]')) return;
    let code = null;
    const m = t.match(/^(\d{6})(?:\.(SH|SZ|BJ))?$/i);
    if (m) {
      if (CODE2NAME && !CODE2NAME[m[1]]) return;
      code = m[1];
    } else if (NAME2CODE && NAME2CODE[t]) {
      code = NAME2CODE[t];
    }
    if (!code) return;
    const span = document.createElement('span');
    span.className = 'code-link';
    span.dataset.code = code;
    span.textContent = t;
    const frag = document.createDocumentFragment();
    const lead = raw.match(/^\s*/)[0], trail = raw.match(/\s*$/)[0];
    if (lead) frag.appendChild(document.createTextNode(lead));
    frag.appendChild(span);
    if (trail) frag.appendChild(document.createTextNode(trail));
    p.replaceChild(frag, node);
  }

  function scan() {
    document.querySelectorAll('.code-link, [data-code]').forEach(bindEl);
    if (!document.body) return;
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
      acceptNode: function (n) {
        const t = n.nodeValue && n.nodeValue.trim();
        if (!t || t.length > 24) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(maybeLinkText);
  }

  function scheduleScan() {
    if (SCHEDULED) return;
    SCHEDULED = true;
    setTimeout(function () { SCHEDULED = false; scan(); }, 200);
  }

  function loadNames() {
    fetch('/api/stock_names').then(function (r) { return r.json(); }).then(function (d) {
      if (!d || !d.ok) return;
      CODE2NAME = d.by_code || {}; NAME2CODE = d.by_name || {}; MAP_LOADED = true;
      scan();
    }).catch(function () {});
  }

  function boot() {
    scan();
    if (document.body) new MutationObserver(scheduleScan).observe(document.body, { childList: true, subtree: true });
    loadNames();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
  window.StockLink = { open: openStock, close: hideModal, scan: scan };
})();
