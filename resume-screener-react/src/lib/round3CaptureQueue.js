import {
    isAnsweredAnswer,
    isFinalAnswer,
    isManualReviewAnswer,
    isProcessingAnswer,
} from './round3Interview';

/**
 * Durable browser-side capture queue for Round 3 answers.
 *
 * Clips are written to IndexedDB as soon as a recording stops so the candidate
 * can move to the next question immediately and a reload / crash never loses an
 * unsent answer. The server remains the source of truth once a clip is
 * accepted; the local queue entry is removed only after the server confirms it.
 */

export const CAPTURE_DB_NAME = 'hirelens-round3-captures';
export const CAPTURE_STORE_NAME = 'captures';
const CAPTURE_DB_VERSION = 1;

export function captureKey(attemptId, questionId) {
    return `${String(attemptId || '')}::${String(questionId || '')}`;
}

export function createClientAnswerId() {
    const cryptoObj =
        typeof globalThis !== 'undefined' ? globalThis.crypto : undefined;
    if (cryptoObj && typeof cryptoObj.randomUUID === 'function') {
        try {
            return cryptoObj.randomUUID();
        } catch {
            // Fall through to the timestamp-based fallback.
        }
    }
    return `ans-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

function cloneRecord(record) {
    return record && typeof record === 'object' ? { ...record } : record;
}

/**
 * In-memory store used for tests and as a safe fallback when IndexedDB is
 * blocked (for example some private-browsing modes).
 */
export function createMemoryCaptureStore() {
    const records = new Map();
    return {
        durable: false,
        async get(key) {
            return records.has(key) ? cloneRecord(records.get(key)) : null;
        },
        async put(record) {
            records.set(record.key, cloneRecord(record));
        },
        async delete(key) {
            records.delete(key);
        },
        async removeIfMatch(key, clientAnswerId) {
            const current = records.get(key);
            if (!current) return;
            if (String(current.clientAnswerId || '') !== String(clientAnswerId || '')) {
                return;
            }
            records.delete(key);
        },
        async values() {
            return Array.from(records.values()).map(cloneRecord);
        },
    };
}

function requestToPromise(request) {
    return new Promise((resolve, reject) => {
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error || new Error('IndexedDB request failed'));
    });
}

function transactionDone(tx) {
    return new Promise((resolve, reject) => {
        tx.oncomplete = () => resolve();
        tx.onerror = () => reject(tx.error || new Error('IndexedDB transaction failed'));
        tx.onabort = () => reject(tx.error || new Error('IndexedDB transaction aborted'));
    });
}

/**
 * IndexedDB-backed store. Blobs are stored natively, so multi-megabyte audio
 * clips do not hit localStorage's small string quota.
 */
export function createIndexedDbCaptureStore({
    indexedDB: idb = typeof globalThis !== 'undefined' ? globalThis.indexedDB : undefined,
    dbName = CAPTURE_DB_NAME,
    storeName = CAPTURE_STORE_NAME,
} = {}) {
    if (!idb || typeof idb.open !== 'function') {
        throw new Error('IndexedDB is not available.');
    }
    let dbPromise = null;

    const openDb = () => {
        if (!dbPromise) {
            dbPromise = new Promise((resolve, reject) => {
                let request;
                try {
                    request = idb.open(dbName, CAPTURE_DB_VERSION);
                } catch (err) {
                    reject(err);
                    return;
                }
                request.onupgradeneeded = () => {
                    const db = request.result;
                    if (!db.objectStoreNames.contains(storeName)) {
                        db.createObjectStore(storeName, { keyPath: 'key' });
                    }
                };
                request.onsuccess = () => resolve(request.result);
                request.onerror = () => reject(request.error || new Error('Could not open capture database'));
                request.onblocked = () => reject(new Error('Capture database is blocked'));
            }).catch((err) => {
                dbPromise = null;
                throw err;
            });
        }
        return dbPromise;
    };

    return {
        durable: true,
        async get(key) {
            const db = await openDb();
            const tx = db.transaction(storeName, 'readonly');
            const request = tx.objectStore(storeName).get(key);
            const result = await requestToPromise(request);
            return result ? cloneRecord(result) : null;
        },
        async put(record) {
            const db = await openDb();
            const tx = db.transaction(storeName, 'readwrite');
            tx.objectStore(storeName).put(record);
            await transactionDone(tx);
        },
        async delete(key) {
            const db = await openDb();
            const tx = db.transaction(storeName, 'readwrite');
            tx.objectStore(storeName).delete(key);
            await transactionDone(tx);
        },
        async removeIfMatch(key, clientAnswerId) {
            const db = await openDb();
            const tx = db.transaction(storeName, 'readwrite');
            const store = tx.objectStore(storeName);
            const request = store.get(key);
            request.onsuccess = () => {
                const current = request.result;
                if (
                    current &&
                    String(current.clientAnswerId || '') === String(clientAnswerId || '')
                ) {
                    store.delete(key);
                }
            };
            await transactionDone(tx);
        },
        async values() {
            const db = await openDb();
            const tx = db.transaction(storeName, 'readonly');
            const store = tx.objectStore(storeName);
            const result =
                typeof store.getAll === 'function'
                    ? await requestToPromise(store.getAll())
                    : await new Promise((resolve, reject) => {
                        const items = [];
                        const cursorRequest = store.openCursor();
                        cursorRequest.onsuccess = () => {
                            const cursor = cursorRequest.result;
                            if (!cursor) {
                                resolve(items);
                                return;
                            }
                            items.push(cursor.value);
                            cursor.continue();
                        };
                        cursorRequest.onerror = () =>
                            reject(cursorRequest.error || new Error('IndexedDB cursor failed'));
                    });
            return (result || []).map(cloneRecord);
        },
    };
}

export function createCaptureQueue({ store } = {}) {
    const memoryMirror = new Map();
    let resolvedStore = store || null;

    const getStore = () => {
        if (resolvedStore) return resolvedStore;
        try {
            resolvedStore = createIndexedDbCaptureStore();
        } catch {
            resolvedStore = createMemoryCaptureStore();
        }
        return resolvedStore;
    };

    const safeStoreCall = async (method, fallback, ...args) => {
        try {
            const activeStore = getStore();
            return await activeStore[method](...args);
        } catch (err) {
            console.warn(`Round 3 capture queue ${method} failed; using in-memory fallback`, err);
            return fallback();
        }
    };

    return {
        get durable() {
            try {
                return Boolean(getStore().durable);
            } catch {
                return false;
            }
        },

        async put(record) {
            if (!record || !record.attemptId || !record.questionId) {
                throw new Error('A capture record needs an attemptId and questionId.');
            }
            const key = captureKey(record.attemptId, record.questionId);
            const stored = { ...record, key };
            memoryMirror.set(key, stored);
            await safeStoreCall('put', () => {}, stored);
            return stored;
        },

        async get(attemptId, questionId) {
            const key = captureKey(attemptId, questionId);
            const stored = await safeStoreCall('get', () => null, key);
            if (stored) {
                memoryMirror.set(key, stored);
                return cloneRecord(stored);
            }
            const mirrored = memoryMirror.get(key);
            return mirrored ? cloneRecord(mirrored) : null;
        },

        async list(attemptId) {
            const prefix = `${String(attemptId || '')}::`;
            const stored = await safeStoreCall('values', () => []);
            const merged = new Map();
            (Array.isArray(stored) ? stored : []).forEach((record) => {
                const key = record?.key || captureKey(record?.attemptId, record?.questionId);
                if (!key || !String(key).startsWith(prefix)) return;
                merged.set(key, record);
            });
            // Memory records cover writes that failed to persist and win when
            // both exist because they are the latest in-session version.
            memoryMirror.forEach((record, key) => {
                if (!String(key).startsWith(prefix)) return;
                merged.set(key, record);
            });
            return Array.from(merged.values())
                .sort((a, b) => {
                    const timeDiff = Number(a.createdAt || 0) - Number(b.createdAt || 0);
                    if (timeDiff !== 0) return timeDiff;
                    return String(a.questionId || '').localeCompare(String(b.questionId || ''));
                })
                .map(cloneRecord);
        },

        async remove(attemptId, questionId) {
            const key = captureKey(attemptId, questionId);
            memoryMirror.delete(key);
            await safeStoreCall('delete', () => {}, key);
        },

        /**
         * Removes a queued capture only when it is still the same recording.
         * An in-flight upload of a superseded clip must never delete the
         * candidate's newer re-recording for the same question.
         */
        async removeIfMatch(attemptId, questionId, clientAnswerId) {
            const key = captureKey(attemptId, questionId);
            const mirrored = memoryMirror.get(key);
            if (
                mirrored &&
                String(mirrored.clientAnswerId || '') === String(clientAnswerId || '')
            ) {
                memoryMirror.delete(key);
            }
            try {
                const activeStore = getStore();
                if (typeof activeStore.removeIfMatch === 'function') {
                    await activeStore.removeIfMatch(key, clientAnswerId);
                } else {
                    const current = await activeStore.get(key);
                    if (
                        current &&
                        String(current.clientAnswerId || '') === String(clientAnswerId || '')
                    ) {
                        await activeStore.delete(key);
                    }
                }
            } catch (err) {
                console.warn(
                    `Round 3 capture queue removeIfMatch failed; using in-memory fallback`,
                    err
                );
            }
        },

        async clearAttempt(attemptId) {
            const prefix = `${String(attemptId || '')}::`;
            Array.from(memoryMirror.keys()).forEach((key) => {
                if (String(key).startsWith(prefix)) memoryMirror.delete(key);
            });
            const stored = await safeStoreCall('values', () => []);
            const deletes = (Array.isArray(stored) ? stored : [])
                .filter((record) => String(record?.key || '').startsWith(prefix))
                .map((record) =>
                    safeStoreCall('delete', () => {}, record.key).catch(() => {})
                );
            await Promise.all(deletes);
        },

        async clearStaleForInterview({ applicationId, activeAttemptId, reconductedAt } = {}) {
            const appStr = String(applicationId || '').trim();
            const activeStr = String(activeAttemptId || '').trim();
            const parsedReconduct = reconductedAt ? Date.parse(reconductedAt) : NaN;
            const reconductMs =
                Number.isFinite(parsedReconduct) && parsedReconduct > 0 ? parsedReconduct : NaN;
            const shouldDrop = (record) => {
                if (!record || typeof record !== 'object') return false;
                const recAttempt = String(record.attemptId || '').trim();
                const recApp = String(record.applicationId || '').trim();
                if (appStr && recApp === appStr && activeStr && recAttempt && recAttempt !== activeStr) {
                    return true;
                }
                if (
                    activeStr &&
                    recAttempt === activeStr &&
                    Number.isFinite(reconductMs) &&
                    Number(record.createdAt || 0) < reconductMs
                ) {
                    return true;
                }
                return false;
            };

            Array.from(memoryMirror.entries()).forEach(([key, record]) => {
                if (shouldDrop(record)) memoryMirror.delete(key);
            });
            const stored = await safeStoreCall('values', () => []);
            const deletes = (Array.isArray(stored) ? stored : [])
                .filter((record) => shouldDrop(record))
                .map((record) =>
                    safeStoreCall(
                        'delete',
                        () => {},
                        record.key || captureKey(record.attemptId, record.questionId)
                    ).catch(() => {})
                );
            await Promise.all(deletes);
        },
    };
}

function isDurablePath(path) {
    const cleaned = String(path || '').trim();
    return (
        Boolean(cleaned) &&
        !cleaned.startsWith('emergency/') &&
        !cleaned.startsWith('practice/')
    );
}

/**
 * Decides what to do with a locally queued capture when the server already has
 * an answer for that question. Used on reload to reconcile the local queue with
 * the server's current state.
 */
export function classifyLocalCapture(capture, serverAnswer) {
    if (!capture || !serverAnswer) return 'upload';
    const sameCapture =
        Boolean(capture.clientAnswerId) &&
        String(serverAnswer.client_answer_id || '') === String(capture.clientAnswerId);
    if (!sameCapture) return 'upload';

    const status = String(serverAnswer.evaluation_status || '').trim().toLowerCase();
    const isPractice = Boolean(capture.isPractice);

    if (isPractice) {
        if (status === 'no_speech' || serverAnswer.audible === false) {
            return 'needs_rerecord';
        }
        if (
            isFinalAnswer(serverAnswer) ||
            isAnsweredAnswer(serverAnswer) ||
            status === 'practice'
        ) {
            return 'accepted';
        }
        return isDurablePath(serverAnswer.audio_storage_path)
            ? 'needs_rerecord'
            : 'upload';
    }

    if (status === 'no_speech' || serverAnswer.audible === false) {
        return 'needs_rerecord';
    }
    if (
        isFinalAnswer(serverAnswer) ||
        isManualReviewAnswer(serverAnswer) ||
        isProcessingAnswer(serverAnswer)
    ) {
        return 'accepted';
    }
    return isDurablePath(serverAnswer.audio_storage_path) ? 'needs_rerecord' : 'upload';
}

export function reconcileLocalCaptures(records, serverAnswers = []) {
    const serverByQuestion = new Map();
    (Array.isArray(serverAnswers) ? serverAnswers : []).forEach((answer) => {
        if (answer && answer.question_id != null) {
            serverByQuestion.set(String(answer.question_id), answer);
        }
    });
    const pending = [];
    const resolved = [];
    (Array.isArray(records) ? records : []).forEach((capture) => {
        const answer = serverByQuestion.get(String(capture?.questionId || ''));
        const action = classifyLocalCapture(capture, answer);
        if (action === 'upload') {
            pending.push(capture);
        } else {
            resolved.push({ capture, action });
        }
    });
    return { pending, resolved };
}

const defaultQueue = createCaptureQueue();
export default defaultQueue;
