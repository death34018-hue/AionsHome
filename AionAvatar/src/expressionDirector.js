function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

function lerp(a, b, t) {
  return a + (b - a) * t;
}

const MOOD_FACS = {
  calm: { browLift: 0.0, browAsym: 0.0, eyeSquint: 0.05, upperLid: 0.07, mouthSmile: 0.04, mouthSmirk: 0.0, cheekBlush: 0.0 },
  gentle: { browLift: 0.26, browAsym: 0.0, eyeSquint: 0.50, upperLid: 0.04, mouthSmile: 0.52, mouthSmirk: 0.0, cheekBlush: 0.16 },
  shy: { browLift: 0.20, browAsym: -0.10, eyeSquint: 0.36, upperLid: 0.15, mouthSmile: 0.18, mouthSmirk: 0.0, cheekBlush: 0.65 },
  serious: { browLift: -0.42, browAsym: 0.0, eyeSquint: 0.18, upperLid: 0.04, mouthSmile: -0.18, mouthSmirk: 0.0, cheekBlush: 0.0 },
  playful: { browLift: 0.14, browAsym: 0.62, eyeSquint: 0.28, upperLid: 0.18, mouthSmile: 0.20, mouthSmirk: 0.66, cheekBlush: 0.08 },
  alert: { browLift: -0.34, browAsym: 0.0, eyeSquint: 0.0, upperLid: -0.26, mouthSmile: -0.22, mouthSmirk: 0.0, cheekBlush: 0.0 },
};

const TEXT_CUE_FACS = {
  question: { browLift: 0.28, browAsym: 0.22, eyeSquint: 0.06, upperLid: -0.06, mouthSmile: 0.05, mouthSmirk: 0.0, cheekBlush: 0.0 },
  playful: { browLift: 0.12, browAsym: 0.48, eyeSquint: 0.22, upperLid: 0.10, mouthSmile: 0.16, mouthSmirk: 0.52, cheekBlush: 0.05 },
  gentle: { browLift: 0.18, browAsym: 0.0, eyeSquint: 0.38, upperLid: 0.02, mouthSmile: 0.38, mouthSmirk: 0.0, cheekBlush: 0.12 },
  thoughtful: { browLift: -0.16, browAsym: 0.10, eyeSquint: 0.14, upperLid: 0.12, mouthSmile: -0.06, mouthSmirk: 0.0, cheekBlush: 0.0 },
};

const SOCIAL_TRIANGLE = [
  { x: -0.11, y: 0.05 },
  { x: 0.11, y: 0.05 },
  { x: 0.0, y: -0.07 },
  { x: 0.0, y: 0.0 },
];

/**
 * Coordinates ballistic ocular micro-saccades, contextual gaze focus,
 * and sub-millimeter FACS micro-expressions without distorting portrait geometry.
 */
export class ExpressionDirector {
  constructor() {
    this._saccadeX = 0;
    this._saccadeY = 0;
    this._nextSaccadeAt = 1.1;
    this._lastTargetX = 0;
    this._lastTargetY = 0;

    this._thinkSide = 1;
    this._wasThinking = false;

    this._shyTimer = 2.4;
    this._shyAvertRemaining = 0;
    this._shyDir = 1;

    this._touchReaction = null; // { type, timer, duration }

    this.state = {
      gazeX: 0,
      gazeY: 0,
      browLift: 0,
      browAsym: 0,
      eyeSquint: 0.05,
      upperLid: 0.07,
      mouthSmile: 0.04,
      mouthSmirk: 0,
      cheekBlush: 0,
      requestBlink: false,
    };
  }

  /**
   * Triggers a decaying facial micro-reaction when the user pokes or pats the avatar.
   */
  triggerTouchReaction(type = 'poke') {
    const isPat = type === 'pat';
    this._touchReaction = {
      type: isPat ? 'pat' : 'poke',
      timer: 0,
      duration: isPat ? 1.85 : 1.65,
    };
  }

  update(
    dt,
    elapsed,
    {
      mood = 'calm',
      moodEnabled = true,
      presence = 'idle',
      isSpeaking = false,
      pointerNdc = { x: 0, y: 0 },
      gazeFollow = true,
      dozeBlend = 0,
      speechState = null,
      expressionAmp = 1.0,
    } = {}
  ) {
    const safeDt = Math.min(0.05, Math.max(0.001, dt || 0.016));
    const amp = clamp(Number(expressionAmp) || 0, 0, 1.6);
    let requestBlink = false;

    // 1. Ballistic social-triangle saccades
    if (elapsed >= this._nextSaccadeAt) {
      const pt = SOCIAL_TRIANGLE[Math.floor(Math.random() * SOCIAL_TRIANGLE.length)];
      this._saccadeX = pt.x + (Math.random() - 0.5) * 0.05;
      this._saccadeY = pt.y + (Math.random() - 0.5) * 0.04;
      this._nextSaccadeAt = elapsed + 0.85 + Math.random() * 1.75;
    }

    // 2. Context-aware gaze target
    let targetGazeX = this._saccadeX;
    let targetGazeY = this._saccadeY;

    if (gazeFollow && pointerNdc) {
      targetGazeX += clamp(pointerNdc.x || 0, -1, 1) * 0.62;
      targetGazeY += clamp(pointerNdc.y || 0, -1, 1) * 0.50;
    }

    const isThinking = presence === 'thinking' && !isSpeaking;
    if (isThinking) {
      if (!this._wasThinking) {
        this._thinkSide = Math.random() < 0.5 ? -1 : 1;
      }
      targetGazeX = this._thinkSide * 0.56 + this._saccadeX * 0.35;
      targetGazeY = 0.36 + this._saccadeY * 0.3;
    } else if (this._wasThinking && isSpeaking) {
      // Snap eyes back to listener on speech onset with a natural focus blink
      targetGazeX = gazeFollow && pointerNdc ? clamp(pointerNdc.x || 0, -1, 1) * 0.35 : 0;
      targetGazeY = 0;
      requestBlink = true;
    }
    this._wasThinking = isThinking;

    const effMood = moodEnabled && MOOD_FACS[mood] ? mood : 'calm';

    if (effMood === 'shy' && moodEnabled) {
      if (this._shyAvertRemaining > 0) {
        this._shyAvertRemaining -= safeDt;
        targetGazeX = this._shyDir * 0.48;
        targetGazeY = -0.34;
      } else {
        this._shyTimer -= safeDt;
        if (this._shyTimer <= 0) {
          this._shyAvertRemaining = 1.3;
          this._shyTimer = 3.5 + Math.random() * 2.5;
          this._shyDir = Math.random() < 0.5 ? -1 : 1;
        }
      }
    } else {
      this._shyAvertRemaining = 0;
    }

    if (effMood === 'playful' && !isSpeaking && !isThinking) {
      targetGazeX += 0.22;
      targetGazeY += 0.06;
    }

    if (dozeBlend > 0.25) {
      targetGazeX = lerp(targetGazeX, 0, dozeBlend * 0.8);
      targetGazeY = lerp(targetGazeY, -0.22, dozeBlend * 0.8);
    }

    targetGazeX = clamp(targetGazeX * amp, -1, 1);
    targetGazeY = clamp(targetGazeY * amp, -1, 1);

    const gazeJump = Math.hypot(targetGazeX - this._lastTargetX, targetGazeY - this._lastTargetY);
    if (gazeJump > 0.52 && Math.random() < 0.35) {
      requestBlink = true;
    }
    this._lastTargetX = targetGazeX;
    this._lastTargetY = targetGazeY;

    // Fast ballistic saccadic fixation
    const gazeSmooth = 1 - Math.exp(-safeDt * 24.0);
    this.state.gazeX = lerp(this.state.gazeX, targetGazeX, gazeSmooth);
    this.state.gazeY = lerp(this.state.gazeY, targetGazeY, gazeSmooth);

    // 3. Base FACS preset + semantic cue + touch + speech prosody
    const base = MOOD_FACS[effMood];
    let tBrowLift = base.browLift;
    let tBrowAsym = base.browAsym;
    let tEyeSquint = base.eyeSquint;
    let tUpperLid = base.upperLid;
    let tMouthSmile = base.mouthSmile;
    let tMouthSmirk = base.mouthSmirk;
    let tCheekBlush = base.cheekBlush;

    if (isThinking) {
      tBrowLift -= 0.16;
      tEyeSquint += 0.08;
    } else if (presence === 'listening' && !isSpeaking) {
      tBrowLift += 0.12;
      tUpperLid -= 0.06;
    }

    const textCue = speechState?.textCue;
    if (effMood === 'calm' && textCue && TEXT_CUE_FACS[textCue.kind]) {
      const cue = TEXT_CUE_FACS[textCue.kind];
      const w = clamp(textCue.weight ?? 0.85, 0, 1);
      tBrowLift += cue.browLift * w;
      tBrowAsym += cue.browAsym * w;
      tEyeSquint += cue.eyeSquint * w;
      tUpperLid += cue.upperLid * w;
      tMouthSmile += cue.mouthSmile * w;
      tMouthSmirk += cue.mouthSmirk * w;
      tCheekBlush += cue.cheekBlush * w;
    }

    if (this._touchReaction) {
      this._touchReaction.timer += safeDt;
      const u = clamp(this._touchReaction.timer / this._touchReaction.duration, 0, 1);
      const env = Math.sin(u * Math.PI) * (1.0 - u * 0.32);
      if (this._touchReaction.type === 'poke') {
        tBrowLift += -0.28 * env;
        tBrowAsym += 0.58 * env;
        tEyeSquint += 0.32 * env;
        tMouthSmirk += 0.48 * env;
      } else {
        tBrowLift += 0.15 * env;
        tEyeSquint += 0.52 * env;
        tUpperLid += 0.26 * env;
        tMouthSmile += 0.38 * env;
        tCheekBlush += 0.32 * env;
      }
      if (u >= 1) {
        this._touchReaction = null;
      }
    }

    // Conversational prosody accent on eyebrows
    const accent = clamp(speechState?.accentPulse || 0, 0, 1);
    tBrowLift += accent * 0.28;

    // Gentle attenuation of smile/smirk during wide jaw articulation
    const jawAtten = 1.0 - clamp(speechState?.jawOpen || 0, 0, 1) * 0.42;
    tMouthSmile *= jawAtten;
    tMouthSmirk *= jawAtten;

    // Scale micro-expressions by user expression amplitude & merge doze relaxation
    tBrowLift = clamp(tBrowLift * amp, -1, 1);
    tBrowAsym = clamp(tBrowAsym * amp, -1, 1);
    tEyeSquint = clamp(tEyeSquint * amp, 0, 1);
    tUpperLid = clamp(lerp(tUpperLid * amp, 0.58, dozeBlend), -0.45, 0.75);
    tMouthSmile = clamp(tMouthSmile * amp, -0.5, 1.0);
    tMouthSmirk = clamp(tMouthSmirk * amp, -0.8, 1.0);
    tCheekBlush = clamp(tCheekBlush * amp, 0, 1);

    const facsSmooth = 1 - Math.exp(-safeDt * 8.5);
    this.state.browLift = lerp(this.state.browLift, tBrowLift, facsSmooth);
    this.state.browAsym = lerp(this.state.browAsym, tBrowAsym, facsSmooth);
    this.state.eyeSquint = lerp(this.state.eyeSquint, tEyeSquint, facsSmooth);
    this.state.upperLid = lerp(this.state.upperLid, tUpperLid, facsSmooth);
    this.state.mouthSmile = lerp(this.state.mouthSmile, tMouthSmile, facsSmooth);
    this.state.mouthSmirk = lerp(this.state.mouthSmirk, tMouthSmirk, facsSmooth);
    this.state.cheekBlush = lerp(this.state.cheekBlush, tCheekBlush, facsSmooth);
    this.state.requestBlink = requestBlink;

    return this.state;
  }
}
