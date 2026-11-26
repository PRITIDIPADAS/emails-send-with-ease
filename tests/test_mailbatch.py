import json
import os
import socketserver
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "skills", "mailbatch", "scripts"))

from mbcore import batching, crush, ingest, personalize, sender, template  # noqa: E402
from mbcore.message import build_message, render_row  # noqa: E402
from mbcore.store import Store  # noqa: E402

CAMPAIGN = {
    "from": "Jane <jane@acme.test>",
    "vars": {"sender_name": "Jane"},
    "compliance": {"type": "outreach", "require_unsubscribe": True,
                   "unsubscribe_mailto": "stop@acme.test", "postal_address": "1 Main St"},
}


def make_store(rows):
    d = tempfile.mkdtemp()
    s = Store(d)
    ingest.load_into_store(s, rows)
    return s, d


def fmt_rows(text):
    return ingest.detect_and_parse(text)


class IngestTests(unittest.TestCase):
    def test_formats(self):
        f, rows = fmt_rows("name,email,company\nAda,ada@x.org,Analytical\nBob,bob@x.org,Acme\n")
        self.assertEqual(f, "csv")
        self.assertEqual(rows[0]["fields"]["company"], "Analytical")
        f, rows = fmt_rows("| Name | Email |\n|---|---|\n| Ann Lee | ann@x.org |\n")
        self.assertEqual(f, "markdown-table")
        self.assertEqual(rows[0]["fields"]["first_name"], "Ann")
        f, rows = fmt_rows('[{"email":"j@x.org","name":"Jo"}]')
        self.assertEqual(f, "json")
        f, rows = fmt_rows("email: a@x.org\nname: A\n\nemail: b@x.org\nname: B\n")
        self.assertEqual(f, "key-value-blocks")
        self.assertEqual(len(rows), 2)
        f, rows = fmt_rows("- Bob Smith <bob@acme.com>\n- [Carol](mailto:carol@acme.com)\nplain dave@acme.com here")
        self.assertEqual([r["email"] for r in rows], ["bob@acme.com", "carol@acme.com", "dave@acme.com"])
        self.assertEqual(rows[0]["name"], "Bob Smith")
        self.assertEqual(rows[1]["name"], "Carol")

    def test_dedupe_invalid_typo(self):
        s, _ = make_store(fmt_rows("a@x.org\nA@x.org\nbad@nodot\nz@gmial.com\ninfo@x.org\n")[1])
        c = s.counts()
        self.assertEqual(c.get("pending"), 3)
        self.assertEqual(c.get("invalid"), 1)
        self.assertEqual(len(s.cache_get("duplicates")), 1)
        self.assertIn("z@gmial.com", crush.retrieve(s, "typos"))

    def test_gmail_canon(self):
        d = tempfile.mkdtemp()
        s = Store(d)
        res = ingest.load_into_store(s, fmt_rows("a.b+x@gmail.com\nab@gmail.com\n")[1], canon_gmail=True)
        self.assertEqual(res["added"], 1)


class TemplateTests(unittest.TestCase):
    def test_render(self):
        out, miss = template.render("Hi {{first_name|there}}, {{company}}", {"company": "Acme"})
        self.assertEqual(out, "Hi there, Acme")
        out, miss = template.render("{{x}}", {})
        self.assertEqual(miss, {"x"})
        out, _ = template.render("{{#if a}}yes{{else}}no{{/if}}|{{#unless a}}U{{/unless}}", {"a": "1"})
        self.assertEqual(out, "yes|")
        out, _ = template.render("{{n|title}}", {"n": "ada lovelace"})
        self.assertEqual(out, "Ada Lovelace")

    def test_spintax_deterministic(self):
        a = template.render("[[A|B|C|D]]", {}, seed="x@y.z")[0]
        b = template.render("[[A|B|C|D]]", {}, seed="x@y.z")[0]
        self.assertEqual(a, b)
        seen = {template.render("[[A|B|C|D]]", {}, seed="u%d" % i)[0] for i in range(40)}
        self.assertGreater(len(seen), 1)

    def test_front_matter(self):
        meta, body = template.parse_template("---\nsubjects:\n  - One\n  - Two\nformat: text\n---\nHello\n")
        self.assertEqual(meta["subjects"], ["One", "Two"])
        self.assertEqual(meta["format"], "text")
        self.assertEqual(body.strip(), "Hello")

    def test_html_escape(self):
        self.assertNotIn("<script>", template.text_to_html("<script>alert(1)</script>"))


class BatchTests(unittest.TestCase):
    def test_domain_spread(self):
        rows = fmt_rows("\n".join(["u%d@g.com" % i for i in range(6)] + ["v%d@h.com" % i for i in range(6)]))[1]
        s, _ = make_store(rows)
        batching.plan(s, 4)
        b1 = [r["email"].split("@")[1] for r in s.q("SELECT email FROM recipients WHERE batch=1")]
        self.assertEqual(sorted(set(b1)), ["g.com", "h.com"])  # mixed, not all one domain


def render_all(s, tpl="Hi {{first_name|there}}\n", subj="S {{first_name|there}}"):
    meta = {"subject": subj}
    for r in s.q("SELECT * FROM recipients WHERE status='pending'"):
        o = render_row(r, CAMPAIGN, meta, tpl)
        s.x("UPDATE recipients SET subject=?, body_text=?, body_html=?, status='ready', batch=1 WHERE id=?",
            (o["subject"], o["body_text"], o["body_html"], r["id"]))


class SendTests(unittest.TestCase):
    def test_dryrun_idempotent(self):
        s, _ = make_store(fmt_rows("\n".join("u%d@x.org" % i for i in range(20)))[1])
        render_all(s)
        st = sender.run_send(s, CAMPAIGN, "dryrun", workers=6)
        self.assertEqual(st["sent"], 20)
        st2 = sender.run_send(s, CAMPAIGN, "dryrun", workers=6)
        self.assertEqual(st2["sent"], 0)  # nothing is ever sent twice
        self.assertEqual(s.sent_today(), 20)

    def test_suppression_and_cap(self):
        s, _ = make_store(fmt_rows("a@x.org\nb@x.org\nc@x.org\n")[1])
        render_all(s)
        s.suppress("b@x.org", "unsub")  # suppress() also flips ready? only pending/ready/failed -> yes
        st = sender.run_send(s, CAMPAIGN, "dryrun", daily_cap=1)
        self.assertEqual(st["sent"], 1)
        self.assertEqual(s.one("SELECT status FROM recipients WHERE email='b@x.org'")["status"], "suppressed")

    def test_preflight(self):
        self.assertTrue(sender.preflight({"from": "a@b.c", "compliance": {}}, "smtp", True))
        self.assertTrue(sender.preflight(CAMPAIGN, "smtp", False))
        self.assertEqual(sender.preflight(CAMPAIGN, "smtp", True), [])

    def test_crash_recovery_marks_unknown(self):
        s, _ = make_store(fmt_rows("a@x.org\n")[1])
        render_all(s)
        s.x("UPDATE recipients SET status='sending'")
        st = sender.run_send(s, CAMPAIGN, "dryrun")
        self.assertEqual(st["sent"], 0)
        self.assertEqual(s.counts().get("unknown"), 1)
        st = sender.run_send(s, CAMPAIGN, "dryrun", resend_unknown=True)
        self.assertEqual(st["sent"], 1)

    def test_message_headers(self):
        s, _ = make_store(fmt_rows("a@x.org\n")[1])
        render_all(s)
        m = build_message(s.one("SELECT * FROM recipients"), CAMPAIGN)
        self.assertIn("mailto:stop@acme.test", m["List-Unsubscribe"])
        self.assertIn("1 Main St", m.get_body(("plain",)).get_content())


class _SMTP(socketserver.StreamRequestHandler):
    received = []
    reject = set()

    def handle(self):
        w = lambda t: self.wfile.write((t + "\r\n").encode())
        w("220 stub ESMTP")
        rcpt = None
        data = False
        buf = []
        while True:
            line = self.rfile.readline()
            if not line:
                return
            ln = line.decode().rstrip("\r\n")
            if data:
                if ln == ".":
                    data = False
                    _SMTP.received.append((rcpt, "\n".join(buf)))
                    buf = []
                    w("250 ok queued")
                else:
                    buf.append(ln)
                continue
            u = ln.upper()
            if u.startswith("EHLO") or u.startswith("HELO"):
                w("250 stub")
            elif u.startswith("MAIL"):
                w("250 ok")
            elif u.startswith("RCPT"):
                rcpt = ln.split("<")[1].split(">")[0]
                w("550 no such user" if rcpt in _SMTP.reject else "250 ok")
            elif u.startswith("DATA"):
                data = True
                w("354 go")
            elif u.startswith("RSET"):
                w("250 ok")
            elif u.startswith("QUIT"):
                w("221 bye")
                return
            else:
                w("250 ok")


class SMTPTests(unittest.TestCase):
    def test_real_smtp_and_hard_bounce(self):
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _SMTP)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        os.environ.update(MB_SMTP_HOST="127.0.0.1", MB_SMTP_PORT=str(port), MB_SMTP_SECURITY="none")
        os.environ.pop("MB_SMTP_USER", None)
        _SMTP.received.clear()
        _SMTP.reject = {"bad@x.org"}
        s, _ = make_store(fmt_rows("ok1@x.org\nbad@x.org\nok2@x.org\n")[1])
        render_all(s)
        st = sender.run_send(s, CAMPAIGN, "smtp", workers=2, max_attempts=1)
        srv.shutdown()
        self.assertEqual(st["sent"], 2)
        self.assertEqual(st["bounced"], 1)
        self.assertTrue(s.is_suppressed("bad@x.org"))  # hard bounce auto-suppressed
        self.assertEqual(sorted(r[0] for r in _SMTP.received), ["ok1@x.org", "ok2@x.org"])


class PersonalizeTests(unittest.TestCase):
    def test_import_validation(self):
        s, d = make_store(fmt_rows("a@x.org\nb@x.org\n")[1])
        a, b = [r["id"] for r in s.q("SELECT id FROM recipients ORDER BY rowid")]
        p = os.path.join(d, "o.jsonl")
        with open(p, "w") as f:
            f.write(json.dumps({"id": a, "snippet": "Loved your talk on graphs."}) + "\n")
            f.write(json.dumps({"id": b, "snippet": "Hi [Name], great {{x}}"}) + "\n")
            f.write("not json\n")
        ok, rej = personalize.import_results(s, p, "snippet")
        self.assertEqual(ok, 1)
        self.assertEqual(len(rej), 2)
        self.assertEqual(s.one("SELECT snippet FROM recipients WHERE id=?", (a,))["snippet"], "Loved your talk on graphs.")

    def test_bespoke(self):
        s, d = make_store(fmt_rows("a@x.org\n")[1])
        a = s.one("SELECT id FROM recipients")["id"]
        p = os.path.join(d, "o.jsonl")
        with open(p, "w") as f:
            f.write(json.dumps({"id": a, "subject": "Hello", "body": "Custom body"}) + "\n")
        ok, _ = personalize.import_results(s, p, "bespoke")
        r = s.one("SELECT * FROM recipients")
        self.assertEqual((ok, r["status"], r["source"]), (1, "ready", "llm"))


if __name__ == "__main__":
    unittest.main()
