#define _GNU_SOURCE
#include <arpa/inet.h>
#include <stdio.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <sys/resource.h>
#include <sys/prctl.h>
#include <netinet/tcp.h>
#include <time.h>
#include <errno.h>
#include "native.h"
#define FRAME 4480

/* 143 x 35 ms = 5005 ms of PCM. No change to ALSA or the start barrier. */
#define AHEAD 143
#include "stream.h"
#include "mixer.h"
static long long us(void){
 struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);
 return 1000000LL*t.tv_sec+t.tv_nsec/1000;
}
static int listener(const char *ip,int port){
 struct sockaddr_in addr={.sin_family=AF_INET,.sin_port=htons(port)};
 int s=socket(AF_INET,SOCK_STREAM,0),one=1;
 setsockopt(s,SOL_SOCKET,SO_REUSEADDR,&one,sizeof one);
 if(inet_pton(AF_INET,ip,&addr.sin_addr)!=1||bind(s,(void*)&addr,sizeof addr)||listen(s,1))exit(2);
 return s;
}
static int take(int s,const char *ip){
 struct sockaddr_in peer; socklen_t len=sizeof peer;
 int c=accept(s,(void*)&peer,&len),one=1;close(s);
 if(c<0||peer.sin_addr.s_addr!=inet_addr(ip))exit(3);
 setsockopt(c,IPPROTO_TCP,TCP_NODELAY,&one,sizeof one);
 return c;
}
struct sample{int seq,n,delay,state,rate,armed,stop,buffer_frames; long long at,started,goal,shift;};
static volatile struct sample *v;
static void observe(int c){
 char line[180],op;
 while(read(c,&op,1)==1){
  long long t=us();
  if(op=='S'){
   long long target;
   if(recv(c,&target,sizeof target,MSG_WAITALL)!=sizeof target||target<t||target>t+15000000||v->goal)break;
   v->goal=target;__sync_synchronize();v->armed=1;
  }else if(op=='R'){
   int rate;
   if(recv(c,&rate,sizeof rate,MSG_WAITALL)!=sizeof rate||rate < -LIMIT||rate>LIMIT)break;
   v->rate=rate;
  }else if(op!='Q')break;
  struct sample snap;
  do{snap=*v;__sync_synchronize();}while((snap.seq&1)||snap.seq!=v->seq);
  int n=snprintf(line,sizeof line,"%lld %d %d %d %lld %lld %lld %d %lld %d\n",t,snap.state,snap.n,snap.delay,snap.at,snap.started,snap.shift,snap.rate,us(),snap.buffer_frames);
  if(write(c,line,n)!=n)break;
 }
 if(v->state==2)puts("control closed while playing");v->stop=1;_exit(0);
}
int main(int argc,char **argv){
 struct in_addr local,peer;
 if(argc!=3||inet_pton(AF_INET,argv[1],&local)!=1||inet_pton(AF_INET,argv[2],&peer)!=1||
    local.s_addr==0||peer.s_addr==0||local.s_addr==peer.s_addr)return 1;
 signal(SIGPIPE,SIG_IGN);alarm(20);
 v=mmap(NULL,sizeof *v,PROT_READ|PROT_WRITE,MAP_SHARED|MAP_ANONYMOUS,-1,0);
 if(v==MAP_FAILED)return 2;
 int audio=listener(argv[1],12347),control=listener(argv[1],43822);
 setbuf(stdout,NULL);puts("READY");
 int c=take(control,argv[2]);
 pid_t parent=getpid(),pid=fork();
 if(pid<0)return 3;
 if(!pid){
  prctl(PR_SET_PDEATHSIG,SIGTERM);
  if(getppid()!=parent)return 4;
  close(audio);observe(c);
 }
 close(c);
 int fd=take(audio,argv[2]);
 if(mixer_init()||gain()<0){puts("mixer unavailable");return 5;}
 int pcm=open_pcm(); if(pcm<0)return 6;
 v->state=1;alarm(80);
 /* HA drains the initial burst before ARM. Read into the bounded ring
    while PREPARED, but never render or write ALSA until the shared goal. */
 long long goal=0;
 int loaded=0,partial=0,prev=0;
 int64_t total=INT64_MAX;
 struct cursor cur={0};
 int32_t out[PERIOD];
 long long history[9]={0},valid=0,first=0,last_rx=us(),last_write=0;
 for(int i=0;!v->stop;i++){
  int head=(int)(cur.pos/PERIOD);
refill:
  while(total==INT64_MAX&&loaded<head+AHEAD){
   char *dst=(char*)ring[loaded%AHEAD]+partial;
   int got=recv(fd,dst,FRAME-partial,MSG_DONTWAIT);
   if(got<0&&(errno==EAGAIN||errno==EWOULDBLOCK))break;
   if(got<0){perror("audio recv");return 7;}
   if(!got){
    if(partial){puts("partial audio frame closed");return 8;}
    total=(int64_t)loaded*PERIOD;
    break;
   }
   last_rx=us();partial+=got;
   if(partial==FRAME){partial=0;loaded++;}
  }
  if(!i && !goal){
   if(v->stop)return 0;
   if(!v->armed){usleep(2000);goto refill;}
   __sync_synchronize();
   goal=v->goal;
   alarm(0);
   printf("RT2.38 armed buffered_blocks=%d partial=%d capacity=%d\n",loaded,partial,AHEAD);
  }
  if(!i && us()<goal){
   if(goal-us()>3000){usleep(1500);i--;continue;}
   while(us()<goal){}
  }
  if(cur.pos>=total)break;
  if(total==INT64_MAX && (int64_t)loaded*PERIOD-cur.pos<PERIOD+2){
   if(!v->stop&&last_write&&us()-last_write<80000){usleep(1500);goto refill;}
   if(v->stop)return 0;
   printf("pcm_starved block=%d remaining=%lld last_rx_us=%lld partial=%d\n",
       i,(long long)loaded*PERIOD-cur.pos,us()-last_rx,partial);
   return 9;
  }
  int count=render(&cur,v->rate,loaded,total,out);
  if(count<=0){puts("render failed");return 9;}
  int level=gain();
  if(level<0){puts("gain read failed");return 10;}
  for(int j=0;j<PERIOD;j++){
   int g=level&&j<256?prev+(int)(((int64_t)(level-prev)*(j+1))/256):level;
   out[j]=(int32_t)(((int64_t)out[j]*g)>>24);
  }
  prev=level;
  if(!i)first=us();
  if(send_pcm(pcm,out)){
   printf("alsa_write_error block=%d buffered_blocks=%d last_write_us=%lld last_rx_us=%lld\n",
      i,loaded-head,us()-last_write,us()-last_rx);return 11;
  }
  valid+=count;
  history[(i+1)%9]=(cur.pos-valid)*UNIT+cur.frac;
  long long now=us();last_write=now;
  snd_pcm_sframes_t delay=0;
  if(ioctl(pcm,SNDRV_PCM_IOCTL_DELAY,&delay)<0){perror("alsa delay");return 12;}
  v->seq++;__sync_synchronize();
  v->state=2;v->n=i+1;v->at=now;v->delay=delay;v->started=first;
  v->buffer_frames=(int)((int64_t)loaded*PERIOD-cur.pos);
  v->shift=delay>=0&&delay<=8960?history[(i+10-(int)delay/PERIOD)%9]:0;
  __sync_synchronize();v->seq++;
 }
 alarm(3);
 if(!v->stop&&ioctl(pcm,SNDRV_PCM_IOCTL_DRAIN,0)<0)return 13;
 close(pcm);close(mixfd);close(fd);
 v->state=3;
 while(!v->stop)usleep(10000);
 kill(pid,SIGTERM);waitpid(pid,NULL,0);return 0;
}
