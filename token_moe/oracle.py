"""Independent per-token reference. Never consult a scheduler or its output for grouping."""
import csv
from itertools import groupby


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def reference(d,c):
    g=c['ranks_per_server']
    with (d/'placement.csv').open() as f:
        placement={int(x['expert']):int(x['exec_rank']) for x in csv.DictReader(f)}
    require(placement==dict(enumerate(range(c['world_size']))),'placement')
    k=c['top_k']
    b=c['tokens_per_rank']
    ranks=1 if c['profile'].startswith('G') else c['world_size']
    count=0
    with (d/'routes.csv').open() as f:
        next(f)
        for (r,layer,src,i),rows in groupby((tuple(map(int,line.split(','))) for line in f),lambda x:x[:4]):
            require((r,layer,src,i)==(count//(ranks*b),0,count//b%ranks,count%b),'token order')
            count+=1
            slotset=set()
            expertset=set()
            byhost={}
            for *_,order,j,e,x,w,t in rows:
                require(placement[e]==x and j not in slotset and e not in expertset and
                        0<=j<k and w==1<<j and order==i,'invalid slot, weight or placement')
                slotset.add(j)
                expertset.add(e)
                value=w*(1+(e+src+i+r)%7 if not c['profile'].startswith('G') else 1)
                byhost.setdefault(x//g,{}).setdefault(x,[]).append((1<<j,value))
            require(len(slotset)==k,'missing slot')
            groups={}
            for h,rankslots in byhost.items():
                for x,items in rankslots.items():
                    if h==src//g:
                        key=('local',src)
                    elif c['transport']=='direct' or (c['transport']=='mixed' and len(rankslots)==1):
                        key=('direct',x)
                    else:
                        key=('pxn',h*g+src%g)
                    mask,total=groups.get(key,(0,0))
                    groups[key]=(mask+sum(a for a,_ in items),total+sum(v for _,v in items))
            yield r,src,i,groups
    require(count==ranks*b*c['rounds'],'missing tokens')


def verify_result(groups,mask,value,k):
    require(mask==(1<<k)-1 and value==sum(x[1] for x in groups.values()),'incorrect final reduction')
