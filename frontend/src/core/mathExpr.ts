type Fn=(x:number)=>number
const funcs:Record<string,(...args:number[])=>number>={abs:Math.abs,sqrt:Math.sqrt,sin:Math.sin,cos:Math.cos,tan:Math.tan,atan2:Math.atan2,min:Math.min,max:Math.max,floor:Math.floor,ceil:Math.ceil,round:Math.round,log:Math.log}
export function compile(source:string):Fn{
 const tokens=source.match(/(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?|[a-z]\w*|\S/gi)||[]
 let i=0
 function take(t:string){if(tokens[i]===t){i++;return true}return false}
 function error():never{throw Error('公式错误 · '+(tokens[i-1]||'缺少表达式'))}
 function atom():Fn{
 if(take('(')){const v=sum();if(!take(')'))error();return v}
 const raw=tokens[i++],t=(raw||'').toLowerCase()
 if(t==='val'||t==='x')return x=>x
 if(t==='pi'||t==='e')return ()=>t==='pi'?Math.PI:Math.E
 if(raw!==undefined&&Number.isFinite(+raw)){const n=+raw;return ()=>n}
 if(!Object.hasOwn(funcs,t)||!take('('))error()
 const args=[sum()];while(take(','))args.push(sum())
 if(!take(')')||(!['min','max'].includes(t)&&args.length!==funcs[t].length))error()
 const f=funcs[t];return args.length===1?x=>f(args[0](x)):x=>f(...args.map(a=>a(x)))
 }
 function power():Fn{if(take('+'))return power();if(take('-')){const a=power();return x=>-a(x)}const a=atom();if(!take('^'))return a;const b=power();return x=>a(x)**b(x)}
 function product(){let v=power();while(['*','/'].includes(tokens[i])){const a=v,op=tokens[i++],b=power();v=op==='*'?x=>a(x)*b(x):x=>a(x)/b(x)}return v}
 function sum(){let v=product();while(['+','-'].includes(tokens[i])){const a=v,op=tokens[i++],b=product();v=op==='+'?x=>a(x)+b(x):x=>a(x)-b(x)}return v}
 const result=sum();if(i!==tokens.length)error();return result
}