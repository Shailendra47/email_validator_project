"""
Email checks: syntax, disposable domains, role inboxes, DNS (MX / A record), duplicates.

DNS results are cached in memory for an hour. Lookups that time out are not cached,
so they are retried on the next run.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import dns.exception
import dns.resolver

ROLE_PREFIXES = frozenset({
    "info", "admin", "support", "sales", "contact", "office", "billing", "noreply",
    "no-reply", "donotreply", "do-not-reply", "hello", "help", "marketing", "team",
    "jobs", "careers", "hr", "press", "media", "inquiries", "enquiries", "service",
    "feedback", "abuse", "postmaster", "webmaster", "hostmaster", "security",
    "privacy", "legal", "compliance", "newsletter", "notifications", "accounts",
    "orders", "returns", "mailer-daemon",
})

DISPOSABLE_DOMAINS = frozenset({
    "mailinator.com", "10minutemail.com", "10minutemail.net", "guerrillamail.com",
    "guerrillamail.org", "guerrillamail.net", "guerrillamail.de", "guerrillamail.biz",
    "guerrillamail.info", "guerrillamailblock.com", "grr.la", "tempmail.com",
    "temp-mail.org", "temp-mail.io", "tempmail.plus", "tempmailo.com", "trashmail.com",
    "trashmail.net", "trashmail.org", "trashmail.me", "sharklasers.com", "yopmail.com",
    "yopmail.fr", "yopmail.net", "dispostable.com", "getairmail.com", "throwawaymail.com",
    "burnermail.io", "fakemailgenerator.com", "fakeinbox.com", "crazymailing.com",
    "tempail.com", "inboxkitten.com", "maildrop.cc", "mailnesia.com", "mintemail.com",
    "mytemp.email", "mohmal.com", "emailondeck.com", "discard.email", "harakirimail.com",
    "spamgourmet.com", "mail.tm", "dropmail.me",
})

_RESERVED_TLDS = frozenset({"invalid", "localhost", "local", "internal", "arpa"})

_DOMAIN_TYPOS = {
    "gmial.com": "gmail.com",
    "gamil.com": "gmail.com",
    "gnail.com": "gmail.com",
    "gmal.com": "gmail.com",
    "gmaill.com": "gmail.com",
    "yaho.com": "yahoo.com",
    "yhoo.com": "yahoo.com",
    "yahooo.com": "yahoo.com",
    "hotmal.com": "hotmail.com",
    "hotmial.com": "hotmail.com",
    "outlok.com": "outlook.com",
    "outllok.com": "outlook.com",
    "iclod.com": "icloud.com",
    "protonmal.com": "protonmail.com",
}

_BOGUS_MX_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})

FREE_EMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "hotmail.com", "outlook.com",
    "live.com", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com", "protonmail.com",
    "proton.me", "zoho.com", "mail.com", "gmx.com",
})

# Practical RFC 5322 subset, applied to lowercased input.
_LOCAL = r"[a-z0-9_+\-]+(?:\.[a-z0-9_+\-]+)*"
_DOMAIN = r"(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9\-]{0,61}[a-z0-9]"
_EMAIL_RE = re.compile(rf"{_LOCAL}@{_DOMAIN}")
_WRAPPERS = re.compile(r"""^[<"'(\[]+|[>"')\]]+$""")

# ---------------------------------------------------------------- DNS resolver
_resolver = dns.resolver.Resolver(configure=True)
_custom_dns = os.getenv("DNS_SERVERS", "")
if _custom_dns.strip():
    _resolver.nameservers = [s.strip() for s in _custom_dns.split(",") if s.strip()]
else:
    # Prefer ultra-fast Anycast resolvers (Cloudflare, Google) to prevent slow local/ISP timeouts
    try:
        _resolver.nameservers = ["1.1.1.1", "8.8.8.8", "1.0.0.1", "8.8.4.4"]
    except Exception:
        pass
_resolver.timeout = float(os.getenv("DNS_TIMEOUT", "1.5"))
_resolver.lifetime = float(os.getenv("DNS_LIFETIME", "2.5"))

CACHE_TTL_SECONDS = 3600
# Pre-seed cache with common major domains to eliminate network lookups
_POPULAR_DOMAINS = {
    "gmail.com": "Valid (Google Workspace)",
    "googlemail.com": "Valid (Google Workspace)",
    "google.com": "Valid (Google Workspace)",
    "microsoft.com": "Valid (Microsoft 365)",
    "outlook.com": "Valid (Microsoft 365)",
    "hotmail.com": "Valid (Microsoft 365)",
    "live.com": "Valid (Microsoft 365)",
    "msn.com": "Valid (Microsoft 365)",
    "apple.com": "Valid (Other MX)",
    "icloud.com": "Valid (Other MX)",
    "me.com": "Valid (Other MX)",
    "mac.com": "Valid (Other MX)",
    "yahoo.com": "Valid (Other MX)",
    "ymail.com": "Valid (Other MX)",
    "aol.com": "Valid (Other MX)",
    "zoho.com": "Valid (Other MX)",
    "protonmail.com": "Valid (Other MX)",
    "proton.me": "Valid (Other MX)",
}
_cache: dict[str, tuple[str, float]] = {
    domain: (status, float("inf")) for domain, status in _POPULAR_DOMAINS.items()
}
_cache_lock = threading.Lock()


def sanitize_email(raw) -> str:
    """Trims spaces, removes wrapping <> () quotes, mailto: prefix, trailing punctuation, and normalizes IDN domains."""
    if raw is None:
        return ""
    value = str(raw).strip().lower()
    if value.startswith("mailto:"):
        value = value[len("mailto:"):]
    value = _WRAPPERS.sub("", value).strip()
    value = re.sub(r"[.,;:]+$", "", value)
    if "@" in value:
        local, sep, domain = value.partition("@")
        if domain and not domain.isascii():
            try:
                domain = domain.encode("idna").decode("ascii")
                value = f"{local}{sep}{domain}"
            except UnicodeError:
                pass
    return value


def has_valid_syntax(email: str) -> bool:
    if not email or len(email) > 254 or email.count("@") != 1:
        return False
    local, _, _ = email.partition("@")
    if len(local) > 64:
        return False
    return _EMAIL_RE.fullmatch(email) is not None


def _is_disposable(domain: str) -> bool:
    """Matches exact disposable domains and any of their subdomains."""
    parts = domain.split(".")
    for i in range(len(parts) - 1):
        if ".".join(parts[i:]) in DISPOSABLE_DOMAINS:
            return True
    return False


def _has_reserved_tld(domain: str) -> bool:
    return domain.rsplit(".", 1)[-1] in _RESERVED_TLDS
def _provider(mx_host: str) -> str:
    if "google" in mx_host or "gmail" in mx_host:
        return "Google Workspace"
    if "outlook" in mx_host or "office365" in mx_host:
        return "Microsoft 365"
    return "Other MX"


def _query_domain(domain: str) -> str:
    if _has_reserved_tld(domain):
        return "Invalid (Reserved non-routable domain)"
    try:
        answers = _resolver.resolve(domain, "MX")
        primary = sorted(answers, key=lambda r: r.preference)[0]
        host = str(primary.exchange).rstrip(".").lower()
        if not host:  # Null MX (RFC 7505): the domain says it accepts no mail
            return "Invalid (Null MX - no mail accepted)"
        if host in _BOGUS_MX_HOSTS or "." not in host:
            return "Invalid (Unroutable MX host)"
        return f"Valid ({_provider(host)})"
    except dns.resolver.NXDOMAIN:
        return "Invalid (Domain does not exist)"
    except dns.resolver.NoAnswer:
        pass  # no MX record: mail delivery falls back to A / AAAA record (RFC 5321)
    except dns.resolver.NoNameservers:
        return "Unknown (DNS server error)"
    except dns.exception.DNSException:
        return "Unknown (DNS timeout)"

    for rtype in ("A", "AAAA"):
        try:
            _resolver.resolve(domain, rtype)
            return f"Valid ({rtype} record fallback)"
        except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
            continue
        except dns.exception.DNSException:
            return "Unknown (DNS timeout)"
    return "Invalid (No mail server)"


def lookup_domain(domain: str) -> str:
    """Returns 'Valid (...)', 'Invalid (...)' or 'Unknown (...)' for a domain. Cached."""
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(domain)
        if hit and hit[1] > now:
            return hit[0]
    status = _query_domain(domain)
    if not status.startswith("Unknown"):
        with _cache_lock:
            _cache[domain] = (status, now + CACHE_TTL_SECONDS)
    return status


@dataclass(frozen=True)
class EmailCheck:
    status: str       # verification status shown in exports
    is_valid: bool
    is_free: bool     # consumer webmail (gmail, outlook, ...)
    reason: str       # plain-English reason


EMPTY_CHECK = EmailCheck("Invalid (Empty)", False, False, "Invalid format")


def _domain_reason(status: str) -> str:
    if status.startswith("Unknown"):
        return "Could not verify (DNS problem)"
    return "Domain cannot receive email"


def check_address(email: str, exclude_roles: bool = False,
                  domain_status: dict[str, str] | None = None) -> EmailCheck:
    if not email:
        return EMPTY_CHECK
    if not has_valid_syntax(email):
        return EmailCheck("Invalid (Bad Syntax)", False, False, "Invalid format")

    local, _, domain = email.partition("@")
    is_free = domain in FREE_EMAIL_DOMAINS
    if _is_disposable(domain):
        return EmailCheck("Invalid (Disposable Domain)", False, is_free,
                          "Disposable / temporary email")
    if _has_reserved_tld(domain):
        return EmailCheck("Invalid (Reserved Domain)", False, is_free,
                          "Domain cannot receive email")
    if domain in _DOMAIN_TYPOS:
        suggestion = _DOMAIN_TYPOS[domain]
        return EmailCheck(f"Invalid (Typo - did you mean {suggestion}?)", False, is_free,
                          f"Possible domain typo (did you mean {suggestion}?)")

    if domain_status is not None and domain in domain_status:
        mx = domain_status[domain]
    else:
        mx = lookup_domain(domain)
    if not mx.startswith("Valid"):
        return EmailCheck(mx, False, is_free, _domain_reason(mx))

    base_local = local.split("+", 1)[0]
    if base_local in ROLE_PREFIXES:
        if exclude_roles:
            return EmailCheck(f"{mx} - Role-Based Excluded", False, is_free,
                              "Role-based inbox (excluded)")
        return EmailCheck(f"{mx} - Role-Based Warning", True, is_free, "Valid - role-based inbox")
    return EmailCheck(mx, True, is_free, "Valid")


def validate_batch(entries: list[tuple[str, str]], *, dedup: bool = True,
                   exclude_roles: bool = False, workers: int = 30) -> list[dict]:
    """
    Validates (raw_value, source_name) pairs.
    Each domain is looked up once, in parallel, then every address is checked.
    """
    cleaned = [sanitize_email(raw) for raw, _ in entries]

    dup_flags: list[bool] = []
    seen: set[str] = set()
    for email in cleaned:
        if email and email in seen:
            dup_flags.append(True)
        else:
            dup_flags.append(False)
            if email:
                seen.add(email)

    unique = list(dict.fromkeys(e for e in cleaned if e))
    domains = list(dict.fromkeys(
        e.partition("@")[2]
        for e in unique
        if has_valid_syntax(e)
        and not _is_disposable(e.partition("@")[2])
        and not _has_reserved_tld(e.partition("@")[2])
        and e.partition("@")[2] not in _DOMAIN_TYPOS
    ))
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 50))) as pool:
        domain_status = dict(zip(domains, pool.map(lookup_domain, domains)))

    checks = {e: check_address(e, exclude_roles, domain_status) for e in unique}

    rows: list[dict] = []
    for (raw, source), email, is_dup in zip(entries, cleaned, dup_flags):
        check = checks[email] if email else EMPTY_CHECK
        is_valid, status, reason = check.is_valid, check.status, check.reason
        if dedup and is_dup:
            status = f"{status} - Duplicate Omitted"
            if is_valid:
                is_valid = False
                reason = "Duplicate (removed)"
        rows.append({
            "source": source,
            "original": raw,
            "email": email,
            "status": status,
            "reason": reason,
            "is_valid": is_valid,
            "is_duplicate": is_dup,
            "is_free_email": check.is_free,
        })
    return rows


def summarize(rows: list[dict]) -> dict:
    total = len(rows)
    valid = sum(1 for r in rows if r["is_valid"])
    reasons = Counter(r["reason"] for r in rows)
    return {
        "total": total,
        "valid": valid,
        "invalid": total - valid,
        "duplicates": sum(1 for r in rows if r["is_duplicate"]),
        "free_email": sum(1 for r in rows if r["is_free_email"]),
        "reasons": dict(reasons.most_common()),
    }
