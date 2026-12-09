import React, { useState, useMemo, useRef, useEffect } from 'react';
import { Search, ChevronDown, Check, X } from 'lucide-react';
import { INPUT_STYLE } from './comparatorUtils';

/**
 * Shared grouped, searchable dropdown picker for measures and dimensions
 * across Metric Parity, Slice-by-Slice Parity, and Time-Window Parity tabs.
 */
export default function GroupedSearchablePicker({
  items = [],
  value = '',
  onChange,
  placeholder = '-- Choose --',
  searchPlaceholder = 'Search by name or concept…',
  emptyText = 'No matching items',
  allowCustomInput = false,
  customPlaceholder = 'Enter value…',
  monospace = true,
  ariaLabel = 'Grouped searchable picker',
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const containerRef = useRef(null);
  const searchRef = useRef(null);

  useEffect(() => {
    const handleOutside = (e) => {
      if (containerRef.current && !containerRef.current.contains(e.target)) {
        setOpen(false);
        setQuery('');
      }
    };
    const handleEsc = (e) => {
      if (e.key === 'Escape') {
        setOpen(false);
        setQuery('');
      }
    };
    document.addEventListener('mousedown', handleOutside);
    document.addEventListener('keydown', handleEsc);
    return () => {
      document.removeEventListener('mousedown', handleOutside);
      document.removeEventListener('keydown', handleEsc);
    };
  }, []);

  useEffect(() => {
    if (open) {
      setTimeout(() => searchRef.current?.focus(), 20);
    }
  }, [open]);

  const selectedItem = useMemo(
    () => items.find((it) => it.value === value) || null,
    [items, value]
  );

  const grouped = useMemo(() => {
    const q = query.trim().toLowerCase();
    const groupsMap = new Map();
    for (const item of items) {
      if (!item || !item.value) continue;
      const grp = (item.group || 'General').trim() || 'General';
      if (q) {
        const hay = `${item.label || ''} ${item.value || ''} ${grp} ${item.searchText || ''}`.toLowerCase();
        if (!hay.includes(q)) continue;
      }
      if (!groupsMap.has(grp)) {
        groupsMap.set(grp, []);
      }
      groupsMap.get(grp).push(item);
    }
    return Array.from(groupsMap.entries()).map(([group, list]) => ({ group, list }));
  }, [items, query]);

  const totalGroups = useMemo(() => {
    const s = new Set();
    items.forEach((it) => {
      if (it?.value) s.add((it.group || 'General').trim() || 'General');
    });
    return s.size;
  }, [items]);

  if (items.length === 0 && allowCustomInput) {
    return (
      <input
        type="text"
        aria-label={ariaLabel}
        placeholder={customPlaceholder}
        value={value}
        onChange={(e) => onChange?.(e.target.value)}
        style={{ ...INPUT_STYLE, fontFamily: monospace ? 'monospace' : 'inherit' }}
      />
    );
  }

  return (
    <div ref={containerRef} style={{ position: 'relative', width: '100%' }}>
      <button
        type="button"
        aria-label={ariaLabel}
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        style={{
          width: '100%',
          padding: '6px 10px',
          borderRadius: 6,
          background: 'var(--bg-surface)',
          border: open ? '1px solid var(--accent-blue, #3b82f6)' : '1px solid var(--border-main)',
          color: (selectedItem || value) ? 'var(--text-primary)' : 'var(--text-tertiary)',
          fontSize: 12,
          fontFamily: monospace && (selectedItem || value) ? 'monospace' : 'inherit',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 8,
          cursor: 'pointer',
          textAlign: 'left',
          minHeight: 31,
        }}
      >
        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 }}>
          {selectedItem
            ? (selectedItem.group ? `${selectedItem.group} → ${selectedItem.label}` : selectedItem.label)
            : (value
                ? value
                : (items.length > 0
                    ? `${placeholder} (${items.length} across ${totalGroups} ${totalGroups === 1 ? 'concept' : 'concepts'})`
                    : placeholder))}
        </span>
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 }}>
          {value && (
            <span
              role="button"
              tabIndex={-1}
              title="Clear selection"
              onClick={(e) => {
                e.stopPropagation();
                onChange?.('');
              }}
              style={{ display: 'inline-flex', color: 'var(--text-tertiary)', padding: 1 }}
            >
              <X size={12} />
            </span>
          )}
          <ChevronDown size={13} style={{ color: 'var(--text-tertiary)' }} />
        </span>
      </button>

      {open && (
        <div
          style={{
            position: 'absolute',
            top: 'calc(100% + 4px)',
            left: 0,
            right: 0,
            minWidth: 280,
            zIndex: 60,
            background: 'var(--bg-surface)',
            border: '1px solid var(--border-main)',
            borderRadius: 8,
            boxShadow: '0 10px 28px rgba(0, 0, 0, 0.45)',
            overflow: 'hidden',
          }}
        >
          {/* Search Bar */}
          <div style={{
            padding: 8,
            borderBottom: '1px solid var(--border-main)',
            background: 'var(--bg-surface-raised)',
            position: 'relative',
          }}>
            <Search size={13} style={{ position: 'absolute', left: 16, top: 16, color: 'var(--text-tertiary)' }} />
            <input
              ref={searchRef}
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={searchPlaceholder}
              style={{
                width: '100%',
                padding: '5px 8px 5px 26px',
                borderRadius: 5,
                border: '1px solid var(--border-main)',
                background: 'var(--bg-surface)',
                color: 'var(--text-primary)',
                fontSize: 11.5,
                outline: 'none',
              }}
            />
          </div>

          {/* Grouped Options List */}
          <div style={{ maxHeight: 280, overflowY: 'auto', padding: '4px 0' }}>
            {grouped.length === 0 ? (
              <div style={{ padding: '16px 12px', textAlign: 'center', fontSize: 11.5, color: 'var(--text-tertiary)' }}>
                {emptyText}
              </div>
            ) : (
              grouped.map(({ group, list }) => (
                <div key={group}>
                  <div style={{
                    padding: '5px 10px',
                    fontSize: 10,
                    fontWeight: 700,
                    textTransform: 'uppercase',
                    letterSpacing: '0.05em',
                    color: 'var(--text-tertiary)',
                    background: 'var(--bg-app)',
                    borderTop: '1px solid var(--border-subtle, rgba(255,255,255,0.05))',
                    borderBottom: '1px solid var(--border-subtle, rgba(255,255,255,0.05))',
                    display: 'flex',
                    justifyContent: 'space-between',
                  }}>
                    <span>{group}</span>
                    <span>{list.length}</span>
                  </div>
                  {list.map((item) => {
                    const isSel = item.value === value;
                    return (
                      <button
                        key={item.value}
                        type="button"
                        onClick={() => {
                          onChange?.(item.value);
                          setOpen(false);
                        }}
                        style={{
                          width: '100%',
                          padding: '6px 12px',
                          border: 'none',
                          background: isSel ? 'rgba(59, 130, 246, 0.14)' : 'transparent',
                          color: isSel ? 'var(--accent-blue, #60a5fa)' : 'var(--text-primary)',
                          fontSize: 11.5,
                          fontFamily: monospace ? 'monospace' : 'inherit',
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          gap: 8,
                          cursor: 'pointer',
                          textAlign: 'left',
                        }}
                      >
                        <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          {item.label}
                        </span>
                        {isSel && <Check size={12} style={{ flexShrink: 0 }} />}
                      </button>
                    );
                  })}
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  );
}
