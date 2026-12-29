"""Read-only structural IFC checks. Input is the current brief's public contract."""
import collections
import json
import math
import sys


def number(x):
    return type(x) in (float, int) and math.isfinite(x)


def properties(obj, name):
    # Require the actual instance relationship, not a detached property set.
    values = {}
    for rel in obj.IsDefinedBy:
        if not rel.is_a("IfcRelDefinesByProperties"):
            continue
        ps = rel.RelatingPropertyDefinition
        if ps and ps.is_a("IfcPropertySet") and ps.Name == name:
            for p in ps.HasProperties:
                if p.is_a("IfcPropertySingleValue") and p.NominalValue:
                    values[p.Name] = p.NominalValue.wrappedValue
    return values


def children(obj, kind):
    return [item for r in obj.IsDecomposedBy if r.is_a("IfcRelAggregates")
            for item in r.RelatedObjects if item.is_a(kind)]


def geometry(b):
    import ifcopenshell.geom as geom
    from ifcopenshell.util.shape import get_volume
    from shapely.geometry import Polygon
    from shapely.ops import unary_union

    if not b.Representation or not any(r.RepresentationIdentifier == "Body"
                                      for r in b.Representation.Representations):
        raise ValueError("missing Body")
    settings = geom.settings()
    settings.set("use-world-coords", True)
    shape = geom.create_shape(settings, b)
    mesh = shape.geometry
    xyz, faces = mesh.verts, mesh.faces
    volume = get_volume(mesh)
    if not number(volume) or volume <= 1e-8 or not faces:
        raise ValueError("no positive solid volume")
    tris = [Polygon([xyz[3*k:3*k+2] for k in faces[i:i+3]])
            for i in range(0, len(faces), 3)]
    poly = unary_union([t for t in tris if t.area > 1e-10])
    if poly.geom_type != "Polygon" or not poly.is_valid or poly.interiors or poly.area <= 0:
        raise ValueError("need one simple footprint without holes")
    return poly.area, min(xyz[2::3]), max(xyz[2::3]), poly.bounds


def networks(payload, ids, schema, phased, errors):
    try:
        data = json.loads(payload)
        nets, graph = data["networks"], data["graph"]
        nodes, edges = graph["nodes"], graph["edges"]
        if not all(isinstance(v, list) for v in [nets, nodes, edges]):
            raise ValueError
        labels = {v.get("id") if isinstance(v, dict) else v for v in nodes}
        if not ids.issubset(labels) or not edges or len(labels)!=len(nodes):
            errors.append("graph needs building IDs in nodes and connected edges")
        known = {}
        kinds = {s.strip() for s in schema["networks"][0]["type"].split("|")}
        for n in nets:
            kind, key, pts = n["type"], n["id"], n["geom"]
            if not isinstance(key,str) or not key or key in known or kind not in kinds:
                errors.append("network IDs must be unique with declared types")
            known[key] = kind
            if (len(pts) < 2 or not all(len(p) == 2 and all(map(number, p)) for p in pts)
                    or not any(p != pts[0] for p in pts[1:])):
                errors.append(f"{key}: invalid network polyline")
            if kind == "road" and not (number(n.get("width_m")) and n["width_m"] > 0):
                errors.append(f"{key}: need positive road width_m")
            if phased and n.get("phase") not in phased:
                errors.append(f"{key}: invalid or missing network phase")
        if not kinds.issubset(set(known.values())):
            errors.append("missing network types: "+str(sorted(kinds-set(known.values()))))
        allowed = {v.strip().split()[0] for v in schema["graph"]["edges"][0]["type"].split("|")}
        for e in edges:
            if (e["u"] not in labels or e["v"] not in labels or e["u"] == e["v"]
                    or e["type"] not in allowed):
                errors.append("graph edge has missing/invalid endpoints or type")
            if (e["type"] in ("power_feed", "utility_feed")
                    and known.get(e.get("via")) != "mv_power"):
                errors.append("power edges require via pointing to an mv_power network")
        return len(nets)
    except (TypeError, ValueError, KeyError, IndexError, AttributeError):
        errors.append("site needs linked network property set with json containing networks and graph")
        return 0


def inspect(path, spec):
    import ifcopenshell
    errors, rows = [], []
    out = dict(opened=False, issues=errors, buildings=rows, usable_shapes=0)
    try:
        f = ifcopenshell.open(str(path))
        out.update(opened=True, schema=f.schema)
    except Exception:
        errors.append("cannot open as STEP IFC")
        return out
    if spec["schema"] and spec["schema"] != f.schema:
        errors.append("expected "+spec["schema"]+", got "+f.schema)
    projects, sites, buildings = [f.by_type(n) for n in ("IfcProject","IfcSite","IfcBuilding")]
    out.update(projects=len(projects), sites=len(sites), storeys=len(f.by_type("IfcBuildingStorey")))
    if len(projects) != 1:
        errors.append(f"expected one IfcProject, found {len(projects)}")
    if len(sites) != 1 or len(projects) != 1 or sites != children(projects[0], "IfcSite"):
        errors.append("aggregate exactly one IfcSite under the project via IfcRelAggregates")
    if spec["metres"] and not (projects and projects[0].UnitsInContext and any(
            u.is_a("IfcSIUnit") and u.UnitType == "LENGTHUNIT" and u.Name == "METRE"
            and not u.Prefix for u in projects[0].UnitsInContext.Units)):
        errors.append("project needs SI length unit METRE without prefix")
    linked = children(sites[0], "IfcBuilding") if sites else []
    if not buildings or collections.Counter(linked) != collections.Counter(buildings):
        errors.append("aggregate all required IfcBuilding entities under the site")
    if spec["no_box"] and f.by_type("IfcBoundingBox"):
        errors.append("remove prohibited IfcBoundingBox")
    program = spec["program"]
    key = lambda item: (item["type"],item.get("phase",1))
    required = collections.Counter()
    for item in program:
        required[key(item)] += int(item.get("count",1))
    seen, ids = collections.Counter(), set()
    for b in buildings:
        tag = "#"+str(b.id())
        row = dict(step=tag, shape=False)
        rows.append(row)
        attrs = properties(b,spec["identity"]) if spec["identity"] else {}
        ident, kind, phase = (attrs.get(k) for k in ("LayoutId","LayoutType","Phase"))
        if spec["identity"]:
            if not (isinstance(ident,str) and ident.strip() and ident not in ids
                    and isinstance(kind,str) and kind and type(phase) is int):
                errors.append(f"{tag}: need linked {spec['identity']} with unique LayoutId, LayoutType, integer Phase")
            else:
                tag = ident
                ids.add(ident)
                row.update(id=ident,kind=kind,phase=phase)
                seen[(kind,phase)] += 1
                if b.Name != ident:
                    errors.append(f"{tag}: set IfcBuilding.Name to LayoutId")
        item = next((p for p in program if key(p) == (kind,phase)),{})
        levels = [s.Elevation for s in children(b,"IfcBuildingStorey")]
        row["storeys"] = len(levels)
        if item.get("min_gfa_m2") and not levels:
            errors.append(f"{tag}: aggregate storeys for the required gross floor area")
        try:
            area, bottom, top, bounds = geometry(b)
        except Exception as exc:
            errors.append(f"{tag}: unusable building geometry ({str(exc)[:75]})")
            continue
        row.update(shape=True, area=area, z=[bottom,top])
        out["usable_shapes"] += 1
        if area+1e-6 < item.get("min_area_m2",0):
            errors.append(f"{tag}: {area:.2f} m2 footprint below program minimum")
        if spec.get("extent") and max(map(abs,bounds)) > 5*spec["extent"]:
            errors.append(f"{tag}: check coordinate scale against parcel")
        if levels:
            if (not all(number(z) and bottom-1e-6 <= z <= top+1e-6 for z in levels)
                    or len(set(levels)) != len(levels) or not any(abs(z)<1e-6 for z in levels)):
                errors.append(f"{tag}: need distinct in-solid storey elevations including ground 0")
            gfa = area*len(levels)
            declared = attrs.get("GrossFloorAreaM2")
            if spec["gfa"] and (not number(declared) or abs(declared-gfa) > .01*gfa):
                errors.append(f"{tag}: GrossFloorAreaM2 should be {gfa:.2f} within 1%")
            if gfa+1e-6 < item.get("min_gfa_m2",0):
                errors.append(f"{tag}: measured floor area {gfa:.2f} below program minimum")
    if sum(len(children(b,"IfcBuildingStorey")) for b in buildings) != out["storeys"]:
        errors.append("aggregate each storey under its building")
    if required and seen != required:
        errors.append(f"program type and phase counts missing {dict(required-seen)}, extra {dict(seen-required)}")
    if spec["network"]:
        payload = properties(sites[0],spec["network"]).get("json") if sites else None
        phases = {p["phase"] for p in program if "phase" in p}
        out["networks"] = networks(payload,ids,spec["output_schema"],phases if len(phases)>1 else set(),errors)
    return out


if __name__ == "__main__":
    print(json.dumps(inspect(sys.argv[1],json.load(sys.stdin)),allow_nan=False))
