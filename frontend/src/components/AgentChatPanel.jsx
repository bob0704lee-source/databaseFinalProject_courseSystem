import { useEffect, useRef, useState } from 'react';
import { api } from '../api';
import Icon from './Icon';

const EXAMPLES = {
  student: [
    'What statistics courses are offered?',
    'Enroll me in Calculus (I)',
    'What courses am I taking?',
    'Show my grades',
  ],
  teacher: ['Which courses do I teach?', 'Who is enrolled in Calculus (I)?', 'Give B1130104 85 in Calculus (I)'],
};

const greeting = (user) =>
  user.role === 'student'
    ? `Hi ${user.name}! I can search courses, enroll you in or drop a course, and show your schedule or grades. Please ask in English.`
    : `Hi ${user.name}! I can list your courses, show a course roster, and update student scores. Please ask in English.`;

// 聊天機器人：訊息送到後端 LangGraph Agent；身分由後端 session 決定
export default function AgentChatPanel({ currentUser, onActions, onApiError, onClose }) {
  const [chatInput, setChatInput] = useState('');
  const [messages, setMessages] = useState([{ sender: 'assistant', text: greeting(currentUser) }]);
  const [waiting, setWaiting] = useState(false);
  const [pending, setPending] = useState(false);
  const listRef = useRef(null);

  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight, behavior: 'smooth' });
  }, [messages, waiting]);

  const send = async (text) => {
    const message = text.trim();
    if (!message || waiting) return;
    setMessages((prev) => [...prev, { sender: 'user', text: message }]);
    setChatInput('');
    setWaiting(true);
    try {
      const data = await api.agentChat(message);
      setMessages((prev) => [...prev, { sender: 'assistant', text: data.reply }]);
      setPending(data.pending);
      // 交給頁面處理：寫入成功 → 重新載入資料；search → 在選課頁列出課程
      if (data.actions?.length) onActions(data.actions);
    } catch (err) {
      if (err.status === 401) {
        onApiError(err);
        return;
      }
      setMessages((prev) => [...prev, { sender: 'error', text: err.message }]);
      setPending(false);
    } finally {
      setWaiting(false);
    }
  };

  const handleReset = async () => {
    try {
      await api.agentReset();
    } catch (err) {
      onApiError(err);
    }
    setMessages([{ sender: 'assistant', text: greeting(currentUser) }]);
    setPending(false);
  };

  return (
    <div className="card chat">
      <div className="chat-head">
        <div className="bot">
          <Icon name="chat" size={18} />
        </div>
        <div>
          <div className="title">選課助理</div>
          <div className="status">English · Llama 3.2</div>
        </div>
        <div className="actions">
          <button type="button" className="icon-btn" onClick={handleReset} disabled={waiting} title="新對話">
            <Icon name="refresh" size={16} />
          </button>
          {onClose && (
            <button type="button" className="icon-btn" onClick={onClose} title="收合">
              <Icon name="minus" size={16} />
            </button>
          )}
        </div>
      </div>

      <div className="chat-body" ref={listRef}>
        {messages.map((m, idx) => (
          <div key={idx} className={`msg ${m.sender}`}>
            <div className="bubble">{m.text}</div>
          </div>
        ))}
        {waiting && (
          <div className="msg assistant">
            <div className="typing" aria-label="Assistant is thinking">
              <i />
              <i />
              <i />
            </div>
          </div>
        )}
      </div>

      {/* 等待確認時提供快速按鈕 */}
      {pending && !waiting && (
        <div className="confirm-bar">
          <button type="button" className="btn btn-primary btn-sm" onClick={() => send('yes')}>
            <Icon name="check" size={15} />
            Yes, confirm
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => send('no')}>
            <Icon name="x" size={15} />
            No, cancel
          </button>
        </div>
      )}

      <div className="chips">
        {(EXAMPLES[currentUser.role] || []).map((ex) => (
          <button key={ex} type="button" className="chip" onClick={() => send(ex)} disabled={waiting}>
            {ex}
          </button>
        ))}
      </div>

      <form
        className="chat-input"
        onSubmit={(e) => {
          e.preventDefault();
          send(chatInput);
        }}
      >
        <input
          className="input"
          type="text"
          value={chatInput}
          onChange={(e) => setChatInput(e.target.value)}
          placeholder="Ask in English…"
          maxLength={1000}
          disabled={waiting}
        />
        <button type="submit" className="btn btn-primary" disabled={waiting || !chatInput.trim()} aria-label="送出">
          <Icon name="send" size={16} />
        </button>
      </form>
    </div>
  );
}
