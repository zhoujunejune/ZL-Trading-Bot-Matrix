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

### 2026-12-31 06:55 UTC 历史生产快照（已被 07:16 UTC 最新验收覆盖）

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

**在 06:55 UTC 的历史快照时，实盘开关为 ON。** 该快照已被第 10 节 07:16 UTC 的发布后只读验收覆盖；最新验收确认实盘开关 OFF、后端已切换到不可变 Release。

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
| 运行时状态 / 发布追溯 | 06:55 UTC 历史快照仍指向 `/opt/zl-futures-bot/src`，实盘开关 ON，无法证明运行 SHA；该状态已于 07:14 UTC 通过安全发布迁移为不可变 Release，并于 07:16 UTC 只读复核成功。最新状态详见第 10 节 | 最新 systemd WorkingDirectory、Release SHA、策略 API、行情流、实盘开关和 Binance 订单均已验证；不能继续引用旧 `/src` 状态作为当前状态 |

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

本段记录的是此前文档/PWA整理阶段，不包含后续的后端 Release 迁移。最新部署及复核结果以第 10 节为准。


## 10. 2026-12-31 不可变 Release 部署与最终生产验收（最新状态）

**验收结论：后端 Release 部署成功，部署后只读验收成功。** 本节为当前最新生产状态，覆盖第 6 节 06:55 UTC 历史快照及第 7 节中引用旧 `/src` 运行目录的记录。

### 10.1 发布证据

| 项目 | 结果 |
|---|---|
| 后端安全部署 workflow | run `52921416653`，成功 |
| 后端单元测试 workflow | run `52921416668`，成功 |
| 后端部署 Commit / Release SHA | `94d013d80844d01be4e767a09792dc2353fe8465` |
| 不可变 Release 目录 | `/opt/zl-futures-bot/releases/94d013d80844d01be4e767a09792dc2353fe8465` |
| 安装结果 | `DEPLOY_STATUS=Success`、`DEPLOY_EXIT_CODE=0`、`INSTALL_OK` |
| 生产验证 | `PRODUCTION_RELEASE_SHA_VERIFIED=true`、策略 ID 匹配、服务和 API 验证成功 |
| 部署后只读验收 | run `52921962870`，job `163843970437`，`READONLY_VERIFY_STATUS Success EXIT 0` |

部署流程仅将 systemd 工作目录切换到上述不可变 Release；没有更改策略算法、入场或补仓规则、杠杆、保证金 sizing、止盈止损逻辑、Caddy 或 Event10。前端 PWA 仍为 1.11.1，先前静态发布记录见第 6 节。

### 10.2 最新运行时状态（07:16 UTC）

| 核验项 | 最新结果 |
|---|---|
| systemd 服务 | `zl-futures-bot-paper.service` active；部署脚本验证服务 active、WorkingDirectory 与 Release SHA 完全匹配 |
| 运行目录 | `/opt/zl-futures-bot/releases/94d013d80844d01be4e767a09792dc2353fe8465` |
| 运行 Commit SHA | `94d013d80844d01be4e767a09792dc2353fe8465`，部署脚本校验通过 |
| API 策略版本 | `BTCUSDC_SCALP_V4_3_SHORT_TERM_TREND_PRIORITY_DUAL_SIDE_15M_5M_1M_AUX_TP_PCT_FLOOR` |
| Worker / halt / pending | Worker 正常；`halted=false`；`pendingOrderUncertain=false`；本地账本 `pending=false` |
| 实盘开关 | **OFF**，`liveTradingEnabled=false`，revision `1218` |
| 每笔保证金 | `7.5 USDC`（保留原 sizing 设置） |
| 账户模式 | HEDGE 双向持仓、CROSS 全仓、30x |
| 行情流 | Market WebSocket connected/fresh；Mark Price WebSocket connected；5m/15m/1h/4h K 线均 fresh |
| 补仓规则 | 第二笔 6.5%、第三笔 8.5%；未改动 |

### 10.3 部署后 Binance 持仓与委托核对

以下数据来自部署后的 Binance 只读接口，并与本地 TP_ONLY 持仓账本一致：

| 方向 | 持仓数量 | 开仓均价 | 入场笔数 | 机器人止盈委托 |
|---|---:|---:|---:|---|
| LONG | 0.004 BTC | 51,429.0 | 1/3 | algoId `2000001982952652`，SELL TAKE_PROFIT_MARKET，触发价 51,861.4，数量 0.004，状态 NEW |
| SHORT | -0.012 BTC | 47,522.1 | 3/3 | algoId `2000001952627916`，BUY TAKE_PROFIT_MARKET，触发价 47,123.1，数量 0.012，状态 NEW |

- Binance 返回 `dualSidePosition=true`；positionRisk 显示两方向均为 30x、cross、isolated=false。
- 普通挂单数量 0；条件算法单共 2 笔，均为上述机器人自有止盈单。止盈单 algoId、方向、数量和触发价与本地账本匹配。
- 本地账本：SHORT `entryCount=3`、LONG `entryCount=1`；`halt=false`、`pending=false`。
- 部署前后核验到的持仓数量、均价及止盈算法单 ID/触发价/数量保持一致；没有证据显示本次服务重启改变了这些持仓或止盈单。
- 机器人仍为 TP_ONLY：机器人管理自己的止盈，不创建、修改或取消用户手动止损单；本次发布未修改相关代码。

### 10.4 最终边界

- **永续后端：已部署并完成最终验收。**
- **实盘：保持关闭。** 本次没有重新开启实盘开关，也没有发送新开仓订单。
- **前端：** PWA 版本 1.11.1 的静态发布此前已完成；Event10 API 502 属于另一个隔离模块，本次没有对其进行修改或恢复承诺。
- 后续任何策略变更、重新开启实盘、修改手动止损或改变保证金配置，都必须作为独立授权操作处理。
