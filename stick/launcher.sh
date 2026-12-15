#!/system/bin/sh
# Keeps the smsstick program running on the stick.
#
# Installed on the stick as /data/SelfHost/startRIDL.sh: the stock boot script
# (/system/etc/init.qcom.post_boot.sh) ends by running that file if it exists,
# so nothing on the system partition is changed. To disable: delete that file.
D=/data/smsstick
cd $D || exit 0
export HOME=$D TS_NO_LOGS_NO_SUPPORT=true
# The stick's root debug service (22345, 5555) and its vendor admin page (8000)
# listen on every network. Keep them closed on Wi-Fi in case the stick joins one.
for t in iptables ip6tables; do
    for p in 22345 5555 8000; do
        $t -C INPUT -i wlan0 -p tcp --dport $p -j DROP 2>/dev/null ||
            $t -I INPUT -i wlan0 -p tcp --dport $p -j DROP
    done
done
# The stock firmware starts its Wi-Fi hotspot at boot with the name and key printed
# on the label, and a running hotspot also keeps the stick from joining a network.
# Turn it off. 30 and 29 are getWifiApEnabledState and setWifiApEnabled in this
# firmware's Wi-Fi service (Android 4.4); 13 and 12 mean on and starting.
for try in 1 2 3 4 5 6; do
    case "$(service call wifi 30 2>/dev/null)" in
        *0000000d*|*0000000c*) service call wifi 29 i32 0 i32 0 > /dev/null 2>&1 ;;
    esac
    sleep 5
done

# The stick starts with Wi-Fi off. If it was joined to a network (marker left by
# the join command), turn Wi-Fi back on now that the ports above are closed.
if [ -f $D/wifi-on ]; then
    svc wifi enable
fi
quick=0
while true; do
    # A build received by the program's update page: keep the old one to fall back to
    if [ -f smsstick.new ]; then
        cp smsstick smsstick.prev
        mv smsstick.new smsstick
        chmod 755 smsstick
        quick=0
        echo "--- new build installed $(date)" >> log
    fi
    if [ -f log ] && [ "$(busybox wc -c < log)" -gt 1000000 ]; then
        mv log log.1
    fi
    start=$(busybox date +%s)
    ./smsstick >> log 2>&1
    ran=$(( $(busybox date +%s) - start ))
    echo "--- program exited after ${ran}s $(date)" >> log
    # Three quick exits in a row: the build is bad, go back to the previous one
    if [ $ran -lt 60 ]; then quick=$((quick + 1)); else quick=0; fi
    if [ $quick -ge 3 ] && [ -f smsstick.prev ]; then
        cp smsstick.prev smsstick
        quick=0
        echo "--- went back to the previous build $(date)" >> log
    fi
    sleep 10
done
