# Encrypted calls

Off by default. Two parts: **TLS** protects the connection (who calls whom, and the keys), **SRTP** protects the sound. The box demands both together.

| Switch | Where | Effect |
|---|---|---|
| Encrypted calls, per phone | Phones, Edit, More options | that phone must use TLS on port 5061 and SRTP; its calls are refused otherwise |
| Only encrypted phones | Settings, More options | every phone must, and the firewall closes the unencrypted phone port to the local network |
| Encrypted connection (TLS), per outside line | Outside lines, More options | the box connects to the phone company over TLS, checks its certificate, and demands SRTP; usually port 5061 |

All three ask for the six-digit code.

## Setting up the phone
"How to connect" on an encrypted phone shows port 5061, transport TLS and SRTP on, and offers the box's certificate authority to install on the device.
**Zoiper on Android and iPhone needs the paid Premium version for TLS and SRTP** (their download page, checked 2026-12-28). Not tried with Zoiper itself.

## Limits
- Encryption ends at the box: the box hears the call (it records, mixes conferences and takes messages). It is not end-to-end.
- A call to an ordinary phone or an unencrypted line is encrypted only up to the box.
- With only the per-phone switch, a phone app set up without TLS can still register; its calls are refused, but what it sends is readable on the network. The whole-box switch closes that.
- The box's certificate is its own: each device must be told to trust it, or told not to check it (which gives up protection against an impostor).

## Tested
`tests/e2e/tls_test.py` (Debian 13): a second Asterisk as encrypted phone and as phone company, sound checked at the other end, both half-encrypted cases refused, a certificate that does not fit refused.
