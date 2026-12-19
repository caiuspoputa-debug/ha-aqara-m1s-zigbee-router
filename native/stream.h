#include <stdint.h>
#define UNIT 1000000000LL
#define PERIOD 1120
#define LIMIT 30000
static int32_t ring[AHEAD][PERIOD];
struct cursor { int64_t pos; int frac; };
static inline int32_t sample_at(int64_t n){
 return ring[(n/PERIOD)%AHEAD][n%PERIOD];
}
static int render(struct cursor *s,int rate,int loaded,int64_t total,int32_t *out){
 int64_t n=s->pos; int f=s->frac;
 if(rate < -LIMIT || rate > LIMIT)return -1;
 int j=0;
 for(;j<PERIOD && n<total;j++){
  int64_t next=n+1<total?n+1:n;
  if(next>=(int64_t)loaded*PERIOD)return -1;
  int32_t a=sample_at(n),b=sample_at(next);
  out[j]=(int32_t)(((UNIT-f)*a+(int64_t)f*b)/UNIT);
  f+=rate;
  n++;
  if(f<0){n--;f+=UNIT;}
  if(f>=UNIT){n++;f-=UNIT;}
 }
 s->pos=n;s->frac=f;
 for(int i=j;i<PERIOD;i++)out[i]=0;
 return j;
}
