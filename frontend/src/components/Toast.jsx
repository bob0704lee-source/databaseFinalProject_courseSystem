import Icon from './Icon';

const ICONS = { success: 'checkCircle', error: 'alert', info: 'info', warning: 'alert' };

// 畫面上方彈出提示：成功 3 秒自動消失；失敗停留較久並可手動關閉
export default function Toast({ toast, onClose }) {
  if (!toast) return null;
  return (
    <div key={toast.key} className={`toast ${toast.type}`} role={toast.type === 'error' ? 'alert' : 'status'}>
      <Icon name={ICONS[toast.type] || 'info'} size={20} className="t-icon" />
      <div>
        <div className="t-title">{toast.message}</div>
        {toast.note && (
          <div className={`t-note ${toast.note.type}`}>
            <Icon name={toast.note.type === 'warning' ? 'alert' : 'mail'} size={14} />
            {toast.note.text}
          </div>
        )}
      </div>
      <button type="button" className="icon-btn t-close" onClick={onClose} aria-label="關閉">
        <Icon name="x" size={16} />
      </button>
    </div>
  );
}
