"""Derive file checks from the assignment, then run one review before returning."""
import asyncio
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import sys
import tempfile

import taskbridge


def paths(instruction):
    names = re.findall(r'\x60([^\x60\n]+\.(?:ifc|json|md))\x60', instruction, re.I)
    names = list(dict.fromkeys(posixpath.normpath(p) for p in names
                               if not PurePosixPath(p).is_absolute() and '..' not in PurePosixPath(p).parts))
    targets = [p for p in names if p.lower().endswith('.ifc') and
               re.search(r'(?:submit|deliver|output|build upon)[^\n]{0,90}'+re.escape(p),
                         instruction,re.I)]
    if len(targets) != 1:
        return None
    return targets[0], names


def derive(instruction, contract, data):
    def find(pattern, source=contract):
        m = re.search(pattern,source,re.I)
        return m[1] if m else None
    schema = find(r'\b(IFC4(?:X\d+)?)\b',instruction+' '+contract)
    identity = find(r'identity pset[^\n]*?\x60([^\x60]+)\x60')
    network = find(r'networks pset[^\n]*?\x60([^\x60]+)\x60')
    parcel = data.get('site',{}).get('parcel',[])
    return dict(schema=schema.upper() if schema else None, identity=identity, network=network,
                metres='METRE' in contract, gfa='GrossFloorAreaM2' in contract,
                no_box='BoundingBox' in contract, program=data.get('program',[]),
                output_schema=data.get('output_schema',{}),
                extent=max((abs(x) for p in parcel for x in p if isinstance(x,(float,int))),default=None))


async def get(session, name):
    try:
        return await session.read_file(posixpath.join(session.workdir,name))
    except taskbridge.TaskError:
        return None


async def prepare(session):
    found = paths(session.instruction)
    if not found:
        return None
    target, names = found
    sources, data, documents, missing = [], {}, [], []
    for name in names:
        if not name.lower().endswith(('.md','.json')):
            continue
        raw = await get(session,name)
        if raw is None:
            missing.append(name)
            continue
        text = raw.decode(errors='replace')
        if (name.lower().endswith('.md') and 'IfcBuilding' in text
                and ('IfcRelAggregates' in text or 'IfcPropertySingleValue' in text)):
            sources.append(name)
            documents.append(text)
        elif name.lower().endswith('.json'):
            try:
                obj = json.loads(text)
            except ValueError:
                missing.append(name)
                continue
            if isinstance(obj,dict) and 'program' in obj:
                sources.append(name)
                data = obj
    spec = derive(session.instruction,'\n'.join(documents),data)
    if documents and ('property set' in session.instruction.lower()
                      or 'pset' in session.instruction.lower()):
        if not spec['identity'] or not spec['network']:
            missing.append('property set rules')
    if not documents:
        missing.append("IFC contract")
    if not spec['program']:
        missing.append("program")
    return dict(target=target,names=names,sources=sources,spec=spec,missing=missing,
                starter=await get(session,target))


def record(event, pending, reads, commands, root, names):
    """Only successful explicit read tools count. Shell mentions are weaker evidence."""
    if not names:
        return
    kind, id_ = event.get('type'),event.get('toolCallId')
    if kind == 'tool_execution_start':
        pending[id_] = (event.get('toolName'),event.get('args') or {})
    if kind != 'tool_execution_end':
        return
    name,args = pending.pop(id_,(None,{}))
    if event.get('isError') or (event.get('result') or {}).get('isError'):
        return
    if name == 'read':
        full = posixpath.normpath(posixpath.join(root,args.get('path','')))
        path = posixpath.relpath(full,root)
        if path in names:
            reads.add(path)
    if name == 'bash':
        for path in names:
            if path in args.get('command',''):
                commands.add(path)


async def validate(raw,spec):
    if not raw:
        return dict(opened=False,issues=['missing or empty required IFC'])
    with tempfile.TemporaryDirectory() as d:
        f = Path(d)/'candidate.ifc'
        f.write_bytes(raw)
        proc = await asyncio.create_subprocess_exec(
            sys.executable,'-I',str(Path(__file__).with_name('ifc_check.py')),str(f),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, cwd=d, env={'OMP_NUM_THREADS':'1'})
        try:
            stdout,_ = await asyncio.wait_for(proc.communicate(json.dumps(spec).encode()),35)
            if proc.returncode==0:
                return json.loads(stdout.splitlines()[-1])
        except (TimeoutError,ValueError,IndexError):
            pass
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
    return dict(opened=False,issues=['IFC inspection failed or timed out; geometry unverified'])


async def review(session,ctx,run,repair):
    target=ctx['target']
    async def check(stage):
        raw=await get(session,target)
        result=await validate(raw,ctx['spec'])
        issues=result['issues']
        if ctx['missing']:
            issues.append('Unverified source: '+', '.join(ctx['missing']))
        if raw and raw==ctx['starter']:
            issues.append('File unchanged from issued starter')
        unseen=sorted(set(ctx['sources'])-run.reads)
        if unseen:
            issues.append('No confirmed read of '+', '.join(unseen)+'. Inspect the relevant sections with read.')
        result.update(target=target, sources=ctx['sources'], read=sorted(run.reads),
                      shell_mentions=sorted(run.commands), bytes=len(raw or b''),
                      sha256=hashlib.sha256(raw or b'').hexdigest())
        await session.log('IFC_'+stage+' '+json.dumps(result)[:7000])
        return raw,result

    draft,before=await check('BEFORE')
    if not before['issues']:
        await session.log('IFC review: no structural findings. No repair requested.')
        return
    left=session.time_left()
    window=min(1100,(left if left is not None else 1200)-95)
    if window>=30 and not run.model_failed:
        prompt=(session.instruction+'\n\nONE FINAL CORRECTION PASS. Reopen and fix '+target+
                ' on disk before finishing. The automatic checks found:\n- '+
                '\n- '.join(before['issues'])[:1800]+
                '\nRelevant sources: '+', '.join(ctx['sources'])+
                '. Agent reads so far: '+str(sorted(run.reads))+
                '. Read the required sections. Use a saved Python generator to emit STEP, '
                'using the supplied example for syntax only. Work in small scripts. '
                'Run the generator early and update the actual target incrementally. '
                'Check the resulting entities. Report only changes saved on disk.')
        try:
            async with asyncio.timeout(window):
                await repair(prompt,window)
        except (TimeoutError,RuntimeError,taskbridge.TaskError,OSError) as exc:
            await session.log('IFC correction stopped: '+type(exc).__name__)
    else:
        await session.log('IFC correction skipped: model error or insufficient task time')
    raw,after=await check('AFTER')
    if draft and (not raw or (before['opened'] and not after['opened']) or
                  before.get('usable_shapes',0)>after.get('usable_shapes',0)):
        await session.write_file(posixpath.join(session.workdir,target),draft)
        _,after=await check('RESTORED')
    if after['issues']:
        session.final_message=('IFC checks unresolved for '+target+': '+'; '.join(after['issues']))[:3600]
    else:
        session.final_message=('Reopened '+target+' and passed local structural checks. '
                               'Site feasibility remains unverified.')
