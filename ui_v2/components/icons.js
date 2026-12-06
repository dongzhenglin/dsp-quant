/* ui_v2/components/icons.js — SVG 几何图标库（★2026-08-13 #309 专业化去 emoji 后的视觉替代）
   用法：LW.icons.home / LW.icons.target ...（返回内联 SVG 字符串，stroke=currentColor 继承文字颜色）
   设计：24x24 线条风格，简洁几何，专业金融终端质感（不花哨） */
(function () {
  'use strict';
  var S = ' viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"';
  function svg(inner) { return '<svg' + S + '>' + inner + '</svg>'; }

  window.LW = window.LW || {};
  window.LW.icons = {
    home:     svg('<path d="M3 10.5L12 3l9 7.5"/><path d="M5 9.5V21h14V9.5"/><path d="M10 21v-6h4v6"/>'),
    target:   svg('<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3"/>'),
    bar:      svg('<path d="M5 20V10M12 20V4M19 20v-8"/>'),
    molecule: svg('<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="6" r="2.5"/><circle cx="12" cy="18" r="2.5"/><path d="M8 7.5l2.5 8M16 7.5l-2.5 8M7.5 8h9"/>'),
    calendar: svg('<rect x="4" y="5" width="16" height="16" rx="2"/><path d="M8 3v4M16 3v4M4 11h16"/>'),
    gauge:    svg('<path d="M5 19a9 9 0 1114 0"/><path d="M12 14l4-4"/><circle cx="12" cy="14" r="1.5"/>'),
    doc:      svg('<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/><path d="M9 12h6M9 16h6"/>'),
    db:       svg('<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>'),
    help:     svg('<circle cx="12" cy="12" r="9"/><path d="M9.5 9a2.5 2.5 0 114 1.8c-.8.4-1.5 1-1.5 2.2"/><circle cx="12" cy="17" r="0.4" fill="currentColor"/>'),
    chart:    svg('<path d="M4 20V10M4 20h16"/><path d="M7 16l4-5 3 3 5-7"/>'),
    funnel:   svg('<path d="M4 5h16l-6 7v5l-4 2v-7z"/>'),
    cpu:      svg('<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v3M15 2v3M9 19v3M15 19v3M2 9h3M2 15h3M19 9h3M19 15h3"/>'),
    etf:      svg('<path d="M4 20h16"/><rect x="6" y="11" width="3" height="6"/><rect x="11" y="6" width="3" height="11"/><rect x="16" y="14" width="3" height="3"/><path d="M6 7l4 2 4-3 4 2"/>'),
    /* ★2026-09-16 执行层（委托/止损/告警）导航图标：闪电=执行/下单 */
    bolt:     svg('<path d="M13 2L4.5 13.5H11l-1 8.5 8.5-11.5H12z"/>'),
    /* ★2026-09-29 大盘页导航图标：趋势折线 + 上箭头（与「回测」的 chart 区分——无基线、带箭头） */
    market:   svg('<path d="M4 16.5l4.5-4.5 3.5 3.5L20 8"/><path d="M14.5 8H20v5.5"/>'),
    /* ★2026-09-30 资金流向导航图标：高低不一的"资金柱"+ 基线（与「持仓」的 bar 区分——带基线、柱高无序） */
    flow:     svg('<path d="M4.5 19v-5"/><path d="M9.8 19V5"/><path d="M15.2 19v-8"/><path d="M20.5 19V7"/>' +
                  '<path d="M2 21h20"/>'),
    /* ★2026-10-03 大佬评审团导航图标：三人剪影（评审团 / jury） */
    users:    svg('<circle cx="9" cy="8" r="3"/><path d="M3.5 20c0-3 2.5-5 5.5-5s5.5 2 5.5 5"/>' +
                  '<circle cx="17" cy="9" r="2.4"/><path d="M15.6 15.3c2.6.2 4.9 2.1 4.9 4.7"/>'),
    /* ★2026-10-03 盘中监控导航图标：警铃（预警 / alert）——与「决策」的 target 明确区分 */
    alert:    svg('<path d="M6 9.5a6 6 0 1112 0v4.2l1.8 3.1H4.2L6 13.7z"/>' +
                  '<path d="M9.8 20.6a2.3 2.3 0 004.4 0"/>'),
    /* ★2026-10-04 因子工厂导航图标：锥形瓶（因子挖掘实验室 / flask）——
       与「因子」的 molecule（分子结构=因子池）区分：前者是"池"，后者是"产线" */
    factory:  svg('<path d="M9 3h6"/><path d="M10 3v6.2L5.6 17.4A2.4 2.4 0 007.8 21h8.4a2.4 2.4 0 002.2-3.6L14 9.2V3"/>' +
                  '<path d="M7.6 15.5h8.8"/><circle cx="11" cy="18" r="0.6" fill="currentColor"/>' +
                  '<circle cx="13.6" cy="19" r="0.5" fill="currentColor"/>')
  };
})();
