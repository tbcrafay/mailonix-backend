# Mailonix backend: kya badla aur kyun (tareeqe ke hisaab se)

Har tareeqa (email Mailonix tak aane ka raasta) apni tabdeeliyan khud laata hai. Yahan har PR ki
tabdeeliyan us tareeqe ke neeche likhi hain jis ki wajah se aayin. Naya upar.

## Tareeqa 3: Gmail API connector

### B2a: core mein woh tabdeeliyan jo Gmail ko chahiyen (`feat/b2a-core-for-gmail`, 28 Dec 2026)

Is PR ke baad bhi purana SMTP + Mailpit wala raasta bilkul waisa chalta hai; Gmail connector khud B2b mein aayega.

| Tabdeeli | Kahan | Gmail ko kyun chahiye |
| --- | --- | --- |
| Core ka naya darwaza `IngestService` | `gateway/ingest.py` | Gmail ki email SMTP handler se nahi aati; har raasta isi darwaze se kachi email save, parse aur scan karwata hai. SMTP handler bhi ab isi ko bulata hai |
| Action adapter ka interface (`Capability`, `ActionRecord`, `ActionAdapter`) aur pehla adapter `RelayAction` | `gateway/actions.py` | Policy aam faisla deti hai; Gmail mein amal (label/spam) Gmail adapter karega. Mailpit wali delivery ab `RelayAction` hai |
| Contract v1.1: `ParsedEmail` mein `org_id`, `channel`, `source_ref`; enums `Channel`, `ActionOutcome` | `contracts/` | Kis company ki (multi-tenant), kis raaste se, aur Gmail ka message ID (dobara scan na ho). Sab default ke saath: 1.0 wala code waise hi chalta hai |
| DB: `organizations` (+ "default" company), `emails` mein `org_id`/`channel`/`source_ref` (+ unique), `email_actions` | `db/models.py`, migration `e5b7dc015dae` | Company ka data alag; ek Gmail message ek hi dafa; har amal ka record (portal/audit) |
| Store: `save_action`, `seen` | `gateway/store.py` | Amal ka record likhna; email pehle aa chuki hai ya nahi |
| Setting `SMTP_DEFAULT_ORG_ID` | `config.py`, `.env.example` | Aarzi: SMTP ki email "default" company ki. Tareeqa 2 (B4) mein recipient ke domain se |
| `show_scans.py` mein raasta, company aur amal | `scripts/` | Dekhne ke liye ke email kahan se aayi aur us ke saath kya hua |

Tests: 143 se 162 (naye: `test_ingest.py`, contract v1.1, DB ki nayi tables).
