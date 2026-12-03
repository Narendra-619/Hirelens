import React, { createContext, useCallback, useContext, useState } from 'react';

const ToastContext = createContext(null);

export function ToastProvider({ children }) {
    const [toasts, setToasts] = useState([]);

    const removeToast = useCallback((id) => {
        setToasts((prev) => prev.filter((t) => t.id !== id));
    }, []);

    const addToast = useCallback(
        ({ type = 'info', title, message, duration = 4200 }) => {
            const id = `${Date.now()}-${Math.random().toString(36).substring(2, 9)}`;
            const toast = { id, type, title, message, duration };

            setToasts((prev) => [...prev, toast]);

            if (duration && duration > 0) {
                setTimeout(() => {
                    removeToast(id);
                }, duration);
            }

            return id;
        },
        [removeToast]
    );

    const toastApi = {
        success: (message, title) => addToast({ type: 'success', message, title }),
        error: (message, title) => addToast({ type: 'error', message, title }),
        warning: (message, title) => addToast({ type: 'warning', message, title }),
        info: (message, title) => addToast({ type: 'info', message, title }),
        dismiss: removeToast,
    };

    return (
        <ToastContext.Provider value={toastApi}>
            {children}
            <div className="toast-container" aria-live="polite" role="region">
                {toasts.map((toast) => (
                    <div
                        key={toast.id}
                        className={`toast toast-${toast.type}`}
                        role="status"
                    >
                        <div className="toast-body">
                            {toast.title ? <strong className="toast-title">{toast.title}</strong> : null}
                            <p className="toast-message">{toast.message}</p>
                        </div>
                        <button
                            type="button"
                            className="toast-close"
                            onClick={() => removeToast(toast.id)}
                            aria-label="Close notification"
                        >
                            ✕
                        </button>
                        {toast.duration ? (
                            <div
                                className="toast-progress"
                                style={{ animationDuration: `${toast.duration}ms` }}
                            />
                        ) : null}
                    </div>
                ))}
            </div>
        </ToastContext.Provider>
    );
}

export const useToast = () => {
    const context = useContext(ToastContext);
    if (!context) {
        throw new Error('useToast must be used within a ToastProvider');
    }
    return context;
};

