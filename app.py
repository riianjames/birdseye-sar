import os, json, uuid, time, re, base64, hmac, threading, subprocess, io, math
from pathlib import Path
from flask import Flask, request, jsonify, send_from_directory, abort
from PIL import Image, ImageDraw, ImageOps
import requests
from dotenv import load_dotenv
load_dotenv()
ROOT=Path(__file__).resolve().parent
DATA=Path(os.getenv('DATA_DIR',str(ROOT/'data'))).resolve(); DATA.mkdir(parents=True,exist_ok=True)
app=Flask(__name__,static_folder=None); app.config['MAX_CONTENT_LENGTH']=17*1024*1024
LOCK=threading.RLock(); wake=threading.Event(); started=False
BASE='https://api.twelvelabs.io/v1.3'
QUERIES={'Human presence':'A person, hiker, human figure, standing, sitting or lying in wilderness viewed from aerial drone','Clothing and gear':'Unusual clothing, backpack, hiking gear or human-made equipment on ground','Distress signals':'Person waving, SOS markings, distress signal or bright signal panel','Reflective material':'Reflective emergency blanket, metallic material or unusual bright object','Shelter':'Tent, tarp, bivouac or makeshift shelter','Disturbed terrain':'Unusual disturbed vegetation or evidence of human activity'}
SCHEMA={'type':'object','properties':{'regions':{'type':'array','items':{'type':'object','properties':{'id':{'type':'string'},'verdict':{'type':'string'},'description':{'type':'string'}},'required':['id','verdict','description']}}},'required':['regions']}
def ident(): return uuid.uuid4().hex
def folder(i):
    if not re.fullmatch('[a-f0-9]{32}',i): abort(404)
    return DATA/i
def read(i):
    p=folder(i)/'mission.json'
    if not p.exists(): abort(404)
    return json.loads(p.read_text())
def save(m):
    p=folder(m['id'])/'mission.json'; tmp=p.with_suffix('.tmp'); tmp.write_text(json.dumps(m)); tmp.replace(p)
def modify(i,fn):
    with LOCK:
        m=read(i); result=fn(m); save(m); return result
def flight(m,f):
    return next((x for x in m['flights'] if x['id']==f),None) or abort(404)
def find(m,k):
    return next((x for f in m['flights'] for x in f['findings'] if x['id']==k),None) or abort(404)
def live(): return bool(os.getenv('TWELVELABS_API_KEY') and os.getenv('BIRDSEYE_ACCESS_CODE'))
@app.before_request
def auth():
    code=os.getenv('BIRDSEYE_ACCESS_CODE')
    if code:
        a=request.authorization
        if not a or not hmac.compare_digest(a.password or '',code):
            return 'Authorized training users only',401,{'WWW-Authenticate':'Basic realm="Birdseye SAR"'}
    elif request.path.startswith('/api/') and request.path!='/api/config':
        return jsonify(error='Configure BIRDSEYE_ACCESS_CODE before enabling mission storage.'),403
    if request.method not in ('GET','HEAD','OPTIONS') and request.headers.get('Sec-Fetch-Site')=='cross-site': abort(403)
@app.errorhandler(ValueError)
def bad(e): return jsonify(error=str(e)),400
@app.get('/')
def home(): return send_from_directory(ROOT,'index.html')
@app.get('/api/config')
def config(): return jsonify(live=live(),protected=bool(os.getenv('BIRDSEYE_ACCESS_CODE')),caltopo=all(os.getenv(k) for k in ('CALTOPO_CREDENTIAL_ID','CALTOPO_CREDENTIAL_SECRET','CALTOPO_MAP_ID')))
@app.get('/api/missions')
def missions():
    with LOCK: return jsonify([{'id':m['id'],'name':m['name']} for p in DATA.glob('*/mission.json') if (m:=json.loads(p.read_text()))])
@app.post('/api/missions')
def create():
    b=request.get_json(); name=str(b.get('name','')).strip()[:120]
    if not name: raise ValueError('Enter mission name')
    i=ident(); folder(i).mkdir(); m={'id':i,'name':name,'subject':str(b.get('subject',''))[:1000],'profile':b.get('profile','rapid') if b.get('profile') in ('rapid','standard') else 'rapid','flights':[]}; save(m); return jsonify(m)
@app.get('/api/missions/<i>')
def mission(i):
    with LOCK: return jsonify(read(i))
def tl_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',value): raise ValueError('Invalid TwelveLabs identifier')
    return value
def library_page(path):
    page=max(1,int(request.args.get('page',1)))
    data=api('GET',path,params={'page':page,'page_limit':50})
    return data.get('data',[]),data.get('page_info',{})
@app.get('/api/library/indexes')
def library_indexes():
    rows,info=library_page('/indexes')
    return jsonify(items=[{'id':x['_id'],'name':x.get('index_name',x['_id'])} for x in rows if any('marengo' in m.get('model_name','') and 'visual' in m.get('model_options',[]) for m in x.get('models',[]))],page_info=info)
@app.get('/api/library/indexes/<idx>/videos')
def library_videos(idx):
    rows,info=library_page('/indexes/'+tl_id(idx)+'/indexed-assets')
    return jsonify(items=[{'id':x['_id'],'name':x.get('system_metadata',{}).get('filename',x['_id']),'duration':x.get('system_metadata',{}).get('duration')} for x in rows if x.get('status')=='ready'],page_info=info)
def reuse_metadata(idx,vid):
    idx,vid=tl_id(idx),tl_id(vid)
    x=api('GET','/indexes/'+idx+'/indexed-assets/'+vid)
    if x.get('_id')!=vid or x.get('status')!='ready': raise ValueError('Selected indexed video is not ready')
    meta=x.get('system_metadata') or {}
    if not meta.get('duration'): raise ValueError('Indexed video duration unavailable; cannot verify local source')
    return {'index':idx,'indexed':vid,'asset':x.get('asset_id'),'reuse_indexed':True,'indexed_filename':meta.get('filename'),'indexed_duration':float(meta['duration'])}
@app.post('/api/missions/<i>/flights')
def register(i):
    if not live(): raise ValueError('Configure TwelveLabs API key and access code first.')
    b=request.get_json(); name=str(b.get('name','')); size=int(b.get('size',0)); ext=Path(name).suffix.lower()
    photo=ext in ('.jpg','.jpeg','.png')
    if ext not in ('.mp4','.mov','.jpg','.jpeg','.png') or not 0<size<=(40*1024**2 if photo else 10*1024**3): raise ValueError('JPEG/PNG max 40 MiB; MP4/MOV max 10 GiB.')
    if photo and b.get('reuse'): raise ValueError('Indexed video reuse is not available for photos')
    reuse=reuse_metadata(b.get('index'),b.get('indexed')) if b.get('reuse') is True else {}
    f=ident(); path=folder(i)/f; path.mkdir(); row={'id':f,'name':name[:255],'drone':str(b.get('drone','Aircraft'))[:80],'size':size,'received':0,'status':'Uploading','findings':[],'track':[],'ext':ext,'error':''}
    row.update(reuse,kind='photo' if photo else 'video')
    modify(i,lambda m:m['flights'].append(row)); return jsonify(row)
@app.put('/api/missions/<i>/flights/<f>/chunk')
def chunk(i,f):
    data=request.get_data(); off=int(request.args.get('offset','-1'))
    with LOCK:
        m=read(i); r=flight(m,f); p=folder(i)/f/('source'+r['ext']); actual=p.stat().st_size if p.exists() else 0
        if r['status']!='Uploading': raise ValueError('Upload is not open')
        if off!=actual or not data or actual+len(data)>r['size']: return jsonify(error='Offset mismatch',received=actual),409
        with p.open('ab') as out: out.write(data)
        r['received']=actual+len(data); save(m); return jsonify(received=r['received'])
def srt(text):
    pts=[]
    for block in re.split(r'\n\s*\n',text.replace('\r','')):
        t=re.search(r'(\d+):(\d+):(\d+)[,.](\d+)\s*-->',block); lat=re.search(r'latitude\s*[:=]\s*(-?\d+(?:\.\d+)?)',block,re.I); lon=re.search(r'longitude\s*[:=]\s*(-?\d+(?:\.\d+)?)',block,re.I)
        if t and lat and lon:
            h,m,s,ms=t.groups(); a,b=float(lat[1]),float(lon[1]); sec=int(h)*3600+int(m)*60+int(s)+float('0.'+ms)
            if -90<=a<=90 and -180<=b<=180: pts.append([sec,a,b])
    return sorted(pts)
def gps(track,t):
    if not track:return None
    p=min(track,key=lambda p:abs(p[0]-t))
    return {'lat':p[1],'lon':p[2],'delta_seconds':round(abs(p[0]-t),3),'source':'Aircraft SRT GPS'} if abs(p[0]-t)<=2 else None
@app.post('/api/missions/<i>/flights/<f>/finish')
def finish(i,f):
    b=request.get_json() or {}; track=srt(str(b.get('srt',''))[:4000000])
    def fn(m):
        r=flight(m,f); p=folder(i)/f/('source'+r['ext'])
        if r['status']!='Uploading' or not p.exists() or p.stat().st_size!=r['size']: raise ValueError('Upload incomplete')
        if r.get('reuse_indexed'):
            try:
                probe=subprocess.check_output(['ffprobe','-v','error','-show_entries','format=duration','-of','default=noprint_wrappers=1:nokey=1',str(p)],timeout=30)
                duration=float(probe)
            except Exception: raise ValueError('Unable to verify local video duration')
            if not math.isfinite(duration) or abs(duration-r['indexed_duration'])>max(0.5, duration*0.001): raise ValueError('Local video duration differs from selected indexed footage. Do not use a different recording.')
        if r.get('kind')=='photo':
            with Image.open(p) as im:
                if im.format not in ('JPEG','PNG') or im.width*im.height>50_000_000: raise ValueError('Expected JPEG/PNG up to 50 megapixels')
                g,capture=photo_metadata(im)
            with Image.open(p) as check: check.verify()
            r.update(photo_gps=g,capture_time=capture)
        r.update(status='Queued',track=track)
    modify(i,fn); start_worker(); wake.set(); return jsonify(ok=True,points=len(track))
def api(method,path,**kw):
    r=requests.request(method,BASE+path,headers={'x-api-key':os.environ['TWELVELABS_API_KEY'].strip()},timeout=(15,300),**kw)
    if not r.ok: raise ValueError(f'TwelveLabs HTTP {r.status_code}: {r.text[:300]}')
    return r.json()
def poll(path,ready='ready',limit=1800):
    end=time.monotonic()+limit
    while time.monotonic()<end:
        r=api('GET',path); status=r.get('status')
        if status==ready:return r
        if status in ('failed','error','canceled','cancelled','expired'): raise ValueError('TwelveLabs processing '+status)
        time.sleep(5)
    raise ValueError('TwelveLabs processing timed out; inspect dashboard before retrying.')
def upload_asset(p,update):
    size=p.stat().st_size
    if size<=200_000_000:
        with p.open('rb') as f: return api('POST','/assets',data={'method':'direct'},files={'file':(p.name,f,'video/mp4' if p.suffix=='.mp4' else 'video/quicktime')})['_id']
    u=api('POST','/assets/multipart-uploads',json={'filename':p.name,'type':'video','total_size':size}); path='/assets/multipart-uploads/'+u['upload_id']; urls={v['chunk_index']:v['url'] for v in u['upload_urls']}; batch=[]
    with p.open('rb') as f:
        for n in range(1,u['total_chunks']+1):
            if n not in urls: urls.update({v['chunk_index']:v['url'] for v in api('POST',path+'/presigned-urls',json={'start':n,'count':min(50,u['total_chunks']-n+1)})['upload_urls']})
            chunk=f.read(u['chunk_size']); r=requests.put(urls[n],data=chunk,headers=u.get('upload_headers') or {},timeout=(15,300)); r.raise_for_status(); etag=r.headers.get('ETag')
            if not etag: raise ValueError('Missing multipart ETag')
            batch.append({'chunk_index':n,'proof':etag.strip('"'),'proof_type':'etag','chunk_size':len(chunk)})
            if len(batch)>=10 or n==u['total_chunks']: api('POST',path,json={'completed_chunks':batch}); batch=[]; update('Uploading to TwelveLabs',cloud_progress=round(n/u['total_chunks']*100))
    poll(path,'completed'); return u['asset_id']
def jpeg(im):
    b=io.BytesIO(); im.save(b,format='JPEG',quality=90);return b.getvalue()
def frame(p,t):
    r=subprocess.run(['ffmpeg','-v','error','-ss',str(t),'-i',str(p),'-frames:v','1','-f','image2pipe','-vcodec','png','-'],capture_output=True,timeout=90,check=True)
    return Image.open(io.BytesIO(r.stdout)).convert('RGB')
def tiles(im,n,area=None):
    x,y,X,Y=area or (0,0,*im.size); w=(X-x)/n; h=(Y-y)/n; out=[]
    for j in range(n):
        for k in range(n):
            box=(max(x,int(x+(k-.12)*w)),max(y,int(y+(j-.12)*h)),min(X,math.ceil(x+(k+1.12)*w)),min(Y,math.ceil(y+(j+1.12)*h)))
            crop=im.crop(box); crop.thumbnail((1400,1400)); out.append((box,crop))
    return out
def analyze_regions(regions,target,photo=False):
    payload=[{'name':f'R{k}','base64_string':base64.b64encode(jpeg(c)).decode()} for k,(_,c) in enumerate(regions)]
    prompt='Independently inspect each aerial image for visible evidence of '+json.dumps(target)+'. Return exact region id and verdict candidate, uncertain, or no_visible_match, with brief observed evidence. Do not invent objects or coordinates. Images: '+', '.join(x['name']+' = <@'+x['name']+'>' for x in payload)
    schema=SCHEMA
    if photo:
        schema=json.loads(json.dumps(SCHEMA)); item=schema['properties']['regions']['items']; item['properties']['tags']={'type':'array','items':{'type':'string','enum':list(QUERIES)+['Reported subject']}}; item['required'].append('tags')
        prompt+=' For each region include tags from these exact category names when supported by visible evidence: '+json.dumps(list(QUERIES)+(['Reported subject'] if 'Reported subject:' in target else []))+'. Use an empty tags array if no category fits.'
    task=api('POST','/analyze/tasks',json={'model_name':'pegasus1.6','image':payload,'prompt':prompt,'temperature':0.1,'max_tokens':4096,'response_format':{'type':'json_schema','json_schema':schema}})['task_id']; raw=poll('/analyze/tasks/'+task,limit=600)['result']['data']; rows=(json.loads(raw) if isinstance(raw,str) else raw)['regions']; expected={x['name'] for x in payload}
    if len(rows)!=len(expected) or {x['id'] for x in rows}!=expected or any(x['verdict'] not in ('candidate','uncertain','no_visible_match') for x in rows): raise ValueError('Incomplete or invalid Pegasus region results')
    return [(regions[int(x['id'][1:])][0],x) for x in rows if x['verdict']!='no_visible_match']
def localize(p,t,target,n,out):
    return localize_image(frame(p,t),t,target,n,out)
def localize_image(im,t,target,n,out,photo=False):
    hits=analyze_regions(tiles(im,n),target,photo); refined=[]
    for box,row in hits[:2]:
        sub=analyze_regions(tiles(im,2,box),target,photo); refined.extend(sub or [(box,row)])
    hits=refined+hits[2:]; results=[]
    for box,row in hits[:8]:
        x,y,X,Y=box; k=ident(); a=im.copy(); a.thumbnail((1600,1600)); sx=a.width/im.width; sy=a.height/im.height; cx=(x+X)/2*sx; cy=(y+Y)/2*sy; rad=math.hypot((X-x)*sx,(Y-y)*sy)/2; ImageDraw.Draw(a).ellipse((cx-rad,cy-rad,cx+rad,cy+rad),outline='#ff3434',width=5); a.save(out/(k+'.jpg'),quality=90); c=im.crop(box); c.thumbnail((1200,1200)); c.save(out/(k+'-crop.jpg'),quality=90); results.append({'image':k+'.jpg','crop':k+'-crop.jpg','description':row['description'],'verdict':row['verdict'],'time':t,'tags':[v for v in row.get('tags',[]) if v in QUERIES or v=='Reported subject']})
    return results

def photo_metadata(im):
    ex=im.getexif(); capture=None; g=None
    try:
        details=ex.get_ifd(34665); capture=str(details.get(36867) or ex.get(306) or '')[:80] or None
    except Exception: pass
    try:
        d=ex.get_ifd(34853)
        def coord(v,ref,positive,negative):
            ref=ref.decode() if isinstance(ref,bytes) else str(ref)
            if ref not in (positive,negative) or len(v)!=3: raise ValueError('Invalid GPS')
            a,b,c=map(float,v)
            if not all(math.isfinite(x) for x in (a,b,c)) or a<0 or not 0<=b<60 or not 0<=c<60: raise ValueError('Invalid GPS')
            return (a+b/60+c/3600)*(-1 if ref==negative else 1)
        lat=coord(d[2],d[1],'N','S'); lon=coord(d[4],d[3],'E','W')
        if -90<=lat<=90 and -180<=lon<=180 and (lat!=0 or lon!=0): g={'lat':lat,'lon':lon,'source':'Aircraft photo EXIF GPS'}
    except Exception: pass
    return g,capture

def process_photo(i,f,m,r,p,update):
    update('Localizing photo')
    target='; '.join(k+': '+v for k,v in QUERIES.items())
    if m['subject']: target+='; Reported subject: '+m['subject']
    with Image.open(p) as src:
        im=ImageOps.exif_transpose(src).convert('RGB')
    n=2 if m['profile']=='rapid' else 4
    stills=localize_image(im,0,target,n,p.parent,True)
    findings=[]
    if stills:
        tags=sorted({tag for a in stills for tag in a.get('tags',[]) if tag!='Reported subject' or m['subject']}) or ['Potential visual clue']
        findings=[{'id':ident(),'start':0,'end':0,'tags':tags,'rank':999,'review':'Unreviewed','notes':'','localization':'Localized','stills':stills,'flight':f,'gps':r.get('photo_gps')}]
    update('Complete',findings=findings,error='',photo_result='Candidate regions reported' if stills else 'No visible region reported — not clearance')

def merge(hits):
    out=[]
    for h in sorted(hits,key=lambda h:h['start']):
        if out and h['start']<=out[-1]['end'] and max(h['end'],out[-1]['end'])-out[-1]['start']<=45:
            r=out[-1];r['end']=max(r['end'],h['end']);r['tags']=sorted(set(r['tags']+h['tags']));r['rank']=min(r['rank'],h['rank'])
        else:out.append(h)
    return out

def process(i,f):
    def update(status,**kw):modify(i,lambda m:flight(m,f).update(status=status,**kw))
    m=read(i); r=flight(m,f); p=folder(i)/f/('source'+r['ext']); out=p.parent
    try:
        if r.get('kind')=='photo':
            process_photo(i,f,m,r,p,update); return
        if r.get('reuse_indexed'):
            update('Reusing indexed footage'); index=r['index']; indexed=r['indexed']
            reuse_metadata(index,indexed)
        else:
            if not r.get('asset'):
                update('Uploading to TwelveLabs'); asset=upload_asset(p,update); update('Asset processing',asset=asset)
            else: asset=r['asset']
            poll('/assets/'+asset)
            index=r.get('index')
            if not index:index=api('POST','/indexes',json={'index_name':'birdseye-'+f[:16],'models':[{'model_name':'marengo3.0','model_options':['visual']}]})['_id'];update('Indexing',index=index)
            indexed=r.get('indexed')
            if not indexed:indexed=api('POST','/indexes/'+index+'/indexed-assets',json={'asset_id':asset})['_id'];update('Indexing',indexed=indexed)
            poll('/indexes/'+index+'/indexed-assets/'+indexed)
        if not r.get('searched'):
            update('Visual search'); queries=dict(QUERIES)
            if m['subject']:queries['Reported subject']=m['subject']
            hits=[]
            for tag,q in queries.items():
                data=api('POST','/search',files={k:(None,str(v)) for k,v in {'index_id':index,'query_text':q,'search_options':'visual','group_by':'clip','page_limit':10,'filter':json.dumps({'id':[indexed]})}.items()})
                for h in data.get('data',[]):
                    if h.get('video_id')!=indexed: raise ValueError('Search returned a result outside the selected indexed video; stopped to prevent incorrect annotation')
                    hits.append({'id':ident(),'start':float(h['start']),'end':float(h['end']),'tags':[tag],'rank':h.get('rank') or 999,'review':'Unreviewed','notes':'','localization':'Pending','stills':[],'flight':f})
            findings=merge(hits); update('Localizing',findings=findings,searched=True)
        findings=flight(read(i),f)['findings']; n=2 if m['profile']=='rapid' else 4
        for x in findings:
            if x['localization']!='Pending':continue
            t=(x['start']+x['end'])/2
            def store(**kw):modify(i,lambda m:find(m,x['id']).update(**kw))
            store(gps=gps(r['track'],t)); update('Localizing',current=x['id'])
            try:
                stills=localize(p,t,', '.join(x['tags'])+(' / '+m['subject'] if m['subject'] else ''),n,out);store(stills=stills,localization='Localized' if stills else 'No visible region reported')
            except Exception as e:store(localization='Incomplete',localization_error=str(e)[:400]);raise
        update('Complete',current=None,error='')
    except Exception as e:update('Needs attention',error=str(e)[:500])
def worker():
    while True:
        target=None
        with LOCK:
            for p in DATA.glob('*/mission.json'):
                m=json.loads(p.read_text()); f=next((f for f in m['flights'] if f['status']=='Queued'),None)
                if f:target=(m['id'],f['id']);break
        if target:process(*target)
        else:wake.wait(5);wake.clear()
def start_worker():
    global started
    with LOCK:
        if started:return
        # Interrupted work is not automatically resubmitted: may have incurred charges.
        for p in DATA.glob('*/mission.json'):
            m=json.loads(p.read_text()); changed=False
            for f in m['flights']:
                if f['status'] not in ('Uploading','Queued','Complete','Needs attention'):
                    f.update(status='Needs attention',error='Interrupted. Resume explicitly; already submitted operations may have incurred charges.');changed=True
            if changed:save(m)
        started=True;threading.Thread(target=worker,daemon=True).start()
@app.post('/api/missions/<i>/flights/<f>/retry')
def retry(i,f):
    def fn(m):
        r=flight(m,f)
        if r['status']!='Needs attention':raise ValueError('Only interrupted/failed flights can be resumed')
        for x in r['findings']:
            if x['localization']=='Incomplete':x['localization']='Pending'
        r.update(status='Queued',error='')
    modify(i,fn);start_worker();wake.set();return jsonify(ok=True)
@app.get('/media/<i>/<f>/<name>')
def media(i,f,name):
    if not os.getenv('BIRDSEYE_ACCESS_CODE'):abort(403)
    r=flight(read(i),f)
    if name!='source'+r['ext'] and not re.fullmatch(r'[a-f0-9]{32}(-crop)?\.jpg',name):abort(404)
    return send_from_directory(folder(i)/f,name,conditional=True)
@app.post('/api/missions/<i>/findings/<k>/review')
def review(i,k):
    b=request.get_json(); status=b.get('review')
    if status not in ('Unreviewed','Possible clue','Priority clue','Dismissed'):raise ValueError('Invalid status')
    def fn(m):
        x=find(m,k)
        if x.get('published') or x.get('publish_pending'):raise ValueError('Published or pending finding is locked; manage the marker in CalTopo')
        x.update(review=status,notes=str(b.get('notes',''))[:2000])
    modify(i,fn);return jsonify(ok=True)
def feature(m,x):
    g=x.get('gps'); f=flight(m,x['flight'])
    if not g or x['review'] not in ('Possible clue','Priority clue'):raise ValueError('Reviewed clue with matched aircraft GPS required')
    return {'type':'Feature','id':None,'geometry':{'type':'Point','coordinates':[g['lon'],g['lat']]},'properties':{'title':'Birdseye '+x['id'][:8]+' — '+x['review'],'description':f"{m['name']} | {f['drone']} | {f['name']} | "+(str(f.get('capture_time') or 'Photo capture time unavailable') if f.get('kind')=='photo' else f"{x['start']:.1f}–{x['end']:.1f}s")+f" | aircraft GPS, NOT subject coordinates | {', '.join(x['tags'])} | {x['notes']}",'marker-size':'1','marker-symbol':'point','marker-color':'FF0000' if x['review']=='Priority clue' else 'FFA500','folderId':None}}
@app.get('/api/missions/<i>/geojson')
def export(i):
    m=read(i);features=[]
    for f in m['flights']:
        if len(f['track'])>1:features.append({'type':'Feature','geometry':{'type':'LineString','coordinates':[[p[2],p[1]] for p in f['track']]},'properties':{'title':f['drone']+' aircraft track','description':'Aircraft track, not verified visual coverage'}})
        for x in f['findings']:
            if x.get('gps') and x['review'] in ('Possible clue','Priority clue'):features.append(feature(m,x))
    return jsonify(type='FeatureCollection',features=features)
@app.post('/api/missions/<i>/findings/<k>/publish')
def publish(i,k):
    cid,secret,mapid=(os.getenv(n) for n in ('CALTOPO_CREDENTIAL_ID','CALTOPO_CREDENTIAL_SECRET','CALTOPO_MAP_ID'))
    if not all((cid,secret,mapid)) or not re.fullmatch('[A-Za-z0-9]+',mapid):raise ValueError('Configure CalTopo team credentials and map ID')
    with LOCK:
        m=read(i);x=find(m,k)
        if x.get('published') or x.get('publish_pending'):raise ValueError('Already published or pending verification; check CalTopo before retrying')
        payload=json.dumps(feature(m,x)); x['publish_pending']=True;save(m)
    path=f'/api/v1/map/{mapid}/Marker';expires=int(time.time()*1000)+120000;sig=base64.b64encode(hmac.new(base64.b64decode(secret),f'POST {path}\n{expires}\n{payload}'.encode(),'sha256').digest()).decode()
    try:
        resp=requests.post('https://caltopo.com'+path,data={'id':cid,'expires':expires,'signature':sig,'json':payload},timeout=30);resp.raise_for_status(); result=resp.json().get('result')
        if not result:raise ValueError('No marker confirmation')
        modify(i,lambda m:find(m,k).update(published=True,publish_pending=False,caltopo_result=result));return jsonify(ok=True)
    except Exception:raise ValueError('Publication outcome uncertain. Check the CalTopo map before attempting another marker; pending lock retained.')
if __name__=='__main__':
    if live():start_worker()
    app.run(host='0.0.0.0',port=int(os.getenv('PORT','8000')),threaded=True)
