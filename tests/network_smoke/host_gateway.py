"""Check local route selection without sending any packets to host services."""
import errno
import ipaddress
import json
import socket
import sys


def assert_no_host_route(internal_peer, host_gateway):
    """A reachable peer proves the app namespace has a working IPv4 route."""
    peer = str(ipaddress.IPv4Address(internal_peer))
    gateway = str(ipaddress.IPv4Address(host_gateway))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as check:
        # UDP connect only selects a local route. There is no send call.
        check.connect((peer, 8080))
        if check.getsockname()[0] == "0.0.0.0":
            raise RuntimeError("synthetic peer route unavailable")
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as check:
        try:
            check.connect((gateway, 8080))
        except OSError as exc:
            if exc.errno == errno.ENETUNREACH:
                return
            raise
    raise RuntimeError("restricted app has a route to the host gateway")


if __name__ == "__main__":
    assert_no_host_route(*sys.argv[1:])
    print(json.dumps({"host_gateway_unroutable": True, "peer_route_control": True}))
