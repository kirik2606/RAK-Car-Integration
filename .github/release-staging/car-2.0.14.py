"""One fixed private draft; no tag, latest update, artifact rebuild or promotion."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile

REPO = "kirik2606/RAK-Car-Integration"
SOURCE = "134a837cae35c762d6879c0a59e394295e2e1a0a"
TREE = "0d03f7fbca5beac27b4e2a38d83431dd965ae2ca"
BRANCH = "release/telemetry-field-merge-2.0.14"
DRAFT_BRANCH = "drafting/car-2.0.14-verified-package"
RUN, ARTIFACT = 51399540816, 17690798202
ARCHIVE = "40113fb234b8dab9a7a088b16896388dd06f48562a15f6205fc03af45bc630ae"
JOBS = {
    "validation":158814970618,"gateway-location (eb46bbaa8c35e9adea39109a93acd18bf2084c84)":158814970648,
    "gateway-location (fa4e0c8305a3b344c302753fe6942665beae9eac)":158814970702,
    "core":158814970734,"dependencies":158814970916,"package":158814972733
}
EXACT = {"rak_car.zip": (147018, "409ac2433a0cbef561816701c7f12e2bafb3b104e7c56f888e3201844d034a94"),
         "rak_car.zip.sha256": (78, "ac799ab04fee24495f2a7dc5bd7be938c00608c36e5e0b467fe0d1c4bbb46f03")}
TAG = "v2.0.14"
NOTES_DIGEST = "27d4d49d6f2dcdd26e2e0464f80801ce8376320f43791eb249c23f02d7cd302a"
def require(ok, label):
    if not ok:
        raise SystemExit("REFUSED: "+label)
def gh(path, *, opt=(), data=None):
    cmd=["gh","api",*opt,f"repos/{REPO}/{path}"]
    return subprocess.check_output(cmd,input=data)
def get(path):
    return json.loads(gh(path))
def digest(b):
    return hashlib.sha256(b).hexdigest()
def public(path, status):
    url="https://api.github.com/repos/"+REPO+"/"+path+"?check="+os.environ["GITHUB_RUN_ID"]
    try:
        with urllib.request.urlopen(urllib.request.Request(url,headers={"Cache-Control":"no-cache"}),timeout=30) as reply:
            code, data = reply.status, json.load(reply)
    except urllib.error.HTTPError as error:
        code, data = error.code, json.loads(error.read())
    require(code==status,"public read "+path)
    if status==404: require(data.get("message")=="Not Found","unexpected 404")
    return data
def visibility():
    for path in ["git/ref/tags/"+TAG,"releases/tags/"+TAG]: public(path,404)
    old=public("releases/latest",200)
    require((old["id"],old["tag_name"],old["draft"],old["prerelease"])==(494333400,"v2.0.13",False,False)
            and {x["id"] for x in old["assets"]}=={927095017,927095093},"expected previous public Latest")
def provenance():
    e=os.environ; sha=e["GITHUB_SHA"]
    require(e["GITHUB_REPOSITORY"]==REPO and e["GITHUB_EVENT_NAME"]=="push" and e["GITHUB_REF"]=="refs/heads/"+DRAFT_BRANCH
            and e["GITHUB_ACTOR"]==e["GITHUB_TRIGGERING_ACTOR"]=="kirik2606" and e["GITHUB_RUN_ATTEMPT"]=="1","run context")
    require(get("git/ref/heads/"+DRAFT_BRANCH)["object"]["sha"]==sha and get("git/ref/heads/"+BRANCH)["object"]["sha"]==SOURCE,"heads changed")
    tip=get("git/commits/"+sha); require([p["sha"] for p in tip["parents"]]==[SOURCE],"unexpected draft parent")
    require(get("git/commits/"+SOURCE)["tree"]["sha"]==TREE,"tested source tree")
    run=get("actions/runs/"+str(RUN))
    require((run["workflow_id"],run["path"],run["run_attempt"],run["status"],run["conclusion"],run["event"],run["head_sha"],run["head_branch"])
            ==(465799225,".github/workflows/validate-stable-2.0.14.yml",1,"completed","success","push",SOURCE,BRANCH),"validated run")
    jobs=get(f"actions/runs/{RUN}/attempts/1/jobs?per_page=100")
    require(jobs["total_count"]==len(JOBS) and {j["name"]:j["id"] for j in jobs["jobs"]}==JOBS
            and all(j["status"]=="completed" and j["conclusion"]=="success" and j["head_sha"]==SOURCE for j in jobs["jobs"]),"all exact green jobs")
    a=get("actions/artifacts/"+str(ARTIFACT))
    require(a["id"]==ARTIFACT and not a["expired"] and a["name"]=="rak-car-2.0.14-validated-package"
            and a["digest"]=="sha256:"+ARCHIVE and a["size_in_bytes"]==120353
            and a["workflow_run"]["id"]==RUN and a["workflow_run"]["head_sha"]==SOURCE and a["workflow_run"]["head_branch"]==BRANCH,"artifact metadata")
    raw=gh(f"actions/artifacts/{ARTIFACT}/zip"); require(digest(raw)==ARCHIVE,"immutable workflow artifact")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(len(z.namelist())==3 and set(z.namelist())==set(EXACT)|{"source-sha"} and z.testzip() is None,"outer package")
        require(z.read("source-sha").decode().strip()==SOURCE,"source marker")
        values={n:z.read(n) for n in EXACT}
    for n,b in values.items(): require((len(b),digest(b))==EXACT[n],n)
    require(values["rak_car.zip.sha256"].decode().split()==[EXACT["rak_car.zip"][1],"rak_car.zip"],"sidecar")
    with zipfile.ZipFile(io.BytesIO(values["rak_car.zip"])) as z:
        require(len(z.namelist())==48 and z.testzip() is None,"component contents")
        m=json.loads(z.read("manifest.json")); require((m["domain"],m["version"])==("rak_car","2.0.14"),"component version")
    return values
def still_draft(r):
    require(r["draft"] is True and not r["prerelease"] and r["published_at"] is None
            and r["tag_name"]==TAG and r["target_commitish"]==SOURCE and type(r["id"]) is int,"not exact unpublished draft")
def run(mode):
    require(mode in ("verify","draft"),"unsupported mode")
    values=provenance(); visibility()
    matches=gh("releases?per_page=100",opt=("--paginate","--jq",'.[] | select(.tag_name=="v2.0.14") | .id')).strip()
    require(not matches,"there is already a matching release or draft; not overwriting")
    if mode=="verify":
        print("Verified official ZIP/sidecar, provenance, all six jobs, old Latest and absence of public tag; no writes.");return
    notes=Path(".github/release-staging/car-2.0.14-notes.md").read_text()
    require(digest(notes.encode())==NOTES_DIGEST,"exact release notes")
    body={"tag_name":TAG,"target_commitish":SOURCE,"name":"RAK Car Integration 2.0.14","body":notes,"draft":True,"prerelease":False,"make_latest":"false"}
    r=json.loads(gh("releases",opt=("--method","POST","--input","-"),data=json.dumps(body).encode()))
    still_draft(r); rid=r["id"]; require(not r["assets"],"unexpected prepopulated assets")
    print("DRAFT_CREATED_ONLY",rid,flush=True)
    for n,b in values.items():
        still_draft(get(f"releases/{rid}"))
        req=urllib.request.Request(f"https://uploads.github.com/repos/{REPO}/releases/{rid}/assets?name={n}",data=b,method="POST",
                        headers={"Authorization":"Bearer "+os.environ["GH_TOKEN"],"Content-Type":"application/zip" if n.endswith(".zip") else "text/plain"})
        with urllib.request.urlopen(req,timeout=60) as res: a=json.load(res)
        require(a["name"]==n and a["state"]=="uploaded" and a["digest"]=="sha256:"+EXACT[n][1] and a["size"]==len(b),"asset integrity")
    r=get(f"releases/{rid}"); still_draft(r)
    require(len(r["assets"])==len(EXACT) and {x["name"] for x in r["assets"]}==set(EXACT),"asset set")
    for a in r["assets"]:
        n=a["name"]; downloaded=gh(f'releases/assets/{a["id"]}',opt=("-H","Accept: application/octet-stream"))
        require(downloaded==values[n] and a["digest"]=="sha256:"+EXACT[n][1],"private asset readback")
    visibility()
    print("DRAFT_READY",rid,[(a["id"],a["name"],a["digest"],a["size"]) for a in r["assets"]],flush=True)

if __name__=="__main__": run(sys.argv[1])
