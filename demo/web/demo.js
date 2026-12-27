const $ = id => document.getElementById(id)
const stops = [[94,285],[192,285],[192,162],[275,162],[400,162],[484,246],[603,246]]
const alternate = [[575,84],[400,84],[400,162],...stops.slice(3)]
const origin = {lat:12.935,lng:77.615}
const point = ([x,y]) => ({lat:origin.lat+(162-y)/20000, lng:origin.lng+(x-275)/20000})
const steps = [
  ['Place order','Customer','Order placed'], ['Pay ₹349','Payment','Payment confirmed'],
  ['Accept order','Restaurant','Order accepted'], ['Mark food ready','Restaurant','Food ready'],
  ['Accept offer','Rider','Rider assigned'], ['Pick up order','Rider','Picked up'],
  ['Deliver order','Rider','Delivered']
]
const names = ['Mira','Arun']
const titles = {PLACED:'Placed',ACCEPTED:'Accepted',READY:'Ready',PICKED_UP:'Picked up',DELIVERED:'Delivered',CANCELLED:'Cancelled'}
const state = JSON.parse(sessionStorage.getItem('demo') || '{}')
let actors = state.actors, order = state.order, pos = state.pos || 0, rider = state.rider
let paid = state.paid, key = state.key || crypto.randomUUID()
let busy = false, running = false, offer = null, stream, timer, ready = false
const finished = () => ['CANCELLED','DELIVERED'].includes(order?.status)
const path = () => '/api/orders/' + order.id
const route = i => i === 1 ? alternate : stops
const stage = () => !order ? 0 : ({PLACED:paid?2:1, ACCEPTED:3, READY:rider==null?4:5, PICKED_UP:6, DELIVERED:7})[order.status]
function save() {
  sessionStorage.setItem('demo',JSON.stringify({actors,order,pos,rider,paid,key,cancelStep:state.cancelStep}))
}

function log(role, text, source='') {
  const row = document.createElement('li')
  const time = new Date().toTimeString().slice(0,8)
  for (const [tag,value] of [['span',time],['b',role],['div',text],['code',source]]) {
    const el = document.createElement(tag)
    el.textContent = value
    row.append(el)
  }
  $('log').prepend(row)
  if ($('log').children.length > 30) $('log').lastChild.remove()
}

async function api(url, actor, body, extra={}) {
  const headers = {...extra}
  if (actor) headers.Authorization = 'Bearer '+actor.token
  if (body) headers['Content-Type'] = 'application/json'
  const response = await fetch(url,{method:body?'POST':'GET',headers,body:JSON.stringify(body)})
  const data = await response.json()
  if (!response.ok) {
    const error = new Error(data.error?.message || 'Request failed')
    error.status = response.status
    throw error
  }
  return data
}

function error(e) {
  running = false
  $('error').textContent = e.message
  if (!ready) $('health').textContent = 'Setup failed'
  $('error').hidden = false
  render()
}

function render() {
  const n = stage(), done = finished(), assigned = rider != null
  $('status').textContent = titles[order?.status] || 'Not placed'
  $('order').textContent = order ? '#'+order.id.slice(0,8) : 'New order'
  $('order').title = order?.id || ''
  $('driver').textContent = assigned && !done ? names[rider] : '—'
  $('run').hidden = done
  $('run').disabled = !ready || busy
  $('run').innerHTML = running ? '<span>Ⅱ</span> Pause' : '<span>▶</span> '+(order?'Resume demo':'Run demo')
  $('cancel').hidden = !order || done || n === 6
  $('cancel').disabled = busy
  $('stream').hidden = !order || done
  if (done) $('eta').textContent = order.status==='DELIVERED' ? '0 sec' : '—'
  $('steps').innerHTML = steps.map(([label,who,completed],i) => {
    const past = i < (n ?? state.cancelStep ?? 0)
    return '<li class="'+(past?'done':n===i?'active':'')+'"><i>'+(past?'✓':i+1)+'</i>'+
      (past?completed:label)+'<small>'+who+'</small></li>'
  }).join('')
  const move = n===5 && pos<3 || n===6 && pos<6
  let action = done ? 'New order' : steps[n][0]
  if (move) action = n===5 ? 'Move toward restaurant' : 'Move toward drop-off'
  if (n===4) action = offer ? 'Accept offer · '+names[offer.index] : 'Finding a rider…'
  $('action').textContent = busy ? 'Working…' : action+'  →'
  $('action').disabled = !ready || busy || running || (n===4 && !offer)
  $('detail').textContent = order ? (paid?'Paid':'Unpaid')+' · ₹349' : 'Local demo'
  $('route').setAttribute('stroke-dasharray',assigned ? 'none':'7 9')
  $('path').setAttribute('d',rider===1 ? 'M575 84H400V162H275H400L484 246H603':'M94 285H192V162H400L484 246H603')
  names.forEach((name,i) => {
    const marker = $(name.toLowerCase())
    marker.style.opacity = done ? 0 : assigned && rider!==i ? .36 : 1
    if (!assigned) marker.style.transform = 'translate('+route(i)[0].join('px,')+'px)'
  })
}

function snapshot(data) {
  order.status = data.status
  if (data.rider_id) {
    const index = actors.riders.findIndex(a=>a.id===data.rider_id)
    if (index<0) throw new Error('This delivery is assigned to a different demo session.')
    rider = index
  }
  const sec = data.eta_seconds
  $('eta').textContent = sec == null ? '—' : sec<60 ? sec+' sec' : Math.ceil(sec/60)+' min'
  if (rider!=null) {
    const marker = $(names[rider].toLowerCase())
    marker.style.visibility = data.location ? 'visible':'hidden'
    if (data.location) {
      const x = 275+(data.location.lng-origin.lng)*20000
      const y = 162-(data.location.lat-origin.lat)*20000
      marker.style.transform = 'translate('+x+'px,'+y+'px)'
    }
  }
  log('SSE',titles[data.status]+(sec!=null?' · ETA '+sec+'s':''),'GET /track')
  save()
  render()
}

// Fetch supports the Authorization header required by the customer stream.
async function connect() {
  stream?.abort()
  const controller = stream = new AbortController()
  const indicator = $('stream')
  indicator.textContent = 'Connecting'
  try {
    const response = await fetch(path()+'/track',{
      headers:{Authorization:'Bearer '+actors.customers[0].token},signal:controller.signal
    })
    if (!response.ok) throw new Error('Tracking failed ('+response.status+')')
    indicator.textContent = 'Live SSE'
    indicator.title = 'Disconnect tracking'
    indicator.classList.add('on')
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
    let buffer = ''
    while (true) {
      const {done,value} = await reader.read()
      if (done) break
      buffer += value
      const frames = buffer.split('\n\n')
      buffer = frames.pop()
      for (const frame of frames) {
        const line = frame.split('\n').find(s=>s.startsWith('data: '))
        if (line && stream===controller) snapshot(JSON.parse(line.slice(6)))
      }
    }
  } catch(e) {
    if (!controller.signal.aborted) log('SSE',e.message)
  } finally {
    if (stream===controller) disconnect()
  }
}
function disconnect() {
  stream?.abort()
  stream = null
  $('stream').textContent = 'Reconnect'
  $('stream').title = 'Reconnect tracking'
  $('stream').classList.remove('on')
}

async function ping(index, step) {
  const actor = actors.riders[index]
  await api('/api/riders/'+actor.id+'/location',actor,point(route(index)[step]))
}
async function heartbeat() {
  if (!order || finished() || busy) return
  if (rider==null) await Promise.all([ping(0,0),ping(1,0)])
  else await ping(rider,pos)
}

async function offers() {
  if (busy || stage()!==4) return
  const id = order.id
  const results = await Promise.all(actors.riders.map(async (actor,index)=>{
    const {offers} = await api('/api/riders/'+actor.id+'/offers',actor)
    const item = offers.find(o=>o.order_id===id)
    if (item) return {...item,index}
  }))
  if (order?.id!==id || stage()!==4) return
  const next = results.find(Boolean)
  if (next?.offer_id !== offer?.offer_id) {
    offer = next
    log('Dispatch',offer ? 'Offer sent to '+names[offer.index] : 'Offer expired','GET /offers')
    render()
    schedule()
  }
}

async function status(target,actor) {
  order = await api(path()+'/status',actor,{status:target})
  log(actor===actors.restaurants[0]?'Restaurant':'Rider',titles[target],'POST /status')
}

function schedule() {
  clearTimeout(timer)
  if (finished()) running = false
  if (running && !busy && (stage()!==4 || offer)) timer = setTimeout(()=>advance(),1800)
  render()
}

async function advance(cancel=false) {
  if (busy) return
  busy = true
  $('error').hidden = true
  render()
  const n = stage(), customer = actors.customers[0], restaurant = actors.restaurants[0]
  try {
    if (cancel) {
      running = false
      state.cancelStep = n
      await status('CANCELLED',restaurant)
    } else if (finished()) {
      disconnect()
      pos = 0
      rider = offer = order = null
      paid = false
      key = crypto.randomUUID()
      $('eta').textContent = '—'
      for (const name of names) $(name.toLowerCase()).style.visibility = 'visible'
    } else if (n===0) {
      const body = {restaurant_id:restaurant.id,total:34900,dropoff:point(stops[6])}
      const create = ()=>api('/api/orders',customer,body,{'Idempotency-Key':key})
      order = await create()
      connect()
      const retry = await create()
      if (retry.id!==order.id) throw new Error('Checkout retry created a duplicate')
      log('Customer','Order placed · retry returned the same ID','POST /orders')
    } else if (n===1) {
      await api('/demo/orders/'+order.id+'/pay',customer,{})
      paid = true
      log('Payment','Signed webhook verified','POST /payments/webhook')
    } else if (n===2) await status('ACCEPTED',restaurant)
    else if (n===3) {
      await Promise.all([ping(0,0),ping(1,0)])
      await status('READY',restaurant)
    } else if (n===4 && offer) {
      const {index,offer_id} = offer, actor = actors.riders[index]
      await api('/api/riders/'+actor.id+'/offers/'+offer_id+'/accept',actor,{})
      rider = index
      log('Rider',names[index]+' accepted the offer','POST /accept')
    } else if (n===5 && pos===3) await status('PICKED_UP',actors.riders[rider])
    else if (n===6 && pos===6) await status('DELIVERED',actors.riders[rider])
    else if (rider!=null) {
      await ping(rider,pos+1)
      pos++
      log('Rider',names[rider]+' sent a position','POST /location')
    }
  } catch(e) {
    if (n===4) offer=null
    error(e)
  } finally {
    busy = false
    save()
    schedule()
  }
}

async function setup() {
  if (actors) {
    try {
      await api('/api/actors/me',actors.customers[0])
      if (order) order = await api(path(),actors.customers[0])
    } catch(e) {
      if (e.status!==401 && e.status!==404) throw e
      sessionStorage.removeItem('demo')
      return location.reload()
    }
  } else {
    actors = await api('/api/eval/actors',null,{customers:1,restaurants:1,riders:2,near:origin,rider_capacity:2})
  }
  save()
  ready = true
  $('health').textContent = 'API online'
  $('health').classList.add('on')
  log('Setup','Customer, restaurant and two riders ready','POST /eval/actors')
  if (order) connect()
  render()
  setInterval(()=>heartbeat().catch(error),5000)
  setInterval(()=>offers().catch(error),1000)
}
$('action').onclick = ()=>advance()
$('cancel').onclick = ()=>advance(true)
$('run').onclick = ()=>{
  running = !running
  if (running) advance()
  else schedule()
}
$('stream').onclick = ()=>stream ? disconnect() : connect()
render()
setup().catch(error)
