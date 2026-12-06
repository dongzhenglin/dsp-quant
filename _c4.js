// -*- coding: utf-8 -*-
/** control.html sendMsg 重写  2026-09-15
 *  修「显示新命令、实际跑上一条」：
 *    忙  拒发（门闩，不发请求）
 *    后端 409 busy  明确提示并保持门闩，不清空输入
 *    提交后轮询 activity：确认本条命令已进入会话（命令文本在事件流里出现）
 *    只在本回合真正结束（activity.busy=false + 出现新助手消息）才解锁
 */
const fs = require("fs"), path = require("path");
const F = path.join(__dirname, "ui_v2", "pages", "control.html");
let s = fs.readFileSync(F, "utf8");
// ---------------------------------------------------------------------------
// ★2026-09-25 idempotency guard: this is a ONE-SHOT anchor-insert patch.
//   Insert-style patches keep their anchor after running, so re-running it would
//   inject the same CSS / code block a second time. Bail out when the sentinel
//   below (a string that only this patch introduces) is already in the target.
const SENTINEL = '上一条仍在执行中，请等它结束再发';
if (s.indexOf(SENTINEL) >= 0) {
  console.log('[skip] already applied (sentinel found) -> ' + F);
  process.exit(0);
}
// ---------------------------------------------------------------------------

const start = s.indexOf("  function sendMsg() {");
const end = s.indexOf("  document.getElementById('hz-send').onclick = sendMsg;");
if (start < 0 || end < 0 || end < start) throw new Error("sendMsg block not found");

const body = `  function sendMsg() {
    var input = document.getElementById('hz-input');
    var text = (input.value || '').trim();
    /* 2026-09-15：忙门闩上一回合未结束时不发新命令（原实现会静默排队  命令错位） */
    if (!text) return;
    if (busy) {
      document.getElementById('hz-chat-status').textContent =
        '上一条仍在执行中，请等它结束再发（避免命令排队错位）';
      return;
    }
    if (!curTarget) {
      document.getElementById('hz-chat-status').textContent = '暂无可用会话  正在自动恢复';
      hzPost('/api/proxy/quant/restore-all', {}).then(function (res) {
        if (!res || !res.ok) throw new Error((res && res.error) || 'restore 失败');
        return loadSessions();
      }).then(function () {
        if (curTarget) { sendMsg(); return; }
        document.getElementById('hz-chat-status').textContent = '未就绪：面板无可用会话';
        alert('控制面板没有可用会话。\\n\\n'
          + ' 若刚点过「删除所选 / 一键清空」，点会话列表上方的「恢复」即可找回（仅影响本面板，GUI 与聊天历史不受影响）；\\n'
          + ' 若 HARNESS 里确实还没有会话，请先在「打开完整 GUI 」(:3080) 中新建一个会话。');
      }).catch(function (e) {
        document.getElementById('hz-chat-status').textContent = '恢复失败：' + esc((e && e.message) || e);
      });
      return;
    }
    var isNiu = curTarget.kind === 'niu';
    var tgtId = curTarget.id;
    input.value = '';
    setBusyUI(true, '发送中');
    loadActivity();
    var p = isNiu
      ? hzPost('/api/proxy/quant/niu/chat', { persona: curTarget.persona, text: text, snapshot: snapshotCache })
      : hzPost('/api/proxy/quant/chat2', { text: text, sessionId: tgtId });
    p.then(function (res) {
      if (!res || !res.ok || !res.accepted) {
        /* 后端 409 busy：会话已有命令在跑  不排队、明确告知 */
        if (res && res.busy) {
          setBusyUI(true, '该会话已有命令在运行中（' +
            ((res.status && res.status.text) ? res.status.text.slice(0, 30) : '未知') + '），请等它结束');
          if (input && !input.value) input.value = text;    /* 把未发出去的命令还给用户 */
          setTimeout(loadActivity, 800);
          return;
        }
        setBusyUI(false, '发送失败：' + esc((res && res.error) || '未知'));
        if (input && !input.value) input.value = text;
        return;
      }
      var waited = 0;
      var seenMine = false;        /* 本条命令是否已进入会话事件流 */
      var stableIdle = 0;          /* activity.busy=false 连续次数 */
      var timer = setInterval(function () {
        waited += 3000;
        /*  活动流：确认命令 + 展示过程 */
        var actP = isNiu ? Promise.resolve(null) : loadActivity();
        /*  消息流 */
        Promise.all([actP, hzGet(targetQuery(), isNiu ? 30000 : 8000)])
          .then(function (arr) {
            var d = arr[1] || {};
            var ms = d.messages || [];
            renderMsgs(ms, busy);
            if (arr[0] && arr[0].items) {
              for (var k = arr[0].items.length - 1; k >= 0; k--) {
                var it = arr[0].items[k];
                if (it.kind === 'user' && String(it.text || '').indexOf(text.slice(0, 40)) === 0) { seenMine = true; break; }
              }
              if (!arr[0].busy) stableIdle++; else stableIdle = 0;
            }
            var lastUser = null;
            for (var i = ms.length - 1; i >= 0; i--) { if (ms[i].role === 'user') { lastUser = ms[i]; break; } }
            var hasNewAgent = !!(lastUser && ms[ms.length - 1] && ms[ms.length - 1].role === 'assistant'
                                 && ms[ms.length - 1] !== lastUser);
            var status = [];
            status.push(seenMine ? '本条命令已进入会话' : '等待本条命令进入会话');
            if (!arr[0] || typeof arr[0].busy === 'undefined') status.push('（过程流不可用）');
            else status.push(arr[0].busy ? 'agent 运行中' : 'agent 空闲');
            document.getElementById('hz-chat-status').textContent = status.join('  ');
            /* 结束条件：出现新助手回复，或（非牛散）过程流确认空闲 2 次 */
            var done = hasNewAgent || (!isNiu && seenMine && stableIdle >= 2);
            if (done || waited >= 120000) {
              clearInterval(timer);
              setBusyUI(false, done ? ' 已完成' : '（超时，请看运行过程或完整 GUI）');
              loadActivity();
              loadSessions();
              if (done && hasNewAgent && isNiu) {
                var niuMsg = ms[ms.length - 1];
                fetch('/api/niu/record', {
                  method: 'POST',
                  headers: { 'Content-Type': 'application/json' },
                  body: JSON.stringify({ persona: curTarget.persona, text: niuMsg.text, snapshot_date: snapshotDate })
                }).then(function (r) { return r.json().catch(function () { return {}; }); }).then(function (rec) {
                  if (rec && rec.ok) {
                    document.getElementById('hz-chat-status').textContent =
                      ' 已回复  决策入远期池 ' + (rec.recorded || 0) + ' 条（' + (rec.date || '') + '）';
                  }
                }).catch(function () {});
              }
            }
          })
          .catch(function () { /* 单次轮询失败不结束回合，继续等 */ });
      }, 3000);
    }).catch(function (e) {
      setBusyUI(false, '未送达（HARNESS 暂不可达，自动重连中）');
      if (input && !input.value) input.value = text;
    });
  }

`;
s = s.slice(0, start) + body + s.slice(end);
fs.writeFileSync(F, s, "utf8");
console.log("sendMsg rewritten:", s.length);
