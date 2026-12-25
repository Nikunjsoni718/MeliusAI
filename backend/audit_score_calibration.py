"""Deterministic repository-score calibration, independent of the AI provider."""
from __future__ import annotations

import math
from typing import Any

ENGINE_VERSION = "repository-audit-v2"
WEIGHTS = {"security": 0.35, "correctness": 0.30, "architecture": 0.20, "readiness": 0.15}


def calibrate_score(rubric: dict[str, Any], findings: list[dict[str, Any]], *, coverage_complete: bool, security_verified: bool, wiring_verified: bool = False) -> dict[str, Any]:
    """Apply caps and unique-critical penalties before the existing storage bounds."""
    values = {}
    for name in WEIGHTS:
        value = rubric.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"Invalid rubric score: {name}")
        values[name] = min(100.0, max(0.0, float(value)))
    weighted = sum(values[key] * weight for key, weight in WEIGHTS.items())
    unique: dict[str, dict[str, Any]] = {}
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        path = str(finding.get("file_path") or finding.get("location") or "").strip().lower()
        rule = str(finding.get("rule") or "").strip().lower()
        text = " ".join(str(finding.get("text") or finding.get("title") or "").lower().split())
        if path and rule:
            key = f"{path}|{rule}"
        elif text:
            key = f"{path}|{text}"
        else:
            key = str(finding.get("stable_id") or finding.get("findingId") or "").strip()
        if key.strip("|"):
            unique.setdefault(key, finding)
    cap = 100
    critical = 0
    for finding in unique.values():
        tier = str(finding.get("severityTier") or finding.get("severity_tier") or finding.get("severity") or "").lower()
        tier = {"warning": "medium", "optimization": "low"}.get(tier, tier)
        category = str(finding.get("category") or "").lower()
        if tier == "critical":
            critical += 1
            cap = min(cap, 55 if category in {"boot", "wiring", "runtime"} else 68)
        elif tier == "high":
            cap = min(cap, 82)
        elif tier == "medium":
            cap = min(cap, 92)
    if not coverage_complete or not security_verified or not wiring_verified:
        cap = min(cap, 92)
    internal = max(0, min(100, math.floor(min(weighted, cap) - max(0, critical - 1) * 6 + 0.5)))
    return {"internal_score": internal, "score": max(15, min(98, internal)), "cap": cap,
            "cap_triggered": cap if weighted > cap else None,
            "critical_count": critical, "engine_version": ENGINE_VERSION}
