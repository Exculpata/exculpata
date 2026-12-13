"""Synthetic, fully observed Docker network inventory for installer tests."""
import json


def networks(service):
    names = ("app-egress", "services", "models") if service == "app" else ("services",)
    return {name: {"Gateway": "", "IPv6Gateway": "", "GlobalIPv6Address": ""} for name in names}


def inspect_bridge(network, **overrides):
    info = dict(name=network, driver="bridge", internal=True, ipv6=False, mode="isolated",
                ipam=[{"Subnet": "192.0.2.0/24"}])
    return json.dumps(info | overrides)
