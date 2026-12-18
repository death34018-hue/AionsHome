# AionsHome 桌面端 Antigravity 桥接 Sidecar

`aionshome-agy-bridge` 是连接小家（AionsHome）与桌面端 Antigravity 的常驻零消耗本地桥接进程：

- 轮询本机回环接口 `http://127.0.0.1:8080/api/agy-handoff/bridge/poll`（不消耗大模型 Token）
- 收到小家下发的桌面托付任务后，调用 `agentapi` 唤醒桌面端 Antigravity 执行或返工
- 权限严格限制在仓库根目录的 `surprises/` 创作目录与回传脚本 `aion-chat/scripts/agy_handoff_report.py`，禁止修改小家服务端代码或配置

## 一键安装

在 `AionsHome` 仓库根目录执行：

```bash
python aion-chat/sidecars/aionshome-agy-bridge/install_sidecar.py
```

（若项目使用 `.venv`，脚本会自动优先选用 `.venv` 内的 Python。）

常用可选参数：

- `--dry-run`：仅预览生成的 `sidecar.json`，不写入磁盘
- `--check`：顺带检测本机 `agentapi` 是否可用
- `--endpoint http://127.0.0.1:8080`：自定义小家服务地址

## 验收步骤

1. 校验 `agentapi` 可执行文件是否就绪：

   ```bash
   python aion-chat/sidecars/aionshome-agy-bridge/bridge_daemon.py --check-agentapi
   ```

   输出中 `"exists": true` 即正常。

2. 重启或重载桌面端 Antigravity，使其加载 `~/.gemini/config/sidecars/aionshome-agy-bridge/sidecar.json`。

3. 启动小家服务后，访问 `http://127.0.0.1:8080/api/agy-handoff/status`，确认返回 `"bridge_online": true`。

## 手动安装（备选）

如果不想运行安装脚本，可手动完成以下两步：

1. 将本目录下的 `bridge_daemon.py` 复制到 `~/.gemini/config/sidecars/aionshome-agy-bridge/bridge_daemon.py`。
2. 参考 `sidecar.example.json` 创建同目录 `sidecar.json`，把里面的 `{{PYTHON_EXE}}`、`{{BRIDGE_DAEMON_PATH}}`、`{{SURPRISES_DIR}}`、`{{SURPRISES_URI}}`、`{{SURPRISES_DIR_POSIX}}`、`{{REPORT_SCRIPT_PATH}}` 替换为本机实际绝对路径。
