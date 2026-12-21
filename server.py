#!/usr/bin/env python3
"""ZAYNX Store v3 - Postgres si hay DATABASE_URL, si no SQLite local.
Estructura: misma API/front que v2. Tabla posts con uploaded_by + external_url.
Sesiones: en tabla sessions si Postgres; en memoria si no (las sesiones se
pierden al reiniciar en modo SQLite, pero los admins/publicaciones también)."""
import hashlib, hmac, json, os, re, secrets, time, mimetypes, uuid, smtplib, sqlite3
from email.mime.text import MIMEText
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

PORT=int(os.environ.get("PORT","8000")); HOST=os.environ.get("HOST","0.0.0.0")
DATABASE_URL=os.environ.get("DATABASE_URL","")
ROOT=os.path.dirname(os.path.abspath(__file__)); PUBLIC=os.path.join(ROOT,"public")
UP=os.path.join(ROOT,"uploads"); UPF=os.path.join(UP,"files"); UPI=os.path.join(UP,"images")
ADMIN_USER=os.environ.get("ADMIN_USER","admin"); ADMIN_PASS=os.environ.get("ADMIN_PASS","")
MAX_FILE=int(os.environ.get("MAX_FILE_MB","200"))*1024*1024
ALLOWED_EXT=set("apk zip rar pdf txt docx xlsx png jpg jpeg webp exe msi rbxm rbxmx rbxl rbxlx 7z iso bin".split())
IMG_EXT=set("png jpg jpeg webp gif svg ico".split())
DEFAULT_CATS=["Aplicaciones Android","Juegos Android","Juegos de PC","Programas para PC","Roblox Studio","Modelos y recursos 3D","Documentos PDF","Herramientas digitales","Archivos ZIP y RAR","Otros archivos"]

USE_PG = bool(DATABASE_URL)
_pg=None
def clean_db_url(u):
    # Neon URLs sometimes get pasted malformed, e.g. channel_binding=requiredcir41.../zaynx_db
    # Fix: keep only a valid channel_binding value and, if the db name got glued to it, rescue it.
    try:
        from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
        if not u or 'channel_binding=' not in u:
            return u
        valid=('disable','prefer','require')
        m=re.search(r'channel_binding=([^&\s]+)', u)
        if m:
            v=m.group(1)
            good=None; db=None
            for cand in valid:
                if v.startswith(cand):
                    good=cand
                    rest=v[len(cand):]
                    if '/' in rest:
                        db=rest.split('/',1)[1].split('?')[0].split('&')[0]
                    break
            if good:
                u=u[:m.start()]+'channel_binding='+good+u[m.end():]
                # if db was rescued and path is empty/root, set path to /db
                if db:
                    parsed=urlparse(u)
                    if parsed.path in ('','/'):
                        u=urlunparse(parsed._replace(path='/'+db))
        return u
    except Exception:
        return u

def pg_conn():
    global _pg
    if _pg is None:
        import psycopg
        from psycopg.rows import dict_row
        # Neon (y otros Postgres modernos) exigen SSL y traen parametros en la URL
        # como ?sslmode=require&channel_binding=require. psycopg3 los acepta.
        # Si la conexion global murio, se reconecta abajo en DB.__init__.
        _pg=psycopg.connect(clean_db_url(DATABASE_URL), autocommit=True, row_factory=dict_row, connect_timeout=20)
    return _pg

class CursorWrap:
    """Unifica sqlite3.Row / psycopg dict_row a dict."""
    def __init__(self,cur,pg=False):
        self.cur=cur; self.pg=pg
    def _conv(self,r):
        if r is None: return None
        if isinstance(r,dict): return r
        return dict(r)
    def fetchone(self):
        r=self.cur.fetchone()
        return self._conv(r) if r is not None else None
    def fetchall(self):
        return [self._conv(r) for r in self.cur.fetchall()]
    @property
    def lastrowid(self):
        if self.pg:
            try:
                r=self.cur.fetchone()
                return list(r.values())[0] if isinstance(r,dict) else r[0]
            except Exception:
                return None
        return self.cur.lastrowid

class DB:
    def __init__(self):
        global _pg
        self.pg=USE_PG
        if self.pg:
            try:
                self.conn=pg_conn()
                # Si era una conexion vieja/cerrada, psycopg la detecta aqui
                if self.conn.closed:
                    raise Exception("conexion cerrada")
            except Exception:
                _pg=None
                self.conn=pg_conn()
            self.cur=self.conn.cursor()
        else:
            self.conn=sqlite3.connect(os.environ.get("APP_DB","zaynx.db"))
            self.conn.row_factory=sqlite3.Row
            self.cur=self.conn.cursor()
    def q(self,sql,params=()):
        # traduce placeholders ? -> %s en PG
        if self.pg:
            sql=sql.replace('?','%s')
            # ON CONFLICT de sqlite en postgres: el codigo de email_codes usa sintaxis compatible en ambos? PG soporta ON CONFLICT DO UPDATE. OK.
            # INSERT OR IGNORE no existe en PG: el caller maneja duplicados con try
            sql=sql.replace('INSERT OR IGNORE','INSERT')
            return CursorWrap(self.cur,pg=True) if False else self.cur
        return self.cur
    def execute(self,sql,params=()):
        if self.pg:
            sql=sql.replace('?','%s').replace('INSERT OR IGNORE','INSERT')
            self.cur.execute(sql,tuple(params))
            return CursorWrap(self.cur,pg=True)
        self.cur.execute(sql,tuple(params))
        return CursorWrap(self.cur,pg=False)
    def commit(self):
        if not self.pg: self.conn.commit()
    def close(self):
        if not self.pg: self.conn.close()

def db(): return DB()

DDL_PG=[
"""CREATE TABLE IF NOT EXISTS admins(id SERIAL PRIMARY KEY, username TEXT UNIQUE, email TEXT DEFAULT '', pw_hash TEXT, salt TEXT, created_at BIGINT, role TEXT DEFAULT 'admin', perms TEXT DEFAULT '{"publish":1,"edit":1,"delete":1,"cats":1,"invite":1}')""",
"""CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, admin_id INT, created_at BIGINT)""",
"""CREATE TABLE IF NOT EXISTS categories(id SERIAL PRIMARY KEY, name TEXT UNIQUE, slug TEXT UNIQUE, created_at BIGINT)""",
"""CREATE TABLE IF NOT EXISTS posts(id SERIAL PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL, description TEXT DEFAULT '', version TEXT DEFAULT '', size TEXT DEFAULT '', format TEXT DEFAULT '', platform TEXT DEFAULT '', cover TEXT DEFAULT '', file_name TEXT DEFAULT '', file_path TEXT DEFAULT '', file_size BIGINT DEFAULT 0, downloads INT DEFAULT 0, featured INT DEFAULT 0, status TEXT DEFAULT 'published', external_url TEXT DEFAULT '', uploaded_by TEXT DEFAULT '', created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS downloads(id SERIAL PRIMARY KEY, post_id INT, ip TEXT, ua TEXT, created_at BIGINT)""",
"""CREATE TABLE IF NOT EXISTS email_codes(email TEXT PRIMARY KEY, code_hash TEXT, salt TEXT, expires BIGINT, attempts INT DEFAULT 0)""",
"""CREATE TABLE IF NOT EXISTS admin_invites(code_hash TEXT PRIMARY KEY, created_by INT, created_at BIGINT, used INT DEFAULT 0, used_by TEXT DEFAULT '', used_at BIGINT DEFAULT 0)""",
]
DDL_SQLITE=[
"""CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY, username TEXT UNIQUE, email TEXT DEFAULT '', pw_hash TEXT, salt TEXT, created_at INTEGER, role TEXT DEFAULT 'admin', perms TEXT DEFAULT '{"publish":1,"edit":1,"delete":1,"cats":1,"invite":1}')""",
"""CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, admin_id INTEGER, created_at INTEGER)""",
"""CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY, name TEXT UNIQUE, slug TEXT UNIQUE, created_at INTEGER)""",
"""CREATE TABLE IF NOT EXISTS posts(id INTEGER PRIMARY KEY, title TEXT NOT NULL, category TEXT NOT NULL, description TEXT DEFAULT '', version TEXT DEFAULT '', size TEXT DEFAULT '', format TEXT DEFAULT '', platform TEXT DEFAULT '', cover TEXT DEFAULT '', file_name TEXT DEFAULT '', file_path TEXT DEFAULT '', file_size INTEGER DEFAULT 0, downloads INTEGER DEFAULT 0, featured INTEGER DEFAULT 0, status TEXT DEFAULT 'published', external_url TEXT DEFAULT '', uploaded_by TEXT DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)""",
"""CREATE TABLE IF NOT EXISTS downloads(id INTEGER PRIMARY KEY, post_id INTEGER, ip TEXT, ua TEXT, created_at INTEGER)""",
"""CREATE TABLE IF NOT EXISTS email_codes(email TEXT PRIMARY KEY, code_hash TEXT, salt TEXT, expires INTEGER, attempts INTEGER DEFAULT 0)""",
"""CREATE TABLE IF NOT EXISTS admin_invites(code_hash TEXT PRIMARY KEY, created_by INTEGER, created_at INTEGER, used INTEGER DEFAULT 0, used_by TEXT DEFAULT '', used_at INTEGER DEFAULT 0)""",
]

def init():
    os.makedirs(UPF,exist_ok=True); os.makedirs(UPI,exist_ok=True)
    c=db()
    for stmt in (DDL_PG if USE_PG else DDL_SQLITE):
        try: c.execute(stmt)
        except Exception: pass
    # Foto guardada DENTRO de la base: no se pierde al dormir Render
    try:
        if USE_PG:
            c.execute("ALTER TABLE posts ADD COLUMN IF NOT EXISTS cover_data BYTEA")
        else:
            cols=[r['name'] for r in c.execute("PRAGMA table_info(posts)").fetchall()]
            if 'cover_data' not in cols:
                c.execute("ALTER TABLE posts ADD COLUMN cover_data BLOB")
    except Exception: pass
    # Migración v7: rol y permisos en admins, quién usó cada invitación
    try:
        if USE_PG:
            c.execute("ALTER TABLE admins ADD COLUMN IF NOT EXISTS role TEXT DEFAULT 'admin'")
            c.execute("ALTER TABLE admins ADD COLUMN IF NOT EXISTS perms TEXT DEFAULT '{\"publish\":1,\"edit\":1,\"delete\":1,\"cats\":1,\"invite\":1}'")
            c.execute("ALTER TABLE admin_invites ADD COLUMN IF NOT EXISTS used_by TEXT DEFAULT ''")
            c.execute("ALTER TABLE admin_invites ADD COLUMN IF NOT EXISTS used_at BIGINT DEFAULT 0")
        else:
            cols=[r['name'] for r in c.execute("PRAGMA table_info(admins)").fetchall()]
            if 'role' not in cols: c.execute("ALTER TABLE admins ADD COLUMN role TEXT DEFAULT 'admin'")
            if 'perms' not in cols: c.execute("ALTER TABLE admins ADD COLUMN perms TEXT DEFAULT '{\"publish\":1,\"edit\":1,\"delete\":1,\"cats\":1,\"invite\":1}'")
            icols=[r['name'] for r in c.execute("PRAGMA table_info(admin_invites)").fetchall()]
            if 'used_by' not in icols: c.execute("ALTER TABLE admin_invites ADD COLUMN used_by TEXT DEFAULT ''")
            if 'used_at' not in icols: c.execute("ALTER TABLE admin_invites ADD COLUMN used_at INTEGER DEFAULT 0")
        first=c.execute("SELECT id FROM admins ORDER BY created_at ASC, id ASC LIMIT 1").fetchone()
        if first:
            c.execute("UPDATE admins SET role='owner', perms=? WHERE id=?",('{"publish":1,"edit":1,"delete":1,"owndelete":1,"featured":1,"cats":1,"invite":1,"manage":1}',first['id']))
    except Exception: pass
    # Categorías por defecto SOLO si la tabla está vacía (para respetar borrados del usuario en Postgres)
    try:
        _n=c.execute("SELECT COUNT(*) AS n FROM categories").fetchone()['n']
    except Exception:
        _n=0
    if _n==0:
        for name in DEFAULT_CATS:
            slug=re.sub(r'[^a-z0-9]+','-',name.lower()).strip('-')
            try: c.execute("INSERT INTO categories(name,slug,created_at) VALUES(?,?,?)",(name,slug,int(time.time())))
            except Exception: pass
    if ADMIN_PASS:
        try:
            h,salt=hash_pw(ADMIN_PASS)
            c.execute("INSERT INTO admins(username,pw_hash,salt,created_at) VALUES(?,?,?,?)",(ADMIN_USER,h,salt,int(time.time())))
        except Exception: pass
    c.commit(); c.close()

def hash_pw(pw,salt=None):
    salt=salt or secrets.token_hex(16)
    return hashlib.pbkdf2_hmac("sha256",pw.encode(),bytes.fromhex(salt),200000).hex(),salt
def slugify(t): return re.sub(r'[^a-z0-9]+','-',t.lower()).strip('-') or 'cat'
def fmt_size(n):
    n=float(n or 0)
    for u in ['B','KB','MB','GB']:
        if n<1024: return f"{n:.0f} {u}"
        n/=1024
    return f"{n:.1f} GB"
def send_code_email(email, code):
    host=os.environ.get('SMTP_HOST',''); port=int(os.environ.get('SMTP_PORT','587')); user=os.environ.get('SMTP_USER',''); pw=os.environ.get('SMTP_PASS',''); frm=os.environ.get('SMTP_FROM',user)
    if not (host and user and pw): return False
    msg=MIMEText(f'Tu código de registro en ZAYNX Store es: {code}\nVence en 10 minutos. Si no lo pediste, ignora este correo.')
    msg['Subject']='Tu código de ZAYNX Store'; msg['From']=frm; msg['To']=email
    with smtplib.SMTP(host,port,timeout=15) as srv:
        srv.starttls(); srv.login(user,pw); srv.send_message(msg)
    return True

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
        if fn and fn.group(1): files[name]=(fn.group(1),data)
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
    def current_admin(self):
        tok=self.session()
        if not tok: return None
        c=db(); r=c.execute("SELECT a.id,a.username,a.email,a.role,a.perms,a.created_at FROM sessions s JOIN admins a ON a.id=s.admin_id WHERE s.token=?",(tok,)).fetchone(); c.close()
        return r
    def is_admin(self): return self.current_admin() is not None
    def perms_of(self,adm):
        if not adm: return {}
        try: d=json.loads(adm.get('perms') or '{}')
        except Exception: d={}
        if adm.get('role')=='owner':
            return {'publish':1,'edit':1,'delete':1,'owndelete':1,'featured':1,'cats':1,'invite':1,'manage':1}
        return d
    def can(self,adm,key):
        return bool(self.perms_of(adm).get(key))
    def need(self,c,key,adm=None):
        if adm is None: adm=self.current_admin()
        if self.can(adm,key): return True
        c.close(); self.send_json(403,{'error':'Tu cuenta no tiene permiso para esto. Pídele al dueño (primer administrador) que te lo active.'}); return False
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
        except Exception:
            return self.send_json(500,{'error':'Error interno del servidor.'})
    def static(self,path):
        if path in('/','/index.html') or path.startswith('/post/') or path.startswith('/cat/') or path=='/admin' or path=='/search' or path.startswith('/page/'):
            f=os.path.join(PUBLIC,'index.html')
        else:
            f=os.path.normpath(os.path.join(PUBLIC,path.lstrip('/')))
            if not f.startswith(PUBLIC) or not os.path.isfile(f): f=os.path.join(PUBLIC,'index.html')
        data=open(f,'rb').read(); self.send_response(200)
        self.send_header('Content-Type','text/html; charset=utf-8' if f.endswith('.html') else 'application/octet-stream')
        self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def serve_file(self,name):
        cand=os.path.basename(name); f=os.path.join(UPF,cand)
        if not os.path.isfile(f): return self.send_json(404,{'error':'Archivo no encontrado.'})
        size=os.path.getsize(f); self.send_response(200)
        self.send_header('Content-Type','application/octet-stream')
        self.send_header('Content-Disposition',f'attachment; filename="{cand}"')
        self.send_header('Content-Length',str(size)); self.end_headers()
        with open(f,'rb') as fh:
            while True:
                chunk=fh.read(1024*256)
                if not chunk: break
                self.wfile.write(chunk)
    def serve_img(self,name):
        fname=os.path.basename(name)
        try:
            c=db(); r=c.execute("SELECT cover_data FROM posts WHERE cover=?",(fname,)).fetchone(); c.close()
            if r and r.get('cover_data'):
                data=r['cover_data']
                if isinstance(data,memoryview): data=data.tobytes()
                ct=mimetypes.guess_type(fname)[0] or 'image/jpeg'
                self.send_response(200); self.send_header('Content-Type',ct); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data); return
        except Exception: pass
        f=os.path.join(UPI,fname)
        if not os.path.isfile(f): return self.send_json(404,{'error':'Imagen no encontrada.'})
        data=open(f,'rb').read(); ct=mimetypes.guess_type(f)[0] or 'application/octet-stream'
        self.send_response(200); self.send_header('Content-Type',ct); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def api(self,path,qs):
        c=db()
        if self.command=='GET' and path=='/api/posts':
            q=(qs.get('q',[''])[0] or '').strip(); cat=(qs.get('cat',[''])[0] or '').strip(); sort=(qs.get('sort',['recent'])[0] or 'recent')
            rows=c.execute("SELECT * FROM posts WHERE status='published' ORDER BY created_at DESC").fetchall()
            out=[]
            for r in rows:
                d=dict(r); d.pop('cover_data',None)
                if q and q.lower() not in (str(d.get('title',''))+' '+str(d.get('description',''))+' '+str(d.get('category',''))+' '+str(d.get('format',''))+' '+str(d.get('platform',''))).lower(): continue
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
            r=dict(r); r.pop('cover_data',None)
            for _x in rel: _x.pop('cover_data',None)
            c.close(); return self.send_json(200,{'post':r,'related':rel})
        if self.command=='GET' and path=='/api/categories':
            rows=c.execute("SELECT * FROM categories ORDER BY name").fetchall(); c.close()
            return self.send_json(200,{'categories':rows})
        if self.command=='GET' and path=='/api/stats':
            tot=c.execute("SELECT COUNT(*) AS n FROM posts WHERE status='published'").fetchone()['n']
            dl=c.execute("SELECT COALESCE(SUM(downloads),0) AS s FROM posts").fetchone()['s']
            cats=c.execute("SELECT COUNT(*) AS n FROM categories").fetchone()['n']
            top=c.execute("SELECT id,title,downloads FROM posts WHERE status='published' ORDER BY downloads DESC LIMIT 5").fetchall()
            c.close(); return self.send_json(200,{'posts':tot,'downloads':dl,'categories':cats,'top':top})
        if self.command=='POST' and path.startswith('/api/download/'):
            try: pid=int(path.split('/')[-1])
            except: return self.send_json(400,{'error':'ID inválido.'})
            r=c.execute("SELECT * FROM posts WHERE id=? AND status='published'",(pid,)).fetchone()
            if not r: c.close(); return self.send_json(404,{'error':'Este archivo aún no tiene descarga.'})
            ext=(r.get('external_url') or '').strip()
            if not ext and not r.get('file_path'): c.close(); return self.send_json(404,{'error':'Este archivo aún no tiene descarga.'})
            if ext:
                # Enlace externo (MediaFire): NO contar al hacer clic.
                # Solo contar cuando el usuario confirma que sí descargó (botón "Ya lo descargué").
                tok=secrets.token_urlsafe(24)
                c.execute("INSERT INTO downloads(post_id,ip,ua,created_at) VALUES(?,?,?,?)",(pid,self.client_address[0],(self.headers.get('User-Agent') or '')[:200],int(time.time())))
                c.commit(); c.close()
                return self.send_json(200,{'url':ext,'external':True,'confirm_token':tok,'post_id':pid})
            # Archivo servido por nosotros: contar al entregar el archivo (descarga real)
            c.execute("UPDATE posts SET downloads=downloads+1 WHERE id=?",(pid,))
            c.execute("INSERT INTO downloads(post_id,ip,ua,created_at) VALUES(?,?,?,?)",(pid,self.client_address[0],(self.headers.get('User-Agent') or '')[:200],int(time.time())))
            c.commit(); c.close()
            return self.send_json(200,{'url':'/files/'+os.path.basename(r['file_path'])})
        if self.command=='POST' and path.startswith('/api/download-confirm/'):
            try: pid=int(path.split('/')[-1])
            except: return self.send_json(400,{'error':'ID inválido.'})
            r=c.execute("SELECT * FROM posts WHERE id=? AND status='published'",(pid,)).fetchone()
            if not r: c.close(); return self.send_json(404,{'error':'Publicación no encontrada.'})
            c.execute("UPDATE posts SET downloads=downloads+1 WHERE id=?",(pid,))
            c.execute("INSERT INTO downloads(post_id,ip,ua,created_at) VALUES(?,?,?,?)",(pid,self.client_address[0],(self.headers.get('User-Agent') or '')[:200],int(time.time())))
            c.commit(); c.close()
            return self.send_json(200,{'ok':True,'downloads':r.get('downloads',0)+1})
        if self.command=='POST' and path=='/api/send-code':
            d=self.body_json(); email=(d.get('email') or '').strip().lower()
            if '@' not in email or len(email)>160: c.close(); return self.send_json(400,{'error':'Escribe un correo válido.'})
            if c.execute("SELECT 1 AS x FROM admins WHERE email=?",(email,)).fetchone():
                c.close(); return self.send_json(409,{'error':'Ese correo ya tiene cuenta de administrador. Inicia sesión.'})
            code=f"{secrets.randbelow(1000000):06d}"; ch,cs=hash_pw(code)
            if USE_PG:
                c.execute("INSERT INTO email_codes(email,code_hash,salt,expires,attempts) VALUES(?,?,?,?,0) ON CONFLICT(email) DO UPDATE SET code_hash=EXCLUDED.code_hash,salt=EXCLUDED.salt,expires=EXCLUDED.expires,attempts=0",(email,ch,cs,int(time.time())+600))
            else:
                c.execute("INSERT INTO email_codes(email,code_hash,salt,expires,attempts) VALUES(?,?,?,?,0) ON CONFLICT(email) DO UPDATE SET code_hash=excluded.code_hash,salt=excluded.salt,expires=excluded.expires,attempts=0",(email,ch,cs,int(time.time())+600))
            c.commit(); c.close()
            if not send_code_email(email,code):
                return self.send_json(503,{'error':'El envío de correo no está configurado en el servidor (SMTP). Configura SMTP_HOST/SMTP_USER/SMTP_PASS o usa un código de invitación creado por un administrador.'})
            return self.send_json(200,{'ok':True,'email':email})
        if self.command=='POST' and path=='/api/setup':
            first=c.execute("SELECT COUNT(*) AS n FROM admins").fetchone()['n']==0
            d=self.body_json(); u=(d.get('username') or '').strip(); pw=d.get('password') or ''
            email=(d.get('email') or '').strip().lower(); code=(d.get('code') or '').strip(); invite=(d.get('invite') or '').strip()
            if len(u)<3 or len(pw)<8: c.close(); return self.send_json(400,{'error':'Usuario mínimo 3 y contraseña mínimo 8 caracteres.'})
            if c.execute("SELECT 1 AS x FROM admins WHERE username=?",(u,)).fetchone():
                c.close(); return self.send_json(409,{'error':'Ese usuario ya existe.'})
            if not first:
                ok=False
                if email and code:
                    r=c.execute("SELECT * FROM email_codes WHERE email=?",(email,)).fetchone()
                    if r and r['expires']>int(time.time()) and r['attempts']<5:
                        ch,_=hash_pw(code, r['salt'])
                        if hmac.compare_digest(ch, r['code_hash']):
                            ok=True; c.execute("DELETE FROM email_codes WHERE email=?",(email,))
                        else:
                            c.execute("UPDATE email_codes SET attempts=attempts+1 WHERE email=?",(email,)); c.commit()
                    if not ok: c.close(); return self.send_json(401,{'error':'Código de correo inválido o vencido. Pide uno nuevo.'})
                elif invite:
                    ih=hashlib.sha256(invite.encode()).hexdigest()
                    r=c.execute("SELECT * FROM admin_invites WHERE code_hash=? AND used=0",(ih,)).fetchone()
                    if not r: c.close(); return self.send_json(401,{'error':'Código de invitación inválido o ya usado.'})
                    c.execute("UPDATE admin_invites SET used=1, used_by=?, used_at=? WHERE code_hash=?",(u,int(time.time()),ih)); ok=True
                else:
                    c.close(); return self.send_json(400,{'error':'Para crear otro administrador necesitas un código por correo o un código de invitación.'})
                if email and c.execute("SELECT 1 AS x FROM admins WHERE email=?",(email,)).fetchone():
                    c.close(); return self.send_json(409,{'error':'Ese correo ya tiene cuenta.'})
            h,salt=hash_pw(pw)
            rol='owner' if first else 'admin'
            prms='{"publish":1,"edit":1,"delete":1,"owndelete":1,"featured":1,"cats":1,"invite":1,"manage":1}' if first else '{"publish":1,"edit":1,"delete":0,"owndelete":1,"featured":0,"cats":0,"invite":0}'
            c.execute("INSERT INTO admins(username,pw_hash,salt,email,created_at,role,perms) VALUES(?,?,?,?,?,?,?)",(u,h,salt,email,int(time.time()),rol,prms)); c.commit(); c.close()
            return self.send_json(201,{'ok':True})
        if self.command=='POST' and path=='/api/login':
            d=self.body_json(); u=(d.get('username') or d.get('email') or '').strip(); pw=d.get('password') or ''
            r=c.execute("SELECT * FROM admins WHERE username=? OR email=?",(u,u.lower())).fetchone()
            if not r: c.close(); return self.send_json(401,{'error':'Usuario o contraseña incorrectos.'})
            h,_=hash_pw(pw,r['salt'])
            if not hmac.compare_digest(h,r['pw_hash']): c.close(); return self.send_json(401,{'error':'Usuario o contraseña incorrectos.'})
            tok=secrets.token_urlsafe(32); c.execute("INSERT INTO sessions(token,admin_id,created_at) VALUES(?,?,?)",(tok,r['id'],int(time.time()))); c.commit(); c.close()
            return self.send_json(200,{'ok':True,'username':r['username']},self.admin_cookie(tok))
        if self.command=='POST' and path=='/api/logout':
            tok=self.session()
            if tok: c.execute("DELETE FROM sessions WHERE token=?",(tok,)); c.commit()
            c.close(); return self.send_json(200,{'ok':True},"zaynx_admin=; HttpOnly; Path=/; SameSite=Lax; Max-Age=0")
        if self.command=='GET' and path=='/api/me':
            adm=self.current_admin(); c.close()
            return self.send_json(200 if adm else 401,{'admin':bool(adm),'username':(adm or {}).get('username',''),'email':(adm or {}).get('email',''),'role':(adm or {}).get('role',''),'perms':self.perms_of(adm)})
        if not self.is_admin():
            c.close(); return self.send_json(401,{'error':'Solo el administrador puede hacer esto. Inicia sesión en /admin.'})
        _adm=self.current_admin()
        if self.command=='GET' and path=='/api/admin/posts':
            rows=c.execute("SELECT * FROM posts ORDER BY created_at DESC").fetchall()
            for _x in rows: _x.pop('cover_data',None)
            c.close(); return self.send_json(200,{'posts':rows})
        if self.command=='POST' and path=='/api/admin/posts':
            if not self.need(c,'publish',_adm): return
            n=int(self.headers.get('Content-Length') or 0)
            if n>MAX_FILE+5*1024*1024: self.rfile.read(n); c.close(); return self.send_json(413,{'error':'Archivo demasiado grande.'})
            body=self.rfile.read(n) if n else b''
            try: fields,files=parse_multipart(body,self.headers.get('Content-Type'))
            except Exception: c.close(); return self.send_json(400,{'error':'Formulario inválido.'})
            title=(fields.get('title') or '').strip()
            if len(title)<3: c.close(); return self.send_json(400,{'error':'El título es obligatorio.'})
            ext_url=(fields.get('external_url') or '').strip()
            if ext_url and not ext_url.startswith(('http://','https://')): c.close(); return self.send_json(400,{'error':'El enlace externo debe empezar con http:// o https://.'})
            now=int(time.time()); cover=''; fname=''; fpath=''; fsize=0; cover_bytes=None
            if 'cover' in files:
                fn,data=files['cover']; ext=fn.rsplit('.',1)[-1].lower() if '.' in fn else ''
                if ext in IMG_EXT and len(data)<=10*1024*1024:
                    cover=f"{uuid.uuid4().hex[:12]}.{ext}"; open(os.path.join(UPI,cover),'wb').write(data); cover_bytes=data
            if 'file' in files:
                fn,data=files['file']; ext=fn.rsplit('.',1)[-1].lower() if '.' in fn else ''
                if ext not in ALLOWED_EXT: c.close(); return self.send_json(400,{'error':f'Extensión no permitida: .{ext}'})
                if len(data)>MAX_FILE: c.close(); return self.send_json(413,{'error':'Archivo demasiado grande.'})
                fname=re.sub(r'[^A-Za-z0-9._-]','_',fn)[:120]
                stored=f"{uuid.uuid4().hex[:8]}-{fname}"
                open(os.path.join(UPF,stored),'wb').write(data); fpath=stored; fsize=len(data)
            adm=self.current_admin() or {}
            extra=" RETURNING id" if USE_PG else ""
            cur=c.execute(f"""INSERT INTO posts(title,category,description,version,size,format,platform,cover,file_name,file_path,file_size,featured,status,external_url,uploaded_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?){extra}""",
                (title,(fields.get('category') or 'Otros archivos').strip(),(fields.get('description') or '')[:4000],
                 (fields.get('version') or '')[:60],(fields.get('size') or fmt_size(fsize))[:60],(fields.get('format') or (fname.rsplit('.',1)[-1].upper() if '.' in fname else ''))[:40],
                 (fields.get('platform') or '')[:80],cover,fname,fpath,fsize,1 if self.can(_adm,'featured') and fields.get('featured')=='1' else 0,
                 'draft' if fields.get('status')=='draft' else 'published',ext_url,(adm.get('username') or ''),now,now))
            newid=cur.lastrowid if USE_PG else cur.cur.lastrowid
            if cover_bytes and newid:
                try: c.execute("UPDATE posts SET cover_data=? WHERE id=?",(cover_bytes,newid))
                except Exception: pass
            c.commit(); c.close()
            return self.send_json(201,{'id':newid})
        if self.command in ('PUT','POST') and path.startswith('/api/admin/posts/'):
            if not self.need(c,'edit',_adm): return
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
            if 'featured' in fields: vals['featured']=1 if self.can(_adm,'featured') and fields['featured']=='1' else 0
            if 'cover' in files:
                fn,data=files['cover']; ext=fn.rsplit('.',1)[-1].lower() if '.' in fn else ''
                if ext in IMG_EXT and len(data)<=10*1024*1024:
                    cover=f"{uuid.uuid4().hex[:12]}.{ext}"
                    try: open(os.path.join(UPI,cover),'wb').write(data)
                    except Exception: pass
                    vals['cover']=cover; vals['cover_data']=data
            if 'file' in files:
                fn,data=files['file']; ext=fn.rsplit('.',1)[-1].lower() if '.' in fn else ''
                if ext not in ALLOWED_EXT: c.close(); return self.send_json(400,{'error':f'Extensión no permitida: .{ext}'})
                if len(data)>MAX_FILE: c.close(); return self.send_json(413,{'error':'Archivo demasiado grande.'})
                fname=re.sub(r'[^A-Za-z0-9._-]','_',fn)[:120]
                stored=f"{uuid.uuid4().hex[:8]}-{fname}"; open(os.path.join(UPF,stored),'wb').write(data)
                vals['file_name']=fname; vals['file_path']=stored; vals['file_size']=len(data)
                if not vals.get('size'): vals['size']=fmt_size(len(data))
            if vals:
                sets=', '.join(f"{k}=?" for k in vals)
                try:
                    c.execute(f"UPDATE posts SET {sets}, updated_at=? WHERE id=?", list(vals.values())+[int(time.time()),pid])
                except Exception:
                    # Si falló por la foto (BYTEA), guardar todo lo demás sin cover_data
                    vals.pop('cover_data',None)
                    sets=', '.join(f"{k}=?" for k in vals)
                    c.execute(f"UPDATE posts SET {sets}, updated_at=? WHERE id=?", list(vals.values())+[int(time.time()),pid])
            c.commit(); c.close(); return self.send_json(200,{'ok':True})
        if self.command=='DELETE' and path.startswith('/api/admin/posts/'):
            if not self.can(_adm,'delete'):
                try: _pid=int(path.split('/')[-1])
                except: _pid=None
                _row=c.execute("SELECT uploaded_by FROM posts WHERE id=?",(_pid,)).fetchone() if _pid else None
                if not (self.can(_adm,'owndelete') and _row and _row.get('uploaded_by')==(_adm or {}).get('username')):
                    if not self.need(c,'delete',_adm): return
            try: pid=int(path.split('/')[-1])
            except: return self.send_json(400,{'error':'ID inválido.'})
            r=c.execute("SELECT file_path,cover FROM posts WHERE id=?",(pid,)).fetchone()
            if r:
                for pth,dd in [(r.get('file_path'),UPF),(r.get('cover'),UPI)]:
                    if pth:
                        try: os.remove(os.path.join(dd,os.path.basename(pth)))
                        except Exception: pass
            c.execute("DELETE FROM downloads WHERE post_id=?",(pid,)); c.execute("DELETE FROM posts WHERE id=?",(pid,)); c.commit(); c.close()
            return self.send_json(200,{'ok':True})
        if self.command=='POST' and path=='/api/admin/invite':
            if not self.need(c,'invite',_adm): return
            adm=self.current_admin() or {}
            code='ZX-'+secrets.token_hex(4).upper()
            ih=hashlib.sha256(code.encode()).hexdigest()
            c.execute("INSERT INTO admin_invites(code_hash,created_by,created_at) VALUES(?,?,?)",(ih,adm.get('id',0),int(time.time()))); c.commit(); c.close()
            return self.send_json(201,{'code':code})
        if self.command=='POST' and path=='/api/admin/categories':
            if not self.need(c,'cats',_adm): return
            d=self.body_json(); name=(d.get('name') or '').strip()
            if len(name)<2: c.close(); return self.send_json(400,{'error':'Nombre demasiado corto.'})
            slug=slugify(name)
            try:
                c.execute("INSERT INTO categories(name,slug,created_at) VALUES(?,?,?)",(name,slug,int(time.time()))); c.commit()
            except Exception:
                c.close(); return self.send_json(409,{'error':'Esa categoría ya existe.'})
            c.close(); return self.send_json(201,{'ok':True})
        if self.command=='DELETE' and path.startswith('/api/admin/categories/'):
            if not self.need(c,'cats',_adm): return
            try: cid=int(path.split('/')[-1])
            except: return self.send_json(400,{'error':'ID inválido.'})
            c.execute("DELETE FROM categories WHERE id=?",(cid,)); c.commit(); c.close()
            return self.send_json(200,{'ok':True})
        if self.command=='GET' and path=='/api/admin/admins':
            if not self.need(c,'manage',_adm): return
            rows=c.execute("SELECT id,username,email,role,perms,created_at FROM admins ORDER BY created_at ASC").fetchall()
            out=[]
            for r in rows:
                d=dict(r)
                try: d['perms']=json.loads(d.get('perms') or '{}')
                except Exception: d['perms']={}
                if d.get('role')=='owner': d['perms']={'publish':1,'edit':1,'delete':1,'owndelete':1,'featured':1,'cats':1,'invite':1,'manage':1}
                d['posts']=c.execute("SELECT COUNT(*) AS n FROM posts WHERE uploaded_by=?",(d['username'],)).fetchone()['n']
                out.append(d)
            c.close(); return self.send_json(200,{'admins':out})
        if self.command=='PUT' and path.startswith('/api/admin/admins/'):
            if not self.need(c,'manage',_adm): return
            try: aid=int(path.split('/')[-1])
            except: c.close(); return self.send_json(400,{'error':'ID inválido.'})
            target=c.execute("SELECT * FROM admins WHERE id=?",(aid,)).fetchone()
            if not target: c.close(); return self.send_json(404,{'error':'Administrador no encontrado.'})
            if target.get('role')=='owner': c.close(); return self.send_json(400,{'error':'La cuenta del dueño no se puede modificar.'})
            d=self.body_json(); newp=d.get('perms') or {}
            clean={k:(1 if newp.get(k) else 0) for k in ['publish','edit','delete','cats','invite']}
            c.execute("UPDATE admins SET perms=? WHERE id=?",(json.dumps(clean),aid)); c.commit(); c.close()
            return self.send_json(200,{'ok':True})
        if self.command=='DELETE' and path.startswith('/api/admin/admins/'):
            if not self.need(c,'manage',_adm): return
            try: aid=int(path.split('/')[-1])
            except: c.close(); return self.send_json(400,{'error':'ID inválido.'})
            target=c.execute("SELECT * FROM admins WHERE id=?",(aid,)).fetchone()
            if not target: c.close(); return self.send_json(404,{'error':'Administrador no encontrado.'})
            if target.get('role')=='owner': c.close(); return self.send_json(400,{'error':'No puedes borrar la cuenta del dueño.'})
            c.execute("DELETE FROM sessions WHERE admin_id=?",(aid,))
            c.execute("DELETE FROM admins WHERE id=?",(aid,)); c.commit(); c.close()
            return self.send_json(200,{'ok':True})
        c.close(); return self.send_json(404,{'error':'Ruta no encontrada.'})

if __name__=='__main__':
    init(); print(f"ZAYNX en http://{HOST}:{PORT} ({'Postgres' if USE_PG else 'SQLite'})"); ThreadingHTTPServer((HOST,PORT),H).serve_forever()
