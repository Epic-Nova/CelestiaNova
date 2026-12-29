"""Term-fenced mTLS updates for pre-enrolled blue/green routing slots.

The remote release can never choose a target URL, hook or client certificate.
"""
import uuid

from fleet_common import call, elected, name


class Traffic:
    def __init__(self, cfg, role):
        self.cfg, self.role = cfg, role
        config = cfg["traffic_registry"]
        spec = config["roles"][role]
        self.service = name(spec["service"])
        self.slots = tuple(name(key) for key in spec["slots"])
        self.addresses = spec.get("addresses", {})
        if not isinstance(self.addresses, dict) or set(self.addresses) - set(self.slots):
            raise ValueError("Address for undeclared routing slot")
        if not (cfg.get("traffic_hook") and 2 <= len(self.slots) <= 128 and len(set(self.slots)) == len(self.slots)):
            raise ValueError("Managed routes require a trusted local hook and distinct routing slots")
        self.primary, self.term = elected(cfg)
        self.origin = config["origins"][self.primary]

    def _post(self, action, slot, **fields):
        if slot not in self.slots:
            raise PermissionError("Routing slot is not assigned")
        message = dict(action=action, role=self.role, term=self.term, id=slot, service=self.service, **fields)
        row = call(self.cfg, self.origin, "/v1/server-registry/event", message, mutual=True, timeout=6)
        if (row["id"] != slot or row["service"] != self.service or row["role"] != self.role or
                row["manager"] != self.cfg["host"]):
            raise PermissionError("Unbound routing response")
        return row

    def _change(self, action, route, **fields):
        row = self._post("inspect", route["id"])
        if action == "stop" and row["state"] == "empty":
            return  # The host journal may have missed a successful retirement response.
        if row["boot_id"] != route["boot_id"]:
            raise PermissionError("Slot has a different boot identity")
        return self._post(action, route["id"], boot_id=route["boot_id"],
                          instance_revision=row["instance_revision"], **fields)

    def phase(self, item):
        route = item["routing"]
        row = self._post("inspect", route["id"])
        if row["boot_id"] != route["boot_id"] or (
                row["state"] != "retired" and row["version"] != item["version"]):
            raise PermissionError("Mismatched release identity")
        return row["state"]

    def confirm_shutdown(self, item):
        self._change("killed", item["routing"], stopped=True)

    def prepare(self, candidate, restart=False):
        previous = candidate.get("routing")
        if restart != bool(previous):
            raise ValueError("Untracked replacement")
        for slot in self.slots:
            if restart and slot != previous["id"]:
                continue
            row = self._post("inspect", slot)
            if not restart and row["state"] != "empty":
                continue
            if restart and row["boot_id"] != previous["boot_id"]:
                raise PermissionError("Replaced instance cannot restart")
            route = {"id": slot, "boot_id": uuid.uuid4().hex}
            self._post("restart" if restart else "warm", slot, instance_revision=row["instance_revision"],
                       boot_id=route["boot_id"], version=candidate["version"],
                       previous_boot=previous["boot_id"] if restart else None,
                       **({"address": self.addresses[slot]} if slot in self.addresses else {}))
            candidate["routing"] = route
            return
        raise RuntimeError("No free routing slot")

    def activate(self, candidate, old=None):
        previous = {**old["routing"], "due": old["due"]} if old else None
        self._change("activate", candidate["routing"], previous=previous)

    def abort(self, candidate, old):
        if "routing" in candidate:
            self._change("abort", candidate["routing"], previous=old["routing"] if old else None)

    def drain(self, old, active, stopped=False):
        if stopped and self._post("inspect", old["routing"]["id"])["state"] == "empty":
            return
        self._change("drain", old["routing"], active=active["routing"])

    def stopped(self, old):
        self._change("stop", old["routing"])


def for_role(cfg, role, state):
    if role in cfg.get("traffic_registry", {}).get("roles", {}):
        if state and "routing" not in state["active"]:
            raise RuntimeError("Enroll existing service instances before enabling routing")
        return Traffic(cfg, role)
    if state and "routing" in state["active"]:
        raise RuntimeError("Managed routing configuration missing")
    return None
