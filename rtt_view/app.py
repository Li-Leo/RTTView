"""Tk interface for device discovery and the RTT console."""

from __future__ import annotations

import queue
import tkinter as tk
from tkinter import filedialog, ttk

from .backend import JLinkBackend
from .core import (
    ENDINGS, Channel, Connection, ReceiveHistory, SessionWorker, encode_payload, parse_address,
    parse_speed,
)
from .settings import load_settings, save_settings, settings_path


BG = "#edf2f7"
PAPER = "#ffffff"
TEXT_BG = "#f5f8fc"
INK = "#1e2d41"
MUTED = "#536680"
ACCENT = "#135f8e"
FONT = ("Microsoft YaHei UI", 10)
MONO = ("Consolas", 11)
STATUS = {
    "idle": ("未连接", "#e1e8f0", "#3d526d"),
    "connecting": ("连接中", "#dceffc", "#124d76"),
    "searching": ("等待 RTT", "#fff0d1", "#7c4900"),
    "ready": ("RTT 就绪", "#d9f5ec", "#106753"),
    "disconnecting": ("正在断开", "#e1e8f0", "#3d526d"),
}


class App:
    def __init__(self, root: tk.Tk, *, backend_factory=JLinkBackend):
        self.root = root
        self.worker = SessionWorker(backend_factory)
        self.history = ReceiveHistory()
        self.path = settings_path()
        saved = load_settings(self.path)
        self.dll = saved.dll if saved else ""
        self.preferred_serial = saved.serial if saved else None
        self.phase = "idle"
        self.scanning = False
        self.closing = False
        self.sending = False
        self.generation = 0
        self.total_received = 0
        self.probes = {}
        self.chips = ()
        self.chip_names = {}
        self.up_channels = {}
        self.down_channels = {}
        self.probe = tk.StringVar()
        self.chip = tk.StringVar(value=saved.chip if saved else "")
        self.interface = tk.StringVar(value=saved.interface if saved else "SWD")
        self.speed = tk.StringVar(value=str(saved.speed) if saved else "4000")
        self.address = tk.StringVar(value=f"0x{saved.address:08X}" if saved and saved.address else "")
        self.dll_label = tk.StringVar(value="正在查找 SEGGER DLL…")
        self.message = tk.StringVar(value="选择探针和芯片后连接。")
        self.up = tk.StringVar()
        self.down = tk.StringVar()
        self.rx_mode = tk.StringVar(value="UTF-8")
        self.tx_mode = tk.StringVar(value="UTF-8")
        self.ending = tk.StringVar(value="LF")
        self.follow = tk.BooleanVar(value=True)
        self.rx_count = tk.StringVar(value="已接收 0 字节")
        self.tx_status = tk.StringVar()
        self._build()
        self.chip.trace_add("write", self._filter_chips)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self._scan()
        self.root.after(30, self._service)

    def _build(self) -> None:
        root = self.root
        root.title("RTTView · J-Link RTT")
        root.geometry("1060x730")
        root.minsize(820, 600)
        root.configure(background=BG)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=FONT, foreground=INK)
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PAPER)
        style.configure("TLabel", background=BG)
        style.configure("Panel.TLabel", background=PAPER)
        style.configure("Subtle.TLabel", foreground=MUTED, background=PAPER)
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 21, "bold"))
        style.configure("Section.TLabel", font=("Microsoft YaHei UI", 11, "bold"), background=PAPER)
        style.configure("TButton", padding=(10, 6), background="#e4ebf3", borderwidth=0)
        style.map("TButton", background=[("disabled", "#eef2f6"), ("active", "#d5e1ee")])
        style.configure("Primary.TButton", background=ACCENT, foreground=PAPER)
        style.map(
            "Primary.TButton", background=[("disabled", "#e4ebf3"), ("active", "#0c4d77")],
            foreground=[("disabled", "#78879a")],
        )
        style.configure("TEntry", padding=4, fieldbackground=PAPER)
        style.configure("TCombobox", padding=4, fieldbackground=PAPER)
        style.map("TCombobox", fieldbackground=[("readonly", PAPER)])
        style.configure("TCheckbutton", background=PAPER)

        page = ttk.Frame(root, padding=(22, 12, 22, 14))
        page.pack(fill="both", expand=True)
        page.columnconfigure(0, weight=1)
        page.rowconfigure(2, weight=1)

        header = ttk.Frame(page)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        ttk.Label(header, text="J-Link RTT", style="Title.TLabel").pack(side="left")
        self.badge = tk.Label(header, font=FONT, padx=12, pady=4, borderwidth=0)
        self.badge.pack(side="right")

        config = ttk.Frame(page, style="Panel.TFrame", padding=(14, 10))
        config.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        config.columnconfigure(0, weight=2)
        config.columnconfigure(1, weight=3)
        ttk.Label(config, text="连接配置", style="Section.TLabel").grid(
            row=0, column=0, columnspan=6, sticky="w", pady=(0, 6),
        )
        self.probe_box = self._combo(config, self.probe, (), 20)
        self.chip_box = self._combo(config, self.chip, (), 24, state="normal")
        self.interface_box = self._combo(config, self.interface, ("SWD", "JTAG"), 6)
        self.speed_entry = ttk.Entry(config, textvariable=self.speed, width=8)
        self.address_entry = ttk.Entry(config, textvariable=self.address, width=12)
        fields = (
            ("USB 探针", self.probe_box), ("目标芯片", self.chip_box),
            ("接口", self.interface_box), ("速率（kHz）", self.speed_entry),
            ("RTT 地址（留空自动）", self.address_entry),
        )
        for column, (label, widget) in enumerate(fields):
            ttk.Label(config, text=label, style="Subtle.TLabel").grid(
                row=1, column=column, sticky="w", padx=(0, 10),
            )
            widget.grid(row=2, column=column, sticky="ew", padx=(0, 10), pady=(3, 0))
        self.connect_button = ttk.Button(
            config, text="连接", style="Primary.TButton", command=self._toggle_connection, width=9,
        )
        self.connect_button.grid(row=2, column=5)
        config_bar = ttk.Frame(config, style="Panel.TFrame")
        config_bar.grid(row=3, column=0, columnspan=6, sticky="ew", pady=(9, 0))
        self.refresh_button = ttk.Button(config_bar, text="刷新探针", command=self._scan)
        self.dll_button = ttk.Button(config_bar, text="选择 DLL", command=self._pick_dll)
        self.auto_button = ttk.Button(config_bar, text="自动检测", command=self._auto_dll)
        for button in (self.refresh_button, self.dll_button, self.auto_button):
            button.pack(side="left", padx=(0, 7))
        ttk.Label(config_bar, textvariable=self.dll_label, style="Subtle.TLabel").pack(side="left")

        rx = ttk.Frame(page, style="Panel.TFrame", padding=(14, 10))
        rx.grid(row=2, column=0, sticky="nsew", pady=(0, 10))
        rx.rowconfigure(1, weight=1)
        rx.columnconfigure(0, weight=1)
        rx_bar = ttk.Frame(rx, style="Panel.TFrame")
        rx_bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(rx_bar, text="接收", style="Section.TLabel").pack(side="left", padx=(0, 12))
        self.up_box = self._combo(rx_bar, self.up, (), 20)
        self.up_box.pack(side="left", padx=(0, 8))
        self.up_box.bind("<<ComboboxSelected>>", self._change_channel)
        rx_format = self._combo(rx_bar, self.rx_mode, ("UTF-8", "HEX"), 6)
        rx_format.pack(side="left")
        rx_format.bind("<<ComboboxSelected>>", lambda _: self._render_receive())
        ttk.Button(rx_bar, text="清空", command=self._clear_receive).pack(side="right")
        ttk.Checkbutton(rx_bar, text="自动滚动", variable=self.follow).pack(side="right", padx=10)
        self.console = tk.Text(
            rx, height=6, wrap="char", font=MONO, state="disabled", bg=TEXT_BG, fg=INK,
            selectbackground="#d5e6f8", selectforeground=INK, padx=12, pady=10, borderwidth=0,
            highlightthickness=0,
        )
        self.console.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(rx, orient="vertical", command=self.console.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.console.configure(yscrollcommand=scrollbar.set)
        ttk.Label(rx, textvariable=self.rx_count, style="Subtle.TLabel").grid(
            row=2, column=0, sticky="w", pady=(6, 0),
        )

        tx = ttk.Frame(page, style="Panel.TFrame", padding=(14, 10))
        tx.grid(row=3, column=0, sticky="ew")
        tx.columnconfigure(0, weight=1)
        tx_bar = ttk.Frame(tx, style="Panel.TFrame")
        tx_bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(tx_bar, text="发送", style="Section.TLabel").pack(side="left", padx=(0, 12))
        self.down_box = self._combo(tx_bar, self.down, (), 20)
        self.down_box.pack(side="left", padx=(0, 8))
        tx_format = self._combo(tx_bar, self.tx_mode, ("UTF-8", "HEX"), 6)
        tx_format.pack(side="left")
        tx_format.bind("<<ComboboxSelected>>", lambda _: self._set_controls())
        ttk.Label(tx_bar, text="行尾", style="Subtle.TLabel").pack(side="left", padx=(12, 5))
        self.ending_box = self._combo(tx_bar, self.ending, tuple(ENDINGS), 5)
        self.ending_box.pack(side="left")
        ttk.Label(tx_bar, textvariable=self.tx_status, style="Subtle.TLabel").pack(
            side="right", padx=(5, 0),
        )
        self.input = tk.Text(
            tx, height=3, wrap="char", font=MONO, padx=8, pady=6, bg=TEXT_BG, fg=INK,
            highlightthickness=1, highlightbackground="#dce5ef", highlightcolor=ACCENT,
            borderwidth=0,
        )
        self.input.grid(row=1, column=0, sticky="ew", padx=(0, 8))
        self.input.bind("<Control-Return>", self._send_shortcut)
        self.send_button = ttk.Button(
            tx, text="发送", style="Primary.TButton", command=self._send, width=9,
        )
        self.send_button.grid(row=1, column=1, sticky="se")
        self.footer = ttk.Label(page, textvariable=self.message, foreground=MUTED, wraplength=930)
        self.footer.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        self.footer.bind("<Configure>", lambda event: self.footer.configure(wraplength=event.width))
        self._set_controls()

    @staticmethod
    def _combo(parent, variable, values, width, *, state="readonly"):
        return ttk.Combobox(parent, textvariable=variable, values=values, width=width, state=state)

    def _set_controls(self) -> None:
        title, background, foreground = STATUS[self.phase]
        self.badge.configure(text=title, bg=background, fg=foreground)
        editable = self.phase == "idle" and not self.scanning
        for widget in (self.chip_box, self.speed_entry, self.address_entry):
            widget.configure(state="normal" if editable else "disabled")
        for widget in (self.probe_box, self.interface_box):
            widget.configure(state="readonly" if editable else "disabled")
        for widget in (self.refresh_button, self.dll_button, self.auto_button):
            widget.configure(state="normal" if editable else "disabled")
        can_connect = editable and bool(self.probes and self.chips)
        can_disconnect = self.phase in ("connecting", "searching", "ready")
        self.connect_button.configure(
            text="断开" if self.phase != "idle" else "连接",
            state="normal" if can_connect or can_disconnect else "disabled",
        )
        ready = self.phase == "ready"
        self.up_box.configure(state="readonly" if ready and self.up_channels else "disabled")
        can_send = ready and bool(self.down_channels) and not self.sending
        self.down_box.configure(state="readonly" if can_send else "disabled")
        self.send_button.configure(state="normal" if can_send else "disabled")
        self.ending_box.configure(state="readonly" if self.tx_mode.get() == "UTF-8" else "disabled")

    def _filter_chips(self, *_) -> None:
        query = self.chip.get().strip().casefold()
        matches = [chip for chip in self.chips if query in chip.casefold()]
        matches.sort(key=lambda chip: not chip.casefold().startswith(query))
        self.chip_box.configure(values=matches[:60])

    def _pick_dll(self) -> None:
        selected = filedialog.askopenfilename(
            title="选择 64 位 J-Link DLL", filetypes=[("J-Link DLL", "*.dll")], parent=self.root,
        )
        if selected:
            self.dll = selected
            self._scan()

    def _auto_dll(self) -> None:
        self.dll = ""
        self._scan()

    def _scan(self) -> None:
        self.preferred_serial = self.probes.get(self.probe.get(), self.preferred_serial)
        self.scanning = True
        self.dll_label.set("正在加载 SEGGER DLL…")
        self.message.set("正在枚举 USB 探针和目标芯片…")
        self._set_controls()
        self.worker.discover(self.dll)

    def _toggle_connection(self) -> None:
        if self.phase != "idle":
            self.phase = "disconnecting"
            self.message.set("正在释放 J-Link…")
            self._set_controls()
            self.worker.disconnect()
            return
        try:
            serial = self.probes.get(self.probe.get())
            if serial is None:
                raise ValueError("请选择 USB 探针。")
            chip = self.chip_names.get(self.chip.get().strip().casefold())
            if not chip:
                raise ValueError("请输入芯片型号并从下拉列表选择。")
            config = Connection(
                serial, chip, self.interface.get(), parse_speed(self.speed.get()),
                parse_address(self.address.get()), self.dll,
            )
        except ValueError as exc:
            self.message.set(str(exc))
            return
        self.phase = "connecting"
        self.message.set("正在连接 J-Link…")
        self.generation += 1
        self.total_received = 0
        self.history.clear()
        self._render_receive()
        self.tx_status.set("")
        self._set_controls()
        self.worker.connect(config, self.generation)

    @staticmethod
    def _set_channels(box, variable, channels: tuple[Channel, ...]) -> dict[str, int]:
        values = {
            f"{item.index} · {item.name or '通道'} ({item.size} B)": item.index
            for item in channels
        }
        box.configure(values=tuple(values))
        variable.set(next(iter(values), "无可用通道"))
        return values

    def _change_channel(self, _event=None) -> None:
        self.generation += 1
        self.worker.select_up(self.up_channels.get(self.up.get()), self.generation)
        self.history.clear()
        self._render_receive()

    def _clear_receive(self) -> None:
        self.worker.received.reset(self.generation)
        self.history.clear()
        self._render_receive()

    def _render_receive(self) -> None:
        self._update_console(self.history.render(self.rx_mode.get()), replace=True)
        self._update_count()

    def _update_console(self, text: str, *, replace: bool) -> None:
        if not text and not replace:
            return
        position = self.console.yview()[0]
        self.console.configure(state="normal")
        if replace:
            self.console.delete("1.0", "end")
        self.console.insert("end", text)
        self.console.configure(state="disabled")
        if self.follow.get():
            self.console.see("end")
        elif replace:
            self.console.yview_moveto(position)

    def _update_count(self) -> None:
        suffix = f"   ·   已滚出显示区 {self.history.omitted:,} 字节" if self.history.omitted else ""
        self.rx_count.set(f"已接收 {self.total_received:,} 字节{suffix}")

    def _send_shortcut(self, _event):
        self._send()
        return "break"

    def _send(self) -> None:
        index = self.down_channels.get(self.down.get())
        if self.phase != "ready" or self.sending or index is None:
            return
        try:
            payload = encode_payload(self.input.get("1.0", "end-1c"), self.tx_mode.get(), self.ending.get())
        except ValueError as exc:
            self.tx_status.set(str(exc))
            return
        self.sending = True
        self.tx_status.set(f"正在发送 {len(payload):,} 字节…")
        self._set_controls()
        self.worker.send(index, payload)

    def _handle(self, kind, value) -> None:
        if kind == "catalog":
            self.scanning = False
            self.chips = value.chips
            self.chip_names = {chip.casefold(): chip for chip in self.chips}
            self._filter_chips()
            self.probes = {f"{item.model} · {item.serial}": item.serial for item in value.probes}
            self.probe_box.configure(values=tuple(self.probes))
            match = next((label for label, serial in self.probes.items() if serial == self.preferred_serial), "")
            self.probe.set(match or (next(iter(self.probes)) if len(self.probes) == 1 else ""))
            self.dll_label.set(f"DLL {value.version} · {value.path}")
            if self.probes:
                self.message.set("选择探针和芯片后连接。")
            else:
                self.message.set("未检测到 USB J-Link。连接探针后点击「刷新探针」。")
        elif kind == "discover_failed":
            self.scanning = False
            self.chips, self.probes, self.chip_names = (), {}, {}
            self._filter_chips()
            self.probe_box.configure(values=())
            self.probe.set("")
            self.dll_label.set("SEGGER DLL 未加载")
            self.message.set(value)
        elif kind == "state":
            phase, message = value
            if self.phase == "disconnecting" and phase != "idle":
                return
            self.phase = phase
            self.message.set(message)
            if phase == "idle":
                self.up_channels = self._set_channels(self.up_box, self.up, ())
                self.down_channels = self._set_channels(self.down_box, self.down, ())
        elif kind == "ready":
            if self.phase == "disconnecting":
                return
            config, up, down = value
            self.phase = "ready"
            self.up_channels = self._set_channels(self.up_box, self.up, up)
            self.down_channels = self._set_channels(self.down_box, self.down, down)
            self.preferred_serial = config.serial
            message = f"{config.chip} 已连接 · {config.interface} · {config.speed} kHz"
            try:
                save_settings(self.path, config)
            except OSError as exc:
                message += f"。配置保存失败（{exc}）。"
            self.message.set(message)
        elif kind == "sent":
            sent, total, message = value
            self.sending = False
            self.tx_status.set(f"{message} · 已写入 {sent:,} / {total:,} 字节")
        self._set_controls()

    def _service(self) -> None:
        while True:
            try:
                kind, value = self.worker.events.get_nowait()
            except queue.Empty:
                break
            if kind == "closed":
                self.root.destroy()
                return
            if not self.closing:
                self._handle(kind, value)
        if not self.closing:
            data, total, omitted = self.worker.received.drain()
            if data or omitted:
                text, replace = self.history.append(data, omitted, self.rx_mode.get())
                self._update_console(text, replace=replace)
            if total != self.total_received or data or omitted:
                self.total_received = total
                self._update_count()
        self.root.after(30, self._service)

    def close(self) -> None:
        if not self.closing:
            self.closing = True
            self.root.withdraw()
            self.worker.shutdown()


def main() -> None:
    root = tk.Tk()
    App(root)
    root.mainloop()
