import pytest

from app import validator_core

# Domains treated as receiving mail in tests. Anything with 'nonexist' is a dead domain.
GOOD_DOMAINS = {
    "google.com", "microsoft.com", "gmail.com", "freshasaircon.com.au",
    "example.org", "example.com", "outlook.com", "company.io",
}


def fake_lookup(domain: str) -> str:
    if domain == "timeout-domain.com":
        return "Unknown (DNS timeout)"
    if domain in GOOD_DOMAINS:
        return "Valid (Other MX)"
    return "Invalid (Domain does not exist)"


@pytest.fixture(autouse=True)
def no_real_dns(monkeypatch):
    """Every test uses the stub, so no test touches the network."""
    monkeypatch.setattr(validator_core, "lookup_domain", fake_lookup)
    validator_core._cache.clear()
    yield
