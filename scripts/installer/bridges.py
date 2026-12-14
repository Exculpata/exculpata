"""Verify the effective Docker bridge, independently of a source checkout."""
import ipaddress
import json


ISOLATED = "com.docker.network.bridge.gateway_mode_ipv4"
SERVICES = frozenset({"services"})
MODELS = frozenset({"models"})
MEMBERSHIP = {
    "app": SERVICES | MODELS | {"app-egress"},
    "postgres": SERVICES, "clamav": SERVICES, "transcription-api": SERVICES,
    "retrieval": MODELS, "generator": MODELS,
}
INSPECT = (
    '{"driver":{{json .Driver}},"internal":{{json .Internal}},"ipv6":{{json .EnableIPv6}},'
    '"name":{{json (index .Labels "com.docker.compose.network")}},'
    '"mode":{{json (index .Options "' + ISOLATED + '")}},"ipam":{{json .IPAM.Config}}}'
)


def verify_membership(service, attached, inspect):
    """Require addressless internal bridges for all restricted attachments."""
    expected = MEMBERSHIP[service]
    if not isinstance(attached, dict) or len(attached) != len(expected):
        raise ValueError("missing or additional restricted network")
    observed = set()
    for network, endpoint in attached.items():
        if not isinstance(endpoint, dict) or any(endpoint.get(field) != "" for field in (
                "Gateway", "IPv6Gateway", "GlobalIPv6Address")):
            raise ValueError("restricted endpoint has a host gateway or IPv6 address")
        data = json.loads(inspect(network))
        if not (isinstance(data, dict) and data.get("internal") is True and data.get("ipv6") is False
                and data.get("driver") == "bridge" and data.get("mode") == "isolated"
                and data.get("name") in expected):
            raise ValueError("host gateway isolation is unverified")
        pools = data.get("ipam")
        if not isinstance(pools, list) or not pools:
            raise ValueError("missing bridge address pool")
        for pool in pools:
            if not isinstance(pool, dict) or pool.get("Gateway") or not isinstance(pool.get("Subnet"), str):
                raise ValueError("host gateway present or invalid address pool")
            ipaddress.IPv4Network(pool["Subnet"])
        observed.add(data["name"])
    if observed != expected:
        raise ValueError("unexpected restricted network membership")
