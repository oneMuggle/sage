/**
 * 单环节工具共用稿件输入：textarea + 从 .md/.txt 文件读取。
 * 纯受控组件，状态由调用方（各单环节工具）持有。
 */

import { type ChangeEvent, useRef } from 'react';

interface StandaloneDraftInputProps {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  placeholder?: string;
  label?: string;
}

export function StandaloneDraftInput({
  value,
  onChange,
  disabled,
  placeholder,
  label,
}: StandaloneDraftInputProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const handleFileChange = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = () => {
      onChange(typeof reader.result === 'string' ? reader.result : '');
    };
    reader.readAsText(file);
    event.target.value = '';
  };

  return (
    <div className="flex flex-col gap-2">
      {label ? <label className="text-xs font-medium text-text-muted">{label}</label> : null}
      <textarea
        className="h-56 w-full resize-y rounded-lg border border-border bg-bg-subtle px-3 py-2 text-sm text-text placeholder:text-muted focus:outline-none focus:ring-2 focus:ring-primary/50 disabled:opacity-50"
        placeholder={placeholder ?? '粘贴论文稿件（支持 Markdown，引用标记 [cite:key]）…'}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
      />
      <label className="flex items-center gap-2 text-xs text-text-muted">
        <input
          ref={fileInputRef}
          type="file"
          accept=".md,.markdown,.txt,text/markdown,text/plain"
          className="text-xs"
          onChange={handleFileChange}
          disabled={disabled}
        />
        或选择 .md / .txt 文件读取
      </label>
    </div>
  );
}
