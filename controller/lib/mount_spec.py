"""
Validation of what is given to mount(8) and written to /etc/fstab.

The Controller mounts drives as root.  The device, filesystem type and options of a mount come from a
request, or from a config file on the drive (fstab.yaml, controller.yaml).  Every one of them must pass
`validate_mount_spec` before it reaches mount(8) or a line of /etc/fstab:

* the device names a block device, so a file or a directory cannot be mounted;
* the filesystem type is a disk filesystem, so mount(8) does not run a helper program or reach a server;
* the options do not change what kind of mount this is;
* the mount point is a plain path under /media: normalized, and with no link in it (mount(8) follows
  `..` and links);
* no value holds whitespace, so one value cannot become a second field or line of /etc/fstab.
"""

import os
import re

# Filesystems of a drive.  Network filesystems and FUSE types are left out on purpose: mount(8) runs a helper
# program named by a FUSE type.
DISK_FILESYSTEMS = frozenset({
    "auto",
    "btrfs",
    "exfat",
    "ext2",
    "ext3",
    "ext4",
    "f2fs",
    "hfs",
    "hfsplus",
    "iso9660",
    "jfs",
    "msdos",
    "nilfs2",
    "ntfs",
    "ntfs3",
    "reiserfs",
    "udf",
    "vfat",
    "xfs",
})

# One part of a /dev path.  udev writes a character it does not allow in a name as \xNN (a space in a
# by-label name is \x20); no other use of a backslash is accepted.  mount(8) decodes a backslash and three
# octal digits in a field of /etc/fstab, so such a field would name another path than the one checked.
_DEVICE_PART = r"(?:[A-Za-z0-9_.:+@=-]|\\x[0-9A-Fa-f]{2})+"
# Block devices: whole disks and partitions, or the udev and device-mapper links to them.  Other parts of
# /dev are not devices to mount (/dev/shm is a directory anyone can write to).
_DEVICE_PATH_RE = re.compile(
    r"/dev/(?:"
    r"(?:sd|hd|vd|xvd|nvme|mmcblk|md|dm-|loop|sr|nbd|zram)[A-Za-z0-9]*"
    rf"|(?:disk/by-(?:uuid|label|id|path|partuuid|partlabel)|mapper|md)/{_DEVICE_PART}"
    r")"
)
_DEVICE_TAG_RE = re.compile(r"(?:UUID|PARTUUID|LABEL|PARTLABEL)=[A-Za-z0-9_.:+@-]+")

# An option, or a name=value option.  No whitespace, and no comma inside an option.
_OPTION_RE = re.compile(r"[A-Za-z0-9_.-]+(?:=[A-Za-z0-9_.:+@%/-]*)?")
# Options that make mount(8) do something other than mount the filesystem of the device.
FORBIDDEN_OPTIONS = frozenset({
    "bind",
    "rbind",
    "move",
    "remount",
    "loop",
    "offset",
    "sizelimit",
    "encryption",
    "helper",
    "uhelper",
    "private",
    "rprivate",
    "shared",
    "rshared",
    "slave",
    "rslave",
    "unbindable",
    "runbindable",
    # Who may mount and unmount, besides root.
    "user",
    "users",
    "owner",
    "group",
})
# Options whose name starts with one of these are handled by mount(8) itself, not the filesystem.  The
# verity options mount a dm-verity device made from other paths, in place of the device that was checked.
FORBIDDEN_OPTION_PREFIXES = ("x-mount.", "verity.")


MOUNT_ROOT = "/media"


def _is_under_mount_root(path: str) -> bool:
    return path == MOUNT_ROOT or path.startswith(MOUNT_ROOT + "/")


def validate_mount_point(mount_point: str) -> None:
    """Raise ValueError unless `mount_point` is a directory under /media to mount a drive on.

    The path must be in its one canonical form: normalized (no `.`, `..`, doubled or trailing slash) and
    with no link in it.  mount(8) follows `..` and links, and the media directory can be written to by
    more than root.  One form also means a mount point can be compared to another as text, which is how
    the reserved mount points are recognized.

    This cannot stop a link being put in the path after the check and before mount(8) runs."""
    if not isinstance(mount_point, str) or not mount_point:
        raise ValueError("Mount point is required")
    if any(not i.isprintable() for i in mount_point):
        raise ValueError(f"Mount point must not contain line breaks or control characters: {mount_point!r}")
    if not _is_under_mount_root(mount_point):
        raise ValueError(
            f"Mount point must be under /media, got: {mount_point}. "
            "Mounting to other locations is not allowed."
        )
    if os.path.normpath(mount_point) != mount_point:
        raise ValueError(
            f"Mount point must be a plain path, without . or .. or a trailing slash: {mount_point}")
    resolved = os.path.realpath(mount_point)
    if resolved != mount_point:
        raise ValueError(f"Mount point must not be, or be inside, a link: {mount_point} leads to {resolved}")


def validate_device(device: str) -> None:
    """Raise ValueError unless `device` names a block device: a /dev path, or a UUID=/LABEL= tag."""
    if not isinstance(device, str) or not device:
        raise ValueError("Device is required")
    if ".." in device:
        raise ValueError(f"Invalid device: {device!r}")
    if not (_DEVICE_PATH_RE.fullmatch(device) or _DEVICE_TAG_RE.fullmatch(device)):
        raise ValueError(
            f"Invalid device: {device!r}.  Expected a drive such as /dev/sda1, or UUID=..., LABEL=...")


def validate_fstype(fstype: str) -> None:
    """Raise ValueError unless `fstype` is a disk filesystem."""
    if fstype not in DISK_FILESYSTEMS:
        raise ValueError(f"Unsupported filesystem type: {fstype!r}")


def validate_options(options: str) -> None:
    """Raise ValueError unless `options` is a comma-separated list of options that are safe to give to
    mount -o."""
    if not isinstance(options, str) or not options:
        raise ValueError("Mount options are required")
    for option in options.split(","):
        if not _OPTION_RE.fullmatch(option):
            raise ValueError(f"Invalid mount option: {option!r}")
        name = option.split("=", 1)[0]
        if name.lower() in FORBIDDEN_OPTIONS or name.lower().startswith(FORBIDDEN_OPTION_PREFIXES):
            raise ValueError(f"Mount option is not allowed: {name!r}")


def validate_fstab_field(value: str) -> None:
    """Raise ValueError unless `value` can be one field of a line of /etc/fstab, and is read back as itself.
    Whitespace separates the fields, a line break starts another entry, and mount(8) decodes a backslash
    and three octal digits into a character."""
    if not isinstance(value, str) or not value or any(i.isspace() for i in value):
        raise ValueError(f"Value must not be empty or contain whitespace: {value!r}")
    if "\\" in value:
        raise ValueError(f"Value must not contain a backslash: {value!r}")


def validate_mount_spec(device: str, fstype: str = None, options: str = None) -> None:
    """Raise ValueError unless the device, filesystem type and options may be given to mount(8) and written
    to /etc/fstab.  A filesystem type or options of None are not checked (mount(8) is not given them)."""
    validate_device(device)
    if fstype is not None:
        validate_fstype(fstype)
    if options is not None:
        validate_options(options)
