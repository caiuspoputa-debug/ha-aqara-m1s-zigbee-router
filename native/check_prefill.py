"""Exercise the actual C startup loop with a simulated finite TCP window."""
import pathlib, subprocess, sys, tempfile, re
src=pathlib.Path('native/receiver.c').read_text()
loop=src[src.index(' v->state=1;alarm(80);'):src.index('  if(cur.pos>=total)break;')]
test=r'''
#include <stdio.h>
#include <stdint.h>
#include <errno.h>
#include <string.h>
#define AHEAD 143
#define FRAME 4480
#define MSG_DONTWAIT 0
#include "stream.h"
struct {int armed,stop,state; long long goal;} shared,*v=&shared;
static int target,available,consumed,ticks,fd;
long long us(void){return ++ticks;}
void alarm(int t){}
int recv(int s,char *dst,int len,int flags){
 if(!available){errno=EAGAIN;return -1;}
 int n=len<available?len:available;
 if(n>1397)n=1397;
 for(int j=0;j<n;j++)dst[j]=(char)(consumed+j);
 consumed+=n;available-=n;return n;
}
void usleep(int n){
 ticks+=n;
 if(consumed==target && !v->armed){v->goal=ticks+10000;v->armed=1;}
 else if(!available)available=(target-consumed<42424?target-consumed:42424);
 if(ticks>1000000) v->stop=1;
}
int check(int blocks){
 target=blocks*FRAME;available=42424;consumed=ticks=0;
 memset(v,0,sizeof shared);
''' + loop + r'''
 if(!v->armed||us()<v->goal||loaded!=blocks||partial||v->stop)return 1;
 for(int j=0;j<target;j++)if(((unsigned char*)ring)[j]!=(unsigned char)j)return 2;
 return 0;
 }
 return 3;
}
static int wrap(void){
 struct cursor s={0};
 int32_t out[PERIOD];
 int loaded=0;
 for(int i=0;i<500;i++){
  while(loaded<500 && loaded<i+AHEAD){
   for(int j=0;j<PERIOD;j++)ring[loaded%AHEAD][j]=loaded*PERIOD+j;
   loaded++;
  }
  if(render(&s,0,loaded,500*PERIOD,out)!=PERIOD)return 4;
  for(int j=0;j<PERIOD;j++)if(out[j]!=i*PERIOD+j)return 5;
 }
 return s.pos!=500*PERIOD;
}
int main(void){return check(40)||check(60)||check(65)||check(AHEAD)||wrap();}
'''
assert re.search(r'^#define AHEAD 143$',src,re.M)
with tempfile.TemporaryDirectory() as d:
    f=pathlib.Path(d)/'check.c'
    f.write_text(test)
    exe=f.with_suffix('.exe')
    subprocess.run([sys.argv[1],'cc','-Os','-Inative',str(f),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],timeout=6,check=True)
