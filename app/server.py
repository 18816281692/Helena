import os,sys,json,ssl,secrets,threading,webbrowser,time,subprocess,base64,ipaddress,socket,csv,sqlite3,hashlib,io,struct
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from http.cookies import SimpleCookie,CookieError
from catalog import Catalog,BASE,GROUPS,require
from projects import handle as research_request
import accounts

def ephemeral_context(ip):
    # Make a fresh certificate with Windows APIs. Do not change the system trust store.
    code=r"""
$ErrorActionPreference='Stop'
$key=[System.Security.Cryptography.ECDsaCng]::new(256)
$req=[System.Security.Cryptography.X509Certificates.CertificateRequest]::new("CN=DrugLab",$key,[System.Security.Cryptography.HashAlgorithmName]::SHA256)
$san=[System.Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
$san.AddIpAddress([Net.IPAddress]::Parse('ADDRESS'))
$req.CertificateExtensions.Add($san.Build())
$cert=$req.CreateSelfSigned([DateTimeOffset]::Now.AddMinutes(-5),[DateTimeOffset]::Now.AddDays(7))
[Convert]::ToBase64String($cert.RawData)
[Convert]::ToBase64String($key.Key.Export([System.Security.Cryptography.CngKeyBlobFormat]::Pkcs8PrivateBlob))
$key.Dispose()
$cert.Dispose()
""".replace('ADDRESS',str(ipaddress.IPv4Address(ip)))
    ps=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    cert,key=subprocess.check_output([str(ps),'-NonInteractive','-NoProfile','-Command',code],timeout=20).decode('ascii').split()
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version=ssl.TLSVersion.TLSv1_2
    p=Path(os.environ.get('TEMP') or os.environ['LOCALAPPDATA'])/('DrugLab-'+secrets.token_hex(12)+'.pem')
    try:
        with p.open('x',encoding='ascii') as f:
            f.write(ssl.DER_cert_to_PEM_cert(base64.b64decode(cert)))
            f.write('-----BEGIN PRIVATE KEY-----\n'+base64.encodebytes(base64.b64decode(key)).decode()+'-----END PRIVATE KEY-----\n')
        ctx.load_cert_chain(p)
    finally:p.unlink(missing_ok=True)
    return ctx,hashlib.sha256(base64.b64decode(cert)).hexdigest().upper()

class Service(ThreadingHTTPServer):
    allow_reuse_address=False
    request_queue_size=8
    def __init__(self,db,ip='127.0.0.1',port=8921,ctx=None):
        self.db=db;self.ctx=ctx;self.local=ip=='127.0.0.1'
        if not self.local:require(ctx is not None,'局域网需要 TLS')
        self.cookie_name='DL54local' if self.local else '__Host-DL54'
        self.slots=threading.BoundedSemaphore(8)
        super().__init__((ip,port),Handler)
        self.host=ip+':'+str(self.server_port)
        self.origin=('http://' if self.local else 'https://')+self.host
    def process_request(self,s,addr):
        s.settimeout(20)
        if not self.slots.acquire(False):
            self.shutdown_request(s);return
        super().process_request(s,addr)
    def process_request_thread(self,s,addr):
        try:
            if self.ctx:s=self.ctx.wrap_socket(s,server_side=True)
            super().process_request_thread(s,addr)
        except OSError:s.close()
        finally:self.slots.release()
    def handle_error(self,*a):pass
class Handler(BaseHTTPRequestHandler):
    server_version='DrugLab/0.6.18'
    def log_message(self,*args):pass
    def sid(self):
        try:return SimpleCookie(self.headers.get('Cookie',''))[self.server.cookie_name].value
        except (CookieError,KeyError,ValueError):return ''
    def respond(self,data,code=200,mime='application/json; charset=utf-8'):
        cookie=data.pop('_cookie',None) if isinstance(data,dict) else None
        if not isinstance(data,bytes):data=json.dumps(data,ensure_ascii=False).encode('utf8')
        self.send_response(code)
        self.send_header('Content-Type',mime)
        self.send_header('Cache-Control','no-store')
        if cookie!=None:
            self.send_header('Set-Cookie',self.server.cookie_name+'='+cookie+'; HttpOnly; Path=/; SameSite=Strict'+('' if self.server.local else '; Secure')+('' if cookie else '; Max-Age=0'))
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def host_ok(self):
        return self.headers.get_all('Host')==[self.server.host]
    def do_GET(self):
        if not self.host_ok():return self.respond({},403)
        if self.path=='/':
            html=(BASE/'center.html').read_text('utf8').replace('<!--RESEARCH-->',(BASE/'desk.html').read_text('utf8'))
            return self.respond(html.encode(),mime='text/html;charset=utf-8')
        if self.path=='/demo':return self.respond(dict(error='请使用研究工作台'),404)
        for g in GROUPS:
            if self.path=='/'+g+'.csv':
                return self.respond(b'\xef\xbb\xbf'+(BASE/'templates'/(g+'.csv')).read_bytes(),mime='text/csv; charset=utf-8')
        self.respond({},404)
    def do_POST(self):
        if not self.host_ok() or self.path!='/api' or self.headers.get('Origin')!=self.server.origin or self.headers.get_content_type()!='application/json':
            return self.respond({},403)
        token=self.headers.get('X-DrugLab','')
        try:
            n=int(self.headers.get('Content-Length','0'))
            require(token or n<=8192,'请求过大')
            require(0<n<=25*1024*1024,'请求超出大小限制')
            data=json.loads(self.rfile.read(n))
            require(type(data)==dict,'无效请求')
            require(isinstance(data.get('op'),str),'请求缺少操作名')
            result=accounts.dispatch(self.server.db,data,self.server.local,self.client_address[0],self.sid(),token)
        except accounts.SignIn:return self.respond(dict(error='请重新登录'),401)
        except (ValueError,csv.Error) as e:return self.respond(dict(error=str(e)[:180]),400)
        except (TypeError,KeyError,OverflowError,RecursionError):return self.respond(dict(error='字段格式不正确'),400)
        except (OSError,sqlite3.Error):return self.respond(dict(error='操作未完成，请检查磁盘空间、权限及数据库完整性。'),500)
        self.respond(result)

def lan_service(db):
    ranges=[ipaddress.ip_network(n) for n in ['10.0.0.0/8','172.16.0.0/12','192.168.0.0/16']]
    choices=sorted({s[4][0] for s in socket.getaddrinfo(socket.gethostname(),None,socket.AF_INET) if any(ipaddress.ip_address(s[4][0]) in n for n in ranges)})
    require(choices,'找不到局域网 IPv4 地址')
    for i,ip in enumerate(choices,1):print(i,ip)
    print('仅用于受信任的专用局域网。首次运行请先通过本机页面创建主管理员。')
    while True:
        sel=input('输入上方网卡序号或对应 IP，直接回车放弃局域网 > ').strip()
        require(sel,'未启用局域网')
        if sel in choices:
            ip=sel;break
        if sel.isdecimal() and len(sel)<6 and 1<=int(sel)<=len(choices):
            ip=choices[int(sel)-1];break
        print('未匹配到上述网卡，请重新输入。')
    ctx,fp=ephemeral_context(ip)
    lan=Service(db,ip,8922,ctx)
    print('笔记本地址',lan.origin,'\n证书 SHA256',fp)
    print('请先核对证书指纹。重启服务会更换证书，需重新登录个人账号。')
    return lan

def main():
    root=BASE.parent
    if '--dev' in sys.argv:root=Path(sys.argv[sys.argv.index('--dev')+1])
    require((root/'database'/'catalog.sqlite3').is_file(),'请先安装，数据库不存在。')
    import ctypes
    ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
    db=Catalog(root)
    local=Service(db)
    accounts.initialize(db)
    import hub60, chemcore67, opentargets612
    hub60.initialize(db)
    chemcore67.initialize(db)
    opentargets612.initialize(db)
    from queue55 import Scheduler
    scheduler=Scheduler(db)
    from updates62 import Center
    db.updater=Center(db)
    import v9link
    db.v9=v9link.Bridge(db)
    if '--lan' in sys.argv:
        try:
            lan=lan_service(db)
            threading.Thread(target=lan.serve_forever,daemon=True).start()
        except Exception as e:print('局域网未启动，仅本机可用。',e)
    scheduler.start()
    db.v9.start()
    db.updater.thread.start()
    print('DrugLab 0.6.18 · 本机管理',local.origin,'\n数据位置',db.file,'\n保持窗口开启。退出请按 Ctrl+C。')
    if '--no-browser' not in sys.argv:webbrowser.open(local.origin)
    try:local.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        if 'lan' in locals():lan.shutdown();lan.server_close()
        print('正在保存任务。已交给 V9 的作业由原服务继续管理。')
        db.v9.stop()
        db.updater.stop()
        scheduler.stop()
        local.server_close()
if __name__=='__main__':main()
