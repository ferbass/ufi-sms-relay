# smsstick: the relay running on the stick itself

A small program for the SMS sticks (Qualcomm MSM8916 "UFI" sticks, stock Android 4.4
with root). With it a stick needs only a USB charger and mobile signal:

- it joins the tailnet as its own device (Tailscale is built in, nothing is installed);
- it serves its inbox (with delete), a send form and a status page at `http://<hostname>/`;
- it pushes what it receives to the sms-relay server (`/stick/sync`), so the shared
  inbox keeps working, and sends what is queued there for it;
- it can be updated over the tailnet.

A stick plugged into the server by cable is still read by the collector as before.
Both paths give a message the same id, so it is stored once.

## Build

    ./build.sh

## Install (once per stick, over the cable, with adb as root)

    adb shell mkdir -p /data/smsstick /data/SelfHost
    adb push smsstick /data/smsstick/smsstick
    adb push config.json /data/smsstick/config.json      # from config.example.json
    adb push launcher.sh /data/SelfHost/startRIDL.sh
    adb shell chmod 755 /data/smsstick/smsstick /data/SelfHost/startRIDL.sh
    adb reboot

After a factory reset (the "Reset" entry in the stick's own admin page) everything
above is gone and the stick is back on its default address and hotspot: install again.

On first start the log (`/data/smsstick/log`) prints a Tailscale login link. Open it,
approve the device, and disable key expiry for it in the Tailscale console.

## Update (over the tailnet, from a device signed in as an owner)

    curl --data-binary @smsstick -H "X-Sha256: $(shasum -a 256 smsstick | cut -d' ' -f1)" \
        http://<hostname>/admin/update

The program restarts on the new build. If the new build exits three times within a
minute of starting, the launcher goes back to the previous one.

## Access

Only tailnet logins listed in `owners` or `users` in `config.json` can open the pages;
`owners` can also update the program. Tailscale's access rules decide which devices
can reach the stick at all.

## Limits

- Messages queued on the server's Send tab reach a standalone stick at its next sync,
  up to five minutes later. The stick's own Send tab sends immediately.
- The server does not yet raise an alarm when a stick stops reporting.
