import { useEffect } from 'react';

export function useDocumentTitle(title) {
    useEffect(() => {
        if (!title) {
            document.title = 'HireLens · Intelligent Talent Screening';
            return;
        }
        document.title = `${title} · HireLens`;
    }, [title]);
}

export default useDocumentTitle;

