"""Only the application may opt into the project's regular bridge."""
import json
from pathlib import Path
import re

from platform_layout import backend_networks, require
import platform_setup as platform

ENDPOINTS = ('{"networks":{{json .NetworkSettings.Networks}},"ports":{{json .HostConfig.PortBindings}},'
             '"privileged":{{json .HostConfig.Privileged}}}')
BRIDGE = ('{"internal":{{json .Internal}},"name":{{json .Name}},"driver":{{json .Driver}},'
          '"project":{{json (index .Labels "com.docker.compose.project")}},'
          '"network":{{json (index .Labels "com.docker.compose.network")}}}')


def verify_runtime(state: dict, config: dict, ids: dict[str, str]) -> None:
    project = state["project"]
    require(state["mode"] == "single" and set(ids) == set(config["services"]), "wrong network topology")
    seen = {}
    for role, cid in ids.items():
        details = json.loads(platform.docker("inspect", "--format", ENDPOINTS, cid))
        require(not details["privileged"] and (role == "frontend" or not details["ports"]),
                "unexpected privileged service or published port")
        actual = details["networks"]
        expected = {project + "_" + key for key in config["services"][role]["networks"]}
        require(set(actual) == expected, "unexpected network attachment")
        for name, attachment in actual.items():
            nid = attachment["NetworkID"]
            require(re.fullmatch("[0-9a-f]{64}", nid) and seen.setdefault(name, nid) == nid,
                    "inconsistent network identity")
    for key in ("private", "web"):
        name = project + "_" + key
        info = json.loads(platform.docker("network", "inspect", "--format", BRIDGE, seen[name]))
        require(info == {"name": name, "project": project, "network": key, "driver": "bridge",
                         "internal": key == "private"}, "unexpected network owner or isolation")


def inspect(home: Path, state: dict, config: dict) -> dict:
    import platform_site as site

    require(state["mode"] == "single" and state["phase"] == "ready", "running single-host site required")
    ids = site.running(home, state, config)
    program = ("from pathlib import Path\n"
               "rows = Path('/proc/net/route').read_text().splitlines()[1:]\n"
               "print(any(r.split()[1]=='00000000' and r.split()[7]=='00000000' for r in rows))")
    route = platform.docker("exec", ids["backend"], "python", "-I", "-B", "-c", program)
    mode = state.get("backend_network", "isolated")
    require(route == str(mode == "egress"), "default route does not match backend network")
    return {"project": state["project"], "backend_network": mode, "database_internal": True,
            "default_route": route == "True"}


def switch(home: Path, state: dict, config: dict, target: str) -> dict:
    import platform_rollout as rollout

    networks = backend_networks(target)
    require(state["mode"] == "single" and target != state.get("backend_network", "isolated"),
            "a different single-host backend network is required")
    rollout.checkpoint(home, state, config, "set-network")
    rollout.stop(home, state)
    state["backend_network"] = target
    config["services"]["backend"]["networks"] = networks
    rollout.set_config(home, state, config)
    rollout.up(home, state, "--no-deps", *rollout.APP)
    return inspect(home, state, config)
