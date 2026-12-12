@echo off
chcp 65001 >nul
setlocal

where /q pythonw.exe
if errorlevel 1 goto missing_python
python -c "import tkinter" >nul 2>&1
if errorlevel 1 goto missing_python

rem Run the Python source below with the same file path after a move.
set "MODEL_TOOL_RUN=from pathlib import Path; import sys; path = Path(sys.argv[1]); source = path.read_text(encoding='utf-8').split('\n:python_source\n', 1)[1]; exec(compile(source, str(path), 'exec'))"
start "" pythonw.exe -c "%MODEL_TOOL_RUN%" "%~f0"
exit /b

:missing_python
echo 需要安装带 Tkinter 的 Python，并将它添加到 PATH。
pause
exit /b 1

:python_source
"""List model IDs from an OpenAI-compatible endpoint in a local window."""

import json
import tkinter as tk
from http.client import HTTPException
from queue import Empty, SimpleQueue
from threading import Thread
from tkinter import ttk
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


FLOWWALL_BASE_URL = "https://www.flowwall.ai/v1"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Keep the key on the URL the user entered.
        return None


def fetch_model_ids(base_url, api_key):
    address = base_url.strip()
    try:
        url = urlsplit(address)
    except ValueError:
        raise ValueError("请输入有效的接口地址。") from None
    if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
        raise ValueError("请输入以 https:// 或 http:// 开头的接口地址。")

    path = url.path.rstrip("/")
    if not path:
        path = "/v1/models"
    elif not path.endswith("/models"):
        path += "/models"
    key = api_key.strip()
    if not key or not all("!" <= character <= "~" for character in key):
        raise ValueError("请输入有效的 API Key。")

    request = Request(url._replace(path=path, fragment="").geturl(), headers={
        "Accept": "application/json",
        "Authorization": f"Bearer {key}",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=18) as response:
            result = json.load(response)
    except HTTPError as error:
        status = error.code
        error.close()
        if status in (401, 403):
            raise ValueError(f"鉴权失败（HTTP {status}），请检查 API Key 和账号权限。") from None
        if status == 404 or 300 <= status < 400:
            raise ValueError(f"找不到模型列表（HTTP {status}），请核对接口地址。") from None
        raise ValueError(f"查询失败（HTTP {status}）。") from None
    except (json.JSONDecodeError, UnicodeError):
        raise ValueError("接口没有返回 JSON。请核对接口地址。") from None
    except (OSError, HTTPException, ValueError):
        raise ValueError("连接失败，请检查接口地址和网络后重试。") from None

    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise ValueError("接口返回的格式不符合 OpenAI 模型列表格式。")
    model_ids = {}
    for model in result["data"]:
        model_id = model.get("id") if isinstance(model, dict) else None
        if isinstance(model_id, str) and model_id.strip():
            model_ids[model_id] = None
    return list(model_ids)


class ModelListWindow:
    def __init__(self, root):
        self.root = root
        self.base_url = tk.StringVar(root, value=FLOWWALL_BASE_URL)
        self.api_key = tk.StringVar(root)
        self.search = tk.StringVar(root)
        self.status = tk.StringVar(root, value="输入 API Key 后点击「拉取模型」。")
        self.model_ids = []
        self.visible_ids = []
        self.results = SimpleQueue()

        root.title("模型列表工具")
        root.geometry("710x500")
        root.minsize(490, 330)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        frame = ttk.Frame(root, padding=16)
        frame.grid(sticky="nsew")
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(4, weight=1)

        ttk.Label(frame, text="接口地址").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.address_entry = ttk.Entry(frame, textvariable=self.base_url)
        self.address_entry.grid(row=0, column=1, sticky="ew")
        ttk.Label(frame, text="API Key").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.key_entry = ttk.Entry(frame, textvariable=self.api_key, show="●")
        self.key_entry.grid(row=1, column=1, sticky="ew", pady=(8, 0))
        self.load_button = ttk.Button(frame, text="拉取模型", command=self.load)
        self.load_button.grid(row=1, column=2, padx=(10, 0), pady=(8, 0))
        self.address_entry.bind("<Return>", self.load)
        self.key_entry.bind("<Return>", self.load)

        ttk.Separator(frame).grid(row=2, columnspan=3, sticky="ew", pady=14)
        ttk.Label(frame, text="搜索模型").grid(row=3, column=0, sticky="w", pady=(0, 8))
        ttk.Entry(frame, textvariable=self.search).grid(row=3, column=1, columnspan=2, sticky="ew", pady=(0, 8))

        table_frame = ttk.Frame(frame)
        table_frame.grid(row=4, columnspan=3, sticky="nsew")
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)
        self.table = ttk.Treeview(table_frame, columns=("model", "copy"), show="headings", selectmode="browse")
        self.table.heading("model", text="模型 ID", anchor="w")
        self.table.heading("copy", text="操作")
        self.table.column("model", width=400)
        self.table.column("copy", width=74, stretch=False, anchor="center")
        self.table.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.table.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.table.configure(yscrollcommand=scrollbar.set)
        self.table.bind("<Button-1>", self.copy_cell)
        self.table.bind("<Control-c>", self.copy_selection)
        self.table.bind("<Return>", self.copy_selection)

        ttk.Label(frame, textvariable=self.status).grid(row=5, columnspan=3, sticky="w", pady=(9, 0))
        self.search.trace_add("write", self.filter_models)
        self.key_entry.focus_set()

    def load(self, event=None):
        if self.load_button.instate(["disabled"]):
            return
        address, key = self.base_url.get(), self.api_key.get()
        for entry in (self.address_entry, self.key_entry, self.load_button):
            entry.state(["disabled"])
        self.model_ids = []
        self.search.set("")
        self.status.set("正在拉取模型…")
        Thread(target=self.fetch, args=(address, key), daemon=True).start()
        self.root.after(60, self.show_result)

    def fetch(self, address, key):
        try:
            self.results.put(fetch_model_ids(address, key))
        except ValueError as error:
            self.results.put(error)

    def show_result(self):
        try:
            result = self.results.get_nowait()
        except Empty:
            self.root.after(60, self.show_result)
            return
        for entry in (self.address_entry, self.key_entry, self.load_button):
            entry.state(["!disabled"])
        if isinstance(result, ValueError):
            self.status.set(str(result))
            return
        self.model_ids = result
        self.filter_models()
        if not result:
            self.status.set("接口没有返回模型 ID。")

    def filter_models(self, *_):
        term = self.search.get().strip().casefold()
        self.visible_ids = [model_id for model_id in self.model_ids if term in model_id.casefold()]
        self.table.delete(*self.table.get_children())
        for index, model_id in enumerate(self.visible_ids):
            self.table.insert("", "end", iid=str(index), values=(model_id, "复制 ID"))
        if self.model_ids:
            self.status.set(f"显示 {len(self.visible_ids)} / {len(self.model_ids)} 个模型")

    def copy_cell(self, event):
        row = self.table.identify_row(event.y)
        if row and self.table.identify_column(event.x) == "#2":
            self.table.selection_set(row)
            self.table.focus(row)
            self.table.focus_set()
            return self.copy_selection()

    def copy_selection(self, event=None):
        rows = self.table.selection()
        if rows:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.visible_ids[int(rows[0])])
            self.status.set("已复制模型 ID。")
            return "break"


if __name__ == "__main__":
    root = tk.Tk()
    ModelListWindow(root)
    root.mainloop()
