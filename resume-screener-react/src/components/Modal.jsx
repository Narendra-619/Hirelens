import React, { useEffect, useRef, useState } from 'react';
import { Button } from './Shared';

export function Modal({ isOpen, onClose, title, children, maxWidth = 500, className = '' }) {
    const overlayRef = useRef(null);

    useEffect(() => {
        const handleKeyDown = (event) => {
            if (event.key === 'Escape' && isOpen) {
                onClose?.();
            }
        };

        if (isOpen) {
            document.body.style.overflow = 'hidden';
            window.addEventListener('keydown', handleKeyDown);
        }

        return () => {
            document.body.style.overflow = '';
            window.removeEventListener('keydown', handleKeyDown);
        };
    }, [isOpen, onClose]);

    if (!isOpen) return null;

    const handleBackdropClick = (e) => {
        if (e.target === overlayRef.current) {
            onClose?.();
        }
    };

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-xs animate-fadeIn"
            ref={overlayRef}
            onClick={handleBackdropClick}
            role="dialog"
            aria-modal="true"
        >
            <div className={`w-full bg-white rounded-[10px] border border-slate-200 shadow-overlay overflow-hidden animate-slideUp ${className}`} style={{ maxWidth: `${maxWidth}px` }}>
                {title ? (
                    <div className="px-6 py-4 border-b border-slate-200 flex items-center justify-between">
                        <h3 className="text-base font-semibold text-slate-900">{title}</h3>
                        <button
                            type="button"
                            className="w-8 h-8 rounded-md flex items-center justify-center text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition-colors cursor-pointer text-sm"
                            onClick={onClose}
                            aria-label="Close dialog"
                        >
                            ✕
                        </button>
                    </div>
                ) : null}
                <div className="p-6">{children}</div>
            </div>
        </div>
    );
}

export function ConfirmModal({
    isOpen,
    onClose,
    onConfirm,
    title = 'Are you sure?',
    subtitle,
    message,
    children,
    confirmText = 'Confirm',
    cancelText = 'Cancel',
    tone = 'danger',
    busy = false,
    maxWidth = 540,
}) {
    const toneColors = {
        danger: 'bg-rose-100 text-rose-700 border-rose-200',
        warning: 'bg-amber-100 text-amber-700 border-amber-200',
        primary: 'bg-indigo-100 text-indigo-700 border-indigo-200',
    }[tone] || 'bg-slate-100 text-slate-700 border-slate-200';

    const btnToneClasses = {
        danger: 'bg-rose-600 hover:bg-rose-700 text-white',
        warning: 'bg-amber-600 hover:bg-amber-700 text-white',
        primary: 'bg-indigo-600 hover:bg-indigo-700 text-white',
    }[tone] || 'bg-slate-900 hover:bg-slate-800 text-white';

    return (
        <Modal isOpen={isOpen} onClose={onClose} maxWidth={maxWidth}>
            <div className="flex items-center justify-between pb-4 border-b border-slate-200">
                <div className="flex items-center gap-3.5 min-w-0 flex-1">
                    <div className={`w-10 h-10 rounded-md flex items-center justify-center font-semibold text-base border shrink-0 ${toneColors}`}>
                        {tone === 'danger' || tone === 'warning' ? '!' : 'i'}
                    </div>
                    <div className="min-w-0">
                        {subtitle && <span className="text-xs font-medium text-slate-500 block mb-0.5">{subtitle}</span>}
                        <h3 className="text-base font-semibold text-slate-900 truncate">{title}</h3>
                    </div>
                </div>
                <button
                    type="button"
                    className="w-8 h-8 rounded-md flex items-center justify-center text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition-colors cursor-pointer text-sm"
                    onClick={onClose}
                    aria-label="Close dialog"
                    disabled={busy}
                >
                    ✕
                </button>
            </div>

            <div className="py-4">
                {message && <p className="text-xs text-slate-600 leading-relaxed mb-3">{message}</p>}
                {children}
            </div>

            <div className="flex justify-end gap-2.5 pt-4 border-t border-slate-200">
                <button
                    type="button"
                    onClick={onClose}
                    disabled={busy}
                    className="px-4 py-2 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition-colors active:scale-[0.98] cursor-pointer"
                >
                    {cancelText}
                </button>
                <button
                    type="button"
                    className={`px-4 py-2 text-xs font-semibold rounded-lg transition-colors active:scale-[0.98] cursor-pointer disabled:opacity-50 ${btnToneClasses}`}
                    onClick={() => onConfirm?.()}
                    disabled={busy}
                >
                    {busy ? (
                        <>
                            <span className="inline-block w-3 h-3 border-2 border-white/30 border-t-white rounded-full animate-spin mr-1.5 align-middle" />
                            Processing...
                        </>
                    ) : confirmText}
                </button>
            </div>
        </Modal>
    );
}

export function PromptModal({
    isOpen,
    onClose,
    onSubmit,
    title = 'Enter Details',
    description,
    label = 'Reason / Notes',
    placeholder = 'Type here...',
    initialValue = '',
    confirmText = 'Submit',
    cancelText = 'Cancel',
    tone = 'primary',
    multiline = true,
    busy = false,
    options = [],
}) {
    const [value, setValue] = useState(initialValue);
    const inputRef = useRef(null);

    useEffect(() => {
        if (isOpen) {
            setValue(initialValue);
            setTimeout(() => {
                inputRef.current?.focus();
            }, 60);
        }
    }, [isOpen, initialValue]);

    const handleSubmit = (event) => {
        event?.preventDefault();
        onSubmit?.(value.trim());
    };

    const handleKeyDown = (event) => {
        if (event.key === 'Enter' && (event.ctrlKey || event.metaKey || !multiline)) {
            event.preventDefault();
            handleSubmit();
        }
    };

    const btnToneClasses = {
        danger: 'bg-rose-600 hover:bg-rose-700 text-white',
        warning: 'bg-amber-600 hover:bg-amber-700 text-white',
        primary: 'bg-indigo-600 hover:bg-indigo-700 text-white',
    }[tone] || 'bg-slate-900 hover:bg-slate-800 text-white';

    return (
        <Modal isOpen={isOpen} onClose={onClose} maxWidth={540}>
            <form onSubmit={handleSubmit}>
                <div className="flex items-center justify-between pb-4 border-b border-slate-200">
                    <div>
                        <h3 className="text-base font-semibold text-slate-900">{title}</h3>
                        {description ? <p className="text-xs text-slate-500 mt-0.5 leading-relaxed">{description}</p> : null}
                    </div>
                    <button
                        type="button"
                        className="w-8 h-8 rounded-md flex items-center justify-center text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition-colors cursor-pointer text-sm"
                        onClick={onClose}
                        aria-label="Close dialog"
                    >
                        ✕
                    </button>
                </div>
                <div className="py-4 space-y-3">
                    {options?.length > 0 && (
                        <div>
                            <span className="text-xs font-medium text-slate-500 block mb-2">
                                Quick presets
                            </span>
                            <div className="flex flex-wrap gap-2">
                                {options.map((opt) => {
                                    const isSelected = value === opt;
                                    return (
                                        <button
                                            key={opt}
                                            type="button"
                                            onClick={() => setValue(opt)}
                                            className={`text-xs px-3 py-1.5 rounded-lg border text-left leading-normal transition-colors cursor-pointer ${
                                                isSelected
                                                    ? 'bg-indigo-50 border-indigo-400 text-indigo-700 font-semibold'
                                                    : 'bg-slate-50 hover:bg-slate-100 border-slate-200 text-slate-600'
                                            }`}
                                        >
                                            {opt}
                                        </button>
                                    );
                                })}
                            </div>
                        </div>
                    )}
                    {label ? <label htmlFor="prompt-input" className="block text-xs font-semibold text-slate-700">{label}</label> : null}
                    {multiline ? (
                        <textarea
                            id="prompt-input"
                            ref={inputRef}
                            className="w-full px-3.5 py-2.5 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500 resize-none"
                            rows={4}
                            placeholder={placeholder}
                            value={value}
                            onChange={(e) => setValue(e.target.value)}
                            onKeyDown={handleKeyDown}
                            disabled={busy}
                        />
                    ) : (
                        <input
                            id="prompt-input"
                            ref={inputRef}
                            type="text"
                            className="w-full px-3.5 py-2.5 text-xs rounded-lg border border-slate-300 focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-indigo-500"
                            placeholder={placeholder}
                            value={value}
                            onChange={(e) => setValue(e.target.value)}
                            onKeyDown={handleKeyDown}
                            disabled={busy}
                        />
                    )}
                    <span className="text-[11px] text-slate-500 block">Press {multiline ? 'Ctrl + Enter' : 'Enter'} to submit</span>
                </div>
                <div className="flex justify-end gap-2.5 pt-4 border-t border-slate-200">
                    <button
                        type="button"
                        onClick={onClose}
                        disabled={busy}
                        className="px-4 py-2 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition-colors active:scale-[0.98] cursor-pointer"
                    >
                        {cancelText}
                    </button>
                    <button
                        type="submit"
                        className={`px-4 py-2 text-xs font-semibold rounded-lg transition-colors active:scale-[0.98] cursor-pointer disabled:opacity-50 ${btnToneClasses}`}
                        disabled={busy}
                    >
                        {busy ? 'Saving...' : confirmText}
                    </button>
                </div>
            </form>
        </Modal>
    );
}

