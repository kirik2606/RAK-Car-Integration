"""Read-only validation of one immutable synthetic Car+Gateway pairing."""
from base64 import b64decode


def verify_pairing(opts, get, require):
    pair = opts["pairing"]  # Absence never permits staging/publishing.
    rid, head = pair["run_id"], pair["sha"]
    require(type(rid) is int and rid > 0 and isinstance(head, str) and len(head) == 40
            and all(c in "0123456789abcdef" for c in head), "Unpinned pair verification")
    branch = pair["branch"]
    run = get(f"/actions/runs/{rid}")
    require(run["id"] == rid and run["head_repository"]["full_name"] == opts["repo"]
            and run["head_sha"] == head and run["head_branch"] == branch
            and run["workflow_id"] == pair["workflow_id"]
            and run["path"] == ".github/workflows/" + pair["workflow_file"]
            and run["event"] == "push" and run["status"] == "completed" and run["run_attempt"] == pair["run_attempt"]
            and run["conclusion"] == "success", "Unverified pair CI run")
    matches = get(f"/actions/runs/{rid}/attempts/{run['run_attempt']}/jobs?per_page=100")["jobs"]
    for name in pair["jobs"]:
        rows = [job for job in matches if job["name"] == name]
        require(len(rows) == 1 and rows[0]["conclusion"] == "success", f"Pair job not green: {name}")
    require(pair["jobs"] == ["car-gateway-pair"], "Missing exact pair test gate")
    require(get("/git/ref/heads/" + branch)["object"]["sha"] == head, "Pair branch moved")
    raw = get("/contents/.github/rak_pair_inputs.json?ref=" + head)
    require(raw["encoding"] == "base64" and raw["size"] < 4096, "Unexpected pair manifest format")
    import json
    pins = json.loads(b64decode(raw["content"]))
    require(pins == pair["inputs"] and pins["car"] ==
            {"repo": opts["repo"], "sha": opts["head_sha"], "version": opts["version"]},
            "Pair run does not cover this Car candidate")
    gw = pins["gateway"]
    require(pins["ha_core"] == "2026.12.0" and gw["repo"] == "kirik2606/RAK-HA-Integration"
            and isinstance(gw["sha"], str) and len(gw["sha"]) == 40
            and all(c in "0123456789abcdef" for c in gw["sha"])
            and isinstance(gw["version"], str) and bool(gw["version"]), "Gateway pairing incomplete")
