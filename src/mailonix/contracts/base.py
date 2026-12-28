"""Saare contracts ki common config.

frozen=True   -> bani hui object ki field badli nahi ja sakti. Isi se qaida #1
                 ("check email ko badalta nahi") code mein khud lagu hota hai.
                 Badalna ho to model_copy(update={...}) se nayi copy banao.
extra=forbid  -> ghalat ya naya field name foran error deta hai, chupke se
                 contract nahi badalta.
Lists ki jagah tuple istemal hui hain taake andar ki cheezein bhi na badlen.
"""

from pydantic import BaseModel, ConfigDict

# 1.0 (8 Nov 2026): pehla freeze.
# 1.1 (28 Dec 2026, B2a, Gmail ke liye): ParsedEmail mein org_id, channel, source_ref (sab default ke saath,
#     is liye 1.0 wala har code waise hi chalta hai). Enum Channel.
CONTRACT_VERSION = "1.1"


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=False)
