import smtplib
import ssl
from email.message import EmailMessage


def configured(app):
    return bool(app.config["SMTP_HOST"] and app.config["SMTP_FROM"])


def send(app, to, subject, body, attachment=None):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = app.config["SMTP_FROM"], to, subject
    msg.set_content(body)
    if attachment:
        name, data = attachment
        msg.add_attachment(data, maintype="application", subtype="gzip", filename=name)
    with smtplib.SMTP(app.config["SMTP_HOST"], app.config["SMTP_PORT"], timeout=20) as s:
        if app.config["SMTP_TLS"]:
            s.starttls(context=ssl.create_default_context())
        if app.config["SMTP_USER"]:
            s.login(app.config["SMTP_USER"], app.config["SMTP_PASSWORD"])
        s.send_message(msg)
