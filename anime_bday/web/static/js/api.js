export class ApiError extends Error {
  constructor(status, error) {
    super(error?.message || '请求失败（' + status + '）');
    this.status = status;
    this.code = error?.code;
    this.detail = error?.detail;
  }
}
export async function api(path, { method = 'GET', body, signal } = {}) {
  const form = body instanceof FormData;
  const response = await fetch('/api' + path, {
    method,
    signal,
    credentials: 'same-origin',
    cache: 'no-store',
    headers: body !== undefined && !form ? { 'Content-Type': 'application/json' } : {},
    body: body === undefined || form ? body : JSON.stringify(body),
  });
  let data;
  try {
    data = await response.json();
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    if (response.ok && response.status !== 204)
      throw new ApiError(response.status, { message: '服务器返回的数据格式异常，请稍后重试。' });
  }
  if (!response.ok) {
    if (response.status === 401 && path !== '/auth/login')
      window.dispatchEvent(new Event('session-expired'));
    throw new ApiError(response.status, data?.error);
  }
  return data;
}
export const post = (path, body) => api(path, { method: 'POST', body });
export const put = (path, body) => api(path, { method: 'PUT', body });
export const patch = (path, body) => api(path, { method: 'PATCH', body });
export const remove = (path) => api(path, { method: 'DELETE' });
export const runPath = (id) => '/admin/runs/' + encodeURIComponent(id);
