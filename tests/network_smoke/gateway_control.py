"""Opt-in addressless bridge regression for an explicitly selected local test engine.

Use python -m tests.network_smoke.gateway_control with a trusted, already
installed Python image. No image builds, external networks, mounts, host DNS
changes or published ports. The only TCP target is this process's disposable
listener on a fresh private bridge. There is no support for remote engines.
"""
import argparse
import errno
import json
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile

import yaml

from scripts.installer import bridges


ROOT = Path(__file__).resolve().parents[2]
CLIENT = """
import socket, sys
client = socket.socket()
client.settimeout(3)
error = client.connect_ex((sys.argv[1], int(sys.argv[2])))
if not error:
    client.sendall(sys.argv[3].encode('ascii'))
client.close()
print(error)
"""


def run(*args, source=None):
    return subprocess.run(args, text=True, input=source, check=True, stdout=subprocess.PIPE,
                          timeout=90).stdout.strip()


def graph(path, image):
    source = yaml.safe_load(path.read_text())
    names = source["services"]["app"]["networks"]
    if set(names) != bridges.MEMBERSHIP["app"] or len(names) != 3:
        raise ValueError("unexpected reference app networks")
    networks = {name: source["networks"][name] for name in names}
    isolated = {"driver": "bridge", "internal": True, "enable_ipv6": False,
                "driver_opts": {bridges.ISOLATED: "isolated"}}
    for network in networks.values():
        if network not in (isolated, {"internal": True}):
            raise ValueError("only reference private bridges can be tested")
    common = dict(image=image, pull_policy="never", read_only=True, user="65532:65532",
                  cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
                  dns=["127.0.0.1"], dns_search=["."], mem_limit="64m", pids_limit=16,
                  entrypoint=["python", "-ISB", "-c", "import time; time.sleep(480)"])
    return dict(networks=networks | {"control": {"internal": True}},
                services={"app": common | {"networks": names},
                          "peer": common | {"networks": ["services"]},
                          "positive": common | {"networks": ["control"]}})


def probe(compose, service, gateway, *, blocked):
    with socket.socket() as server:
        server.settimeout(5)
        server.bind((gateway, 0))
        server.listen(1)
        nonce = secrets.token_hex()
        result = int(run(*compose, "exec", "-T", service, "python", "-ISB", "-",
                         gateway, str(server.getsockname()[1]), nonce, source=CLIENT))
        if not result:
            connection, _ = server.accept()
            with connection, connection.makefile("rb") as stream:
                connection.settimeout(3)
                if stream.read(len(nonce)) != nonce.encode():
                    raise RuntimeError("wrong control response")
        if blocked and not result:
            raise AssertionError("restricted app reached the synthetic listener on its host gateway")
        if result != (errno.ENETUNREACH if blocked else 0):
            raise RuntimeError("TCP positive control or network-unreachable check failed")


def diagnose(docker, compose):
    def endpoints(service):
        identifier = run(*compose, "ps", "-q", service)
        return json.loads(run(*docker, "inspect", "--format",
                              "{{json .NetworkSettings.Networks}}", identifier))

    def inspect(network):
        return run(*docker, "network", "inspect", "--format", bridges.INSPECT, network)

    def gateway(network):
        info, = json.loads(run(*docker, "network", "inspect", network))
        pool, = info["IPAM"]["Config"]
        bridge, = json.loads(run("ip", "-j", "address", "show", "dev", "br-" + info["Id"][:12]))
        address = pool.get("Gateway")
        addresses = {row["local"] for row in bridge["addr_info"] if row["family"] == "inet"}
        if addresses != ({address} if address else set()):
            raise RuntimeError("host addresses disagree with bridge inventory")
        return address

    positive, = endpoints("positive")
    host = gateway(positive)
    if not host:
        raise RuntimeError("positive control has no host address")
    probe(compose, "positive", host, blocked=False)
    print("Synthetic host listener reachable from the ordinary internal bridge.", flush=True)
    attached = endpoints("app")
    for network in attached:
        address = gateway(network)
        if address:
            probe(compose, "app", address, blocked=True)
            raise AssertionError("unexpected gateway on restricted network")
    bridges.verify_membership("app", attached, inspect)
    peer, = endpoints("peer").values()
    proof = run(*compose, "exec", "-T", "app", "python", "-ISB", "-", peer["IPAddress"], host,
                source=Path(__file__).with_name("host_gateway.py").read_text())
    probe(compose, "app", host, blocked=True)
    print(json.dumps(json.loads(proof) | {"addressless_bridges": len(attached),
                                          "tcp_positive": True, "tcp_network_unreachable": True}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docker-context", required=True)
    parser.add_argument("--image", required=True, help="local, trusted, volume-free Python 3 image")
    parser.add_argument("--compose", type=Path, default=ROOT / "compose.yaml")
    args = parser.parse_args()
    docker = ["docker", "--context", args.docker_context]
    image = json.loads(run(*docker, "image", "inspect", "--format", "{{json .Config}}", args.image))
    if image.get("Volumes") or image.get("Healthcheck"):
        raise ValueError("the probe image must have no volumes or healthchecks")
    with tempfile.TemporaryDirectory() as temporary:
        config = Path(temporary) / "compose.json"
        config.write_text(json.dumps(graph(args.compose, args.image)))
        compose = [*docker, "compose", "-p", "bridge-check-" + secrets.token_hex(8), "-f", str(config)]
        try:
            run(*compose, "up", "-d", "--pull", "never", "--no-build")
            diagnose(docker, compose)
        finally:
            run(*compose, "down", "-t", "2")


if __name__ == "__main__":
    main()
