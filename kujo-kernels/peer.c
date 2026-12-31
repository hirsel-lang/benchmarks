#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>

typedef uint64_t u64;
static u64 lcg(u64 s) { return (s * 1103515245u + 12345u) % 2147483648u; }
static void out(u64 a, u64 w) { printf("{\"answer\":%llu,\"work\":%llu}\n", (unsigned long long)a, (unsigned long long)w); }
static void tail(void) { u64 s=42; for (u64 i=0;i<5000000;i++) s=lcg(s); out(s,5000000); }
static void jump(void) { u64 x=42,a=1103515245,b=12345,left=5000000,m=2147483648; while(left){if(left%2)x=(a*x+b)%m;b=((a+1)*b)%m;a=(a*a)%m;left/=2;}out(x,23); }
static void vec(int hoisted) { u64 n=100000,p=100,total=0; u64 *v=malloc(n*sizeof(*v)); for(u64 i=0;i<n;i++)v[i]=(i*17+3)%997; if(hoisted){for(u64 i=0;i<n;i++)total+=v[i]; total*=p;}else{for(u64 j=0;j<p;j++)for(u64 i=0;i<n;i++)total+=v[i];}free(v);out(total,hoisted?n+p:n+n*p); }
static u64 steps(u64 n){u64 c=0;while(n!=1){n=n%2?n*3+1:n/2;c++;}return c;}
static void collatz(void){u64 t=0,w=0;for(u64 i=1;i<100000;i++){u64 c=steps(i);t+=c;w+=c;}out(t,w);}
static void mandel(void){u64 n=256,total=0;for(u64 y=0;y<n;y++){double ci=(double)y*.0078125-1.;for(u64 x=0;x<n;x++){double cr=(double)x*.0078125-1.5,zr=0,zi=0;u64 it=0;while(it<50&&zr*zr+zi*zi<=4){double r=zr,i=zi,t=r*i;zi=t+t+ci;zr=r*r-i*i+cr;it++;}total+=it;}}out(total,total);}
static int cmp(const void*a,const void*b){u64 x=*(const u64*)a,y=*(const u64*)b;return x>y?1:x<y?-1:0;}
static void sort_case(void){u64 n=100000,s=42,h=0,*v=malloc(n*8);for(u64 i=0;i<n;i++){s=lcg(s);v[i]=s;}qsort(v,n,8,cmp);for(u64 i=0;i<n;i++)h=h*31+v[i];free(v);out(h,n);}
static void json(void){FILE*f=fopen("data/payload.json","rb");if(!f)exit(2);fseek(f,0,SEEK_END);u64 bytes=(u64)ftell(f);rewind(f);char*buf=malloc(bytes+1);fread(buf,1,bytes,f);buf[bytes]=0;u64 n=0;for(u64 i=0;i<bytes;i++)if(buf[i]=='{'&&(i==0||buf[i-1]=='['||buf[i-1]==','))n++;free(buf);fclose(f);out(n,bytes);}
int main(int argc,char**argv){if(argc<2)return 2; if(!strcmp(argv[1],"tail-lcg"))tail();else if(!strcmp(argv[1],"jump-lcg"))jump();else if(!strcmp(argv[1],"vector-sum"))vec(0);else if(!strcmp(argv[1],"hoisted-vector-sum"))vec(1);else if(!strcmp(argv[1],"json-count"))json();else if(!strcmp(argv[1],"mandelbrot"))mandel();else if(!strcmp(argv[1],"collatz"))collatz();else if(!strcmp(argv[1],"sort"))sort_case();else return 2;}
