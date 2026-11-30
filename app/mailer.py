"""Optional SMTP transport. No message is silently accepted when SMTP is absent."""
from email.message import EmailMessage
import smtplib
import ssl


def send_security_email(*, host: str, port: int, username: str, password: str,
                        sender: str, recipient: str, subject: str, body: str,
                        starttls: bool = True, timeout: float = 10.0) -> None:
    if not host or not sender:
        raise RuntimeError("smtp_not_configured")
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    if (username or password) and not starttls:
        raise RuntimeError("smtp_auth_requires_starttls")
    context = ssl.create_default_context()
    with smtplib.SMTP(host, port, timeout=timeout) as smtp:
        smtp.ehlo()
        if starttls:
            smtp.starttls(context=context)
            smtp.ehlo()
        if username:
            smtp.login(username, password)
        smtp.send_message(message)
