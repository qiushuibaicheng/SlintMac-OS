"""Read the current Linux wg0 IPv4 interface without running external tools."""

import errno
import ipaddress
import socket
import struct


def wg_interface(*, require_up=True) -> ipaddress.IPv4Interface:
    """Read wg0. A disabled interface may still reserve a subnet for LAN checks."""
    import fcntl

    request = struct.pack("16s24x", b"wg0")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        def query(op):
            reply = fcntl.ioctl(sock.fileno(), op, request)
            if len(reply) < 24 or reply[:16].split(b"\0", 1)[0] != b"wg0":
                raise ValueError("invalid wg0 response")
            return reply

        def ipv4(op):
            reply = query(op)
            if struct.unpack_from("=H", reply, 16)[0] != socket.AF_INET:
                raise ValueError("expected IPv4")
            return ipaddress.IPv4Address(reply[20:24])

        flags = struct.unpack_from("=H", query(0x8913), 16)[0]  # SIOCGIFFLAGS
        if require_up and not flags & 1:  # IFF_UP
            raise OSError(errno.ENETDOWN, "wg0 is down")
        address = ipv4(0x8915)  # SIOCGIFADDR
        mask = ipv4(0x891B)  # SIOCGIFNETMASK

    interface = ipaddress.IPv4Interface(f"{address}/{mask}")
    if interface.netmask != mask or not int(mask):
        raise ValueError("invalid wg0 netmask")
    if address.is_unspecified or address.is_loopback or address.is_multicast or address.is_reserved:
        raise ValueError("invalid wg0 address")
    return interface
