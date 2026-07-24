"""录制层（无 UIA 版）。

线程模型（关键，针对 Wind/Choice/iFinD 等自绘金融终端）：
  pynput 钩子线程 ──┐
                    ├─→ 事件队列 ─→ 单一 Worker 线程（mss 截图在此线程）
  keyboard 热键 ────┘                 ├ Win32 WindowFromPoint 取窗口信息（微秒级）
                                      ├ 存全图 + 点击点锚点图/模板图
                                      └ 组装 Step
  录制结束 → enrich（OCR 富化：补文本锚点/精修模板）→ recording.json

原则：
- 钩子回调里**绝不阻塞**：只构造 RawEvent 入队。
- **录制阶段零 COM、零网络**：不碰 UIA（自绘客户端上 ControlFromPoint 卡顿/挂起，
  是录制不稳定的根源），不调 OCR；OCR 统一延后到录制结束的 enrich 阶段，
  对存盘的锚点小图离线处理。
- 输入终值优先 WM_GETTEXT 读焦点控件（VCL 真窗口控件可读，IME 中文靠它），
  读不到退回按键流重建。
"""
