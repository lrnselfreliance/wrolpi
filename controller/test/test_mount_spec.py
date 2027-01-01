"""A mount's device, filesystem type and options are checked before they reach mount(8) or /etc/fstab."""
from unittest import mock

import pytest

from controller.lib import fstab_yaml
from controller.lib.disks import mount_drive
from controller.lib.fstab import add_fstab_entry
from controller.lib.fstab_yaml import FstabEntry, FstabFile
from controller.lib.mount_executor import FakeMountExecutor, SubprocessMountExecutor
from controller.lib.mount_spec import (
    validate_device,
    validate_fstype,
    validate_mount_point,
    validate_mount_spec,
    validate_options,
)
from controller.lib.reconciler import Reconciler
from controller.test.test_disks_api import disks_env  # noqa: F401  (fixture)

GOOD_DEVICES = [
    "/dev/sda1",
    "/dev/sdb",
    "/dev/nvme0n1p2",
    "/dev/mmcblk0p1",
    "/dev/md0",
    "/dev/dm-3",
    "/dev/mapper/vg-media",
    "/dev/disk/by-uuid/0a1b2c3d-1111-2222-3333-444455556666",
    "/dev/disk/by-label/My\\x20Drive",
    "UUID=0a1b2c3d-1111-2222-3333-444455556666",
    "UUID=1A2B-3C4D",
    "PARTUUID=abcdef01-02",
    "LABEL=media",
]

BAD_DEVICES = [
    "",
    None,
    # A file or directory is not a drive.
    "/media/wrolpi/script.sh",
    "/media/wrolpi/disk.img",
    "/root",
    "/etc/shadow",
    # Anyone can write to /dev/shm.
    "/dev/shm/disk.img",
    "/dev/fd/0",
    "/dev/disk/by-uuid/../../shm/disk.img",
    "/dev/sda1/../shm/x",
    # Network filesystems.
    "//server/share",
    "server:/export",
    # A leading dash would be read as an option by mount(8).
    "-o",
    "--bind",
    # Whitespace would add a field or a line to /etc/fstab.
    "/dev/sda1 /etc ext4 defaults 0 0",
    "/dev/sda1\n/dev/sdb1 /etc ext4 defaults 0 0",
    "UUID=abc def",
    "LABEL=My Drive",
    # mount(8) decodes \ooo in a field of /etc/fstab: \056\056 is "..", \040 a space.
    "/dev/disk/by-id/\\056\\056/\\056\\056/shm/disk.img",
    "/dev/mapper/a\\040b",
    "/dev/disk/by-label/x\\",
    "/dev/disk/by-label/x\\x2",
    "/dev/disk/by-label/x\\y",
]

GOOD_OPTIONS = [
    "defaults",
    "defaults,nofail,x-systemd.device-timeout=10s",
    "defaults,uid=1001,gid=1001",
    "rw,noatime,errors=remount-ro",
    "subvol=@media,compress=zstd:3",
    "ro,iocharset=utf8,umask=0022",
]

BAD_OPTIONS = [
    "",
    None,
    # Mounts something other than the device's filesystem.
    "bind",
    "defaults,rbind",
    "remount,rw",
    "move",
    "loop",
    "loop,offset=4096",
    "defaults,helper=sh",
    "X-mount.mkdir",
    "x-mount.subdir=etc",
    "shared",
    # mount(8) mounts a dm-verity device made from these paths, in place of the device.
    "verity.hashdevice=/dev/sdb2,verity.roothash=00",
    "defaults,verity.roothashfile=/etc/shadow",
    "verity.roothashsig=/etc/shadow",
    "verity.fecdevice=/dev/sdb3",
    "Verity.hashdevice=/dev/sdb2",
    # Who may mount and unmount.
    "user",
    "defaults,users",
    "owner",
    "group",
    # Whitespace would add a field or a line to /etc/fstab.
    "defaults 0 0\n/dev/sdb1 /etc ext4 defaults",
    "defaults\n",
    "defaults, ro",
    "uid=1001;id",
    "defaults,,ro",
]

BAD_FSTYPES = [
    "",
    # mount(8) runs a helper program named by a FUSE type.
    "fuse",
    "fuse.sh",
    "fuse.sshfs",
    "fuseblk",
    # Network filesystems.
    "nfs",
    "nfs4",
    "cifs",
    "smb3",
    # Not a filesystem of a drive.
    "tmpfs",
    "overlay",
    "none",
    "proc",
    # Would add fields or a line to /etc/fstab.
    "ext4 defaults 0 0\n/media/wrolpi/disk.img /etc ext4 loop 0 0\n#",
    "ext4\n",
    "-t",
]


@pytest.mark.parametrize("device", GOOD_DEVICES)
def test_validate_device_accepts(device):
    validate_device(device)


@pytest.mark.parametrize("device", BAD_DEVICES)
def test_validate_device_rejects(device):
    with pytest.raises(ValueError):
        validate_device(device)


@pytest.mark.parametrize("fstype", ["auto", "ext4", "btrfs", "xfs", "vfat", "exfat", "ntfs", "ntfs3"])
def test_validate_fstype_accepts(fstype):
    validate_fstype(fstype)


@pytest.mark.parametrize("fstype", BAD_FSTYPES + [None])
def test_validate_fstype_rejects(fstype):
    with pytest.raises(ValueError):
        validate_fstype(fstype)


@pytest.mark.parametrize("options", GOOD_OPTIONS)
def test_validate_options_accepts(options):
    validate_options(options)


@pytest.mark.parametrize("options", BAD_OPTIONS)
def test_validate_options_rejects(options):
    with pytest.raises(ValueError):
        validate_options(options)


def test_validate_mount_spec_skips_what_is_not_given():
    """mount(8) detects the filesystem type when none is given."""
    validate_mount_spec("/dev/sda1")
    validate_mount_spec("/dev/sda1", None, None)
    with pytest.raises(ValueError):
        validate_mount_spec("/dev/sda1", "fuse.sh", "defaults")


# Each is (device, fstype, options) with one value that must not reach mount(8).
BAD_SPECS = (
        [(device, "ext4", "defaults") for device in BAD_DEVICES if device]
        + [("/dev/sda1", fstype, "defaults") for fstype in BAD_FSTYPES if fstype]
        + [("/dev/sda1", "ext4", options) for options in BAD_OPTIONS if options]
)


@pytest.mark.parametrize("device, fstype, options", BAD_SPECS)
def test_mount_drive_runs_nothing_for_an_invalid_spec(device, fstype, options):
    """mount_drive refuses the mount, and runs neither mount nor ntfsfix."""
    with mock.patch("controller.lib.disks.is_docker_mode", return_value=False), \
            mock.patch("pathlib.Path.mkdir") as mkdir, \
            mock.patch("subprocess.run") as run:
        result = mount_drive(device, "/media/wrolpi/usb", fstype=fstype, options=options)
    assert result["success"] is False
    assert result["error"]
    run.assert_not_called()
    mkdir.assert_not_called()


@pytest.mark.parametrize("device, fstype, options", BAD_SPECS)
def test_mount_executor_runs_nothing_for_an_invalid_spec(device, fstype, options):
    """The executor of the reconciler refuses the mount, and runs neither mount nor ntfsfix."""
    with mock.patch("subprocess.run") as run:
        result = SubprocessMountExecutor().mount(device, "/media/wrolpi/usb", fstype, options)
    assert result.ok is False
    assert result.error
    run.assert_not_called()


@pytest.mark.parametrize("device, fstype, options", BAD_SPECS)
def test_reconciler_skips_an_invalid_entry(tmp_path, device, fstype, options):
    """An invalid entry of fstab.yaml (a file on the drive) is skipped and reported; the valid entry beside
    it is still mounted."""
    fstab_path = tmp_path / "fstab.yaml"
    fstab_yaml.save(FstabFile(mounts=[
        FstabEntry(device, "/media/wrolpi/bad", fstype, options),
        FstabEntry("UUID=good", "/media/wrolpi/good", "ext4", "defaults"),
    ]), fstab_path)
    executor = FakeMountExecutor()
    reconciler = Reconciler(executor=executor, fstab_path=fstab_path, managed_path=tmp_path / "managed",
                            wrolpi_uid=1001, wrolpi_gid=1001)

    result = reconciler.apply()

    assert [mount_point for mount_point, _ in result.skipped] == ["/media/wrolpi/bad"]
    assert result.mounted == ["/media/wrolpi/good"]
    assert executor.current_mount_points() == {"/media/wrolpi/good"}


@pytest.mark.parametrize("device, fstype, options", BAD_SPECS)
def test_add_fstab_entry_writes_nothing_for_an_invalid_spec(tmp_path, device, fstype, options):
    """/etc/fstab is not changed by an invalid device, filesystem type or options."""
    fstab = tmp_path / "fstab"
    original = "UUID=root / ext4 defaults 0 1\n"
    fstab.write_text(original)
    with mock.patch("controller.lib.fstab.FSTAB_PATH", fstab), \
            mock.patch("controller.lib.fstab.require_normal_mode"), \
            mock.patch("controller.lib.fstab.get_uuid", return_value=None), \
            mock.patch("controller.lib.fstab.backup_fstab"):
        result = add_fstab_entry(device, "/media/wrolpi", fstype, options)
    assert result["success"] is False
    assert result["error"]
    assert fstab.read_text() == original


@pytest.mark.parametrize("mount_point", [
    # mount(8) decodes \ooo in a field of /etc/fstab, so this is not the path that was checked.
    "/media/wrolpi/\\056\\056/\\056\\056/etc",
    "/media/wrolpi/a\\040b",
    "/media/wrolpi/a b",
    "/media/wrolpi\n/dev/sdb1 /etc ext4 defaults 0 0",
    "/media/wrolpi\tx",
])
def test_add_fstab_entry_rejects_whitespace_in_mount_point(tmp_path, mount_point):
    """The mount point is one field of a line of /etc/fstab."""
    fstab = tmp_path / "fstab"
    original = "UUID=root / ext4 defaults 0 1\n"
    fstab.write_text(original)
    with mock.patch("controller.lib.fstab.FSTAB_PATH", fstab), \
            mock.patch("controller.lib.fstab.require_normal_mode"), \
            mock.patch("controller.lib.fstab.get_uuid", return_value=None), \
            mock.patch("controller.lib.fstab.backup_fstab"):
        result = add_fstab_entry("/dev/sda1", mount_point, "ext4")
    assert result["success"] is False
    assert fstab.read_text() == original


@pytest.mark.parametrize("device, fstype, options", BAD_SPECS)
@pytest.mark.parametrize("path, mount_point", [
    ("/api/disks/mount", "/media/wrolpi/usb"),
    ("/api/disks/fstab", "/media/wrolpi/usb"),
    # The primary mount is mounted directly and written to /etc/fstab.
    ("/api/disks/mount", "/media/wrolpi"),
    ("/api/disks/fstab", "/media/wrolpi"),
])
def test_api_refuses_an_invalid_spec(test_client, disks_env, path, mount_point, device, fstype, options):
    """The mount and fstab endpoints answer 400; nothing is mounted, and neither fstab.yaml nor /etc/fstab
    is written."""
    with mock.patch("controller.api.disks.check_shadowed_data", return_value=None), \
            mock.patch("controller.api.disks.get_media_directory", return_value="/media/wrolpi"), \
            mock.patch("controller.api.disks.get_uuid", return_value=None), \
            mock.patch("controller.api.disks.mount_drive") as m_mount, \
            mock.patch("controller.api.disks.add_etc_fstab_entry") as m_persist:
        response = test_client.post(path, json={
            "device": device, "mount_point": mount_point, "fstype": fstype, "options": options})
    assert response.status_code == 400, response.text
    m_mount.assert_not_called()
    m_persist.assert_not_called()
    assert disks_env["fake"].current_mount_points() == set()
    assert fstab_yaml.load(disks_env["fstab_path"]).mounts == []


BAD_MOUNT_POINTS = [
    "",
    "/",
    "/etc",
    "/mnt/usb",
    "media/wrolpi/usb",
    # Only starts like /media.
    "/mediaX",
    "/media2/usb",
    # mount(8) follows `..`.
    "/media/../etc",
    "/media/wrolpi/../../etc",
    "/media/wrolpi/usb/../../../etc",
    "/media/./../etc",
    "/media/wrolpi/..",
    "/media/wrolpi\n/etc",
    # Other spellings of a mount point; the reserved mount points are recognized by their one spelling.
    "/media/wrolpi/",
    "/media//wrolpi",
    "//media/wrolpi",
    "/media/wrolpi/./usb",
    "/media/wrolpi/usb/",
]


@pytest.mark.parametrize("mount_point", ["/media", "/media/wrolpi", "/media/wrolpi/usb", "/media/wrolpi/My Drive",
                                         "/media/usb..backup"])
def test_validate_mount_point_accepts(mount_point):
    validate_mount_point(mount_point)


@pytest.mark.parametrize("mount_point", BAD_MOUNT_POINTS + [None])
def test_validate_mount_point_rejects(mount_point):
    with pytest.raises(ValueError):
        validate_mount_point(mount_point)


def test_validate_mount_point_refuses_links(tmp_path, monkeypatch):
    """A mount point that is a link, or inside one, is refused: mount(8) would mount on its target, which
    may be outside the mount root, or be a reserved mount point under another name."""
    root = tmp_path / "media"
    (root / "wrolpi").mkdir(parents=True)
    outside = tmp_path / "etc"
    outside.mkdir()
    (root / "wrolpi" / "escape").symlink_to(outside)
    (root / "wrolpi" / "inside").symlink_to(root / "wrolpi")
    monkeypatch.setattr("controller.lib.mount_spec.MOUNT_ROOT", str(root.resolve()))
    base = root.resolve() / "wrolpi"

    validate_mount_point(str(base / "usb"))
    for mount_point in (base / "escape", base / "escape" / "ssh", base / "inside", base / "inside" / "usb"):
        with pytest.raises(ValueError):
            validate_mount_point(str(mount_point))


@pytest.mark.parametrize("mount_point", [i for i in BAD_MOUNT_POINTS if i])
def test_nothing_is_mounted_on_an_invalid_mount_point(tmp_path, mount_point):
    """mount_drive, the executor and the reconciler each refuse a mount point that is not under /media."""
    with mock.patch("controller.lib.disks.is_docker_mode", return_value=False), \
            mock.patch("pathlib.Path.mkdir") as mkdir, \
            mock.patch("subprocess.run") as run:
        assert mount_drive("/dev/sda1", mount_point, fstype="ext4")["success"] is False
        assert SubprocessMountExecutor().mount("/dev/sda1", mount_point, "ext4", "defaults").ok is False
    run.assert_not_called()
    mkdir.assert_not_called()

    fstab_path = tmp_path / "fstab.yaml"
    fstab_yaml.save(FstabFile(mounts=[
        FstabEntry("UUID=bad", mount_point, "ext4", "defaults"),
        FstabEntry("UUID=good", "/media/wrolpi/good", "ext4", "defaults"),
    ]), fstab_path)
    executor = FakeMountExecutor()
    with mock.patch("controller.lib.reconciler.Reconciler._ensure_dir") as ensure_dir:
        result = Reconciler(executor=executor, fstab_path=fstab_path, managed_path=tmp_path / "managed",
                            wrolpi_uid=1001, wrolpi_gid=1001).apply()
    assert [i for i, _ in result.skipped] == [mount_point]
    assert result.mounted == ["/media/wrolpi/good"]
    assert executor.current_mount_points() == {"/media/wrolpi/good"}
    # No directory is made for the refused mount point.
    ensure_dir.assert_called_once_with("/media/wrolpi/good")


def test_reconciler_does_not_mount_over_a_reserved_mount_point_by_another_name(tmp_path, monkeypatch):
    """The primary mount is reserved.  An entry that names it with another spelling, or through a link,
    is skipped too."""
    root = tmp_path / "media"
    primary = root / "wrolpi"
    primary.mkdir(parents=True)
    (root / "alias").symlink_to(primary)
    root = root.resolve()
    monkeypatch.setattr("controller.lib.mount_spec.MOUNT_ROOT", str(root))
    monkeypatch.setattr("controller.lib.reconciler.RESERVED_MOUNT_POINTS", frozenset({str(root / "wrolpi")}))

    fstab_path = tmp_path / "fstab.yaml"
    spellings = [f"{root}/wrolpi", f"{root}/wrolpi/", f"{root}//wrolpi", f"{root}/./wrolpi",
                 f"{root}/wrolpi/../wrolpi", f"{root}/alias"]
    fstab_yaml.save(FstabFile(mounts=[
        FstabEntry(f"UUID={index}", mount_point, "ext4", "defaults") for index, mount_point in enumerate(spellings)
    ] + [FstabEntry("UUID=good", f"{root}/wrolpi/usb", "ext4", "defaults")]), fstab_path)
    executor = FakeMountExecutor()
    with mock.patch("controller.lib.reconciler.Reconciler._ensure_dir"), \
            mock.patch("controller.lib.reconciler.Reconciler._skip_reason",
                       autospec=True, side_effect=Reconciler._skip_reason) as skip_reason:
        # The reconciler requires /media/ itself; the temporary root stands in for it.
        monkeypatch.setattr("controller.lib.reconciler.MOUNT_PREFIX", f"{root}/")
        result = Reconciler(executor=executor, fstab_path=fstab_path, managed_path=tmp_path / "managed",
                            wrolpi_uid=1001, wrolpi_gid=1001).apply()

    assert skip_reason.call_count == len(spellings) + 1
    assert sorted(i for i, _ in result.skipped) == sorted(spellings)
    assert [call.mount_point for call in executor.mount_calls] == [f"{root}/wrolpi/usb"]
