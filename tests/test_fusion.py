"""Fusion + policy (WP4 basic): score ka hisaab, renormalise, verdict, action, config ki ghaltiyan."""

from pathlib import Path
from uuid import uuid4

import pytest

from mailonix.contracts import Disposition, Reason, Remediation, Signal, SignalStatus, Verdict
from mailonix.gateway.fusion import (
    FusionConfigError,
    build_scan_result,
    load_fusion_config,
    score_signals,
    verdict_for,
)

REPO_FUSION = Path("config/fusion.toml")
KNOWN = {"header_auth", "threat_intel", "links", "attachments", "behaviour", "intent", "broken_check", "slow_check"}


@pytest.fixture
def cfg():
    return load_fusion_config(REPO_FUSION, KNOWN)


def ok(module, value, code="x", text="t"):
    return Signal(module=module, status=SignalStatus.OK, value=value, reasons=(Reason(code=code, text=text),))


def off(module, status=SignalStatus.ABSTAINED):
    return Signal(module=module, status=status)


# ---- score ----

def test_single_ok_signal_score(cfg):
    score, reasons = score_signals((ok("header_auth", 0.6), off("links"), off("intent")), cfg)
    assert score == 60.0
    assert [(r.signal, r.contribution) for r in reasons] == [("header_auth", 60.0)]


def test_unavailable_and_abstained_are_renormalised(cfg):
    sigs = (ok("header_auth", 0.6), ok("links", 0.0), off("intent", SignalStatus.UNAVAILABLE), off("behaviour"))
    score, reasons = score_signals(sigs, cfg)
    assert score == 30.0                     # (0.6 + 0.0) / 2, unavailable/abstained bahar
    assert [r.signal for r in reasons] == ["header_auth"]   # 0 wala "wajah" nahi


def test_contributions_sum_to_score_and_sorted(cfg):
    sigs = (ok("header_auth", 0.6), ok("links", 0.9), ok("intent", 0.3))
    score, reasons = score_signals(sigs, cfg)
    assert score == 60.0
    assert [r.signal for r in reasons] == ["links", "header_auth", "intent"]
    assert sum(r.contribution for r in reasons) == pytest.approx(score)


def test_weights_change_the_score(tmp_path):
    text = REPO_FUSION.read_text().replace("header_auth  = 1.0", "header_auth  = 3.0")
    path = tmp_path / "fusion.toml"
    path.write_text(text)
    c = load_fusion_config(path, KNOWN)
    score, _ = score_signals((ok("header_auth", 1.0), ok("links", 0.0)), c)
    assert score == 75.0                     # 3*1 / (3+1)


def test_no_ok_signal_means_unscanned(cfg):
    score, reasons = score_signals((off("header_auth"), off("links", SignalStatus.UNAVAILABLE)), cfg)
    assert score is None and reasons == ()


def test_deterministic(cfg):
    sigs = (ok("header_auth", 0.6), ok("links", 0.35))
    assert score_signals(sigs, cfg) == score_signals(sigs, cfg)


# ---- verdict + policy ----

@pytest.mark.parametrize("score,verdict", [
    (0, Verdict.LOW), (29.99, Verdict.LOW), (30, Verdict.MEDIUM), (59.9, Verdict.MEDIUM),
    (60, Verdict.HIGH), (79.9, Verdict.HIGH), (80, Verdict.CRITICAL), (100, Verdict.CRITICAL),
    (None, Verdict.UNSCANNED),
])
def test_verdict_thresholds(cfg, score, verdict):
    assert verdict_for(score, cfg.thresholds) is verdict


def test_policy_table(cfg):
    assert cfg.policy[Verdict.LOW].action is Disposition.DELIVER and cfg.policy[Verdict.LOW].remediations == ()
    assert cfg.policy[Verdict.MEDIUM].remediations == (Remediation.BANNER,)
    assert cfg.policy[Verdict.HIGH].remediations == (Remediation.BANNER, Remediation.STRIP_LINKS)
    assert cfg.policy[Verdict.CRITICAL].action is Disposition.QUARANTINE
    assert cfg.policy[Verdict.UNSCANNED].remediations == (Remediation.UNSCANNED_BANNER,)


def test_build_scan_result(cfg):
    eid = uuid4()
    sigs = (ok("header_auth", 0.6, code="reply_to_mismatch"), off("links"), off("intent", SignalStatus.UNAVAILABLE))
    r = build_scan_result(email_id=eid, signals=sigs, cfg=cfg, checks_fingerprint="abc", latency_ms=12.5)
    assert (r.email_id, r.score, r.verdict, r.action) == (eid, 60.0, Verdict.HIGH, Disposition.DELIVER)
    assert r.remediations == (Remediation.BANNER, Remediation.STRIP_LINKS)
    assert r.unavailable == ("intent",) and r.abstained == ("links",)
    assert r.reasons[0].code == "reply_to_mismatch" and r.signals == sigs
    assert r.config_version.startswith("checks-abc.fusion-")


def test_all_abstained_result_is_unscanned(cfg):
    r = build_scan_result(email_id=uuid4(), signals=(off("header_auth"),), cfg=cfg,
                          checks_fingerprint="abc", latency_ms=1)
    assert r.score is None and r.verdict is Verdict.UNSCANNED and r.action is Disposition.DELIVER


def test_fingerprint_changes_with_values(cfg, tmp_path):
    path = tmp_path / "fusion.toml"
    path.write_text(REPO_FUSION.read_text().replace("critical = 80", "critical = 85"))
    assert load_fusion_config(path, KNOWN).fingerprint != cfg.fingerprint


# ---- config ki ghaltiyan: shuru hote hi saaf error ----

@pytest.mark.parametrize("old,new,match", [
    ("medium   = 30", "medium   = 70", "tarteeb"),
    ("header_auth  = 1.0", "header_auht  = 1.0", "anjaan checks"),
    ("header_auth  = 1.0", "header_auth  = -1.0", "manfi"),
    ('action = "quarantine"', 'action = "delete"', "action"),
    ('remediations = ["banner"]', 'remediations = ["popup"]', "remediations"),
    ("[policy.unscanned]", "[policy.unknown]", "policy"),
])
def test_bad_config_rejected(tmp_path, old, new, match):
    text = REPO_FUSION.read_text()
    assert old in text
    path = tmp_path / "fusion.toml"
    path.write_text(text.replace(old, new, 1))
    with pytest.raises(FusionConfigError, match=match):
        load_fusion_config(path, KNOWN)


def test_missing_file(tmp_path):
    with pytest.raises(FusionConfigError, match="nahi mili"):
        load_fusion_config(tmp_path / "nahi.toml", KNOWN)
