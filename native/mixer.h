#include "gain.h"
static int mixfd;
static struct snd_ctl_elem_value val;
static int mixer_init(void){
 struct snd_ctl_elem_info info={0};
 mixfd=open("/dev/snd/controlC0",O_RDONLY);
 info.id.iface=SNDRV_CTL_ELEM_IFACE_MIXER;
 strcpy((char*)info.id.name,"M1S Media Volume");
 if(mixfd<0||ioctl(mixfd,SNDRV_CTL_IOCTL_ELEM_INFO,&info)<0||
    !(info.access&SNDRV_CTL_ELEM_ACCESS_USER)||info.type!=SNDRV_CTL_ELEM_TYPE_INTEGER||
    info.count!=1||info.value.integer.min!=0||info.value.integer.max!=1023)return -1;
 val.id=info.id;return 0;
}
static int gain(void){
 if(ioctl(mixfd,SNDRV_CTL_IOCTL_ELEM_READ,&val)<0)return -1;
 long g=val.value.integer.value[0];
 return g>=0&&g<=1023?gains[g]:-1;
}
