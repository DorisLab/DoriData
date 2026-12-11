"""北交所存量股票分批换码。映射只在请求北交所证券时载入。"""

import csv
from datetime import date
from functools import cache
from importlib.resources import files

CODE_SWITCH = date(2025, 10, 9)
MAPPING_SOURCE = "https://www.bse.cn/service/code_mapping.html"

# 北交所试点名单及启用日期见 docs/sources.md。统一按新代码识别试点，兼容两种输入。
_PILOT_SWITCH = date(2025, 5, 6)
_PILOT_SYMBOLS = frozenset(
    ("920819.BJ", "920799.BJ", "920445.BJ", "920489.BJ", "920167.BJ", "920682.BJ")
)


@cache
def _maps():
    with files("doridata").joinpath("bse_codes.csv").open(encoding="utf-8") as stream:
        old_to_new = {r["old"] + ".BJ": r["new"] + ".BJ" for r in csv.DictReader(stream)}
    return old_to_new, {new: old for old, new in old_to_new.items()}


def canonical_bj_symbol(symbol: str) -> str:
    """跨换码日的账户标识；未参加此次换码的证券原样返回。"""
    return _maps()[0].get(symbol, symbol) if symbol.endswith(".BJ") else symbol


def bj_trading_symbol(symbol: str, session: date) -> str:
    """按该证券实际启用新代码的日期返回交易代码。"""
    if not symbol.endswith(".BJ"):
        return symbol
    canonical = canonical_bj_symbol(symbol)
    switch = _PILOT_SWITCH if canonical in _PILOT_SYMBOLS else CODE_SWITCH
    if session < switch:
        return _maps()[1].get(canonical, canonical)
    return canonical
