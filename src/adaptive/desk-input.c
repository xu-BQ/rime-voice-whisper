#include <pulse/simple.h>
#include <pulse/error.h>
#include <unistd.h>
#include <stdio.h>
#include <stdint.h>
#include <signal.h>
#include <sys/prctl.h>

int main(int argc, char **argv) {
    int err;
    pid_t parent=getppid();
    prctl(PR_SET_PDEATHSIG,SIGTERM);
    if (getppid()!=parent || parent==1) return 1;
    pa_sample_spec spec={PA_SAMPLE_S16LE,16000,2};
    pa_buffer_attr attr={-1,-1,-1,-1,1280};
    pa_simple *p=pa_simple_new(NULL,"Rime Voice",PA_STREAM_RECORD,argc==2?argv[1]:NULL,"内置双麦听写",&spec,NULL,&attr,&err);
    if (!p) return 2;
    int16_t x[640];
    while (!pa_simple_read(p,x,sizeof x,&err)) {
        if (write(STDOUT_FILENO,x,sizeof x)!=sizeof x) return 0;
    }
    return 3;
}
