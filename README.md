# ufi-sms-relay

Receives SMS on cheap 4G USB "UFI" sticks and shows them on a private web page, so one-time
codes sent to a phone number you do not carry can be read from anywhere.

![The inbox page: two sticks with their signal strength, and the received messages](docs/inbox.png)

*The inbox, with made-up messages.*

It is a personal tool, written for Brazilian prepaid SIMs and sized for a couple of sticks.
It is published as it is, in case it is useful to someone with the same sticks.

> **Keep it private.** The sticks run Android 4.4.4 with root one command away and will never
> get a security update. Nothing here is meant to be reachable from the internet: every page
> is served over a [Tailscale](https://tailscale.com) tailnet.

## How it works

Each stick holds a SIM. A message can reach the server in two ways, and is stored once either way:

- **Standalone stick (the normal way):** the stick runs `smsstick` (see [`stick/`](stick/README.md)).
  It joins the tailnet by itself, needs only a USB charger and mobile signal, and pushes what it
  receives to the server at `/stick/sync`.
- **Stick on a cable:** a stick plugged into the server is read by the collector over `adb`.

Each standalone stick also serves its own pages (inbox, send, status) on the tailnet:

<img src="docs/stick-inbox.png" alt="The inbox a stick serves by itself: Inbox, Send and Status tabs, a Check balance button, and the received messages" width="520">

*A stick's own inbox, with made-up messages.*

<img src="docs/stick-status.png" alt="The status page a stick serves about itself: operator, signal, SIM state, balance, disconnections, supply voltage, program version" width="520">

*A stick's status page, with example values.*

| Part | File | What it does |
| --- | --- | --- |
| Web page | `app.py`, `templates/` | Inbox per stick, send form, delete, email forwarding, admin page. Port 5000 |
| Collector | `sms_collector.py` | Reads cabled sticks, sends queued messages, forwards new ones by email, runs the weekly check |
| Stick program | `stick/` | The relay running on the stick itself |
| Storage | `db.py`, `messages.py` | One SQLite file, `data/sms.db`: messages, sticks, logins, settings |

## Hardware

Generic "UFI" 4G modems sold as Wi-Fi dongles: Qualcomm MSM8916 (Snapdragon 410), 512 MB RAM,
stock Android 4.4.4. Only the board `HMUF02-V05` (a UFI103S-type design) has been used.
Hardware notes, power needs and quirks: [`docs/hardware.md`](docs/hardware.md).

## Running it

Three containers, started with `docker compose up -d --build`:

| Container | Role |
| --- | --- |
| `sms-tailscale` | The tailnet device `sms-relay`; serves the web page over HTTPS on the tailnet |
| `sms-web` | The web page. Shares the Tailscale container's network |
| `sms-collector` | The collector. Has access to the USB bus for cabled sticks |

Settings go in `.env` next to `docker-compose.yml` (never commit it):

| Name | Used for |
| --- | --- |
| `ADMIN_PASSWORD` | Password of the `admin` login. Read only the first time, to create it |
| `STICK_TOKEN` | Shared secret the standalone sticks send with `/stick/sync`. Empty turns that path off |
| `TS_AUTHKEY` | Joins `sms-relay` to the tailnet the first time. Afterwards its state is in `tailscale/state/` |
| `DEVICE_NAMES` | Optional names for cabled sticks, as `serial=Name,serial=Name`. Without it a stick is shown under its adb serial |

Addresses: `https://sms-relay.<tailnet>.ts.net` on the tailnet, `http://<server>:5000` on the LAN.

Building, installing and updating the stick program: [`stick/README.md`](stick/README.md).

## Logins

- **`admin`** sees every stick and the admin page.
- **One login per stick** sees only that stick's messages. Created on the admin page. If the
  username is an email address, it also becomes the stick's forwarding address.

## Email forwarding

New messages can be forwarded to an email address per stick. The SMTP account that sends them is
set on the admin page. Messages older than 24 hours are never forwarded.

## Weekly check

Once a week each stick asks the operator for its prepaid balance by SMS (on Vivo: the word
`Saldo` to `8000`). An answer proves the SIM still sends and receives, and shows its credit and
internet allowance. If a stick gets no answer within 30 minutes, the admin page shows the
failure. "Run now" on the admin page starts a check for every stick, and "Check balance" in an
inbox asks for that stick only.

## Known limits

- Written for Brazil: recipients are assumed to be Brazilian numbers (country code 55), and the
  balance check understands Vivo's answer only.
- On the sticks used here the SIM drops out and re-registers about once a minute, for a few
  seconds each time. The cause is not known. Messages still arrive, sometimes late. The stick's
  Status tab counts the disconnections.
- A stick plugged into a computer also shows up as a USB network adapter and offers a default
  route. Tell the host never to use it (NetworkManager: `ipv4.never-default yes` on the stick's
  connection), or the host's traffic goes out through the SIM.
- A message queued on the server's Send tab reaches a standalone stick at its next sync, up to
  five minutes later.
- Nothing raises an alarm yet when a stick stops reporting; the weekly check is the only signal.

## Tests

    python3 -m unittest test_radio
    cd stick && go test ./...

## Licence

MIT, see [`LICENSE`](LICENSE).
