#!/usr/bin/env python3
"""ZAYNX Downloads - biblioteca digital con panel admin (stdlib only)."""
import hashlib, hmac, json, os, re, secrets, sqlite3, time, mimetypes, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

DB=os.environ.get("APP_DB","zaynx.db")
PORT=int(os.environ.get("PORT","8000")); HOST=os.environ.get("HOST","0.0.0.0")
ROOT=os.path.dirname(os.path.abspath(__file__)); PUBLIC=os.path.join(ROOT,"public")
UP=os.path.join(ROOT,"uploads"); UPF=os.path.join(UP,"files"); UPI=os.path.join(UP,"images")
ADMIN_USER=os.environ.get("ADMIN_USER","admin")
ADMIN_PASS=os.environ.get("ADMIN_PASS","")  # si vacio, se crea via /api/setup solo si no hay admin
MAX_FILE=int(os.environ.get("MAX_FILE_MB","200"))*1024*1024
ALLOWED_EXT=set("apk zip rar pdf txt docx xlsx png jpg jpeg webp exe msi rbxm rbxmx rbxl rbxlx 7z iso bin".split())
IMG_EXT=set("png jpg jpeg webp gif svg ico".split())
DEFAULT_CATS=["Aplicaciones Android","Juegos Android","Juegos de PC","Programas para PC","Roblox Studio","Modelos y recursos 3D","Documentos PDF","Herramientas digitales","Archivos ZIP y RAR","Otros archivos"]
SEED=[
 ("ZAYNX Helper (demo)","Herramientas digitales","Utilidad de demostración de la plataforma ZAYNX. Puedes reemplazarla por tu propio archivo.","1.0","—","demo",1),
 ("Guía de inicio ZAYNX","Documentos PDF","Documento de bienvenida con instrucciones para usar la plataforma.","1.0","—","",0),
]

def db():
    c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; c.execute("PRAGMA foreign_keys=ON"); return c
def init():
    os.makedirs(UPF,exist_ok=True); os.makedirs(UPI,exist_ok=True)
    c=db(); c.executescript("""
    CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY, username TEXT UNIQUE, pw_hash TEXT, salt TEXT, created_at INTEGER);
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, admin_id INTEGER, created_at INTEGER);
    CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY, name TEXT UNIQUE, slug TEXT UNIQUE, created_at INTEGER);
    CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL, description TEXT DEFAULT '',
      version TEXT DEFAULT '', size TEXT DEFAULT '', format TEXT DEFAULT '', platform TEXT DEFAULT '',
      cover TEXT DEFAULT '', file_name TEXT DEFAULT '', file_path TEXT DEFAULT '', file_size INTEGER DEFAULT 0,
      downloads INTEGER DEFAULT 0, featured INTEGER DEFAULT 0, status TEXT DEFAULT 'published',
      created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS downloads(id INTEGER PRIMARY KEY, post_id INTEGER, ip TEXT, ua TEXT, created_at INTEGER);
    """)
    try: c.execute("ALTER TABLE posts ADD COLUMN external_url TEXT DEFAULT ''")
    except Exception: pass
    for name in DEFAULT_CATS:
        slug=re.sub(r'[^a-z0-9]+','-',name.lower()).strip('-')
        c.execute("INSERT OR IGNORE INTO categories(name,slug,created_at) VALUES(?,?,?)",(name,slug,int(time.time())))
    if ADMIN_PASS:
        h,salt=hash_pw(ADMIN_PASS)
        c.execute("INSERT OR IGNORE INTO admins(username,pw_hash,salt,created_at) VALUES(?,?,?,?)",(ADMIN_USER,h,salt,int(time.time())))
    c.commit(); c.close()

def hash_pw(pw,salt=None):
    salt=salt or secrets.token_hex(16)
    return hashlib.pbkdf2_hmac("sha256",pw.encode(),bytes.fromhex(salt),200000).hex(),salt
def slugify(t): return re.sub(r'[^a-z0-9]+','-',t.lower()).strip('-') or 'cat'
def fmt_size(n):
    for u in ['B','KB','MB','GB']:
        if n<1024: return f"{n:.0f} {u}" if u=='B' else f"{n:.0f} {u}"
        n/=1024
    return f"{n:.1f} GB"

def parse_multipart(body, ctype):
    m=re.search(r'boundary=(.+)$',ctype or '')
    if not m: raise ValueError('no boundary')
    b=m.group(1).strip().strip('"').encode()
    parts=body.split(b'--'+b)
    fields={}; files={}
    for part in parts:
        if b'Content-Disposition' not in part: continue
        head,_,data=part.partition(b'\r\n\r\n')
        if not data: continue
        if data.endswith(b'\r\n'): data=data[:-2]
        disp=head.decode('utf-8','ignore')
        mm=re.search(r'name="([^"]+)"',disp); fn=re.search(r'filename="([^"]*)"',disp)
        if not mm: continue
        name=mm.group(1)
        if fn and fn.group(1):
            files[name]=(fn.group(1),data)
        else:
            try: fields[name]=data.decode('utf-8')
            except: fields[name]=data.decode('utf-8','ignore')
    return fields,files

class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def send_json(self,code,obj,cookie=None):
        b=json.dumps(obj,ensure_ascii=False).encode(); self.send_response(code)
        self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(b)))
        if cookie is not None: self.send_header('Set-Cookie',cookie)
        self.end_headers(); self.wfile.write(b)
    def session(self):
        for p in (self.headers.get('Cookie') or '').split(';'):
            p=p.strip()
            if p.startswith('zaynx_admin='): return p.split('=',1)[1]
        return None
    def is_admin(self):
        tok=self.session()
        if not tok: return False
        c=db(); r=c.execute("SELECT 1 FROM sessions WHERE token=?",(tok,)).fetchone(); c.close(); return bool(r)
    def admin_cookie(self,tok): return f"zaynx_admin={tok}; HttpOnly; Path=/; SameSite=Lax; Max-Age=604800"
    def body_json(self):
        n=int(self.headers.get('Content-Length') or 0)
        if n>2_000_000: raise ValueError()
        raw=self.rfile.read(n) if n else b'{}'
        return json.loads(raw.decode() or '{}')
    def do_GET(self): self.route()
    def do_POST(self): self.route()
    def do_DELETE(self): self.route()
    def do_PUT(self): self.route()
    def route(self):
        u=urlparse(self.path); path=unquote(u.path); qs=parse_qs(u.query)
        try:
            if path.startswith('/api/'): return self.api(path,qs)
            if path.startswith('/files/'): return self.serve_file(path[7:])
            if path.startswith('/img/'): return self.serve_img(path[5:])
            return self.static(path)
        except Exception as e:
            return self.send_json(500,{'error':'Error interno del servidor.'})
    def static(self,path):
        if path in('/','/index.html') or path.startswith('/post/') or path.startswith('/cat/') or path=='/admin' or path=='/search' or path=='/page':
            f=os.path.join(PUBLIC,'index.html')
        else:
            f=os.path.normpath(os.path.join(PUBLIC,path.lstrip('/')))
            if not f.startswith(PUBLIC) or not os.path.isfile(f): f=os.path.join(PUBLIC,'index.html')
        data=open(f,'rb').read(); self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8' if f.endswith('.html') else 'application/octet-stream')
        self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def serve_file(self,name):
        # name puede ser <id>/<archivo> o solo archivo; buscar en UPF
        cand=os.path.basename(name)
        f=os.path.join(UPF,cand)
        if not os.path.isfile(f): return self.send_json(404,{'error':'Archivo no encontrado.'})
        size=os.path.getsize(f)
        self.send_response(200)
        self.send_header('Content-Type','application/octet-stream')
        self.send_header('Content-Disposition',f'attachment; filename="{cand}"')
        self.send_header('Content-Length',str(size)); self.end_headers()
        with open(f,'rb') as fh:
            while True:
                chunk=fh.read(1024*256)
                if not chunk: break
                self.wfile.write(chunk)
    def serve_img(self,name):
        f=os.path.join(UPI,os.path.basename(name))
        if not os.path.isfile(f): return self.send_json(404,{'error':'Imagen no encontrada.'})
        data=open(f,'rb').read(); ct=mimetypes.guess_type(f)[0] or 'application/octet-stream'
        self.send_response(200); self.send_header('Content-Type',ct); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def api(self,path,qs):
        c=db()
        # --- public ---
        if self.command=='GET' and path=='/api/posts':
            q=(qs.get('q',[''])[0] or '').strip(); cat=(qs.get('cat',[''])[0] or '').strip(); sort=(qs.get('sort',['recent'])[0] or 'recent')
            rows=c.execute("SELECT * FROM posts WHERE status='published' ORDER BY created_at DESC").fetchall()
            out=[]
            for r in rows:
                d=dict(r)
                if q and q.lower() not in (d['title']+' '+d['description']+' '+d['category']+' '+d['format']+' '+d['platform']).lower(): continue
                if cat and d['category']!=cat: continue
                out.append(d)
            if sort=='downloads': out.sort(key=lambda x:-x['downloads'])
            elif sort=='alpha': out.sort(key=lambda x:x['title'].lower())
            c.close(); return self.send_json(200,{'posts':out})
        if self.command=='GET' and path.startswith('/api/posts/'):
            try: pid=int(path.split('/')[-1])
            except: return self.send_json(400,{'error':'ID inválido.'})
            r=c.execute("SELECT * FROM posts WHERE id=? AND status='published'",(pid,)).fetchone()
            if not r: c.close(); return self.send_json(404,{'error':'Publicación no encontrada.'})
            rel=c.execute("SELECT * FROM posts WHERE status='published' AND category=? AND id!=? ORDER BY downloads DESC LIMIT 4",(r['category'],pid)).fetchall()
            c.close(); return self.send_json(200,{'post':dict(r),'related':[dict(x) for x in rel]})
        if self.command=='GET' and path=='/api/categories':
            rows=c.execute("SELECT * FROM categories ORDER BY name").fetchall(); c.close()
            return self.send_json(200,{'categories':[dict(r) for r in rows]})
        if self.command=='GET' and path=='/api/stats':
            tot=c.execute("SELECT COUNT(*) n FROM posts WHERE status='published'").fetchone()['n']
            dl=c.execute("SELECT COALESCE(SUM(downloads),0) s FROM posts").fetchone()['s']
            cats=c.execute("SELECT COUNT(*) n FROM categories").fetchone()['n']
            top=c.execute("SELECT id,title,downloads FROM posts WHERE status='published' ORDER BY downloads DESC LIMIT 5").fetchall()
            c.close(); return self.send_json(200,{'posts':tot,'downloads':dl,'categories':cats,'top':[dict(x) for x in top]})
        if self.command=='POST' and path.startswith('/api/download/'):
            try: pid=int(path.split('/')[-1])
            except: return self.send_json(400,{'error':'ID inválido.'})
            r=c.execute("SELECT * FROM posts WHERE id=? AND status='published'",(pid,)).fetchone()
            if not r: c.close(); return self.send_json(404,{'error':'Este archivo aún no tiene descarga.'})
            ext=(r['external_url'] or '').strip() if 'external_url' in r.keys() else ''
            if not ext and not r['file_path']: c.close(); return self.send_json(404,{'error':'Este archivo aún no tiene descarga.'})
            c.execute("UPDATE posts SET downloads=downloads+1 WHERE id=?",(pid,))
            c.execute("INSERT INTO downloads(post_id,ip,ua,created_at) VALUES(?,?,?,?)",(pid,self.client_address[0],(self.headers.get('User-Agent') or '')[:200],int(time.time())))
            c.commit(); c.close()
            if ext: return self.send_json(200,{'url':ext,'external':True})
            return self.send_json(200,{'url':'/files/'+os.path.basename(r['file_path'])})
        # --- setup / login ---
        if self.command=='POST' and path=='/api/setup':
            if c.execute("SELECT COUNT(*) n FROM admins").fetchone()['n']>0:
                c.close(); return self.send_json(409,{'error':'El administrador ya existe. Inicia sesión.'})
            d=self.body_json(); u=(d.get('username') or '').strip(); pw=d.get('password') or ''
            if len(u)<3 or len(pw)<8: c.close(); return self.send_json(400,{'error':'Usuario mínimo 3 y contraseña mínimo 8 caracteres.'})
            h,salt=hash_pw(pw); c.execute("INSERT INTO admins(username,pw_hash,salt,created_at) VALUES(?,?,?,?)",(u,h,salt,int(time.time()))); c.commit(); c.close()
            return self.send_json(201,{'ok':True})
        if self.command=='POST' and path=='/api/login':
            d=self.body_json(); u=(d.get('username') or '').strip(); pw=d.get('password') or ''
            r=c.execute("SELECT * FROM admins WHERE username=?",(u,)).fetchone()
            if not r: c.close(); return self.send_json(401,{'error':'Usuario o contraseña incorrectos.'})
            h,_=hash_pw(pw,r['salt'])
            if not hmac.compare_digest(h,r['pw_hash']): c.close(); return self.send_json(401,{'error':'Usuario o contraseña incorrectos.'})
            tok=secrets.token_urlsafe(32); c.execute("INSERT INTO sessions(token,admin_id,created_at) VALUES(?,?,?)",(tok,r['id'],int(time.time()))); c.commit(); c.close()
            return self.send_json(200,{'ok':True,'username':u},self.admin_cookie(tok))
        if self.command=='POST' and path=='/api/logout':
            tok=self.session()
            if tok: c.execute("DELETE FROM sessions WHERE token=?",(tok,)); c.commit()
            c.close(); return self.send_json(200,{'ok':True},"zaynx_admin=; HttpOnly; Path=/; SameSite=Lax; Max-Age=0")
        if self.command=='GET' and path=='/api/me':
            c.close(); return self.send_json(200 if self.is_admin() else 401,{'admin':self.is_admin()})
        # --- admin only below ---
        if not self.is_admin():
            c.close(); return self.send_json(401,{'error':'Solo el administrador puede hacer esto. Inicia sesión en /admin.'})
        if self.command=='GET' and path=='/api/admin/posts':
            rows=c.execute("SELECT * FROM posts ORDER BY created_at DESC").fetchall(); c.close()
            return self.send_json(200,{'posts':[dict(r) for r in rows]})
        if self.command=='POST' and path=='/api/admin/posts':
            n=int(self.headers.get('Content-Length') or 0)
            if n>MAX_FILE+5*1024*1024: self.rfile.read(n); c.close(); return self.send_json(413,{'error':'Archivo demasiado grande.'})
            body=self.rfile.read(n) if n else b''
            try: fields,files=parse_multipart(body,self.headers.get('Content-Type'))
            except Exception: c.close(); return self.send_json(400,{'error':'Formulario inválido.'})
            title=(fields.get('title') or '').strip()
            if len(title)<3: c.close(); return self.send_json(400,{'error':'El título es obligatorio.'})
            now=int(time.time()); cover=''; fname=''; fpath=''; fsize=0
            if 'cover' in files:
                fn,data=files['cover']; ext=fn.rsplit('.',1)[-1].lower() if '.' in fn else ''
                if ext in IMG_EXT and len(data)<=10*1024*1024:
                    cover=f"{uuid.uuid4().hex[:12]}.{ext}"
                    open(os.path.join(UPI,cover),'wb').write(data)
            if 'file' in files:
                fn,data=files['file']; ext=fn.rsplit('.',1)[-1].lower() if '.' in fn else ''
                if ext not in ALLOWED_EXT: c.close(); return self.send_json(400,{'error':f'Extensión no permitida: .{ext}'})
                if len(data)>MAX_FILE: c.close(); return self.send_json(413,{'error':'Archivo demasiado grande.'})
                fname=re.sub(r'[^A-Za-z0-9._-]','_',fn)[:120]
                stored=f"{uuid.uuid4().hex[:8]}-{fname}"
                open(os.path.join(UPF,stored),'wb').write(data)
                fpath=stored; fsize=len(data)
            ext_url=(fields.get('external_url') or '').strip()
            if ext_url and not ext_url.startswith(('http://','https://')): c.close(); return self.send_json(400,{'error':'El enlace externo debe empezar con http:// o https://.'})
            cur=c.execute("""INSERT INTO posts(title,category,description,version,size,format,platform,cover,file_name,file_path,file_size,featured,status,external_url,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (title,(fields.get('category') or 'Otros archivos').strip(),(fields.get('description') or '')[:4000],
                 (fields.get('version') or '')[:60],(fields.get('size') or fmt_size(fsize))[:60],(fields.get('format') or (fname.rsplit('.',1)[-1].upper() if '.' in fname else ''))[:40],
                 (fields.get('platform') or '')[:80],cover,fname,fpath,fsize,1 if fields.get('featured')=='1' else 0,
                 'draft' if fields.get('status')=='draft' else 'published',ext_url,now,now))
            c.commit(); pid=cur.lastrowid; c.close()
            return self.send_json(201,{'id':pid})
        if self.command in ('PUT','POST') and path.startswith('/api/admin/posts/'):
            try: pid=int(path.split('/')[-1])
            except: return self.send_json(400,{'error':'ID inválido.'})
            n=int(self.headers.get('Content-Length') or 0)
            if n>MAX_FILE+5*1024*1024: self.rfile.read(n); c.close(); return self.send_json(413,{'error':'Archivo demasiado grande.'})
            body=self.rfile.read(n) if n else b''
            try: fields,files=parse_multipart(body,self.headers.get('Content-Type'))
            except Exception: c.close(); return self.send_json(400,{'error':'Formulario inválido.'})
            r=c.execute("SELECT * FROM posts WHERE id=?",(pid,)).fetchone()
            if not r: c.close(); return self.send_json(404,{'error':'No encontrada.'})
            vals={}
            for k in ['title','category','description','version','size','format','platform','status','external_url']:
                if k in fields: vals[k]=fields[k]
            if 'featured' in fields: vals['featured']=1 if fields['featured']=='1' else 0
            if 'cover' in files:
                fn,data=files['cover']; ext=fn.rsplit('.',1)[-1].lower() if '.' in fn else ''
                if ext in IMG_EXT and len(data)<=10*1024*1024:
                    cover=f"{uuid.uuid4().hex[:12]}.{ext}"; open(os.path.join(UPI,cover),'wb').write(data); vals['cover']=cover
            if 'file' in files:
                fn,data=files['file']; ext=fn.rsplit('.',1)[-1].lower() if '.' in fn else ''
                if ext not in ALLOWED_EXT: c.close(); return self.send_json(400,{'error':f'Extensión no permitida: .{ext}'})
                if len(data)>MAX_FILE: c.close(); return self.send_json(413,{'error':'Archivo demasiado grande.'})
                fname=re.sub(r'[^A-Za-z0-9._-]','_',fn)[:120]
                stored=f"{uuid.uuid4().hex[:8]}-{fname}"
                open(os.path.join(UPF,stored),'wb').write(data)
                vals['file_name']=fname; vals['file_path']=stored; vals['file_size']=len(data)
                if not vals.get('size'): vals['size']=fmt_size(len(data))
            if vals:
                sets=', '.join(f"{k}=?" for k in vals)
                c.execute(f"UPDATE posts SET {sets}, updated_at=? WHERE id=?", list(vals.values())+[int(time.time()),pid])
            c.commit(); c.close(); return self.send_json(200,{'ok':True})
        if self.command=='DELETE' and path.startswith('/api/admin/posts/'):
            try: pid=int(path.split('/')[-1])
            except: return self.send_json(400,{'error':'ID inválido.'})
            r=c.execute("SELECT file_path,cover FROM posts WHERE id=?",(pid,)).fetchone()
            if r:
                for pth,dd in [(r['file_path'],UPF),(r['cover'],UPI)]:
                    if pth:
                        try: os.remove(os.path.join(dd,os.path.basename(pth)))
                        except Exception: pass
            c.execute("DELETE FROM downloads WHERE post_id=?",(pid,)); c.execute("DELETE FROM posts WHERE id=?",(pid,)); c.commit(); c.close()
            return self.send_json(200,{'ok':True})
        if self.command=='POST' and path=='/api/admin/categories':
            d=self.body_json(); name=(d.get('name') or '').strip()
            if len(name)<2: c.close(); return self.send_json(400,{'error':'Nombre demasiado corto.'})
            slug=slugify(name)
            try: c.execute("INSERT INTO categories(name,slug,created_at) VALUES(?,?,?)",(name,slug,int(time.time()))); c.commit()
            except sqlite3.IntegrityError: c.close(); return self.send_json(409,{'error':'Esa categoría ya existe.'})
            c.close(); return self.send_json(201,{'ok':True})
        if self.command=='DELETE' and path.startswith('/api/admin/categories/'):
            try: cid=int(path.split('/')[-1])
            except: return self.send_json(400,{'error':'ID inválido.'})
            c.execute("DELETE FROM categories WHERE id=?",(cid,)); c.commit(); c.close()
            return self.send_json(200,{'ok':True})
        c.close(); return self.send_json(404,{'error':'Ruta no encontrada.'})

if __name__=='__main__':
    init(); print(f"ZAYNX en http://{HOST}:{PORT}"); ThreadingHTTPServer((HOST,PORT),H).serve_forever()
