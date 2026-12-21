import React from 'react';

export const CANDIDATE_PROCTORING_CONSENT_TEXT =
  'I consent to the recording and automated analysis of my audio and webcam frames during this assessment. ' +
  'I understand that webcam frames are analyzed directly within my browser for fairness, and that event logs along with ' +
  'screenshots of flagged moments will be captured and securely stored solely for the hiring team’s review. ' +
  'All recorded media and telemetry are subject to a 90-day retention policy after which they are permanently deleted.';

export function CandidateProctorIndicator({
  className = '',
  degraded = false,
  degradedReason = '',
}) {
  if (degraded) {
    return (
      <div
        role="status"
        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-amber-50 border border-amber-200 text-2xs font-semibold text-amber-800 ${className}`}
        title={
          degradedReason ||
          'Proctoring telemetry upload was temporarily interrupted; monitoring continues and will retry automatically.'
        }
      >
        <span className="w-1.5 h-1.5 rounded-full bg-amber-500 inline-block animate-pulse" />
        <span>Monitoring interrupted — retrying</span>
      </div>
    );
  }

  return (
    <div
      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-emerald-50 border border-emerald-200 text-2xs font-semibold text-emerald-800 ${className}`}
      title="This session is monitored in your browser for assessment fairness and integrity"
    >
      <span className="w-1.5 h-1.5 rounded-full bg-emerald-600 inline-block animate-pulse" />
      <span>Session is being monitored</span>
    </div>
  );
}

export default CandidateProctorIndicator;

