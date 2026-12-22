"""Publish only a pinned, byte-verified private draft after coordinated launcher GO."""
import argparse
import io
import zipfile
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def has_unpinned(value):
    """Unrendered local templates must fail before any GitHub call."""
    if value is None or isinstance(value, str) and "__PIN_" in value:
        return True
    if isinstance(value, dict):
        return any(has_unpinned(item) for item in value.values())
    if isinstance(value, list):
        return any(has_unpinned(item) for item in value)
    return False


def public_env():
    return {key:value for key,value in os.environ.items()
            if key not in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN')}


class GitHub:
    def __init__(self, repos, token, release_repo, draft_id):
        self.repos = frozenset(repos)
        self.token = token
        self.release_repo = release_repo
        self.release_path = f'/releases/{draft_id}'

    def call(self, repo, path, *, auth=True, accept='application/vnd.github+json',
             payload=None, statuses=(200,), download=False):
        require(repo in self.repos and path.startswith('/'), 'Unexpected API destination')
        if auth:
            require(repo == self.release_repo and not download,
                    'Never send release credentials outside the current repository API')
        if payload is not None:
            require(auth and path == self.release_path,
                    'Refuse mutation outside the exact approved release ID')
        host = 'github.com' if download else 'api.github.com/repos'
        url = f'https://{host}/{repo}{path}'
        with tempfile.TemporaryDirectory(prefix='rak-publish-readback-') as tmp:
            output=Path(tmp)/'response'
            args=['curl','--silent','--show-error','--max-time','40',
                  '--proto','=https','--proto-redir','=https','--output',str(output),
                  '--write-out','%{http_code}','-H',f'Accept: {accept}',
                  '-H','X-GitHub-Api-Version: 2022-11-28']
            headers=None
            if payload is None:
                args.append('--location')  # GET only; never replay a mutating redirect.
            if auth:
                require(bool(self.token) and all(ch.isascii() and not ch.isspace() for ch in self.token),
                        'Invalid release credential')
                args+=['--header','@-']
                headers=f'Authorization: Bearer {self.token}\n'.encode('ascii')
            if payload is not None:
                args+=['--request','PATCH','-H','Content-Type: application/json',
                       '--data-binary',json.dumps(payload,separators=(',',':'))]
            # Curl's normal redirect policy strips auth when the destination host changes.
            result=subprocess.run(args+[url], input=headers, env=public_env(),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            result_code=result.stdout.decode()
            require(result.returncode==0 and result_code.isdecimal() and int(result_code) in statuses,
                    f'Unexpected HTTP status {result_code!r}, exit {result.returncode}: {repo}{path}')
            return int(result_code),output.read_bytes()

    def get(self, repo, path, *, auth=True):
        return json.loads(self.call(repo,path,auth=auth)[1])

    def verify_public_latest(self, repo, tag):
        require(repo in self.repos,'Unexpected public GitHub repository')
        base='https://github.com/'+repo
        result=subprocess.run(['curl','--silent','--show-error','--location','--max-time','35',
                               '--proto','=https','--proto-redir','=https','--output','/dev/null',
                               '--write-out','%{http_code} %{url_effective}',base+'/releases/latest'],
                              capture_output=True,check=False,env=public_env())
        require(result.returncode==0 and result.stdout.decode()==f'200 {base}/releases/tag/{tag}',
                'Official public GitHub Latest does not resolve to the pinned release')

    def public_git_tag(self, repo, tag, *, absent_ok=False):
        require(repo in self.repos,'Unexpected public GitHub repository')
        prefix='refs/tags/'+tag
        env={**public_env(),'GIT_TERMINAL_PROMPT':'0'}
        result=subprocess.run(['git','-c','credential.helper=','ls-remote','--exit-code','--tags',
                               f'https://github.com/{repo}.git',prefix,prefix+'^{}'],
                              env=env,capture_output=True,check=False,timeout=35)
        if result.returncode==2 and absent_ok and not result.stdout:
            return None
        require(result.returncode==0,'Pinned public Git tag could not be resolved')
        lines=[line.split('\t') for line in result.stdout.decode().splitlines()]
        require(all(len(row)==2 and row[1] in (prefix,prefix+'^{}') for row in lines),'Unexpected Git refs')
        refs={ref:sha for sha,ref in lines}
        require(len(lines)==len(refs) and prefix in refs,'Public Git tag is ambiguous')
        return refs.get(prefix+'^{}',refs[prefix])


def release_shape(release, opts):
    require(release['id']==opts['draft_id'] and release['tag_name']==opts['tag'] and
            release['target_commitish']==opts['head_sha'] and release['name']==opts['title'] and
            release['prerelease'] is False and release['body']==opts['release_notes'],
            'Release ID, tag, target, title, notes or stability does not match')
    assets=release['assets']
    require(len(assets)==len(opts['assets']), 'Unexpected number of release assets')
    by_id={asset['id']:asset for asset in assets}
    for expected in opts['assets']:
        a=by_id.get(expected['id'])
        require(a is not None and a['name']==expected['name'] and a['digest']=='sha256:'+expected['sha256'] and
                a['state']=='uploaded' and a['size']==expected['size'], 'Wrong asset ID, name, size, state or digest')


def verify_assets(api, opts, *, public):
    repo,tag=opts['repo'],opts['tag']
    for expected in opts['assets']:
        path=f'/releases/download/{tag}/{expected["name"]}' if public else f'/releases/assets/{expected["id"]}'
        _,blob=api.call(repo,path,auth=not public,accept='application/octet-stream',download=public)
        require(len(blob)==expected['size'] and sha256(blob)==expected['sha256'],
                f'Actual asset bytes differ: {expected["name"]}')
        if expected['name']==opts['asset']+'.sha256':
            require(blob.decode().split()==[opts['asset_sha256'],opts['asset']],'Wrong checksum sidecar bytes')


def verify_source_runs(api,opts):
    repo=opts['repo']
    fields=('created_at','run_started_at','updated_at')
    require([g['id'] for g in opts['gates']]==[51008949013,51010342064,51011571416],
            'Not the reviewed split exact Car evidence')
    expected_failure={'package':[157480074763,'failure']}
    for gate in opts['gates']:
        rid=gate['id']
        spec=dict(id=rid,workflow_id=gate['workflow_id'],head_sha=gate['sha'],head_branch=gate['branch'],
                  check_suite_id=gate['check_suite_id'],run_attempt=1,event='push',status='completed',
                  conclusion=gate['conclusion'],path=gate['path'])
        live=api.get(repo,f'/actions/runs/{rid}')
        require(all(live[k]==v for k,v in spec.items()) and live['head_repository']['full_name']==repo
                and [live[k] for k in fields]==gate['summary_clock'],f'CI evidence changed: {rid}')
        prior=api.get(repo,f'/actions/runs/{rid}/attempts/1')
        require(all(prior[k]==v for k,v in spec.items()) and prior['head_repository']['full_name']==repo,
                f'CI attempt identity drift: {rid}')
        expected=gate['jobs']
        for route in (f'/actions/runs/{rid}/attempts/1/jobs?per_page=100',
                      f'/actions/runs/{rid}/jobs?filter=latest&per_page=100',
                      f'/actions/runs/{rid}/jobs?filter=all&per_page=100'):
            page=api.get(repo,route); jobs=page['jobs']
            require(page['total_count']==len(jobs)==len(expected)
                    and {j['name']:[j['id'],j['conclusion']] for j in jobs}==expected
                    and all(j['run_id']==rid and j['run_attempt']==1 and j['head_sha']==gate['sha']
                            and j['head_branch']==gate['branch'] and j['status']=='completed'
                            and j['conclusion'] in ('success','failure') for j in jobs),
                    f'Source/package/draft CI jobs are not exact: {rid}')
        failures={name:proof for name,proof in expected.items() if proof[1]!='success'}
        require(failures==(expected_failure if rid==51008949013 else {}),
                f'Unexpected failure or test waiver: {rid}')
        commit=api.get(repo,f"/commits/{gate['sha']}")
        require(commit['commit']['tree']['sha']==gate['tree'] and
                [x['sha'] for x in commit['parents']]==gate['parents'] and
                api.get(repo,f"/git/ref/heads/{gate['branch']}")['object']['sha']==gate['sha'],
                f'Exact product, package or private draft source changed: {rid}')
        if gate['launcher_paths']:
            paths=[[f['filename'],f['status'],f['sha']] for f in commit['files']]
            require(paths==gate['launcher_paths'] and gate['parents']==[opts['head_sha']],
                    f'Auxiliary workflow was not a direct workflow-only child: {rid}')
    require(opts['head_sha']==opts['gates'][0]['sha'], 'Car product pin mismatch')
    verify_exact_package(api,opts)


def verify_exact_package(api,opts):
    p=opts['exact_package']; repo=opts['repo']
    a=api.get(repo,f"/actions/artifacts/{p['id']}"); r=a['workflow_run']
    require(a['id']==p['id'] and a['name']==p['name'] and a['expired'] is False
            and a['size_in_bytes']==p['outer_size'] and a['digest']=='sha256:'+p['outer_sha']
            and r['id']==p['producing_run'] and r['head_sha']==p['launcher_sha'] and r['head_branch']==p['branch'],
            'Replacement packaging artifact provenance drift')
    _,raw=api.call(repo,f"/actions/artifacts/{p['id']}/zip")
    require(len(raw)==p['outer_size'] and sha256(raw)==p['outer_sha'],'Replacement package artifact bytes changed')
    expected={f['name']:f for f in opts['assets']}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(sorted(z.namelist())==sorted([*expected,'source-sha']) and z.testzip() is None
                and z.read('source-sha').decode().strip()==opts['head_sha'],
                'Replacement package is not the exact reviewed Car source')
        for name,f in expected.items():
            b=z.read(name)
            require(len(b)==f['size'] and sha256(b)==f['sha256'],f'Replacement byte mismatch: {name}')
        with zipfile.ZipFile(io.BytesIO(z.read(opts['asset']))) as pkg:
            m=json.loads(pkg.read(p['manifest']))
            require(pkg.testzip() is None and len(pkg.namelist())==p['files']
                    and m['domain']==p['domain'] and m['version']==opts['version'],
                    'Replacement Car package manifest/version/CRC changed')


def verify_dependency(api, dep):
    # Anonymous GitHub REST can hit shared rate limits from a cross-repo runner.
    # Independently pin the official public Latest, Git object, and actual asset
    # bytes; no credential leaves the current repository and no errors are ignored.
    repo,tag = dep['repo'],dep['tag']
    api.verify_public_latest(repo,tag)
    require(api.public_git_tag(repo,tag)==dep['head_sha'],
            'Unchanged public Gateway prerequisite is not exact; leave Car private')
    for asset in dep['assets']:
        _,blob=api.call(repo,f'/releases/download/{tag}/{asset["name"]}',auth=False,
                        accept='application/octet-stream',download=True)
        require(len(blob)==asset['size'] and sha256(blob)==asset['sha256'],
                'Unchanged Gateway public asset bytes differ; leave Car private')


def public_readback(api, opts):
    # Authenticated same-repo read pins the immutable numeric release and full
    # metadata; public view, ref, and assets are independently anonymous.
    repo,tag=opts['repo'],opts['tag']
    published=api.get(repo,f"/releases/{opts['draft_id']}")
    release_shape(published,opts)
    require(published['draft'] is False and published['published_at'] is not None,
            'Release is not published')
    api.verify_public_latest(repo,tag)
    require(api.public_git_tag(repo,tag)==opts['head_sha'],'Public tag points to another commit')
    verify_assets(api,opts,public=True)
    print(f"PUBLIC-VERIFIED repo={repo} release={opts['draft_id']} tag={tag} "
          f"target={opts['head_sha']} sha256={opts['asset_sha256']} latest=true",flush=True)


def verify_public_absence_and_prior_latest(api, opts):
    repo,tag=opts['repo'],opts['tag']
    require(api.public_git_tag(repo,tag,absent_ok=True) is None,'Target tag unexpectedly exists')
    api.call(repo,'/releases/tag/'+tag,auth=False,accept='text/html',download=True,statuses=(404,))
    old=api.get(repo,'/releases/latest')
    require((old['id'],old['tag_name'],old['draft'],old['prerelease'])==
            (opts['prior_id'],opts['prior_latest'],False,False) and old['published_at'] is not None,
            'Previous public Latest stable release changed')
    api.verify_public_latest(repo,opts['prior_latest'])
    require(api.public_git_tag(repo,opts['prior_latest'])==opts['prior_sha'],
            'Prior latest stable or its tag has changed')


def inspect_current(api, opts):
    path=f"/releases/{opts['draft_id']}"
    release=api.get(opts['repo'],path)
    release_shape(release,opts)
    if release['draft'] is False:
        public_readback(api,opts)
        return 'public'
    require(release['draft'] is True and release['published_at'] is None,'Invalid draft state')
    verify_public_absence_and_prior_latest(api,opts)
    return 'draft'


def run(api, opts, mode):
    verify_source_runs(api,opts)
    if 'requires_public' in opts:
        verify_dependency(api,opts['requires_public'])
    if mode=='verify':
        # GitHub requires repository write/push access even to read a private
        # draft. Do not grant the preflight write access: check source/stage
        # evidence and public absence here, then reverify private bytes in the
        # only write-scoped job before the single exact PATCH.
        current=api.public_git_tag(opts['repo'],opts['tag'],absent_ok=True)
        if current is None:
            verify_public_absence_and_prior_latest(api,opts)
            print(f"PUBLIC-PREFLIGHT-PASSED repo={opts['repo']} tag={opts['tag']}",flush=True)
        else:
            require(current==opts['head_sha'],'Public tag points to another commit')
            public_readback(api,opts)
        return
    require(mode=='publish','Unrecognized mode')
    if inspect_current(api,opts)=='public':
        return  # Idempotent exact replay, no PATCH.
    verify_assets(api,opts,public=False)
    print(f"DRAFT-VERIFIED repo={opts['repo']} release={opts['draft_id']} tag={opts['tag']} "
          f"target={opts['head_sha']} sha256={opts['asset_sha256']}",flush=True)
    if inspect_current(api,opts)=='public':
        return  # Another authorized coordinator may have published while we read bytes.
    # No creation, asset upload, ref patch, main push or automatic deletion is supported.
    path=f"/releases/{opts['draft_id']}"
    _,body=api.call(opts['repo'],path,payload={'draft':False,'prerelease':False,'make_latest':'true'})
    published=json.loads(body)
    release_shape(published,opts)
    require(published['draft'] is False and published['published_at'] is not None,'PATCH did not publish expected draft')
    for attempt in range(12):
        try:
            public_readback(api,opts)
            return
        except ValueError:
            if attempt==11:
                raise
            time.sleep(min(2**attempt,15))  # Only readback can retry; PATCH never repeats in one job.


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('mode',choices=['verify','publish'])
    cli.add_argument('manifest')
    args=cli.parse_args()
    opts=json.loads(Path(args.manifest).read_text())
    require(not has_unpinned(opts), 'Unrendered release evidence; stop before contacting GitHub')
    require(os.environ['GITHUB_REPOSITORY']==opts['repo'] and
            os.environ['GITHUB_REF']=='refs/heads/'+opts['launcher_branch'],'Wrong runner repository or branch')
    if args.mode=='publish':
        require(os.environ.get('RAK_COORDINATED_RELEASE_GO')==opts['release_gate'],'No explicit coordinated launcher gate')
    repos=[opts['repo']]+([opts['requires_public']['repo']] if 'requires_public' in opts else [])
    run(GitHub(repos,os.environ['GH_TOKEN'],opts['repo'],opts['draft_id']),opts,args.mode)


if __name__=='__main__':
    main()
