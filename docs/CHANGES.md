# Mailonix backend: kya badla aur kyun (tareeqe ke hisaab se)

Har tareeqa (email Mailonix tak aane ka raasta) apni tabdeeliyan khud laata hai. Yahan har PR ki
tabdeeliyan us tareeqe ke neeche likhi hain jis ki wajah se aayin. Naya upar.

## Tareeqa 1: Mailonix gateway (MX Mailonix par)

### B5: gateway (`feat/b5-gateway`, 31 Dec 2026)

| Tabdeeli | Kahan | Kyun |
| --- | --- | --- |
| Andar aane wali STARTTLS (cert/key `.env` se), TLS 1.2+ | `gateway/tls.py`, `smtp_server.py` | Internet par saada SMTP nahi chalta; Google TLS maang sakta hai |
| `SMTP_REQUIRE_STARTTLS`: bina TLS RCPT par 530, trusted relay chhod kar | `smtp_server.py` | Sakhti switch se; company ka Postfix (Tareeqa 2) na toote |
| `SMTP_REJECT_MODE=auto` (naya default): seedha internet / lab XCLIENT = 550, trusted relay (IP se) = quarantine | `smtp_server.py`, `actions.py` | Ek Mailonix par Tareeqa 1 aur 2 dono; system raasta dekh kar sahi kare (D3, Rafay) |
| Domain ki tasdeeq: DNS TXT `mailonix-verify=<HMAC token>` | `gateway/domains.py`, `tenants.py` | Live mode sirf tasdeeq shuda domain; koi kisi aur ka domain na jor sake |
| `tenants.py`: `--add-domain` TXT batata hai, `--txt`, `--check-domain`; live mein `--verified` mana | `scripts/tenants.py` | Portal (B3) se pehle intezam |
| Live jaanch: TLS cert lazmi; `DELIVERY=mailpit` tab hi jab har verified company ka apna raasta ho | `smtp_server.py` `check_live_ready` | Gateway internet ke saamne; raasta har company ka (Google/M365) |
| Lab cert: self-signed | `scripts/make_lab_cert.py` | Rehearsal mein asli STARTTLS |
| `replay_eml --starttls`, `time_smtp --starttls` (`tls` khaana); replay ab server ka asal RCPT jawab dikhata hai (530, 550) | `gateway/replay.py`, `scripts/` | Rehearsal aur naap TLS ke saath |
| `accepted` log mein `tls` / `plain` | `smtp_server.py` | Saaf dikhe ke baat encrypted thi |
| DB: `org_domains.verified_at` | `db/models.py`, migration `f7f4ee1c6bb1` | Tasdeeq kab hui (audit, dobara jaanch) |
| Library `dnspython` | `pyproject.toml` | DNS TXT |
| Gateway kit (Google Inbound gateway, M365 connector + Enhanced Filtering, DNS) | `docs/GATEWAY-KIT.md` | Switch on karne ka din aaye to tayyar |
| Settings `SMTP_TLS_CERT_FILE`, `SMTP_TLS_KEY_FILE`, `SMTP_REQUIRE_STARTTLS`, `DOMAIN_VERIFY_PREFIX`, `DNS_NAMESERVERS`, `DNS_TIMEOUT_SECONDS`; `SMTP_REJECT_MODE` mein `auto` | `config.py`, `.env.example` | Sab config se |

Tests: 211 se 226 (`test_gateway.py`: STARTTLS, 530, auto ke chaar raaste, token, TXT, DNS errors, DB tasdeeq, lab cert).
Yahan e2e: replay `--starttls --client-ip` → `tls`, block (fusion high → block) par 550; bina XCLIENT (127.0.0.1 = relay)
quarantine; company ka raasta (Mailpit) par delivery. DNS ki asli tasdeeq yahan nahi chal saki (sandbox mein DNS nahi),
tests nakli DNS se.

## Tareeqa 2: apna mail server (Postfix)

### B4: Postfix ke saath (`feat/b4-mailserver`, 29 Dec 2026)

| Tabdeeli | Kahan | Kyun |
| --- | --- | --- |
| XFORWARD: EHLO mein sirf bharosemand IPs ko bataya, ADDR/HELO/NAME/PROTO/SOURCE; tarteeb XCLIENT > XFORWARD > connection | `gateway/smtp_server.py` | Postfix ke peeche bhi SPF ko asli bhejne wale ka IP mile |
| TenantResolver: recipient domain -> company; ek email kai companies = alag scan/delivery; live mein anjaan = 550 | `gateway/tenants.py`, `smtp_server.py` | Multi-tenant: har company ka data aur faisla alag (D2) |
| Jawab 250 / 451 / 550 / 554 amal dekh kar | `smtp_server.py`, `pipeline.py` (`run()` -> `Processed`) | Delivery toote to Postfix dobara bheje (email gum na ho); before-queue mein block = 550 |
| Pehle wala fail-open ab switch: andar kuch toote to default 451 | `SMTP_TEMPFAIL_ON_DELIVERY_ERROR` | Postfix ke peeche 250 dena = email Postfix se nikal gayi aur inbox tak nahi pahunchi |
| `SmtpDelivery` (host/port/TLS/login) + `Received:` header; Mailpit ab isi ki ek setting | `gateway/delivery.py` | Wapsi company ke Postfix ko; email ka safar saaf |
| RouteBook: company ka apna wapsi ka raasta, password encrypted | `gateway/tenants.py`, `vault.py` | Har company ka server alag |
| `RelayAction`: reject sirf `SMTP_REJECT_MODE=reject` aur ek company par; warna block -> quarantine (`downgraded`) | `gateway/actions.py` | After-queue mein 550 = backscatter (D2 faisla a) |
| Loop ki rok (`SMTP_MAX_HOPS`) | `smtp_server.py` | Ghalat Postfix config se email chakkar na kaate |
| Live switch ki jaanch (`SMTP_MODE=live`) | `smtp_server.py` `check_live_ready` | Laptop wali dheeli settings asli server par na chalein |
| DB: `org_domains`, `smtp_routes` | `db/models.py`, migration `98e5e198d4c3` | Domain -> company; company -> wapsi ka raasta |
| Script `tenants.py` (domains, raaste) | `scripts/` | Portal (B3) se pehle intezam |
| Lab Postfix (Docker, profile `postfix`): after-queue :2526, before-queue :2527, wapsi :10026 | `lab/postfix/`, `docker-compose.yml` | Rehearsal bilkul asli Postfix se |
| `replay_eml.py` Postfix ke XCLIENT (220) ke saath | `gateway/replay.py` | Replay -> Postfix -> Mailonix, asli IP ke saath |
| VPS kit (asli company server ke qadam) | `docs/VPS-KIT.md` | Switch on karne ka din aaye to tayyar |
| Settings `SMTP_MODE`, `XFORWARD_TRUSTED_IPS`, `SMTP_REJECT_MODE`, `SMTP_TEMPFAIL_ON_DELIVERY_ERROR`, `SMTP_MAX_HOPS`, `TENANT_CACHE_SECONDS`, `SMTP_RELAY_*`; `DELIVERY=gmail` (kabhi istemal nahi hua) hata kar `smtp` | `config.py`, `.env.example` | Sab config se |

Tests: 186 se 211 (`test_mailserver.py`: XFORWARD, companies, 451/550/554, raaste, live jaanch, DB loaders).
Rafay ki machine par lab Postfix ka connect ~1 s (reverse DNS) naapa; `smtpd_peername_lookup = no` se ilaaj.
Asli Postfix 3.8 ke saath bhi chalaya (after-queue, before-queue 550, 451 -> qatar -> dobara, do companies).

## Tareeqa 3: Gmail API connector

### B2b: Gmail connector (`feat/b2b-gmail-connector`, 29 Dec 2026)

| Tabdeeli | Kahan | Kyun |
| --- | --- | --- |
| GmailAuth: client JSON (Desktop/Web), PKCE, loopback (rehearsal), token refresh | `connectors/gmail/oauth.py` | Gmail asli hai: har mode mein OAuth |
| GmailClient (`httpx`, async): history, raw, modify, labels, insert, watch; 401/429/5xx ka sambhal | `connectors/gmail/client.py` | Baqi code Google ko seedha nahi bulata |
| ChangeSource: `PollingSource` (rehearsal) / `PubSubHub` + `PubSubSource` + service account JWT (live) | `connectors/gmail/sources.py` | Switch: `GMAIL_MODE` |
| GmailIngestor: chhantai (SENT/DRAFT, apni copy), resync, historyId sirf kaam ke baad | `connectors/gmail/ingestor.py` | Email chhoote nahi, dobara scan na ho, loop na bane |
| GmailActionAdapter: label (Safe/Shak/Khatra) + spam; block/banner `downgraded` | `connectors/gmail/actions.py` | Faisla 28 Dec: quarantine = label + spam |
| MailboxWorker + runner `python -m mailonix.connectors.gmail`; live switch ki jaanch | `connectors/gmail/worker.py` | Har mailbox ka nigraan; token khatam = needs_reconnect |
| TokenVault (Fernet, `ENCRYPTION_KEY`) | `vault.py` | Refresh token DB mein kabhi saada nahi |
| DB: `gmail_mailboxes` | `db/models.py`, migration `bcae87e1b13d` | Jure hue mailboxes, token, historyId, halat, settings |
| MailboxRepo (+ nayi company `--org-name`) | `connectors/gmail/mailboxes.py` | Multi-tenant: mailbox kisi company ka |
| Scripts `gmail_connect.py`, `gmail_seed.py` | `scripts/` | Jorna; test emails inbox mein (jaali sender ke baghair) |
| Settings `GMAIL_*`, `GOOGLE_*`, `ENCRYPTION_KEY`; libraries `httpx`, `cryptography` | `config.py`, `.env.example`, `pyproject.toml` | Sab config se, code se nahi |
| `test_config` terminal ke variables se be-asar | `tests/test_config.py` | `LAB_TRUST_XCLIENT` wala masla (28 Dec) |

Tests: 162 se 186 (`test_gmail.py`: nakli Google se poora raasta, Pub/Sub aur service account bhi).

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
