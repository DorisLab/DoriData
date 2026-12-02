"""Public names retained for callers of the original daily adapters."""

from .providers.eastmoney import Eastmoney
from .providers.sina import Sina
from .providers.tencent import Tencent
from .providers.yahoo import Yahoo
from .quota import CHINA as SHANGHAI

__all__ = ["SHANGHAI", "Eastmoney", "Sina", "Tencent", "Yahoo"]
