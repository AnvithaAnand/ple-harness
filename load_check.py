"""Offline check for an issued patch-pressure / simply supported panel calculation.

Recognition requires published formulas and unit definitions. No workbook value
enters the reference solution. Only full-pressure cases are supported.
"""
import csv
import math
import re
from collections import defaultdict
from pathlib import Path

import pymupdf
from openpyxl.utils import get_column_letter

NUM = r'([-+]?\d+(?:\.\d+)?)'
SCALE = {'plf': 1., 'lb_per_ft': 1., 'kip_per_ft': 1000., 'kips_per_ft': 1000.}


class Unverified(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Unverified(message)


def only(seq, label):
    items = list(seq)
    require(len(items) == 1, f'{label}: expected one source or match, found {len(items)}')
    return items[0]


def match(pattern, text, label):
    return only(re.finditer(pattern, text, re.I), label)


def number(pattern, text, label):
    return float(match(pattern, text, label)[1])


def sign_rule(instructions):
    text = ' '.join(instructions.lower().split())
    either = 'either sign convention' in text or 'as magnitudes' in text.replace('*', '')
    signed = 'positive inward' in text and 'signed' in text
    if signed == either:
        return 'unknown'
    return 'inward' if signed else 'magnitude'


def published(root, instructions):
    public = [p for p in (root/'project').rglob('*') if p.is_file()
              and not re.search('archive|superseded', str(p.relative_to(root)), re.I)]
    docs = []
    for p in public:
        if p.suffix.lower() == '.pdf':
            with pymupdf.open(stream=p.read_bytes(), filetype='pdf') as pdf:
                docs.append((p.name, [page.get_text() for page in pdf]))
    citations = {}

    def source(key, anchor):
        name, pages = only(((n,p) for n,p in docs if anchor.lower() in
                            ' '.join(' '.join(p).split()).lower()), key)
        citations[key] = name
        return ' '.join(' '.join(pages).split())

    basis = source('pressure law', 'q(z) =')
    survey = source('benchmark', 'site benchmark')
    authority = source('wind parameters', 'basic wind speed V')
    topo = source('topography', 'topographic factor to be applied')
    scan = source('deck', 'top of deck bearing')
    study = source('bands', 'patch convention')
    mark = match(r'site benchmark\s+([\w-]+)',survey,'benchmark ID')[1]
    require(re.search(r'elevation \(ft\b', survey, re.I), 'benchmark elevation unit not stated in ft')
    elevation = match(r'\b'+re.escape(mark)+r'\s+[\d,.]+\s+[\d,.]+\s+([\d,.]+)',survey,mark)
    zg = float(elevation[1].replace(',',''))
    speed = number(r'basic wind speed V\s+'+NUM+r'\s*mph',authority,'speed in mph')
    kd = number(r'wind directionality Kd\s+'+NUM,authority,'directionality')
    require(kd == number(r'with Kd\s*=\s*'+NUM,basis,'criteria Kd'), 'conflicting directionality')
    kzt = number(r'is Kzt\s*=\s*'+NUM,topo,'issued Kzt')
    h = number(r'top of deck bearing is\s+'+NUM+r'\s*ft',scan,'deck height in ft')
    exponent = number(r'Ke\s*=\s*exp\(\s*'+NUM+r'\s*\*\s*zg\s*\)',basis,'ground factor')
    ke = math.exp(exponent * zg)
    require(h>0 and speed>0 and kd>0 and kzt>0 and ke>0,'invalid pressure inputs')
    # Parse recognized expressions instead of evaluating arbitrary document text.
    kz = match(r'Kz\(z\)\s*=\s*'+NUM+r'\s*\*\s*\(z / '+NUM+r'\)\^\('+NUM+
               r'/'+NUM+r'\),\s*z not taken less than '+NUM+r' ft',basis,'height law')
    k, ref, top, bottom, floor = map(float,kz.groups())
    q0 = number(r'q\(z\) = '+NUM+r' \* Kz\(z\) \* Kzt \* Kd \* Ke \* V\^2\s*\[psf, V in mph\]',
                basis,'velocity pressure law')
    factor = number(r'by the load combination '+NUM+r'W\b',basis,'ASD combination')
    for phrase in ('R_roof = p * A * z / h','gross wall area','per foot of wall',
                   'p = q_h * Cp','p = q_p * GCpn','inward normal',
                   'at the top of that parapet','roof deck elevation'):
        require(phrase.casefold() in basis.casefold(), 'unrecognized transfer rule '+phrase)
    require('simple beam' in basis and 'internal pressure' in basis.lower() and
            'cancels' in basis and 'not to be included' in basis, 'support or internal pressure assumptions')
    require('Positive is toward the surface' in study, 'coefficient sign not established')
    require('mean roof height' in study and 'mean roof height' in basis, 'reference height unclear')
    cases = re.findall(r'\b([A-Z]+\d+)\s+(\d+)\s+deg\s+\([A-Z]+\)\s+\d+\s*-\s*full pressure',basis)
    require(cases and len(dict(cases))==len(cases), 'missing or repeated full-pressure scenario')
    listing = match(r'lines are identified\s+(.+?\))\.',basis,'line inventory')[1]
    lines = re.findall(r'\b([A-Z]+\d*)\s*\(',listing)
    require(lines and len(set(lines))==len(lines),'ambiguous wall lines')
    bands = [(b,float(lo),float(hi)) for b,lo,hi in
             re.findall(r'\b([A-Z]+\d+)\s*=\s*'+NUM+r' to '+NUM+r' ft',study)]
    cap = match(r'band identified (\w+) is the parapet',study,'parapet label')[1]
    require(bands and bands[0][1]==0 and bands[-1][2]==h and
            all(lo < hi for _,lo,hi in bands) and
            all(a[2]==b[1] for a,b in zip(bands,bands[1:])), 'band coverage up to deck')
    datafile = match(r'([\w.-]+\.csv), columns patch_id, azimuth_deg, cp',study,'patch file')[1]
    table = only((p for p in public if p.name==datafile),datafile)
    citations['coefficients'] = table.name
    coeff = {}
    with table.open(encoding='utf-8-sig',newline='') as f:
        for i,row in enumerate(csv.DictReader(f),2):
            key = row['patch_id'],float(row['azimuth_deg'])
            cp = float(row['cp'])
            require(key not in coeff and math.isfinite(cp), f'{table.name} row {i} duplicate or invalid')
            coeff[key] = cp,i
    import ifcopenshell
    from ifcopenshell.util.element import get_psets
    ifc = only((p for p in public if p.suffix.lower()=='.ifc'),'issued IFC')
    citations['geometry'] = ifc.name
    model = ifcopenshell.open(str(ifc))
    deck = {v['TopOfDeckElevationFt'] for s in model.by_type('IfcSlab')
            for v in get_psets(s).values() if 'TopOfDeckElevationFt' in v}
    require(deck=={h}, 'missing or conflicting IFC and scanned deck elevations')
    panels = defaultdict(list)
    for wall in model.by_type('IfcWall'):
        props = only((v for v in get_psets(wall).values() if 'PanelMark' in v),
                     f'IFC #{wall.id()} panel properties')
        a,b,z = (float(props[key+'Mm'])/304.8 for key in ('StartStation','EndStation','TopElevation'))
        require(b>a and z>=h and float(props['BaseElevationMm'])==0, 'unsupported panel geometry')
        panels[props['WallLine']].append((a,b,z,props['PanelMark'],props['id']))
    require(set(panels)==set(lines),'issued wall lines disagree with IFC')
    for line,parts in panels.items():
        parts.sort()
        require(len({x[3] for x in parts})==len(parts) and
                all(math.isclose(x[1],y[0],abs_tol=1e-7) for x,y in zip(parts,parts[1:])),
                f'IFC {line} has duplicate panels, gaps or overlaps')
    require(ref>0 and bottom>0 and factor>0, 'invalid pressure law or load combination')
    def pressure(z):
        return q0*k*(max(z,floor)/ref)**(top/bottom)*kzt*kd*ke*speed**2
    constants = dict(benchmark_ft=zg, Ke=ke, V_mph=speed, Kzt=kzt, Kd=kd, deck_ft=h,
                     q_h_psf=pressure(h), asd=factor)
    return dict(citations=citations,constants=constants,marker=mark,cases=cases,
                bands=bands,cap=cap,panels=panels,coeff=coeff,pressure=pressure,
                sign=sign_rule(instructions))


def reconstruct(src,scenario,line):
    """Calculate strength-level roof forces, then one ASD line demand."""
    azimuth = float(dict(src['cases'])[scenario])
    c = src['constants']
    h = c['deck_ft']
    parts = src['panels'][line]
    length = math.fsum(b-a for a,b,*_ in parts)
    patches = []
    for a,b,z,mark,ref in parts:
        for band,lo,hi in src['bands']+[(src['cap'],h,z)]:
            if hi==lo:
                continue
            label = f'{mark}-{band}'
            cp_row = src['coeff'].get((label,azimuth))
            require(cp_row, f"{src['citations']['coefficients']} missing {label} at {azimuth:g} deg")
            cp,row = cp_row
            q = src['pressure'](z if band==src['cap'] else h)
            area = (b-a)*(hi-lo)
            centroid = (lo+hi)/2
            reaction = q*cp*area*centroid/h
            patches.append(dict(panel=mark,ifc_property_id=ref,band=band,patch=label,
                                coefficient_row=row,cp=cp,q_psf=q,area_sf=area,
                                centroid_ft=centroid,roof_lb=reaction,asd_lb=reaction*c['asd']))
    force = math.fsum(p['roof_lb'] for p in patches)
    return dict(scenario=scenario,line=line,azimuth_deg=azimuth,length_ft=length,
                roof_lb=force,asd_lb=force*c['asd'],line_load_plf=force*c['asd']/length,
                patches=patches)

def compare(observed, unit, expected, sign, quantum_plf=0.01):
    """Normalize before a half-quantum rounding check. Never infer polarity."""
    ans = dict(expected_plf=expected, observed=observed, unit=unit, sign_rule=sign,
               status='unverified', rounding_plf=quantum_plf/2)
    if (unit not in SCALE or not isinstance(observed,(int,float)) or
            isinstance(observed,bool) or not math.isfinite(observed)):
        return dict(ans,reason='missing numeric value or incompatible load unit')
    actual = observed*SCALE[unit]
    delta = abs(actual)-abs(expected) if sign!='inward' else actual-expected
    ans.update(observed_plf=actual,delta_plf=delta)
    if abs(delta)>quantum_plf/2+1e-9:
        ans.update(status='mismatch',reason='load outside rounding interval')
    elif sign=='unknown' and actual*expected<0:
        ans.update(reason='magnitude agrees, but sign convention is unspecified')
    else:
        ans.update(status='match')
    return ans


def evidence(src, claims, tables):
    """Collect independent claims with explicit locators. Do not infer missing evidence."""
    values=src['constants']
    names={'benchmark_ft':'benchmark','Ke':'pressure law','Kzt':'topography',
           'Kd':'wind parameters','V_mph':'wind parameters','deck_ft':'deck',
           'q_h_psf':'pressure law','asd':'pressure law'}
    result=[]
    def add(k,x,loc,u=None):
        unit={'benchmark_ft':'ft','V_mph':'mph','q_h_psf':'psf','deck_ft':'ft'}.get(k,'factor')
        try:
            if u and u.lower()!=unit:
                raise ValueError
            x=float(str(x).replace(',','').strip())
            if not math.isfinite(x):raise ValueError
        except ValueError:
            x=None
        # Explicit audit rounding resolution, independent of the displayed precision.
        atol=.0005 if unit=='factor' else .005
        status='unverified' if x is None else ('match' if abs(x-values[k])<=atol+1e-10 else 'mismatch')
        result.append(dict(step=k,expected=values[k],unit=unit,observed=x,source=src['citations'][names[k]],
                           evidence=loc,status=status,tolerance=atol))
    for filename,text in claims.items():
        if not filename.endswith(('.md','.pdf')):continue
        for i,line in enumerate(text.splitlines(),1):
            loc=f'{filename} line {i}'
            for key,pattern in [
                ('benchmark_ft',r'benchmark elevation\s+([\d,.]+)\s*ft'),
                ('q_h_psf',r'\bQ_H\s*=\s*'+NUM+r'\s*psf'),
                ('deck_ft',r'(?:roof deck (?:height|elevation)|deck bearing)\s*(?:is|=|:)\s*'+NUM+r'\s*ft'),
                ('asd',r'load combination\s+'+NUM+r'W\b')]:
                for m in re.finditer(pattern,line,re.I):add(key,m[1],loc)
            fields=[v.strip() for v in line.strip().strip('|').split('|')]
            if len(fields)>=2:
                key=next((k for k in values if k.casefold()==fields[0].casefold()),None)
                if key: add(key,fields[1],f'{filename} table {fields[0]} (line {i}, column 2)')
                if fields[0].lower()=='asd_combination':
                    add('asd',fields[1].rstrip('Ww'),loc)
                if len(fields)>=3 and fields[0] in dict(src['cases']) and fields[2].endswith('°'):
                    scenario=fields[0]
                    expected=float(dict(src['cases'])[scenario])
                    try: observed=float(fields[2].rstrip('°'))
                    except ValueError:observed=None
                    result.append(dict(step='azimuth '+scenario,expected=expected,observed=observed,unit='deg',
                        source=src['citations']['pressure law'],evidence=loc,
                        status='unverified' if observed is None else 'match' if observed==expected else 'mismatch'))
        for i,entry in enumerate(text.splitlines(),1):
            if re.search(r'ASD line load per foot.*Q_H\s*[×*]\s*Kzt\s*[×*]\s*Cp_eff',entry,re.I):
                result.append(dict(step='pressure transfer',status='mismatch',
                    expected='sum(p × area × centroid / deck height) × ASD / length',
                    observed='pressure multiplied by dimensionless factors only',
                    source=src['citations']['pressure law'],evidence=f'{filename} line {i}',unit='plf'))
        for key,pattern in [
            ('V_mph',r'Wind Design Vult\s+'+NUM+r'\s*mph'),
            ('q_h_psf',r'Reference Velocity Pressure \(Q_H\)\s+'+NUM+r'\s*psf'),
            ('Kzt',r'Topographic Factor \(Kzt\)\s+'+NUM)]:
            for m in re.finditer(pattern,text,re.I):
                add(key,m[1],filename+' extracted line '+str(text[:m.start()].count('\n')+1))
    geometry={(line,mark):(a,b,z) for line,parts in src['panels'].items()
              for a,b,z,mark,_ in parts}
    for file,sheet,rows in tables:
        if not rows:continue
        head=rows[0]
        if {'panel','line','top_z_ft'}<=set(head):
            for i,row in enumerate(rows[1:],2):
                r=dict(zip(head,row))
                line,mark=r['line'],r['panel']
                if (line,mark) not in geometry:
                    continue
                lo,hi,top=geometry[line,mark]
                for label,value in [('top_z_ft',top),('s0_ft',lo),('s1_ft',hi)]:
                    # A pier may occupy only part of a panel. For pier stations
                    # only flag a value lying outside the parent panel span.
                    if label not in head:continue
                    x=r[label]
                    if not isinstance(x,(float,int)) or isinstance(x,bool):
                        status='unverified'
                    elif label=='top_z_ft':
                        status='match' if abs(x-top)<=.005 else 'mismatch'
                    else:
                        status='within panel' if lo-.005<=x<=hi+.005 else 'unverified'
                    result.append(dict(step=label,panel=mark,line=line,expected=value,
                        unit='ft',observed=x,status=status,source=src['citations']['geometry'],
                        evidence=f'{file}/{sheet}!{get_column_letter(head.index(label)+1)}{i}'))
        if {'requirement','value','units'}<=set(head):
            for i,row in enumerate(rows[1:],2):
                r=dict(zip(head,row))
                label=str(r['requirement']).lower()
                key=next((k for phrase,k in [('kzt','Kzt'),('reference velocity pressure','q_h_psf'),
                           ('wind speed','V_mph'),('load combination','asd')] if phrase in label),None)
                if key:
                    val=str(r['value']).rstrip('Ww') if key=='asd' else r['value']
                    add(key,val,f'{file}/{sheet}!{get_column_letter(head.index("value")+1)}{i}',r['units'])
    for key,val in values.items():
        if not any(item['step']==key for item in result):
            result.append(dict(step=key,expected=val,observed=None,status='unverified',
                               source=src['citations'][names[key]],evidence='no explicit matching claim'))
    return result


def audit_loads(root, brief, tables, claims, rules):
    """Compare each source-defined full-pressure pair by scenario and line."""
    template=[(name,sheet) for name,book in rules['sheets'].items() for sheet,head in book.items()
              if {'scenario','line'}<=set(head) and any(str(h).startswith('line_load_') for h in head)]
    if not template and 'roof-level line load' not in brief:
        return {}
    require('roof-level line load' in brief, 'assignment does not define a roof-level applied load')
    file,sheet=only(template,'line-load template')
    src=published(root,brief)
    obs=evidence(src,claims,tables)
    table=only((rows for f,s,rows in tables if f==file and s==sheet and rows),file+'/'+sheet)
    head=table[0]
    idx=only((j for j,h in enumerate(head) if str(h).startswith('line_load_')),'line-load column')
    unit=head[idx][len('line_load_'):]
    require(head.count('scenario')==head.count('line')==1,'ambiguous scenario or line columns')
    keyed=defaultdict(list)
    for i,row in enumerate(table[1:],2):
        record=dict(zip(head,row))
        keyed[record['scenario'],record['line']].append((i,row[idx]))
    checks=[]
    for sc,az in src['cases']:
        for wall in src['panels']:
            result=dict(scenario=sc,line=wall,azimuth_deg=float(az),status='unverified')
            try:
                ref=reconstruct(src,sc,wall)
                i,x=only(keyed[sc,wall],f'{sheet} {sc}/{wall} row')
                result.update(cell=f'{sheet}!{get_column_letter(idx+1)}{i}',
                              **compare(x,unit,ref['line_load_plf'],src['sign']))
                for k in ('length_ft','roof_lb','asd_lb'):
                    result[k]=ref[k]
            except Unverified as err:
                result['reason']=str(err)
            checks.append(result)
    return dict(evidence=obs,loads=checks,source=src['citations'],benchmark=src['marker'],
                sign=src['sign'],file=file,unsupported='No torsion solve or diaphragm reaction comparison')


def numerical_review(root, brief, data, claims, rules, read_book, issues, checks):
    if 'line_load_' not in brief and 'roof-level line load' not in brief:
        return
    try:
        tables=[(name,title,rows) for name in rules['sheets'] if data.get(name)
                for title,rows in read_book(data[name]).items()]
        report=audit_loads(root,brief,tables,claims,rules)
        if not report:return
        bad=[row for row in report['loads'] if row['status']=='mismatch']
        passed=sum(row['status']=='match' for row in report['loads'])
        unknown=[row for row in report['loads'] if row['status']=='unverified']
        checks.append(f"Full-pressure load audit: {passed} match, {len(bad)} mismatch, "
                      f"{len(unknown)} unverified. {report['unsupported']}.")
        seen=set()
        def priority(o):
            return src_order.index(o['step']) if o['step'] in src_order else 99
        src_order=('benchmark_ft','Ke','V_mph','Kd','Kzt','deck_ft','q_h_psf','asd')
        for obs in sorted(report['evidence'],key=priority):
            field=(obs['step'],obs.get('line'))
            if obs['status'] in ('match','within panel') or field in seen:continue
            seen.add(field)
            if obs['status']=='unverified':
                checks.append(f"{obs['step']} unverified ({obs['evidence']}).")
            elif obs['step']=='pressure transfer':
                issues.append(f"{obs['evidence']} pressure is psf. Do not apply Kzt twice. For plf use {obs['expected']} per {obs['source']}.")
            else:
                issues.append(f"{obs['evidence']} {obs['step']} has {obs['observed']:g} vs "
                              f"{obs['expected']:.8g} {obs['unit']} from {obs['source']}. Recompute downstream.")
        if unknown:
            issues.append('Applied load unverified: '+unknown[0]['reason'])
        if bad:
            cites=report['source']
            issues.append(f"{report['file']} applied load mismatch. {cites['pressure law']} and "
                  f"{cites['coefficients']}: use gross patch area, pressure at roof or parapet top, "
                  "centroid/deck height transfer, then ASD once per wall length. "
                  f"Comparison: {report['sign']}, rounding ±0.005 plf.")
            for scenario in dict.fromkeys(r['scenario'] for r in bad):
                details=[f"{r['line']} {r['cell']} {r['observed_plf']:.6f} vs {r['expected_plf']:.6f}"
                         for r in bad if r['scenario']==scenario]
                issues.append(f"{scenario} submitted vs inward reference (plf): "+'; '.join(details))
        checks.append('Individual patch reactions, resultant and ASD force subtotals unverified in submitted evidence.')
        checks.append('Half-unit tolerances: 0.0005 for factors, 0.005 in stated units for scalar quantities. No grader tolerance inferred.')
        def rows_with(statuses):
            return sorted(f"{x['scenario']}/{x['line']}" for x in report['loads'] if x['status'] in statuses)
        return dict(checked_loads=rows_with({'match','mismatch'}),matched_loads=rows_with({'match'}))
    except Exception as exc:
        # Malformed data and unrecognized sources are not a numerical pass.
        reason=str(exc)[:200] if isinstance(exc,Unverified) else type(exc).__name__
        issues.append('Applied load unverified: '+reason)
