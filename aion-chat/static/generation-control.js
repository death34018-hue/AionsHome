/* One request id owns its fetch, followups and late events. */
class ChatGenerationControl {
  constructor({ surface, baseUrl, onStart, onStop, onFinish, onRemoteFinish, onReconcile, onError, onPreparing }) {
    Object.assign(this, { surface, baseUrl, onStart, onStop, onFinish, onRemoteFinish, onReconcile, onError, onPreparing });
    this.active = null;
    this.stoppedIds = new Set();
    this.retryStop = null;
    this.retryStopTimer = null;
  }

  static readChunk(reader, timeoutMs = 45000) {
    let timer;
    return Promise.race([
      reader.read(),
      new Promise((_, reject) => {
        timer = setTimeout(() => {
          const err = new Error(`连接等待超时（超过 ${Math.round(timeoutMs / 1000)} 秒未收到进展）`);
          err.code = 'SSE_STALL_TIMEOUT';
          reject(err);
        }, timeoutMs);
      }),
    ]).finally(() => clearTimeout(timer));
  }

  _scheduleTimer(fn, delay) {
    const timer = setTimeout(fn, delay);
    if (timer && typeof timer.unref === 'function') timer.unref();
    return timer;
  }

  begin(target) {
    if (this.active) this.onPreparing?.(null, this.active);
    const id = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(36).slice(2)}`;
    const generation = {
      id,
      target,
      controller: new AbortController(),
      stopped: false,
      completed: false,
      finishing: false,
      pollDelay: 1000,
      errorDelay: 2000,
      finishErrorReported: false,
      lastReconcileAt: 0,
      reconcilePromise: null,
      lastStatus: null,
      messageIds: new Set(),
      timing: {},
    };
    this.active = generation;
    this.onStart?.(generation);
    return generation;
  }

  isCurrent(generation) { return this.active === generation; }

  _clearRetryStop(generation) {
    if (!generation || this.retryStop === generation) {
      clearTimeout(this.retryStopTimer);
      this.retryStopTimer = null;
      this.retryStop = null;
    }
  }

  _completeRemotely(generation, messageIds = []) {
    if (!generation || generation.stopped || generation.completed) return false;
    generation.completed = true;
    clearTimeout(generation.timer);
    generation.timer = null;
    (messageIds || []).forEach(id => generation.messageIds.add(id));
    this.onPreparing?.(null, generation);
    if (this.active === generation) this.active = null;
    generation.controller.abort();
    this.onRemoteFinish?.(generation);
    if (!this.active) this.onFinish?.(generation);
    return true;
  }

  remoteFinish(data) {
    if (!data || data.surface !== this.surface) return;
    if (this.active?.id === data.generation_id) {
      this._completeRemotely(this.active, data.message_ids);
    }
    if (this.retryStop?.id === data.generation_id) {
      const gen = this.retryStop;
      this._clearRetryStop(gen);
      if (!this.active) this.onFinish?.(gen);
    }
  }

  remoteStop(data) {
    if (data.surface !== this.surface) return;
    this.stoppedIds.add(data.generation_id);
    const generation = this.active;
    if (generation?.id === data.generation_id) {
      generation.stopped = true;
      clearTimeout(generation.timer);
      generation.timer = null;
      generation.controller.abort();
      this.onPreparing?.(null, generation);
      this.active = null;
      this.onStop?.(generation);
    }
    if (this.retryStop?.id === data.generation_id) this._clearRetryStop(this.retryStop);
    this.onReconcile?.({ id: data.generation_id, target: data.target }, data);
    if (!this.active) this.onFinish?.();
  }

  async fetch(generation, url, options) {
    if (/\/send$/.test(url) && options?.body) {
      try {
        const bridge = globalThis.AionFloatingChat || globalThis.parent?.AionFloatingChat;
        bridge?.rememberOptions(this.surface === 'private' ? 'private' : 'chatroom', String(generation.target), options.body);
      } catch (_) {}
    }
    generation.sentAt = globalThis.performance?.now?.() ?? Date.now();
    this.onPreparing?.('', generation);
    try {
      const response = await fetch(url, {
        ...options,
        headers: { ...options?.headers, 'X-Generation-Id': generation.id, 'X-Generation-Target': generation.target },
        signal: generation.controller.signal,
      });
      response.chatGeneration = generation;
      if (!response.ok) throw new Error(`请求失败 (${response.status})`);
      generation.timing.response_headers_ms = this.elapsed(generation);
      return response;
    } catch (error) {
      this.onPreparing?.(null, generation);
      throw error;
    }
  }

  elapsed(generation) { return Math.round(((globalThis.performance?.now?.() ?? Date.now()) - generation.sentAt) * 100) / 100; }

  accepts(event, generation = null) {
    const id = event.generation_id || event.data?.generation_id;
    if (this.stoppedIds.has(id) || generation?.stopped || generation?.completed) return false;
    const owner = generation || (this.active?.id === id ? this.active : null);
    if (owner && this.isCurrent(owner)) {
      if (event.type === 'preparing') this.onPreparing?.(event.sender || '', owner);
      if (/^(start|aion_start|connor_start|done|error|stream_error|aion_failed|connor_failed)$/.test(event.type)) this.onPreparing?.(null, owner);
      if (event.type === 'reply_timing') {
        owner.timing.backend = event;
        console.info('[reply-timing] backend', event);
      }
      const phase = /^(start|aion_start|connor_start)$/.test(event.type) ? event.type
        : (/^(chunk|aion_chunk|connor_chunk|replace|snapshot)$/.test(event.type) && event.content ? event.type + '_first' : null);
      if (phase && owner.timing[phase] == null) {
        owner.timing[phase] = this.elapsed(owner);
        console.info('[reply-timing] browser', { generation_id: owner.id, surface: this.surface,
          phase, elapsed_ms: owner.timing[phase], response_headers_ms: owner.timing.response_headers_ms });
      }
    }
    if (generation && /^(start|aion_start|connor_start)$/.test(event.type) && event.id) {
      generation.messageIds.add(event.id);
    }
    return true;
  }

  async requestState(generation, action, method = 'GET', timeoutMs = 8000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(`${this.baseUrl(generation.target)}/${action}?generation_id=${encodeURIComponent(generation.id)}`, {
        method, signal: controller.signal,
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return await response.json();
    } finally { clearTimeout(timer); }
  }

  async finish(generation) {
    this.onPreparing?.(null, generation);
    if (!this.isCurrent(generation) || generation.stopped || generation.completed) return;
    generation.finishing = true;
    clearTimeout(generation.timer);
    generation.timer = null;
    try {
      const state = await this.requestState(generation, 'generation-status', 'GET', 6000);
      if (!this.isCurrent(generation) || generation.stopped || generation.completed) return;
      generation.lastStatus = state;
      generation.errorDelay = 2000;
      generation.finishErrorReported = false;
      state.message_ids?.forEach(id => generation.messageIds.add(id));
      if (state.active) {
        const delay = generation.pollDelay || 1000;
        generation.pollDelay = Math.min(Math.round(delay * 1.5), 5000);
        generation.timer = this._scheduleTimer(() => this.finish(generation), delay);
        return;
      }
      this.active = null;
      this.onFinish?.(generation);
    } catch (error) {
      if (!this.isCurrent(generation) || generation.stopped || generation.completed) return;
      if (!generation.finishErrorReported) {
        generation.finishErrorReported = true;
        this.onError?.('网络波动，正在后台自动确认回复状态');
      }
      const delay = generation.errorDelay || 2000;
      generation.errorDelay = Math.min(delay * 2, 8000);
      generation.timer = this._scheduleTimer(() => this.finish(generation), delay);
    }
  }

  async reconcileActive({ force = false } = {}) {
    if (this.retryStop) {
      this._confirmStop(this.retryStop, { background: true, force }).catch(() => {});
    }
    const generation = this.active;
    if (!generation || generation.stopped || generation.completed) return false;
    if (generation.reconcilePromise) return generation.reconcilePromise;
    const now = Date.now();
    if (!force && (now - (generation.lastReconcileAt || 0) < 1500)) return false;
    generation.lastReconcileAt = now;
    generation.reconcilePromise = (async () => {
      try {
        const state = await this.requestState(generation, 'generation-status', 'GET', 6000);
        if (!this.isCurrent(generation) || generation.stopped || generation.completed) return true;
        generation.lastStatus = state;
        state.message_ids?.forEach(id => generation.messageIds.add(id));
        if (!state.active) {
          return this._completeRemotely(generation, state.message_ids);
        }
        if (generation.finishing && !generation.timer) {
          generation.timer = this._scheduleTimer(() => this.finish(generation), 1500);
        }
        return false;
      } catch (_) {
        return false;
      } finally {
        generation.reconcilePromise = null;
      }
    })();
    return generation.reconcilePromise;
  }

  _scheduleRetryStop(generation) {
    if (this.retryStop !== generation) return;
    const count = generation.stopRetryCount || 0;
    if (count >= 20) return;
    generation.stopRetryCount = count + 1;
    const delay = generation.stopRetryDelay || 2000;
    generation.stopRetryDelay = Math.min(delay * 2, 15000);
    clearTimeout(this.retryStopTimer);
    this.retryStopTimer = this._scheduleTimer(() => {
      this.retryStopTimer = null;
      if (this.retryStop === generation) {
        this._confirmStop(generation, { background: true, force: true });
      }
    }, delay);
  }

  async _confirmStop(generation, { background = false, force = false } = {}) {
    if (!generation) return true;
    if (generation.stopPromise) return generation.stopPromise;
    if (this.retryStop === generation) {
      clearTimeout(this.retryStopTimer);
      this.retryStopTimer = null;
    }
    generation.stopPromise = (async () => {
      try {
        const result = await this.requestState(generation, 'abort', 'POST', 8000);
        result.message_ids?.forEach(id => generation.messageIds.add(id));
        this.onReconcile?.(generation, result);
        if (!result.stopped) {
          if (!background) this.onError?.('已停止接收，后台仍在清理中');
          this._scheduleRetryStop(generation);
          return false;
        }
        this._clearRetryStop(generation);
        if (!this.active) this.onFinish?.(generation);
        return true;
      } catch (error) {
        if (!background) this.onError?.('已停止接收，后台将在网络恢复后自动确认停止');
        this._scheduleRetryStop(generation);
        return false;
      } finally {
        generation.stopPromise = null;
      }
    })();
    return generation.stopPromise;
  }

  async stop() {
    const generation = this.active || this.retryStop;
    if (!generation) return;
    if (!generation.stopped) {
      generation.stopped = true;
      this.stoppedIds.add(generation.id);
      clearTimeout(generation.timer);
      generation.timer = null;
      generation.controller.abort();
      this.onPreparing?.(null, generation);
      if (this.active === generation) this.active = null;
      this.onStop?.(generation);
    }
    this.retryStop = generation;
    generation.stopRetryDelay = 2000;
    generation.stopRetryCount = 0;
    await this._confirmStop(generation, { background: false, force: true });
  }
}

window.ChatGenerationControl = ChatGenerationControl;
