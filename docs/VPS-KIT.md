# VPS kit: Tareeqa 2 asli company server par (B4)

Yeh tab ke liye hai jab koi company apne Postfix ke saath Mailonix lagana chahe. Code mein kuch nahi badalta:
sirf `.env`, `scripts/tenants.py` aur company ke Postfix ki settings. Lab mein yahi sab `lab/postfix/` aur
`docker-compose.yml` (profile `postfix`) kar rahe hain, is liye pehle wahan chala kar dekh lo.

```
Internet --25--> company Postfix --content_filter + XFORWARD--> Mailonix :2525 --> company Postfix :10026 --> mailboxes
```

## 1. Mailonix wali machine

1. Code, venv, PostgreSQL (lab jaisa). `alembic upgrade head`.
2. `.env`:

   | Setting | Value |
   | --- | --- |
   | `SMTP_MODE` | `live` |
   | `SMTP_LISTEN_HOST` | woh IP jahan se company ka Postfix pahunche (private network/VPN; internet par khula nahi) |
   | `SMTP_HOSTNAME` | is machine ka naam, maslan `mailonix.acme.com` |
   | `LAB_TRUST_XCLIENT` | `false` |
   | `XFORWARD_TRUSTED_IPS` | company ke Postfix ka IP |
   | `DELIVERY` | `smtp` |
   | `SMTP_RELAY_HOST` / `SMTP_RELAY_PORT` | company Postfix ka wapsi wala darwaza, maslan `10.0.0.5` / `10026` |
   | `SMTP_REJECT_MODE` | `auto` (default): company Postfix (trusted IP) se aayi email par block = quarantine. Before-queue (step 3b) ho to `reject` |
   | `SMTP_TLS_CERT_FILE` / `SMTP_TLS_KEY_FILE` | live mode mein lazmi (B5). Sirf private network ho to self-signed bhi chalega (`scripts/make_lab_cert.py`) |
   | `SMTP_TEMPFAIL_ON_DELIVERY_ERROR` | `true` |
   | `ENCRYPTION_KEY` | nayi chabi (laptop wali nahi) |

3. Company aur us ke domains:
   ```
   python scripts/tenants.py --add-domain acme.com --org acme --org-name "Acme" --verified
   ```
   `--verified` sirf tab jab tasdeeq ho chuki ke domain usi company ka hai (aage portal mein DNS TXT record se).
4. Kai companies ek Mailonix par hon aur har ek ka Postfix alag ho to har company ka raasta:
   ```
   python scripts/tenants.py --route acme --host 10.0.0.5 --port 10026
   ```
5. `python -m mailonix.gateway.smtp_server`. `SMTP_MODE=live` mein proxy pehle jaanch karta hai; koi shart poori
   na ho to wajah likh kar band ho jata hai.

## 2. Company ka Postfix (after-queue, default)

`lab/postfix/configure.sh` wahi qadam hain; asli server par values badal kar:

```
# main.cf
content_filter = mailonix:[MAILONIX_IP]:2525

# master.cf: Mailonix ko bhejne wala transport
mailonix  unix  -  -  n  -  10  smtp
  -o smtp_send_xforward_command=yes
  -o disable_mime_output_conversion=yes
  -o smtp_generic_maps=

# master.cf: wapsi ka darwaza. Yahan content_filter BAND (warna chakkar)
10.0.0.5:10026  inet  n  -  n  -  10  smtpd
  -o content_filter=
  -o receive_override_options=no_unknown_recipient_checks,no_header_body_checks,no_milters
  -o smtpd_helo_restrictions=
  -o smtpd_client_restrictions=
  -o smtpd_sender_restrictions=
  -o smtpd_relay_restrictions=
  -o mynetworks=MAILONIX_IP/32
  -o smtpd_recipient_restrictions=permit_mynetworks,reject
  -o smtpd_authorized_xforward_hosts=MAILONIX_IP/32
  -o smtpd_peername_lookup=no
```
(`smtpd_peername_lookup=no`: wapsi par Mailonix ka naam DNS se poochna bekaar hai; lab mein yeh har email par ~1 s
le raha tha.)

`postfix check && postfix reload`. Firewall: 2525 sirf company Postfix se Mailonix tak, 10026 sirf Mailonix se Postfix tak.

## 3b. Before-queue (ikhtiyari, 550 wala)

Block par bhejne wale ko seedha 550 milta hai, lekin har email par bhejne wala scan tak intezar karta hai aur
Mailonix band ho to email nahi aati. Is liye default nahi. Chahiye to `content_filter` hata kar port 25 wale `smtpd`
par:
```
  -o smtpd_proxy_filter=[MAILONIX_IP]:2525
  -o smtpd_proxy_timeout=120s
```
aur Mailonix ke `.env` mein `SMTP_REJECT_MODE=reject` (`auto` company ke Postfix ko relay maan kar quarantine karta,
kyunke Mailonix after-queue aur before-queue mein farq nahi dekh sakta). Agar isi Mailonix par koi after-queue company
bhi ho to `reject` mat karo. After-queue ke saath `reject` kabhi nahi: Postfix email le
chuka hota hai, 550 par woh bhejne wale ko bounce bhejta hai (jo aksar jaali address hota hai = backscatter).

## 4. Jaanch

1. Bahar se ek email bhejo. Company Postfix ke log mein `relay=MAILONIX_IP[...]:2525 ... status=sent`, phir
   `relay=... status=sent` mailbox server ki taraf.
2. Mailonix log mein `accepted id=... ip=<bhejne wale ka asli IP> (xforward)`. `(peer)` dikhe to XFORWARD nahi aa
   raha: `XFORWARD_TRUSTED_IPS` aur `smtp_send_xforward_command` dekho.
3. Mailonix band karo, email bhejo: Postfix log mein `status=deferred`. Mailonix chalao, `postqueue -f`: email pahunch jati hai.
4. Mailbox mein email ke upar `Received: ... (Mailonix)` aur `X-Mailonix-Verdict`.

## Wapas pehle jaisa

Postfix ke `main.cf` se `content_filter` hata kar `postfix reload`. Email Mailonix ke baghair seedha jane lagti hai.
