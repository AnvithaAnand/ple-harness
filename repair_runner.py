# Task-side only. Each edit runs in a clean process, outside the harness container.
from pathlib import Path
import hashlib, json, os, subprocess, sys, tempfile, zipfile, io, shutil

home=Path(__file__).resolve().parent
config=json.loads((home/'config.json').read_text())
root=home.parent.resolve(strict=True)
if root != Path(config['root']).resolve(strict=True) or not (root/'task.md').is_file():
    raise ValueError('Repair state does not match the task directory')
os.chdir(root)
candidate=Path(config['candidate'])
if candidate.parent != root or candidate.is_symlink():
    raise ValueError('Unexpected candidate path')
script=home/'repair.py'
runner=home/'run.py'
best=home/'best.zip'
def atomic(path,data):
    with tempfile.NamedTemporaryFile(dir=home,delete=False) as fd:
        fd.write(data)
        fd.flush()
        os.fsync(fd.fileno())
    os.replace(fd.name,path)

def execute():
    # Imported only in the task container. Never import a repair into the verifier.
    import runpy
    base=best.read_bytes()
    entries=members(best)
    namespace=runpy.run_path(str(script),run_name='saved_repair')
    member=namespace['MEMBER']
    if member not in entries: raise ValueError('Select an existing archive member')
    value=namespace['repair'](root,dict(entries))
    if not isinstance(value,bytes) or not value or value==entries[member]:
        raise ValueError('Return changed nonempty bytes for '+member)
    entries[member]=value
    with tempfile.TemporaryDirectory(dir=home) as workspace:
        path=Path(workspace)/'proposed.zip'
        with zipfile.ZipFile(path,'w',compression=zipfile.ZIP_DEFLATED) as z:
            for k,b in entries.items(): z.writestr(k,b)
        if members(path)!=entries:raise ValueError('Failed archive round trip')
        test=Path(workspace)/'current.zip'
        test.write_bytes(base)
        brief=(root/'task.md').read_text()
        decision=consider(root,test,path,brief,'')
        if decision!='accepted':raise ValueError(decision)
        prior=members(best)
        if member.endswith('.xlsx'):
            old,new=workbook(prior[member]),workbook(value)
            for sheet,rows in old.items():
                if sheet not in new or sum(any(v is not None for v in row) for row in new[sheet])<sum(any(v is not None for v in row) for row in rows):
                    raise ValueError('Sheet or rows removed: '+sheet)
        report=validate(root,test,brief,'',best)
        if coverage(report)>=coverage(validate(root,best,brief)):
            raise ValueError('No verified improvement. Previous checkpoint retained.')
        data=test.read_bytes()
        digest=hashlib.sha256(data).hexdigest()
        atomic(home/(digest+'.py'),script.read_bytes())
        atomic(home/(digest+'.zip'),data)
        atomic(best,data)
        atomic(candidate,data)
        print('CHECKPOINT',member,digest,len(report['issues']),'issues remaining. Previous script saved. Next edit starts from this ZIP.')

if __name__=='__main__':
    execute()
