import { useCallback, useEffect, useState } from 'react';
import Login from './components/Login';
import StudentView from './components/StudentView';
import TeacherView from './components/TeacherView';
import AgentChatPanel from './components/AgentChatPanel';
import Toast from './components/Toast';
import Icon from './components/Icon';
import { useToast } from './components/useToast';
import { api, broadcastAuthChanged, describeEmail, onAuthChanged, setSessionUser } from './api';

export default function App() {
  // 登入狀態以後端 session 為準（/api/auth/me），不再存 localStorage
  const [currentUser, setCurrentUser] = useState(null);
  const [term, setTerm] = useState(null);
  const [checking, setChecking] = useState(true);
  // 聊天機器人完成加退選／登錄成績後遞增，通知頁面重新載入資料
  const [dataVersion, setDataVersion] = useState(0);
  // 聊天機器人要求在選課頁列出課程（套用系所／關鍵字並查詢）
  const [agentSearch, setAgentSearch] = useState(null);
  // 聊天機器人要求在教師頁開啟某門課的名單／列出所有授課課程
  const [teacherNav, setTeacherNav] = useState(null);
  // 右側選課助理是否展開
  const [chatOpen, setChatOpen] = useState(true);

  const { toast, notify, close } = useToast();
  const handleAgentActions = useCallback((actions) => {
    if (actions.some((a) => a.ok && ['enroll', 'drop', 'score'].includes(a.type))) {
      setDataVersion((v) => v + 1);
    }
    // 聊天機器人加退選成功時，與網頁按鈕相同：彈出結果與寄信狀態
    const written = actions.find((a) => a.ok && (a.type === 'enroll' || a.type === 'drop'));
    if (written?.message) {
      notify('success', written.message, describeEmail(written.email));
    }
    const search = actions.find((a) => a.type === 'search');
    if (search) {
      setAgentSearch({ department: search.department, keyword: search.keyword, nonce: Date.now() });
    }
    const nav = actions.find((a) => a.type === 'roster' || a.type === 'teacher_courses');
    if (nav) {
      setTeacherNav({ courseId: nav.course_id ?? null, showAllTerms: !!nav.show_all_terms, nonce: Date.now() });
    }
  }, [notify]);

  // 切換使用者（登入、登出、session 逾時）時，清除上一位使用者留下的頁面狀態，
  // 避免例如聊天機器人的查詢條件被下一位使用者沿用
  const switchUser = useCallback((user, nextTerm) => {
    setSessionUser(user?.user_id);
    setAgentSearch(null);
    setTeacherNav(null);
    setDataVersion(0);
    setCurrentUser(user);
    if (nextTerm !== undefined) setTerm(nextTerm);
  }, []);

  // 依後端 session 同步此分頁的登入者（其他分頁登入／登出了別的帳號時使用）
  const syncWithSession = useCallback(
    (message) =>
      api
        .me()
        .then((data) => {
          switchUser(data.user, data.term);
          const text = message?.(data.user);
          if (text) notify('warning', text);
        })
        .catch(() => switchUser(null)),
    [notify, switchUser]
  );

  // 任何 API 回傳 401（session 過期）都導回登入頁；其餘錯誤彈出後端提供的原因。
  // 以 useCallback 固定參照，避免子元件的 effect 因此反覆執行。
  const handleApiError = useCallback(
    (err) => {
      if (err.code === 'SESSION_USER_CHANGED') {
        syncWithSession((u) =>
          u
            ? `此瀏覽器的登入帳號已在其他分頁切換為 ${u.name}（${u.user_id}），剛才的操作未執行，本分頁已同步。`
            : '此瀏覽器已在其他分頁登出。'
        );
        return;
      }
      if (err.status === 401) {
        switchUser(null);
        notify('error', '登入已逾時，請重新登入。');
        return;
      }
      notify('error', err.message);
    },
    [notify, switchUser, syncWithSession]
  );

  // 其他分頁登入或登出時，立即同步此分頁顯示的帳號
  useEffect(
    () =>
      onAuthChanged(() =>
        syncWithSession((u) => (u ? `已在其他分頁登入 ${u.name}（${u.user_id}），本分頁已同步切換。` : null))
      ),
    [syncWithSession]
  );

  useEffect(() => {
    api
      .me()
      .then((data) => {
        setSessionUser(data.user?.user_id);
        setCurrentUser(data.user);
        setTerm(data.term);
      })
      .catch(() => setCurrentUser(null))
      .finally(() => setChecking(false));
  }, []);

  const handleLoginSuccess = (data) => {
    switchUser(data.user, data.term);
    broadcastAuthChanged();
  };

  const handleLogout = async () => {
    try {
      await api.logout();
    } catch {
      // 即使後端登出失敗，前端仍回到登入頁
    }
    switchUser(null);
    broadcastAuthChanged();
  };

  if (checking) {
    return <div className="loading">載入中…</div>;
  }

  if (!currentUser) {
    return (
      <>
        <Toast toast={toast} onClose={close} />
        <Login onLoginSuccess={handleLoginSuccess} />
      </>
    );
  }

  const isStudent = currentUser.role === 'student';

  return (
    <>
      <Toast toast={toast} onClose={close} />

      {/* 頂部列 */}
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">XX</div>
          <div className="brand-name">XX大學選課系統</div>
          {term && <span className="badge badge-primary">{term.academic_year} 學期</span>}
        </div>

        <div className="user-chip">
          <div className="avatar">{initials(currentUser.name)}</div>
          <div className="user-meta">
            <div className="name">
              {currentUser.name}
              <span className={`badge ${isStudent ? 'badge-primary' : 'badge-success'}`}>
                {isStudent ? '學生' : '教師'}
              </span>
            </div>
            <div className="detail">
              {currentUser.user_id}・{currentUser.department}
              {currentUser.email && `・${currentUser.email}`}
            </div>
          </div>
          <button type="button" className="btn btn-ghost btn-sm" onClick={handleLogout}>
            <Icon name="logout" size={16} />
            登出
          </button>
        </div>
      </header>

      <div className={`workspace ${chatOpen ? 'with-chat' : ''}`}>
        <main>
          {isStudent ? (
            <StudentView
              key={currentUser.user_id}
              term={term}
              notify={notify}
              onApiError={handleApiError}
              dataVersion={dataVersion}
              agentSearch={agentSearch}
            />
          ) : (
            <TeacherView
              key={currentUser.user_id}
              currentUser={currentUser}
              term={term}
              notify={notify}
              onApiError={handleApiError}
              dataVersion={dataVersion}
              teacherNav={teacherNav}
            />
          )}
        </main>

        {/* 收合時保留元件（不卸載），對話內容不會消失 */}
        <aside className="chat-dock" style={chatOpen ? undefined : { display: 'none' }}>
          <AgentChatPanel
            key={currentUser.user_id}
            currentUser={currentUser}
            onActions={handleAgentActions}
            onApiError={handleApiError}
            onClose={() => setChatOpen(false)}
          />
        </aside>
      </div>

      {!chatOpen && (
        <button type="button" className="chat-fab" onClick={() => setChatOpen(true)}>
          <Icon name="chat" size={18} />
          選課助理
        </button>
      )}
    </>
  );
}

// 頭像文字：中文姓名取後兩字，英文姓名取首字母
function initials(name = '') {
  if (/[一-鿿]/.test(name)) return name.slice(-2);
  return name
    .split(/\s+/)
    .filter(Boolean)
    .map((w) => w[0])
    .join('')
    .slice(0, 2)
    .toUpperCase();
}
