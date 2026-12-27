#!/bin/sh
# Prints CPU, RAM, disk and temperature of this machine as one JSON line.
# usage: host-metrics.sh [disk path, default /]
cpu() { awk '/^cpu /{print $2+$3+$4+$5+$6+$7+$8+$9, $5+$6}' /proc/stat; }
a=$(cpu); sleep 2; b=$(cpu)
CPU=$(echo "$a $b" | awk '{t=$3-$1; print (t>0 ? int(100*(t-($4-$2))/t+.5) : 0)}')
RAM=$(awk '/^MemTotal/{t=$2} /^MemAvailable/{a=$2} END{print int(100*(t-a)/t+.5)}' /proc/meminfo)
DISK=$(df -P "${1:-/}" 2>/dev/null | awk 'NR==2{print int($5)}')
TEMP=null
for h in /sys/class/hwmon/hwmon*; do
  case "$(cat "$h/name" 2>/dev/null)" in
    coretemp|k10temp|zenpower) TEMP=$(awk '{print int($1/1000+.5)}' "$h/temp1_input"); break ;;
  esac
done
printf '{"cpu":%s,"ram":%s,"disk":%s,"temp":%s}\n' "$CPU" "$RAM" "${DISK:-null}" "$TEMP"
