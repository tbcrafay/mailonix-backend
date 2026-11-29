"""Fusion (score 0-100) aur policy (verdict, action, remediations). WP4 basic.

Score = sirf "ok" Signals ka weighted average x 100:

    score = 100 * sum(w_i * v_i) / sum(w_i)        (i = har ok Signal jiska weight > 0)

- `unavailable` aur `abstained` score se bahar; un ke weights baqi checks par khud baant jate hain
  (renormalise, SRS NFR-8). Is liye check kam ya zyada hon to bhi paimana 0-100 hi rehta hai.
- Koi bhi check "ok" na de (ya sab ka weight 0) to score None aur verdict `unscanned`: "0 = safe" jhoot hota.
- Har check ka hissa (contribution) = 100 * w_i * v_i / sum(w_i). Sab hisson ka jor = score (FR-8.3).
- Deterministic: wohi Signals + wohi config = wohi score (koi random cheez nahi).

Abhi nahi (Sprint 5, WP4 poora): hard overrides (maslan EICAR = seedha critical), seekhe hue weights (S14).
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from mailonix.contracts import (
    Disposition,
    Remediation,
    ScanReason,
    ScanResult,
    Signal,
    SignalStatus,
    Verdict,
)

DEFAULT_WEIGHT_KEY = "default"


class FusionConfigError(ValueError):
    """config/fusion.toml mein ghalti."""


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Thresholds(_Strict):
    medium: float = Field(gt=0, le=100)
    high: float = Field(gt=0, le=100)
    critical: float = Field(gt=0, le=100)

    @model_validator(mode="after")
    def _ordered(self) -> "Thresholds":
        if not (self.medium < self.high < self.critical):
            raise ValueError("thresholds ki tarteeb: medium < high < critical honi chahiye")
        return self


class PolicyRule(_Strict):
    action: Disposition
    remediations: tuple[Remediation, ...] = ()


class FusionConfig(_Strict):
    weights: dict[str, float]
    thresholds: Thresholds
    policy: dict[Verdict, PolicyRule]

    @field_validator("weights")
    @classmethod
    def _weights_ok(cls, v: dict[str, float]) -> dict[str, float]:
        bad = {k: w for k, w in v.items() if w < 0}
        if bad:
            raise ValueError(f"weight manfi nahi ho sakta: {bad}")
        return v

    @field_validator("policy")
    @classmethod
    def _policy_complete(cls, v: dict[Verdict, PolicyRule]) -> dict[Verdict, PolicyRule]:
        missing = set(Verdict) - set(v)
        if missing:
            raise ValueError(f"policy mein yeh verdict nahi: {sorted(m.value for m in missing)}")
        return v

    def weight(self, module: str) -> float:
        return self.weights.get(module, self.weights.get(DEFAULT_WEIGHT_KEY, 1.0))

    @property
    def fingerprint(self) -> str:
        data = json.dumps(self.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(data.encode()).hexdigest()[:12]


def load_fusion_config(path: Path, known_checks: set[str] | frozenset[str]) -> FusionConfig:
    if not path.is_file():
        raise FusionConfigError(f"Fusion ki config file nahi mili: {path} (FUSION_CONFIG dekho)")
    with path.open("rb") as f:
        raw = tomllib.load(f)
    try:
        cfg = FusionConfig.model_validate(raw)
    except ValidationError as exc:
        raise FusionConfigError(f"{path} mein ghalti:\n{exc}") from exc
    unknown = set(cfg.weights) - set(known_checks) - {DEFAULT_WEIGHT_KEY}
    if unknown:
        raise FusionConfigError(f"{path}: [weights] mein anjaan checks: {sorted(unknown)}. Jaiz: {sorted(known_checks)}")
    return cfg


def config_version(checks_fingerprint: str, fusion: FusionConfig) -> str:
    """ScanResult.config_version: kaun se checks/values aur kaun si fusion settings lagin."""
    return f"checks-{checks_fingerprint}.fusion-{fusion.fingerprint}"


def verdict_for(score: float | None, thresholds: Thresholds) -> Verdict:
    if score is None:
        return Verdict.UNSCANNED
    if score >= thresholds.critical:
        return Verdict.CRITICAL
    if score >= thresholds.high:
        return Verdict.HIGH
    if score >= thresholds.medium:
        return Verdict.MEDIUM
    return Verdict.LOW


def score_signals(signals: tuple[Signal, ...], cfg: FusionConfig) -> tuple[float | None, tuple[ScanReason, ...]]:
    scored = [(s, cfg.weight(s.module)) for s in signals if s.status is SignalStatus.OK]
    total_weight = sum(w for _, w in scored)
    if total_weight <= 0:
        return None, ()

    score = 100.0 * sum(w * (s.value or 0.0) for s, w in scored) / total_weight
    reasons = []
    for s, w in scored:
        contribution = 100.0 * w * (s.value or 0.0) / total_weight
        if contribution <= 0:
            continue  # jis check ko kuch nahi mila, woh "wajah" nahi
        first = s.reasons[0] if s.reasons else None
        reasons.append(ScanReason(
            signal=s.module,
            code=first.code if first else "no_reason_given",
            contribution=round(contribution, 2),
            text="; ".join(r.text for r in s.reasons) or f"{s.module} ne shak bataya",
        ))
    reasons.sort(key=lambda r: (-r.contribution, r.signal))
    return round(score, 2), tuple(reasons)


def build_scan_result(
    *,
    email_id: UUID,
    signals: tuple[Signal, ...],
    cfg: FusionConfig,
    checks_fingerprint: str,
    latency_ms: float,
    scanned_at: datetime | None = None,
) -> ScanResult:
    score, reasons = score_signals(signals, cfg)
    verdict = verdict_for(score, cfg.thresholds)
    rule = cfg.policy[verdict]
    return ScanResult(
        email_id=email_id,
        score=score,
        verdict=verdict,
        action=rule.action,
        remediations=rule.remediations,
        reasons=reasons,
        unavailable=tuple(s.module for s in signals if s.status is SignalStatus.UNAVAILABLE),
        abstained=tuple(s.module for s in signals if s.status is SignalStatus.ABSTAINED),
        signals=signals,
        config_version=config_version(checks_fingerprint, cfg),
        scanned_at=scanned_at or datetime.now(timezone.utc),
        latency_ms=max(latency_ms, 0.0),
    )


def unscanned_result(
    *, email_id: UUID, cfg: FusionConfig, checks_fingerprint: str, latency_ms: float, why: str,
) -> ScanResult:
    """Poora scan fail ya time se bahar (FR-8.9). Signals nahi; wajah reasons mein."""
    rule = cfg.policy[Verdict.UNSCANNED]
    return ScanResult(
        email_id=email_id,
        score=None,
        verdict=Verdict.UNSCANNED,
        action=rule.action,
        remediations=rule.remediations,
        reasons=(ScanReason(signal="gateway", code="scan_failed", contribution=0.0, text=why[:300]),),
        config_version=config_version(checks_fingerprint, cfg),
        scanned_at=datetime.now(timezone.utc),
        latency_ms=max(latency_ms, 0.0),
    )

