/* MD5 of a string of bytes, for the router's "http-chap" login: the code itself never travels. */
function hexMD5(s){
var K=[],R=[7,12,17,22,5,9,14,20,4,11,16,23,6,10,15,21],n=s.length,w=[],i,j,f,g,t,h=[1732584193,-271733879,-1732584194,271733878],a,b,c,d,o='';
for(i=0;i<64;i++)K[i]=Math.floor(Math.abs(Math.sin(i+1))*4294967296)|0;
for(i=0;i<(((n+8)>>6)+1)*16;i++)w[i]=0;
for(i=0;i<n;i++)w[i>>2]|=(s.charCodeAt(i)&255)<<(i%4*8);
w[n>>2]|=128<<(n%4*8);w[w.length-2]=n*8;
for(i=0;i<w.length;i+=16){a=h[0];b=h[1];c=h[2];d=h[3];
for(j=0;j<64;j++){
if(j<16){f=b&c|~b&d;g=j}else if(j<32){f=d&b|~d&c;g=(5*j+1)%16}else if(j<48){f=b^c^d;g=(3*j+5)%16}else{f=c^(b|~d);g=7*j%16}
t=d;d=c;c=b;f=(a+f+K[j]+w[i+g])|0;g=R[(j>>4)*4+j%4];b=(b+(f<<g|f>>>(32-g)))|0;a=t}
h[0]=(h[0]+a)|0;h[1]=(h[1]+b)|0;h[2]=(h[2]+c)|0;h[3]=(h[3]+d)|0}
for(i=0;i<16;i++)o+=('0'+((h[i>>2]>>>(i%4*8))&255).toString(16)).slice(-2);
return o}
