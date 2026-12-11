# 来源、额度与实采结果

## Nasdaq 指数与 ETF

用 `doridata describe --source nasdaq` 查看字段和单位。`us.etf.quote_history` 的四价单位为美元，成交量单位为 ETF 份。`us.index.quote_history` 的四价单位为指数点，成交量保留上游口径。`us.index.giw_history` 提供纽约交易日的最高、最低和收盘点位。两个指数产品具有各自的字段清单。服务端拒绝访问时，调用方可从 `attempts` 查看 HTTP 状态。

同一境外标的使用带 `.US` 的代码，例如 `NDX.US`。报价接口核验返回代码与分页计数，GIW 接口通过请求参数指定指数，响应通过记录数和日期标签核查范围。端点的自选区间统一含首尾。原件重放调用 `HistoryQuery(product, symbol, start, end).parse(body)`，这里的 `symbol` 是供应商原代码，例如 `NDX`。


## 外部插件的能力目录

安装扩展包后，用 `doridata catalog --plugin NAME` 显式加载注册在 `doridata.providers` 的入口。同样的参数适用于 `describe`、`plan` 和 `doctor`。Python 宿主调用 `registry.enable_plugin(name)` 后，把同一个注册表传给 `ConfiguredClient(profile, registry=registry)`，通过 `client.catalog()` 和 `client.collect(...)` 查询与采集。调用方按需附加本地观察库。

插件可以在 `ProviderDefinition.catalog_package` 中指定含 `upstream.toml` 的可导入资源包。声明中写明 `origin`、`evidence`、`scope`、`access`、`history`、`maintenance` 和 `reviewed_on`（带引号的日期字符串）。用 `[[products]]` 的 `id` 对应已登记的 endpoint，或在 `[bindings]` 中显式映射。只有适配器登记时展示 `registered_only`。公开月报以随包内建注册表为输入。

## 同花顺扶摇

设置 `HITHINK_FINANCE_API_KEY` 后可用 `read(..., source="fuyao")` 或命令行直接取数。使用配置路由时，在 `providers.fuyao` 声明启用状态和凭据变量名。 [扶摇鉴权](https://fuyao.aicubes.cn/docs/quickstart/) · [配置示例](configuration.md#扶摇账号)

| 数据集 | 口径 |
| --- | --- |
| `cn.stock.daily` | 沪深北股票未复权日线，成交量为股，成交额为元。 |
| `cn.stock.corporate_actions` | 按除权日读取每股税前现金分红和送股比例。 |
| `cn.etf.forward_adjusted_daily` | 沪深 ETF 近五年的前复权日线。 |
| `cn.etf.nav` | 按净值日取近五年的单位净值和供应商复权净值。 |
| `cn.etf.dividends` | 按除息日读取披露记录。税前、税后金额从每十份换算为每份，公告、登记与支付日期分列，`div_proc` 保留扶摇原始进度。 |

```console
doridata read --source fuyao --dataset cn.stock.daily --asset stock --symbol 600519.SH --start 2026-12-03 --end 2026-12-04
doridata doctor --source fuyao --dataset cn.etf.nav --asset etf --symbol 513100.SH --start 2026-12-03 --end 2026-12-04
```

`include_raw=True` 保留同次响应的原字段。回测现金流时，应按进度和生效日期核对分红。 [基金行情](https://fuyao.aicubes.cn/docs/api-reference/fund-market/) · [基金净值](https://fuyao.aicubes.cn/docs/api-reference/fund-performance/) · [基金分红](https://fuyao.aicubes.cn/docs/api-reference/fund-corporate-actions/)

## 查询来源与月度变更

内置来源共用一份 [DoriData 上游清单](../src/doridata/data/upstream.json)。按下面的命令可单独查看一个来源，`upstream.entries` 列出该来源的条目，`installed` 列出当前版本提供的适配器。每次月度核对的原始清单和差异在运行页的 **Artifacts → provider-catalog-review** 中。[月度核对记录](https://github.com/DorisLab/DoriData/actions/workflows/catalog.yml)

| 来源 | 核对范围和官方入口 | 查看已安装版本的清单 |
| --- | --- | --- |
| Tushare | 按数据接口总目录左侧树采集各级分类和文档页。查看积分、频次和单独授权时再查权限表。[官方品类目录](https://tushare.pro/document/2) · [权限表](https://tushare.pro/document/1?doc_id=290) | `doridata catalog --source tushare` |
| AKShare | 随包快照记录 1.20.73 发行包的 967 个公开导出名。按业务品类浏览可看官方数据字典。[数据字典](https://akshare.akfamily.xyz/data/index.html) · [对应发行包](https://pypi.org/project/akshare/1.20.73/) | `doridata catalog --source akshare` |
| QMT | 随包快照记录迅投 XtData 行情文档中识别出的 50 个方法。可读取的证券、频率和历史区间取决于终端。[XtData 行情文档](https://dict.thinktrader.net/nativeApi/xtdata.html) | `doridata catalog --source qmt` |
| BaoStock | 从校验 SHA-256 的官方发行包读取 26 个查询函数。[发行包](https://pypi.org/project/baostock/0.9.4/) | `doridata catalog --source baostock --search profit` |
| 新浪财经 | 核对行情导航和已适配的沪深日线入口。[行情中心](https://vip.stock.finance.sina.com.cn/mkt/) | `doridata catalog --source sina` |
| 东方财富 | 核对行情、数据两组导航和已适配的 K 线入口。[行情中心](https://quote.eastmoney.com/center/) | `doridata catalog --source eastmoney` |
| 通达信 | 核对 TdxQuant 行情及财务方法，并登记盘后下载和本地日线文件范围。[数据下载](https://www.tdx.com.cn/article/vipdata.html) | `doridata catalog --source tdx` |
| 腾讯自选股 | 按月人工核对官网公开的市场范围和已适配的日线产品。[产品说明](https://www.fitgroup.com/business?module=invest-finance&title=securitiesInvest&type=inPage) | `doridata catalog --source tencent` |
| Yahoo Finance | 按月人工核对历史价格、分红、拆分和标的研究等官网产品。[历史行情帮助](https://help.yahoo.com/kb/SLN2311.html) | `doridata catalog --source yahoo` |
| Nasdaq | 按月人工核对美国市场产品导航、ETF 和指数报价历史及 GIW 指数历史。[Market Activity](https://www.nasdaq.com/market-activity) · [Global Index Watch](https://indexes.nasdaqomx.com/Index/History/NDX) | `doridata catalog --source nasdaq` |
| 同花顺扶摇 | 自动读取 REST API 文档目录，并列出本版接入的五种产品和本地账号实测。[官方目录](https://fuyao.aicubes.cn/llms.txt) | `doridata catalog --source fuyao` |

2026-12-04 核对的 Tushare 总目录有 15 个一级分类，共 316 个导航节点，其中 38 个带子项，278 个为末级文档。记录按 `doc:` 编号，用 `parents` 保留所属分类。12 个重点文档另有字段明细，覆盖现有适配器使用的 9 个接口。权限表的 28 条记录以 `access:` 开头。已发布的 0.4.0 保存的是上一份快照，其中 313 条为文档链接，29 条来自权限表，含一行误收的表头。[0.4.0 随包清单](https://github.com/DorisLab/DoriData/blob/v0.4.0/src/doridata/data/upstream.json)

0.5.0 提供 16 个标准数据集、34 个来源与数据集组合。查询结果的 `scope` 给出核对方法、官方依据、权限和历史覆盖边界，`upstream.entries` 给出供应商已公布的内容。每条的 `installed_datasets` 列出本版可直接读取的数据集，空列表表示该条目尚无对应适配器。`installed` 含实际接口、市场、频率、标准字段、原始单位和版本。`local.products` 给出指定环境最近一次结果以及最近一次成功样本，两者都含业务区间和观察时间。

例如，要查 A 股历史分钟，可以先离线查两个来源，再在自己的 QMT 上主动读取一个交易日。默认仅查询公开清单；指定本地 SQLite 路径后才会保存实测，`--environment` 填自定的非敏感环境名。

```console
doridata catalog --dataset cn.stock.minute
doridata catalog --source tushare --search 历史分钟
doridata doctor --source qmt --dataset cn.stock.minute --symbol 600519.SH --asset stock --start 2026-12-02 --end 2026-12-02 --observations access.sqlite --environment terminal-a
doridata catalog --dataset cn.stock.minute --observations access.sqlite --environment terminal-a
```

Tushare 对 A 股历史分钟单列授权，当前一分钟适配来自 QMT。成功样本只证明所列证券、日期及返回时段。缺凭据或本地已声明权限不足属于预检，供应商拒绝、限流、空表和传输故障分别记录。未测试的环境显示 `untested`。调用方可以通过 `ConfiguredClient(profile, observations=store)` 记录正常采集，也可以对已有的 `DataResult` 调用 `store.remember_result(result)`。存储按“环境＋来源＋数据集＋接口”只保留最近一次尝试和最近一次成功，账号凭据、报价正文及请求明细均由调用方另行管理。[历史分钟授权](https://tushare.pro/document/1?doc_id=290)

每月 GitHub Actions 从最近随包基线生成 `upstream.json` 和 `changes.json`。本地运行 `python -m doridata.discovery --output upstream.json --diff changes.json`，可用 `--previous` 指定已复核快照。八个来源自动核对，三个人工来源及自动来源中的手工补充条目由维护者依据各来源的 `upstream.toml` 复核、更新日期。抓取失败列入 `unverified` 并保留上次成功内容。跨月到期的手工部分列入 `manual_review_due`。差异区分新增、撤下和内容变更，单纯复核日期更新不计作接口变化。[月度核对及下载](https://github.com/DorisLab/DoriData/actions/workflows/catalog.yml)

精确证券日补采可用 `doridata.providers.tushare.exact.collect_daily_keys`。传入证券日集合及 `DailyFeed(Tushare(account))`，通过 `on_page` 保存原始页回执，按每个证券日的状态检查缺报、额度等待、重复和解析失败。调用方可独立核价并决定入库。

## 0.2.0 的验证范围

| 入口 | 本版验证 |
| --- | --- |
| 免费股票与 ETF | 在无凭据配置下，BaoStock 和腾讯分别取得沪深 300 ETF 与贵州茅台各四个交易日的未复权行情。DoriBT 0.6.2 实际读入跨除息窗口。 |
| 分红与因子 | BaoStock 股、基均取得分红和除权系数事件。部分同次支付的原始行在税前值上有分歧。接口按请求字段交付共同值及分歧原因。 |
| Tushare | 在有相应权限的账号下实际取得股票日线、估值、日因子、季度 EPS/ROE 和 ETF 现金分红。官方 SDK 的前复权日线使用相同的两个底层读取通道。 |
| 迅投 | Windows x64、CPython 3.11、xtquant 250807.1.2 与已登录终端实取股票和 ETF。近期样本每只证券有 241 根分钟线。更早的同一证券样本在该终端只有日线。SDK 的适用 Python 组合需与券商客户端一起验收。 |
| 通达信及其他 HTTP 入口 | 当前解析器从 0.1.0 日线归档重读五个交易日并核对 SHA。九个渠道均有离线入口测试。下表及首轮实采记录说明其他渠道已有的实际覆盖。 |

[按品类选择、配置与取证](configuration.md)

## 首版覆盖

使用 `600519.SH`、`000001.SZ` 这样的完整代码，并显式指定 `asset="stock"` 或 `"etf"`。传入前请根据证券目录确认身份。首轮真实样本覆盖沪深，北交所股票可向 Tushare、QMT 或自有通达信文件请求，本轮未实证北交所覆盖。

| 渠道名 | 入口与价格口径 | 成交量、使用条件与覆盖限制 |
| --- | --- | --- |
| `baostock` | 官方 SDK，`query_history_k_data_plus`，`adjustflag="3"` | 股／份，成交额为元，提供交易状态。安装 `.[baostock]` 后即可查询，SDK 会话在进程内串行使用。[BaoStock 接口](http://baostock.com/baostock/index.php/Python_API%E6%96%87%E6%A1%A3) |
| `sina` | 新浪公开日 K，原价 | 股／份，当前入口缺成交额。最多请求最近 1023 根，过早的窗口会报告覆盖不足。[新浪行情](https://finance.sina.com.cn/realstock/) |
| `tencent` | 腾讯日 K，仅接受原价 `day` 序列 | 沪深常见股票和 ETF 按手换算，沪市 688／689 段按股。部分日子的量已在上游舍入，当前入口缺成交额。[腾讯行情](https://gu.qq.com/) |
| `eastmoney` | 东方财富历史 K 线，日线 `klt=101`、不复权 `fqt=0` | 按手换算，成交额为元。会校验返回的交易所及代码。公开端点曾出现断连。[东方财富行情](https://quote.eastmoney.com/) |
| `akshare` | 股票用 `stock_zh_a_hist_sina`，ETF 用 `fund_etf_hist_sina` | 股／份，金额为元，安装 `.[akshare]`。两个接口的实际来源都登记为新浪。[AKShare 项目](https://github.com/akfamily/akshare) |
| `tushare` | Pro 的 `daily`、`fund_daily`，官方 HTTPS 接口 | 按手和千元换算，使用自己的 Token 和接口权限。下节给出预算配置。[股票日线](https://tushare.pro/document/2?doc_id=27) · [ETF 日线](https://tushare.pro/document/2?doc_id=127) |
| `qmt` | XtData 的本地日线，`dividend_type="none"`、`fill_data=False` | 按手换算，成交额为元。需要可连接的 QMT 行情服务及对应 SDK。默认读取现有记录，传入 `QMT(download=True)` 才会请求下载历史。[XtData 文档](https://dict.thinktrader.net/nativeApi/xtdata.html) |
| `yahoo` | Yahoo Finance Chart 的 `quote` 序列，必须显式请求 `basis="yahoo_native"` | 使用供应商报告的股／份，成交额缺失。Yahoo 的历史收盘价会按拆股处理，此序列只在自己的价格口径内使用。[Yahoo 历史价格说明](https://help.yahoo.com/kb/SLN28256.html) |
| `tdx` | 通达信本地 `vipdoc/<市场>/lday/*.day` 文件 | 通过 `DORIDATA_TDX_VIPDOC` 或构造参数指定自己的原始日线目录。股票样本已验。ETF 要显式给出在自己文件上核准的 `etf_price_divisor`，要读取成交量还需 `etf_volume_unit="shares"` 或 `"lots"`。[通达信数据下载](https://www.tdx.com.cn/article/vipdata.html) |

## Tushare 账号和额度

设置 `TUSHARE_TOKEN` 和 `TUSHARE_POINTS` 即可在 `Policy.sources` 中启用 `tushare`。也可以为服务显式构造账号。下例将账号约束得比公开上限更严格，以便给同账号的其他应用留出额度。

```python
import os
from doridata import Budget, Client, Policy, Tushare, TushareAccount

account = TushareAccount(
    token=os.environ["TUSHARE_TOKEN"],
    points=int(os.environ["TUSHARE_POINTS"]),
    budgets={"daily": Budget(per_minute=80), "fund_daily": Budget(per_minute=40)},
    account_budget=Budget(per_minute=100),
)
client = Client([Tushare(account, max_wait=2)])
policy = Policy(sources=("tushare",))
```

默认按声明的积分级别设置 50、200 或 500 次／分钟，并保留适用的每日接口上限。ETF 日线要求至少 5000 积分。对 8000 积分以上的实际提额，可以按账号已知权益单独配置。配置描述本地预算，服务端返回的权限或频率错误仍会记录在结果中。[Tushare 积分与频次](https://tushare.pro/document/1?doc_id=290) · [ETF 接口权限](https://tushare.pro/document/2?doc_id=127)

默认限流器按 Token 身份在同一进程的多个客户端之间共享。每个实际分页请求同时消耗账号和接口预算。分钟窗口按滚动 60 秒计，每日预算按北京时间零点重置。默认 `max_wait=0`，额度用尽会立即交回 `rate_limited`，本地额度会提供 `retry_after` 秒数。多进程服务可注入共用的限流器，实现 `acquire(identity, limits, max_wait)`。

## 读取结果

| `fetch` 状态 | 含义 |
| --- | --- |
| `ok` | 一家来源提供整个窗口并符合本次策略，可从 `selected` 取得渠道名。 |
| `no_sessions` | 调用方显式传入空的应有日期，本次没有交易日需要采集。 |
| `no_candidate` | 配置的渠道均未取得可用窗口，逐次原因在 `attempts` 中。 |
| `unconfirmed` | 至少有一个候选可用，但独立对照未就绪。 |
| `conflict` | 候选与对照有超容差差异，字段、日期和双方数值在 `differences` 中。 |
| `invalid` | 来源返回了重复日期、身份冲突、OHLC 越界等无效记录，需检查该次采集。 |

`expected_sessions` 由使用方提供。当未给日历时，只能验证实际返回的行。对照源此时仍需与候选覆盖完全相同的日期。采集当日的生产应用还需根据交易所时区、收市时间和供方发布时间决定何时运行。证据时间表示本次观察时刻。

默认比较 OHLC 并记录可比的量差。成交额和交易状态随所选源原样提供，缺字段保留为空或 `unknown`。如需强制成交额、官方身份、首次可见时间等发布条件，由使用方依据这些观察追加验收。指定 `references` 时，已知共享上游会跳过。不同渠道的上游登记不构成对终极分发链的认证，严格验收应选用调用方认可的对照。

## 首轮样本

2026-12-02，使用同一套适配器读取 `600519.SH` 和 `510300.SH` 在 2025-06-17 至 2025-06-20 的四个交易日。ETF 窗口跨除息日，适合观察相邻两天是否保留原价跳变。

| 实际验证 | 观察 |
| --- | --- |
| BaoStock、新浪、腾讯、AKShare、东方财富 | 均取到股票和 ETF 各 4 行。东方财富在不同尝试中既有成功也有断连。BaoStock 与腾讯的两个窗口逐日四价完全一致，两只证券都有成交量尾差。 |
| Tushare、QMT | 分别通过已配置的账户、已连接的终端读到两个完整窗口。ETF 除息日两个来源的收盘均为 3.904，成交量相差 10 份。 |
| Yahoo | 两个窗口均有 4 行，按 `yahoo_native` 观察。此样本只覆盖现金分红附近的报价。 |
| 通达信 | 从 2026-12-01 官方盘后包取两只股票（600519、000001）和两只 ETF（510300、159915）的原文件，保留 ZIP 成员名、CRC32、长度与 SHA-256。四个交易日共 16 行，64 个 OHLC 和 16 个成交量逐值与 BaoStock 相符。这一版文件的 ETF 价格除数为 1000，量为份，可传 `TongdaXin(vipdoc, etf_price_divisor=1000, etf_volume_unit="shares")`。原件由使用者取得。[通达信官方盘后包](https://www.tdx.com.cn/article/vipdata.html) |

这些实采覆盖单证券短窗。全市场覆盖率、历史回填速度和长期可用性仍需按实际运行环境测量。

`TushareAccount(endpoints=..., expires_on=...)` 可以表达账号已核实的单项授权，日期按北京时间判断。接口达到 HTTP 429 且返回 Retry-After 时，同一凭据和接口后续请求共用冷却期。`Attempt.next_attempt_at` 给出有等待依据的下一次尝试时间。多进程限流器可同时实现 `acquire` 和 `cooldown`。

2021-05-14 的 000001 超出本次新浪接口能返回的最近 1023 根日线。指定通达信为仅在主源不可用时启用的备用，并指定 BaoStock 为对照，连接器从原文件选回该日，经离线重放得到相同决定。对停牌样本，来源给出状态而成交量留空时，要求成交量的策略会报告缺字段。退市后和上市前请求的空表保留为缺口；掌握证券存续期的调用方可以显式传入空的预期日历。

在贵州茅台的一个历史交易日，通达信与 BaoStock 的原始收盘相差 0.08 元，成交量相差 400 股。逐源保留原件和双方数值后，在线选择与断网重放都返回 `conflict`，所选行情为空。实测的账号额度场景中，新浪窗口未覆盖目标日，Tushare 达到调用方配置的每分钟一次预算，第三个候选通达信返回当日行情。HTTP 429 和供应商事后改值另有离线回归用例。


## 北交所跨换码日的回测行情

包内保存北交所公布的 248 组新旧代码。颖泰生物、艾融软件、龙竹科技、佳先股份、同享科技和球冠电缆
自 2025 年 5 月 6 日起使用新代码，其他 242 只存量股自 2025 年 10 月 9 日起切换。
例如，默认的 `trading` 模式在 4 月 30 日查询 `830799.BJ`，5 月 6 日起查询 `920799.BJ`。
使用 DoriBT 0.8.0 回测这 6 只股票时，请将 DoriData 升级至 0.5.13 或更高的兼容版本。

`canonical_bj_symbol("837023.BJ")` 返回芭薇股份的稳定标识 `920123.BJ`；
`bj_trading_symbol(symbol, session)` 返回当时用于交易的代码。新上市公司可能原本就使用 920 号段。
[试点名单](https://www.bse.cn/important_news/200025487.html) · [试点上线通知](https://www.bse.cn/important_news/200025603.html) · [批量切换通知](https://www.bse.cn/important_news/200026735.html) · [新旧代码对照表](https://www.bse.cn/service/code_mapping.html)

对独立日历构造 `Query.daily(..., expected_sessions=days)`，然后调用
`rows, source = load_daily_window(client, query, facts, policy)`。跨换码分段按当时代码请求，
返回行统一使用请求的证券标识。选择支持历史代码的同一行情源。用
`client.capabilities(query)` 查看已接入来源；QMT、通达信、Tushare 和扶摇的可读取区间取决于本地文件、账号权限与供应商留存。
当来源使用新代码保存换码前的历史行情时，传入 `bj_code_mode="canonical"` 以新代码查询整个窗口。默认 `"trading"` 使用当时的代码。返回的来源记录写明查询口径。

每个交易日提交一条 SessionFacts。上市前、退市后使用 unlisted、delisted 并写入 source；
已确认停牌且有独立估值时可给出 suspended、valuation 与 source，这些日期采用该估值和零成交量。
其他日期向供应商取价，缺失会保留来源、日期和冲突字段。停牌估值由调用方确认。
