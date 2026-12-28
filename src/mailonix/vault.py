"""TokenVault: raaz (refresh tokens waghera) DB mein encrypt kar ke rakhna (B2b).

Interface chhota hai (`seal` / `open`) taake chabi ka tareeqa badal sake bina baqi code chhue:
    rehearsal: chabi `.env` ki ENCRYPTION_KEY (Fernet)
    live:      cloud ka secret manager (aage; isi interface ke peeche naya class)

Chabi banana (ek dafa):
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
Chabi kho gayi to DB ke tokens kholna mumkin nahi: mailboxes dobara jorne honge.
"""

from __future__ import annotations

from typing import Protocol

from cryptography.fernet import Fernet, InvalidToken


class VaultError(RuntimeError):
    pass


class TokenVault(Protocol):
    def seal(self, plain: str) -> str: ...

    def open(self, sealed: str) -> str: ...


class FernetVault:
    def __init__(self, key: str) -> None:
        if not key:
            raise VaultError(
                "ENCRYPTION_KEY khaali hai. Banao: python -c \"from cryptography.fernet import Fernet; "
                "print(Fernet.generate_key().decode())\" aur .env mein ENCRYPTION_KEY=... likho"
            )
        try:
            self._f = Fernet(key.encode())
        except (ValueError, TypeError) as exc:
            raise VaultError("ENCRYPTION_KEY sahi Fernet chabi nahi (44 harf, base64)") from exc

    def seal(self, plain: str) -> str:
        return self._f.encrypt(plain.encode()).decode()

    def open(self, sealed: str) -> str:
        try:
            return self._f.decrypt(sealed.encode()).decode()
        except InvalidToken as exc:
            raise VaultError("token is chabi se nahi khula (ENCRYPTION_KEY badli?)") from exc
