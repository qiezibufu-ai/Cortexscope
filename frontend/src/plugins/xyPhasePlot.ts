import type {PluginManifest} from '../core/types'
import {find} from '../core/store'
import {themeColors} from '../core/theme'
import {chart,trail,grid,line,text} from './common'
export const xy:PluginManifest={kind:'xy',title:'XY · Phase Plot',description:'李萨如图与 Clarke α-β 变换',create(root,p){
 const {tools,pick,select,life}=chart(root,p)
 return life(()=>tools.innerHTML=pick('x',0,'X')+pick('y',1,'Y')+select('mode',['XY','Clarke']),(c,w,h)=>{
 grid(c,w,h);const x=find(p.x)?.buf,y=find(p.y)?.buf
 if(!x||!y)return
 let m=1e-9;const pts:number[][]=[]
 for(let i=Math.min(x.count,y.count,1500);i>0;i--){
 const a=x.at(x.count-i),b=y.at(y.count-i),v=p.mode==='Clarke'?(a+2*b)/Math.sqrt(3):b
 if(Number.isFinite(a+v)){pts.push([a,v]);m=Math.max(m,Math.abs(a),Math.abs(v))}}
 const k=Math.min(w,h)*.45/m
 line(c,themeColors.gridMid,w/2,0,w/2,h);text(c,'± '+m.toPrecision(4),8,17)
 trail(c,pts.map(([a,b])=>[w/2+a*k,h/2-b*k]),themeColors.green)
 })
}}