import { useEffect, useState } from 'react';
import { api } from '../api';
import Icon from './Icon';

// 須與後端 settings.LOGIN_EMAIL_DOMAINS 一致（後端仍會再驗證一次）
const ALLOWED_EMAIL_DOMAINS = ['gmail.com', 'yahoo.com.tw', 'mail.ntust.edu.tw'];
const EMAIL_PATTERN = new RegExp(
  `^[^\\s@]+@(${ALLOWED_EMAIL_DOMAINS.map((d) => d.replace(/\./g, '\\.')).join('|')})$`,
  'i'
);

export default function Login({ onLoginSuccess }) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [errorMessage, setErrorMessage] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const [isModalOpen, setIsModalOpen] = useState(false);
  const [roleFilter, setRoleFilter] = useState('all'); // 'all' | 'student' | 'teacher'
  const [keyword, setKeyword] = useState('');
  const [accounts, setAccounts] = useState([]);
  const [accountsError, setAccountsError] = useState('');

  // 開啟帳號列表時才向後端取得（僅開發模式提供，不含 email）
  useEffect(() => {
    if (!isModalOpen || accounts.length) return;
    api
      .demoAccounts()
      .then((data) => setAccounts(data.accounts))
      .catch((err) => setAccountsError(err.message));
  }, [isModalOpen, accounts.length]);

  const kw = keyword.trim().toLowerCase();
  const filteredUsers = accounts.filter(
    (u) =>
      (roleFilter === 'all' || u.role === roleFilter) &&
      (!kw || u.user_id.toLowerCase().includes(kw) || u.name.toLowerCase().includes(kw))
  );
  const countOf = (role) => accounts.filter((u) => u.role === role).length;

  // 只把學號／教師編號填入密碼欄；信箱由使用者自行輸入（用於接收選課確認信）
  const handleSelectAccount = (user) => {
    setPassword(user.user_id);
    setErrorMessage('');
    setIsModalOpen(false);
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setErrorMessage('');

    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      setErrorMessage('請輸入電子郵件');
      return;
    }
    if (!EMAIL_PATTERN.test(trimmedEmail)) {
      setErrorMessage(`電子郵件僅接受 ${ALLOWED_EMAIL_DOMAINS.map((d) => `@${d}`).join(' / ')}`);
      return;
    }
    if (!password.trim()) {
      setErrorMessage('請輸入密碼（學號或教師編號）');
      return;
    }

    setSubmitting(true);
    try {
      const data = await api.login(email.trim(), password.trim());
      onLoginSuccess(data);
    } catch (err) {
      setErrorMessage(err.message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="login-page">
      <div className="card login-card">
        <div className="login-brand">
          <div className="brand-mark">XX</div>
          <h1>XX大學選課系統</h1>
          <p>Course Registration System</p>
        </div>

        <form onSubmit={handleSubmit} className="form-stack">
          <div className="field">
            <label htmlFor="email">帳號（電子郵件）<span className="required">*</span></label>
            <div className="input-icon">
              <Icon name="mail" size={16} />
              <input
                id="email"
                className="input"
                type="text"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="your.name@gmail.com"
                autoComplete="email"
              />
            </div>
            <span className="hint">必填，限 @gmail.com / @yahoo.com.tw / @mail.ntust.edu.tw；選課確認信會寄到此信箱</span>
          </div>

          <div className="field">
            <label htmlFor="password">密碼</label>
            <div className="input-icon">
              <Icon name="key" size={16} />
              <input
                id="password"
                className="input"
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="學號或教師編號"
                autoComplete="current-password"
              />
            </div>
          </div>

          {errorMessage && (
            <div className="alert" role="alert">
              <Icon name="alert" size={16} />
              {errorMessage}
            </div>
          )}

          <button type="submit" className="btn btn-primary btn-block" disabled={submitting}>
            {submitting ? '登入中…' : '登入'}
          </button>
          <div className="divider">測試用</div>
          <button type="button" className="btn btn-secondary btn-block" onClick={() => setIsModalOpen(true)}>
            <Icon name="users" size={16} />
            檢視可使用帳號
          </button>
        </form>
      </div>

      {isModalOpen && (
        <div className="modal-overlay" onClick={() => setIsModalOpen(false)}>
          <div className="card modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <h3>可使用帳號</h3>
              <button type="button" className="icon-btn" onClick={() => setIsModalOpen(false)} aria-label="關閉">
                <Icon name="x" />
              </button>
            </div>

            <div className="modal-tools">
              <div className="segmented">
                {[
                  ['all', `全部 ${accounts.length}`],
                  ['student', `學生 ${countOf('student')}`],
                  ['teacher', `教師 ${countOf('teacher')}`],
                ].map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={roleFilter === key ? 'active' : ''}
                    onClick={() => setRoleFilter(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <div className="input-icon" style={{ flex: 1, minWidth: '180px' }}>
                <Icon name="search" size={16} />
                <input
                  className="input"
                  type="text"
                  value={keyword}
                  onChange={(e) => setKeyword(e.target.value)}
                  placeholder="搜尋姓名或編號"
                />
              </div>
            </div>

            <div className="modal-body">
              {accountsError ? (
                <div className="alert">{accountsError}</div>
              ) : filteredUsers.length === 0 ? (
                <div className="empty">{accounts.length ? '沒有符合的帳號' : '載入中…'}</div>
              ) : (
                <div className="table-wrap">
                  <table className="table">
                    <thead>
                      <tr>
                        <th>姓名</th>
                        <th>身分</th>
                        <th>系所</th>
                        <th>密碼（ID）</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredUsers.map((user) => (
                        <tr key={user.user_id}>
                          <td style={{ fontWeight: 600 }}>{user.name}</td>
                          <td>
                            <span className={`badge ${user.role === 'student' ? 'badge-primary' : 'badge-success'}`}>
                              {user.role === 'student' ? '學生' : '教師'}
                            </span>
                          </td>
                          <td style={{ color: 'var(--text-2)' }}>{user.department}</td>
                          <td>
                            <span className="code-tag">{user.user_id}</span>
                          </td>
                          <td style={{ textAlign: 'right' }}>
                            <button type="button" className="btn btn-secondary btn-sm" onClick={() => handleSelectAccount(user)}>
                              填入
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
