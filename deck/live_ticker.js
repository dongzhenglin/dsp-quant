/* ══════════════════════════════════════════════════════════════
   deck/live_ticker.js — 动态行情条 + 信息轮播（2026-08-13 #315 v3）
   彭博终端特征：黑底亮字 · 高速滚动 · 红绿强烈对比 · 紧迫倒计时
   中国习惯配色：红=涨/机会 绿=跌/风险（regional_conventions）
   ① 顶部滚动行情条：14s 无缝高速滚动 + 闪烁分隔符 + 机会稀缺标注
   ② 信息轮播：3s/条 快速切换 + 倒计时元素（T+5/日历窗口）
   ③ 数据源：timing_dash（温度/宽度/拥挤度/评分）+ portal_dash（机会/Pitch），30s 刷新
   ★#315 修复：温度/宽度/拥挤度原取 st.temp/st.ind_breadth_60（style_state 无此字段=数据未接入）
      → 改从 /api/live/timing_dash 的 temp_hist/width_hist/crowd_hist/score_hist 取末值；去 emoji
   ★2026-10-04 修复（温度/宽度显示 '—'）：三域在**后端**接「先供应商、后本地兜底」双通道
      （data/cache/sentiment/ · breadth/ · crowding/，由 scripts/build_*_cache.py 生成）
      ⇒ 序列不再为空；本文件补 ① 宽度配色对齐本仓 H5b 分档（<0.35 恐慌 / ≥0.7 亢奋，
      原用 0.2 属别的口径）② 每条挂 title 说明**来源/数据日/口径版本/滞后**，
      让"供应商原口径"与"本仓自算兜底"一眼可分。
   ══════════════════════════════════════════════════════════════ */
(function () {
  var els = document.querySelectorAll('.lt-bar');
  if (!els.length) return;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }
  function last(a) { return (a && a.length) ? a[a.length - 1] : null; }
  /* ★2026-10-04 修（温度/宽度未显示值 + 来源不可辨）：
     ① 数据已接**本地兜底**（/api/live/timing_dash 的 temp_hist / width_hist 由
        data/cache/sentiment/ 与 data/cache/breadth/ 供数，先供应商后本地兜底）——
        本文件原就取这两个序列，故**取值逻辑不必改**，缺的是：
     ② 宽度配色用了 `<=0.2` 这个**不属于本仓口径**的阈值（H5b 的极弱档是 0.35，
        `ui_v2/pages/pitch.html` 同款错误）⇒ 长期显示误导性的"正常"蓝色；
     ③ 两个数字都没有来源/数据日，用户无法分辨"供应商原口径"与"本仓自算兜底"。
        现补 title 悬浮说明（来源 / 数据日 / 口径版本 / 区间含义），配色与后端分档对齐。 */
  function srcTip(snap, src, histLen) {
    var s = snap || {};
    var ch = (src === 'local_fallback') ? '本地兜底（本仓自算，非供应商原口径）'
                                        : (src === 'vendor' ? '供应商交付' : '来源未知');
    var t = ch;
    if (s.date) t += ' · 数据日 ' + s.date;
    if (s.formula_version) t += ' · 口径 ' + s.formula_version;
    if (s.stale === true && s.lag_days != null) t += ' · ⚠滞后 ' + s.lag_days + ' 个交易日';
    if (histLen) t += ' · 序列 ' + histLen + ' 个交易日';
    return t;
  }
  function renderBar(bar, td, pd) {
    var th = td.temp_hist || [], wh = td.width_hist || [], ch = td.crowd_hist || [], sh = td.score_hist || [];
    var temp = last(th), width = last(wh), crowd = last(ch), score = last(sh);
    var pools = (pd && pd.pools) || {};
    var opp = (pools.opp_pool && pools.opp_pool.n != null) ? pools.opp_pool.n : '—';
    var pitch = (pools.pitch && pools.pitch.n != null) ? pools.pitch.n : '—';
    // 彭博式条目（红=机会 绿=风险）· 第 4 位=悬浮说明
    var items = [
      ['择时', score != null ? score.toFixed(1) : '—', score != null ? (score >= 70 ? '#ff4d4f' : (score >= 55 ? '#faad14' : '#52c41a')) : '#64748b',
        '择时四维评分（政策40%+宏观25%+情绪20%+宽度15%）'],
      ['温度', temp != null ? temp.toFixed(1) + '/100' : '—', temp != null ? (temp <= 30 ? '#ff4d4f' : (temp <= 60 ? '#faad14' : '#52c41a')) : '#64748b',
        '市场温度（越低越恐慌=买入区）' + (td.temp_zone ? ' · ' + td.temp_zone : '') + ' · ' + srcTip(td.sentiment, td.temp_source, th.length)],
      // ★宽度配色对齐后端 H5b 分档：<0.35 恐慌区（机会，红）/ ≥0.7 亢奋区（风险，琥珀）/ 其余中性蓝
      ['宽度', width != null ? (width * 100).toFixed(0) + '%' : '—', width != null ? (width < 0.35 ? '#ff4d4f' : (width >= 0.7 ? '#faad14' : '#38bdf8')) : '#64748b',
        '市场宽度 width5（近 5 日上涨家数占比）' + (width != null ? ' · ' + (width < 0.35 ? '恐慌区' : (width < 0.5 ? '偏冷' : (width < 0.65 ? '中性' : (width < 0.7 ? '偏热' : '亢奋区')))) : '')
        + (td.snapshot && td.snapshot.ind_breadth_60 != null ? ' · 行业宽度 ' + (td.snapshot.ind_breadth_60 * 100).toFixed(0) + '%' : '')
        + ' · ' + srcTip(td.snapshot, td.width_source, wh.length)],
      ['拥挤度', crowd != null ? (crowd * 100).toFixed(1) + '%' : '—', crowd != null ? (crowd >= 0.8 ? '#ff4d4f' : (crowd >= 0.5 ? '#faad14' : '#52c41a')) : '#64748b',
        '市场拥挤度分位（>80% 过热）· ' + srcTip(td.crowding, td.crowd_source, ch.length)],
      ['机会', opp, '#ff4d4f', '机会池只数'],
      ['Pitch', pitch, '#ff4d4f', '远期池只数']
    ];
    var html = '<div class="lt-track">';
    for (var copy = 0; copy < 2; copy++) {
      items.forEach(function (t) {
        html += '<span class="lt-item"' + (t[3] ? ' title="' + esc(t[3]) + '"' : '') + '><span class="lt-dot" style="background:' + t[2] + '"></span>' +
          '<b>' + t[0] + '</b> <span class="lt-val" style="color:' + t[2] + '">' + t[1] + '</span></span>' +
          '<span class="lt-sep">|</span>';
      });
      var lvl = (td.timing && td.timing.level) || '—';
      var zone = String(td.temp_zone || '').replace(/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}\u{FE00}-\u{FE0F}]/gu, '');
      html += '<span class="lt-item lt-msg"><b>环境</b> <span class="lt-val">' + esc(lvl) + ' · ' + esc(zone) + '</span></span><span class="lt-sep">|</span>';
    }
    html += '</div>';
    bar.innerHTML = html;
  }

  function loadBar(bar) {
    Promise.all([
      fetch('/api/live/timing_dash').then(function (r) { return r.json(); }),
      fetch('/api/live/portal_dash').then(function (r) { return r.json(); })
    ]).then(function (res) {
      renderBar(bar, res[0] || {}, res[1] || {});
    }).catch(function () {});
  }

  /* 信息轮播：3s/条 快速切换，倒计时 + high 置顶（彭博紧迫感） */
  var rotators = document.querySelectorAll('.lt-rotator');
  function loadRotator(rot) {
    // ★2026-09-25 修复（两条静默失败）：
    //   ① 原 `if (false && x.level === 'high')` → /api/live/alerts 的请求与遍历结果全丢，
    //      与本节注释「high 置顶」自相矛盾，且 startRotate 的 high 红色分支成为死代码 → 恢复生效。
    //   ② 原 `daysTo('2026-08-14')` + 文案「首批 5 只到期自动复核（08-14）」是写死的业务数据：
    //      日期一过 daysTo 返回 null → 该轮播项静默消失。改为数据驱动——/api/live/validation
    //      的 batches_review（按 pitch 批次实测 n / n_t5_done）+ t5_first_due_days（后端按
    //      最早批次实算的工作日 T+5），无数据时退化为「无此条」而不是虚假日期。
    Promise.all([
      fetch('/api/live/brief', { cache: 'no-store' }).then(function (r) { return r.json(); }).catch(function () { return {}; }),
      fetch('/api/live/alerts', { cache: 'no-store' }).then(function (r) { return r.json(); }).catch(function () { return {}; }),
      fetch('/api/live/validation', { cache: 'no-store' }).then(function (r) { return r.json(); }).catch(function () { return {}; })
    ]).then(function (res) {
      var items = (((res[0] || {}).items) || []).slice();
      (((res[1] || {}).alerts) || []).forEach(function (x) {
        if (x && x.level === 'high') items.unshift({ cat: '告警 ' + x.cat, msg: x.msg, level: 'high' });
      });
      var v = res[2] || {};
      var bs = ((v.batches_review || {}).batches) || [];
      var pend = 0, first = null;
      bs.forEach(function (b) {
        var left = (b.n || 0) - (b.n_t5_done || 0);
        if (left > 0) { pend += left; if (!first) first = b.entry_date; }
      });
      if (pend > 0 && first) {
        var dd = (v.t5_first_due_days != null && bs[0] && bs[0].entry_date === first)
          ? v.t5_first_due_days + ' 天后 · ' : '';
        items.unshift({ cat: 'T+5 复核', level: 'mid',
          msg: dd + pend + ' 只待 T+5 到期自动复核（首批 ' + String(first).slice(5) + ' 入池）' });
      } else if (bs.length) {
        items.unshift({ cat: 'T+5 复核', level: 'mid',
          msg: '全部 ' + bs.length + ' 批 T+5 已到期并复核完成' });
      }
      if (items.length) startRotate(rot, items);
    }).catch(function () {});
  }
  function startRotate(rot, items) {
    var i = 0;
    function show() {
      var it = items[i % items.length];
      var color = it.level === 'high' ? '#ff4d4f' : (it.level === 'mid' ? '#faad14' : '#0f172a');
      var bg = it.level === 'high' ? '#fef2f2' : (it.level === 'mid' ? '#fffbeb' : '#f8fafc');
      rot.style.background = bg;
      rot.innerHTML = '<span class="lt-rot-cat" style="color:' + color + '">' + esc(it.cat || '') + '</span>' +
        ' <span class="lt-rot-msg">' + esc(it.msg || '') + '</span>';
      i++;
    }
    show();
    setInterval(show, 3000);
  }

  els.forEach(function (bar) {
    loadBar(bar);
    setInterval(function () { loadBar(bar); }, 30000);
    // 数字跳动
    bar.addEventListener('DOMNodeInserted', function () {
      var val = bar.querySelectorAll('.lt-val');
      val.forEach(function (v, idx) {
        v.style.transition = 'opacity .3s';
        v.style.opacity = '0';
        setTimeout(function () { v.style.opacity = '1'; }, 30 + idx * 20);
      });
    }, false);
  });
  document.querySelectorAll('.lt-rotator').forEach(function (r) {
    loadRotator(r);
  });
})();
