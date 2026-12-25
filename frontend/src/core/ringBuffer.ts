export class RingBuffer{
 count=0
 times:Float64Array
 values:Float32Array
 constructor(readonly capacity=200000){this.times=new Float64Array(capacity);this.values=new Float32Array(capacity)}
 get first(){return Math.max(0,this.count-this.capacity)}
 time(i=this.count-1){return this.times[i%this.capacity]}
 at(i=this.count-1){return this.values[i%this.capacity]}
 push(t:number,y:number){if(this.count&&t<this.time())this.count=0;const i=this.count++%this.capacity;this.times[i]=t;this.values[i]=y}
 lower(t:number){let l=this.first,r=this.count;while(l<r){const m=Math.floor((l+r)/2);if(this.time(m)<t)l=m+1;else r=m}return l}
 columns(start:number,end:number,width:number,emit:(x:number,y:number)=>void){
 const scale=width/(end-start)
 for(let i=this.lower(start);i<this.count&&this.time(i)<=end;){
 const x=(this.time(i)-start)*scale;let lo=i,hi=i
 i++
 while(i<this.count&&(this.time(i)-start)*scale<Math.floor(x)+1&&this.time(i)<=end&&Number.isFinite(this.at(i))){
 if(this.at(i)<this.at(lo))lo=i;if(this.at(i)>this.at(hi))hi=i;i++}
 emit(x,this.at(Math.min(lo,hi)));if(lo!==hi)emit(x,this.at(Math.max(lo,hi)))
 }
 }
}