/**
 * 文本录入目标判定（共享键盘守卫）。
 *
 * 对话框快捷键（数字键快选 / Ctrl+Enter 提交等）需要区分「用户正在打字」与
 * 「普通焦点」：textarea / 文本类 input / contentEditable 属文本录入，
 * checkbox / radio / button 等表单控件不算（保留原生键盘行为）。
 */
export function isTextEntryTarget(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  if (el.tagName === 'TEXTAREA') return true;
  if (el.tagName === 'INPUT') {
    const type = (el as HTMLInputElement).type;
    return type !== 'checkbox' && type !== 'radio' && type !== 'button' && type !== 'submit';
  }
  return el.isContentEditable === true;
}
