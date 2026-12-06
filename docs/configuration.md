# 配置、采集与回放

加载示例里的 free 策略，给出证券、时间和字段。下例拿到沪深 300 ETF 的未复权收盘和成交份数，并说明每个字段来自哪里。

```python
from doridata import Client, Configuration, DataQuery, Query

profiles = Configuration.load("examples/profiles.toml").profiles
client = Client.from_profile(profiles["free"])
instrument = Query.daily("510300.SH", "2025-06-17", "2025-06-20", asset="etf",
                         expected_sessions=("2025-06-17", "2025-06-18", "2025-06-19", "2025-06-20"))
request = DataQuery(instrument, "cn.etf.daily", ("close", "volume"))
result = client.collect(request)
for row in result.rows:
    print(row.session, row.values, row.origins["close"].upstream, row.missing)
```

### 安装与诊断

AKShare 可选组件要求 Python 3.11.5 或更高版本。Python 3.11.0 至 3.11.4 可以使用基础包和兼容的其他来源。

从源码安装使用 `python -m pip install .`。免费 HTTP 日线随基础包安装。按需选择 `".[baostock]"`、`".[akshare]"`、`".[tushare]"` 或 Windows x64 的 `".[qmt]"`。迅投行情由已连接的 MiniQMT 提供。终端磁盘没有某段历史时，默认读取会报告缺口。需要向终端请求下载时，可显式配置 `providers.qmt.download = true`。通达信读取已下载的 vipdoc 日线，ETF 文件的价格除数与量单位需要按文件版本声明。

| 命令 | 可以回答的问题 |
| --- | --- |
| `doridata describe --source tushare` | 有哪些接口，原始字段怎样映射，字段的类型、单位、主键和披露日期精度是什么。省略来源可列出全部渠道。 |
| `doridata validate --config examples/profiles.toml --profile free` | 这份策略能否构造，显式启用的凭据引用是否可用，字段名和来源接口是否匹配。 |
| `doridata plan --asset etf --symbol 510300.SH --start 2025-06-17 --end 2025-06-20` | 会先访问谁、用谁对照、哪些源缺 SDK 或配置。预览的上游调用数为零。 |
| `doridata doctor --source baostock --asset etf --symbol 510300.SH --start 2025-06-17 --end 2025-06-20` | 在当前节点实际读取指定来源，返回状态、实到行数和证据。调用会使用账号额度。 |

配置文件与 Python 共用类型约束。可通过 `Configuration.model_json_schema()` 生成表单，通过 `profile.model_dump(mode="json")` 查看生效值，通过 `Configuration.to_toml()` 导出。填错字段时读取 `ConfigurationError.issues` 中的 path 和 code。凭据字段保存环境变量名称。Tushare 的 points 是用户声明的积分，endpoints 是该账号实有权限的显式清单。预算可按账号和接口同时收紧，每次真实请求都要取得这两份额度。上游授权最终以实际响应为准。[可直接加载的两份策略](../examples/profiles.toml)

### 多品类和单字段

| 数据集 | 本版已接入的接口及口径 |
| --- | --- |
| cn.stock.daily、cn.etf.daily | 九个渠道的适用市场、原价或 Yahoo 原生价、数量单位和历史边界可按 describe 查询。日线默认返回四价和成交量。 |
| cn.stock.minute、cn.etf.minute | QMT XtData 的 1 分钟未复权行情，保留交易所当地时间戳和原始返回行。传入应有交易日可按日查漏，校验日内所有分钟须提供市场的具体时段规则。 |
| cn.stock.corporate_actions、cn.etf.forward_adjusted_daily、cn.etf.nav | 扶摇的股票分红送转事件、ETF 前复权日线、ETF 单位净值和复权净值。 |
| cn.stock.valuation_daily | Tushare daily_basic 的 pe_ttm、pb、turnover_rate、total_mv。市值换算成人民币元。亏损时的 PE 空值具有业务含义。 |
| cn.stock.adjustment、cn.etf.adjustment | Tushare adj_factor、fund_adj 的供应商日因子。 |
| cn.stock.adjustment_events、cn.etf.adjustment_events | BaoStock 除权事件上的前、后复权及调整系数。保留原乘数定义和事件粒度。 |
| cn.stock.dividends、cn.etf.dividends | BaoStock 分红数据和 Tushare dividend、fund_div 的实施事件。按登记、派息及公告等业务键识别同一次支付。同一支付有多个供应商原行时，保留共同值，出现分歧的请求字段返回 partial 与原因。 |
| cn.stock.financials | Tushare fina_indicator 的 EPS、稀释 EPS 与 ROE，保留报告期、公告日期和更新标记。 |
| cn.stock.trading_limits | Tushare stk_limit 的历史涨跌停价。免费日线中可读交易状态的来源见字段目录。需要历史限价时可在有该权限的账号下请求。 |

```python
import anyio
from doridata import Configuration, ConfiguredClient, DataQuery, Query

policy = Configuration.load("examples/profiles.toml").profiles["research"]
client = ConfiguredClient(policy)
stock = Query.daily("600519.SH", "2025-06-17", "2025-06-20", asset="stock")
quarter = Query.daily("600519.SH", "2025-03-31", "2025-03-31", asset="stock")
requests = [
    DataQuery(stock, "cn.stock.daily", ("open", "close", "volume")),
    DataQuery(stock, "cn.stock.minute", ("timestamp", "close", "volume")),
    DataQuery(stock, "cn.stock.valuation_daily", ("pe_ttm", "pb")),
    DataQuery(stock, "cn.stock.adjustment", ("adj_factor",)),
    DataQuery(quarter, "cn.stock.financials", ("end_date", "ann_date", "eps", "roe")),
]
results = anyio.run(client.collect_many, requests)
for r in results:
    print(r.query.dataset, r.status, len(r.rows), r.run_id)
```

日线四价作为一组。同一交易日的 OHLC 来自同一渠道。whole_window 要求候选覆盖整个窗口，per_session 按传入的证券级应有交易日选择，每个供应商的原窗口只读一次。compare 配置独立对照，Sina 与经 AKShare 访问的 Sina 共用上游身份。真实价差返回 conflict 和逐字段差额。只允许在主源不可用时使用的后备，可列入 unavailable_only。

成交量、成交额和交易状态可在 fields 下显式指定来源。补值跨越来源时填写 comparability，引用本机构已核实的单位、成交范围和交易时段证据。四价一致只能确认相应价格。每字段回执列出原名、原单位、规范单位、上游、观察时间、解析版本和原件摘要。

```toml
[profiles.research.datasets."cn.stock.daily".fields.amount]
sources = ["qmt", "tushare.daily"]
fill = "missing_only"
# 核实相同成交范围后填写自己的证据编号
# comparability = "..."
```

Tushare 的日线和基本面走带凭据的 HTTPS 原生查询。装有官方 SDK 时，`frame, receipts = client.pro_bar(stock, adjustment="qfq")` 使用供应商的前复权算法。底层日线和因子请求都按同一账号计量，原件可由 evidence 回调保存。OHLC 回测、除权现金和股数变化分别取所需字段。

Tushare 已实施的分红按证券、登记日、除息日、支付日及实施公告区分，股票还核对报告期。同次支付的前期公告日期可以不同。原件保留各行，申请不同值的公告日期会收到 `native_variants_disagree`。同组出现多行且支付身份不完整时，现金及送股字段返回 `incomplete_payment_identity`。不同支付日或实施公告各自保留。股票和基金分红使用产品结构第 2 版。

### 扶摇账号

`read(..., source="fuyao")` 读取环境变量 `HITHINK_FINANCE_API_KEY`。使用配置文件可指定自己的变量名和本地请求预算。下面的预算由调用方设置。

```toml
[profiles.fuyao.providers.fuyao]
enabled = true
api_key_env = "HITHINK_FINANCE_API_KEY"
account_budget = { per_minute = 30 }

[profiles.fuyao.datasets."cn.stock.daily".route]
primary = "fuyao"
```

声明了优先来源的数据集会按该优先级读取。其他数据集也可通过 `collect(request, sources=("fuyao",))` 显式选用。`doridata catalog --source fuyao` 可查接口登记，`doctor` 可验证当前 Key 的实际范围。 [扶摇数据口径](sources.md#同花顺扶摇)

### 宿主接入

- **日志与证据。** 用 `logging.getLogger("doridata")` 配置标准日志处理器。运行回执含 run_id、配置摘要、来源结果与物理 HTTP 尝试。用 `RunArchive(directory).keep` 作 evidence 回调可按 SHA-256 保存原件。默认仅生成摘要。日志和目录中只出现凭据引用。
- **历史观察。** 构造 `ConfiguredClient(profile, journal=FactJournal("observations.sqlite"))` 开始保存本次及以后的观察。为同一请求传入带时区的 as_of，只会返回截点前实际留存的版本。策略、字段或来源限制不同，或截点早于首次观察，返回 not_observed_as_of。报告期与首次观察时间分别保留，同披露日仍有多个版本时供调用方检查。
- **续跑。** 同一客户端使用 `await client.collect_many(requests, batch_id="research-june", progress=callback)`。成功分片及其 run_id 随数据库留存，失败的分片下次按同一配置和请求清单重试。重新采集一批新行情请分配新的批次 ID。
- **配置管理。** ConfigStore 的 preview 能比较两份配置对真实请求的影响。activate 以基准版本、操作者、变更原因为参数，旧版本冲突会抛 RevisionConflict。acknowledge 记录节点实际加载结果，status 可区分已生效、待加载及尚无观测。rollback 追加新的审计版本。访问控制由接入界面的宿主实施。
- **共享预算。** 默认 RateLimiter 在进程内按账号与接口共同扣额。多个进程在同一节点可注入 SQLiteRateLimiter 并共用本地文件。apply_budget 让仍持旧配置的 worker 在下一次请求时遵守收紧的预算，已用次数和供应商冷却期继续生效。多机部署通过相同接口接入集中额度服务。
- **扩展与回放。** ProviderRegistry.register 同时登记创建入口、原生产品及解析器版本。外部插件通过 doridata.providers entry point 显式载入。RunArchive.replay 可逐件验证老版本日线归档及其选择。用 RunArchive.keep 留存分钟、估值、事件或财报原件后，可用 archive.reparse_product(result) 离线核对本次规范值。公司行动的支付日期、分红基准份额和股票的税前每股金额遵循各接口字段定义。[九个来源的基础能力](sources.md) · [基金分红字段](https://tushare.pro/document/2?doc_id=120) · [股票分红字段](https://tushare.pro/document/2?doc_id=103)
