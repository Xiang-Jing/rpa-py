"""录制会话编排（P2）。

启动 Worker 线程 + 全局监听；热键/Ctrl+C 停止后，Worker 汇总 Session →
OCR 富化（补文本锚点，见 enrich.py）→ 写盘。
截图存到 generated/<session_id>/recordings/，recording.json 同目录。
"""
from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

from rpa.config import GENERATED_DIR, STOP_HOTKEY
from rpa.recorder import winutil


def run_record(out: str | Path | None = None, name: str | None = None):
    from rpa.recorder.events import RawEvent
    from rpa.recorder.listener import InputRecorder
    from rpa.recorder.worker import RecordWorker

    winutil.set_dpi_awareness()   # 必须尽早，在截图/取窗口前

    session_id = name or default_session_id()
    output_root = GENERATED_DIR if out is None else Path(out)
    package_dir = output_root / session_id
    out_dir = package_dir / "recordings"
    out_dir.mkdir(parents=True, exist_ok=True)

    events: "queue.Queue[RawEvent]" = queue.Queue()
    stop = threading.Event()

    worker = RecordWorker(events, stop, out_dir, session_id=session_id)
    worker.start()

    recorder = InputRecorder(on_event=events.put, on_stop=stop.set)
    recorder.start()
    print(f"● 录制中… 按 {STOP_HOTKEY} 结束（或 Ctrl+C）")
    print(f"  会话目录：{package_dir}")
    print(f"  录制目录：{out_dir}")

    try:
        while not stop.is_set():
            stop.wait(0.2)
    except KeyboardInterrupt:
        stop.set()
    finally:
        recorder.stop()

    worker.join(timeout=15)
    session = worker.finalize()

    # 录制结束后统一做 OCR 富化（录制过程零网络调用；失败不影响已有锚点）
    try:
        from rpa.recorder.enrich import enrich_session
        enrich_session(session, out_dir)
    except Exception as e:
        print(f"  ! OCR 富化异常（跳过）：{e!r}")

    json_path = out_dir / "recording.json"
    session.save(json_path)
    print(f"■ 录制结束：{len(session.steps)} 步 → {json_path}")
    return session


def default_session_id() -> str:
    return time.strftime("%Y%m%d_%H%M%S")
