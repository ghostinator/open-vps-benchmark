"""Send a run summary to the operator's own chat and mail accounts. Standard library only.

Webhook addresses, bot tokens and passwords are read from a private file, never from the command line,
and are never printed: errors name the channel only. Nothing here receives a management token.
"""
import json, os, pathlib, re, smtplib, ssl, stat, urllib.error, urllib.request
from email.message import EmailMessage
from urllib.parse import urlsplit

import manage

TEMPLATE = '''# Open VPS Benchmark notifications. Fill in only what you use and remove the leading '#'.
# This file holds secrets: keep it readable by you alone (chmod 600).
#
# Slack, Mattermost or Google Chat incoming webhook
#SLACK_WEBHOOK_URL=
# Discord channel webhook
#DISCORD_WEBHOOK_URL=
# Microsoft Teams: a Workflows "when a webhook request is received" address
#TEAMS_WEBHOOK_URL=
# Telegram: a bot token from @BotFather and the chat to post in
#TELEGRAM_BOT_TOKEN=
#TELEGRAM_CHAT_ID=
# ntfy topic address, for example https://ntfy.sh/your-hard-to-guess-topic
#NTFY_URL=
# Anything else: receives {"text": "..."} as JSON
#WEBHOOK_URL=
# E-mail through your own mail account (port 587 with STARTTLS, or 465)
#SMTP_HOST=
#SMTP_PORT=587
#SMTP_USER=
#SMTP_PASSWORD=
#SMTP_FROM=
#SMTP_TO=
'''


def default_config():
    return pathlib.Path(os.environ.get('XDG_CONFIG_HOME') or pathlib.Path.home() / '.config') / 'open-vps-benchmark' / 'notify.conf'


def create(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with os.fdopen(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
        f.write(TEMPLATE)


def load(path):
    """KEY=value lines. Parsed, never run as shell."""
    if not path.exists():
        raise SystemExit(f'No notification settings at {path}. Create them with --setup-notify.')
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise SystemExit(f'{path} is readable by other users. Run: chmod 600 {path}')
    settings = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        key, sep, value = line.strip().partition('=')
        if sep and not key.startswith('#') and value.strip():
            settings[key.strip()] = value.strip().strip('"\'')
    if not channels(settings):
        raise SystemExit(f'No channel is filled in in {path}')
    return settings


def post(url, data, content_type='application/json'):
    parts = urlsplit(url)
    if parts.scheme != 'https' and not (parts.scheme == 'http' and parts.hostname in ('127.0.0.1', 'localhost', '::1')):
        raise ValueError('address must be https')
    if content_type == 'application/json':
        data = json.dumps(data).encode()
    request = urllib.request.Request(url, data=data, method='POST',
                                     headers={'Content-Type': content_type, 'User-Agent': 'open-vps-benchmark/0.4'})
    with manage._open(request, timeout=20):  # redirects are refused
        pass


def clip(text, limit):
    return text if len(text) <= limit else text[:limit - 4] + '\n...'


def telegram(s, text):
    token = s['TELEGRAM_BOT_TOKEN']
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]+', token):
        raise ValueError('TELEGRAM_BOT_TOKEN has an unexpected shape')
    post(f'https://api.telegram.org/bot{token}/sendMessage',
         {'chat_id': s['TELEGRAM_CHAT_ID'], 'text': clip(text, 4096), 'disable_web_page_preview': True})


def teams(s, text):
    blocks = [{'type': 'TextBlock', 'text': line, 'wrap': True, 'spacing': 'None'} for line in clip(text, 8000).split('\n') if line]
    post(s['TEAMS_WEBHOOK_URL'], {'type': 'message', 'attachments': [{
        'contentType': 'application/vnd.microsoft.card.adaptive', 'contentUrl': None,
        'content': {'$schema': 'http://adaptivecards.io/schemas/adaptive-card.json', 'type': 'AdaptiveCard',
                    'version': '1.4', 'body': blocks}}]})


def mail(s, subject, body):
    message = EmailMessage()
    message['Subject'], message['From'], message['To'] = subject, s.get('SMTP_FROM') or s['SMTP_USER'], s['SMTP_TO']
    message.set_content(body)
    port, context = int(s.get('SMTP_PORT', 587)), ssl.create_default_context()
    server = (smtplib.SMTP_SSL(s['SMTP_HOST'], port, timeout=30, context=context) if port == 465
              else smtplib.SMTP(s['SMTP_HOST'], port, timeout=30))
    with server:
        if port != 465:
            server.starttls(context=context)  # raises rather than continuing without encryption
        if s.get('SMTP_USER'):
            server.login(s['SMTP_USER'], s['SMTP_PASSWORD'])
        server.send_message(message)


# channel name -> (settings it needs, sender taking settings, subject, short text, full text)
CHANNELS = {
    'slack': (('SLACK_WEBHOOK_URL',), lambda s, subject, short, full: post(s['SLACK_WEBHOOK_URL'], {'text': clip(short, 4000)})),
    'discord': (('DISCORD_WEBHOOK_URL',), lambda s, subject, short, full: post(
        s['DISCORD_WEBHOOK_URL'], {'content': clip(short, 2000), 'allowed_mentions': {'parse': []}})),
    'teams': (('TEAMS_WEBHOOK_URL',), lambda s, subject, short, full: teams(s, short)),
    'telegram': (('TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID'), lambda s, subject, short, full: telegram(s, short)),
    'ntfy': (('NTFY_URL',), lambda s, subject, short, full: post(s['NTFY_URL'], clip(short, 4000).encode(), 'text/plain')),
    'webhook': (('WEBHOOK_URL',), lambda s, subject, short, full: post(s['WEBHOOK_URL'], {'text': short})),
    'email': (('SMTP_HOST', 'SMTP_TO'), lambda s, subject, short, full: mail(s, subject, full)),
}


def channels(settings):
    return [name for name, (needs, _) in CHANNELS.items() if all(k in settings for k in needs)]


def send(settings, subject, short, full):
    """Try every configured channel. Returns the names of those that failed."""
    short, full = (t.replace('<', '').replace('>', '') for t in (short, full))  # no chat markup or mentions
    failed = []
    for name in channels(settings):
        try:
            CHANNELS[name][1](settings, subject, short, full)
            print(f'Notified: {name}')
        except urllib.error.HTTPError as exc:
            failed.append(name)
            print(f'Could not notify {name}: HTTP {exc.code}')
        except Exception as exc:  # the message may carry the secret address; report the kind only
            failed.append(name)
            print(f'Could not notify {name}: {type(exc).__name__}')
    return failed
