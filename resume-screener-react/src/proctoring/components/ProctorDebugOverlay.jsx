import React from 'react';

export function ProctorDebugOverlay({ debugInfo, simulateEvent, canvasRef }) {
  if (!debugInfo) return null;

  return (
    <div className="relative w-full h-full overflow-hidden">
      {/* Canvas bounding box overlay */}
      <canvas
        ref={canvasRef}
        className="absolute inset-0 w-full h-full pointer-events-none scale-x-[-1] z-10"
      />

      {/* Debug HUD telemetry panel */}
      <div className="absolute top-2.5 right-2.5 bg-slate-900/90 border border-sky-500/40 rounded-lg p-3 text-slate-200 font-mono text-2xs z-20 max-w-[280px] shadow-2xl backdrop-blur-md">
        <div className="flex justify-between border-b border-white/10 pb-1 mb-1.5">
          <span className="text-sky-400 font-bold">INTEGRITY TELEMETRY</span>
          <span className={debugInfo.detectorReady ? 'text-emerald-400 font-semibold' : 'text-rose-400 font-semibold'}>
            {debugInfo.detectorReady ? '● READY' : '○ INIT'}
          </span>
        </div>

        <div className="space-y-0.5">
          <div>Faces: {debugInfo.faceCount} | Persons: {debugInfo.personCount}</div>
          <div>Gaze: <span className={debugInfo.gaze === 'AWAY' ? 'text-amber-400 font-semibold' : 'text-emerald-400 font-semibold'}>{debugInfo.gaze}</span> (yaw: {debugInfo.yaw}°, pitch: {debugInfo.pitch}°)</div>
          <div>Phone: <span className={debugInfo.phoneDetected ? 'text-rose-400 font-bold' : 'text-slate-400'}>{debugInfo.phoneDetected ? 'DETECTED' : 'None'}</span></div>
          <div>Buffered Events: {debugInfo.bufferedEventsCount}</div>
        </div>

        <div className="mt-2 border-t border-white/10 pt-1.5">
          <div className="text-slate-400 text-3xs mb-1 font-bold">TEMPORAL RULES:</div>
          {Object.entries(debugInfo.ruleStates || {}).map(([rule, data]) => (
            <div key={rule} className="flex justify-between my-0.5">
              <span>{rule}:</span>
              <span
                className={`text-2xs ${
                  data.state === 'ACTIVE'
                    ? 'text-rose-400 font-bold'
                    : data.state === 'PENDING'
                      ? 'text-amber-400 font-semibold'
                      : 'text-slate-400'
                }`}
              >
                {data.state} {data.elapsedSec > 0 ? `(${data.elapsedSec}s)` : ''}
              </span>
            </div>
          ))}
        </div>

        {/* Developer simulation buttons */}
        <div className="mt-2.5 border-t border-white/10 pt-1.5">
          <div className="text-slate-400 text-3xs mb-1 font-bold">SIMULATE TRIGGER:</div>
          <div className="flex flex-wrap gap-1">
            {['TAB_SWITCH', 'FULLSCREEN_EXIT', 'PHONE_DETECTED', 'FACE_MISSING'].map((type) => (
              <button
                key={type}
                type="button"
                onClick={() => simulateEvent(type)}
                className="bg-sky-500/15 hover:bg-sky-500/25 border border-sky-500/30 text-sky-400 px-1.5 py-0.5 rounded cursor-pointer text-3xs transition"
              >
                {type}
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

export default ProctorDebugOverlay;
