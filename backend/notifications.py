"""Send coordinator alerts recorded by the approval transaction."""
import argparse
import smtplib
import ssl
import time
from datetime import timedelta
from email.message import EmailMessage
from urllib.parse import urlencode
from uuid import uuid4

from .clock import operating_now
from .config import settings
from .db import migrate, write_transaction
from .observability import event


def send_alert(job):
    config = settings()
    if job["channel"] == "simulated":
        event("approval.alert_simulated", job["job_id"], proposal_id=job["proposal_id"])
        return
    if job["channel"] != "email" or not config.smtp_host or not config.smtp_sender:
        raise ValueError("Email sender is not configured")
    separator = "&" if "?" in config.coordinator_url else "?"
    link = config.coordinator_url + separator + urlencode({"proposal": job["proposal_id"]})
    message = EmailMessage()
    message["From"] = config.smtp_sender
    message["To"] = job["recipient"]
    message["Subject"] = f"SetuHaul approval {job['proposal_id']}"
    message["Message-ID"] = f"<{job['job_id']}@setuhaul>"
    message.set_content(
        f"Request {job['proposal_id']} requires review.\n"
        f"Urgency: {job['urgency']}\nReview by: {job['expires_at']}\n"
        f"Sign in to the coordinator inbox: {link}\n"
    )
    with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=15) as client:
        client.starttls(context=ssl.create_default_context())
        if config.smtp_username:
            client.login(config.smtp_username, config.smtp_password)
        client.send_message(message)


def send_due_notifications(now, sender=send_alert, *, limit=20):
    count = 0
    timestamp = now.isoformat()
    for _ in range(limit):
        lease = uuid4().hex
        with write_transaction() as db:
            db.execute(
                "UPDATE approval_notifications SET status='SKIPPED',lease_token=NULL,lease_until=NULL "
                "WHERE (status IN ('QUEUED','RETRY') OR "
                "(status='SENDING' AND julianday(lease_until)<=julianday(?))) "
                "AND proposal_id IN (SELECT proposal_id FROM approval_requests "
                "WHERE status<>'PENDING' OR julianday(expires_at)<=julianday(?))",
                (timestamp, timestamp),
            )
            row = db.execute(
                "SELECT n.*,p.urgency,p.expires_at FROM approval_notifications n "
                "JOIN approval_requests p USING(proposal_id) WHERE p.status='PENDING' "
                "AND julianday(p.expires_at)>julianday(?) AND "
                "((n.status IN ('QUEUED','RETRY') AND julianday(n.due_at)<=julianday(?)) "
                "OR (n.status='SENDING' AND julianday(n.lease_until)<=julianday(?))) "
                "ORDER BY julianday(n.due_at),n.job_id LIMIT 1",
                (timestamp, timestamp, timestamp),
            ).fetchone()
            if not row:
                return count
            job = dict(row)
            attempts = job["attempts"] + 1
            db.execute(
                "UPDATE approval_notifications SET status='SENDING',attempts=?,lease_until=?,"
                "lease_token=? WHERE job_id=?",
                (attempts, (now + timedelta(minutes=2)).isoformat(), lease, job["job_id"]),
            )
        next_due, status, error = timestamp, "SENT", None
        try:
            sender(job)
        except (OSError, ValueError) as exc:
            error = type(exc).__name__
            permanent = isinstance(exc, ValueError) or (
                isinstance(exc, smtplib.SMTPResponseException) and exc.smtp_code >= 500
            )
            status = "FAILED" if permanent or attempts >= 5 else "RETRY"
            next_due = (now + timedelta(seconds=min(60 * 2 ** (attempts - 1), 900))).isoformat()
        with write_transaction() as db:
            db.execute(
                "UPDATE approval_notifications SET status=?,due_at=?,last_error=?,"
                "lease_token=NULL,lease_until=NULL WHERE job_id=? AND lease_token=?",
                (status, next_due, error, job["job_id"], lease),
            )
        event("approval.alert_attempt", job["job_id"], proposal_id=job["proposal_id"],
              status=status, attempts=attempts)
        count += 1
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    import logging
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    migrate()
    while True:
        send_due_notifications(operating_now())
        if args.once:
            break
        time.sleep(10)
