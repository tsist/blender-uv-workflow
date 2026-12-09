"""Explicit usage, density and direction rules bound to editable candidate data."""
import copy
import math
import numpy as np
from .contract import fail


def defaults(binding):
    return {'version':'1.0','binding':binding,'mode':'EXCLUSIVE','reference':'Explicit exclusive UV workflow',
            'reuse_groups':[],'density':{'default_px_m':None,'regions':[],'relative_tolerance':.05},'directions':[]}


def _ids(value,label):
    if not isinstance(value,list) or not value or any(type(i) is not int or i<0 for i in value) or len(set(value))!=len(value):
        fail(label+' requires unique nonnegative indices')


def normalize(value,names):
    base_keys={'version','binding','mode','reference','reuse_groups','density','directions'}
    if not isinstance(value,dict) or not base_keys.issubset(value) or (set(value)-base_keys-{'trim_sheet'}) or value['version']!='1.0':
        fail('Settings require version, binding, mode, reference, reuse_groups, density and directions (plus trim_sheet only for TRIM_SHEET)')
    if value['mode'] not in ('EXCLUSIVE','TILED','TRIM_SHEET'):fail('Settings mode must be EXCLUSIVE, TILED or TRIM_SHEET')
    if value['mode']!='TRIM_SHEET' and 'trim_sheet' in value:fail('trim_sheet is only valid when settings.mode is TRIM_SHEET')
    if value['mode']=='TRIM_SHEET' and 'trim_sheet' not in value:fail('TRIM_SHEET settings require trim_sheet specification')
    if not isinstance(value['reference'],str) or not value['reference'].strip() or len(value['reference'])>1024:fail('State the intended use of these settings')
    # Use the same exact identity representation as purpose recipes.
    from .recipes import normalize_recipe
    dummy={'version':'1.0','binding':value['binding'],'policy':{'name':'settings','purpose':'settings','reference':'settings',
        'density_basis':'ISLAND_AREA_REFERENCE','stretch_p95_max':1,'stretch_max':1,'density_relative_max':.05,'border_px_min':0,'gap_px_min':0}}
    normalize_recipe(dummy,names)
    groups=value['reuse_groups']
    if not isinstance(groups,list) or len(groups)>10000:fail('Invalid reuse groups')
    seen=set();members=set()
    for group in groups:
        if not isinstance(group,dict) or set(group)!={'id','members'} or not isinstance(group['id'],str) or not group['id'] or group['id'] in seen:fail('Reuse group requires unique id and members')
        seen.add(group['id'])
        if not isinstance(group['members'],list) or len(group['members'])<2:fail('Reuse requires at least two distinct complete islands')
        for member in group['members']:
            if not isinstance(member,dict) or set(member)!={'object','faces'} or member['object'] not in names:fail('Invalid reuse member')
            _ids(member['faces'],'Reuse faces');key=(member['object'],tuple(sorted(member['faces'])))
            if key in members:fail('An island can belong to only one reuse group')
            members.add(key)
    if value['mode'] in ('TILED','TRIM_SHEET') and groups:fail(value['mode']+' uses explicit repeating/band semantics, not atlas reuse groups')
    if value['mode']=='TRIM_SHEET':
        value=copy.deepcopy(value)
        ts=value['trim_sheet']
        if not isinstance(ts,dict) or not {'orientation','bands','assignments'}.issubset(ts) or (set(ts)-{'orientation','bands','assignments'}):
            fail('trim_sheet requires orientation, bands and assignments')
        if ts['orientation'] not in ('HORIZONTAL','VERTICAL'):fail('trim_sheet.orientation must be HORIZONTAL or VERTICAL')
        bands=ts['bands']
        if not isinstance(bands,list) or not bands or len(bands)>128:fail('trim_sheet.bands must be a non-empty list of up to 128 bands')
        band_ids=set();intervals=[]
        for b in bands:
            if not isinstance(b,dict) or not {'id','range_uv'}.issubset(b) or (set(b)-{'id','range_uv','repeat_along_band','pad_px','world_width_m'}):
                fail('Invalid trim_sheet band fields')
            bid=b['id']
            if not isinstance(bid,str) or not bid.strip() or bid in band_ids:fail('trim_sheet band id must be a unique non-empty string')
            band_ids.add(bid)
            rng=b['range_uv']
            if not isinstance(rng,list) or len(rng)!=2 or any(type(x) not in (int,float) or not math.isfinite(x) for x in rng):
                fail('trim_sheet band range_uv must be [min_uv, max_uv]')
            r0,r1=float(rng[0]),float(rng[1])
            if not (0.0<=r0<r1<=1.0):fail('trim_sheet band range_uv must satisfy 0 <= min < max <= 1')
            b['range_uv']=[r0,r1]
            intervals.append((r0,r1,bid))
            rep=b.setdefault('repeat_along_band',True)
            if type(rep) is not bool:fail('trim_sheet band repeat_along_band must be boolean')
            pad=b.setdefault('pad_px',4.0)
            if type(pad) not in (int,float) or not math.isfinite(pad) or pad<0.0:fail('trim_sheet band pad_px must be nonnegative finite')
            b['pad_px']=float(pad)
            if 'world_width_m' in b and b['world_width_m'] is not None:
                ww=b['world_width_m']
                if type(ww) not in (int,float) or not math.isfinite(ww) or ww<=0.0:fail('trim_sheet band world_width_m must be finite positive')
                b['world_width_m']=float(ww)
        intervals.sort(key=lambda item:(item[0],item[1]))
        for idx in range(len(intervals)-1):
            if intervals[idx][1]>intervals[idx+1][0]+1e-9:
                fail(f"trim_sheet bands overlap: {intervals[idx][2]} and {intervals[idx+1][2]}")
        assigns=ts['assignments']
        if not isinstance(assigns,list) or len(assigns)>10000:fail('trim_sheet.assignments must be a list')
        seen_assign=set()
        for a in assigns:
            if not isinstance(a,dict) or set(a)!={'object','faces','band_id'} or a['object'] not in names:
                fail('Invalid trim_sheet assignment')
            _ids(a['faces'],'trim_sheet assignment faces')
            if a['band_id'] not in band_ids:fail('trim_sheet assignment references unknown band_id: '+str(a['band_id']))
            akey=(a['object'],tuple(sorted(a['faces'])))
            if akey in seen_assign:fail('An island may only be assigned to one trim_sheet band')
            seen_assign.add(akey)
    density=value['density']
    if not isinstance(density,dict) or set(density)!={'default_px_m','regions','relative_tolerance'}:fail('Invalid density policy')
    if type(density['relative_tolerance']) not in (int,float) or not 0<=density['relative_tolerance']<=1:fail('Invalid density tolerance')
    if density['default_px_m'] is not None and (type(density['default_px_m']) not in (int,float) or not math.isfinite(density['default_px_m']) or density['default_px_m']<=0):fail('Invalid default pixel density')
    if not isinstance(density['regions'],list):fail('Density regions must be a list')
    for region in density['regions']:
        if not isinstance(region,dict) or set(region)!={'object','faces','target_px_m'} or region['object'] not in names:fail('Invalid density region')
        _ids(region['faces'],'Density region')
        if type(region['target_px_m']) not in (int,float) or not math.isfinite(region['target_px_m']) or region['target_px_m']<=0:fail('Region target must be finite positive px/m')
    if not isinstance(value['directions'],list):fail('Directions must be a list')
    for direction in value['directions']:
        if not isinstance(direction,dict) or set(direction)!={'object','loops','angle_degrees','tolerance_degrees'} or direction['object'] not in names:fail('Invalid direction constraint')
        _ids(direction['loops'],'Direction loops')
        if len(direction['loops'])!=2:fail('Direction needs one oriented UV edge')
        if type(direction['angle_degrees']) not in (int,float) or not math.isfinite(direction['angle_degrees']):fail('Direction angle must be finite')
        if type(direction['tolerance_degrees']) not in (int,float) or not math.isfinite(direction['tolerance_degrees']) or not 0<=direction['tolerance_degrees']<90:fail('Direction tolerance must be in [0,90) degrees')
    return copy.deepcopy(value)


def _island_members(obj,layer):
    from . import core
    groups,_=core.islands(obj,layer);members={}
    for face,group in enumerate(groups):members.setdefault(group,set()).add(face)
    return groups,members


def _require_island_member(obj,faces,groups,members):
    if any(f>=len(obj.data.polygons) for f in faces):fail('Bound face no longer exists: '+obj.name,'CONFLICT')
    ids={groups[f] for f in faces}
    if len(ids)!=1 or members[next(iter(ids))]!=set(faces):
        fail('Bound region is no longer one complete numeric UV island: '+obj.name,'CONFLICT')
    return next(iter(ids))


def island_member(obj,layer,faces):
    return _require_island_member(obj,faces,*_island_members(obj,layer))


def resolve(objects,layer,manifest,unit,settings):
    """Resolve exact face membership at the measurement boundary, never guess IDs."""
    if settings is None:return None,{},[]
    from .recipes import binding,require_binding
    require_binding(settings,binding(objects,manifest,unit))
    by_name={o.name:o for o in objects};usage={'mode':settings['mode'],'reuse_groups':[]};targets={}
    # Current coordinates and numeric membership cannot change during this
    # read-only resolution. Reuse them only within this one call, never across
    # edits/objects/layers or independent validation calls.
    prepared={}
    def resolve_member(o,faces):
        if o.name not in prepared:
            from . import core
            prepared[o.name]=(*_island_members(o,layer),core.coordinates(o.data,layer))
        groups,members,uv=prepared[o.name]
        return _require_island_member(o,faces,groups,members),uv
    for group in settings['reuse_groups']:
        rows=[];shape=None
        for member in group['members']:
            o=by_name[member['object']];island,uv=resolve_member(o,member['faces'])
            faces=sorted(tuple(sorted(tuple(map(float,uv[i])) for i in o.data.polygons[f].loop_indices)) for f in member['faces'])
            if shape is None:shape=faces
            elif faces!=shape:fail('Declared reuse islands no longer share the same UV face footprint; unstack or explicitly redefine the group','CONFLICT')
            rows.append({'object':o.name,'island':island})
        usage['reuse_groups'].append({'id':group['id'],'members':rows})
    for region in settings['density']['regions']:
        o=by_name[region['object']];key=(o.name,resolve_member(o,region['faces'])[0])
        if key in targets:fail('Density regions overlap: '+o.name,'CONFLICT')
        targets[key]=region['target_px_m']
    directions=[]
    for d in settings['directions']:
        o=by_name[d['object']];a,b=d['loops'];m=o.data
        if max(a,b)>=len(m.loops):fail('Direction corner identity changed','CONFLICT')
        if not any(a in p.loop_indices and b in p.loop_indices and (abs(a-b)==1 or {a,b}=={p.loop_start,p.loop_start+p.loop_total-1}) for p in m.polygons):
            fail('Direction loops must be an oriented edge in one face','CONFLICT')
        directions.append(d)
    if settings['mode']=='TRIM_SHEET':
        for a in settings['trim_sheet']['assignments']:
            o=by_name[a['object']]
            resolve_member(o,a['faces'])
    return usage,targets,directions


def evaluate(q,objects,layer,manifest,settings,targets,directions):
    if settings is None:return
    from . import core
    density=settings['density'];deviations=[];rows=[]
    has_targets=bool(targets) or density['default_px_m'] is not None or 'density_px_m' in manifest
    for row in q['density']['islands'] if has_targets else []:
        target=targets.get((row['object'],row['island']),density['default_px_m'])
        if target is None:target=manifest.get('density_px_m')
        actual=row['px_per_m'];deviation=abs(actual/target-1) if actual is not None and target is not None else None
        rows.append({'object':row['object'],'island':row['island'],'target_px_m':target,'actual_px_m':actual,'relative_deviation':deviation})
        deviations.append(deviation)
    if rows:
        complete=all(d is not None and math.isfinite(d) for d in deviations)
        maximum=max(deviations) if complete else None
        q['density']['configured']={'basis':'EXPLICIT_ISLAND_TARGETS','complete':complete,'relative_max_deviation':maximum,
                                   'relative_tolerance':density['relative_tolerance'],'regions':rows,
                                   'precedence':'explicit region, explicit default, original manifest target; missing target is unknown'}
        if not complete and q['status']!='fail':q['status']='unknown'
        elif complete and maximum>density['relative_tolerance']:q['status']='fail'
    by_name={o.name:o for o in objects};violations=[]
    for d in directions:
        uv=core.coordinates(by_name[d['object']].data,layer);a,b=d['loops'];edge=(uv[b].astype(float)-uv[a])*[manifest['width'],manifest['height']]
        angle=math.degrees(math.atan2(edge[1],edge[0]));error=abs((angle-d['angle_degrees']+180)%360-180)
        if not np.isfinite(edge).all() or np.linalg.norm(edge)==0 or error>d['tolerance_degrees']:
            violations.append([d['object'],'direction',d['loops'],error])
    q['direction_constraints']={'status':'fail' if violations else 'pass','violations':violations}
    if violations:
        q['constraints']['violations'].extend(violations);q['constraints']['count']+=len(violations);q['constraints']['status']='fail';q['status']='fail'
    if settings['mode']=='TRIM_SHEET':
        ts=settings['trim_sheet'];orient=ts['orientation']
        w_px=float(manifest['width']);h_px=float(manifest['height'])
        band_dim=h_px if orient=='HORIZONTAL' else w_px
        along_dim=w_px if orient=='HORIZONTAL' else h_px
        band_axis=1 if orient=='HORIZONTAL' else 0
        along_axis=0 if orient=='HORIZONTAL' else 1
        band_by_id={b['id']:b for b in ts['bands']}
        trim_rows=[];trim_violations=[]
        for a in ts['assignments']:
            o=by_name[a['object']];m=o.data;uv=core.coordinates(m,layer)
            b=band_by_id[a['band_id']];r0,r1=float(b['range_uv'][0]),float(b['range_uv'][1])
            pad_px=float(b.get('pad_px',4.0));rep=bool(b.get('repeat_along_band',True))
            loops=[li for fi in a['faces'] for li in m.polygons[fi].loop_indices]
            pts=uv[loops].astype(np.float64)
            b_vals=pts[:,band_axis]*band_dim;a_vals=pts[:,along_axis]*along_dim
            safe_lo=r0*band_dim+pad_px;safe_hi=r1*band_dim-pad_px
            actual_lo=float(b_vals.min());actual_hi=float(b_vals.max())
            along_lo=float(a_vals.min());along_hi=float(a_vals.max())
            ok_band=(safe_hi>=safe_lo) and (actual_lo+0.001>=safe_lo) and (actual_hi-0.001<=safe_hi)
            ok_along=True
            if not rep:
                ok_along=(along_lo+0.001>=pad_px) and (along_hi-0.001<=along_dim-pad_px)
            row={'object':o.name,'face_seed':int(min(a['faces'])),'face_count':len(a['faces']),
                 'band_id':a['band_id'],'band_px_range':[actual_lo,actual_hi],
                 'safe_band_px_range':[safe_lo,safe_hi],'along_px_range':[along_lo,along_hi],
                 'repeat_along_band':rep,'status':'pass' if (ok_band and ok_along) else 'fail'}
            if not ok_band:
                trim_violations.append([o.name,'trim_band_bounds',a['band_id'],[actual_lo,actual_hi],[safe_lo,safe_hi]])
            if not ok_along:
                trim_violations.append([o.name,'trim_non_repeating_bounds',a['band_id'],[along_lo,along_hi],[pad_px,along_dim-pad_px]])
            trim_rows.append(row)
        q['trim_sheet']={'status':'fail' if trim_violations else 'pass','orientation':orient,
                         'band_count':len(ts['bands']),'assignment_count':len(trim_rows),
                         'assignments':trim_rows,'violations':trim_violations[:64]}
        if trim_violations:
            q['constraints']['violations'].extend(trim_violations[:64]);q['constraints']['count']+=len(trim_violations);q['constraints']['status']='fail';q['status']='fail'
    q['usage_policy']={'mode':settings['mode'],'reference':settings['reference'],'reuse_groups':len(settings['reuse_groups']),
                       'overlap_permission':'different explicitly declared islands only; intra-island folds remain invalid',
                       'unique_baking':'requires EXCLUSIVE mode without reuse groups'}


def density_value(q,basis=None):
    configured=q['density'].get('configured')
    if basis=='ISLAND_AREA_REFERENCE':return q['density']['relative_max_deviation'],q['density']['complete']
    if basis=='CONFIGURED_TARGETS' and not configured:return None,False
    if configured:return configured['relative_max_deviation'],configured['complete']
    return q['density']['relative_max_deviation'],q['density']['complete']
