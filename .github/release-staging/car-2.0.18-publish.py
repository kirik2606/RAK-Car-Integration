"""Publish the already validated 2.0.18 package; no rebuild or tag overwrite."""
import hashlib
import io
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
import zipfile

REPO = "kirik2606/RAK-Car-Integration"
SOURCE = "a59414133fc3d9b9a84d0e94355b0eeb0f0f6614"
TREE = "9736a51157de0e7fff38eadb566b2fcb1a4328c5"
BRANCH = "release/tecel-wake-2.0.18"
RELEASE_BRANCH = "promotion/car-2.0.18-verified-package"
RUN = 51590599111
TAG = "v2.0.18"
VERSION = "2.0.18"
EXPECTED = {"core", "validation", "package", "dependencies",
            "gateway-location (44e1941ca462fff08e650b1388d8b6001add415b)",
            "gateway-location (eb46bbaa8c35e9adea39109a93acd18bf2084c84)"}
FILES = {"rak_car.zip", "rak_car.zip.sha256"}

def need(ok, message):
    if not ok:
        raise RuntimeError("REFUSED: " + message)

def gh(path, *, opt=(), data=None):
    return subprocess.check_output(["gh", "api", *opt, f"repos/{REPO}/{path}"], input=data)

def get(path):
    return json.loads(gh(path))

def sha(b):
    return hashlib.sha256(b).hexdigest()

def verified_package():
    e = os.environ
    need(e["GITHUB_REPOSITORY"] == REPO and e["GITHUB_REF"] == "refs/heads/" + RELEASE_BRANCH
         and e["GITHUB_ACTOR"] == e["GITHUB_TRIGGERING_ACTOR"] == "kirik2606"
         and e["GITHUB_EVENT_NAME"] == "push" and e["GITHUB_RUN_ATTEMPT"] == "1", "run context")
    need(get("git/ref/heads/" + RELEASE_BRANCH)["object"]["sha"] == e["GITHUB_SHA"], "promotion head")
    commit = get("commits/" + e["GITHUB_SHA"])
    need([p["sha"] for p in commit["parents"]] == [SOURCE], "promotion parent")
    need({(f["filename"], f["status"]) for f in commit["files"]} ==
         {(".github/release-staging/car-2.0.18-publish.py", "added"),
          (".github/workflows/publish-verified-car-2.0.18.yml", "added")}, "promotion tree scope")
    need(get("git/ref/heads/" + BRANCH)["object"]["sha"] == SOURCE, "candidate head")
    c = get("git/commits/" + SOURCE)
    need(c["tree"]["sha"] == TREE and [p["sha"] for p in c["parents"]] == ["3f75a747c955ad0be7fb5b61f9399c23b306bb5c"], "exact candidate tree and lineage")
    run = get(f"actions/runs/{RUN}")
    need((run["path"], run["event"], run["head_sha"], run["head_branch"], run["status"], run["conclusion"])
         == (".github/workflows/validate-stable-2.0.18.yml", "push", SOURCE, BRANCH, "completed", "success"),
         "exact successful CI")
    attempt = run["run_attempt"]
    need(attempt == 2 and run["workflow_id"] == 466857825, "exact reviewed run attempt and workflow")
    jobs = get(f"actions/runs/{RUN}/attempts/{attempt}/jobs?per_page=100")
    need(jobs["total_count"] == 6 and {x["name"] for x in jobs["jobs"]} == EXPECTED
         and {x["name"]: x["id"] for x in jobs["jobs"]} == {'gateway-location (44e1941ca462fff08e650b1388d8b6001add415b)': 159458846266, 'dependencies': 159458847624, 'gateway-location (eb46bbaa8c35e9adea39109a93acd18bf2084c84)': 159458848368, 'validation': 159458848686, 'core': 159458928601, 'package': 159458942689}
         and all(x["head_sha"] == SOURCE and x["status"] == "completed" and x["conclusion"] == "success"
                 for x in jobs["jobs"]), "all six expected jobs green")
    artifacts = get(f"actions/runs/{RUN}/artifacts?name=rak-car-2.0.18-validated-package")["artifacts"]
    need(len(artifacts) == 1, "unique package")
    a = artifacts[0]
    need(a["id"] == 17768888796 and a["digest"] == "sha256:41ddf6895b2cd64849f5758cde1d9e95e19a5534b9ac110cd82494530587c51b" and a["size_in_bytes"] == 126623, "independently verified immutable artifact")
    need(a["name"] == "rak-car-2.0.18-validated-package" and not a["expired"]
         and a["workflow_run"]["id"] == RUN and a["workflow_run"]["head_sha"] == SOURCE
         and a["workflow_run"]["head_branch"] == BRANCH, "package provenance")
    raw = gh(f"actions/artifacts/{a['id']}/zip")
    need(a["digest"] == "sha256:" + sha(raw) and a["size_in_bytes"] == len(raw), "archive bytes")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        need(len(z.namelist()) == 3 and set(z.namelist()) == FILES | {"source-sha"} and z.testzip() is None,
             "archived files")
        need(z.read("source-sha").decode().strip() == SOURCE, "source marker")
        values = {n: z.read(n) for n in FILES}
    need(len(values["rak_car.zip"]) == 153251 and sha(values["rak_car.zip"]) == "b6ed111f0b64931f8d8f717c7523b431778c3a5d919f08b6fbb345c35a27b5c8" and
         len(values["rak_car.zip.sha256"]) == 78 and sha(values["rak_car.zip.sha256"]) == "804280c6f2cd9eb376154554081de39aca9d0eaac1a16c915d6658e69137ffce", "exact reviewed package bytes")
    need(values["rak_car.zip.sha256"].decode().split() == [sha(values["rak_car.zip"]), "rak_car.zip"], "sidecar")
    with zipfile.ZipFile(io.BytesIO(values["rak_car.zip"])) as z:
        need(z.testzip() is None and len(z.namelist()) == len(set(z.namelist())), "component integrity")
        m = json.loads(z.read("manifest.json"))
        need((m["domain"], m["version"]) == ("rak_car", VERSION), "component version")
    print("SIX_JOBS_AND_EXACT_PACKAGE_VERIFIED", RUN, a["id"], [(n, len(b), sha(b)) for n,b in values.items()], flush=True)
    return values

def metadata(r, draft, values):
    need(r["tag_name"] == TAG and r["target_commitish"] == SOURCE and r["draft"] is draft
         and r["prerelease"] is False, "release identity")
    need(len(r["assets"]) == 2 and {a["name"] for a in r["assets"]} == FILES, "exact release assets")
    for a in r["assets"]:
        b = values[a["name"]]
        need(a["state"] == "uploaded" and a["size"] == len(b) and a["digest"] == "sha256:" + sha(b),
             "asset metadata")
    return r["assets"]

def main():
    values = verified_package()
    prior = get("releases/latest")
    need(prior["id"] == 495895442 and prior["tag_name"] == "v2.0.17" and not prior["draft"] and not prior["prerelease"], "previous Latest changed")
    result = subprocess.run(["git", "ls-remote", "--exit-code", f"https://github.com/{REPO}.git", f"refs/tags/{TAG}"],
                            capture_output=True, timeout=30)
    need(result.returncode == 2 and not result.stdout, "new tag already exists or could not verify absence")
    matches = gh("releases?per_page=100", opt=("--paginate", "--jq", f'.[] | select(.tag_name=="{TAG}") | .id')).strip()
    need(not matches, "matching draft/release already exists; inspect instead of overwriting")
    changelog = subprocess.check_output(["git", "show", "HEAD:CHANGELOG.md"], text=True)
    marker = f"## {VERSION}\n"
    need(changelog.count(marker) == 1, "unique release notes")
    notes = changelog.split(marker, 1)[1].split("\n## ", 1)[0].strip()
    need(bool(notes), "release notes")
    r = json.loads(gh("releases", opt=("--method", "POST", "--input", "-"), data=json.dumps({
        "tag_name": TAG, "target_commitish": SOURCE, "name": f"RAK Car Integration {VERSION}",
        "body": notes, "draft": True, "prerelease": False, "make_latest": "false"}).encode()))
    rid = r["id"]
    need(r["draft"] and r["tag_name"] == TAG and r["target_commitish"] == SOURCE and not r["assets"], "new private draft")
    print("DRAFT_CREATED", rid, flush=True)
    for n, b in values.items():
        req = urllib.request.Request(f"https://uploads.github.com/repos/{REPO}/releases/{rid}/assets?name={n}",
            data=b, method="POST", headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"],
                                           "Content-Type": "application/octet-stream"})
        with urllib.request.urlopen(req, timeout=60) as response:
            a = json.load(response)
        need(a["name"] == n and a["size"] == len(b) and a["digest"] == "sha256:" + sha(b), "upload receipt")
    assets = metadata(get(f"releases/{rid}"), True, values)
    for a in assets:
        need(gh(f"releases/assets/{a['id']}", opt=("-H", "Accept: application/octet-stream")) == values[a["name"]],
             "draft asset byte readback")
    need(get("releases/latest")["tag_name"] == "v2.0.17", "previous Latest changed during preparation")
    r = json.loads(gh(f"releases/{rid}", opt=("--method", "PATCH", "--input", "-"),
                      data=json.dumps({"draft": False, "prerelease": False, "make_latest": "true"}).encode()))
    metadata(r, False, values)
    print("PROMOTED", rid, flush=True)
    for attempt in range(10):
        try:
            latest = get("releases/latest")
            need(latest["id"] == rid and get(f"commits/{TAG}")["sha"] == SOURCE, "latest/tag")
            for a in metadata(latest, False, values):
                url = f"https://github.com/{REPO}/releases/download/{TAG}/{a['name']}"
                need(a["browser_download_url"] == url, "public asset URL")
                with urllib.request.urlopen(url, timeout=60) as response:
                    need(response.read(len(values[a["name"]]) + 1) == values[a["name"]], "public asset byte readback")
            print("PUBLIC_STABLE_VERIFIED", rid, TAG, SOURCE, flush=True)
            return
        except (RuntimeError, urllib.error.URLError, TimeoutError):
            if attempt == 9:
                raise
            time.sleep(3)

if __name__ == "__main__":
    main()
