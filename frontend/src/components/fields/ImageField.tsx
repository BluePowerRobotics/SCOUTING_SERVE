import { useEffect, useRef, useState } from 'react';
import type { FieldDef } from '../../api/types';

interface Props {
  field: FieldDef;
  files: File[];
  onChange: (files: File[]) => void;
  disabled?: boolean;
}

const MAX_FILE_BYTES = 10 * 1024 * 1024;
const ALLOWED_TYPES = ['image/jpeg', 'image/png', 'image/webp'];

export function ImageField({ field, files, onChange, disabled }: Props) {
  const maxCount = field.max_count ?? 5;
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [previews, setPreviews] = useState<string[]>([]);
  const [localError, setLocalError] = useState('');

  useEffect(() => {
    const urls = files.map((file) => URL.createObjectURL(file));
    setPreviews(urls);
    return () => {
      urls.forEach((url) => URL.revokeObjectURL(url));
    };
  }, [files]);

  const addFiles = (incoming: FileList | null) => {
    if (!incoming || incoming.length === 0) return;
    const next = [...files];
    const errors: string[] = [];

    for (const file of Array.from(incoming)) {
      const typeOk =
        ALLOWED_TYPES.includes(file.type) || /\.(jpe?g|png|webp)$/i.test(file.name);
      if (!typeOk) {
        errors.push(`${file.name}：只支持 JPG / PNG / WebP`);
        continue;
      }
      if (file.size > MAX_FILE_BYTES) {
        errors.push(`${file.name}：超过 10MB，请压缩或重拍`);
        continue;
      }
      if (next.length >= maxCount) {
        errors.push(`这一题最多 ${maxCount} 张`);
        break;
      }
      next.push(file);
    }

    setLocalError(errors[0] ?? '');
    if (next.length !== files.length) onChange(next);
    if (inputRef.current) inputRef.current.value = '';
  };

  return (
    <div className="image-field">
      <div className="privacy-note">
        只拍机器人，不要拍到人（尤其是其他队队员的正脸）。照片会公网可访问，请遵守这条约定。
      </div>
      <input
        ref={inputRef}
        className="file-input"
        type="file"
        accept="image/jpeg,image/png,image/webp"
        multiple
        disabled={disabled || files.length >= maxCount}
        data-testid={`file-${field.key}`}
        onChange={(event) => addFiles(event.target.files)}
      />
      <div className="image-actions">
        <button
          type="button"
          className="btn btn-secondary"
          disabled={disabled || files.length >= maxCount}
          onClick={() => inputRef.current?.click()}
        >
          {files.length === 0 ? '选择照片' : '再加一张'}
        </button>
        <span className="field-hint">
          已选 {files.length}/{maxCount} 张 · 单张 ≤10MB
        </span>
      </div>
      {previews.length > 0 ? (
        <ul className="preview-grid">
          {previews.map((url, index) => (
            <li key={`${url}-${index}`} className="preview-item">
              <img src={url} alt={`已选照片 ${index + 1}`} />
              <button
                type="button"
                className="preview-remove"
                aria-label={`移除第 ${index + 1} 张照片`}
                disabled={disabled}
                onClick={() => onChange(files.filter((_, i) => i !== index))}
              >
                ×
              </button>
              <span className="preview-size">
                {files[index] ? `${(files[index].size / 1024 / 1024).toFixed(1)}MB` : ''}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {localError ? <p className="field-error">{localError}</p> : null}
      <p className="field-hint">
        照片不强制：0 张也能提交，之后还能补拍补传（最多 {maxCount} 张）。
      </p>
      <p className="field-hint">提交时先保存文字，再自动上传照片；网络差也不会把整张表单弄丢。</p>
    </div>
  );
}
