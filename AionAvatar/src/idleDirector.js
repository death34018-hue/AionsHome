const MICRO_GESTURES = ['glance', 'sigh', 'nod', 'tilt'];

function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

function lerp(a, b, t) {
  return a + (b - a) * t;
}

/**
 * Generates subtle, lifelike idle choreography (glances, sighs, nods, head tilts)
 * plus a gentle low-power semi-dispersed doze state after prolonged quiet time.
 */
export class IdleChoreographyDirector {
  constructor() {
    this.idleTime = 0;
    this.nextGestureAt = 12 + Math.random() * 8;
    this.dozeThreshold = 75;

    this.dozeTarget = 0;
    this.dozeBlend = 0;

    this.activeGesture = null; // { type, elapsed, duration, dir }
    this._yaw = 0;
    this._pitch = 0;
    this._tiltZ = 0;
    this._breathExtra = 0;
    this._blinkQueued = false;
  }

  notifyActivity() {
    this.idleTime = 0;
    this.nextGestureAt = 12 + Math.random() * 10;
    const wasDozing = this.dozeTarget > 0.5 || this.dozeBlend > 0.08;
    this.dozeTarget = 0;
    if (this.activeGesture && this.activeGesture.type === 'doze') {
      this.activeGesture = null;
    }
    return wasDozing;
  }

  triggerAction(action = 'random') {
    const act = String(action || 'random').toLowerCase();
    if (act === 'doze') {
      this.dozeTarget = 1;
      this.activeGesture = null;
      return 'doze';
    }
    if (act === 'wake') {
      this.notifyActivity();
      this._blinkQueued = true;
      return 'wake';
    }
    if (act === 'toggledoze' || act === 'toggle_doze') {
      if (this.dozeTarget > 0.5) {
        return this.triggerAction('wake');
      }
      return this.triggerAction('doze');
    }

    const type =
      act === 'random'
        ? MICRO_GESTURES[Math.floor(Math.random() * MICRO_GESTURES.length)]
        : MICRO_GESTURES.includes(act)
          ? act
          : 'glance';

    this.dozeTarget = 0;
    this.idleTime = 0;
    const durations = { glance: 3.1, sigh: 2.6, nod: 1.5, tilt: 2.4 };
    this.activeGesture = {
      type,
      elapsed: 0,
      duration: durations[type] || 2.4,
      dir: Math.random() < 0.5 ? -1 : 1,
    };
    if (type === 'glance' || type === 'sigh') {
      this._blinkQueued = true;
    }
    return type;
  }

  update(dt, { enabled = true, isBusy = false } = {}) {
    const safeDt = Math.min(0.05, Math.max(0.001, dt || 0.016));
    let requestBlink = this._blinkQueued;
    this._blinkQueued = false;

    if (!enabled) {
      this.dozeTarget = 0;
      this.activeGesture = null;
      this.idleTime = 0;
      const decay = 1 - Math.exp(-safeDt * 6.0);
      this._yaw = lerp(this._yaw, 0, decay);
      this._pitch = lerp(this._pitch, 0, decay);
      this._tiltZ = lerp(this._tiltZ, 0, decay);
      this._breathExtra = lerp(this._breathExtra, 0, decay);
      this.dozeBlend = lerp(this.dozeBlend, 0, decay);
      return {
        yaw: this._yaw,
        pitch: this._pitch,
        tiltZ: this._tiltZ,
        breathExtra: this._breathExtra,
        dozeBlend: this.dozeBlend,
        requestBlink: false,
        activeGesture: null,
        isDozing: false,
      };
    }

    if (isBusy) {
      this.idleTime = 0;
      this.dozeTarget = 0;
      this.activeGesture = null;
    } else {
      this.idleTime += safeDt;
      if (!this.activeGesture && this.dozeTarget < 0.5 && this.idleTime >= this.nextGestureAt) {
        this.triggerAction('random');
        this.nextGestureAt = this.idleTime + 12 + Math.random() * 10;
      }
      if (this.idleTime >= this.dozeThreshold && this.dozeTarget < 0.5) {
        this.dozeTarget = 1;
        this.activeGesture = null;
      }
    }

    let targetYaw = 0;
    let targetPitch = 0;
    let targetTiltZ = 0;
    let targetBreath = 0;

    if (this.activeGesture) {
      const g = this.activeGesture;
      g.elapsed += safeDt;
      const u = clamp(g.elapsed / Math.max(0.1, g.duration), 0, 1);
      const env = Math.sin(u * Math.PI);

      if (g.type === 'glance') {
        targetYaw = g.dir * 0.032 * env;
        targetPitch = -0.008 * Math.sin(u * Math.PI * 2) * 0.5;
        targetTiltZ = g.dir * 0.008 * env;
      } else if (g.type === 'sigh') {
        targetBreath = Math.sin(u * Math.PI) * 1.15;
        targetPitch = 0.018 * env;
        targetTiltZ = 0;
      } else if (g.type === 'nod') {
        targetPitch = Math.sin(u * Math.PI * 2.0) * 0.026 * env;
      } else if (g.type === 'tilt') {
        targetTiltZ = g.dir * 0.024 * env;
        targetYaw = -g.dir * 0.012 * env;
      }

      if (u >= 1) {
        this.activeGesture = null;
      }
    }

    // Gentle breath settling when dozing (no awkward head droop)
    if (this.dozeBlend > 0.05) {
      targetPitch += this.dozeBlend * 0.014;
    }

    const smooth = 1 - Math.exp(-safeDt * 4.5);
    this._yaw = lerp(this._yaw, targetYaw, smooth);
    this._pitch = lerp(this._pitch, targetPitch, smooth);
    this._tiltZ = lerp(this._tiltZ, targetTiltZ, smooth);
    this._breathExtra = lerp(this._breathExtra, targetBreath, smooth);

    const dozeSpeed = this.dozeTarget > this.dozeBlend ? 0.65 : 2.8;
    this.dozeBlend = lerp(this.dozeBlend, this.dozeTarget, 1 - Math.exp(-safeDt * dozeSpeed));

    return {
      yaw: this._yaw,
      pitch: this._pitch,
      tiltZ: this._tiltZ,
      breathExtra: this._breathExtra,
      dozeBlend: this.dozeBlend,
      requestBlink,
      activeGesture: this.activeGesture?.type || null,
      isDozing: this.dozeTarget > 0.5 || this.dozeBlend > 0.35,
    };
  }
}
