import {state as s,send,on,specs} from '../core/store'
import type {WorkspaceState,WorkspaceSummary} from '../core/types'
import {esc,icon,q,toast} from './ModalToast'

export function buildWorkspacePayload():WorkspaceState{
 return {
  schemaVersion:2,
  elfPath:s.elfPath||undefined,
  svdPath:s.svdPath||undefined,
  layout:s.layout,
  vars:specs(),
  height:q('#watch').offsetHeight,
  rate:s.rate,
  settings:s.settings,
 }
}

function downloadJson(text:string,filename:string){
 const blob=new Blob([text],{type:'application/json'})
 const a=document.createElement('a')
 a.href=URL.createObjectURL(blob)
 a.download=filename
 a.click()
 setTimeout(()=>URL.revokeObjectURL(a.href),5000)
}

export async function exportWorkspaceFile(name:string,payload:WorkspaceState){
 const clean=(name||'workspace').replace(/[\\/:*?"<>|]/g,'_').trim()||'workspace'
 const filename=clean.endsWith('.json')?clean:`${clean}.json`
 const text=JSON.stringify(payload,null,2)+'\n'
 const api=window.pywebview?.api
 if(api?.save_text_file){
  const saved=await api.save_text_file(filename,text,'CortexScope Workspace (*.json)')
  if(saved)toast(`已导出工作区 → ${saved}`)
  return
 }
 downloadJson(text,filename)
 toast(`已导出工作区：${filename}`)
}

let exportHooked=false
export function initWorkspaceExport(){
 if(exportHooked)return
 exportHooked=true
 on('workspace-export',()=>{
  if(!s.lastExport)return
  const {name,payload}=s.lastExport
  s.lastExport=null
  exportWorkspaceFile(name,payload).catch(err=>toast('导出失败：'+String(err),true))
 })
}

function formatMtime(ts:number):string{
 if(!ts)return ''
 const d=new Date(ts*1000)
 const p=(n:number)=>String(n).padStart(2,'0')
 return `${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function buildMeta(it:WorkspaceSummary):string{
 if(!it.valid)return 'JSON 解析失败 · 可删除清理'
 const parts:string[]=[`${it.var_count} 变量`,`${it.panel_count} 面板`,`${it.rate} Hz`]
 if(it.target)parts.push(it.target)
 if(it.elf_name)parts.push(it.elf_name)
 const tm=formatMtime(it.mtime)
 if(tm)parts.push(tm)
 return parts.join(' · ')
}

export function openSaveWorkspaceModal(){
 send({cmd:'list_workspaces'})
 const d=document.createElement('dialog')
 d.className='ws-save-modal'
 const elfBase=s.elfPath?(s.elfPath.split(/[\\/]/).pop()||s.elfPath):''
 const summary=`当前包含 ${s.watch.length} 个监视变量 · ${s.layout.length} 个面板 · ${s.rate} Hz`+(elfBase?` · ${elfBase}`:'')
 const chipsHtml=s.workspaces.length
  ?`<div class="ws-chips-wrap"><span class="ws-label-sm">覆盖已有：</span><div class="chip-wrap">${s.workspaces.map(n=>`<button type="button" class="expr-chip" data-pick="${esc(n)}">${esc(n)}</button>`).join('')}</div></div>`
  :''
 d.innerHTML=`
  <form>
   <div class="ws-head">
    <h3>保存工作区</h3>
    <button type="button" class="ws-icon-btn" data-act="close" title="关闭">${icon('X',14)}</button>
   </div>
   <label>工作区名称<input required name="name" value="${esc(s.currentWorkspace||'default')}" placeholder="例如：FOC_F1"></label>
   <div class="ws-meta-hint">${esc(summary)}</div>
   ${chipsHtml}
   <div class="ws-foot">
    <button type="button" class="ws-btn" data-act="export">${icon('Download',13)}导出为文件…</button>
    <div class="row ws-foot-right">
     <button type="button" data-act="close">取消</button>
     <button type="submit" class="primary">${icon('Save',13)}保存</button>
    </div>
   </div>
  </form>`
 document.body.append(d)
 d.onclose=()=>d.remove()
 const nameInput=q<HTMLInputElement>('input[name="name"]',d)
 d.querySelectorAll<HTMLButtonElement>('[data-act="close"]').forEach(b=>b.onclick=()=>d.close())
 q('[data-act="export"]',d).onclick=()=>{
  const n=nameInput.value.trim()||'workspace'
  exportWorkspaceFile(n,buildWorkspacePayload()).catch(err=>toast('导出失败：'+String(err),true))
 }
 d.querySelectorAll<HTMLButtonElement>('[data-pick]').forEach(chip=>{
  chip.onclick=()=>{nameInput.value=chip.dataset.pick||'';nameInput.focus();nameInput.select()}
 })
 q<HTMLFormElement>('form',d).onsubmit=e=>{
  e.preventDefault()
  const name=nameInput.value.trim()
  if(!name)return
  send({cmd:'save_workspace',name,payload:buildWorkspacePayload()})
  d.close()
 }
 d.showModal()
 nameInput.focus()
 nameInput.select()
}

export function openWorkspaceManager(){
 send({cmd:'list_workspaces'})
 const d=document.createElement('dialog')
 d.className='ws-modal'
 d.innerHTML=`
  <div class="ws-head">
   <div class="ws-head-title">
    <h3>工作区管理</h3>
    <span class="ws-count" id="wsCount">0</span>
   </div>
   <button type="button" class="ws-icon-btn" data-act="close" title="关闭">${icon('X',14)}</button>
  </div>
  <div class="ws-toolbar">
   <button type="button" class="ws-btn" data-act="import">${icon('Upload',13)}导入文件…</button>
   <button type="button" class="ws-btn" data-act="export-cur">${icon('Download',13)}导出当前</button>
   <label class="ws-opt"><input type="checkbox" id="wsAutoLoad" checked>导入后加载</label>
   <span class="ws-spacer"></span>
   <button type="button" class="ws-icon-btn" data-act="refresh" title="刷新列表">${icon('RefreshCw',13)}</button>
  </div>
  <div class="ws-list" id="wsList"></div>
  <div class="ws-foot">
   <span class="ws-hint">双击行快速加载 · 存储于 ~/.cortexscope/workspaces</span>
   <button type="button" data-act="close">关闭</button>
  </div>`
 document.body.append(d)

 let renamingName=''
 let deletingName=''
 let pendingAutoLoadClose=false

 const listEl=q('#wsList',d)
 const countEl=q('#wsCount',d)
 const autoLoadEl=q<HTMLInputElement>('#wsAutoLoad',d)

 function renderList(){
  const items=s.workspaceItems
  countEl.textContent=String(items.length)
  if(!items.length){
   listEl.innerHTML=`<div class="ws-empty">${icon('FolderOpen',24)}<div>暂无已保存的工作区</div><small>点击右上角「保存」或上方「导入文件…」创建</small></div>`
   return
  }
  const frag=document.createDocumentFragment()
  for(const it of items){
   const row=document.createElement('div')
   const isCurrent=!!s.currentWorkspace&&it.name===s.currentWorkspace
   row.className='ws-row'+(isCurrent?' active':'')+(!it.valid?' invalid':'')

   if(renamingName===it.name){
    row.innerHTML=`
     <div class="ws-rename-box">
      <input type="text" class="ws-rename-input" value="${esc(it.name)}" aria-label="新工作区名称">
      <button type="button" class="ws-icon-btn primary-icon" data-row-act="rename-ok" title="确认重命名">${icon('Check',14)}</button>
      <button type="button" class="ws-icon-btn" data-row-act="rename-cancel" title="取消">${icon('X',14)}</button>
     </div>`
    const inp=q<HTMLInputElement>('.ws-rename-input',row)
    const commit=()=>{
     const next=inp.value.trim()
     if(!next){toast('名称不能为空',true);inp.focus();return}
     renamingName=''
     if(next===it.name){renderList();return}
     send({cmd:'rename_workspace',old_name:it.name,new_name:next})
    }
    const cancel=()=>{renamingName='';renderList()}
    q('[data-row-act="rename-ok"]',row).onclick=commit
    q('[data-row-act="rename-cancel"]',row).onclick=cancel
    inp.onkeydown=e=>{
     if(e.key==='Enter'){e.preventDefault();commit()}
     else if(e.key==='Escape'){e.preventDefault();e.stopPropagation();cancel()}
    }
    frag.append(row)
    queueMicrotask(()=>{inp.focus();inp.select()})
    continue
   }

   const badgeHtml=!it.valid
    ?'<span class="ws-badge err">已损坏</span>'
    :(isCurrent?'<span class="ws-badge">当前</span>':'')

   const actionsHtml=deletingName===it.name
    ?`<div class="ws-confirm-box">
       <button type="button" class="btn-danger" data-row-act="del-ok">确认删除</button>
       <button type="button" data-row-act="del-cancel">取消</button>
      </div>`
    :`<div class="ws-actions">
       <button type="button" class="ws-load-btn" data-row-act="load" ${it.valid?'':'disabled'}>加载</button>
       <button type="button" class="ws-icon-btn" data-row-act="export" title="导出为 JSON" ${it.valid?'':'disabled'}>${icon('Download',13)}</button>
       <button type="button" class="ws-icon-btn" data-row-act="rename" title="重命名">${icon('Pencil',13)}</button>
       <button type="button" class="ws-icon-btn danger-hover" data-row-act="del" title="删除工作区">${icon('Trash2',13)}</button>
      </div>`

   row.innerHTML=`
    <div class="ws-info">
     <div class="ws-title"><span class="ws-name">${esc(it.name)}</span>${badgeHtml}</div>
     <div class="ws-meta">${esc(buildMeta(it))}</div>
    </div>
    ${actionsHtml}`

   row.ondblclick=()=>{
    if(!it.valid||deletingName===it.name)return
    send({cmd:'load_workspace',name:it.name})
    d.close()
   }
   const loadBtn=row.querySelector<HTMLButtonElement>('[data-row-act="load"]')
   if(loadBtn)loadBtn.onclick=()=>{send({cmd:'load_workspace',name:it.name});d.close()}
   const expBtn=row.querySelector<HTMLButtonElement>('[data-row-act="export"]')
   if(expBtn)expBtn.onclick=()=>send({cmd:'export_workspace',name:it.name})
   const renBtn=row.querySelector<HTMLButtonElement>('[data-row-act="rename"]')
   if(renBtn)renBtn.onclick=()=>{deletingName='';renamingName=it.name;renderList()}
   const delBtn=row.querySelector<HTMLButtonElement>('[data-row-act="del"]')
   if(delBtn)delBtn.onclick=()=>{renamingName='';deletingName=it.name;renderList()}
   const delOk=row.querySelector<HTMLButtonElement>('[data-row-act="del-ok"]')
   if(delOk)delOk.onclick=()=>{deletingName='';send({cmd:'delete_workspace',name:it.name})}
   const delCancel=row.querySelector<HTMLButtonElement>('[data-row-act="del-cancel"]')
   if(delCancel)delCancel.onclick=()=>{deletingName='';renderList()}

   frag.append(row)
  }
  listEl.replaceChildren(frag)
 }

 async function handleImport(){
  const auto_load=autoLoadEl.checked
  const api=window.pywebview?.api
  if(api?.pick_workspace_file){
   const p=await api.pick_workspace_file()
   if(!p)return
   pendingAutoLoadClose=auto_load
   send({cmd:'import_workspace',path:p,auto_load})
   return
  }
  const f=document.createElement('input')
  f.type='file'
  f.accept='.json,application/json'
  f.onchange=()=>{
   const file=f.files?.[0]
   if(!file)return
   const reader=new FileReader()
   reader.onload=()=>{
    pendingAutoLoadClose=auto_load
    send({cmd:'import_workspace',filename:file.name,content:String(reader.result||''),auto_load})
   }
   reader.onerror=()=>toast('读取文件失败：'+String(reader.error),true)
   reader.readAsText(file,'utf-8')
  }
  f.click()
 }

 d.querySelectorAll<HTMLButtonElement>('[data-act="close"]').forEach(b=>b.onclick=()=>d.close())
 q('[data-act="refresh"]',d).onclick=()=>send({cmd:'list_workspaces'})
 q('[data-act="import"]',d).onclick=()=>{handleImport().catch(err=>toast('导入失败：'+String(err),true))}
 q('[data-act="export-cur"]',d).onclick=()=>{
  exportWorkspaceFile(s.currentWorkspace||'workspace',buildWorkspacePayload()).catch(err=>toast('导出失败：'+String(err),true))
 }

 const offWs=on('workspaces',renderList)
 const offRestore=on('restore',()=>{
  if(pendingAutoLoadClose){
   pendingAutoLoadClose=false
   d.close()
  }
 })
 d.onclose=()=>{offWs();offRestore();d.remove()}

 renderList()
 d.showModal()
}
