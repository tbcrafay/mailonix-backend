"""Multi-tenant ki bunyad: har email kisi company (organization) ki hoti hai.

Migration b2a ek "default" company khud banati hai, isi fixed id ke saath, taake purani emails aur
`org_id` ke baghair aane wali emails (purane tests, abhi ka SMTP raasta) kahin na kahin baith sakein.
Tareeqa 2 (D2/B4) mein SMTP ki email recipient ke domain se sahi company tak jayegi; tab tak
`SMTP_DEFAULT_ORG_ID` setting batati hai ke SMTP ki email kis company ki maani jaye.
"""

from uuid import UUID

DEFAULT_ORG_ID = UUID("00000000-0000-4000-8000-000000000001")
DEFAULT_ORG_SLUG = "default"
DEFAULT_ORG_NAME = "Default"
