"""Source-driven batches for tabular generator transfer studies and guide sections.
Loaded with calculation.py in the task environment. No network or historical inputs.
"""
import io, zipfile, itertools, math, re
from functools import lru_cache
from pathlib import Path
from xml.etree import ElementTree as ET


def _capture(pattern,text):
    match=re.search(pattern,text,re.I)
    if not match: raise ValueError("Missing evidence for "+pattern[:55])
    return match.groups()


def _paragraphs(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        tree=ET.fromstring(z.read('word/document.xml'))
    return [''.join(n.text or '' for n in p.findall('.//{*}t')).strip()
            for p in tree.findall('.//{*}p')]


def _pdf(path):
    import pymupdf
    with pymupdf.open(path) as doc:
        return '\n'.join(p.get_text() for p in doc)


def _transfer_schedule(paths):
    import openpyxl
    required=['load tag','transfer switch','nfpa 70 article','running kva','starting (locked-rotor) kva']
    sources=[]
    for path in paths:
        if path.suffix.lower()!='.xlsx':continue
        book=openpyxl.load_workbook(path,read_only=True,data_only=True)
        try:
            for tab in book:
                rows=iter(tab.values)
                header=[str(h).strip().lower() for h in next(rows,())]
                if not all(k in header for k in required):continue
                idx=[header.index(h) for h in required]
                values={}
                for n,row in enumerate(rows,2):
                    tag,switch,article,running,start=[row[i] for i in idx]
                    if not tag or str(tag).lower().startswith('total'):continue
                    require_calc(tag not in values and switch and article,'ambiguous tag '+str(tag))
                    require_calc(all(math.isfinite(float(v)) and float(v)>0 for v in (running,start)),'invalid kVA')
                    values[tag]=(switch,str(article),float(running),float(start))
                sources.append((path.name,tab.title,values))
        finally:book.close()
    require_calc(len(sources)>=2 and sources[0][2] and all(
        x[2]==sources[0][2] for x in sources),'transfer schedules disagree or lack corroboration')
    return sources


def _steps(loads,kw,base,pf,x,intercept,slope,limit,seconds):
    emergency=tuple(t for t,v in loads.items() if 'emergency' in v[1].lower())
    optional=tuple(t for t,v in loads.items() if 'optional standby' in v[1].lower())
    require_calc(emergency and optional and len(optional)<=12 and
                 sorted(emergency+optional)==sorted(loads) and
                 not {loads[t][0] for t in emergency}&{loads[t][0] for t in optional},
                 'unresolved switch membership')
    total=math.fsum(v[2] for v in loads.values())
    require_calc(total*pf<=kw and 0<pf<=1 and min(kw,base,x,limit,seconds)>0,'standby rating')
    @lru_cache(None)
    def solve(remaining):
        if not remaining:return []
        prior=math.fsum(v[2] for t,v in loads.items() if t not in remaining)
        best=None
        # Separate delayed transfer from the emergency restoration window.
        groups=[emergency] if emergency[0] in remaining else (
            s for n in range(len(remaining),0,-1) for s in itertools.combinations(remaining,n))
        for tags in groups:
            starting=math.fsum(loads[t][3] for t in tags)
            dip=100*x*starting/(base+x*(starting+prior))
            recovery=intercept+slope*dip
            if dip>limit or recovery>seconds:continue
            rest=solve(tuple(t for t in remaining if t not in tags))
            if rest is None:continue
            proposal=[(', '.join(tags),starting,dip,recovery,prior)]+rest
            if best is None or len(proposal)<len(best):best=proposal
            if len(best)==1:break
        return best
    steps=solve(tuple(loads))
    require_calc(steps,'no supported transfer sequence')
    return steps,total*pf


def _derive(paths):
    def source(pattern):
        path,=[p for p in paths if p.suffix.lower()=='.pdf' and re.search(pattern,p.name,re.I)]
        return path.name,' '.join(_pdf(path).split())
    method,rule=source(r'step[-_ ]load.*basis')
    machine,spec=source(r'engine[-_ ]generator.*data.*sheet')
    standard,criteria=source(r'installation.*electrical.*standard')
    require_calc("dip (per cent) = 100 x Xd2 x kVA(step) / ( kVA(alternator) + Xd2 x ( kVA(step) + kVA(running) ) )" in rule
        and 'must be carried by the first step' in rule and 'exactly once' in rule,
        'unrecognized transient method')
    intercept,slope=map(float,_capture(r't\(recovery, seconds\) = ([\d.]+) \+ ([\d.]+) x dip \(per cent\)',rule))
    kw,base,pf=map(float,_capture(r'Rating, standby ([\d.]+) kW / ([\d.]+) kVA Rated power factor ([\d.]+)',spec))
    x,xb=map(float,_capture(r'Subtransient reactance .*?\(direct axis, saturated\) ([\d.]+) per unit on the ([\d.]+) kVA base',spec))
    require_calc(base==xb,'reactance base mismatch')
    clause,limit,seconds=_capture(r'(\d+\.\d+) Generator performance class: .*?transient voltage dip must not exceed ([\d.]+) percent .*?rated voltage within ([\d.]+) seconds',criteria)
    delay_clause,delay=_capture(r'(\d+\.\d+) Transfer switches: .*?optional standby switch transfers ([\d.]+) seconds after .*?emergency switch',criteria)
    require_calc(float(delay)>0,'unresolved optional delay')
    schedules=_transfer_schedule(paths)
    steps,power=_steps(schedules[0][2],kw,base,pf,x,intercept,slope,float(limit),float(seconds))
    records=[(method,'§§3–5','Use scheduled starting loads once and emergency loads first',
              f'Dip = 100 X S / (B + X (S + R)), recovery = {intercept} + {slope} dip seconds'),
             (machine,'Rating, standby and rated power factor','Standby limit and running demand',
              f'{kw:g} kW, {base:g} kVA, PF {pf:g}. Calculated running demand {power:g} kW'),
             (machine,'Subtransient reactance','Saturated direct axis',f'{x:g} pu on {base:g} kVA'),
             (standard,clause,'Maximum step voltage dip',limit+' percent'),
             (standard,clause,'Maximum voltage recovery time',seconds+' seconds'),
             (standard,delay_clause,'Optional switch transfer delay after emergency transfer',delay+' seconds')]
    return steps,records,[(name,sheet) for name,sheet,_ in schedules]


def source_batch(root,archive):
    import openpyxl
    from openpyxl.comments import Comment
    tables=explicit_tables((root/'task.md').read_text())
    if len(tables)!=1 or archive.exists():return
    (member,sheets),=tables.items()
    def tab(*cols):
        return next((k for k,v in sheets.items() if v==list(cols)),None)
    load=tab('step','loads','step_kva_start','voltage_dip_pct','recovery_s')
    sections=tab('number','title','basis')
    register=tab('req_id','document','clause','requirement','value','applies_to')
    findings=tab('finding_id','document','location','defect','correction')
    if not all((load,sections,register,findings)):return
    paths=sorted(p for p in root.rglob('*') if p.is_file() and not p.is_symlink()
                 and not any(t.startswith(('.','_')) or 'superseded' in t.lower() for t in p.relative_to(root).parts))
    sow,=[p for p in paths if re.search('scope.*work.*docx$',p.name,re.I)]
    clauses=_paragraphs(sow.read_bytes())
    scope,= [s for s in clauses if 'only deliver, the following sections:' in s]
    ordered=re.findall(r'(\d\d \d\d \d\d) (.+?)(?:; |\. The following|$)',scope.split('sections: ',1)[1].split('. The following')[0])
    require_calc(ordered and len(ordered)==len(dict(ordered)),'ambiguous section schedule')
    book=openpyxl.Workbook()
    book.remove(book.active)
    for name,headers in sheets.items():
        ws=book.create_sheet(name)
        ws.append(headers+(['running_kva_before'] if name==load else []))
        ws.freeze_panes='A2'
        for i,h in enumerate(headers,1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width=52 if h in ('requirement','value','title','document','loads','defect','correction','basis') else 22
    members={}
    report={'checkpoints':[],'unresolved':[]}
    work=root/'.ple-work'
    work.mkdir(exist_ok=True)
    archive.parent.mkdir(exist_ok=True,parents=True)
    def checkpoint(stage):
        raw=io.BytesIO()
        book.save(raw)
        members[member]=raw.getvalue()
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
            for k,data in members.items():z.writestr(k,data)
        with zipfile.ZipFile(out) as z:
            require_calc(z.testzip() is None,'archive CRC')
            saved=openpyxl.load_workbook(io.BytesIO(z.read(member)),data_only=True)
            require_calc(saved.sheetnames==book.sheetnames,'sheet names')
            for ws in book:
                rows=list(saved[ws.title].values)
                require_calc(len(rows)==ws.max_row,'row loss')
                for a,b in zip(ws.values,rows):
                    require_calc(all(x==y or isinstance(x,float) and math.isclose(x,y,rel_tol=1e-12)
                                     for x,y in zip(a,b)),'cell mismatch')
            for k,data in members.items():
                if k!=member:require_calc(_paragraphs(z.read(k))==_paragraphs(data),'paragraph loss')
        commit_file(work/'source-batch.zip',out.getvalue())
        commit_file(archive,out.getvalue())
        report['checkpoints'].append(stage)
    for number,title in ordered:book[sections].append([number,title,sow.name+' §'+scope.split()[0]])
    checkpoint(sections)
    def record(row,targets):
        book[register].append([f'R{book[register].max_row:03}',*row,targets])
    try:
        steps,records,refs=_derive(paths)
        target=', '.join(k for k,v in ordered if re.search('GENERATOR|TRANSFER SWITCH',v))
        for r in records:record(r,target)
        for i,step in enumerate(steps,1):
            book[load].append([i,*step])
            book[load].cell(i+1,2).comment=Comment(' and '.join(f'{n} / {s} by load tag' for n,s in refs),'Source schedules')
            checkpoint(f'{load} {i}')
        report['steps']=steps
        report['unresolved'].append('Frequency response and control implementation not verified')
    except Exception as e:report['unresolved'].append(str(e)[:130])
    try:
        directive,=[p for p in paths if re.search('directive.*transformer.*docx$',p.name,re.I)]
        text=' '.join(_paragraphs(directive.read_bytes()))
        reference,table=_capture(r'Basis (.+?) remains current.*?its (Table \d+).*?superseded',text)
        rating,letter=_capture(r'upsized .*?to ([\d.]+ kVA) \(letter (.*?)\)',text)
        book[findings].append(['F1',reference,table,'Superseded utility input and fault results',
            f'Use {rating} per {letter} and {directive.name} §§1–2. Keep method. Recalculation outstanding.'])
        record((directive.name,'§§1–2','Service transformer',rating+' per '+letter),
               ', '.join(k for k,v in ordered if re.search('STUDIES|SWITCHBOARD|DISTRIBUTION',v)))
        checkpoint(findings)
    except Exception as e:report['unresolved'].append('Directive '+str(e)[:100])
    try:
        number,title=next((k,v) for k,v in ordered if 'POWER SYSTEM STUDIES' in v)
        master,=[p for p in paths if p.suffix.lower()=='.pdf' and p.stem.endswith(number)]
        mandate,=[s for s in clauses if title.lower()+'.' in s.lower() and 'scope:' in s]
        loc=mandate.split()[0]
        value,=_capture(r'scope: (.+?)\. The study engineer',mandate)
        years,=_capture(r'with (\d+) years of power system study experience',mandate)
        codes=dict(re.findall(r'([^\n]+)\nG\n([A-Z]{2})\n','\n'.join(clauses)))
        review=next(v for k,v in codes.items() if k.startswith('Power system studies'))
        general=next(v for k,v in codes.items() if k.startswith('All other items'))
        section=_edit_study(_pdf(master),number,title,value,years,review,general,mandate)
        folder,=_capture(r'\x60([\w-]+)/\x60.*?\.docx', (root/'task.md').read_text())
        filename=folder+'/'+number+'.docx'
        record((sow.name,loc,'Study extent and utility revision',value),number)
        record((sow.name,loc,'Study engineer','Registered professional engineer, '+years+' years, sealed studies'),number)
        record((sow.name,loc,'Study responsibility','Contractor on as-built data with settings, DOR review'),number)
        record((sow.name,'Table 2','Government study report reviewer',review),number)
        members[filename]=section
        checkpoint(filename)
        report['unresolved'].append('Study draft requires full criteria review')
    except Exception as e:report['unresolved'].append('Guide '+str(e)[:110])
    report['unresolved'] += [k for k in sheets if book[k].max_row==1]
    report['unresolved'] += [v for k,v in ordered if not any(k in f for f in members)]
    report['titles']=dict(ordered)
    report['member']=member
    try:
        standard,=[p for p in paths if re.search('installation.*electrical.*standard.*pdf$',p.name,re.I)]
        text=' '.join(_pdf(standard).split())
        report['document']=standard.name
        report['evidence']={i:s for i,s in re.findall(r'(\d+\.\d+) ([^.;]{4,150}[.;]) ',text)
                            if re.match('On-site fuel|Sound:|Field test:|Transfer switches:',s)}
    except Exception:pass
    return report


def _edit_study(raw,number,title,scope,years,review,general,mandate):
    header='SECTION '+number
    body=raw[raw.rindex(header+'\n'+title):]
    body=re.sub(r'\*{8,}.*?\*{8,}',' ',body,flags=re.S)
    body=re.sub(re.escape(header)+r'\s+Page \d+','',body)
    body=' '.join(body.split())
    require_calc('seals the studies' in mandate and 'as-built data' in mandate and
                 'Electronic-trip breakers' in mandate,'study scope changed')
    body=body.replace('consists of: [_____].','extends '+scope+'.')
    body=re.sub(r'([^;]+); G, \[_+\]',lambda m:m[1]+'; G, '+(
        review if re.search(r'(Study|Model Files|Arc Flash Label Formats)$',m[1]) else general),body)
    body=re.sub(r'\[\d+\] \[_+\] years',years+' years',body)
    body=re.sub(r'\[Perform power system studies to demonstrate the system operation.*?Hazard\.\]', '',body)
    body=re.sub(r'The scope of the studies must begin at .*?\[_+\]',
        'Perform the studies '+scope+'.',body,count=1)
    body=re.sub(r'\[ The primary modes.*?\]\]', '',body)
    body=re.sub(r'\[Obtain the available .*?\]\.\]', '',body)
    body=re.sub(r'\[Where the arc flash energies exceed .*?not required\.\]', '',body)
    body=re.sub(r'\[a label for each .*?\]\[a single label representing the worst case hazard\.\]',
                'a single label representing the worst case hazard.',body)
    body=re.sub(r'Use the latest version of \[SKM .*?\[_+\]\.',
                'Use current software capable of performing all specified studies.',body)
    body=body.replace('UFM 3-560-01NFPA 70E','NFPA 70E').replace('[, IEEE C2,]',',')
    body=body.replace('[existing and ]','').replace('[existing protective device ratings and settings]','protective device ratings and settings')
    body=re.sub(r'\[_+\]','',body).replace('[','').replace(']','')
    body=body.replace('3.2.1 Scope of Studies','3.2.1 Scope of Studies\n'+mandate.split('. ',1)[1].split(' The studies are')[0])
    body=body.replace('The System Analyzer must perform','The System Analyzer must seal the studies and perform')
    body=body.replace('Contractor Quality Control approval. Submittals not having a "G" or "S" classification are for information only.', 'Contractor Quality Control approval.')
    body=body.replace('Where the adjusting','When adjusting')
    body=re.sub(r' +',' ',body)
    start=header+' '+title+' '
    parts=[header,title,body[len(start):].split()[0]]
    content=body[len(start):].split(' ',1)[1]
    content=re.sub(r'(PART [123] (?:GENERAL|PRODUCTS|EXECUTION)|-- End of Section --)',r'\n\1\n',content)
    content=re.sub(r'(?<!\S)(\d+\.\d+(?:\.\d+)? [A-Z]|[a-z]\. [A-Z]|SD-\d\d |(?:\d+\.|\(\d+\)) [A-Z])',r'\n\1',content)
    content=re.sub(r'(; G, [A-Z]{2}) ',r'\1\n',content)
    for m in re.findall(r'(?m)^\d+\.\d+(?:\.\d+)? +[^\n]+',raw):
        heading=' '.join(m.split())
        content=content.replace(heading+' ',heading+'\n')
    parts += [s.strip() for s in content.splitlines() if s.strip()]
    require_calc(parts[-1]=='-- End of Section --' and all('PART '+str(i) in body for i in range(1,4))
        and scope in body and years+' years' in body and '____' not in body and 'NOTE:' not in body
        and len(body)>len(raw)*0.35,'incomplete guide edit')
    from xml.sax.saxutils import escape
    doc=io.BytesIO()
    with zipfile.ZipFile(doc,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr('_rels/.rels','<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'+''.join('<w:p><w:r><w:t>'+escape(p)+'</w:t></w:r></w:p>' for p in parts)+'</w:body></w:document>')
    require_calc(_paragraphs(doc.getvalue())==parts,'section roundtrip')
    return doc.getvalue()

def apply_mapping(root,archive,report,reply):
    """Accept only grounded clause-to-section matches. Keep every earlier row and member."""
    import openpyxl,json
    raw=(root/'.ple-work/source-batch.zip').read_bytes()
    if archive.read_bytes()!=raw:commit_file(archive,raw)
    mapping=json.loads(reply.strip().removeprefix('~~~json').removesuffix('~~~').strip())
    require_calc(isinstance(mapping,dict),'expected mapping')
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        files={p:z.read(p) for p in z.namelist()}
    name=report['member']
    book=openpyxl.load_workbook(io.BytesIO(files[name]))
    target,=[s for s in book if list(next(s.values))==['req_id','document','clause','requirement','value','applies_to']]
    added=[]
    for locator,quote in report['evidence'].items():
        key=mapping.get(locator)
        if not isinstance(key,str) or key not in report['titles']:continue
        if ('transfer switch' if 'transfer switch' in quote.lower() else 'generator') not in report['titles'][key].lower():continue
        label,value=quote.split(': ',1)
        target.append([f'R{target.max_row:03}',report['document'],locator,label,value,key])
        added.append(locator)
    if not added:return added
    data=io.BytesIO()
    book.save(data)
    files[name]=data.getvalue()
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
        for k,v in files.items():z.writestr(k,v)
    with zipfile.ZipFile(out) as z:
        saved=openpyxl.load_workbook(io.BytesIO(z.read(name)))
        require_calc(z.testzip() is None and all(list(s.values)==list(saved[s.title].values) for s in book),
                     'register update changed workbook')
    commit_file(archive,out.getvalue())
    return added
