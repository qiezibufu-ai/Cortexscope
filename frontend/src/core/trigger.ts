import type {RingBuffer} from './ringBuffer'
export class Trigger{
 next=0
 armed=false
 hit?:number
 pending?:number
 rearm(b?:RingBuffer){this.next=b?.count||0;this.armed=false;this.hit=this.pending=undefined}
 scan(b:RingBuffer,mode:string,edge:string,level:number,hyst:number,post:number){
 if(b.count<this.next)this.rearm()
 if(mode==='Single'&&this.hit!==undefined)return this.hit
 const sign=edge==='Rising'?1:-1
 for(let i=Math.max(this.next,b.first);i<b.count;i++){
 const v=(b.at(i)-level)*sign
 if(v<=-hyst&&v<0)this.armed=true
 if(this.armed&&v>=hyst){this.armed=false;if(this.pending===undefined)this.pending=b.time(i)}
 if(this.pending!==undefined&&b.time(i)>=this.pending+post){this.hit=this.pending;this.pending=undefined;if(mode==='Single')break}
 }
 this.next=b.count
 return mode==='Auto'&&this.hit!==undefined&&b.time()-this.hit>post*2+.1?undefined:this.hit
 }
}