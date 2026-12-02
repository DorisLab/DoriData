"""Content-addressed source artifacts and offline replay of a complete selection."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .client import Attempt, Client, Observation, Policy, Result, select
from .model import Bar, Query
from .source import Artifact, Capture, EvidenceError
from .tdx import TongdaXin
from .version import __version__

SCHEMA = "doridata.run.v1"


def _encode(value: object) -> bytes:
    def scalar(item):
        if isinstance(item, (date, datetime)):
            return item.isoformat()
        if isinstance(item, Decimal):
            return str(item)
        raise TypeError(f"Unsupported recorded value {type(item).__name__}")

    return json.dumps(
        value, default=scalar, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _artifact(data: dict) -> Artifact:
    return Artifact(**(data | {"observed_at": datetime.fromisoformat(data["observed_at"])}))


def _observation(data: dict) -> Observation:
    attempt = data["attempt"].copy()
    attempt["started_at"] = datetime.fromisoformat(attempt["started_at"])
    attempt["artifacts"] = tuple(_artifact(a) for a in attempt["artifacts"])
    for key in ("missing", "extra"):
        attempt[key] = tuple(date.fromisoformat(d) for d in attempt[key])
    for key in ("first_session", "last_session"):
        if attempt[key] is not None:
            attempt[key] = date.fromisoformat(attempt[key])
    bars = tuple(Bar(**(b | {"session": date.fromisoformat(b["session"])})) for b in data["bars"])
    return Observation(bars, Attempt(**attempt))


def _decision(result: Result) -> dict:
    return {
        "status": result.status,
        "selected": result.selected,
        "bars": [asdict(b) for b in result.bars],
        "differences": [asdict(d) for d in result.differences],
        "attempts": [(a.source, a.origin, a.role, a.status, a.missing, a.extra) for a in result.attempts],
    }


class RunArchive:
    """A caller-owned directory. Keep the returned run ID in the host's job or experiment record."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _path(self, directory: str, digest: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise EvidenceError("Invalid SHA-256 reference")
        return self.root / directory / digest[:2] / digest

    def _read(self, directory: str, digest: str) -> bytes:
        try:
            data = self._path(directory, digest).read_bytes()
        except OSError as exc:
            raise EvidenceError(f"Missing {directory} artifact {digest}") from exc
        if hashlib.sha256(data).hexdigest() != digest:
            raise EvidenceError(f"Modified {directory} artifact {digest}")
        return data

    def _put(self, directory: str, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        target = self._path(directory, digest)
        if target.exists():
            self._read(directory, digest)
            return digest
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
        try:
            with temp:
                temp.write(data)
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name, target)
        finally:
            Path(temp.name).unlink(missing_ok=True)
        return digest

    def record(
        self, client: Client, query: Query, policy: Policy | None = None, *, policy_id: str = ""
    ) -> tuple[Result, str]:
        """Collect a fresh decision and publish its manifest after retaining all source bytes."""
        policy = policy or Policy()
        origins = {
            name: p.origin
            for name, p in client.providers.items()
            if name in (*policy.sources, *policy.references)
        }
        observations = {}
        options = {}

        def keep(receipt: Artifact, data: bytes) -> None:
            if self._put("objects", data) != receipt.sha256:
                raise EvidenceError("Evidence receipt mismatch")
            if client.evidence is not None:
                client.evidence(receipt, data)

        def read(name: str) -> Observation:
            result = client.observe(
                query, name, require_volume=False, capture=Capture(name, query.symbol, keep)
            )
            observations[name] = asdict(result)
            provider = client.providers[name]
            if isinstance(provider, TongdaXin):
                options[name] = {
                    "etf_price_divisor": provider.etf_price_divisor,
                    "etf_volume_unit": provider.etf_volume_unit,
                }
            return result

        result = select(query, policy, origins, read)
        run = {
            "schema": SCHEMA,
            "version": __version__,
            "policy_id": policy_id,
            "query": asdict(query),
            "policy": asdict(policy),
            "origins": origins,
            "observations": observations,
            "options": options,
            "decision": _decision(result),
        }
        return result, self._put("runs", _encode(run))

    def replay(self, run_id: str, *, reparse: bool = False) -> Result:
        """Verify every object and repeat selection. Optionally reparse the original built-in inputs."""
        run = json.loads(self._read("runs", run_id))
        if run.get("schema") != SCHEMA:
            raise EvidenceError("Unsupported recording schema")
        if reparse and run["version"] != __version__:
            raise EvidenceError(f"Raw replay needs DoriData {run['version']}")
        query = Query.daily(**run["query"])
        policy = Policy(**run["policy"])
        observations = {name: _observation(value) for name, value in run["observations"].items()}
        decoders = Client()
        if "tdx" in run["options"]:
            decoders.providers["tdx"] = TongdaXin(**run["options"]["tdx"])
        for name, observed in observations.items():
            attempt = observed.attempt
            inputs = [(a, self._read("objects", a.sha256)) for a in attempt.artifacts]
            if any(
                a.size != len(body) or a.provider != name or a.symbol != query.symbol for a, body in inputs
            ):
                raise EvidenceError("Source identity or size differs from the recording")
            # Transport, quota and permission failures are captured outcomes, not new network requests.
            if reparse and inputs and attempt.status in ("ok", "incomplete", "invalid"):
                if name not in decoders.providers or decoders.providers[name].origin != attempt.origin:
                    raise EvidenceError(f"No built-in offline parser for {name}")
                capture = Capture(name, query.symbol, inputs=inputs)
                parsed = decoders.observe(query, name, require_volume=False, capture=capture)
                capture.finish()
                if (parsed.bars, parsed.attempt.status) != (observed.bars, attempt.status):
                    raise EvidenceError(f"Reparsed observations differ for {name}")
            if reparse and attempt.status == "ok" and not inputs:
                raise EvidenceError(f"No source bytes to reparse for {name}")
        replayed = select(query, policy, run["origins"], observations.__getitem__)
        if _encode(_decision(replayed)) != _encode(run["decision"]):
            raise EvidenceError("Replayed decision differs from the recorded one")
        return replayed
