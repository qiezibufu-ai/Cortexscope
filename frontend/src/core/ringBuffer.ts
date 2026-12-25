const BLK=64
export interface RangeStats{min:number;max:number;n:number;sum:number;sq:number}
export class RingBuffer{
 count=0
 version=0
 times:Float64Array
 values:Float32Array|Float64Array
 private readonly numBlocks:number
 private bMin:Float64Array
 private bMax:Float64Array
 private bMinPos:Uint8Array
 private bMaxPos:Uint8Array
 private bSum:Float64Array
 private bSq:Float64Array
 private bValid:Uint16Array
 private bEndTime:Float64Array
 constructor(readonly capacity=200000,readonly useFloat64=false){
  this.times=new Float64Array(capacity)
  this.values=useFloat64?new Float64Array(capacity):new Float32Array(capacity)
  this.numBlocks=Math.ceil(capacity/BLK)
  this.bMin=new Float64Array(this.numBlocks)
  this.bMax=new Float64Array(this.numBlocks)
  this.bMinPos=new Uint8Array(this.numBlocks)
  this.bMaxPos=new Uint8Array(this.numBlocks)
  this.bSum=new Float64Array(this.numBlocks)
  this.bSq=new Float64Array(this.numBlocks)
  this.bValid=new Uint16Array(this.numBlocks)
  this.bEndTime=new Float64Array(this.numBlocks)
  this.bMin.fill(Infinity)
  this.bMax.fill(-Infinity)
 }
 get first(){return Math.max(0,this.count-this.capacity)}
 time(i=this.count-1){return this.times[i%this.capacity]}
 at(i=this.count-1){return this.values[i%this.capacity]}
 clear(){
  this.count=0;this.version++
  this.bMin.fill(Infinity);this.bMax.fill(-Infinity)
  this.bMinPos.fill(0);this.bMaxPos.fill(0)
  this.bSum.fill(0);this.bSq.fill(0);this.bValid.fill(0)
 }
 push(t:number,y:number){
  if(this.count){
   const prev=this.time()
   if(t<prev-1.0)this.clear()
   else if(t<prev)t=prev
  }
  const idx=this.count++
  const pos=idx%this.capacity
  this.times[pos]=t
  this.values[pos]=y
  this.version++
  const b=Math.floor(pos/BLK)
  const rel=pos%BLK
  if(rel===0){
   this.bMin[b]=Infinity;this.bMax[b]=-Infinity
   this.bMinPos[b]=0;this.bMaxPos[b]=0
   this.bSum[b]=0;this.bSq[b]=0;this.bValid[b]=0
  }
  if(Number.isFinite(y)){
   if(y<this.bMin[b]){this.bMin[b]=y;this.bMinPos[b]=rel}
   if(y>this.bMax[b]){this.bMax[b]=y;this.bMaxPos[b]=rel}
   this.bSum[b]+=y
   this.bSq[b]+=y*y
   this.bValid[b]++
  }
  this.bEndTime[b]=t
 }
 lower(t:number){
  let l=this.first,r=this.count
  while(l<r){const m=Math.floor((l+r)/2);if(this.time(m)<t)l=m+1;else r=m}
  return l
 }
 private blockIsClean(i:number,b:number){
  const pos=i%this.capacity
  if(pos%BLK!==0)return false
  if(i+BLK>this.count)return false
  if(pos+BLK>this.capacity)return false
  if(i<this.first)return false
  return this.bEndTime[b]>=this.times[pos]
 }
 rangeStats(start:number,end:number):RangeStats{
  let min=Infinity,max=-Infinity,n=0,sum=0,sq=0
  const cap=this.capacity
  for(let i=this.lower(start);i<this.count;){
   const t=this.times[i%cap]
   if(t>end)break
   const pos=i%cap
   const b=Math.floor(pos/BLK)
   if(this.blockIsClean(i,b)&&this.bEndTime[b]<=end&&this.bValid[b]===BLK){
    if(this.bMin[b]<min)min=this.bMin[b]
    if(this.bMax[b]>max)max=this.bMax[b]
    n+=BLK;sum+=this.bSum[b];sq+=this.bSq[b]
    i+=BLK
    continue
   }
   const v=this.values[pos]
   if(Number.isFinite(v)){
    if(v<min)min=v
    if(v>max)max=v
    n++;sum+=v;sq+=v*v
   }
   i++
  }
  return {min,max,n,sum,sq}
 }
 columns(start:number,end:number,width:number,emit:(x:number,y:number)=>void){
  const span=end-start
  if(span<=0||width<=0)return
  const scale=width/span
  const cap=this.capacity
  let i=this.lower(start)
  while(i<this.count){
   const ti=this.times[i%cap]
   if(ti>end)break
   const firstPos=i%cap
   const firstVal=this.values[firstPos]
   const x=(ti-start)*scale
   if(!Number.isFinite(firstVal)){
    emit(x,NaN)
    i++
    continue
   }
   const bucket=Math.floor(x)
   const bucketEnd=(bucket+1)/scale+start
   let lo=i,hi=i,loVal=firstVal,hiVal=firstVal
   i++
   while(i<this.count){
    const pos=i%cap
    const t=this.times[pos]
    if(t>end||t>=bucketEnd)break
    const b=Math.floor(pos/BLK)
    if(this.blockIsClean(i,b)&&this.bEndTime[b]<bucketEnd&&this.bEndTime[b]<=end&&this.bValid[b]===BLK){
     if(this.bMin[b]<loVal){loVal=this.bMin[b];lo=i+this.bMinPos[b]}
     if(this.bMax[b]>hiVal){hiVal=this.bMax[b];hi=i+this.bMaxPos[b]}
     i+=BLK
     continue
    }
    const v=this.values[pos]
    if(!Number.isFinite(v))break
    if(v<loVal){loVal=v;lo=i}
    if(v>hiVal){hiVal=v;hi=i}
    i++
   }
   if(lo===hi){
    emit(x,loVal)
   }else if(lo<hi){
    emit(x,loVal);emit(x,hiVal)
   }else{
    emit(x,hiVal);emit(x,loVal)
   }
  }
 }
 snapshot(start:number,end:number):RingBuffer{
  const s=this.lower(start)
  let e=s
  while(e<this.count&&this.time(e)<=end)e++
  const len=Math.max(1,e-s)
  const out=new RingBuffer(len,this.useFloat64)
  for(let i=s;i<e;i++)out.push(this.time(i),this.at(i))
  return out
 }
}
