export interface ExprContext{
 t:number
 dt:number
 resolve:(name:string)=>number
}
export type CompiledExpr=((x:number,ctx?:ExprContext)=>number)&{reset:()=>void}
export interface ExprPreset{
 label:string
 expr:string
 wrap?:boolean
 desc:string
}

export const EXPR_PRESETS:ExprPreset[]=[
 {label:'原值',expr:'x',desc:'恢复原始采样值'},
 {label:'一阶低通',expr:'lpf(x, 0.15)',wrap:true,desc:'指数平滑滤波，alpha 越小越平滑'},
 {label:'截止低通',expr:'lpf_hz(x, 5)',wrap:true,desc:'按实际 dt 计算 RC 低通（5 Hz）'},
 {label:'滑动均值',expr:'ma(x, 8)',wrap:true,desc:'8 点窗口移动平均'},
 {label:'中值去毛刺',expr:'median(x, 5)',wrap:true,desc:'5 点中值滤波，有效剔除单点尖峰'},
 {label:'中值+低通',expr:'lpf(median(x, 5), 0.2)',wrap:true,desc:'先去尖峰尖刺再平滑'},
 {label:'高通去直流',expr:'hpf(x, 0.95)',wrap:true,desc:'一阶高通，滤除直流偏置'},
 {label:'12位ADC→V',expr:'adc12(x, 3.3)',desc:'(x / 4095) * 3.3'},
 {label:'微分 d/dt',expr:'diff(x)',wrap:true,desc:'变化率 (x - prev) / dt'},
 {label:'积分 ∫dt',expr:'integ(x)',wrap:true,desc:'梯形法连续积分'},
 {label:'死区',expr:'deadband(x, 0.05)',wrap:true,desc:'绝对值小于 0.05 归零'},
 {label:'限幅',expr:'clamp(x, -10, 10)',wrap:true,desc:'限制到 [-10, 10]'},
 {label:'弧度→角度',expr:'rad2deg(x)',wrap:true,desc:'弧度转角度'},
 {label:'滑动RMS',expr:'rms(x, 32)',wrap:true,desc:'32 点滑动均方根'},
]

type InternalFn=(x:number,ctx?:ExprContext)=>number

const STATELESS:Record<string,{min:number;max:number;fn:(args:number[])=>number}>={
 abs:{min:1,max:1,fn:([a])=>Math.abs(a)},
 sqrt:{min:1,max:1,fn:([a])=>Math.sqrt(a)},
 sin:{min:1,max:1,fn:([a])=>Math.sin(a)},
 cos:{min:1,max:1,fn:([a])=>Math.cos(a)},
 tan:{min:1,max:1,fn:([a])=>Math.tan(a)},
 atan2:{min:2,max:2,fn:([a,b])=>Math.atan2(a,b)},
 min:{min:2,max:16,fn:a=>Math.min(...a)},
 max:{min:2,max:16,fn:a=>Math.max(...a)},
 floor:{min:1,max:1,fn:([a])=>Math.floor(a)},
 ceil:{min:1,max:1,fn:([a])=>Math.ceil(a)},
 round:{min:1,max:1,fn:([a])=>Math.round(a)},
 log:{min:1,max:1,fn:([a])=>Math.log(a)},
 log10:{min:1,max:1,fn:([a])=>Math.log10(a)},
 exp:{min:1,max:1,fn:([a])=>Math.exp(a)},
 pow:{min:2,max:2,fn:([a,b])=>a**b},
 sign:{min:1,max:1,fn:([a])=>a>0?1:a<0?-1:0},
 clamp:{min:3,max:3,fn:([v,lo,hi])=>Math.max(lo,Math.min(hi,v))},
 deadband:{min:2,max:2,fn:([v,th])=>Math.abs(v)<Math.abs(th)?0:v},
 rad2deg:{min:1,max:1,fn:([a])=>a*180/Math.PI},
 deg2rad:{min:1,max:1,fn:([a])=>a*Math.PI/180},
 adc12:{min:1,max:2,fn:([v,vref=3.3])=>v*vref/4095},
 adc16:{min:1,max:2,fn:([v,vref=3.3])=>v*vref/65535},
 map:{min:5,max:5,fn:([v,a,b,c,d])=>b===a?c:c+(v-a)*(d-c)/(b-a)},
 if:{min:3,max:3,fn:([cond,a,b])=>cond?a:b},
}

const STATEFUL_ARITY:Record<string,[number,number]>={
 lpf:[2,2],
 lpf_hz:[2,2],
 hpf:[2,2],
 ma:[2,2],
 median:[2,2],
 diff:[1,1],
 delta:[1,1],
 integ:[1,1],
 rms:[2,2],
 peak:[1,1],
 valley:[1,1],
}

const TOKEN_RE=/(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?|[A-Za-z_]\w*(?:(?:\.|->)\w+|\[\d+\])*|>=|<=|==|!=|\S/g
const CH_REF_RE=/^(?:ch|st)\d+$/i

function makeStateful(name:string,args:InternalFn[],resets:(()=>void)[]):InternalFn{
 if(name==='lpf'){
  let init=false,y=0
  resets.push(()=>{init=false;y=0})
  return (x,ctx)=>{
   const v=args[0](x,ctx),a=Math.max(1e-4,Math.min(1,args[1](x,ctx)))
   if(!Number.isFinite(v))return init?y:NaN
   if(!init){init=true;y=v;return y}
   y=y+a*(v-y)
   return y
  }
 }
 if(name==='lpf_hz'){
  let init=false,y=0
  resets.push(()=>{init=false;y=0})
  return (x,ctx)=>{
   const v=args[0](x,ctx),fc=Math.max(0,args[1](x,ctx))
   if(!Number.isFinite(v))return init?y:NaN
   if(!init){init=true;y=v;return y}
   const dt=ctx?.dt??0
   const k=dt>0&&fc>0?2*Math.PI*fc*dt:0
   const a=k>0?k/(1+k):0.2
   y=y+a*(v-y)
   return y
  }
 }
 if(name==='hpf'){
  let init=false,y=0,prev=0
  resets.push(()=>{init=false;y=0;prev=0})
  return (x,ctx)=>{
   const v=args[0](x,ctx),a=Math.max(0,Math.min(0.99999,args[1](x,ctx)))
   if(!Number.isFinite(v))return init?y:NaN
   if(!init){init=true;prev=v;y=0;return 0}
   y=a*(y+v-prev);prev=v
   return y
  }
 }
 if(name==='ma'){
  let buf:Float64Array|null=null,idx=0,len=0,sum=0,cap=0
  resets.push(()=>{buf=null;idx=0;len=0;sum=0;cap=0})
  return (x,ctx)=>{
   const v=args[0](x,ctx)
   const n=Math.max(1,Math.min(512,Math.round(args[1](x,ctx)||1)))
   if(!Number.isFinite(v))return len?sum/len:NaN
   if(!buf||cap!==n){cap=n;buf=new Float64Array(n);idx=0;len=0;sum=0}
   if(len===n)sum-=buf[idx]
   else len++
   buf[idx]=v;sum+=v;idx=(idx+1)%n
   return sum/len
  }
 }
 if(name==='median'){
  let buf:Float64Array|null=null,idx=0,len=0,cap=0
  resets.push(()=>{buf=null;idx=0;len=0;cap=0})
  return (x,ctx)=>{
   const v=args[0](x,ctx)
   const n=Math.max(1,Math.min(65,Math.round(args[1](x,ctx)||1)))
   if(!Number.isFinite(v))return len?buf![(idx-1+cap)%cap]:NaN
   if(!buf||cap!==n){cap=n;buf=new Float64Array(n);idx=0;len=0}
   buf[idx]=v;idx=(idx+1)%n;if(len<n)len++
   const s=Array.from(buf.subarray(0,len)).sort((a,b)=>a-b)
   const mid=len>>1
   return len&1?s[mid]:0.5*(s[mid-1]+s[mid])
  }
 }
 if(name==='diff'){
  let init=false,prev=0
  resets.push(()=>{init=false;prev=0})
  return (x,ctx)=>{
   const v=args[0](x,ctx)
   if(!Number.isFinite(v))return NaN
   if(!init){init=true;prev=v;return 0}
   const dt=ctx?.dt??0
   const out=dt>0?(v-prev)/dt:0
   prev=v
   return out
  }
 }
 if(name==='delta'){
  let init=false,prev=0
  resets.push(()=>{init=false;prev=0})
  return (x,ctx)=>{
   const v=args[0](x,ctx)
   if(!Number.isFinite(v))return NaN
   if(!init){init=true;prev=v;return 0}
   const out=v-prev;prev=v
   return out
  }
 }
 if(name==='integ'){
  let init=false,prev=0,acc=0
  resets.push(()=>{init=false;prev=0;acc=0})
  return (x,ctx)=>{
   const v=args[0](x,ctx)
   if(!Number.isFinite(v))return init?acc:NaN
   if(!init){init=true;prev=v;acc=0;return 0}
   const dt=ctx?.dt??0
   if(dt>0)acc+=0.5*(prev+v)*dt
   prev=v
   return acc
  }
 }
 if(name==='rms'){
  let buf:Float64Array|null=null,idx=0,len=0,sq=0,cap=0
  resets.push(()=>{buf=null;idx=0;len=0;sq=0;cap=0})
  return (x,ctx)=>{
   const v=args[0](x,ctx)
   const n=Math.max(2,Math.min(512,Math.round(args[1](x,ctx)||2)))
   if(!Number.isFinite(v))return len?Math.sqrt(Math.max(0,sq/len)):NaN
   if(!buf||cap!==n){cap=n;buf=new Float64Array(n);idx=0;len=0;sq=0}
   if(len===n)sq-=buf[idx]
   else len++
   const v2=v*v
   buf[idx]=v2;sq+=v2;idx=(idx+1)%n
   return Math.sqrt(Math.max(0,sq/len))
  }
 }
 if(name==='peak'){
  let init=false,m=-Infinity
  resets.push(()=>{init=false;m=-Infinity})
  return (x,ctx)=>{
   const v=args[0](x,ctx)
   if(!Number.isFinite(v))return init?m:NaN
   if(!init||v>m){init=true;m=v}
   return m
  }
 }
 // valley
 let init=false,m=Infinity
 resets.push(()=>{init=false;m=Infinity})
 return (x,ctx)=>{
  const v=args[0](x,ctx)
  if(!Number.isFinite(v))return init?m:NaN
  if(!init||v<m){init=true;m=v}
  return m
 }
}

export function compile(source:string,knownVars?:Iterable<string>):CompiledExpr{
 const trimmed=(source||'').trim()
 if(!trimmed)throw Error('公式错误 · 缺少表达式')
 const tokens=trimmed.match(TOKEN_RE)||[]
 const knownLower=knownVars?new Set(Array.from(knownVars,v=>v.toLowerCase())):null
 const resets:(()=>void)[]=[]
 let i=0

 function take(t:string){if(tokens[i]===t){i++;return true}return false}
 function error(msg?:string):never{throw Error(msg||'公式错误 · '+(tokens[i-1]||'缺少表达式'))}

 function atom():InternalFn{
  if(take('(')){const v=comparison();if(!take(')'))error('公式错误 · 缺少右括号 )');return v}
  const raw=tokens[i++]
  if(raw===undefined)error('公式错误 · 缺少操作数')
  const t=raw.toLowerCase()
  if(t==='val'||t==='x')return x=>x
  if(t==='pi')return ()=>Math.PI
  if(t==='e')return ()=>Math.E
  if(t==='t')return (_x,ctx)=>ctx?.t??0
  if(t==='dt')return (_x,ctx)=>ctx?.dt??0
  if(/^(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(raw)){const n=+raw;return ()=>n}

  if(take('(')){
   const args:InternalFn[]=[]
   if(!take(')')){
    args.push(comparison())
    while(take(','))args.push(comparison())
    if(!take(')'))error('公式错误 · 缺少右括号 )')
   }
   if(Object.hasOwn(STATELESS,t)){
    const spec=STATELESS[t]
    if(args.length<spec.min||args.length>spec.max)error(`参数数量错误 · ${raw}() 需要 ${spec.min}–${spec.max} 个参数`)
    return (x,ctx)=>spec.fn(args.map(a=>a(x,ctx)))
   }
   if(Object.hasOwn(STATEFUL_ARITY,t)){
    const [mn,mx]=STATEFUL_ARITY[t]
    if(args.length<mn||args.length>mx)error(`参数数量错误 · ${raw}() 需要 ${mn}–${mx} 个参数`)
    return makeStateful(t,args,resets)
   }
   error(`未知函数 · ${raw}()`)
  }

  // Variable reference (other watched variables or CH#/ST#)
  if(/^[A-Za-z_]\w*(?:(?:\.|->)\w+|\[\d+\])*$/.test(raw)){
   if(knownLower&&!knownLower.has(t)&&!CH_REF_RE.test(raw)){
    error(`未知变量 · ${raw}`)
   }
   return (_x,ctx)=>ctx?ctx.resolve(raw):NaN
  }
  error()
 }

 function power():InternalFn{
  if(take('+'))return power()
  if(take('-')){const a=power();return (x,ctx)=>-a(x,ctx)}
  const a=atom()
  if(!take('^'))return a
  const b=power()
  return (x,ctx)=>a(x,ctx)**b(x,ctx)
 }

 function product():InternalFn{
  let v=power()
  while(tokens[i]==='*'||tokens[i]==='/'||tokens[i]==='%'){
   const a=v,op=tokens[i++],b=power()
   v=op==='*'?((x,ctx)=>a(x,ctx)*b(x,ctx)):op==='/'?((x,ctx)=>a(x,ctx)/b(x,ctx)):((x,ctx)=>a(x,ctx)%b(x,ctx))
  }
  return v
 }

 function sum():InternalFn{
  let v=product()
  while(tokens[i]==='+'||tokens[i]==='-'){
   const a=v,op=tokens[i++],b=product()
   v=op==='+'?((x,ctx)=>a(x,ctx)+b(x,ctx)):((x,ctx)=>a(x,ctx)-b(x,ctx))
  }
  return v
 }

 function comparison():InternalFn{
  let v=sum()
  while(tokens[i]==='>'||tokens[i]==='<'||tokens[i]==='>='||tokens[i]==='<='||tokens[i]==='=='||tokens[i]==='!='){
   const a=v,op=tokens[i++],b=sum()
   if(op==='>')v=(x,ctx)=>a(x,ctx)>b(x,ctx)?1:0
   else if(op==='<')v=(x,ctx)=>a(x,ctx)<b(x,ctx)?1:0
   else if(op==='>=')v=(x,ctx)=>a(x,ctx)>=b(x,ctx)?1:0
   else if(op==='<=')v=(x,ctx)=>a(x,ctx)<=b(x,ctx)?1:0
   else if(op==='==')v=(x,ctx)=>a(x,ctx)===b(x,ctx)?1:0
   else v=(x,ctx)=>a(x,ctx)!==b(x,ctx)?1:0
  }
  return v
 }

 const inner=comparison()
 if(i!==tokens.length)error()
 const out=((x:number,ctx?:ExprContext)=>inner(x,ctx)) as CompiledExpr
 out.reset=()=>{for(const r of resets)r()}
 return out
}
