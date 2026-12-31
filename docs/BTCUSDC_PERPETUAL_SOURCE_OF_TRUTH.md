# BTCUSDC 永续合约机器人：唯一项目说明与版本口径

> 文档用途：项目接管、代码核验、策略讨论、前后台维护和发布验收的统一入口。
> 本文基于生产维护分支在 **2026-12-29** 的代码快照进行整理；本次核对日期为 **2026-12-31**。
> 本文是项目说明，不代表已在 2026-12-31 对阿里云服务器和 Binance 账户完成实时检查。

## 1. 唯一身份与版本口径

| 字段 | 唯一口径 |
|---|---|
| 项目名称 | ZL BTCUSDC Perpetual Bot（海派 BTCUSDC 永续合约机器人） |
| GitHub 仓库 | `zhoujunejune/ZL-Trading-Bot-Matrix` |
| 生产维护分支 | `hotfix/haipai-tp4130-production-20261212` |
| 本次代码审阅基线 | `da826fccffd3a2f2f7570b6501ab05379ec1679c` |
| 策略权威标识 | `BTCUSDC_SCALP_V4_3_SHORT_TERM_TREND_PRIORITY_DUAL_SIDE_15M_5M_1M_AUX_TP_PCT_FLOOR` |
| 前端应用版本 | `1.11.1`（应用版本，不是策略版本） |
| 后端主要目录 | `futures-bot-v1/` |
| PWA 前端目录 | `mobile-app/` |

**以后只用上表区分版本：**

- **Strategy Version**：以正在运行的后端 API `strategyVersion` 和 `futures-bot-v1/mtf_strategy.py` 中的 `STRATEGY_VERSION` 为准。
- **App Version**：只表示前端 PWA 的应用迭代版本，例如 `1.11.1`。
- **Release SHA**：表示某次部署使用的不可变 Git Commit SHA。
- **Runtime State**：以当次服务器只读状态接口和交易所只读数据为准，不从 README、前端文字或历史记录推断。

不要再用“V4.2 / V4.3 / V5.7”笼统指代整个系统。

## 2. V4.2、V4.3、V5.7 为什么混在一起

本次核对到的代码中同时存在以下字符串：

| 位置 | 当前字符串 | 应如何理解 |
|---|---|---|
| `mtf_strategy.py` 的 `STRATEGY_VERSION` | V4.3 完整策略 ID | **当前代码的权威策略版本** |
| `mtf_strategy.py` 的 `entryModel` 诊断字段 | `V4_2_TREND_PRIORITY_DUAL_SIDE_15M_5M_WITH_1M_AUXILIARY` | 历史模型描述/诊断字段，不应覆盖权威版本 ID |
| `live_engine.py` 的 `entryStrategyMode` | `DUAL_SIDE_TREND_PRIORITY_V4_2` | API 兼容/诊断字段；当前验收工作流仍检查它，后续如改名必须同步 API、测试和验收脚本 |
| `mobile-app/app.js` | `APP_VERSION="1.11.1"` | 前端应用版本 |
| `mobile-app/app.js` 的版本映射 | V4.3 权威策略 ID 显示为“超短线双向V4.3（趋势优先）”；V4.2 ID 仅作为兼容映射 | App 1.11.1 已区分应用版本与策略版本 |
| 历史交接文本 | V5.7 | 历史文档中的规则/版本称呼；本次核对的当前永续主执行路径并非 V5.7 |

因此，不能通过把所有文字机械替换成 V4.3 来“统一”。当前策略权威 ID 是 V4.3；V4.2 仍作为诊断字段和旧前端映射残留。它们需要在一次明确安排的代码升级中统一，而不是混写或擅自改动生产交易代码。

## 3. 系统模块结构

| 层级 | 路径 / 文件 | 职责 |
|---|---|---|
| 信号策略 | `futures-bot-v1/mtf_strategy.py` | 多空独立候选、入场通道、周期指标、信号诊断 |
| 实盘执行与持仓管理 | `futures-bot-v1/live_engine.py` | 交易所下单、成交确认、方向仓位账本、补仓资格、止盈刷新 |
| 行情流 | `futures-bot-v1/market_stream.py` | Binance Mark Price、aggTrade、K 线 WebSocket |
| API / 服务入口 | `futures-bot-v1/serve.py` | 状态、控制接口、运行线程、诊断输出 |
| 设置与控制 | `live_settings.py`、`live_control.py`、`controls.py` | 每笔保证金设置、实盘开关和策略控制参数 |
| 仓位视图 | `position_view.py`、`wallet_view.py` | 交易所持仓与账户余额展示 |
| 成交与信号审计 | `signal_audit.py`、`binance_trade_reconciliation.py`、AI 记忆相关模块 | 信号、成交和复盘记录 |
| 移动端 | `mobile-app/index.html`、`mobile-app/app.js` | PWA 页面、状态展示和控制入口 |
| 部署脚本 | `futures-bot-v1/aliyun_deploy.py`、`mobile-app/aliyun_deploy.py` | 分离的后端部署和静态前端发布流程 |

仓库是多项目总仓库，不是单一机器人。事件合约、预测市场、Genius、策略研究等目录均不属于本次永续机器人策略范围。**目录存在不代表模块正在生产运行。**

## 4. 当前后端主策略（按代码定义）

### 4.1 周期职责

| 周期 | 用途 | 说明 |
|---|---|---|
| 4h | 趋势背景 | EMA50 / EMA200 |
| 1h | 趋势背景与止盈结构 | EMA20 / EMA50；结构止盈查找 1h 摆动位 |
| 15m | 核心形态 | EMA9 / EMA20、ATR、局部高低点和收盘形态 |
| 5m | 入场确认 | EMA9 / EMA20、ATR、微观结构突破/确认 |
| 1m | 辅助择时 | 辅助观察，不作为硬性拦截条件 |
| 30m | 非主策略必需周期 | 主策略函数没有使用 30m 作为入场判断依据 |

这不是过去描述过的“30m/15m/5m/1m 四周期主策略”。当前主路径是 **4h/1h 背景 + 15m 形态 + 5m 确认 + 1m 辅助**。

### 4.2 多空独立扫描与五类入场通道

BUY 和 SELL 分别评估，不以大周期单边趋势直接禁止另一方向。代码包含五类候选通道：

1. 趋势延续（Trend Continuation）。
2. 顺势回踩（Trend Pullback）。
3. 逆势短线反转（Countertrend Reversal）：要求 15m 扫流动性形态，并要求 5m 强确认。
4. 短线结构突破（Short-term Breakout）。
5. 5m 回踩（Five-minute Pullback）。

15m 和 5m 的已收盘 K 线承担主要执行判断；1m 为辅助信息。高周期趋势是背景参考，当局部 15m/5m 证据确认短线方向切换时，高周期不能简单作为一票否决。

### 4.3 补仓规则

| 规则 | 当前源代码常量 |
|---|---|
| 单方向最大入场笔数 | 3 |
| 第二笔补仓距离 | 相对第一笔成交价的不利偏离超过 6.5% |
| 第三笔补仓距离 | 相对当前加权平均价的不利偏离超过 8.5% |
| 补仓规则 ID | `ADVERSE_DISTANCE_PCT_6_5_8_5_V1` |
| 补仓信号 | 另行检查同方向 15m 形态 + 5m 确认、信号时效等条件 |

距离达到门槛并不等于自动下单；还需要补仓信号及执行门槛通过。补仓是逆向价格偏离后的分层补仓，不是盈利方向金字塔加仓。

### 4.4 仓位与执行

- 交易标的配置为 BTCUSDC。
- 多空分方向管理；每方向最多 3 笔，合计最多 6 笔。
- 每笔保证金从 `live_settings.read()["margin_usdc"]` 动态读取；缺失或小于等于 0 时，代码阻止新开仓。
- 不能只凭历史交接记录断言当前每笔保证金金额。
- 杠杆、持仓模式、保证金模式及真实账户持仓，必须以当次 Binance 只读接口返回为准。
- HEDGE / CROSS 是历史生产只读验收时观察到的账户状态，不应把历史状态当作今天已验证的状态。

### 4.5 止盈、止损与持仓管理

- 当前主执行路径设有 `MANUAL_EXIT_MODE=True`、`TP_ONLY_MODE=True`。
- 机器人管理止盈，不主动创建或管理止损单；止损由用户自行管理。
- 结构止盈优先检查 1h 结构位；并设置名义仓位 0.7% 的净利润底线辅助目标。
- 成交后及补仓后，会读取实际仓位均价和数量并刷新止盈。
- 不能把历史文件里的旧止损、分段止盈或 trailing-stop 辅助模块，误认为当前 TP_ONLY 主实盘路径正在执行。
- 当前主路径没有自动持仓时间上限；也不能把“等待反弹/补仓”描述成保证解套机制。

## 5. 部署目标、流程与隔离原则

以下是仓库生产部署脚本中固定的历史目标，发布前仍应重新核验：

| 项目 | 代码中记录的目标 |
|---|---|
| 云平台 | Alibaba Cloud SWAS |
| 区域 | `ap-southeast-1` |
| 实例 ID | `bc690db99d43448ea0aed4b55547aafc` |
| 永续 API 本机端口 | `127.0.0.1:10000` |
| 永续 systemd 服务名 | `zl-futures-bot-paper.service` |
| 后端发布目录模式 | `/opt/zl-futures-bot/releases/<commit SHA>` |
| PWA 静态目录 | `/opt/zl-mobile-app` |
| PWA URL 路径 | `/app/` |

### 发布流程区分

- 后端：`haipai-btcusdc-backend-safe-deploy.yml` → 后端测试 → Alibaba 安全部署脚本 → 生产 SHA/API/行情只读验收。该流程可能切换后端 release 并重启服务。
- 前端：`zl-unified-mobile-app.yml` → 静态检查 → 只发布 `index.html`、`app.js`、`version.json` 等静态文件。其部署脚本声明不重启 systemd、不修改 Caddy、不改永续后端与持仓账本。
- 后部署核验：`haipai-btcusdc-postdeploy-readonly.yml`。主要用于读取运行进程、策略版本、行情流、持仓账本及 Binance 订单状态。

### 永续机器人隔离规则

1. 不得通过事件合约、预测市场、Goofish 或其他模块的部署脚本来发布永续机器人。
2. 未获得明确授权，不得重启永续服务、改变实盘开关、改动真实仓位或下单。
3. 不得修改或取消用户手动止损；TP_ONLY 机器人只管理自己的止盈。
4. 修改 `futures-bot-v1/**` 会触发后端安全部署工作流，不能把它当成纯文档修改。
5. 修改 `mobile-app/**` 会触发 PWA 发布检查；当前前端工作流还有变更范围断言，改动前必须先核验允许文件列表。
6. Event10 路由、服务和数据库必须保持隔离；不能因为共用仓库或 PWA 页面而改动 Event10 生产组件。
7. 每次发布必须分别报告代码提交、工作流结果、服务器运行 SHA、API 状态和交易所只读状态；其中任何一项未验证，都不能说“全部上线完成”。

## 6. 最近一次可查的发布/验收证据

> 2026-12-23 为历史部署/验收记录；2026-12-31 的实时只读生产快照见本节“2026-12-31 当前生产快照”。

### 后端

- 2026-12-23，后端部署工作流在 commit `cff54d8e97d42159137bb258b8c1780b7b7f0825` 成功。
- 随后的只读生产验收工作流在 2026-12-23 成功。
- 当时验收的 API 策略 ID 为 V4.3；worker 正常，实盘新开仓开关为 OFF，行情流和所需周期数据新鲜。
- 当时 Binance 只读结果显示 HEDGE、CROSS、30x；存在 LONG 和 SHORT 两个方向的 BTCUSDC 持仓，两个方向都有 TP_ONLY 止盈单，持仓与本地账本匹配。
- 以上持仓数量、均价、止盈单 ID、开关 revision 均属于历史快照，不应当用于判断当前账户状态。

### 前端

- 2026-12-29，PWA 发布工作流针对 commit `da826fccffd3a2f2f7570b6501ab05379ec1679c` 执行；静态资源发布步骤成功，但后续 Event10 API 检查遇到 HTTP 502。
- 2026-12-31，PWA 版本统一提交 `1401b865`，并在 `df7946b016f14e946787e8b24b3feb225837e55a` 更新旧 App 版本断言和发布工作流允许清单。
- 当前 PWA 应用版本为 `1.11.1`；后端 V4.3 权威策略 ID 已在前端映射为“超短线双向V4.3（趋势优先）”，旧 V4.2 ID 仅保留兼容识别。
- 2026-12-31 对应的 App 工作流中，静态校验通过、前端/后端回归测试工作流通过；静态发布步骤成功，日志确认 `MOBILE_APP_ONLY_STATIC_FILES_UPDATED=true`、`MOBILE_APP_PWA_RELEASED=true`，且 `/app/`、`/app/app.js`、manifest、icon、version.json、service worker 的公开资源检查通过。
- 该次 App 工作流整体仍因最后检查 Event10 API 时收到 HTTP 502 而失败。因此可确认 PWA 静态文件已发布，但不能宣称 Event10 API 已恢复或全套系统完全验收通过。
- 该失败发生在 Event10 API 验证阶段；现有日志不能据此断言永续后端故障。

### 当前状态边界

### 2026-12-31 当前生产快照（只读核验成功）

核验时间：2026-12-31 06:55 UTC 左右。来源：GitHub Actions 只读工作流 run `52919319166`，job `163835342766`；阿里云 SWAS 实例 `bc690db99d43448ea0aed4b55547aafc`；本次仅执行 systemd/API/本地状态/Binance GET 读取。

| 核验项 | 实际结果 |
|---|---|
| systemd 服务 | `zl-futures-bot-paper.service` 为 active，ExecMainStatus=0 |
| 服务工作目录 | `/opt/zl-futures-bot/src` |
| 进程入口 | `/opt/zl-futures-bot/venv/bin/python -u futures-bot-v1/serve.py` |
| 运行 Commit SHA | **无法从活动目录确认**：`/opt/zl-futures-bot/src` 没有 Git 元数据；`git rev-parse` 不可用 |
| 活动策略源文件 | `/opt/zl-futures-bot/src/futures-bot-v1/mtf_strategy.py` |
| 活动策略标识 | V4.3 权威策略 ID，与 API `strategyVersion` 一致 |
| 活动策略文件 SHA256 | `e08b0d7f7c1429029eac9f94f35d8b499eded114a9203ca092475448d1e247e7` |
| API 模式 / Worker | `mode=live`、`workerRunning=true`、`workerError=null` |
| 引擎状态 | `halted=false`、`pendingOrderUncertain=false` |
| 实盘开关 | **ON**，`liveTradingEnabled=true`，控制 revision `1216` |
| 行情 | Market WebSocket connected/fresh；Mark Price WebSocket connected |
| 单方向 / 总笔数上限 | 每方向 3 笔、总计 6 笔 |
| 补仓距离规则 | 第二笔 6.5%、第三笔 8.5%；规则 ID `ADVERSE_DISTANCE_PCT_6_5_8_5_V1` |
| 当前每笔保证金 | `7.5 USDC`（实时 sizing 文件值，不是历史 5 USDC） |
| 账户模式 | Binance HEDGE 双向持仓 + CROSS 全仓，杠杆 30x |

**实盘开关当前为 ON。** 本次只读核验没有切换它；未发送新订单、未修改或取消任何委托、未调整仓位，也未重启服务。

#### Binance 真实仓位与止盈委托

| 方向 | 交易所持仓数量 | 开仓均价 | 实际成交笔数 | 止盈委托 |
|---|---:|---:|---:|---|
| LONG | 0.004 BTC | 51,429.0 | 1/3 | SELL `TAKE_PROFIT_MARKET`，触发价 51,861.4，数量 0.004，状态 NEW |
| SHORT | -0.012 BTC | 47,522.1 | 3/3 | BUY `TAKE_PROFIT_MARKET`，触发价 47,123.1，数量 0.012，状态 NEW |

- Binance 只读接口返回 `dualSidePosition=true`；positionRisk 显示 LONG 与 SHORT 均为 `leverage=30`、`marginType=cross`、`isolated=false`。
- 普通挂单数量为 0；另有以上两笔止盈算法单。两笔止盈单的 algoId 与本地持仓账本记录一致。
- 本地持仓账本与 Binance 的数量、均价、方向和止盈 algoId 一致；无 pending order。
- 两个方向的止盈状态均由交易所确认。代码仍然是 TP_ONLY，机器人不管理止损。

#### 当前信号快照

- 新开仓扫描状态为 `WAIT`，当时没有有效新开仓候选；这是该次扫描时点，不代表之后持续没有信号。
- 空头已有 3/3 笔，已达到方向上限；当时虽出现 SELL 补仓候选，但不能突破 3 笔上限。
- 多头已有 1/3 笔；当时 BUY 补仓条件未通过。
- 最近 80 条服务日志的指定错误关键词筛查没有输出匹配错误。只代表该检查窗口未发现这些关键词，不等于全历史零错误。

#### 当前最重要的部署追溯问题

当前 systemd 的 `WorkingDirectory=/opt/zl-futures-bot/src`，而代码中的安全部署器设计使用 `/opt/zl-futures-bot/releases/<commit SHA>` 不可变发布目录。活动 `src` 目录没有 `.git` 元数据，虽然活动源文件和 API 均确认策略为 V4.3，但无法证明正在运行的代码对应哪个 Git Commit SHA。

这属于**发布来源可追溯性债务**，不代表当前策略 ID 错误或服务停止。后续应单独设计只读比对和安全迁移方案；在未明确授权前，不切换 WorkingDirectory、不切换 release、不运行后端部署、不重启服务。

## 7. 已发现的文档与版本债务

| 项目 | 现状 | 处理原则 |
|---|---|---|
| 前端 V4.2 显示映射 | **已修复**：App 1.11.1 将当前 V4.3 策略 ID 显示为 V4.3，V4.2 保留兼容映射 | 已提交 UI 回归测试与静态发布工作流断言；静态发布最终状态以最新工作流验收为准 |
| 后端 `entryModel` / `entryStrategyMode` | 仍含 V4.2 字符串 | 作为 API 兼容字段单独评估，修改时同步 API、测试和验收脚本 |
| `futures-bot-v1/README.md` | 文档仍描述旧 Micro Scalper V2、30m/3m 规则、paper/实验性配置，与当前 V4.3 TP_ONLY 主路径冲突 | 本文作为当前主策略说明；旧 README 暂不作为生产依据，后续应安排安全更新 |
| 历史 V5.7 说法 | 与当前主路径代码命名不一致 | 不用 V5.7 指代当前生产策略 |
| 运行时状态 / 发布追溯 | 2026-12-31 只读核验成功：服务 active、策略 V4.3、HEDGE/CROSS/30x、两方向仓位和止盈单已与 Binance 对齐；实盘开关 ON、单笔保证金 7.5 USDC。活动目录 `/opt/zl-futures-bot/src` 无 Git 元数据，运行 Commit SHA 未能证明 | 运行状态以最新只读快照为准；将 `/src` 与不可变 releases 目录的 SHA 追溯问题列为单独运维任务。未授权前不切换目录或重启 |

## 8. 后续修改的标准流程

1. 先读本文件、生产分支 HEAD 和目标文件，不从其他分支或历史交接文档直接推断当前代码。
2. 区分策略逻辑、API 诊断字段、前端显示文案和应用版本。
3. 修改前检查 GitHub Actions 的分支与 paths 触发条件，判断是否会自动部署或重启生产服务。
4. 先写测试和差异范围检查，再改代码；不将“显示版本修正”与“交易逻辑修改”混在一个提交。
5. 发布后核对部署 SHA、systemd WorkingDirectory/ExecStart、API 策略 ID、worker、行情数据、实盘开关。
6. 通过 Binance 只读接口核对 HEDGE/CROSS、杠杆、真实仓位、数量/均价及止盈单；严禁用界面缓存代替交易所数据。
7. 验收报告逐项标注“已验证 / 未验证 / 失败”，不可用单一工作流绿色状态代替全链路验收。

---

## 9. 本次整理记录

本次整理的代码审阅基线为 `da826fccffd3a2f2f7570b6501ab05379ec1679c`；文档整理提交为 `d628717` / `9bf21af`，PWA 版本统一提交为 `1401b865`，旧 App 版本测试修正及静态发布提交为 `df7946b`，部署证据补充提交为 `25c279c` / `f2ebabf`，只读核验脚本修正提交为 `57b5509` / `4ef5878`；2026-12-31 最新只读生产核验 workflow run 为 `52919319166`（成功）。

本次修改包含项目说明文档、PWA 策略版本标签/说明文案、前端回归断言、静态发布工作流允许变更清单，以及只读生产核验脚本的兼容性修正。没有修改永续策略算法、补仓参数、止盈止损逻辑、保证金/杠杆配置、服务器配置、Caddy、systemd、实盘开关、持仓或交易所订单；没有触发后端部署或重启永续服务。PWA 静态发布只写静态 App 文件，不操作永续服务。2026-12-31 生产核验通过只读命令读取服务/API/本地账本/Binance GET 数据；实盘开关保持 ON（revision 1216），没有执行任何账户或订单写操作。
