"""Hybrid Privacy & Complexity Router with deterministic PII scrubbing."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


_PII_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "credential",
        re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|AIza[A-Za-z0-9_-]{20,})\b"),
        "CREDENTIAL",
    ),
    (
        "email",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "EMAIL",
    ),
    (
        "ssn",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        "SSN",
    ),
    (
        "card",
        re.compile(r"\b(?:\d[ -]*?){13,16}\b"),
        "CARD",
    ),
    (
        "phone",
        re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]?\d{3}[\s.-]?\d{4}(?!\w)"),
        "PHONE",
    ),
)

_SENSITIVE_KEYWORDS = (
    "password",
    "passcode",
    "secret",
    "salary",
    "bank",
    "medical",
    "diagnosis",
    "private",
    "pin code",
    "credit card",
    "ssn",
    "aadhaar",
    "pan card",
)

_COMPLEX_VERBS = (
    "plan",
    "prioritize",
    "organize",
    "summarize",
    "compare",
    "analyze",
    "schedule",
    "triage",
    "recommend",
    "why",
    "how should",
)


@dataclass(slots=True)
class ScrubResult:
    scrubbed_text: str
    restore_map: dict[str, str] = field(default_factory=dict)
    pii_types: list[str] = field(default_factory=list)
    redactions: list[dict[str, str]] = field(default_factory=list)


def _mask_sample(pii_kind: str, raw: str) -> str:
    if pii_kind == "email" and "@" in raw:
        local, domain = raw.split("@", 1)
        head = local[:2] if len(local) >= 2 else local[:1]
        return f"{head}***@{domain}"
    if pii_kind == "phone":
        digits = "".join(c for c in raw if c.isdigit())
        return f"***-***-{digits[-4:]}" if len(digits) >= 4 else "***"
    if len(raw) <= 6:
        return "***"
    return f"{raw[:3]}...{raw[-2:]}"


@dataclass(slots=True)
class RouteDecision:
    route: str  # "local" | "cloud"
    reason: str
    complexity: str  # "simple" | "complex"
    scrubbed_prompt: str
    restore_map: dict[str, str]
    pii_types: list[str]
    pii_count: int


def scrub_pii(text: str) -> ScrubResult:
    """Replace sensitive PII patterns with reversible placeholders."""
    scrubbed = text
    restore_map: dict[str, str] = {}
    pii_types: list[str] = []
    redactions: list[dict[str, str]] = []
    counters: dict[str, int] = {}

    for pii_kind, pattern, token_prefix in _PII_PATTERNS:
        def _replace(match: re.Match[str], kind: str = pii_kind, prefix: str = token_prefix) -> str:
            raw_val = match.group(0)
            counters[prefix] = counters.get(prefix, 0) + 1
            placeholder = f"[{prefix}_{counters[prefix]}]"
            restore_map[placeholder] = raw_val
            redactions.append(
                {
                    "type": kind,
                    "placeholder": placeholder,
                    "masked": _mask_sample(kind, raw_val),
                }
            )
            if kind not in pii_types:
                pii_types.append(kind)
            return placeholder

        scrubbed = pattern.sub(_replace, scrubbed)

    return ScrubResult(
        scrubbed_text=scrubbed,
        restore_map=restore_map,
        pii_types=pii_types,
        redactions=redactions,
    )


def restore_pii(value: object, restore_map: dict[str, str]) -> object:
    """Recursively restore placeholders back into local tool arguments or display text."""
    if not restore_map:
        return value
    if isinstance(value, str):
        out = value
        for placeholder, original in restore_map.items():
            out = out.replace(placeholder, original)
        return out
    if isinstance(value, list):
        return [restore_pii(item, restore_map) for item in value]
    if isinstance(value, dict):
        return {k: restore_pii(v, restore_map) for k, v in value.items()}
    return value


def classify_and_route(
    prompt: str,
    routing_mode: str = "auto",
    cloud_available: bool = False,
) -> RouteDecision:
    """Decide whether to run locally (0B external) or via scrubbed cloud LLM."""
    scrub = scrub_pii(prompt)
    lower = prompt.lower()
    has_sensitive_kw = any(kw in lower for kw in _SENSITIVE_KEYWORDS)
    all_pii = list(scrub.pii_types)
    if has_sensitive_kw and "sensitive_topic" not in all_pii:
        all_pii.append("sensitive_topic")

    words = prompt.split()
    multi_clause = " and " in lower or " then " in lower or ";" in prompt
    has_complex_verb = any(v in lower for v in _COMPLEX_VERBS)
    is_complex = len(words) > 14 or multi_clause or has_complex_verb
    complexity = "complex" if is_complex else "simple"

    mode = routing_mode.lower()
    if mode == "local":
        return RouteDecision(
            route="local",
            reason="Local-only privacy mode enforced",
            complexity=complexity,
            scrubbed_prompt=prompt,
            restore_map={},
            pii_types=all_pii,
            pii_count=len(scrub.restore_map),
        )

    if mode == "cloud":
        if not cloud_available:
            return RouteDecision(
                route="local",
                reason="Cloud key not configured; fell back to local execution",
                complexity=complexity,
                scrubbed_prompt=prompt,
                restore_map={},
                pii_types=all_pii,
                pii_count=len(scrub.restore_map),
            )
        reason = (
            f"Cloud mode active ({len(scrub.restore_map)} PII token(s) scrubbed)"
            if scrub.restore_map
            else "Cloud mode active (no PII detected)"
        )
        return RouteDecision(
            route="cloud",
            reason=reason,
            complexity=complexity,
            scrubbed_prompt=scrub.scrubbed_text,
            restore_map=scrub.restore_map,
            pii_types=all_pii,
            pii_count=len(scrub.restore_map),
        )

    # Auto mode: keep sensitive or simple queries local; escalate complex non-sensitive tasks to cloud
    if all_pii:
        return RouteDecision(
            route="local",
            reason=f"Sensitive data detected ({', '.join(all_pii)}); kept 100% local",
            complexity=complexity,
            scrubbed_prompt=prompt,
            restore_map={},
            pii_types=all_pii,
            pii_count=len(scrub.restore_map),
        )

    if is_complex and cloud_available:
        return RouteDecision(
            route="cloud",
            reason="Complex multi-step/analytical prompt routed to cloud (PII scrubbed)",
            complexity=complexity,
            scrubbed_prompt=scrub.scrubbed_text,
            restore_map=scrub.restore_map,
            pii_types=[],
            pii_count=0,
        )

    reason = (
        "Simple single-intent request handled locally"
        if not is_complex
        else "Complex request handled locally (no cloud key configured)"
    )
    return RouteDecision(
        route="local",
        reason=reason,
        complexity=complexity,
        scrubbed_prompt=prompt,
        restore_map={},
        pii_types=[],
        pii_count=0,
    )


def build_privacy_xray(
    prompt: str,
    routing_mode: str = "auto",
    cloud_available: bool = False,
) -> dict[str, object]:
    """Produce a safe visual inspection diff showing local vs cloud-scrubbed payload."""
    scrub = scrub_pii(prompt)
    decision = classify_and_route(prompt, routing_mode=routing_mode, cloud_available=cloud_available)
    return {
        "route": decision.route,
        "reason": decision.reason,
        "complexity": decision.complexity,
        "pii_count": decision.pii_count,
        "pii_types": decision.pii_types,
        "scrubbed_preview": scrub.scrubbed_text[:500],
        "redactions": scrub.redactions,
    }
