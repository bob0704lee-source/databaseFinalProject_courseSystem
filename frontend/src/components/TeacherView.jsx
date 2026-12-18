import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api';
import Icon from './Icon';

const STATUS_TEXT = { enrolled: '已選修', completed: '已修畢', dropped: '已退選' };

// 前端先做基本檢查（0–100、最多兩位小數）；最終以後端驗證為準
function validateScore(raw) {
  if (raw === '' || raw == null) return { ok: true, value: null };
  if (!/^\d+(\.\d{1,2})?$/.test(String(raw).trim())) {
    return { ok: false, message: '成績必須是 0 到 100 之間的數字（最多兩位小數）。' };
  }
  const n = Number(raw);
  if (n < 0 || n > 100) return { ok: false, message: '成績必須是 0 到 100 之間的數字（最多兩位小數）。' };
  return { ok: true, value: n };
}

export default function TeacherView({ currentUser, term, notify, onApiError, dataVersion, teacherNav }) {
  const [courses, setCourses] = useState(null);
  const [showAllTerms, setShowAllTerms] = useState(false);
  const [selectedId, setSelectedId] = useState(null);

  const loadCourses = useCallback(async () => {
    try {
      const data = await api.teacherCourses();
      setCourses(data.courses);
    } catch (err) {
      onApiError(err);
    }
  }, [onApiError]);

  useEffect(() => {
    loadCourses();
  }, [loadCourses, dataVersion]);

  // 聊天機器人要求開啟某門課的名單（等同點選課程卡片）或列出所有授課課程
  const rosterRef = useRef(null);
  useEffect(() => {
    if (!teacherNav) return;
    if (teacherNav.showAllTerms) setShowAllTerms(true);
    if (teacherNav.courseId != null) setSelectedId(teacherNav.courseId);
  }, [teacherNav]);
  useEffect(() => {
    if (teacherNav?.courseId != null && courses) {
      rosterRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }, [teacherNav, courses]);

  if (courses === null) return <div className="loading">載入中…</div>;

  const visible = showAllTerms ? courses : courses.filter((c) => c.is_current_term);
  const selected = courses.find((c) => c.id === selectedId);

  return (
    <div>
      <div className="page-head">
        <div>
          <h2>授課課程與成績登錄</h2>
          <div className="sub">{term?.academic_year} 學期・{currentUser.name}</div>
        </div>
        <label className="switch">
          <input type="checkbox" checked={showAllTerms} onChange={(e) => setShowAllTerms(e.target.checked)} />
          顯示非本學期課程
        </label>
      </div>

      {visible.length === 0 ? (
        <div className="empty">
          <Icon name="book" size={40} strokeWidth={1.5} />
          本學期沒有指派給 {currentUser.name} 的課程
        </div>
      ) : (
        <div className="course-grid">
          {visible.map((c) => {
            const ratio = Math.min(100, (c.enrolled_count / c.enrollment_cap) * 100);
            return (
              <button
                key={c.id}
                type="button"
                className={`teach-card ${c.id === selectedId ? 'active' : ''}`}
                onClick={() => setSelectedId(c.id)}
              >
                <span className="code-tag">{c.course_code}</span>
                {!c.is_current_term && <span className="badge" style={{ marginLeft: 6 }}>非本學期</span>}
                <h3>{c.course_name}</h3>
                <div className="seats">
                  <div className="row">
                    <span><Icon name="users" size={14} /> 修課人數</span>
                    <span><strong>{c.enrolled_count}</strong> / {c.enrollment_cap}・{c.credits} 學分</span>
                  </div>
                  <div className={`meter ${ratio >= 100 ? 'full' : ratio >= 80 ? 'warn' : ''}`}>
                    <span style={{ width: `${ratio}%` }} />
                  </div>
                </div>
              </button>
            );
          })}
        </div>
      )}

      <div ref={rosterRef} />
      {selected ? (
        <Roster
          key={`${selected.id}-${dataVersion}`}
          course={selected}
          notify={notify}
          onApiError={onApiError}
        />
      ) : (
        visible.length > 0 && (
          <div className="empty">
            <Icon name="users" size={40} strokeWidth={1.5} />
            點選上方課程以查看修課名單並登錄成績
          </div>
        )
      )}
    </div>
  );
}

function Roster({ course, notify, onApiError }) {
  const [rows, setRows] = useState(null);
  const [drafts, setDrafts] = useState({}); // enrollmentId → 輸入中的成績字串
  const [savingId, setSavingId] = useState(null);

  useEffect(() => {
    api
      .roster(course.id)
      .then((data) => {
        setRows(data.students);
        setDrafts({});
      })
      .catch(onApiError);
  }, [course.id, onApiError]);

  const handleSave = async (row) => {
    const raw = drafts[row.id] ?? (row.score ?? '');
    const check = validateScore(raw);
    if (!check.ok) {
      notify('error', check.message);
      return;
    }
    setSavingId(row.id);
    try {
      const data = await api.setScore(row.id, check.value);
      setRows((prev) => prev.map((r) => (r.id === row.id ? { ...r, score: data.enrollment.score } : r)));
      setDrafts((prev) => {
        const next = { ...prev };
        delete next[row.id];
        return next;
      });
      notify('success', data.message);
    } catch (err) {
      onApiError(err);
    } finally {
      setSavingId(null);
    }
  };

  return (
    <div className="card">
      <div className="card-head" style={{ padding: '16px 20px', borderBottom: '1px solid var(--border)' }}>
        <span className="code-tag">{course.course_code}</span>{' '}
        <strong style={{ fontSize: 16 }}>{course.course_name}</strong>
        <span style={{ color: 'var(--muted)', fontSize: 13 }}>
          {' '}・{course.credits} 學分・修課名單{rows ? `（${rows.length} 人）` : ''}
        </span>
      </div>
      <div className="table-wrap">
        <table className="table">
          <thead>
            <tr>
              <th>學號</th>
              <th>姓名</th>
              <th>系所</th>
              <th>狀態</th>
              <th>成績</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rows === null ? (
              <tr><td colSpan="6" style={{ color: 'var(--muted)' }}>載入中…</td></tr>
            ) : rows.length === 0 ? (
              <tr><td colSpan="6" style={{ color: 'var(--muted)' }}>目前尚無學生選修此課程</td></tr>
            ) : (
              rows.map((row) => {
                const value = drafts[row.id] ?? (row.score ?? '');
                const dirty = row.id in drafts && String(drafts[row.id]) !== String(row.score ?? '');
                return (
                  <tr key={row.id}>
                    <td><span className="code-tag">{row.student.user_id}</span></td>
                    <td style={{ fontWeight: 600 }}>{row.student.name}</td>
                    <td>{row.student.department}</td>
                    <td>
                      <span className={`badge ${row.enrollment_status === 'completed' ? 'badge-success' : 'badge-primary'}`}>
                        {STATUS_TEXT[row.enrollment_status] || row.enrollment_status}
                      </span>
                    </td>
                    <td>
                      <input
                        type="number"
                        min="0"
                        max="100"
                        step="0.5"
                        placeholder="未評分"
                        className={`input score-input ${dirty ? 'dirty' : ''}`}
                        value={value}
                        onChange={(e) => setDrafts((prev) => ({ ...prev, [row.id]: e.target.value }))}
                        onKeyDown={(e) => e.key === 'Enter' && handleSave(row)}
                      />
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        onClick={() => handleSave(row)}
                        disabled={!dirty || savingId === row.id}
                      >
                        <Icon name="save" size={14} />
                        {savingId === row.id ? '儲存中…' : '儲存'}
                      </button>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
