# mailonix-backend

Mailonix email security gateway (SMTP proxy, parser, checks, fusion, policy, delivery) aur baad mein API.
Frontend alag repo mein hai.

## Pehli dafa setup (Windows PowerShell)

Zaroorat: Python 3.11+, Git, Docker Desktop (WSL2).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
Copy-Item .env.example .env
docker compose up -d
alembic upgrade head
python -m pytest -q
```

## Roz kaam shuru karte waqt

Laptop restart ke baad Docker Desktop khud nahi khulta. Pehle Docker Desktop kholo, phir:

```powershell
docker compose ps        # postgres "Up (healthy)", mailpit "Up"
```

Tests mein "PostgreSQL nahi mila" aaye to sab se pehle yahi dekho.

Agar `Activate.ps1` par "running scripts is disabled" aaye, ek dafa yeh chalao, phir dobara activate:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

## Database migrations (Alembic)

Tables `src/mailonix/db/models.py` mein hain. Migration sirf ek banda banata hai (tech lead se pooch kar).

```powershell
alembic upgrade head                              # saari migrations lagao
alembic current                                   # abhi kaun si lagi hai
alembic revision --autogenerate -m "kya badla"    # models badalne ke baad nayi migration
alembic check                                     # models aur DB mein farq? "No new upgrade operations" = theek
```

## Parser (kachi email se `ParsedEmail`)

`src/mailonix/gateway/parser.py` ka `parse_email(raw_bytes, raw_path=..., attachments_dir=...)`.
- Kabhi crash nahi: bigri email par `parse_status` = `partial` ya `raw_fallback`, wajah `parse_defects` mein.
- Address, naam, subject bilkul waise rehte hain jaise email mein aaye (bare/chhote huroof samet).
  Muqabla karna ho to `mailonix.addresses` ke `address_key()` / `domain_of()` se, apna tareeqa nahi.
- Attachments kabhi chalaye nahi jate: sirf `attachments_dir/<sha256>` mein save.
- Test emails: `tests/samples/*.eml` (8). Naya check in par bhi test karo, sirf `make_email` par nahi.
- **Metadata (headers):** parser saare headers asli tarteeb mein `headers` mein rakhta hai. Matlab nikalna ho to
  `mailonix.headers` ke helpers: `header()`, `headers_all()`, `received_hops()`, `sent_at()`. Apna tareeqa nahi.

Kisi bhi email ka poora parse dekhna (metadata samet):

```powershell
python scripts/show_email.py tests/samples/02_html_links.eml
```

**S12 (200 asli emails, 0 crash):** corpus `data/corpus/` mein rakho (repo mein nahi jata), phir:

```powershell
python scripts/parse_corpus.py data/corpus
```

## SMTP proxy aur replay (email SMTP ke raaste)

Do terminals chahiyen (dono mein venv on):

```powershell
# Terminal 1: proxy (darwaza). Ctrl+C se band.
python -m mailonix.gateway.smtp_server

# Terminal 2: emails bhejna (bahar ke sender ki jagah)
python scripts/replay_eml.py tests/samples
python scripts/replay_eml.py tests/samples/04_reply_to_mismatch.eml --client-ip 203.0.113.10 --helo mail.ssuet-lab.test
```

- Proxy har email ki kachi copy `data/raw/<email_id>.eml` mein rakhta hai, parse karta hai, aur faisla
  hone tak sender ko rokta hai (hold). Terminal 1 mein har email ki `parsed` aur `accepted ... hold_ms` line.
- Andar kuch toote to bhi email qubool hoti hai (fail-open, FR-8.9) aur log mein ERROR.
- `--client-ip`/`--helo` XCLIENT se jate hain; sirf `LAB_TRUST_XCLIENT=true` aur apni machine se mane jate hain.
- `ACCEPT_DOMAINS`: sirf in domains ki email. Laptop par khaali; VPS par apna domain lazmi (open relay nahi).

## Poora safar: faisla, database, inbox (G1.3)

Proxy har email par `ScanPipeline` chalata hai: saare checks ek saath (har ek ka timeout) -> fusion (score 0-100)
-> policy (verdict + action) -> database mein save -> `deliver` ho to Mailpit, `quarantine` ho to nahi.

```powershell
# Terminal 1 (Docker on ho: Postgres + Mailpit)
python -m mailonix.gateway.smtp_server
# Terminal 2
python scripts/replay_eml.py tests/samples
python scripts/show_scans.py -n 3        # database se aakhri scans, har check ke Signal samet
```

- Inbox: http://localhost:8025. Har email par `X-Mailonix-Score` aur `X-Mailonix-Verdict` headers (FR-8.7).
  Banner aur links hatana abhi nahi (WP5); email ka andar ka hissa nahi badalta.
- Weights, thresholds aur policy table: `config/fusion.toml` (code mein nahi).
- Koi check "ok" na de, ya scan `SCAN_TIMEOUT_SECONDS` se zyada le: `unscanned`, email phir bhi jati hai (fail-open).
- **Toota check dikhana (lab/demo):** `.env` mein `TEST_CHECKS=broken_check` (ya `slow_check`). Scan phir bhi poora
  hota hai aur us ka naam `unavailable` mein aata hai. Kaam ke baad khaali kar do.
- **Hold lamba ho** (replay mein `hold` sau ms se zyada): proxy ki har line mein `scan_ms`, `save_ms`, `deliver_ms`
  alag aate hain. Delivery sust ho to `python scripts/time_smtp.py` Mailpit (ya kisi bhi SMTP server) ke saath har
  marhale (connect, EHLO, DATA) ka waqt dikhata hai.

## Raaste, company aur amal (B2a)

Email kisi bhi raaste se aaye (abhi SMTP; aage Gmail API), core ka ek hi darwaza hai: `gateway/ingest.py`
(`IngestService`): kachi copy save -> parse -> scan -> DB -> **action adapter** -> amal ka record (`email_actions`).

- Har email kisi company ki hai (`emails.org_id`, table `organizations`). Migration ek "default" company banati hai.
  SMTP ki email ki company recipient ke domain se (B4, neeche). Kis raaste se aayi: `emails.channel`.
- Amal raaste ka adapter karta hai (`gateway/actions.py`). SMTP ke liye `RelayAction`. Policy ne kya
  maanga aur asal mein kya hua, dono `email_actions` mein (`done` / `downgraded` / `failed` / `skipped`).
- `python scripts/show_scans.py -n 3` ab har scan ke saath raasta, company aur amal bhi dikhata hai.
- Kya badla aur kyun, tareeqe ke hisaab se: `docs/CHANGES.md`.

## Gmail connector (Tareeqa 3, B2b)

Asli Gmail mailbox Mailonix se jurta hai: nayi email inbox mein aaye to Mailonix use uthata hai, scan karta hai,
aur faisle ke mutabiq Gmail mein label / spam lagata hai. Design: "D1: Gmail API connector" PDF. Code:
`src/mailonix/connectors/gmail/`.

**Ek dafa ki tayyari:**
1. Google Cloud project, Gmail API on, Google Auth Platform (External, Testing, test users), scope `gmail.modify`,
   Desktop client; JSON `C:\Mailonix\secrets\google_oauth_client.json` mein (repo ke bahar).
2. `.env` mein `ENCRYPTION_KEY` (banane ki command `.env.example` mein) aur `GOOGLE_OAUTH_CLIENT_FILE`.
3. `alembic upgrade head` (table `gmail_mailboxes`).

**Jorna aur chalana:**
```powershell
python scripts/gmail_connect.py                 # browser khulega; test user se login; "Continue"
python scripts/gmail_connect.py --list          # jure hue mailboxes aur halat
python -m mailonix.connectors.gmail             # connector (Ctrl+C se band)
python scripts/gmail_seed.py --mailbox aap@gmail.com tests/samples/04_reply_to_mismatch.eml   # test email inbox mein
python scripts/show_scans.py -n 3               # raasta gmail_api, amal: gmail ...
```

| Policy | Gmail mein |
| --- | --- |
| deliver | kuch nahi (mailbox setting ho to label Mailonix/Safe) |
| deliver + banner / unscanned | label Mailonix/Shak (banner WP5 mein) |
| quarantine | label Mailonix/Khatra + SPAM (setting se sirf label) |
| block | quarantine ki tarah (Gmail mein block mumkin nahi) |

**Switch:** `GMAIL_MODE=rehearsal` (polling, muft) ya `live` (Pub/Sub + watch; topic, subscription aur service
account ke baghair app shuru hi nahi hoti). Testing mode mein Google ka token 7 din chalta hai; phir mailbox
`needs_reconnect` ho jata hai aur `gmail_connect.py` dobara chalana hota hai.

## Apna mail server (Tareeqa 2, B4)

Company ka apna Postfix pehle email leta hai, Mailonix ko scan ke liye deta hai, Mailonix scan ke baad usi Postfix
ko wapas deta hai (port 10026), phir Postfix mailboxes tak. Design: "D2: Apna mail server" PDF.
Lab mein company ka Postfix Docker mein (`lab/postfix/`), mailbox server ki jagah Mailpit.

```
replay --> Postfix :2526 --(content_filter, XFORWARD)--> Mailonix :2525 --> Postfix :10026 --> Mailpit
```

**Chalana (lab):**
```powershell
docker compose --profile postfix up -d --build          # Postgres + Mailpit + Postfix
alembic upgrade head                                     # tables org_domains, smtp_routes
python scripts/tenants.py --add-domain ssuet-lab.test --org lab --org-name "SSUET Lab" --verified
# .env: DELIVERY=smtp  (SMTP_RELAY_HOST=127.0.0.1, SMTP_RELAY_PORT=10026)
python -m mailonix.gateway.smtp_server                   # Terminal 1
python scripts/replay_eml.py tests/samples --port 2526 --client-ip 203.0.113.9 --helo mail.evil.test   # Terminal 2
python scripts/show_scans.py -n 3
```
Proxy ke log mein `ip=203.0.113.9 (xforward)`: Postfix ne asli bhejne wale ka IP Mailonix tak pahunchaya.
Mailpit mein email ke upar `Received: ... by mailonix.lab.test (Mailonix)` aur `X-Mailonix-*` headers.

| Cheez | Kaise |
| --- | --- |
| Company kaun | recipient ka domain -> `org_domains`. Ek email mein kai companies = har company ka alag scan aur delivery |
| Anjaan domain | rehearsal: "default" company. live: RCPT par 550 |
| Wapsi ka raasta | company ka `smtp_routes` (`tenants.py --route`), warna `.env` (`DELIVERY`, `SMTP_RELAY_*`) |
| Aage na bhej sake | 451: Postfix email qatar mein rakh kar dobara bhejta hai (`SMTP_TEMPFAIL_ON_DELIVERY_ERROR`) |
| Block | `SMTP_REJECT_MODE=auto` (default): Postfix (trusted IP) se aayi = quarantine. `reject` + before-queue darwaza (lab :2527) = 550 bhejne wale ko |
| Chakkar (loop) | 3 `X-Mailonix-Scan-Id` = 554 (Postfix ka 10026 darwaza filter ke baghair hona chahiye) |

**Switch:** `SMTP_MODE=rehearsal` (laptop) ya `live`. Live mein proxy tab hi chalta hai jab `LAB_TRUST_XCLIENT=false`,
`XFORWARD_TRUSTED_IPS` diye hon, kam az kam ek tasdeeq shuda domain ho aur `DELIVERY=smtp` ho.
Asli company server par kya karna hai: `docs/VPS-KIT.md`.

## Mailonix gateway (Tareeqa 1, B5)

Company ka MX Mailonix par: internet se email seedha Mailonix aati hai, Mailonix connection khula rakh kar scan karta
hai, phir Google Workspace / Microsoft 365 ko deta hai (`smtp_routes`). Design: "D3: Tareeqa 1" PDF.
Rehearsal: replay = internet ka server (XCLIENT se asli IP), Mailpit = "Google".

```
replay --STARTTLS + XCLIENT--> Mailonix :2525 --(company ka raasta)--> Mailpit (Google ka kirdar)
```

**Chalana (lab):**
```powershell
alembic upgrade head                                    # org_domains.verified_at
python scripts/make_lab_cert.py                         # ../secrets/lab_smtp.crt + .key (self-signed)
# .env: SMTP_TLS_CERT_FILE=../secrets/lab_smtp.crt  SMTP_TLS_KEY_FILE=../secrets/lab_smtp.key
python scripts/tenants.py --add-domain acme.test --org acme --org-name "Acme" --verified    # rehearsal
python scripts/tenants.py --route acme --host 127.0.0.1 --port 1025                        # "Google" = Mailpit
python -m mailonix.gateway.smtp_server                                                     # Terminal 1
python scripts/replay_eml.py tests/samples --starttls --client-ip 203.0.113.9 --helo mail.evil.test --to ali@acme.test
```
Log mein `ip=203.0.113.9 (xclient) tls`.

| Cheez | Kaise |
| --- | --- |
| TLS | `SMTP_TLS_CERT_FILE/KEY_FILE`; `SMTP_REQUIRE_STARTTLS` = bina TLS 530 (trusted relay chhod kar) |
| Block (`auto`) | seedha internet se (ya lab XCLIENT) = 550 bhejne wale ko; company Postfix (trusted IP) se = quarantine |
| Domain ki tasdeeq | `tenants.py --add-domain` / `--txt` TXT record batata hai, `--check-domain` DNS dekhta hai. Live sirf verified |
| Google / Microsoft | `tenants.py --route acme --host aspmx.l.google.com --port 25 --tls starttls` (M365: `<tenant>.mail.protection.outlook.com`) |

Company admin ke qadam (Google Inbound gateway, Microsoft connector, DNS): `docs/GATEWAY-KIT.md`.

## Checks

Har check `ParsedEmail` leta hai aur `Signal` deta hai. Saancha `src/mailonix/checks/base.py` mein, list `registry.py` mein.

```powershell
python scripts/show_checks.py              # saare checks ek namoona email par: kaun kya kehta hai
python scripts/show_checks.py --mismatch   # Reply-To alag domain wali email par
```

**Naya check jorna (ya placeholder ko asli banana):**
1. `src/mailonix/checks/` mein file (maslan `links.py`), class `Check` se: `name`, `group`, `default_params`, `async def run(email) -> Signal`.
2. Signal `self.ok(value, reasons, details)`, `self.abstain(...)` ya `self.unavailable(...)` se banao. Pata na ho to `abstain`, kabhi "0 = safe" nahi.
3. Naya check ho to `registry.py` ki `ALL_CHECKS` mein ek line.
4. Badalne wali values code mein nahi: `config/checks.toml` mein `[check_ka_naam]` ke neeche.
5. Test `tests/` mein, `make_email(...)` fixture se (bina parser ke email). Check kabhi database mein nahi likhta.

**Check band karna** (ablation, ya toota check): `.env` mein `DISABLED_CHECKS=intent,links`. Ek dafa ke liye:

```powershell
$env:DISABLED_CHECKS="intent"; python scripts/show_checks.py; Remove-Item Env:DISABLED_CHECKS
```

## Kya chal raha hai, kaise dekhein

| Cheez | Kahan |
| --- | --- |
| PostgreSQL | `127.0.0.1:5433` (user/pass/db: `mailonix`) |
| Mailpit inbox (web) | http://localhost:8025 |
| Mailpit SMTP | `127.0.0.1:1025` |

```powershell
docker compose ps                       # dono "healthy"/"running"
docker compose logs -f postgres         # masla ho to
docker compose down                     # band karna (data mehfooz)
docker compose down -v                  # band + database saaf
```

## Qaide (khulasa)

1. Check sirf `Signal` deta hai; email ko badalta ya rokta nahi.
2. Check database mein nahi likhta. Signals sirf orchestrator save karta hai.
3. `src/mailonix/contracts/` frozen hai (v1.0). Badlao se pehle tech lead se baat.
4. Naya table/column: pehle tech lead ko batao; migration ek hi banda banata hai.
5. Lab mein asli internet par bharosa nahi: `TI_MODE=mock`, `.test` domains, `.eml` replay.

## Branches

`main` protected hai. Kaam `feat/<wp>-<naam>` branch par, merge sirf PR se.
PR mein likho: kaise chalaya, kaun sa Signal DB mein dekha, kya contract ya enum badla.
