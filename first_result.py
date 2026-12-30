"""Task-side first checkpoint for required basis documents in archive assignments."""
import io, json, re, zipfile, os, tempfile
from pathlib import Path


def _basis_members(brief):
    # Either a bullet, a numbered heading or a table row in the deliverable list.
    result={}
    for match in re.finditer(r'(?m)^\s*(?:#+\s*)?(?:\d+[.)]|[-*]|\|)\s*\x60([\w.-]+\.md)\x60',brief):
        name=match[1]
        if name.lower() in ('task.md','readme.md'): continue
        text=brief[match.end():].strip(' \n|—-').split('\n\n')[0]
        if re.search(r'(?i)\bbasis\b|govern|convention|criteria|conflict',name.replace('_',' ')+' '+text):
            result[name]=' '.join(text.split())[:460]
    return result


def _text_sources(path):
    if path.suffix.lower()=='.pdf':
        import pymupdf
        with pymupdf.open(path) as doc:
            for i,page in enumerate(doc):
                if i==10:break
                yield f'p. {i+1}',page.get_text()[:18000]
    else:
        yield '',path.read_text(encoding='utf8')[:60000]


def _clauses(page,text):
    if page:
        flat=' '.join(text.split())
        for section in re.split(r'(?<!\S)(?=\d+\.\d+(?:\.\d+)? [A-Z])',flat):
            m=re.match(r'(\d+\.\d+(?:\.\d+)?) (.+)',section)
            if not m:continue
            for s in re.split(r'(?<=[.!?])\s+(?=[A-Z])',m[2]):
                yield f'{page} §{m[1]}',s.strip()
    else:
        for i,line in enumerate(text.splitlines(),1):
            fields=[s.strip(' *') for s in line.split('|') if s.strip()]
            if len(fields)>=2 and re.fullmatch(r'[\w.-]{1,16}',fields[0]):
                yield f'L{i} {fields[0]}',fields[1]
            elif line[:1].isupper() and line.rstrip().endswith(('.','!')):
                yield f'L{i}',line.strip(' *')


def _terms(s):
    return set(re.findall('[a-z]{4,}',s.lower()))-set('the this that each which with from where when they have under shall must will file then other their these only there first'.split())


def evidence_menu(root,brief):
    members=_basis_members(brief)
    if not members:return
    prompt=' '.join(members.values())
    relevant=_terms(prompt)
    def priority(p):
        file=re.sub('[^a-zA-Z]+',' ',p.stem).lower()
        return (bool(re.search(r'criteria|transmittal|directive|addendum|manual',file)),
                len(_terms(file)&relevant))
    paths=[p for p in root.rglob('*') if p.suffix.lower() in ('.md','.pdf','.txt')
           and p.is_file() and not p.is_symlink() and p.name.lower() not in ('task.md','readme.md')
           and not any(x.startswith(('.','_')) or re.search(r'output|template|superseded|archive',x,re.I)
                       for x in p.relative_to(root).parts)]
    items=[]
    for p in sorted(sorted(paths),key=priority,reverse=True)[:16]:
        if p.stat().st_size>20_000_000:continue
        filename=str(p.relative_to(root))
        candidates=[]
        try:
            for page,text in _text_sources(p):
                for loc,quote in _clauses(page,text):
                    if not 48<=len(quote)<=300 or len(_terms(quote))<5:continue
                    force=re.search(r'govern|preceden|supersed|withdrawn|shall|must|required|only|not |once|maximum|minimum|designed for|load is|is taken|limit',quote,re.I)
                    if not force or len(re.findall(r'\d+\.\d+\.\d+',quote))>1:continue
                    score=3*len(_terms(quote)&relevant)+len(_terms(quote)&_terms(brief[:1400]))
                    score+=6*bool(re.search('govern|preceden|withdrawn|supersed',quote,re.I))
                    score+=3*bool(re.search(r'\d+[\d.]* (?:[a-zA-Z]{1,4})\b',quote))
                    candidates.append((score,filename,loc,quote))
        except Exception:continue
        items.extend(sorted(candidates,reverse=True)[:5])
    chosen=sorted(items,reverse=True)[:10]
    if chosen:
        return dict(members=members,evidence={str(i):list(row[1:]) for i,row in enumerate(chosen,1)})


def _evidence_sections(menu,reply):
    obj=json.loads(reply.strip().removeprefix(chr(96)*3+'json').removesuffix(chr(96)*3).strip())
    member=obj['member']
    if member not in menu['members']:raise ValueError('Not a required narrative')
    used=set()
    for row in obj['decisions'][:5]:
        key=str(row['source'])
        if key in used:continue
        if key not in menu['evidence']:raise ValueError('Source outside the assignment')
        source,locator,quote=menu['evidence'][key]
        action=' '.join(row['apply'].split())
        if (len(action)<26 or len(_terms(action))<4 or
                re.search(r'(?i)\b(?:example|placeholder|dummy|todo|tbd|pending|lorem|unknown)\b',action) or
                len(_terms(action)&_terms(quote))<2 or
                not set(re.findall(r'\d+(?:\.\d+)?',action))<=set(re.findall(r'\d+(?:\.\d+)?',quote+' '+locator+' '+source))):
            raise ValueError('Application lacks support or uses a new number')
        used.add(key)
        yield member,f'{action}\n\n> {quote}\n\nSource — {source}, {locator}.\n'


def verify_member(path,member,sections):
    if not sections or not path.is_file() or path.is_symlink():return False
    try:
        with zipfile.ZipFile(path) as z:
            if z.namelist().count(member)!=1 or z.getinfo(member).file_size>2_000_000:return False
            text=z.read(member).decode('utf8')
            return all(section in text for section in sections) and z.testzip() is None
    except (OSError,RuntimeError,ValueError,KeyError,zipfile.BadZipFile):return False


def checkpoint_evidence(root,destination,menu,reply):
    """An invalid later claim cannot discard previously reopened members."""
    sections=[]
    result={'saved':0}
    if destination.is_symlink() or not destination.resolve().is_relative_to(root.resolve()):
        raise ValueError('Invalid output path')
    destination.parent.mkdir(exist_ok=True,parents=True)
    if destination.exists() and destination.stat().st_size:
        raise ValueError('Never overwrite an existing nonempty submission')
    try:
        for member,section in _evidence_sections(menu,reply):
            proposed=sections+[section]
            content='# '+Path(member).stem.replace('_',' ').title()+'\n\n'+'\n'.join(proposed)
            with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
                candidate=Path(temp)/'work.zip'
                with zipfile.ZipFile(candidate,'w',zipfile.ZIP_DEFLATED) as z:
                    z.writestr(member,content)
                if not verify_member(candidate,member,proposed):raise ValueError('Member mismatch')
                os.replace(candidate,destination)
            if not verify_member(destination,member,proposed):raise ValueError('Reopen failed')
            sections=proposed
            result.update(saved=len(sections),member=member)
    except (KeyError,TypeError,AttributeError,ValueError) as exc:
        result['issue']=type(exc).__name__
    return result
