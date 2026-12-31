import { defineConfig } from 'vite';

const MAX_BODY_BYTES = 20 * 1024 * 1024;

function setCorsHeaders(res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, Authorization');
}

function sendJson(res, status, data) {
  setCorsHeaders(res);
  res.statusCode = status;
  res.setHeader('Content-Type', 'application/json; charset=utf-8');
  res.end(JSON.stringify(data));
}

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    req.on('data', (chunk) => {
      total += chunk.length;
      if (total > MAX_BODY_BYTES) {
        reject(new Error('Request body too large'));
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });
    req.on('end', () => {
      if (chunks.length === 0) {
        resolve({});
        return;
      }
      const raw = Buffer.concat(chunks).toString('utf8').trim();
      if (!raw) {
        resolve({});
        return;
      }
      try {
        resolve(JSON.parse(raw));
      } catch {
        reject(new Error('Invalid JSON payload'));
      }
    });
    req.on('error', (err) => reject(err));
  });
}

function attachCompanionBridge(server) {
  const clients = new Set();
  const hostClients = new Set();
  const interactions = [];
  const snapshot = {
    state: null,
    characters: [],
    updatedAt: null,
  };

  function broadcast(action, payload = {}) {
    const packet = JSON.stringify({
      action,
      payload,
      ts: Date.now(),
    });
    const frame = `event: command\ndata: ${packet}\n\n`;
    for (const res of Array.from(clients)) {
      try {
        res.write(frame);
      } catch {
        clients.delete(res);
      }
    }
    return clients.size;
  }

  function broadcastHost(eventName, data) {
    const frame = `event: ${eventName}\ndata: ${JSON.stringify(data)}\n\n`;
    for (const res of Array.from(hostClients)) {
      try {
        res.write(frame);
      } catch {
        hostClients.delete(res);
      }
    }
    return hostClients.size;
  }

  server.middlewares.use('/api', async (req, res, next) => {
    setCorsHeaders(res);

    if (req.method === 'OPTIONS') {
      res.statusCode = 204;
      res.end();
      return;
    }

    const url = new URL(req.url || '/', 'http://127.0.0.1');
    const path = url.pathname;

    if (req.method === 'GET' && path === '/events') {
      res.statusCode = 200;
      res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
      res.setHeader('Cache-Control', 'no-cache, no-transform');
      res.setHeader('Connection', 'keep-alive');
      res.flushHeaders?.();
      res.write(': connected\n\n');

      clients.add(res);
      const heartbeat = setInterval(() => {
        try {
          res.write(': ping\n\n');
        } catch {
          clearInterval(heartbeat);
          clients.delete(res);
        }
      }, 25000);

      req.on('close', () => {
        clearInterval(heartbeat);
        clients.delete(res);
      });
      return;
    }

    if (req.method === 'GET' && path === '/host-events') {
      res.statusCode = 200;
      res.setHeader('Content-Type', 'text/event-stream; charset=utf-8');
      res.setHeader('Cache-Control', 'no-cache, no-transform');
      res.setHeader('Connection', 'keep-alive');
      res.flushHeaders?.();
      res.write(': connected\n\n');

      hostClients.add(res);
      const heartbeat = setInterval(() => {
        try {
          res.write(': ping\n\n');
        } catch {
          clearInterval(heartbeat);
          hostClients.delete(res);
        }
      }, 25000);

      req.on('close', () => {
        clearInterval(heartbeat);
        hostClients.delete(res);
      });
      return;
    }

    if (req.method === 'GET' && path === '/status') {
      sendJson(res, 200, {
        ok: true,
        connectedClients: clients.size,
        hostListeners: hostClients.size,
        state: snapshot.state,
        characters: snapshot.characters,
        updatedAt: snapshot.updatedAt,
      });
      return;
    }

    if (req.method === 'GET' && path === '/interactions') {
      const since = Number(url.searchParams.get('since') || 0);
      const filtered = since > 0 ? interactions.filter((item) => item.ts > since) : interactions;
      sendJson(res, 200, { ok: true, interactions: filtered });
      return;
    }

    if (req.method === 'POST' && path === '/state') {
      try {
        const body = await readJsonBody(req);
        if (body.state !== undefined) snapshot.state = body.state;
        if (Array.isArray(body.characters)) snapshot.characters = body.characters;
        snapshot.updatedAt = new Date().toISOString();
        broadcastHost('state', { state: snapshot.state, updatedAt: snapshot.updatedAt });
        sendJson(res, 200, { ok: true });
      } catch (err) {
        sendJson(res, 400, { ok: false, error: err.message });
      }
      return;
    }

    if (req.method === 'POST' && path === '/interaction') {
      try {
        const body = await readJsonBody(req);
        const evt = {
          type: body.type || 'poke',
          zone: body.zone || 'face',
          uv: body.uv || null,
          ts: Number(body.ts) || Date.now(),
        };
        interactions.push(evt);
        if (interactions.length > 50) {
          interactions.splice(0, interactions.length - 50);
        }
        const deliveredToHosts = broadcastHost('interaction', evt);
        sendJson(res, 200, { ok: true, interaction: evt, deliveredToHosts });
      } catch (err) {
        sendJson(res, 400, { ok: false, error: err.message });
      }
      return;
    }

    if (req.method === 'POST') {
      try {
        const body = await readJsonBody(req);
        let action = null;
        let payload = body;

        if (path === '/command') {
          action = body.action;
          payload = body.payload && typeof body.payload === 'object' ? body.payload : body;
        } else if (path === '/features') {
          action = 'setFeatures';
        } else if (path === '/presence') {
          action = 'setPresence';
        } else if (path === '/mood') {
          action = 'setMood';
        } else if (path === '/subtitle') {
          action = body.clear || (!body.text && !body.subtitle) ? 'clearSubtitle' : 'showSubtitle';
        } else if (path === '/character') {
          action = 'switchCharacter';
        } else if (path === '/speak') {
          if (body.url || body.audioUrl || body.src || body.audioBase64) {
            action = 'speakAudio';
          } else if (body.text !== undefined || body.line !== undefined) {
            action = 'speakText';
          } else {
            action = 'setSpeaking';
            payload = { ...body, active: body.active ?? true };
          }
        } else if (path === '/stop') {
          action = 'stopSpeaking';
        } else if (path === '/theme') {
          action = 'setTheme';
        } else if (path === '/ambient') {
          action = 'setAmbient';
        } else if (path === '/action') {
          const typeMap = {
            blink: 'triggerBlink',
            scan: 'triggerScan',
            disperse: 'setDispersed',
            resetCamera: 'resetCamera',
            hud: 'setHudHidden',
            panel: 'setPanelCollapsed',
            poke: 'triggerInteraction',
            pat: 'triggerInteraction',
            entrance: 'triggerEntrance',
            idleAction: 'triggerIdleAction',
          };
          action = typeMap[body.type] || body.type;
          if (body.type === 'poke' || body.type === 'pat') {
            payload = { ...body, type: body.type };
          }
        }

        if (!action || typeof action !== 'string') {
          sendJson(res, 400, { ok: false, error: 'Missing or invalid action' });
          return;
        }

        const deliveredTo = broadcast(action, payload);
        sendJson(res, 200, { ok: true, action, deliveredTo });
      } catch (err) {
        sendJson(res, 400, { ok: false, error: err.message });
      }
      return;
    }

    next();
  });
}

function vikiCompanionBridgePlugin() {
  return {
    name: 'viki-companion-bridge',
    configureServer(server) {
      attachCompanionBridge(server);
    },
    configurePreviewServer(server) {
      attachCompanionBridge(server);
    },
  };
}

export default defineConfig({
  plugins: [vikiCompanionBridgePlugin()],
});
