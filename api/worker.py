"""E-mail worker: claim (commit), send once, record (commit). Run: python -m api.worker [--once]"""
import json, logging, os, sys, time

import psycopg

from api import mail, postal

log = logging.getLogger('ovb.worker')


def connect():
    return psycopg.connect(os.environ['DATABASE_URL'], autocommit=True, connect_timeout=5)


def process_one(conn, send=postal.send_report):
    """Returns False when the queue is empty. Never logs addresses or message bodies."""
    job = conn.execute('SELECT * FROM ovb_claim_email()').fetchone()  # autocommit: 'sending' is durable now
    if not job:
        return False
    delivery_id, kind, report_id, rhash, cipher, result, public_id = job
    outcome, message_id = 'failed', None
    try:
        recipient = mail.decrypt(cipher, rhash)
        if kind == 'verify':
            subject, body = mail.verification_message(str(report_id), rhash)
        else:
            subject, body = mail.report_message(result, public_id, rhash)
    except Exception:
        log.error('delivery %s: could not prepare message', delivery_id)
    else:
        try:
            data = send(recipient, subject, body, tag=str(delivery_id))
            outcome = 'accepted'
            message_id = str(data.get('message_id', ''))[:200] or None
        except postal.PostalError as exc:
            log.warning('delivery %s: %s', delivery_id, exc)  # fixed text and Postal's error code, never addresses
            outcome = exc.outcome
        except Exception:
            outcome = 'unknown'  # we cannot prove it was not sent
    conn.execute('SELECT ovb_finish_email(%s,%s,%s)', (delivery_id, outcome, message_id))
    log.info('delivery %s %s: %s', delivery_id, kind, outcome)
    return True


def main(argv):
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if not mail.enabled() or not os.getenv('POSTAL_API_KEY') or not os.getenv('POSTAL_FROM'):
        log.error('E-mail is disabled: set EMAIL_ENABLED=1, e-mail keys, PUBLIC_BASE_URL, POSTAL_API_KEY and POSTAL_FROM')
        return 2
    interval = max(1.0, float(os.getenv('EMAIL_MIN_INTERVAL_SECONDS', '5')))
    next_purge = 0.0
    while True:
        try:
            with connect() as conn:
                if time.monotonic() >= next_purge:
                    conn.execute('SELECT ovb_purge()')
                    next_purge = time.monotonic() + 3600
                busy = process_one(conn)
        except psycopg.Error as exc:
            log.error('database error: %s', exc.sqlstate or type(exc).__name__)
            busy = False
        if '--once' in argv:
            return 0
        time.sleep(interval if busy else max(interval, 15))


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
