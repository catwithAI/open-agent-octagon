import { useEffect, useMemo, useRef, useState } from 'react';

interface ModelComboboxProps {
  id: string;
  value: string;
  options: string[];
  placeholder?: string;
  onChange: (value: string) => void;
}

export function ModelCombobox({
  id,
  value,
  options,
  placeholder = '选择或输入模型名',
  onChange,
}: ModelComboboxProps) {
  const [open, setOpen] = useState(false);
  const [filtering, setFiltering] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const handleOutside = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
        setFiltering(false);
      }
    };
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
        setFiltering(false);
      }
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleKey);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleKey);
    };
  }, [open]);

  const query = value.trim().toLowerCase();
  const visibleOptions = useMemo(() => {
    if (!filtering || !query) return options;
    return options.filter((opt) => opt.toLowerCase().includes(query));
  }, [filtering, options, query]);

  const exactMatch = options.some((opt) => opt === value.trim());

  const selectOption = (next: string) => {
    onChange(next);
    setOpen(false);
    setFiltering(false);
  };

  return (
    <div className="combobox" ref={rootRef}>
      <div className="combobox-control">
        <input
          ref={inputRef}
          id={id}
          type="text"
          className="input mono combobox-input"
          autoComplete="off"
          role="combobox"
          aria-expanded={open}
          aria-controls={`${id}-listbox`}
          aria-autocomplete="list"
          value={value}
          placeholder={placeholder}
          onFocus={() => {
            setOpen(true);
            setFiltering(false);
          }}
          onChange={(event) => {
            onChange(event.target.value);
            setOpen(true);
            setFiltering(true);
          }}
        />
        {value ? (
          <button
            type="button"
            className="combobox-btn combobox-clear"
            aria-label="清空模型"
            tabIndex={-1}
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => {
              onChange('');
              setOpen(true);
              setFiltering(false);
              inputRef.current?.focus();
            }}
          >
            ×
          </button>
        ) : null}
        <button
          type="button"
          className="combobox-btn combobox-toggle"
          aria-label="展开模型列表"
          tabIndex={-1}
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => {
            setOpen((current) => !current);
            setFiltering(false);
            inputRef.current?.focus();
          }}
        >
          <svg
            aria-hidden="true"
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d="m6 9 6 6 6-6" />
          </svg>
        </button>
      </div>

      {open ? (
        <div
          id={`${id}-listbox`}
          role="listbox"
          className="combobox-menu"
        >
          {visibleOptions.length > 0 ? (
            visibleOptions.map((option) => {
              const selected = option === value.trim();
              return (
                <button
                  key={option}
                  type="button"
                  role="option"
                  aria-selected={selected}
                  className={`combobox-option mono${selected ? ' is-selected' : ''}`}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => selectOption(option)}
                >
                  <span className="combobox-option-text">{option}</span>
                  {selected ? <span className="combobox-check">✓</span> : null}
                </button>
              );
            })
          ) : (
            <div className="combobox-empty">
              {options.length === 0 ? '暂无预设模型，可直接输入自定义模型名' : '无匹配预设模型'}
            </div>
          )}
          {value.trim() && !exactMatch ? (
            <button
              type="button"
              role="option"
              aria-selected={false}
              className="combobox-option combobox-custom"
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => selectOption(value.trim())}
            >
              <span>使用自定义模型：</span>
              <span className="mono">{value.trim()}</span>
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
