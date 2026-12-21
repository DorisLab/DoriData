# DoriData

已安装相应行情产品时，指数查询支持 `.HK`、`.JP`、`.KR`、`.TW` 市场后缀，例如 `KOSPI.KR`。`read()` 的数据集地区须与代码后缀相符。可用产品请查所装版本的来源目录。 已安装相应期货产品时，可按标的与市场读取 `us.future.levels` 等序列。实际合约或连续序列、单位和复权口径由各产品声明。

DoriData 是 Python 多源金融数据连接器，覆盖境内股票和场内 ETF，以及美国指数和 ETF 的历史行情。可以从免费日线、分红和除权事件开始，按需接入本机终端或持有权限的账号。每次请求保留实际来源和返回范围，日线还可指定独立来源交叉核验。[配置、字段与运行回执](https://github.com/DorisLab/DoriData/blob/main/docs/configuration.md)

## 数据源与覆盖范围

DoriData 内置 11 个来源。用能力目录查询所装版本支持的数据集和取数条件。

| 数据源（`source`） | 可读取的数据 | 使用条件与覆盖 |
| --- | --- | --- |
| 新浪财经 `sina`、腾讯自选股 `tencent`、东方财富 `eastmoney` | 沪深股票、ETF 的未复权日线，含开高低收与成交量。东方财富另有成交额。 | 基础包可直接访问公开接口。新浪最多取最近 1,023 根日线。 |
| BaoStock `baostock` | 沪深股票、ETF 的未复权日线、交易状态、分红送转与除权因子事件。 | 免费 SDK，安装 `doridata[baostock]`。 |
| AKShare `akshare` | 沪深股票、ETF 的新浪日线。 | 安装 `doridata[akshare]`。这两个日线接口与新浪直连共用上游，跨源核价时算作同一来源。 |
| 迅投 QMT `qmt` | 股票、ETF 的未复权日线与 1 分钟行情。股票覆盖沪深及北交所，ETF 覆盖沪深。 | 需要可连接的本机 XtData 终端，历史区间取决于终端已有数据及下载权限。 |
| Tushare Pro `tushare` | 股票和 ETF 的日线、分红、日复权因子。股票另有每日估值、涨跌停价，以及 EPS、ROE 等财报指标。 | 自备 Token，各接口按账号积分或单独授权开放。 |
| 同花顺扶摇 `fuyao` | A 股未复权日线和分红送转事件，ETF 前复权日线、净值和分红披露。 | 用户自备 `HITHINK_FINANCE_API_KEY`，显式选用。ETF 历史日线和净值提供近五年的数据。 |
| 通达信 `tdx` | 从本机日线文件读取沪深北股票、沪深 ETF 的开高低收、成交量和成交额。 | 提供 `vipdoc` 目录。ETF 需确认文件的价格倍率和成交量单位。 |
| Yahoo Finance `yahoo` | 沪深股票、ETF 的 Yahoo 原生口径日线，历史价格包含拆股调整。 | 使用公开 Chart 接口，显式选择 `basis="yahoo_native"`。 |
| Nasdaq `nasdaq` | 美国 ETF 和指数的历史报价，以及 Global Index Watch 的指数历史。 | 按标的和日期查询。报价历史含四价及可用成交量，GIW 指数历史提供最高、最低和收盘点位。 |

用 `doridata describe --source tushare` 查看已接入字段和单位，或用 `doridata catalog --dataset cn.stock.minute` 查某个数据集的来源、上游公开目录与权限说明。利率序列由另行安装的插件提供。[来源、额度与实采记录](https://github.com/DorisLab/DoriData/blob/main/docs/sources.md) · [利率插件示例](#查询利率)

境内指数查询使用 `Query.daily(symbol, start, end, asset="index")`。当前识别上证 `000xxx.SH`、深证 `399xxx.SZ`、`970xxx.SZ`、`980xxx.SZ`、北证 `899xxx.BJ` 、六位数字或 H 加五位数字的 `.CSI` 标识，以及六位数字的申万 `.SI` 标识。可用数据品类和来源由已安装的适配器声明。

## 直接读一个来源

安装 `pip install doridata` 即可从腾讯读取免费日线。下面四个例子共用一个入口，每次只请求指定来源。QMT 分钟需要安装 `doridata[qmt]` 并连接本机行情终端。Tushare 读取环境变量 `TUSHARE_TOKEN`，按自己的权益设置 `TUSHARE_POINTS` 或以逗号分隔的 `TUSHARE_ENDPOINTS`。

```python
from doridata import read

bars = read("cn.etf.daily", source="tencent", symbol="510300.SH", start="2025-06-17", end="2025-06-20")
minutes = read("cn.stock.minute", source="qmt", symbol="600519.SH",
               start="2025-06-17T09:31", end="2025-06-17T10:00")
accounts = read("cn.stock.financials", source="tushare", symbol="600519.SH",
                report_period="2025-03-31", fields=["eps"], include_raw=True)
factors = read("cn.stock.adjustment", source="tushare", symbol="600519.SH",
               start="2025-06-17", end="2025-06-20", fields=["adj_factor"])
```

`rows` 含标准字段和来源，`attempts` 说明空表、权限、限额或解析问题。默认交付实际返回的交易日，传入 `expected_sessions` 可检查完整窗口。`include_raw=True` 保留同次响应的原始记录和分页正文。分钟例子按上海时间筛选标准行，原始页保留终端返回的整页。用 `doridata describe --source tushare` 查本版实现的字段和单位，用 `doridata catalog --source tushare` 查随包发布的上游目录、权限依据和核对日期。[上游清单](https://github.com/DorisLab/DoriData/blob/main/src/doridata/data/upstream.json) · [分来源入口与月度记录](https://github.com/DorisLab/DoriData/blob/main/docs/sources.md#查询来源与月度变更)

想查某个数据品类，可以用 `doridata catalog --dataset cn.stock.minute` 同时看到各来源的公开条目和本版适配。用 `doridata doctor` 在自己的账号或终端试取样本后，还可以查看同一产品的实际返回范围。Python 入口为 `provider_catalog(dataset="cn.stock.minute", observations=ObservationStore("access.sqlite", "terminal-a"))`。[来源范围与实测示例](https://github.com/DorisLab/DoriData/blob/main/docs/sources.md#查询来源与月度变更)

### 使用自己的扶摇 Key

在扶摇管理页申请 Key，设置环境变量 `HITHINK_FINANCE_API_KEY`。安装基础包后，通过 `read(..., source="fuyao")` 直接访问。 [扶摇 Key 快速开始](https://fuyao.aicubes.cn/docs/quickstart/)

```python
from doridata import read

days = {"start": "2026-12-03", "end": "2026-12-04"}
stock = read("cn.stock.daily", source="fuyao", symbol="600519.SH", **days)
etf = read("cn.etf.forward_adjusted_daily", source="fuyao", symbol="510300.SH", **days)
nav = read("cn.etf.nav", source="fuyao", symbol="513100.SH", include_raw=True, **days)
```

公司行动用 `cn.stock.corporate_actions`，ETF 分红用 `cn.etf.dividends`。`doridata describe --source fuyao` 显示字段和单位，`doridata catalog --source fuyao` 同时显示上游文档目录。 [扶摇产品与配置](docs/sources.md#同花顺扶摇)

## 美国指数与 ETF 历史

同一入口可直接选择 Nasdaq 报价历史或 Global Index Watch。查询首尾均为市场日期。报价历史返回供应商四价和可用成交量。GIW 指数历史返回最高、最低、收盘，原件没有开盘和成交量。查阅供应商能力可运行 `doridata describe --source nasdaq`。

```python
from doridata import read

ndx = read("us.index.giw_history", source="nasdaq", symbol="NDX.US",
           start="2025-06-17", end="2025-06-20", include_raw=True)
etf = read("us.etf.quote_history", source="nasdaq", symbol="KWEB.US",
           start="2025-06-17", end="2025-06-20")
```

## 从免费日线开始

需要 Python 3.11 或以上版本。基础包包括 HTTPX、AnyIO、Pydantic、Tenacity 与 Tomli-W。以下安装方式额外启用 BaoStock。

```bash
python -m pip install "doridata[baostock]"
```

```python
from doridata import Client, Query

client = Client()
query = Query.daily("510300.SH", "2025-06-17", "2025-06-20", asset="etf")
result = client.fetch(query)

if result.status == "ok":
    print(result.selected)
    for bar in result.bars:
        print(bar.session, bar.close, bar.volume)
else:
    for attempt in result.attempts:
        print(attempt.source, attempt.status, attempt.message)
```

默认依次尝试 BaoStock、新浪、腾讯、东方财富。第一个符合要求的来源提供整个窗口。价格为未复权人民币元，股票成交量为股，ETF 成交量为份。成交额以人民币元计，源端缺少时返回 `None`。未提供应有交易日时，`calendar_verified` 为 `False`。

## 资讯与公告

单源 RSS 可以直接读取。传入自己信任的 HTTPS 订阅地址，或离线解析已保存的 UTF-8 RSS 2.0。不会自动访问条目里的外链。调用者自行确认来源使用范围。

```python
from doridata.information import read_rss

articles = read_rss("https://www.stats.gov.cn/sj/zxfb/rss.xml")
for item in articles[:3]:
    print(item.title, item.url, item.published_at, item.publication_hint)
```

`parse_rss(data)` 保留原始时间提示，时间缺失或无时区时 `published_at` 为空。可传 `query=NewsQuery(start, end)` 按带时区的发布时间过滤，两端包含，未知时间不参加过滤结果。读取时刻由调用方记录。输入给网页展示前按纯文本处理。

`AnnouncementQuery(start, end, symbols)` 表示公告日期范围与证券集合。公告提供方返回 `Announcement`，保留发布方 ID、发行人、证券、目录日期和原件链接。这个模块提供通用类型，不附带受限网站、供应商权限和 PDF 下载服务。

## 给日线加一道核验

同一个例子跨过 510300 的除息日。这里要求四天齐全，并用腾讯逐日核验候选的开、高、低、收。日历由调用方提供，可以包含停牌、上市或退市安排所要求的证券级日期。

```python
from doridata import Client, Policy, Query

sessions = ("2025-06-17", "2025-06-18", "2025-06-19", "2025-06-20")
query = Query.daily("510300.SH", sessions[0], sessions[-1],
                    asset="etf", expected_sessions=sessions)
policy = Policy(sources=("baostock", "sina"), references=("tencent",))
result = Client().fetch(query, policy)
print(result.status, result.selected, result.calendar_verified)

for diff in result.differences:
    print(diff.session, diff.field, diff.candidate_value, diff.reference_value, diff.blocking)
```

实采时，两源在这四天的 OHLC 一致。6 月 18 日 BaoStock 的成交量比腾讯多 10 份。默认记录成交量差异，配置 `volume_tolerance=0` 会要求精确一致。价格比较使用绝对容差，默认每股或每份 `0.000001` 元。若发现超出容差的价格冲突，结果为 `conflict`，行情行为空。AKShare 当前的两个适配接口都使用新浪，选源时会识别这个共同上游。

在 DoriBT 中回测沪深股票和 ETF 时，安装 `doribt[doridata]` 可直接使用 `MarketData.from_doridata`。传入独立交易日历、逐日交易事实和历史规则即可生成回测行情。[获取数据](https://dorislab.github.io/DoriBT/guide/data.html) · [快速回测示例](https://dorislab.github.io/DoriBT/guide/quickstart.html)

## 给数据服务使用

- `client.observe(query, "tushare")` 单独读取指定来源。可查看该来源实际返回的行、缺失日期和验收结果。
- `client.fetch(query, policy)` 执行选源与核验。各次尝试记录来源、已知上游、UTC 观察时间、耗时、缺失日期和证据摘要。配置了对照源后，至少需要一个不同上游覆盖相同日期并通过核验。
- `Client(evidence=save)` 将证据交给调用方的 `save(receipt, payload)` 函数，`payload` 为字节。每份证据带 SHA-256，适合按内容去重。证据存储失败会抛出 `EvidenceError`。未配置回调时只生成摘要。
- Tushare 根据账号积分和接口分别限流，可覆盖账号总预算、接口预算和最长等待时间。持密钥的适配器和终端 SDK 都按需启用。见[来源、额度与实采结果](https://github.com/DorisLab/DoriData/blob/main/docs/sources.md)。
- 使用固定 Git 提交或内部镜像可以复现实验。数据湖负责维护自己的交易日历、允许来源、原件存储和发布规则。回测程序可把开高低收及成交量接入行情表，交易状态、历史涨跌停价和分红另行取得。

### 从原始响应重放一次选源

```python
from doridata import Client, Policy, Query, RunArchive, capabilities

q = Query.daily("510300.SH", "2025-06-18", "2025-06-18",
                asset="etf", expected_sessions=("2025-06-18",))
print([(c.channel, c.upstream, c.native_volume) for c in capabilities(q)])
store = RunArchive("./market-evidence")
policy = Policy(sources=("baostock", "sina"), references=("tencent",),
                unavailable_only=("sina",))
result, run_id = store.record(Client(), q, policy, policy_id="research/1")
checked = store.replay(run_id, reparse=True)
print(run_id, checked.status, checked.selected)
```

`run_id` 标识一次观察及其策略版本。相同原件按 SHA-256 去重。再次采集遇到供应商修订时可以分别重放两次决定。内置适配器可以从已归档的 HTTP 响应、SDK 表或本地日线文件离线解析。限流、缺权限及网络失败按当时的观察重放。调用方负责证据目录的访问、保留期和备份。

### 在 DoriBT 中读取跨除息日的 ETF 行情

安装 `doribt` 和 `doridata[baostock]` 后，在仓库根目录运行以下命令。示例免费获取 510300 的原价和交易状态，按这只 ETF 在样本期适用的规则计算涨跌停价，向 DoriBT 单独传入每份 0.088 元的分红事件。其他证券可以用 `SessionFacts` 传入各自的历史交易状态和涨跌停价。[完整示例](https://github.com/DorisLab/DoriData/blob/main/examples/doribt_etf.py) · [基金分红公告](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2025-06-11/510300_20250611_ZAU4.pdf) · [基金交易规则](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2022-06-11/510300_20220611_1_i59GRWtC.pdf) · [样本期上交所交易规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/repeal/rules/c/c_20250612_10824490.shtml)

```bash
python examples/doribt_etf.py ./market-evidence
```

## 开发与许可

```bash
python -m pip install -e .
python -m unittest discover -s tests -v
```

离线测试使用合成输入。实采结果及每个渠道的限制见[验收记录](https://github.com/DorisLab/DoriData/blob/main/docs/sources.md#首轮样本)。连接器代码采用 [Apache-2.0](https://github.com/DorisLab/DoriData/blob/main/LICENSE)。各来源的访问条件和行情使用权按各自约定执行。


## 查询整张市场目录

安装并启用提供方插件后，先用 `doridata catalog --plugin 插件名` 查到目录产品名。对形如 `cn.directory.members` 的目录，`read` 从产品名识别地区，只需传入来源和观察日期。返回的每行带成员身份、观察日及字段来源。用 `include_raw=True` 可取得同批原件。以下为插件接入示例。

```python
from doridata import ProviderRegistry, read

providers = ProviderRegistry.builtin()
providers.enable_plugin("example_directory")
result = read("cn.directory.members", source="example_directory",
              start="2026-01-05", end="2026-01-05", registry=providers)
```

路由及归档可用 `DataQuery(Query.directory("CN", day), dataset)`。只提供当前目录的来源以实际取得快照的日期为准，查询历史时需有对应观察日的原件。

## 查询利率

利率按发布方的观察日期查询。安装并启用相应插件后，可以像读取其他数据集一样单源取数。下面的 `example_rates`、`CURVE.GB` 和字段 `overnight` 是接入示例，实际名称可用 `doridata catalog --plugin 插件名` 查到。

```python
from doridata import ProviderRegistry, read

providers = ProviderRegistry.builtin()
providers.enable_plugin("example_rates")
result = read("gb.rate.daily", source="example_rates", symbol="CURVE.GB",
              start="2024-01-02", end="2024-01-05", fields=("overnight",), registry=providers)
for row in result.rows:
    print(row.session, row.values["overnight"], row.origins["overnight"].unit)
```

同一查询可通过 `doridata read --plugin example_rates --source example_rates --asset rate --symbol CURVE.GB --start 2024-01-02 --end 2024-01-05 --fields overnight` 执行。目录声明每个字段的原始单位和交付单位。百分数单位下，`4.25` 表示 4.25%。零和负数都是有效观测，缺报由空值和字段原因表示。

配置路由或归档时可构造 `DataQuery(Query.rate("CURVE.GB", start, end), "gb.rate.daily")`。默认按来源原值交付。调用 `read(..., include_raw=True)` 可访问插件声明的原始页及解码记录，`RunArchive.reparse_product` 可从保存的原件离线复算。公共包提供查询协议，实际序列、期限和来源由安装的提供方声明。
