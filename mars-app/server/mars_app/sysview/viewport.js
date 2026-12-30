// Keep SVG paths in the original diagram coordinates. The viewport scrolls natively.
;(() => {
  class Camera {
    constructor(width, height, top) {
      this.w = width
      this.h = height
      this.top = top
      this.zoom = 1
      this.home()
    }
    home() {
      this.x = this.w / 2
      this.y = this.top + this.h / 2
      this.zoom = 1
    }
    get scale() { return this.fit * this.zoom }
    get atHome() {
      return this.zoom === 1 && Math.abs(this.x - this.w/2) < .01 &&
        Math.abs(this.y - this.top - this.h/2) < .01
    }
    resize(width, height) {
      const fixedScale = this.zoom > 1 ? this.scale : 0
      this.width = width
      this.height = height
      const pad = Math.min(28, width * .027, height * .04)
      this.fit = Math.min((width - pad) / this.w, (height - pad) / this.h)
      if (fixedScale) {
        if (fixedScale <= this.fit) this.home()
        else this.zoom = fixedScale / this.fit
      }
      this.limit()
    }
    limit() {
      // Leave a little room for dragging at fit, while keeping the graph reachable.
      const boundary = (val, size, view) => {
        const lower = Math.min(size * .32, view / this.scale * .32)
        return Math.max(lower, Math.min(size - lower, val))
      }
      this.x = boundary(this.x, this.w, this.width)
      this.y = this.top + boundary(this.y - this.top, this.h, this.height)
    }
    change(newZoom) {
      this.zoom = Math.max(1, Math.min(Math.max(8, 2.4 / this.fit), newZoom))
      if (this.zoom === 1) { this.home(); return }
      this.limit()
    }
    pan(dx,dy) {
      this.x -= dx / this.scale
      this.y -= dy / this.scale
      this.limit()
    }
  }

  const stage = document.querySelector('#stage')
  const cam = new Camera(W, H + 57, -48)
  const controls = el('div','map-controls')
  controls.setAttribute('role','group')
  const buttons = {}
  function control(id, path, zh, en, text) {
    const b = el('button')
    b.id = id
    b.type = 'button'
    b.setAttribute('aria-controls','stage')
    if (path) {
      const ico = sv('svg',{viewBox:'0 0 24 24',width:17,height:17,fill:'none',stroke:'currentColor',
        'stroke-width':1.8,'stroke-linejoin':'round','stroke-linecap':'round','aria-hidden':true},b)
      sv('path',{d:path},ico)
    }
    if (text) b.append(el('span',null,text))
    buttons[id] = {b,zh,en}
    controls.append(b)
    return b
  }
  const fit = control('map-fit','M8 4H4v4m12-4h4v4m0 8v4h-4M4 16v4h4M7 9h10v6H7z','适应窗口','Fit to window','适应窗口')
  const minus = control('map-out','M5 12h14','缩小','Zoom out')
  const percent = control('map-scale',null,'原始大小','Actual size')
  const plus = control('map-in','M5 12h14M12 5v14','放大','Zoom in')
  const spacer=document.querySelector('header .sp')
  spacer.before(controls)
  stage.tabIndex = 0
  stage.setAttribute('aria-keyshortcuts','0 1 + - ArrowLeft ArrowRight ArrowUp ArrowDown')
  stage.setAttribute('role','region')
  let frame, scrollX = 0, scrollY = 0
  // Scroll an oversized drawing with the browser's own scrollbars, keeping the
  // same centre for the next drag, resize or explicit zoom-button click.
  stage.addEventListener('scroll', () => {
    if (!cam.scale) return
    cam.x += (stage.scrollLeft - scrollX) / cam.scale
    cam.y += (stage.scrollTop - scrollY) / cam.scale
    scrollX = stage.scrollLeft
    scrollY = stage.scrollTop
  }, {passive:true})
  function render() {
    frame = 0
    if (!cam.fit || !SVG) return
    const x = cam.x - cam.width / (2 * cam.scale)
    const y = cam.y - cam.height / (2 * cam.scale)
    const width = Math.max(cam.width, Math.round(cam.w * cam.scale))
    const height = Math.max(cam.height, Math.round(cam.h * cam.scale))
    SVG.style.width = width + 'px'
    SVG.style.height = height + 'px'
    stage.scrollLeft = Math.round(x * cam.scale)
    stage.scrollTop = Math.round((y - cam.top) * cam.scale)
    scrollX = stage.scrollLeft
    scrollY = stage.scrollTop
    SVG.setAttribute('viewBox', [
      x - scrollX / cam.scale, y - scrollY / cam.scale,
      width / cam.scale, height / cam.scale
    ].join(' '))
    const label = Math.round(cam.scale * 100) + '%'
    if (percent.textContent !== label) percent.textContent = label
    minus.disabled = cam.atHome
    plus.disabled = cam.zoom >= Math.max(8,2.4 / cam.fit) - .0001
    fit.setAttribute('aria-pressed',String(cam.atHome))
  }
  function schedule() { if (!frame) frame = requestAnimationFrame(render) }
  function measure() {
    const width = stage.clientWidth, height = stage.clientHeight
    if (width > 0 && height > 0) { cam.resize(width,height); render() }
  }
  function labels() {
    const en = LANG === 'en'
    controls.setAttribute('aria-label',en?'Diagram zoom':'框图缩放')
    stage.setAttribute('aria-label',en?'System diagram, drag to pan, press 0 to fit':'系统框图，拖动平移，按 0 适应窗口')
    for (const {b,zh,en:eng} of Object.values(buttons)) {
      b.title = en ? eng : zh
      b.setAttribute('aria-label',b.title)
    }
    fit.querySelector('span').textContent = en ? 'Fit' : '适应窗口'
    fit.title += ' (0)'
    percent.title += ' (1) · 100%'
    measure()
  }
  new ResizeObserver(measure).observe(stage)
  new MutationObserver(labels).observe(stage,{childList:true})
  labels()
  function home(){ cam.home(); render() }
  function actual(){ cam.change(1 / cam.fit); render() }
  function step(delta){ cam.change(cam.zoom * Math.pow(1.3,delta)); render() }
  fit.onclick = home
  percent.onclick = actual
  minus.onclick = () => step(-1)
  plus.onclick = () => step(1)
  let pointer, suppressUntil = 0
  stage.addEventListener('pointerdown', e => {
    if (!cam.fit || !e.isPrimary || ![0,1].includes(e.button)) return
    suppressUntil = 0
    pointer = {x:e.clientX,y:e.clientY,id:e.pointerId,active:false}
    if (e.button === 1) e.preventDefault()
  })
  window.addEventListener('pointermove', e => {
    if (!pointer || pointer.id !== e.pointerId) return
    if (!e.buttons && e.pointerType === 'mouse') { endPan(e); return }
    const dx=e.clientX-pointer.x, dy=e.clientY-pointer.y
    if (!pointer.active) {
      if (Math.hypot(dx,dy) < 4) return
      pointer.active = true
      stage.classList.add('panning')
      if (stage.hasPointerCapture(e.pointerId) === false) stage.setPointerCapture(e.pointerId)
    }
    pointer.x=e.clientX; pointer.y=e.clientY
    cam.pan(dx,dy)
    schedule()
  },true)
  function endPan(e) {
    if (!pointer || (e.pointerId != null && e.pointerId !== pointer.id)) return
    if (pointer.active) {
      suppressUntil = performance.now() + 400
      stage.classList.remove('panning')
      if (stage.hasPointerCapture(pointer.id)) stage.releasePointerCapture(pointer.id)
    }
    pointer = null
  }
  for (const type of ['pointerup','pointercancel','lostpointercapture']) window.addEventListener(type,endPan,true)
  // Clicking a box can move focus away from a toolbar button before pointermove.
  // Only losing the window itself cancels the gesture.
  window.addEventListener('blur',endPan)
  window.addEventListener('click', e => {
    if (e.detail && stage.contains(e.target) && performance.now() < suppressUntil) {
      e.stopImmediatePropagation()
      e.preventDefault()
      suppressUntil = 0
    }
  },true)
  stage.addEventListener('dblclick', e => {
    if (!e.target.closest('[data-node-key],#asmg[data-real]')) home()
  })
  document.addEventListener('keydown',e=>{
    if (e.metaKey || e.ctrlKey || e.altKey || e.target.closest('input,textarea,select,dialog,[contenteditable=true]')) return
    if (e.key === '0') home()
    else if (e.key === '1') actual()
    else if (e.key === '+' || e.key === '=') step(1)
    else if (e.key === '-' || e.key === '_') step(-1)
    else if (stage.contains(e.target) && /^Arrow/.test(e.key)) {
      cam.pan(({ArrowLeft:55,ArrowRight:-55})[e.key] || 0,({ArrowUp:55,ArrowDown:-55})[e.key] || 0)
      render()
    } else return
    e.preventDefault()
  })
  stage.addEventListener('focusin',e=>{
    if (!e.target.matches('[data-node-key]:focus-visible')) return
    const r=e.target.getBoundingClientRect(), host=stage.getBoundingClientRect()
    if (r.left<host.left || r.top<host.top || r.right>host.right || r.bottom>host.bottom) {
      cam.pan(host.left+host.width/2-r.x-r.width/2,host.top+host.height/2-r.y-r.height/2)
      render()
    }
  })
})()
