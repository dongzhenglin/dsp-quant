/* ★2026-08-13 #289 深色侧边栏 → ★2026-08-15 StyleKit Linear Style
   Sidebar: 256px, bg #111114, nav labels #a1a1aa,
   active item: #5e6ad2 left border + rgba(94,106,210,.2)→#1c1c22 bg.
   底部：数据日 + 择时（读 portal_dash，LW.api 冗余兜底）

   ★2026-10-03 菜单配置化：菜单项（id/名称/图标/链接/顺序/开关）唯一真源 =
   config/ui_menu.yaml → /api/ui/menu。本文件内的 ITEMS 只作**首帧兜底**
   （接口缺失/异常时行为与改动前完全一致，不会白屏）；接口返回后按配置重绘。

   ★2026-10-03 菜单扁平化（二级 → 一级）+ 两列：
   「更多」二级分组取消，组内 4 项（大佬/日报/数据/说明）全部提升为一级菜单 → 一级共 15 项；
   15 项单列在 768px 高窗口下会溢出（底部菜单被截断）→ 主菜单改为**两列网格**（.sb-grid）。
   接口若仍返回 `menu.more`（旧后端），本文件也会把它按一级菜单接到 main 之后渲染，不再折叠。 */
(function () {
  // —— 内置兜底（与 config/ui_menu.yaml.example 同一份内容；接口不可用时用这个）——
  var ITEMS = [
    { id: 'portal',   label: '门户',   ic: 'home',     url: '/' },
    /* ★2026-09-29 新增「大盘」→ ★2026-09-30 口径改为**同花顺 830000「A股平均股价」**：
       日频平均股价页（元/股），自有数据以来；830000 未接入时自动退回本地流通市值加权口径。
       放在「门户」之后——门户 → 大盘 是同一条"先看全局"的动线。 */
    { id: 'market',   label: '大盘',   ic: 'market',   url: '/market' },
    /* ★2026-09-30 新增「资金」：资金流向看板（大盘/申万行业/个股/东财板块五档）。
       紧挨「大盘」——大盘看价格，资金看钱，是同一条"先看全局"的动线。 */
    { id: 'moneyflow', label: '资金',  ic: 'flow',     url: '/moneyflow' },
    { id: 'control',  label: '控制',   ic: 'cpu',      url: '/control' },
    { id: 'pitch',    label: '决策',   ic: 'target',   url: '/pitch' },
    { id: 'holdings', label: '持仓',   ic: 'bar',      url: '/holdings' },
    /* ★2026-09-16 新增「执行」：执行层（委托生命周期 / 止损监控 / 告警）此前无界面入口。
       放在「持仓」之后（持仓 → 执行 是同一条操作动线）。 */
    { id: 'execution', label: '执行',  ic: 'bolt',     url: '/execution' },
    /* ★2026-10-03 新增「监控」：盘中监控（操作计划多情景预案 / 全市场异动 / 预警流水）。
       放在「执行」之后——与决策→持仓→执行构成同一条操作动线。 */
    { id: 'monitor',  label: '监控',   ic: 'alert',    url: '/monitor' },
    { id: 'factors',  label: '因子',   ic: 'molecule', url: '/factors' },
    /* ★2026-10-04 新增「工厂」：因子工厂（AlphaGPT 蒸馏的公式挖掘产线：词表/海选/组合层裁决）。
       紧挨「因子」——因子看池子，工厂看产线，是同一条"因子从哪来"的动线。 */
    { id: 'factory',  label: '工厂',   ic: 'factory',  url: '/factory' },
    { id: 'backtest', label: '回测',   ic: 'chart',    url: '/backtest' },
    { id: 'pitchtrack', label: '远期', ic: 'funnel',   url: '/pitchtrack' },
    /* ★2026-10-03 原「更多」二级分组项 → 一级菜单（紧随「远期」之后） */
    { id: 'panel',    label: '大佬',   ic: 'users',    url: '/panel' },
    { id: 'report',   label: '日报',   ic: 'doc',      url: '/report' },
    { id: 'data',     label: '数据',   ic: 'db',       url: '/data' },
    { id: 'help',     label: '说明',   ic: 'help',     url: '/help' }
  ];
  // ★2026-10-03 二级菜单已全部提升为一级 → 本组恒为空（保留变量以免旧配置路径报错）
  var MORE = [];
  // 菜单模型（接口返回后替换；接口异常时保持内置兜底）
  var MODEL = { main: ITEMS, more: MORE, src: 'builtin' };
  var upgradeTried = false;   // 每页只尝试一次配置化升级（防 render↔loadMenu 相互递归）

  // 菜单文案转义（配置来源；标签/标题插入 HTML 前统一转义，防引号截断属性）
  function _esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function _norm(rows) {
    var out = [];
    (rows || []).forEach(function (r, i) {
      if (!r || r.enabled === false || !r.id) return;
      // ★兼容两种来源：内置兜底用 ic:…；配置接口用 icon:…（已归一化的项再归一化也稳定）
      out.push({ id: String(r.id), label: r.label || r.id, ic: r.icon || r.ic || '', url: r.url || '#',
                 order: (r.order == null ? (i + 1) * 10 : r.order) });
    });
    out.sort(function (a, b) { return (a.order - b.order) || String(a.label).localeCompare(String(b.label)); });
    return out;
  }

  window.LW = window.LW || {};
  LW.sidebar = {
    render: function (elId, opts) {
      var el = document.getElementById(elId);
      if (!el) return;
      var IC = LW.icons || {};
      var active = (opts && opts.active) || 'portal';
      /* ★2026-10-03 一级菜单扁平化：main + more 统一按一级渲染（旧后端若仍下发 more，
         这里接到 main 之后，不再折叠成二级分组）→ 共 15 项，按 .sb-grid 两列排布。 */
      var all = _norm(MODEL.main).concat(_norm(MODEL.more));
      var html =
        '<div class="sb">' +
          '<div class="sb-brand" title="Deepseek HARNESS Quant">' +
            '<span class="sb-brand-text">Deepseek HARNESS <span style="font-weight:400">Quant</span></span>' +
          '</div>' +
          '<nav class="sb-nav">' +
            /* ★2026-10-03 两列网格：一级菜单 15 项，单列在 768px 高窗口下会溢出（底部被截断） */
            '<div class="sb-grid">' +
              all.map(function (it) {
                var cls = it.id === active ? 'sb-item active' : 'sb-item';
                return '<a class="' + cls + '" href="' + _esc(it.url) + '" title="' + _esc(it.label) + '">' +
                       (IC[it.ic] || '') + '<span class="sb-lb">' + _esc(it.label) + '</span></a>';
              }).join('') +
            '</div>' +
          '</nav>' +
          '<div class="sb-search" id="' + elId + '-srch"></div>' +
          '<div class="sb-foot" id="' + elId + '-foot">' +
            '<span class="sb-mini">数据日 …</span>' +
            '<span class="sb-mini">择时 …</span>' +
          '</div>' +
        '</div>';
      el.innerHTML = html;
      /* ★2026-10-03 「更多」折叠组已取消（二级项全部提升为一级菜单）→ 不再有展开/收起逻辑。 */
      // 单股搜索（#311：全站可搜——依赖 search.js，未加载则跳过）
      try { if (LW.search) LW.search.render(elId + '-srch', '搜索股票代码/名称'); } catch (e) {}
      // ★#312 顶部滚动信息栏（#166 动态 ticker 恢复——彭博式黑底滚动）
      // ★2026-08-16 只保留黑色行情滚动条（lt-bar）；轮播提示条（lt-rotator）已删除——用户要求
      try {
        var wrap = document.querySelector('.v2-wrap');
        if (wrap && !document.getElementById('lt-inject')) {
          var holder = document.createElement('div');
          holder.id = 'lt-inject';
          holder.innerHTML = '<div class="lt-bar" style="margin-bottom:6px"></div>';
          wrap.insertBefore(holder, wrap.firstChild);
          var s = document.createElement('script');
          s.src = '/live_ticker.js';
          document.head.appendChild(s);
        }
      } catch (e) {}
      // ★2026-08-16 构建模式徽章：/api/build_mode 返回 dev 时显示「DEV 开发版」（release/失败隐藏）
      LW.api.get('/api/build_mode').then(function (bm) {
        var badge = document.getElementById(elId + '-devbadge');
        if (!badge) return;
        if (bm && bm.mode === 'dev') {
          badge.style.display = 'inline-block';
          badge.title = bm.hint || '内部测试构建，非公测发布版';
        }
      }).catch(function () {});
      LW.api.get('/api/live/portal_dash').then(function (d) {
        var tm = (d.timing && d.timing.timing) || {};
        var dd = d.data_date || (d.brief && d.brief.date) || tm.date || '';
        var f = document.getElementById(elId + '-foot');
        if (!f) return;
        var sc = tm.score != null ? tm.score : '…';
        var lv = tm.level || '';
        f.innerHTML =
          '<span class="sb-mini">数据日 ' + dd + '</span>' +
          '<span class="sb-mini">择时 ' + sc + (lv ? ' · ' + lv : '') + '</span>';
      }).catch(function () {});
      // ★2026-10-03 首帧用内置兜底 → 随后按 config/ui_menu.yaml 升级（一次性，失败静默）
      if (!upgradeTried) { upgradeTried = true; LW.sidebar.loadMenu(elId, opts); }
    },
    // ★2026-10-03 配置化菜单：首帧用内置兜底，随后按 /api/ui/menu（config/ui_menu.yaml）重绘；
    //   接口失败/字段缺失 → 静默保持内置（与改动前行为一致，无白屏风险）。
    //   ★2026-10-03 扁平化：不再比较 more_label/more_default_open（分组已取消，字段仅回显）；
    //   `menu.more` 若仍有内容，则与 main 一起参与签名比较并按一级菜单渲染。
    loadMenu: function (elId, opts) {
      try {
        LW.api.get('/api/ui/menu').then(function (d) {
          if (!d || d.ok === false || !d.menu) return;
          var main = _norm(d.menu.main), more = _norm(d.menu.more);
          if (!main.length && !more.length) return;
          var sig = function (r) { return r.map(function (x) { return x.id + '|' + x.label + '|' + x.ic + '|' + x.url; }).join(','); };
          var same = sig(main) === sig(_norm(MODEL.main)) && sig(more) === sig(_norm(MODEL.more));
          if (same && MODEL.src === 'config') return;      // 无变化不重绘（避免闪动）
          MODEL.main = main; MODEL.more = more;
          MODEL.src = 'config';
          LW.sidebar.render(elId, opts);
        }).catch(function () {});
      } catch (e) {}
    }
  };
})();

/* ★2026-10-03 侧栏控件：**隐藏/显示菜单栏 单按钮** + 宽度拖拽手柄
   （合并原「brand 内折叠按钮 + 悬浮展开按钮」两件控件 → 一个按钮来回切，按一下隐藏、再按一下显示）

   ★为什么两件控件都挂在 document.body、而**不是** .sb 里面：
     LW.sidebar.render() 在 /api/ui/menu 返回后会**整块重建 .sb**（el.innerHTML = html），
     任何 append 进 .sb 的控件都会被冲掉 —— 实测改前 `.sb-fold-btn` 与 `.sb-resize` 在真实页面
     DOM 里命中数都是 **0**（折叠按钮消失 ⇒ 根本没有可用的隐藏入口；宽度手柄同样失效）。
     改成 body 级 position:fixed、位置由 --sb-w 计算后，重建多少次都不会再掉。

   位置：按钮始终贴侧栏右缘（--sb-w - 42px）；隐藏后侧栏移出视口，按钮回到窗口左上角（left:10px），
   此时内容区已 padding-left:0，按钮浮在内容之上 —— 所以"隐藏后再点一次"永远够得着。
   状态记忆 localStorage：quant.sb.collapsed；宽度记忆：quant.sb.w。 */
(function () {
  var COLL = 'quant.sb.collapsed';
  var WKEY = 'quant.sb.w';
  var MIN = 200, MAX = 420, DEF = 256;

  function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }

  // —— 宽度：只写 CSS 变量（不依赖 .sb 是否存在，重建也不受影响）——
  function applyW(px) {
    var v = Math.max(MIN, Math.min(MAX, Math.round(px)));
    document.documentElement.style.setProperty('--sb-w', v + 'px');
    lsSet(WKEY, String(v));
    return v;
  }
  function currentW() {
    var v = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--sb-w'));
    return (v >= MIN && v <= MAX) ? v : DEF;
  }

  // —— 折叠态 ——
  function isCollapsed() { return document.body.classList.contains('sb-collapsed'); }
  function setCollapsed(c) {
    c = !!c;
    if (isCollapsed() === c) return;                    // 幂等
    document.body.classList.toggle('sb-collapsed', c);
    if (!isNarrow()) lsSet(COLL, c ? '1' : '0');   // ★P-F-19 窄屏开合不写盘（见 autoCollapse）
    var b = document.getElementById('sb-toggle-menu');
    if (b) {
      b.title = c ? '显示菜单栏' : '隐藏菜单栏';
      b.setAttribute('aria-expanded', c ? 'false' : 'true');
    }
  }

  // ★2026-10-06 P-F-19：窄屏（≤900px）默认自动收起侧栏（app.css 里 ≤900px 侧栏已改抽屉覆盖层，
  //   内容区全宽；若仍展开会盖住内容）。区分「自动收起」与「用户选择」：只回收自己加的那次；
  //   窄屏下的开合不写 localStorage，避免在手机上点一次就把桌面端的侧栏偏好也改掉。
  var NARROW_MQ = '(max-width:900px)';
  function isNarrow() { return !!(window.matchMedia && window.matchMedia(NARROW_MQ).matches); }
  var _autoCollapsed = false;
  function autoCollapse() {
    if (!document.body) return;
    if (isNarrow()) {
      if (!isCollapsed()) { document.body.classList.add('sb-collapsed'); _autoCollapsed = true; }
    } else if (_autoCollapsed) {
      if (isCollapsed()) document.body.classList.remove('sb-collapsed');
      _autoCollapsed = false;
    }
  }

  function mount() {
    if (!document.body) return;

    // ① 宽度拖拽手柄（贴侧栏右缘；侧栏隐藏时 CSS 直接 display:none）
    if (!document.querySelector('.sb-resize')) {
      var h = document.createElement('div');
      h.className = 'sb-resize';
      h.title = '拖拽调整侧栏宽度';
      h.addEventListener('mousedown', function (ev) {
        ev.preventDefault();
        var startX = ev.clientX, startW = currentW();
        h.classList.add('dragging');
        document.body.style.cursor = 'col-resize';
        document.body.style.userSelect = 'none';
        function move(e2) { applyW(startW + (e2.clientX - startX)); }
        function up() {
          h.classList.remove('dragging');
          document.body.style.cursor = '';
          document.body.style.userSelect = '';
          document.removeEventListener('mousemove', move);
          document.removeEventListener('mouseup', up);
        }
        document.addEventListener('mousemove', move);
        document.addEventListener('mouseup', up);
      });
      document.body.appendChild(h);
    }

    // ② 隐藏/显示 菜单栏 单按钮（同一个按钮来回切；chevron 由 CSS 随 body.sb-collapsed 翻转）
    if (!document.getElementById('sb-toggle-menu')) {
      var b = document.createElement('button');
      b.id = 'sb-toggle-menu';
      b.className = 'sb-toggle';
      b.type = 'button';
      b.setAttribute('aria-controls', 'sb');
      b.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none">' +
        '<path d="M14.5 6.5L9 12l5.5 5.5" stroke="currentColor" stroke-width="2" ' +
        'stroke-linecap="round" stroke-linejoin="round"/></svg>';
      b.addEventListener('click', function () { setCollapsed(!isCollapsed()); });
      document.body.appendChild(b);
      b.title = isCollapsed() ? '显示菜单栏' : '隐藏菜单栏';
      b.setAttribute('aria-expanded', isCollapsed() ? 'false' : 'true');
    }
  }

  function boot() {
    var savedW = parseInt(lsGet(WKEY), 10);
    if (savedW >= MIN && savedW <= MAX) applyW(savedW);
    // 首帧就把折叠态落上（避免"先展开再收起"的闪动）；直接加类、不走 setCollapsed 的幂等判断
    if (lsGet(COLL) === '1' && document.body) document.body.classList.add('sb-collapsed');
    autoCollapse();   // ★P-F-19 窄屏默认收起（在 mount 之前，与首帧类名同批生效）
    if (window.matchMedia) { try { window.matchMedia(NARROW_MQ).addEventListener('change', autoCollapse); } catch (e) {} }
    mount();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();


/* ★2026-12-01：全站加载个股联动（所有页面都引 sidebar.js）——名称/代码可点开K线、加自选股。
   pitch.html 已显式加载则跳过；不阻塞侧栏。 */
(function () {
  try {
    if (window.StockLink || document.getElementById('lw-stock-link-script')) return;
    var s = document.createElement('script');
    s.id = 'lw-stock-link-script';
    s.src = '/stock_link.js';
    s.async = true;
    document.head.appendChild(s);
  } catch (e) {}
})();
