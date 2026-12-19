#include <sys/ioctl.h>
#include <fcntl.h>
#include <sound/asound.h>
static void exact(struct snd_pcm_hw_params *p,int n,unsigned v){
 struct snd_interval *a=p->intervals+n-SNDRV_PCM_HW_PARAM_FIRST_INTERVAL;
 a->min=a->max=v;a->integer=1;
}
static void mask(struct snd_pcm_hw_params *p,int n,unsigned v){
 struct snd_mask *m=&p->masks[n]; memset(m,0,sizeof *m);
 m->bits[v/32]=1U<<(v%32);
}
static int open_pcm_size(unsigned frames){
 int fd=open("/dev/snd/pcmC0D0p",O_WRONLY|O_NONBLOCK);
 if(fd<0){perror("open");return -1;}
 struct snd_pcm_hw_params p={0};
 memset(p.masks,0xff,sizeof p.masks);
 for(unsigned i=0;i<sizeof p.intervals/sizeof p.intervals[0];i++)p.intervals[i].max=~0U;
 p.rmask=~0U;
 mask(&p,SNDRV_PCM_HW_PARAM_ACCESS,SNDRV_PCM_ACCESS_RW_INTERLEAVED);
 mask(&p,SNDRV_PCM_HW_PARAM_FORMAT,SNDRV_PCM_FORMAT_S32_LE);
 mask(&p,SNDRV_PCM_HW_PARAM_SUBFORMAT,SNDRV_PCM_SUBFORMAT_STD);
 exact(&p,SNDRV_PCM_HW_PARAM_CHANNELS,1);
 exact(&p,SNDRV_PCM_HW_PARAM_RATE,32000);
 exact(&p,SNDRV_PCM_HW_PARAM_PERIOD_SIZE,1120);
 exact(&p,SNDRV_PCM_HW_PARAM_BUFFER_SIZE,frames);
 if(ioctl(fd,SNDRV_PCM_IOCTL_HW_PARAMS,&p)<0){perror("hw_params");close(fd);return -1;}
 if(fcntl(fd,F_SETFL,0)<0||ioctl(fd,SNDRV_PCM_IOCTL_PREPARE,0)<0){perror("prepare");close(fd);return -1;}
 return fd;
}
static int open_pcm(void){
 int fd=open_pcm_size(8960);
 if(fd>=0){puts("alsa_periods=8");return fd;}
 fd=open_pcm_size(4480);
 if(fd>=0)puts("alsa_periods=4");
 return fd;
}
static int send_pcm(int fd,void *block){
 struct snd_xferi pkt={.buf=block,.frames=1120};
 if(ioctl(fd,SNDRV_PCM_IOCTL_WRITEI_FRAMES,&pkt)<0){perror("writei");return -1;}
 if(pkt.result!=1120){printf("short %ld\n",(long)pkt.result);return -1;}
 return 0;
}
