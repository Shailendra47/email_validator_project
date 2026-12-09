import pytest

from app.validator_core import lookup_domain as REAL_LOOKUP_DOMAIN
from app.parsing import extract_candidates
from app.validator_core import (
    check_address,
    has_valid_syntax,
    sanitize_email,
    summarize,
    validate_batch,
)


@pytest.mark.parametrize("raw, expected", [
    ("  Aarav@Google.com  ", "aarav@google.com"),
    ("<priya@microsoft.com>", "priya@microsoft.com"),
    ("mailto:john@gmail.com", "john@gmail.com"),
    ('"quoted@example.org"', "quoted@example.org"),
    ("trailing@example.org.,", "trailing@example.org"),
    (None, ""),
])
def test_sanitize(raw, expected):
    assert sanitize_email(raw) == expected


@pytest.mark.parametrize("email", [
    "aarav@google.com",
    "first.last+tag@sub.example.co.uk",
    "user_name-1@company.io",
    "x@xn--p1ai.rf",             # punycode TLD
])
def test_valid_syntax(email):
    assert has_valid_syntax(email)


@pytest.mark.parametrize("email", [
    "", "not-an-email.com", "a@b@c.com", "bad@@x.com", "user@", "@domain.com",
    "user@domain", "dot..dot@x.com", ".lead@x.com", "trail.@x.com",
    "user@-bad.com", "user@x.c", "user@example.com-",
    "a" * 65 + "@example.com",
])
def test_invalid_syntax(email):
    assert not has_valid_syntax(email)


def test_extract_candidates_handles_mixed_pasted_text():
    text = (
        "aarav@google.com\n"
        "Priya Patel <priya@microsoft.com>\n"
        "not-an-email.com\n"
        "john@gmail.com, info@freshasaircon.com.au; user@example.org\tx@y.com\n"
        "\n"
        "   \n"
    )
    assert extract_candidates(text) == [
        "aarav@google.com",
        "<priya@microsoft.com>",
        "not-an-email.com",
        "john@gmail.com",
        "info@freshasaircon.com.au",
        "user@example.org",
        "x@y.com",
    ]


def test_extract_candidates_empty_input():
    assert extract_candidates("   \n\n ") == []


def test_validate_batch_reasons_and_dedup():
    entries = [(v, "Pasted text") for v in [
        "aarav@google.com",
        "<priya@microsoft.com>",
        "not-an-email.com",
        "info@freshasaircon.com.au",
        "john@gmail.com",
        "user@nonexist.com",
        "throwaway@mailinator.com",
        "aarav@google.com",            # duplicate
    ]]
    rows = validate_batch(entries, dedup=True)
    by_email = {}
    for r in rows:
        by_email.setdefault(r["email"], []).append(r)

    valid = {r["email"] for r in rows if r["is_valid"]}
    assert valid == {"aarav@google.com", "priya@microsoft.com",
                     "info@freshasaircon.com.au", "john@gmail.com"}

    assert by_email["not-an-email.com"][0]["reason"] == "Invalid format"
    assert by_email["user@nonexist.com"][0]["reason"] == "Domain cannot receive email"
    assert by_email["throwaway@mailinator.com"][0]["reason"] == "Disposable / temporary email"
    dup = by_email["aarav@google.com"][1]
    assert dup["reason"] == "Duplicate (removed)" and not dup["is_valid"]
    assert dup["is_duplicate"] is True
    assert "Duplicate Omitted" in dup["status"]


def test_validate_batch_keeps_duplicates_when_dedup_off():
    rows = validate_batch([("a@google.com", "x"), ("a@google.com", "x")], dedup=False)
    assert all(r["is_valid"] for r in rows)


def test_role_based_inbox_warning_and_exclusion():
    kept = validate_batch([("info@google.com", "x"), ("sam@google.com", "x")], exclude_roles=False)
    assert [r["is_valid"] for r in kept] == [True, True]
    assert kept[0]["reason"] == "Valid - role-based inbox"

    removed = validate_batch([("info@google.com", "x"), ("sam@google.com", "x")], exclude_roles=True)
    assert [r["is_valid"] for r in removed] == [False, True]
    assert removed[0]["reason"] == "Role-based inbox (excluded)"


def test_timeout_is_reported_separately_and_not_valid():
    row = validate_batch([("a@timeout-domain.com", "x")])[0]
    assert row["reason"] == "Could not verify (DNS problem)"
    assert row["is_valid"] is False


def test_free_email_flag():
    assert check_address("someone@gmail.com").is_free is True
    assert check_address("someone@google.com").is_free is False


def test_summarize_counts():
    rows = validate_batch([
        ("a@google.com", "x"), ("bad", "x"), ("a@google.com", "x"), ("b@gmail.com", "x"),
    ])
    s = summarize(rows)
    assert s["total"] == 4
    assert s["valid"] == 2          # a@google.com (first) and b@gmail.com
    assert s["invalid"] == 2
    assert s["duplicates"] == 1
    assert s["free_email"] == 1
    assert s["reasons"]["Invalid format"] == 1


def test_lookup_results_are_cached(monkeypatch):
    from app import validator_core as core

    calls = []

    def counting_query(domain):
        calls.append(domain)
        return "Valid (Other MX)"

    monkeypatch.setattr(core, "_query_domain", counting_query)
    monkeypatch.setattr(core, "lookup_domain", REAL_LOOKUP_DOMAIN)
    core._cache.clear()
    REAL_LOOKUP_DOMAIN("cache-test.com")
    REAL_LOOKUP_DOMAIN("cache-test.com")
    assert calls == ["cache-test.com"]


def test_idn_domain_is_normalized_to_punycode():
    cleaned = sanitize_email("  User@München.de ")
    assert cleaned == "user@xn--mnchen-3ya.de"
    assert has_valid_syntax(cleaned)


def test_disposable_subdomain_is_rejected():
    res = check_address("temp@sub.mailinator.com")
    assert not res.is_valid
    assert res.reason == "Disposable / temporary email"


def test_role_based_with_plus_tag():
    kept = check_address("info+billing@google.com", exclude_roles=False)
    assert kept.is_valid and kept.reason == "Valid - role-based inbox"
    excluded = check_address("info+billing@google.com", exclude_roles=True)
    assert not excluded.is_valid and excluded.reason == "Role-based inbox (excluded)"


def test_reserved_tld_is_rejected():
    res = check_address("admin@internal.local")
    assert not res.is_valid
    assert res.reason == "Domain cannot receive email"


def test_common_domain_typo_is_flagged():
    res = check_address("alex@gmial.com")
    assert not res.is_valid
    assert res.reason == "Possible domain typo (did you mean gmail.com?)"


def test_bogus_mx_host_is_rejected(monkeypatch):
    from app import validator_core as core

    class FakeMX:
        preference = 10
        exchange = "localhost."

    monkeypatch.setattr(core._resolver, "resolve", lambda domain, rtype: [FakeMX()])
    assert core._query_domain("badmx.example") == "Invalid (Unroutable MX host)"
