// Compress the sending copy on the device; never upload the original first.
(function () {
  'use strict';
  const TARGET_BYTES = 200 * 1024;
  const MAX_EDGE = 1280;
  const UPLOAD_TIMEOUT_MS = 45000;
  const RETRY_DELAY_MS = 1200;
  const MAX_LOCAL_ENTRIES = 24;
  const MAX_LOCAL_BYTES = 10 * 1024 * 1024;
  const MAX_NATIVE_SEED_BYTES = 2 * 1024 * 1024;

  const localCache = new Map();
  let localCacheBytes = 0;

  function inferImageMime(file) {
    if (file?.type) return file.type;
    const name = String(file?.name || '').toLowerCase();
    if (name.endsWith('.jpg') || name.endsWith('.jpeg')) return 'image/jpeg';
    if (name.endsWith('.png')) return 'image/png';
    if (name.endsWith('.webp')) return 'image/webp';
    if (name.endsWith('.gif')) return 'image/gif';
    return '';
  }

  function normalizeCachePath(url) {
    if (!url) return '';
    try {
      const baseHref = typeof window !== 'undefined' && window.location?.href
        ? window.location.href
        : 'http://localhost/';
      const baseOrigin = new URL(baseHref).origin;
      const parsed = new URL(String(url), baseHref);
      if (parsed.origin !== baseOrigin) return '';
      const decoded = decodeURIComponent(parsed.pathname);
      if (/[\/\\]\.\.(?:[\/\\]|$)/.test(decoded)) return '';
      if (!/^\/(uploads|cr-uploads|screenshots)\//.test(parsed.pathname)) return '';
      return parsed.pathname;
    } catch (_) {
      return '';
    }
  }

  function rememberLocal(url, blob) {
    const key = normalizeCachePath(url);
    if (!key || !(blob instanceof Blob) || !blob.size || blob.size > MAX_LOCAL_BYTES) return '';
    const existing = localCache.get(key);
    if (existing) {
      localCache.delete(key);
      localCacheBytes -= existing.size;
      URL.revokeObjectURL(existing.blobUrl);
    }
    const blobUrl = URL.createObjectURL(blob);
    localCache.set(key, { blobUrl, size: blob.size });
    localCacheBytes += blob.size;
    while (localCache.size > MAX_LOCAL_ENTRIES || localCacheBytes > MAX_LOCAL_BYTES) {
      const oldestKey = localCache.keys().next().value;
      if (!oldestKey) break;
      const victim = localCache.get(oldestKey);
      localCache.delete(oldestKey);
      localCacheBytes -= victim.size;
      URL.revokeObjectURL(victim.blobUrl);
    }
    return blobUrl;
  }

  function getLocalUrl(url) {
    const key = normalizeCachePath(url);
    if (!key) return '';
    const entry = localCache.get(key);
    if (!entry) return '';
    localCache.delete(key);
    localCache.set(key, entry);
    return entry.blobUrl;
  }

  function clearLocalCache() {
    for (const entry of localCache.values()) {
      URL.revokeObjectURL(entry.blobUrl);
    }
    localCache.clear();
    localCacheBytes = 0;
  }

  function findNativeCacheBridge() {
    if (typeof window === 'undefined') return null;
    for (const frame of [window, window.parent, window.top]) {
      try {
        if (frame && frame.AppMediaCache && typeof frame.AppMediaCache.putBase64 === 'function') {
          return frame.AppMediaCache;
        }
      } catch (_) {}
    }
    return null;
  }

  function seedNativeCache(url, blob) {
    const key = normalizeCachePath(url);
    if (!key || !(blob instanceof Blob) || !blob.size || blob.size > MAX_NATIVE_SEED_BYTES) return;
    const bridge = findNativeCacheBridge();
    if (!bridge || typeof FileReader !== 'function') return;
    try {
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const text = String(reader.result || '');
          const comma = text.indexOf(',');
          if (comma >= 0) {
            bridge.putBase64(key, blob.type || 'image/jpeg', text.slice(comma + 1));
          }
        } catch (_) {}
      };
      reader.readAsDataURL(blob);
    } catch (_) {}
  }

  function hasImagePixels(context, canvas) {
    const w = canvas.width;
    const h = canvas.height;
    // Sample a 5x5 grid (center first) to avoid copying megabytes of RGBA pixels on normal photos.
    const ratios = [0.5, 0.3, 0.7, 0.1, 0.9];
    for (const ry of ratios) {
      const py = Math.min(h - 1, Math.max(0, Math.floor(h * ry)));
      for (const rx of ratios) {
        const px = Math.min(w - 1, Math.max(0, Math.floor(w * rx)));
        if (context.getImageData(px, py, 1, 1).data[3]) return true;
      }
    }
    const pixels = context.getImageData(0, 0, w, h).data;
    // Check alpha before adding the JPEG background: an opaque white photo is valid.
    for (let i = 3; i < pixels.length; i += 4) {
      if (pixels[i]) return true;
    }
    return false;
  }

  async function drawImage(file, image, canvas, context) {
    let bitmap;
    try {
      // Decode a bounded bitmap directly, avoiding WebView's lazy <img> drawing path.
      if (typeof createImageBitmap === 'function') {
        bitmap = await createImageBitmap(file, {
          resizeWidth: canvas.width, resizeHeight: canvas.height, resizeQuality: 'high',
        });
        context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        if (hasImagePixels(context, canvas)) return;
      }
    } catch (_) {
      // Older WebViews and some formats need the HTML image decoder instead.
    } finally {
      bitmap?.close();
    }
    if (typeof image.decode === 'function') await image.decode();
    context.clearRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    if (!hasImagePixels(context, canvas)) {
      throw new Error('图片处理失败，请重新选择图片，或缩小图片后重试');
    }
  }

  async function compress(file) {
    const mime = inferImageMime(file);
    if (!mime.startsWith('image/') || mime === 'image/gif' || file.size <= TARGET_BYTES) return file;
    const sourceUrl = URL.createObjectURL(file);
    const image = new Image();
    const canvas = document.createElement('canvas');
    try {
      await new Promise((resolve, reject) => {
        image.onload = resolve;
        image.onerror = () => reject(new Error('这张图片无法在设备上压缩，请换成 JPG 或 PNG 后重试'));
        image.src = sourceUrl;
      });
      // Software-backed canvas avoids mobile GPU texture limits and supports pixel checks.
      const context = canvas.getContext('2d', { willReadFrequently: true });
      if (!context) throw new Error('设备暂时无法处理图片，请重试');
      let edge = Math.min(MAX_EDGE, Math.max(image.naturalWidth, image.naturalHeight));
      while (edge >= 320) {
        const scale = Math.min(1, edge / Math.max(image.naturalWidth, image.naturalHeight));
        canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
        canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
        await drawImage(file, image, canvas, context);
        // Add white only after verifying that the image was actually drawn.
        context.globalCompositeOperation = 'destination-over';
        context.fillStyle = '#fff';
        context.fillRect(0, 0, canvas.width, canvas.height);
        context.globalCompositeOperation = 'source-over';
        for (const quality of [0.78, 0.65, 0.52]) {
          const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', quality));
          if (!blob) throw new Error('图片压缩失败，请重新选择图片');
          if (blob.size <= TARGET_BYTES) {
            const name = (file.name || 'photo').replace(/\.[^.]+$/, '') + '.jpg';
            return new File([blob], name, { type: 'image/jpeg', lastModified: file.lastModified || Date.now() });
          }
        }
        edge = Math.floor(edge * 0.8);
      }
      throw new Error('图片仍然过大，请裁剪后重试');
    } finally {
      URL.revokeObjectURL(sourceUrl);
      image.src = '';
      canvas.width = canvas.height = 1;
    }
  }

  function release(item) {
    if (!item) return;
    item._cancelled = true;
    if (item.previewUrl) URL.revokeObjectURL(item.previewUrl);
    delete item.previewUrl;
    if (typeof item._cancelRetry === 'function') {
      item._cancelRetry();
      delete item._cancelRetry;
    }
    if (item._xhr) {
      try { item._xhr.abort(); } catch (_) {}
      delete item._xhr;
    }
    item.controller?.abort();
  }

  function uploadOnce(endpoint, file, item, render) {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      item._xhr = xhr;
      let lastPct = -1;
      let lastReportAt = 0;
      xhr.open('POST', endpoint, true);
      xhr.timeout = UPLOAD_TIMEOUT_MS;
      if (xhr.upload) {
        xhr.upload.onprogress = event => {
          if (item._cancelled || !event.lengthComputable || !event.total) return;
          const pct = Math.min(99, Math.max(0, Math.round((event.loaded / event.total) * 100)));
          const now = Date.now();
          if (pct - lastPct >= 5 || now - lastReportAt >= 150) {
            lastPct = pct;
            lastReportAt = now;
            item.progress = pct;
            item.status = `上传 ${pct}%`;
            render();
          }
        };
      }
      xhr.onload = () => {
        if (item._xhr === xhr) delete item._xhr;
        if (xhr.status < 200 || xhr.status >= 300) {
          const err = new Error(`上传失败（HTTP ${xhr.status}），请重试`);
          err.retryable = xhr.status >= 500 || xhr.status === 408 || xhr.status === 429;
          reject(err);
          return;
        }
        let data;
        try {
          data = JSON.parse(xhr.responseText || '{}');
        } catch (_) {
          const err = new Error('上传未完成，请检查网络或重新登录后重试');
          err.retryable = true;
          reject(err);
          return;
        }
        if (data.error || !data.url) {
          const err = new Error(data.error || '上传未完成，请重试');
          err.retryable = false;
          reject(err);
          return;
        }
        resolve(data);
      };
      xhr.onerror = () => {
        if (item._xhr === xhr) delete item._xhr;
        const err = new Error('网络异常，请检查网络后重试');
        err.retryable = true;
        reject(err);
      };
      xhr.ontimeout = () => {
        if (item._xhr === xhr) delete item._xhr;
        const err = new Error('上传超时，请检查网络后重试');
        err.retryable = true;
        reject(err);
      };
      xhr.onabort = () => {
        if (item._xhr === xhr) delete item._xhr;
        const err = new Error('上传已取消');
        err.aborted = true;
        reject(err);
      };
      const form = new FormData();
      form.append('file', file, file.name || 'attachment');
      xhr.send(form);
    });
  }

  function waitRetry(item, delayMs) {
    if (delayMs <= 0) return Promise.resolve();
    return new Promise(resolve => {
      const timer = setTimeout(() => {
        if (item._cancelRetry) delete item._cancelRetry;
        resolve();
      }, delayMs);
      item._cancelRetry = () => {
        clearTimeout(timer);
        resolve();
      };
    });
  }

  async function uploadWithRetry(endpoint, prepared, item, attachments, render, options = {}) {
    const delayMs = typeof options.retryDelayMs === 'number' ? options.retryDelayMs : RETRY_DELAY_MS;
    for (let attempt = 0; attempt < 2; attempt++) {
      if (item._cancelled || !attachments.includes(item)) return null;
      try {
        const data = await uploadOnce(endpoint, prepared, item, render);
        if (item._cancelled || !attachments.includes(item)) return null;
        if (inferImageMime(prepared).startsWith('image/')) {
          rememberLocal(data.url, prepared);
          seedNativeCache(data.url, prepared);
        }
        Object.assign(item, data, {
          uploading: false,
          failed: false,
          uploaded: true,
          progress: 100,
          status: '',
          error: '',
        });
        delete item._xhr;
        delete item._preparedFile;
        delete item._endpoint;
        delete item._cancelRetry;
        render();
        return item;
      } catch (error) {
        if (error.aborted || item._cancelled || !attachments.includes(item)) return null;
        if (attempt === 0 && error.retryable) {
          item.status = '重试中…';
          item.progress = 0;
          render();
          await waitRetry(item, delayMs);
          if (item._cancelled || !attachments.includes(item)) return null;
          continue;
        }
        item.uploading = false;
        item.failed = true;
        item.uploaded = false;
        item.progress = 0;
        item.status = '失败·点重试';
        item.error = error.message || '上传失败，请重试';
        item._preparedFile = prepared;
        item._endpoint = endpoint;
        delete item._xhr;
        delete item._cancelRetry;
        render();
        error.item = item;
        throw error;
      }
    }
    return null;
  }

  async function add(endpoint, file, attachments, render, options = {}) {
    const mime = inferImageMime(file);
    const item = {
      type: mime || file.type,
      name: file.name,
      uploading: true,
      failed: false,
      uploaded: false,
      progress: 0,
      status: '处理中…',
      error: '',
      previewUrl: URL.createObjectURL(file),
    };
    attachments.push(item);
    render();
    let prepared;
    try {
      prepared = await compress(file);
    } catch (error) {
      if (item._cancelled || !attachments.includes(item)) return null;
      const idx = attachments.indexOf(item);
      if (idx >= 0) attachments.splice(idx, 1);
      release(item);
      render();
      throw error;
    }
    if (item._cancelled || !attachments.includes(item)) return null;
    if (prepared !== file) {
      URL.revokeObjectURL(item.previewUrl);
      item.previewUrl = URL.createObjectURL(prepared);
    }
    item.type = inferImageMime(prepared) || prepared.type || item.type;
    item.status = '上传中…';
    render();
    return uploadWithRetry(endpoint, prepared, item, attachments, render, options);
  }

  async function retry(item, attachments, render, options = {}) {
    if (!item || !attachments.includes(item) || item.uploading || !item._preparedFile || !item._endpoint) {
      return null;
    }
    item._cancelled = false;
    item.uploading = true;
    item.failed = false;
    item.uploaded = false;
    item.progress = 0;
    item.status = '上传中…';
    item.error = '';
    render();
    return uploadWithRetry(item._endpoint, item._preparedFile, item, attachments, render, options);
  }

  async function addMany(endpoint, files, attachments, render, options = {}) {
    const list = Array.from(files || []).filter(Boolean);
    if (!list.length) return [];
    const concurrency = Math.max(1, Math.min(4, Number(options.concurrency) || 2));
    const results = new Array(list.length);
    let cursor = 0;
    async function worker() {
      while (cursor < list.length) {
        const index = cursor++;
        const file = list[index];
        try {
          results[index] = await add(endpoint, file, attachments, render, options);
        } catch (error) {
          if (typeof options.onError === 'function') {
            options.onError(error, error?.item || null, file);
          }
        }
      }
    }
    await Promise.all(Array.from({ length: Math.min(concurrency, list.length) }, worker));
    return results;
  }

  window.ChatImageUpload = {
    compress,
    add,
    addMany,
    retry,
    release,
    rememberLocal,
    getLocalUrl,
    clearLocalCache,
  };
})();
