"""Companies aur un ke raaste (B4, Tareeqa 2): kaun si email kis company ki, aur scan ke baad kahan jaye.

TenantResolver   recipient ka domain -> company (`org_domains`). Ek email mein kai companies ke recipients ho to
                 tukre: har company ka alag scan aur alag delivery (D2 ka faisla).
                 Anjaan domain: rehearsal mein "default" company (SMTP_DEFAULT_ORG_ID); live mein maana nahi
                 jata (SMTP darwaza RCPT par hi 550 deta hai, open relay se bachao).
RouteBook        company -> wapsi ka raasta (`smtp_routes`); na ho to `.env` wala (DELIVERY / SMTP_RELAY_*).

Dono DB se parhte hain aur `TENANT_CACHE_SECONDS` tak yaad rakhte hain (har email par DB nahi). DB na mile to
purani yaad (ya khaali) se kaam chalta hai aur log mein ERROR: email nahi rukti.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select

from mailonix.addresses import domain_of
from mailonix.config import Settings

from .delivery import SmtpDelivery, make_delivery

log = logging.getLogger("mailonix.tenants")

DomainLoader = Callable[[bool], dict[str, UUID]]          # verified_only -> {domain: org_id}
RouteLoader = Callable[[], dict[UUID, dict]]              # {org_id: {host, port, tls, username, password_enc}}


def load_domains_from_db(verified_only: bool) -> dict[str, UUID]:
    from mailonix.db import OrgDomain, session_scope
    with session_scope() as s:
        q = select(OrgDomain.domain, OrgDomain.org_id)
        if verified_only:
            q = q.where(OrgDomain.verified.is_(True))
        return {d: o for d, o in s.execute(q)}


def load_routes_from_db() -> dict[UUID, dict]:
    from mailonix.db import SmtpRoute, session_scope
    with session_scope() as s:
        return {r.org_id: {"host": r.host, "port": r.port, "tls": r.tls, "username": r.username,
                           "password_enc": r.password_enc}
                for r in s.execute(select(SmtpRoute)).scalars()}


class _Cached:
    def __init__(self, ttl: float, clock: Callable[[], float]) -> None:
        self.ttl, self.clock = ttl, clock
        self._at = float("-inf")
        self._value = None
        self._lock = threading.Lock()

    def get(self, load: Callable[[], object], what: str):
        with self._lock:
            if self.clock() - self._at >= self.ttl:
                try:
                    self._value = load()
                except Exception:
                    log.exception("%s DB se nahi parhe; purani yaad se kaam (%s)", what,
                                  "khaali" if self._value is None else "maujood")
                    if self._value is None:
                        self._value = {}
                self._at = self.clock()
            return self._value


class TenantResolver:
    def __init__(self, settings: Settings, loader: DomainLoader = load_domains_from_db,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.settings, self._loader = settings, loader
        self._cache = _Cached(settings.tenant_cache_seconds, clock)

    @property
    def live(self) -> bool:
        return self.settings.smtp_mode == "live"

    def _domains(self) -> dict[str, UUID]:
        return self._cache.get(lambda: self._loader(self.live), "org_domains")

    def org_for(self, address: str) -> UUID | None:
        """Address ki company; anjaan ho to rehearsal mein default, live mein None."""
        org = self._domains().get(domain_of(address))
        if org is None and not self.live:
            return self.settings.smtp_default_org_id
        return org

    def split(self, recipients: list[str] | tuple[str, ...]) -> tuple[dict[UUID, list[str]], list[str]]:
        """Recipients ko companies mein baanto. (company -> recipients, anjaan). Tarteeb wahi rehti hai."""
        groups: dict[UUID, list[str]] = {}
        unknown: list[str] = []
        for r in recipients:
            org = self.org_for(r)
            if org is None:
                unknown.append(r)
            else:
                groups.setdefault(org, []).append(r)
        return groups, unknown

    def domain_count(self) -> int:
        return len(self._domains())

    def verified_orgs(self) -> list[UUID]:
        """Live mode mein sirf verified domains parhe jate hain, to yeh unhi ki companies hain."""
        return sorted(set(self._domains().values()), key=str)


class RouteBook:
    def __init__(self, settings: Settings, loader: RouteLoader = load_routes_from_db,
                 vault=None, clock: Callable[[], float] = time.monotonic) -> None:
        self.settings, self._loader, self._vault = settings, loader, vault
        self._cache = _Cached(settings.tenant_cache_seconds, clock)
        self.default = make_delivery(settings)

    def has_own_route(self, org_id: UUID) -> bool:
        return org_id in self._cache.get(self._loader, "smtp_routes")

    def delivery_for(self, org_id: UUID | None) -> SmtpDelivery:
        route = self._cache.get(self._loader, "smtp_routes").get(org_id) if org_id else None
        if not route:
            return self.default
        password = None
        if route.get("password_enc"):
            if self._vault is None:
                log.error("company %s ke raaste ka password hai lekin ENCRYPTION_KEY nahi; default raasta", org_id)
                return self.default
            password = self._vault.open(route["password_enc"])
        return SmtpDelivery(route["host"], route["port"], self.settings.smtp_hostname, route["tls"],
                            route.get("username"), password)


# ---- Intezam (scripts/tenants.py; aage portal ki API, B3) ----

def normalize_domain(domain: str) -> str:
    d = domain.strip().lower().rstrip(".")
    if not d or "@" in d or " " in d or "." not in d:
        raise ValueError(f"domain '{domain}' theek nahi (maslan acme.com)")
    return d


def _org(s, slug: str, create_name: str | None):
    from mailonix.db import Organization
    org = s.execute(select(Organization).where(Organization.slug == slug)).scalar_one_or_none()
    if org is None:
        if not create_name:
            raise LookupError(f"company '{slug}' nahi mili (nayi banane ke liye --org-name do)")
        org = Organization(name=create_name, slug=slug)
        s.add(org)
        s.flush()
    return org


def add_domain(slug: str, domain: str, verified: bool = False, create_name: str | None = None) -> UUID:
    from mailonix.db import OrgDomain, session_scope
    domain = normalize_domain(domain)
    with session_scope() as s:
        org = _org(s, slug, create_name)
        row = s.execute(select(OrgDomain).where(OrgDomain.domain == domain)).scalar_one_or_none()
        if row is not None and row.org_id != org.id:
            raise ValueError(f"{domain} pehle se kisi aur company ka hai")
        when = datetime.now(timezone.utc) if verified else None
        if row is None:
            s.add(OrgDomain(org_id=org.id, domain=domain, verified=verified, verified_at=when))
        elif row.verified != verified:
            row.verified, row.verified_at = verified, when
        return org.id


def domain_owner(domain: str) -> tuple[UUID, bool] | None:
    """(company, verified) ya None."""
    from mailonix.db import OrgDomain, session_scope
    with session_scope() as s:
        row = s.execute(select(OrgDomain).where(OrgDomain.domain == normalize_domain(domain))).scalar_one_or_none()
        return None if row is None else (row.org_id, row.verified)


def check_domain(domain: str, verifier) -> bool:
    """DNS TXT dekh kar tasdeeq (gateway/domains.py). Mil jaye to verified + verified_at. Na mile to pehli halat
    waisi hi (pehle se verified domain ka TXT hata diya ho to bhi abhi verified rehta hai; dobara jaanch baad mein)."""
    from mailonix.db import OrgDomain, session_scope
    domain = normalize_domain(domain)
    owner = domain_owner(domain)
    if owner is None:
        raise LookupError(f"{domain} kisi company ka nahi (pehle --add-domain)")
    if not verifier.check(owner[0], domain):
        return False
    with session_scope() as s:
        row = s.execute(select(OrgDomain).where(OrgDomain.domain == domain)).scalar_one()
        row.verified, row.verified_at = True, datetime.now(timezone.utc)
    return True


def remove_domain(domain: str) -> bool:
    from sqlalchemy import delete

    from mailonix.db import OrgDomain, session_scope
    with session_scope() as s:
        return s.execute(delete(OrgDomain).where(OrgDomain.domain == normalize_domain(domain))).rowcount > 0


def set_route(slug: str, host: str, port: int, tls: str = "none", username: str | None = None,
              password: str | None = None, vault=None) -> None:
    from mailonix.db import SmtpRoute, session_scope
    if password and vault is None:
        raise ValueError("password encrypt karne ke liye ENCRYPTION_KEY chahiye")
    with session_scope() as s:
        org = _org(s, slug, None)
        row = s.execute(select(SmtpRoute).where(SmtpRoute.org_id == org.id)).scalar_one_or_none()
        if row is None:
            row = SmtpRoute(org_id=org.id, host=host, port=port)
            s.add(row)
        row.host, row.port, row.tls, row.username = host, port, tls, username or None
        row.password_enc = vault.seal(password) if password else None


def remove_route(slug: str) -> bool:
    from sqlalchemy import delete

    from mailonix.db import SmtpRoute, session_scope
    with session_scope() as s:
        org = _org(s, slug, None)
        return s.execute(delete(SmtpRoute).where(SmtpRoute.org_id == org.id)).rowcount > 0


def overview() -> list[dict]:
    """Har company: domains aur raasta (password kabhi nahi)."""
    from mailonix.db import Organization, OrgDomain, SmtpRoute, session_scope
    with session_scope() as s:
        out = []
        for org in s.execute(select(Organization).order_by(Organization.created_at)).scalars():
            domains = s.execute(select(OrgDomain).where(OrgDomain.org_id == org.id).order_by(OrgDomain.domain)).scalars()
            route = s.execute(select(SmtpRoute).where(SmtpRoute.org_id == org.id)).scalar_one_or_none()
            out.append({
                "slug": org.slug, "name": org.name, "id": org.id,
                "domains": [(d.domain, d.verified, d.verified_at) for d in domains],
                "route": None if route is None else
                f"{route.host}:{route.port} tls={route.tls}" + (f" login={route.username}" if route.username else ""),
            })
        return out
