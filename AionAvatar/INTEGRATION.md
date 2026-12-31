# 外部 AI 伴侣接入指南

本全息数字人提供 **三种零侵入接入方式**，可无缝对接你现有的聊天 + TTS 项目；同时所有 **6 项高表现力特性** 都配有独立开关，你可以自由决定接入哪些、屏蔽哪些：

- **方式 A（推荐，跨项目最省心）：本地 HTTP + SSE 桥接接口** — 数字人窗口独立运行在副屏/桌面，你的 AI 伴侣（Python / Node / Electron / Web）直接发 HTTP POST 即可切角色、让它开口说话、对齐 TTS 音频口型、切情绪/状态/字幕，并接收用户的戳脸摸头事件。
- **方式 B（同页面嵌入）：`<iframe>` / 弹窗 `postMessage` + SDK** — 把数字人嵌进你现有前端页面，通过 `sdk/vikiClient.js` 调用方法并监听 `speechStart` / `speechEnd` / `interaction` 等事件。
- **方式 C（控制台/单页调试）：全局对象 `window.VikiAvatar` + URL 启动参数**。

---

## 方式 A：HTTP 接口直接驱动（Python / JS 通用）

启动数字人服务（`npm run dev` 或 `npm run preview`，默认地址 `http://127.0.0.1:5173`）并在浏览器打开页面后，所有 `/api/*` 接口均已开启 CORS。

### 1. 切换角色 & 说话（基础核心）

```python
import requests

BASE = "http://127.0.0.1:5173"

# 1) 切换角色（支持 1~6 槽位、角色名，或临时传入外部 imageUrl），可选附带 theme / entranceStyle
requests.post(f"{BASE}/api/character", json={
    "slot": 2,
    "theme": "aion",
    "entranceStyle": "print"  # vortex(漩涡) / print(激光打印) / rain(矩阵雨)
})

# 2) 传你那边的 TTS 音频（URL 或 audioBase64），可选顺带在 3D 空间字幕翼打出字幕 & 附带情绪
requests.post(f"{BASE}/api/speak", json={
    "audioUrl": "http://127.0.0.1:8000/tts/reply_001.mp3",
    "subtitle": "我在听，接下来交给我处理就好。",
    "mood": "gentle",
    "volume": 1.0
})

# 3) 如果音频由你那边自己播，只让数字人动嘴：传文本 + 时长，或直接开关说话状态
requests.post(f"{BASE}/api/speak", json={"text": "逻辑校验完成。", "durationMs": 2200})
# 或者：requests.post(f"{BASE}/api/speak", json={"active": True})  /  POST /api/stop
```

### 2. 6 大高表现力控制 + 按需开关（想接哪几个就开哪几个）

```python
# (0) 随时开关任意表现力特性（也可直接在网页右侧面板勾选，本地会自动记住）
requests.post(f"{BASE}/api/features", json={
    "presenceState": True,     # 1. 三态生命感（倾听/思考）
    "moodSystem": True,        # 2. 情绪微表情 + 色温 + 环境音和弦移调
    "spatialSubtitle": True,   # 3. 3D 空间全息字幕翼
    "touchInteraction": True,  # 4. 戳脸/摸头轻互动反馈
    "idleChoreography": True,  # 5. 待机微动作与低功耗半休眠
    "entranceEffect": True     # 6. 槽位专属主题与出场仪式
})

# (1) 倾听 / 思考 / 待机（在用户按住说话时发 listening，大模型等待首字时发 thinking，开始吐字后自动恢复）
requests.post(f"{BASE}/api/presence", json={"state": "listening"})  # idle / listening / thinking

# (2) 情绪微表情：calm(冷静) / gentle(温柔) / shy(害羞) / serious(严肃) / playful(傲娇) / alert(警戒)
requests.post(f"{BASE}/api/mood", json={"mood": "shy", "durationMs": 5000})  # durationMs 可选，到期自动回 calm

# (3) 独立控制 3D 空间字幕翼
requests.post(f"{BASE}/api/subtitle", json={"text": "早安，小鬣狗。全息矩阵已就绪。", "durationMs": 4000})
requests.post(f"{BASE}/api/subtitle", json={"clear": True})

# (4) 接收用户点击屏幕上的「戳脸 / 摸头」交互事件（两种方式任选）：
# 方式 4a：轮询最近交互事件
events = requests.get(f"{BASE}/api/interactions?since=0").json()["interactions"]
# 方式 4b：订阅 SSE 实时事件流 GET http://127.0.0.1:5173/api/host-events (监听 event: interaction)
# 也可以反向触发一次戳脸/摸头：requests.post(f"{BASE}/api/action", json={"type": "poke"})

# (5) 手动触发待机微动作 / 半休眠 / 唤醒
requests.post(f"{BASE}/api/action", json={"type": "idleAction", "action": "random"})  # glance/sigh/nod/tilt/doze/wake

# (6) 手动触发出场仪式
requests.post(f"{BASE}/api/action", json={"type": "entrance", "style": "rain"})  # vortex / print / rain
```

### 常用 REST 端点一览

| 端点 | 方法 | 说明 |
| --- | --- | --- |
| `/api/status` | `GET` | 查询连接状态、当前角色、当前 `presence` / `mood` / `features` 等完整状态 |
| `/api/features` | `POST` | 动态开关 6 大表现力模块 |
| `/api/character` | `POST` | 切换角色：`{ slot, character, imageUrl, saveToSlot, theme, entranceStyle }` |
| `/api/speak` | `POST` | 说话：传 `audioUrl`/`audioBase64` 播音同步；传 `text` 文本驱动；支持附带 `subtitle` 与 `mood` |
| `/api/stop` | `POST` | 立即停止说话 |
| `/api/presence` | `POST` | 切换三态：`{ state: "idle" \| "listening" \| "thinking" }` |
| `/api/mood` | `POST` | 切换情绪：`{ mood: "calm" \| "gentle" \| "shy" \| "serious" \| "playful" \| "alert", durationMs }` |
| `/api/subtitle` | `POST` | 空间字幕：`{ text, speaker, durationMs }` 或 `{ clear: true }` |
| `/api/interactions` | `GET` | 拉取用户在画面上戳脸/摸头的交互记录（支持 `?since=<毫秒时间戳>`） |
| `/api/host-events` | `GET` | SSE 实时推送流：向外部 AI 伴侣实时推送 `interaction`（戳脸/摸头）和 `state` 事件 |
| `/api/theme` | `POST` | 切换配色：`{ theme: "viki" \| "aion" \| "quantum" \| "crimson" }` |
| `/api/ambient` | `POST` | 控制科幻循环环境音：`{ enabled: true/false, volume: 0.38 }` |
| `/api/action` | `POST` | 触发动作：`blink` / `scan` / `disperse` / `resetCamera` / `poke` / `pat` / `entrance` / `idleAction` |
| `/api/command` | `POST` | 通用命令入口：`{ action, payload }` |

---

## 方式 B：`<iframe>` 嵌入 + `sdk/vikiClient.js`

```html
<iframe
  id="avatar-frame"
  src="http://127.0.0.1:5173/?embed=1&panel=0&hud=1&theme=aion"
  allow="autoplay"
  style="width: 420px; height: 640px; border: 0; background: #010409;"
></iframe>

<script type="module">
  import { VikiCompanionClient } from './sdk/vikiClient.js';

  const avatar = new VikiCompanionClient({
    mode: 'iframe',
    iframe: document.getElementById('avatar-frame'),
  });

  avatar.on('ready', (state) => console.log('数字人就绪:', state));
  avatar.on('interaction', (evt) => console.log('用户互动:', evt.type, evt.zone));

  // 可随时屏蔽不打算接的特性
  await avatar.setFeatures({ touchInteraction: true, moodSystem: true, spatialSubtitle: false });
  await avatar.setPresence('thinking');
  await avatar.speakAudio('http://127.0.0.1:8000/tts/reply.mp3', { mood: 'gentle' });
</script>
```

---

## 方式 C：URL 启动参数与 `window.VikiAvatar`

打开数字人页面时可直接附带 URL 参数控制初始外观与开关：

| 参数 | 示例 | 说明 |
| --- | --- | --- |
| `embed` | `?embed=1` | 默认收起右侧控制面板 |
| `panel` / `hud` | `?panel=0&hud=1` | 强制收起/展开控制面板，隐藏/显示 HUD |
| `slot` / `character` | `?slot=2` | 启动时自动切到指定槽位或角色名 |
| `theme` | `?theme=aion` | 初始配色 (`viki` / `aion` / `quantum` / `crimson`) |
| `ambient` / `volume` | `?ambient=1&volume=0.35` | 科幻循环环境音开关与音量 |
| `mood` / `presence` | `?mood=gentle&presence=idle` | 初始情绪与状态 |
| `subtitle` / `idle` / `touch` / `entrance` / `moodfx` | `?subtitle=0&touch=0` | 传 `0` 即可在启动时关闭对应特性 |

页面内控制台也可直接调用 `window.VikiAvatar`（例如 `window.VikiAvatar.setMood('shy')`、`window.VikiAvatar.setPresence('thinking')`、`window.VikiAvatar.triggerEntrance('print')`）。
