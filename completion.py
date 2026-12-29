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


def digest(raw):
    return hashlib.sha256(raw or b'').hexdigest()


def improves(old, new):
    """Require a substantive, non-regressing change, independent of agent reads."""
    if not new.get("opened") or new.get("usable_shapes",0) < 1:
        return False
    if not new["issues"]:
        return bool(old.get("issues")) or not old.get("opened")
    if not old.get("opened"):
        return True
    for field in ("projects","sites"):
        if old.get(field)==1 and new.get(field)!=1:
            return False
    for field in ("usable_shapes","storeys","networks"):
        if new.get(field,0)<old.get(field,0):
            return False
    def covered(r):
        return {(b["id"], b.get("kind"), b.get("phase")) for b in r.get("buildings",[])
                if b.get("shape") and b.get("id")}
    if not covered(old).issubset(covered(new)):
        return False
    if not old["issues"]:
        return False
    # Keep every verified component. Count improvements in real geometry,
    # linked identities and networks, never in the document-read history.
    def measure(r):
        return (r.get("usable_shapes",0),len(covered(r)),r.get("networks",0),
                -len(r["issues"]))
    return measure(new)>measure(old)


class Checkpoints:
    def __init__(self,session,ctx):
        self.s=session
        self.ctx=ctx
        self.target=ctx["target"]
        self.candidate=".ple-work/candidate.ifc"
        self.best=ctx["starter"]
        self.report={}
        self.history={}
        self.changes=0
        self.actions=0
        self.lock=asyncio.Lock()

    async def put(self,path,raw):
        await self.s.write_file(posixpath.join(self.s.workdir,path),raw)
        if await get(self.s,path)!=raw:
            raise ValueError("saved file failed readback")

    async def inspect(self,raw):
        key=digest(raw)
        if key not in self.history:
            self.history[key]=await validate(raw,self.ctx['spec'])
        return self.history[key]

    async def start(self):
        self.report=await self.inspect(self.best)
        if self.best:
            await self.put(self.candidate,self.best)

    async def observe(self):
        async with self.lock:
            # Inspect even direct shell writes to the official destination.
            # Keep the last verified bytes outside of the agent's workspace.
            target=await get(self.s,self.target)
            self.last=None
            for path,raw in ((self.target,target),(self.candidate,await get(self.s,self.candidate))):
                if path==self.target and raw==self.best:
                    continue
                report=await self.inspect(raw)
                if raw==self.best:
                    continue
                self.last=(raw,report)
                if raw!=self.ctx['starter'] and improves(self.report,report):
                    self.best,self.report=raw,report
                    self.changes+=1
                    await self.s.log("IFC_CHECKPOINT "+json.dumps(dict(
                        sha256=digest(raw),source=path,shapes=report['usable_shapes'],
                        issues=len(report['issues']))))
            if self.best and target!=self.best:
                await self.put(self.target,self.best)

    async def status(self,stage,run,*,final=False):
        await self.observe()
        raw=await get(self.s,self.target if final else self.candidate)
        result=await validate(raw,self.ctx['spec'])
        issues=result['issues']
        if self.ctx['missing']:
            issues.append('Unverified source: '+', '.join(self.ctx['missing']))
        if raw and raw==self.ctx['starter']:
            issues.append('File unchanged from issued starter')
        if not final and raw!=self.best:
            issues.append('Candidate has not improved the protected deliverable')
        if not run.reads.issuperset(self.ctx['sources']):
            issues.append('No confirmed read of '+', '.join(sorted(set(self.ctx['sources'])-run.reads)))
        result.update(target=self.target,source=self.target if final else self.candidate,
            sources=self.ctx['sources'],read=sorted(run.reads),shell_mentions=sorted(run.commands),
            bytes=len(raw or b''),sha256=digest(raw),best=digest(self.best),promotions=self.changes)
        await self.s.log('IFC_'+stage+' '+json.dumps(result)[:7000])
        return result


async def review(session,ctx,run,repair):
    state=run.checkpoints
    report=await state.status('BEFORE',run)
    left=session.time_left()
    deadline=asyncio.get_running_loop().time()+min(1100,(left if left is not None else 1200)-95)
    # Two slices of the same action and time allowance. Ending a process with
    # only reads can no longer terminate a repair of an invalid model.
    state.actions=0
    for i in range(2):
        if not report['issues'] or run.model_failed:
            break
        remaining=deadline-asyncio.get_running_loop().time()
        slots=16-state.actions
        if remaining<30 or slots<=0:
            break
        if state.best:
            await state.put(state.candidate,state.best)
        window=min(remaining,650) if i==0 else remaining
        before=state.changes
        prompt=(session.instruction+'\n\nBOUNDED CORRECTION '+str(i+1)+
            '. The actual target is protected. The best available copy is '+state.candidate+
            '. The checks on your last attempt found:\n- '+'\n- '.join(report['issues'])[:1350]+
            '\nConfirmed agent reads: '+str(sorted(run.reads))+
            '. Reading documents alone cannot repair geometry. Use write on build_model.py NOW. '
            'It is executed automatically from the assignment directory after write or edit. '
            'Use Python standard library and the supplied source files. Emit actual STEP geometry '
            'and related properties into '+state.candidate+'. Start with a small working solid. '
            'Check script output. Keep the original project, units, site and any working solids. '
            'Never emit placeholders. Work incrementally on disk. Only a reopened improvement counts.')
        try:
            async with asyncio.timeout(window):
                await repair(prompt,window,min(slots,9) if i==0 else slots)
        except (TimeoutError,RuntimeError,taskbridge.TaskError,OSError) as exc:
            await session.log('IFC correction stopped: '+type(exc).__name__)
        report=await state.status('AFTER_'+str(i+1),run)
        if before==state.changes and report['issues']:
            await session.log('IFC no accepted file change. Retain checkpoint and use remaining budget.')
    final=await state.status('FINAL',run,final=True)
    if final['issues']:
        session.final_message=('IFC checks unresolved for '+state.target+': '+'; '.join(final['issues']))[:3600]
    else:
        session.final_message='Reopened '+state.target+' and passed local structural checks. Site feasibility remains unverified.'
