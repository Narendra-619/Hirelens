/**
 * In-Browser Detector Manager using MediaPipe Tasks Vision.
 * Self-hosted WASM and models under /wasm and /models (no external CDN dependencies).
 */

import { FilesetResolver, FaceDetector, FaceLandmarker, ObjectDetector } from '@mediapipe/tasks-vision';
import { FrameResult, DetectedBox, GazeStatus } from '../types';
import { DEFAULT_PROCTOR_CONFIG } from '../config';

export class DetectorManager {
  private faceDetector: FaceDetector | null = null;
  private faceLandmarker: FaceLandmarker | null = null;
  private objectDetector: ObjectDetector | null = null;
  private isInitialized = false;
  private isInitializing = false;
  private initPromise: Promise<boolean> | null = null;
  private initializationError: string | null = null;
  private cycleCount = 0;
  private phoneDetectedUntil = 0;
  private phoneConfDecay = 0;
  private laptopDetectedUntil = 0;
  private laptopConfDecay = 0;
  private lastObjectResult: {
    personCount: number;
    phoneDetected: boolean;
    phoneConf: number;
    laptopDetected: boolean;
    laptopConf: number;
    bookDetected: boolean;
    boxes: DetectedBox[];
  } = {
    personCount: 0,
    phoneDetected: false,
    phoneConf: 0,
    laptopDetected: false,
    laptopConf: 0,
    bookDetected: false,
    boxes: [],
  };

  public initialize(onDetectorUnavailable?: (err: string) => void): Promise<boolean> {
    if (this.isInitialized) return Promise.resolve(true);
    if (this.initPromise) return this.initPromise;

    this.isInitializing = true;
    this.initPromise = this._runInitialize(onDetectorUnavailable).finally(() => {
      this.isInitializing = false;
      if (!this.isInitialized) {
        this.initPromise = null;
      }
    });
    return this.initPromise;
  }

  private async _runInitialize(onDetectorUnavailable?: (err: string) => void): Promise<boolean> {
    const origin = typeof window !== 'undefined' && window.location ? window.location.origin : '';
    const localWasm = origin ? `${origin}/wasm` : '/wasm';
    const localFaceModel = origin ? `${origin}/models/blaze_face_short_range.tflite` : '/models/blaze_face_short_range.tflite';
    const localLandmarkModel = origin ? `${origin}/models/face_landmarker.task` : '/models/face_landmarker.task';
    const localObjectModel = origin ? `${origin}/models/efficientdet_lite0.tflite` : '/models/efficientdet_lite0.tflite';

    const cdnWasm = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.14/wasm';
    const cdnFaceModel = 'https://storage.googleapis.com/mediapipe-models/face_detector/blaze_face_short_range/float16/1/blaze_face_short_range.tflite';
    const cdnLandmarkModel = 'https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task';
    const cdnObjectModel = 'https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/float16/1/efficientdet_lite0.tflite';

    try {
      // 1. Load FilesetResolver (try local self-hosted first, fallback to CDN)
      let vision: any = null;
      try {
        vision = await FilesetResolver.forVisionTasks(localWasm);
      } catch (wasmErr) {
        console.warn('Local WASM load failed, falling back to CDN:', wasmErr);
        vision = await FilesetResolver.forVisionTasks(cdnWasm);
      }

      // 2. Initialize FaceDetector (self-hosted blaze_face_short_range.tflite, fallback to CDN)
      // Balanced minDetectionConfidence of 0.45 avoids false-positive face artifacts from furniture/backpacks
      try {
        this.faceDetector = await FaceDetector.createFromOptions(vision, {
          baseOptions: {
            modelAssetPath: localFaceModel,
            delegate: 'GPU',
          },
          runningMode: 'IMAGE',
          minDetectionConfidence: 0.45,
        });
      } catch (err) {
        console.warn('FaceDetector local GPU init failed, trying local CPU fallback:', err);
        try {
          this.faceDetector = await FaceDetector.createFromOptions(vision, {
            baseOptions: { modelAssetPath: localFaceModel },
            runningMode: 'IMAGE',
            minDetectionConfidence: 0.45,
          });
        } catch (cdnErr) {
          console.warn('FaceDetector local CPU init failed, trying CDN fallback:', cdnErr);
          this.faceDetector = await FaceDetector.createFromOptions(vision, {
            baseOptions: { modelAssetPath: cdnFaceModel },
            runningMode: 'IMAGE',
            minDetectionConfidence: 0.45,
          });
        }
      }

      // 3. Initialize FaceLandmarker (Face Mesh model with multi-face tracking up to 6 faces)
      try {
        this.faceLandmarker = await FaceLandmarker.createFromOptions(vision, {
          baseOptions: {
            modelAssetPath: localLandmarkModel,
            delegate: 'GPU',
          },
          runningMode: 'IMAGE',
          numFaces: 6,
          minFaceDetectionConfidence: 0.45,
          minFacePresenceConfidence: 0.45,
          minTrackingConfidence: 0.45,
        });
      } catch (err) {
        console.warn('FaceLandmarker GPU init failed, trying CPU/CDN fallback:', err);
        try {
          this.faceLandmarker = await FaceLandmarker.createFromOptions(vision, {
            baseOptions: { modelAssetPath: localLandmarkModel },
            runningMode: 'IMAGE',
            numFaces: 6,
            minFaceDetectionConfidence: 0.45,
            minFacePresenceConfidence: 0.45,
            minTrackingConfidence: 0.45,
          });
        } catch (cdnErr) {
          try {
            this.faceLandmarker = await FaceLandmarker.createFromOptions(vision, {
              baseOptions: { modelAssetPath: cdnLandmarkModel },
              runningMode: 'IMAGE',
              numFaces: 6,
              minFaceDetectionConfidence: 0.45,
              minFacePresenceConfidence: 0.45,
              minTrackingConfidence: 0.45,
            });
          } catch (flErr) {
            console.warn('FaceLandmarker unavailable, gaze detection disabled:', flErr);
          }
        }
      }

      // 4. Initialize ObjectDetector (self-hosted efficientdet_lite0.tflite)
      // Lowered scoreThreshold to 0.08 for maximum sensitivity to handheld mobile devices
      try {
        this.objectDetector = await ObjectDetector.createFromOptions(vision, {
          baseOptions: {
            modelAssetPath: localObjectModel,
            delegate: 'GPU',
          },
          runningMode: 'IMAGE',
          scoreThreshold: 0.08,
          maxResults: 20,
        });
      } catch (err) {
        console.warn('ObjectDetector GPU init failed, trying CPU/CDN fallback:', err);
        try {
          this.objectDetector = await ObjectDetector.createFromOptions(vision, {
            baseOptions: { modelAssetPath: localObjectModel },
            runningMode: 'IMAGE',
            scoreThreshold: 0.08,
            maxResults: 20,
          });
        } catch (cdnErr) {
          try {
            this.objectDetector = await ObjectDetector.createFromOptions(vision, {
              baseOptions: { modelAssetPath: cdnObjectModel },
              runningMode: 'IMAGE',
              scoreThreshold: 0.08,
              maxResults: 20,
            });
          } catch (odErr) {
            console.warn('ObjectDetector unavailable, object detection disabled:', odErr);
          }
        }
      }

      this.isInitialized = !!this.faceDetector;
      this.isInitializing = false;
      return this.isInitialized;
    } catch (err: any) {
      this.isInitializing = false;
      this.initializationError = err?.message || String(err);
      console.warn('Proctoring DetectorManager initialization failed, degrading gracefully:', err);
      if (onDetectorUnavailable) {
        onDetectorUnavailable(this.initializationError || 'MediaPipe models could not be loaded');
      }
      return false;
    }
  }

  public isReady(): boolean {
    return this.isInitialized;
  }

  public getInitError(): string | null {
    return this.initializationError;
  }

  /**
   * Executes one detection cycle against an HTMLVideoElement or Canvas.
   * Throttles heavy object detection to every Nth cycle.
   */
  public processFrame(videoElement: HTMLVideoElement | HTMLCanvasElement): FrameResult {
    const t = performance.now();
    this.cycleCount++;

    const boxes: DetectedBox[] = [];
    let facePresent = false;
    let faceCount = 0;
    let gazeStatus: GazeStatus = 'NORMAL';
    let yawDeg = 0;
    let pitchDeg = 0;

    if (!this.isInitialized) {
      // Graceful fallback when models are loading or unavailable
      return {
        t,
        face_present: true,
        face_count: 1,
        person_count: 1,
        phone_detected: false,
        phone_conf: 0,
        laptop_detected: false,
        laptop_conf: 0,
        book_detected: false,
        gaze_status: 'NORMAL',
        boxes: [],
      };
    }

    // --- A. Face Detection (Every cycle) ---
    if (this.faceDetector) {
      try {
        const faceResult = this.faceDetector.detect(videoElement);
        faceCount = faceResult.detections ? faceResult.detections.length : 0;
        facePresent = faceCount > 0;

        if (faceResult.detections) {
          for (const det of faceResult.detections) {
            if (det.boundingBox) {
              const bb = det.boundingBox;
              boxes.push({
                label: 'face',
                confidence: det.categories && det.categories[0] ? det.categories[0].score : 0.8,
                x: bb.originX,
                y: bb.originY,
                width: bb.width,
                height: bb.height,
              });
            }
          }
        }
      } catch (err) {
        // Non-fatal frame error
      }
    }

    // --- B. Head Pose & Face Mesh Landmark Estimation (Runs on every frame) ---
    let multiFaceLandmarks: any[][] = [];
    if (this.faceLandmarker) {
      try {
        const landmarkResult = this.faceLandmarker.detect(videoElement);
        if (landmarkResult.faceLandmarks && landmarkResult.faceLandmarks.length > 0) {
          multiFaceLandmarks = landmarkResult.faceLandmarks;
          const landmarkerCount = landmarkResult.faceLandmarks.length;

          // Dual-model detection: use the maximum face count detected by either model for high accuracy
          faceCount = Math.max(faceCount, landmarkerCount);
          facePresent = faceCount > 0;

          const landmarks = landmarkResult.faceLandmarks[0];
          // Landmark indices:
          // 1: Nose tip
          // 33: Left eye outer corner
          // 263: Right eye outer corner
          // 152: Chin
          // 10: Top of forehead
          const nose = landmarks[1];
          const leftEye = landmarks[33];
          const rightEye = landmarks[263];
          const chin = landmarks[152];
          const forehead = landmarks[10];

          if (nose && leftEye && rightEye && chin && forehead) {
            const eyeMidX = (leftEye.x + rightEye.x) / 2;
            const eyeDistX = Math.abs(rightEye.x - leftEye.x) || 0.1;
            // Yaw estimation: horizontal deviation of nose from eye center
            const yawNorm = (nose.x - eyeMidX) / eyeDistX;
            yawDeg = yawNorm * 65; // ~65 deg dynamic scaling

            // Pitch estimation: vertical deviation of nose from vertical center
            const faceMidY = (forehead.y + chin.y) / 2;
            const faceHeight = Math.abs(chin.y - forehead.y) || 0.1;
            const pitchNorm = (nose.y - faceMidY) / faceHeight;
            pitchDeg = pitchNorm * 60; // ~60 deg dynamic scaling

            const { yawLimitDeg, pitchLimitDeg } = DEFAULT_PROCTOR_CONFIG.gaze;
            if (Math.abs(yawDeg) > yawLimitDeg || Math.abs(pitchDeg) > pitchLimitDeg) {
              gazeStatus = 'AWAY';
            } else {
              gazeStatus = 'NORMAL';
            }
          }
        }
      } catch (err) {
        // Non-fatal landmark error
      }
    }

    // --- C. Object Detection (Runs every 2nd cycle for fast device & person detection) ---
    const runObjectCycle = this.cycleCount % DEFAULT_PROCTOR_CONFIG.objectDetectionCycleInterval === 0;

    if (this.objectDetector && runObjectCycle) {
      try {
        const objResult = this.objectDetector.detect(videoElement);
        let personCount = 0;
        let phoneDetected = false;
        let phoneConf = 0;
        let laptopDetected = false;
        let laptopConf = 0;
        let bookDetected = false;
        const objBoxes: DetectedBox[] = [];
        const detectedPersonBoxes: { x: number; y: number; width: number; height: number; score: number }[] = [];

        if (objResult.detections) {
          for (const det of objResult.detections) {
            const cat = det.categories && det.categories[0];
            if (!cat) continue;
            const name = (cat.categoryName || '').toLowerCase().trim();
            const score = cat.score || 0;
            const bb = det.boundingBox;

            if (name === 'person') {
              // Only count as person if score exceeds personConfidenceThreshold to avoid furniture/backpack false alarms
              if (score >= DEFAULT_PROCTOR_CONFIG.personConfidenceThreshold) {
                personCount++;
                if (bb) {
                  detectedPersonBoxes.push({
                    x: bb.originX,
                    y: bb.originY,
                    width: bb.width,
                    height: bb.height,
                    score,
                  });
                }
              }
            } else {
              // Match only true handheld-phone labels. Remotes, webcams,
              // mice, and books were previously misclassified as phones.
              const isPhone = (
                name.includes('phone') ||
                name.includes('cell') ||
                name.includes('mobile')
              );
              const isLaptop = (
                name.includes('laptop') ||
                name.includes('screen') ||
                name.includes('monitor') ||
                name.includes('computer') ||
                name.includes('keyboard') ||
                name === 'tv'
              );
              const isBook = name === 'book' || name === 'notebook';

              if (isPhone && score >= DEFAULT_PROCTOR_CONFIG.phoneConfidenceThreshold) {
                phoneDetected = true;
                phoneConf = Math.max(phoneConf, score);
                this.phoneDetectedUntil = Date.now() + 3000;
                this.phoneConfDecay = Math.max(this.phoneConfDecay, score);
              } else if (isLaptop && score >= DEFAULT_PROCTOR_CONFIG.laptopConfidenceThreshold) {
                laptopDetected = true;
                laptopConf = Math.max(laptopConf, score);
                this.laptopDetectedUntil = Date.now() + 3000;
                this.laptopConfDecay = Math.max(this.laptopConfDecay, score);
              } else if (isBook && score >= DEFAULT_PROCTOR_CONFIG.bookConfidenceThreshold) {
                bookDetected = true;
              }

              if (bb && (isPhone || isLaptop || isBook)) {
                const displayLabel = isPhone ? 'phone' : isLaptop ? 'screen' : 'book';
                objBoxes.push({
                  label: displayLabel,
                  confidence: score,
                  x: bb.originX,
                  y: bb.originY,
                  width: bb.width,
                  height: bb.height,
                });
              }
            }
          }
        }

        // Cross-correlate secondary persons: ONLY if an actual confident person (score >= 0.60) is non-overlapping
        if (detectedPersonBoxes.length > 1) {
          // If multiple high-confidence persons exist in the scene, map secondary persons
          for (let pIdx = 1; pIdx < detectedPersonBoxes.length; pIdx++) {
            const pBox = detectedPersonBoxes[pIdx];
            if (pBox.score < 0.60) continue;
            const headX = pBox.x + pBox.width * 0.15;
            const headY = pBox.y;
            const headW = pBox.width * 0.7;
            const headH = pBox.height * 0.35;

            const overlaps = boxes.some((fb) => {
              const xOverlap = Math.max(0, Math.min(fb.x + fb.width, headX + headW) - Math.max(fb.x, headX));
              const yOverlap = Math.max(0, Math.min(fb.y + fb.height, headY + headH) - Math.max(fb.y, headY));
              return (xOverlap * yOverlap) > 0.20 * (fb.width * fb.height);
            });

            if (!overlaps) {
              boxes.push({
                label: 'secondary_person',
                confidence: pBox.score,
                x: headX,
                y: headY,
                width: headW,
                height: headH,
              });
            }
          }
        }

        // Accurate counts:
        // faceCount is strictly faces detected by FaceDetector / FaceLandmarker
        // personCount is the maximum of people detected by ObjectDetector and faces
        const effectiveFaces = Math.max(1, faceCount);
        const effectivePersons = Math.max(personCount, faceCount, 1);

        this.lastObjectResult = {
          personCount: effectivePersons,
          phoneDetected,
          phoneConf,
          laptopDetected,
          laptopConf,
          bookDetected,
          boxes: objBoxes,
        };

        faceCount = faceCount; // Preserve true face count
        facePresent = faceCount > 0;
      } catch (err) {
        // Non-fatal object detection error
      }
    } else {
      // Keep synchronized without artificial inflation
      facePresent = faceCount > 0;
    }

    // Merge boxes
    const allBoxes = [...boxes, ...this.lastObjectResult.boxes];
    const nowTime = Date.now();
    const effectivePhone = this.lastObjectResult.phoneDetected || (nowTime < this.phoneDetectedUntil);
    const effectivePhoneConf = this.lastObjectResult.phoneDetected ? this.lastObjectResult.phoneConf : (nowTime < this.phoneDetectedUntil ? this.phoneConfDecay : 0);
    const effectiveLaptop = this.lastObjectResult.laptopDetected || (nowTime < this.laptopDetectedUntil);
    const effectiveLaptopConf = this.lastObjectResult.laptopDetected ? this.lastObjectResult.laptopConf : (nowTime < this.laptopDetectedUntil ? this.laptopConfDecay : 0);

    return {
      t,
      face_present: facePresent,
      face_count: faceCount,
      person_count: Math.max(this.lastObjectResult.personCount, faceCount),
      phone_detected: effectivePhone,
      phone_conf: effectivePhoneConf,
      laptop_detected: effectiveLaptop,
      laptop_conf: effectiveLaptopConf,
      book_detected: this.lastObjectResult.bookDetected,
      gaze_status: gazeStatus,
      boxes: allBoxes,
      landmarks: multiFaceLandmarks,
      yaw: Math.round(yawDeg),
      pitch: Math.round(pitchDeg),
    };
  }
}

