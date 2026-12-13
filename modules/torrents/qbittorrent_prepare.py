#!/usr/bin/env python3
"""
Prepare qBittorrent's config before it starts, inside the VPN's network namespace.

qBittorrent runs in the namespace the VPN's kill switch guards (controller/vpn/tunnel.py): the `wrolpi-vpn` namespace
on a Raspberry Pi or Debian, or the `vpn` container's on Docker.  Its WebUI must be reachable by WROLPi (the API, and
Caddy, which serves it to the LAN on port 8091) through the namespace's uplink, and never through the tunnel.  So the
WebUI listens only on the uplink's address, and needs no password from the addresses allowed (`--allow`: the host's
end of the veth pair on a Raspberry Pi, the compose network on Docker).  WROLPi has no logins; the LAN reaches the
WebUI only through Caddy, over TLS, which sends its settings to WROLPi to pass on only the safe ones (some run
programs).  Torrents use only the tunnel's interface from the first moment; WROLPi enforces the rest of the
preferences once qBittorrent is up.

This runs standalone (in the `vpn` container, or before wrolpi-torrent.service), so it imports only the standard
library.
"""
import argparse
import configparser
import ipaddress
import json
import pathlib
import subprocess

WEBUI_PORT = 8091
TUNNEL_INTERFACE = 'vpn0'
# The largest .torrent file qBittorrent reads, and the largest resume file (BT_backup/*.fastresume): a torrent whose
# resume file is larger is not loaded when qBittorrent starts.  qBittorrent's own limit is 100 MiB; the resume file of
# a hybrid (v1 and v2) torrent holds the hash tree of every file, which is larger than that for a few files of several
# gigabytes each.  This is the most libtorrent can decode.
TORRENT_FILE_SIZE_LIMIT = 512 * 1024 * 1024


def find_uplink() -> tuple[str, str]:
    """The namespace's uplink: (its address, its network).  The tunnel never replaces the default route, so the
    default route's interface is the uplink."""
    routes = json.loads(subprocess.check_output(['ip', '-j', '-4', 'route', 'show', 'default']) or b'[]')
    interfaces = [r['dev'] for r in routes if r.get('dev') and r['dev'] != TUNNEL_INTERFACE]
    if not interfaces:
        raise RuntimeError('The VPN namespace has no uplink; is the VPN service running?')
    addresses = json.loads(subprocess.check_output(['ip', '-j', '-4', 'addr', 'show', 'dev', interfaces[0]]) or b'[]')
    for entry in addresses:
        for address in entry.get('addr_info', []):
            if address.get('scope') == 'global':
                interface = ipaddress.ip_interface(f"{address['local']}/{address['prefixlen']}")
                return str(interface.ip), str(interface.network)
    raise RuntimeError(f'The VPN namespace uplink {interfaces[0]} has no address')


def prepare(profile: pathlib.Path, address: str, allowed: list[str]) -> pathlib.Path:
    """Write the WebUI and interface settings into qBittorrent's config, keeping everything else in it."""
    path = profile / 'qBittorrent' / 'config' / 'qBittorrent.conf'
    # qBittorrent's config is Qt's INI: case-sensitive keys, `\` in key names, no interpolation.
    config = configparser.RawConfigParser(strict=False)
    config.optionxform = str
    if path.is_file():
        config.read(path, encoding='utf-8')
    settings = {
        'Preferences': {
            'WebUI\\Enabled': 'true',
            'WebUI\\Address': address,
            'WebUI\\Port': str(WEBUI_PORT),
            'WebUI\\LocalHostAuth': 'false',
            'WebUI\\AuthSubnetWhitelistEnabled': 'true',
            'WebUI\\AuthSubnetWhitelist': ', '.join(allowed),
            # Reached by the LAN through Caddy, so the Host is this WROLPi's LAN address, not the uplink's.  Plain HTTP
            # on this port is only reachable from the host or the compose network, so no browser visiting another
            # site can reach it under that site's name (DNS rebinding); the LAN gets Caddy's TLS.
            'WebUI\\HostHeaderValidation': 'false',
        },
        'BitTorrent': {
            'Session\\Interface': TUNNEL_INTERFACE,
            'Session\\InterfaceName': TUNNEL_INTERFACE,
            'TorrentFileSizeLimit': str(TORRENT_FILE_SIZE_LIMIT),
        },
        # Never run a program (WROLPi also forces these off, and never lets the WebUI change them).
        'AutoRun': {
            'enabled': 'false',
            'OnTorrentAdded\\Enabled': 'false',
        },
        'LegalNotice': {
            'Accepted': 'true',
        },
    }
    for section, values in settings.items():
        if not config.has_section(section):
            config.add_section(section)
        for key, value in values.items():
            config.set(section, key, value)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        config.write(f, space_around_delimiters=False)
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument('--profile', type=pathlib.Path, required=True, help="qBittorrent's --profile directory")
    parser.add_argument('--allow', action='append',
                        help="A network which needs no WebUI password; repeatable.  Default: the uplink's network")
    parser.add_argument('--uplink', type=ipaddress.ip_interface,
                        help="The uplink's address and prefix (e.g. 10.211.0.2/30).  Default: found with `ip`; a unit "
                             "whose seccomp filter forbids capset must give it, as `ip` drops capabilities with capset")
    args = parser.parse_args(argv)
    if args.uplink:
        address, network = str(args.uplink.ip), str(args.uplink.network)
    else:
        address, network = find_uplink()
    allowed = [str(ipaddress.ip_network(i)) for i in args.allow] if args.allow else [network]
    path = prepare(args.profile, address, allowed)
    print(f'qBittorrent WebUI on {address}:{WEBUI_PORT}, without a password from {", ".join(allowed)}; config {path}')


if __name__ == '__main__':
    main()
