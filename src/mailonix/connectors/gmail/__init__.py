"""Tareeqa 3: Gmail API connector (B2b). Design: "D1: Tareeqa 3 (Gmail API connector) ka design" PDF.

    oauth.py      GmailAuth: client JSON, PKCE, loopback (rehearsal), token refresh
    client.py     GmailClient: Gmail API ki patli tah (httpx)
    sources.py    ChangeSource: PollingSource (rehearsal) / PubSubHub + PubSubSource (live)
    ingestor.py   GmailIngestor: history se nayi emails -> core ka darwaza (IngestService)
    actions.py    GmailActionAdapter: faisla -> label / spam
    mailboxes.py  MailboxRepo: jure hue mailboxes (DB)
    worker.py     MailboxWorker + runner: python -m mailonix.connectors.gmail
"""
