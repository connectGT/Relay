"""Tests for Hybrid Privacy Router and PII scrubber."""

from assistant.router import classify_and_route, restore_pii, scrub_pii


def test_pii_scrubbing_and_restoration() -> None:
    raw = "Email alex@example.com or call 415-555-0192 with key sk-abcdef1234567890"
    res = scrub_pii(raw)
    assert "alex@example.com" not in res.scrubbed_text
    assert "415-555-0192" not in res.scrubbed_text
    assert "sk-abcdef1234567890" not in res.scrubbed_text
    assert set(res.pii_types) == {"credential", "email", "phone"}

    restored = restore_pii({"content": res.scrubbed_text}, res.restore_map)
    assert restored == {"content": raw}


def test_privacy_router_decisions() -> None:
    # Sensitive data stays 100% local in auto mode even if complex
    d_sensitive = classify_and_route(
        "Summarize my plan and send email to bob@company.com",
        routing_mode="auto",
        cloud_available=True,
    )
    assert d_sensitive.route == "local"
    assert "email" in d_sensitive.pii_types

    # Complex non-sensitive query routes to cloud when available
    d_complex = classify_and_route(
        "Prioritize my tasks and organize a plan for tomorrow",
        routing_mode="auto",
        cloud_available=True,
    )
    assert d_complex.route == "cloud"

    # Forced cloud mode scrubs PII before sending
    d_forced = classify_and_route(
        "Send report to bob@company.com",
        routing_mode="cloud",
        cloud_available=True,
    )
    assert d_forced.route == "cloud"
    assert "[EMAIL_1]" in d_forced.scrubbed_prompt
    assert d_forced.pii_count == 1
