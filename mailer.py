import os, smtplib, threading
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr


def _load_env():
    """Read settings from a .env file next to this script, if there is one."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()


def _send(msg):
    host = os.environ.get("SMTP_HOST")
    try:
        if not host:  # development mode: show the email in the terminal instead
            print(f"\n--- EMAIL (SMTP not configured) ---\nTo: {msg['To']}\n"
                  f"Subject: {msg['Subject']}\n\n{msg.get_content()}---\n")
            return
        port = int(os.environ.get("SMTP_PORT", "587"))
        smtp = smtplib.SMTP_SSL(host, port, timeout=15) if port == 465 else smtplib.SMTP(host, port, timeout=15)
        with smtp as s:
            if port != 465:
                s.starttls()
            if os.environ.get("SMTP_USER"):
                s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
            s.send_message(msg)
        print(f"Email sent to {msg['To']}")
    except Exception as e:  # never let a mail problem break a booking
        print("Email failed:", e)


def send_email(to, subject, body):
    sender = os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER") or "bookings@example.com"
    name, addr = parseaddr(sender)
    user = os.environ.get("SMTP_USER")
    if user and os.environ.get("SMTP_HOST", "").endswith("gmail.com"):
        addr = user  # Gmail only accepts mail sent as the account that logged in
    msg = EmailMessage()
    msg["From"] = formataddr((name, addr)) if name else addr  # quotes the display name properly
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=addr.split("@")[-1])
    msg.set_content(body)
    threading.Thread(target=_send, args=(msg,), daemon=True).start()    