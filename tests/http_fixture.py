"""Exercise actual HTTPX request construction, retries, capture and parsing without egress."""

from functools import wraps
from unittest.mock import Mock, patch

import httpx

from doridata.transport.http import HttpTransport


def mock_http_requests(test):
    @wraps(test)
    def run(case):
        handler = Mock()
        original = HttpTransport.__init__
        adapter = httpx.MockTransport(handler)

        def initialize(instance, **options):
            original(instance, **({"transport": adapter, "async_transport": adapter} | options))

        with patch.object(HttpTransport, "__init__", initialize):
            return test(case, handler)

    return run
