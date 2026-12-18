import { useCallback, useEffect, useRef, useState } from 'react';

// 成功訊息 3 秒自動消失；失敗訊息停留較久，並可手動關閉
const DURATION = { success: 3000, info: 3000, warning: 6000, error: 6000 };

export function useToast() {
  const [toast, setToast] = useState(null);
  const timer = useRef(null);

  const close = useCallback(() => {
    clearTimeout(timer.current);
    setToast(null);
  }, []);

  // notify(type, message, note?)：note 為第二行補充說明（例如寄信狀態）
  const notify = useCallback((type, message, note = null) => {
    clearTimeout(timer.current);
    setToast({ type, message, note, key: Date.now() });
    const ms = note?.type === 'warning' ? DURATION.warning : DURATION[type] ?? 3000;
    timer.current = setTimeout(() => setToast(null), ms);
  }, []);

  useEffect(() => () => clearTimeout(timer.current), []);

  return { toast, notify, close };
}
