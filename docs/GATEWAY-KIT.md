# Gateway kit: Tareeqa 1 asli dunya mein (B5)

Yeh tab ke liye hai jab koi company Mailonix ko apne domain ka MX banana chahe. Code mein kuch nahi badalta: `.env`,
`scripts/tenants.py`, company ka DNS, aur Google / Microsoft admin ki settings. Rehearsal ke qadam README mein hain.

```
Internet --25 (STARTTLS)--> Mailonix (MX) --STARTTLS--> Google Workspace / Microsoft 365 --> inbox
```

Kharcha: VPS (public IP, port 25 khula), domain, aur company ka Workspace / M365. Abhi nahi (28 Dec ka faisla).

## 1. Mailonix wali machine (VPS)

1. Code, venv, PostgreSQL. `alembic upgrade head`.
2. Asli TLS cert (maslan Let's Encrypt) us naam ka jo MX mein hoga, maslan `mx1.mailonix.com`.
3. `.env`:

   | Setting | Value |
   | --- | --- |
   | `SMTP_MODE` | `live` |
   | `SMTP_LISTEN_HOST` / `SMTP_LISTEN_PORT` | `0.0.0.0` / `25` (ya Docker/firewall se 25 → 2525) |
   | `SMTP_HOSTNAME` | `mx1.mailonix.com` (cert wala naam) |
   | `SMTP_TLS_CERT_FILE` / `SMTP_TLS_KEY_FILE` | cert aur key |
   | `SMTP_REQUIRE_STARTTLS` | `false` (kuch purane servers TLS nahi karte); sakhti chahiye to `true` |
   | `LAB_TRUST_XCLIENT` | `false` |
   | `XFORWARD_TRUSTED_IPS` | sirf Tareeqa 2 wali companies ke Postfix (na hon to koi aisa IP jo kabhi connect na kare) |
   | `SMTP_REJECT_MODE` | `auto` |
   | `ENCRYPTION_KEY` | nayi chabi (domain tokens isi se bante hain; badli to TXT dobara) |
   | `DELIVERY` | `smtp` ya har company ka apna raasta (`tenants.py --route`) |

4. Company aur domain:
   ```
   python scripts/tenants.py --add-domain acme.com --org acme --org-name "Acme"
   ```
   Yeh TXT record batata hai. Company DNS mein lagaye, phir:
   ```
   python scripts/tenants.py --check-domain acme.com
   ```
5. Company ka raasta:
   - Google Workspace: `python scripts/tenants.py --route acme --host aspmx.l.google.com --port 25 --tls starttls`
   - Microsoft 365: `python scripts/tenants.py --route acme --host acme-com.mail.protection.outlook.com --port 25 --tls starttls`
     (asal naam M365 admin center mein domain ke MX record mein likha hota hai)
6. `python -m mailonix.gateway.smtp_server`. Live jaanch koi shart poori na ho to wajah likh kar band ho jata hai.

## 2. Company ka DNS

| Record | Value |
| --- | --- |
| MX | `10 mx1.mailonix.com` (Mailonix). Doosra MX seedha Google/Microsoft ko **nahi** (bypass, D3 7a) |
| TXT (domain par) | `mailonix-verify=...` (`tenants.py --txt acme.com`) |
| A (`mx1.mailonix.com`) | Mailonix VPS ka IP. VPS provider se PTR (reverse DNS) bhi yahi naam |

MX badalne se pehle TTL chhota kar lo, taake galti ho to jaldi wapas ho sake.

## 3a. Google Workspace admin

Admin console → Apps → Google Workspace → Gmail → Spam, Phishing and Malware → **Inbound gateway**:

| Option | Kya karna |
| --- | --- |
| Gateway IPs | Mailonix VPS ka public IP (private IP nahi chalta) |
| Automatically detect external IP | On: Gmail `Received:` headers se asli bhejne wala IP nikalta hai (SPF, spam) |
| Reject all mail not from gateway IPs | On: Mailonix ko bypass kar ke seedha Google ko bheji email reject |
| Require TLS for connections from the email gateways | On (Mailonix STARTTLS karta hai) |

Gmail gateway se aayi email par khud SPF/DMARC enforce nahi karta, is liye Mailonix ki jaanch asal hai.
Tabdeeli mein 24 ghante tak lag sakte hain.

## 3b. Microsoft 365 admin

1. Exchange admin center → Mail flow → Connectors → naya connector: **Partner organization → Office 365**.
   Pehchaan: Mailonix ka IP (ya cert ka naam), aur "sirf isi se aayi email qubool" (RestrictDomainsToIPAddresses /
   RestrictDomainsToCertificate).
2. Microsoft Defender portal → **Enhanced Filtering for Connectors** (skip listing) isi connector par on.
   Iske baghair M365 ko har email Mailonix se aayi lagti hai, asli bhejne wala nahi.

## 4. Jaanch

1. Bahar (maslan apni Gmail) se `ali@acme.com` ko email bhejo.
2. Mailonix log: `accepted ... ip=<Google ka IP> (peer) tls`, phir `delivered`.
3. Inbox mein email ke upar `Received: ... by mx1.mailonix.com (Mailonix)` aur `X-Mailonix-Verdict`.
4. Google admin: email log search mein email "gateway" se aayi dikhe; SPF bhejne wale ke asli IP par.
5. `acme.com` ke ilawa kisi domain ko bhejo: Mailonix RCPT par 550 (open relay nahi). Open relay test site se bhi.
6. Mailonix band karo, email bhejo: bhejne wala dobara koshish karta hai; Mailonix chalao, email aa jati hai.

## Wapas pehle jaisa

MX dobara Google / Microsoft ka kar do aur Google mein "Reject all mail not from gateway IPs" band (warna email
reject hogi). DNS TTL ke baad email seedha jane lagti hai.
