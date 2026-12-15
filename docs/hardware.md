# SMS stick hardware

The sticks this project runs on: generic "UFI" 4G USB modems sold as Wi-Fi dongles.
Both sticks in use are identical. Details were read from a running stick over adb and
from the opened board (December 2026).

## Identification

| | |
|---|---|
| Board marking | `HMUF02-V05` |
| Antenna piece marking | `UFI103S-V02-CT-PRX-V1.0` (a UFI103S-type design) |
| Firmware brand / model | HiMI / `UFI` |
| Firmware build | `msm8916_32_512-userdebug 4.4.4 KTU84P eng.root.20240826 test-keys` |
| Modem firmware | `HIMI_U01_MODEM_V2.0` |
| USB IDs | `05c6:9091` normal, `05c6:9024` after adbd restarts as root, `05c6:9008` emergency download (EDL) |

## Parts

| Part | Detail |
|---|---|
| Processor | Qualcomm MSM8916 (Snapdragon 410), 4 cores, running 32-bit ARMv7 |
| Memory + storage | SK hynix `H9TQ32A4GTMC` eMCP: 512 MB RAM (about 400 MB usable), 4 GB eMMC |
| Power management | Qualcomm PM8916, 19.2 MHz crystal |
| RF transceiver | Qualcomm WTR-series chip under the shield |
| Wi-Fi | Qualcomm WCNSS (`wcnss_wlan`), 2.4 GHz. Can join a network as a client with `stick/wifi-join.sh`, so the stick stays reachable when mobile data is down |
| SIM | One physical slot. The firmware has three eSIM select lines (`esim1_en`..`esim3_en`); no eSIM chips are fitted |
| LEDs | Three on the board edge (`4g_1`, `wifistatus`, and one more) |
| Button | One push button beside the SIM slot (reset / EDL) |

## Pads on the board edge

| Pads | Use |
|---|---|
| `GND` `TX0` `RX0` | Serial console. The way to see what a stick that will not boot is doing |
| `VBAT` `GND` | Battery pads, unused (the stick is USB powered) |
| `GPIO` `TX1` `RX1` | Second serial port and a spare line |

## Software on the stick

| | |
|---|---|
| Android | 4.4.4 (SDK 19), kernel 3.10.28, SELinux permissive |
| Root | `adbd` restarts as root with `setprop service.adb.root 1; busybox killall adbd` |
| Tools | BusyBox 1.23 (no HTTPS, no working DNS lookups); no `head`, `tail`, `wc` in the stock shell |
| Certificates | CA list from 2014: programs must bring their own |
| Partitions | `/system` 775 MB read-only (443 MB free); `/data` 1.5 GB writable |
| Mobile data | IPv6-only on the carrier, with IPv4 through `clat4`; reaches the internet by itself |
| USB network | The stick is `192.168.200.1` on its `bridge1`; a host it is plugged into gets an address there |
| Boot hook | `/system/etc/init.qcom.post_boot.sh` ends by running `/data/SelfHost/startRIDL.sh` if it exists. That is how the stick program starts at boot, with no change to `/system` |

SMS specifics:

- `content query` prints numbers truncated to 32 bits; ask for timestamps as text (`date||'' AS date`).
- The SIM's number: `service call iphonesubinfo 6` (or `8`).
- Sending: the telephony service refuses calls from root, so the stock Mms app's
  `NoConfirmationSendService` is started with `am startservice`.

## Power

A stick draws more than a low-power USB port gives while it registers on the network.
On a Raspberry Pi 5 with a 15 W (3 A) supply the USB ports are capped at 600 mA in total:
two sticks then fall into EDL mode or a restart loop. Fixes: a 27 W supply, or
`PSU_MAX_CURRENT=5000` in the bootloader configuration (`rpi-eeprom-config`), which lifts
the cap to 1.6 A. On its own, a stick runs from an ordinary phone charger.

## Running other systems

Mainline Linux (Debian, postmarketOS, OpenWrt builds for MSM8916 UFI sticks) is reported
to work on UFI103S-type boards with images made for UFI001C/UFI003. This has not been
tried on `HMUF02-V05`, and it is not needed: the stock Android runs the stick program.
Flashing replaces the bootloader, and no copy of the original firmware has been taken.
