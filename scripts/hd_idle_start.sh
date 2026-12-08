#!/usr/bin/env bash
# Starts hd-idle (hd-idle.service, through etc/raspberrypios/hd-idle.service.conf) with the options in
# /etc/default/hd-idle, except that the disks this system runs from are never stopped: the disk behind / and, on a
# live boot, the live medium.  A root disk that stops stalls the system for a spin-up, and some USB-SATA bridges
# never wake.  Found at each start because drive letters change between boots.
set -e

exclude=()
for mount in / /run/live/medium; do
  # --nofsroot: a btrfs subvolume's source is /dev/sda2[/@].
  source=$(findmnt -nvo SOURCE "${mount}" 2>/dev/null) || continue
  # A live boot's / is an overlay; its medium is the second mount.
  [[ ${source} == /dev/* ]] || continue
  # Every disk under it: a partition, LVM, or LUKS on a partition.
  for disk in $(lsblk -nrso NAME,TYPE "${source}" | awk '$2 == "disk" {print $1}'); do
    exclude+=(-a "${disk}" -i 0)
  done
done

# HD_IDLE_OPTS is unquoted on purpose: it holds several options.
# shellcheck disable=SC2086
exec /usr/sbin/hd-idle ${HD_IDLE_OPTS} "${exclude[@]}"
