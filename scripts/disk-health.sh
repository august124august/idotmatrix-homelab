#!/bin/sh
# Prints the health of this machine's internal disks as a JSON list. Needs root and smartmontools.
# usage: disk-health.sh [folder that remembers each disk, default /var/lib/homelab-disks]
#   ok       SMART self-assessment; null = the disk did not answer
#   life     % of life left, as the SSD reports it; null = not reported
#   bad      sectors replaced by spares (NVMe: media errors), and `new`: how many since the disk was first seen
#   gone     a disk seen before is missing. Took it out on purpose? Delete its file from the folder
KNOWN=${1:-/var/lib/homelab-disks}
mkdir -p "$KNOWN" || exit 1
SEEN=" " SEP=
printf '['
for d in $(lsblk -dnro NAME,TYPE,TRAN | awk '$2=="disk" && $3!="usb" && $1 ~ /^(sd|nvme)/{print $1}'); do
  T=SSD; [ "$(cat "/sys/block/$d/queue/rotational")" = 1 ] && T=HD
  ID=$(lsblk -dnro SERIAL "/dev/$d" | tr -cd 'A-Za-z0-9._-'); ID=${ID:-$d}; SEEN="$SEEN$ID "
  R=$(timeout 6 smartctl -H -A "/dev/$d" | awk '
    /overall-health.*:/ {ok = /PASSED/ ? "true" : "false"}
    /^Percentage Used:/ {l = 100 - $3; if (l < 0) l = 0; life = l}
    /^Media and Data Integrity Errors:/ {gsub(/,/, "", $NF); r[5] = $NF}
    $1 ~ /^[0-9]+$/ && NF >= 10 {v[$1] = $4 + 0; r[$1] = $10 + 0; name[$1] = $2}
    function pick(x) {if (life == "" && x != "" && x > 0 && x <= 100) life = x + 0}
    END {
      if ((160 in r) && (161 in r)) pick(r[169])              # Silicon Motion
      if (231 in r && name[231] !~ /Temp/) pick(r[231] > 0 && r[231] <= 100 ? r[231] : v[231])  # Phison, Kingston
      if (name[202] ~ /Life|Percent/) pick(v[202])            # Crucial, Micron
      if (name[233] ~ /Wearout/) pick(v[233])                 # Intel
      if (name[177] ~ /Wear/ && !(160 in r)) pick(v[177])     # Samsung
      printf "%s %s %d %d %d %d %d", ok == "" ? "null" : ok, life == "" ? "null" : life, r[5], r[10], r[196], r[197], r[198]
    }')
  # shellcheck disable=SC2086 # one word for each number
  set -- $R
  [ "$T" = HD ] && set -- "$1" null "$3" "$4" "$5" "$6" "$7"
  F="$KNOWN/$ID"
  [ "$1" = null ] || [ -s "$F" ] || echo "$T $3" > "$F"
  B=$(awk '{print $2 + 0}' "$F" 2>/dev/null); N=$(($3 - ${B:-$3})); [ "$N" -gt 0 ] || N=0
  printf '%s{"type":"%s","ok":%s,"life":%s,"bad":%s,"new":%s,"spin":%s,"events":%s,"pending":%s,"offline":%s}' \
    "$SEP" "$T" "$1" "$2" "$3" "$N" "$4" "$5" "$6" "$7"
  SEP=,
done
for F in "$KNOWN"/*; do
  [ -f "$F" ] || continue
  case "$SEEN" in *" ${F##*/} "*) continue ;; esac
  printf '%s{"type":"%s","ok":false,"gone":true}' "$SEP" "$(cut -d' ' -f1 "$F")"; SEP=,
done
echo ']'
