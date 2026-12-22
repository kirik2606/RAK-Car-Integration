"""Verify already-built bytes and stage an unpublished GitHub draft only."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile




def digest(data):
    return hashlib.sha256(data).hexdigest()


def confirm(check, message):
    if not check:
        raise SystemExit(message)


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('mode', choices=['verify', 'draft'])
    cli.add_argument('metadata')
    args = cli.parse_args()
    opts = json.loads(Path(args.metadata).read_text())
    repo, tag, sha = (opts[k] for k in ('repo', 'tag', 'head_sha'))
    confirm(os.environ['GITHUB_REPOSITORY'] == repo, 'Wrong repository')
    confirm(os.environ['GITHUB_REF'] == f"refs/heads/{opts['draft_branch']}", 'Wrong launcher branch')
    api = f'https://api.github.com/repos/{repo}'
    current_branch = opts['branch']
    notes = subprocess.check_output(['git', 'show', f"{sha}:{opts['notes_at_candidate']}"], text=True)
    confirm((repo, tag, sha) == ('kirik2606/RAK-Car-Integration', 'v2.0.11', '4fc7568c20d33fc7d01fb0bc41507ef26b9eef41'), 'Unsupported candidate')
    release_id = None

    with tempfile.TemporaryDirectory(prefix='rak-draft-') as tmp:
        directory = Path(tmp)
        wire = directory / 'api'

        def request(url, *, method='GET', accept='application/vnd.github+json', payload=None, binary=None, expect=200, auth=True):
            confirm(url.startswith((api+'/', f'https://uploads.github.com/repos/{repo}/')), 'Unexpected API endpoint')
            if method!='GET':
                create = (url==api+'/releases' and payload=={
                    'tag_name':tag,'target_commitish':sha,'name':opts['title'],'body':notes,
                    'draft':True,'prerelease':False,'make_latest':'false'} and binary is None)
                allowed_names={opts['asset'],opts['asset']+'.sha256'}
                upload = (release_id is not None and payload is None and binary is not None and
                          binary.parent==directory and binary.name in allowed_names and
                          url==f'https://uploads.github.com/repos/{repo}/releases/{release_id}/assets?name={binary.name}')
                confirm(args.mode=='draft' and method=='POST' and expect==201 and (create or upload),
                        'Forbidden mutation; this helper can only stage a private draft')
            options = ['curl', '--silent', '--show-error', '--max-time', '45',
                       '--proto', '=https', '--proto-redir', '=https', '--output', str(wire),
                       '--write-out', '%{http_code}', '--request', method,
                       '-H', 'X-GitHub-Api-Version: 2022-11-28', '-H', f'Accept: {accept}']
            if method == 'GET':
                options += ['--location']
            if auth:
                options += ['-H', f"Authorization: Bearer {os.environ['GH_TOKEN']}"]
            if payload is not None:
                options += ['-H', 'Content-Type: application/json', '--data-binary', json.dumps(payload)]
            if binary is not None:
                options += ['-H', 'Content-Type: application/octet-stream', '--data-binary', f'@{binary}']
            # Curl with --location does not forward the Authorization header to a new host.
            result = subprocess.run(options+[url], stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
            status = result.stdout.decode()
            confirm(result.returncode == 0 and status == str(expect),
                    f'Unexpected HTTP status {status!r} ({result.returncode}): {method} {url.split("?")[0]}')
            return wire.read_bytes() if expect != 404 else b''

        def get(path):
            return json.loads(request(api+path))

        def no_public_tag_or_change():
            request(api+f'/git/ref/tags/{tag}', expect=404)
            # The runner uses its approved repo token; anonymous absence/Latest
            # is independently checked outside the workflow before and after.
            latest = get('/releases/latest')
            confirm((latest['id'], latest['tag_name'], latest['draft'], latest['prerelease']) ==
                    (opts['prior_id'], opts['prior_latest'], False, False) and
                    latest['published_at'] is not None, 'Latest changed')
            ref = get('/git/ref/tags/' + opts['prior_latest'])['object']
            for _ in range(4):
                if ref['type'] == 'commit':
                    break
                confirm(ref['type'] == 'tag', 'Unexpected prior tag')
                ref = get('/git/tags/' + ref['sha'])['object']
            confirm((ref['type'], ref['sha']) == ('commit', opts['prior_sha']), 'Prior tag moved')

        def check_gates():
            specs = [
                (opts['run_id'], sha, current_branch, opts['workflow_id'], opts['workflow_file'], 'failure'),
                (opts['package_run'], opts['package_sha'], opts['package_branch'],
                 opts['package_workflow'], opts['package_file'], 'success'),
            ]
            for run_id, head, branch, workflow_id, workflow_file, result in specs:
                run = get(f'/actions/runs/{run_id}')
                confirm((run['workflow_id'], run['path'], run['head_sha'], run['head_branch'],
                         run['event'], run['status'], run['conclusion'], run['run_attempt']) ==
                        (workflow_id, '.github/workflows/'+workflow_file, head, branch,
                         'push', 'completed', result, 1) and
                        run['head_repository']['full_name']==run['repository']['full_name']==repo and
                        run['actor']['login']==run['triggering_actor']['login']=='kirik2606', 'Unexpected CI provenance')
                confirm(get('/git/ref/heads/'+branch)['object']['sha']==head, 'Validated branch moved')
                jobs = get(f'/actions/runs/{run_id}/attempts/1/jobs?per_page=100')['jobs']
                if run_id==opts['run_id']:
                    good=[j['name'] for j in jobs if j['conclusion']=='success']
                    failed=[j for j in jobs if j['conclusion']!='success']
                    confirm(len(jobs)==6 and sorted(good)==sorted(opts['required_jobs']) and
                            len(failed)==1 and (failed[0]['name'],failed[0]['id'],failed[0]['conclusion'])==
                            ('package',157480074763,'failure') and
                            [t['name'] for t in failed[0]['steps'] if t['conclusion']=='failure']==
                            ['Verify exact candidate commit and preserve current public main README'],
                            'Unexpected primary CI result')
                else:
                    confirm(len(jobs)==1 and (jobs[0]['name'],jobs[0]['id'],jobs[0]['conclusion'])==
                            ('package',opts['package_job'],'success') and
                            all(t['conclusion']=='success' for t in jobs[0]['steps']), 'Exact package gate not green')
            launcher = os.environ['GITHUB_SHA']
            for child, parent in [(sha,opts['prior_sha']), (opts['package_sha'],sha), (launcher,sha)]:
                commit = get('/git/commits/'+child)
                confirm([p['sha'] for p in commit['parents']]==[parent], 'Commit ancestry changed')
                if child==sha:
                    confirm(commit['tree']['sha']==opts['product_tree'], 'Unexpected product tree')
            confirm(get('/git/ref/heads/'+opts['draft_branch'])['object']['sha']==launcher, 'Draft launcher ref moved')

        def verify_artifact():
            art_id=opts['artifact_id']
            metadata=get(f'/actions/artifacts/{art_id}')
            art_run=metadata['workflow_run']
            confirm(metadata['id']==art_id and not metadata['expired'] and metadata['name']==opts['artifact_name'] and
                    metadata['digest']=='sha256:'+opts['outer_zip_sha256'] and art_run['id']==opts['package_run'] and
                    art_run['head_sha']==opts['package_sha'] and art_run['head_branch']==opts['package_branch'], 'Artifact provenance mismatch')
            outer=request(api+f'/actions/artifacts/{art_id}/zip')
            confirm(len(outer)==104172 and digest(outer)==opts['outer_zip_sha256'], 'Runner artifact digest mismatch')
            name=opts['asset']
            checksums=name+'.sha256'
            with zipfile.ZipFile(io.BytesIO(outer)) as z:
                confirm(z.testzip() is None and sorted(z.namelist())==sorted([name, checksums, 'source-sha']), 'Unexpected artifact members')
                archive, sidecar = z.read(name), z.read(checksums)
                confirm(z.read('source-sha').decode().strip()==sha, 'Artifact commit mismatch')
            confirm(len(archive)==opts['asset_size'] and digest(archive)==opts['asset_sha256'] and
                    digest(sidecar)==opts['side_sha256'] and sidecar.decode().split()==[opts['asset_sha256'],name], 'Inner ZIP or sidecar mismatch')
            with zipfile.ZipFile(io.BytesIO(archive)) as z:
                m=json.loads(z.read(opts['manifest_in_asset']))
                confirm((m['version'],m['domain'])==(opts['version'],opts['domain']) and z.testzip() is None,
                        'Package manifest or CRC mismatch')
                prefix='custom_components/rak_car/'
                tracked=subprocess.check_output(['git', 'ls-tree', '-r', '--name-only', sha, '--', prefix],text=True).splitlines()
                expected={p[len(prefix):] for p in tracked}
                confirm(len(z.namelist())==46 and len(expected)==45 and set(z.namelist())==expected|{'rak_provider_config.json'},
                        'Unexpected package members')
                for file in expected:
                    confirm(z.read(file)==subprocess.check_output(['git','show',f'{sha}:{prefix}{file}']), 'Packaged source mismatch')
                confirm(set(json.loads(z.read('rak_provider_config.json')))=={'ZONT_CLIENT_EMAIL'}, 'Provider config fields changed')
            for n, data in [(name, archive), (checksums, sidecar)]:
                (directory/n).write_bytes(data)
            return {name:archive, checksums:sidecar}

        def draft_candidates():
            found=[]
            for page in range(1,11):
                rows=get(f'/releases?per_page=100&page={page}')
                found.extend(r for r in rows if r['tag_name']==tag or (r['draft'] and r['name']==opts['title']))
                if len(rows)<100:
                    return found
            raise SystemExit('Release pagination exceeded; refuse ambiguous draft creation')

        def verify_draft(release):
            confirm(release['draft'] is True and release['published_at'] is None and release['prerelease'] is False and
                    release['tag_name']==tag and release['name']==opts['title'] and release['target_commitish']==sha and
                    release['body']==notes, 'Draft does not match the authorized tag, SHA, title or notes')

        check_gates()
        no_public_tag_or_change()
        assets=verify_artifact()
        print(f"Validated {repo} {tag}: {opts['asset_sha256']}")
        if args.mode=='verify':
            return
        existing=draft_candidates()
        confirm(len(existing)<=1,'Ambiguous same-version draft')
        if existing:
            release=existing[0]
        else:
            release=json.loads(request(api+'/releases',method='POST',expect=201,payload={
                'tag_name':tag,'target_commitish':sha,'name':opts['title'],'body':notes,
                'draft':True,'prerelease':False,'make_latest':'false'}))
        verify_draft(release)
        ident=release_id=release['id']
        # Stop on any public side effect before uploading anything.
        no_public_tag_or_change()
        print(f'Private draft ID: {ident}',flush=True)
        for asset in release['assets']:
            confirm(asset['name'] in assets and asset['digest']=='sha256:'+digest(assets[asset['name']]),
                    'Existing draft contains unverified asset')
        for name,data in assets.items():
            if name not in {a['name'] for a in release['assets']}:
                url=f'https://uploads.github.com/repos/{repo}/releases/{ident}/assets?name={name}'
                new=json.loads(request(url,method='POST',expect=201,binary=directory/name))
                confirm(new['name']==name and new['digest']=='sha256:'+digest(data),'Uploaded draft asset metadata mismatch')
        remote=get(f'/releases/{ident}')
        verify_draft(remote)
        listed=remote['assets']
        confirm(sorted(a['name'] for a in listed)==sorted(assets),'Draft asset set changed')
        for asset in listed:
            a_id, name=asset['id'],asset['name']
            actual=request(api+f'/releases/assets/{a_id}',accept='application/octet-stream')
            confirm(actual==assets[name] and asset['digest']=='sha256:'+digest(actual),'Draft asset download mismatch')
            print(f'Draft asset {a_id}: {name} sha256={digest(actual)}')
        no_public_tag_or_change()
        print(f'DRAFT-VERIFIED repo={repo} id={ident} tag={tag} target={sha} public-tag=absent')


if __name__=='__main__':
    main()
