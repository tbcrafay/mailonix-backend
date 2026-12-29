#!/bin/sh
# Lab Postfix ki settings (B4, Tareeqa 2). Docker entrypoint isay chalata hai; asli company server par yahi
# qadam haath se (docs/VPS-KIT.md). Sab values env se, code/config mein kuch pakka nahi.
#
#   LAB_DOMAINS         kin domains ki email yeh Postfix leta hai (company ke domains), space se alag
#   MAILONIX_FILTER     Mailonix ka SMTP darwaza, maslan [host.docker.internal]:2525
#   RELAYHOST           scan ke baad email kahan (lab: [mailpit]:1025; asli: company ka mailbox server)
#   LAB_NETWORKS        kin networks par bharosa (Mailonix ka wapsi wala IP, replay ka XCLIENT)
#   REINJECT_LISTEN     wapsi ka darwaza (Mailonix yahan wapas deta hai), maslan 0.0.0.0:10026
#   BEFORE_QUEUE_PORT   before-queue (550 wala) darwaza, maslan 26. Khaali = band
#   MYHOSTNAME          is Postfix ka naam
set -eu

: "${LAB_DOMAINS:=ssuet-lab.test beta-lab.test}"
: "${MAILONIX_FILTER:=[host.docker.internal]:2525}"
: "${RELAYHOST:=[mailpit]:1025}"
: "${LAB_NETWORKS:=127.0.0.0/8 [::1]/128 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16}"
: "${REINJECT_LISTEN:=0.0.0.0:10026}"
: "${BEFORE_QUEUE_PORT:=26}"
: "${MYHOSTNAME:=postfix.ssuet-lab.test}"
: "${MAILLOG_FILE:=/dev/stdout}"

pc() { postconf -e "$@"; }
NETS_COMMA=$(echo "${LAB_NETWORKS}" | tr -s ' ' ',')    # master.cf (-P) mein khaali jagah nahi chalti

# --- aam: yeh Postfix company ka MX hai; apne paas mailbox nahi, sab aage relay ---
pc "myhostname = ${MYHOSTNAME}"
pc "mydestination ="
pc "relay_domains = ${LAB_DOMAINS}"
pc "mynetworks = ${LAB_NETWORKS}"
pc "relayhost = ${RELAYHOST}"
# MX darwaze (25, 26) sirf company ke domains ki email lete hain, kisi ke liye bhi bahar relay nahi
pc "smtpd_relay_restrictions = reject_unauth_destination"
pc "smtpd_recipient_restrictions = reject_unauth_destination"
pc "smtpd_authorized_xclient_hosts = ${LAB_NETWORKS}"     # sirf lab: replay asli IP bata sake
pc "smtp_tls_security_level = may"
pc "smtpd_tls_security_level = may"
pc "compatibility_level = 3.6"
pc "maillog_file = ${MAILLOG_FILE}"
pc "inet_protocols = ipv4"
# Har connection par bhejne wale ke IP ka naam DNS se (reverse DNS) na poochho. Docker ke andar yeh har
# connection par ~1 s le raha tha (29 Dec, Rafay ki machine: connect 1020-1120 ms). Naam phir "unknown".
pc "smtpd_peername_lookup = no"
# Container mein chroot nahi (warna chroot ke andar DNS/hosts files chahiyen: "mailpit" ka naam na milta)
postconf -F '*/*/chroot = n'

# --- Tareeqa 2 (a) after-queue (default): Postfix pehle email le leta hai (250), phir Mailonix ko deta hai ---
pc "content_filter = mailonix:${MAILONIX_FILTER}"

# Mailonix ko bhejne wala transport. XFORWARD: asli bhejne wale ka IP/HELO Mailonix tak (SPF ke liye).
# 451 aaye to email Postfix ki qatar mein rehti hai aur baad mein dobara jati hai.
postconf -M "mailonix/unix=mailonix unix - - n - 10 smtp"
postconf -P "mailonix/unix/smtp_send_xforward_command=yes" \
            "mailonix/unix/disable_mime_output_conversion=yes" \
            "mailonix/unix/smtp_generic_maps=" \
            "mailonix/unix/smtp_tls_security_level=none" \
            "mailonix/unix/max_use=20"

# Wapsi ka darwaza: Mailonix scan ke baad yahan deta hai. Yahan content_filter BAND (warna chakkar).
postconf -M "${REINJECT_LISTEN}/inet=${REINJECT_LISTEN} inet n - n - 10 smtpd"
postconf -P "${REINJECT_LISTEN}/inet/content_filter=" \
            "${REINJECT_LISTEN}/inet/receive_override_options=no_unknown_recipient_checks,no_header_body_checks,no_milters" \
            "${REINJECT_LISTEN}/inet/smtpd_helo_restrictions=" \
            "${REINJECT_LISTEN}/inet/smtpd_client_restrictions=" \
            "${REINJECT_LISTEN}/inet/smtpd_sender_restrictions=" \
            "${REINJECT_LISTEN}/inet/smtpd_relay_restrictions=" \
            "${REINJECT_LISTEN}/inet/smtpd_recipient_restrictions=permit_mynetworks,reject" \
            "${REINJECT_LISTEN}/inet/smtpd_authorized_xforward_hosts=${NETS_COMMA}"

# --- Tareeqa 2 (b) before-queue (switch): email Postfix ki qatar mein jaane se pehle Mailonix dekhta hai.
# Block par Mailonix 550 deta hai aur bhejne wale ko seedha wahi milta hai (backscatter nahi).
if [ -n "${BEFORE_QUEUE_PORT}" ]; then
  postconf -M "${BEFORE_QUEUE_PORT}/inet=${BEFORE_QUEUE_PORT} inet n - n - 10 smtpd"
  postconf -P "${BEFORE_QUEUE_PORT}/inet/content_filter=" \
              "${BEFORE_QUEUE_PORT}/inet/smtpd_proxy_filter=${MAILONIX_FILTER}" \
              "${BEFORE_QUEUE_PORT}/inet/smtpd_proxy_timeout=120s" \
              "${BEFORE_QUEUE_PORT}/inet/smtpd_client_connection_count_limit=10"
fi

postconf -n | sed 's/^/  /'
