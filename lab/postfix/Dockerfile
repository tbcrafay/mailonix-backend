# Lab Postfix (B4, Tareeqa 2): company ke apne mail server ki naqal, laptop par. Sirf rehearsal.
FROM debian:bookworm-slim
RUN apt-get update \
 && echo "postfix postfix/main_mailer_type select No configuration" | debconf-set-selections \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends postfix ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && cp /usr/share/postfix/main.cf.debian /etc/postfix/main.cf 2>/dev/null || true
COPY configure.sh entrypoint.sh /usr/local/bin/
RUN sed -i 's/\r$//' /usr/local/bin/configure.sh /usr/local/bin/entrypoint.sh \
 && chmod +x /usr/local/bin/configure.sh /usr/local/bin/entrypoint.sh
EXPOSE 25 26 10026
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
