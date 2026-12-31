"""Preserve returned scalar text, and store the validation decision separately."""
import math
def readout(raw,key,limit):
    if key not in raw:return dict(raw=None,reason='模型未返回此字段',value=None)
    x=raw[key]
    if hasattr(x,'item'):
        try:x=x.item()
        except (TypeError,ValueError):pass
    if x is None:return dict(raw='None',value=None,reason='模型返回空值')
    text=str(x)
    if type(x)==bool:return dict(raw=text,value=None,reason='布尔值不能作为数值')
    return parse(text,limit)
def parse(text,limit):
    out=dict(raw=text,value=None,reason='')
    if text is None:out['reason']='模型未返回此字段';return out
    if not text.strip():out['reason']='模型返回空字符串';return out
    try:v=float(text)
    except (ValueError,TypeError,OverflowError):
        out['reason']='无法解析为数值'
        return out
    if not math.isfinite(v):out['reason']='非有限值（NaN 或无穷大）'
    elif v<0:out['reason']='低于允许下限 0'
    elif v>limit:out['reason']='高于允许上限 '+format(limit,'g')
    elif v>=1e15:out['reason']='达到系统数值保护上限 10¹⁵'
    else:out['value']=v
    return out
def legacy(value):
    if value is None:return dict(raw=None,value=None,reason='旧版未保存异常原值和具体原因，无法恢复',legacy=True)
    return dict(raw=None,value=value,reason='',legacy=True)
