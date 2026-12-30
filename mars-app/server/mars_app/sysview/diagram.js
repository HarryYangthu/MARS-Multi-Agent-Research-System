// The diagram is still drawn by flow.html. Decorate its existing boxes in place.
;(() => {
  const policy=JSON.parse($('#loading-policy').textContent)
  const stage=$('#stage'), en=()=>LANG==='en', lang=(zh,eng)=>en()?eng:zh
  let receipts, runKey, active
  const key=()=>[PID,RUN,DRAFT].join('/')
  const tags={
    discuss:['director.requirements','director.ask','director.minutes'],
    director:['director.ask','director.gate','director.gate.code','director.gate.ranking'],
    analyze:['step1.analyze'], refine:['step1.refine'],
    research:['step1.screen','step1.card'],
    propose:['step1.propose','step1.joint_proposal','step1.generation'],
    critique:['step1.critique.reviewer','step1.critique.peer'],
    revise:['step1.revise'], judge:['step1.predict','step1.judge'],
    coder:['coder.gateway','coder.gateway:next','coder.patch'],
    pretrain:['step2.pretrain.description','step2.pretrain.consistency','step2.pretrain.repair'],
    decide:['step2.decide','step2.decide.change','step2.diagnostics.repair'],
    change:['step2.change','step2.change.repair']
  }
  const kinds={knowledge:'知识',experience:'经验',trial:'历史实验',reading:'历史读数',history:'历史来源记录',reference:'参考资料',code:'源码定位'}
  const sources={
    contract:'研究目标、约束、验收指标与可改范围',
    userprop:'用户提交的方案原文', baseline:'程序实测的基线与指标',
    literature:'外部文献、原文片段与证据卡', artifacts:'上游产物、证据表、当前证据与把关意见',
    notes:'用户批注与路线留言', memory:'前沿、父版本、实验记录、经验与否定索引',
    project:'项目设置、领域说明、可编辑范围与项目提示词', material:'项目背景资料与历史结论',
    skills:'必带技能与按需选入的技能说明', memlib:'Common + 所选项目的规则、背景与检索资料，兼容旧版记忆库快照',
    kernel:'角色模板、程序内指令与工具说明', schema:'结构化输出的格式与约束', ctool:'编码工具的系统和开发者消息'
  }
  const tasks=[
    ['① 按节点选源','按任务路由与冻结快照','Route sources'],
    ['② 核算预算','预留消息与工具开销','Set budget'],
    ['③ 排序与摘要','分级、去重与按需降级','Rank & reduce'],
    ['④ 组装消息','保留系统指令与工具顺序','Assemble']
  ]
  STAGES.forEach((s,i)=>{s[1]=tasks[i][0];s[2]=tasks[i][1];EN['p:'+s[0]]=tasks[i][2]})
  for(const chip of CHIPS){
    if(chip[0]==='memlib'){chip[1]='Context 库';EN['c:memlib']='Context library'}
    NODE_NAME[chip[0]]=chip[1]
  }
  KIND_NAME.evidence_table='证据表'
  KIND_NAME.negative_index='否定索引'
  const cn=['运行上下文','累积记忆','项目资料与 Context 快照','系统指令与格式']
  const us=['Run context','Memory','Project material & Context snapshot','System instructions & formats']
  const note=(p,x,y,t,cls,size,max,align='start')=>{
    const label=txt(x,y,t,cls,align,p)
    sizeText(label,size,max)
    return label
  }
  function sizeText(label,size,max) {
    if(!label)return
    label.removeAttribute('textLength')
    label.removeAttribute('lengthAdjust')
    label.style.fontSize=size+'px'
    if(!max || !label.textContent)return
    const w=label.getComputedTextLength()
    if(w>max+.1){
      label.style.fontSize=Math.max(size*.72,size*max/w)+'px'
      if(label.getComputedTextLength()>max){
        label.setAttribute('lengthAdjust','spacingAndGlyphs')
        label.setAttribute('textLength',max)
      }
    }
  }
  const yAt=(label,y)=>label.setAttribute('y',y)

  const paths={
    source:'M12 2 2 7l10 5 10-5-10-5Zm-10 10 10 5 10-5M2 17l10 5 10-5',
    loading:'M4 4h16v4h-16zM4 16h16v4h-16zM7 8v8M17 8v8M12 8v8',
    flow:'M9 2h6v5H9zM2 17h6v5H2zM16 17h6v5h-6zM5 17v-5h14v5M12 7v5',
    director:'M3 9h18v11H3zM12 9V5M10 3h4v2h-4zM8 14v1M16 14v1M1 13v3m22-3v3',
    discuss:'M4 17H3V4h17v12h-9l-6 5v-4Zm3-8h9m-9 3h6',
    start:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM10 8v8l6-4-6-4Z',
    analyze:'M4 19V5m0 14h17M8 15v-5m5 5V5m5 10v-3',
    research:'M18 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0Zm-2 6 5 5',
    rtools:'M12 3a9 9 0 1 0 7.6 13.8M12 3a9 9 0 0 1 8.9 7.5M3 12h10M12 3c-5 4-5 14 0 18m0-18q3 3 3.4 6M14 15l2 2 5-5',
    propose:'M9 18v-1c0-3-4-4-4-8a7 7 0 0 1 14 0c0 4-4 5-4 8v1Zm1 3h4M10 10l2 2 2-2m-2 2v5',
    critique:'M12 3 4 6v5c0 4 2 7 8 10 6-3 8-6 8-10V6l-8-3Zm0 5v4m0 3v.1',
    revise:'M4 20h4L21 7l-4-4L4 16v4Zm10-14 4 4m-5 10h8',
    judge:'M12 3v17M6 21h12M3 7l18-2M6 7l-4 8c2 2 6 2 8 0L6 7Zm12-1-4 7c2 2 6 2 8 0l-4-7Z',
    pretest:'M9 3h6m-5 0v6l-6 9q-1 3 2 3h12q3 0 2-3l-6-9V3M8 13h8',
    approval:'M3 12l5 5L20 5M11 17l2 2 9-10',
    coder:'M7 7l-5 5 5 5m10-10 5 5-5 5M14 4l-4 16',
    ctools:'M3 4h18v16H3zM7 9l3 3-3 3m6 0h4',
    checks:'M12 2 4 5v6c0 5 4 8 8 11 4-3 8-6 8-11V5l-8-3ZM8 12l3 3 5-6',
    pretrain:'M9 5H4v16h16V5h-5M9 3h6v4H9zM8 14l3 3 5-6',
    evaluate:'M2 12h5l3-9 4 18 3-9h5',
    decide:'M12 21V11M5 9V4h5M5 4l7 7 7-7M14 4h5v5',
    change:'M4 6h9m4 0h3M13 4h4v4h-4zM4 12h3m4 0h9M7 10h4v4H7zM4 18h9m4 0h3M13 16h4v4h-4z',
    distill:'M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0Zm0 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0',
    finish:'M5 21V3h12l-2 5 4 5H5',
    refine:'M4 20h4L21 7l-4-4L4 16v4Zm10-14 4 4',
    file:'M6 3h8l5 5v13H6zM14 3v6h5M9 13h6M9 17h4',
    clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2',
    track:'M12 3v18M6 6v12M18 6v12M2 10v4m20-4v4',
    check:'M5 12l4 4L19 6',
    next:'M6 5l9 7-9 7zM18 5v14',
    prev:'M18 5l-9 7 9 7zM6 5v14',
    restart:'M3 10a9 9 0 1 1 .8 6.2M3 4v6h6M12 7v5l3 2',
    play:'M6 4v16l14-8z', pause:'M6 5v14h3V5zM15 5v14h3V5z',
    follow:'M9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0ZM7 7a7 7 0 0 0 0 10m10-10a7 7 0 0 1 0 10M4 4a11 11 0 0 0 0 16M20 4a11 11 0 0 1 0 16',
    info:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 11v5m0-9v.1',
    legend:'M4 6h2m3 0h11M4 12h2m3 0h11M4 18h2m3 0h11',
    arrow:'M3 12h17m-6-6 6 6-6 6'
  }
  const sprite=sv('svg',{width:0,height:0,style:'position:absolute;pointer-events:none','aria-hidden':true},document.body)
  const symbols=sv('defs',{},sprite)
  for(const [k,d] of Object.entries(paths)){
    const symbol=sv('symbol',{id:'ms-'+k,viewBox:'0 0 24 24'},symbols)
    sv('path',{d,fill:['pause','play'].includes(k)?'currentColor':'none',stroke:'currentColor','stroke-width':1.8,'stroke-linecap':'round','stroke-linejoin':'round'},symbol)
  }
  const glyph=(parent,id,x,y,size,ink)=>sv('use',{
    href:'#ms-'+id,x,y,width:size,height:size,color:ink,'pointer-events':'none','aria-hidden':'true'
  },parent)
  const box=(parent,x,y,width,height,rx,fill,stroke)=>sv('rect',{
    x,y,width,height,rx,fill,stroke:stroke||'none','stroke-width':1.5,'pointer-events':'none'
  },parent)
  function line(parent,x1,y1,x2,y2,stroke,thick=1.5){
    return sv('line',{x1,y1,x2,y2,stroke,'stroke-width':thick,'pointer-events':'none'},parent)
  }
  function tint(a,color){a.style.fill=color;return a}
  function labelSpot(a,x,y,anchor='start'){
    a.setAttribute('x',x);a.setAttribute('y',y);a.setAttribute('text-anchor',anchor)
  }
  function addIcon(el,id,size=16){
    const pic=sv('svg',{width:size,height:size,viewBox:'0 0 24 24','aria-hidden':true},el)
    glyph(pic,id,0,0,24,'currentColor')
    return pic
  }

  const groups=Object.fromEntries(GROUPS.map(([id,label])=>[id,label]))
  const originalFrame=frameOn
  function frameText(){
    for(const [id,f] of Object.entries(FRAMES)){
      const on=f.r.getAttribute('stroke-dasharray')==='none'
      const [zh,english]=groups[id].split(' · ')
      const n=Number(id.slice(1)),c=GROUPS[n][3]
      const left=Number(f.r.getAttribute('x'))+(n===6?55:n===0?40:10),y=Number(f.r.getAttribute('y'))+20
      f.r.classList.add('frame')
      f.r.classList.toggle('map-running',on)
      f.r.style.setProperty('--frame-ink','var('+c+')')
      f.t.classList.add('map-frame-title')
      f.t.textContent=en()?english:zh.slice(1).trim()
      if(!f.num){
        f.index=box(f.t.parentElement,left-2,y-17,34,22,7,'var('+c+')')
        f.index.classList.add('frame-index')
        f.num=note(f.t.parentElement,left+15,y,String(n).padStart(2,'0'),'map-frame-number',14,28,'middle')
      }
      f.num.textContent=on?'▶':String(n).padStart(2,'0')
      f.num.style.fill=on?'var(--panel)':'var('+c+')'
      f.index.style.fill=on?'var('+c+')':'color-mix(in srgb,var('+c+') 11%, var(--panel))'
      f.t.style.fill=on?'var('+c+')':'var(--caption)'
      labelSpot(f.t,left+41,y)
      sizeText(f.t,16,Number(f.r.getAttribute('width'))-56)
    }
  }
  frameOn=function(...args){originalFrame(...args);frameText()}
  function overviewLabels(){
    const details=document.body.classList.contains('show-details')
    for(const [k,n] of Object.entries(NODES)){
      const p=POS[k],t=n.g.querySelector('.ttl')
      if(!p||!t)continue
      const [kind,id]=k.split(':'),step=ALLSTEPS.find(a=>a[0]===id)
      const bilingual=details&&!en(),small=p.h===52
      const center=(y,sz,w=p.w-10)=>{labelSpot(t,cx(k),p.y+y,'middle');sizeText(t,sz,w)}
      const badge=BADGE[k]?.textContent
      if(kind==='c'){
        center(bilingual?19:badge?33:28,bilingual?15:badge?16:17,p.w-10)
        if(badge)sizeText(BADGE[k],13,p.w-12)
      }else if(kind==='p'){
        t.firstChild.nodeValue=en()?EN[k]:tasks[STAGES.findIndex(row=>row[0]===id)][0].slice(2)
        labelSpot(t,p.x+(details?6:53),p.y+(details?19:36))
        sizeText(t,details?16:18,details?p.w-12:p.w-61)
        for(const a of CAP[k])sizeText(a,13,p.w-12)
      }else if(kind==='o'||id==='rq'){
        center(bilingual?13:small?32:20,bilingual?12:small?17:15.5,p.w-10)
      }else{
        const agent=step?.[4]==='agent'
        const alt=n.g.querySelector('text.en')
        if(alt&&agent){yAt(alt,p.y+10);sizeText(alt,9,p.w-16)}
        if(details){
          center(bilingual&&agent?26:agent?22:23,agent?15:17,p.w-12)
          if(!small)sizeText(CAP[k][0],12,p.w-9)
          continue
        }
        labelSpot(t,p.x+44,p.y+(small?19:agent?26.5:34))
        sizeText(t,small?16:18.5,p.w-53)
        if(small)continue
        const role=n.g.querySelector('.map-node-role'), stat=n.g.querySelector('.map-node-stats')
        const roles=step?.[3]||[]
        const roleNames=en()?{strong:'Strong',fast:'Fast',coder:'Coder',human:'User',prog:'Program',judge:'Judge'}:
          {strong:'强模型',fast:'快模型',coder:'编码',human:'用户',prog:'程序',judge:'评委'}
        let count=CAP[k][0].textContent||''
        if(!en())count=count.replace('产物：','').replace(' 个方向 · ',' 方向 / ').replace(' 个调研问题',' 问题').replace('次工具调用','次调用').replace('次检索与抓取','次检索')
        if(!count && receipts?.menus[k]?.length)count=receipts.menus[k].length+lang(' 条记录',' records')
        let who=roles.map(a=>roleNames[a]||a).join(' / ') || lang('审批','Gate')
        if(!en()&&roles.length>1)who=roles.includes('coder')?'编码 / 程序':'强 / 快'
        if(!en()&&roles[0]==='coder'&&roles.length===1)who='编码模型'
        let main=count
        if(!en() && who && count)main=count.replace(/ 次(调用|检查|评测|检索)$/,' 次').replace(/ 条记录$/,' 条')
        const metrics=main.length>9 || (!!main && (main.length+who.length)>13)
        role.textContent=metrics?'':who
        stat.textContent=main
        labelSpot(role,p.x+12,p.y+(agent?68:66))
        labelSpot(stat,p.x+(metrics?12:p.w-12),p.y+(agent?68:66),metrics?'start':'end')
        sizeText(role,15.5,count?(p.w-24)*.57:p.w-26)
        sizeText(stat,15.5,metrics?p.w-26:(p.w-24)*.42)
      }
    }
  }
  function makeLabels(){
    SVG.querySelector(':scope > title').textContent=lang('MARS 上下文装配与智能体循环','MARS Context Assembly and agent loop')
    const gf=FRAMES.g0.r.parentElement
    gf.classList.add('sections')
    EDGES['c:contract'].parentElement.classList.add('routes')
    for(const [kind,e] of Object.entries(EDGES)){
      if(!e?.getAttribute)continue
      if(kind.startsWith('s:')||kind==='rqin')e.classList.add('node-link')
      if(e.tagName==='line'&&e.getAttribute('x1')===e.getAttribute('x2'))e.classList.add('stage-link')
      if(kind.startsWith('rw:')){
        e.classList.add('review-link')
        // Leave clearance for stage names without moving a single block.
        const initial=topY('o:minutes'), secondary=topY('o:diff')
        const d=e.getAttribute('d').replace(/V(\d+(?:\.\d+)?)/g,(match,level)=>{
          for(const y of [initial,secondary])if(level<y && y-level<=16)return 'V'+(y-4)
          return match
        })
        e.setAttribute('d',d)
      }
    }
    // Main paths keep their native endpoints. Fade shared return lines under the labels.
    EDGES.handoff.classList.add('handoff')
    EDGES.human.classList.add('general')
    EDGES.humanNote.classList.add('general')
    for(const [name,e] of Object.entries(EDGES)){
      if(!/^c2?:/.test(name))continue
      const d=e.getAttribute('d')
      if(d.endsWith(' V125'))e.setAttribute('d',d.replace(/ V125$/,' V111'))
    }
    // The two human routes pass through the clear margin above the step labels.
    const directorBottom=OT+66
    EDGES.human.setAttribute('d','M'+(lft('n:start')+20)+' '+topY('n:start')+' V'+(directorBottom+21)+' H20 V104 H'+(lft('c:contract')+14)+' V'+(bot('c:contract')+5))
    EDGES.humanNote.setAttribute('d','M'+(lft('n:approval')+20)+' '+topY('n:approval')+' V'+(directorBottom+17)+' H12 V5 H'+cx('c:notes')+' V'+(topY('c:notes')-4))
    // Keep the actual return and optional routes under each node and its heading.
    const rework=EDGES['rw:0']?.parentElement
    if(rework)SVG.querySelector('.routes').after(rework)
    // The diagram's boundaries and all its node coordinates still come from flow.html.
    const panels=sv('g',{'class':'plate','pointer-events':'none'})
    SVG.insertBefore(panels,gf)
    const head=sv('g',{'class':'diagram-ink'},SVG)
    const clips=Array.from(SVG.querySelectorAll('text.glbl[text-anchor=middle]'))
    for(const a of clips){
      const y=+a.getAttribute('y')
      const r2=a.previousElementSibling,r1=r2.previousElementSibling
      if(r1?.tagName==='rect')r1.remove()
      if(r2?.tagName==='rect')r2.remove()
      if(y===38){
        const idx=ZONES.findIndex(x=>x[1]===a.textContent)
        if(idx<0)continue
        const zone=ZONES[idx][0], keys=CHIPS.filter(c=>c[3]===zone).map(c=>'c:'+c[0])
        const left=lft(keys[0]), right=rgt(keys[keys.length-1])
        const txtLabel=(en()?us:cn)[idx]
        const pad=keys.length>1?0:3
        a.textContent=txtLabel
        a.setAttribute('class','region-name')
        a.style.fill='var('+ZONES[idx][2]+')'
        labelSpot(a,left+pad,33)
        sizeText(a,16,right-left-pad*2)
        const end=left+pad+a.getComputedTextLength()+20
        if(right-end>15)line(panels,end,27,right,27,'var(--line)')
      }else{
        const [name,yy,c]=y===11?['source',-14,'--pipe']:y===148?['loading',137,'--pipe']:['flow',478,'--ins']
        const color='var('+c+')'
        glyph(head,name,34,yy-21,25,color)
        labelSpot(a,70,yy)
        a.setAttribute('class','section-title')
        a.style.fill=color
        sizeText(a,24,510)
        head.append(a)
        const end=70+a.getComputedTextLength()+24
        if(name!=='loading')line(panels,end,yy-10,name==='flow'?1600:2512,yy-10,'var(--line)')
        else line(panels,500,yy-8,2512,yy-8,'var(--line)')
      }
    }
    for(const [k,n] of Object.entries(NODES)){
      const [type,id]=k.split(':'),p=POS[k]
      n.g.classList.add('kind-'+type)
      const row=ALLSTEPS.find(r=>r[0]===id)
      const isAgent=row?.[4]==='agent'
      // Native node fill is the source of truth for both themes and all product destinations.
      const accent=n.r.getAttribute('fill')||'var(--tool)'
      const role=row?.[3]?.[0]
      if(role)n.g.style.setProperty('--model','var(--m-'+role+')')
      n.g.style.setProperty('--ink',accent)
      if(isAgent){
        n.g.classList.add('is-agent')
        const cap=n.g.querySelector('path[fill-opacity]')
        if(cap){
          const height=id==='refine'?26:40
          cap.setAttribute('d','M'+p.x+' '+(p.y+height)+' v'+(13-height)+' q0 -13 13 -13 h'+(p.w-26)+' q13 0 13 13 v'+(height-13)+' Z')
          cap.classList.add('agent-heading')
        }
      }
      n.r.classList.add('node-surface')
      n.r.setAttribute('rx',type==='o'?8:type==='c'?10:13)
      const pills=PILLS[k]||[]
      if(pills.length){
        const width=pills.reduce((acc,s)=>acc+(+s.rect.getAttribute('width')),0)+6*(pills.length-1)
        const factor=Math.min(1,(p.w-12)/width)
        for(const s of pills)s.rect.parentElement.setAttribute('transform','translate('+cx(k)+' -2) scale('+factor+' 1) translate('+(-cx(k))+' 0)')
      }
      const descriptor=n.g.querySelector('text.agent')
      if(descriptor)sizeText(descriptor,11.4,p.w-8)
      if(type==='p'){
        const idx=STAGES.findIndex(s=>s[0]===id)
        const badge=sv('g',{class:'map-big'},n.g)
        box(badge,p.x+14,p.y+16,28,28,8,'var(--pipe-soft)')
        note(badge,p.x+28,p.y+36,String(idx+1),'stage-index',16,24,'middle')
      }
      if(type==='n' && id!=='rq'){
        const icon=sv('g',{class:'map-big'},n.g)
        const iy=p.y+(id==='refine'?-1:isAgent?6:13)
        if(!isAgent)box(icon,p.x+10,iy,28,28,8,'color-mix(in srgb, '+accent+' 11%, var(--panel))')
        glyph(icon,id,p.x+14,iy+4,20,isAgent?'var(--panel)':accent)
        if(id==='refine'){
          const desc=n.g.querySelector('text.sub')
          if(desc){yAt(desc,817);sizeText(desc,12.5,p.w-7)}
          note(n.g,cx(k),818,lang('用户给出方案','User proposal'),'map-big map-node-role',14,p.w-12,'middle')
        }else{
          note(n.g,p.x+12,p.y+69,'','map-big map-node-role',15.5,0)
          note(n.g,p.x+p.w-12,p.y+69,'','map-big map-node-stats',15.5,0,'end')
          BARS[k]?.classList.add('material-mix')
        }
      }
    }

    const band=Array.from(SVG.querySelectorAll('g.nd')).find(g=>g.textContent.includes('Director Agent'))
    if(band){
      band.classList.add('director')
      const title=band.querySelector('text.ttl'), line1=band.querySelector('.lbl')
      title.textContent=lang('主控 Director','Director Agent')
      sizeText(title,17,180)
      labelSpot(title,76,521)
      glyph(band,'director',44,505,20,'var(--panel)')
      line1.classList.remove('lbl')
      line1.classList.add('director-line')
      line1.textContent=lang('讨论目标与约束，整理纪要','Discuss goals, constraints and minutes')
      const directorItem=(x,name)=>note(band,x,522,name,'director-tag',16,95)
      directorItem(287,lang('研究前','Before'))
      labelSpot(line1,376,522)
      sizeText(line1,16,479)
      line(band,874,505,874,525,'var(--line)',2)
      directorItem(911,lang('运行中','During'))
      note(band,1004,522,lang('按配置检查关键产物，审批或退回并记录理由','Check outputs at configured gates, accept or return, record reasons'),'director-line',16,1380)
    }
    const orch=Array.from(SVG.querySelectorAll('g.nd')).find(g=>g.textContent.includes('Orchestrator'))
    if(orch){
      orch.classList.add('orchestrator')
      const a=orch.querySelector('.sub')
      a.classList.add('flow-label')
      a.firstChild.nodeValue=lang('编排器  Orchestrator','Orchestrator')
      yAt(a,574)
      orch.querySelector('rect').setAttribute('y',554)
      sizeText(a,document.body.classList.contains('show-details')?13:16,268)
    }
    for(const a of SVG.querySelectorAll(':scope > text.lbl')){
      const y=Number(a.getAttribute('y'))
      if(a.classList.contains('primary')){
        const first=y<800
        a.textContent=first?lang('Step 1    提案','Step 1   Propose'):lang('Step 2    演进','Step 2   Evolve')
        a.style.fill=first?'var(--s1)':'var(--s2)'
        a.classList.add('map-step-title')
        labelSpot(a,first?66:34,first?576:868)
        continue
      }
      if(y===AT+15){
        a.classList.add('strategy-label')
        labelSpot(a,319,136)
        continue
      }
      if(y===537){labelSpot(a,657,452);a.textContent=lang('上下文分发','Message delivery')}
      if(y===572){a.setAttribute('x',2495);yAt(a,574)}
      if(y===831){yAt(a,826);a.textContent=lang('问题分析与方向 → 提案','Analysis → Proposals')}
      if(y===793.5)yAt(a,798)
      if(y===1123.5)yAt(a,1128)
      if(y===1152)yAt(a,1157)
      if(y===1182)yAt(a,1190)
      if(y===816)yAt(a,822)
      if(y>=530){
        a.classList.add('primary','map-loop-text')
        const limit=y>1200?850:y>820?500:y>755?310:y===572?780:485
        sizeText(a,15.5,limit)
      }
    }
    for(const a of SVG.querySelectorAll(':scope > text.lbl'))head.append(a)
    for(const f of Object.values(FRAMES))head.append(f.t)
    note(head,1000,574,lang('产物把关　程序 · 模型 · 主控 · 人工　× 次数','Review   P · Program    M · Model    D · Director    H · Human    × Count'),'map-loop-text',15.5,705)
    for(const g of SVG.querySelectorAll(':scope > g:has(> text.pill):not(.nd)'))g.remove()
    frameText()
    overviewLabels()
  }

  const labels=id=>CHIPS.find(c=>c[0]===id)?.[1]||id
  const fmtCount=(n,s,eng)=>n==null?'—':fmt(n)+lang(s,eng)
  const labelOf=s=>en()?s:kinds[s]||s
  const sum=o=>Object.values(o||{}).reduce((s,n)=>s+n,0)
  const currentRows=()=>{
    if (!policy.version) return [[lang('未读取到当前策略','No policy available'),'','','']]
    if(en())return [
      ['Context mode','Common + one project','Frozen snapshot · Rules, background and evidence selected by task and references'],
      ['Input budget','95% of input capacity','Reserve messages & tools first, then apply the per-task supplement limit'],
      ['Priority','Must → Should → May','Deduplicate  ·  Match text or dataset  ·  Full → card / summary → index'],
      ['Message order','Keep system instructions','Loaded material → task & tool messages → schema if requested']
    ]
    return [
      ['Context 模式','Common + 所选项目','冻结快照　·　规则与背景、知识、经验、实验、读数、历史来源、参考资料及源码'],
      ['输入预算','输入容量 × 95%','预留任务、工具和格式开销　·　补充资料按节点限额'],
      ['装载顺序','必带 → 优先 → 可选','证据去重　·　文本检索与读数匹配　·　全文 → 摘要或卡片 → 索引'],
      ['消息顺序','保留系统与开发者指令','已装载资料 → 任务与工具消息 → 输出格式（按需）']
    ]
  }
  function callRows(x,rec){
    const messages=x.msgs||[], precise=rec?.precision
    const selected=Object.keys(rec?.sources||{}).map(s=>en()?(EN['c:'+s]||s):labels(s))
    const counts=precise?['full','summary','card','index'].map((z,i)=>(en()?['Full','Summary','Card','Index']:['全文','摘要','卡片','索引'])[i]+' '+(precise[z]||0)).join('　·　'):''
    const show=v=>v==null?'—':fmt(v)
    const unknown=lang('未记录','Not recorded')
    const order=messages.map((m,i)=>i===rec?.packet?lang('装载资料','Material'):m.role)
    let parts=order.length>6?order.slice(0,4).concat('…',order.slice(-1)):order
    if(!messages.length)parts=[unknown]
    const draft=rec?.draft
    const extra=draft?[
      draft.compressed!=null?lang('压缩 ','Compacted ')+show(draft.compressed):'',
      draft.hits!=null&&draft.misses!=null?lang('缓存命中 ','Cache hits ')+show(draft.hits)+' / '+show(draft.hits+draft.misses):''
    ].filter(Boolean).join(' · '):''
    return [
      [lang('本次装载','Loaded'),rec?fmtCount(sum(precise),' 条已选',' entries'):unknown,selected.join(' · ')||lang('无可核验的独立条目','No verified entries')],
      [lang('输入预算','Budget'),rec?.budget!=null?show(rec.budget)+' tokens':unknown,rec?
        lang('估算已用 ','Est. used ')+show(rec.used)+lang('　·　其中预留 ','　·　including reserved ')+show(rec.reserved)+
        (rec.limit!=null?lang('　·　补充 ','　·　supplement ')+show(rec.supplement)+' / '+show(rec.limit):'')+
        (rec.used!=null&&rec.budget!=null?lang('　·　剩余 ','　·　remaining ')+fmt(rec.budget-rec.used):''):unknown],
      [lang('送达精度','Fidelity'),rec?.excluded==null?unknown:fmtCount(rec.excluded,' 条未装载',' excluded'),[counts,extra].filter(Boolean).join(' · ')||unknown],
      [lang('最终请求','Request'),fmtCount(messages.length,' 条消息',' messages')+'  ·  '+fmtCount(messages.reduce((n,m)=>n+m.chars,0),' 字',' chars'),parts.join('  →  ')]
    ]
  }

  function assembly(x=null){
    if(!SVG)return
    const rec=x?receipts?.loading?.['m'+x.i]:null
    active=x
    SVG.querySelector('#asmg')?.remove()
    const g=sv('g',{id:'asmg',...(x?{'data-real':'1'}:{})},SVG)
    const rows=x?callRows(x,rec):currentRows()
    const usage=x?'var(--ins)':'var(--pipe)'
    const L=BX0+26,split=BX0+(x?570:430),R=BX1-20,descX=split+32
    box(g,BX0,152,BX1-BX0,264,16,'var(--panel)','var(--line)')
    for(const [i,[name,main,desc]] of rows.entries()){
      const y=152+i*68,cy=y+30
      if(i)line(g,L,y-4,R,y-4,'var(--line)')
      if(x){
        note(g,L,cy+6,name,'load-name',17,148)
        note(g,L+182,cy+6,main,'load-key',18,split-L-195)
        note(g,descX,cy+6,desc,'load-description',17,R-descX)
      }else{
        if(i===1&&policy.version){
          note(g,L,cy+7,lang('输入容量','Input capacity'),'load-key',18,160)
          tint(note(g,split-28,cy+7,'95%','load-key',19,70,'end'),usage)
          box(g,L+186,cy-5,103,10,5,'var(--line)')
          box(g,L+186,cy-5,97.85,10,5,usage)
        }else{
          note(g,L,cy+6,main||name,'load-key',18,split-L-20)
        }
        if(!en()&&i===3){
          let left=descX
          for(const [n,term] of ['已装载资料','任务与工具消息','输出格式（按需）'].entries()){
            if(n){glyph(g,'arrow',left+18,cy-10,20,'var(--mut)');left+=56}
            const a=note(g,left,cy+6,term,'load-description',17,260)
            left+=a.getComputedTextLength()
          }
        }else note(g,descX,cy+6,desc,'load-description',17,R-descX)
      }
      if(i===1&&rec&&rec.used!=null&&rec.budget){
        const f=n=>Math.max(0,Math.min(n/rec.budget,1))
        for(const [pct,fill] of [[1,'var(--line)'],[f(rec.used),'var(--ins)'],[f(rec.reserved),'var(--mut)']]){
          box(g,descX,y+47,(R-descX)*pct,5,2.5,fill)
        }
      }
      if(i===3&&x?.msgs?.length){
        const total=x.msgs.reduce((n,m)=>n+m.chars,0)||1
        let px=descX
        for(const [j,m] of x.msgs.entries()){
          const w=(R-descX)*m.chars/total
          const col=j===rec?.packet?'--ins':({assistant:'--s2',tool:'--tool',user:'--src'})[m.role]||'--pipe'
          const part=sv('rect',{x:px,y:y+47,width:w,height:5,fill:'var('+col+')'},g)
          sv('title',{},part).textContent=(j+1)+' · '+m.role+' · '+fmtCount(m.chars,' 字',' chars')
          px+=w
        }
      }
    }
    line(g,split,173,split,395,'var(--line)')
    const caption=SVG.querySelector('.strategy-label')
    if(caption){
      caption.classList.add('primary')
      caption.textContent=x?lang('本次调用','Recorded call')+'   #'+(CUR+1):lang('装配策略','Kernel policy')+'   '+(policy.version||'—')
      caption.style.fill=usage; sizeText(caption,16,165)
    }
    const selectedLibrary=receipts?.projectLibrary
    if(selectedLibrary?.format){
      const current=selectedLibrary.format==='export'?lang('导出库','Export')+'   '+selectedLibrary.label:
        selectedLibrary.format==='context'?'Context   Common + '+selectedLibrary.label:lang('未配置资料库','No library')
      note(g,2506,477,lang('项目配置　','Project   ')+current,'project-library',16,810,'end')
    }
    const left=2210,width=295
    const logged=receipts&&Object.keys(receipts.loading||{}).filter(k=>k.startsWith('m'))
    const versions=logged&&[...new Set(logged.map(k=>receipts.loading[k].version).filter(Boolean))]
    const version=rec?.version || receipts?.policy || (versions?.length===1?versions[0]:null)
    const mode=version==='legacy'?lang('旧版策略','Legacy'):version||lang('版本未记录','Unversioned')
    const all=logged&&[...new Set(logged.map(k=>receipts.loading[k].format).filter(Boolean))]
    const format=rec?.format||(all?.length===1?all[0]:null)
    const formatName=format==='export'?lang('记忆库导出快照','Memory export'):format==='context'?lang('Context 快照','Context snapshot'):null
    const recorded=x?rec?.draft?.version:receipts?.draftVersion
    const policyName=DRAFT?lang('研究前讨论','Draft'):stage.inert||(!receipts&&RUN)?lang('读取记录中','Loading…'):!RUN?lang('尚未运行','Not started'):[mode,recorded].filter(Boolean).join(' · ')
    const count=ITEMS.filter(i=>['llm','fail'].includes(i.kind)).length
    box(g,left,152,width,264,16,'var(--panel)','var(--line)')
    glyph(g,'track',left+22,176,21,'var(--ins)')
    note(g,left+58,193,x?lang('本次调用','This call'):lang('本次运行','Recorded run'),'load-key',18,200)
    if(!x){
      const num=note(g,left+21,258,T?fmt(count):'—','run-counter',37,140)
      note(g,left+num.getComputedTextLength()+34,255,lang('次模型调用','model calls'),'load-description',16,118)
      if(logged){
        glyph(g,'check',left+19,275,23,'var(--ok)')
        note(g,left+52,294,fmtCount(logged.length,' 份装载记录',' receipts'),'run-note',16,width-70)
      }
    }else{
      note(g,left+21,247,en()?EN['n:'+x.node]||x.tag:NODE_NAME[x.node]||x.tag,'run-counter',25,251)
      note(g,left+21,289,(x.tin!=null?fmt(x.tin):'—')+'  →  '+(x.tout!=null?fmt(x.tout):'—')+' tokens','run-note',16,252)
    }
    line(g,left+21,316,left+width-21,316,'var(--line)')
    note(g,left+21,354,policyName,'load-key',17,250)
    note(g,left+21,390,formatName||'','run-note',16,250)
  }

  asmEmpty=function(){if(!SVG?.querySelector('#asmg'))assembly()}
  asmDraw=function(x,data){
    if(data)receipts=data
    assembly(x)
    pipeFocus(x)
    overviewLabels()
  }
  const nativePipe=pipeFocus
  function loggedSources(x){
    if(!x||!receipts)return null
    const k='m'+x.i
    if(!receipts.items?.[k])return null
    const record=receipts.loading?.[k]
    const srcs=record?.sources||{}
    const embedded=CHIPS.map(a=>a[0]).filter(id=>!srcs[id]&&receipts.menus['c:'+id]?.includes(k))
    return {record,srcs,embedded}
  }
  function syncTrace(x) {
    const seen=loggedSources(x)
    if(!seen||x.kind!=='llm')return
    const {record,srcs,embedded}=seen
    x.pack={...x.pack,srcs,collect_skipped:!record?.precision,
      prec:record?.precision,budget:record?.budget,used:record?.used,reserved:record?.reserved}
    x.render={...x.render,sources:embedded}
  }
  pipeFocus=function(x){
    if(x)syncTrace(x)
    nativePipe(x)
    if(x)overviewLabels()
  }
  pipeSteps=function(x){
    const v=x.pack||{}, p=v.prec
    const values=[
      [p?fmtCount(sum(p),' 条已选',' selected'):'—',v.dropped!=null?fmtCount(v.dropped,' 条未装载',' excluded'):''],
      [v.budget!=null?fmt(v.budget)+' tokens':'—',v.reserved!=null?lang('含预留 ','Reserved ')+fmt(v.reserved):''],
      [p?lang('全文 ','Full ')+(p.full||0)+lang(' · 摘要 ',' · Summary ')+(p.summary||0):'—',
       p?lang('卡片 ','Card ')+(p.card||0)+lang(' · 索引 ',' · Index ')+(p.index||0):''],
      [fmtCount(x.msgs?.length,' 条消息',' messages'),x.tag]
    ]
    return STAGES.map(([id],i)=>()=>CAP['p:'+id].forEach((a,j)=>{a.textContent=values[i][j]}))
  }

  const overview=el('button',null,'返回总览')
  overview.type='button'; overview.id='map-overview'; overview.hidden=true
  $('#st').after(overview)
  overview.onclick=()=>{
    stopPlay(); ++SEQ; CUR=-1; nvStop(); resetFx(); timeline()
    stage.focus({preventScroll:true})
  }
  const originalGateMarks=gateMarks
  // Keep the gate participants and counts on one line, clear of the vertical arrows.
  gateMarks=function(){
    SVG.querySelector('.return-lines')?.remove()
    originalGateMarks()
    const layer=SVG.querySelector('#gateg')
    layer.querySelectorAll('text').forEach(a=>a.remove())
    for(const [id] of PRODS){
      if(!GATE_ID[id])continue
      const actors=gateActors(id)||[], rs=gateRecs(id)
      const optional=RUN?[]:(gateRule(id)?.optional||[]).filter(a=>!actors.includes(a))
      if(!actors.length&&!rs.length&&!optional.length)continue
      const o='o:'+id
      const returned=rs.filter(r=>r.source!=='existing_check'&&r.accepted!==false&&r.decision==='return').length
      const short=t=>en()?({program:'P',model:'M',human:'H',director:'D'}[t]||t):ACTOR[t]||t
      const who=(!en()&&actors.length===1?(actors[0]==='human'?'人工':ACTOR_NAME[actors[0]]):actors.map(short).join('·'))+(optional.length?' ('+optional.map(short).join('')+')':'')
      const label=(who||lang('把关','Gate'))+(rs.length?' ×'+rs.length:'')+(returned?lang('   退回 ','   ↩ ')+returned:'')
      const max=id==='report'?185:id==='diff'||id==='readings'||id==='decision'?112:86
      const a=note(layer,rgt(o)+7,cy(o)+6,label,'gate-count',14.5,max)
      a.style.fill=returned?'var(--bad)':'var(--mut)'
      a.setAttribute('aria-label',actors.map(t=>en()?t:ACTOR_NAME[t]).join(' · ')+lang(' 把关 '+rs.length+' 次，退回 '+returned+' 次',', '+rs.length+' reviews, '+returned+' returns'))
    }
    // One return route per destination. Repeated returns are counted in the adjacent label.
    const seen=new Set()
    for(const p of layer.querySelectorAll('path')){
      const route=p.getAttribute('d')
      if(seen.has(route))p.remove()
      else seen.add(route)
    }
    const back=sv('g',{class:'return-lines','pointer-events':'none'})
    SVG.querySelector('.routes').after(back)
    for(const path of layer.querySelectorAll('path'))back.append(path)
  }
  const nativeReset=resetFx, nativeDraw=draw, nativeFilter=filter
  resetFx=function(){
    nativeReset()
    if(CUR<0){
      EDGES.dyn.setAttribute('d','')
      $('#st').replaceChildren(); overview.hidden=true; assembly()
    }
    overviewLabels()
  }
  draw=function(){
    if(runKey!==key()) {receipts=null;runKey=key();active=null}
    ZONES.forEach((z,i)=>z[1]=(en()?us:cn)[i])
    nativeDraw()
    makeLabels()
    assembly()
    overview.textContent=lang('返回总览','Overview')
    toolbar()
  }
  filter=function(){
    nativeFilter()
    if(RUN)document.dispatchEvent(new Event('refresh-receipts'))
  }
  const nativeSelect=select
  select=async function(i,anim){
    const x=VIEW[i]
    if(!x)return
    syncTrace(x)
    overview.hidden=false
    const result=nativeSelect(i,anim)
    if(x.kind==='llm')assembly(x)
    else assembly()
    await result
    if(VIEW[CUR]===x)overviewLabels()
  }
  document.addEventListener('receipts-ready',e=>{
    runKey=key();receipts=e.detail
    if(active)pipeFocus(active)
    assembly(active)
    overviewLabels()
  })
  new MutationObserver(()=>{
    overviewLabels()
    const a=SVG?.querySelector('text.flow-label')
    if(a)sizeText(a,document.body.classList.contains('show-details')?13:16,270)
  }).observe(document.body,{attributes:true,attributeFilter:['class']})
  const fixedLegend=$('#diagram-legend')
  const legendButton=el('button',null,lang('图例','Legend'))
  legendButton.type='button'; legendButton.id='legend-button'
  legendButton.setAttribute('aria-controls','diagram-legend')
  $('#diagram-details').before(legendButton)
  function legend(open){
    fixedLegend.classList.toggle('legend-open',open)
    legendButton.setAttribute('aria-pressed',String(open))
  }
  legend(false)
  legendButton.onclick=()=>legend(!fixedLegend.classList.contains('legend-open'))
  document.addEventListener('pointerdown',e=>{
    if(!legendButton.contains(e.target)&&!fixedLegend.contains(e.target))legend(false)
  })
  document.addEventListener('keydown',e=>{if(e.key==='Escape')legend(false)})
  const oldSourceNote=fixedLegend.querySelector('.diagram-note')
  if(oldSourceNote)oldSourceNote.textContent='来源实线为装载条目，虚线为填入模板'
  $('#filt').setAttribute('aria-label','回放范围')
  $('#prev').setAttribute('aria-label','上一个动作')
  $('#next').setAttribute('aria-label','下一个动作')
  $('#speed').setAttribute('aria-label','回放速度')

  // Reuse the workbench's controls and handlers; replace the text glyphs with aligned line icons.
  const agentNote=[...fixedLegend.querySelectorAll('.diagram-note')].find(a=>a.textContent.includes('Agent'))
  const gateNote=[...fixedLegend.querySelectorAll('.diagram-note')].find(a=>a.textContent.includes('小方块'))
  if(gateNote)gateNote.textContent='产物旁为把关方及次数，括号内为可选把关方'
  if(agentNote)agentNote.textContent=lang('实色标题为 Agent，橙色表示提案，紫色表示演进','Agent headers are orange for proposals and purple for evolution')
  const toolHeader=document.querySelector('header')
  const divider=()=>el('span','divider')
  const spacer=toolHeader.querySelector('.sp')
  $('#speed').after(spacer.cloneNode(false))
  $('#lang').before(divider())
  const actionLabel={
    'restart':['从头回放','Replay from start'],'prev':['上一个动作','Previous action'],
    'next':['下一个动作','Next action'],'follow':['跟随运行','Follow'],
    'diagram-details':['详情','Details'],'legend-button':['图例','Legend']
  }
  function toolbar(){
    for(const [id,text] of Object.entries(actionLabel)){
      const b=document.getElementById(id),label=lang(...text)
      b.setAttribute('aria-label',label)
      b.title=label
      b.replaceChildren()
      addIcon(b,({'diagram-details':'info','legend-button':'legend'})[id]||id)
      if(['follow','diagram-details','legend-button'].includes(id))b.append(el('span',null,label))
    }
    playLabel()
  }
  const playButton=$('#play')
  function playLabel(){
    const playing=playButton.classList.contains('on')
    const resume=RESUME||/继续|Resume/.test(playButton.textContent)
    const label=playing?lang('暂停','Pause'):resume?lang('继续','Resume'):lang('回放','Play')
    playButton.setAttribute('aria-label',label)
    playButton.replaceChildren()
    addIcon(playButton,playing?'pause':'play',15)
    playButton.append(el('span',null,label))
  }
  new MutationObserver(()=>{
    if(!playButton.querySelector('svg'))playLabel()
  }).observe(playButton,{childList:true})
  toolbar()
  const oldTimeline=timeline
  timeline=function(){
    oldTimeline()
    const host=$('#tl')
    const cap=host.querySelector('.tlcap')
    if(!cap)return
    const [meta,dates]=cap.children
    const stats=meta.textContent
    meta.title=stats
    const model=ITEMS.filter(x=>['llm','fail'].includes(x.kind)),failed=model.filter(x=>x.ok===false).length
    meta.replaceChildren()
    addIcon(meta,'track',15)
    meta.append(el('b',null,lang('调用时间线','Timeline')))
    const title=fmt(VIEW.length)+($('#filt').value==='all'?lang(' 个动作',' actions'):lang(' 次模型调用',' model calls'))
    meta.append(el('span',null,title))
    if($('#filt').value==='all')meta.append(el('span',null,fmt(model.length)+lang(' 次模型调用',' model calls')))
    if(failed)meta.append(el('span','tl-failed',fmt(failed)+lang(' 次失败',' failed')))
    meta.append(el('span','tl-hint',lang('柱高为输入 tokens，虚线为阶段分界','Height = input tokens, dashed lines = stages')))
    if(dates){
      const original=dates.textContent
      dates.title=original
      const matches=[...original.matchAll(/\d{1,2}:\d{2}:\d{2}/g)]
      if(matches.length===2&&original.split(' → ')[0]?.split(' ')[0]===original.split(' → ')[1]?.split(' ')[0]){
        dates.textContent=original.split(' ')[0]+'   '+matches[0][0]+'  –  '+matches[1][0]
      }
    }
    host.prepend(cap)
    for(const a of host.querySelectorAll('.tband')){
      a.setAttribute('y',17)
      a.parentElement.append(a)
    }
  }

  const tip=el('div')
  tip.id='map-tip'; tip.hidden=true; tip.setAttribute('aria-hidden','true')
  document.body.append(tip)
  let timer, target
  const marked=[]
  function near(k) {
    const [type,id]=k.split(':')
    function edge(name){
      if(!EDGES[name])return
      EDGES[name].setAttribute('data-related','')
      marked.push(EDGES[name])
    }
    function neighbor(key){
      if(!NODES[key])return
      NODES[key].g.setAttribute('data-neighbor','')
      marked.push(NODES[key].g)
    }
    if(type==='c'){edge(k);edge('c2:'+id)}
    if(type==='n'||type==='p'){
      for(const name of Object.keys(EDGES)){
        if(!name.startsWith('s:'))continue
        const ends=name.slice(2).split('>')
        if(!ends.includes(id)) continue
        if(name==='s:analyze>research'&&id==='analyze')continue
        edge(name)
        const other=ends.find(e=>e!==id)
        neighbor(type+':'+(name==='s:analyze>research'?'rq':other))
      }
      if(id==='analyze'||id==='rq'){edge('rqin');neighbor(id==='rq'?'n:analyze':'n:rq')}
      if(id==='rq'){edge('s:analyze>research');neighbor('n:research')}
      if(id==='coder'||id==='approval')edge('handoff')
    }
    for(const [pid,n,,dest] of PRODS){
      if(type==='n'&&n===id)neighbor('o:'+pid)
      if(type==='o'&&pid===id){edge(k);neighbor('n:'+n);neighbor('c:'+dest)}
    }
  }
  function clearTip(){
    clearTimeout(timer);tip.hidden=true;target=null
    for(const e of marked.splice(0)){e.removeAttribute('data-related');e.removeAttribute('data-neighbor')}
  }
  function showTip(hit){
    if (!hit.isConnected || stage.classList.contains('panning') || stage.inert) return
    const k=hit.dataset.nodeKey, [type,id]=k.split(':')
    const step=ALLSTEPS.find(z=>z[0]===id)
    const title=type==='o'?PRODS.find(z=>z[0]===id)?.[2]:type==='p'?
      STAGES.find(z=>z[0]===id)?.[1]:id==='orchestrator'?'编排器':id==='rq'?'调研问题':NODE_NAME[id]
    tip.replaceChildren(el('strong',null,en()?(EN[k]||title):title))
    const line=(s,css='tip-meta')=>{if(s)tip.append(el('div',css,s))}
    if(type==='c')line(en()?EN[k]:sources[id])
    if(id==='memlib'&&receipts?.projectLibrary?.format==='context')line(lang('当前项目　','Current project   ')+'Common + '+receipts.projectLibrary.label,'tip-route')
    if(id==='memlib'&&receipts?.projectLibrary?.format==='export'){
      line(lang('当前项目　','Current project   ')+receipts.projectLibrary.label,'tip-route')
      line(lang('核心卡 · 阶段包 · 按需卡片','Core · Stage pack · Retrieved cards'))
    }
    if(type==='x'&&id==='orchestrator')line(lang('按状态机推进研究阶段','Runs the research state machine'))
    if(type==='p')line(lang(tasks[STAGES.findIndex(z=>z[0]===id)][1],EN[k]))
    if(type==='n') {
      if(step && !en())line(step[2])
      if(step?.[3].length)line([...new Set(step[3].map(ROLE_TXT))].join('  /  '))
      if(STAT[id])line(STAT[id])
    }
    if(type==='o'){
      const actors=gateActors(id)
      if(actors?.length)line(lang('本次把关　','Gates   ')+actors.map(t=>en()?t:ACTOR_NAME[t]).join(' · '))
      const records=GATE_ID[id]?gateRecs(id):[]
      if(records.length){
        const sentBack=records.filter(r=>r.source!=='existing_check' && r.accepted!==false && r.decision==='return').length
        line(lang('把关 '+records.length+' 次　·　退回 '+sentBack+' 次',records.length+' checks  ·  '+sentBack+' returned'))
      }
    }
    if(receipts){
      const count=receipts.menus[k]?.length||0
      if(type==='c')line(lang('本次装载　'+count+' 次',count+' requests with matching content'))
      else if(!STAT[id])line(lang('本次记录　','Records   ')+count)
    }
    const routes=(tags[id]||[]).map(t=>[t,policy.routes?.[t]]).filter(([,a])=>a)
    if(routes.length){
      line(lang('内核策略  ','Kernel policy  ')+policy.version+lang('　·　Context 模式　·　补充上限',' · Context mode · Supplement limit'),'tip-route')
      for(const [tag,plan] of routes){
        const scope=plan.sources.map(labelOf)
        if(plan.sources.includes('reading'))scope.push(labelOf('history'))
        if(plan.background)scope.unshift(lang('背景','background'))
        const mode=tag==='coder.gateway:next'?lang('编码续轮','coding follow-up'):tag
        line(mode+'　'+fmt(plan.limit)+' tokens','map-strong')
        if(scope.length)line(scope.join(' · '))
      }
    }
    tip.hidden=false
    const b=hit.getBoundingClientRect(), r=tip.getBoundingClientRect()
    const posX=Math.max(8,Math.min(innerWidth-r.width-8,b.left+b.width/2-r.width/2))
    const posY=b.bottom+12+r.height<innerHeight?b.bottom+12:Math.max(6,b.top-r.height-12)
    tip.style.left=posX+'px';tip.style.top=posY+'px'
  }
  stage.addEventListener('pointerover',e=>{
    const hit=e.target.closest('[data-node-key]')
    if(hit===target)return
    clearTip()
    if(!hit||e.buttons||e.pointerType==='touch')return
    target=hit
    near(hit.dataset.nodeKey)
    timer=setTimeout(()=>showTip(hit),520)
  })
  for (const type of ['pointerleave','pointerdown','scroll','click','keydown'])stage.addEventListener(type,clearTip,{capture:true,passive:true})
  window.addEventListener('blur',clearTip)
  window.addEventListener('resize',clearTip)
  draw()
})()
