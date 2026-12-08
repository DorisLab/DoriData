"""DoriData public daily-bar API."""

from .access_observations import ObservationStore
from .archive import RunArchive
from .backtest import SessionFacts, doribt_records
from .backtest_window import load_daily_window
from .bse import bj_trading_symbol, canonical_bj_symbol
from .catalog import Capability, capabilities
from .client import Attempt, Client, Difference, Observation, Policy, Result
from .config.control import ConfigStore, RevisionConflict
from .config.profile import ConfigIssue, Configuration, ConfigurationError, Profile
from .contracts.provider import FieldSpec, Product, ProviderDefinition
from .contracts.records import DataQuery, DataResult, Fact, FieldOrigin
from .direct import NativePage, ReadResult, read
from .journal import FactJournal
from .model import Bar, Query, SourceError
from .provider_catalog import provider_catalog
from .providers.registry import ProviderRegistry
from .quota import Budget, RateLimiter
from .runtime import ConfiguredClient
from .sdk import QMT, AKShare, BaoStock
from .selection import FallbackState
from .shared_quota import SQLiteRateLimiter
from .source import Artifact, Capture, EvidenceError, Provider
from .tdx import TongdaXin
from .tushare import Tushare, TushareAccount, parse_tushare_daily
from .version import __version__
from .web import Eastmoney, Sina, Tencent, Yahoo

__all__ = [
    "QMT",
    "AKShare",
    "Artifact",
    "Attempt",
    "BaoStock",
    "Bar",
    "Budget",
    "Capability",
    "Capture",
    "Client",
    "ConfigIssue",
    "ConfigStore",
    "Configuration",
    "ConfigurationError",
    "ConfiguredClient",
    "DataQuery",
    "DataResult",
    "Difference",
    "Eastmoney",
    "EvidenceError",
    "Fact",
    "FactJournal",
    "FallbackState",
    "FieldOrigin",
    "FieldSpec",
    "NativePage",
    "Observation",
    "ObservationStore",
    "Policy",
    "Product",
    "Profile",
    "Provider",
    "ProviderDefinition",
    "ProviderRegistry",
    "Query",
    "RateLimiter",
    "ReadResult",
    "Result",
    "RevisionConflict",
    "RunArchive",
    "SQLiteRateLimiter",
    "SessionFacts",
    "Sina",
    "SourceError",
    "Tencent",
    "TongdaXin",
    "Tushare",
    "TushareAccount",
    "Yahoo",
    "__version__",
    "bj_trading_symbol",
    "canonical_bj_symbol",
    "capabilities",
    "doribt_records",
    "load_daily_window",
    "parse_tushare_daily",
    "provider_catalog",
    "read",
]
