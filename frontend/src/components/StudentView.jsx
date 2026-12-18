import { useCallback, useEffect, useRef, useState } from 'react';
import { DEPARTMENTS } from '../constants/departments';
import { api, describeEmail } from '../api';
import Icon from './Icon';

const MENU_ITEMS = [
  { key: 'enroll', label: '選課', icon: 'search' },
  { key: 'enrolled', label: '已選課程', icon: 'book' },
  { key: 'schedule', label: '我的課表', icon: 'calendar' },
  { key: 'grades', label: '成績查詢', icon: 'award' },
];

const DAYS = [
  { code: 'M', label: '星期一' },
  { code: 'T', label: '星期二' },
  { code: 'W', label: '星期三' },
  { code: 'R', label: '星期四' },
  { code: 'F', label: '星期五' },
];

const STATUS_TEXT = { enrolled: '已選修', completed: '已修畢', dropped: '已退選' };
const TYPE_TEXT = { Required: '必修', Elective: '選修' };

const DAY_ZH = { M: '一', T: '二', W: '三', R: '四', F: '五', S: '六', U: '日' };
const DAY_ORDER = 'MTWRFSU';

// [W8, W9, W10, R6] → '週三 8-10・週四 6'
function formatTimes(schedules) {
  if (!schedules?.length) return '時間未定';
  const byDay = {};
  for (const s of schedules) (byDay[s.day_period[0]] ||= []).push(Number(s.day_period.slice(1)));
  return Object.entries(byDay)
    .sort(([a], [b]) => DAY_ORDER.indexOf(a) - DAY_ORDER.indexOf(b))
    .map(([d, ps]) => {
      ps.sort((a, b) => a - b);
      const contiguous = ps.every((p, i) => i === 0 || p === ps[i - 1] + 1);
      const range = ps.length > 1 && contiguous ? `${ps[0]}-${ps[ps.length - 1]}` : ps.join(',');
      return `週${DAY_ZH[d] || d} ${range}`;
    })
    .join('・');
}

const formatRooms = (schedules) => [...new Set((schedules || []).map((s) => s.classroom).filter(Boolean))].join('、') || '教室未定';

// 課表色塊配色（依課程 id 固定）
const PALETTE = [
  ['#e8efff', '#2453c8'], ['#e6f6f1', '#0f8a6c'], ['#fff1e0', '#b26a00'], ['#f3e8ff', '#7b3fc4'],
  ['#e5f4fb', '#1677a8'], ['#fdeaf1', '#b8336a'], ['#eef6e2', '#4d7a12'], ['#fff8d6', '#8a6d00'],
];
const colorOf = (id) => PALETTE[id % PALETTE.length];

export default function StudentView({ term, notify, onApiError, dataVersion, agentSearch }) {
  const [activeTab, setActiveTab] = useState('enroll');

  // 本學期已選課程（來自後端）
  const [mine, setMine] = useState({ enrollments: [], total_credits: 0, credit_limit: 18 });

  // 課程查詢：預設尚未查詢，顯示無資料
  const [filterDepartment, setFilterDepartment] = useState('');
  const [filterCourseName, setFilterCourseName] = useState('');
  const [lastQuery, setLastQuery] = useState(null);
  const [searchResults, setSearchResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const lastQueryRef = useRef(null);

  const [history, setHistory] = useState(null);
  const [busyCourseId, setBusyCourseId] = useState(null);

  const loadMine = useCallback(async () => {
    try {
      setMine(await api.myEnrollments());
    } catch (err) {
      onApiError(err);
    }
  }, [onApiError]);

  const runSearch = useCallback(
    async (query) => {
      setSearching(true);
      try {
        const data = await api.searchCourses(query);
        setSearchResults(data.courses);
        setLastQuery(query);
        lastQueryRef.current = query;
      } catch (err) {
        onApiError(err);
      } finally {
        setSearching(false);
      }
    },
    [onApiError]
  );

  // dataVersion 變動（聊天機器人完成加退選）時重新載入已選課程與查詢結果
  useEffect(() => {
    loadMine();
    if (lastQueryRef.current) runSearch(lastQueryRef.current);
  }, [loadMine, runSearch, dataVersion]);

  // 聊天機器人詢問課程時：切到「選課」頁，套用相同的系所／關鍵字並查詢
  useEffect(() => {
    if (!agentSearch) return;
    setActiveTab('enroll');
    setFilterDepartment(agentSearch.department || '');
    setFilterCourseName(agentSearch.keyword || '');
    runSearch({ department: agentSearch.department || '', keyword: agentSearch.keyword || '' });
  }, [agentSearch, runSearch]);

  useEffect(() => {
    if (activeTab !== 'grades') return;
    api
      .myEnrollments({ history: true })
      .then((data) => setHistory(data.enrollments))
      .catch(onApiError);
  }, [activeTab, onApiError, dataVersion]);

  const handleSearchCourses = (e) => {
    e.preventDefault();
    runSearch({ department: filterDepartment, keyword: filterCourseName.trim() });
  };

  const handleResetSearch = () => {
    setFilterDepartment('');
    setFilterCourseName('');
    setSearchResults([]);
    setLastQuery(null);
    lastQueryRef.current = null;
  };

  // 加選／退選：成功顯示結果與寄信狀態；失敗彈出後端提供的原因
  const runAction = async (courseId, action) => {
    setBusyCourseId(courseId);
    try {
      const result = action === 'enroll' ? await api.enroll(courseId) : await api.drop(courseId);
      notify('success', result.message, describeEmail(result.email));
      await loadMine();
      if (lastQuery) await runSearch(lastQuery);
    } catch (err) {
      onApiError(err);
    } finally {
      setBusyCourseId(null);
    }
  };

  const pct = Math.min(100, (mine.total_credits / (mine.credit_limit || 18)) * 100);
  const meterClass = pct >= 100 ? 'full' : pct >= 80 ? 'warn' : '';

  return (
    <div className="student-layout">
      {/* 左側選單 + 學分 */}
      <aside className="side-nav">
        <nav className="card nav-list">
          {MENU_ITEMS.map((item) => (
            <button
              key={item.key}
              type="button"
              className={`nav-item ${activeTab === item.key ? 'active' : ''}`}
              onClick={() => setActiveTab(item.key)}
            >
              <Icon name={item.icon} size={18} />
              {item.label}
              {item.key === 'enrolled' && mine.enrollments.length > 0 && (
                <span className="badge badge-primary count">{mine.enrollments.length}</span>
              )}
            </button>
          ))}
        </nav>

        <div className="card credit-card">
          <div className="label">本學期已選學分</div>
          <div className="value">
            {mine.total_credits} <small>/ {mine.credit_limit}</small>
          </div>
          <div className={`meter ${meterClass}`}>
            <span style={{ width: `${pct}%` }} />
          </div>
        </div>
      </aside>

      <section>
        {/* 1. 選課 */}
        {activeTab === 'enroll' && (
          <>
            <div className="page-head">
              <div>
                <h2>選課</h2>
                <div className="sub">{term?.academic_year} 學期開設課程</div>
              </div>
            </div>

            <form onSubmit={handleSearchCourses} className="card filter-bar">
              <div className="field">
                <label htmlFor="dept-select">開課系所</label>
                <select
                  id="dept-select"
                  className="select"
                  value={filterDepartment}
                  onChange={(e) => setFilterDepartment(e.target.value)}
                >
                  <option value="">全部系所</option>
                  {DEPARTMENTS.map((dept) => (
                    <option key={dept} value={dept}>
                      {dept}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor="course-name-input">課程名稱／課號</label>
                <div className="input-icon">
                  <Icon name="search" size={16} />
                  <input
                    id="course-name-input"
                    className="input"
                    type="text"
                    value={filterCourseName}
                    onChange={(e) => setFilterCourseName(e.target.value)}
                    placeholder="例如 Statistics、IM3003301"
                  />
                </div>
              </div>
              <button type="submit" className="btn btn-primary" disabled={searching}>
                {searching ? '查詢中…' : '查詢'}
              </button>
              <button type="button" className="btn btn-ghost" onClick={handleResetSearch}>
                清除
              </button>
            </form>

            {!lastQuery ? (
              <div className="empty">
                <Icon name="search" size={40} strokeWidth={1.5} />
                <div>選擇開課系所或輸入課程名稱後點擊「查詢」</div>
                <div style={{ fontSize: '13px' }}>也可以在右側選課助理輸入 “What courses are there?”</div>
              </div>
            ) : searchResults.length === 0 ? (
              <div className="empty">
                <Icon name="inbox" size={40} strokeWidth={1.5} />
                查無符合條件的課程
              </div>
            ) : (
              <>
                <div className="result-meta">共 {searchResults.length} 門課程</div>
                <div className="course-list">
                  {searchResults.map((course) => (
                    <CourseCard
                      key={course.id}
                      course={course}
                      busy={busyCourseId === course.id}
                      onEnroll={() => runAction(course.id, 'enroll')}
                    />
                  ))}
                </div>
              </>
            )}
          </>
        )}

        {/* 2. 已選課程 */}
        {activeTab === 'enrolled' && (
          <>
            <div className="page-head">
              <div>
                <h2>已選課程</h2>
                <div className="sub">
                  {term?.academic_year} 學期・共 {mine.enrollments.length} 門・{mine.total_credits} 學分
                </div>
              </div>
            </div>
            {mine.enrollments.length === 0 ? (
              <div className="empty">
                <Icon name="book" size={40} strokeWidth={1.5} />
                目前尚無已選課程
              </div>
            ) : (
              <div className="course-list">
                {mine.enrollments.map(({ id, course }) => (
                  <div key={id} className="card course-card enrolled">
                    <div>
                      <div className="course-title">
                        <span className="code-tag">{course.course_code}</span>
                        <h3>{course.course_name}</h3>
                      </div>
                      <div className="facts">
                        <span><Icon name="layers" size={15} />{course.credits} 學分</span>
                        <span><Icon name="user" size={15} />{course.instructor_name}</span>
                        <span><Icon name="clock" size={15} />{formatTimes(course.schedules)}</span>
                        <span><Icon name="pin" size={15} />{formatRooms(course.schedules)}</span>
                      </div>
                    </div>
                    <div className="course-side" style={{ justifyContent: 'center' }}>
                      <button
                        type="button"
                        className="btn btn-danger btn-sm"
                        onClick={() => runAction(course.id, 'drop')}
                        disabled={busyCourseId === course.id}
                      >
                        {busyCourseId === course.id ? '處理中…' : '退選'}
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </>
        )}

        {/* 3. 課表 */}
        {activeTab === 'schedule' && (
          <>
            <div className="page-head">
              <div>
                <h2>我的課表</h2>
                <div className="sub">{term?.academic_year} 學期</div>
              </div>
            </div>
            <Timetable enrollments={mine.enrollments} />
          </>
        )}

        {/* 4. 成績 */}
        {activeTab === 'grades' && (
          <>
            <div className="page-head">
              <div>
                <h2>成績查詢</h2>
                <div className="sub">所有學期的修課紀錄</div>
              </div>
            </div>
            <div className="card table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>學期</th>
                    <th>課號</th>
                    <th>課程名稱</th>
                    <th>學分</th>
                    <th>狀態</th>
                    <th style={{ textAlign: 'right' }}>成績</th>
                  </tr>
                </thead>
                <tbody>
                  {history === null ? (
                    <tr><td colSpan="6" style={{ color: 'var(--muted)' }}>載入中…</td></tr>
                  ) : history.length === 0 ? (
                    <tr><td colSpan="6" style={{ color: 'var(--muted)' }}>尚無選課紀錄</td></tr>
                  ) : (
                    history.map((item) => (
                      <tr key={item.id}>
                        <td>{item.academic_year}</td>
                        <td><span className="code-tag">{item.course.course_code}</span></td>
                        <td style={{ fontWeight: 600 }}>{item.course.course_name}</td>
                        <td>{item.course.credits}</td>
                        <td>
                          <span className={`badge ${item.enrollment_status === 'completed' ? 'badge-success' : 'badge-primary'}`}>
                            {STATUS_TEXT[item.enrollment_status] || item.enrollment_status}
                          </span>
                        </td>
                        <td style={{ textAlign: 'right' }}>
                          {item.score === null ? (
                            <span style={{ color: 'var(--muted)' }}>未評分</span>
                          ) : (
                            <span className={`score ${item.score >= 60 ? 'pass' : 'fail'}`}>{item.score}</span>
                          )}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>
    </div>
  );
}

function CourseCard({ course, busy, onEnroll }) {
  const full = course.enrolled_count >= course.enrollment_cap;
  const ratio = Math.min(100, (course.enrolled_count / course.enrollment_cap) * 100);
  return (
    <div className={`card course-card ${course.is_enrolled ? 'enrolled' : ''}`}>
      <div>
        <div className="course-title">
          <span className="code-tag">{course.course_code}</span>
          <h3>{course.course_name}</h3>
        </div>
        <div className="tags">
          <span className={`badge ${course.course_type === 'Required' ? 'badge-danger' : 'badge-primary'}`}>
            {TYPE_TEXT[course.course_type]}
          </span>
          <span className="badge">{course.credits} 學分</span>
          {course.course_level === 'Graduate' && <span className="badge badge-warning">研究所</span>}
          {!course.open_to_non_majors && <span className="badge badge-warning">限本系</span>}
          <span className="badge">{course.offering_department}</span>
        </div>
        <div className="facts">
          <span><Icon name="user" size={15} />{course.instructor_name}</span>
          <span><Icon name="clock" size={15} />{formatTimes(course.schedules)}</span>
          <span><Icon name="pin" size={15} />{formatRooms(course.schedules)}</span>
        </div>
        {course.notes && <div className="note">備註：{course.notes}</div>}
      </div>

      <div className="course-side">
        <div className="seats">
          <div className="row">
            <span>名額</span>
            <span>
              <strong>{course.enrolled_count}</strong> / {course.enrollment_cap}
            </span>
          </div>
          <div className={`meter ${full ? 'full' : ratio >= 80 ? 'warn' : ''}`}>
            <span style={{ width: `${ratio}%` }} />
          </div>
        </div>
        {course.is_enrolled ? (
          <button type="button" className="btn btn-success btn-sm" disabled>
            <Icon name="check" size={15} />
            已加選
          </button>
        ) : (
          <button type="button" className="btn btn-primary btn-sm" onClick={onEnroll} disabled={busy}>
            {busy ? '處理中…' : full ? '加選（已額滿）' : '加選'}
          </button>
        )}
      </div>
    </div>
  );
}

// 週課表：欄為星期一～五，列為節次；每門課固定一種顏色，衝堂格以紅色標示
function Timetable({ enrollments }) {
  if (enrollments.length === 0) {
    return (
      <div className="empty">
        <Icon name="calendar" size={40} strokeWidth={1.5} />
        目前尚無已選課程
      </div>
    );
  }

  const cells = {};
  let maxPeriod = 10;
  for (const { course } of enrollments) {
    for (const s of course.schedules) {
      const period = Number(s.day_period.slice(1));
      if (!Number.isFinite(period)) continue;
      maxPeriod = Math.max(maxPeriod, period);
      (cells[`${s.day_period[0]}${period}`] ||= []).push({ course, room: s.classroom });
    }
  }
  const periods = Array.from({ length: maxPeriod }, (_, i) => i + 1);

  return (
    <>
      <div className="card timetable">
        <div className="tt-head">節</div>
        {DAYS.map((d) => (
          <div key={d.code} className="tt-head">{d.label}</div>
        ))}
        {periods.map((p) => (
          <div key={p} style={{ display: 'contents' }}>
            <div className="tt-period">{p}</div>
            {DAYS.map((d) => {
              const items = cells[`${d.code}${p}`] || [];
              const clash = items.length > 1;
              return (
                <div key={d.code} className="tt-cell">
                  {items.map(({ course, room }) => {
                    const [bg, fg] = colorOf(course.id);
                    return (
                      <div
                        key={course.id}
                        className={`tt-block ${clash ? 'clash' : ''}`}
                        style={{ background: bg, borderColor: fg, color: fg }}
                        title={`${course.course_code} ${course.course_name}`}
                      >
                        <strong>{course.course_name}</strong>
                        {room}
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>
        ))}
      </div>
      <div className="legend">
        {enrollments.map(({ course }) => {
          const [bg, fg] = colorOf(course.id);
          return (
            <span key={course.id} className="badge" style={{ background: bg, color: fg, borderColor: bg }}>
              {course.course_code} {course.course_name}・{course.credits} 學分
            </span>
          );
        })}
      </div>
    </>
  );
}
