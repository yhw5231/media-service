"""Desktop setup and connection controls for the Windows relay agent."""
from __future__ import annotations

import asyncio
import contextlib
import gc
import hashlib
import json
import logging
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
import uuid

try:
    from .agent import Agent, AgentFleet, normalize_config, save_config
except ImportError:  # agent.py runs directly and in the bundled executable.
    from agent import Agent, AgentFleet, normalize_config, save_config


def set_autostart(enabled, config_path):
    """Start at this user's Windows login; no administrator access needed."""
    if sys.platform != "win32":
        if enabled:
            raise OSError("此选项仅支持 Windows；Linux 请使用 systemd 服务")
        return
    import winreg
    if getattr(sys, "frozen", False):
        command = [sys.executable]
    else:
        python = Path(sys.executable)
        windowless = python.with_name("pythonw.exe")
        command = [str(windowless if windowless.exists() else python), str(Path(__file__).with_name("agent.py"))]
    command += ["--gui", "--minimized", "--config", str(Path(config_path).resolve())]
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
        if enabled:
            winreg.SetValueEx(key, "TVKRelay", 0, winreg.REG_SZ, subprocess.list2cmdline(command))
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, "TVKRelay")


class QueueLog(logging.Handler):
    def __init__(self, emit):
        super().__init__()
        self.emit_event = emit
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", datefmt="%H:%M:%S"))

    def emit(self, record):
        self.emit_event("log", self.format(record))


class TrayIcon:
    """Windows tray loop; all Tk actions go through the UI event queue."""
    def __init__(self, emit):
        import pystray
        from PIL import Image, ImageDraw
        picture = Image.new("RGBA", (64, 64))
        drawing = ImageDraw.Draw(picture)
        drawing.rounded_rectangle((2, 2, 62, 62), radius=16, fill="#2563eb")
        drawing.line((15, 24, 48, 24, 40, 16), fill="white", width=5)
        drawing.line((49, 40, 16, 40, 24, 48), fill="white", width=5)
        self.emit = emit
        self.icon = pystray.Icon("TVKRelay", picture, "专属上游转发 · 正在启动", pystray.Menu(
            pystray.MenuItem("打开主界面", lambda icon, item: emit("show", None), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", lambda icon, item: emit("exit", None))))
        self.thread = threading.Thread(target=self.run, name="relay-tray", daemon=True)
        self.thread.start()

    def run(self):
        def ready(icon):
            try:
                icon.visible = True
                self.emit("tray_ready", None)
            except Exception as exc:
                self.emit("tray_error", type(exc).__name__)
                icon.stop()
        try:
            self.icon.run(setup=ready)
        except Exception as exc:
            self.emit("tray_error", type(exc).__name__)

    def set_status(self, status):
        self.icon.title = "专属上游转发 · " + status

    def stop(self):
        self.icon.stop()
        self.thread.join(timeout=2)


class RelayWindow:
    def __init__(self, root, config_path, minimized=False, restore_requested=None):
        self.root = root
        self.path = Path(config_path).resolve()
        self.events = queue.Queue(maxsize=1000)
        self.worker = None
        self.loop = None
        self.task = None
        self.fleet = None
        self.backend_profiles_draft = None
        self.stop_requested = threading.Event()
        self.backend_states = {}
        self.closing = False
        self.tray = None
        self.tray_ready = False
        self.restore_requested = restore_requested or (lambda: False)
        if sys.platform == "win32":
            self.root.withdraw()
        self.saved = {}
        load_error = None
        if self.path.exists():
            try:
                self.saved = normalize_config(json.loads(self.path.read_text(encoding="utf-8-sig")))
            except (OSError, ValueError, TypeError) as exc:
                self.saved = {}
                load_error = "原配置读取失败，请重新填写服务器地址和密钥。"
        self.server = tk.StringVar(value=self.saved.get("server") or self.saved.get("server_url") or "")
        self.token = tk.StringVar(value="" if self.saved.get("auth_key") else self.saved.get("pairing_key", self.saved.get("token", "")))
        self.pairing_status = tk.StringVar(value="已配对，认证已保存；配对密钥变更不影响此客户端。" if self.saved.get("auth_key") else "尚未配对；首次连接后自动保存认证，无需再次填写配对密钥。")
        self.backend_status_text = tk.StringVar(value="")
        self.autostart = tk.BooleanVar(value=self.saved.get("autostart", True))
        self.auto_connect = tk.BooleanVar(value=self.saved.get("auto_connect", True))
        self.status = tk.StringVar(value="未连接")
        self.root.title("专属上游转发")
        self.root.geometry("680x580")
        self.root.minsize(630, 550)
        frame = ttk.Frame(root, padding=22)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="连接你的服务器", font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w")
        ttk.Label(frame, text="首次填写服务器地址和后台配对密钥，双向内容始终加密。").pack(anchor="w", pady=(5, 16))
        ttk.Label(frame, text="启动、最小化和关闭均驻留托盘；右键托盘图标选择「退出」结束程序。").pack(anchor="w", pady=(0, 10))
        ttk.Label(frame, text="服务器域名 / IP（可带端口）").pack(anchor="w")
        self.server_entry = ttk.Entry(frame, textvariable=self.server)
        self.server_entry.pack(fill="x", pady=(5, 3))
        ttk.Label(frame, text="默认 WSS；仅需无 TLS 连接时明确填写 ws:// 或 http:// 地址。").pack(anchor="w")
        ttk.Label(frame, text="配对密钥（仅首次连接使用）").pack(anchor="w", pady=(14, 0))
        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(5, 12))
        self.token_entry = ttk.Entry(row, textvariable=self.token, show="*")
        self.token_entry.pack(side="left", fill="x", expand=True)
        show = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="显示", variable=show, command=lambda: self.token_entry.configure(show="" if show.get() else "*")).pack(side="left", padx=(10, 0))
        ttk.Label(frame, textvariable=self.pairing_status).pack(anchor="w", pady=(0, 10))
        self.backend_button = ttk.Button(frame, text="管理多个后台…", command=self.manage_backends)
        self.backend_button.pack(anchor="w", pady=(0, 12))
        ttk.Label(frame, textvariable=self.backend_status_text, justify="left", wraplength=630).pack(anchor="w")
        if self.saved.get("auth_key"):
            self.token_entry.configure(state="disabled")
        ttk.Checkbutton(frame, text="开机自动运行（登录 Windows 后）", variable=self.autostart).pack(anchor="w")
        ttk.Checkbutton(frame, text="启动后自动连接", variable=self.auto_connect).pack(anchor="w", pady=(5, 14))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        self.connect_button = ttk.Button(buttons, text="保存并连接", command=self.connect)
        self.connect_button.pack(side="left")
        self.stop_button = ttk.Button(buttons, text="断开连接", command=self.disconnect, state="disabled")
        self.stop_button.pack(side="left", padx=10)
        self.save_button = ttk.Button(buttons, text="保存设置", command=self.save)
        self.save_button.pack(side="left")
        self.reset_button = ttk.Button(buttons, text="重新配对", command=self.reset_pairing)
        self.reset_button.pack(side="left", padx=10)
        ttk.Label(buttons, textvariable=self.status).pack(side="right")
        self.output = scrolledtext.ScrolledText(frame, height=8, wrap="word", state="disabled", font=("Consolas", 9))
        self.output.pack(fill="both", expand=True, pady=(16, 0))
        self.handler = QueueLog(self.event)
        self.logger = logging.getLogger("tvk-relay")
        self.logger.setLevel(logging.INFO)
        self.logger.addHandler(self.handler)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.root.bind("<Unmap>", self.on_minimize, add="+")
        self.poll = self.root.after(100, self.drain)
        if sys.platform == "win32":
            try:
                self.tray = TrayIcon(self.event)
            except Exception as exc:
                self.event("tray_error", type(exc).__name__)
        elif minimized:
            self.root.after(0, self.root.iconify)
        if load_error:
            self.event("log", load_error)
        profiles = self.saved.get("backends", [])
        can_auto_connect = (any(item.get("enabled", True) and item.get("server_url") and
                                (item.get("pairing_key") or item.get("auth_key")) for item in profiles)
                            if profiles else bool(self.server.get() and
                                (self.token.get() or self.saved.get("auth_key"))))
        if self.saved and self.auto_connect.get() and can_auto_connect:
            self.root.after(250, self.connect)
        else:
            self.server_entry.focus_set()

    def event(self, kind, value):
        with contextlib.suppress(queue.Full):
            self.events.put_nowait((kind, value))

    def hide_to_tray(self):
        if not self.closing:
            if self.tray_ready:
                self.root.withdraw()
            else:
                self.root.iconify()

    def on_minimize(self, event):
        if event.widget is self.root and self.root.state() == "iconic":
            self.hide_to_tray()

    def show_window(self):
        if not self.closing:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            self.root.focus_force()

    def save(self):
        if self.worker and self.worker.is_alive():
            return None
        try:
            values = dict(self.saved, server=self.server.get(), pairing_key=self.token.get(),
                          autostart=self.autostart.get(), auto_connect=self.auto_connect.get())
            profiles = [dict(item) for item in values.get("backends", [])]
            if profiles:
                profiles[0].update(server=self.server.get(), pairing_key=self.token.get())
                if self.token.get():
                    for key in ("agent_id", "auth_key", "auth_server"):
                        profiles[0].pop(key, None)
                values["backends"] = profiles
            config = normalize_config(values)
            save_config(self.path, config)
            set_autostart(config["autostart"], self.path)
            self.saved = config
            self.event("log", "设置已保存。")
            return config
        except (ValueError, OSError) as exc:
            messagebox.showerror("无法保存设置", str(exc), parent=self.root)
            return None

    def manage_backends(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("后台连接列表")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("760x390")
        ttk.Label(dialog, text="每个后台独立配对和保存认证；可在运行期间单独连接、断开或编辑。", padding=(12, 10)).pack(anchor="w")
        columns = ("name", "server", "pairing", "connection")
        listing = ttk.Treeview(dialog, columns=columns, show="headings", selectmode="browse", height=9)
        listing.heading("name", text="名称")
        listing.heading("server", text="服务器")
        listing.heading("pairing", text="认证")
        listing.heading("connection", text="连接状态")
        listing.column("name", width=125)
        listing.column("server", width=310)
        listing.column("pairing", width=75, anchor="center")
        listing.column("connection", width=100, anchor="center")
        listing.pack(fill="both", expand=True, padx=12, pady=4)
        profiles = [dict(item) for item in self.saved.get("backends", [])]
        if not profiles:
            profiles = [{key: value for key, value in self.saved.items() if key != "backends"}]
        self.backend_profiles_draft = profiles

        def refresh(selected=None):
            if selected is None:
                selection = listing.selection()
                selected = int(selection[0]) if selection else 0
            listing.delete(*listing.get_children())
            for index, item in enumerate(profiles):
                listing.insert("", "end", iid=str(index), values=(
                    item.get("name", f"后台 {index + 1}"), item.get("server", item.get("server_url", "")),
                    "已配对" if item.get("auth_key") else "待配对",
                    self.backend_states.get(item.get("profile_id"), (0, "未连接"))[1]))
            if profiles:
                index = min(selected, len(profiles) - 1)
                listing.selection_set(str(index))

        def edit_profile(index=None):
            current = dict(profiles[index]) if index is not None else {}
            editor = tk.Toplevel(dialog)
            editor.title("编辑后台" if index is not None else "添加后台")
            editor.transient(dialog)
            editor.grab_set()
            editor.resizable(False, False)
            body = ttk.Frame(editor, padding=16)
            body.pack(fill="both", expand=True)
            name = tk.StringVar(value=current.get("name", f"后台 {len(profiles) + 1}"))
            address = tk.StringVar(value=current.get("server", current.get("server_url", "")))
            key = tk.StringVar(value="" if current.get("auth_key") else current.get("pairing_key", ""))
            ttk.Label(body, text="名称").grid(row=0, column=0, sticky="w", pady=5)
            ttk.Entry(body, textvariable=name, width=50).grid(row=0, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="服务器域名 / IP（可带端口）").grid(row=1, column=0, sticky="w", pady=5)
            ttk.Entry(body, textvariable=address, width=50).grid(row=1, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="配对密钥").grid(row=2, column=0, sticky="w", pady=5)
            entry = ttk.Entry(body, textvariable=key, width=50, show="*")
            entry.grid(row=2, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="已配对后台留空即可；填写新密钥会重新配对。", foreground="#555").grid(
                row=3, column=1, sticky="w", pady=(0, 8))
            def accept():
                item = dict(current, name=name.get().strip(), server=address.get().strip(), pairing_key=key.get())
                item.setdefault("profile_id", uuid.uuid4().hex)
                if key.get():
                    for field in ("agent_id", "auth_key", "auth_server", "token"):
                        item.pop(field, None)
                try:
                    normalized = normalize_config(item)
                    if index is None:
                        profiles.append(normalized)
                        target = len(profiles) - 1
                    else:
                        profiles[index] = normalized
                        target = index
                    refresh(target)
                    editor.destroy()
                except (ValueError, TypeError) as exc:
                    messagebox.showerror("后台配置无效", str(exc), parent=editor)
            ttk.Button(body, text="保存后台", command=accept).grid(row=4, column=1, sticky="e", pady=(8, 0))
            body.columnconfigure(1, weight=1)
            editor.wait_window()

        controls = ttk.Frame(dialog, padding=12)
        controls.pack(fill="x")
        ttk.Button(controls, text="添加", command=lambda: edit_profile()).pack(side="left")
        ttk.Button(controls, text="编辑", command=lambda: edit_profile(int(listing.selection()[0]))
                   if listing.selection() else None).pack(side="left", padx=6)
        def remove_profile():
            if len(profiles) <= 1:
                messagebox.showinfo("至少保留一个后台", "多后台模式至少需要配置一个后台。", parent=dialog)
                return
            if listing.selection():
                index = int(listing.selection()[0])
                profiles.pop(index)
                refresh(index)
        ttk.Button(controls, text="删除", command=remove_profile).pack(side="left")
        def selected_index():
            return int(listing.selection()[0]) if listing.selection() else None
        def toggle_selected():
            index = selected_index()
            if index is None:
                return
            profile = profiles[index]
            profile_id = profile.get("profile_id")
            if self.worker and self.worker.is_alive() and (
                    not self.fleet or not self.loop or self.fleet._loop is None):
                messagebox.showinfo("后台管理器正在启动", "请稍候片刻，后台管理器启动后即可操作。", parent=dialog)
                return
            if not self.fleet or not self.loop or not self.worker or not self.worker.is_alive():
                profile["enabled"] = not profile.get("enabled", True)
                refresh(index)
                return
            saved_ids = {item.get("profile_id") for item in self.saved.get("backends", [])}
            if not saved_ids and self.saved.get("profile_id"):
                saved_ids.add(self.saved["profile_id"])
            if profile_id not in saved_ids:
                messagebox.showinfo("请先保存后台列表", "新添加的后台需先点击“保存列表”，再连接。", parent=dialog)
                return
            # The Tk event queue can lag behind the asyncio loop.  Let the
            # fleet decide from its actual task state rather than the last
            # displayed status event.
            fleet = self.fleet
            async def toggle_and_snapshot():
                result = await fleet.toggle_backend(profile_id)
                return result, dict(fleet.config)
            future = asyncio.run_coroutine_threadsafe(
                toggle_and_snapshot(), self.loop)
            future.add_done_callback(lambda done, pid=profile_id: self._fleet_action_done(pid, done))
        toggle_button = ttk.Button(controls, text="连接 / 断开", command=toggle_selected)
        toggle_button.pack(side="left", padx=6)
        def apply_profiles():
            try:
                values = dict(self.saved)
                values["backends"] = profiles
                values["server"] = profiles[0].get("server", profiles[0].get("server_url", ""))
                values["pairing_key"] = profiles[0].get("pairing_key", "")
                config = normalize_config(values)
                if self.worker and self.worker.is_alive() and (
                        not self.fleet or not self.loop or self.fleet._loop is None):
                    messagebox.showinfo("后台管理器正在启动", "请稍候片刻，后台管理器启动后即可应用更改。", parent=dialog)
                    return
                if self.fleet and self.loop and self.worker and self.worker.is_alive():
                    future = asyncio.run_coroutine_threadsafe(
                        self.fleet.update_profiles(config["backends"]), self.loop)
                    future.add_done_callback(lambda done: self._fleet_update_done(done))
                    dialog.destroy()
                    self.event("log", f"正在应用 {len(profiles)} 个后台配置…")
                else:
                    save_config(self.path, config)
                    self.saved = config
                    self.server.set(config["server"])
                    self.token.set(config.get("pairing_key", ""))
                    self.token_entry.configure(state="disabled" if config.get("auth_key") else "normal")
                    self.pairing_status.set("已配对；多后台的认证分别保存。" if config.get("auth_key") else "尚未配对；首次连接后自动保存认证。")
                    self.event("log", f"已保存 {len(profiles)} 个后台配置。")
                    dialog.destroy()
            except (ValueError, OSError) as exc:
                messagebox.showerror("无法保存后台列表", str(exc), parent=dialog)
        ttk.Button(controls, text="保存列表", command=apply_profiles).pack(side="right")
        refresh()
        def poll_profiles():
            if not dialog.winfo_exists():
                return
            refresh()
            dialog.after(500, poll_profiles)
        dialog.after(500, poll_profiles)

    def _fleet_action_done(self, profile_id, future):
        try:
            _, config = future.result()
        except Exception as exc:
            self.event("fleet_error", str(exc))
        else:
            self.event("fleet_action", (profile_id, config))

    def _fleet_update_done(self, future):
        try:
            config = future.result()
        except Exception as exc:
            self.event("fleet_error", str(exc))
        else:
            self.event("config", config)

    def reset_pairing(self):
        if self.worker and self.worker.is_alive():
            return
        if self.saved.get("backends"):
            profiles = [dict(item) for item in self.saved["backends"]]
            first = profiles[0]
            for key in ("agent_id", "auth_key", "auth_server", "token"):
                first.pop(key, None)
            first["pairing_key"] = ""
            self.saved["backends"] = profiles
            for key in ("agent_id", "auth_key", "auth_server", "token"):
                self.saved.pop(key, None)
            self.saved["pairing_key"] = ""
        else:
            for key in ("agent_id", "auth_key", "auth_server", "token"):
                self.saved.pop(key, None)
            self.saved["pairing_key"] = ""
        self.token.set("")
        self.token_entry.configure(state="normal")
        self.pairing_status.set("请输入当前配对密钥，然后点击保存并连接。")
        self.token_entry.focus_set()
        self.event("log", "下次连接将重新配对主后台；其他后台认证保持不变。")

    def connect(self):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("程序正在运行", "修改连接地址或密钥后，请先断开连接再连接。", parent=self.root)
            return
        config = self.save()
        if config is None:
            return
        self.stop_requested.clear()
        self.backend_states.clear()
        self.backend_status_text.set("")
        self.connect_button.configure(state="disabled")
        for widget in (self.save_button, self.reset_button, self.server_entry, self.token_entry):
            widget.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status.set("正在连接…")
        self.event("log", "正在连接服务器，连接中断后将自动重连。")
        self.worker = threading.Thread(target=self.run, args=(config,), daemon=True)
        self.worker.start()

    def run(self, config):
        def paired(value):
            self.event("config", value)
        async def session():
            self.loop = asyncio.get_running_loop()
            # Use the Fleet even for a legacy one-backend config.  Otherwise
            # opening the manager while connected could only edit a draft,
            # not apply additions/removals to the active Agent.
            runner = AgentFleet(config, config_path=self.path,
                on_status=lambda profile_id, name, generation, state: self.event(
                    "backend_status", (profile_id, name, generation, state)),
                on_config=paired)
            self.fleet = runner
            # Legacy files are promoted to an in-memory one-profile list by
            # AgentFleet; expose that normalized view to status and manager UI.
            self.event("config", dict(runner.config))
            self.task = asyncio.create_task(runner.run())
            if self.stop_requested.is_set():
                self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.task
        try:
            asyncio.run(session())
        except Exception as exc:
            self.event("log", "程序运行失败：" + type(exc).__name__)
        finally:
            self.loop = self.task = None
            self.fleet = None
            self.event("stopped", None)

    def disconnect(self):
        self.stop_requested.set()
        if self.loop and self.task:
            with contextlib.suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self.task.cancel)
        self.stop_button.configure(state="disabled")
        self.status.set("正在断开…")

    def drain(self):
        if self.restore_requested():
            self.show_window()
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                self.output.configure(state="normal")
                self.output.insert("end", value + "\n")
                if int(self.output.index("end-1c").split(".")[0]) > 500:
                    self.output.delete("1.0", "100.0")
                self.output.see("end")
                self.output.configure(state="disabled")
            elif kind == "show":
                self.show_window()
            elif kind == "exit":
                self.exit_app()
                return
            elif kind == "tray_ready":
                self.tray_ready = True
                self.hide_to_tray()
            elif kind == "tray_error":
                self.show_window()
                messagebox.showerror("托盘启动失败", "无法创建托盘图标，请重新启动程序。错误：" + value, parent=self.root)
                self.exit_app()
                return
            elif kind == "status" and not self.stop_requested.is_set():
                self.status.set({"connecting": "正在连接…", "connected": "已连接",
                                 "disconnected": "已断开", "reconnecting": "等待自动重连…"}[value])
            elif kind == "backend_status" and not self.stop_requested.is_set():
                profile_id, name, generation, state = value
                previous = self.backend_states.get(profile_id)
                if previous is not None and generation < previous[0]:
                    continue
                display = {"connecting": "连接中", "connected": "已连接",
                           "disconnected": "已断开", "reconnecting": "重连中"}.get(state, state)
                self.backend_states[profile_id] = (generation, display)
                connected = sum(value[1] == "已连接" for value in self.backend_states.values())
                self.status.set(f"{connected}/{len(self.saved.get('backends', []))} 个后台已连接")
                self.backend_status_text.set("后台状态：" + "；".join(
                    f"{item.get('name', f'后台 {index + 1}')}: "
                    f"{self.backend_states.get(item.get('profile_id'), (0, '等待连接' if item.get('enabled', True) else '已断开'))[1]}"
                    for index, item in enumerate(self.saved.get("backends", []))))
                self.event("log", f"[{name}] {display}")
            elif kind == "config":
                self.saved = value
                if self.backend_profiles_draft is not None and value.get("backends"):
                    by_id = {item.get("profile_id"): item for item in value["backends"]}
                    for draft in self.backend_profiles_draft:
                        latest = by_id.get(draft.get("profile_id"))
                        if latest is not None:
                            # Keep edits in progress, but prevent Save list
                            # from reverting a runtime connect/disconnect.
                            draft["enabled"] = latest.get("enabled", True)
                backends = value.get("backends", [])
                live_ids = {item.get("profile_id") for item in backends}
                connected = sum(
                    self.backend_states.get(item.get("profile_id"), (0, ""))[1] == "已连接"
                    for item in backends)
                self.backend_status_text.set("后台状态：" + "；".join(
                    f"{item.get('name', f'后台 {index + 1}')}: "
                    f"{self.backend_states.get(item.get('profile_id'), (0, '等待连接' if item.get('enabled', True) else '已断开'))[1]}"
                    for index, item in enumerate(backends)))
                for profile_id in list(self.backend_states):
                    if profile_id not in live_ids:
                        del self.backend_states[profile_id]
                if self.worker and self.worker.is_alive() and backends:
                    self.status.set(f"{connected}/{len(backends)} 个后台已连接")
                primary = value.get("backends", [value])[0]
                self.server.set(primary.get("server") or primary.get("server_url", ""))
                self.token.set("" if primary.get("auth_key") else primary.get("pairing_key", ""))
                if primary.get("auth_key"):
                    self.pairing_status.set("已配对，认证已保存；配对密钥变更不影响此客户端。")
                else:
                    self.pairing_status.set("尚未配对；首次连接后自动保存认证。")
            elif kind == "stopped":
                self.status.set("已停止")
                if self.saved.get("backends"):
                    for item in self.saved["backends"]:
                        profile_id = item.get("profile_id")
                        generation = self.backend_states.get(profile_id, (0, ""))[0] + 1
                        self.backend_states[profile_id] = (generation, "已断开")
                    self.backend_status_text.set("后台状态：" + "；".join(
                        f"{item.get('name', f'后台 {index + 1}')}: 已断开"
                        for index, item in enumerate(self.saved["backends"])))
                self.connect_button.configure(state="normal")
                self.stop_button.configure(state="disabled")
                for widget in (self.save_button, self.reset_button, self.server_entry):
                    widget.configure(state="normal")
                self.token_entry.configure(state="disabled" if self.saved.get("auth_key") else "normal")
            elif kind == "fleet_error":
                messagebox.showerror("后台操作失败", value, parent=self.root)
            elif kind == "fleet_action":
                profile_id, config = value
                self.saved = config
                if self.backend_profiles_draft is not None:
                    current = next((item for item in config["backends"]
                                    if item.get("profile_id") == profile_id), None)
                    draft = next((item for item in self.backend_profiles_draft
                                  if item.get("profile_id") == profile_id), None)
                    if current is not None and draft is not None:
                        draft["enabled"] = current.get("enabled", True)
                self.event("log", "后台连接状态已更新。")
        if self.tray_ready and self.tray:
            with contextlib.suppress(Exception):
                self.tray.set_status(self.status.get())
        if not self.closing:
            self.poll = self.root.after(100, self.drain)

    def exit_app(self):
        if self.closing:
            return
        self.closing = True
        self.root.after_cancel(self.poll)
        self.disconnect()
        deadline = time.monotonic() + 5
        def finish():
            if self.worker and self.worker.is_alive() and time.monotonic() < deadline:
                self.root.after(100, finish)
            else:
                if self.tray:
                    self.tray.stop()
                self.logger.removeHandler(self.handler)
                self.root.destroy()
        finish()


def run_gui(config_path, minimized=False):
    handle = None
    restore = None
    restore_requested = None
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.windll.kernel32
        kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateEventW.restype = wintypes.HANDLE
        kernel.SetEvent.argtypes = [wintypes.HANDLE]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        identity = hashlib.sha256(str(Path(config_path).resolve()).lower().encode()).hexdigest()[:24]
        restore = kernel.CreateEventW(None, False, False, "Local\\TVKRelayShow-" + identity)
        handle = kernel.CreateMutexW(None, False, "Local\\TVKRelay-" + identity)
        if kernel.GetLastError() == 183:
            kernel.SetEvent(restore)
            kernel.CloseHandle(restore)
            kernel.CloseHandle(handle)
            return
        restore_requested = lambda: kernel.WaitForSingleObject(restore, 0) == 0
    root = tk.Tk()
    if sys.platform == "win32":
        root.withdraw()
    if sys.platform == "win32":
        ttk.Style(root).theme_use("vista")
    window = RelayWindow(root, config_path, minimized=minimized, restore_requested=restore_requested)
    root.mainloop()
    # Tk objects must be released on the UI thread, even when the background
    # asyncio worker was the last caller to hold a reference to the window.
    del window, root
    gc.collect()
    if handle:
        kernel.CloseHandle(restore)
        kernel.CloseHandle(handle)
