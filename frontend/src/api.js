export class ApiError extends Error {
  constructor(status, detail) {
    super(typeof detail === 'string' ? detail : (detail?.message ?? detail?.en ?? JSON.stringify(detail)))
    this.status = status
    this.detail = detail
  }
}

async function send(path, { token, method = 'GET', body, form, timeout = 30000 } = {}) {
  const headers = {}
  if (token) headers.Authorization = `Bearer ${token}`
  if (body) headers['Content-Type'] = 'application/json'
  const abort = new AbortController()
  const timer = setTimeout(() => abort.abort(), timeout)
  try {
    return await fetch(`/api${path}`, { method, headers, signal: abort.signal, body: form ?? (body && JSON.stringify(body)) })
  } catch {
    throw new ApiError(0, 'Network error')
  } finally {
    clearTimeout(timer)
  }
}

async function check(response) {
  if (response.ok) return response
  const data = await response.json().catch(() => ({}))
  throw new ApiError(response.status, data.detail ?? response.statusText)
}

export async function api(path, options) {
  const response = await check(await send(path, options))
  return response.json().catch(() => ({}))
}

/** For authenticated files, which an <img src> cannot fetch by itself. */
export async function apiBlob(path, options) {
  return (await check(await send(path, options))).blob()
}
