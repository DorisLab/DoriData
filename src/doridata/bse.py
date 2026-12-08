"""北交所 2025-10-09 存量股票换码。映射只在请求北交所证券时载入。"""

import csv
from datetime import date
from functools import cache
from importlib.resources import files

CODE_SWITCH = date(2025, 10, 9)
MAPPING_SOURCE = "https://www.bse.cn/service/code_mapping.html"


@cache
def _maps():
    with files("doridata").joinpath("bse_codes.csv").open(encoding="utf-8") as stream:
        old_to_new = {r["old"] + ".BJ": r["new"] + ".BJ" for r in csv.DictReader(stream)}
    return old_to_new, {new: old for old, new in old_to_new.items()}


def canonical_bj_symbol(symbol: str) -> str:
    """跨换码日的账户标识；未参加此次换码的证券原样返回。"""
    return _maps()[0].get(symbol, symbol) if symbol.endswith(".BJ") else symbol


def bj_trading_symbol(symbol: str, session: date) -> str:
    canonical = canonical_bj_symbol(symbol)
    if canonical.endswith(".BJ") and session < CODE_SWITCH:
        return _maps()[1].get(canonical, canonical)
    return canonical
