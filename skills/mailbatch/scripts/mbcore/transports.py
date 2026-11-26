"""Delivery transports. Credentials come ONLY from environment variables.

  smtp      MB_SMTP_HOST MB_SMTP_PORT MB_SMTP_USER MB_SMTP_PASS [MB_SMTP_SECURITY=starttls|ssl|none]
  resend    RESEND_API_KEY
  sendgrid  SENDGRID_API_KEY
  postmark  POSTMARK_SERVER_TOKEN
  eml       writes .eml files (import into any mail client)
  dryrun    no network, nothing leaves the machine
"""
import json
import os
import smtplib
import ssl
import urllib.error
import urllib.request
from email.utils import parseaddr


class TransientError(Exception):
    pass


class PermanentError(Exception):
    pass


class AuthError(PermanentError):
    pass


def _parts(msg):
    t = msg.get_body(("plain",))
    h = msg.get_body(("html",))
    return (t.get_content() if t else ""), (h.get_content() if h else "")


class DryRunTransport:
    name = "dryrun"

    def send(self, msg):
        return "dry-" + msg["Message-ID"].strip("<>").split("@")[0]

    def close(self):
        pass


class EMLTransport:
    name = "eml"

    def __init__(self, outdir=None):
        from .util import resolve_dir
        self.outdir = outdir or os.path.join(resolve_dir(), "eml")
        os.makedirs(outdir, exist_ok=True)

    def send(self, msg):
        mid = msg["Message-ID"].strip("<>")
        safe = msg["To"].replace("@", "_at_").replace("/", "_")
        with open(os.path.join(self.outdir, "%s_%s.eml" % (safe, mid.split("@")[0][-6:])), "wb") as f:
            f.write(bytes(msg))
        return mid

    def close(self):
        pass


class SMTPTransport:
    name = "smtp"

    def __init__(self):
        self.host = os.environ.get("MB_SMTP_HOST")
        if not self.host:
            raise AuthError("MB_SMTP_HOST not set (see references/transports.md)")
        self.port = int(os.environ.get("MB_SMTP_PORT", "587"))
        self.user = os.environ.get("MB_SMTP_USER", "")
        self.pw = os.environ.get("MB_SMTP_PASS", "")
        self.security = os.environ.get("MB_SMTP_SECURITY", "ssl" if self.port == 465 else "starttls").lower()
        self.srv = None

    def _connect(self):
        ctx = ssl.create_default_context()
        if self.security == "ssl":
            srv = smtplib.SMTP_SSL(self.host, self.port, timeout=30, context=ctx)
        else:
            srv = smtplib.SMTP(self.host, self.port, timeout=30)
            srv.ehlo()
            if self.security == "starttls":
                srv.starttls(context=ctx)
                srv.ehlo()
        if self.user:
            try:
                srv.login(self.user, self.pw)
            except smtplib.SMTPAuthenticationError as e:
                raise AuthError("SMTP auth failed: %s" % (e.smtp_error or e))
        self.srv = srv

    def send(self, msg):
        try:
            if self.srv is None:
                self._connect()
            self.srv.send_message(msg)
            return msg["Message-ID"].strip("<>")
        except AuthError:
            raise
        except smtplib.SMTPRecipientsRefused as e:
            codes = [v[0] for v in e.recipients.values()]
            self.close()
            if all(500 <= c < 600 for c in codes):
                raise PermanentError("recipient refused: %s" % e.recipients)
            raise TransientError("recipient deferred: %s" % e.recipients)
        except smtplib.SMTPResponseException as e:
            self.close()
            err = "%s %s" % (e.smtp_code, (e.smtp_error or b"").decode(errors="replace")[:120])
            if 500 <= e.smtp_code < 600:
                raise PermanentError(err)
            raise TransientError(err)
        except (smtplib.SMTPException, OSError, TimeoutError) as e:
            self.close()
            raise TransientError(str(e)[:150])

    def close(self):
        if self.srv is not None:
            try:
                self.srv.quit()
            except Exception:
                pass
            self.srv = None


class _HTTP:
    url = ""
    env = ""

    def __init__(self):
        self.key = os.environ.get(self.env)
        if not self.key:
            raise AuthError("%s not set (see references/transports.md)" % self.env)

    def _post(self, payload, headers):
        data = json.dumps(payload).encode()
        req = urllib.request.Request(self.url, data=data, headers=dict(headers, **{"Content-Type": "application/json"}))
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read().decode() or "{}"
                return r.status, r.headers, (json.loads(body) if body.strip().startswith("{") else {})
        except urllib.error.HTTPError as e:
            txt = e.read().decode(errors="replace")[:200]
            if e.code in (401, 403):
                raise AuthError("HTTP %s: %s" % (e.code, txt))
            if e.code == 429 or e.code >= 500:
                raise TransientError("HTTP %s: %s" % (e.code, txt))
            raise PermanentError("HTTP %s: %s" % (e.code, txt))
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise TransientError(str(e)[:150])

    def close(self):
        pass


class ResendTransport(_HTTP):
    name, url, env = "resend", "https://api.resend.com/emails", "RESEND_API_KEY"

    def send(self, msg):
        t, h = _parts(msg)
        p = {"from": msg["From"], "to": [msg["To"]], "subject": msg["Subject"], "text": t}
        if h:
            p["html"] = h
        if msg["Reply-To"]:
            p["reply_to"] = msg["Reply-To"]
        hd = {k: msg[k] for k in ("List-Unsubscribe", "List-Unsubscribe-Post") if msg[k]}
        if hd:
            p["headers"] = hd
        _, _, body = self._post(p, {"Authorization": "Bearer " + self.key})
        return body.get("id", "")


class SendGridTransport(_HTTP):
    name, url, env = "sendgrid", "https://api.sendgrid.com/v3/mail/send", "SENDGRID_API_KEY"

    def send(self, msg):
        t, h = _parts(msg)
        n, a = parseaddr(msg["From"])
        content = [{"type": "text/plain", "value": t or " "}]
        if h:
            content.append({"type": "text/html", "value": h})
        p = {
            "personalizations": [{"to": [{"email": msg["To"]}]}],
            "from": {"email": a, **({"name": n} if n else {})},
            "subject": msg["Subject"],
            "content": content,
        }
        if msg["Reply-To"]:
            p["reply_to"] = {"email": parseaddr(msg["Reply-To"])[1]}
        hd = {k: msg[k] for k in ("List-Unsubscribe", "List-Unsubscribe-Post") if msg[k]}
        if hd:
            p["headers"] = hd
        _, headers, _ = self._post(p, {"Authorization": "Bearer " + self.key})
        return headers.get("X-Message-Id", "")


class PostmarkTransport(_HTTP):
    name, url, env = "postmark", "https://api.postmarkapp.com/email", "POSTMARK_SERVER_TOKEN"

    def send(self, msg):
        t, h = _parts(msg)
        p = {"From": msg["From"], "To": msg["To"], "Subject": msg["Subject"], "TextBody": t, "MessageStream": "outbound"}
        if h:
            p["HtmlBody"] = h
        if msg["Reply-To"]:
            p["ReplyTo"] = msg["Reply-To"]
        hd = [{"Name": k, "Value": msg[k]} for k in ("List-Unsubscribe", "List-Unsubscribe-Post") if msg[k]]
        if hd:
            p["Headers"] = hd
        _, _, body = self._post(p, {"X-Postmark-Server-Token": self.key})
        return body.get("MessageID", "")


REGISTRY = {
    "smtp": SMTPTransport,
    "resend": ResendTransport,
    "sendgrid": SendGridTransport,
    "postmark": PostmarkTransport,
    "eml": EMLTransport,
    "dryrun": DryRunTransport,
}
NO_ATTACHMENTS = {"resend", "sendgrid", "postmark"}


def make(name):
    if name not in REGISTRY:
        raise SystemExit("unknown transport '%s'. choose: %s" % (name, ", ".join(sorted(REGISTRY))))
    return REGISTRY[name]()
