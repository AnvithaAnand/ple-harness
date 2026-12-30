"""Task-side contract checks using the current public brief, templates and issued specifications."""
from pathlib import Path
from itertools import product
import json, re, io, zipfile, math, hashlib, shutil, tempfile, os
import openpyxl
from openpyxl.utils import get_column_letter as col
import pymupdf

def pdftext(data):
    with pymupdf.open(stream=data,filetype='pdf') as doc:
        return '\n'.join(p.get_text() for p in doc)

# review_delivery also sends these modules as one standalone task-side program.
if 'template_map' not in globals():
    from workbook_contract import template_map, issued_headers

def numeric(x):
    return isinstance(x,(float,int)) and not isinstance(x,bool) and math.isfinite(x)

def requirements(root, brief):
    names=re.findall(r'(?m)^\s*(?:#+\s*)?(?:\*\*)?(?:\d+[.)]|[-*])\s*\x60([\w.-]+\.\w+)\x60',brief)
    if not names:
        names=re.findall(r'(?m)^\s*\|\s*`([\w.-]+\.\w+)`\s*\|',brief)
    sheets={}
    problems=[]
    templates, warnings=template_map(root,brief)
    problems.extend(warnings)
    for name, source in templates.items():
        sheets[name]=issued_headers(source)
        if names and name not in names:
            names.append(name)
    docs={}
    for p in root.glob('project/**/*.pdf'):
        if not re.search('criteria|submittal|specification',p.name,re.I) or re.search('superseded|archive',str(p.relative_to(root)),re.I): continue
        try: docs[p.name]=pdftext(p.read_bytes())
        except Exception: problems.append('unreadable source '+p.name)
    flat=' '.join('\n'.join(docs.values()).split())
    def pick(pattern):
        found=set(re.findall(pattern,flat,re.I))
        if len(found)>1: problems.append('conflicting sources for '+pattern[:22])
        return found.pop() if len(found)==1 else ''
    stations=pick(r'station fractions\s+([\d., ]+)\s+of')
    lines=pick(r'lines are identified\s+(.+?\))\.')
    table=pick(r'\bscenario\s+azimuth\b(.+?)\bThe \w+ lines')
    levels=pick(r'refinement levels:\s*(.+?)\.\s')
    axes=re.findall(r'\b([A-Z]) positive \w+',flat)
    criterion=pick(r'relative change between (\w+) and (\w+) in the (.+?)\s*,?\s*which must not exceed ([\d.]+)\s*%')
    return dict(names=names,sheets=sheets,docs=list(docs),issues=problems,
        scenarios=list(dict.fromkeys(re.findall(r'\b([A-Z]+\d+)\s+\d+\s+deg',table))),
        lines=re.findall(r'\b([A-Z]+\d*)\s*\(',lines),
        stations=[float(n) for n in re.findall(r'\d+(?:\.\d+)?',stations)],
        axes=list(dict.fromkeys(axes)),levels=dict(re.findall(r'(\w+)\s+H\s*=\s*([\d.]+)\s+\w+',levels)),
        criterion=criterion)

def workbook(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist())>64000000: raise ValueError('expanded size')
    book=openpyxl.load_workbook(io.BytesIO(data),read_only=True,data_only=True)
    result={}
    for s in book:
        if s.max_row and s.max_column and s.max_row*s.max_column>1000000: raise ValueError('sheet size')
        rows=[list(r) for r in s.values]
        # openpyxl counts cells with styles but no value in the used range.
        while rows and not any(x is not None for x in rows[-1]): rows.pop()
        while rows and rows[0] and all(r[-1] is None for r in rows):
            for r in rows: r.pop()
        result[s.title]=rows
    book.close()
    return result

def members(path):
    with zipfile.ZipFile(path) as z:
        if len(set(z.namelist()))!=len(z.namelist()) or sum(i.file_size for i in z.infolist())>64000000:
            raise ValueError('duplicate paths or size limit')
        return {n:z.read(n) for n in z.namelist() if not n.endswith('/')}

UNITS={'kip_per_ft':('force/length',1000),'plf':('force/length',1),
       'lb_per_ft':('force/length',1),'kips':('force',1000),'lb':('force',1),
       'ft':('length',12),'in':('length',1),'usd':('money',1),'sf':('area',1),
       'psf':('pressure',1),'kip_per_in':('force/length',12000)}

def splitunit(field):
    for tag in sorted(UNITS,key=len,reverse=True):
        if str(field).endswith('_'+tag): return field[:-len(tag)-1],tag
    return field,None

def units(loc,want,head,body,before,issue,checks):
    for field in want:
        base,unit=splitunit(field)
        if not unit: continue
        for f in head:
            other,u=splitunit(f)
            if other==base and u and u!=unit:
                issue(loc,'unit '+str(f)+' -> '+field+' verify source and convert or recompute, never relabel')
        if field not in head: continue
        j=head.index(field)
        bad=[col(j+1)+str(i) for i,r in body if not numeric(r[j])]
        if bad: issue(loc,'expected numeric '+field+' at '+','.join(bad[:4]))
        if not before: continue
        for k,f in enumerate(before[0]):
            other,u=splitunit(f)
            if other!=base or not u or u==unit or UNITS[u][0]!=UNITS[unit][0]: continue
            keys=[h for h in want[:want.index(field)] if h in head and h in before[0] and not splitunit(h)[1]]
            def pairs(header,records,idx):
                result={}
                for r in records:
                    if not numeric(r[idx]): continue
                    key=tuple(r[header.index(h)] for h in keys)
                    if key in result:return {}
                    result[key]=r[idx]
                return result
            a=pairs(before[0],before[1:],k)
            b=pairs(head,[r for i,r in body],j)
            factor=UNITS[u][1]/UNITS[unit][1]
            if not keys or not a or a.keys()!=b.keys() or not any(a.values()) or not all(math.isclose(a[key]*factor,b[key],rel_tol=1e-7,abs_tol=1e-8) for key in a):
                issue(loc,'unverified unit change '+f+' -> '+field+' check keyed rows and source calculations')
            else: checks.append(loc+' '+field+' arithmetic conversion x'+str(factor)+' matches prior numeric rows only. Source scale unresolved.')

def dimensions(brief,rules,sheet,want,sheets):
    m=re.search(re.escape(chr(96)+sheet+chr(96))+r':\s*one row per (.+?)\s+[—-]',' '.join(brief.split()),re.I)
    dims=m.group(1).lower() if m else ''
    axes={}
    if 'scenario' in dims: axes['scenario']=rules['scenarios']
    if 'wall line' in dims: axes['line']=rules['lines']
    if 'station' in dims: axes['station_frac']=rules['stations']
    if 'global axis' in dims: axes['direction']=rules['axes']
    if 'refinement level' in dims: axes['level']=list(rules['levels'])
    for field in want:
        if field.endswith('_id') and 'scenario' in axes:
            ref=next((v for s,v in sheets.items() if s!=sheet and v and v[0][0]==field and 'scenario' not in v[0]),[])
            axes[field]=list(dict.fromkeys(r[0] for r in ref[1:] if r[0]))
    return axes

def source_pages(root):
    """Resolve a unique issued PDF by ID. Never open a path supplied by a workbook."""
    files = [p for folder in ('project', 'library') for p in (root/folder).rglob('*.pdf')
             if not re.search(r'archive|superseded', str(p.relative_to(root)), re.I)]
    cache = {}

    def find(doc):
        key = str(doc or '').strip().casefold()
        choices = [p for p in files if key and (p.name.casefold() == key or
                   re.match(re.escape(key)+r'(?:_|\.|$)', p.name.casefold()))]
        if len(choices) != 1:
            return None
        path = choices[0]
        if path not in cache:
            try:
                with pymupdf.open(stream=path.read_bytes(), filetype='pdf') as pdf:
                    cache[path] = [page.get_text() for page in pdf]
            except Exception:
                cache[path] = None
        return cache[path]
    return find


def clause_check(pages, locator, requirement, value, units, items):
    """Return a review reason or None for a matching local numeric citation.

    Only literal support is checked. A match is not an engineering approval.
    """
    if not str(locator or '').strip():
        return 'missing clause or table locator'
    if not pages:
        return 'unresolved source (need one issued PDF or manual table review)'
    marker = re.fullmatch(r'(?:§|section|clause)?\s*(\d+(?:\.\d+)+)', str(locator).strip(), re.I)
    if not marker:
        return 'manual locator review needed'
    # Do not borrow numbers or identifiers from adjacent clauses.
    sections = []
    for i, page in enumerate(pages, 1):
        blocks = re.split(r'(?m)^(?=\s*\d+(?:\.\d+)*\.?\s+[A-Za-z])', page)
        for block in blocks:
            m = re.match(r'\s*(\d+(?:\.\d+)+)\.?\s+(.*)', block, re.S)
            if m and m[1] == marker[1]:
                sections.append((i, ' '.join(m[2].split())))
    if len(sections) != 1:
        return 'clause absent or ambiguous, verify page and number'
    page_no, text = sections[0]
    missing = []
    identifiers = set(re.findall(r'\b[A-Z]+[0-9]+\b', str(requirement)+' '+str(items)))
    for token in sorted(identifiers):
        if not re.search(r'\b'+re.escape(token)+r'\b', text, re.I):
            missing.append(token)
    # Accept numerically identical decimal spellings. Do not count digits
    # embedded in item IDs, clause numbers, or longer decimals as quantities.
    raw = str(value).strip().replace(',','').lstrip('$')
    def numbers(s):
        return [float(n) for n in re.findall(r'(?<![\w.])[-+]?\d+(?:\.\d+)?(?!\w|\.\d)',s.replace(',',''))]
    if re.fullmatch(r'[-+]?\d+(?:\.\d+)?', raw):
        if float(raw) not in numbers(text):
            missing.append(raw)
    else:
        missing.append('nonliteral value (manual review)')
    # Check only simple units and explicitly named properties. Qualifiers or
    # per-unit costs can need more context than a literal clause provides.
    unit = re.fullmatch(r'(kips?|ft|mph|psf|plf|in)(?:\s+ASD)?',str(units).strip(),re.I)
    if unit and not re.search(r'\b'+re.escape(unit[1].lower().rstrip('s'))+r's?\b',text,re.I):
        missing.append(unit[1])
    for term in ('stiffness','spacing','uplift'):
        if term in str(requirement).lower() and term not in text.lower():
            missing.append(term)
    if missing:
        return 'p.%d %s lacks direct support for %s. Check clause and scope.' % (
            page_no,locator,', '.join(missing))
    return None


def benchmark_conflicts(text, find):
    """Check explicitly attributed, tabulated benchmark elevations in narratives."""
    for i, line in enumerate(text.splitlines(),1):
        m = re.search(r'\b([\w-]+),\s*(?:site )?benchmark elevation\s+([-\d.,]+)\s*(ft|m)\b',line,re.I)
        if not m:
            continue
        pages = find(m[1])
        if not pages:
            yield i, 'unresolved benchmark citation '+m[1]
            continue
        hits = set()
        for page_no, page in enumerate(pages,1):
            for mark in re.findall(r'\bsite benchmark\s+([A-Z]+-\d+)\b',page,re.I):
                table = re.search(r'elevation\s*\('+re.escape(m[3])+r'\b[^\n]*\n(.*)',page,re.S|re.I)
                if not table:
                    continue
                row = re.search(r'(?m)^'+re.escape(mark)+r'\s*\n[\d,.]+\n[\d,.]+\n([-\d,.]+)\s*$',table[1])
                if row:
                    hits.add((page_no,mark,float(row[1].replace(',',''))))
        if len(hits)!=1:
            yield i,'unresolved benchmark datum or table. Review '+m[1]
            continue
        page_no,mark,actual=hits.pop()
        try:
            stated=float(m[2].replace(',',''))
        except ValueError:
            yield i,'unresolved benchmark number'
            continue
        if not math.isclose(stated,actual,rel_tol=1e-9):
            yield i,('%s p.%d %s gives %g %s, not %g. Recompute dependent quantities from the source.' %
                     (m[1],page_no,mark,actual,m[3],stated))


def validate(root,path,brief,summary='',baseline=None):
    rules=requirements(root,brief)
    issues=list(rules['issues'])
    checks=[]
    load_status={}
    schema_gaps=0
    def issue(loc,s): issues.append(loc+' '+s)
    def report():
        return dict(files=list(data),issues=issues,checks=checks,sources=rules['docs'],
                    schema_gaps=schema_gaps,**load_status,
                    digest=hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None)
    data={}
    try: data=members(path)
    except Exception as e:
        issue(path.name,'missing or invalid archive '+type(e).__name__+'. Package the real completed files.')
        return report()
    if not rules['names']: issue('unresolved','no recognized file list')
    for n in dict.fromkeys([*rules['names'],*rules['sheets']]):
        if not data.get(n): issue(n,'missing or empty')
    for n in sorted(set(data)-set(rules['names'])-set(rules['sheets'])):
        if 'exactly' in brief: issue(n,'unexpected member')
    old={}
    if baseline:
        try: old=members(baseline)
        except Exception: issue('unresolved','prior unit comparison unavailable')
    claims={'agent':summary}
    for n,b in data.items():
        try:
            if n.endswith('.md'): claims[n]=b.decode()
            if n.endswith('.pdf'): claims[n]=pdftext(b)
            if n.endswith('.dxf'):
                import ezdxf
                doc=ezdxf.read(io.StringIO(b.decode('utf8',errors='replace')))
                if not len(doc.modelspace()): issue(n,'empty drawing')
        except Exception: issue(n,'cannot parse')
    if 'explicit_tables' in globals():
        declared=globals()['explicit_tables'](brief)
    else:
        from calculation import explicit_tables
        declared=explicit_tables(brief)
    if any(n.endswith('.xlsx') and n not in rules['sheets'] and n not in declared for n in rules['names']):
        issue('unresolved','no matching workbook template')
    # The protocol sends the numerical module inline under python -I.
    if 'numerical_review' in globals():
        review=globals()['numerical_review']
    else:
        from load_check import numerical_review as review
    load_status=review(root,brief,data,claims,rules,workbook,issues,checks) or {}
    if 'review_sections' in globals():
        sections=globals()['review_sections']
    else:
        from calculation import review_sections as sections
    load_status.update(sections(root,brief,data,workbook,issues))
    find=source_pages(root)
    for source,text in claims.items():
        if source.endswith('.md'):
            for row,problem in benchmark_conflicts(text,find):
                issue(source+' line '+str(row),problem)
    negative=[]
    failures=[]
    convergence=False
    for name,schema in rules['sheets'].items():
        if not data.get(name): continue
        try: sheets=workbook(data[name])
        except Exception:
            issue(name,'cannot open workbook')
            continue
        try: prior=workbook(old[name]) if name in old else {}
        except Exception: prior={}
        for extra in sorted(set(sheets)-set(schema)): issue(name,'unexpected sheet '+extra)
        for sheet,want in schema.items():
            loc=name+'/'+sheet
            rows=sheets.get(sheet)
            if rows is None:
                schema_gaps+=1
                issue(loc,'missing sheet, got '+str(list(sheets)))
                if len(sheets)==len(schema)==1: rows=next(iter(sheets.values()))
            if not rows:
                schema_gaps+=1
                issue(loc,'empty or missing table')
                continue
            head=rows[0]
            if head!=want: schema_gaps+=1
            if head!=want: issue(loc,'row 1 expected '+','.join(map(str,want))+' got '+','.join(map(str,head)))
            body=[(i,r) for i,r in enumerate(rows[1:],2) if any(x is not None for x in r)]
            if not body: issue(loc,'no data rows')
            columns=('document','clause','requirement','value','units','items')
            if set(columns)<=set(head):
                for rownum,values in body:
                    fields=[values[head.index(key)] for key in columns]
                    reason=clause_check(find(fields[0]),*fields[1:])
                    if reason:
                        issue(loc+' row '+str(rownum),reason)
            blanks=[]
            for i,r in body:
                for j,val in enumerate(r):
                    if re.fullmatch(r'NOT CONVERGED|NON[- ]?CONVERGENT',str(val),re.I):
                        negative.append((str(r[0]),loc+'!'+col(j+1)+str(i)))
                    if str(val).upper()=='FAIL': failures.append(loc+'!'+col(j+1)+str(i))
                    if val is None or str(val).strip().upper() in ('','TBD','N/A'):
                        blanks.append(col(j+1)+str(i))
            if blanks: issue(loc,'blank/placeholder or uncached formula '+','.join(blanks[:5])+' count '+str(len(blanks)))
            units(loc,want,head,body,prior.get(sheet,[]),issue,checks)
            if want and str(want[0]).endswith('_id'):
                ids=[r[0] for i,r in body]
                if len(ids)!=len(set(ids)): issue(loc,'duplicate identifiers in '+want[0])
            axes=dimensions(brief,rules,sheet,want,sheets)
            records=[dict(zip(head,r)) for i,r in body]
            if axes:
                if not all(axes.values()): issue(loc,'unresolved dimensions '+str([k for k,v in axes.items() if not v]))
                else:
                    expected=set(product(*axes.values()))
                    actual=[tuple(row.get(k) for k in axes) for row in records]
                    missing=expected-set(actual)
                    if missing or len(actual)!=len(expected):
                        issue(loc,'expected '+str(len(expected))+' unique '+str(list(axes))+' rows, got '+str(len(actual))+', missing '+str(len(missing))+' examples '+str(sorted(missing,key=str)[:2]))
            if 'level' in axes:
                c=rules['criterion']
                levels={r.get('level'):r for r in records}
                geometry=bool(rules['levels']) and set(levels)==set(rules['levels']) and all(levels[k].get('mesh_size_ft')==float(v) for k,v in rules['levels'].items())
                if not geometry: issue(loc,'expected level/mesh size '+str(rules['levels']))
                metric=next((x for x in want if c and x.startswith('key_') and any(word in x.split('_') for word in c[2].split())),None)
                if c and metric and geometry:
                    a,b=[levels.get(k,{}).get(metric) for k in c[:2]]
                    if numeric(a) and numeric(b) and a and b and len(levels)==len(records):
                        ratios=[abs(abs(a)-abs(b))/abs(x)*100 for x in (a,b)]
                        if max(ratios)<=float(c[3]):
                            checks.append(loc+' reported '+metric+' meets threshold under both denominators, underlying analysis unverified')
                            convergence=True
                        elif min(ratios)>float(c[3]): issue(loc,'relative change exceeds '+c[3]+'%')
                        else: issue(loc,'relative change denominator ambiguous')
                if not convergence: issue(loc,'unresolved convergence. Apply '+str(c)+' or state it is unresolved.')
    for src,text in claims.items():
        flat=' '.join(text.split())
        allok=re.search(r'\ball\b[^.!?]{0,75}\bconverge(?:s|d)?\b',flat,re.I)
        conflict=next(((label,cell) for label,cell in negative if re.search(r'\b'+re.escape(label)+r'\b.{0,38}?(?<!NOT )\bCONVERGED\b',flat)),None)
        if conflict or (allok and negative): issue(src,'convergence claim conflicts with '+str(conflict or negative[0]))
        elif allok and not convergence: issue(src,'unverified convergence claim, qualify or remove it')
        if failures and (re.search(r'\ball (?:\w+ ){0,3}checks pass',flat,re.I) or re.search(r':\s*PASS\b',flat)):
            issue(src,'review PASS claim against FAIL cells '+str(failures[:3]))
    return report()

def coverage(report):
    """Missing columns suppress downstream findings. Never reward hiding them."""
    return (report.get('schema_gaps',0), -len(report.get('matched_loads',[])),
            -len(report.get('checked_loads',[])), -len(report.get('verified_totals',[])), len(report['issues']))


def preserves_checks(before,after):
    for key in ('checked_loads','matched_loads','verified_totals','calculated_rows'):
        if not set(before.get(key,[])).issubset(after.get(key,[])):
            return False
    return True


def schema_errors(data, expected):
    """Keep required tabs and their header cells. Never infer a rename by position."""
    tables = workbook(data)
    errors = []
    for title, header in expected.items():
        rows = tables.get(title)
        if not rows:
            errors.append(title+' missing')
        elif rows[0][:len(header)] != header:
            errors.append(title+' header changed')
    return errors


def recover_staged(root, path, brief):
    """Use a populated template copy if a draft omitted it or broke its schema."""
    if not path.is_file() or path.is_symlink():
        return []
    schema = requirements(root,brief)['sheets']
    data = members(path)
    restored = []
    for name, expected in schema.items():
        source = root/'.ple-work'/name
        if not source.is_file() or source.is_symlink() or source.resolve().parent != root/'.ple-work':
            continue
        try:
            if data.get(name) and not schema_errors(data[name], expected):
                continue
        except Exception:
            pass
        try:
            payload = source.read_bytes()
            if schema_errors(payload, expected):
                continue
            tables = workbook(payload)
            original = template_map(root,brief)[0][name].read_bytes()
            if tables == workbook(original) or not all(
                any(any(x is not None and str(x).strip() for x in row)
                    for row in tables[title][1:]) for title in expected
            ):
                continue
        except Exception:
            continue
        data[name] = payload
        restored.append(name)
    if restored:
        with tempfile.TemporaryDirectory(dir=path.parent) as work:
            new = Path(work)/'draft.zip'
            with zipfile.ZipFile(new, 'w', zipfile.ZIP_DEFLATED) as z:
                for name,payload in data.items():
                    z.writestr(name,payload)
            if members(new) != data:
                raise ValueError('Workbook packaging failed')
            # Retain the raw draft separately, outside the artifact path.
            shutil.copyfile(path,Path(work)/'prior')
            prior = root/'.ple-work'/('draft-'+hashlib.sha256(path.read_bytes()).hexdigest()+'.zip')
            os.replace(Path(work)/'prior',prior)
            os.replace(new,path)
    return restored


def consider(root,path,candidate,brief,summary):
    """Do not replace readable work with an incomplete or broken archive."""
    before=validate(root,path,brief)
    if not candidate.is_file(): return 'no candidate'
    proposed=validate(root,candidate,brief,summary,path if path.is_file() else None)
    if not proposed['files']: return 'invalid candidate'
    rules=requirements(root,brief)
    required=set(rules['names']) | set(rules['sheets'])
    if (required & set(before['files']))-set(proposed['files']): return 'lost a required file'
    old=members(path) if before['files'] else {}
    new=members(candidate)
    if any(old.get(n) and not new.get(n) for n in required): return 'empty replacement'
    if any('cannot parse' in i or 'cannot open' in i or 'empty drawing' in i for i in proposed['issues'] if i not in before['issues']):
        return 'new unreadable member'
    for name, expected in rules['sheets'].items():
        if name in new and old.get(name)!=new[name]:
            try:
                if schema_errors(new[name],expected):return 'template header or sheet mismatch'
            except Exception:
                return 'unreadable workbook'
    if before['files']:
        if not preserves_checks(before,proposed):return 'lost evidence or verified quantity'
        if coverage(proposed)>coverage(before):return 'weaker coverage or more findings'
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as tmp:
        tmp.write(candidate.read_bytes())
    os.replace(tmp.name,path)
    return 'accepted'

def stage(root,path,brief):
    if path.is_file(): return
    names=requirements(root,brief)['names']
    if not names or any(Path(n).name!=n for n in names): return
    sources={}
    templates,_=template_map(root,brief)
    for name in names:
        options=[path.parent/name,root/name]
        if name in templates:
            options.insert(0,root/'.ple-work'/name)
        for item in options:
            if not item.is_file() or item.is_symlink() or not item.stat().st_size:
                continue
            if not item.resolve().is_relative_to(root):
                continue
            if name in templates:
                try:
                    data=item.read_bytes()
                    if schema_errors(data,issued_headers(templates[name])):
                        continue
                    if workbook(data)==workbook(templates[name].read_bytes()):
                        continue
                except Exception:
                    continue
            sources[name]=item
            break
        if name not in sources:
            return
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        staged=Path(d)/path.name
        with zipfile.ZipFile(staged,'w',zipfile.ZIP_DEFLATED) as z:
            for n,file in sources.items():
                z.write(file,n)
        consider(root,path,staged,brief,'')


def select_repair(root,path,candidate,brief,summary,prior,checkpoint=None):
    # Some agents repack the requested destination instead of the working
    # copy. Evaluate both as untrusted candidates against the frozen draft.
    if prior is None:
        return consider(root,path,candidate,brief,summary)
    original=prior.read_bytes()
    best=original
    best_rank=coverage(validate(root,prior,brief))
    path.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        test=Path(tmp)/path.name
        for source in dict.fromkeys((path,candidate,checkpoint)):
            if source is None: continue
            if not source.is_file() or source.is_symlink(): continue
            if source.read_bytes()==original: continue
            test.write_bytes(original)
            try:
                if consider(root,test,source,brief,summary)!='accepted': continue
                report=validate(root,test,brief,summary,prior)
            except (OSError,ValueError,KeyError,TypeError,zipfile.BadZipFile):
                continue
            if coverage(report) < best_rank:
                best=test.read_bytes()
                best_rank=coverage(report)
        test.write_bytes(best)
        os.replace(test,path)
    return 'accepted' if best!=original else 'draft retained'
