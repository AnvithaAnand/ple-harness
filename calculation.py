"""Task-side calculation requests and independently reopened workbook checkpoints."""
from pathlib import Path
from decimal import Decimal, InvalidOperation
import io, json, math, os, re, tempfile, zipfile

# Units with the same dimension share a base.
SCALES = {'lb':('force',1), 'lbs':('force',1), 'kip':('force',1000),
          'kips':('force',1000), 'n':('force',1/4.4482216152605),
          'kn':('force',1000/4.4482216152605), 'kg':('mass',1),
          'g':('mass',.001), 'usd':('cost',1), 'ft':('length',1),
          'in':('length',1/12), 'm':('length',1/.3048)}

SCALES.update({'va':('apparent power',1),'kva':('apparent power',1000),
               'kw':('power',1000),'w':('power',1),'a':('current',1),
               'ka':('current',1000),'v':('voltage',1),'kv':('voltage',1000),
               'gal':('volume',1),'s':('time',1),'min':('time',60)})

def require_calc(condition, message):
    if not condition:
        raise ValueError(message)

def unit_of(header):
    tokens=re.findall('[a-z]+',str(header).lower())
    units=set(tokens)&SCALES.keys()
    return units.pop() if len(units)==1 and '/' not in str(header) else None

def quantity(header):
    return {x[:5] for x in re.findall('[a-z]{3,}',str(header).lower()) if x not in SCALES}

def amount_of(value):
    if isinstance(value,bool) or not re.fullmatch(r'[+-]?(?:\d+\.?\d*|\.\d+)(?:[Ee][+-]?\d+)?',str(value).strip()):
        raise ValueError('Expected a numeric source value, with no formula, missing cells or unit suffixes')
    try:
        number=Decimal(str(value).strip())
        require_calc(number.is_finite() and abs(number)<Decimal('1e80'),'Out of range')
        return number
    except InvalidOperation as exc:
        raise ValueError('Invalid source value') from exc

def explicit_tables(brief):
    """Only accept an unambiguous assignment table of sheet names and ordered headers."""
    books={}
    current=None
    for line in brief.splitlines():
        match=re.match(r'^\s*(?:#+\s*)?\d+[.)]\s*\x60([\w.-]+\.xlsx)\x60',line)
        if match:
            current=match[1]
        if current and re.match(r'^\s*\|\s*sheet\s*\|\s*columns\s*\|',line,re.I):
            books[current]={}
        if current in books:
            row=re.match(r'^\s*\|\s*\x60([^\x60]+)\x60\s*\|([^|]+)\|',line)
            if row:
                fields=re.findall(r'\x60([^\x60]+)\x60',row[2].split(':')[0])
                if fields:books[current][row[1]]=fields
            elif line.strip() and not line.lstrip().startswith('|'):
                current=None
    return {name:sheets for name,sheets in books.items() if sheets}

def output_tables(root,brief):
    if 'template_map' in globals():
        discover,headers=globals()['template_map'],globals()['issued_headers']
    else:
        from workbook_contract import template_map as discover, issued_headers as headers
    templates,_=discover(root,brief)
    tables=explicit_tables(brief)
    for name,source in templates.items():
        tables[name]=headers(source)
    return tables,templates

def source_files(root):
    for p in sorted(root.rglob('*.xlsx')):
        name=p.relative_to(root).as_posix()
        if (any(k.startswith('.') for k in p.relative_to(root).parts) or
            re.search(r'(?i)(archive|superseded|template|(?:^|/)output/)',name) or
            p.is_symlink() or not p.resolve().is_relative_to(root) or p.stat().st_size>6000000):
            continue
        yield name,p

def compatible(src,dst):
    a,b=unit_of(src),unit_of(dst)
    return bool(a and b and SCALES[a][0]==SCALES[b][0] and quantity(src)&quantity(dst))

def calc_plan(root,brief):
    """Supply a bounded catalogue of compatible columns, never a proposed answer."""
    import openpyxl
    from openpyxl.utils import get_column_letter as letter
    tables,_=output_tables(root,brief)
    targets=[(book,tab,head,i) for book,tabs in tables.items() for tab,head in tabs.items()
             for i,h in enumerate(head,1) if i>1 and unit_of(h) and quantity(h)]
    if not targets:return None
    options=[]
    for name,p in list(source_files(root))[:32]:
        try:
            wb=openpyxl.load_workbook(p,read_only=True)
            try:
                for ws in wb:
                    rows=list(ws.iter_rows(max_row=min(ws.max_row or 25,25),
                                           max_col=min(ws.max_column or 1,16),values_only=True))
                    for i,row in enumerate(rows[:6]):
                        if not row[0] or not all(isinstance(x,str) or x is None for x in row):continue
                        for col,header in enumerate(row,1):
                            if not unit_of(header):continue
                            for member,sheet,head,pos in targets:
                                if not compatible(header,head[pos-1]):continue
                                # Only offer grouped schedules, not an arbitrary numerical column.
                                groups=[k for k,x in enumerate(row) if x and not unit_of(x) and re.search(
                                    r'(?i)\b(phase|status|group|category|class|stage|switch|system|scope|scenario|zone)\b',str(x))]
                                if not groups:continue
                                fields=[0,*groups,col-1]
                                fields=sorted(set(fields+[k for k,x in enumerate(row)
                                    if str(x).lower() in ('note','notes','type','remarks','service')]))
                                records=[[j]+[str(v[k] if v[k] is not None else '')[:54] for k in fields]
                                         for j,v in enumerate(rows[i+1:],i+2) if v[0] and v[col-1] is not None]
                                if not records:continue
                                options.append(dict(source=name,sheet=ws.title,header_row=i+1,
                                    headers={letter(k+1):row[k] for k in fields},data_column=letter(col),
                                    preview=records[:12],destination=member,tab=sheet,
                                    output_headers=head,column=letter(pos)))
            finally:wb.close()
        except (OSError,ValueError,KeyError,zipfile.BadZipFile):continue
    return options[:3] or None

def evaluate_claim(root,brief,q):
    """Read and validate the selected schedule, including rows outside the claim."""
    import openpyxl
    from openpyxl.utils.cell import coordinate_to_tuple,range_boundaries,column_index_from_string
    tables,_=output_tables(root,brief)
    member,tab=q['destination'],q['tab']
    head=tables[member][tab]
    cell=q['cell'].upper()
    destrow,destcol=coordinate_to_tuple(cell)
    require_calc(2<=destrow<=10000 and 1<destcol<=len(head),'Destination outside the declared table')
    out=head[destcol-1]
    source=dict(source_files(root)).get(q['source'])
    require_calc(source is not None,'Unrecognized or superseded source workbook')
    a,b,c,d=range_boundaries(q['cells'].upper())
    group=column_index_from_string(q['group_column'].upper())
    h=q['header_row']
    require_calc(type(h)==int and a==c and 1<=h<b<=d<=10000 and 1<=group<=100 and group!=a and a<=100,
                 'Choose one numeric column and a different grouping column')
    wb=openpyxl.load_workbook(source,read_only=True,data_only=False)
    try:
        ws=wb[q['sheet']]
        require_calc(0<(ws.max_row or 0)<=10000 and max(a,group)<=ws.max_column<=150,'Unsupported schedule dimensions')
        table=list(ws.iter_rows(min_row=h,values_only=True))
    finally:wb.close()
    header=table[0]
    unit_in,unit_out=q['input_unit'].lower(),q['output_unit'].lower()
    require_calc(unit_of(header[a-1])==unit_in and unit_of(out)==unit_out and compatible(header[a-1],out),
                 'Source and output quantity or units disagree with their headers')
    require_calc(re.search(r'(?i)\b(phase|status|group|category|class|stage|switch|system|scope|scenario|zone)\b',
                           str(header[group-1])),'Choose an applicability column from the source')
    require_calc(not unit_of(header[group-1]),'Group must be categorical')
    scope=str(q['group_value']).casefold().strip()
    require_calc(scope and isinstance(q.get('applicability'),str) and len(q['applicability'].strip())>=10,
                 'State why the selected group applies')
    eligible={}
    for i,row in enumerate(table[1:],h+1):
        if not row[0] or row[group-1] is None or str(row[group-1]).strip().casefold()!=scope:continue
        if re.search(r'(?i)\b(total|subtotal|reserved|uninstalled|deleted|future|not installed|out of scope|excluded|inactive)\b',
                     ' '.join(map(str,row))):continue
        eligible[i]=row
    require_calc(eligible and set(eligible)==set(range(b,d+1)),
                 'Selection must cover all applicable detail rows in this group, excluding totals, future and reserved items')
    tags=[str(r[0]) for r in eligible.values()]
    require_calc(all(t and t[0] not in '=+-@' for t in tags),'Nonliteral or unsafe identifier')
    require_calc(len(tags)==len(set(tags)),'Duplicate item identifiers')
    values=[amount_of(r[a-1]) for r in eligible.values()]
    methods={'SUM':sum,'MAX':max,'MIN':min,'MEAN':lambda x:sum(x)/len(x)}
    op=q['operation'].upper()
    require_calc(op in methods,'Unsupported operation')
    factor=Decimal(str(SCALES[unit_in][1]))/Decimal(str(SCALES[unit_out][1]))
    result=methods[op](values)*factor
    label=str(q['component'])
    require_calc(isinstance(label,str) and label.strip() and label[0] not in '=+-@','Specify the component or row identifier')
    basis=f"{q['source']} | {q['sheet']}!{q['cells']} | {header[group-1]}={scope} | {op} ({unit_in}) * {factor:.12g} = {unit_out}"
    return float(result),basis,tags,head,destrow,destcol

def commit_file(path,data):
    require_calc(not path.is_symlink(),'Refusing a linked output')
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,path)

def verify_cell(root,brief,book,q):
    expected,basis,tags,head,row,col=evaluate_claim(root,brief,q)
    sheet=book[q['tab']]
    require_calc([sheet.cell(1,i).value for i in range(1,len(head)+1)]==head,'Header or destination units changed')
    value=sheet.cell(row,col).value
    require_calc(type(value) in (int,float) and math.isclose(value,expected,rel_tol=1e-12,abs_tol=1e-12),
                 'Reopened value does not match source')
    require_calc(str(sheet.cell(row,1).value)==str(q['component']),'Changed component')
    if col==3 and str(head[1]).lower() in ('source','basis','method','calculation'):
        require_calc(sheet.cell(row,2).value==basis,'Missing calculation basis')
    elif col==3:
        require_calc(sheet.cell(row,2).value==', '.join(tags),'Changed item membership')
    return f"{q['destination']}/{q['tab']}!{q['cell']} = {value} {q['output_unit']} | {basis}"

def workbook_checks(root,brief,raw):
    import openpyxl
    wb=openpyxl.load_workbook(io.BytesIO(raw))
    found=[]
    try:
        for ws in wb:
            for cell in list(ws._cells.values()):
                if not cell.comment or cell.comment.author!='Calculation trace':continue
                q=json.loads(cell.comment.text)
                require_calc(q['tab']==ws.title and q['cell'].upper()==cell.coordinate,'Moved evidence')
                found.append(verify_cell(root,brief,wb,q))
    finally:wb.close()
    return found

def save_calculation(root,request,archive):
    """Check a candidate in memory and on disk before publishing the new package."""
    import openpyxl
    from openpyxl.comments import Comment
    root=root.resolve()
    brief=(root/'task.md').read_text()
    tables,templates=output_tables(root,brief)
    work=root/'.ple-work'
    dest=Path(archive)
    require_calc(dest.resolve().is_relative_to(root) and not dest.is_symlink() and not work.is_symlink(),
                 'Unsafe package destination')
    work.mkdir(exist_ok=True)
    dest.parent.mkdir(exist_ok=True,parents=True)
    saved=work/'calculated.zip'
    candidate=root/'.repair-candidate.zip'
    repair=root/'.repair-state'/'best.zip'
    current=next((p for p in (repair,dest,saved,candidate) if p.exists() and not p.is_symlink()),None)
    payload={}
    if current:
        with zipfile.ZipFile(current) as z:
            require_calc(len(set(z.namelist()))==len(z.namelist()) and sum(i.file_size for i in z.infolist())<=64000000,
                         'Unsafe prior archive')
            payload={n:z.read(n) for n in z.namelist()}
        if not (work/'before-calculation.zip').exists():
            commit_file(work/'before-calculation.zip',current.read_bytes())
    for name,path in templates.items():
        staged=work/name
        payload.setdefault(name,(staged if staged.is_file() and not staged.is_symlink() else path).read_bytes())
    for path in (root/'templates').glob('*'):
        if path.is_file() and not path.is_symlink() and path.name in brief:
            payload.setdefault(path.name,path.read_bytes())
    q={k:v for k,v in request.items() if k not in ('result','answer')}
    q['cell']=q['cell'].upper()
    value,basis,tags,head,row,col=evaluate_claim(root,brief,q)
    name=q['destination']
    if saved.is_file() and not saved.is_symlink():
        with zipfile.ZipFile(saved) as z:
            for prior_name in z.namelist():
                if not prior_name.endswith('.xlsx'):continue
                previous=workbook_checks(root,brief,z.read(prior_name))
                if previous:
                    require_calc(prior_name in payload and set(previous)<=set(workbook_checks(root,brief,payload[prior_name])),
                                 'Prior verified work missing from current draft')
    if name in payload:
        wb=openpyxl.load_workbook(io.BytesIO(payload[name]))
    else:
        require_calc(name in explicit_tables(brief),'Missing issued workbook')
        wb=openpyxl.Workbook()
        wb.remove(wb.active)
        for title,columns in tables[name].items():
            wb.create_sheet(title).append(columns)
    for tab,columns in tables[name].items():
        require_calc(tab in wb.sheetnames and [wb[tab].cell(1,k).value for k in range(1,len(columns)+1)]==columns,
                     'Template schema mismatch')
    sheet=wb[q['tab']]
    require_calc(row<=sheet.max_row+1,'Use the next available row')
    cell=sheet.cell(row,col)
    require_calc(cell.value is None,'Occupied destination. Retain earlier work.')
    label=str(q['component'])
    require_calc(sheet.cell(row,1).value in (None,label),'Row label conflict')
    sheet.cell(row,1).value=label
    if col==3:
        descriptor=str(head[1]).lower()
        require_calc(descriptor in ('basis','source','method','calculation','loads','items','tags','members'),
                     'No safe mapping for adjacent column')
        text=basis if descriptor in ('basis','source','method','calculation') else ', '.join(tags)
        require_calc(sheet.cell(row,2).value in (None,text),'Existing row evidence conflicts')
        sheet.cell(row,2).value=text
    cell.value=value
    cell.comment=Comment(json.dumps(q,ensure_ascii=False),'Calculation trace')
    buffer=io.BytesIO()
    wb.save(buffer)
    wb.close()
    payload[name]=buffer.getvalue()
    with tempfile.TemporaryDirectory(dir=work) as directory:
        test=Path(directory)/'candidate.zip'
        with zipfile.ZipFile(test,'w',zipfile.ZIP_DEFLATED) as z:
            for key,raw in payload.items():z.writestr(key,raw)
        with zipfile.ZipFile(test) as z:
            require_calc(z.testzip() is None,'Damaged candidate')
            reopened=z.read(name)
            checks=workbook_checks(root,brief,reopened)
            hit=next(x for x in checks if x.startswith(f"{name}/{q['tab']}!{q['cell']} = "))
            require_calc(all(z.read(k)==v for k,v in payload.items()),'Member changed')
        data=test.read_bytes()
        commit_file(saved,data)
        commit_file(dest,data)
        commit_file(candidate,data)
        commit_file(work/name,reopened)
        if repair.exists() and not repair.parent.is_symlink():commit_file(repair,data)
    print('VERIFIED',hit,'Saved to',dest.name,'Other requirements remain unresolved.')

def review_sections(root,brief,data,read_book,issues):
    tables,templates=output_tables(root,brief)
    explicit=explicit_tables(brief)
    hits,sections,rows_kept=[],{},[]
    for name,headers in tables.items():
        if name not in explicit and not re.search('calculat|computation',name,re.I):
            if name not in data:continue
            try:
                verified=workbook_checks(root,brief,data[name])
                if not verified:continue
            except Exception:continue
        try:
            base=read_book(templates[name].read_bytes()) if name in templates else {}
            got=read_book(data[name])
        except Exception:
            issues.append(name+' required sections unavailable')
            continue
        try:hits.extend(workbook_checks(root,brief,data[name]))
        except Exception as e:issues.append(name+' unresolved source or arithmetic: '+str(e)[:100])
        for sheet,columns in headers.items():
            key=name+'/'+sheet
            rows=got.get(sheet,[])
            if not rows or rows[0][:len(columns)]!=columns:
                issues.append(key+' missing sheet or mismatched headers')
                continue
            fresh=[]
            for i,row in enumerate(rows[1:],2):
                old=base.get(sheet,[])
                previous=old[i-1] if i<=len(old) else []
                if row and row[0] and any(x is not None and (j>=len(previous) or x!=previous[j])
                    and (name in explicit or type(x) in (float,int)) for j,x in enumerate(row) if j):
                    fresh.append(i)
                    rows_kept.append(key+' '+str(row[0])+' #'+str(i))
            sections[key]=fresh
            if not fresh:issues.append(key+' no substantive rows')
            elif any(any(x is None for x in rows[i-1][:len(columns)]) for i in fresh):
                issues.append(key+' incomplete rows, verify outstanding fields')
    if sections and not hits:issues.append('No verified source-backed calculation. Select an applicable group from the issued schedule.')
    for n,b in data.items():
        source=root/'templates'/n
        if sections and Path(n).name==n and source.is_file() and not source.is_symlink() and source.read_bytes()==b:
            issues.append(n+' unchanged issued template')
    for prefix in re.findall(r'(?m)^\s*\d+[.)]\s*\x60([\w.-]+/)\x60',brief):
        if not any(n.startswith(prefix) and n!=prefix for n in data):issues.append(prefix+' required files missing')
    if hits:
        issues.append('Arithmetic and group membership checked. Independently verify the scope and complete all remaining assignment requirements.')
    return dict(calculated_rows=rows_kept,sections=sections,verified_totals=hits)
