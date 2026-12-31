import * as THREE from 'three';
import { EffectComposer } from 'three/examples/jsm/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/examples/jsm/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/examples/jsm/postprocessing/UnrealBloomPass.js';
import { ShaderPass } from 'three/examples/jsm/postprocessing/ShaderPass.js';
import { IdleChoreographyDirector } from './idleDirector.js';
import { ExpressionDirector } from './expressionDirector.js';

export const MOOD_PRESETS = {
  calm: {
    label: '冷静',
    tint: new THREE.Color(0x4fd5ff),
    tintMix: 0.0,
    rimGlow: 0.0,
    breathRate: 1.0,
    breathDepth: 1.0,
    particleSpeed: 1.0,
    heartbeat: 0.0,
    chordShift: 0,
    coreBoost: 0.0,
    bloomBoost: 0.0,
  },
  gentle: {
    label: '温柔',
    tint: new THREE.Color(0x6cffd8),
    tintMix: 0.34,
    rimGlow: 0.28,
    breathRate: 0.78,
    breathDepth: 1.38,
    particleSpeed: 1.45,
    heartbeat: 0.0,
    chordShift: 2,
    coreBoost: 0.16,
    bloomBoost: 0.10,
  },
  shy: {
    label: '害羞',
    tint: new THREE.Color(0xff9ec4),
    tintMix: 0.30,
    rimGlow: 0.44,
    breathRate: 1.18,
    breathDepth: 1.25,
    particleSpeed: 1.25,
    heartbeat: 1.0,
    chordShift: 3,
    coreBoost: 0.22,
    bloomBoost: 0.12,
  },
  serious: {
    label: '严肃',
    tint: new THREE.Color(0x3b82ff),
    tintMix: 0.40,
    rimGlow: 0.14,
    breathRate: 0.72,
    breathDepth: 0.72,
    particleSpeed: 0.65,
    heartbeat: 0.0,
    chordShift: -2,
    coreBoost: 0.12,
    bloomBoost: -0.04,
  },
  playful: {
    label: '傲娇',
    tint: new THREE.Color(0x93f0ff),
    tintMix: 0.26,
    rimGlow: 0.34,
    breathRate: 1.2,
    breathDepth: 1.32,
    particleSpeed: 1.85,
    heartbeat: 0.35,
    chordShift: 2,
    coreBoost: 0.24,
    bloomBoost: 0.08,
  },
  alert: {
    label: '警戒',
    tint: new THREE.Color(0xff5442),
    tintMix: 0.56,
    rimGlow: 0.52,
    breathRate: 1.48,
    breathDepth: 1.42,
    particleSpeed: 2.35,
    heartbeat: 0.85,
    chordShift: -3,
    coreBoost: 0.52,
    bloomBoost: 0.16,
  },
};

export const HOLOGRAM_THEMES = {
  viki: {
    label: 'V.I.K.I. 冰蓝',
    baseColor: new THREE.Color(0x0c3d59),
    midColor: new THREE.Color(0x4fd5ff),
    highlightColor: new THREE.Color(0xeaf9ff),
    coreColor: new THREE.Color(0x63e2ff),
    rimColor: new THREE.Color(0x9beeff),
  },
  aion: {
    label: 'Aion 赛博冷翡翠',
    baseColor: new THREE.Color(0x0a3b38),
    midColor: new THREE.Color(0x36e6c5),
    highlightColor: new THREE.Color(0xeafffa),
    coreColor: new THREE.Color(0x48ffc4),
    rimColor: new THREE.Color(0x9dffe8),
  },
  quantum: {
    label: '量子银白',
    baseColor: new THREE.Color(0x232a45),
    midColor: new THREE.Color(0xa6b9ff),
    highlightColor: new THREE.Color(0xf6f8ff),
    coreColor: new THREE.Color(0xb8c8ff),
    rimColor: new THREE.Color(0xdbe3ff),
  },
  crimson: {
    label: '红核警戒',
    baseColor: new THREE.Color(0x471014),
    midColor: new THREE.Color(0xff4a3d),
    highlightColor: new THREE.Color(0xffe7dc),
    coreColor: new THREE.Color(0xff5e3a),
    rimColor: new THREE.Color(0xff9b7d),
  },
};

const MATRIX_VERTEX_SHADER = /* glsl */ `
  attribute vec2 aGridUv;
  attribute vec3 aSeed;

  uniform sampler2D uPortraitTex;
  uniform sampler2D uDepthTex;
  uniform float uTime;
  uniform float uReliefDepth;
  uniform float uJawOpen;
  uniform float uMouthWide;
  uniform float uMouthRound;
  uniform float uMouthPress;
  uniform float uSpeechEnergy;
  uniform float uSpeechWave;
  uniform float uAccentPulse;
  uniform float uBlink;
  uniform float uBreath;
  uniform float uScanProgress;
  uniform float uLoopScanY;
  uniform float uLoopScanDir;
  uniform float uLoopScanStrength;
  uniform float uGlitchAmt;
  uniform float uGlitchBandY;
  uniform float uDisperse;
  uniform vec2 uMatrixSize;
  uniform vec2 uGridSize;
  uniform float uAspect;
  uniform float uMouthAmp;
  uniform float uShardScale;
  uniform vec4 uFaceMetrics;
  uniform vec2 uLeftEyeUv;
  uniform vec2 uRightEyeUv;
  uniform vec2 uMouthUv;
  uniform vec2 uEyeMidUv;
  uniform vec2 uGazeShift;
  uniform float uBrowLift;
  uniform float uBrowAsym;
  uniform float uEyeSquint;
  uniform float uUpperLid;
  uniform float uMouthSmile;
  uniform float uMouthSmirk;
  uniform float uCheekBlush;
  uniform float uBreathDepth;
  uniform float uMoodRimGlow;
  uniform float uHeartbeatPulse;
  uniform float uListening;
  uniform vec2 uRippleUv;
  uniform float uRippleTime;
  uniform float uRippleKind;
  uniform float uThinking;
  uniform float uEntranceMode;
  uniform float uEntranceProgress;

  varying float vLuma;
  varying float vEdge;
  varying float vMask;
  varying float vSpec;
  varying float vFresnel;
  varying float vSpeechGlow;
  varying float vScanGlow;
  varying float vLoopScan;
  varying float vLoopLaser;
  varying float vMouthDim;
  varying float vLipHighlight;
  varying float vBlinkDim;
  varying float vDisperse;
  varying float vDepth;
  varying float vEyeGlint;
  varying float vCheekGlow;
  varying vec2 vFaceUv;
  varying vec4 vFxData;

  void main() {
    vec4 pBase = texture2D(uPortraitTex, aGridUv);
    vec4 dBase = texture2D(uDepthTex, aGridUv);

    float eyeMask = dBase.g;
    float jawWeight = dBase.b;
    float headMask = dBase.a;

    // Orthogonal head-roll-aligned local facial frame (zero geometric stretch)
    float fIod = max(0.05, uFaceMetrics.x);
    float mCos = uFaceMetrics.y;
    float mSin = uFaceMetrics.z;
    float worldIod = fIod * uMatrixSize.y;
    vec2 uvHeadRight = vec2(mCos / max(0.25, uAspect), mSin) * fIod;
    vec2 uvHeadDown = vec2(-mSin / max(0.25, uAspect), mCos) * fIod;
    vec2 worldRight = vec2(mCos, -mSin);
    vec2 worldDown = vec2(-mSin, -mCos);

    vec2 md = vec2((aGridUv.x - uMouthUv.x) * uAspect, aGridUv.y - uMouthUv.y);
    float mx = (md.x * mCos + md.y * mSin) / fIod;
    float my = (-md.x * mSin + md.y * mCos) / fIod;

    vec2 led = vec2((aGridUv.x - uLeftEyeUv.x) * uAspect, aGridUv.y - uLeftEyeUv.y);
    float lx = (led.x * mCos + led.y * mSin) / fIod;
    float ly = (-led.x * mSin + led.y * mCos) / fIod;

    vec2 red = vec2((aGridUv.x - uRightEyeUv.x) * uAspect, aGridUv.y - uRightEyeUv.y);
    float rxEye = (red.x * mCos + red.y * mSin) / fIod;
    float ryEye = (-red.x * mSin + red.y * mCos) / fIod;

    float lidClose = clamp(uBlink + max(0.0, uUpperLid) * (1.0 - uBlink), 0.0, 1.0);
    float lidOpenLift = max(0.0, -uUpperLid) * (1.0 - uBlink);

    // Pure light-field UV expression projection across the 3D crystal matrix (rows stay laser-straight)
    vec2 visualShift = vec2(0.0);

    // 1. Saccadic iris gaze shift strictly inside eye aperture
    float irisMaskL = exp(-pow(lx / 0.13, 2.0) - pow(ly / 0.088, 2.0));
    float irisMaskR = exp(-pow(rxEye / 0.13, 2.0) - pow(ryEye / 0.088, 2.0));
    float irisMask = clamp(max(irisMaskL, irisMaskR) * (1.0 - lidClose * 0.92), 0.0, 1.0);
    visualShift += (uvHeadRight * uGazeShift.x * 0.028 - uvHeadDown * uGazeShift.y * 0.022) * irisMask;

    // 2. Eyebrow arch & glabella furrow
    float browLMask = exp(-pow(lx / 0.28, 2.0) - pow((ly + 0.21) / 0.11, 2.0));
    float browRMask = exp(-pow(rxEye / 0.28, 2.0) - pow((ryEye + 0.21) / 0.11, 2.0));
    float browLAmt = clamp(uBrowLift - uBrowAsym * 0.65, -1.0, 1.0);
    float browRAmt = clamp(uBrowLift + uBrowAsym * 0.85, -1.0, 1.0);
    visualShift -= uvHeadDown * ((browLMask * browLAmt + browRMask * browRAmt) * 0.024);
    float furrowL = max(0.0, -browLAmt) * exp(-pow((lx - 0.14) / 0.16, 2.0) - pow((ly + 0.20) / 0.10, 2.0));
    float furrowR = max(0.0, -browRAmt) * exp(-pow((rxEye + 0.14) / 0.16, 2.0) - pow((ryEye + 0.20) / 0.10, 2.0));
    visualShift += uvHeadRight * ((furrowL - furrowR) * 0.010);

    // 3. Upper eyelid & Duchenne smiling lower eyelid
    float upperLidEnv = clamp(
      smoothstep(0.05, -0.05, ly) * exp(-pow(lx / 0.27, 2.0) - pow((ly + 0.02) / 0.12, 2.0))
      + smoothstep(0.05, -0.05, ryEye) * exp(-pow(rxEye / 0.27, 2.0) - pow((ryEye + 0.02) / 0.12, 2.0)),
      0.0,
      1.0
    );
    float lowerLidEnv = clamp(
      smoothstep(-0.01, 0.08, ly) * exp(-pow(lx / 0.25, 2.0) - pow((ly - 0.085) / 0.075, 2.0))
      + smoothstep(-0.01, 0.08, ryEye) * exp(-pow(rxEye / 0.25, 2.0) - pow((ryEye - 0.085) / 0.075, 2.0)),
      0.0,
      1.0
    );
    float squint = uEyeSquint * (1.0 - uBlink * 0.7);
    visualShift += uvHeadDown * (upperLidEnv * (lidClose * 0.036 - lidOpenLift * 0.012) - lowerLidEnv * squint * 0.018);

    // 4. Smile / tsundere smirk & 5-viseme lip parting
    float openAmt = clamp(uJawOpen * uMouthAmp, 0.0, 1.20);
    float effOpen = max(0.0, openAmt * (1.0 - uMouthPress * 0.88));

    float cornerFactor = exp(-pow((abs(mx) - 0.27) / 0.17, 2.0) - pow((my - 0.01) / 0.11, 2.0));
    float cornerSide = clamp(mx / 0.26, -1.0, 1.0);
    float smileLift = uMouthSmile + uMouthSmirk * cornerSide;
    visualShift -= uvHeadDown * (cornerFactor * smileLift * 0.022);
    visualShift += uvHeadRight * (cornerSide * cornerFactor * max(0.0, smileLift) * 0.010);

    float upperLipMask = smoothstep(0.03, -0.05, my) * exp(-pow(mx / 0.25, 2.0) - pow((my + 0.038) / 0.055, 2.0));
    float lowerLipMask = smoothstep(-0.02, 0.06, my) * exp(-pow(mx / 0.24, 2.0) - pow((my - 0.045) / 0.058, 2.0));
    visualShift += uvHeadDown * ((lowerLipMask * 0.022 - upperLipMask * 0.018) * effOpen + (upperLipMask - lowerLipMask) * uMouthPress * 0.010);

    float cornerStretch = clamp(mx / 0.32, -1.0, 1.0) * exp(-pow(mx / 0.40, 2.0) - pow(my / 0.13, 2.0));
    float netWide = uMouthWide * 0.22 - uMouthRound * 0.28;
    visualShift += uvHeadRight * (cornerStretch * netWide * 0.024);

    vec2 sampleUv = clamp(aGridUv - visualShift * pBase.b, vec2(0.002), vec2(0.998));
    vec4 pSample = texture2D(uPortraitTex, sampleUv);
    float depth = texture2D(uDepthTex, sampleUv).r;

    float luma = pSample.r;
    float edge = pSample.g;
    float fgMask = pBase.b;

    // Preserve full uploaded figure/cutout; keep subtle ambient outer matrix glass
    float outerKeep = step(0.92, aSeed.x);
    float fgActive = fgMask;
    float visibility = max(fgActive, outerKeep * 0.10);

    // Dynamic base position from uMatrixSize & uGridSize (laser-straight crystal rows)
    float rowIdx = floor(aGridUv.y * uGridSize.y);
    float stagger = mod(rowIdx, 2.0) * (uMatrixSize.x / max(1.0, uGridSize.x)) * 0.35;
    vec3 basePos = vec3(
      (aGridUv.x - 0.5) * uMatrixSize.x + stagger,
      (0.5 - aGridUv.y) * uMatrixSize.y,
      0.0
    );

    // Volumetric Z displacement
    float bgZ = (aSeed.y - 0.5) * 0.85;
    float zRelief = mix(bgZ, (depth - 0.35) * uReliefDepth, fgActive);
    zRelief += (aSeed.z - 0.5) * 0.040;

    // Torso-weighted volumetric breathing (keeps head calm)
    float torsoMask = fgActive * (1.0 - headMask * 0.75);
    float radialDist = length((aGridUv - vec2(0.5, 0.50)) * vec2(uAspect, 1.0));
    float breathWave = uBreath * cos(clamp(radialDist * 1.85, 0.0, 2.2)) * uBreathDepth;
    basePos.y += uBreath * 0.015 * uBreathDepth * (0.20 + 0.80 * torsoMask);
    zRelief += breathWave * 0.038 * (0.28 * fgActive + 0.72 * torsoMask)
      + uHeartbeatPulse * 0.022 * (1.0 - smoothstep(0.0, 0.65, radialDist)) * fgActive;

    // 5-viseme tapered oral aperture & compact 3D jaw kinematics (zero chin elongation)
    float rx = 0.25 * (1.0 + uMouthWide * 0.20 - uMouthRound * 0.30 + uMouthSmile * 0.07);
    float xNorm = clamp(mx / max(0.08, rx), -1.0, 1.0);
    float cornerTaper = pow(max(0.0001, 1.0 - xNorm * xNorm), 0.65);
    float ry = (0.009 + effOpen * (0.056 + uMouthRound * 0.015)) * (0.32 + 0.68 * cornerTaper);
    float myCenter = effOpen * 0.018 - cornerFactor * smileLift * 0.012;
    float cavDist = length(vec2(mx / max(0.05, rx), (my - myCenter) / max(0.011, ry)));
    float dynMouthCav = (1.0 - smoothstep(0.42, 1.08, cavDist)) * smoothstep(0.04, 0.16, effOpen);

    float lipBand = exp(-pow(mx / (rx * 1.15), 2.0) - pow((my - (myCenter + ry * 1.12)) / 0.052, 2.0));
    float pressHighlight = exp(-pow(mx / 0.22, 2.0) - pow(my / 0.028, 2.0)) * uMouthPress * 0.35;
    float lipRim = lipBand * smoothstep(0.05, 0.25, effOpen) + pressHighlight;

    // Compact 3D jaw hinge & rounded lip Z-pout
    basePos.xy += worldDown * (jawWeight * effOpen * worldIod * 0.030);
    zRelief -= jawWeight * effOpen * worldIod * 0.018;
    float lipRingMask = exp(-pow(mx / 0.26, 2.0) - pow((my - myCenter) / 0.095, 2.0));
    zRelief += uMouthRound * lipRingMask * worldIod * 0.024 * fgActive;
    zRelief -= dynMouthCav * worldIod * 0.062;

    // Pure 3D particle ocular catchlight & shy/pat cheek crystal blush
    vec2 catchOff = vec2(-0.030 + uGazeShift.x * 0.018, -0.026 - uGazeShift.y * 0.014);
    float eyeGlint = clamp(
      max(
        exp(-pow((lx - catchOff.x) / 0.036, 2.0) - pow((ly - catchOff.y) / 0.032, 2.0)),
        exp(-pow((rxEye - catchOff.x) / 0.036, 2.0) - pow((ryEye - catchOff.y) / 0.032, 2.0))
      ),
      0.0,
      1.0
    ) * (1.0 - lidClose * 0.92) * fgActive;

    float cheekGlow = clamp(
      max(
        exp(-pow((lx + 0.08) / 0.30, 2.0) - pow((ly - 0.34) / 0.20, 2.0)),
        exp(-pow((rxEye - 0.08) / 0.30, 2.0) - pow((ryEye - 0.34) / 0.20, 2.0))
      ),
      0.0,
      1.0
    ) * uCheekBlush * fgActive;

    // Mood aura + heartbeat rim luminescence + listening sonar shimmer
    float moodAura = (edge * 0.65 + (1.0 - smoothstep(0.0, 0.55, radialDist)) * 0.25) * (uMoodRimGlow + uHeartbeatPulse * 0.48) * fgActive;
    float listenShimmer = edge * (0.5 + 0.5 * sin(aGridUv.y * 16.0 + uTime * 3.8)) * uListening * 0.55 * fgActive;
    moodAura += listenShimmer;

    // Subtle eyelid blink crystal dip
    float upperLid = smoothstep(uEyeMidUv.y + 0.045, uEyeMidUv.y - 0.03, aGridUv.y);
    basePos.y -= eyeMask * lidClose * upperLid * 0.022;

    // Acoustic radial wave from mouth while speaking
    float distMouth = length((aGridUv - uMouthUv) * vec2(uAspect, 1.0));
    float ringWave = sin(distMouth * 26.0 - uSpeechWave * 4.2);
    float waveEnv = exp(-distMouth * 3.6) * uSpeechEnergy * fgActive;
    zRelief += ringWave * waveEnv * 0.030;

    // Touch ripple (poke / pat)
    float rippleGlow = 0.0;
    if (uRippleTime >= 0.0 && uRippleTime < 1.35) {
      float distR = length((aGridUv - uRippleUv) * vec2(uAspect, 1.0));
      float frontR = uRippleTime * (0.78 + uRippleKind * 0.28);
      float band = exp(-pow((distR - frontR) / 0.075, 2.0));
      float decay = (1.0 - smoothstep(0.15, 1.35, uRippleTime));
      float waveR = sin((distR - frontR) * 32.0) * band * decay * fgActive;
      zRelief += waveR * (0.072 - uRippleKind * 0.024);
      rippleGlow = band * decay * fgActive * (1.15 - uRippleKind * 0.25);
    }

    // Thinking contour data-sync shimmer along edges
    float thinkSparkle = 0.0;
    if (uThinking > 0.01) {
      thinkSparkle = edge * pow(max(0.0001, 0.5 + 0.5 * sin(aGridUv.y * 18.0 + uTime * 4.6 + aSeed.x * 6.28)), 3.0) * uThinking * fgActive;
    }

    // Diagnostic scan line sweep
    float scanLine = 1.0 - smoothstep(0.0, 0.09, abs(aGridUv.y - uScanProgress));
    float scanActive = step(0.0, uScanProgress) * step(uScanProgress, 1.05);
    float scanBoost = scanLine * scanActive;
    zRelief += scanBoost * 0.055;

    // Continuous ping-pong optical light scanner
    float scanDelta = aGridUv.y - uLoopScanY;
    float laserCore = exp(-(scanDelta * scanDelta) / 0.00032);
    float trailDist = uLoopScanDir >= 0.0 ? -scanDelta : scanDelta;
    float laserTrail = smoothstep(0.0, 0.012, trailDist) * exp(-max(0.0, trailDist) * 10.5) * abs(uLoopScanDir);
    float loopScanHit = (laserCore + laserTrail * 0.52) * uLoopScanStrength * fgActive;
    float loopLaserHit = laserCore * uLoopScanStrength * fgActive;
    zRelief += loopLaserHit * 0.030;

    // Brief holographic signal micro-glitch along a horizontal slice
    float glitchSlice = exp(-pow((aGridUv.y - uGlitchBandY) / 0.038, 2.0)) * uGlitchAmt;
    basePos.x += sin(aSeed.x * 42.0 + uTime * 32.0) * 0.052 * glitchSlice;

    // Entrance ceremonies (1 = bottom-to-top laser 3D print, 2 = matrix rain drop)
    float entranceGlow = 0.0;
    if (uEntranceProgress < 0.999) {
      if (uEntranceMode > 0.5 && uEntranceMode < 1.5) {
        float printY = 1.06 - uEntranceProgress * 1.16;
        float built = smoothstep(printY - 0.045, printY + 0.035, aGridUv.y);
        float front = exp(-pow((aGridUv.y - printY) / 0.034, 2.0));
        visibility *= built;
        zRelief += front * 0.14 * fgActive;
        entranceGlow = front * 1.45 * fgActive;
      } else if (uEntranceMode >= 1.5) {
        float colDelay = aSeed.x * 0.34 + (1.0 - aGridUv.y) * 0.16;
        float cp = smoothstep(0.0, 1.0, clamp((uEntranceProgress * 1.48 - colDelay) / 0.58, 0.0, 1.0));
        float drop = 1.0 - cp;
        basePos.y += drop * 1.85;
        zRelief += drop * (aSeed.y - 0.5) * 0.95;
        visibility *= smoothstep(0.02, 0.25, cp);
        entranceGlow = sin(cp * 3.14159265) * 1.25 * fgActive;
      }
    }

    vec3 assembledPos = vec3(basePos.x, basePos.y, basePos.z + zRelief);

    // Staggered vortex dispersion & coalesce animation
    float staggerDelay = aSeed.x * 0.28 + length(aGridUv - 0.5) * 0.18;
    float p = smoothstep(0.0, 1.0, clamp(uDisperse * 1.44 - staggerDelay, 0.0, 1.0));

    float theta = aSeed.x * 6.2831853 + uTime * (0.14 + aSeed.y * 0.22);
    float phi = (aSeed.y - 0.5) * 2.35;
    float radius = 1.25 + aSeed.z * 1.55;
    vec3 cloudPos = vec3(
      cos(theta) * cos(phi) * radius * 0.92,
      sin(phi) * radius * 0.78 + sin(uTime * 0.45 + aSeed.x * 6.28) * 0.12,
      sin(theta) * cos(phi) * radius * 0.85 - 0.22
    );

    vec3 centerPos = mix(assembledPos, cloudPos, p);
    float swirl = sin(p * 3.14159265);
    float swirlAngle = swirl * (0.95 + aSeed.y * 1.15);
    float cs = cos(swirlAngle);
    float ss = sin(swirlAngle);
    centerPos.xz = vec2(
      centerPos.x * cs - centerPos.z * ss,
      centerPos.x * ss + centerPos.z * cs
    );

    visibility = mix(visibility, 0.42 + 0.50 * aSeed.x, p * 0.75);

    // Subtle crystal facet micro-tilt + prosody shimmer + dispersed 3D tumbling
    float tiltPhase = uTime * 0.75 + aSeed.x * 12.56 + aSeed.y * 6.28;
    float tiltY = sin(tiltPhase) * (0.08 + 0.16 * (1.0 - fgActive)) + waveEnv * ringWave * 0.22 + waveEnv * uAccentPulse * 0.14;
    float tiltX = cos(tiltPhase * 0.8) * 0.06 + loopLaserHit * 0.16;
    tiltY += p * (uTime * (0.9 + aSeed.z * 1.4) + aSeed.x * 6.28);
    tiltX += p * (uTime * (0.7 + aSeed.y * 1.2));

    vec3 localPos = position;
    localPos.x *= clamp(uMatrixSize.x / 2.68, 0.55, 1.35);
    localPos.y *= clamp(uMatrixSize.y / 3.04, 0.85, 1.15);
    localPos.xy *= uShardScale;

    float shardScale = visibility * (0.65 + 0.45 * max(luma, edge));
    shardScale *= (1.0 - dynMouthCav * 0.22);
    shardScale *= (1.0 - eyeMask * lidClose * 0.36);
    float dispersedScale = 0.48 + 0.52 * aSeed.y;
    shardScale = mix(shardScale, dispersedScale, p * 0.72);
    localPos *= shardScale;

    float cy = cos(tiltY);
    float sy = sin(tiltY);
    float cx = cos(tiltX);
    float sx = sin(tiltX);

    vec3 rotPos = vec3(
      localPos.x * cy + localPos.z * sy,
      localPos.y,
      -localPos.x * sy + localPos.z * cy
    );
    rotPos = vec3(
      rotPos.x,
      rotPos.y * cx - rotPos.z * sx,
      rotPos.y * sx + rotPos.z * cx
    );

    vec3 worldOffset = rotPos + centerPos;
    vec4 mvPosition = modelViewMatrix * vec4(worldOffset, 1.0);
    gl_Position = projectionMatrix * mvPosition;

    vec3 rotNorm = vec3(
      normal.x * cy + normal.z * sy,
      normal.y,
      -normal.x * sy + normal.z * cy
    );
    rotNorm = normalize(rotNorm + vec3(0.0, 0.0, 0.0001));
    vec3 viewNorm = normalize(normalMatrix * rotNorm + vec3(0.0, 0.0, 0.0001));
    vec3 viewDir = normalize(-mvPosition.xyz + vec3(0.0, 0.0, 0.0001));
    vec3 lightDir = normalize(vec3(0.28, 0.72, 0.64));
    vec3 halfVec = normalize(lightDir + viewDir + vec3(0.0, 0.0, 0.0001));

    float ndoth = max(0.0, dot(viewNorm, halfVec));
    float spec = pow(max(0.0001, ndoth), 18.0);
    float ndotv = max(0.0, abs(dot(viewNorm, viewDir)));
    float fresnel = pow(max(0.0001, 1.0 - ndotv), 2.2);

    vLuma = luma;
    vEdge = edge;
    vMask = visibility;
    vSpec = spec;
    vFresnel = fresnel;
    vSpeechGlow = clamp(waveEnv * max(0.0, ringWave) * 0.75 + jawWeight * uSpeechEnergy * 0.16, 0.0, 1.0);
    vScanGlow = scanBoost + glitchSlice * 0.55 + swirl * 0.70;
    vLoopScan = loopScanHit;
    vLoopLaser = loopLaserHit;
    vMouthDim = clamp(dynMouthCav * 0.74, 0.0, 0.78);
    vLipHighlight = lipRim;
    vBlinkDim = clamp(eyeMask * lidClose * 0.74, 0.0, 0.84);
    vDisperse = p;
    vDepth = depth;
    vEyeGlint = eyeGlint;
    vCheekGlow = cheekGlow;
    vFaceUv = aGridUv;
    vFxData = vec4(moodAura, rippleGlow, entranceGlow, thinkSparkle);
  }
`;

const MATRIX_FRAGMENT_SHADER = /* glsl */ `
  uniform vec3 uBaseColor;
  uniform vec3 uMidColor;
  uniform vec3 uHighlightColor;
  uniform vec3 uRimColor;
  uniform vec3 uMoodTint;
  uniform float uMoodMix;
  uniform float uBrightness;
  uniform float uSpeechEnergy;

  varying float vLuma;
  varying float vEdge;
  varying float vMask;
  varying float vSpec;
  varying float vFresnel;
  varying float vSpeechGlow;
  varying float vScanGlow;
  varying float vLoopScan;
  varying float vLoopLaser;
  varying float vMouthDim;
  varying float vLipHighlight;
  varying float vBlinkDim;
  varying float vDisperse;
  varying float vDepth;
  varying float vEyeGlint;
  varying float vCheekGlow;
  varying vec2 vFaceUv;
  varying vec4 vFxData;

  void main() {
    if (vMask < 0.03) discard;

    // Shape luminance curve for crisp high-contrast 3D particle holographic relief
    float tone = pow(max(0.0001, vLuma), 1.14);
    tone = mix(tone, 0.35 + 0.45 * vSpec, vDisperse * 0.65);
    float edgeEtch = vEdge * 0.42;

    vec3 midCol = mix(uMidColor, uMoodTint, clamp(uMoodMix, 0.0, 0.85));
    vec3 rimCol = mix(uRimColor, uMoodTint * 1.18, clamp(uMoodMix * 0.75, 0.0, 0.85));

    vec3 col = mix(uBaseColor, midCol, smoothstep(0.05, 0.62, tone + edgeEtch * 0.40));
    col = mix(col, uHighlightColor, smoothstep(0.54, 0.94, tone + vSpec * 0.30 + edgeEtch * 0.32));

    // Rim & crystal specular glint + pure-particle ocular catchlight & cheek blush
    col += rimCol * (vFresnel * 0.30 + vSpec * 0.48);
    col += uHighlightColor * (edgeEtch * 0.28 + vEyeGlint * 0.62);
    col += mix(rimCol, vec3(1.0, 0.52, 0.68), 0.65) * (vCheekGlow * 0.32);

    // Speech wave & diagnostic scan highlights
    col += rimCol * (vSpeechGlow * 0.65 + vScanGlow * 1.1);
    col += uHighlightColor * (vLoopLaser * 0.95);
    col += rimCol * (vLoopScan * (0.45 + edgeEtch * 1.15));

    // Mood rim aura / heartbeat + touch ripple + entrance laser/rain + thinking contour pulse
    col += mix(rimCol, uMoodTint * 1.25, 0.65) * (vFxData.x * 0.72);
    col += uHighlightColor * (vFxData.y * 0.85 + vFxData.z * 0.95 + vFxData.w * 0.78);

    // Dim eyes on blink and mouth interior when open (with lower-lip rim catchlight)
    float apertureDim = (1.0 - vMouthDim) * (1.0 - vBlinkDim);
    col *= apertureDim;
    col += uHighlightColor * (vLipHighlight * 0.32);
    col += midCol * (vMouthDim * uSpeechEnergy * 0.08);

    // Subtle edge vignette across the glass curtain
    float edgeFadeX = smoothstep(0.0, 0.08, vFaceUv.x) * smoothstep(1.0, 0.92, vFaceUv.x);
    float edgeFadeY = smoothstep(0.0, 0.06, vFaceUv.y) * smoothstep(1.0, 0.94, vFaceUv.y);
    float frameFade = edgeFadeX * edgeFadeY;

    float intensity = (0.11 + tone * 0.92 + edgeEtch * 0.38 + vSpec * 0.30) * uBrightness;
    vec3 finalRgb = clamp(col * intensity * frameFade, vec3(0.0), vec3(2.45));
    float alpha = clamp(
      vMask * (0.14 + 0.68 * max(tone, edgeEtch) + vLoopLaser * 0.26) * frameFade * (1.0 - vMouthDim * 0.75),
      0.0,
      0.95
    );

    gl_FragColor = vec4(finalRgb, alpha);
  }
`;

const HOLO_POST_SHADER = {
  uniforms: {
    tDiffuse: { value: null },
    uTime: { value: 0 },
    uScanlineOpacity: { value: 0.12 },
    uSpeechEnergy: { value: 0 },
    uGlitch: { value: 0 },
  },
  vertexShader: /* glsl */ `
    varying vec2 vUv;
    void main() {
      vUv = uv;
      gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
    }
  `,
  fragmentShader: /* glsl */ `
    uniform sampler2D tDiffuse;
    uniform float uTime;
    uniform float uScanlineOpacity;
    uniform float uSpeechEnergy;
    uniform float uGlitch;
    varying vec2 vUv;

    void main() {
      vec2 centered = vUv - 0.5;
      float radial = dot(centered, centered);
      float fringe = (0.0009 + uSpeechEnergy * 0.0008) * radial + uGlitch * 0.0028;

      float r = texture2D(tDiffuse, vUv + vec2(fringe, 0.0)).r;
      float g = texture2D(tDiffuse, vUv).g;
      float b = texture2D(tDiffuse, vUv - vec2(fringe, 0.0)).b;
      vec3 col = vec3(r, g, b);

      // Ultra-fine holographic scanlines
      float scan = 0.5 + 0.5 * sin(vUv.y * 820.0 + uTime * 2.4);
      col *= 1.0 - uScanlineOpacity * (1.0 - scan) * 0.55;

      // Subtle dark vignette for theater depth
      float vig = 1.0 - smoothstep(0.28, 0.92, radial * 1.45);
      col *= mix(0.62, 1.0, vig);

      gl_FragColor = vec4(max(col, vec3(0.0)), 1.0);
    }
  `,
};

function createRadialGlowTexture() {
  const c = document.createElement('canvas');
  c.width = 256;
  c.height = 256;
  const ctx = c.getContext('2d');
  const grad = ctx.createRadialGradient(128, 128, 0, 128, 128, 128);
  grad.addColorStop(0.0, 'rgba(255, 255, 255, 1.0)');
  grad.addColorStop(0.22, 'rgba(185, 244, 255, 0.72)');
  grad.addColorStop(0.55, 'rgba(70, 195, 255, 0.22)');
  grad.addColorStop(1.0, 'rgba(0, 0, 0, 0.0)');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 256, 256);
  const tex = new THREE.CanvasTexture(c);
  tex.needsUpdate = true;
  return tex;
}

function createScanSheetTexture() {
  const c = document.createElement('canvas');
  c.width = 256;
  c.height = 128;
  const ctx = c.getContext('2d');
  const gradZ = ctx.createLinearGradient(0, 0, 0, 128);
  gradZ.addColorStop(0.0, 'rgba(180, 244, 255, 0.02)');
  gradZ.addColorStop(0.62, 'rgba(140, 232, 255, 0.16)');
  gradZ.addColorStop(0.92, 'rgba(235, 252, 255, 0.52)');
  gradZ.addColorStop(1.0, 'rgba(255, 255, 255, 0.0)');
  ctx.fillStyle = gradZ;
  ctx.fillRect(0, 0, 256, 128);

  // Feather left/right edges so the laser sheet blends naturally inside the cube
  ctx.globalCompositeOperation = 'destination-in';
  const gradX = ctx.createLinearGradient(0, 0, 256, 0);
  gradX.addColorStop(0.0, 'rgba(0, 0, 0, 0.0)');
  gradX.addColorStop(0.12, 'rgba(0, 0, 0, 1.0)');
  gradX.addColorStop(0.88, 'rgba(0, 0, 0, 1.0)');
  gradX.addColorStop(1.0, 'rgba(0, 0, 0, 0.0)');
  ctx.fillStyle = gradX;
  ctx.fillRect(0, 0, 256, 128);

  const tex = new THREE.CanvasTexture(c);
  tex.needsUpdate = true;
  return tex;
}

function createHolopadRingTexture() {
  const c = document.createElement('canvas');
  c.width = 512;
  c.height = 512;
  const ctx = c.getContext('2d');
  const cx = 256;
  const cy = 256;

  // Soft radial floor grid
  ctx.strokeStyle = 'rgba(255, 255, 255, 0.08)';
  ctx.lineWidth = 1;
  for (let i = 32; i < 512; i += 32) {
    ctx.beginPath();
    ctx.moveTo(i, 0);
    ctx.lineTo(i, 512);
    ctx.moveTo(0, i);
    ctx.lineTo(512, i);
    ctx.stroke();
  }

  // Concentric azimuth rings
  const rings = [228, 198, 152, 108];
  rings.forEach((r, idx) => {
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.strokeStyle = idx === 0 ? 'rgba(255, 255, 255, 0.55)' : 'rgba(255, 255, 255, 0.28)';
    ctx.lineWidth = idx === 0 ? 2 : 1.2;
    if (idx === 2) ctx.setLineDash([8, 10]);
    else ctx.setLineDash([]);
    ctx.stroke();
  });
  ctx.setLineDash([]);

  // 72 fine degree ticks
  for (let i = 0; i < 72; i++) {
    const ang = (i / 72) * Math.PI * 2;
    const major = i % 6 === 0;
    const r0 = major ? 204 : 214;
    const r1 = 226;
    ctx.beginPath();
    ctx.moveTo(cx + Math.cos(ang) * r0, cy + Math.sin(ang) * r0);
    ctx.lineTo(cx + Math.cos(ang) * r1, cy + Math.sin(ang) * r1);
    ctx.strokeStyle = major ? 'rgba(255, 255, 255, 0.72)' : 'rgba(255, 255, 255, 0.30)';
    ctx.lineWidth = major ? 2 : 1;
    ctx.stroke();
  }

  // 4 cardinal brackets
  for (let i = 0; i < 4; i++) {
    const a = i * (Math.PI / 2);
    ctx.beginPath();
    ctx.arc(cx, cy, 174, a - 0.16, a + 0.16);
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.85)';
    ctx.lineWidth = 3;
    ctx.stroke();
  }

  // Smooth radial edge fade
  ctx.globalCompositeOperation = 'destination-in';
  const mask = ctx.createRadialGradient(cx, cy, 90, cx, cy, 254);
  mask.addColorStop(0.0, 'rgba(0, 0, 0, 1.0)');
  mask.addColorStop(0.75, 'rgba(0, 0, 0, 0.92)');
  mask.addColorStop(1.0, 'rgba(0, 0, 0, 0.0)');
  ctx.fillStyle = mask;
  ctx.fillRect(0, 0, 512, 512);

  const tex = new THREE.CanvasTexture(c);
  tex.needsUpdate = true;
  return tex;
}

function createVerticalBeamConeTexture() {
  const c = document.createElement('canvas');
  c.width = 64;
  c.height = 256;
  const ctx = c.getContext('2d');
  const grad = ctx.createLinearGradient(0, 0, 0, 256);
  grad.addColorStop(0.0, 'rgba(255, 255, 255, 0.0)');
  grad.addColorStop(0.55, 'rgba(255, 255, 255, 0.18)');
  grad.addColorStop(1.0, 'rgba(255, 255, 255, 0.65)');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, 64, 256);
  const tex = new THREE.CanvasTexture(c);
  tex.needsUpdate = true;
  return tex;
}

export class VikiHologramEngine {
  constructor(container) {
    this.container = container;
    this.cols = 156;
    this.rows = 180;
    this.matrixW = 2.34;
    this.matrixH = 3.24;

    this.params = {
      theme: 'viki',
      reliefDepth: 0.74,
      brightness: 1.08,
      bloomStrength: 0.44,
      mouthAmp: 1.0,
      coreEnergy: 0.62,
      showCore: true,
      loopScan: true,
      scanSpeed: 0.70,
      scanIntensity: 0.85,
      showTechHud: true,
      microGlitch: true,
      gazeFollow: true,
      shardScale: 0.96,
      expressionAmp: 1.0,
      ecoFps: true,
    };

    // Camera orbit & pointer state
    this.yaw = 0;
    this.pitch = 0.02;
    this.targetYaw = 0;
    this.targetPitch = 0.02;
    this.zoom = 5.65;
    this.targetZoom = 5.65;
    this.pointerNdc = { x: 0, y: 0 };
    this._isDragging = false;
    this._lastPointer = { x: 0, y: 0 };

    // Scan pulse, dispersion & glitch state
    this.scanProgress = -1;
    this.loopScanPhase = 0.4;
    this.dispersePhase = 1.0;
    this.disperseTarget = 0.0;
    this.disperseValue = 1.0;
    this.onDisperseChange = null;
    this.nextGlitchAt = 4.2;
    this.glitchTimer = 0;
    this.glitchBandY = 0.5;
    this._telemetryAccum = 0.1;
    this._themeCss = {
      midHex: '#4fd5ff',
      rimHex: '#9beeff',
      hiHex: '#eaf9ff',
    };

    // Texture references for cleanup
    this._portraitTex = null;
    this._depthTex = null;

    // 6-feature state & callbacks
    this.features = {
      presenceState: true,
      moodSystem: true,
      spatialSubtitle: true,
      touchInteraction: true,
      idleChoreography: true,
      entranceEffect: true,
    };
    this.presenceState = 'idle'; // 'idle' | 'listening' | 'thinking'
    this._listenBlend = 0;
    this._thinkBlend = 0;

    this.mood = 'calm';
    this._moodState = {
      tint: MOOD_PRESETS.calm.tint.clone(),
      tintMix: 0,
      rimGlow: 0,
      breathDepth: 1.0,
      particleSpeed: 1.0,
      heartbeat: 0,
      coreBoost: 0,
      bloomBoost: 0,
    };
    this._listenPulsePhase = 0;

    this._rippleTime = -1;
    this._rippleKind = 0;
    this._rippleUv = new THREE.Vector2(0.5, 0.45);
    this._touchRecoil = { x: 0, y: 0, z: 0 };

    this._entranceMode = 0; // 0 vortex, 1 print, 2 rain
    this._entranceProgress = 1.0;

    this.idleDirector = new IdleChoreographyDirector();
    this.expressionDirector = new ExpressionDirector();
    this._lastIdleDozing = false;
    this._breathPhase = 0;

    this._subtitleState = {
      text: '',
      speaker: '',
      revealed: 0,
      timer: 0,
      charRate: 22,
      holdLeft: 0,
      alpha: 0,
      active: false,
      dirty: true,
      lastKey: '',
    };

    this._raycaster = new THREE.Raycaster();
    this._pointerDownPos = { x: 0, y: 0 };
    this._pointerDownAt = 0;

    this.onInteraction = null;
    this.onRequestBlink = null;
    this.onDozeChange = null;

    this._initScene();
    this._buildFaceOccluder();
    this._buildCrystalMatrix();
    this._buildScanPlane();
    this._buildNeuralSphere();
    this._buildProjectorRig();
    this._buildTechLayers();
    this._buildSubtitleBoard();
    this._buildAmbientShards();
    this._bindEvents();
    this.setTheme(this.params.theme);
  }

  _buildFaceOccluder() {
    const dummy = new THREE.DataTexture(new Uint8Array([0, 0, 0, 255]), 1, 1, THREE.RGBAFormat);
    dummy.needsUpdate = true;
    this.occluderUniforms = {
      uPortraitTex: { value: dummy },
      uDisperse: { value: 1.0 },
      uEntranceMode: { value: 0 },
      uEntranceProgress: { value: 1.0 },
    };

    const mat = new THREE.ShaderMaterial({
      uniforms: this.occluderUniforms,
      vertexShader: /* glsl */ `
        varying vec2 vUv;
        void main() {
          vUv = uv;
          gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        }
      `,
      fragmentShader: /* glsl */ `
        uniform sampler2D uPortraitTex;
        uniform float uDisperse;
        uniform float uEntranceMode;
        uniform float uEntranceProgress;
        varying vec2 vUv;
        void main() {
          vec2 gridUv = vec2(vUv.x, 1.0 - vUv.y);
          vec4 p = texture2D(uPortraitTex, gridUv);
          float subject = p.b * smoothstep(0.03, 0.22, max(p.r, p.g * 0.85));
          float occ = subject * 0.86 * (1.0 - smoothstep(0.0, 0.45, uDisperse));
          if (uEntranceProgress < 0.999) {
            if (uEntranceMode > 0.5 && uEntranceMode < 1.5) {
              float printY = 1.06 - uEntranceProgress * 1.16;
              occ *= smoothstep(printY - 0.045, printY + 0.035, gridUv.y);
            } else if (uEntranceMode >= 1.5) {
              occ *= smoothstep(0.05, 0.45, uEntranceProgress);
            }
          }
          if (occ < 0.01) discard;
          gl_FragColor = vec4(0.004, 0.016, 0.035, occ);
        }
      `,
      transparent: true,
      depthWrite: false,
      blending: THREE.NormalBlending,
    });

    this.faceOccluder = new THREE.Mesh(new THREE.PlaneGeometry(2.68, 3.04), mat);
    this.faceOccluder.position.set(0, 0, -0.18);
    this.faceOccluder.renderOrder = 1;
    this.headGroup.add(this.faceOccluder);
  }

  _initScene() {
    const w = this.container.clientWidth || window.innerWidth;
    const h = this.container.clientHeight || window.innerHeight;

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x010409);
    this.scene.fog = new THREE.FogExp2(0x010409, 0.075);

    this.camera = new THREE.PerspectiveCamera(38, w / h, 0.1, 45);
    this.camera.position.set(0, 0.08, this.zoom);

    this.renderer = new THREE.WebGLRenderer({
      antialias: true,
      powerPreference: 'high-performance',
    });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setSize(w, h);
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = 1.05;
    this.container.appendChild(this.renderer.domElement);

    this.composer = new EffectComposer(this.renderer);
    this.renderPass = new RenderPass(this.scene, this.camera);
    this.composer.addPass(this.renderPass);

    this.bloomPass = new UnrealBloomPass(new THREE.Vector2(w, h), this.params.bloomStrength, 0.34, 0.48);
    this.composer.addPass(this.bloomPass);

    this.holoPostPass = new ShaderPass(HOLO_POST_SHADER);
    this.composer.addPass(this.holoPostPass);

    this.rigRoot = new THREE.Group();
    this.scene.add(this.rigRoot);

    this.headGroup = new THREE.Group();
    this.rigRoot.add(this.headGroup);
  }

  _buildCrystalMatrix() {
    const cols = this.cols;
    const rows = this.rows;
    const count = cols * rows;

    const matrixW = 2.68;
    const matrixH = 3.04;
    const stepX = matrixW / cols;
    const stepY = matrixH / rows;

    // Wide flat glass slats with horizontal louver gaps just like V.I.K.I.
    const geom = new THREE.BoxGeometry(stepX * 0.80, stepY * 0.48, 0.011);
    const gridUv = new Float32Array(count * 2);
    const seeds = new Float32Array(count * 3);

    // Fallback 1x1 dummy textures before photo loads
    const dummy = new THREE.DataTexture(new Uint8Array([0, 0, 0, 255]), 1, 1, THREE.RGBAFormat);
    dummy.needsUpdate = true;

    const theme = HOLOGRAM_THEMES[this.params.theme];
    this.matrixUniforms = {
      uPortraitTex: { value: dummy },
      uDepthTex: { value: dummy },
      uTime: { value: 0 },
      uReliefDepth: { value: this.params.reliefDepth },
      uBrightness: { value: this.params.brightness },
      uJawOpen: { value: 0 },
      uMouthWide: { value: 0 },
      uMouthRound: { value: 0 },
      uMouthPress: { value: 0 },
      uSpeechEnergy: { value: 0 },
      uSpeechWave: { value: 0 },
      uAccentPulse: { value: 0 },
      uBlink: { value: 0 },
      uBreath: { value: 0 },
      uScanProgress: { value: -1 },
      uLoopScanY: { value: 0.5 },
      uLoopScanDir: { value: 1.0 },
      uLoopScanStrength: { value: this.params.scanIntensity },
      uGlitchAmt: { value: 0 },
      uGlitchBandY: { value: 0.5 },
      uDisperse: { value: 1.0 },
      uMatrixSize: { value: new THREE.Vector2(this.matrixW, this.matrixH) },
      uGridSize: { value: new THREE.Vector2(this.cols, this.rows) },
      uAspect: { value: this.matrixW / this.matrixH },
      uMouthAmp: { value: this.params.mouthAmp },
      uShardScale: { value: this.params.shardScale },
      uFaceMetrics: { value: new THREE.Vector4(0.118, 0.96, -0.28, 0.08) },
      uLeftEyeUv: { value: new THREE.Vector2(0.367, 0.300) },
      uRightEyeUv: { value: new THREE.Vector2(0.528, 0.266) },
      uMouthUv: { value: new THREE.Vector2(0.478, 0.424) },
      uEyeMidUv: { value: new THREE.Vector2(0.448, 0.283) },
      uGazeShift: { value: new THREE.Vector2(0, 0) },
      uMoodTint: { value: MOOD_PRESETS.calm.tint.clone() },
      uMoodMix: { value: 0 },
      uBreathDepth: { value: 1.0 },
      uMoodRimGlow: { value: 0 },
      uHeartbeatPulse: { value: 0 },
      uListening: { value: 0 },
      uRippleUv: { value: new THREE.Vector2(0.5, 0.45) },
      uRippleTime: { value: -1 },
      uRippleKind: { value: 0 },
      uThinking: { value: 0 },
      uEntranceMode: { value: 0 },
      uEntranceProgress: { value: 1.0 },
      uBrowLift: { value: 0 },
      uBrowAsym: { value: 0 },
      uEyeSquint: { value: 0.05 },
      uUpperLid: { value: 0.07 },
      uMouthSmile: { value: 0.04 },
      uMouthSmirk: { value: 0 },
      uCheekBlush: { value: 0 },
      uBaseColor: { value: theme.baseColor.clone() },
      uMidColor: { value: theme.midColor.clone() },
      uHighlightColor: { value: theme.highlightColor.clone() },
      uRimColor: { value: theme.rimColor.clone() },
    };

    this.matrixMaterial = new THREE.ShaderMaterial({
      uniforms: this.matrixUniforms,
      vertexShader: MATRIX_VERTEX_SHADER,
      fragmentShader: MATRIX_FRAGMENT_SHADER,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });

    this.matrixMesh = new THREE.InstancedMesh(geom, this.matrixMaterial, count);
    this.matrixMesh.frustumCulled = false;
    this.matrixMesh.renderOrder = 2;

    const m = new THREE.Matrix4();
    let idx = 0;
    for (let r = 0; r < rows; r++) {
      // Row 0 = top of portrait (v = 0.0 -> y = +matrixH/2)
      const v = (r + 0.5) / rows;
      const y = (0.5 - v) * matrixH;
      const rowOffset = (r % 2) * stepX * 0.35;

      for (let c = 0; c < cols; c++) {
        const u = (c + 0.5) / cols;
        const x = (u - 0.5) * matrixW + rowOffset;

        m.makeTranslation(x, y, 0);
        this.matrixMesh.setMatrixAt(idx, m);

        gridUv[idx * 2] = u;
        gridUv[idx * 2 + 1] = v;

        // Deterministic pseudo-random per shard
        const s1 = Math.sin(idx * 12.9898 + r * 78.233) * 43758.5453;
        const s2 = Math.sin(idx * 45.164 + c * 94.673) * 19341.231;
        const s3 = Math.sin(idx * 91.7 + r * 17.3) * 28413.719;
        seeds[idx * 3] = s1 - Math.floor(s1);
        seeds[idx * 3 + 1] = s2 - Math.floor(s2);
        seeds[idx * 3 + 2] = s3 - Math.floor(s3);
        idx++;
      }
    }

    geom.setAttribute('aGridUv', new THREE.InstancedBufferAttribute(gridUv, 2));
    geom.setAttribute('aSeed', new THREE.InstancedBufferAttribute(seeds, 3));
    this.matrixMesh.instanceMatrix.needsUpdate = true;

    this.headGroup.add(this.matrixMesh);
  }

  _buildScanPlane() {
    this.scanPlaneGroup = new THREE.Group();
    this.headGroup.add(this.scanPlaneGroup);

    const w = 2.74;
    const d = 1.35;
    const sheetTex = createScanSheetTexture();
    this.scanSheetMat = new THREE.MeshBasicMaterial({
      map: sheetTex,
      color: 0x9beeff,
      transparent: true,
      opacity: 0.24,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    const sheet = new THREE.Mesh(new THREE.PlaneGeometry(w, d), this.scanSheetMat);
    sheet.rotation.x = -Math.PI / 2;
    sheet.position.z = -0.14;
    sheet.renderOrder = 3;
    this.scanPlaneGroup.add(sheet);

    const hw = w * 0.5;
    const hd = d * 0.5;
    const borderPts = [
      new THREE.Vector3(-hw, 0, -hd - 0.14),
      new THREE.Vector3(hw, 0, -hd - 0.14),
      new THREE.Vector3(hw, 0, hd - 0.14),
      new THREE.Vector3(-hw, 0, hd - 0.14),
    ];
    this.scanFrameMat = new THREE.LineBasicMaterial({
      color: 0xeaf9ff,
      transparent: true,
      opacity: 0.42,
      blending: THREE.AdditiveBlending,
    });
    const frame = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(borderPts), this.scanFrameMat);
    frame.renderOrder = 3;
    this.scanPlaneGroup.add(frame);
  }

  _buildNeuralSphere() {
    this.coreGroup = new THREE.Group();
    // Frame the upper-left hair/temple perimeter without obscuring facial features
    this.coreGroup.position.set(-0.84, 0.52, -1.38);
    this.rigRoot.add(this.coreGroup);

    const pointCount = 2400;
    const positions = new Float32Array(pointCount * 3);
    const phases = new Float32Array(pointCount);

    for (let i = 0; i < pointCount; i++) {
      const layer = i < 1750 ? 0.58 : 0.35;
      const phi = Math.acos(1 - (2 * ((i % 1750) + 0.5)) / (i < 1750 ? 1750 : 650));
      const theta = Math.PI * (1 + Math.sqrt(5)) * i;
      positions[i * 3] = layer * Math.sin(phi) * Math.cos(theta);
      positions[i * 3 + 1] = layer * Math.cos(phi);
      positions[i * 3 + 2] = layer * Math.sin(phi) * Math.sin(theta);
      phases[i] = (i * 0.6180339) % 1;
    }

    const pGeom = new THREE.BufferGeometry();
    pGeom.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    pGeom.setAttribute('aPhase', new THREE.BufferAttribute(phases, 1));

    this.corePointUniforms = {
      uTime: { value: 0 },
      uColor: { value: new THREE.Color(0x63e2ff) },
      uEnergy: { value: 0.62 },
    };

    const pMat = new THREE.ShaderMaterial({
      uniforms: this.corePointUniforms,
      vertexShader: /* glsl */ `
        attribute float aPhase;
        uniform float uTime;
        uniform float uEnergy;
        varying float vAlpha;
        void main() {
          float pulse = 0.55 + 0.45 * sin(uTime * 2.8 + aPhase * 18.0);
          vec3 p = position * (1.0 + 0.022 * pulse * uEnergy);
          vec4 mv = modelViewMatrix * vec4(p, 1.0);
          gl_PointSize = clamp((13.5 / max(1.0, -mv.z)) * (0.7 + 0.55 * pulse), 1.2, 4.5);
          vAlpha = (0.24 + 0.55 * pulse) * clamp(uEnergy, 0.0, 1.5);
          gl_Position = projectionMatrix * mv;
        }
      `,
      fragmentShader: /* glsl */ `
        uniform vec3 uColor;
        uniform float uEnergy;
        varying float vAlpha;
        void main() {
          vec2 d = gl_PointCoord - 0.5;
          float r2 = dot(d, d);
          if (r2 > 0.25) discard;
          float soft = 1.0 - smoothstep(0.02, 0.25, r2);
          gl_FragColor = vec4(uColor * (0.65 + 0.45 * uEnergy), vAlpha * soft);
        }
      `,
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
    });

    this.corePoints = new THREE.Points(pGeom, pMat);
    this.corePoints.renderOrder = 0;
    this.coreGroup.add(this.corePoints);

    // Wireframe geodesic shell
    const shellGeom = new THREE.IcosahedronGeometry(0.59, 2);
    this.shellMat = new THREE.MeshBasicMaterial({
      color: 0x63e2ff,
      wireframe: true,
      transparent: true,
      opacity: 0.07,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    this.coreShell = new THREE.Mesh(shellGeom, this.shellMat);
    this.coreShell.renderOrder = 0;
    this.coreGroup.add(this.coreShell);

    // Orbital rings
    const ringGeom1 = new THREE.TorusGeometry(0.70, 0.005, 8, 96);
    const ringGeom2 = new THREE.TorusGeometry(0.82, 0.004, 8, 96);
    this.ringMat = new THREE.MeshBasicMaterial({
      color: 0x9beeff,
      transparent: true,
      opacity: 0.22,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    this.orbitRing1 = new THREE.Mesh(ringGeom1, this.ringMat);
    this.orbitRing1.rotation.set(Math.PI * 0.38, 0.25, 0);
    this.orbitRing1.renderOrder = 0;
    this.orbitRing2 = new THREE.Mesh(ringGeom2, this.ringMat);
    this.orbitRing2.rotation.set(-Math.PI * 0.28, -0.45, 0.3);
    this.orbitRing2.renderOrder = 0;

    // Thinking halo dual-gyroscope rings (visible & spinning when presence === 'thinking')
    const thinkGeom = new THREE.TorusGeometry(0.95, 0.008, 8, 64);
    this.thinkingRingMat = new THREE.MeshBasicMaterial({
      color: 0xeaf9ff,
      transparent: true,
      opacity: 0.0,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    this.thinkingRing = new THREE.Mesh(thinkGeom, this.thinkingRingMat);
    this.thinkingRing.rotation.set(Math.PI * 0.18, 0.4, 0.2);
    this.thinkingRing.renderOrder = 1;

    const thinkInnerGeom = new THREE.TorusGeometry(0.78, 0.006, 8, 64);
    this.thinkingRingInner = new THREE.Mesh(thinkInnerGeom, this.thinkingRingMat);
    this.thinkingRingInner.rotation.set(-Math.PI * 0.24, -0.35, 0.5);
    this.thinkingRingInner.renderOrder = 1;
    this.coreGroup.add(this.orbitRing1, this.orbitRing2, this.thinkingRing, this.thinkingRingInner);

    // Soft glowing center sprite
    const glowTex = createRadialGlowTexture();
    this.coreSpriteMat = new THREE.SpriteMaterial({
      map: glowTex,
      color: 0x63e2ff,
      transparent: true,
      opacity: 0.28,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    this.coreSprite = new THREE.Sprite(this.coreSpriteMat);
    this.coreSprite.scale.set(1.45, 1.45, 1);
    this.coreSprite.renderOrder = 0;
    this.coreGroup.add(this.coreSprite);
  }

  _buildProjectorRig() {
    this.rigGroup = new THREE.Group();
    this.rigRoot.add(this.rigGroup);

    // Overhead frame bars
    const frameMat = new THREE.LineBasicMaterial({
      color: 0x5bd9ff,
      transparent: true,
      opacity: 0.32,
      blending: THREE.AdditiveBlending,
    });
    this.frameMat = frameMat;

    const topPts = [
      new THREE.Vector3(-1.55, 1.72, -0.95),
      new THREE.Vector3(1.55, 1.72, -0.95),
      new THREE.Vector3(1.42, 1.72, 0.55),
      new THREE.Vector3(-1.42, 1.72, 0.55),
      new THREE.Vector3(-1.55, 1.72, -0.95),
    ];
    this.rigGroup.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(topPts), frameMat));

    // Four glowing overhead optical emitter bars (mirroring V.I.K.I.'s projector rig)
    this.emitterMat = new THREE.MeshBasicMaterial({
      color: 0xc2f6ff,
      transparent: true,
      opacity: 0.72,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    const barGeom = new THREE.BoxGeometry(0.46, 0.022, 0.032);
    const barPositions = [
      [-1.08, 1.71, 0.52],
      [1.08, 1.71, 0.52],
      [-0.65, 1.74, -0.45],
      [0.65, 1.74, -0.45],
    ];
    for (const [x, y, z] of barPositions) {
      const bar = new THREE.Mesh(barGeom, this.emitterMat);
      bar.position.set(x, y, z);
      this.rigGroup.add(bar);
    }

    // Translucent volumetric curtain lines descending from the emitter rig
    const curtainMat = new THREE.LineBasicMaterial({
      color: 0x45b8e6,
      transparent: true,
      opacity: 0.14,
      blending: THREE.AdditiveBlending,
    });
    this.curtainMat = curtainMat;

    const corners = [
      [new THREE.Vector3(-1.55, 1.72, -0.95), new THREE.Vector3(-1.32, -1.62, -0.82)],
      [new THREE.Vector3(1.55, 1.72, -0.95), new THREE.Vector3(1.32, -1.62, -0.82)],
      [new THREE.Vector3(-1.42, 1.72, 0.55), new THREE.Vector3(-1.28, -1.62, 0.42)],
      [new THREE.Vector3(1.42, 1.72, 0.55), new THREE.Vector3(1.28, -1.62, 0.42)],
    ];
    for (const seg of corners) {
      this.rigGroup.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(seg), curtainMat));
    }
  }

  _buildTechLayers() {
    this.techGroup = new THREE.Group();
    this.rigRoot.add(this.techGroup);

    this._buildBaseHolopad();
    this._buildSideRulers();
    this._buildTelemetryWings();
    this._buildRailSparks();
    this._layoutTechLayers();
  }

  _buildBaseHolopad() {
    this.holopadGroup = new THREE.Group();
    this.techGroup.add(this.holopadGroup);

    const ringTex = createHolopadRingTexture();
    this.holopadOuterMat = new THREE.MeshBasicMaterial({
      map: ringTex,
      color: 0x4fd5ff,
      transparent: true,
      opacity: 0.34,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    this.holopadInnerMat = new THREE.MeshBasicMaterial({
      map: ringTex,
      color: 0x9beeff,
      transparent: true,
      opacity: 0.24,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      side: THREE.DoubleSide,
    });

    this.holopadOuter = new THREE.Mesh(new THREE.PlaneGeometry(2.85, 2.85), this.holopadOuterMat);
    this.holopadOuter.rotation.x = -Math.PI / 2;
    this.holopadInner = new THREE.Mesh(new THREE.PlaneGeometry(1.95, 1.95), this.holopadInnerMat);
    this.holopadInner.rotation.x = -Math.PI / 2;
    this.holopadInner.position.y = 0.01;

    this.holopadConeMat = new THREE.MeshBasicMaterial({
      map: createVerticalBeamConeTexture(),
      color: 0x4fd5ff,
      transparent: true,
      opacity: 0.14,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    this.holopadCone = new THREE.Mesh(
      new THREE.CylinderGeometry(1.05, 0.38, 0.34, 48, 1, true),
      this.holopadConeMat
    );
    this.holopadCone.position.y = 0.17;

    this.listenWaveMat = new THREE.MeshBasicMaterial({
      color: 0x9beeff,
      transparent: true,
      opacity: 0.0,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    this.listenWaveRing = new THREE.Mesh(new THREE.RingGeometry(0.92, 1.02, 64), this.listenWaveMat);
    this.listenWaveRing.rotation.x = -Math.PI / 2;
    this.listenWaveRing.position.y = 0.025;
    this.listenWaveRing.visible = false;

    this.holopadGroup.add(this.holopadOuter, this.holopadInner, this.holopadCone, this.listenWaveRing);
  }

  _buildSideRulers() {
    this.rulerMat = new THREE.LineBasicMaterial({
      color: 0x63e2ff,
      transparent: true,
      opacity: 0.34,
      blending: THREE.AdditiveBlending,
    });

    const buildRulerSide = (dirSign) => {
      const pts = [];
      const h = 3.04;
      pts.push(new THREE.Vector3(0, -h * 0.5, 0), new THREE.Vector3(0, h * 0.5, 0));
      for (let i = 0; i <= 32; i++) {
        const y = -h * 0.5 + (i / 32) * h;
        const len = i % 8 === 0 ? 0.095 : i % 4 === 0 ? 0.055 : 0.03;
        pts.push(new THREE.Vector3(0, y, 0), new THREE.Vector3(-dirSign * len, y, 0));
      }
      return new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts), this.rulerMat);
    };

    this.rulerL = buildRulerSide(-1);
    this.rulerR = buildRulerSide(1);
    this.techGroup.add(this.rulerL, this.rulerR);

    this.cursorMat = new THREE.LineBasicMaterial({
      color: 0xeaf9ff,
      transparent: true,
      opacity: 0.78,
      blending: THREE.AdditiveBlending,
    });
    const makeCursor = (dirSign) => {
      const pts = [
        new THREE.Vector3(-dirSign * 0.11, 0, 0),
        new THREE.Vector3(0, 0.035, 0),
        new THREE.Vector3(0, -0.035, 0),
      ];
      return new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(pts), this.cursorMat);
    };
    this.scanCursorL = makeCursor(-1);
    this.scanCursorR = makeCursor(1);
    this.techGroup.add(this.scanCursorL, this.scanCursorR);
  }

  _buildTelemetryWings() {
    this.waveCanvas = document.createElement('canvas');
    this.waveCanvas.width = 360;
    this.waveCanvas.height = 196;
    this.waveCtx = this.waveCanvas.getContext('2d');
    this.waveTex = new THREE.CanvasTexture(this.waveCanvas);
    this.waveTex.minFilter = THREE.LinearFilter;
    this.waveTex.magFilter = THREE.LinearFilter;

    this.waveWingMat = new THREE.MeshBasicMaterial({
      map: this.waveTex,
      transparent: true,
      opacity: 0.92,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    this.waveWing = new THREE.Mesh(new THREE.PlaneGeometry(0.92, 0.50), this.waveWingMat);
    this.waveWing.rotation.y = -0.28;
    this.waveWing.renderOrder = 4;

    this.neuralCanvas = document.createElement('canvas');
    this.neuralCanvas.width = 360;
    this.neuralCanvas.height = 192;
    this.neuralCtx = this.neuralCanvas.getContext('2d');
    this.neuralTex = new THREE.CanvasTexture(this.neuralCanvas);
    this.neuralTex.minFilter = THREE.LinearFilter;
    this.neuralTex.magFilter = THREE.LinearFilter;

    this.neuralWingMat = new THREE.MeshBasicMaterial({
      map: this.neuralTex,
      transparent: true,
      opacity: 0.92,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    this.neuralWing = new THREE.Mesh(new THREE.PlaneGeometry(0.90, 0.48), this.neuralWingMat);
    this.neuralWing.rotation.y = 0.28;
    this.neuralWing.renderOrder = 4;

    this.techGroup.add(this.waveWing, this.neuralWing);
  }

  _buildRailSparks() {
    const count = 80;
    this._sparkMeta = [];
    const positions = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      this._sparkMeta.push({
        rail: i % 4,
        phase: (i / count + Math.random() * 0.15) % 1,
        speed: 0.16 + Math.random() * 0.22,
      });
    }
    const geom = new THREE.BufferGeometry();
    geom.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    this.railSparkMat = new THREE.PointsMaterial({
      color: 0xbff5ff,
      size: 0.026,
      transparent: true,
      opacity: 0.65,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    this.railSparks = new THREE.Points(geom, this.railSparkMat);
    this.techGroup.add(this.railSparks);
  }

  _layoutTechLayers() {
    const hw = this.matrixW * 0.5;
    const hh = this.matrixH * 0.5;

    if (this.holopadGroup) {
      this.holopadGroup.position.set(0, -hh - 0.24, -0.12);
      const padScale = Math.max(0.75, Math.min(1.18, this.matrixW / 2.34));
      this.holopadGroup.scale.set(padScale, 1, padScale);
    }

    if (this.rulerL && this.rulerR) {
      const rx = hw + 0.22;
      const ryScale = this.matrixH / 3.04;
      this.rulerL.position.set(-rx, 0, 0.10);
      this.rulerR.position.set(rx, 0, 0.10);
      this.rulerL.scale.set(1, ryScale, 1);
      this.rulerR.scale.set(1, ryScale, 1);
      this.scanCursorL.position.set(-rx + 0.05, 0, 0.10);
      this.scanCursorR.position.set(rx - 0.05, 0, 0.10);
    }

    if (this.waveWing && this.neuralWing) {
      const wingX = Math.min(2.14, hw + 0.64);
      this.waveWing.position.set(wingX, this.matrixH * 0.22, -0.18);
      this.neuralWing.position.set(-wingX, -this.matrixH * 0.22, -0.18);
    }
  }

  _drawWingChrome(ctx, w, h, title) {
    const { midHex, hiHex } = this._themeCss;
    ctx.clearRect(0, 0, w, h);

    ctx.fillStyle = 'rgba(4, 14, 28, 0.34)';
    ctx.fillRect(4, 4, w - 8, h - 8);

    ctx.strokeStyle = midHex;
    ctx.globalAlpha = 0.28;
    ctx.lineWidth = 1;
    ctx.strokeRect(4, 4, w - 8, h - 8);

    // Crisp corner brackets
    ctx.globalAlpha = 0.92;
    ctx.strokeStyle = hiHex;
    ctx.lineWidth = 2.2;
    const b = 14;
    ctx.beginPath();
    ctx.moveTo(4, 4 + b); ctx.lineTo(4, 4); ctx.lineTo(4 + b, 4);
    ctx.moveTo(w - 4 - b, 4); ctx.lineTo(w - 4, 4); ctx.lineTo(w - 4, 4 + b);
    ctx.moveTo(4, h - 4 - b); ctx.lineTo(4, h - 4); ctx.lineTo(4 + b, h - 4);
    ctx.moveTo(w - 4 - b, h - 4); ctx.lineTo(w - 4, h - 4); ctx.lineTo(w - 4, h - 4 - b);
    ctx.stroke();

    ctx.font = 'bold 13px Consolas, monospace';
    ctx.fillStyle = hiHex;
    ctx.fillText(title, 16, 26);

    ctx.globalAlpha = 0.35;
    ctx.beginPath();
    ctx.moveTo(16, 35);
    ctx.lineTo(w - 16, 35);
    ctx.stroke();
    ctx.globalAlpha = 1.0;
  }

  _drawTelemetryCanvases(elapsed, speechState, scanY) {
    if (!this.waveCtx || !this.neuralCtx) return;
    const energy = speechState?.speechEnergy || 0;
    const isSpeaking = Boolean(speechState?.isSpeaking);
    const { midHex, rimHex, hiHex } = this._themeCss;

    // 1. Right-upper wing: oscilloscope + mini spectrum
    const w = this.waveCanvas.width;
    const h = this.waveCanvas.height;
    const wCtx = this.waveCtx;
    this._drawWingChrome(wCtx, w, h, 'SIGNAL // WAVEFORM');

    wCtx.font = '11px Consolas, monospace';
    wCtx.fillStyle = rimHex;
    wCtx.fillText(`SYNC 99.${Math.floor(7 + Math.sin(elapsed * 2) * 2)}%`, w - 92, 25);

    const midY = 92;
    const amp = 7 + energy * 32;
    wCtx.beginPath();
    for (let x = 16; x <= w - 16; x += 3) {
      const t = (x - 16) / (w - 32);
      const env = Math.sin(t * Math.PI);
      const y =
        midY +
        (Math.sin(t * 18 - elapsed * 6.5) * 0.55 +
          Math.sin(t * 34 + elapsed * 10.2) * 0.3 +
          Math.cos(t * 9 - elapsed * 3.1) * 0.15) *
          amp *
          env;
      if (x === 16) wCtx.moveTo(x, y);
      else wCtx.lineTo(x, y);
    }
    wCtx.strokeStyle = hiHex;
    wCtx.lineWidth = 2;
    wCtx.stroke();

    // 12-bar mini spectrum
    for (let i = 0; i < 12; i++) {
      const bh = 4 + (0.25 + 0.75 * Math.abs(Math.sin(elapsed * 7.5 + i * 0.9))) * (6 + energy * 24);
      wCtx.fillStyle = i % 3 === 0 ? hiHex : midHex;
      wCtx.globalAlpha = 0.78;
      wCtx.fillRect(18 + i * 27, 166 - bh, 18, bh);
    }
    wCtx.globalAlpha = 1.0;
    wCtx.font = '11px Consolas, monospace';
    wCtx.fillStyle = rimHex;
    wCtx.fillText(`SCAN-Y ${scanY.toFixed(2)}   CH-${isSpeaking ? 'ACTIVE' : 'IDLE'}`, 18, 184);
    this.waveTex.needsUpdate = true;

    // 2. Left-lower wing: neural matrix status & hex stream
    const nw = this.neuralCanvas.width;
    const nh = this.neuralCanvas.height;
    const nCtx = this.neuralCtx;
    this._drawWingChrome(nCtx, nw, nh, 'NEURAL // MATRIX');

    nCtx.font = '12px Consolas, monospace';
    nCtx.fillStyle = rimHex;
    nCtx.fillText(`SHARDS : ${(this.cols * this.rows).toLocaleString()} ACTIVE`, 16, 58);
    nCtx.fillStyle = isSpeaking ? '#7effdf' : hiHex;
    const stateLabel =
      this.disperseValue > 0.75
        ? 'QUANTUM CLOUD'
        : this.disperseValue > 0.05
          ? 'COALESCING'
          : isSpeaking
            ? 'VOCAL STREAM'
            : this._thinkBlend > 0.35
              ? 'THINKING'
              : this._listenBlend > 0.35
                ? 'LISTENING'
                : this.idleDirector.dozeBlend > 0.35
                  ? 'LOW POWER'
                  : 'STANDBY';
    nCtx.fillText(`STATE  : ${stateLabel}`, 16, 78);
    nCtx.fillStyle = rimHex;
    nCtx.fillText(`OPTIC  : ${this.params.loopScan ? 'SWEEP LOCKED' : 'MANUAL'}`, 16, 98);

    // Scrolling hex telemetry lines
    const tick = Math.floor(elapsed * 2.5);
    nCtx.font = '11px Consolas, monospace';
    nCtx.fillStyle = midHex;
    for (let row = 0; row < 3; row++) {
      const seed = (tick + row * 17) * 2654435761;
      const hexA = ((seed >>> 0) & 0xffff).toString(16).toUpperCase().padStart(4, '0');
      const hexB = (((seed * 3) >>> 0) & 0xffff).toString(16).toUpperCase().padStart(4, '0');
      nCtx.fillText(`0x${hexA} :: DZ ${(0.6 + ((seed % 39) / 100)).toFixed(2)} :: 0x${hexB}`, 16, 124 + row * 17);
    }

    // Activity bar
    const barW = Math.round((0.28 + energy * 0.70) * (nw - 36));
    nCtx.fillStyle = 'rgba(255,255,255,0.12)';
    nCtx.fillRect(16, nh - 22, nw - 32, 6);
    nCtx.fillStyle = hiHex;
    nCtx.fillRect(16, nh - 22, barW, 6);
    this.neuralTex.needsUpdate = true;
  }

  _buildSubtitleBoard() {
    this.subtitleCanvas = document.createElement('canvas');
    this.subtitleCanvas.width = 768;
    this.subtitleCanvas.height = 176;
    this.subtitleCtx = this.subtitleCanvas.getContext('2d');
    this.subtitleTex = new THREE.CanvasTexture(this.subtitleCanvas);
    this.subtitleTex.minFilter = THREE.LinearFilter;
    this.subtitleTex.magFilter = THREE.LinearFilter;

    this.subtitleMat = new THREE.MeshBasicMaterial({
      map: this.subtitleTex,
      transparent: true,
      opacity: 0,
      blending: THREE.NormalBlending,
      depthWrite: false,
      side: THREE.DoubleSide,
    });
    this.subtitleMesh = new THREE.Mesh(new THREE.PlaneGeometry(2.58, 0.56), this.subtitleMat);
    this.subtitleMesh.rotation.x = -0.05;
    this.subtitleMesh.renderOrder = 6;
    this.subtitleMesh.visible = false;
    this.rigRoot.add(this.subtitleMesh);
    this._layoutSubtitleBoard();
  }

  _layoutSubtitleBoard() {
    if (!this.subtitleMesh || !this.camera) return;
    const dist = Math.max(1.5, this.camera.position.z - 0.34);
    const halfH = dist * Math.tan(THREE.MathUtils.degToRad(this.camera.fov * 0.5));
    const halfW = halfH * (this.camera.aspect || 1);
    const scale = Math.max(0.55, Math.min(1.0, (halfW * 1.74) / 2.58));
    this.subtitleMesh.scale.setScalar(scale);
    const halfPlaneH = 0.28 * scale;
    const bottomMargin = Math.max(0.32, halfH * 0.22);
    const minSafeY = this.camera.position.y - halfH + halfPlaneH + bottomMargin;
    const preferredY = -this.matrixH * 0.34;
    const targetY = Math.max(minSafeY, Math.min(-0.78, preferredY));
    this.subtitleMesh.position.set(0, targetY, 0.34);
  }

  _wrapSubtitleLines(ctx, text, maxWidth) {
    const lines = [];
    let cur = '';
    for (const ch of text) {
      if (ch === '\n') {
        lines.push(cur);
        cur = '';
        continue;
      }
      const next = cur + ch;
      if (ctx.measureText(next).width > maxWidth && cur.length > 0) {
        lines.push(cur);
        cur = ch;
      } else {
        cur = next;
      }
    }
    if (cur) lines.push(cur);
    if (lines.length > 2) {
      return [lines[lines.length - 2], lines[lines.length - 1]];
    }
    return lines;
  }

  _drawSubtitleCanvas(elapsed) {
    if (!this.subtitleCtx) return;
    const st = this._subtitleState;
    const shown = st.text.slice(0, Math.max(0, Math.floor(st.revealed)));
    const cursorBlink = st.revealed < st.text.length || Math.floor(elapsed * 2.5) % 2 === 0;
    const key = `${shown}|${st.speaker}|${cursorBlink ? 1 : 0}|${this._themeCss.hiHex}`;
    if (!st.dirty && st.lastKey === key) return;
    st.dirty = false;
    st.lastKey = key;

    const ctx = this.subtitleCtx;
    const w = this.subtitleCanvas.width;
    const h = this.subtitleCanvas.height;
    const { midHex, rimHex, hiHex } = this._themeCss;

    ctx.clearRect(0, 0, w, h);

    // Translucent holographic slate
    ctx.fillStyle = 'rgba(3, 12, 26, 0.76)';
    ctx.fillRect(10, 10, w - 20, h - 20);

    ctx.strokeStyle = midHex;
    ctx.globalAlpha = 0.42;
    ctx.lineWidth = 1.5;
    ctx.strokeRect(10, 10, w - 20, h - 20);

    // Corner brackets
    ctx.globalAlpha = 0.95;
    ctx.strokeStyle = hiHex;
    ctx.lineWidth = 2.6;
    const b = 18;
    ctx.beginPath();
    ctx.moveTo(10, 10 + b); ctx.lineTo(10, 10); ctx.lineTo(10 + b, 10);
    ctx.moveTo(w - 10 - b, 10); ctx.lineTo(w - 10, 10); ctx.lineTo(w - 10, 10 + b);
    ctx.moveTo(10, h - 10 - b); ctx.lineTo(10, h - 10); ctx.lineTo(10 + b, h - 10);
    ctx.moveTo(w - 10 - b, h - 10); ctx.lineTo(w - 10, h - 10); ctx.lineTo(w - 10, h - 10 - b);
    ctx.stroke();

    // Header tag
    ctx.font = 'bold 14px Consolas, monospace';
    ctx.fillStyle = rimHex;
    ctx.globalAlpha = 0.85;
    const header = st.speaker ? `VOICE // ${st.speaker.toUpperCase()}` : 'HOLOGRAPHIC // SUBTITLE';
    ctx.fillText(header, 28, 36);

    // Subtle divider
    ctx.globalAlpha = 0.3;
    ctx.beginPath();
    ctx.moveTo(28, 46);
    ctx.lineTo(w - 28, 46);
    ctx.stroke();
    ctx.globalAlpha = 1.0;

    // Main dialogue text
    ctx.font = '600 28px "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif';
    ctx.fillStyle = '#effaff';
    ctx.shadowColor = midHex;
    ctx.shadowBlur = 10;

    const lines = this._wrapSubtitleLines(ctx, shown, w - 68);
    if (lines.length === 0) lines.push('');
    lines.forEach((line, idx) => {
      const displayLine = idx === lines.length - 1 && cursorBlink ? `${line} ▌` : line;
      ctx.fillText(displayLine, 30, 88 + idx * 42);
    });

    ctx.shadowBlur = 0;
    this.subtitleTex.needsUpdate = true;
  }

  _buildAmbientShards() {
    const count = 1400;
    const positions = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      positions[i * 3] = (Math.random() - 0.5) * 4.2;
      positions[i * 3 + 1] = (Math.random() - 0.5) * 3.8;
      positions[i * 3 + 2] = (Math.random() - 0.5) * 2.6 - 0.2;
    }
    const geom = new THREE.BufferGeometry();
    geom.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    this.ambientMat = new THREE.PointsMaterial({
      color: 0x7be8ff,
      size: 0.018,
      transparent: true,
      opacity: 0.34,
      blending: THREE.AdditiveBlending,
      depthWrite: false,
    });
    this.ambientPoints = new THREE.Points(geom, this.ambientMat);
    this.rigRoot.add(this.ambientPoints);
  }

  _bindEvents() {
    const el = this.renderer.domElement;

    this._onPointerDown = (e) => {
      if (e.button !== 0) return;
      this._isDragging = true;
      this._lastPointer.x = e.clientX;
      this._lastPointer.y = e.clientY;
      this._pointerDownPos.x = e.clientX;
      this._pointerDownPos.y = e.clientY;
      this._pointerDownAt = performance.now();
    };

    this._onPointerMove = (e) => {
      const rect = el.getBoundingClientRect();
      this.pointerNdc.x = ((e.clientX - rect.left) / Math.max(1, rect.width)) * 2 - 1;
      this.pointerNdc.y = -(((e.clientY - rect.top) / Math.max(1, rect.height)) * 2 - 1);

      if (!this._isDragging) return;
      const dx = e.clientX - this._lastPointer.x;
      const dy = e.clientY - this._lastPointer.y;
      this._lastPointer.x = e.clientX;
      this._lastPointer.y = e.clientY;

      this.targetYaw = Math.max(-0.68, Math.min(0.68, this.targetYaw + dx * 0.0052));
      this.targetPitch = Math.max(-0.38, Math.min(0.38, this.targetPitch + dy * 0.0042));
    };

    this._onPointerUp = (e) => {
      const wasDragging = this._isDragging;
      this._isDragging = false;
      if (!wasDragging || !this.features.touchInteraction || !this.faceOccluder) return;

      const dist = Math.hypot(e.clientX - this._pointerDownPos.x, e.clientY - this._pointerDownPos.y);
      const elapsedMs = performance.now() - this._pointerDownAt;
      if (dist > 6 || elapsedMs > 320) return;

      const rect = el.getBoundingClientRect();
      const ndc = new THREE.Vector2(
        ((e.clientX - rect.left) / Math.max(1, rect.width)) * 2 - 1,
        -(((e.clientY - rect.top) / Math.max(1, rect.height)) * 2 - 1)
      );
      this._raycaster.setFromCamera(ndc, this.camera);
      const hits = this._raycaster.intersectObject(this.faceOccluder, false);
      if (hits.length > 0 && hits[0].uv) {
        const u = hits[0].uv.x;
        const v = 1.0 - hits[0].uv.y;
        const eyeMid = this.matrixUniforms.uEyeMidUv.value;
        const mouthUv = this.matrixUniforms.uMouthUv.value;
        const isPat = v < eyeMid.y - 0.035;
        let zone = 'face';
        if (isPat) {
          zone = 'head';
        } else if (v > mouthUv.y + 0.04) {
          zone = 'chin';
        } else if (u < eyeMid.x - 0.04) {
          zone = 'cheek_left';
        } else if (u > eyeMid.x + 0.04) {
          zone = 'cheek_right';
        }
        const kind = isPat ? 'pat' : 'poke';
        this.triggerInteraction(kind, { uv: { x: u, y: v }, zone });
      }
    };

    this._onWheel = (e) => {
      e.preventDefault();
      this.targetZoom = Math.max(3.1, Math.min(8.2, this.targetZoom + e.deltaY * 0.0025));
    };

    this._onResize = () => {
      const w = this.container.clientWidth || window.innerWidth;
      const h = this.container.clientHeight || window.innerHeight;
      this.camera.aspect = w / h;
      this.camera.updateProjectionMatrix();
      this.renderer.setSize(w, h);
      this.composer.setSize(w, h);
      this.bloomPass.setSize(w, h);
    };

    el.addEventListener('pointerdown', this._onPointerDown);
    window.addEventListener('pointermove', this._onPointerMove);
    window.addEventListener('pointerup', this._onPointerUp);
    el.addEventListener('wheel', this._onWheel, { passive: false });
    window.addEventListener('resize', this._onResize);
  }

  setPortraitData(portraitTex, depthTex, landmarks, aspect = 0.72, faceMetrics = null) {
    if (this._portraitTex) this._portraitTex.dispose();
    if (this._depthTex) this._depthTex.dispose();

    const safeAspect = Math.max(0.38, Math.min(1.5, aspect || 0.72));
    const matrixH = safeAspect < 0.72 ? 3.36 : safeAspect > 1.05 ? 2.68 : 3.16;
    const matrixW = Math.max(1.28, Math.min(3.45, matrixH * safeAspect));
    this.matrixW = matrixW;
    this.matrixH = matrixH;

    this.matrixUniforms.uMatrixSize.value.set(matrixW, matrixH);
    this.matrixUniforms.uAspect.value = matrixW / matrixH;
    this.faceOccluder.scale.set(matrixW / 2.68, matrixH / 3.04, 1);
    if (this.scanPlaneGroup) {
      this.scanPlaneGroup.scale.set(matrixW / 2.68, 1, 1);
    }
    if (this.rigGroup) {
      this.rigGroup.scale.set(Math.max(0.75, matrixW / 2.68), Math.max(0.88, matrixH / 3.04), 1);
    }
    if (this.coreGroup) {
      this.coreGroup.position.set(-(matrixW * 0.38), matrixH * 0.16, -1.38);
    }
    if (this.subtitleMesh) {
      this._layoutSubtitleBoard();
    }
    this._layoutTechLayers();

    this._portraitTex = portraitTex;
    this._depthTex = depthTex;
    this.matrixUniforms.uPortraitTex.value = portraitTex;
    this.matrixUniforms.uDepthTex.value = depthTex;
    if (this.occluderUniforms) {
      this.occluderUniforms.uPortraitTex.value = portraitTex;
    }

    if (landmarks) {
      this.matrixUniforms.uLeftEyeUv.value.set(landmarks.leftEye.x, landmarks.leftEye.y);
      this.matrixUniforms.uRightEyeUv.value.set(landmarks.rightEye.x, landmarks.rightEye.y);
      this.matrixUniforms.uMouthUv.value.set(landmarks.mouth.x, landmarks.mouth.y);
      this.matrixUniforms.uEyeMidUv.value.set(
        (landmarks.leftEye.x + landmarks.rightEye.x) * 0.5,
        (landmarks.leftEye.y + landmarks.rightEye.y) * 0.5
      );
    }
    if (faceMetrics) {
      this.matrixUniforms.uFaceMetrics.value.set(
        faceMetrics.iod || 0.12,
        faceMetrics.cosR ?? 1,
        faceMetrics.sinR ?? 0,
        faceMetrics.mouthToChin || 0.08
      );
    }
    this.triggerScanPulse();
  }

  setTheme(themeKey) {
    const theme = HOLOGRAM_THEMES[themeKey] || HOLOGRAM_THEMES.viki;
    this.params.theme = themeKey;

    this.matrixUniforms.uBaseColor.value.copy(theme.baseColor);
    this.matrixUniforms.uMidColor.value.copy(theme.midColor);
    this.matrixUniforms.uHighlightColor.value.copy(theme.highlightColor);
    this.matrixUniforms.uRimColor.value.copy(theme.rimColor);

    this.corePointUniforms.uColor.value.copy(theme.coreColor);
    this.shellMat.color.copy(theme.coreColor);
    this.ringMat.color.copy(theme.rimColor);
    this.coreSpriteMat.color.copy(theme.coreColor);
    this.frameMat.color.copy(theme.midColor);
    this.emitterMat.color.copy(theme.highlightColor);
    this.curtainMat.color.copy(theme.midColor);
    this.ambientMat.color.copy(theme.rimColor);
    if (this.scanSheetMat) this.scanSheetMat.color.copy(theme.rimColor);
    if (this.scanFrameMat) this.scanFrameMat.color.copy(theme.highlightColor);

    if (this.holopadOuterMat) this.holopadOuterMat.color.copy(theme.midColor);
    if (this.holopadInnerMat) this.holopadInnerMat.color.copy(theme.rimColor);
    if (this.holopadConeMat) this.holopadConeMat.color.copy(theme.midColor);
    if (this.rulerMat) this.rulerMat.color.copy(theme.coreColor);
    if (this.cursorMat) this.cursorMat.color.copy(theme.highlightColor);
    if (this.railSparkMat) this.railSparkMat.color.copy(theme.highlightColor);
    if (this.thinkingRingMat) this.thinkingRingMat.color.copy(theme.highlightColor);
    if (this.listenWaveMat) this.listenWaveMat.color.copy(theme.rimColor);

    this._themeCss = {
      midHex: `#${theme.midColor.getHexString()}`,
      rimHex: `#${theme.rimColor.getHexString()}`,
      hiHex: `#${theme.highlightColor.getHexString()}`,
    };
    this._telemetryAccum = 1.0;
    this._subtitleState.dirty = true;
  }

  setFeatures(flags = {}) {
    Object.assign(this.features, flags || {});
    if (!this.features.presenceState) {
      this.presenceState = 'idle';
    }
    if (!this.features.moodSystem) {
      this.mood = 'calm';
    }
    if (!this.features.spatialSubtitle) {
      this.clearSubtitle();
    }
    if (!this.features.idleChoreography) {
      this.idleDirector.notifyActivity();
    }
  }

  setPresence(state = 'idle') {
    const valid = ['idle', 'listening', 'thinking'];
    const next = valid.includes(state) ? state : 'idle';
    this.presenceState = this.features.presenceState ? next : 'idle';
    this.notifyActivity();
    return this.presenceState;
  }

  setMood(moodKey = 'calm') {
    const key = MOOD_PRESETS[moodKey] ? moodKey : 'calm';
    this.mood = this.features.moodSystem ? key : 'calm';
    this.notifyActivity();
    return this.mood;
  }

  setSubtitle(text = '', opts = {}) {
    if (!this.features.spatialSubtitle) {
      this.clearSubtitle();
      return;
    }
    const clean = String(text || '').trim();
    if (!clean) {
      this.clearSubtitle();
      return;
    }
    const st = this._subtitleState;
    st.text = clean;
    st.speaker = String(opts.speaker || '').trim();
    st.revealed = 0;
    st.timer = 0;
    const durationMs = Number(opts.durationMs);
    if (Number.isFinite(durationMs) && durationMs > 0) {
      const revealSec = Math.max(0.45, (durationMs * 0.78) / 1000);
      st.charRate = Math.max(10, clean.length / revealSec);
      st.holdLeft = Math.max(1.8, durationMs / 1000 + 1.4);
    } else {
      st.charRate = 22;
      st.holdLeft = Math.max(3.2, clean.length * 0.14 + 2.0);
    }
    st.active = true;
    st.dirty = true;
  }

  clearSubtitle() {
    this._subtitleState.active = false;
    this._subtitleState.holdLeft = 0;
  }

  triggerInteraction(type = 'poke', opts = {}) {
    if (!this.features.touchInteraction) return null;
    this.notifyActivity();
    const isPat = type === 'pat';
    const eyeMid = this.matrixUniforms.uEyeMidUv.value;
    const uv = opts.uv || {
      x: isPat ? eyeMid.x : eyeMid.x + 0.08,
      y: isPat ? Math.max(0.08, eyeMid.y - 0.12) : eyeMid.y + 0.08,
    };
    const zone = opts.zone || (isPat ? 'head' : 'cheek');

    this._rippleUv.set(uv.x, uv.y);
    this.matrixUniforms.uRippleUv.value.copy(this._rippleUv);
    this._rippleTime = 0;
    this._rippleKind = isPat ? 1.0 : 0.0;

    if (isPat) {
      this._touchRecoil.x = 0.026;
      this._touchRecoil.y = 0.0;
      this._touchRecoil.z = (Math.random() < 0.5 ? 1 : -1) * 0.018;
    } else {
      const side = uv.x < eyeMid.x ? 1 : -1;
      this._touchRecoil.x = -0.014;
      this._touchRecoil.y = side * 0.032;
      this._touchRecoil.z = side * 0.016;
    }
    this.expressionDirector.triggerTouchReaction(isPat ? 'pat' : 'poke');
    this.onRequestBlink?.();
    const evt = { type: isPat ? 'pat' : 'poke', zone, uv: { x: uv.x, y: uv.y }, ts: Date.now() };
    if (!opts.silent) {
      this.onInteraction?.(evt);
    }
    return evt;
  }

  triggerIdleAction(action = 'random') {
    if (!this.features.idleChoreography) return null;
    return this.idleDirector.triggerAction(action);
  }

  notifyActivity() {
    const woke = this.idleDirector.notifyActivity();
    if (woke) {
      this.triggerScanPulse();
    }
    return woke;
  }

  triggerEntrance(style = 'vortex') {
    if (!this.features.entranceEffect) {
      this.triggerQuickSwitch();
      return 'quick';
    }
    const mode = String(style || 'vortex').toLowerCase();
    this.notifyActivity();
    if (mode === 'print') {
      this._entranceMode = 1;
      this._entranceProgress = 0;
      this.dispersePhase = 0;
      this.disperseValue = 0;
      this.setDispersed(false);
      return 'print';
    }
    if (mode === 'rain') {
      this._entranceMode = 2;
      this._entranceProgress = 0;
      this.dispersePhase = 0;
      this.disperseValue = 0;
      this.setDispersed(false);
      return 'rain';
    }
    this._entranceMode = 0;
    this._entranceProgress = 1.0;
    this.triggerAssembleFromCloud();
    return 'vortex';
  }

  updateParam(key, value) {
    this.params[key] = value;
    if (key === 'reliefDepth') this.matrixUniforms.uReliefDepth.value = value;
    if (key === 'brightness') this.matrixUniforms.uBrightness.value = value;
    if (key === 'bloomStrength') this.bloomPass.strength = value;
    if (key === 'mouthAmp') this.matrixUniforms.uMouthAmp.value = value;
    if (key === 'shardScale') this.matrixUniforms.uShardScale.value = value;
  }

  triggerScanPulse() {
    this.scanProgress = 0;
  }

  setDispersed(dispersed) {
    this.disperseTarget = dispersed ? 1.0 : 0.0;
    if (typeof this.onDisperseChange === 'function') {
      this.onDisperseChange(Boolean(dispersed));
    }
  }

  toggleDisperse() {
    const next = this.disperseTarget < 0.5;
    this.setDispersed(next);
    return next;
  }

  triggerAssembleFromCloud() {
    this.dispersePhase = 1.0;
    this.disperseValue = 1.0;
    this.setDispersed(false);
  }

  triggerQuickSwitch() {
    this.dispersePhase = 0.56;
    this.disperseValue = 0.56;
    this.setDispersed(false);
  }

  resetCamera() {
    this.targetYaw = 0;
    this.targetPitch = 0.02;
    this.targetZoom = 5.65;
  }

  render(dt, elapsed, speechState) {
    const safeDt = Math.min(0.05, Math.max(0.001, dt));
    const isSpeaking = Boolean(speechState?.isSpeaking);

    // 1. Presence state blends (listening / thinking)
    const targetListen = this.features.presenceState && this.presenceState === 'listening' && !isSpeaking ? 1 : 0;
    const targetThink = this.features.presenceState && this.presenceState === 'thinking' && !isSpeaking ? 1 : 0;
    const presSmooth = 1 - Math.exp(-safeDt * 5.2);
    this._listenBlend += (targetListen - this._listenBlend) * presSmooth;
    this._thinkBlend += (targetThink - this._thinkBlend) * presSmooth;

    // 2. Mood blend & holographic particle/aura targets (zero facial distortion)
    const moodCfg = (this.features.moodSystem ? MOOD_PRESETS[this.mood] : null) || MOOD_PRESETS.calm;
    const moodSmooth = 1 - Math.exp(-safeDt * 4.2);
    this._moodState.tint.lerp(moodCfg.tint, moodSmooth);
    this._moodState.tintMix += (moodCfg.tintMix - this._moodState.tintMix) * moodSmooth;
    this._moodState.rimGlow += (moodCfg.rimGlow - this._moodState.rimGlow) * moodSmooth;
    this._moodState.breathDepth += (moodCfg.breathDepth - this._moodState.breathDepth) * moodSmooth;
    this._moodState.particleSpeed += (moodCfg.particleSpeed - this._moodState.particleSpeed) * moodSmooth;
    this._moodState.heartbeat += (moodCfg.heartbeat - this._moodState.heartbeat) * moodSmooth;
    this._moodState.coreBoost += (moodCfg.coreBoost - this._moodState.coreBoost) * moodSmooth;
    this._moodState.bloomBoost += (moodCfg.bloomBoost - this._moodState.bloomBoost) * moodSmooth;

    // Double-beat organic heartbeat luminescence (lub-dub wave)
    const hbCycle = (elapsed * 1.12) % 1.0;
    const lub = Math.exp(-Math.pow((hbCycle - 0.12) / 0.055, 2));
    const dub = Math.exp(-Math.pow((hbCycle - 0.28) / 0.07, 2)) * 0.65;
    const heartbeatPulse = (lub + dub) * this._moodState.heartbeat;

    // 3. Idle choreography & low-power doze
    const isBusy =
      isSpeaking ||
      this._isDragging ||
      this.disperseTarget > 0.5 ||
      this._listenBlend > 0.25 ||
      this._thinkBlend > 0.25;
    const idle = this.idleDirector.update(safeDt, {
      enabled: Boolean(this.features.idleChoreography),
      isBusy,
    });
    if (idle.requestBlink) {
      this.onRequestBlink?.();
    }
    if (idle.isDozing !== this._lastIdleDozing) {
      this._lastIdleDozing = idle.isDozing;
      this.onDozeChange?.(idle.isDozing);
    }

    // 3b. Saccadic gaze & FACS micro-expression director
    const expr = this.expressionDirector.update(safeDt, elapsed, {
      mood: this.mood,
      moodEnabled: Boolean(this.features.moodSystem),
      presence: this.features.presenceState ? this.presenceState : 'idle',
      isSpeaking,
      pointerNdc: this.pointerNdc,
      gazeFollow: Boolean(this.params.gazeFollow),
      dozeBlend: idle.dozeBlend,
      speechState,
      expressionAmp: this.params.expressionAmp,
    });
    if (expr.requestBlink) {
      this.onRequestBlink?.();
    }

    // 4. Touch ripple & entrance progression
    if (this._rippleTime >= 0) {
      this._rippleTime += safeDt * 1.15;
      if (this._rippleTime > 1.38) {
        this._rippleTime = -1;
      }
    }
    if (this._entranceProgress < 1.0) {
      const entSpeed = this._entranceMode === 1 ? 0.58 : 0.68;
      this._entranceProgress = Math.min(1.0, this._entranceProgress + safeDt * entSpeed);
    }

    // Scan wave progression
    if (this.scanProgress >= 0) {
      this.scanProgress += safeDt * 0.78;
      if (this.scanProgress > 1.15) {
        this.scanProgress = -1;
      }
    }

    // Particle dispersion / vortex coalesce progression
    const prevPhase = this.dispersePhase;
    if (Math.abs(this.disperseTarget - this.dispersePhase) > 0.0005) {
      const speed = this.disperseTarget < this.dispersePhase ? 0.46 : 0.62;
      const step = safeDt * speed;
      if (this.disperseTarget > this.dispersePhase) {
        this.dispersePhase = Math.min(this.disperseTarget, this.dispersePhase + step);
      } else {
        this.dispersePhase = Math.max(this.disperseTarget, this.dispersePhase - step);
      }
      if (prevPhase > 0.08 && this.dispersePhase <= 0.08 && this.disperseTarget === 0) {
        this.triggerScanPulse();
      }
    }
    const d = this.dispersePhase;
    const e = d * d * (3 - 2 * d);
    this.disperseValue = e;

    const effectiveDisperse = Math.max(e, idle.dozeBlend * 0.24);
    const energy = speechState?.speechEnergy || 0;
    const corePower =
      this.params.coreEnergy *
      (1.0 + energy * 0.9 + effectiveDisperse * 0.45 + this._thinkBlend * 0.75 + this._listenBlend * 0.28 + this._moodState.coreBoost);

    // Modulated breathing curve
    this._breathPhase += safeDt * moodCfg.breathRate * 1.15;
    const baseBreath = Math.sin(this._breathPhase) * 0.5 + Math.sin(this._breathPhase * 2.0) * 0.15;
    const combinedBreath = baseBreath + idle.breathExtra;

    // Update matrix & occluder shader uniforms
    const u = this.matrixUniforms;
    u.uTime.value = elapsed;
    u.uJawOpen.value = speechState?.jawOpen || 0;
    u.uMouthWide.value = speechState?.mouthWide || 0;
    u.uMouthRound.value = speechState?.mouthRound || 0;
    u.uMouthPress.value = speechState?.mouthPress || 0;
    u.uSpeechEnergy.value = energy;
    u.uSpeechWave.value = speechState?.speechWave || 0;
    u.uAccentPulse.value = speechState?.accentPulse || 0;
    u.uBlink.value = speechState?.blink || 0;
    u.uBreath.value = combinedBreath;
    u.uScanProgress.value = this.scanProgress;
    u.uDisperse.value = effectiveDisperse;
    u.uBrightness.value = this.params.brightness * (1.0 - idle.dozeBlend * 0.16);
    u.uMoodTint.value.copy(this._moodState.tint);
    u.uMoodMix.value = this._moodState.tintMix;
    u.uBreathDepth.value = this._moodState.breathDepth;
    u.uMoodRimGlow.value = this._moodState.rimGlow;
    u.uHeartbeatPulse.value = heartbeatPulse;
    u.uListening.value = this._listenBlend;
    u.uRippleTime.value = this._rippleTime;
    u.uRippleKind.value = this._rippleKind;
    u.uThinking.value = this._thinkBlend;
    u.uEntranceMode.value = this._entranceMode;
    u.uEntranceProgress.value = this._entranceProgress;
    u.uGazeShift.value.set(expr.gazeX, expr.gazeY);
    u.uBrowLift.value = expr.browLift;
    u.uBrowAsym.value = expr.browAsym;
    u.uEyeSquint.value = expr.eyeSquint;
    u.uUpperLid.value = expr.upperLid;
    u.uMouthSmile.value = expr.mouthSmile;
    u.uMouthSmirk.value = expr.mouthSmirk;
    u.uCheekBlush.value = expr.cheekBlush;
    if (this.occluderUniforms) {
      this.occluderUniforms.uDisperse.value = effectiveDisperse;
      this.occluderUniforms.uEntranceMode.value = this._entranceMode;
      this.occluderUniforms.uEntranceProgress.value = this._entranceProgress;
    }

    // Subtle bloom breathing synced with mood & heartbeat
    this.bloomPass.strength = Math.max(
      0.1,
      Math.min(1.35, this.params.bloomStrength + this._moodState.bloomBoost + heartbeatPulse * 0.08)
    );

    // Continuous up-and-down optical light scanner
    let currentScanY = 0.5;
    if (this.params.loopScan && this.params.scanIntensity > 0.01) {
      this.loopScanPhase += safeDt * this.params.scanSpeed * 1.25;
      const scanY = 0.5 - 0.44 * Math.cos(this.loopScanPhase);
      const scanDir = Math.sin(this.loopScanPhase);
      currentScanY = scanY;

      u.uLoopScanY.value = scanY;
      u.uLoopScanDir.value = scanDir;
      u.uLoopScanStrength.value = this.params.scanIntensity;

      this.scanPlaneGroup.visible = true;
      this.scanPlaneGroup.position.y = (0.5 - scanY) * this.matrixH;
      const pulse = 0.85 + 0.15 * Math.sin(elapsed * 4.0);
      this.scanSheetMat.opacity = Math.min(0.42, 0.22 * this.params.scanIntensity * pulse);
      this.scanFrameMat.opacity = Math.min(0.7, 0.38 * this.params.scanIntensity * pulse);
    } else {
      u.uLoopScanStrength.value = 0;
      this.scanPlaneGroup.visible = false;
    }

    // Brief holographic signal micro-glitch
    let glitchAmt = 0;
    if (this.params.microGlitch) {
      if (elapsed >= this.nextGlitchAt && this.glitchTimer <= 0) {
        this.glitchTimer = 0.11;
        this.glitchBandY = 0.15 + Math.random() * 0.7;
        this.nextGlitchAt = elapsed + 4.5 + Math.random() * 4.2;
      }
      if (this.glitchTimer > 0) {
        this.glitchTimer -= safeDt;
        glitchAmt = Math.sin(Math.max(0, this.glitchTimer / 0.11) * Math.PI);
      }
    } else {
      this.glitchTimer = 0;
    }
    u.uGlitchAmt.value = glitchAmt;
    u.uGlitchBandY.value = this.glitchBandY;

    // 3D Tech Layers: holopad rings, side elevation cursors, ascending rail sparks, telemetry wings
    if (this.techGroup) {
      this.techGroup.visible = Boolean(this.params.showTechHud);
      if (this.techGroup.visible) {
        const ringSpeed = 1.0 + energy * 2.4 + this._listenBlend * 0.9 + this._thinkBlend * 1.4;
        this.holopadOuter.rotation.z += safeDt * 0.14 * ringSpeed;
        this.holopadInner.rotation.z -= safeDt * 0.24 * ringSpeed;
        this.holopadConeMat.opacity = Math.min(0.28, 0.11 + energy * 0.10 + this._listenBlend * 0.07);

        if (this.listenWaveRing && this.listenWaveMat) {
          this.listenWaveRing.visible = this._listenBlend > 0.02;
          if (this.listenWaveRing.visible) {
            this._listenPulsePhase = (this._listenPulsePhase + safeDt * 0.72) % 1.0;
            const s = 0.65 + this._listenPulsePhase * 1.05;
            this.listenWaveRing.scale.set(s, s, 1);
            this.listenWaveMat.opacity =
              Math.sin(this._listenPulsePhase * Math.PI) * 0.55 * this._listenBlend;
          }
        }

        const cursorY = (0.5 - currentScanY) * this.matrixH;
        this.scanCursorL.position.y = cursorY;
        this.scanCursorR.position.y = cursorY;
        const showCursors = this.params.loopScan && this.params.scanIntensity > 0.01;
        this.scanCursorL.visible = showCursors;
        this.scanCursorR.visible = showCursors;

        const railX = this.matrixW * 0.5 + 0.14;
        const railH = this.matrixH * 1.04;
        const posAttr = this.railSparks.geometry.getAttribute('position');
        for (let i = 0; i < this._sparkMeta.length; i++) {
          const sp = this._sparkMeta[i];
          sp.phase = (sp.phase + safeDt * sp.speed * (1.0 + energy * 0.9)) % 1.0;
          const sx = (sp.rail === 0 || sp.rail === 2 ? -1 : 1) * railX;
          const sz = sp.rail < 2 ? -0.45 : 0.35;
          const sy = (sp.phase - 0.5) * railH;
          posAttr.setXYZ(i, sx, sy, sz);
        }
        posAttr.needsUpdate = true;

        this.waveWing.position.y = this.matrixH * 0.22 + Math.sin(elapsed * 1.1) * 0.025;
        this.neuralWing.position.y = -this.matrixH * 0.22 + Math.cos(elapsed * 0.95) * 0.025;

        this._telemetryAccum += safeDt;
        if (this._telemetryAccum >= 0.065) {
          this._telemetryAccum = 0;
          this._drawTelemetryCanvases(elapsed, speechState, currentScanY);
        }
      }
    }

    // Neural sphere animation (glides softly to chamber center when dispersed)
    this.coreGroup.visible = Boolean(this.params.showCore) && this.params.coreEnergy > 0.01;
    if (this.coreGroup.visible) {
      const normalX = -(this.matrixW * 0.38);
      const normalY = this.matrixH * 0.16;
      const normalZ = -1.38;
      this.coreGroup.position.set(
        normalX * (1 - e),
        normalY + (0.06 - normalY) * e,
        normalZ + (-0.35 - normalZ) * e
      );

      this.corePointUniforms.uTime.value = elapsed;
      this.corePointUniforms.uEnergy.value = corePower;
      const spinMul = 1.0 + energy * 2.2 + e * 0.8 + this._thinkBlend * 2.6 + this._listenBlend * 0.6;
      this.coreGroup.rotation.y += safeDt * 0.26 * spinMul;
      this.coreGroup.rotation.x = Math.sin(elapsed * 0.45) * 0.12;
      this.orbitRing1.rotation.z += safeDt * 0.42 * spinMul;
      this.orbitRing2.rotation.y -= safeDt * 0.34 * spinMul;
      if (this.thinkingRing && this.thinkingRingMat) {
        const showThink = this._thinkBlend > 0.02;
        this.thinkingRing.visible = showThink;
        this.thinkingRing.rotation.z += safeDt * 1.45;
        this.thinkingRing.rotation.x += safeDt * 0.55;
        if (this.thinkingRingInner) {
          this.thinkingRingInner.visible = showThink;
          this.thinkingRingInner.rotation.z -= safeDt * 1.85;
          this.thinkingRingInner.rotation.y += safeDt * 0.72;
        }
        this.thinkingRingMat.opacity = this._thinkBlend * 0.68 * this.params.coreEnergy;
      }
      const spriteScale = 1.45 + energy * 0.34 + e * 0.28 + this._thinkBlend * 0.26 + Math.sin(elapsed * 2.4) * 0.06;
      this.coreSprite.scale.set(spriteScale, spriteScale, 1);
      this.coreSpriteMat.opacity = Math.min(0.65, (0.26 + energy * 0.18 + e * 0.16 + this._thinkBlend * 0.18) * this.params.coreEnergy);
      this.shellMat.opacity = Math.min(0.32, (0.07 + energy * 0.10 + e * 0.06 + this._thinkBlend * 0.10) * this.params.coreEnergy);
      this.ringMat.opacity = Math.min(0.50, (0.22 + energy * 0.14 + this._thinkBlend * 0.15) * this.params.coreEnergy);
    }

    // 3D Spatial Subtitle Board update
    if (this.subtitleMesh && this.subtitleMat) {
      const sub = this._subtitleState;
      if (this.features.spatialSubtitle && sub.active) {
        sub.alpha = Math.min(1.0, sub.alpha + safeDt * 4.5);
        if (sub.revealed < sub.text.length) {
          sub.timer += safeDt * sub.charRate;
          const nextRev = Math.min(sub.text.length, Math.floor(sub.timer));
          if (nextRev !== sub.revealed) {
            sub.revealed = nextRev;
            sub.dirty = true;
          }
        }
        sub.holdLeft -= safeDt;
        if (sub.holdLeft <= 0 && !isSpeaking) {
          sub.active = false;
        }
      } else {
        sub.alpha = Math.max(0.0, sub.alpha - safeDt * 3.8);
      }

      this.subtitleMesh.visible = sub.alpha > 0.01 && Boolean(this.features.spatialSubtitle);
      if (this.subtitleMesh.visible) {
        this._layoutSubtitleBoard();
        this._drawSubtitleCanvas(elapsed);
        this.subtitleMat.opacity = sub.alpha * 0.94;
      }
    }

    // Decay touch spring recoil
    const recoilDecay = Math.exp(-safeDt * 6.5);
    this._touchRecoil.x *= recoilDecay;
    this._touchRecoil.y *= recoilDecay;
    this._touchRecoil.z *= recoilDecay;

    // Ambient shards drift (energized by mood particleSpeed & thinking state)
    const pRate = this._moodState.particleSpeed + this._thinkBlend * 1.1;
    this.ambientPoints.rotation.y += safeDt * 0.025 * pRate;
    this.ambientPoints.position.y = Math.sin(elapsed * 0.45 * Math.min(1.6, pRate)) * 0.055;

    // Smooth camera orbit + subtle ambient drift
    const smooth = 1 - Math.exp(-safeDt * 7.5);
    this.yaw += (this.targetYaw - this.yaw) * smooth;
    this.pitch += (this.targetPitch - this.pitch) * smooth;
    this.zoom += (this.targetZoom - this.zoom) * smooth;

    const autoDriftY = Math.sin(elapsed * 0.42) * 0.028;
    const autoDriftX = Math.cos(elapsed * 0.33) * 0.012;
    const gazeYaw = this.params.gazeFollow ? this.pointerNdc.x * 0.052 : 0;
    const gazePitch = this.params.gazeFollow ? this.pointerNdc.y * 0.032 : 0;

    this.rigRoot.rotation.y = this.yaw + autoDriftY;
    this.rigRoot.rotation.x = this.pitch + autoDriftX;

    // Distortion-free rigid micro-parallax on headGroup
    this.headGroup.position.z = this._listenBlend * 0.09;
    const rawRotY = (speechState?.headNodY || 0) + gazeYaw * 0.75 + idle.yaw + this._touchRecoil.y;
    const rawRotX = (speechState?.headNodX || 0) - gazePitch * 0.75 + idle.pitch + this._touchRecoil.x;
    const rawRotZ = (speechState?.headTiltZ || 0) + idle.tiltZ + this._touchRecoil.z;
    this.headGroup.rotation.y = Math.max(-0.045, Math.min(0.045, rawRotY));
    this.headGroup.rotation.x = Math.max(-0.032, Math.min(0.032, rawRotX));
    this.headGroup.rotation.z = Math.max(-0.020, Math.min(0.020, rawRotZ));

    this.camera.position.z = this.zoom;
    this.holoPostPass.uniforms.uTime.value = elapsed;
    this.holoPostPass.uniforms.uSpeechEnergy.value = energy;
    this.holoPostPass.uniforms.uGlitch.value = glitchAmt;

    this.composer.render();
  }

  dispose() {
    const el = this.renderer.domElement;
    el.removeEventListener('pointerdown', this._onPointerDown);
    window.removeEventListener('pointermove', this._onPointerMove);
    window.removeEventListener('pointerup', this._onPointerUp);
    el.removeEventListener('wheel', this._onWheel);
    window.removeEventListener('resize', this._onResize);

    if (this._portraitTex) this._portraitTex.dispose();
    if (this._depthTex) this._depthTex.dispose();
    this.renderer.dispose();
  }
}
