"""Email address ka muqabla ek hi tareeqe se.

Faisla (2026-11-23): parser address bilkul waisa rakhta hai jaisa email mein aaya (bare/chhote huroof
samet), kyunke case khud ek nishaan ho sakta hai. Jahan do address ya domain ka MUQABLA karna ho,
wahan yeh helpers istemal karo, apna alag tareeqa nahi.

    address_key("Ali <ALI@SSUET-Lab.Test>")  -> "ali@ssuet-lab.test"
    domain_of("ALI@SSUET-Lab.Test")          -> "ssuet-lab.test"
"""

from email.utils import parseaddr


def address_key(address: str | None) -> str | None:
    """Muqable ke liye: sirf addr-spec, khali jagah aur <> hata kar, chhote huroof mein. Ghalat ho to None."""
    if not address:
        return None
    _, addr = parseaddr(address)
    addr = (addr or address).strip().strip("<>").strip()
    if "@" not in addr:
        return None
    local, _, domain = addr.rpartition("@")
    if not local or not domain:
        return None
    return f"{local}@{domain}".lower()


def domain_of(address: str | None) -> str | None:
    """Address ka domain, chhote huroof mein, aakhri '.' ke baghair. Na mile to None."""
    key = address_key(address)
    if key is None:
        return None
    return key.rpartition("@")[2].rstrip(".") or None
