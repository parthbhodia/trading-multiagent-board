"""Bottom-picking backtest: does any 'capitulation' signal beat random entry? Signal at close, fill next open, 0.1R cost."""
import numpy as np, pandas as pd, yfinance as yf, warnings
warnings.filterwarnings("ignore")
T=["RKLB","CRWV","NVDA","NBIS","ASTS","PLTR","AMD","TSLA","IONQ","AAPL","MSFT","AMZN","GOOGL","META","SPY","QQQ"]
def load(t):
    d=yf.download(t,period="6y",interval="1d",auto_adjust=True,progress=False)
    d.columns=[c[0] if isinstance(c,tuple) else c for c in d.columns]; return d.dropna()
def feats(d):
    c,h,l,o,v=d.Close,d.High,d.Low,d.Open,d.Volume
    tr=pd.concat([h-l,(h-c.shift()).abs(),(l-c.shift()).abs()],axis=1).max(axis=1); d["atr"]=tr.rolling(14).mean()
    dl=c.diff(); up=dl.clip(lower=0).rolling(2).mean(); dn=(-dl.clip(upper=0)).rolling(2).mean(); d["rsi2"]=100-100/(1+up/dn.replace(0,np.nan))
    m=c.rolling(20).mean(); s=c.rolling(20).std(); d["bb"]=(c-m)/s
    d["dd"]=c/c.rolling(20).max()-1; d["rv"]=v/v.rolling(20).mean()
    d["sma200"]=c.rolling(200).mean()
    d["rev"]=(c>o)&(c>(h+l)/2)&(c>c.shift())
    return d
def sim(d,i,hold,stop_atr=2.0,tgt_r=3.0):
    if i+1>=len(d): return None
    e=d.Open.iloc[i+1]; a=d.atr.iloc[i]; st=e-stop_atr*a; tg=e+tgt_r*stop_atr*a; r=e-st
    for j in range(i+1,min(i+1+hold,len(d))):
        lo,hi=d.Low.iloc[j],d.High.iloc[j]
        if lo<=st: return -1-0.1
        if hi>=tg: return tgt_r-0.1
    j=min(i+hold,len(d)-1); return (d.Close.iloc[j]-e)/r-0.1
SIG={
 "random":lambda d:d.atr.notna(),
 "rsi2<10":lambda d:d.rsi2<10,
 "bb<-2":lambda d:d.bb<-2,
 "drop>15% from 20d high":lambda d:d.dd<-0.15,
 "drop>25%":lambda d:d.dd<-0.25,
 "drop>15% + vol spike 2x":lambda d:(d.dd<-0.15)&(d.rv>2),
 "drop>15% + reversal day":lambda d:(d.dd<-0.15)&d.rev,
 "drop>15% + spike + reversal":lambda d:(d.dd<-0.15)&(d.rv>1.5)&d.rev,
 "drop>15% + reversal + above 200d":lambda d:(d.dd<-0.15)&d.rev&(d.Close>d.sma200),
}
D={t:feats(load(t)) for t in T}
rows=[]
for name,f in SIG.items():
  for hold in (10,40):
    for t,d in D.items():
        idx=np.where(f(d).fillna(False).values)[0]; last=-99
        for i in idx:
            if i-last<hold: continue
            r=sim(d,i,hold)
            if r is None: continue
            last=i; rows.append((name,hold,t,d.index[i],r))
R=pd.DataFrame(rows,columns=["sig","hold","t","date","r"])
cut=pd.Timestamp("2025-01-01")
def agg(x): return pd.Series({"n":len(x),"win%":round((x.r>0).mean()*100,1),"avgR":round(x.r.mean(),3)})
for hold in (10,40):
    print(f"\n=== hold {hold}d, stop 2ATR, target 3R ===")
    out=R[R.hold==hold].groupby("sig").apply(agg).join(R[(R.hold==hold)&(R.date<cut)].groupby("sig").apply(agg)[["n","avgR"]].add_prefix("train_")).join(R[(R.hold==hold)&(R.date>=cut)].groupby("sig").apply(agg)[["n","avgR"]].add_prefix("test_"))
    print(out.sort_values("avgR",ascending=False).to_string())
print("\nrandom-entry avgR is the bar; SPY/QQQ excluded view:")
X=R[~R.t.isin(["SPY","QQQ"])]
for hold in (10,40): print(hold, X[X.hold==hold].groupby("sig").apply(agg).sort_values("avgR",ascending=False).head(4).to_string())
