/* deck/factor_perf.js — ★因子推荐质量（2026-08-13 #275）
   读 /api/live/factor_perf → 渲染"因子×pitch×远期业绩"表
   独立 JS 文件（避免生成器 f-string 花括号转义——#186/#265 教训根治） */
(function () {
  // ★缺陷修复：接口返回的 err/hint/因子名拼进 innerHTML 前必须转义（原样直接拼接 = XSS 注入口）
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  var box = document.getElementById('factor-perf-box');
  if (!box) return;
  box.innerHTML = '⏳ 加载中…';
  fetch('/api/live/factor_perf').then(function (r) { return r.json(); }).then(function (d) {
    if (!d.ok) {
      // ★2026-09-13：同 factors.html（v2）——失败时给出可执行修复路径，而非只有一句 err
      box.innerHTML = '❌ ' + esc(d.err) + (d.hint ? '<div class="mini" style="margin-top:6px;opacity:.7">修复：' + esc(d.hint) + '</div>' : '');
      return;
    }
    var rows = (d.factors || []).map(function (f) {
      var t1 = f.t1_avg != null
        ? '<b style="color:' + (f.t1_avg >= 0 ? 'var(--red)' : 'var(--green)') + '">' + (f.t1_avg * 100).toFixed(2) + '%</b>'
        : '<span style="opacity:.5">—</span>';
      var t5 = f.t5_avg != null
        ? '<b style="color:' + (f.t5_avg >= 0 ? 'var(--red)' : 'var(--green)') + '">' + (f.t5_avg * 100).toFixed(2) + '%</b>'
        : '<span style="opacity:.5">⏳ 未到期</span>';
      var win = f.t5_win != null ? (f.t5_win * 100).toFixed(0) + '%' : '—';
      var ex = f.excess_avg != null
        ? '<span style="color:' + (f.excess_avg >= 0 ? 'var(--red)' : 'var(--green)') + '">' + (f.excess_avg * 100).toFixed(2) + '%</span>'
        : '<span style="opacity:.5">—</span>';
      return '<tr><td><b>' + esc(f.factor) + '</b></td><td>' + f.n_pitch + '</td><td>' + f.n_done_t5 + '</td><td>' + t1 + '</td><td>' + t5 + '</td><td>' + win + '</td><td>' + ex + '</td></tr>';
    }).join('');
    box.innerHTML =
      '<div class="mini" style="margin-bottom:6px;opacity:.7">' + d.n_factors + ' 个因子 · ' + (d.n_rows || 0) + ' 条明细'
        + (d.source ? ' · 数据源 ' + d.source : '')
        + ' · T+5 到期后自动填充</div>' +
      '<table style="width:100%;border-collapse:collapse;font-size:12px"><thead><tr>' +
      '<th>因子</th><th>pitch 次数</th><th>T+5 完成</th><th>T+1 平均</th><th>T+5 平均</th><th>T+5 胜率</th><th>超额</th>' +
      '</tr></thead><tbody>' + (rows || '<tr><td colspan=7 class="mini">暂无数据</td></tr>') + '</tbody></table>';
  }).catch(function (e) { box.innerHTML = '❌ 加载失败: ' + e; });
})();
