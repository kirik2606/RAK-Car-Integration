"""Promote just the authorized, immutable private draft. No rebuild or asset writes."""
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

REPO="kirik2606/RAK-Car-Integration"
SOURCE="134a837cae35c762d6879c0a59e394295e2e1a0a"
TREE="0d03f7fbca5beac27b4e2a38d83431dd965ae2ca"
CANDIDATE="release/telemetry-field-merge-2.0.14"
PROMOTION="promotion/car-2.0.14-exact-existing-draft-v3"
DRAFT_BRANCH="drafting/car-2.0.14-verified-package"
DRAFT_SHA="b6a7dfe2159df4e04a087e509e2e3e9d905e3d66"
RID=495005040
TAG="v2.0.14"
FILES={
 "rak_car.zip":(929576911,147018,"409ac2433a0cbef561816701c7f12e2bafb3b104e7c56f888e3201844d034a94"),
 "rak_car.zip.sha256":(929577028,78,"ac799ab04fee24495f2a7dc5bd7be938c00608c36e5e0b467fe0d1c4bbb46f03")}
CI=((51399540816,465799225,SOURCE,CANDIDATE,".github/workflows/validate-stable-2.0.14.yml",
     {"validation":158814970618,"gateway-location (eb46bbaa8c35e9adea39109a93acd18bf2084c84)":158814970648,
      "gateway-location (fa4e0c8305a3b344c302753fe6942665beae9eac)":158814970702,
      "core":158814970734,"dependencies":158814970916,"package":158814972733}),
    (51401033250,465817101,DRAFT_SHA,DRAFT_BRANCH,".github/workflows/private-draft-car-2.0.14.yml",
     {"verify":158820175385,"private-draft":158820329688}))
def need(ok,label):
 if not ok: raise RuntimeError(label)
def gh(path, *, opt=(), data=None):
 return subprocess.check_output(["gh","api",*opt,f"repos/{REPO}/{path}"],input=data)
def get(path):return json.loads(gh(path))
def sha(b):return hashlib.sha256(b).hexdigest()
def public_tag(present):
 ref="refs/tags/"+TAG
 result=subprocess.run(["git","ls-remote","--exit-code","https://github.com/"+REPO+".git",ref,ref+"^{}"],capture_output=True,timeout=40)
 if not present:
  need(result.returncode==2 and not result.stdout,"public tag not absent")
  return
 need(result.returncode==0,"public tag unavailable")
 refs=dict((line.split()[1],line.split()[0]) for line in result.stdout.decode().splitlines())
 need(ref in refs and refs.get(ref+"^{}",refs[ref])==SOURCE,"public tag wrong commit")

def public_page(tag,status):
 url="https://github.com/"+REPO+"/releases/tag/"+tag
 result=subprocess.check_output(["curl","--silent","--show-error","--retry","2","--max-time","30",
    "--header","Cache-Control: no-cache","--output","/dev/null","--write-out","%{http_code}",url]).decode()
 need(result==str(status),"unexpected public page HTTP "+result)

def public_latest(tag):
 url="https://github.com/"+REPO+"/releases/latest"
 result=subprocess.check_output(["curl","--fail","--location","--silent","--show-error","--retry","2","--max-time","30",
    "--output","/dev/null","--write-out","%{url_effective}",url]).decode()
 need(result=="https://github.com/"+REPO+"/releases/tag/"+tag,"unexpected public Latest")

def metadata(release,want_draft):
 need(release["id"]==RID and release["tag_name"]==TAG and release["target_commitish"]==SOURCE
     and release["draft"] is want_draft and release["prerelease"] is False
     and bool(release["published_at"]) is not want_draft,"unexpected release identity or publication state")
 assets=release["assets"]
 need(len(assets)==len(FILES) and {a["name"] for a in assets}==set(FILES),"unexpected asset set")
 for a in assets:
  aid,size,digest=FILES[a["name"]]
  need(a["state"]=="uploaded" and (a["id"],a["size"],a["digest"])==(aid,size,"sha256:"+digest),"unexpected asset metadata "+a["name"])
 return assets
def verify_bytes(b,n):
 _,size,digest=FILES[n];need(len(b)==size and sha(b)==digest,"unexpected asset bytes "+n)
 if n.endswith(".sha256"):need(b.decode().split()==[FILES["rak_car.zip"][2],"rak_car.zip"],"sidecar")
def preflight():
 e=os.environ;head=e["GITHUB_SHA"]
 need(e["GITHUB_REPOSITORY"]==REPO and e["GITHUB_REF"]=="refs/heads/"+PROMOTION and e["GITHUB_EVENT_NAME"]=="push"
      and e["GITHUB_ACTOR"]==e["GITHUB_TRIGGERING_ACTOR"]=="kirik2606" and e["GITHUB_RUN_ATTEMPT"]=="1","run context")
 for branch,commit in ((PROMOTION,head),(CANDIDATE,SOURCE),(DRAFT_BRANCH,DRAFT_SHA)):
  need(get("git/ref/heads/"+branch)["object"]["sha"]==commit,"moved branch "+branch)
 c=get("commits/"+head)
 need([p["sha"] for p in c["parents"]]==[SOURCE] and {(f["filename"],f["status"]) for f in c["files"]}
      =={(".github/workflows/promote-exact-car-2.0.14.yml","added"),(".github/release-staging/promote-exact-car-2.0.14.py","added")},"unexpected promotion commit")
 need(get("git/commits/"+SOURCE)["tree"]["sha"]==TREE,"unexpected candidate tree")
 for run,workflow,commit,branch,path,jobs in CI:
  r=get("actions/runs/"+str(run))
  need((r["workflow_id"],r["path"],r["run_attempt"],r["head_sha"],r["head_branch"],r["status"],r["conclusion"],r["event"])
      ==(workflow,path,1,commit,branch,"completed","success","push"),"CI run "+str(run))
  j=get(f"actions/runs/{run}/attempts/1/jobs?per_page=100")
  need(j["total_count"]==len(jobs) and {row["name"]:row["id"] for row in j["jobs"]}==jobs
      and all(row["status"]=="completed" and row["conclusion"]=="success" and row["head_sha"]==commit for row in j["jobs"]),"CI jobs "+str(run))
 public_tag(False);public_page(TAG,404);public_latest("v2.0.13")
 old=get("releases/latest")
 need((old["id"],old["tag_name"],old["draft"],old["prerelease"])==(494333400,"v2.0.13",False,False)
      and {a["id"] for a in old["assets"]}=={927095017,927095093},"unexpected previous latest")
 print("PUBLIC_AND_CI_GATE_VERIFIED",SOURCE,flush=True)

def verify_private():
 r=get("releases/"+str(RID))
 for a in metadata(r,True):
  verify_bytes(gh("releases/assets/"+str(a["id"]),opt=("-H","Accept: application/octet-stream")),a["name"])
 print("EXACT_PRIVATE_DRAFT_VERIFIED",RID,flush=True)
def verify_public():
 public_tag(True);public_page(TAG,200);public_latest(TAG)
 r=get("releases/latest")
 assets=metadata(r,False)
 need(get("commits/"+TAG)["sha"]==SOURCE,"public tag points to another commit")
 need(metadata(get("releases/tags/"+TAG),False)==assets,"public stable identity changed")
 for a in assets:
  url="https://github.com/"+REPO+"/releases/download/"+TAG+"/"+a["name"]
  need(a["browser_download_url"]==url,"public asset URL")
  with urllib.request.urlopen(url,timeout=60) as response:
   verify_bytes(response.read(FILES[a["name"]][1]+1),a["name"])
 print("EXACT_STABLE_PUBLIC",RID,TAG,SOURCE,[(a["id"],a["name"],a["digest"]) for a in assets],flush=True)
def run(mode):
 need(mode in ("verify","publish"),"unexpected mode")
 preflight()
 if mode=="verify":return
 verify_private()
 # Only publication can create this public tag. No tag/rematerialize/update assets calls.
 response=json.loads(gh("releases/"+str(RID),opt=("--method","PATCH","--input","-"),
      data=json.dumps({"draft":False,"prerelease":False,"make_latest":"true"}).encode()))
 metadata(response,False);print("PROMOTED_EXISTING_RELEASE",RID,flush=True)
 for attempt in range(6):
  try:verify_public();return
  except (RuntimeError,urllib.error.URLError,TimeoutError) as err:
   if attempt==5:raise
   time.sleep(3)
if __name__=="__main__":run(sys.argv[1])
