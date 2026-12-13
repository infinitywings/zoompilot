"""Check the actual composite USB bind before accepting local clients."""

import fcntl
import ipaddress
import socket
import struct

HOST = "192.168.60.1"
SUBNET = ipaddress.IPv4Network("192.168.60.0/24")


def valid_peer(host: str) -> bool:
  address = ipaddress.IPv4Address(host)
  return address in SUBNET and address not in (SUBNET.network_address, SUBNET.broadcast_address, ipaddress.IPv4Address(HOST))


def local_address(name):
  with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    # Linux SIOCGIFADDR, read only. No NetworkManager or routing changes here.
    record = fcntl.ioctl(sock, 0x8915, struct.pack("256s", name.encode("ascii")))
    return socket.inet_ntoa(record[20:24])


def binding():
  from jetlink.comma import gadget, usbnet

  try:
    record = gadget.owner_status()
    if not record or record.get("stopping") or record.get("link") != "usb" or record.get("udc") != "configured":
      return None
    if not gadget.owner_alive(record) or record.get("usb_network", {}).get("ready") is not True:
      return None
    device = usbnet.identity()
    if not device or gadget.usb_network_profile() is not True:
      return None
    if socket.if_nametoindex(device[0]) != device[1] or local_address(device[0]) != HOST:
      return None
    return device
  except (OSError, TypeError, ValueError, AttributeError):
    return None
