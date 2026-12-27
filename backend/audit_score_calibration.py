"""Deterministic repository-score calibration, independent of the AI provider."""
from __future__ import annotations

import math
import posixpath
import re
from typing import Any

ENGINE_VERSION = "repository-audit-v2.2.4"
WEIGHTS = {"security": 0.35, "correctness": 0.30, "architecture": 0.20, "readiness": 0.15}


def canonical_finding_key(finding: dict[str, Any]) -> tuple[str, str, str]:
    """Identify supported root causes without conflating different missing symbols."""
    path = posixpath.normpath(str(finding.get("file_path") or finding.get("location") or "").strip().replace("\\", "/")).lower()
    text = str(finding.get("text") or finding.get("title") or "")
    rule = re.sub(r"[^a-z0-9]+", "_", str(finding.get("rule") or "").lower()).strip("_")
    aliases = {"logging_bypassed": "console_bypass", "bypassed_logging": "console_bypass",
               "missing_handler": "missing_export", "unexported_handler": "missing_export",
               "missing_route_handler": "missing_export", "undefined_export": "missing_export",
               "plaintext_session_token": "plaintext_token", "plaintext_token_storage": "plaintext_token"}
    rule = aliases.get(rule, rule)
    if not rule:
        lower = text.lower()
        if re.search(r"export|handler|symbol", lower) and re.search(r"missing|absent|undefined|not\s+(?:being\s+)?export|does(?:n't| not)\s+export|unexported|not defined", lower):
            rule = "missing_export"
        elif re.search(r"console|logg?ing|logger", lower) and re.search(r"bypass|instead|unused|unimported|not\s+(?:used|imported)|direct", lower):
            rule = "console_bypass"
        elif re.search(r"token|api.?key|session", lower) and re.search(r"plaintext|plain text|unhash|raw|without\s+(?:a\s+)?hash", lower):
            rule = "plaintext_token"
    symbol = str(finding.get("symbol") or finding.get("symbol_name") or "").strip()
    cross_file_rules = {"missing_export", "broken_import"}
    if rule in cross_file_rules and not symbol:
        match = re.search(r"\b([A-Za-z_$][\w$]*[A-Z][\w$]*)\b", text)
        if not match:
            match = re.search(r"(?:export|import|handler|symbol)\s+[`'\"]?([A-Za-z_$][\w$]*)", text, re.I)
        symbol = match.group(1) if match else ""
    if rule:
        if rule in cross_file_rules and symbol:
            return (rule, "", symbol.lower())
        return (rule, path, rule)
    fallback = " ".join(text.lower().split()) or str(finding.get("stable_id") or finding.get("findingId") or "").lower()
    return (str(finding.get("category") or "other").lower(), path, fallback)


def calibrate_score(rubric: dict[str, Any], findings: list[dict[str, Any]], *, coverage_complete: bool, security_verified: bool, wiring_verified: bool = False, clean_receipt_floor: bool = False) -> dict[str, Any]:
    """Apply caps and unique-critical penalties before the existing storage bounds."""
    values = {}
    for name in WEIGHTS:
        value = rubric.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"Invalid rubric score: {name}")
        values[name] = min(100.0, max(0.0, float(value)))
    weighted = sum(values[key] * weight for key, weight in WEIGHTS.items())
    if clean_receipt_floor and coverage_complete and not findings:
        weighted = max(85.0, weighted)
    unique: dict[tuple[str, str, str], dict[str, Any]] = {}
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        key = canonical_finding_key(finding)
        if key[2]:
            current = unique.get(key)
            rank = {"critical": 3, "high": 2, "medium": 1, "warning": 1, "low": 0, "optimization": 0}
            if current is None or rank.get(str(finding.get("severityTier") or finding.get("severity_tier") or finding.get("severity") or "").lower(), 0) > rank.get(str(current.get("severityTier") or current.get("severity_tier") or current.get("severity") or "").lower(), 0):
                unique[key] = finding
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
