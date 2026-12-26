function median(a,b,c) {
    return a>b ? (c>a ? a : (c>b ? c : b)) : (c>b ? b : (c>a ? c : a))
}
BEGIN { stage[4]="parse"; stage[5]="walk"; stage[6]="serialize" }
FNR==1 { sample=round++ }
{
    for (i=4;i<=6;i++) {
        ns[$1,i,sample]=$i
        if (sample==2) {
            t=median(ns[$1,i,0],ns[$1,i,1],$i)
            bytes=i==6 ? $7 : $2
            printf "%s %s %s %.3f %.2f %.5f\n",engine,$1,stage[i],t/1e6,1000*bytes/t,bytes/t
        }
    }
}
