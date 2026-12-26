import type {RingBuffer} from './ringBuffer'
export class Trigger{
 next=0
 armed=false
 hit?:number
 pending?:number
 prevT?:number
 prevY?:number
 lastHitTime=-Infinity
 state:'LIVE'|'AUTO'|'ARMED'|'WAIT'|'TRIG'='AUTO'
 rearm(b?:RingBuffer){
  this.next=b?.count||0
  this.armed=false
  this.hit=this.pending=undefined
  this.prevT=this.prevY=undefined
  this.lastHitTime=-Infinity
  this.state='ARMED'
 }
 scan(b:RingBuffer,mode:string,edge:string,level:number,hyst:number,post:number,holdoff=0){
  if(b.count<this.next)this.rearm(b)
  if(mode==='Single'&&this.hit!==undefined){this.state='TRIG';return this.hit}
  const sign=edge==='Rising'?1:-1
  const h=Math.abs(hyst)
  const ho=Math.max(0,holdoff)
  const thr=level+sign*h
  for(let i=Math.max(this.next,b.first);i<b.count;i++){
   const y=b.at(i)
   if(!Number.isFinite(y))continue
   const t=b.time(i)
   const v=(y-level)*sign
   if(this.pending===undefined){
    if(t-this.lastHitTime<ho){
     this.prevT=t;this.prevY=y
     continue
    }
    if(v<=-h&&v<0)this.armed=true
    if(this.armed&&v>=h){
     this.armed=false
     if(this.prevT!==undefined&&this.prevY!==undefined&&y!==this.prevY){
      const frac=Math.max(0,Math.min(1,(thr-this.prevY)/(y-this.prevY)))
      this.pending=this.prevT+frac*(t-this.prevT)
     }else{
      this.pending=t
     }
     this.state='WAIT'
    }
   }
   this.prevT=t;this.prevY=y
   if(this.pending!==undefined&&t>=this.pending+post){
    this.hit=this.pending
    this.lastHitTime=t
    this.pending=undefined
    this.state='TRIG'
    if(mode==='Single')break
   }
  }
  this.next=b.count
  if(mode==='Auto'){
   const autoTimeout=Math.min(post*2+.1,post+1.5)
   if(this.hit!==undefined&&b.count&&b.time()-this.hit<=autoTimeout){
    this.state='TRIG'
    return this.hit
   }
   this.state=this.pending!==undefined?'WAIT':'AUTO'
   return undefined
  }
  if(this.hit!==undefined&&b.count&&this.hit<b.time(b.first)){
   this.hit=undefined
  }
  this.state=this.pending!==undefined?'WAIT':this.hit!==undefined?'TRIG':'ARMED'
  return this.hit
 }
}
