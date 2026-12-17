from statistics import median

class Servo:
    def __init__(self):
        self.obs=[]
        self.rate=0

    def step(self,t,raw_us,shift_us,good):
        if not good:
            return self.rate
        self.obs.append((t,raw_us,raw_us-shift_us))
        self.obs=[a for a in self.obs if a[0]>=t-300]
        slopes=[(b-a)/(u-v) for v,a,_ in self.obs for u,b,_ in self.obs if u-v>=55]
        drift=median(slopes) if slopes else 0
        error=median(x for _,_,x in self.obs[-5:])
        target=round(1000*(drift+error/100))
        self.rate=max(-30000,self.rate-3000,min(30000,self.rate+3000,target))
        return self.rate
