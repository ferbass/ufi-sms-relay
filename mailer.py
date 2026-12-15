"""Email sending for SMS forwarding, using the SMTP account saved on the admin page."""
import smtplib
from email.message import EmailMessage


def smtp_configured(settings):
    return bool(settings.get("smtp_host") and settings.get("smtp_from"))


def send_email(settings, to_address, subject, body):
    """Send one plain-text email. Raises an exception with the reason on failure."""
    host = settings.get("smtp_host", "")
    port = int(settings.get("smtp_port") or 587)
    user = settings.get("smtp_user", "")
    password = settings.get("smtp_password", "")

    message = EmailMessage()
    message["From"] = settings.get("smtp_from") or user
    message["To"] = to_address
    message["Subject"] = subject
    message.set_content(body)

    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=15)
    else:
        server = smtplib.SMTP(host, port, timeout=15)
    try:
        if port != 465:
            server.ehlo()
            if server.has_extn("starttls"):
                server.starttls()
                server.ehlo()
        if user:
            server.login(user, password)
        server.send_message(message)
    finally:
        try:
            server.quit()
        except Exception:
            pass
