"""Eligibility of a backup reserved for primary-source unavailability."""

from dataclasses import dataclass


@dataclass
class FallbackState:
    primary_quarantined: bool = False
    primary_unavailable: bool = False
    had_conflict: bool = False

    def observe(self, status: str, *, primary: bool) -> None:
        if status in {"invalid", "conflict"}:
            self.had_conflict = True
        if primary:
            self.primary_unavailable = status in {
                "incomplete",
                "unavailable",
                "rate_limited",
                "not_entitled",
                "delayed",
                "unsupported",
            }

    @property
    def permits_backup(self) -> bool:
        return self.primary_unavailable and not (self.primary_quarantined or self.had_conflict)
