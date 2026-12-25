"""Publish the already validated 26.12.25.1 package; no rebuild or tag overwrite."""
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
SOURCE = '5143efde2331ccbbd66496f5319b40624817b59a'
TREE = 'c7a2c5d93bde818967045aa31c5bec2047e74088'
BRANCH = "release/calver-26.12.25.1"
RELEASE_BRANCH = "promotion/car-26.12.25.1-verified-package"
RUN = 51731456540
TAG = "v26.12.25.1"
VERSION = "26.12.25.1"
EXPECTED = {"core", "validation", "package", "dependencies",
            "gateway-location (e812808e99f7a09bdc150a50e03c07ebd45d9f75)",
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
         {(".github/release-staging/car-26.12.25.1-publish.py", "added"),
          (".github/workflows/publish-verified-car-26.12.25.1.yml", "added")}, "promotion tree scope")
    need(get("git/ref/heads/" + BRANCH)["object"]["sha"] == SOURCE, "candidate head")
    c = get("git/commits/" + SOURCE)
    need(c["tree"]["sha"] == TREE and [p["sha"] for p in c["parents"]] == ['f4f5bddd29e798b150291ec635733696cfb9c21c'], "exact candidate tree and lineage")
    need(get("compare/8c72eb9bd4bf1ad8193b17d5b4f9e64ab2d43b32..."+SOURCE)["merge_base_commit"]["sha"] == "8c72eb9bd4bf1ad8193b17d5b4f9e64ab2d43b32", "exact reviewed previous main ancestry")
    run = get(f"actions/runs/{RUN}")
    need((run["path"], run["event"], run["head_sha"], run["head_branch"], run["status"], run["conclusion"])
         == (".github/workflows/validate-stable-26.12.25.1.yml", "push", SOURCE, BRANCH, "completed", "success"),
         "exact successful CI")
    attempt = run["run_attempt"]
    need(attempt == 1 and run["workflow_id"] == 467668742, "exact reviewed run attempt and workflow")
    jobs = get(f"actions/runs/{RUN}/attempts/{attempt}/jobs?per_page=100")
    need(jobs["total_count"] == 6 and {x["name"] for x in jobs["jobs"]} == EXPECTED
         and {x["name"]: x["id"] for x in jobs["jobs"]} == {'gateway-location (e812808e99f7a09bdc150a50e03c07ebd45d9f75)': 159921224400, 'dependencies': 159921224519, 'gateway-location (eb46bbaa8c35e9adea39109a93acd18bf2084c84)': 159921224390, 'validation': 159921224480, 'core': 159921224194, 'package': 159921224512}
         and all(x["head_sha"] == SOURCE and x["status"] == "completed" and x["conclusion"] == "success"
                 for x in jobs["jobs"]), "all six expected jobs green")
    artifacts = get(f"actions/runs/{RUN}/artifacts?name=rak-car-26.12.25.1-validated-package")["artifacts"]
    need(len(artifacts) == 1, "unique package")
    a = artifacts[0]
    need(a["id"] == 17826349690 and a["digest"] == "sha256:35a58784dcdc60167ac1dce26c905b0f91d9bb1d932750aff5741575c170231f" and a["size_in_bytes"] == 132972, "independently verified immutable artifact")
    need(a["name"] == "rak-car-26.12.25.1-validated-package" and not a["expired"]
         and a["workflow_run"]["id"] == RUN and a["workflow_run"]["head_sha"] == SOURCE
         and a["workflow_run"]["head_branch"] == BRANCH, "package provenance")
    raw = gh(f"actions/artifacts/{a['id']}/zip")
    need(a["digest"] == "sha256:" + sha(raw) and a["size_in_bytes"] == len(raw), "archive bytes")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        need(len(z.namelist()) == 3 and set(z.namelist()) == FILES | {"source-sha"} and z.testzip() is None,
             "archived files")
        need(z.read("source-sha").decode().strip() == SOURCE, "source marker")
        values = {n: z.read(n) for n in FILES}
    need(len(values["rak_car.zip"]) == 159632 and sha(values["rak_car.zip"]) == "0ba0739708cc5f1039e784812b2b28fcaf5c4b63189f6b6b9cab407326fb3825" and
         len(values["rak_car.zip.sha256"]) == 78 and sha(values["rak_car.zip.sha256"]) == "ce50a5de9ed9391a8a7e6e17421e88c9bd55b11a7109b770854f4257aed8149e", "exact reviewed package bytes")
    need(values["rak_car.zip.sha256"].decode().split() == [sha(values["rak_car.zip"]), "rak_car.zip"], "sidecar")
    with zipfile.ZipFile(io.BytesIO(values["rak_car.zip"])) as z:
        need(z.testzip() is None and len(z.namelist()) == len(set(z.namelist())), "component integrity")
        m = json.loads(z.read("manifest.json"))
        need((m["domain"], m["version"]) == ("rak_car", VERSION), "component version")
        need(len(z.namelist()) == 48 and set(json.loads(z.read("rak_provider_config.json"))) == {"ZONT_CLIENT_EMAIL"},
             "reviewed component inventory and provider config schema")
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

def verify_previous_latest():
    # Bound to prior published metadata and public bytes, before and after draft readback.
    prior = get("releases/latest")
    need(prior["id"] == 496559182 and prior["tag_name"] == 'v2.0.20'
         and prior["target_commitish"] == '935c026f02adcdb6130a08f4bc0e335cd7bd29a7'
         and get("commits/" + 'v2.0.20')["sha"] == '935c026f02adcdb6130a08f4bc0e335cd7bd29a7'
         and not prior["draft"] and not prior["prerelease"], "previous Latest changed")
    old_assets = {a["name"]: a for a in prior["assets"]}
    expected = {'rak_car.zip': (936509063, 157031, '9611ac1551d9b9611320e5c4ffaef1d753b06398345dc4f7ba1c4dd62bb15841'), 'rak_car.zip.sha256': (936509008, 78, '8ac57c645e09ee9e909a06e5059e792430e032d4bffcce5224eb4ebec7426e0a')}
    need(len(prior["assets"]) == 2 and set(old_assets) == set(expected), "previous Latest asset inventory")
    for n, (asset_id, size, digest) in expected.items():
        a = old_assets[n]
        need(a["id"] == asset_id and a["state"] == "uploaded" and a["size"] == size
             and a["digest"] == "sha256:" + digest, "previous Latest asset identity changed")
        url = f"https://github.com/{REPO}/releases/download/{prior['tag_name']}/{n}"
        need(a["browser_download_url"] == url, "previous public URL")
        with urllib.request.urlopen(url, timeout=60) as response:
            raw = response.read(size + 1)
        need(len(raw) == size and sha(raw) == digest, "previous Latest public asset readback")


def main():
    values = verified_package()
    verify_previous_latest()
    result = subprocess.run(["git", "ls-remote", "--exit-code", f"https://github.com/{REPO}.git", f"refs/tags/{TAG}"],
                            capture_output=True, timeout=30)
    need(result.returncode == 2 and not result.stdout, "new tag already exists or could not verify absence")
    matches = gh("releases?per_page=100", opt=("--paginate", "--jq", f'.[] | select(.tag_name=="{TAG}") | .id')).strip()
    need(not matches, "matching draft/release already exists; inspect instead of overwriting")
    # Notes reviewed in this two-file promotion commit; the validated source is unchanged.
    notes = 'Новый календарный номер выпуска: год, месяц, день и номер релиза за этот день.\n\n- Исправлено объединение частичных показаний сигнализаций: отсутствующие или некорректные поля не стирают последние подтверждённые значения; поздние пакеты не заменяют более новые данные.\n- Уточнено отображение конфликтующих показаний двигателя, сохранённых датчиков и времени автозапуска. Телеметрия не подменяет подтверждение выполнения команды.\n- Обновление имён и обнаружение устройств Home Assistant не создают дубликаты существующих сущностей.\n\nОбновление через HACS. Совместимый RAK HA Integration — 26.12.25.1. Минимальный Home Assistant — 2026.12.0. Повторно привязывать автомобили не требуется при обычном обновлении.\n'
    need(bool(notes.strip()), "release notes")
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
    verify_previous_latest()
    need(get("git/ref/heads/" + BRANCH)["object"]["sha"] == SOURCE, "candidate head changed during preparation")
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
