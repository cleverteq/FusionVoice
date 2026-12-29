# Alerts

Alerts page (administrators). A problem is reported after it has lasted 5 minutes, once, and again when it is fixed. Active problems also show on Home.

| Problem | Default |
|---|---|
| The phone system is not running | on |
| An outside line is not reachable or not signed in | on |
| Less than 10% (or 300 MB) of disk free | on |
| The last automatic backup failed | on |
| An update did not install | on |
| Some phones are not connected | off (phones leave the network all the time) |

Sent by e-mail (STARTTLS or TLS only) and/or Telegram (your own bot). Passwords and tokens are stored on the box, readable only by the web service, and never sent back to the page.

Limits: the box cannot report its own power or network failure; the web service does the watching, so nothing is sent while it is down.

## Voicemail by e-mail (2026-12-28)
Give a phone an address (Phones, Edit, "E-mail new voicemail to"; needs the six-digit code). Each new message is sent there with its recording, within about a minute, using the mail server set on the Alerts page; the "Send alerts by e-mail" tick is not needed.
- Only messages that arrive after the address is set. The message also stays on the box.
- A mail that fails is tried once a minute for about half an hour, then left alone; both are noted under "What was reported".
- The recording leaves the box and goes through the mail provider: tell the people concerned.
