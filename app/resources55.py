"""Read-only Windows resource checks. Never starts a WSL distribution or changes other processes."""
import ctypes as ct
import math,os,shutil,subprocess,time
from pathlib import Path
from catalog import stamp
import admet_ref
MB=1024**2
GB=1024**3
def cpu_times():
    vals=[ct.c_ulonglong() for _ in range(3)]
    if not ct.windll.kernel32.GetSystemTimes(*(ct.byref(a) for a in vals)):raise OSError()
    idle,kernel,user=(a.value for a in vals)
    return idle,kernel+user
def cpu():
    i,t=cpu_times()
    time.sleep(.55)
    j,u=cpu_times()
    if u<=t or j<i or j-i>u-t:raise ValueError()
    return round(100*(1-(j-i)/(u-t)),1)
def memory():
    class State(ct.Structure):
        _fields_=[('size',ct.c_uint32),('load',ct.c_uint32)]+[(f'n{i}',ct.c_uint64) for i in range(7)]
    s=State();s.size=ct.sizeof(s)
    if not ct.windll.kernel32.GlobalMemoryStatusEx(ct.byref(s)) or not s.n0:raise OSError()
    return s.n1/GB,s.n0/GB
def gpu():
    win=Path(os.environ['SystemRoot'])
    paths=(win/'System32'/'nvidia-smi.exe',Path(os.environ['ProgramFiles'])/'NVIDIA Corporation/NVSMI/nvidia-smi.exe')
    tool=next((p for p in paths if p.is_file()),None)
    if not tool:return None,None,None
    args=[str(tool),'--query-gpu=utilization.gpu,memory.used,memory.total','--format=csv,noheader,nounits','--id=0']
    result=subprocess.run(args,capture_output=True,check=True,timeout=4,creationflags=0x08000000)
    pct,used,total=map(float,result.stdout.decode('ascii').strip().split(','))
    if not (0<=pct<=100 and 0<=used<=total and 0<total<1e8):raise ValueError()
    return pct,used/1024,total/1024
def sample(db):
    x=dict(cpu=None,free=None,ram=None,disk=None,capacity=None,gpu=None,vram=None,vtotal=None,activity='未知')
    try:x['cpu']=cpu()
    except Exception:pass
    try:x['free'],x['ram']=memory()
    except Exception:pass
    try:
        s=shutil.disk_usage(db.root)
        x.update(disk=s.free/GB,capacity=s.total/GB)
    except Exception:pass
    try:x['gpu'],x['vram'],x['vtotal']=gpu()
    except Exception:pass
    try:
        check_processes()
        x['activity']='未检出'
    except ValueError as e:
        if '发现' in str(e):x['activity']='模拟或 WSL 活跃'
    except Exception:pass
    x['at']=stamp()
    return x
def reasons(x):
    if not x:return ['等待首次采样']
    out=[]
    if x['activity']!='未检出':out.append('模拟或 WSL 状态未知' if x['activity']=='未知' else x['activity'])
    for key,name,limit in [('cpu','CPU',75),('free','可用内存',6),('disk','数据盘可用空间',5)]:
        val=x.get(key)
        if val is None or not math.isfinite(val):out.append(name+' 读数不可用')
        elif key=='cpu' and val>=limit:out.append('CPU 占用达到 75%')
        elif key!='cpu' and val<limit:out.append(name+'不足 '+str(limit)+' GiB')
    if x.get('gpu') is not None and x['gpu']>=85:out.append('GPU 占用达到 85%')
    if x.get('vtotal') and x['vram']>=.9*x['vtotal']:out.append('显存占用达到 90%')
    return out
def wsl_gate():
    try:admet_ref.require_idle()
    except Exception:return 'DockingMD 正在运行或无法确认 WSL 状态'
    return ''

from catalog import require
def check_processes():
    if os.name=='nt':
        import ctypes as ct
        from ctypes import wintypes as w
        class Entry(ct.Structure):
            _fields_=[('size',w.DWORD),('used',w.DWORD),('pid',w.DWORD),('heap',ct.c_size_t),('mod',w.DWORD),('threads',w.DWORD),('parent',w.DWORD),('priority',w.LONG),('flags',w.DWORD),('name',w.WCHAR*260)]
        k=ct.WinDLL('kernel32',use_last_error=True)
        k.CreateToolhelp32Snapshot.restype=w.HANDLE
        h=k.CreateToolhelp32Snapshot(2,0)
        require(h!=ct.c_void_p(-1).value,'无法确认进程状态，已延后')
        p=Entry();p.size=ct.sizeof(p)
        try:
            ok=k.Process32FirstW(w.HANDLE(h),ct.byref(p))
            require(ok,'进程状态未知，已延后')
            while ok:
                require(p.name.lower() not in {'gmx.exe','mdrun.exe','gmx_mpi.exe','vmmemwsl','vmmemwsl.exe'},'发现模拟或 WSL 活动，预测已延后。不会停止现有进程。')
                ok=k.Process32NextW(w.HANDLE(h),ct.byref(p))
            require(ct.get_last_error()==18,'无法确认全部进程，已延后')
        finally:k.CloseHandle(w.HANDLE(h))
