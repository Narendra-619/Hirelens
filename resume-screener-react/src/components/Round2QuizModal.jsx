import React, { useEffect, useState } from 'react';
import { fetchRound2Quiz, submitRound2Quiz } from '../api';
import { useToast } from '../context/ToastContext';
import { Alert, Badge, Button, Skeleton } from './Shared';

export default function Round2QuizModal({ applicationId, isOpen, onClose, onRoundCompleted }) {
    const toast = useToast();
    const [quizData, setQuizData] = useState(null);
    const [loading, setLoading] = useState(true);
    const [submitting, setSubmitting] = useState(false);
    const [error, setError] = useState('');
    const [answers, setAnswers] = useState({});
    const [result, setResult] = useState(null);

    const loadQuiz = async () => {
        setLoading(true);
        setError('');
        try {
            const data = await fetchRound2Quiz(applicationId);
            setQuizData(data);
            if (data.round_status === 'Passed' || data.round_status === 'Failed') {
                setResult(data.details);
            }
        } catch (err) {
            setError(err.message || 'Failed to load Round 2 technical assessment.');
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => {
        if (isOpen && applicationId) {
            setAnswers({});
            setResult(null);
            loadQuiz();
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [isOpen, applicationId]);

    if (!isOpen) return null;

    const handleSelect = (questionId, optionIndex) => {
        if (result) return; // Locked once submitted
        setAnswers((prev) => ({
            ...prev,
            [questionId]: optionIndex,
        }));
    };

    const totalQuestions = quizData?.questions?.length || 0;
    const answeredCount = Object.keys(answers).length;
    const isComplete = totalQuestions > 0 && answeredCount === totalQuestions;

    const handleSubmit = async (e) => {
        if (e) e.preventDefault();
        if (!isComplete) {
            toast.warning(`Please answer all ${totalQuestions} questions before submitting.`);
            return;
        }

        setSubmitting(true);
        setError('');
        try {
            const res = await submitRound2Quiz(applicationId, answers);
            setResult(res.details);
            if (res.passed) {
                toast.success(
                    `Congratulations! You passed Round 2 with ${res.score}%! You have advanced to Round 3 (Interview).`,
                    'Round 2 Passed'
                );
            } else {
                toast.warning(
                    `Round 2 completed with ${res.score}%. An 80% score is required for automatic advancement.`,
                    'Assessment Completed'
                );
            }
            if (onRoundCompleted) {
                onRoundCompleted(res);
            }
        } catch (err) {
            setError(err.message || 'Failed to submit assessment.');
            toast.error(err.message || 'Submission failed');
        } finally {
            setSubmitting(false);
        }
    };

    const isPassed = result?.passed || quizData?.round_status === 'Passed';
    const isFailed = !isPassed && (result || quizData?.round_status === 'Failed');

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-xs animate-fadeIn" onClick={onClose}>
            <div
                className="w-full max-w-3xl max-h-[90vh] flex flex-col bg-white rounded-2xl border border-slate-200 shadow-2xl overflow-hidden animate-slideUp"
                onClick={(e) => e.stopPropagation()}
            >
                {/* Modal Header */}
                <div className="px-6 py-4 border-b border-slate-100 flex items-start justify-between shrink-0">
                    <div>
                        <div className="flex items-center gap-2 mb-1">
                            <span className="text-2xs font-bold uppercase tracking-wider text-slate-400">Round 2 Assessment</span>
                            <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-semibold bg-emerald-50 text-emerald-700 border border-emerald-200">Technical Quiz</span>
                            {quizData?.role_title && (
                                <span className="inline-flex items-center px-2 py-0.5 rounded text-2xs font-medium bg-slate-100 text-slate-600 border border-slate-200">{quizData.role_title}</span>
                            )}
                        </div>
                        <h2 className="text-lg font-bold text-slate-900">
                            Technical Aptitude &amp; Domain Assessment
                        </h2>
                        <p className="text-xs text-slate-500 mt-0.5">
                            Pass mark: 80% to automatically advance to Round 3 (50-79% eligible for recruiter review).
                        </p>
                    </div>
                    <button
                        type="button"
                        className="w-8 h-8 rounded-full flex items-center justify-center text-slate-400 hover:text-slate-700 hover:bg-slate-100 transition cursor-pointer text-sm"
                        onClick={onClose}
                        aria-label="Close modal"
                    >
                        ✕
                    </button>
                </div>

                {/* Modal Body */}
                <div className="p-6 overflow-y-auto space-y-4">
                    {error && <Alert tone="error">{error}</Alert>}

                    {loading ? (
                        <div className="space-y-3 py-4">
                            <Skeleton className="h-8 w-3/5 rounded-lg" />
                            <Skeleton className="h-20 w-full rounded-xl" />
                            <Skeleton className="h-20 w-full rounded-xl" />
                            <Skeleton className="h-20 w-full rounded-xl" />
                        </div>
                    ) : (
                        <>
                            {/* Result banner if already submitted */}
                            {result && (
                                <div className={`p-4 rounded-xl border flex items-center gap-4 ${
                                    isPassed
                                        ? 'bg-emerald-50 border-emerald-200 text-emerald-900'
                                        : 'bg-rose-50 border-rose-200 text-rose-900'
                                }`}>
                                    <div className={`w-12 h-12 rounded-full flex items-center justify-center text-white text-xl font-bold shrink-0 ${
                                        isPassed ? 'bg-emerald-600' : 'bg-rose-600'
                                    }`}>
                                        {isPassed ? '✓' : '✕'}
                                    </div>
                                    <div>
                                        <h3 className={`text-sm font-bold ${isPassed ? 'text-emerald-900' : 'text-rose-900'}`}>
                                            {isPassed ? 'Assessment Passed! Congratulations!' : 'Assessment Not Passed'}
                                        </h3>
                                        <p className="text-xs text-slate-600 mt-0.5">
                                            Final Score: <strong className="font-semibold text-slate-900">{result.score}%</strong> ({result.correct_count} of{' '}
                                            {result.total_questions} correct).{' '}
                                            {isPassed
                                                ? 'You have officially qualified and advanced to Round 3 (Technical Interview).'
                                                : 'A minimum score of 80% was required for auto-advancement (50-79% is reviewed by the hiring team).'}
                                        </p>
                                    </div>
                                </div>
                            )}

                            {/* Progress Indicator for Test Takers */}
                            {!result && (
                                <div className="p-3 bg-slate-50 rounded-xl border border-slate-200/80 flex items-center justify-between text-xs font-medium">
                                    <span className="text-slate-700">Answered: <strong className="text-slate-900">{answeredCount} / {totalQuestions}</strong></span>
                                    <div className="w-36 h-2 bg-slate-200 rounded-full overflow-hidden">
                                        <div
                                            className="h-full bg-indigo-600 transition-[width] duration-300"
                                            style={{ width: `${totalQuestions ? (answeredCount / totalQuestions) * 100 : 0}%` }}
                                        />
                                    </div>
                                </div>
                            )}

                            {/* Questions List */}
                            <div className="space-y-4">
                                {quizData?.questions?.map((q, qIndex) => {
                                    const breakdownItem = result?.breakdown?.find((b) => b.id === q.id);
                                    const selectedIdx = result ? breakdownItem?.selected_index : answers[q.id];
                                    const correctIdx = breakdownItem?.correct_index !== undefined ? breakdownItem.correct_index : q.correct_index;

                                    return (
                                        <div
                                            key={q.id}
                                            className="p-4 rounded-xl bg-slate-50/50 border border-slate-200/80"
                                        >
                                            <div className="flex justify-between items-center mb-2 flex-wrap gap-2">
                                                <span className="text-2xs font-bold uppercase tracking-wider text-indigo-600">
                                                    Question {qIndex + 1} &bull; {q.topic}
                                                </span>
                                                {breakdownItem && (
                                                    <span className={`inline-flex items-center px-2 py-0.5 rounded text-2xs font-semibold ${
                                                        breakdownItem.is_correct ? 'bg-emerald-50 text-emerald-700 border border-emerald-200' : 'bg-rose-50 text-rose-700 border border-rose-200'
                                                    }`}>
                                                        {breakdownItem.is_correct ? 'Correct (+20%)' : 'Incorrect'}
                                                    </span>
                                                )}
                                            </div>

                                            <p className="text-xs font-semibold text-slate-900 mb-3 leading-relaxed">
                                                {q.question}
                                            </p>

                                            {/* Options */}
                                            <div className="space-y-2">
                                                {q.options.map((opt, optIdx) => {
                                                    const isChosen = selectedIdx === optIdx;
                                                    const isRight = result && correctIdx === optIdx;
                                                    const isWrong = result && isChosen && !isRight;

                                                    let optionClasses = 'bg-white hover:bg-slate-50 border-slate-200 text-slate-800';

                                                    if (result) {
                                                        if (isRight) {
                                                            optionClasses = 'bg-emerald-50 border-emerald-400 text-emerald-900 font-medium';
                                                        } else if (isWrong) {
                                                            optionClasses = 'bg-rose-50 border-rose-400 text-rose-900 font-medium';
                                                        } else {
                                                            optionClasses = 'bg-slate-50/50 border-slate-200 text-slate-500';
                                                        }
                                                    } else if (isChosen) {
                                                        optionClasses = 'bg-indigo-50 border-indigo-400 text-indigo-950 font-semibold shadow-2xs';
                                                    }

                                                    return (
                                                        <label
                                                            key={optIdx}
                                                            onClick={() => handleSelect(q.id, optIdx)}
                                                            className={`flex items-center gap-3 px-3.5 py-2.5 rounded-lg border text-xs transition cursor-pointer ${optionClasses} ${result ? 'cursor-default' : ''}`}
                                                        >
                                                            <div className={`w-4 h-4 rounded-full border flex items-center justify-center shrink-0 ${
                                                                isChosen || isRight
                                                                    ? isRight
                                                                        ? 'border-emerald-600 bg-emerald-600 text-white'
                                                                        : isWrong
                                                                          ? 'border-rose-600 bg-rose-600 text-white'
                                                                          : 'border-indigo-600 bg-indigo-600 text-white'
                                                                    : 'border-slate-300 bg-white'
                                                            }`}>
                                                                {(isChosen || isRight) && (
                                                                    <div className="w-1.5 h-1.5 rounded-full bg-white" />
                                                                )}
                                                            </div>
                                                            <span className="flex-1 leading-relaxed">{opt}</span>
                                                        </label>
                                                    );
                                                })}
                                            </div>

                                            {/* Explanation on review */}
                                            {result && breakdownItem && breakdownItem.explanation && (
                                                <div className={`mt-3 p-3 rounded-lg border-l-4 text-xs ${
                                                    breakdownItem.is_correct
                                                        ? 'bg-emerald-50/60 border-emerald-500 text-emerald-950'
                                                        : 'bg-amber-50/60 border-amber-500 text-amber-950'
                                                }`}>
                                                    <strong className="font-semibold">Explanation: </strong>
                                                    {breakdownItem.explanation}
                                                </div>
                                            )}
                                        </div>
                                    );
                                })}
                            </div>
                        </>
                    )}
                </div>

                {/* Modal Footer */}
                <div className="px-6 py-4 border-t border-slate-100 flex items-center justify-between shrink-0 bg-slate-50/50">
                    <button
                        type="button"
                        onClick={onClose}
                        className="px-4 py-2 text-xs font-semibold text-slate-700 bg-white hover:bg-slate-50 border border-slate-300 rounded-lg transition shadow-2xs cursor-pointer"
                    >
                        {result ? 'Close' : 'Cancel'}
                    </button>

                    {!result && (
                        <button
                            type="button"
                            onClick={handleSubmit}
                            disabled={!isComplete || submitting}
                            className="px-4 py-2 text-xs font-semibold text-white bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 rounded-lg transition shadow-2xs cursor-pointer"
                        >
                            {submitting ? 'Grading Assessment...' : `Submit Answers (${answeredCount}/${totalQuestions})`}
                        </button>
                    )}
                </div>
            </div>
        </div>
    );
}

