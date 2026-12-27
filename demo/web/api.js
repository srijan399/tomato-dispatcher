async function apiRequest(url, actor, body, extra={}) {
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

export const api = {
  actors: body => apiRequest('/api/eval/actors',null,body),
  identity: actor => apiRequest('/api/actors/me',actor),
  create: (actor,body,key) => apiRequest('/api/orders',actor,body,{'Idempotency-Key':key}),
  order: (actor,id) => apiRequest('/api/orders/'+id,actor),
  pay: (actor,id) => apiRequest('/demo/orders/'+id+'/pay',actor,{}),
  status: (actor,id,status) => apiRequest('/api/orders/'+id+'/status',actor,{status}),
  ping: (actor,point) => apiRequest('/api/riders/'+actor.id+'/location',actor,point),
  offers: actor => apiRequest('/api/riders/'+actor.id+'/offers',actor),
  accept: (actor,id) => apiRequest('/api/riders/'+actor.id+'/offers/'+id+'/accept',actor,{}),
  track: (actor,id,signal) => fetch('/api/orders/'+id+'/track',{
    headers:{Authorization:'Bearer '+actor.token},signal
  })
}
