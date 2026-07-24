"""置顶小工具栏：录制 / 完成录制 / 回放 / 停止 / 历史回放。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from tkinter import messagebox
from typing import Callable, TextIO

from rpa.config import ENGINE_CONFIG, GENERATED_DIR, RECORDINGS_DIR, ROOT, STOP_HOTKEY
from rpa.engine_main import build_self_command
from rpa.model import Session


CONTROL_FILE = GENERATED_DIR / ".rpa_play_control.json"
NOTES_FILE = GENERATED_DIR / "history_notes.json"
SETTINGS_FILE = GENERATED_DIR / "toolbar_settings.json"

PROCESS_STOP_TIMEOUT_SECONDS = 2.0
PROCESS_TERMINATE_TIMEOUT_SECONDS = 2.0
PROCESS_KILL_TIMEOUT_SECONDS = 2.0
OUTPUT_JOIN_TIMEOUT_SECONDS = 2.0
OUTPUT_COORDINATOR_WAIT_SECONDS = 0.5
OUTPUT_COORDINATOR_DEADLINE_SECONDS = 2.0

BTN_RECORD = "● 录制"
BTN_RECORDING = "● 录制中"
BTN_STOP_RECORD = "■ 完成"
BTN_PLAY = "> 回放"
BTN_STOP_PLAY = "■ 停止"
BTN_HISTORY = "= 历史"
BTN_LOG = "= 日志"

COLOR_RECORD = "#d64242"
COLOR_RECORDING = "#8f1f1f"
COLOR_STOP = "#6b7280"
COLOR_PLAY = "#2f7dd1"
COLOR_STOP_PLAY = "#b7791f"
COLOR_HISTORY = "#37516d"
COLOR_LOG = "#4b5563"
COLOR_DISABLED = "#4b5563"

MODE_DEFAULT = "默认"
MODE_MINIMIZE = "最小化"
MODE_HIDE = "自动隐藏"

STATE_READY = "就绪"
STATE_RECORDING = "录制中"
STATE_PLAYING = "回放中"
STATE_GENERATING = "生成中"


@dataclass
class RecordingItem:
    session_id: str
    json_path: Path
    created_at: str = ""
    app: str = ""
    steps: int = 0
    note: str = ""

    @property
    def label(self) -> str:
        parts = [self.session_id]
        if self.created_at:
            parts.append(self.created_at.replace("T", " ")[:19])
        if self.app:
            parts.append(self.app)
        if self.steps:
            parts.append(f"{self.steps} steps")
        if self.note:
            parts.append(f"备注: {self.note}")
        return "  |  ".join(parts)


def main() -> int:
    app = ToolbarApp()
    app.run()
    return 0


def current_engine_log_path(day: date | None = None) -> Path:
    current_day = day or date.today()
    return ENGINE_CONFIG.log_dir / f"engine-{current_day.isoformat()}.log"


class DatedOutputWriter:
    def __init__(
        self,
        log_dir: Path,
        *,
        date_provider: Callable[[], date] | None = None,
    ) -> None:
        self.log_dir = Path(log_dir).resolve()
        self._date_provider = date_provider or date.today
        self._lock = threading.Lock()

    def write(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            path = self.log_dir / f"engine-{self._date_provider().isoformat()}.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", newline="") as log:
                log.write(text)
                log.flush()


def _forward_process_output(stream: TextIO, writer: DatedOutputWriter) -> None:
    try:
        for text in stream:
            writer.write(text)
    except Exception as exc:
        writer.write(f"\n转发子进程输出失败：{exc!r}\n")
    finally:
        stream.close()


class ToolbarApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("RPA")
        self.root.attributes("-topmost", True)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.record_proc: subprocess.Popen | None = None
        self.play_proc: subprocess.Popen | None = None
        self._log_writer = DatedOutputWriter(ENGINE_CONFIG.log_dir)
        self._output_threads: dict[subprocess.Popen, threading.Thread] = {}
        self._output_coordinators: dict[subprocess.Popen, threading.Thread] = {}
        self._output_threads_lock = threading.RLock()
        self._closing = False
        self.play_log_path: Path | None = None
        self.play_log_offset = 0
        self.selected: RecordingItem | None = latest_recording()
        self._drag = None
        self.bar = None
        self.mini_frame = None
        self.mini_canvas = None
        self.mini_text = None
        self.history_panel = None
        self.history_list = None
        self.history_note = None
        self.history_search = None
        self.history_status = None
        self.log_panel = None
        self.log_text = None
        self.history_items: list[RecordingItem] = []
        self.history_all_items: list[RecordingItem] = []
        self.run_mode = tk.StringVar(value=load_settings().get("run_mode", MODE_DEFAULT))
        self.hidden_by_run = False
        self.minimized_by_run = False
        self.last_geometry: str | None = None
        self.history_was_open = False
        self.hotkey_handle = self._install_status_hotkey()

        self._build()
        self._build_miniball()
        self._build_history_panel()
        self._build_log_panel()
        self._place()
        self._write_control(paused=False, stop=False)
        self._poll()

    def run(self) -> None:
        self.root.mainloop()

    def _install_status_hotkey(self):
        try:
            import keyboard
            return keyboard.add_hotkey(STOP_HOTKEY, self._on_global_stop_hotkey)
        except Exception:
            return None

    def _on_global_stop_hotkey(self) -> None:
        try:
            self.root.after(0, self._mark_stopping_by_hotkey)
        except Exception:
            pass

    def _mark_stopping_by_hotkey(self) -> None:
        if self.record_proc and self.record_proc.poll() is None:
            self._set_state(STATE_GENERATING)
            self._set_miniball_text("生成")
        elif self.play_proc and self.play_proc.poll() is None:
            self._set_state(STATE_PLAYING)
            self._set_miniball_text("停止")

    def _build(self) -> None:
        self.root.configure(bg="#20242b")
        bar = tk.Frame(self.root, bg="#20242b", padx=6, pady=5)
        self.bar = bar
        bar.pack(fill="both", expand=True)
        bar.bind("<ButtonPress-1>", self._start_drag)
        bar.bind("<B1-Motion>", self._drag_window)

        self.btn_record = self._button(bar, BTN_RECORD, self.start_record, COLOR_RECORD, "#e45353")
        self.btn_stop_record = self._button(bar, BTN_STOP_RECORD, self.stop_record, COLOR_STOP, "#7b8493")
        self.btn_play = self._button(bar, BTN_PLAY, self.start_play, COLOR_PLAY, "#3b8be4")
        self.btn_stop_play = self._button(bar, BTN_STOP_PLAY, self.stop_play, COLOR_STOP_PLAY, "#c98a2b")
        self.btn_history = self._button(bar, BTN_HISTORY, self.choose_history, COLOR_HISTORY, "#466380")
        self.btn_log = self._button(bar, BTN_LOG, self.choose_log, COLOR_LOG, "#5b6472")
        for btn in (self.btn_record, self.btn_stop_record, self.btn_play,
                    self.btn_stop_play, self.btn_history, self.btn_log):
            btn.pack(side="left", padx=2)

        self.status = tk.StringVar(value=STATE_READY)
        label = tk.Label(bar, textvariable=self.status, fg="#cfd6e6", bg="#20242b",
                         padx=10, anchor="w", font=("Microsoft YaHei UI", 9))
        label.pack(side="left")

        mode = tk.OptionMenu(bar, self.run_mode, MODE_DEFAULT, MODE_MINIMIZE, MODE_HIDE)
        mode.configure(bg="#2b313a", fg="#ffffff", activebackground="#3a4250",
                       activeforeground="#ffffff", relief="flat", bd=0,
                       highlightthickness=0, padx=6, pady=2,
                       font=("Microsoft YaHei UI", 9))
        mode["menu"].configure(bg="#ffffff", fg="#111827",
                               activebackground="#2f7dd1", activeforeground="#ffffff",
                               font=("Microsoft YaHei UI", 9))
        mode.pack(side="left", padx=2)
        self.run_mode.trace_add("write", lambda *_: save_settings({"run_mode": self.run_mode.get()}))

    def _build_miniball(self) -> None:
        frame = tk.Frame(self.root, bg="#20242b", padx=4, pady=4)
        frame.bind("<ButtonPress-1>", self._start_drag)
        frame.bind("<B1-Motion>", self._drag_window)
        self.mini_frame = frame
        canvas = tk.Canvas(frame, width=54, height=54, bg="#20242b",
                           highlightthickness=0, cursor="hand2")
        canvas.create_oval(4, 4, 50, 50, fill="#8f1f1f", outline="#f87171", width=2,
                           tags=("ball",))
        self.mini_text = canvas.create_text(27, 27, text="运行", fill="white",
                                            font=("Microsoft YaHei UI", 9, "bold"),
                                            justify="center", tags=("ball",))
        canvas.pack()
        canvas.bind("<ButtonPress-1>", self._start_drag)
        canvas.bind("<B1-Motion>", self._drag_window)
        canvas.bind("<Double-Button-1>", lambda _e: self._restore_from_miniball())
        self.mini_canvas = canvas

    def _build_history_panel(self) -> None:
        panel = tk.Frame(self.root, bg="#eef2f7", padx=10, pady=8,
                         highlightthickness=1, highlightbackground="#cbd5e1")
        self.history_panel = panel

        top = tk.Frame(panel, bg="#eef2f7")
        top.pack(fill="x")
        tk.Label(top, text="历史录制", bg="#eef2f7", fg="#1f2937",
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        tk.Button(top, text="收起", command=self._hide_history, relief="flat",
                  bg="#d6dde8", padx=8).pack(side="right")

        search_row = tk.Frame(panel, bg="#eef2f7")
        search_row.pack(fill="x", pady=(8, 4))
        tk.Label(search_row, text="搜索", bg="#eef2f7", fg="#374151",
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.history_search = tk.Entry(search_row, relief="flat", bg="#ffffff",
                                       fg="#111827", font=("Microsoft YaHei UI", 9))
        self.history_search.pack(side="left", fill="x", expand=True, padx=(8, 6), ipady=4)
        self.history_search.bind("<Return>", lambda _e: self._search_history())
        self._panel_button(search_row, "搜索", self._search_history, "#2f7dd1").pack(side="left", padx=2)
        self._panel_button(search_row, "清空", self._clear_history_search, "#6b7280").pack(side="left", padx=2)

        list_frame = tk.Frame(panel, bg="#eef2f7")
        list_frame.pack(fill="both", expand=True, pady=(4, 6))
        self.history_list = tk.Listbox(panel, height=8, width=92, relief="flat",
                                       bg="#ffffff", fg="#111827",
                                       selectbackground="#2f7dd1",
                                       selectforeground="#ffffff",
                                       font=("Consolas", 9))
        self.history_list.pack(in_=list_frame, side="left", fill="both", expand=True)
        scroll = tk.Scrollbar(list_frame, orient="vertical", command=self.history_list.yview)
        scroll.pack(side="right", fill="y")
        self.history_list.configure(yscrollcommand=scroll.set)
        self.history_list.bind("<<ListboxSelect>>", self._on_history_select)
        self.history_list.bind("<Double-Button-1>", lambda _e: self._play_selected_history())

        note_row = tk.Frame(panel, bg="#eef2f7")
        note_row.pack(fill="x", pady=(2, 6))
        tk.Label(note_row, text="备注", bg="#eef2f7", fg="#374151",
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.history_note = tk.Entry(note_row, relief="flat", bg="#ffffff",
                                     fg="#111827", font=("Microsoft YaHei UI", 9))
        self.history_note.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=4)

        actions = tk.Frame(panel, bg="#eef2f7")
        actions.pack(fill="x")
        self.history_status = tk.StringVar(value="")
        tk.Label(actions, textvariable=self.history_status, bg="#eef2f7",
                 fg="#64748b", font=("Microsoft YaHei UI", 9)).pack(side="left")
        self._panel_button(actions, "删除", self._delete_selected_history, "#b42318").pack(side="right", padx=3)
        self._panel_button(actions, "保存备注", self._save_selected_note, "#37516d").pack(side="right", padx=3)
        self._panel_button(actions, "选择并回放", self._play_selected_history, "#2f7dd1").pack(side="right", padx=3)

    def _panel_button(self, parent, text, command, bg):
        return tk.Button(parent, text=text, command=command, relief="flat",
                         bg=bg, fg="white", activebackground=bg,
                         activeforeground="white", padx=10, pady=4,
                         cursor="hand2", bd=0, highlightthickness=0,
                         font=("Microsoft YaHei UI", 9))

    def _build_log_panel(self) -> None:
        panel = tk.Frame(self.root, bg="#eef2f7", padx=10, pady=8,
                         highlightthickness=1, highlightbackground="#cbd5e1")
        self.log_panel = panel

        top = tk.Frame(panel, bg="#eef2f7")
        top.pack(fill="x")
        tk.Label(top, text="运行日志", bg="#eef2f7", fg="#1f2937",
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        tk.Button(top, text="收起", command=self._hide_log, relief="flat",
                  bg="#d6dde8", padx=8).pack(side="right")
        self._panel_button(top, "清空", self._clear_log, "#6b7280").pack(side="right", padx=4)
        self._panel_button(top, "刷新", self._refresh_log_panel, "#2f7dd1").pack(side="right", padx=4)

        body = tk.Frame(panel, bg="#eef2f7")
        body.pack(fill="both", expand=True, pady=(8, 0))
        self.log_text = tk.Text(body, height=14, width=96, relief="flat",
                                bg="#0f172a", fg="#dbeafe", insertbackground="#dbeafe",
                                font=("Consolas", 9), wrap="none")
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll = tk.Scrollbar(body, orient="vertical", command=self.log_text.yview)
        scroll.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scroll.set)

    def _button(self, parent, text, command, bg, active_bg):
        return tk.Button(parent, text=text, command=command, relief="flat",
                         bg=bg, fg="white", activebackground=active_bg,
                         activeforeground="white", padx=9, pady=3,
                         cursor="hand2", bd=0, highlightthickness=0,
                         font=("Microsoft YaHei UI", 9, "bold"))

    def _place(self) -> None:
        self.root.update_idletasks()
        w = self.root.winfo_width()
        sw = self.root.winfo_screenwidth()
        self.root.geometry(f"+{max(20, sw - w - 60)}+40")

    def _start_drag(self, event) -> None:
        self._drag = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag_window(self, event) -> None:
        if not self._drag:
            return
        dx, dy = self._drag
        self.root.geometry(f"+{event.x_root - dx}+{event.y_root - dy}")

    def start_record(self) -> None:
        if self.record_proc and self.record_proc.poll() is None:
            self._info("正在录制中")
            return
        if self.play_proc and self.play_proc.poll() is None:
            self._info("请先停止当前回放")
            return
        GENERATED_DIR.mkdir(parents=True, exist_ok=True)
        cmd = build_self_command(["record", "-g", "--style", "runtime"])
        try:
            self.record_proc = self._popen(cmd)
        except Exception as e:
            self.record_proc = None
            self._set_recording_ui(False)
            self._info(f"启动录制失败：{e!r}")
            return
        self._set_recording_ui(True)
        self._set_state(STATE_RECORDING)
        self._apply_run_visibility("录制中")

    def stop_record(self) -> None:
        if not self.record_proc or self.record_proc.poll() is not None:
            self._info("当前没有录制进程")
            return
        try:
            import keyboard
            keyboard.send(STOP_HOTKEY)
            self._set_state(STATE_GENERATING)
            self._set_miniball_text("生成")
        except Exception as e:
            self._info(f"发送停止热键失败，可在控制台按 Ctrl+C：{e!r}")

    def start_play(self) -> None:
        item = self.selected or latest_recording()
        if not item:
            self._info("还没有历史录制")
            return
        self._start_play_item(item)

    def _start_play_item(self, item: RecordingItem) -> None:
        if self.record_proc and self.record_proc.poll() is None:
            self._info("请先完成录制")
            return
        if self.play_proc and self.play_proc.poll() is None:
            self._info("当前已有回放在运行")
            return
        script = ensure_runtime_script(item)
        if not script:
            self._info(f"生成回放脚本失败，请查看 {current_engine_log_path()}")
            return
        self.selected = item
        self._write_control(paused=False, stop=False)
        env = os.environ.copy()
        env["RPA_CONTROL_FILE"] = str(CONTROL_FILE)
        try:
            params_rows = _load_manual_params(script)
            manual_job_dir = script.parent
            replay_log = manual_job_dir / "replay.log"
            replay_offset = replay_log.stat().st_size if replay_log.exists() else 0
            cmd = build_self_command([
                "run-job",
                "--script", str(script),
                "--job-dir", str(manual_job_dir),
            ])
            payload = json.dumps({"params": params_rows}, ensure_ascii=False)
            self.play_proc = self._popen(cmd, env=env, stdin_payload=payload)
            self.play_log_path = replay_log
            self.play_log_offset = replay_offset
        except Exception as e:
            self.play_proc = None
            self.play_log_path = None
            self.play_log_offset = 0
            self._info(f"启动回放失败：{e!r}")
            return
        self._set_state(STATE_PLAYING)
        self._apply_run_visibility("回放中")

    def stop_play(self) -> None:
        if not self.play_proc or self.play_proc.poll() is not None:
            self._info("当前没有回放进程")
            return
        self._write_control(paused=False, stop=True)
        self._set_state(STATE_PLAYING)

    def choose_history(self) -> None:
        if self.history_panel.winfo_ismapped():
            self._hide_history()
            return
        self._hide_log()
        self._refresh_history_panel()
        self.history_panel.pack(fill="both", expand=True)
        self._autosize_keep_position()

    def choose_log(self) -> None:
        if self.log_panel.winfo_ismapped():
            self._hide_log()
            return
        self._hide_history()
        self._refresh_log_panel()
        self.log_panel.pack(fill="both", expand=True)
        self._autosize_keep_position()

    def _poll(self) -> None:
        self._reap_output_threads()
        if self.record_proc and self.record_proc.poll() is not None:
            if self._finalize_process_output(self.record_proc):
                self.record_proc = None
                self.selected = latest_recording() or self.selected
                self._set_recording_ui(False)
                self._set_state(STATE_READY)
                self._show_after_run()
        if self.play_proc and self.play_proc.poll() is not None:
            if self._finalize_process_output(self.play_proc):
                code = self.play_proc.returncode
                self.play_proc = None
                replay_log = self.play_log_path
                replay_offset = self.play_log_offset
                self.play_log_path = None
                self.play_log_offset = 0
                self._write_control(paused=False, stop=False)
                _append_manual_replay_log(replay_log, replay_offset, code)
                self._set_state(STATE_READY)
                self._show_after_run()
                if code:
                    self._info(f"回放失败（退出码 {code}），请查看日志")
        self.root.after(500, self._poll)

    def _popen(self, cmd, env=None, stdin_payload: str | None = None):
        self._log_writer.write(
            f"\n\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
            f"$ {' '.join(map(str, cmd))}\n"
        )
        child_env = os.environ.copy()
        if env:
            child_env.update(env)
        child_env["PYTHONIOENCODING"] = "utf-8"
        child_env["PYTHONUTF8"] = "1"
        proc = subprocess.Popen(
            cmd,
            cwd=str(ROOT),
            env=child_env,
            stdin=subprocess.PIPE if stdin_payload is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        if proc.stdout is None:
            raise RuntimeError("无法读取子进程输出")
        output_thread = threading.Thread(
            target=_forward_process_output,
            args=(proc.stdout, self._log_writer),
            name=f"rpa-output-{proc.pid}",
            daemon=True,
        )
        with self._output_threads_lock:
            self._output_threads[proc] = output_thread
        output_thread.start()
        if stdin_payload is not None and proc.stdin is not None:
            try:
                proc.stdin.write(stdin_payload)
                proc.stdin.close()
            except BrokenPipeError:
                proc.stdin.close()
        return proc

    def _join_output_thread(
        self,
        proc: subprocess.Popen,
        *,
        timeout: float = OUTPUT_JOIN_TIMEOUT_SECONDS,
    ) -> bool:
        with self._output_threads_lock:
            thread = self._output_threads.get(proc)
        if thread is None:
            return True
        thread.join(timeout=timeout)
        if thread.is_alive():
            return False
        with self._output_threads_lock:
            if self._output_threads.get(proc) is thread:
                self._output_threads.pop(proc, None)
        return True

    @staticmethod
    def _close_process_stream(stream) -> None:
        if stream is None or getattr(stream, "closed", False):
            return
        try:
            stream.close()
        except (OSError, ValueError):
            pass

    def _finalize_process_output(
        self,
        proc: subprocess.Popen,
        *,
        force: bool = False,
    ) -> bool:
        if self._join_output_thread(proc):
            self._close_process_stream(getattr(proc, "stdin", None))
            self._close_process_stream(getattr(proc, "stdout", None))
            return True
        if not force:
            return False
        self._start_output_coordinator(proc)
        return False

    def _start_output_coordinator(
        self, proc: subprocess.Popen
    ) -> threading.Thread:
        with self._output_threads_lock:
            coordinator = self._output_coordinators.get(proc)
            if coordinator is not None:
                return coordinator
            coordinator = threading.Thread(
                target=self._coordinate_process_cleanup,
                args=(proc,),
                name=f"rpa-output-reaper-{getattr(proc, 'pid', 'unknown')}",
                daemon=False,
            )
            self._output_coordinators[proc] = coordinator
        coordinator.start()
        return coordinator

    def _coordinate_process_cleanup(self, proc: subprocess.Popen) -> None:
        """Best-effort cleanup that never closes stdout under an active reader."""
        coordinator = threading.current_thread()
        deadline = time.monotonic() + OUTPUT_COORDINATOR_DEADLINE_SECONDS
        try:
            exited = proc.poll() is not None
            while not exited:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._warn_output_cleanup_deadline(proc, "process still running")
                    return
                waited = self._wait_for_process(
                    proc, min(OUTPUT_COORDINATOR_WAIT_SECONDS, remaining)
                )
                exited = waited and proc.poll() is not None

            with self._output_threads_lock:
                reader = self._output_threads.get(proc)
            if reader is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._warn_output_cleanup_deadline(proc, "reader still active")
                    return
                reader.join(timeout=remaining)
                if reader.is_alive():
                    self._warn_output_cleanup_deadline(proc, "reader still active")
                    return
            self._close_process_stream(getattr(proc, "stdin", None))
            self._close_process_stream(getattr(proc, "stdout", None))
            with self._output_threads_lock:
                if self._output_threads.get(proc) is reader:
                    self._output_threads.pop(proc, None)
        finally:
            with self._output_threads_lock:
                if self._output_coordinators.get(proc) is coordinator:
                    self._output_coordinators.pop(proc, None)

    def _warn_output_cleanup_deadline(
        self, proc: subprocess.Popen, reason: str
    ) -> None:
        try:
            self._log_writer.write(
                "\nWARNING: best-effort output cleanup deadline exceeded for "
                f"process {getattr(proc, 'pid', 'unknown')} ({reason}); "
                "leaving stdout open for the blocked reader.\n"
            )
        except Exception:
            pass

    @staticmethod
    def _wait_for_process(proc: subprocess.Popen, timeout: float) -> bool:
        try:
            proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False
        except (OSError, ValueError):
            return proc.poll() is not None

    def _shutdown_process(self, proc: subprocess.Popen) -> None:
        self._close_process_stream(getattr(proc, "stdin", None))
        exited = proc.poll() is not None
        if not exited:
            exited = self._wait_for_process(proc, PROCESS_STOP_TIMEOUT_SECONDS)
        if not exited:
            try:
                proc.terminate()
            except (OSError, ProcessLookupError):
                pass
            exited = self._wait_for_process(
                proc, PROCESS_TERMINATE_TIMEOUT_SECONDS
            )
            if not exited:
                try:
                    proc.kill()
                except (OSError, ProcessLookupError):
                    pass
                exited = self._wait_for_process(proc, PROCESS_KILL_TIMEOUT_SECONDS)
        if exited:
            exited = proc.poll() is not None
        if exited:
            self._finalize_process_output(proc, force=True)
        else:
            self._start_output_coordinator(proc)

    def _reap_output_threads(self) -> None:
        with self._output_threads_lock:
            output_threads = list(self._output_threads.items())
        for proc, thread in output_threads:
            if not thread.is_alive() and proc.poll() is not None:
                thread.join()
                self._close_process_stream(getattr(proc, "stdin", None))
                self._close_process_stream(getattr(proc, "stdout", None))
                with self._output_threads_lock:
                    if self._output_threads.get(proc) is thread:
                        self._output_threads.pop(proc, None)

    def _write_control(self, *, paused: bool, stop: bool) -> None:
        CONTROL_FILE.parent.mkdir(parents=True, exist_ok=True)
        CONTROL_FILE.write_text(json.dumps({"paused": paused, "stop": stop}),
                                encoding="utf-8")

    def _set_state(self, state: str) -> None:
        if state not in (STATE_READY, STATE_RECORDING, STATE_PLAYING, STATE_GENERATING):
            state = STATE_READY
        self.status.set(state)

    def _hide_history(self) -> None:
        self.history_panel.pack_forget()

    def _hide_log(self) -> None:
        if self.log_panel:
            self.log_panel.pack_forget()

    def _refresh_log_panel(self) -> None:
        if not self.log_text:
            return
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        log_path = current_engine_log_path()
        if log_path.exists():
            text = tail_text(log_path, max_chars=50000)
        else:
            text = "暂无日志。"
        self.log_text.insert("1.0", text)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        log_path = current_engine_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("", encoding="utf-8")
        self._refresh_log_panel()

    def _refresh_history_panel(self) -> None:
        self.history_all_items = list_recordings()
        query = self.history_search.get().strip() if self.history_search else ""
        self.history_items = filter_recordings(self.history_all_items, query)
        self.history_list.delete(0, "end")
        self.history_note.delete(0, "end")
        if not self.history_items:
            self.history_list.insert("end", "无匹配历史" if query else "暂无历史录制")
            self.history_status.set("没有匹配的备注" if query else "还没有可回放的历史")
            return
        for item in self.history_items:
            self.history_list.insert("end", item.label)
        self.history_list.selection_set(0)
        self._load_history_note(0)
        if query:
            self.history_status.set(f"匹配 {len(self.history_items)} / 共 {len(self.history_all_items)} 条")
        else:
            self.history_status.set(f"共 {len(self.history_items)} 条历史")

    def _search_history(self) -> None:
        self._refresh_history_panel()

    def _clear_history_search(self) -> None:
        self.history_search.delete(0, "end")
        self._refresh_history_panel()

    def _selected_history_index(self) -> int | None:
        sel = self.history_list.curselection()
        if not sel or not self.history_items:
            return None
        idx = sel[0]
        return idx if 0 <= idx < len(self.history_items) else None

    def _selected_history(self) -> RecordingItem | None:
        idx = self._selected_history_index()
        return self.history_items[idx] if idx is not None else None

    def _on_history_select(self, _event=None) -> None:
        idx = self._selected_history_index()
        if idx is not None:
            self._load_history_note(idx)

    def _load_history_note(self, idx: int) -> None:
        item = self.history_items[idx]
        self.history_note.delete(0, "end")
        self.history_note.insert(0, item.note)

    def _save_selected_note(self) -> None:
        item = self._selected_history()
        if not item:
            return
        note = self.history_note.get().strip()
        save_note(item.session_id, note)
        self.history_status.set("备注已保存")
        self._refresh_history_panel()
        for i, it in enumerate(self.history_items):
            if it.session_id == item.session_id:
                self.history_list.selection_clear(0, "end")
                self.history_list.selection_set(i)
                self._load_history_note(i)
                break

    def _play_selected_history(self) -> None:
        item = self._selected_history()
        if not item:
            return
        self.selected = item
        self._set_state(STATE_READY)
        self._start_play_item(item)

    def _delete_selected_history(self) -> None:
        if self.record_proc and self.record_proc.poll() is None:
            self.history_status.set("录制中不能删除历史")
            return
        if self.play_proc and self.play_proc.poll() is None:
            self.history_status.set("回放中不能删除历史")
            return
        item = self._selected_history()
        if not item:
            return
        delete_recording(item)
        delete_note(item.session_id)
        self.history_status.set(f"已删除 {item.session_id}")
        if self.selected and self.selected.session_id == item.session_id:
            self.selected = latest_recording()
            self._set_state(STATE_READY)
        self._refresh_history_panel()

    def _set_recording_ui(self, recording: bool) -> None:
        if recording:
            self.btn_record.configure(text=BTN_RECORDING, bg=COLOR_RECORDING,
                                      activebackground=COLOR_RECORDING, state="disabled")
            for btn in (self.btn_play, self.btn_stop_play, self.btn_history):
                btn.configure(state="disabled", bg=COLOR_DISABLED, activebackground=COLOR_DISABLED)
        else:
            self.btn_record.configure(text=BTN_RECORD, bg=COLOR_RECORD,
                                      activebackground="#e45353", state="normal")
            self.btn_play.configure(state="normal", bg=COLOR_PLAY, activebackground="#3b8be4")
            self.btn_stop_play.configure(state="normal", bg=COLOR_STOP_PLAY, activebackground="#c98a2b")
            self.btn_history.configure(state="normal", bg=COLOR_HISTORY, activebackground="#466380")

    def _apply_run_visibility(self, text: str) -> None:
        mode = self.run_mode.get()
        self.hidden_by_run = False
        self.minimized_by_run = False
        if mode == MODE_HIDE:
            self.hidden_by_run = True
            self.last_geometry = self.root.geometry()
            self.root.withdraw()
        elif mode == MODE_MINIMIZE:
            self.minimized_by_run = True
            self.last_geometry = self.root.geometry()
            self.history_was_open = bool(self.history_panel and self.history_panel.winfo_ismapped())
            if self.history_panel:
                self.history_panel.pack_forget()
            if self.mini_frame:
                self.mini_frame.pack_forget()
            if self.bar:
                self.bar.pack_forget()
            if self.mini_canvas and self.mini_text:
                self._set_miniball_text(text)
            self.mini_frame.pack(fill="both", expand=True)
            self.root.update_idletasks()
            w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
            self.root.geometry(f"{w}x{h}+{self.root.winfo_x()}+{self.root.winfo_y()}")
            self.root.overrideredirect(True)
            self._set_transparent_bg(True)

    def _show_after_run(self) -> None:
        if not self.hidden_by_run and not self.minimized_by_run:
            return
        if self.record_proc and self.record_proc.poll() is None:
            return
        if self.play_proc and self.play_proc.poll() is None:
            return
        if self.minimized_by_run:
            self._restore_from_miniball(restore_history=self.history_was_open)
        self.hidden_by_run = False
        self.minimized_by_run = False
        self.root.deiconify()
        self.root.overrideredirect(False)
        self._set_transparent_bg(False)
        self.root.attributes("-topmost", True)
        if self.last_geometry:
            self._restore_position_only()

    def _restore_from_miniball(self, restore_history: bool = False) -> None:
        if self.mini_frame:
            self.mini_frame.pack_forget()
        if self.bar and not self.bar.winfo_ismapped():
            self.bar.pack(fill="both", expand=True)
        if restore_history and self.history_panel and not self.history_panel.winfo_ismapped():
            self.history_panel.pack(fill="both", expand=True)
        self.minimized_by_run = False
        self.root.deiconify()
        self.root.overrideredirect(False)
        self._set_transparent_bg(False)
        self.root.attributes("-topmost", True)
        if self.last_geometry:
            self._restore_position_only()
        self._autosize_keep_position()

    def _set_transparent_bg(self, enabled: bool) -> None:
        try:
            self.root.attributes("-transparentcolor", "#20242b" if enabled else "")
        except Exception:
            pass

    def _set_miniball_text(self, text: str) -> None:
        if self.mini_canvas and self.mini_text:
            self.mini_canvas.itemconfigure(self.mini_text, text=text)

    def _restore_position_only(self) -> None:
        if not self.last_geometry:
            return
        import re
        m = re.search(r"([+-]\d+)([+-]\d+)$", self.last_geometry)
        if m:
            self.root.geometry(f"{m.group(1)}{m.group(2)}")

    def _autosize_keep_position(self) -> None:
        x, y = self.root.winfo_x(), self.root.winfo_y()
        self.root.geometry("")
        self.root.update_idletasks()
        self.root.geometry(f"+{x}+{y}")

    def _info(self, text: str) -> None:
        messagebox.showinfo("RPA", text, parent=self.root)

    def _on_close(self) -> None:
        with self._output_threads_lock:
            if self._closing:
                return
            self._closing = True
            tracked_processes = list(self._output_threads)
        if self.hotkey_handle is not None:
            try:
                import keyboard
                keyboard.remove_hotkey(self.hotkey_handle)
            except Exception:
                pass
        if self.record_proc and self.record_proc.poll() is None:
            try:
                import keyboard
                keyboard.send(STOP_HOTKEY)
            except Exception:
                pass
        if self.play_proc and self.play_proc.poll() is None:
            try:
                self._write_control(paused=False, stop=True)
            except Exception:
                pass

        processes = list(
            dict.fromkeys(
                proc
                for proc in (
                    self.record_proc,
                    self.play_proc,
                    *tracked_processes,
                )
                if proc is not None
            )
        )
        for proc in processes:
            self._shutdown_process(proc)
        self.record_proc = None
        self.play_proc = None
        self.root.destroy()


def list_recordings() -> list[RecordingItem]:
    notes = load_notes()
    items: list[RecordingItem] = []
    paths = []
    if GENERATED_DIR.exists():
        paths.extend(GENERATED_DIR.glob("*/recordings/recording.json"))
    if RECORDINGS_DIR.exists():
        paths.extend(RECORDINGS_DIR.glob("*/recording.json"))
    seen: set[Path] = set()
    for path in paths:
        resolved = path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        try:
            session = Session.load(path)
            app = session.target_app.process if session.target_app else ""
            items.append(RecordingItem(session.session_id, path, session.created_at or "",
                                       app or "", len(session.steps),
                                       notes.get(session.session_id, "")))
        except Exception:
            sid = path.parent.name
            items.append(RecordingItem(sid, path, note=notes.get(sid, "")))
    return sorted(items, key=lambda item: item.json_path.stat().st_mtime, reverse=True)


def latest_recording() -> RecordingItem | None:
    items = list_recordings()
    return items[0] if items else None


def filter_recordings(items: list[RecordingItem], query: str) -> list[RecordingItem]:
    query = (query or "").strip().lower()
    if not query:
        return items
    return [item for item in items if query in (item.note or "").lower()]


def ensure_runtime_script(item: RecordingItem) -> Path | None:
    script = GENERATED_DIR / item.session_id / "run.py"
    if script.exists() and script.stat().st_mtime >= item.json_path.stat().st_mtime:
        return script
    legacy = GENERATED_DIR / f"{item.session_id}_runtime.py"
    if legacy.exists() and legacy.stat().st_mtime >= item.json_path.stat().st_mtime:
        return legacy
    try:
        session = Session.load(item.json_path)
        from rpa.cli import generate_outputs
        generate_outputs(session, style="runtime", rec_dir=item.json_path.parent)
        return script if script.exists() else None
    except Exception as e:
        log_path = current_engine_log_path()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log:
            log.write(f"\n生成 {item.session_id} runtime 脚本失败：{e!r}\n")
        return None


def _load_manual_params(script: Path) -> list[dict] | None:
    params_file = script.with_name("params.json")
    if not params_file.is_file():
        return None
    value = json.loads(params_file.read_text(encoding="utf-8"))
    if isinstance(value, dict):
        rows = [value]
    elif isinstance(value, list):
        rows = value or [{}]
    else:
        raise RuntimeError("params.json 必须是 JSON 对象或对象数组")
    if not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("params.json 的每一行必须是 JSON 对象")
    return [dict(row) for row in rows]


def load_notes() -> dict[str, str]:
    try:
        data = json.loads(NOTES_FILE.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()}
    except Exception:
        return {}


def save_note(session_id: str, note: str) -> None:
    notes = load_notes()
    if note:
        notes[session_id] = note
    else:
        notes.pop(session_id, None)
    NOTES_FILE.parent.mkdir(parents=True, exist_ok=True)
    NOTES_FILE.write_text(json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")


def delete_note(session_id: str) -> None:
    notes = load_notes()
    if session_id not in notes:
        return
    notes.pop(session_id, None)
    NOTES_FILE.parent.mkdir(parents=True, exist_ok=True)
    NOTES_FILE.write_text(json.dumps(notes, ensure_ascii=False, indent=2), encoding="utf-8")


def delete_recording(item: RecordingItem) -> None:
    rec_dir = item.json_path.parent
    package_dir = GENERATED_DIR / item.session_id
    if package_dir.exists() and package_dir.resolve() == rec_dir.parent.resolve():
        shutil.rmtree(package_dir)
    elif rec_dir.exists() and rec_dir.parent.resolve() == RECORDINGS_DIR.resolve():
        shutil.rmtree(rec_dir)
    for suffix in ("_runtime.py", "_raw.py", "_params.json"):
        path = GENERATED_DIR / f"{item.session_id}{suffix}"
        if path.exists():
            path.unlink()


def load_settings() -> dict:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    mode = data.get("run_mode")
    if mode not in (MODE_DEFAULT, MODE_MINIMIZE, MODE_HIDE):
        mode = MODE_DEFAULT
    return {"run_mode": mode}


def save_settings(settings: dict) -> None:
    mode = settings.get("run_mode", MODE_DEFAULT)
    if mode not in (MODE_DEFAULT, MODE_MINIMIZE, MODE_HIDE):
        mode = MODE_DEFAULT
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps({"run_mode": mode}, ensure_ascii=False, indent=2),
                             encoding="utf-8")


def tail_text(path: Path, max_chars: int = 50000) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as file:
            if size > max_chars * 4:
                file.seek(max(0, size - max_chars * 4))
            data = file.read()
        return decode_log_bytes(data)[-max_chars:] or "暂无日志。"
    except Exception as e:
        return f"读取日志失败：{e!r}"


def decode_log_bytes(data: bytes) -> str:
    candidates = []
    for enc in ("utf-8", "gbk", "mbcs"):
        try:
            text = data.decode(enc)
            candidates.append(text)
        except Exception:
            pass
    if not candidates:
        return data.decode("utf-8", errors="replace")
    return min(candidates, key=lambda text: text.count("\ufffd"))


def _append_manual_replay_log(
    replay_log: Path | None,
    start_offset: int,
    exit_code: int,
) -> None:
    log_path = current_engine_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    status = "完成" if exit_code == 0 else f"失败（退出码 {exit_code}）"
    output = ""
    if replay_log is not None and replay_log.is_file():
        with replay_log.open("rb") as source:
            source.seek(max(0, start_offset))
            output = decode_log_bytes(source.read())
    with log_path.open("a", encoding="utf-8", newline="") as log:
        log.write(
            f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] 手工回放{status}"
            f" replay.log={replay_log}\n"
        )
        if output:
            log.write(output)
            if not output.endswith("\n"):
                log.write("\n")
        else:
            log.write("（replay.log 无新增输出）\n")


if __name__ == "__main__":
    raise SystemExit(main())
