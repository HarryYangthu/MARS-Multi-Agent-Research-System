;(()=>{
 const create=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined)e.textContent=text;return e}
 const paths={next:'m9 5 7 7-7 7',prev:'m15 5-7 7 7 7',close:'m6 6 12 12M6 18 18 6',enter:'M4 12h16m-7-7 7 7-7 7',back:'M20 12H4m7-7-7 7 7 7',copy:'M8 8h12v13H8zM15 5V3H4v13h1',box:'m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10',empty:'M3 14l4-9h10l4 9v5H3zM3 14h6l1.5 2h3L15 14h6',ok:'m4 13 5 5 11-12'}
 const icon=(name,size=16)=>'<svg width="'+size+'" height="'+size+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+paths[name]+'"/></svg>'
 // Mount on the workbench when embedded so its floating director cannot cover the receipt.
 const host=window.frameElement?.closest('.system-view')?window.parent.document:document
 const skin=host===document?null:document.querySelector('#node-style').cloneNode(true)
 if(skin)host.head.append(skin)
 const dlg=create('dialog');dlg.id='nodeInspector';dlg.setAttribute('aria-labelledby','nrTitle')
 dlg.innerHTML='<div class="nr-head"><button id="nrBack" class="nr-border" hidden>'+icon('back')+'返回</button><div class="nr-glyph">'+icon('box',19)+'</div><h2 id="nrTitle"></h2><div class="nr-steps"><button class="nr-border" id="nrPrev" aria-label="上一次调用" title="上一次调用">'+icon('prev',14)+'</button><select id="nrCall" class="nr-mainselect" aria-label="选择调用"></select><button class="nr-border" id="nrNext" aria-label="下一次调用" title="下一次调用">'+icon('next',14)+'</button></div><div class="nr-right"><div class="nr-format"><button id="nrRead" aria-pressed="true">排版</button><button id="nrRaw" aria-pressed="false">原文</button></div><button id="nrClose" aria-label="关闭详情" title="关闭详情 · Esc" autofocus>'+icon('close',20)+'</button></div></div><div class="nr-layout"><div class="nr-pane"><div class="nr-panehead"><span class="nr-h" id="nrL">装载后的上下文</span><div class="nr-action"><select class="nr-jump" aria-label="定位消息" hidden></select><button id="nrLC" aria-label="复制上下文" title="复制上下文原文">'+icon('copy')+'</button></div></div><div class="nr-scroll" role="region" aria-labelledby="nrL" tabindex="0" id="nrLeft"></div></div><div class="nr-pane nr-out"><div class="nr-panehead"><span class="nr-h" id="nrR">下游收到的产物</span><select class="nr-recv" aria-label="选择接收节点"></select><div class="nr-action"><button class="nr-go" aria-label="进入接收节点" title="进入接收节点并定位原文">进入 '+icon('enter',14)+'</button><button id="nrRC" aria-label="复制产物" title="复制产物原文">'+icon('copy')+'</button></div></div><div class="nr-scroll" role="region" aria-labelledby="nrR" tabindex="0" id="nrRight"></div></div></div>'
 host.body.append(dlg)
 if(skin)window.addEventListener('pagehide',()=>{dlg.close();dlg.remove();skin.remove()},{once:true})
 const q=s=>dlg.querySelector(s),call=q('#nrCall'),recv=q('.nr-recv'),left=q('#nrLeft'),right=q('#nrRight'),jump=q('.nr-jump'),go=q('.nr-out .nr-go'),back=q('#nrBack'),prev=q('#nrPrev'),next=q('#nrNext')
 let serial=0,raw=false,index=null,runid='',state={},history=[]
 let loadingIndex=null,loadedStamp=''
 const study=()=>[PID,RUN,DRAFT||''].join('/')
 const receiptParams=()=>new URLSearchParams(RUN?{run:RUN}:{draft:DRAFT||''})
 function catalogue(force=false){
  const key=study()
  if(!RUN&&!DRAFT)return Promise.resolve({menus:{},items:{}})
  const stamp=key+'/'+(T?.last||0)+'/'+(T?.items?.length||0)+'/'+(T?.state?.rounds||0)
  if(!force&&index&&runid===key&&loadedStamp===stamp)return Promise.resolve(index)
  if(loadingIndex?.stamp===stamp)return loadingIndex.promise
  const promise=j('/api/sysview/receipts?'+receiptParams()).then(data=>{
   if(study()!==key||!data?.menus)return null
   index=data;runid=key;loadedStamp=stamp
   document.dispatchEvent(new CustomEvent('receipts-ready',{detail:data}))
   return data
  }).catch(()=>null).finally(()=>{if(loadingIndex?.promise===promise)loadingIndex=null})
  loadingIndex={stamp,promise}
  return promise
 }
 function title(box){
  const [kind,id]=box.split(':')
  return (kind==='o'?PRODS.find(p=>p[0]===id)?.[2]:kind==='p'?STAGES.find(a=>a[0]===id)?.[1]:kind==='x'?({director:'主控',orchestrator:'编排器'}[id]):id==='rq'?'调研问题':NODE_NAME[id])||'节点详情'
 }
 function label(m,full=false,time=false){
  const node=title('n:'+m.node)
  let tag=m.label
  if(tag.endsWith(' · '+node))tag=tag.slice(0,-(node.length+3))
  if(tag.startsWith(node+' · '))tag=tag.slice(node.length+3)
  if(m.node==='critique'&&tag.includes(' · 同行 · '))tag=tag.replace(' · 同行 · ',' 质询 ')
  return [full?node:'',tag,time&&m.t?m.t:''].filter(Boolean).join(' · ')
 }
 function empty(pane,text){
  const d=create('div','nr-empty');d.innerHTML=icon('empty',23);d.append(create('span',null,text));pane.replaceChildren(d)
 }
 function jsonText(s){
  if(!/^\s*[\[{]/.test(s))return null
  try{JSON.parse(s)}catch(_){return null}
  // Retain the original numeric tokens, strings, escapes, property order and duplicate keys.
  const chunks=[];let n=0,last=''
  for(const [t] of s.matchAll(/"(?:\\.|[^"\\])*"|[^\s{}\[\],:"]+|[{}\[\],:]/g)){
   if(t==='{'||t==='['){if(last==='{'||last==='[')chunks.push('\n'+'  '.repeat(n));chunks.push(t);n++}
   else if(t==='}'||t===']'){n--;if(last!=='{'&&last!=='[')chunks.push('\n'+'  '.repeat(n));chunks.push(t)}
   else if(t===',')chunks.push(',\n'+'  '.repeat(n))
   else if(t===':')chunks.push(': ')
   else{if(last==='{'||last==='[')chunks.push('\n'+'  '.repeat(n));chunks.push(t)}
   last=t
  }
  return chunks.join('')
 }
 function pretty(pre,s){
  if(raw||s.length>400000){pre.append(s);return}
  const json=jsonText(s)
  if(json!==null){pre.classList.add('nr-code');s=json}
  else if(s.split('\n',2).length>1)s=s.split('\n').map(z=>z.length>92&&z.length<46000?jsonText(z)??z:z).join('\n')
  const token=/^#{1,5} [^\n]{1,130}$|^\[[^\]\n]{1,160}\]$|"(?:\\.|[^"\\\n]){1,110}"(?=\s*:)|\b(?:true|false|null)\b|^-?\d+(?:\.\d+)?(?=,?$)/gm
  let cursor=0,n=0
  for(const m of s.matchAll(token)){
   if(n++>4200)break
   const word=m[0];pre.append(s.slice(cursor,m.index),create('span',word[0]==='#'?'nr-field':word[0]==='['?'nr-entry':word[0]==='"'?'nr-key':'nr-numeric',word));cursor=m.index+word.length
  }
  pre.append(s.slice(cursor))
 }
 function draw(pane,rows,reason,target){
  pane.replaceChildren();pane.scrollTop=0
  if(!rows.length){empty(pane,reason);return}
  let anchor=null
  for(const [i,b] of rows.entries()){
   const art=create('article'),head=create('div','nr-sectionTitle'),pre=create('pre')
   head.append(create('span','nr-role',b.label||String(i+1)))
   art.append(head,pre);pane.append(art)
   const text=b.text
   const exact=target?.blocks?.filter(a=>a.text&&text.includes(a.text)).sort((a,c)=>text.indexOf(a.text)-text.indexOf(c.text))
   if(target?.span&&i===0){
    const [start,nChars]=target.span,units=Array.from(text),offset=units.slice(0,start).join('').length,length=units.slice(start,start+nChars).join('').length
    pretty(pre,text.slice(0,offset))
    const mark=create('mark','nr-highlight')
    pretty(mark,text.slice(offset,offset+length));pre.append(mark)
    pretty(pre,text.slice(offset+length));anchor=mark
   }else if(exact?.length){
    let pos=0
    for(const item of exact){
     const offset=text.indexOf(item.text,pos)
     if(offset<0)continue
     if(offset>pos)pretty(pre,text.slice(pos,offset))
     const mark=create('mark','nr-highlight');pretty(mark,item.text);pre.append(mark)
     if(!anchor)anchor=mark
     pos=offset+item.text.length
    }
    if(pos<text.length)pretty(pre,text.slice(pos))
   }else if(target?.field&&text.includes('"'+target.field+'"')){
    const offset=text.indexOf('"'+target.field+'"'),m=create('mark','nr-highlight','"'+target.field+'"')
    pretty(pre,text.slice(0,offset));pre.append(m);pretty(pre,text.slice(offset+target.field.length+2));if(!anchor)anchor=m
   }else pretty(pre,text)
  }
  if(anchor){pane.scrollTop=Math.max(0,anchor.getBoundingClientRect().top-pane.getBoundingClientRect().top-62)}
 }
 function opt(parent,value,txt){
  const o=create('option',null,txt);o.value=String(value);parent.append(o)
 }
 function changeDest(){
  const out=state.data?.out||[],to=out[+recv.value]
  recv.title=recv.selectedOptions[0]?.text||''
  state.dest=to?Number(recv.value):-1
  go.hidden=q('#nrRC').hidden=!to
  const reason=state.data?.emptyOut||(state.box==='n:finish'&&call.selectedIndex===call.options.length-1?'最终节点，未记录后续交接':'没有可核实的下游接收记录')
  draw(right,to?.blocks||[],reason)
 }
 function render(){
  const d=state.data
  if(!d)return
  const m=index.items[state.id]
  q('#nrL').textContent=d.source?'装载后的上下文':d.finalMaterial?'最终装载到「'+title('n:'+m.node)+'」的资料':
   m.key.startsWith('v')?'程序收到的评测输入':m.key.startsWith('a')?'实际调用参数':
   m.key.startsWith('g')?'实际收到的审批内容':'装载后的上下文'
  q('#nrR').textContent='下游收到的产物'
  q('#nrLC').hidden=!d.input.length
  jump.replaceChildren();jump.hidden=d.input.length<2
  opt(jump,-1,'定位消息 · '+d.input.length)

  recv.replaceChildren();recv.hidden=!d.out.length
  const groups=new Map()
  for(const [i,v] of d.out.entries()){
   const item=index.items[v.dst],id=v.box||'n:'+item.node
   let group=groups.get(id)
   if(!group){group=create('optgroup');group.label=title(id);groups.set(id,group);recv.append(group)}
   opt(group,i,v.box?title(id):label(item,true,false))
  }
  if(d.out.length)recv.value=String(Math.max(0,state.dest||0))
  draw(left,d.input,d.emptyIn||'本次未记录装载后的输入',state.anchor)
  state.jumps=[]
  for(const [i,b] of d.input.entries()){
   const a=left.children[i]
   const first=b.text.trim().split('\n',1)[0].trim()
   const name=b.label+(/^\d+/.test(b.label)&&first.length>1?'　'+first.slice(0,28):'')
   opt(jump,state.jumps.length,name)
   state.jumps.push(a)
   if(d.input.length>12)continue
   const anchors=[...a.querySelectorAll('.nr-entry,.nr-field')]
   for(const e of anchors){
    const t=e.textContent.trim()
    if(t.length<3||t.length>98||/^#{3,}/.test(t)||/^\[.\]$/.test(t))continue
    if(!/^#|^\[[^\]]+ [^\]]+\]/.test(t)||t===first)continue
    opt(jump,state.jumps.length,'　　'+t.replace(/^#{1,3} |^\[|\]$/g,''))
    state.jumps.push(e)
   }
  }
  jump.hidden=state.jumps.length<2
  changeDest()
  if(state.pos){[left.scrollTop,right.scrollTop]=state.pos;state.pos=null}
 }
 function loading(){
  for(const s of ['.nr-recv','.nr-jump','.nr-out .nr-go','#nrLC','#nrRC'])q(s).hidden=true
  q('#nrR').textContent='下游收到的产物'
  q('#nrL').textContent='装载后的上下文'
  empty(left,'正在读取…');empty(right,'正在读取…')
 }
 function resetView(){q('.nr-steps').hidden=true;q('.nr-format').hidden=true}
 function missing(t,u){
  resetView();empty(left,t);empty(right,u||'本次未记录下游接收内容')
 }
 async function pick(id,dest=0,anchor=null,pos=null){
  const tick=++serial
  state={box:state.box,id,dest,anchor,pos,run:RUN}
  loading();call.value=id
  prev.disabled=call.selectedIndex<=0;next.disabled=call.selectedIndex>=call.options.length-1
  call.title=call.selectedOptions[0]?.text||''
  const params=receiptParams();params.set('id',id);params.set('box',state.box)
  const data=await j('/api/sysview/receipts?'+params).catch(()=>null)
  if(tick!==serial||state.run!==RUN)return
  if(!data){empty(left,'读取失败，请重新打开');empty(right,'读取失败，请重新打开');return}
  state.data=data;render()
 }
 function choose(ids,box){
  const x=VIEW[CUR]
  const here=ids.find(id=>{const m=index.items[id];return (m.i!=null&&m.i===x?.i&&x?.kind==='llm')||(m.act&&m.act===x?.act)})
  if(here)return here
  const has=id=>index.items[id].n>0
  if(box==='n:change'||box==='o:nextchange')return ids.find((id,i)=>has(id)&&!(/分段 1|草稿/.test(index.items[id].label))&&!index.items[ids[i+1]]?.label.includes('修复'))||ids.find(has)||ids[0]
  if(box==='n:propose')return ids.find(id=>has(id)&&!/分段 1|草稿/.test(index.items[id].label))||ids.find(has)||ids[0]
  if(box==='n:judge')return ids.find(id=>has(id)&&/strong|fast/.test(index.items[id].label))||ids.find(has)||ids[0]
  if(box==='n:finish'||box==='o:report')return ids[ids.length-1]
  return ids.find(has)||ids[0]
 }
 async function openBox(box,id,dest,anchor,pos){
  stopPlay()
  const tick=++serial
  state={box,run:RUN}
  if(!dlg.open)dlg.showModal()
  q('#nrTitle').textContent=title(box)
  back.hidden=!history.length
  resetView();loading()
  const r=study()
  const data=await catalogue(!history.length&&(!!DRAFT||['running','waiting_model'].includes(T?.state?.task_state)))
  if(tick!==serial||study()!==r)return
  if(!data){missing('读取记录失败，请重新打开','暂时无法读取');return}
  index=data
  const ids=index.menus[box]||[]
  if(!ids.length){
   const emptySource='来源框没有单独的上游输入记录'
   const emptyInput=DRAFT?'研究尚未启动，此框还没有输入':'本次研究没有该节点的独立输入记录'
   missing(box.startsWith('c:')?emptySource:emptyInput,box.startsWith('c:')?'此来源没有实际装载的片段':DRAFT?'尚未交给下游':'本次未记录下游接收内容')
   return
  }
  q('.nr-steps').hidden=q('.nr-format').hidden=false
  call.replaceChildren()
  const full=/^[pcx]:/.test(box)||box==='n:rq'
  for(const key of ids)opt(call,key,label(index.items[key],full,true))
  prev.hidden=next.hidden=ids.length===1
  const chosen=ids.includes(id)?id:choose(ids,box)
  await pick(chosen,dest,anchor,pos)
 }
 function mode(v){
  if(raw===v)return
  const old=[left,right].map(p=>[...p.children].map(el=>el.getBoundingClientRect().top-p.getBoundingClientRect().top).findLastIndex(y=>y<=4))
  raw=v;dlg.classList.toggle('raw-view',raw)
  q('#nrRaw').setAttribute('aria-pressed',String(raw));q('#nrRead').setAttribute('aria-pressed',String(!raw))
  render()
  if(!state.anchor)for(const [i,p] of [left,right].entries())if(old[i]>0)jumpTo(p,old[i])
 }
 function jumpTo(p,i){const a=p.children[i];if(a)p.scrollTop+=a.getBoundingClientRect().top-p.getBoundingClientRect().top}
 async function copy(b,blocks){
  if(!blocks)return
  try{await navigator.clipboard.writeText(blocks.map(row=>row.text).join('\n\n'));b.innerHTML=icon('ok')}
  catch(e){b.textContent='请手动复制'}
  setTimeout(()=>{b.innerHTML=icon('copy')},1500)
 }
 q('#nrLC').onclick=()=>copy(q('#nrLC'),state.data?.input)
 q('#nrRC').onclick=()=>copy(q('#nrRC'),state.data?.out?.[state.dest]?.blocks)
 q('#nrRaw').onclick=()=>mode(true);q('#nrRead').onclick=()=>mode(false)
 jump.onchange=()=>{
  const e=state.jumps[Number(jump.value)]
  if(e)left.scrollTop+=e.getBoundingClientRect().top-left.getBoundingClientRect().top-(e.tagName==='ARTICLE'?0:54)
  jump.value='-1'
 }
 prev.onclick=()=>{if(!prev.disabled)pick(call.options[call.selectedIndex-1].value)}
 next.onclick=()=>{if(!next.disabled)pick(call.options[call.selectedIndex+1].value)}
 call.onchange=()=>pick(call.value)
 recv.onchange=changeDest
 go.onclick=()=>{
  const v=state.data?.out?.[state.dest]
  if(!v)return
  history.push({box:state.box,id:state.id,dest:state.dest,anchor:state.anchor,pos:[left.scrollTop,right.scrollTop]})
  openBox(v.box||'n:'+index.items[v.dst].node,v.dst,0,v)
 }
 back.onclick=()=>{const p=history.pop();if(p)openBox(p.box,p.id,p.dest,p.anchor,p.pos)}
 q('#nrClose').onclick=()=>dlg.close()
 dlg.addEventListener('keydown',e=>e.stopPropagation())
 dlg.onclick=e=>{if(e.target===dlg){const r=dlg.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dlg.close()}}
 dlg.onclose=()=>{++serial;history=[];state={};left.replaceChildren();right.replaceChildren()}
 info=function(kind,id,k){history=[];openBox(k||'n:'+id)}
 const inspect=document.querySelector('#inspect')
 if(inspect){
  inspect.textContent='节点详情'
  inspect.onclick=()=>{stopPlay();const x=VIEW[CUR];if(x)openBox('n:'+x.node,x.kind==='llm'?'m'+x.i:null);else firstLook()}
 }
 detailCall=async function(x){
  const seq=SEQ
  const data=await catalogue()
  if(seq===SEQ&&VIEW[CUR]===x)asmDraw(x,data)
 }
 detailAct=function(){}
 window.launchReceipts=()=>{
  const opts=new URLSearchParams(location.search)
  let node=opts.get('node'),pinned=opts.get('id')
  if(skin&&host.defaultView.location.hash.split('?')[0]==='#/runs/'+RUN){
   const params=new URLSearchParams(host.defaultView.location.search)
   node=node||params.get('focus')
   pinned=pinned||params.get('call')
   if(node&&params.has('focus')){
    const url=new URL(host.defaultView.location.href);url.searchParams.delete('focus');url.searchParams.delete('call')
    host.defaultView.history.replaceState(host.defaultView.history.state,'',url.href)
   }
  }
  if(!node)return
  const box=node.includes(':')?node:'n:'+node
  if(NODES[box]||['x:director','x:orchestrator'].includes(box))openBox(box,pinned)
 }
 // Keep the original SVG geometry, transitions and timeline. Bind each existing group
 // after the native draw, including the redraws for language, model and theme.
 const stage=document.querySelector('#stage')
 document.addEventListener('refresh-receipts',()=>{if(RUN||DRAFT)void catalogue()})
 function bind(g,box){
  if(!g||g.dataset.nodeKey===box)return
  g.dataset.nodeKey=box
  // The director group also owns its very long connector. The solid title
  // is its focus target; the group still accepts clicks across the full bar.
  const hit=box==='x:director'?(g.querySelector('rect:not([stroke-dasharray])')||g):g
  hit.dataset.nodeKey=box
  hit.setAttribute('role','button');hit.setAttribute('tabindex','0')
  hit.setAttribute('aria-label',LANG==='en'&&EN[box]?EN[box]:title(box))
  hit.setAttribute('aria-haspopup','dialog')
  hit.onkeydown=e=>{
   if(e.key!==' '&&e.key!=='Enter')return
   e.preventDefault();e.stopPropagation();info('',null,box)
  }
 }
 function bindDiagram(){
  const svg=stage.querySelector('svg')
  if(!svg)return
  svg.setAttribute('role','group')
  for(const [k,node] of Object.entries(NODES))bind(node.g,k)
  for(const group of svg.querySelectorAll('g.nd:not([data-node-key])')){
   if(/Orchestrator|编排器/.test(group.textContent))bind(group,'x:orchestrator')
   else if(/Director|主控/.test(group.textContent))bind(group,'x:director')
  }
 }
 new MutationObserver(bindDiagram).observe(stage,{childList:true})
 stage.addEventListener('click',e=>{
  const key=e.target.closest('[data-node-key]')?.dataset.nodeKey
  if(key){e.stopPropagation();info('',null,key);return}
  if(e.target.closest('#asmg[data-real]')&&VIEW[CUR]){
   const x=VIEW[CUR]
   if(x.kind==='llm'){e.stopPropagation();history=[];openBox('n:'+x.node,'m'+x.i)}
  }
 },true)
 const ready=()=>{
  if(stage.inert)return
  init.disconnect()
  bindDiagram()
  if(RUN||DRAFT)void catalogue()
  window.launchReceipts()
 }
 const init=new MutationObserver(ready)
 init.observe(stage,{attributes:true,attributeFilter:['inert']})
 bindDiagram();ready()
})();
