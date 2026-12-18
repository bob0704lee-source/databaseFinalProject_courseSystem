// 後端 API 呼叫。所有規則檢核都在後端；前端只負責顯示結果與錯誤訊息。
//
// 失敗時丟出 ApiError，其 message 為後端提供的中文訊息，可直接顯示於彈窗。

export class ApiError extends Error {
  constructor({ status, code, message, detail }) {
    super(message);
    this.status = status;
    this.code = code;
    this.detail = detail || {};
  }
}

function readCookie(name) {
  const match = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : null;
}

let csrfReady = null;
function ensureCsrf() {
  if (readCookie('csrftoken')) return Promise.resolve();
  if (!csrfReady) {
    csrfReady = fetch('/api/auth/csrf', { credentials: 'same-origin' }).finally(() => {
      csrfReady = null;
    });
  }
  return csrfReady;
}

// 此分頁畫面上的登入者。同一瀏覽器的分頁共用 session cookie，
// 每個請求以 X-App-User 帶上，後端發現與 session 不一致（其他分頁換了帳號）即拒絕執行。
let sessionUserId = null;
export function setSessionUser(userId) {
  sessionUserId = userId || null;
}

// 通知同一瀏覽器的其他分頁：登入帳號已變更
const authChannel = typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('auth') : null;
export function broadcastAuthChanged() {
  authChannel?.postMessage('changed');
}
export function onAuthChanged(handler) {
  if (!authChannel) return () => {};
  authChannel.addEventListener('message', handler);
  return () => authChannel.removeEventListener('message', handler);
}

async function request(method, url, body) {
  const options = { method, credentials: 'same-origin', headers: {} };
  if (sessionUserId) options.headers['X-App-User'] = sessionUserId;

  if (method !== 'GET') {
    await ensureCsrf();
    options.headers['X-CSRFToken'] = readCookie('csrftoken') || '';
  }
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }

  let res;
  try {
    res = await fetch(url, options);
  } catch {
    throw new ApiError({ status: 0, code: 'NETWORK_ERROR', message: '無法連線到伺服器，請確認後端是否已啟動。' });
  }

  let data = null;
  try {
    data = await res.json();
  } catch {
    // 非 JSON 回應（例如 CSRF 失敗時 Django 回傳的 HTML）
  }

  if (!res.ok || (data && data.ok === false)) {
    if (res.status === 403 && !data) {
      throw new ApiError({ status: 403, code: 'CSRF_FAILED', message: '安全驗證失敗，請重新整理頁面後再試一次。' });
    }
    throw new ApiError({
      status: res.status,
      code: data?.code || 'HTTP_ERROR',
      message: data?.message || `伺服器錯誤（${res.status}）`,
      detail: data?.detail,
    });
  }
  return data;
}

const q = (params) => {
  const s = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== '' && v != null));
  return s.toString() ? `?${s}` : '';
};

export const api = {
  // 登入／身分
  me: () => request('GET', '/api/auth/me'),
  login: (email, password) => request('POST', '/api/auth/login', { email, password }),
  logout: () => request('POST', '/api/auth/logout'),
  demoAccounts: () => request('GET', '/api/auth/demo-accounts'),

  // 課程查詢
  searchCourses: ({ department, keyword }) => request('GET', `/api/courses${q({ department, keyword })}`),

  // 學生
  myEnrollments: ({ history = false } = {}) =>
    request('GET', `/api/student/enrollments${history ? '?history=1' : ''}`),
  enroll: (courseId) => request('POST', '/api/student/enrollments', { course_id: courseId }),
  drop: (courseId) => request('DELETE', `/api/student/enrollments/${courseId}`),

  // 教師
  teacherCourses: () => request('GET', '/api/teacher/courses'),
  roster: (courseId) => request('GET', `/api/teacher/courses/${courseId}/roster`),
  setScore: (enrollmentId, score) =>
    request('PUT', `/api/teacher/enrollments/${enrollmentId}/score`, { score }),

  // 聊天機器人（LangGraph Agent）
  agentChat: (message) => request('POST', '/api/agent/chat', { message }),
  agentReset: () => request('POST', '/api/agent/reset'),
};

// 加退選成功後，依寄信結果產生附加說明
export function describeEmail(email) {
  if (!email) return null;
  switch (email.status) {
    case 'sent':
      return { type: 'info', text: `確認信已寄至 ${email.recipient}` };
    case 'logged':
      return { type: 'info', text: `確認信已記錄（測試模式，未實際寄出）：${email.recipient}` };
    case 'skipped':
      return { type: 'warning', text: '此帳號未設定電子郵件，未寄送確認信。' };
    case 'failed':
      return { type: 'warning', text: `選課已完成，但確認信寄送失敗：${email.error || '未知錯誤'}` };
    default:
      return null;
  }
}
