/* deck/chain_status.js — 决策链状态条（2026-08-11 百轮#16）
 * 用法：<div class="chain-status" data-hide=""></div><script src="/chain_status.js"></script>
 * 一条链看全系统：观察池 → 择时 → 信号 → 机会池 → Pitch 长短线 → 持仓 → 止盈 → 风控 → 远期池
 * ★2026-10-01 优化（用户反馈"13 环节显示数据滞后"）：
 *   原来只看文件 mtime（<24h 绿 / 24-48h 黄 / >48h 红）—— 在周末/长假期间即使数据已经是最新交易日，
 *   也会一片黄。现在**内容日期优先**：
 *     ① 该环节 date >= 最新交易日 → 绿（数据已到最新交易日，与"几小时前"无关）；
 *     ② state=flat（空仓，快照无需更新）→ 绿并标「空仓」；
 *     ③ state=supplier_lag（供应商数据未交付）→ 黄并标「供应商滞后」（非系统故障）；
 *     ④ 否则退回文件新鲜度（<24h 绿 / <48h 黄 / 其余红）。
 */
(function () {
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  var CN = {
    观察池: 'watch', 新择时: 'timing', 今日信号: 'signal', 竞价信号: 'auction', 机会池: 'opp',
    'Pitch 长线': 'pitch', 'Pitch 短线': 'tech', 持仓: 'hold', 止盈引擎: 'tp',
    风控: 'risk', 分钟数据: 'min', 远期池: 'track', 实盘裁决: 'verdict'
  };
  function classify(n, latest) {
    if (n.state === 'flat') return 'ch-ok';
    if (n.state === 'off') return 'ch-off';
    if (n.state === 'supplier_lag') return 'ch-old';
    if (n.date && latest) return (n.date >= latest) ? 'ch-ok' : 'ch-bad';
    if (!n.ok) return 'ch-bad';
    return (n.age_h != null && n.age_h < 24) ? 'ch-ok' : 'ch-old';
  }
  function labelOf(n, latest, age) {
    if (n.state === 'flat') return '空仓';
    if (n.state === 'supplier_lag') return '供应商滞后';
    // ★2026-11-21：date_kind=generated 的 date 是生成戳（产物无数据日期字段），
    //   不能写成「2026-11-21 最新」（会与标题「最新交易日 11-20」矛盾）——与 v2 门户同口径。
    if (n.date_kind === 'generated' && n.date) return '生成于 ' + n.date;
    if (n.date && latest && n.date >= latest) return n.date + ' 最新';
    return age;
  }
  function mount() {
    var boxes = document.querySelectorAll('.chain-status');
    if (!boxes.length) return;
    fetch('/api/live/chain', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || !d.chain) return;
        var latest = d.latest_td || '';
        var sum = d.summary || null;
        var html = '<div class="chain-label">🔗 决策链数据状态' +
          (latest ? ' · 最新交易日 ' + esc(latest) : '') +
          (sum && sum.text ? ' · ' + esc(sum.text) : '') + '</div><div class="chain-nodes">';
        d.chain.forEach(function (n) {
          var cls = classify(n, latest);
          var age = n.age_h != null ? (n.age_h < 1 ? Math.round(n.age_h * 60) + '分' : n.age_h + 'h') : '缺失';
          var label = esc(CN[n.name] || n.name);
          var show = labelOf(n, latest, age);
          var tip = esc(n.file || '无文件') + (n.note ? '｜' + esc(n.note) : '')
            + (n.date_note ? '｜' + esc(n.date_note) : '');
          html += '<span class="chain-chip ' + cls + '" title="' + tip + '">' +
            label + ' <b>' + esc(show) + '</b></span>';
        });
        html += '</div>';
        boxes.forEach(function (b) { b.innerHTML = html; });
      })
      .catch(function () {});
  }
  // ★2026-08-11 百轮#41：全局预警横幅（止盈触发/止损临近/择时不适合/风控告警/数据断链）
  function mountAlerts() {
    var boxes = document.querySelectorAll('.alert-status');
    if (!boxes.length) return;
    fetch('/api/live/alerts', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || !d.ok) return;
        var als = d.alerts || [];
        var html;
        if (!als.length) {
          html = '<div class="alert-ok">✅ 无预警——全系统运行正常</div>';
        } else {
          var high = d.n_high || 0;
          html = '<div class="alert-title ' + (high ? 'alert-title-high' : '') + '">🚨 预警 ' +
            (high ? '<b>' + high + '</b> 条高优先' : '') +
            (d.n_mid ? ' · ' + d.n_mid + ' 条提醒' : '') + '</div><div class="alert-items">';
          als.forEach(function (a) {
            html += '<span class="alert-item ' + (a.level === 'high' ? 'alert-high' : 'alert-mid') +
              '" title="' + esc(a.msg) + '">[' + esc(a.cat) + '] ' + esc(a.msg) + '</span>';
          });
          html += '</div>';
        }
        boxes.forEach(function (b) { b.innerHTML = html; });
      })
      .catch(function () {});
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { mount(); mountAlerts(); });
  } else {
    mount(); mountAlerts();
  }
  // 5 分钟刷新一次
  setInterval(mount, 600000);
  setInterval(mountAlerts, 300000);
})();
