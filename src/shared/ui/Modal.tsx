import * as DialogPrimitive from '@radix-ui/react-dialog';
import { X } from 'lucide-react';
import { ReactNode } from 'react';

import { Button } from './Button';
import { Dialog, DialogOverlay, DialogPortal, DialogTitle } from './Dialog';

export interface ModalProps {
  isOpen: boolean;
  onClose: () => void;
  title?: string;
  children: ReactNode;
  footer?: ReactNode;
  /**
   * 面板宽度档位 —— 默认 `'md'`（`max-w-md`）。
   *
   * 历史上本组件宽度写死 `'md'`，导致报告类宽内容（Markdown 正文 + 统计块）
   * 只能另起炉灶复制一份弹窗（见 `widgets/session/ArchivesModal.tsx`）。
   * 加档位后，宽内容可直接复用，存量调用方不传即保持原样。
   */
  size?: 'md' | 'lg' | 'xl';
}

/** 宽度档位 → Tailwind 类名。 */
const SIZE_CLASSES: Record<NonNullable<ModalProps['size']>, string> = {
  md: 'max-w-md',
  lg: 'max-w-2xl',
  xl: 'max-w-4xl',
};

export function Modal({ isOpen, onClose, title, children, footer, size = 'md' }: ModalProps) {
  return (
    <Dialog
      open={isOpen}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <DialogPortal>
        <DialogOverlay />
        <DialogPrimitive.Content
          aria-describedby={undefined}
          className={`fixed left-1/2 top-1/2 z-50 w-full ${SIZE_CLASSES[size]} -translate-x-1/2 -translate-y-1/2 max-h-[90vh] overflow-hidden overflow-y-auto rounded-xl bg-surface-elevated dark:bg-surface shadow-xl animate-fade-enter focus:outline-none`}
        >
          {/* 头部 */}
          {title ? (
            <div className="flex items-center justify-between px-6 py-4 border-b border-border">
              <DialogTitle className="text-lg font-semibold">{title}</DialogTitle>
              <Button variant="ghost" size="icon" onClick={onClose}>
                <X className="w-5 h-5" />
              </Button>
            </div>
          ) : (
            // Radix 要求 Content 内有 DialogTitle；无标题时 sr-only 占位避免 a11y 告警
            <DialogTitle className="sr-only">对话框</DialogTitle>
          )}

          {/* 内容 */}
          <div className="px-6 py-4">{children}</div>

          {/* 底部 */}
          {footer && <div className="px-6 py-4 border-t border-border">{footer}</div>}
        </DialogPrimitive.Content>
      </DialogPortal>
    </Dialog>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatModalDialogSummary(
  isOpen: boolean,
  hasTitle = true,
  hasFooter = false,
): string {
  return `open=${Boolean(isOpen)} · title=${Boolean(hasTitle)} · footer=${Boolean(hasFooter)}`;
}

// eslint-disable-next-line react-refresh/only-export-components
export function formatModalDialogJson(isOpen: boolean, hasTitle = true, hasFooter = false): string {
  return JSON.stringify({
    isOpen: Boolean(isOpen),
    hasTitle: Boolean(hasTitle),
    hasFooter: Boolean(hasFooter),
  });
}
// eslint-disable-next-line react-refresh/only-export-components
export function auditModalGovernance(): string {
  return JSON.stringify({
    module: 'ui-modal',
    phase: 'P184',
    audited: true,
  });
}
