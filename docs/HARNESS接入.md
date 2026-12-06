# DeepSeek HARNESS 深度嵌入说明

本项目将 **DeepSeek HARNESS（DSH）** 深度嵌入：控制页的「控制/对话」区、牛散主观选股桥接、AI 协作能力开箱即用（MIT 许可）。

> ★**2026-11-21 起：控制—Deepharness 默认与桌面版 DeepSeek Harness 共用同一内核**
> （直接读桌面安装的 `resources/app.asar` 内的 `@deepseek-ai/dsh`，不再固定跑随包 0.2.0）。
> 桌面版升级后，守护检测到 `app.asar` 变新即自动重启 :3080 ⇒ 控制页始终用最新内核。
> 随包 `harness/node_modules` 只在桌面版缺失时兜底。详见 §七。

## 一、架构

```
QuantDeck（本项目）
├── deck/deck_server.py       量化 Web 系统（:8787）
├── scripts/harness_kernel.py ★内核解析：桌面 app.asar 优先 / 随包回退
└── harness/                  DSHQuant 的 DSH_HOME + 桥接插件（:3080）
    ├── node_modules/          ★仅兜底：桌面版缺失时才用的 DSH 0.2.0 随包副本
    ├── home/                  DSH_HOME（用户数据根，桌面/随包共用同一份）
    │   ├── .credentials.yaml  ★ API Key 接入点（见下）
    │   ├── settings.yaml      模型路由（默认 deepseek-official）
    │   ├── profiles/web/      宿主组合（cordis.yml + cordis.patch.yml）
    │   │   └── plugins/dsq-quant-bridge.js   ★ 量化桥接插件（/quant/* 路由）
    │   └── skills/            ★ 量化/牛散 skill（控制页「+」可导入）
```

- **桥接插件**由 `profiles/web/cordis.patch.yml` 挂载，提供 `/quant/sessions`、`/quant/chat2`、`/quant/niu/*` 等路由——量化控制页原生对话、牛散主观选股自动入远期池全部走它。
- 量化系统与 HARNESS 独立进程、独立端口，通过 HTTP 桥接；任何一方缺失另一方照常运行。

## 二、第一步：接入 DeepSeek API Key（关键）

> **核心思路：先接 AI 的 API（DeepSeek），AI 就能帮你接入剩下的 API（Tushare 等）。**

1. 注册 DeepSeek 开放平台并创建 API Key：https://platform.deepseek.com/api_keys
2. 复制模板为正式凭据文件：
   ```bash
   # Windows
   copy harness\home\.credentials.yaml.example harness\home\.credentials.yaml
   # Linux / macOS
   cp harness/home/.credentials.yaml.example harness/home/.credentials.yaml
   ```
3. 用编辑器打开 `harness/home/.credentials.yaml`，把 `<your-deepseek-api-key>` 替换为你的真实 Key
4. 启动（launcher 或 `python deck/deck_server.py` + `node harness/node_modules/@deepseek-ai/dsh/lib/bin.js web`）
5. 打开 http://127.0.0.1:3080（HARNESS GUI）或量化控制页（:8787/control）——即可与 AI 对话

## 三、让 AI 帮你接入其余 API

接入 DeepSeek API Key 后，直接在对话中要求，例如：

> 「请帮我完成 Tushare 数据源接入：把 config/params.yaml 中 data.tushare_token 的配置流程走一遍，并告诉我需要在哪里注册、token 填哪里。」

AI 会指导/协助你完成：
- **Tushare token**（行情/财报数据，https://tushare.pro 注册）
- 其他可选数据源（akshare 免费接口无需 token）
- 系统参数调优、skill 填充等

## 四、预置空白 Skill（打开即自带）

`harness/home/skills/` 已原生注入 7 个空白 skill 模板：

| Skill | 主题 |
|---|---|
| `niu-san-linyuan` | 林园（价值投资派） |
| `niu-san-fengliu` | 冯柳（逆向/弱者体系） |
| `niu-san-chaoguyangjia` | 炒股养家（情绪周期） |
| `niu-san-chenxiaoqun` | 陈小群（游资席位/排雷） |
| `niu-san-zhangmengzhu` | 章盟主（大资金） |
| `niu-san-zhaolaoge` | 赵老哥（打板/妖股） |
| `niu-san-distillation` | 牛散蒸馏方法论（总览框架） |

每个模板含骨架（人物画像/理念/风险批判/因子假设/参考）。**三种填充方式**：
1. 让 AI 填充：对话中要求「请基于公开资料完善 niu-san-linyuan skill」
2. 参考 `niu-san-distillation` 框架自行编辑
3. 导入自己的研究资料（标注来源与可信度）

> 牛散技能填充后，控制页「主观·牛散」分类即出现对应可对话的选股人格（其决策自动入远期池验证）。

### 4.1 控制页导入资产（Skill / Agent 预设）

控制页「对话」区右上角的 **「+」** 打开导入弹层：把 `assets/skills/`、`assets/presets/`
打包资产一键安装进运行库（Skill → `$DSH_HOME/skills/`，预设 → `$DSH_HOME/.agent-presets/`；
`DSH_HOME` 默认 `harness/home`，**新会话生效**）。

- **安装态由服务端实测**（`GET /api/assets/list` 的 `stats`/`rows[].state`）：
  `installed`（与 assets 完全一致）/ `outdated`（assets 已更新）/ `missing`（未安装）。
  弹层逐项显示徽章与运行库真实路径——**页面刷新或重连后状态不变，不需要“再导入一次”**。
- **一键补齐**：`POST /api/import/sync`（`{"type":"all|skill|preset","force":false}`）
  只安装缺失/过期项并跳过已安装项；也可逐项点「导入 / 更新」。
- 排查：若弹层显示「未安装」而磁盘上文件在，检查 deck 进程的 `DSH_HOME` 与
  `/api/assets/list → roots.home` 是否指向同一个运行库目录。

## 五、故障排查

| 现象 | 处理 |
|---|---|
| 控制页显示 HARNESS 未连接 | 桌面版 app.asar 与随包运行时都不可用 / 3080 端口被占 / 内核解析失败（先看 `logs/harness_ensure.log` 的「内核解析」行） |
| 对话报鉴权错误 | `.credentials.yaml` 未配置或 Key 无效（检查格式：`DEEPSEEK_API_KEY: sk-...`） |
| 模型报错/限流 | DeepSeek 账户余额不足；或改 `settings.yaml` 的 model |
| 牛散对话无反应 | 需 Node + API Key；桥接插件日志见 HARNESS 控制台输出 |
| 对话提示「会话未就绪」/ 会话列表为空 | 面板唯一的「主系统」会话被「删除 / 一键清空」隐藏了（只写 `harness/home/quantapi_archived.json`，GUI 与聊天记录不受影响）。点会话列表上方的「恢复」即可找回；新版已锁死默认根会话并在会话列表为空时自动恢复，不会再被清空 |
| 控制页「状态快照」显示未生成 / 只有在线状态 | `output/harness_state.json` 由 `scripts/harness_state.py` 生成；deck 的 `/api/harness` 在文件缺失或超过 60s 时自动调用它。手工刷新：`.venv\Scripts\python.exe scripts\harness_state.py`（agent 手写的 `goal/rounds/links` 会被保留） |

## 六、重新安装 harness 运行时（仅桌面版缺失时的兜底）

> 2026-11-21 起，正常路径是**直接使用桌面版 app.asar 内核**，不需要也不建议重装随包运行时。
> 只有桌面版未安装、或需要完全离线自包含时，才用下面命令保留 0.2.0 随包副本。

```bash
cd harness
npm install --no-audit --no-fund
```

---

## 七、统一内核（2026-11-21）：控制—Deepharness 跟随桌面版

### 7.1 用哪套内核

`scripts/harness_kernel.py` 按以下顺序解析（只读，不解包、不复制）：

1. **运行中的桌面版 DeepSeek Harness**（`psutil` 取 `DeepSeek Harness.exe` 的 `exe`）；
2. **注册表**卸载项（`DisplayName` 含 DeepSeek Harness / DSH Desktop）；
3. 常见安装目录（`D:\deepseekharness`、`%LOCALAPPDATA%\Programs\...`、`%ProgramFiles%\...`）；
4. 上述都找不到 ⇒ 回退 `harness/node_modules` 的随包副本。

桌面版判定成功后，读 `resources/app.asar` 头部（8 + header 字节），从
`dsh/node_modules/@deepseek-ai/dsh/package.json` 取版本，并用桌面版 Electron
（`ELECTRON_RUN_AS_NODE=1`）启动同一个 CLI：

```
DeepSeek Harness.exe  app.asar\dsh\node_modules\@deepseek-ai\dsh\lib\bin.js  web --no-open --host 127.0.0.1
DSH_HOME = harness/home      # 量化 profile / 桥接插件 / 会话仍是本项目的
```

启动器、`restart_harness_3080.ps1`、`ensure_harness.py`、`check_harness_gui.py`、
`harness_state.py`、`deck_server.py` 全部走同一个解析器，不再各自读 `harness/package.json`。
解析结果带 `compat=tested|untested`（当前验证过的是 0.2.2-rc.5）：桌面版升级到未验证版本
**仍会启动**（业主明确要「始终最新」），但控制页/守护日志会标「未验证」，提醒重跑
`validation/test_harness_kernel.py` 与牛散实测。

### 7.2 桌面版更新如何同步

- 桌面版升级会替换 `resources/app.asar` ⇒ `installed_epoch`（asar mtime）变新；
- `check_harness_gui.py` 比较「磁盘内核 mtime > :3080 进程启动时间」或「运行模式 ≠ 磁盘模式」
  ⇒ `restart_pending=True`；
- `ensure_harness.py`（`LWQuant-DeckGuard` 每 30 min 调用）看到 `restart_pending` 就带
  `-KernelMode/-KernelBin/-KernelExe/-KernelVersion` 拉起重启脚本 ⇒ 新进程从新 `app.asar` 加载；
- 不需要复制/安装内核；桌面版回滚时同理自动回到旧版。

### 7.3 桥接插件迁移到 DSH 0.2.2

0.2.1-alpha.1 起 DSH 移除了 `agents.roots()`、`SubagentStartRequest.persona/toolFilter`、
`subagents.startContinuable()`。`dsq-quant-bridge.js` 已迁移：

| 旧 API（0.2.0） | 新 API（0.2.2） |
|---|---|
| `agents.roots()` | `agents.list()` + `subagents.rootOf(a)===a`（helper `liveRoots()`） |
| `startContinuable({request:{persona,toolFilter}})` | `startActivation({agentPreset:'niu-persona', prompt, parent, delivery:'parent'})` |
| `subagents.listChildren(root)` | `subagents.listDescendants(root, signal)` |
| `zstdDecompressSync` 全文件解压 | 异步 `zstdDecompress` + 只取最后 80 帧（避免控制页打开时卡死 :3080） |

牛散人格由 `profiles/web/cordis.patch.yml` 的 `preset-niu-persona`（只挂 `dsh-persona`、
不挂工具）承载；人格正文仍由桥接放在首条任务消息开头。首次调用牛散时若没有 live root，
桥接按需恢复最近一个磁盘会话（`sessionController.resolveAgent`），没有历史才新建。

### 7.4 本系统 ↔ 控制—Deepharness 的技能/能力共享

- **技能移植到本系统**：已把 DSHQuant `assets/skills` 的 13 个量化/研究技能复制到
  `C:\Users\<用户>\.dsh\skills`（13 个目录，均带 `SKILL.md` frontmatter）：
  `alpha-gpt-factor-mining`、`alpha-gpt-researcher`、`backtest-acceptance`、
  `factor-mining-workflow`、`hithink-finance`、`niu-san-*`（7 个）、`uzi-investor-panel`。
  迁移清单：`~/.dsh/skills/.dshquant-migration.json`。
  未移植：`a-stock-data`（`SKILL.md` 430KB，超出单技能载入预算）、
  `github-maintainer` / `nl-command-console` / `one-click-deploy`（DSHQuant 仓库运维/部署专用）。
- **本系统能力共享给控制页**：内核统一到 0.2.2 后，`dsh-base`/`dsh-web-app` 自动带来
  `dsh-skill-office`（Office 文档/表格/PPT）、`dsh-schedule` + `ui-schedule`（定时任务）、
  `dsh-plugin-market`（插件市场）、`dsh-tool-goal`/`dsh-tool-workflow`（目标/工作流）、
  `dsh-agent-preset`（含 `dsh-doc` 技能）。无需再向 web profile 额外加行。

### 7.5 复跑验证（2026-11-21 实测）

```powershell
.\.venv\Scripts\python.exe -X utf8 scripts\harness_kernel.py --json
# mode=desktop version=0.2.2-rc.5 bin=...app.asar...\dsh\lib\bin.js

.\.venv\Scripts\python.exe -X utf8 scripts\check_harness_gui.py --port 3080
# GUI 健康：外壳 200 / 静态 4/4 / 客户端插件包 78/78 全 200 / 桥接 200
# （内核 desktop 0.2.2-rc.5 · 桌面共享）

curl.exe -s http://127.0.0.1:3080/quant/kernel
# {"mode":"desktop","version":"0.2.2-rc.5",...,"presets":["standard","ptc","minimal","cordis","niu-persona"]}

.\.venv\Scripts\python.exe -B -X utf8 validation\test_harness_kernel.py
# PASS 12 / FAIL 0
```

牛散实测（2026-11-21 13:15）：`POST /quant/niu/chat {"persona":"linyuan",...}` →
`200 {"ok":true,"childId":"42046b52-...","respawned":false}`；`GET /quant/niu/recent`
取回「就位」回复 + `{"niu_decisions":[]}`。**冷启动**再测（13:26）：重启 :3080 后
`/quant/niu/recent` 仍能返回同一 `childId`（`ensureRootAgent` 跳过 subagent-owned 会话 →
恢复根会话 → `subagents.listDescendants` 找到子代理）。

---

## 控制台（/control）：锁定会话 / 命令队列 / 运行过程（2026-09-15 修复）

生效插件：`harness/home/profiles/web/plugins/dsq-quant-bridge.js`
（ `harness/plugins/dsq-quant-bridge/index.js` 是过期副本，排查线上行为请勿参考它）

| 能力 | 接口 | 说明 |
|---|---|---|
| 会话列表 | `GET /quant/sessions` | 含 `locked`/`coreLocked`/`unlocked`/`busy` |
| 解锁 / 加锁 | `POST /quant/unlock`  `POST /quant/lock` | 写 `$DSH_HOME/quantapi_unlocked.json`；解锁后可删 |
| 软删除 | `POST /quant/delete`  `/delete-batch`  `/clear-all` | 只写 `quantapi_archived.json`，不动 GUI 会话与历史 |
| 发命令 | `POST /quant/chat2` | 同会话已有回合在跑  **409 busy**（不排队） |
| 运行过程 | `GET /quant/activity?sessionId=&limit=` | `user/assistant/reasoning/tool_call/tool_result` + `busy` |
| 技能/预设 | `GET /quant/assets`  `POST /quant/assets/install` | 清单/安装态；幂等补装；启动自动补装 |

前端统一走同源反代 `/api/proxy/quant/...`  `:3080/quant/...`（deck_server GET/POST 都支持）。

排障顺序： `/api/proxy/quant/sessions` 是否 200； 新路由 404 = 插件未重载（重启 :3080）；
 技能/预设缺失  控制页「+」或 `/quant/assets/install`。
