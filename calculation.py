"""Discover tabular inputs and check source-backed component totals inside the task."""
import re, io, math, json, zipfile, os, tempfile
from pathlib import Path

# Units with the same dimension share a base. Reject units outside this map.
SCALES = {'lb':('force',1), 'lbs':('force',1), 'kip':('force',1000),
          'kips':('force',1000), 'n':('force',1/4.4482216152605),
          'kn':('force',1000/4.4482216152605), 'kg':('mass',1),
          'g':('mass',.001), 'usd':('cost',1), 'ft':('length',1),
          'in':('length',1/12), 'm':('length',1/.3048)}

def unit_of(x):
    m=re.search(r'[(\[]([a-z]+)[)\]]\s*$',str(x).lower())
    return m[1] if m and m[1] in SCALES else None

def quantity(x):
    return set(re.findall('[a-z]{3,}',str(x).lower()))-set(SCALES)

def calc_number(x):
    return type(x) in (int,float) and math.isfinite(x)

def calc_books(root, brief):
    if 'template_map' not in globals():
        from workbook_contract import template_map as discover
    else:
        discover=template_map
    templates,_=discover(root,brief)
    for name,path in templates.items():
        if re.search(r'calculat|computation',name,re.I) or re.search(
                re.escape(name)+r'.{0,55}\bcalculations?\b',brief,re.I):
            yield name,path

def calc_plan(root,brief):
    """Offer evidence, leaving the choice of applicable rows to the agent."""
    import openpyxl
    from openpyxl.utils import get_column_letter
    def text(v):
        return str(v or '')[:70]
    targets=[]
    for name,p in calc_books(root,brief):
        book=openpyxl.load_workbook(p,read_only=True)
        for s in book:
            head=list(next(s.values,()))
            if s.max_row!=1 or len(head)!=3 or not unit_of(head[2]):continue
            if str(head[1]).strip().lower() not in ('basis','source','calculation','method'):continue
            targets.append((name,s.title,head))
        book.close()
    if not targets:return
    for src in sorted((root/'project').rglob('*.xlsx'))[:40]:
        if (src.is_symlink() or not src.resolve().is_relative_to(root) or
            re.search('archive|superseded|template',str(src.relative_to(root)),re.I)
            or src.stat().st_size>5000000):continue
        try:
            book=openpyxl.load_workbook(src,read_only=True,data_only=True)
            try:
                for s in book:
                    rows=list(s.iter_rows(max_row=25,max_col=min(s.max_column or 1,15),values_only=True))
                    for i,row in enumerate(rows[:8]):
                        for c,v in enumerate(row):
                            u=unit_of(v)
                            if not u:continue
                            for name,sheet,head in targets:
                                out=unit_of(head[2])
                                if SCALES[u][0]!=SCALES[out][0] or not quantity(v)&quantity(head[2]):continue
                                values=[[k+1,*[text(x) if not calc_number(x) else x for x in line]]
                                        for k,line in enumerate(rows) if k>i and any(x is not None for x in line)]
                                if not any(calc_number(line[c+1]) for line in values):continue
                                return dict(member=name,sheet=sheet,headers=head,source=src.relative_to(root).as_posix(),
                                    tab=s.title,column=get_column_letter(c+1),header=i+1,fields=row,
                                    source_unit=u,target_unit=out,rows=values[:15],more=len(values)>15 or (s.max_row or 0)>25)
            finally:book.close()
        except Exception:continue

def calc_value(plan,first,last):
    if type(first)!=int or type(last)!=int or first>last:raise ValueError('Specify inclusive source row numbers')
    k=ord(plan['column'])-64
    rows=[r for r in plan['rows'] if first<=r[0]<=last]
    if not rows or len(rows)!=last-first+1 or any(not calc_number(r[k]) or not r[1] for r in rows):
        raise ValueError('Expected contiguous labeled numeric detail rows, excluding blanks and totals')
    if any(re.search(r'\b(?:sub)?total\b',str(r[1]),re.I) for r in rows):
        raise ValueError('Exclude total rows')
    a,b=plan['source_unit'],plan['target_unit']
    factor=SCALES[a][1]/SCALES[b][1]
    amount=math.fsum(r[k] for r in rows)*factor
    c=plan['column']
    basis=f"{plan['source']} | {plan['tab']}!{c}{first}:{c}{last} | SUM ({a}) * {factor:.12g} = {b}"
    return amount,basis

def check_calc(plan,rows):
    """Read back the actual numbers. Scope and design applicability still need review."""
    if not plan or not rows or list(rows[0])!=plan['headers']:return []
    valid=[]
    c=plan['column']
    for i,r in enumerate(rows[1:],2):
        if len(r)!=3 or not r[0] or not calc_number(r[2]):continue
        m=re.search(fr'!{c}(\d+):{c}(\d+) ',str(r[1]))
        if not m:continue
        try:want,basis=calc_value(plan,int(m[1]),int(m[2]))
        except ValueError:continue
        if basis==r[1] and math.isclose(want,r[2],rel_tol=1e-9,abs_tol=1e-9):
            valid.append(f"{plan['member']}/{plan['sheet']}!C{i} {basis} -> {want:.12g}")
    return valid

def save_calculation(root,request):
    """Apply a model-selected range to an existing copy. Do not run model-provided code."""
    import openpyxl
    brief=(root/'task.md').read_text()
    plan=calc_plan(root,brief)
    if not plan:raise ValueError('No matching calculation and source')
    label=request['component']
    if not isinstance(label,str) or not label.strip() or label[0] in '=+-@':raise ValueError('Supply a component label')
    value,basis=calc_value(plan,request['first'],request['last'])
    if request['operation']!='SUM' or not calc_number(request['result']) or not math.isclose(value,request['result'],rel_tol=1e-9):
        raise ValueError('Recheck selected row sum and unit conversion')
    folder=root/'.ple-work'
    dest=folder/plan['member']
    if folder.is_symlink() or dest.is_symlink():raise ValueError('Unsafe workbook path')
    book=openpyxl.load_workbook(dest)
    title=plan['sheet']
    sheet=book[title]
    if any(row[1]==basis for row in list(sheet.values)[1:]):raise ValueError('Already recorded')
    sheet.append([label,basis,value])
    buf=io.BytesIO()
    book.save(buf)
    book.close()
    candidate=root/'.repair-candidate.zip'
    if candidate.is_symlink():raise ValueError('Unsafe archive')
    payload={}
    if candidate.exists():
        with zipfile.ZipFile(candidate) as z:payload={k:z.read(k) for k in z.namelist()}
        if payload.get(dest.name,dest.read_bytes())!=dest.read_bytes():raise ValueError('Candidate has separate work. Merge manually.')
    for path in (root/'templates').iterdir():
        if path.is_file() and not path.is_symlink() and path.name in brief:
            working=folder/path.name
            src=working if working.is_file() and not working.is_symlink() else path
            payload.setdefault(path.name,src.read_bytes())
    payload[dest.name]=buf.getvalue()
    with tempfile.TemporaryDirectory(dir=folder) as t:
        tmp=Path(t)/'check.zip'
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            for k,v in payload.items():z.writestr(k,v)
        with zipfile.ZipFile(tmp) as z:
            wb=openpyxl.load_workbook(io.BytesIO(z.read(dest.name)),data_only=True,read_only=True)
            hits=check_calc(plan,list(wb[title].values))
            wb.close()
        if not hits or basis not in hits[-1]:raise ValueError('Saved calculation did not verify')
        saved=Path(t)/dest.name
        saved.write_bytes(buf.getvalue())
        os.replace(tmp,candidate)
        os.replace(saved,dest)
        checkpoint=folder/'calculated.zip'
        if not checkpoint.exists() and not checkpoint.is_symlink():
            with checkpoint.open('xb') as f:f.write(candidate.read_bytes())
    print('VERIFIED arithmetic in reopened candidate:',hits[-1], 'Other calculations remain unresolved.')

def review_sections(root,brief,data,read_book,issues):
    plan=calc_plan(root,brief)
    hits,sections,rows_kept=[],{},[]
    for name,path in calc_books(root,brief):
        try:
            base=read_book(path.read_bytes())
            got=read_book(data[name])
        except Exception:
            issues.append(name+' calculation sections unavailable')
            continue
        for sheet,issued in base.items():
            key=name+'/'+sheet
            rows=got.get(sheet,[])
            fresh=[]
            for i,row in enumerate(rows[1:],2):
                original=issued[i-1] if i<=len(issued) else []
                if (row and row[0] and any(calc_number(x) and (j>=len(original) or original[j]!=x)
                                         for j,x in enumerate(row) if j)):
                    fresh.append(i)
                    rows_kept.append(key+' '+str(row[0])+' #'+str(i))
            sections[key]=fresh
            if not fresh:issues.append(key+' no new labeled numerical data relative to issued template')
            if plan and name==plan['member'] and sheet==plan['sheet']:
                checked=check_calc(plan,rows)
                hits.extend(checked)
                if not checked:
                    issues.append(key+' unresolved source-backed component subtotal. Inspect '+plan['source']+
                        ' / '+plan['tab']+' column '+plan['column']+'. Verify inclusion and convert '+
                        plan['source_unit']+' to '+plan['target_unit']+'.')
    return dict(calculated_rows=rows_kept,sections=sections,verified_totals=hits)
