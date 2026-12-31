"""Domain ki tasdeeq (B5, D3): company sabit kare ke domain usi ka hai, DNS mein TXT record laga kar.

    acme.com  TXT  "mailonix-verify=7f3a..."

Token = HMAC-SHA256(ENCRYPTION_KEY, "<org_id>:<domain>"), pehle 32 harf. DB mein rakhna nahi padta: har dafa
wahi banta hai. Chabi badli to token badal jayega (dobara TXT lagana hoga).

Live mode (SMTP_MODE=live) sirf tasdeeq shuda domains ki email leta hai (B4). Rehearsal mein `.test` domains ka DNS
nahi hota, wahan `tenants.py --verified` haath se.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from collections.abc import Callable
from uuid import UUID

from mailonix.config import Settings

log = logging.getLogger("mailonix.domains")

TxtLookup = Callable[[str], list[str]]     # domain -> us ke saare TXT records (text)


class DnsLookupError(Exception):
    """DNS se jawab hi nahi mila (timeout, server band). "Record nahi hai" is mein shamil nahi."""


def verification_token(key: str, org_id: UUID, domain: str) -> str:
    if not key:
        raise ValueError("ENCRYPTION_KEY khaali hai: token us ke baghair nahi banta")
    return hmac.new(key.encode(), f"{org_id}:{domain.lower()}".encode(), hashlib.sha256).hexdigest()[:32]


def dns_txt_lookup(settings: Settings) -> TxtLookup:
    """dnspython wala asli lookup."""
    import dns.exception
    import dns.resolver

    servers = [s.strip() for s in settings.dns_nameservers.split(",") if s.strip()]
    resolver = dns.resolver.Resolver(configure=not servers)
    if servers:
        resolver.nameservers = servers
    resolver.lifetime = settings.dns_timeout_seconds

    def lookup(domain: str) -> list[str]:
        try:
            answer = resolver.resolve(domain, "TXT")
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return []
        except dns.exception.DNSException as exc:
            raise DnsLookupError(f"{type(exc).__name__}: {exc}") from exc
        return [b"".join(r.strings).decode("utf-8", errors="replace") for r in answer]

    return lookup


class DomainVerifier:
    def __init__(self, settings: Settings, lookup: TxtLookup | None = None) -> None:
        self.settings = settings
        self._lookup = lookup

    def expected(self, org_id: UUID, domain: str) -> str:
        """Woh TXT value jo company ko DNS mein lagani hai."""
        return f"{self.settings.domain_verify_prefix}={verification_token(self.settings.encryption_key, org_id, domain)}"

    def check(self, org_id: UUID, domain: str) -> bool:
        want = self.expected(org_id, domain)
        lookup = self._lookup or dns_txt_lookup(self.settings)
        found = [v.strip().strip('"') for v in lookup(domain)]
        ok = want in found
        log.info("domain %s ki tasdeeq: %s (%d TXT records)", domain, "mil gaya" if ok else "nahi mila", len(found))
        return ok
