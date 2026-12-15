#!/bin/bash
# Join an SMS stick to a Wi-Fi network. Installed on the Pi as
# /usr/local/bin/stick-wifi-join and run by hand there:
#   sudo stick-wifi-join <stick serial> <network name>
# The stick must be cabled to the Pi. The launcher rejoins at every start
# while /data/smsstick/wifi-on exists; delete that file to stay off Wi-Fi.
# The password is typed here and only its derived key is stored on the stick.
set -euo pipefail
S=${1:?stick serial}; SSID=${2:?network name}
A() { docker exec -i sms-collector adb -s "$S" shell "$@"; }
n=$(A 'iptables -S INPUT' | grep -c -- '-i wlan0 .*--dport \(22345\|8000\) .*DROP' || true)
[ "$n" -ge 2 ] || { echo "Firewall rules for wlan0 are missing on the stick; not joining."; exit 1; }
read -r -s -p "Wi-Fi password for $SSID: " PW; echo
[ ${#PW} -ge 8 ] || { echo "A WPA password has at least 8 characters."; exit 1; }
PSK=$(SSID="$SSID" PW="$PW" python3 -c 'import hashlib,os; print(hashlib.pbkdf2_hmac("sha1", os.environ["PW"].encode(), os.environ["SSID"].encode(), 4096, 32).hex())')
unset PW
A 'svc wifi disable' >/dev/null 2>&1 || true
saved=$(A "busybox grep -c 'ssid=\"$SSID\"' /data/misc/wifi/wpa_supplicant.conf" | tr -d '\r')
[ "$saved" = "0" ] || { echo "This network is already saved on the stick; remove it first."; exit 1; }
A "busybox printf '\\nnetwork={\\n\\tssid=\"%s\"\\n\\tpsk=%s\\n\\tkey_mgmt=WPA-PSK\\n\\tpriority=20\\n}\\n' '$SSID' '$PSK' >> /data/misc/wifi/wpa_supplicant.conf" < /dev/null
A 'touch /data/smsstick/wifi-on' < /dev/null
A 'svc wifi enable' < /dev/null
echo "Saved. Waiting for the stick to join..."
for i in $(seq 1 12); do sleep 5; ip=$(A 'busybox ifconfig wlan0 2>/dev/null' | grep -o 'inet addr:[0-9.]*' || true); [ -n "$ip" ] && { echo "Joined: $ip"; exit 0; }; done
echo "No address yet after a minute. Check the password and that the network is 2.4 GHz."
