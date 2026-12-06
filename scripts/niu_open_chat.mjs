#!/usr/bin/env node
/**
 * 牛散开聊器 —— 7 位牛散人格【分别】独立会话选股 + 决策自动入远期池（数据全部来自 API，无硬编码业务数据）
 *
 * 作用：与每位牛散人格分别建立/续用独立会话，把与控制页 buildSnapshot() **同源**的量化快照发给
 *       对方，等它回出「回答本轮文本」的那条回复，并把回复末尾的 {"niu_decisions":[...]} 契约
 *       自动 POST 入远期池（pool_type=niu_select，入池即享 fwd T+1/5/20/60 自动验证）。
 *
 * 用法：
 *   node scripts/niu_open_chat.mjs                     # 与全部人格分别开聊（不等答复）
 *   node scripts/niu_open_chat.mjs --record            # ★推荐：等答复并自动入远期池（--record 未显式给 --wait 时默认 420s）
 *   node scripts/niu_open_chat.mjs --only fengliu,linyuan
 *   node scripts/niu_open_chat.mjs --ask "复核当前持仓风险"
 *   node scripts/niu_open_chat.mjs --dry-run           # 只构建快照并落盘（不发对话、不入池）
 *   node scripts/niu_open_chat.mjs --concurrency 4     # 并发档（默认 4；DSH 活跃子代理上限 8）
 *   node scripts/niu_open_chat.mjs --no-retry-truncated # 关闭"疑似截断自动重发一次"
 *
 * 环境变量：DSH_BRIDGE_URL（默认 http://127.0.0.1:3080）、LWQUANT_URL（默认 http://127.0.0.1:8787）
 *   ★LWQUANT_URL 默认用 127.0.0.1 而不是 localhost：Deck 只绑 IPv4（实测 LISTEN 127.0.0.1:8787），
 *     用 localhost 时解析到 ::1 会连不上（或被别的监听者接走），是真实踩过的坑。
 *
 * ★2026-10-06 修复的真实缺陷（原版会静默产出错数据；行号/数字均为当轮实测）：
 *   1. 快照三处读错键（与控制页 F-1/F-2/F-3 同类；控制页已修，本脚本漏修）：
 *      · 择时：原 fetch '/api/regime' —— 该响应是 2002-01… 的月度键，level 永远取不到 ⇒ 恒 '—'，
 *        真实防御期信号（timing_dash: level='不适合买入' score=32.9）被静默丢弃；
 *        控制页 ui_v2/pages/control.html:808 早已改用 '/api/live/timing_dash' ⇒ 现同源。
 *      · 因子强共识：原读 hits.hits || hits.strong_hits，实际键是 top/all（control.html:835）。
 *      · turn_low：原读 tl.top || tl.entries || tl.list，实际键是 items（control.html:842）。
 *   2. 机会池：原无条件拉 '/api/pool'（实测 1,338,620 B，占整次快照 90%+）；改为与控制页
 *      F-17 同源的逐档回退：'/api/live/opportunities_brief?limit=20'（实测 3,537 B）
 *      → '/api/pool?lite=1&limit=20' → '/api/pool' 全量（前两档 404/500/超时才降级）。
 *   3. 「回答回复」判据：原 lastAssistant() 取"最后一条 assistant"。新建 persona 时桥先建 boot 轮
 *      （user(boot) → assistant(boot 回复)，桥 dsq-quant-bridge.js:540-548），随后才 sendMessage 发
 *      用户文本 ⇒ 轮询一开始就能看到 assistant ⇒ **把 boot 回复当决策入池**
 *      （docs/自检_控制页_20261006.md §10.19.3 实测：6 位入池文本原本都是 boot 回复）。
 *      现改为与桥 /quant/niu/recent 的 replyIndex 同义的判据：**最后一条 user 之后第一条 assistant**，
 *      且该 user 必须含本轮发送文本的前缀（= 本轮文本已落盘）；连续 2 次 (消息数, 文本长度) 不变
 *      **且回复"看起来完整"**（含 JSON 契约 或 ≥400 字）才判完成 —— ★本轮实测：zhangmengzhu 第 2 回合
 *      流式输出停在中途 57 字，仅看"连续 2 次不变"会把它当完成 ⇒ 半截文本 + contract_found=false 入池未写盘。
 *   4. 并发：7 位一起 POST 时第 7 位会撞 DSH 活跃子代理上限 8（桥返回 429
 *      code=subagent_limit_reached）⇒ 改分批（默认 4/批，批次内并行等待），429 时打印桥给的 hint
 *      并如实记录，不再把"排队失败"当成"已发起"。
 *   5. 疑似截断自动重发：某位回复"不含契约"时，自动再发一条"上一轮被截断，请重新完整输出"（每轮最多 1 次，
 *      可用 --no-retry-truncated 关闭）——本轮 zhangmengzhu 就是靠这条补上的。
 *   ★入池（POST /api/niu/record）统一走 Deck(:8787)：入池日由后端取最新交易日、persona 白名单校验、
 *     parse_repair 留痕、轮次 round 与覆盖留痕都由后端给出 —— 脚本只原样回显，不再自行解析 JSON。
 *
 * 运行产物（可清理的临时区，不写产品文件）：_tmp/niu_run/<时间戳>/{snapshot.txt,run_log.json,reply_*.txt}
 */
const HARNESS = (process.env.DSH_BRIDGE_URL || 'http://127.0.0.1:3080').replace(/\/$/, '');
const QUANT = (process.env.LWQUANT_URL || 'http://127.0.0.1:8787').replace(/\/$/, '');

const argv = process.argv.slice(2);
const arg = (name, def) => {
  const i = argv.indexOf('--' + name);
  if (i < 0) return def;
  const v = argv[i + 1];
  return v === undefined || v.startsWith('--') ? true : v;
};
const only = String(arg('only', '') || '').split(',').map(s => s.trim()).filter(Boolean);
const ask = String(arg('ask', '') || '');
const doRecord = Boolean(arg('record', false));
const dryRun = Boolean(arg('dry-run', false));
/* --record 而未显式给 --wait ⇒ 默认等 420s（否则"等答复并入池"这件事根本不会发生） */
const waitSec = argv.includes('--wait') ? (Number(arg('wait', 0)) || 0)
  : (doRecord ? 420 : 0);
const concurrency = Math.max(1, Math.min(8, Number(arg('concurrency', 4)) || 4));
const retryTruncated = !argv.includes('--no-retry-truncated');
const POLL_MS = 5000;
const POOL_LIMIT = 20;
/* 与控制页 control.html:887-891 同源同序（轻量优先 + 逐档回退） */
const POOL_URLS = [
  '/api/live/opportunities_brief?limit=' + POOL_LIMIT,
  '/api/pool?lite=1&limit=' + POOL_LIMIT,
  '/api/pool'
];
const POOL_LITE_MAX_BYTES = 262144;   /* 256 KB：超过它判"轻量档未生效"（实测全量 1.34 MB / 轻量 3.5 KB） */
const DEFAULT_ASK_NEW = '请基于这份量化快照做你的选股决策：对你关注的 Pitch 候选卡与当前持仓逐张给出取向'
  + '（buy / hold / sell / watch 之一）与一句话理由；最后一行按契约输出纯 JSON。';
const DEFAULT_ASK_RESUME = '请基于最新快照复核你的判断，并给出本轮决策（格式同上：逐卡取向 + 末行纯 JSON）。';
const RETRY_ASK = '你上一轮的回复在输出中途被截断了（会话里只留了半截，末尾缺 JSON 决策契约）。'
  + '请重新完整输出本轮决策：对你关注的 Pitch 候选卡与当前持仓逐张给出取向（buy/hold/sell/watch）与一句话理由，'
  + '最后一行必须是以 }]} 结尾的纯 JSON 对象 {"niu_decisions":[...]}（其后不得再有任何字符）。';

const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function getJSON(url, ms = 20000) {
  try {
    const r = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(ms) });
    const t = await r.text();
    try { return { ok: r.ok, status: r.status, bytes: Buffer.byteLength(t), json: JSON.parse(t) }; }
    catch { return { ok: false, status: r.status, bytes: Buffer.byteLength(t), json: null, error: 'non-json' }; }
  } catch (e) { return { ok: false, status: -1, bytes: 0, json: null, error: e.cause?.code || e.message }; }
}
async function postJSON(url, body, ms = 120000) {
  try {
    const r = await fetch(url, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(ms)
    });
    const t = await r.text();
    try { return { status: r.status, json: JSON.parse(t) }; }
    catch { return { status: r.status, json: { ok: false, error: 'non-json: ' + t.slice(0, 120) } }; }
  } catch (e) { return { status: -1, json: { ok: false, error: e.cause?.code || e.message } }; }
}

/** 与控制页 buildSnapshot()（control.html:802-870）+ F-17 机会池同源：六路量化 API → 文本快照 */
async function buildSnapshot() {
  const [p, h, rg, hits, tl] = await Promise.all([
    getJSON(QUANT + '/api/pitch_v2'), getJSON(QUANT + '/api/live/holdings'),
    getJSON(QUANT + '/api/live/timing_dash'), getJSON(QUANT + '/api/live/strong_hits'),
    getJSON(QUANT + '/api/live/turnlow_top')
  ]).then(a => a.map(x => x.json));
  const endpoints = {};
  const miss = [];
  const L = [];
  L.push('【量化全量数据快照】');
  L.push('日期: ' + ((p && p.date) || '—'));
  endpoints['/api/pitch_v2'] = (p && p.date) || 'null';
  if (rg) {
    const rgt = rg.timing || rg;
    L.push('【择时】' + (rgt.level || rg.level || '—') + (rgt.score != null ? ' ' + rgt.score + ' 分' : ''));
    endpoints['/api/live/timing_dash'] = (rgt.level || '—') + (rgt.score != null ? '/' + rgt.score : '');
  } else miss.push('择时');
  const ph = (h && h.position_risk) || {};
  const holds = ph.per_stock || [];
  const nameByCode = {};
  (((h || {}).portfolio || {}).positions || []).forEach(x => { if (x && x.code) nameByCode[String(x.code)] = x.name || ''; });
  const holdTxt = holds.map(x => String(x.code || '') + ((x.name || nameByCode[String(x.code)]) ? ' ' + (x.name || nameByCode[String(x.code)]) : ''))
    .filter(t => t.trim() !== '').join(', ');
  L.push('【当前持仓 ' + ((ph.n_holdings != null) ? ph.n_holdings : holds.length) + ' 只】' + holdTxt);
  if (!holds.length) miss.push('持仓');
  endpoints['/api/live/holdings'] = String(holds.length);
  const hitList = (hits && (hits.top || hits.all)) || [];
  if (Array.isArray(hitList) && hitList.length) {
    L.push('【因子强共识 ' + hitList.length + ' 只】');
    hitList.slice(0, 10).forEach(x => L.push('- ' + (x.code || '') + ' ' + (x.name || '') + (x.hits != null ? ' ×' + x.hits + '因子' : '')));
  } else miss.push('因子强共识(空)');
  const tlList = (tl && (tl.items || tl.top)) || [];
  if (Array.isArray(tlList) && tlList.length) {
    L.push('【turn_low 防守 top' + Math.min(10, tlList.length) + '】');
    tlList.slice(0, 10).forEach(x => L.push('- ' + (x.code || '') + ' ' + (x.name || '')));
  } else miss.push('turn_low(空)');
  endpoints['/api/live/turnlow_top'] = String(tlList.length);
  const pitch = (p && p.pitch) || [];
  L.push('【Pitch 候选卡 ' + pitch.length + ' 张】');
  pitch.forEach(c => {
    const sp = c.stop_plan || {};
    const stopTxt = sp.desc || (sp.stop_loss_pct != null ? '止损 ' + sp.stop_loss_pct + '%' : '');
    L.push('- ' + c.code + ' ' + c.name +
      ' | 评分 ' + Math.round(c.score || 0) +
      ' | 胜率 ' + Math.round((c.winrate_est || 0) * 100) + '%' +
      ' | 预期 +' + Math.round(c.upside_est || 0) + '%' +
      ' | ' + (c.otype_name || '') + (c.tier ? ' | ' + c.tier : '') + (stopTxt ? ' | ' + stopTxt : ''));
  });
  /* 机会池段：逐档回退（F-17 同源） */
  let pool = null, poolEndpoint = '', poolBytes = 0;
  for (const u of POOL_URLS) {
    const r = await getJSON(QUANT + u, 60000);
    if (r.ok && r.json) { pool = r.json; poolEndpoint = u; poolBytes = r.bytes; break; }
    console.error('  机会池档位失败: ' + u + ' → HTTP ' + r.status + (r.error ? ' ' + r.error : ''));
  }
  let plist = (pool && (pool.items || pool.opportunities || pool.pool)) || [];
  if (Array.isArray(plist) && plist.length) {
    if (poolBytes > POOL_LITE_MAX_BYTES) plist = plist.slice(0, POOL_LIMIT);   // 轻量未生效 ⇒ 本地截断，不再重下
    L.push('【机会池 ' + plist.length + ' 条】');
    plist.slice(0, POOL_LIMIT).forEach(o => L.push('- ' + (o.code || '') + ' ' + (o.name || '') + ' | ' +
      (o.otype_name || o.otype || '') + ' | 分 ' + (o.score != null ? Math.round(o.score) : '—')));
  } else miss.push('机会池');
  if (miss.length) L.push('【数据缺口】' + miss.join('；') + '（相关结论按"无数据"处理，不得臆造）');
  const text = L.join('\n');
  return { text, date: (p && p.date) || '', nPitch: pitch.length, nHold: holds.length,
           endpoints, poolEndpoint, poolBytes, missing: miss };
}

/** ★判据（与桥 replyIndex 同义、可离线复算）：最后一条 user 之后第一条 assistant。
 *  额外要求该 user 含本轮文本前缀（本轮文本已落盘）——否则那是 boot/上一轮的回复。 */
function pickReply(ms, sentText) {
  const arr = Array.isArray(ms) ? ms : [];
  let lastUser = -1;
  for (let i = arr.length - 1; i >= 0; i--) { if (arr[i] && arr[i].role === 'user') { lastUser = i; break; } }
  if (lastUser < 0) return null;
  const pre = String(sentText || '').replace(/\s+/g, '').slice(0, 24);
  const userTxt = String(arr[lastUser].text || '').replace(/\s+/g, '');
  const textMatched = !pre || userTxt.indexOf(pre) >= 0;
  for (let i = lastUser + 1; i < arr.length; i++) {
    const m = arr[i];
    if (m && m.role === 'assistant' && String(m.text || '').trim()) {
      return { idx: i, text: String(m.text), lastUserIndex: lastUser, textMatched, n_msgs: arr.length };
    }
  }
  return null;
}

/** 回复"看起来完整"的判据：含决策契约，或长度足够。正常回合实测 1.7k~2.1k 字。 */
function looksComplete(text) {
  const t = String(text || '');
  return t.indexOf('"niu_decisions"') >= 0 || t.length >= 400;
}

async function waitReply(persona, sentText, pre, maxWaitSec) {
  const t0 = Date.now();
  const deadline = t0 + maxWaitSec * 1000;
  let lastKey = null, stable = 0, cand = null, polls = 0, bridgeIdx = null, truncated = false;
  while (Date.now() < deadline) {
    await sleep(POLL_MS);
    const r = await getJSON(HARNESS + '/quant/niu/recent?persona=' + persona + '&limit=50', 30000);
    const d = r.json || {};
    const pick = pickReply(d.messages, sentText);
    bridgeIdx = (typeof d.replyIndex === 'number') ? d.replyIndex : null;
    polls++;
    if (!pick) continue;
    cand = pick;
    const key = pick.n_msgs + '|' + pick.text.length;
    if (key === lastKey) stable++; else { stable = 0; lastKey = key; }
    if (pick.textMatched && stable >= 2) {
      if (looksComplete(pick.text)) {
        return { text: pick.text, idx: pick.idx, source: 'recent(本轮文本判据)', stable,
                 bridgeReplyIndex: bridgeIdx, polls, waited_ms: Date.now() - t0, timedOut: false,
                 truncated: false, n_msgs: pick.n_msgs };
      }
      truncated = true;   /* 文本停了但不像完整回复（可能仍在流式输出的停顿里）⇒ 继续等 */
    }
  }
  if (cand && cand.textMatched) {
    return { text: cand.text, idx: cand.idx,
             source: (truncated ? 'recent(超时兜底:疑似截断)' : 'recent(超时兜底:未确认本轮文本)'), stable,
             bridgeReplyIndex: bridgeIdx, polls, waited_ms: Date.now() - t0, timedOut: true,
             truncated, n_msgs: cand.n_msgs };
  }
  return { text: '', idx: null, source: 'timeout(无回复)', stable: 0, bridgeReplyIndex: bridgeIdx,
           polls, waited_ms: Date.now() - t0, timedOut: true, truncated, n_msgs: 0 };
}

/** 发起一轮 + 等回复（含"疑似截断自动重发一次"） */
async function chatAndWait(p, snap, sentText, opts, outdir, fs, path) {
  const pre = await getJSON(HARNESS + '/quant/niu/recent?persona=' + p.id + '&limit=50', 30000);
  const preJ = (pre.json || {});
  const isNew = !(p.childId || preJ.childId);
  const text = sentText || ask || (isNew ? DEFAULT_ASK_NEW : DEFAULT_ASK_RESUME);
  const r = await postJSON(HARNESS + '/quant/niu/chat', { persona: p.id, text, snapshot: snap.text });
  const j = r.json || {};
  const rec = { persona: p.id, name: p.name, isNew, chat_http: r.status,
                childId: j.childId || null, respawned: j.respawned || false,
                pre: { childId: preJ.childId || null, n_msgs: (preJ.messages || []).length,
                       lastUserIndex: (preJ.lastUserIndex != null ? preJ.lastUserIndex : null) },
                rounds: [] };
  if (r.status !== 200 || !j.ok) {
    rec.error = (j.error || 'HTTP ' + r.status);
    rec.hint = j.hint || '';
    rec.retryable = !!j.retryable;
    console.log('✘ ' + p.name + '(' + p.id + ') 发起失败: ' + JSON.stringify(j).slice(0, 220));
    return rec;
  }
  console.log('✔ ' + p.name + '(' + p.id + ') ' + (isNew ? '新开会话' : '续聊') +
    ' childId=' + String(j.childId).slice(0, 8) + (j.respawned ? ' respawned' : ''));
  let rep = await waitReply(p.id, text, rec.pre, waitSec);
  rec.rounds.push({ text_sent: text, source: rep.source, reply_idx: rep.idx, reply_chars: rep.text.length,
                    waited_ms: rep.waited_ms, polls: rep.polls, timed_out: rep.timedOut,
                    truncated: rep.truncated, bridge_reply_index: rep.bridgeReplyIndex, n_msgs: rep.n_msgs });
  /* ★疑似截断（不含契约）⇒ 自动重发一次要求完整输出 */
  if (opts.retryTruncated && rep.text && rep.text.indexOf('"niu_decisions"') < 0) {
    console.log('   ⚠ ' + p.name + ' 回复 ' + rep.text.length + ' 字、不含 niu_decisions 契约 ⇒ 自动重发一次要求完整输出');
    const pre2 = await getJSON(HARNESS + '/quant/niu/recent?persona=' + p.id + '&limit=50', 30000);
    const r2 = await postJSON(HARNESS + '/quant/niu/chat', { persona: p.id, text: RETRY_ASK, snapshot: snap.text });
    const j2 = r2.json || {};
    if (r2.status === 200 && j2.ok) {
      const rep2 = await waitReply(p.id, RETRY_ASK, { n_msgs: ((pre2.json || {}).messages || []).length }, waitSec);
      rec.rounds.push({ text_sent: RETRY_ASK, retry: true, source: rep2.source, reply_idx: rep2.idx,
                        reply_chars: rep2.text.length, waited_ms: rep2.waited_ms, polls: rep2.polls,
                        timed_out: rep2.timedOut, truncated: rep2.truncated,
                        bridge_reply_index: rep2.bridgeReplyIndex, n_msgs: rep2.n_msgs });
      if (rep2.text && (rep2.text.indexOf('"niu_decisions"') >= 0 || rep2.text.length > rep.text.length)) {
        rep = rep2;
        console.log('   ↻ 重发后取到 ' + rep2.text.length + ' 字（' + rep2.source + '）');
      } else {
        console.log('   ↻ 重发后仍不完整（' + rep2.text.length + ' 字）⇒ 保留原候选');
      }
    } else {
      console.log('   ↻ 重发失败: HTTP ' + r2.status + ' ' + JSON.stringify(j2).slice(0, 160));
    }
  }
  Object.assign(rec, { text_sent: rec.rounds[rec.rounds.length - 1].text_sent,
                       source: rep.source, reply_idx: rep.idx, reply_chars: rep.text.length,
                       bridge_reply_index: rep.bridgeReplyIndex, polls: rep.polls,
                       timed_out: rep.timedOut, truncated: rep.truncated, n_msgs: rep.n_msgs,
                       waited_ms: rep.waited_ms });
  if (!rep.text) {
    rec.error = '无回复（等待 ' + waitSec + 's）';
    console.log('⏳ ' + rec.name + '(' + rec.persona + ') 仍无"回答本轮文本"的回复（' + rep.source + '）');
    return rec;
  }
  const f = path.join(outdir, 'reply_' + rec.persona + '.txt');
  fs.writeFileSync(f, rep.text, 'utf8');
  rec.reply_file = f;
  rec.reply_tail = rep.text.slice(-120);
  console.log('—— ' + rec.name + '(' + rec.persona + ') 回复就绪 ' + rep.text.length + ' 字（' +
    rep.source + '，replyIndex=' + rep.idx + '，桥 replyIndex=' + rep.bridgeReplyIndex + '）');
  return rec;
}

(async () => {
  const fs = await import('node:fs');
  const path = await import('node:path');
  const crypto = await import('node:crypto');

  const cat = await getJSON(HARNESS + '/quant/niu/sessions');
  if (!cat.ok || !cat.json || !cat.json.ok) {
    console.error('无法获取人格目录 /quant/niu/sessions：' + JSON.stringify(cat).slice(0, 200));
    process.exit(1);
  }
  /* 决策者名单动态取自桥（= config/niu_personas.yaml 的同一集合），不硬编码 */
  let personas = cat.json.personas || [];
  if (only.length) personas = personas.filter(p => only.includes(p.id));
  if (!personas.length) { console.error('没有匹配的人格（--only=' + only.join(',') + '）'); process.exit(1); }

  const snap = await buildSnapshot();
  const sha = crypto.createHash('sha256').update(snap.text, 'utf8').digest('hex');
  const ts = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);
  const outdir = path.join('_tmp', 'niu_run', ts);
  fs.mkdirSync(outdir, { recursive: true });
  fs.writeFileSync(path.join(outdir, 'snapshot.txt'), snap.text, 'utf8');
  console.log('量化快照: 日期=' + (snap.date || '—') + ' | Pitch卡=' + snap.nPitch + ' | 持仓=' + snap.nHold +
    ' | 机会池档=' + (snap.poolEndpoint || '全失败') + ' (' + snap.poolBytes + ' B)' +
    ' | ' + snap.text.length + ' 字 / sha ' + sha.slice(0, 16));
  console.log('  端点读数: ' + JSON.stringify(snap.endpoints));
  if (snap.missing.length) console.log('  数据缺口: ' + snap.missing.join('；'));
  console.log('  快照 → ' + path.join(outdir, 'snapshot.txt'));

  if (dryRun) {
    console.log('\n---- 快照全文（--dry-run，不发对话、不入池）----\n' + snap.text);
    return;
  }

  const log = { ts: new Date().toISOString(), harness: HARNESS, quant: QUANT,
                snapshot: { sha256: sha, chars: snap.text.length, date: snap.date, nPitch: snap.nPitch,
                            nHold: snap.nHold, endpoints: snap.endpoints, poolEndpoint: snap.poolEndpoint,
                            poolBytes: snap.poolBytes, missing: snap.missing, file: path.join(outdir, 'snapshot.txt') },
                concurrency, waitSec, record: doRecord, retryTruncated, personas: [] };

  /* 分批：DSH 活跃子代理上限 8，7 位一起发第 7 位会 429（桥 :737-746 实测） */
  for (let i = 0; i < personas.length; i += concurrency) {
    const batch = personas.slice(i, i + concurrency);
    console.log('\n=== 批次 ' + (Math.floor(i / concurrency) + 1) + '/' + Math.ceil(personas.length / concurrency) +
      '：' + batch.map(p => p.name).join('、') + '（并发 ' + batch.length + '）===');
    const recs = await Promise.all(batch.map(p => chatAndWait(p, snap, '', { retryTruncated }, outdir, fs, path)));
    for (const rec of recs) {
      if (rec.error && !rec.reply_file) { log.personas.push(rec); continue; }
      if (doRecord && rec.reply_file) {
        const txt = fs.readFileSync(rec.reply_file, 'utf8');
        const rr = await postJSON(QUANT + '/api/niu/record',
          { persona: rec.persona, text: txt, snapshot_date: snap.date }, 120000);
        const rj = rr.json || {};
        rec.record = { http: rr.status, body: rj };
        console.log('   → 入远期池: contract=' + rj.contract_found + ' parsed=' + rj.parsed_decisions +
          ' repair=' + (rj.parse_repair === null ? 'null' : rj.parse_repair) +
          ' recorded=' + rj.recorded + ' added=' + rj.added + ' rechecked=' + rj.rechecked +
          ' rejected=' + rj.rejected + ' round=' + rj.round + '(' + (rj.round_source || '—') + ')' +
          ' niu_pool_n=' + rj.niu_pool_n + (rj.no_write ? ' [未写盘]' : ''));
        if (rj.error) console.log('   → 入池失败: ' + String(rj.error).slice(0, 200));
      } else if (rec.reply_file) {
        console.log('   → 未入池（加 --record 可自动入远期池）');
      }
      log.personas.push(rec);
    }
  }

  const lp = path.join(outdir, 'run_log.json');
  fs.writeFileSync(lp, JSON.stringify(log, null, 1), 'utf8');
  console.log('\n=== 汇总 ===');
  for (const x of log.personas) {
    const b = (x.record && x.record.body) || {};
    console.log('  ' + String(x.name).padEnd(12) + ' 发起=' + (x.childId ? 'ok' : 'x') +
      ' 回复=' + (x.reply_chars || 0) + '字' + (x.truncated ? '(截断)' : '') +
      (x.record ? ' | contract=' + b.contract_found + ' added=' + b.added + ' rechecked=' + b.rechecked +
        ' round=' + b.round + (b.no_write ? ' [未写盘]' : '') : ''));
  }
  console.log('运行日志 → ' + lp);
})().catch(e => { console.error('ERR ' + (e && e.stack || e)); process.exit(3); });
