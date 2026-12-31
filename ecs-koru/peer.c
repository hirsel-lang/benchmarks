#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#define N 10000u
#define WARM 100u
#define FRAMES 1000u
static uint64_t stamp(void){struct timespec t;if(clock_gettime(CLOCK_MONOTONIC,&t))abort();return (uint64_t)t.tv_sec*1000000000ULL+t.tv_nsec;}
static void out(const char *id,int64_t sum,uint64_t work,uint64_t ns){printf("{\"id\":\"%s\",\"checksum\":%lld,\"work_count\":%llu,\"kernel_ns\":%llu}\n",id,(long long)sum,(unsigned long long)work,(unsigned long long)ns);}
static int isf64(const char *id){return strstr(id,"f64")!=0 || strstr(id,"i64")!=0;}
static void iter(const char *id){int one=strstr(id,"1col")!=0;uint64_t *x=calloc(N*3,sizeof(*x));uint64_t st=stamp(),w=0;for(unsigned t=0;t<WARM+FRAMES;t++)for(unsigned i=0;i<N;i++){x[i]++;if(!one){x[N+i]++;x[2*N+i]++;}if(t>=WARM)w+=one?1:3;}uint64_t ns=stamp()-st;int64_t sum=0;for(unsigned i=0;i<3*N;i++)sum+=x[i];free(x);out(id,sum,w,ns);}
static void insert(const char *id){uint64_t *x=calloc(6*25*N,sizeof(*x));uint64_t st=0,ns=0,w=0;for(unsigned world=0;world<6;world++){if(world==1)st=stamp();for(unsigned i=0;i<N;i++){for(unsigned c=0;c<25;c++){uint64_t v=((c<16&&c%5==0)||(c>=16&&(c-16)%3==0));x[(world*25+c)*N+i]=v;}}if(world>0)w+=N;}ns=stamp()-st;int64_t sum=0;for(size_t i=0;i<6u*25u*N;i++)sum+=(int64_t)x[i];free(x);out(id,sum,w,ns);}
static void heavy_f32(const char *id){
 float *m[33]; const float seed[16]={-3,-3,2,-3,2,-3,-1,-3,-1,-1,2,2,1,2,-3,-3};
 for(unsigned c=0;c<33;c++){m[c]=calloc(1000,sizeof(float));for(unsigned row=0;row<1000;row++)m[c][row]=c<16?seed[c]:0;}
 uint64_t st=0,w=0;
 for(unsigned pass=0;pass<1300;pass++){
  if(pass==300){w=0;st=stamp();}
  for(unsigned row=0;row<1000;row++){
   float a=m[0][row],b=m[1][row],c=m[2][row],d=m[3][row],e=m[4][row],f=m[5][row],g=m[6][row],h=m[7][row],i=m[8][row],j=m[9][row],k=m[10][row],l=m[11][row],p=m[12][row],q=m[13][row],r=m[14][row],s=m[15][row];
   float u0=a*f-b*e,u1=a*g-c*e,u2=a*h-d*e,u3=b*g-c*f,u4=b*h-d*f,u5=c*h-d*g,v0=i*q-j*p,v1=i*r-k*p,v2=i*s-l*p,v3=j*r-k*q,v4=j*s-l*q,v5=k*s-l*r,det=u0*v5-u1*v4+u2*v3+u3*v2-u4*v1+u5*v0;
   m[32][row]=det;
   m[16][row]=(f*v5-g*v4+h*v3)/det; m[17][row]=(c*v4-b*v5-d*v3)/det; m[18][row]=(q*u5-r*u4+s*u3)/det; m[19][row]=(k*u4-j*u5-l*u3)/det;
   m[20][row]=(g*v2-e*v5-h*v1)/det; m[21][row]=(a*v5-c*v2+d*v1)/det; m[22][row]=(r*u2-p*u5-s*u1)/det; m[23][row]=(i*u5-k*u2+l*u1)/det;
   m[24][row]=(e*v4-f*v2+h*v0)/det; m[25][row]=(b*v2-a*v4-d*v0)/det; m[26][row]=(p*u4-q*u2+s*u0)/det; m[27][row]=(j*u2-i*u4-l*u0)/det;
   m[28][row]=(f*v1-e*v3-g*v0)/det; m[29][row]=(a*v3-b*v1+c*v0)/det; m[30][row]=(q*u1-p*u3-r*u0)/det; m[31][row]=(i*u3-j*u1+k*u0)/det;
   for(unsigned z=0;z<16;z++)m[z][row]=m[16+z][row];
   if(pass>=300)w++;
  }
 }
 uint64_t ns=stamp()-st; float total=0;
 for(unsigned row=0;row<1000;row++){for(unsigned z=0;z<16;z++){if(m[z][row]!=seed[z])abort(); total += m[z][row] * 2.0;}if(m[32][row]!=.5)abort(); total += m[32][row];}
 int64_t sum=(int64_t)total;
 for(unsigned c=0;c<33;c++) { free(m[c]); }
 out(id,sum,w,ns);
}

static void heavy_f64(const char *id){
 double *m[33]; const double seed[16]={-3,-3,2,-3,2,-3,-1,-3,-1,-1,2,2,1,2,-3,-3};
 for(unsigned c=0;c<33;c++){m[c]=calloc(1000,sizeof(double));for(unsigned row=0;row<1000;row++)m[c][row]=c<16?seed[c]:0;}
 uint64_t st=0,w=0;
 for(unsigned pass=0;pass<1300;pass++){
  if(pass==300){w=0;st=stamp();}
  for(unsigned row=0;row<1000;row++){
   double a=m[0][row],b=m[1][row],c=m[2][row],d=m[3][row],e=m[4][row],f=m[5][row],g=m[6][row],h=m[7][row],i=m[8][row],j=m[9][row],k=m[10][row],l=m[11][row],p=m[12][row],q=m[13][row],r=m[14][row],s=m[15][row];
   double u0=a*f-b*e,u1=a*g-c*e,u2=a*h-d*e,u3=b*g-c*f,u4=b*h-d*f,u5=c*h-d*g,v0=i*q-j*p,v1=i*r-k*p,v2=i*s-l*p,v3=j*r-k*q,v4=j*s-l*q,v5=k*s-l*r,det=u0*v5-u1*v4+u2*v3+u3*v2-u4*v1+u5*v0;
   m[32][row]=det;
   m[16][row]=(f*v5-g*v4+h*v3)/det; m[17][row]=(c*v4-b*v5-d*v3)/det; m[18][row]=(q*u5-r*u4+s*u3)/det; m[19][row]=(k*u4-j*u5-l*u3)/det;
   m[20][row]=(g*v2-e*v5-h*v1)/det; m[21][row]=(a*v5-c*v2+d*v1)/det; m[22][row]=(r*u2-p*u5-s*u1)/det; m[23][row]=(i*u5-k*u2+l*u1)/det;
   m[24][row]=(e*v4-f*v2+h*v0)/det; m[25][row]=(b*v2-a*v4-d*v0)/det; m[26][row]=(p*u4-q*u2+s*u0)/det; m[27][row]=(j*u2-i*u4-l*u0)/det;
   m[28][row]=(f*v1-e*v3-g*v0)/det; m[29][row]=(a*v3-b*v1+c*v0)/det; m[30][row]=(q*u1-p*u3-r*u0)/det; m[31][row]=(i*u3-j*u1+k*u0)/det;
   for(unsigned z=0;z<16;z++)m[z][row]=m[16+z][row];
   if(pass>=300)w++;
  }
 }
 uint64_t ns=stamp()-st; double total=0;
 for(unsigned row=0;row<1000;row++){for(unsigned z=0;z<16;z++){if(m[z][row]!=seed[z])abort(); total += m[z][row] * 2.0;}if(m[32][row]!=.5)abort(); total += m[32][row];}
 int64_t sum=(int64_t)total;
 for(unsigned c=0;c<33;c++) { free(m[c]); }
 out(id,sum,w,ns);
}
static void fragments(const char *id){int f64=isf64(id);double x[26][20];for(unsigned j=0;j<26;j++)for(unsigned i=0;i<20;i++)x[j][i]=1;uint64_t st=stamp(),w=0;for(unsigned t=0;t<1000;t++)for(unsigned j=0;j<26;j++)for(unsigned i=0;i<20;i++){if(f64)x[j][i]*=2;else x[j][i]+=1;if(t>=WARM)w++;}uint64_t ns=stamp()-st;int64_t sum=0;for(unsigned j=0;j<26;j++)for(unsigned i=0;i<20;i++){double v=x[j][i];if(f64)for(unsigned t=0;t<1000;t++)v*=.5;sum+=(int64_t)v;}out(id,sum,w,ns);}
static void presence(const char *id){uint32_t *f=calloc(N,4),*c=calloc(N,4);uint64_t st=stamp(),w=0;for(unsigned t=0;t<WARM+FRAMES;t++){for(unsigned i=0;i<N;i++){f[i]+=c[i]+1;if(t>=WARM)w++;}for(unsigned i=0;i<N;i++){c[i]=f[i];f[i]=0;if(t>=WARM)w++;}}uint64_t ns=stamp()-st;int64_t sum=0;for(unsigned i=0;i<N;i++)sum+=(f[i]==0)+(c[i]==1100);free(f);free(c);out(id,sum,w,ns);}
typedef struct {float x,y,z,vx,vy,vz;} Particle;
static void layout(const char *id){
 int soa=!strcmp(id,"layout-soa"); const unsigned n=4*N; uint64_t st=stamp(),w=0; int64_t sum=0;
 if(!soa){Particle *p=calloc(n,sizeof(*p));for(unsigned i=0;i<n;i++){p[i].vx=1+i%4;p[i].vy=2;p[i].vz=3;}for(unsigned t=0;t<WARM+FRAMES;t++)for(unsigned i=0;i<n;i++){p[i].x+=p[i].vx;p[i].y+=p[i].vy;p[i].z+=p[i].vz;if(t>=WARM)w+=3;}for(unsigned i=0;i<n;i++)sum+=(int64_t)(p[i].x+p[i].y+p[i].z);free(p);
 }else{float *x=calloc(n,sizeof(*x)),*y=calloc(n,sizeof(*y)),*z=calloc(n,sizeof(*z)),*vx=calloc(n,sizeof(*vx)),*vy=calloc(n,sizeof(*vy)),*vz=calloc(n,sizeof(*vz));for(unsigned i=0;i<n;i++){vx[i]=1+i%4;vy[i]=2;vz[i]=3;}for(unsigned t=0;t<WARM+FRAMES;t++)for(unsigned i=0;i<n;i++){x[i]+=vx[i];y[i]+=vy[i];z[i]+=vz[i];if(t>=WARM)w+=3;}for(unsigned i=0;i<n;i++)sum+=(int64_t)(x[i]+y[i]+z[i]);free(x);free(y);free(z);free(vx);free(vy);free(vz);}
 uint64_t ns=stamp()-st;out(id,sum,w,ns);
}
static void sparse(const char *id){int indexed=!strcmp(id,"sparse-index");float *x=calloc(N,sizeof(*x));uint8_t *m=calloc(N,1);size_t ix[N],count=0;for(unsigned i=0;i<N;i++)if((i*7919+173)%N<N/10){m[i]=1;ix[count++]=i;}uint64_t st=stamp(),w=0;for(unsigned t=0;t<WARM+FRAMES;t++){if(indexed)for(size_t j=0;j<count;j++){x[ix[j]]++;if(t>=WARM)w++;}else for(unsigned i=0;i<N;i++)if(m[i]){x[i]++;if(t>=WARM)w++;}}uint64_t ns=stamp()-st;int64_t sum=0;for(unsigned i=0;i<N;i++)sum+=(int64_t)x[i];free(x);free(m);out(id,sum,w,ns);}
static void churn(void){uint64_t ids[N],slot[2*N],val[N];for(unsigned i=0;i<N;i++)ids[i]=slot[i]=i,slot[N+i]=N,val[i]=i+1;uint64_t st=stamp(),w=0,removed=0;for(unsigned t=0;t<WARM+FRAMES;t++){if(t==WARM){removed=0;w=0;}unsigned from=(t%2)*N,to=N-from;for(unsigned i=0;i<N;i++){unsigned old=from+i,pos=slot[old],next=to+i;removed+=val[pos];if(pos!=N-1){ids[pos]=ids[N-1];slot[ids[pos]]=pos;val[pos]=val[N-1];}slot[old]=N;ids[N-1]=next;slot[next]=N-1;val[N-1]=next+1;if(t>=WARM)w+=2;}}uint64_t ns=stamp()-st;int64_t sum=removed;for(unsigned i=0;i<N;i++)sum+=val[slot[i]];out("churn",sum,w,ns);}
static void fusion(const char *id){unsigned rules=(unsigned)strtoul(strrchr(id,'-')+1,0,10);int stripe=strstr(id,"stripe")!=0,fused=strstr(id,"fused")!=0;double *p=calloc(8*N,sizeof(*p));uint64_t st=stamp(),w=0;
 if(stripe){for(unsigned t=0;t<WARM+FRAMES+1;t++)for(unsigned r=0;r<rules;r++)for(unsigned i=0;i<N;i++){p[r*N+i]++;if(t>=WARM+1)w++;}}
 else if(fused){for(unsigned t=0;t<WARM+FRAMES;t++)for(unsigned i=0;i<N;i++)for(unsigned r=0;r<rules;r++){p[r*N+i]++;if(t>=WARM)w++;}}
 else{for(unsigned r=0;r<rules;r++)for(unsigned t=0;t<WARM+FRAMES;t++)for(unsigned i=0;i<N;i++){p[r*N+i]++;if(t>=WARM)w++;}}
 uint64_t ns=stamp()-st;int64_t sum=0;for(unsigned i=0;i<8*N;i++)sum+=(int64_t)p[i];free(p);out(id,sum,w,ns);
}
int main(int argc,char**av){if(argc!=2)return 2;const char*id=av[1];if(!strncmp(id,"simple-iter",11))iter(id);else if(!strncmp(id,"simple-insert",13))insert(id);else if(!strcmp(id,"heavy-compute-f32"))heavy_f32(id);else if(!strcmp(id,"heavy-compute-f64"))heavy_f64(id);else if(!strncmp(id,"fragmented-iter",15))fragments(id);else if(!strncmp(id,"add-remove",10))presence(id);else if(!strncmp(id,"layout-",7))layout(id);else if(!strncmp(id,"sparse-",7))sparse(id);else if(!strcmp(id,"churn"))churn();else if(!strncmp(id,"rf-",3))fusion(id);else return 2;return 0;}
